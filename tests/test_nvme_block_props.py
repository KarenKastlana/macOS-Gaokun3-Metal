#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host ASan/UBSan test for GaokunNvmeBlock.h IORegistry SSD/PCIe/Identify properties."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/_lib"))
import device_package as package

STUBS = {
    "GaokunImages.h": """#pragma once
#include <stdint.h>
namespace GkImages {
constexpr uint64_t storeSectors = (36ULL << 30) / 512;
template <typename Q>
inline const char *read(Q &q, uint64_t lba, uint64_t count, const uint8_t **src, unsigned &n) {
    return q.readImage(lba, count, src, n);
}
}
""",
    "NativeIntegrity.h": "#pragma once\n",
    "IOKit/IOLib.h": """#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
""",
    "IOKit/IOLocks.h": """#pragma once
struct IOLock { int dummy; };
enum { THREAD_UNINT = 0 };
inline IOLock *IOLockAlloc() { return new IOLock{1}; }
inline void IOLockFree(IOLock *l) { delete l; }
inline void IOLockLock(IOLock *) {}
inline void IOLockUnlock(IOLock *) {}
inline void IOLockSleep(IOLock *, void *, int) {}
inline void IOLockWakeup(IOLock *, void *, bool) {}
inline void *IOMalloc(size_t n) { return ::operator new(n); }
inline void IOFree(void *p, size_t) { ::operator delete(p); }
""",
    "IOKit/storage/IOStorageDeviceCharacteristics.h": """#pragma once
#define kIOPropertyProtocolCharacteristicsKey "Protocol Characteristics"
#define kIOPropertyPhysicalInterconnectLocationKey "Physical Interconnect Location"
#define kIOPropertyPhysicalInterconnectTypeKey "Physical Interconnect"
#define kIOPropertyInternalKey "Internal"
#define kIOPropertyPhysicalInterconnectTypePCIExpress "PCI-Express"
#define kIOPropertyDeviceCharacteristicsKey "Device Characteristics"
#define kIOPropertyMediumTypeKey "Medium Type"
#define kIOPropertyMediumTypeSolidStateKey "Solid State"
#define kIOPropertyVendorNameKey "Vendor Name"
#define kIOPropertyProductNameKey "Product Name"
#define kIOPropertyProductRevisionLevelKey "Product Revision Level"
#define kIOPropertyProductSerialNumberKey "Serial Number"
""",
    "libkern/c++/OSString.h": """#pragma once
#include <cassert>
#include <map>
#include <string>

inline int gLiveObjects = 0;

class OSObject {
protected:
    int ref_ = 1;
public:
    OSObject() { ++gLiveObjects; }
    virtual ~OSObject() { --gLiveObjects; }
    void retain() { ++ref_; }
    void release() {
        assert(ref_ > 0);
        if (--ref_ == 0) delete this;
    }
};

class OSBoolean : public OSObject {};
inline OSBoolean gTrueBool;
#define kOSBooleanTrue (&gTrueBool)

class OSString : public OSObject {
public:
    std::string str;
    explicit OSString(const char *s) : str(s ? s : "") {}
    static OSString *withCString(const char *s) { return new OSString(s); }
};

class OSDictionary : public OSObject {
public:
    std::map<std::string, OSObject *> entries;
    static OSDictionary *withCapacity(unsigned) { return new OSDictionary(); }
    ~OSDictionary() override {
        for (auto &kv : entries) kv.second->release();
    }
    bool setObject(const char *k, OSObject *v) {
        if (!k || !v) return false;
        v->retain();
        auto it = entries.find(k);
        if (it != entries.end()) it->second->release();
        entries[k] = v;
        return true;
    }
    OSObject *getObject(const char *k) const {
        auto it = entries.find(k);
        return it == entries.end() ? nullptr : it->second;
    }
};

#define OSSafeReleaseNULL(x) do { if (x) { (x)->release(); (x) = nullptr; } } while (0)
""",
    "IOKit/storage/IOBlockStorageDevice.h": """#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <map>
#include <string>
#include <libkern/c++/OSString.h>

typedef uint32_t UInt32;
typedef uint64_t UInt64;
typedef uint32_t IOOptionBits;
typedef int IOReturn;
typedef void *thread_t;
#define THREAD_NULL nullptr
inline thread_t current_thread() { return nullptr; }
enum {
    kIOReturnSuccess = 0,
    kIOReturnUnsupported = -1,
    kIOReturnNotWritable = -2,
    kIOReturnNotReady = -3,
    kIOReturnIOError = -4,
    kIOReturnBadArgument = -5,
    kIOReturnNoMemory = -6,
};
enum IODirection { kIODirectionIn = 1, kIODirectionOut = 2 };
struct IOMemoryDescriptor {
    size_t len = 512;
    IODirection dir = kIODirectionIn;
    size_t getLength() const { return len; }
    IODirection getDirection() const { return dir; }
    void retain() {}
    void release() {}
    size_t writeBytes(uint64_t, const void *, size_t n) { return n; }
    size_t readBytes(uint64_t, void *, size_t n) { return n; }
};
struct IOStorageAttributes {};
struct IOStorageCompletion {
    void *target;
    void (*action)(void *, void *, IOReturn, uint64_t);
    void *parameter;
};
#define OSDeclareDefaultStructors(cls) public: cls() = default; ~cls() override = default;

class IOBlockStorageDevice {
public:
    std::map<std::string, OSObject *> props;
    virtual ~IOBlockStorageDevice() {
        for (auto &kv : props) kv.second->release();
    }
    virtual void free() {}
    bool setProperty(const char *k, OSObject *v) {
        if (!k || !v) return false;
        v->retain();
        auto it = props.find(k);
        if (it != props.end()) it->second->release();
        props[k] = v;
        return true;
    }
    virtual IOReturn doEjectMedia() { return kIOReturnUnsupported; }
    virtual IOReturn doFormatMedia(UInt64) { return kIOReturnNotWritable; }
    virtual UInt32 doGetFormatCapacities(UInt64 *, UInt32) const { return 0; }
    virtual char *getVendorString() { return nullptr; }
    virtual char *getProductString() { return nullptr; }
    virtual char *getRevisionString() { return nullptr; }
    virtual char *getAdditionalDeviceInfoString() { return nullptr; }
    virtual IOReturn reportBlockSize(UInt64 *) { return kIOReturnUnsupported; }
    virtual IOReturn reportMaxValidBlock(UInt64 *) { return kIOReturnUnsupported; }
    virtual IOReturn reportMediaState(bool *, bool *) { return kIOReturnUnsupported; }
    virtual IOReturn reportEjectability(bool *) { return kIOReturnUnsupported; }
    virtual IOReturn reportRemovability(bool *) { return kIOReturnUnsupported; }
    virtual IOReturn reportWriteProtection(bool *) { return kIOReturnUnsupported; }
    virtual IOReturn getWriteCacheState(bool *) { return kIOReturnUnsupported; }
    virtual IOReturn setWriteCacheState(bool) { return kIOReturnUnsupported; }
    virtual IOReturn doSynchronizeCache() { return kIOReturnUnsupported; }
    virtual IOReturn doSynchronize(UInt64, UInt64, IOOptionBits) { return kIOReturnUnsupported; }
    virtual IOReturn doAsyncReadWrite(IOMemoryDescriptor *, UInt64, UInt64,
                                      IOStorageAttributes *, IOStorageCompletion *) { return kIOReturnUnsupported; }
};
""",
}

