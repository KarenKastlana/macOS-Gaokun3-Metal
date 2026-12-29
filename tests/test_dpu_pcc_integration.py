#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""End-to-end ASan/UBSan integration tests for GaokunDpuPcc.cpp and hw-color.patch."""

from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TestDpuPccIntegration(unittest.TestCase):
    def test_hw_color_patch_and_scaled_gop_apply_cleanly(self):
        """Verify hw-color.patch applies cleanly in the full GopFramebuffer patch chain."""
        gop_src = ROOT / ".build/src/UniXNU/drivers/GopFramebuffer"
        if not gop_src.is_dir():
            self.skipTest("GopFramebuffer upstream source not cached")
        disp = ROOT / "board/gaokun3/display"
        with tempfile.TemporaryDirectory() as td:
            stage = Path(td) / "GopFramebuffer"
            shutil.copytree(gop_src, stage, ignore=shutil.ignore_patterns(".git", "__pycache__"))
            for p in (
                "scale.patch",
                "landscape.patch",
                "producer-fence.patch",
                "hw-color.patch",
                "parallel-present.patch",
                "gpu-fence.patch",
                "frame-trace.patch",
                "interrupt-wake.patch",
                "live-rotate.patch",
                "swap-dispatch.patch",
            ):
                subprocess.run(["git", "apply", "--no-index", str(disp / p)], cwd=stage, check=True)
            patched = (stage / "NativeLegacyDisplay.cpp").read_text()
            self.assertIn("gaokun_dpu_set_color_matrix", patched)
            self.assertIn("legacyHwColorEnabled()?gaokun_dpu_set_color_matrix(matrix,function,index):kIOReturnUnsupported", patched)

    def test_real_gaokun_dpu_pcc_cpp_modes_0_1_2_under_asan(self):
        """Compile real GaokunDpuPcc.cpp under ASan/UBSan and verify:
          - gk-pcc=0 (default): zero MMIO maps, zero writes, returns kIOReturnSuccess.
          - gk-pcc=2 (read-only probe): maps strictly kIOMapReadOnly, 0 MMIO writes,
            publishes CTL/DSPP/PCC topology + SwapMatrix telemetry in GaokunDpuPcc.
          - gk-pcc=1 (active): programs DSPP_0/1 PCC v4 S3.15 + CTL_DSPP_0/1_FLUSH +
            CTL_FLUSH BIT(29), deduplicates identical calls, restores UEFI PCC on nullptr,
            and handles BIT(29) timeout without writing PCC regs.
        """
        stubs = {
            "IOKit/IOLib.h": r"""#pragma once
#include <stdint.h>
using IOReturn = int;
using IOOptionBits = uint32_t;
enum {
    kIOReturnSuccess = 0,
    kIOReturnIOError = -536870212,
    kIOReturnBadArgument = -536870206,
    kIOReturnUnsupported = -536870201,
    kIOReturnNotReady = -536870184,
    kIOReturnTimeout = -536870186,
};
inline void IOLog(const char *, ...) {}
void IOSleep(unsigned ms);
""",
            "IOKit/IOLocks.h": r"""#pragma once
struct IOLock { int held = 0; };
inline IOLock *IOLockAlloc(void) { return new IOLock{}; }
inline void IOLockLock(IOLock *l) { ++l->held; }
inline void IOLockUnlock(IOLock *l) { --l->held; }
""",
            "IOKit/IODeviceMemory.h": r"""#pragma once
#include <stdint.h>
#include <IOKit/IOLib.h>
enum {
    kIOMapAnywhere = 0x00000001U,
    kIOMapInhibitCache = 0x00000400U,
    kIOMapCacheMask = 0x00000700U,
    kIOMapReadOnly = 0x00001000U,
};
class IOMemoryMap {
    uintptr_t va_;
    uint64_t pa_;
    uint64_t len_;
    IOOptionBits opts_;
public:
    IOMemoryMap(uintptr_t va, uint64_t pa, uint64_t len, IOOptionBits opts)
        : va_(va), pa_(pa), len_(len), opts_(opts) {}
    uintptr_t getVirtualAddress() const { return va_; }
    uint64_t getPhysicalAddress() const { return pa_; }
    uint64_t getLength() const { return len_; }
    IOOptionBits getMapOptions() const { return opts_; }
    void release() { delete this; }
};
class IODeviceMemory {
    uint64_t pa_;
    uint64_t len_;
public:
    IODeviceMemory(uint64_t pa, uint64_t len) : pa_(pa), len_(len) {}
    static IODeviceMemory *withRange(uint64_t pa, uint64_t len) { return new IODeviceMemory(pa, len); }
    IOMemoryMap *map(IOOptionBits opts);
    void release() { delete this; }
};
""",
            "libkern/c++/OSString.h": r"""#pragma once
#include <string>
class OSString {
    std::string s_;
public:
    explicit OSString(const char *s) : s_(s ? s : "") {}
    static OSString *withCString(const char *s) { return new OSString(s); }
    const char *getCStringNoCopy() const { return s_.c_str(); }
    void release() { delete this; }
};
""",
            "IOKit/IOService.h": r"""#pragma once
#include <libkern/c++/OSString.h>
class IOService {
public:
    static IOService *getPlatform();
    bool setProperty(const char *key, OSString *val);
};
""",
            "IOKit/IOPlatformExpert.h": "#pragma once\n#include <IOKit/IOService.h>\n",
            "pexpert/pexpert.h": r"""#pragma once
#include <stdbool.h>
extern "C" bool PE_parse_boot_argn(const char *arg, void *out, int len);
""",
            "sys/systm.h": "#pragma once\n#include <stdio.h>\n#include <string.h>\n",
        }

        harness = r"""
#include <algorithm>
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <string>
#include <vector>

#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOService.h>
#include "GaokunDpuPcc.h"

extern "C" {
void gaokun_dpu_pcc_start(void);
IOReturn gaokun_dpu_set_color_matrix(const void *matrix, uint32_t function, uint32_t index);
}

using namespace gaokun::dpu_pcc;

static uint32_t gBootPccMode = 0U;
static std::vector<uint32_t> gMdssMem(kMdss0Len / 4U, 0U);
static std::vector<uint32_t> gDpuMem(kDpu0PccLen / 4U, 0U);
static unsigned gMapCalls = 0U;
static unsigned gRwMapCalls = 0U;
static unsigned gRoMapCalls = 0U;
static unsigned gSleeps = 0U;
static bool gAutoClearSubFlush = true;
static bool gResidentBit29 = false;
static std::string gPropVal;
static IOService gPlat{};

IOService *IOService::getPlatform() { return &gPlat; }
bool IOService::setProperty(const char *key, OSString *val) {
    if (key && !strcmp(key, "GaokunDpuPcc") && val)
        gPropVal = val->getCStringNoCopy();
    return true;
}

extern "C" bool PE_parse_boot_argn(const char *arg, void *out, int len) {
    if (!strcmp(arg, "gk-pcc") && out && len >= 4) {
        *static_cast<uint32_t *>(out) = gBootPccMode;
        return true;
    }
    return false;
}

IOMemoryMap *IODeviceMemory::map(IOOptionBits opts) {
    ++gMapCalls;
    if (opts & kIOMapReadOnly) ++gRoMapCalls;
    else ++gRwMapCalls;
    if (pa_ == kMdss0Base && len_ == kMdss0Len)
        return new IOMemoryMap(reinterpret_cast<uintptr_t>(gMdssMem.data()), pa_, len_, opts);
    if (pa_ == kDpu0Base && len_ == kDpu0PccLen)
        return new IOMemoryMap(reinterpret_cast<uintptr_t>(gDpuMem.data()), pa_, len_, opts);
    return nullptr;
}

void IOSleep(unsigned ms) {
    gSleeps += ms;
    if (gAutoClearSubFlush) {
        gDpuMem[ctlDsppFlushReg(0U) / 4U] &= ~kDsppFlushPccBit;
        gDpuMem[ctlDsppFlushReg(1U) / 4U] &= ~kDsppFlushPccBit;
        if (!gResidentBit29)
            gDpuMem[(kCtl0Base + kCtlFlushOff) / 4U] &= ~kCtlFlushDsppBit;
    }
}

static void initFakeDpu() {
    std::fill(gMdssMem.begin(), gMdssMem.end(), 0U);
    std::fill(gDpuMem.begin(), gDpuMem.end(), 0U);
    gMdssMem[0] = 0x80000000U;
    gDpuMem[(kCtl0Base + kCtlIntfActiveOff) / 4U] = kExpectedIntfActive;
    gDpuMem[(kCtl0Base + kCtlDscActiveOff) / 4U]  = kExpectedDscActive;
    gDpuMem[(kCtl0Base + kCtlFetchPipeOff) / 4U]  = kExpectedFetchPipe;
    gDpuMem[(kCtl0Base + kCtlLayer0Off) / 4U]     = 0x00000001U;
    gDpuMem[(kCtl0Base + kCtlLayer1Off) / 4U]     = 0x00000002U;
}

int main(int argc, char **argv) {
    initFakeDpu();
    assert(argc == 2);
    const std::string mode = argv[1];

    SwapMatrix warm{};
    warm.transform.q[0] = kQ32One;
    warm.transform.q[4] = (kQ32One * 3) / 4;
    warm.transform.q[8] = kQ32One / 2;

    if (mode == "0") {
        gBootPccMode = 0U;
        gaokun_dpu_pcc_start();
        assert(gMapCalls == 0U && gPropVal.empty());
        assert(gaokun_dpu_set_color_matrix(&warm, 0U, 0U) == kIOReturnSuccess);
        assert(gDpuMem[dsppPccBase(0U) / 4U] == 0U);
        puts("PASS GaokunDpuPcc.cpp gk-pcc=0 disabled zero-MMIO (ASan/UBSan)");
        return 0;
    }

    if (mode == "2") {
        gBootPccMode = 2U;
        gDpuMem[(kCtl0Base + kCtlFlushOff) / 4U] = kCtlFlushDsppBit; // simulate UEFI bit 29
        const auto snapshotBefore = gDpuMem;
        gaokun_dpu_pcc_start();
        assert(gMapCalls == 2U && gRoMapCalls == 2U && gRwMapCalls == 0U);
        assert(gPropVal.find("m=2 ok=1 hw=80000000 ctl=6/3/30000 l=1/2 fl=20000000") != std::string::npos);
        assert(gaokun_dpu_set_color_matrix(&warm, 1U, 2U) == kIOReturnSuccess);
        assert(gDpuMem == snapshotBefore); // strictly ZERO writes!
        assert(gPropVal.find("c=1 u=0 flsh=0") != std::string::npos);
        assert(gPropVal.find("fn=1 idx=2 diag=8000/6000/4000 off=0") != std::string::npos);
        puts("PASS GaokunDpuPcc.cpp gk-pcc=2 read-only kIOMapReadOnly probe (ASan/UBSan)");
        return 0;
    }

    if (mode == "1") {
        gBootPccMode = 1U;
        // Simulate real gaokun3 UEFI: resident BIT(29) in CTL_FLUSH + factory diagonal with PCC_OP=0
        gResidentBit29 = true;
        gDpuMem[(kCtl0Base + kCtlFlushOff) / 4U] = kCtlFlushDsppBit;
        gDpuMem[(dsppPccBase(0U) + 0x10U) / 4U] = 0x08000U;
        gDpuMem[(dsppPccBase(1U) + 0x10U) / 4U] = 0x08000U;
        gaokun_dpu_pcc_start();
        assert(gMapCalls == 2U && gRoMapCalls == 1U && gRwMapCalls == 1U);
        assert(gPropVal.find("m=1 ok=1") != std::string::npos);

        // Apply Night Shift warm matrix with resident BIT(29): must succeed cleanly!
        assert(gaokun_dpu_set_color_matrix(&warm, 0U, 0U) == kIOReturnSuccess);
        assert(gDpuMem[dsppPccBase(0U) / 4U] == 1U && gDpuMem[dsppPccBase(1U) / 4U] == 1U);
        assert(gDpuMem[(dsppPccBase(0U) + 0x20U) / 4U] == 0x06000U);
        assert(gDpuMem[(dsppPccBase(1U) + 0x30U) / 4U] == 0x04000U);
        assert(gPropVal.find("act=1 flt=0 b29=1 c=1 u=0 flsh=1") != std::string::npos);
        assert(gPropVal.find("diag=8000/6000/4000 off=0") != std::string::npos); // no truncation!

        // Duplicate warm matrix is a zero-sleep NoOp
        const unsigned sleepsBefore = gSleeps;
        assert(gaokun_dpu_set_color_matrix(&warm, 0U, 0U) == kIOReturnSuccess);
        assert(gSleeps == sleepsBefore);

        // Reset via nullptr restores UEFI bypass (PCC_OP=0, R_R=0x8000)
        assert(gaokun_dpu_set_color_matrix(nullptr, 0U, 0U) == kIOReturnSuccess);
        assert(gDpuMem[dsppPccBase(0U) / 4U] == 0U && gDpuMem[dsppPccBase(1U) / 4U] == 0U);
        assert(gDpuMem[(dsppPccBase(0U) + 0x10U) / 4U] == 0x08000U);
        assert(gPropVal.find("act=0 flt=0 b29=1 c=3 u=1 flsh=2") != std::string::npos);

        // Sticky PCC sub-flush: ALWAYS returns kIOReturnSuccess (no WindowServer 18ms retry storm!),
        // writes 0 PCC regs, and after 2 faults latches flt=1 so subsequent calls sleep 0 ms!
        gAutoClearSubFlush = false;
        gDpuMem[ctlDsppFlushReg(0U) / 4U] = kDsppFlushPccBit;
        assert(gaokun_dpu_set_color_matrix(&warm, 0U, 0U) == kIOReturnSuccess);
        assert(gDpuMem[dsppPccBase(0U) / 4U] == 0U);
        assert(gPropVal.find("flt=0") != std::string::npos && gPropVal.find("to=1") != std::string::npos);
        assert(gaokun_dpu_set_color_matrix(&warm, 0U, 0U) == kIOReturnSuccess);
        assert(gPropVal.find("flt=1") != std::string::npos && gPropVal.find("to=2") != std::string::npos);
        const unsigned sleepsLatched = gSleeps;
        assert(gaokun_dpu_set_color_matrix(&warm, 0U, 0U) == kIOReturnSuccess);
        assert(gSleeps == sleepsLatched); // O(1) non-blocking once fault-latched!

        puts("PASS GaokunDpuPcc.cpp gk-pcc=1 resident-BIT29, restore, fault-latch & non-blocking kIOReturnSuccess (ASan/UBSan)");
        return 0;
    }

    return 2;
}
"""
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            stubs_dir = work / "stubs"
            for rel, text in stubs.items():
                p = stubs_dir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text)
            src = work / "dpu_pcc_integration_host.cpp"
            exe = work / "dpu_pcc_integration_host"
            src.write_text(harness)
            subprocess.run([
                "clang++", "-std=c++17", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                "-Wno-unused-parameter",
                "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                "-I", stubs_dir,
                "-I", ROOT / "board/gaokun3/native",
                src,
                ROOT / "board/gaokun3/native/GaokunDpuPcc.cpp",
                "-o", exe,
            ], check=True)
            for mode in ("0", "2", "1"):
                subprocess.run([exe, mode], check=True)

    def test_device_package_whitelists_gk_pcc_modes(self):
        import sys
        sys.path.insert(0, str(ROOT / "tools/_lib"))
        import device_package as dp

        for v in ("0", "1", "2"):
            sel = dp.effective(f"gk-pcc={v}")
            self.assertEqual(sel.get("gk-pcc"), v)
        for bad in ("gk-pcc=3", "gk-pcc=-1", "gk-pcc=01", "gk-pcc=abc", "gk-pcc=1 gk-pcc=2"):
            with self.assertRaises(ValueError, msg=f"expected rejection for {bad}"):
                dp.effective(bad)


if __name__ == "__main__":
    unittest.main()
