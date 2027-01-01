# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline tests for the 26C91 local account service."""
from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_kernel
import gaokun_aks as aks
import esp_export
import esp_fat
import identity
import tomllib


class KeychainBuild(unittest.TestCase):
    def build(self, *args):
        with patch.object(sys, "argv", ["build_kernel.py", "--skip-wifi", *args]), \
                patch.object(build_kernel, "_run_lib") as run:
            build_kernel.main()
            return run.call_args_list

    @patch.dict(os.environ, GK3_OS="26C91")
    def test_separate_candidate(self):
        self.assertEqual(self.build(), [call("device.py")])
        self.assertEqual(self.build("--package-only"), [call("device_package.py")])
        self.assertEqual(self.build("--iris-arp-check"), [call("device.py", "--iris-arp-check")])
        self.assertEqual(self.build("--assertions"), [call("device.py", "--assertions")])
        self.assertEqual(self.build("--system-keychain"),
                         [call("device.py", "--system-keychain")])

    def test_reject_incompatible_profiles(self):
        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                self.build("--package-only", "--iris-arp-check")
            for args in (("--package-only",), ("--variant", "spi")):
                with self.assertRaises(SystemExit):
                    self.build("--system-keychain", *args)
            with patch.dict(os.environ, GK3_OS="26C5035r"), self.assertRaises(SystemExit):
                self.build("--system-keychain")

    def test_fail_closed_on_recipe_drift(self):
        with patch.object(aks, "ensure_source") as ensure:
            for build, source in (("", aks.OLD_SOURCE), (aks.OLD_BUILD * 2, aks.OLD_SOURCE),
                                  (aks.OLD_BUILD, ""), (aks.OLD_BUILD, aks.OLD_SOURCE * 2)):
                with self.assertRaises(ValueError):
                    aks.stage_keychain(build + source, None)
            ensure.assert_not_called()

    def test_staged_recipe(self):
        original = aks.OLD_BUILD + "\nsources = [" + aks.OLD_SOURCE + "]\nobjs = [keyevents_late, *input_objects]"
        with tempfile.TemporaryDirectory() as tmp, patch.object(aks, "ensure_source") as ensure, \
                patch.object(aks.subprocess, "check_output", return_value="NativeKeyStoreEvents.cpp\nPianoKeyStore.cpp\n"), \
                patch.object(aks, "_blob", return_value=b"// pinned source\n"):
            out = Path(tmp)
            probe = out / "KeyStoreProbe.cpp"
            probe.write_text("volatile uint32_t native_keyevents_stage;\n// old provider\n"
                             "static void native_keyevents_probe(void) {\n"
                             "    IOService *provider = IOService::getResourceService();\n"
                             "    native_keyevents_static_init();\n}\n")
            code = aks.stage_keychain(original, out)
            ensure.assert_called_once()
            repo, rev = ensure.call_args.args
            self.assertEqual(repo, "lenzhang/UniXNU-xiaomipad8pro")
            self.assertRegex(rev, r"^[0-9a-f]{40}$")
            self.assertNotIn("old provider", probe.read_text())
            self.assertIn("source_corecrypto14_original() == nullptr", probe.read_text())
            self.assertIn("keyevents_late, piano_obj, *input_objects", code)
            self.assertIn("unexpected provider inputs", code)
            compile(code, "bindings.py", "exec")
            pkg = out / "piano-compat/AppleKeyStoreState"
            self.assertIn("native_keyevents_allocate", (pkg / aks.DRIVER).read_text())
            self.assertEqual((pkg / "PianoKeyStore.cpp").read_text(), "// pinned source\n")

    def test_probe_registration_drift_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "KeyStoreProbe.cpp"
            probe.write_text("unrecognized probe")
            with self.assertRaisesRegex(ValueError, "unexpected key store probe"):
                aks.bind_probe(probe)
            self.assertEqual(probe.read_text(), "unrecognized probe")

    def test_account_export_requires_complete_profile(self):
        menu = b'[[entry]]\nargs = "gk3=1"\n'
        active = esp_export.account_menu(menu)
        tokens = tomllib.loads(active.decode())["entry"][0]["args"].split()
        self.assertEqual(tokens, ["gk3=1", "offline-key-events=1", "piano-aks=1"])
        with self.assertRaises(SystemExit):
            esp_export.account_menu(active)
        prop, node = identity.AdtProp, identity.AdtNode
        defaults = node([prop("name", b"defaults\0")], [])
        root = node([prop("name", b"device-tree\0")], [defaults])
        kernel = b"piano-aks\0SoftwareSecureToken\0KeyOperationsAvailable\0"
        with self.assertRaisesRegex(ValueError, "storage declaration"):
            esp_fat.check_account_service(tokens, kernel, identity.serialize_adt(root))
        defaults.set_prop("no-effaceable-storage", (1).to_bytes(4, "little"))
        adt = identity.serialize_adt(root)
        esp_fat.check_account_service(tokens, kernel, adt)
        for args in (tokens[:-1], tokens + ["piano-aks=0"], tokens + ["offline-keystore=1"]):
            with self.assertRaises(ValueError):
                esp_fat.check_account_service(args, kernel, adt)
        with self.assertRaisesRegex(ValueError, "missing account provider"):
            esp_fat.check_account_service(tokens, b"", adt)


if __name__ == "__main__":
    unittest.main()
