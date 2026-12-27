#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Unit tests for tools/make_shared_apfs.py CLI, credentials, validation, and atomic publish."""

from __future__ import annotations

import builtins
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import make_shared_apfs as msa  # noqa: E402


class MakeSharedApfsTests(unittest.TestCase):
    def test_cli_flags_match_docs(self) -> None:
        ap = msa.build_arg_parser()
        args = ap.parse_args(
            [
                "--gib",
                "48",
                "--out",
                "/tmp/custom-shared.raw",
                "--layout",
                "/tmp/custom-layout.json",
                "--manifest",
                "/tmp/custom-manifest.json",
                "--fcs-key",
                "/tmp/custom-fcs.pem",
                "--no-user",
            ]
        )
        self.assertEqual(args.gib, 48)
        self.assertEqual(args.out, Path("/tmp/custom-shared.raw"))
        self.assertEqual(args.layout, Path("/tmp/custom-layout.json"))
        self.assertEqual(args.manifest, Path("/tmp/custom-manifest.json"))
        self.assertEqual(args.fcs_key_cache, Path("/tmp/custom-fcs.pem"))
        self.assertTrue(args.no_user)
        self.assertIsNone(args.password)
        self.assertIsNone(args.password_env)

    def test_no_hardcoded_default_password(self) -> None:
        with self.assertRaisesRegex(ValueError, "non-interactive"):
            msa.resolve_user_credentials(
                no_user=False,
                username="gaokun",
                password=None,
                password_env=None,
                interactive=False,
            )

    def test_password_env_and_no_user_and_interactive(self) -> None:
        with mock.patch.dict(os.environ, {"GK3_TEST_PASS": "secret-pass"}):
            u, p = msa.resolve_user_credentials(
                no_user=False,
                username="alice",
                password=None,
                password_env="GK3_TEST_PASS",
                interactive=False,
            )
            self.assertEqual((u, p), ("alice", "secret-pass"))

        u, p = msa.resolve_user_credentials(
            no_user=True,
            username="ignored",
            password=None,
            password_env=None,
            interactive=False,
        )
        self.assertEqual((u, p), (None, None))

        answers = iter(["pw123", "pw123"])
        u, p = msa.resolve_user_credentials(
            no_user=False,
            username="bob",
            password=None,
            password_env=None,
            interactive=True,
            prompt_fn=lambda _msg: next(answers),
        )
        self.assertEqual((u, p), ("bob", "pw123"))

        mismatch = iter(["pw123", "pw456"])
        with self.assertRaisesRegex(ValueError, "do not match"):
            msa.resolve_user_credentials(
                no_user=False,
                username="bob",
                password=None,
                password_env=None,
                interactive=True,
                prompt_fn=lambda _msg: next(mismatch),
            )

        with self.assertRaisesRegex(ValueError, "invalid --user"):
            msa.resolve_user_credentials(
                no_user=False,
                username="../root",
                password="pw",
                password_env=None,
                interactive=False,
            )

    def test_missing_cryptography_error_is_actionable(self) -> None:
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "cryptography" or name.startswith("cryptography."):
                raise ModuleNotFoundError("No module named 'cryptography'")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            with self.assertRaisesRegex(RuntimeError, "pip install cryptography"):
                msa.load_cryptography_primitives()

    def test_layout_and_manifest_validation_and_atomic_publish(self) -> None:
        layout = {
            "os": "A1F403C5-3F35-493E-9265-223E2549ECF9",
            "data": "E7B1C4A2-8280-4A01-9D3E-6A0C00160001",
            "app": "4E693589-9F72-4F4B-92EA-6AEE5B251772",
            "systemos": "7EF127BB-9F66-47C0-9066-D76BF848E782",
            "container": "82E75A12-5A19-45DB-B198-4A3C5799D77B",
            "bytes": 36 << 30,
            "store_guid": msa.DEFAULT_STORE_GUID,
        }
        msa.validate_layout_dict(
            layout,
            expected_bytes=36 << 30,
            expected_store_guid=msa.DEFAULT_STORE_GUID.lower(),
        )

        bad_layout = dict(layout, bytes=35 << 30)
        with self.assertRaisesRegex(ValueError, "layout bytes"):
            msa.validate_layout_dict(
                bad_layout,
                expected_bytes=36 << 30,
                expected_store_guid=msa.DEFAULT_STORE_GUID,
            )

        dup_layout = dict(layout, app=layout["os"])
        with self.assertRaisesRegex(ValueError, "distinct"):
            msa.validate_layout_dict(
                dup_layout,
                expected_bytes=36 << 30,
                expected_store_guid=msa.DEFAULT_STORE_GUID,
            )

        areas = {"os": [(0, 100)], "data": [(100, 10)], "app": [(110, 20)], "systemos": [(130, 50)]}
        manifest = msa.build_manifest_dict(Path("Shared.raw"), layout, areas)
        self.assertEqual(manifest["sectors"], (36 << 30) // 512)
        self.assertEqual(manifest["blocks_4k"]["os"], 100)

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            dst_img = d / "Shared.raw"
            dst_lay = d / "layout.json"
            dst_man = d / "manifest.json"
            dst_img.write_bytes(b"OLD_IMG")
            dst_lay.write_text('{"old": true}\n')

            src_img = d / "Shared.raw.partial"
            src_lay = d / "layout.json.partial"
            src_man = d / "manifest.json.partial"
            src_img.write_bytes(b"NEW_IMG")
            src_lay.write_text(json.dumps(layout))

            # Missing staged manifest must abort BEFORE touching any existing output
            with self.assertRaises(FileNotFoundError):
                msa.publish_atomic_bundle([(src_img, dst_img), (src_lay, dst_lay), (src_man, dst_man)])
            self.assertEqual(dst_img.read_bytes(), b"OLD_IMG")
            self.assertEqual(dst_lay.read_text(), '{"old": true}\n')

            # Once all staged files exist, publish replaces atomically
            src_man.write_text(json.dumps(manifest))
            msa.publish_atomic_bundle([(src_img, dst_img), (src_lay, dst_lay), (src_man, dst_man)])
            self.assertEqual(dst_img.read_bytes(), b"NEW_IMG")
            self.assertEqual(json.loads(dst_lay.read_text())["store_guid"], msa.DEFAULT_STORE_GUID)
            self.assertEqual(json.loads(dst_man.read_text())["bytes"], 36 << 30)


if __name__ == "__main__":
    unittest.main()