HARNESS = r"""
#define GK3_SHARED_APFS 1
#include "GaokunNvmeBlock.h"
#include <cassert>
#include <cstdio>

namespace GaokunNvme {
bool sharedMutable(uint64_t, uint64_t, uint64_t) { return false; }
}
const GaokunNvme::Report &GaokunNvmeBlock::reportSnapshot() const {
    static GaokunNvme::Report dummy{};
    return dummy;
}

static std::string strOf(OSDictionary *d, const char *k) {
    auto *obj = d ? d->getObject(k) : nullptr;
    auto *s = dynamic_cast<OSString *>(obj);
    assert(s != nullptr);
    return s->str;
}

int main() {
    const int baseLive = gLiveObjects;
    // 1. Populated Identify strings (model, firmware, serial) + PCI-Express + Solid State
    {
        GaokunNvme::Report r{};
        r.blocks = 1048576ULL;
        r.sector = 512U;
        r.writeEnable = true;
        strlcpy(r.model, "YMTC PC300-512GB-B", sizeof(r.model));
        strlcpy(r.serial, "YM202600012345", sizeof(r.serial));
        strlcpy(r.firmware, "HPS0200", sizeof(r.firmware));

        GaokunNvmeBlock dev;
        assert(dev.configure(r, true));
        assert(strcmp(dev.getVendorString(), "Gaokun3") == 0);
        assert(strcmp(dev.getProductString(), "YMTC PC300-512GB-B") == 0);
        assert(strcmp(dev.getRevisionString(), "HPS0200") == 0);

        auto *proto = dynamic_cast<OSDictionary *>(dev.props[kIOPropertyProtocolCharacteristicsKey]);
        assert(proto != nullptr);
        assert(strOf(proto, kIOPropertyPhysicalInterconnectLocationKey) == "Internal");
        assert(strOf(proto, kIOPropertyPhysicalInterconnectTypeKey) == "PCI-Express");

        auto *dc = dynamic_cast<OSDictionary *>(dev.props[kIOPropertyDeviceCharacteristicsKey]);
        assert(dc != nullptr);
        assert(strOf(dc, kIOPropertyMediumTypeKey) == "Solid State");
        assert(strOf(dc, kIOPropertyVendorNameKey) == "Gaokun3");
        assert(strOf(dc, kIOPropertyProductNameKey) == "YMTC PC300-512GB-B");
        assert(strOf(dc, kIOPropertyProductRevisionLevelKey) == "HPS0200");
        assert(strOf(dc, kIOPropertyProductSerialNumberKey) == "YM202600012345");
        assert(dev.props.find("NVMe SMART Capable") == dev.props.end());
        dev.free();
    }
    assert(gLiveObjects == baseLive);

    // 2. Empty model/firmware/serial on internal NVMe uses safe fallbacks and omits empty Serial Number
    {
        GaokunNvme::Report r{};
        r.blocks = 2048ULL;
        r.sector = 512U;

        GaokunNvmeBlock dev;
        assert(dev.configure(r, true));
        assert(strcmp(dev.getProductString(), "Gaokun3 NVMe") == 0);
        assert(strcmp(dev.getRevisionString(), "1.0") == 0);

        auto *proto = dynamic_cast<OSDictionary *>(dev.props[kIOPropertyProtocolCharacteristicsKey]);
        assert(proto != nullptr);
        assert(strOf(proto, kIOPropertyPhysicalInterconnectLocationKey) == "Internal");
        assert(strOf(proto, kIOPropertyPhysicalInterconnectTypeKey) == "PCI-Express");

        auto *dc = dynamic_cast<OSDictionary *>(dev.props[kIOPropertyDeviceCharacteristicsKey]);
        assert(dc != nullptr);
        assert(strOf(dc, kIOPropertyMediumTypeKey) == "Solid State");
        assert(strOf(dc, kIOPropertyProductNameKey) == "Gaokun3 NVMe");
        assert(strOf(dc, kIOPropertyProductRevisionLevelKey) == "1.0");
        assert(dc->getObject(kIOPropertyProductSerialNumberKey) == nullptr);
        dev.free();
    }
    assert(gLiveObjects == baseLive);

    // 3. USB Shared.raw virtual disk (isInternalNvme=false) with USB model string:
    //    preserves Internal location policy, omits PCI-Express and Solid State/Identify characteristics.
    {
        GaokunNvme::Report r{};
        r.blocks = 75497472ULL;
        r.sector = 512U;
        r.writeEnable = true;
        strlcpy(r.model, "Gaokun3 USB ExFAT (usb0-c0)", sizeof(r.model));
        // Even if firmware/serial buffers were non-empty, non-NVMe devices must not expose them.
        strlcpy(r.serial, "SHOULD_NOT_SHOW", sizeof(r.serial));
        strlcpy(r.firmware, "IGN9999", sizeof(r.firmware));

        GaokunNvmeBlock dev;
        assert(dev.configure(r, false));
        assert(strcmp(dev.getProductString(), "Gaokun3 USB ExFAT (usb0-c0)") == 0);
        assert(strcmp(dev.getRevisionString(), "1.0") == 0);

        auto *proto = dynamic_cast<OSDictionary *>(dev.props[kIOPropertyProtocolCharacteristicsKey]);
        assert(proto != nullptr);
        assert(strOf(proto, kIOPropertyPhysicalInterconnectLocationKey) == "Internal");
        assert(proto->getObject(kIOPropertyPhysicalInterconnectTypeKey) == nullptr);
        assert(dev.props.find(kIOPropertyDeviceCharacteristicsKey) == dev.props.end());
        assert(dev.props.find("NVMe SMART Capable") == dev.props.end());
        dev.free();
    }
    assert(gLiveObjects == baseLive);

    // 4. USB Shared.raw with zero-initialized report (isInternalNvme=false)
    {
        GaokunNvme::Report r{};
        r.blocks = 2048ULL;
        r.sector = 512U;

        GaokunNvmeBlock dev;
        assert(dev.configure(r, false));
        assert(strcmp(dev.getProductString(), "Gaokun3 NVMe") == 0);
        assert(strcmp(dev.getRevisionString(), "1.0") == 0);

        auto *proto = dynamic_cast<OSDictionary *>(dev.props[kIOPropertyProtocolCharacteristicsKey]);
        assert(proto != nullptr);
        assert(strOf(proto, kIOPropertyPhysicalInterconnectLocationKey) == "Internal");
        assert(proto->getObject(kIOPropertyPhysicalInterconnectTypeKey) == nullptr);
        assert(dev.props.find(kIOPropertyDeviceCharacteristicsKey) == dev.props.end());
        dev.free();
    }
    assert(gLiveObjects == baseLive);

    // 5. Real GaokunNvmeBlock::serve() idle SMART poll + permanent fault isolation
    //    (subsequent block I/O still succeeds!) + USB NoopSmartPoller zero-SMART guard.
    {
        struct FakeQueue {
            GaokunNvme::Report &r;
            uint8_t page[512]{};
            unsigned smartCalls = 0u;
            unsigned readCalls = 0u;
            bool failFlush = false;
            const char *flush() { return failFlush ? "stop-test" : nullptr; }
            const char *write(uint64_t, unsigned, const void *) { return nullptr; }
            const char *readImage(uint64_t, uint64_t, const uint8_t **src, unsigned &n) {
                ++readCalls;
                *src = page;
                n = 1u;
                return nullptr;
            }
        };
        struct FaultingSmartPoller {
            GaokunNvmeBlock *dev = nullptr;
            FakeQueue *fq = nullptr;
            IOMemoryDescriptor *desc = nullptr;
            unsigned polls = 0u;
            unsigned sleeps = 0u;
            bool faulted = false;
            bool readCompleted = false;
            IOReturn readStatus = kIOReturnIOError;
            uint64_t readBytesOut = 0ULL;

            static void onReadDone(void *target, void *, IOReturn st, uint64_t bytes) {
                auto *self = static_cast<FaultingSmartPoller *>(target);
                self->readCompleted = true;
                self->readStatus = st;
                self->readBytesOut = bytes;
            }

            bool dueNow() const { return !faulted && polls < 2u; }
            void sleep(IOLock *, void *) {
                ++sleeps;
                bool mediaOnline = false;
                assert(dev->reportMediaState(&mediaOnline, nullptr) == kIOReturnSuccess);
                assert(mediaOnline);
                if (sleeps == 1u) {
                    // After SMART faulted on poll 2, enqueue a real block read: MUST succeed!
                    IOStorageCompletion done{this, &onReadDone, nullptr};
                    assert(dev->doAsyncReadWrite(desc, 0ULL, 1ULL, nullptr, &done) == kIOReturnSuccess);
                } else {
                    // Read completed cleanly; exit serve() cleanly via a synthetic error on LBA 1.
                    assert(readCompleted && readStatus == kIOReturnSuccess && readBytesOut == 512ULL);
                    struct Stopper {
                        static void ignore(void *, void *, IOReturn, uint64_t) {}
                    };
                    desc->len = 512;
                    fq->failFlush = true;
                    IOStorageCompletion stopDone{this, &Stopper::ignore, nullptr};
                    assert(dev->doAsyncReadWrite(desc, 1ULL, 1ULL, nullptr, &stopDone) == kIOReturnSuccess);
                }
            }
            void poll(FakeQueue &q) {
                if (faulted) return;
                ++polls;
                ++q.smartCalls;
                if (polls == 2u) faulted = true; // simulate Timeout permanent fault latch
            }
        };
        struct StopQueue : FakeQueue {
            const char *readImage(uint64_t lba, uint64_t, const uint8_t **src, unsigned &n) {
                if (failFlush && lba == 1ULL) return "test-exit";
                ++readCalls;
                *src = page;
                n = 1u;
                return nullptr;
            }
        };
        GaokunNvme::Report r{};
        r.blocks = 2048ULL;
        r.sector = 512U;
        r.writeEnable = true;
        GaokunNvmeBlock dev;
        assert(dev.configure(r, true));
        StopQueue sq{{r}};
        IOMemoryDescriptor desc{};
        FaultingSmartPoller sp{&dev, &sq, &desc};
        uint32_t reqs = 0u;
        uint64_t rBytes = 0ULL, wBytes = 0ULL;
        const char *exitWhy = dev.serve(sq, reqs, rBytes, wBytes, &sp);
        assert(exitWhy && strcmp(exitWhy, "test-exit") == 0);
        assert(sp.polls == 2u && sq.smartCalls == 2u && sp.faulted);
        assert(sp.readCompleted && sp.readStatus == kIOReturnSuccess && sp.readBytesOut == 512ULL);
        assert(sq.readCalls == 1u && rBytes == 512ULL);
        // USB NoopSmartPoller performs zero SMART polls and never wakes on idle deadline.
        GaokunNvmeBlock::NoopSmartPoller noop{};
        assert(!noop.dueNow());
        noop.poll(sq);
        assert(sq.smartCalls == 2u);
        dev.free();
    }
    assert(gLiveObjects == baseLive);
    puts("PASS GaokunNvmeBlock.h ASan/UBSan SSD/PCIe/Identify + USB isolation properties");
    return 0;
}
"""


