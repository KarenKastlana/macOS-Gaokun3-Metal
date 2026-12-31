#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Unit tests for tools/identity.py (IDENTITY.BIN v2, XNU V3 NVRAM, pure-Python ADT patcher)."""

from __future__ import annotations

from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tools/_lib"))

import identity  # noqa: E402
import rebuild  # noqa: E402


def _make_minimal_adt(ecid: bytes = b"\x01\x00\x00\x00\x00\x00\x00\x00") -> bytes:
    """Build a minimal valid Apple Device Tree matching Gaokun3's root + /chosen structure."""
    chosen = identity.AdtNode(
        props=[
            identity.AdtProp("name", b"chosen\0"),
            identity.AdtProp("unique-chip-id", ecid),
            identity.AdtProp("nvram-bank-size", struct.pack("<I", 8192)),
            identity.AdtProp("nvram-bank-count", struct.pack("<I", 1)),
            identity.AdtProp("nvram-current-bank", struct.pack("<I", 0)),
            identity.AdtProp("nvram-proxy-data", b"\x00" * 8192),
        ],
        children=[],
    )
    root = identity.AdtNode(
        props=[
            identity.AdtProp("name", b"device-tree\0"),
            identity.AdtProp("model", b"Mac17,11\0"),
            identity.AdtProp("compatible", b"huawei,gaokun3\0"),
        ],
        children=[chosen],
    )
    return identity.serialize_adt(root)


class TestIdentity(unittest.TestCase):
    def test_generate_pack_unpack_and_validation(self) -> None:
        raw = identity.generate()
        self.assertEqual(len(raw), 64)
        ecid, rom, serial, mlb = identity.unpack(raw)
        self.assertEqual(len(ecid), 8)
        self.assertTrue(any(ecid))
        self.assertEqual(len(rom), 6)
        self.assertEqual(rom[0] & 0x03, 0x02)  # locally administered unicast
        self.assertEqual(len(serial), 10)
        self.assertEqual(len(mlb), 17)
        self.assertTrue(set(serial) <= set(identity.ALPHABET))
        self.assertTrue(set(mlb) <= set(identity.ALPHABET))
        self.assertEqual(identity.pack(ecid, rom, serial, mlb), raw)

        # Corrupt CRC rejected
        bad_crc = bytearray(raw)
        bad_crc[60] ^= 1
        with self.assertRaisesRegex(ValueError, "CRC-32"):
            identity.unpack(bytes(bad_crc))

        # Multicast ROM rejected
        with self.assertRaisesRegex(ValueError, "unicast"):
            identity.pack(ecid, bytes([0x01, 2, 3, 4, 5, 6]), serial, mlb)

        # All-zero ECID rejected
        with self.assertRaisesRegex(ValueError, "ECID"):
            identity.pack(bytes(8), rom, serial, mlb)

        # Bad serial length rejected
        with self.assertRaisesRegex(ValueError, "serial"):
            identity.pack(ecid, rom, "SHORT", mlb)

    def test_v3_nvram_bank_and_adt_roundtrip_and_extract(self) -> None:
        base_adt = _make_minimal_adt()
        # Stock ADT has no identity yet
        self.assertIsNone(identity.extract_from_adt(base_adt))
        self.assertEqual(identity.serialize_adt(identity.parse_adt(base_adt)), base_adt)

        prof = identity.generate()
        ecid, rom, serial, mlb = identity.unpack(prof)
        patched = identity.personalize_adt(base_adt, prof)

        # Must parse cleanly with production rebuild.props()
        nodes = rebuild.props(patched)
        self.assertEqual(nodes["/device-tree"]["serial-number"], serial.encode() + b"\0")
        self.assertEqual(nodes["/device-tree"]["mlb-serial-number"], mlb.encode() + b"\0")
        self.assertEqual(nodes["/device-tree/chosen"]["unique-chip-id"], ecid)
        self.assertEqual(nodes["/device-tree/chosen"]["nvram-raw"], b"\x00\x00\x00\x00")
        nvram = nodes["/device-tree/chosen"]["nvram-proxy-data"]
        identity.verify_v3_nvram_bank(nvram, mlb, rom)

        # Exact byte-for-byte identity recovery from patched ADT
        self.assertEqual(identity.extract_from_adt(patched), prof)

        # Re-patching with a second identity replaces cleanly without duplicating properties
        prof2 = identity.generate()
        patched2 = identity.personalize_adt(patched, prof2)
        self.assertEqual(len(patched2), len(patched))
        self.assertEqual(identity.extract_from_adt(patched2), prof2)

    def test_cli_generate_patch_extract_and_refuse_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            id_file = d / "IDENTITY.BIN"
            adt_in = d / "base.adt"
            adt_out = d / "patched.adt"
            rec_file = d / "recovered.bin"
            adt_in.write_bytes(_make_minimal_adt())

            subprocess.run([sys.executable, "-B", str(ROOT / "tools/identity.py"), "generate", "--out", str(id_file)], check=True)
            # Refuses accidental overwrite without --force
            fail = subprocess.run(
                [sys.executable, "-B", str(ROOT / "tools/identity.py"), "generate", "--out", str(id_file)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(fail.returncode, 0)

            subprocess.run(
                [
                    sys.executable, "-B", str(ROOT / "tools/identity.py"),
                    "patch-adt", "--identity", str(id_file), "--adt-in", str(adt_in), "--adt-out", str(adt_out),
                ],
                check=True,
            )
            subprocess.run(
                [
                    sys.executable, "-B", str(ROOT / "tools/identity.py"),
                    "extract-adt", "--adt", str(adt_out), "--out", str(rec_file),
                ],
                check=True,
            )
            self.assertEqual(id_file.read_bytes(), rec_file.read_bytes())

    def test_stock_chrp_empty_nvram_is_generic_not_partial(self) -> None:
        import zlib

        def chrp_hdr(name: bytes, size: int) -> bytes:
            raw = bytearray(struct.pack("<BBH12s", 0x70, 0, size // 16, name))
            s = sum(raw)
            while s > 255:
                s = (s & 255) + (s >> 8)
            raw[1] = s
            return bytes(raw)

        bank = bytearray(8192)
        bank[:16] = chrp_hdr(b"nvram", 32)
        bank[32:48] = chrp_hdr(b"common", 16 + 2048)
        free_at = 32 + 16 + 2048
        bank[free_at : free_at + 16] = chrp_hdr(b"free", len(bank) - free_at)
        struct.pack_into("<I", bank, 16, zlib.adler32(bank[20:]) & 0xFFFFFFFF)

        tree = identity.parse_adt(_make_minimal_adt())
        chosen = next(c for c in tree.children if c.node_name() == "chosen")
        chosen.set_prop("nvram-proxy-data", bytes(bank))
        generic_adt = identity.serialize_adt(tree)
        self.assertIsNone(identity.extract_from_adt(generic_adt))
        self.assertFalse(identity.has_partial_identity(generic_adt))

        # Any variable written into common partition makes it non-generic (partial).
        bank[48:56] = b"MLB=TEST"
        struct.pack_into("<I", bank, 16, zlib.adler32(bank[20:]) & 0xFFFFFFFF)
        chosen.set_prop("nvram-proxy-data", bytes(bank))
        non_empty_adt = identity.serialize_adt(tree)
        self.assertTrue(identity.has_partial_identity(non_empty_adt))


if __name__ == "__main__":
    unittest.main()
