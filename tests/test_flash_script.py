#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""CLI regression tests for tools/flash-gaokun3.sh (default read-only preflight, strict validation, write/backup)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import tempfile
import unittest
import uuid
import zlib

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/flash-gaokun3.sh"
ESP_TYPE = uuid.UUID("C12A7328-F81F-11D2-BA4B-00A0C93EC93B").bytes_le
APFS_TYPE = uuid.UUID("7C3457EF-0000-11AA-AA11-00306543ECAC").bytes_le
ESP_BYTES = 1 << 30
APFS_BYTES = 4 << 20  # 4 MiB mock container for fast unit testing


def _make_nxsb(size_bytes: int, container_uuid: str) -> bytes:
    block = bytearray(4096)
    struct.pack_into("<I4x4sIQ", block, 24, 1, b"NXSB", 4096, size_bytes // 4096)
    block[72:88] = uuid.UUID(container_uuid).bytes
    a = b = 0
    for word in struct.unpack_from("<1022I", block, 8):
        a += word
        b += a
    mask = 0xFFFFFFFF
    lo = mask - (a + b) % mask
    hi = mask - (a + lo) % mask
    struct.pack_into("<II", block, 0, lo, hi)
    return bytes(block)


def _make_bpb(serial_hex: str) -> bytes:
    bpb = bytearray(512)
    struct.pack_into("<HBHB", bpb, 11, 512, 8, 32, 2)
    struct.pack_into("<IIII", bpb, 32, ESP_BYTES // 512, 2048, 0, 2)
    struct.pack_into("<I", bpb, 67, int(serial_hex, 16))
    bpb[71:90] = b"MAC27EFI   FAT32   "
    bpb[510:512] = b"\x55\xaa"
    return bytes(bpb)


def _build_mock_gpt_disk(
    disk_path: Path,
    *,
    esp_name: str = "MAC27EFI",
    macos_name: str = "macOS",
    esp_type: bytes = ESP_TYPE,
    macos_type: bytes = APFS_TYPE,
    apfs_nxsb: bytes | None = None,
) -> None:
    esp_lba = 2048
    esp_secs = ESP_BYTES // 512
    mac_lba = esp_lba + esp_secs
    mac_secs = APFS_BYTES // 512
    end_lba = mac_lba + mac_secs + 64
    disk_id = uuid.uuid4().bytes_le
    entries = bytearray(128 * 128)

    def put_ent(slot: int, ptype: bytes, lo: int, count: int, name: str) -> None:
        struct.pack_into(
            "<16s16sQQ8x72s",
            entries,
            128 * (slot - 1),
            ptype,
            uuid.uuid4().bytes_le,
            lo,
            lo + count - 1,
            name.encode("utf-16le"),
        )

    put_ent(5, esp_type, esp_lba, esp_secs, esp_name)
    put_ent(6, macos_type, mac_lba, mac_secs, macos_name)
    arr_crc = zlib.crc32(entries) & 0xFFFFFFFF

    with disk_path.open("wb") as f:
        f.truncate((end_lba + 1) * 512)
        mbr = bytearray(512)
        mbr[450], mbr[454], mbr[510:512] = 0xEE, 1, b"\x55\xaa"
        f.seek(0)
        f.write(mbr)
        for cur, alt, tbl in ((1, end_lba, 2), (end_lba, 1, end_lba - 32)):
            hdr = bytearray(512)
            struct.pack_into(
                "<8sII8xQQQQ16sQIII",
                hdr,
                0,
                b"EFI PART",
                0x00010000,
                92,
                cur,
                alt,
                34,
                end_lba - 33,
                disk_id,
                tbl,
                128,
                128,
                arr_crc,
            )
            struct.pack_into("<I", hdr, 16, zlib.crc32(hdr[:92]) & 0xFFFFFFFF)
            f.seek(cur * 512)
            f.write(hdr)
            f.seek(tbl * 512)
            f.write(entries)
        if apfs_nxsb is not None:
            f.seek(mac_lba * 512)
            f.write(apfs_nxsb)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


@unittest.skipUnless(shutil.which("zstd"), "zstd is required for flash-gaokun3.sh tests")
class TestFlashScript(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gk3-flash-test-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.img_dir = self.root / "release"
        self.img_dir.mkdir()
        self.mock_bin = self.root / "bin"
        self.mock_bin.mkdir()
        self.log_file = self.root / "ops.log"

        self.disk = self.root / "nvme0n1"
        self.esp_part = self.root / "nvme0n1p5"
        self.mac_part = self.root / "nvme0n1p6"

        self.layout = {
            "build": "26C91",
            "os": str(uuid.uuid4()).upper(),
            "data": str(uuid.uuid4()).upper(),
            "app": str(uuid.uuid4()).upper(),
            "systemos": str(uuid.uuid4()).upper(),
            "container": str(uuid.uuid4()).upper(),
            "esp_guid": str(uuid.uuid4()).upper(),
            "store_guid": str(uuid.uuid4()).upper(),
            "esp_serial": "9865FA98",
            "bytes": APFS_BYTES,
        }
        (self.img_dir / "layout.json").write_text(json.dumps(self.layout, indent=2) + "\n", encoding="utf-8")

        # Create sparse 1 GiB MAC27EFI.img -> MAC27EFI.img.zst
        esp_raw = self.root / "esp.raw"
        with esp_raw.open("wb") as f:
            f.truncate(ESP_BYTES)
            f.seek(0)
            f.write(_make_bpb(self.layout["esp_serial"]))
        subprocess.run(["zstd", "-q", "-1", str(esp_raw), "-o", str(self.img_dir / "MAC27EFI.img.zst")], check=True)
        self.esp_raw_sha = _sha256(esp_raw)
        esp_raw.unlink()

        # Create sparse 4 MiB Shared.raw -> Shared.raw.zst
        self.nxsb = _make_nxsb(APFS_BYTES, self.layout["container"])
        mac_raw = self.root / "shared.raw"
        with mac_raw.open("wb") as f:
            f.truncate(APFS_BYTES)
            f.seek(0)
            f.write(self.nxsb)
        subprocess.run(["zstd", "-q", "-1", str(mac_raw), "-o", str(self.img_dir / "Shared.raw.zst")], check=True)
        mac_raw.unlink()

        (self.img_dir / "SHA256SUMS").write_text(
            f"{_sha256(self.img_dir / 'MAC27EFI.img.zst')}  MAC27EFI.img.zst\n"
            f"{_sha256(self.img_dir / 'layout.json')}  layout.json\n",
            encoding="utf-8",
        )
        (self.img_dir / "Shared.raw.zst.sha256").write_text(
            f"{_sha256(self.img_dir / 'Shared.raw.zst')}  Shared.raw.zst\n",
            encoding="utf-8",
        )

        # Create mock disk + partition files
        _build_mock_gpt_disk(self.disk, apfs_nxsb=self.nxsb)
        with self.esp_part.open("wb") as f:
            f.truncate(ESP_BYTES)
        with self.mac_part.open("wb") as f:
            f.truncate(APFS_BYTES)
            f.seek(0)
            f.write(self.nxsb)

        self._install_mock_tools()

    def _write_tool(self, name: str, body: str) -> None:
        p = self.mock_bin / name
        p.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body + "\n", encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def _install_mock_tools(self, *, mounted: str = "", include_findmnt: bool = True) -> None:
        self._write_tool(
            "lsblk",
            f"""
if [ "$1" = "-ndo" ] && [ "$2" = "TYPE" ]; then
  if [ "$3" = "{self.disk}" ]; then echo disk; else echo part; fi
elif [ "$1" = "-ndo" ] && [ "$2" = "PKNAME" ]; then
  echo "{self.disk}"
elif [ "$1" = "-ndo" ] && [ "$2" = "PARTN" ]; then
  case "$3" in
    *p5) echo 5 ;;
    *p6) echo 6 ;;
    *) exit 1 ;;
  esac
else
  exit 1
fi
""",
        )
        self._write_tool(
            "blockdev",
            """
if [ "$1" = "--getsize64" ]; then
  python3 -c 'import os,sys; print(os.path.getsize(sys.argv[1]))' "$2"
else
  exit 1
fi
""",
        )
        if include_findmnt:
            self._write_tool(
                "findmnt",
                f"""
if [ -n "{mounted}" ] && [ "${{3:-}}" = "{mounted}" ]; then
  echo "/mnt/busy"
  exit 0
fi
exit 1
""",
            )
        elif (self.mock_bin / "findmnt").exists():
            (self.mock_bin / "findmnt").unlink()

        self._write_tool("sgdisk", f'echo "sgdisk $*" >> "{self.log_file}"')
        self._write_tool("partprobe", f'echo "partprobe $*" >> "{self.log_file}"')
        real_dd = shutil.which("dd") or "/bin/dd"
        self._write_tool(
            "dd",
            f"""
for arg in "$@"; do
  case "$arg" in
    of=*) echo "dd_write $*" >> "{self.log_file}" ;;
  esac
done
# macOS dd does not support conv=fsync or status=progress; translate for mock file writes.
args=()
for arg in "$@"; do
  case "$arg" in
    conv=fsync|status=progress) ;;
    bs=4M) args+=(bs=4194304) ;;
    *) args+=("$arg") ;;
  esac
done
exec "{real_dd}" "${{args[@]}}"
""",
        )
        if not shutil.which("sha256sum"):
            self._write_tool("sha256sum", 'exec shasum -a 256 "$@"')

    def _run(self, *args: str, extra_env: dict[str, str] | None = None, strip_path: bool = False) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["GK3_FLASH_TEST_MOCK_DEV"] = "1"
        env["GK3_FLASH_ALLOW_NONROOT"] = "1"
        base_path = "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"
        if strip_path:
            # Put only our mock_bin + python3/zstd/shasum/awk/cat/date/mkdir/sync/readlink
            isolated = self.root / "isolated_bin"
            isolated.mkdir(exist_ok=True)
            for tool in ("bash", "python3", "zstd", "shasum", "awk", "cat", "date", "mkdir", "sync", "readlink", "head", "basename", "id"):
                src = shutil.which(tool)
                if src and not (isolated / tool).exists():
                    (isolated / tool).symlink_to(src)
            env["PATH"] = f"{self.mock_bin}:{isolated}"
        else:
            env["PATH"] = f"{self.mock_bin}:{base_path}:{env.get('PATH', '')}"
        if extra_env:
            env.update(extra_env)
        return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env)

    def test_default_documented_command_is_readonly_preflight(self) -> None:
        res = self._run(
            "--esp-dev", str(self.esp_part),
            "--macos-dev", str(self.mac_part),
            "--dir", str(self.img_dir),
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("Read-only check passed", res.stdout)
        self.assertFalse(self.log_file.exists(), "default run must never invoke dd write or sgdisk")

    def test_conflicting_yes_and_dry_run_rejected(self) -> None:
        res = self._run(
            "--esp-dev", str(self.esp_part),
            "--macos-dev", str(self.mac_part),
            "--dir", str(self.img_dir),
            "--yes", "--dry-run",
        )
        self.assertEqual(res.returncode, 2)

    def test_missing_findmnt_fails(self) -> None:
        self._install_mock_tools(include_findmnt=False)
        res = self._run(
            "--esp-dev", str(self.esp_part),
            "--macos-dev", str(self.mac_part),
            "--dir", str(self.img_dir),
            strip_path=True,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("findmnt", res.stderr)

    def test_mounted_partition_rejected(self) -> None:
        self._install_mock_tools(mounted=str(self.esp_part))
        res = self._run(
            "--esp-dev", str(self.esp_part),
            "--macos-dev", str(self.mac_part),
            "--dir", str(self.img_dir),
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("mounted", res.stderr)

    def test_corrupt_zstd_or_layout_digest_rejected(self) -> None:
        (self.img_dir / "layout.json").write_text(
            (self.img_dir / "layout.json").read_text(encoding="utf-8") + " ",
            encoding="utf-8",
        )
        res = self._run(
            "--esp-dev", str(self.esp_part),
            "--macos-dev", str(self.mac_part),
            "--dir", str(self.img_dir),
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("SHA-256 mismatch", res.stderr)

    def test_missing_middle_split_part_rejected(self) -> None:
        whole = (self.img_dir / "Shared.raw.zst").read_bytes()
        whole_sha = hashlib.sha256(whole).hexdigest()
        (self.img_dir / "Shared.raw.zst").unlink()
        half = len(whole) // 2
        pa = self.img_dir / "Shared.raw.zst.part-aa"
        pc = self.img_dir / "Shared.raw.zst.part-ac"
        pa.write_bytes(whole[:half])
        pc.write_bytes(whole[half:])
        (self.img_dir / "Shared.raw.zst.sha256").write_text(
            f"{whole_sha}  Shared.raw.zst\n"
            f"{_sha256(pa)}  Shared.raw.zst.part-aa\n"
            f"{_sha256(pc)}  Shared.raw.zst.part-ac\n",
            encoding="utf-8",
        )
        res = self._run(
            "--esp-dev", str(self.esp_part),
            "--macos-dev", str(self.mac_part),
            "--dir", str(self.img_dir),
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("non-contiguous", res.stderr)

    def test_esp_only_rejects_mismatched_existing_apfs_container(self) -> None:
        bad_nxsb = _make_nxsb(APFS_BYTES, str(uuid.uuid4()))
        _build_mock_gpt_disk(self.disk, apfs_nxsb=bad_nxsb)
        res = self._run(
            "--esp-dev", str(self.esp_part),
            "--esp-only",
            "--dir", str(self.img_dir),
            "--yes",
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("APFS container UUID", res.stderr)
        self.assertFalse(self.log_file.exists(), "must not touch EFI when existing APFS UUID mismatches")

    def test_gpt_relabel_requires_explicit_flag(self) -> None:
        _build_mock_gpt_disk(self.disk, esp_name="WRONGNAME", apfs_nxsb=self.nxsb)
        res = self._run(
            "--esp-dev", str(self.esp_part),
            "--macos-dev", str(self.mac_part),
            "--dir", str(self.img_dir),
            "--yes",
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("--relabel-gpt", res.stderr)
        self.assertFalse(self.log_file.exists())

    def test_full_write_and_esp_only_backup_with_yes(self) -> None:
        res = self._run(
            "--esp-dev", str(self.esp_part),
            "--macos-dev", str(self.mac_part),
            "--dir", str(self.img_dir),
            "--no-identity",
            "--yes",
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("Flashing and read-back verification succeeded", res.stdout)
        ops = self.log_file.read_text(encoding="utf-8")
        self.assertIn(f"of={self.esp_part}", ops)
        self.assertIn(f"of={self.mac_part}", ops)
        self.assertNotIn("sgdisk", ops)

        # Now run --esp-only --yes and verify backup is created
        bak = self.root / "efi-bak"
        res2 = self._run(
            "--esp-dev", str(self.esp_part),
            "--esp-only",
            "--no-identity",
            "--backup-dir", str(bak),
            "--dir", str(self.img_dir),
            "--yes",
        )
        self.assertEqual(res2.returncode, 0, res2.stderr + res2.stdout)
        self.assertTrue((bak / "MAC27EFI.backup.img.zst").is_file())

    @unittest.skipUnless(shutil.which("mformat") and shutil.which("mcopy"), "mtools required for FAT32 identity test")
    def test_first_flash_generates_identity_and_esp_only_inherits_it(self) -> None:
        import sys
        sys.path.insert(0, str(ROOT / "tools"))
        import identity as id_mod

        # Build a real 1 GiB FAT32 MAC27EFI.img containing a minimal generic kernel-rw2.macho.adt
        chosen = id_mod.AdtNode(
            props=[
                id_mod.AdtProp("name", b"chosen\0"),
                id_mod.AdtProp("unique-chip-id", b"\x01" + bytes(7)),
                id_mod.AdtProp("nvram-bank-size", struct.pack("<I", 8192)),
                id_mod.AdtProp("nvram-bank-count", struct.pack("<I", 1)),
                id_mod.AdtProp("nvram-current-bank", struct.pack("<I", 0)),
                id_mod.AdtProp("nvram-proxy-data", b"\x00" * 8192),
            ],
            children=[],
        )
        generic_adt = id_mod.serialize_adt(
            id_mod.AdtNode(
                props=[id_mod.AdtProp("name", b"device-tree\0"), id_mod.AdtProp("model", b"Mac17,11\0")],
                children=[chosen],
            )
        )
        fat_raw = self.root / "real_esp.fat"
        adt_tmp = self.root / "kernel-rw2.macho.adt"
        adt_tmp.write_bytes(generic_adt)
        subprocess.run(
            [
                "mformat", "-i", str(fat_raw), "-C", "-F", "-T", str(ESP_BYTES // 512),
                "-c", "8", "-R", "32", "-L", "2048", "-H", "2048",
                "-N", f"0x{self.layout['esp_serial']}", "-v", "MAC27EFI", "::",
            ],
            check=True,
        )
        for d in ("::/EFI", "::/EFI/UniXNU", "::/EFI/UniXNU/Payloads"):
            subprocess.run(["mmd", "-i", str(fat_raw), d], check=True)
        subprocess.run(["mcopy", "-i", str(fat_raw), str(adt_tmp), "::/EFI/UniXNU/Payloads/kernel-rw2.macho.adt"], check=True)
        subprocess.run(["zstd", "-q", "-f", "-1", str(fat_raw), "-o", str(self.img_dir / "MAC27EFI.img.zst")], check=True)
        fat_raw.unlink()
        (self.img_dir / "SHA256SUMS").write_text(
            f"{_sha256(self.img_dir / 'MAC27EFI.img.zst')}  MAC27EFI.img.zst\n"
            f"{_sha256(self.img_dir / 'layout.json')}  layout.json\n",
            encoding="utf-8",
        )

        # 1. First full flash generates a fresh per-device IDENTITY.BIN and patches kernel-rw2.macho.adt
        res1 = self._run(
            "--esp-dev", str(self.esp_part),
            "--macos-dev", str(self.mac_part),
            "--dir", str(self.img_dir),
            "--yes",
        )
        self.assertEqual(res1.returncode, 0, res1.stderr + res1.stdout)
        id1_path = self.root / "id1.bin"
        adt1_path = self.root / "adt1.bin"
        subprocess.run(["mcopy", "-n", "-i", str(self.esp_part), "::/EFI/UniXNU/IDENTITY.BIN", str(id1_path)], check=True)
        subprocess.run(["mcopy", "-n", "-i", str(self.esp_part), "::/EFI/UniXNU/Payloads/kernel-rw2.macho.adt", str(adt1_path)], check=True)
        id1 = id1_path.read_bytes()
        self.assertEqual(len(id1), 64)
        self.assertEqual(id_mod.extract_from_adt(adt1_path.read_bytes()), id1)

        # 2. Subsequent --esp-only update MUST inherit the exact same identity!
        res2 = self._run(
            "--esp-dev", str(self.esp_part),
            "--esp-only",
            "--no-backup",
            "--dir", str(self.img_dir),
            "--yes",
        )
        self.assertEqual(res2.returncode, 0, res2.stderr + res2.stdout)
        self.assertIn("inherit existing tablet identity", res2.stdout)
        id2_path = self.root / "id2.bin"
        adt2_path = self.root / "adt2.bin"
        subprocess.run(["mcopy", "-n", "-i", str(self.esp_part), "::/EFI/UniXNU/IDENTITY.BIN", str(id2_path)], check=True)
        subprocess.run(["mcopy", "-n", "-i", str(self.esp_part), "::/EFI/UniXNU/Payloads/kernel-rw2.macho.adt", str(adt2_path)], check=True)
        self.assertEqual(id2_path.read_bytes(), id1)
        self.assertEqual(id_mod.extract_from_adt(adt2_path.read_bytes()), id1)

        # 3. Legacy tablet upgrade (IDENTITY.BIN absent, only personalized ADT present) STILL recovers id1!
        subprocess.run(["mdel", "-i", str(self.esp_part), "::/EFI/UniXNU/IDENTITY.BIN"], check=True)
        res3 = self._run(
            "--esp-dev", str(self.esp_part),
            "--esp-only",
            "--no-backup",
            "--dir", str(self.img_dir),
            "--yes",
        )
        self.assertEqual(res3.returncode, 0, res3.stderr + res3.stdout)
        self.assertIn("inherit existing tablet identity", res3.stdout)
        id3_path = self.root / "id3.bin"
        subprocess.run(["mcopy", "-n", "-i", str(self.esp_part), "::/EFI/UniXNU/IDENTITY.BIN", str(id3_path)], check=True)
        self.assertEqual(id3_path.read_bytes(), id1)


if __name__ == "__main__":
    unittest.main()
