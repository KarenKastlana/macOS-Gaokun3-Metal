#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Bound the actual sysctl strings with every optional field enabled."""
import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SYSCTL = (ROOT / "board/gaokun3/native/GaokunBacklightSysctl.c").read_text()


class SnapshotTest(unittest.TestCase):
    def test_counter_budgets(self):
        for key, file in (("pace", "GaokunDesktop.cpp"), ("cadence", "GaokunDesktop.cpp"),
                          ("dcvs", "GaokunDcvs.inc")):
            with self.subTest(snapshot=key):
                driver = (ROOT / "gpu/native" / file).read_text()
                handler = SYSCTL.split(f"static int gaokun_{key}_sysctl ", 1)[1].split("\n}", 1)[0]
                self.assertIn("gaokun_snapshot_out(", handler)
                self.assertNotIn("EAGAIN", handler)
                capacity = int(re.search(r"char text\[(\d+)\]", handler)[1])
                reader = driver.split(f"int gaokun_{key}_read(char *text,", 1)[1].split("\n}", 1)[0]
                parts = re.findall(r'snprintf\([^,]+,[^,]+,\s*((?:"[^"]+"\s*)+),', reader)
                self.assertTrue(parts)
                self.assertEqual(len(parts), reader.count("snprintf("))
                fmt = "".join(ast.literal_eval("(" + p + ")") for p in parts)
                digits = {"%u": 10, "%x": 8, "%llu": 20}
                longest = re.sub(r"%(?:llu|u|x)", lambda m: "9" * digits[m[0]], fmt)
                self.assertNotIn("%", longest, "review the width of the new format specifier")
                self.assertGreaterEqual(capacity, len(longest.encode()) + 1)

    def test_agx_accelerator_publishes_ioclass_and_iogpu_userclient_abi(self):
        desktop = (ROOT / "gpu/native/GaokunDesktop.cpp").read_text()
        self.assertIn('!acc->setProperty("IOClass","AGXAccelerator")', desktop)
        self.assertIn('OSKextLoadKextWithIdentifier("com.apple.iokit.IOGPUFamily")', desktop)
        self.assertIn('ucBase->getClassSize()!=304 || native_adreno_userclient_base_size()!=304', desktop)
        # Preserve PR #73 zero-fabrication rule: never synthesize unmeasured Apple-only keys.
        self.assertNotIn("Renderer Utilization %", desktop)
        self.assertNotIn("Tiler Utilization %", desktop)
        self.assertNotIn("gpu-core-count", desktop)

        abi = (ROOT / "tools/_lib/device_abi.py").read_text()
        self.assertIn("__ZN21IOGPUDeviceUserClient10gMetaClassE", abi)
        self.assertIn("__ZN21IOGPUDeviceUserClientC2EPK11OSMetaClass", abi)
        self.assertIn("__ZN21IOGPUDeviceUserClientD2Ev", abi)


if __name__ == "__main__":
    unittest.main()
