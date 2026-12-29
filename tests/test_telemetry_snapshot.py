#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Bound hw.gaokun.telemetry sysctl buffer capacity and verify BSD build wiring."""
import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SYSCTL = (ROOT / "board/gaokun3/native/GaokunTelemetrySysctl.c").read_text()
PROTO = (ROOT / "board/gaokun3/native/GaokunAppleSmcProto.h").read_text()
SMC = (ROOT / "board/gaokun3/native/GaokunAppleSmc.cpp").read_text()
KERNEL_BOARD = (ROOT / "tools/_lib/kernel_board.py").read_text()
DEVICE = (ROOT / "tools/_lib/device.py").read_text()


class TelemetrySnapshotTest(unittest.TestCase):
    def test_sysctl_buffer_budget(self):
        self.assertIn("SYSCTL_NODE(_hw, OID_AUTO, gaokun,", SYSCTL)
        self.assertIn("SYSCTL_PROC(_hw_gaokun, OID_AUTO, telemetry,", SYSCTL)

        handler = SYSCTL.split("static int gaokun_telemetry_sysctl ", 1)[1].split("\n}", 1)[0]
        self.assertIn("gaokun_snapshot_out(", handler)
        self.assertNotIn("EAGAIN", handler)
        capacity = int(re.search(r"char text\[(\d+)\]", handler)[1])

        reader = PROTO.split("inline int formatTelemetrySnapshot(", 1)[1].split("\n}", 1)[0]
        parts = re.findall(r'snprintf\([^,]+,[^,]+,\s*((?:"[^"]+"\s*)+),', reader)
        self.assertEqual(len(parts), 1)
        self.assertEqual(len(parts), reader.count("snprintf("))
        fmt = ast.literal_eval("(" + parts[0] + ")")
        digits = {"%u": 10, "%d": 11, "%x": 8, "%llu": 20}
        longest = re.sub(r"%(?:llu|u|d|x)", lambda m: "9" * digits[m[0]], fmt)
        self.assertNotIn("%", longest, "review the width of the new format specifier")
        self.assertGreaterEqual(capacity, len(longest.encode()) + 1)

    def test_bsd_compile_and_link_wiring(self):
        self.assertIn("GaokunTelemetrySysctl.c", KERNEL_BOARD)
        self.assertIn('compile_obj(SOURCE / "GaokunTelemetrySysctl.c")', DEVICE)
        self.assertIn("gaokun_telemetry_sysctl_anchor()", SMC)
        self.assertIn("gaokun_telemetry_read(", SMC)


if __name__ == "__main__":
    unittest.main()
