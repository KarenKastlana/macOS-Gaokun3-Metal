// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan regression suite for GaokunNvmeSmart.h + GaokunNvme.h
// Queue::readSmartLog(): adminSeq continuity (logQueues=true/false), 16-slot
// ring wrap & phase flip, pre/post DMA cache sync ordering, NSID/CDW10 format,
// Kelvin bounds & Sensor 1/2 suppression, timeout/bad-cqe fault latching with
// unaffected IO SQ1, CQE error backoff, seqlock contention & 35 s staleness.

#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <initializer_list>

#define GK3_SHARED_APFS 1
#include "GaokunNvme.h"

namespace GaokunNvme {
bool sharedMutable(uint64_t, uint64_t, uint64_t) { return false; }
} // namespace GaokunNvme

namespace {

struct SmartMockBus {
    uint32_t pages[16 * 1024]{};
    uint8_t  smartPayload[512]{};

    enum class Mode { Ok, CmdError, Timeout, BadCid, BadSqid } mode = Mode::Ok;

    uint32_t ccWrites = 0u;
    uint32_t adminSqDoorbells = 0u;
    uint32_t adminCqDoorbells = 0u;
    uint32_t ioReads = 0u;
    uint32_t spinCalls = 0u;
    uint32_t pauseCalls = 0u;

    // Cache-sync ordering proof: track syncs on disjoint SMART slot (page 1 + 0x800,
    // VA pages + 1536) before & after doorbell, and prove page 2 (APFS bounce buffer)
    // is NEVER synced or touched by readSmartLog().
    uint32_t preSyncCount = 0u;
    uint32_t postSyncCount = 0u;
    uint32_t page2SyncCount = 0u;
    bool     sawDoorbell = false;
    bool     syncedDataBeforeDoorbell = false;
    bool     injectedDmaPendingSync = false;

    uint32_t lastAdminOpc = 0u;
    uint32_t lastAdminNsid = 0u;
    uint64_t lastAdminPrp1 = 0ULL;
    uint64_t lastAdminPrp2 = 0ULL;
    uint32_t lastAdminCdw10 = 0u;
    uint32_t lastAdminCdw11 = 0u;
    uint32_t lastAdminCdw12 = 0u;
    uint32_t lastAdminCdw13 = 0u;

    uint32_t adminSeqSeen = 0u;
    uint32_t ioSeqSeen = 0u;

    void resetStats() {
        ccWrites = 0u;
        adminSqDoorbells = 0u;
        adminCqDoorbells = 0u;
        spinCalls = 0u;
        pauseCalls = 0u;
        preSyncCount = 0u;
        postSyncCount = 0u;
        page2SyncCount = 0u;
        sawDoorbell = false;
        syncedDataBeforeDoorbell = false;
        injectedDmaPendingSync = false;
    }

    void sync(uint32_t *p, unsigned bytes) {
        if (p >= pages + 2048U && p < pages + 3072U) {
            ++page2SyncCount;
        }
        if (p == pages + 1536U && bytes >= 512U) {
            if (!sawDoorbell) {
                ++preSyncCount;
                syncedDataBeforeDoorbell = true;
            } else {
                ++postSyncCount;
                if (injectedDmaPendingSync) {
                    // Simulate non-coherent DMA becoming visible to CPU ONLY after post-CQE sync!
                    memcpy(pages + 1536U, smartPayload, 512U);
                    injectedDmaPendingSync = false;
                }
            }
        }
    }

    void spin() { ++spinCalls; }
    void pause() { ++pauseCalls; }

    uint32_t read(unsigned) const { return 0u; }

