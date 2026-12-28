#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Unit tests for build.env resolution, precedence, and validation."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/_lib"))

import build_config


class TestBuildConfig(unittest.TestCase):
    def test_repo_build_env_and_adsp_firmware(self) -> None:
        cfg = build_config.load_config(root=ROOT, env={})
        self.assertEqual(cfg["IMAGE_SIZE_GIB"], "64")
        self.assertEqual(cfg["IMAGE_USERNAME"], "gaokun")
        self.assertEqual(cfg["IMAGE_NO_USER"], "false")
        self.assertEqual(cfg["IMAGE_DEFAULT_PASSWORD"], "0000")
        self.assertEqual(cfg["IMAGE_PORTABLE_GPT"], "true")
        self.assertEqual(cfg["IMAGE_OUTPUT_MODE"], "efi-only")
        self.assertTrue(cfg["TCBLAUNCH_URL"].startswith("https://"))

        # Built-in ADSP firmware must match pins/sources.lock.toml.
        adsp_pin = tomllib.loads((ROOT / "pins/sources.lock.toml").read_text())["adsp"]["firmware"]
        fw = ROOT / "firmware/qcadsp8280.mbn"
        self.assertTrue(fw.is_file(), "firmware/qcadsp8280.mbn must be present in repo")
        self.assertEqual(fw.stat().st_size, 12950508)
        self.assertEqual(hashlib.sha256(fw.read_bytes()).hexdigest(), adsp_pin["sha256"])

    def test_precedence_and_inherit_passthrough(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "build.env").write_text((ROOT / "build.env").read_text(), encoding="utf-8")
            (root / "build.local.env").write_text(
                'IMAGE_SIZE_GIB=96\nIMAGE_USERNAME="localuser"\nIMAGE_NO_USER=true\n',
                encoding="utf-8",
            )
            cfg = build_config.load_config(
                root=root,
                env={"IMAGE_SIZE_GIB": "128", "IMAGE_REAL_NAME": "Env User"},
                overrides={
                    "IMAGE_SIZE_GIB": "",          # blank inherits env (128)
                    "IMAGE_USERNAME": "dispatchu", # explicit override beats build.local.env
                    "IMAGE_NO_USER": "inherit",    # 'inherit' keeps build.local.env (true)
                    "IMAGE_OUTPUT_MODE": "private-artifact",
                },
            )
            self.assertEqual(cfg["IMAGE_SIZE_GIB"], "128")
            self.assertEqual(cfg["IMAGE_USERNAME"], "dispatchu")
            self.assertEqual(cfg["IMAGE_REAL_NAME"], "Env User")
            self.assertEqual(cfg["IMAGE_NO_USER"], "true")
            self.assertEqual(cfg["IMAGE_OUTPUT_MODE"], "private-artifact")

    def test_github_output_excludes_password(self) -> None:
        cfg = build_config.load_config(root=ROOT, env={})
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "github_output"
            build_config.write_github_output(cfg, out)
            text = out.read_text(encoding="utf-8")
            self.assertIn("size_gib=64\n", text)
            self.assertIn("portable_gpt=true\n", text)
            self.assertNotIn("0000", text)
            self.assertNotIn("password", text.lower())

    def test_validation_rejects_bad_values_and_shell_expansion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base = (ROOT / "build.env").read_text()
            (root / "build.env").write_text(base, encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "IMAGE_SIZE_GIB"):
                build_config.load_config(root=root, env={}, overrides={"IMAGE_SIZE_GIB": "16"})
            with self.assertRaisesRegex(ValueError, "IMAGE_USERNAME"):
                build_config.load_config(root=root, env={}, overrides={"IMAGE_USERNAME": "Bad User"})
            with self.assertRaisesRegex(ValueError, "IMAGE_OUTPUT_MODE"):
                build_config.load_config(root=root, env={}, overrides={"IMAGE_OUTPUT_MODE": "public"})
            with self.assertRaisesRegex(ValueError, "https://"):
                build_config.load_config(root=root, env={}, overrides={"TCBLAUNCH_URL": "http://example.com/a"})

            (root / "build.local.env").write_text('IMAGE_REAL_NAME="$(id)"\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "dynamic shell expansion"):
                build_config.load_config(root=root, env={})

    def test_cli_modes(self) -> None:
        res = subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "tools/_lib/build_config.py"),
                "--override",
                "IMAGE_SIZE_GIB=80",
                "--get",
                "IMAGE_SIZE_GIB",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(res.stdout.strip(), "80")


if __name__ == "__main__":
    unittest.main()
