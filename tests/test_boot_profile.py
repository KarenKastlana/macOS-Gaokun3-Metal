# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check the generated EFI command line against the corresponding kernel."""
from pathlib import Path
import sys
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import esp_export
import boot_profile
import device_package
import esp_fat


class BootProfileTests(unittest.TestCase):
    def setUp(self):
        flags = " ".join((ROOT / "board/gaokun3/daily.flags").read_text().split())
        self.full = device_package.menu(single=True, flags=flags)
        self.kernel = boot_profile.DEFAULTS.encode() + b"\0"

    def test_legacy_kernel_and_explicit_override(self):
        for image in (b"", self.kernel[:-1]):
            self.assertEqual(boot_profile.compact_entry(self.full, image), self.full)
        old = self.full.replace(b"gk3=1", b"gk3=0")
        self.assertEqual(boot_profile.compact_entry(old, self.kernel), old)
        alt = self.full.replace(b"fb-half=2", b"fb-half=1")
        self.assertIn(b"fb-half=1", boot_profile.compact_entry(alt, self.kernel))

    def test_daily_effective_arguments(self):
        short = boot_profile.compact_entry(self.full, self.kernel)
        args = lambda b: tomllib.loads(b.decode())["entry"][0]["args"].split()
        defaults = boot_profile.DEFAULTS.split()
        self.assertEqual(len({x.split("=")[0] for x in defaults}), len(defaults))
        self.assertIn(boot_profile.DEFAULTS, boot_profile.kernel_patch())
        self.assertFalse(set(args(short)) & set(defaults))
        self.assertEqual(set(args(short)) | set(defaults), set(args(self.full)))
        self.assertLess(len(esp_fat.boot_entry(esp_export.speaker_menu(short))["args"]), 512)

    def test_final_menu_includes_handoff_budget(self):
        menu = esp_export.speaker_menu(self.full)
        args = esp_fat.boot_entry(menu)["args"].encode()
        for size in (921, 922, 929):
            trial = menu.replace(args, args.ljust(size))
            if size == 921:
                self.assertTrue(esp_fat.boot_entry(trial))
            else:
                with self.assertRaisesRegex(ValueError, "935"):
                    esp_fat.boot_entry(trial)


if __name__ == "__main__":
    unittest.main()
