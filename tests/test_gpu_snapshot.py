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


if __name__ == "__main__":
    unittest.main()