class TestNvmeBlockProps(unittest.TestCase):
    def test_nvme_block_properties_under_asan(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            stubs = work / "stubs"
            for rel, body in STUBS.items():
                p = stubs / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(body)
            for name in ("GaokunNvmeSmart.h", "GaokunNvme.h", "GaokunNvmeBlock.h"):
                (stubs / name).write_text((ROOT / "board/gaokun3/native" / name).read_text())
            src = work / "test_nvme_props.cpp"
            src.write_text(HARNESS)
            exe = work / "test_nvme_props"
            subprocess.run(
                [
                    "clang++", "-std=c++17", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    "-I", stubs,
                    src, "-o", exe,
                ],
                check=True,
            )
            subprocess.run([exe], check=True)

    def test_nvme_smart_boot_arg_whitelist(self):
        self.assertIn("gaokun-nvme-smart", package.EXPERIMENTS)
        self.assertNotIn("gaokun-nvme-smart", package.effective(""))
        self.assertEqual(package.effective("gaokun-nvme-smart=0")["gaokun-nvme-smart"], "0")
        self.assertEqual(package.effective("gaokun-nvme-smart=1")["gaokun-nvme-smart"], "1")
        for bad in ("gaokun-nvme-smart=2", "gaokun-nvme-smart=-1", "gaokun-nvme-smart=yes"):
            with self.assertRaises(ValueError):
                package.effective(bad)


if __name__ == "__main__":
    unittest.main()
