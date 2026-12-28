# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Tiny local archives only. No Apple images, decryption tools or network."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/_lib"))
import prepare_images as prep


class PrepareImages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.target = self.root / "build cache/26C91"
        self.plain = self.root / "user input"
        self.plain.mkdir()
        self.archive = self.root / "local.ipsw"
        self.pins = tomllib.loads((prep.ROOT / "pins/apple.lock.toml").read_text())
        self.files = {}
        self.members = {"KernelCache": self.pins["kernelcache"]["member"]}
        with zipfile.ZipFile(self.archive, "w") as z:
            for key, component in (("os", "OS"), ("systemos", "Cryptex1,SystemOS"),
                                   ("appos", "Cryptex1,AppOS")):
                item = self.pins["volumes"][key]
                member = self.members[component] = item["member"]
                name = member.removesuffix(".aea")
                data = self.files[name] = key.encode()
                item["plaintext_bytes"] = len(data)
                item["plaintext_sha256"] = hashlib.sha256(data).hexdigest()
                (self.plain / name).write_bytes(data)
                z.writestr(member, data)
        self.pins["ipsw"].update(bytes=self.archive.stat().st_size, sha256=prep.digest(self.archive))

    def stub_unixnu(self):
        members = self.members

        class FakeIpsw:
            def __init__(self, ctx, spec):
                self.cache = ctx.out_root / "ipsw" / ctx.board["ipsw"]["build"]
                self.cache.mkdir(parents=True)
                self.stream = Path(spec).open("rb")
                self.zip = zipfile.ZipFile(self.stream)

            def member(self, component):
                return members[component]

            def disk_image(self, component):
                path = self.cache / self.member(component)
                data = self.zip.read(path.name)
                path.write_bytes(data)
                (self.cache / "metadata.json").touch()
                plain = self.cache / path.name.removesuffix(".aea")
                plain.write_bytes(data)
                return plain

        self.enterContext(patch.object(sys, "platform", "darwin"))
        self.enterContext(patch.object(os, "access", return_value=True))
        self.enterContext(patch.object(prep.shutil, "which", return_value="ipsw"))
        api = SimpleNamespace(Ipsw=FakeIpsw, Error=RuntimeError)
        self.enterContext(patch.object(prep, "unixnu", return_value=(api, self.pins["ipsw"])))
        return FakeIpsw

    def test_archive_only_publishes_verified_plaintext(self):
        self.stub_unixnu()
        with patch.dict(os.environ, UNIXNU_IPSW=str(self.archive)):
            prep.prepare(self.pins, self.target)
        self.assertEqual({p.name: p.read_bytes() for p in self.target.iterdir()}, self.files)
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_range_source_pins_before_decryption(self):
        source = SimpleNamespace(remote=True, stream=SimpleNamespace(size=self.pins["ipsw"]["bytes"]),
                                 zip=SimpleNamespace(read=lambda _: b"manifest"))
        image = prep.images(self.pins)[0]
        size = self.pins["volumes"]["os"]["member_bytes"]
        source.info = lambda _: (image.member, size, size)
        with self.assertRaisesRegex(ValueError, "BuildManifest"):
            prep.check_remote(source, self.pins, [image])
        self.pins["ipsw"]["manifest_sha256"] = hashlib.sha256(b"manifest").hexdigest()
        prep.check_remote(source, self.pins, [image])
        for member in ((image.member, size-1, size), ("wrong", size, size)):
            source.info = lambda _: member
            with self.assertRaisesRegex(ValueError, "member mismatch"):
                prep.check_remote(source, self.pins, [image])
        source.stream.size += 1
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            prep.check_remote(source, self.pins, [image])

    def test_remote_cache_hit_does_not_open_network(self):
        prep.prepare(self.pins, self.target, from_dir=self.plain)
        with patch.object(prep, "unixnu", side_effect=AssertionError):
            prep.prepare(self.pins, self.target, remote=True)

    def test_linux_lock_mismatch_precedes_download(self):
        image = prep.images(self.pins)[0]
        lock = '[source."26C91"]\nbuild = "unexpected"\n'
        with patch.object(sys, "platform", "linux"), \
             patch.object(subprocess, "check_output", return_value=lock.encode()), \
             patch.object(prep, "unixnu", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "OnePlus IPSW mismatch"):
                prep.extract("unused", None, self.pins, [image], self.root)

    def test_linux_only_encrypted_members_and_private_cache(self):
        fake = self.stub_unixnu()
        encrypted = [i for i in prep.images(self.pins) if i.member.endswith(".aea")]
        calls = []

        def unpack(source, component):
            path = source.cache / source.member(component)
            path.write_bytes(source.zip.read(path.name))
            return path

        def helper(command, **kwargs):
            self.assertEqual(command[-2], "--only")
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            calls.append(command[-1])
            source = command[-3] / "26C91" / command[-1]
            source.with_suffix("").write_bytes(source.read_bytes())
            return SimpleNamespace(returncode=0)

        with patch.object(sys, "platform", "linux"), \
             patch.object(prep, "linux_helper", return_value=self.root/"helper.py") as pinned, \
             patch.object(fake, "extract", unpack, create=True), \
             patch.object(subprocess, "run", side_effect=helper):
            prep.prepare(self.pins, self.target, ipsw=self.archive)
        self.assertEqual(pinned.call_args.args[2], encrypted)
        self.assertEqual(calls, [i.member for i in encrypted])
        self.assertEqual({p.name: p.read_bytes() for p in self.target.iterdir()}, self.files)
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_release_manifest(self):
        pins = prep.release.PINS
        self.assertEqual((pins["ipsw"]["build"], pins["ipsw"]["version"]), ("26C91", "27.3.1"))
        self.assertEqual([i.member for i in prep.images(pins)], list(prep.release.TRUST))
        for item in pins["volumes"].values():
            for key in ("member_sha256", "plaintext_sha256", "trustcache_payload_sha256"):
                self.assertEqual(len(bytes.fromhex(item[key])), 32)

    def test_archive_checked_before_extraction(self):
        with patch.object(prep, "extract", side_effect=AssertionError):
            for spec, reason in (("https://example.invalid/test", "local"),
                                 (self.plain, "local"), (self.archive, "size"), (self.archive, "SHA-256")):
                if reason == "size":
                    self.pins["ipsw"]["bytes"] += 1
                if reason == "SHA-256":
                    self.pins["ipsw"].update(bytes=self.archive.stat().st_size, sha256="0" * 64)
                with self.assertRaisesRegex(ValueError, reason):
                    prep.prepare(self.pins, self.target, ipsw=spec)
        self.assertFalse(self.target.exists())

    def test_replaced_archive_rejected_before_decryption(self):
        api = self.stub_unixnu()
        original = prep.digest

        def replace_file(path):
            digest = original(path)
            replacement = path.with_suffix(".new")
            replacement.write_bytes(path.read_bytes())
            replacement.replace(path)
            return digest

        with (patch.object(prep, "digest", side_effect=replace_file),
              patch.object(api, "disk_image", side_effect=AssertionError),
              self.assertRaisesRegex(ValueError, "changed after verification")):
            prep.prepare(self.pins, self.target, ipsw=self.archive)
        self.assertFalse(self.target.exists())

    def test_member_mismatch_before_decryption(self):
        api = self.stub_unixnu()
        self.members["Cryptex1,AppOS"] = "wrong.dmg"
        with patch.object(api, "disk_image", side_effect=AssertionError), self.assertRaisesRegex(ValueError, "member"):
            prep.prepare(self.pins, self.target, ipsw=self.archive)
        self.assertFalse(self.target.exists())

    def test_failed_decryption_does_not_expose_tool_output(self):
        api = self.stub_unixnu()
        with patch.object(api, "disk_image", side_effect=RuntimeError("secret")), self.assertRaises(ValueError) as err:
            prep.prepare(self.pins, self.target, ipsw=self.archive)
        self.assertNotIn("secret", str(err.exception))
        self.assertFalse(self.target.exists())

    def test_import_keeps_cache_and_is_idempotent(self):
        self.target.mkdir(parents=True)
        cache = self.target / "kernelcache.decompressed"
        cache.write_bytes(b"keep")
        prep.prepare(self.pins, self.target, from_dir=self.plain)
        for name, data in self.files.items():
            self.assertEqual((self.target / name).read_bytes(), data)
        with patch.object(prep.shutil, "copyfile", side_effect=AssertionError):
            prep.prepare(self.pins, self.target, from_dir=self.plain)
        self.assertEqual(cache.read_bytes(), b"keep")

    def test_bad_last_image_does_not_publish_partial_set(self):
        last = next(reversed(self.files))
        for data, reason in ((b"", "size"), (b"x" * len(self.files[last]), "SHA-256")):
            (self.plain / last).write_bytes(data)
            with self.assertRaisesRegex(ValueError, reason):
                prep.prepare(self.pins, self.target, from_dir=self.plain)
            self.assertFalse(self.target.exists())

    def test_refuse_links_and_preserve_existing_mismatches(self):
        self.target.mkdir(parents=True)
        name = next(iter(self.files))
        path = self.target / name
        path.symlink_to(self.plain / name)
        with self.assertRaisesRegex(ValueError, "regular"):
            prep.prepare(self.pins, self.target, from_dir=self.plain)
        path.unlink()
        path.write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "size"):
            prep.prepare(self.pins, self.target, from_dir=self.plain)
        self.assertEqual(path.read_bytes(), b"wrong")
        other = self.root / "linked"
        other.symlink_to(self.target)
        with self.assertRaisesRegex(ValueError, "linked"):
            prep.prepare(self.pins, other, from_dir=self.plain)
