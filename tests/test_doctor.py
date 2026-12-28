# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline preflight tests with tiny synthetic inputs. No downloads or mounts."""

import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import doctor


class Doctor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pins = {"ipsw": {"filename": "test.ipsw", "bytes": 1},
                     "kernelcache": {"member": "kernelcache"},
                     "volumes": {"os": {"member": "os.dmg.aea", "plaintext_bytes": 4}}}

    def test_build_versions(self):
        self.assertEqual(doctor.version("Glslang Version: 11:16.6.0", "12.2"), "16.6.0")
        for version, minimum in (("bison 2.3", "3.7"), ("cmake 3.19.5", "3.19.6"),
                                 ("1.8.1", "1.8.2"), ("Glslang Version: 11:12.1.0", "12.2")):
            with self.assertRaises(ValueError):
                doctor.version(version, minimum)

    def test_project_rust_no_rustup_execution(self):
        base = self.root / "toolchains/1.98.0-aarch64-apple-darwin"
        with patch.dict(os.environ, RUSTUP_HOME=str(self.root)), patch.object(
                doctor.subprocess, "check_output", side_effect=AssertionError):
            for name in ("bin/rustc", "bin/cargo", "lib/rustlib/src/rust/library/core/src/lib.rs"):
                with self.assertRaisesRegex(ValueError, "make rust"):
                    doctor.rust()
                path = base / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            self.assertIn("rust-src", doctor.rust())

    def test_bootstrap_repairs_only_a_missing_toolchain_and_rechecks_it(self):
        base = self.root / "toolchains/1.98.0-aarch64-apple-darwin"
        with patch.dict(os.environ, RUSTUP_HOME=str(self.root)), patch.object(doctor, "install_rust") as install:
            with self.assertRaises(ValueError):
                doctor.rust()
            install.assert_not_called()
            with self.assertRaises(ValueError):
                doctor.rust(bootstrap=True)
            install.assert_called_once_with()
            for rel in ("bin/rustc", "bin/cargo", "lib/rustlib/src/rust/library/core/src/lib.rs"):
                path = base / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            self.assertIn("rust-src", doctor.rust(bootstrap=True))
            install.assert_called_once_with()

    def test_ipsw_and_cdn_fallback(self):
        path = self.root / "ipsw/test.ipsw"
        with patch.object(doctor, "BUILD", self.root):
            self.assertIn("Apple", doctor.ipsw(self.pins, ""))
            self.assertIn("not probed", doctor.ipsw(self.pins, "https://example.invalid/"))
            with self.assertRaisesRegex(ValueError, "missing local"):
                doctor.ipsw(self.pins, str(path))
            path.parent.mkdir()
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("BuildManifest.plist", b"")
                archive.writestr("kernelcache", b"")
            with self.assertRaisesRegex(ValueError, "size"):
                doctor.ipsw(self.pins, "")
            self.pins["ipsw"]["bytes"] = path.stat().st_size
            with self.assertRaisesRegex(ValueError, "os.dmg.aea"):
                doctor.ipsw(self.pins, "")
            with zipfile.ZipFile(path, "a") as archive:
                archive.writestr("os.dmg.aea", b"")
            self.pins["ipsw"]["bytes"] = path.stat().st_size
            self.assertIn("ZIP", doctor.ipsw(self.pins, ""))

    def test_plaintext_dmgs(self):
        (self.root / "os.dmg.aea").write_bytes(b"test")
        with self.assertRaisesRegex(ValueError, "os.dmg"):
            doctor.dmgs(self.pins, self.root)
        (self.root / "os.dmg").write_bytes(b"test")
        doctor.dmgs(self.pins, self.root)

    def test_apfs_binding(self):
        layout = {key: str(uuid.uuid4()) for key in ("os", "data", "app", "systemos", "container")}
        layout["bytes"] = 4096
        layout["build"] = doctor.release.BUILD
        path = self.root / "custom.json"
        path.write_text(json.dumps(layout))
        with self.assertRaisesRegex(ValueError, "store_guid"):
            doctor.target_store(path)
        layout["store_guid"] = str(uuid.uuid4())
        path.write_text(json.dumps(layout))
        with self.assertRaisesRegex(ValueError, "esp_guid"):
            doctor.target_store(path)
        layout["esp_guid"] = str(uuid.uuid4())
        layout["esp_serial"] = "a000001a"
        path.write_text(json.dumps(layout))
        block = bytearray(4096)
        struct.pack_into("<4sIQ", block, 32, b"NXSB", 4096, 1)
        block[72:88] = uuid.UUID(layout["container"]).bytes
        image = self.root / "Shared.raw"
        image.write_bytes(block)
        doctor.target_store(path)
        block[75] ^= 1
        image.write_bytes(block)
        with self.assertRaisesRegex(ValueError, "header"):
            doctor.target_store(path)
        image.write_bytes(block[:2048])
        with self.assertRaisesRegex(ValueError, "size"):
            doctor.target_store(path)


if __name__ == "__main__":
    unittest.main()
