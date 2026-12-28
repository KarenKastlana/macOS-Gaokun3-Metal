# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Fresh ESP images only. All writes go to temporary regular files."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/_lib"))
import esp_fat as fat

LAYOUT = dict(esp_serial="AB12CD34", esp_guid="9121466D-E84B-4A12-8A74-68716CFB421A")
LBA = 1048576
MTOOLS = shutil.which("mformat") and shutil.which("mcopy")


class EspFatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name) / "test esp"
        self.output = Path(tmp.name) / "test.img"
        self.loader = self.tree / "EFI/BOOT/BOOTAA64.EFI"
        self.loader.parent.mkdir(parents=True)
        self.loader.write_bytes(bytes(range(256)) * 30)
        self.header = fat.journal.marker(LAYOUT["esp_guid"]).ljust(fat.LOG_BYTES, b"\0")

    def build(self):
        fat.build_image(self.tree, self.output, LAYOUT, LBA)

    def test_never_overwrite(self):
        self.output.write_bytes(b"keep")
        with self.assertRaises(ValueError):
            self.build()
        self.assertEqual(self.output.read_bytes(), b"keep")
        self.output.unlink()
        self.output.symlink_to(self.tree / "missing")
        with self.assertRaises(ValueError):
            self.build()
        self.assertTrue(self.output.is_symlink())

    def test_reject_old_or_mismatched_journal(self):
        for data in (b"", b"?" + self.header[1:], self.header[:-1] + b"!"):
            (self.tree / fat.LOG).write_bytes(data)
            with self.assertRaisesRegex(ValueError, "GK3LOG"):
                self.build()
            self.assertFalse(self.output.exists())

    def test_reject_links_and_invalid_geometry(self):
        for lba in (0, -1, 1 << 32):
            with self.assertRaises(ValueError):
                fat.build_image(self.tree, self.output, LAYOUT, lba)
        (self.tree / "alias").symlink_to(self.loader)
        with self.assertRaises(ValueError):
            self.build()

    @unittest.skipUnless(MTOOLS, "needs mtools")
    def test_mtools_readback_and_fat_copies(self):
        (self.tree / fat.LOG).write_bytes(self.header)
        name = "EFI/UniXNU/Payloads/kernel-d31.macho"
        (self.tree / name).parent.mkdir(parents=True)
        (self.tree / name).write_bytes(b"payload")
        self.build()
        self.assertEqual(self.output.stat().st_size, 1 << 30)
        serial = int(LAYOUT["esp_serial"], 16)
        with self.assertRaisesRegex(ValueError, "BPB"):
            fat._verify_fat(self.output, serial, LBA + 1)
        for rel in (name, fat.LOG, "EFI/BOOT/BOOTAA64.EFI"):
            data = subprocess.check_output(["mcopy", "-i", self.output, "::/" + rel, "-"])
            self.assertEqual(data, (self.tree / rel).read_bytes())
        for copy, error in enumerate(("copies", "chain")):
            with self.output.open("r+b") as f:
                f.seek((32 + 2048 * copy) * 512 + 12)
                f.write(bytes(4))
            with self.assertRaisesRegex(ValueError, error):
                fat._verify_fat(self.output, serial, LBA)

    @unittest.skipUnless(MTOOLS, "needs mtools")
    def test_corrupt_readback_not_published(self):
        verify = fat._verify_fat

        def corrupt(image, *args):
            verify(image, *args)
            with image.open("r+b") as f:
                f.seek((4128 + 8) * 512)  # First byte of the log, cluster 3.
                f.write(b"?")

        with patch.object(fat, "_verify_fat", corrupt), self.assertRaisesRegex(ValueError, "readback"):
            self.build()
        self.assertFalse(self.output.exists())
        self.assertFalse((self.tree / fat.LOG).exists())


if __name__ == "__main__":
    unittest.main()
