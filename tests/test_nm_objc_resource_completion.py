#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline tests for nm-objc-resource-completion.patch (real GPU use tracking in isComplete)."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEATHER_PATCH = ROOT / "gpu/native/nm-objc-weather.patch"
RES_COMP_PATCH = ROOT / "gpu/native/nm-objc-resource-completion.patch"
PLUGIN_BUILDER = ROOT / "tools/_lib/build_nm_a690_plugin.py"
NM_UPSTREAM = ROOT / ".build/upstream/NativeMetal-latest"


class TestNmObjcResourceCompletion(unittest.TestCase):
    def test_patch_content_and_wiring(self):
        patch_txt = RES_COMP_PATCH.read_text(encoding="utf-8")
        self.assertIn("nm_v2_gpu_use_pending(self, _heap)", patch_txt)
        self.assertIn("nm_v2_gpu_use_wait(self, _heap, st)", patch_txt)
        self.assertIn("tNMV2ActiveSubmitQueue != nullptr", patch_txt)
        self.assertIn("nm_v2_gpu_uses_end(_gpuUsesHeld)", patch_txt)
        builder = PLUGIN_BUILDER.read_text(encoding="utf-8")
        self.assertIn("nm-objc-resource-completion.patch", builder)

    def test_patch_applies_cleanly_after_weather_patch(self):
        src_mm = NM_UPSTREAM / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"
        if not src_mm.is_file():
            self.skipTest("pinned NativeMetal-latest checkout not staged")
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"
            dst.parent.mkdir(parents=True)
            shutil.copyfile(src_mm, dst)
            subprocess.run(["patch", "-p1", "-N", "-i", str(WEATHER_PATCH)], cwd=tmp, check=True, capture_output=True)
            res = subprocess.run(
                ["git", "apply", "--no-index", str(RES_COMP_PATCH)],
                cwd=tmp,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            out = dst.read_text(encoding="utf-8")
            self.assertEqual(out.count("if (nm_v2_gpu_use_pending(self, _heap)) return NO;"), 2)
            self.assertEqual(out.count("nm_v2_gpu_use_wait(self, _heap, st);"), 2)
            self.assertEqual(out.count("nm_v2_gpu_uses_end(_gpuUsesHeld);"), 2)
            self.assertIn("[cb _beginGpuUses];", out)
            self.assertIn("[self _beginGpuUses];", out)


if __name__ == "__main__":
    unittest.main()
