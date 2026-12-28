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
    def _fake_impl(self, seen: list[list[str]]) -> None:
        seen.append(list(sys.argv[1:]))
        if "--work-dir" in sys.argv:
            work = Path(sys.argv[sys.argv.index("--work-dir") + 1])
            (work / "NativeAdrenoMetal.bundle/Contents/MacOS").mkdir(parents=True, exist_ok=True)
            (work / "NativeAdrenoMetal.bundle/Contents/MacOS/NativeAdrenoMetal").write_bytes(b"bin")
            (work / "bundle-receipt.json").write_text('{"backend":"native_adreno690"}\n')

    def test_default_uses_m9_and_publishes_latest(self) -> None:
        seen: list[list[str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(build_plugin, "_ROOT", root), \
                 mock.patch.object(build_plugin._impl, "main", side_effect=lambda: self._fake_impl(seen)):
                build_plugin.main([])
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0][:3], list(build_plugin.DEFAULT_M9_ARGS))
            self.assertIn("--work-dir", seen[0])
            pub = root / ".build/nm_a690_plugin"
            self.assertTrue((pub / "NativeAdrenoMetal.bundle/Contents/MacOS/NativeAdrenoMetal").is_file())
            self.assertTrue((pub / "bundle-receipt.json").is_file())

    def test_explicit_flags_without_workdir_still_publish(self) -> None:
        seen: list[list[str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(build_plugin, "_ROOT", root), \
                 mock.patch.object(build_plugin._impl, "main", side_effect=lambda: self._fake_impl(seen)):
                build_plugin.main(["--ws-gmem", "--ws-capture-fix", "--sync-video-planes"])
            pub = root / ".build/nm_a690_plugin"
            self.assertTrue((pub / "bundle-receipt.json").is_file())

    def test_explicit_workdir_keeps_isolated_without_overwriting_latest(self) -> None:
        seen: list[list[str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            custom = root / "isolated"
            with mock.patch.object(build_plugin, "_ROOT", root), \
                 mock.patch.object(build_plugin._impl, "main", side_effect=lambda: self._fake_impl(seen)):
                build_plugin.main(["--ws-gmem", "--work-dir", str(custom)])
            self.assertTrue((custom / "bundle-receipt.json").is_file())
            self.assertFalse((root / ".build/nm_a690_plugin/bundle-receipt.json").exists())

    def test_help_passes_through_without_adding_workdir(self) -> None:
        seen: list[list[str]] = []
        with mock.patch.object(build_plugin._impl, "main", side_effect=lambda: seen.append(list(sys.argv[1:]))):
            build_plugin.main(["--help"])
        self.assertEqual(seen, [["--help"]])


if __name__ == "__main__":
    unittest.main()
