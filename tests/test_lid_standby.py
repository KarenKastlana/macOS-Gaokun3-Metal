#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline contract tests for GaokunBacklight display blanking and EC clamshell standby."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/_lib"))
import board_drivers


class TestLidStandby(unittest.TestCase):
    def test_backlight_and_battery_patches_apply_cleanly_to_pinned_r35(self):
        if not (board_drivers.R35 / ".git").exists():
            self.skipTest("pinned Gaokun3-UniXNU checkout not fetched in this offline tree")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            board_drivers.prepare(out)
            bl = (out / "GaokunBacklight.cpp").read_text()
            ec = (out / "GaokunEcBattery.cpp").read_text()
            self.assertIn('#include "GaokunLidStandby.h"', bl)
            self.assertIn("0x80150053U", bl)
            self.assertIn("0x80152453U", bl)
            self.assertIn("gaokun_backlight_set_lid", bl)
            self.assertIn("gaokun_bl_is_off", bl)
            self.assertNotIn("NativeSandboxGrant", bl)
            self.assertNotIn("inject_power_tap", bl)

            self.assertIn('#include "GaokunLidStandby.h"', ec)
            self.assertIn("receivePowerNotification", ec)
            self.assertIn("kIOPMClamshellClosed", ec)
            self.assertIn("kIOPMClamshellOpened", ec)
            self.assertIn("gaokun_backlight_set_lid", ec)
            self.assertIn("gaokun_ec_is_lid_closed", ec)
            self.assertNotIn("inject_power_tap", ec)
            self.assertNotIn("NativeSandboxGrant", ec)


if __name__ == "__main__":
    unittest.main()
