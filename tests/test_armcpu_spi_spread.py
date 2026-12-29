#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline tests for ArmCpu GICv3 peripheral SPI E-cluster spreading (sched Phase 3)."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARMCPU_DIR = ROOT / "board/gaokun3/patches/armcpu"
UPSTREAM_ARMCPU = ROOT / ".build/src/UniXNU/drivers/ArmCpu/ArmCpu.cpp"


class TestArmCpuSpiSpread(unittest.TestCase):
    def test_policy_header_under_asan_and_general_regs_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            harness = work / "spi_spread_host.cpp"
            harness.write_text(r"""
#include "GaokunSpiSpread.h"
#include <cassert>
#include <cstdio>
#include <initializer_list>

using namespace gaokun_spi;

int main() {
    const uint64_t aff[8] = {0x000, 0x100, 0x200, 0x300, 0x400, 0x500, 0x600, 0x700};
    const uint64_t boot = aff[0];

    // 1. Protected lines (PPIs < 32, RSC DRV2 37, software SPI-IPI 1008..1015) ALWAYS stay on cpu0.
    for (uint32_t id : {0u, 27u, 31u, 37u, 1008u, 1009u, 1015u, 1019u}) {
        assert(isProtected(id));
        assert(targetAffinity(id, true, 0xffu, aff, boot) == boot);
    }

    // 2. Opt-out (enabled=false) keeps EVERY SPI on cpu0.
    for (uint32_t id : {165u, 173u, 206u, 261u, 332u, 336u, 337u, 704u, 705u, 712u, 713u, 835u, 842u}) {
        assert(targetAffinity(id, false, 0xffu, aff, boot) == boot);
    }

    // 3. Early boot (only cpu0 online) keeps EVERY SPI on cpu0.
    for (uint32_t id : {165u, 173u, 206u, 261u, 332u, 704u, 835u}) {
        assert(targetAffinity(id, true, 0x01u, aff, boot) == boot);
    }

    // 4. Full 8-core E-cluster online (0x0f): GPU -> cpu1, Interactive -> cpu2, DMA -> cpu3, misc -> cpu0.
    for (uint32_t id : {332u, 336u, 337u, 704u, 705u, 712u, 713u}) {
        assert(targetAffinity(id, true, 0xffu, aff, boot) == 0x100ULL);
    }
    for (uint32_t id : {165u, 261u, 835u, 842u}) {
        assert(targetAffinity(id, true, 0xffu, aff, boot) == 0x200ULL);
    }
    for (uint32_t id : {173u, 206u}) {
        assert(targetAffinity(id, true, 0xffu, aff, boot) == 0x300ULL);
    }
    assert(targetAffinity(99u, true, 0xffu, aff, boot) == boot);

    // 5. 7-core mode (cpu1 offline -> mask 0xfd): GPU falls back to cpu2, never P-cluster!
    for (uint32_t id : {332u, 336u, 704u}) {
        assert(targetAffinity(id, true, 0xfdu, aff, boot) == 0x200ULL);
    }

    // 6. P-cluster only online (mask 0xf1 = cpu0 + cpu4..7): peripheral SPIs NEVER route to P-cores!
    for (uint32_t id : {165u, 173u, 206u, 332u, 704u, 835u}) {
        assert(targetAffinity(id, true, 0xf1u, aff, boot) == boot);
    }

    puts("PASS gaokun_spi_spread_host");
    return 0;
}
""")
            exe = work / "spi_spread_host"
            subprocess.run([
                "clang++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                "-I", ARMCPU_DIR, harness, "-o", exe,
            ], check=True)
            subprocess.run([exe], check=True)
            # Kernel build uses -mgeneral-regs-only.
            subprocess.run([
                "clang++", "-std=c++17", "-O2", "-mgeneral-regs-only",
                "-Wall", "-Wextra", "-Werror", "-fsyntax-only",
                "-I", ARMCPU_DIR, "-x", "c++", "-",
            ], input='#include "GaokunSpiSpread.h"\nint main(){return gaokun_spi::isProtected(1008u);}\n',
               text=True, check=True)

    def test_armcpu_patch_stack_applies_and_preserves_invariants(self):
        patch = ARMCPU_DIR / "spi-spread.patch"
        self.assertTrue(patch.is_file())
        text = patch.read_text()
        self.assertIn("armcpu-spi-spread", text)
        self.assertIn("rebalanceSpisLocked", text)
        self.assertIn("savedRouters", text)
        self.assertIn("kIpiSpiBase", text)
        # Never bypass single-instruction read64/write64 MMIO helpers on GICD_IROUTER.
        self.assertIn("write64 (gDist, 0x6000 + 8 *", text)
        self.assertIn("read64 (gDist, 0x6000 + 8 *", text)
        self.assertIn("if (wasEnabled)", text)

        if not UPSTREAM_ARMCPU.is_file():
            self.skipTest("pinned upstream ArmCpu.cpp not fetched in this offline tree")
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            shutil.copyfile(UPSTREAM_ARMCPU, stage / "ArmCpu.cpp")
            shutil.copyfile(ARMCPU_DIR / "GaokunSpiSpread.h", stage / "GaokunSpiSpread.h")
            for name in ("register-order", "gpu-exclusive", "gaokun-startup", "ordered-online", "cover-masked", "cpu8", "spi-spread"):
                subprocess.run(
                    ["git", "apply", "--no-index", str(ARMCPU_DIR / f"{name}.patch")],
                    cwd=stage, check=True,
                )
            patched = (stage / "ArmCpu.cpp").read_text()
            self.assertIn('#include "GaokunSpiSpread.h"', patched)
            self.assertIn("if (intid != 165)", patched)
            self.assertIn("rebalanceSpisLocked ();", patched)


if __name__ == "__main__":
    unittest.main()