    void write(unsigned off, uint32_t value) {
        if (off == 0x14u || off == 0x1cu) {
            ++ccWrites;
            return;
        }
        if (off == 0x1004u) {
            ++adminCqDoorbells;
            return;
        }
        if (off == 0x100cu) return;
        if (off == 0x1000u) {
            ++adminSqDoorbells;
            const unsigned idx = adminSeqSeen++;
            const unsigned slot = idx & 15U;
            assert(value == ((idx + 1U) & 15U));
            const uint32_t *sq = pages + slot * 16U;
            uint32_t *cq = pages + 1024U + slot * 4U;
            const uint32_t phase = 1U ^ ((idx >> 4) & 1U);
            const uint16_t cid = static_cast<uint16_t>(sq[0] >> 16);
            const uint32_t opc = sq[0] & 0xFFU;

            // Create I/O queues (Set Features 9, Create CQ 5, Create SQ 1) during setup.
            if (opc == 9U || opc == 5U || opc == 1U) {
                cq[0] = (opc == 9U) ? 0x00010001U : 0U; // grant 2 SQ / 2 CQ
                cq[1] = 0U;
                cq[2] = 0U; // sqid == 0
                cq[3] = (phase << 16) | cid;
                return;
            }

            // Admin Get Log Page (SMART)
            sawDoorbell = true;
            lastAdminOpc = opc;
            lastAdminNsid = sq[1];
            lastAdminPrp1 = sq[6] | (uint64_t(sq[7]) << 32);
            lastAdminPrp2 = sq[8] | (uint64_t(sq[9]) << 32);
            lastAdminCdw10 = sq[10];
            lastAdminCdw11 = sq[11];
            lastAdminCdw12 = sq[12];
            lastAdminCdw13 = sq[13];

            if (mode == Mode::Timeout) {
                // Leave CQE phase inverted so poll times out; rewind adminSeqSeen for later checks.
                cq[3] = ((phase ^ 1U) << 16) | cid;
                return;
            }
            if (mode == Mode::BadCid) {
                cq[2] = 0U;
                cq[3] = (phase << 16) | static_cast<uint16_t>(cid ^ 0x1234U);
                return;
            }
            if (mode == Mode::BadSqid) {
                cq[2] = (1U << 16); // non-zero SQID!
                cq[3] = (phase << 16) | cid;
                return;
            }
            if (mode == Mode::CmdError) {
                cq[2] = 0U;
                cq[3] = (0x0002U << 17) | (phase << 16) | cid; // Invalid Field in Command
                return;
            }

            // Success: write poison to CPU cache of SMART slot (pages + 1536) until post-CQE sync.
            memset(pages + 1536U, 0xAA, 512U);
            injectedDmaPendingSync = true;
            cq[0] = 0U;
            cq[1] = 0U;
            cq[2] = 0U;
            cq[3] = (phase << 16) | cid;
            return;
        }
        if (off == 0x1008u) {
            // IO SQ1 doorbell: prove normal block reads still work cleanly!
            const unsigned idx = ioSeqSeen++;
            const unsigned slot = idx & 15U;
            assert(value == ((idx + 1U) & 15U));
            const uint32_t *sq = pages + 3072U + slot * 16U;
            uint32_t *cq = pages + 4096U + slot * 4U;
            const uint32_t phase = 1U ^ ((idx >> 4) & 1U);
            const uint16_t cid = static_cast<uint16_t>(sq[0] >> 16);
            memset(pages + 2048U, 0x5A, 512U);
            cq[0] = 0U;
            cq[1] = 0U;
            cq[2] = (1U << 16); // IO SQ1
            cq[3] = (phase << 16) | cid;
            ++ioReads;
        }
    }
};

void buildSmartLog(uint8_t raw[512], uint16_t compK, uint16_t s1K, uint16_t s2K,
                   uint8_t cw, uint8_t spare, uint8_t thresh, uint8_t used,
                   uint64_t readU, uint64_t writeU, uint64_t cycles, uint64_t poh,
                   uint64_t unsafeSh, uint64_t mediaErr) {
    memset(raw, 0, 512);
    raw[0] = cw;
    raw[1] = uint8_t(compK & 0xFFu);
    raw[2] = uint8_t((compK >> 8) & 0xFFu);
    raw[3] = spare;
    raw[4] = thresh;
    raw[5] = used;
    memcpy(raw + 32, &readU, 8);
    memcpy(raw + 48, &writeU, 8);
    memcpy(raw + 112, &cycles, 8);
    memcpy(raw + 128, &poh, 8);
    memcpy(raw + 144, &unsafeSh, 8);
    memcpy(raw + 160, &mediaErr, 8);
    raw[200] = uint8_t(s1K & 0xFFu);
    raw[201] = uint8_t((s1K >> 8) & 0xFFu);
    raw[202] = uint8_t(s2K & 0xFFu);
    raw[203] = uint8_t((s2K >> 8) & 0xFFu);
}

void initReport(GaokunNvme::Report &r, bool withLogQueues) {
    r = {};
    r.sector = 512U;
    r.blocks = 1048576ULL;
    r.nsid = 1U;
    r.fast = true;
    r.enableIo = true;
    r.logRequested = withLogQueues;
    for (unsigned i = 0; i < 16U; ++i) r.dma[i] = 0x90000000ULL + uint64_t(i) * 4096ULL;
}

void testAdminSeqAndWrapAndSync() {
    using namespace GaokunNvmeSmart;

    // 1. logQueues == true -> adminSeq starts at 8; logQueues == false -> adminSeq starts at 6.
    for (bool withLog : {true, false}) {
        SmartMockBus bus{};
        bus.adminSeqSeen = 3U; // slots 0..2 consumed by identify()
        GaokunNvme::Report r{};
        initReport(r, withLog);
        assert(GaokunNvme::createIoQueues(bus, r, bus.pages) == nullptr);
        assert(r.logQueues == withLog);
        const uint32_t expectedStart = withLog ? 8U : 6U;
        assert(r.adminSeq == expectedStart);

        GaokunNvme::Queue<SmartMockBus> q{bus, r, bus.pages};
        // Issue 20 consecutive SMART reads crossing the 16-slot ring wrap twice (phase 1 -> 0 -> 1).
        for (unsigned k = 0; k < 20U; ++k) {
            bus.resetStats();
            // Fill APFS bounce page 2 with canary to prove readSmartLog() NEVER touches page 2.
            uint8_t page2Canary[4096];
            memset(page2Canary, 0xC3, sizeof(page2Canary));
            memcpy(bus.pages + 2048U, page2Canary, sizeof(page2Canary));

            const uint16_t tempK = static_cast<uint16_t>(305U + (k % 20U));
            buildSmartLog(bus.smartPayload, tempK, 312U, 0U, 0x01u, 98u, 10u, 3u,
                          123456ULL + k, 654321ULL + k, 42ULL, 100ULL + k, 1ULL, 0ULL);
            uint8_t out[kSmartBytes]{};
            uint32_t cqe = 0u;
            assert(q.readSmartLog(out, &cqe) == ReadStatus::Ok);
            assert(r.adminSeq == expectedStart + k + 1U);
            assert(bus.ccWrites == 0u);
            assert(bus.adminSqDoorbells == 1u && bus.adminCqDoorbells == 1u);
            // Exact NVMe command encoding + disjoint page 1 + 0x800 PRP1 + zero page 2 touches!
            assert(bus.lastAdminOpc == kAdminOpGetLogPage);
            assert(bus.lastAdminNsid == kSmartNsid);
            assert(bus.lastAdminPrp1 == r.dma[1] + kSmartDmaOffset);
            assert(bus.lastAdminPrp2 == 0ULL);
            assert(bus.lastAdminCdw10 == kSmartCdw10);
            assert(bus.lastAdminCdw11 == 0u && bus.lastAdminCdw12 == 0u && bus.lastAdminCdw13 == 0u);
            assert(bus.syncedDataBeforeDoorbell && bus.preSyncCount == 1u);
            assert(bus.postSyncCount == 1u && !bus.injectedDmaPendingSync);
            assert(bus.page2SyncCount == 0u);
            assert(memcmp(bus.pages + 2048U, page2Canary, sizeof(page2Canary)) == 0);

            SmartSample s{};
            assert(parseSmartLog(out, 1000000ULL + k * kSmartPollIntervalUs, s));
            assert(s.compositeDeciC == (int32_t(tempK) - 273) * 10);
            assert(s.sensor1DeciC == 390 && s.sensor2DeciC == -32768);
            assert(s.tempValidMask == 0x03u); // bit0 + bit1 only; sensor2==0 suppressed!
            assert(s.criticalWarning == 0x01u && s.availSpare == 98u &&
                   s.spareThreshold == 10u && s.percentUsed == 3u);
            assert(s.dataUnitsRead == 123456ULL + k && s.dataUnitsWritten == 654321ULL + k);
            assert(s.powerCycles == 42ULL && s.powerOnHours == 100ULL + k &&
                   s.unsafeShutdowns == 1ULL && s.mediaErrors == 0ULL);
        }
        // Normal IO SQ1 block read still works cleanly right after SMART reads!
        assert(q.read(0, 1) == nullptr && bus.ioReads == 1U);
    }
}

void testKelvinBoundsAndParser() {
    using namespace GaokunNvmeSmart;
    int32_t dC = 999;
    assert(!kelvinToDeciC(0u, dC));
    assert(!kelvinToDeciC(222u, dC));
    assert(kelvinToDeciC(223u, dC) && dC == -500);
    assert(kelvinToDeciC(273u, dC) && dC == 0);
    assert(kelvinToDeciC(310u, dC) && dC == 370);
    assert(kelvinToDeciC(423u, dC) && dC == 1500);
    assert(!kelvinToDeciC(424u, dC));
    assert(!kelvinToDeciC(0xFFFFu, dC));

    // All-zero SMART log -> composite invalid (returns false), mask == 0, temps == -32768.
    uint8_t zero[kSmartBytes]{};
    SmartSample s{};
    assert(!parseSmartLog(zero, 0ULL, s));
    assert(s.updatedUs == 1ULL); // 0 clamped to 1 so valid timestamps never alias empty
    assert(s.tempValidMask == 0u && s.compositeDeciC == -32768 &&
           s.sensor1DeciC == -32768 && s.sensor2DeciC == -32768);

    // Distinct valid Sensor 1 & Sensor 2 alongside Composite.
    uint8_t raw[kSmartBytes]{};
    buildSmartLog(raw, 315u, 320u, 308u, 0u, 100u, 10u, 1u, 10ULL, 20ULL, 5ULL, 12ULL, 0ULL, 0ULL);
    assert(parseSmartLog(raw, 5000000ULL, s));
    assert(s.tempValidMask == 0x07u);
    assert(s.compositeDeciC == 420 && s.sensor1DeciC == 470 && s.sensor2DeciC == 350);

    // Out-of-range Sensor 1 (0xFFFF) & zero Sensor 2 suppressed cleanly.
    buildSmartLog(raw, 315u, 0xFFFFu, 0u, 0u, 100u, 10u, 1u, 0ULL, 0ULL, 0ULL, 0ULL, 0ULL, 0ULL);
    assert(parseSmartLog(raw, 5000000ULL, s));
    assert(s.tempValidMask == 0x01u && s.sensor1DeciC == -32768 && s.sensor2DeciC == -32768);
}

void testErrorIsolationAndFaultLatch() {
    using namespace GaokunNvmeSmart;

    // 1. Clean CQE errors advance adminSeq cleanly and latch unsupported after 3rd error.
    {
        SmartMockBus bus{};
        bus.adminSeqSeen = 3U;
        GaokunNvme::Report r{};
        initReport(r, true);
        assert(GaokunNvme::createIoQueues(bus, r, bus.pages) == nullptr);
        GaokunNvme::Queue<SmartMockBus> q{bus, r, bus.pages};
        bus.mode = SmartMockBus::Mode::CmdError;

        PollState ps{};
        ps.enabled = true;
        uint8_t out[kSmartBytes]{};
        uint32_t cqe = 0u;
        uint64_t t = 1000000ULL;

        for (unsigned i = 1u; i <= 3u; ++i) {
            assert(ps.due(t));
            const auto rc = q.readSmartLog(out, &cqe);
            assert(rc == ReadStatus::CommandError && ((cqe >> 17) & 0x7ffU) == 2U);
            assert(r.adminSeq == 8U + i);
            const bool halted = ps.noteResult(rc, t);
            assert(halted == (i == 3u));
            assert(ps.unsupported == (i == 3u) && !ps.faulted);
            t += kSmartPollIntervalUs;
        }
        assert(!ps.active() && !ps.due(t) && ps.sleepMs(t) == 0u);
        assert(bus.ccWrites == 0u);
        // Boot block I/O on IO SQ1 remains 100% online!
        assert(q.read(10, 1) == nullptr && bus.ioReads == 1U);
    }

    // 2. Timeout: bounded 32 spin + 300 pause tries, NO adminSeq advance, NO CC/CSTS touch,
    //    permanent faulted latch, IO SQ1 stays 100% online, AND late SMART DMA arriving after
    //    timeout writes ONLY to quarantined page 1 + 0x800 — NEVER corrupting APFS page 2!
    {
        SmartMockBus bus{};
        bus.adminSeqSeen = 3U;
        GaokunNvme::Report r{};
        initReport(r, true);
        assert(GaokunNvme::createIoQueues(bus, r, bus.pages) == nullptr);
        GaokunNvme::Queue<SmartMockBus> q{bus, r, bus.pages};
        bus.resetStats();
        bus.mode = SmartMockBus::Mode::Timeout;

        PollState ps{};
        ps.enabled = true;
        uint8_t out[kSmartBytes]{};
        const auto rc = q.readSmartLog(out);
        assert(rc == ReadStatus::Timeout);
        assert(bus.spinCalls == kSmartSpinTries && bus.pauseCalls == kSmartTimeoutMs);
        assert(bus.adminCqDoorbells == 0u && bus.ccWrites == 0u);
        assert(r.adminSeq == 8U); // untouched!
        assert(bus.lastAdminPrp1 == r.dma[1] + kSmartDmaOffset);
        assert(ps.noteResult(rc, 2000000ULL));
        assert(ps.faulted && !ps.active() && !ps.due(999999999ULL));

        // IO SQ1 keeps running unaffected on page 2!
        assert(q.read(42, 1) == nullptr && bus.ioReads == 1U);
        uint8_t apfsData[512];
        memcpy(apfsData, bus.pages + 2048U, sizeof(apfsData));
        // Simulate late NVMe SMART DMA completing at t > 300 ms into captured PRP1:
        assert(bus.lastAdminPrp1 >= r.dma[1] && bus.lastAdminPrp1 + kSmartBytes <= r.dma[1] + 4096ULL);
        const uint64_t offInPage1 = bus.lastAdminPrp1 - r.dma[1];
        assert(offInPage1 == kSmartDmaOffset && offInPage1 >= 256ULL); // disjoint from 256 B Admin CQ
        memset(reinterpret_cast<uint8_t *>(bus.pages + 1024U) + offInPage1, 0xEE, kSmartBytes);
        // APFS page 2 is 100% untouched!
        assert(memcmp(bus.pages + 2048U, apfsData, sizeof(apfsData)) == 0);
    }

    // 3. BadCqe (wrong CID or non-zero SQID) latches faulted permanently without ringing CQ doorbell.
    for (auto badMode : {SmartMockBus::Mode::BadCid, SmartMockBus::Mode::BadSqid}) {
        SmartMockBus bus{};
        bus.adminSeqSeen = 3U;
        GaokunNvme::Report r{};
        initReport(r, true);
        assert(GaokunNvme::createIoQueues(bus, r, bus.pages) == nullptr);
        GaokunNvme::Queue<SmartMockBus> q{bus, r, bus.pages};
        bus.resetStats();
        bus.mode = badMode;

        PollState ps{};
        ps.enabled = true;
        uint8_t out[kSmartBytes]{};
        const auto rc = q.readSmartLog(out);
        assert(rc == ReadStatus::BadCqe);
        assert(bus.adminCqDoorbells == 0u && bus.ccWrites == 0u && r.adminSeq == 8U);
        assert(ps.noteResult(rc, 2000000ULL) && ps.faulted && !ps.active());
        assert(q.read(7, 1) == nullptr && bus.ioReads == 1U);
    }

    // 4. NotReady guard when DMA/out invalid or r.dma[1] unaligned does not ring doorbell.
    {
        SmartMockBus bus{};
        GaokunNvme::Report r{};
        GaokunNvme::Queue<SmartMockBus> q{bus, r, bus.pages};
        uint8_t out[kSmartBytes]{};
        assert(q.readSmartLog(out) == ReadStatus::NotReady);
        assert(q.readSmartLog(nullptr) == ReadStatus::NotReady);
        r.dma[1] = 0x90001004ULL; // unaligned page 1 -> rejected!
        assert(q.readSmartLog(out) == ReadStatus::NotReady);
        assert(bus.adminSqDoorbells == 0u);
    }
}

void testSeqlockCacheAndStaleness() {
    using namespace GaokunNvmeSmart;
    SmartCache cache{};
    SmartSample out{};
    // Cold cache -> not fresh
    assert(!cache.readFresh(1000000ULL, out));

    SmartSample in{};
    in.updatedUs = 10000000ULL;
    in.compositeDeciC = 410;
    in.sensor1DeciC = 450;
    in.tempValidMask = 0x03u;
    in.availSpare = 99u;
    in.percentUsed = 2u;
    in.powerOnHours = 123ULL;
    cache.publish(in);

    // Fresh at exact boundary (age == 35 s), expired at +1 us, rejected if clock < updatedUs.
    assert(cache.readFresh(10000000ULL, out) && out.compositeDeciC == 410 &&
           out.sensor1DeciC == 450 && out.tempValidMask == 0x03u &&
           out.availSpare == 99u && out.percentUsed == 2u && out.powerOnHours == 123ULL);
    assert(cache.readFresh(10000000ULL + kSmartStaleUs, out));
    assert(!cache.readFresh(10000000ULL + kSmartStaleUs + 1ULL, out));
    assert(!cache.readFresh(9999999ULL, out));

    // Odd-seq contention returns false cleanly without reading torn fields.
    cache.seq |= 1u;
    assert(!cache.snapshot(out));
    assert(!cache.readFresh(10000000ULL, out));
    cache.seq &= ~1u;
    assert(cache.readFresh(10000000ULL, out));

    // Immediate invalidation clears cache immediately.
    cache.invalidate();
    assert(!cache.readFresh(10000000ULL, out));
}

} // namespace

int main() {
    testAdminSeqAndWrapAndSync();
    testKelvinBoundsAndParser();
    testErrorIsolationAndFaultLatch();
    testSeqlockCacheAndStaleness();
    std::puts("PASS gaokun_nvme_smart_host");
    return 0;
}
