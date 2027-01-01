# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline tests for tools/build_plugin.py M9 defaults and latest-bundle publishing."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_plugin


class BuildPluginWrapperTests(unittest.TestCase):
    @staticmethod
    def fake_m9(work: Path) -> None:
        exe = work / "NativeAdrenoMetal.bundle/Contents/MacOS/NativeAdrenoMetal"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"bin")
        (work / "bundle-receipt.json").write_text('{"backend":"native_adreno690"}')

    def test_arm64e_requires_signed_callback_codegen(self) -> None:
        import build_plugin_cross as cross

        self.assertIn("-fptrauth-calls", cross.ARM64E_ABI_FLAGS)
        self.assertIn("-fptrauth-returns", cross.ARM64E_ABI_FLAGS)
        with mock.patch.object(cross.subprocess, "run") as run:
            run.return_value.stdout = "adrp x1, _cb@PAGE\nadd x1, x1, _cb@PAGEOFF\nb _once"
            with self.assertRaisesRegex(RuntimeError, "did not sign"):
                cross.check_callback_abi("clang", [], "c")
            run.return_value.stdout = "paciza x16\nmov x0, x16\nb _once"
            cross.check_callback_abi("clang++", list(cross.ARM64E_ABI_FLAGS), "c++")

    def test_default_uses_m9_and_cleans_intermediates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_plugin, "_ROOT", Path(tmp)), \
                mock.patch.object(build_plugin._impl, "build_m9", side_effect=self.fake_m9) as build:
            build_plugin.main([])
            pub = Path(tmp) / ".build/nm_a690_plugin"
            build.assert_called_once()
            self.assertFalse(build.call_args.args[0].exists())
            self.assertTrue((pub / "NativeAdrenoMetal.bundle/Contents/MacOS/NativeAdrenoMetal").is_file())
            self.assertTrue((pub / "bundle-receipt.json").is_file())

    def test_custom_workdir_uses_same_m9_without_publication(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_plugin, "_ROOT", Path(tmp)), \
                mock.patch.object(build_plugin._impl, "build_m9", side_effect=self.fake_m9) as build:
            work = Path(tmp) / "separate"
            build_plugin.main(["--work-dir", str(work)])
            build.assert_called_once_with(work.resolve())
            self.assertTrue((work / "bundle-receipt.json").is_file())
            self.assertFalse((Path(tmp) / ".build/nm_a690_plugin").exists())

    def test_unverified_plugin_never_replaces_previous_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_plugin, "_ROOT", Path(tmp)), \
                mock.patch.object(build_plugin._impl, "build_m9"):
            pub = Path(tmp) / ".build/nm_a690_plugin"
            self.fake_m9(pub)
            with self.assertRaises(RuntimeError):
                build_plugin.main([])
            self.assertEqual((pub / "NativeAdrenoMetal.bundle/Contents/MacOS/NativeAdrenoMetal").read_bytes(), b"bin")


if __name__ == "__main__":
    unittest.main()
