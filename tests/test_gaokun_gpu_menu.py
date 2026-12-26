#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the A690 menu without firmware, a kernel build or an APFS image."""

import json
import os
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
import uuid
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/_lib"))

# Load the board tools with a disposable layout so this also runs on a fresh checkout.
with tempfile.TemporaryDirectory() as work:
    layout = Path(work) / "layout.json"
    volumes = {key: str(uuid.uuid4()) for key in ("os", "data", "app", "systemos", "container")}
    layout.write_text(json.dumps(dict(volumes, bytes=4096)))
    with mock.patch.dict(os.environ, GK3_OS="26C62", GK3_APFS_LAYOUT=str(layout)):
        import device_package as package

M8 = next(line for line in (ROOT / "REPRODUCE.md").read_text().splitlines()
          if line.startswith("gk3=1 "))
M9 = M8.replace("gkh=7", "gkh=8")
UBWC = M9 + " gk-ubwc-scan=1 gpu-ttbr=2"


class TestGpuMenu(unittest.TestCase):
    def arguments(self, flags):
        menu = package.menu(single=True, flags=flags)
        args = tomllib.loads(menu.decode())["entry"][0]["args"]
        self.assertLess(len(args.encode()), 1024)
        values = dict(token.partition("=")[::2] for token in args.split())
        self.assertEqual(len(values), len(args.split()))
        return values

    def test_legacy_menus_stay_opt_in(self):
        for flags in ("", M8, M9):
            with self.subTest(flags=flags):
                values = self.arguments(flags)
                self.assertNotIn("gk-ubwc-scan", values)
                self.assertNotIn("gpu-ttbr", values)

    def test_m9_retains_scanout_and_table_mode(self):
        for mode in ("1", "2"):
            flags = UBWC.replace("gpu-ttbr=2", "gpu-ttbr=" + mode)
            values = self.arguments(flags)
            self.assertEqual(values["gpu-ttbr"], mode)
            self.assertEqual(values["gk-ubwc-scan"], "1")
            self.assertEqual(package.effective(package.compact(package.expand(flags))),
                             package.effective(flags))

    def test_invalid_combinations(self):
        for flags in ("gk-ubwc-scan=1", "gpu-ttbr=2", M8 + " gk-ubwc-scan=1",
                      M9 + " gk-ubwc-scan=2", M9 + " gpu-ttbr=3", UBWC + " gk-pt=1",
                      UBWC + " ca-fb-8bit=1", UBWC + " gpu-ttbr=2", UBWC + " gk-ubwc-scan=1",
                      UBWC.replace("gkl=1", "gkl=0")):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                package.options(flags)

    def test_selected_kernel_must_support_both_options(self):
        kernel = mock.Mock()
        package.validate_gpu_options(package.effective(M9), kernel)
        kernel.read_bytes.assert_not_called()
        scan = b"gk-ubwc-scan\0uflips=%u uerr=%u"
        cpu = b"gpu-ttbr\0GKPT mode=1"
        cp = b"gpu-ttbr\0GKPT checkCpSwitch="
        selected = package.effective(UBWC)
        for image in (b"", scan, cp, scan + cpu):
            kernel.read_bytes.return_value = image
            with self.subTest(image=image), self.assertRaises(ValueError):
                package.validate_gpu_options(selected, kernel)
        kernel.read_bytes.return_value = scan + cp
        package.validate_gpu_options(selected, kernel)
        kernel.read_bytes.return_value = scan + cpu
        package.validate_gpu_options(package.effective(M9 + " gpu-ttbr=1"), kernel)


if __name__ == "__main__":
    unittest.main()
