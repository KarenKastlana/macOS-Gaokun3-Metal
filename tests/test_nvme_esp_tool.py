#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for tools/nvme_esp_tool.py and tools/esp_export.py trustcache selection."""

from __future__ import annotations

import json
import pathlib
import struct
import sys
import tempfile
import unittest
import uuid
import zlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import esp_export  # noqa: E402
import nvme_esp_tool  # noqa: E402


def _make_fake_esp_dir(base: pathlib.Path, *, bad_log_endian: bool = False) -> pathlib.Path:
    esp = base / "esp"
    for rel in nvme_esp_tool.REQUIRED_ESP_PATHS:
        if rel == "GK3LOG.BIN":
            continue
        p = esp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"TESTPAYLOAD" * 16)
    part_uuid = nvme_esp_tool.MAC27EFI_PART_GUID
    guid_bytes = part_uuid.bytes if bad_log_endian else part_uuid.bytes_le
    log_hdr = b"GK3LOG01" + struct.pack("<II", 4096, 1024) + guid_bytes
    with (esp / "GK3LOG.BIN").open("wb") as f:
        f.write(log_hdr)
        f.truncate(nvme_esp_tool.GK3LOG_BYTES)
    return esp


def _build_synthetic_nvme(
    path: pathlib.Path,
    esp_img: bytes,
    *,
    store_guid: uuid.UUID,
    container_uuid: uuid.UUID,
    macos_name: str = "macOS",
    store_sectors: int = 16384,
    corrupt_backup_crc: bool = False,
) -> None:
    esp_lba = 2048
    esp_sectors = nvme_esp_tool.TOTAL_SECS
    macos_lba = esp_lba + esp_sectors
    total_sectors = macos_lba + store_sectors + 2048

    entries = bytearray(128 * 128)
    # Partition 1: MAC27EFI
    e1 = bytearray(128)
    e1[0:16] = nvme_esp_tool.MAC27EFI_PART_TYPE.bytes_le
    e1[16:32] = nvme_esp_tool.MAC27EFI_PART_GUID.bytes_le
    struct.pack_into("<QQ", e1, 32, esp_lba, esp_lba + esp_sectors - 1)
    name1 = "MAC27EFI".encode("utf-16le")
    e1[56 : 56 + len(name1)] = name1
    entries[0:128] = e1

    # Partition 2: macOS APFS
    e2 = bytearray(128)
    e2[0:16] = nvme_esp_tool.APFS_PART_TYPE.bytes_le
    e2[16:32] = store_guid.bytes_le
    struct.pack_into("<QQ", e2, 32, macos_lba, macos_lba + store_sectors - 1)
    name2 = macos_name.encode("utf-16le")
    e2[56 : 56 + len(name2)] = name2
    entries[128:256] = e2

    entries_crc = zlib.crc32(entries) & 0xFFFFFFFF

    def make_hdr(cur_lba: int, bak_lba: int, part_lba: int, bad_crc: bool = False) -> bytes:
        hdr = bytearray(512)
        hdr[0:8] = b"EFI PART"
        struct.pack_into("<II", hdr, 8, 0x00010000, 92)
        struct.pack_into(
            "<QQQQ",
            hdr,
            24,
            cur_lba,
            bak_lba,
            34,
            total_sectors - 34,
        )
        hdr[56:72] = uuid.UUID("11111111-2222-3333-4444-555555555555").bytes_le
        struct.pack_into("<QIII", hdr, 72, part_lba, 128, 128, entries_crc)
        crc = zlib.crc32(hdr[:92]) & 0xFFFFFFFF
        if bad_crc:
            crc ^= 0x1
        struct.pack_into("<I", hdr, 16, crc)
        return bytes(hdr)

    primary_hdr = make_hdr(1, total_sectors - 1, 2)
    backup_hdr = make_hdr(total_sectors - 1, 1, total_sectors - 33, bad_crc=corrupt_backup_crc)

    # Minimal valid APFS NXSB superblock (offset 32: magic, 36: block_size, 40: block_count, 72: container UUID)
    nxsb = bytearray(4096)
    nxsb[32:36] = b"NXSB"
    struct.pack_into("<IQ", nxsb, 36, 4096, store_sectors // 8)
    nxsb[72:88] = container_uuid.bytes

    with path.open("wb") as f:
        f.truncate(total_sectors * 512)
        f.seek(512)
        f.write(primary_hdr)
        f.seek(2 * 512)
        f.write(entries)
        f.seek(esp_lba * 512)
        f.write(esp_img)
        f.seek(macos_lba * 512)
        f.write(nxsb)
        f.seek((total_sectors - 33) * 512)
        f.write(entries)
        f.seek((total_sectors - 1) * 512)
        f.write(backup_hdr)


class TestEspExportTrustcache(unittest.TestCase):
    def test_select_trustcache_variants(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d1 = pathlib.Path(td) / "pkg"
            d2 = pathlib.Path(td) / "out"
            d1.mkdir()
            d2.mkdir()
            (d2 / "Keyboard.trustcache").write_bytes(b"kb")
            (d2 / "Wifi.trustcache").write_bytes(b"wifi")

            self.assertIsNone(esp_export.select_trustcache({}, [d1, d2]))
            self.assertEqual(
                esp_export.select_trustcache({"gaokun-osk": "1"}, [d1, d2]),
                d2 / "Keyboard.trustcache",
            )
            self.assertEqual(
                esp_export.select_trustcache({"gaokun-osk": "1", "gaokun-wifi": "5"}, [d1, d2]),
                d2 / "Wifi.trustcache",
            )
            self.assertEqual(
                esp_export.select_trustcache({"gaokun-wifi": "6"}, [d1, d2]),
                d2 / "Wifi.trustcache",
            )

            # Package-scoped trustcache takes priority over shared out dir.
            (d1 / "Wifi.trustcache").write_bytes(b"pkg-wifi")
            self.assertEqual(
                esp_export.select_trustcache({"gaokun-wifi": "5"}, [d1, d2]),
                d1 / "Wifi.trustcache",
            )

            # Missing required trustcache fails loudly instead of silently shipping Desktop.trustcache.
            with self.assertRaises(SystemExit):
                esp_export.select_trustcache({"gaokun-wifi": "5"}, [pathlib.Path(td) / "missing"])


class TestNvmeEspTool(unittest.TestCase):
    def test_build_and_verify_esp_and_negative_cases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            esp_dir = _make_fake_esp_dir(base)
            img = base / "mac27efi.img"
            nvme_esp_tool.build_mac27efi_image(esp_dir, img)

            nvme_esp_tool.verify_esp_stream(img, 0)

            # Negative 1: corrupted LBA 6 backup boot sector must fail.
            bad_lba6 = base / "bad_lba6.img"
            bad_lba6.write_bytes(img.read_bytes())
            with bad_lba6.open("r+b") as f:
                f.seek(6 * 512)
                b0 = f.read(1)
                f.seek(6 * 512)
                f.write(bytes([b0[0] ^ 0xFF]))
            with self.assertRaises(ValueError):
                nvme_esp_tool.verify_esp_stream(bad_lba6, 0)

            # Negative 2: mkfs.fat default sectors_per_fat=2044 must fail.
            bad_spf = base / "bad_spf.img"
            bad_spf.write_bytes(img.read_bytes())
            with bad_spf.open("r+b") as f:
                for lba in (0, 6):
                    f.seek(lba * 512 + 36)
                    f.write(struct.pack("<I", 2044))
            with self.assertRaises(ValueError):
                nvme_esp_tool.verify_esp_stream(bad_spf, 0)

            # Negative 3: big-endian GK3LOG.BIN PARTUUID must be rejected at build time.
            bad_esp_dir = _make_fake_esp_dir(base / "be", bad_log_endian=True)
            with self.assertRaises(ValueError):
                nvme_esp_tool.build_mac27efi_image(bad_esp_dir, base / "be.img")

    def test_verify_nvme_positive_and_negative(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            esp_dir = _make_fake_esp_dir(base)
            esp_img_path = base / "mac27efi.img"
            nvme_esp_tool.build_mac27efi_image(esp_dir, esp_img_path)
            esp_bytes = esp_img_path.read_bytes()

            store_guid = uuid.UUID("6A0C8280-2730-4C62-9A69-000026C62006")
            container_uuid = uuid.UUID("82E75A12-5A19-45DB-B198-4A3C5799D77B")
            layout = base / "layout.json"
            layout.write_text(
                json.dumps(
                    {
                        "store_guid": str(store_guid).upper(),
                        "container": str(container_uuid).upper(),
                        "bytes": 16384 * 512,
                    }
                )
            )

            disk = base / "nvme.img"
            _build_synthetic_nvme(
                disk, esp_bytes, store_guid=store_guid, container_uuid=container_uuid
            )
            nvme_esp_tool.verify_nvme_disk(disk, layout)

            # Negative 1: wrong GPT partition name ("macos" instead of exact "macOS").
            disk_bad_name = base / "nvme_bad_name.img"
            _build_synthetic_nvme(
                disk_bad_name,
                esp_bytes,
                store_guid=store_guid,
                container_uuid=container_uuid,
                macos_name="macos",
            )
            with self.assertRaises(ValueError):
                nvme_esp_tool.verify_nvme_disk(disk_bad_name, layout)

            # Negative 2: mismatched APFS NXSB container UUID.
            disk_bad_uuid = base / "nvme_bad_uuid.img"
            _build_synthetic_nvme(
                disk_bad_uuid,
                esp_bytes,
                store_guid=store_guid,
                container_uuid=uuid.UUID("00000000-1111-2222-3333-444444444444"),
            )
            with self.assertRaises(ValueError):
                nvme_esp_tool.verify_nvme_disk(disk_bad_uuid, layout)

            # Negative 3: corrupted backup GPT CRC32.
            disk_bad_gpt = base / "nvme_bad_gpt.img"
            _build_synthetic_nvme(
                disk_bad_gpt,
                esp_bytes,
                store_guid=store_guid,
                container_uuid=container_uuid,
                corrupt_backup_crc=True,
            )
            with self.assertRaises(ValueError):
                nvme_esp_tool.verify_nvme_disk(disk_bad_gpt, layout)


if __name__ == "__main__":
    unittest.main()
