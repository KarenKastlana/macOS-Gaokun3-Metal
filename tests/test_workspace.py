# SPDX-License-Identifier: BSD-2-Clause-Patent
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/_lib"))
from paths import clean_generated, deployment_dir


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.old = self.root / ".build/native"
        self.new = self.root / ".local/deploy"

    def test_never_split_existing_deployment(self):
        self.assertEqual(deployment_dir(self.root), self.new)
        self.assertFalse(self.new.exists())
        self.old.mkdir(parents=True)
        (self.old / "mac-update.lock").touch()
        self.assertEqual(deployment_dir(self.root), self.old)
        self.new.mkdir(parents=True)
        (self.new / "installed-slot").touch()
        with self.assertRaisesRegex(ValueError, "conflicting"):
            deployment_dir(self.root)

    def test_clean_keeps_deployment_and_recovery(self):
        keep = [self.old / "installed", self.old / "packages/good/kernel",
                self.new / "journal-before", self.root / ".local/backups/menu",
                self.root / ".build/nm_a690_releases/good/bundle-receipt.json",
                self.root / ".build/26C91/Shared.raw", self.root / ".build/src/Mu_Basecore/local"]
        for path in keep:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"keep")
        build = self.root / ".build/efi"
        build.mkdir()
        (build / "test.o").touch()
        clean_generated(self.root)
        self.assertFalse(build.exists())
        self.assertTrue(all(path.read_bytes() == b"keep" for path in keep))

    def test_clean_preserves_legacy_efi_checkout(self):
        local = self.root / ".build/efi/Mu_Basecore/local"
        local.parent.mkdir(parents=True)
        local.write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "Mu_Basecore"):
            clean_generated(self.root)
        self.assertEqual(local.read_bytes(), b"keep")

    def test_clean_rejects_link(self):
        target = self.root / "private"
        (target / "efi").mkdir(parents=True)
        (self.root / ".build").symlink_to(target)
        with self.assertRaisesRegex(ValueError, "linked"):
            clean_generated(self.root)
        self.assertTrue((target / "efi").is_dir())
