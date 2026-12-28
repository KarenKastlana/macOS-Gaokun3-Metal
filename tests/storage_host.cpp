// SPDX-License-Identifier: BSD-2-Clause-Patent
// Run the production probe and journal checks against a synthetic sparse image.
// Only the NVMe transport is replaced with pread. This program never writes.
#include "GaokunBootLog.h"
#include "GaokunWifiFw.h"
#include <cassert>
#include <cstdlib>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace GaokunNvme {
struct Disk { int fd; };
template<> struct Queue<Disk> {
    Disk &disk;
    Report &r;
    uint32_t *pages;
    const char *read(uint64_t lba, unsigned n = 1, unsigned offset = 2048) {
        assert(lba < r.blocks && n <= r.blocks - lba && n <= (offset == 2048 ? 8 : 64));
        assert(pread(disk.fd, pages + offset, 512 * n, 512 * lba) == ssize_t(512 * n));
        return nullptr;
    }
    const char *batchRead(uint64_t lba, unsigned n) { return read(lba, n, 5120); }
};

// Stand-in for the VROOT extent lookup. Keep a sealed page at the start.
bool sharedMutable(uint64_t base, uint64_t lba, uint64_t) { return lba >= base + 8; }
}

int main(int argc, char **argv) {
    using namespace GaokunNvme;
    assert(argc == 5);
    Disk disk{open(argv[1], O_RDONLY)};
    struct stat st{};
    assert(disk.fd >= 0 && fstat(disk.fd, &st) == 0 && S_ISREG(st.st_mode));
    alignas(4096) uint32_t pages[16384]{};
    Report r{};
    r.rwRequested = r.logRequested = r.logQueues = r.fast = true;
    r.nsid = 1;
    r.blocks = st.st_size / 512;
    r.sector = 512;
    const char *code = probeGpt(disk, r, pages);
    if (!strcmp(argv[4], "reject")) {
        assert(strcmp(code, "gpt-ok") && !r.writeEnable && !r.espWritable);
    } else {
        assert(!strcmp(code, "gpt-ok") && r.writeEnable && r.rwMatches == 1);
        assert(r.espSlot == strtoul(argv[2], nullptr, 10) && r.writeSlot == strtoul(argv[3], nullptr, 10));
        uint64_t last = r.writeStart + r.writeBlocks - 1;
        assert(!writeAllowed(r, r.writeStart, 1) && writeAllowed(r, last, 1));
        assert(!writeAllowed(r, last, 2) && !writeAllowed(r, last + 1, 1));
        assert(!writeAllowed(r, r.writeStart - 1, 2));
        Queue<Disk> q{disk, r, pages};
        assert(!q.read(r.espStart));
        gaokun::wifi::fw::Bpb bpb{};
        bool valid = gaokun::wifi::fw::parseBpb(reinterpret_cast<uint8_t *>(pages + 2048), bpb);
        assert(valid == (strcmp(argv[4], "bpb") != 0));
        const char *state = nullptr;
        uint64_t next = 0;
        assert(!Log::checkFile(q, next, state) && !strcmp(state, argv[4]));
        if (!strcmp(state, "ready")) {
            assert(next == 1 && r.logFile && r.logCluster > 2);
            r.espWritable = true;
            assert(writeAllowed(r, r.logFile - 1, 1));
            assert(!writeAllowed(r, r.logFile - 1, 2));
            assert(!writeAllowed(r, r.logFile + 8191, 1));
            assert(writeAllowed(r, r.logFile + 8192, 1));
            assert(!writeAllowed(r, r.espStart + Log::espSize, 1));
        } else {
            assert(!next && !r.espWritable);
        }
    }
    close(disk.fd);
}
