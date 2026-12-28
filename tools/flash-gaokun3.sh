#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Safe Linux flashing helper for Huawei MateBook E Go (gaokun3) macOS 27.3.1 (26C91).
#
# By default this script runs in READ-ONLY PREFLIGHT mode and never modifies GPT
# tables or writes to any disk. Pass --yes explicitly to perform flashing.
#
# Examples:
#   # 1. Read-only preflight (safe default, writes nothing):
#   sudo ./flash-gaokun3.sh --esp-dev /dev/nvme0n1p5 --macos-dev /dev/nvme0n1p6 --dir .
#
#   # 2. Full first-time install (EFI + 4-volume APFS Shared.raw):
#   sudo ./flash-gaokun3.sh --esp-dev /dev/nvme0n1p5 --macos-dev /dev/nvme0n1p6 --dir . --yes
#
#   # 3. Kernel/driver update only (verifies existing APFS container, backs up old EFI):
#   sudo ./flash-gaokun3.sh --esp-dev /dev/nvme0n1p5 --esp-only --dir . --yes

set -euo pipefail

ESP_DEV=""
MACOS_DEV=""
IMG_DIR="."
ESP_ONLY=0
DO_WRITE=0
EXPLICIT_DRY_RUN=0
RELABEL_GPT=0
BACKUP_DIR=""
NO_BACKUP=0
IDENTITY_FILE=""
NO_IDENTITY=0

usage() {
  cat <<'EOF'
Usage:
  sudo flash-gaokun3.sh --esp-dev <ESP_PART> [--macos-dev <APFS_PART> | --esp-only] [options]

Default mode is READ-ONLY PREFLIGHT (no disk or GPT changes). Pass --yes to write.

Options:
  --esp-dev <DEV>, --esp <DEV>      Target 1 GiB FAT32 MAC27EFI partition (e.g. /dev/nvme0n1p5)
  --macos-dev <DEV>, --macos <DEV>  Target Apple_APFS macOS partition (e.g. /dev/nvme0n1p6)
  --esp-only                        Update MAC27EFI only (verifies existing APFS container first)
  --dir <DIR>                       Directory with MAC27EFI.img.zst, layout.json, SHA256SUMS, and Shared.raw.zst* (default: .)
  --identity <FILE>                 Use an existing 64-byte IDENTITY.BIN v2 (default: inherit from old ESP or generate once)
  --no-identity                     Diagnostic only: keep generic placeholder ADT without per-device Serial/MLB/ROM/ECID
  --yes                             Confirm writing after all preflight checks pass
  --dry-run                         Explicit read-only preflight (default; conflicts with --yes)
  --relabel-gpt                     Explicitly allow sgdisk to set EF00/MAC27EFI and AF0A/macOS GPT metadata
  --backup-dir <DIR>                Directory for old MAC27EFI backup in --esp-only mode (default: ./esp-backup-<timestamp>)
  --no-backup                       Skip old MAC27EFI backup in --esp-only mode
  -h, --help                        Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --esp|--esp-dev)
      [ $# -ge 2 ] || { echo "Error: $1 requires a device path." >&2; exit 2; }
      [ -z "$ESP_DEV" ] || { echo "Error: duplicate --esp/--esp-dev option." >&2; exit 2; }
      ESP_DEV="$2"; shift 2 ;;
    --macos|--macos-dev)
      [ $# -ge 2 ] || { echo "Error: $1 requires a device path." >&2; exit 2; }
      [ -z "$MACOS_DEV" ] || { echo "Error: duplicate --macos/--macos-dev option." >&2; exit 2; }
      MACOS_DEV="$2"; shift 2 ;;
    --esp-only) ESP_ONLY=1; shift ;;
    --dir)
      [ $# -ge 2 ] || { echo "Error: --dir requires a path." >&2; exit 2; }
      IMG_DIR="$2"; shift 2 ;;
    --identity)
      [ $# -ge 2 ] || { echo "Error: --identity requires a file path." >&2; exit 2; }
      [ -z "$IDENTITY_FILE" ] || { echo "Error: duplicate --identity option." >&2; exit 2; }
      IDENTITY_FILE="$2"; shift 2 ;;
    --no-identity) NO_IDENTITY=1; shift ;;
    --yes) DO_WRITE=1; shift ;;
    --dry-run) EXPLICIT_DRY_RUN=1; shift ;;
    --relabel-gpt) RELABEL_GPT=1; shift ;;
    --backup-dir)
      [ $# -ge 2 ] || { echo "Error: --backup-dir requires a path." >&2; exit 2; }
      BACKUP_DIR="$2"; shift 2 ;;
    --no-backup) NO_BACKUP=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Error: unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ "$DO_WRITE" -eq 1 ] && [ "$EXPLICIT_DRY_RUN" -eq 1 ]; then
  echo "Error: --yes and --dry-run cannot be used together." >&2
  exit 2
fi
if [ "$NO_IDENTITY" -eq 1 ] && [ -n "$IDENTITY_FILE" ]; then
  echo "Error: --identity and --no-identity cannot be used together." >&2
  exit 2
fi
[ -n "$ESP_DEV" ] || { echo "Error: --esp-dev (or --esp) is required." >&2; usage >&2; exit 2; }
if [ "$ESP_ONLY" -eq 0 ] && [ -z "$MACOS_DEV" ]; then
  echo "Error: specify --macos-dev <DEV> (or --macos <DEV>) or pass --esp-only." >&2
  usage >&2
  exit 2
fi
if [ "$DO_WRITE" -eq 1 ] && [ "$(id -u)" -ne 0 ] && [ "${GK3_FLASH_ALLOW_NONROOT:-0}" != "1" ]; then
  echo "Error: run as root (sudo) with --yes to write block devices." >&2
  exit 1
fi

REQ_TOOLS=(python3 lsblk blockdev findmnt zstd dd sha256sum)
if [ "$RELABEL_GPT" -eq 1 ]; then
  REQ_TOOLS+=(sgdisk)
fi
for cmd in "${REQ_TOOLS[@]}"; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "Error: missing required tool '$cmd'" >&2; exit 1; }
done

check_block_and_unmounted() {
  local dev="$1"
  if [ "${GK3_FLASH_TEST_MOCK_DEV:-0}" = "1" ]; then
    [ -e "$dev" ] || { echo "Error: mock target $dev does not exist." >&2; exit 1; }
  else
    [ -b "$dev" ] || { echo "Error: $dev is not a block device." >&2; exit 1; }
  fi
  local dtype
  dtype="$(lsblk -ndo TYPE "$dev" 2>/dev/null | head -n 1 || true)"
  if [ "$dtype" != "part" ]; then
    echo "Error: $dev must be a partition (lsblk TYPE='part'), got '${dtype:-unknown}'." >&2
    exit 1
  fi
  local rc=0
  findmnt -rn -S "$dev" >/dev/null 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    echo "Error: $dev is currently mounted. Unmount it first." >&2
    exit 1
  elif [ "$rc" -ne 1 ]; then
    echo "Error: findmnt failed (exit $rc) checking $dev; refusing to continue." >&2
    exit 1
  fi
}

part_parent_disk() {
  local dev="$1"
  local pk
  pk="$(lsblk -ndo PKNAME "$dev" 2>/dev/null | head -n 1 || true)"
  [ -n "$pk" ] || { echo "Error: cannot resolve parent disk for $dev." >&2; exit 1; }
  if [ "${GK3_FLASH_TEST_MOCK_DEV:-0}" = "1" ] && [ -e "$pk" ]; then
    printf '%s\n' "$pk"
  else
    printf '/dev/%s\n' "$pk"
  fi
}

part_number() {
  local dev="$1"
  if [ -r "/sys/class/block/$(basename "$dev")/partition" ]; then
    cat "/sys/class/block/$(basename "$dev")/partition"
    return
  fi
  local pn
  pn="$(lsblk -ndo PARTN "$dev" 2>/dev/null | head -n 1 || true)"
  [ -n "$pn" ] || { echo "Error: cannot determine GPT partition number for $dev." >&2; exit 1; }
  printf '%s\n' "$pn"
}

ESP_IMG="$IMG_DIR/MAC27EFI.img.zst"
LAYOUT_JSON="$IMG_DIR/layout.json"
SUMS_FILE="$IMG_DIR/SHA256SUMS"
SHARED_SUMS_FILE="$IMG_DIR/Shared.raw.zst.sha256"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IDENTITY_TOOL=""
if [ -f "$IMG_DIR/identity.py" ]; then
  IDENTITY_TOOL="$IMG_DIR/identity.py"
elif [ -f "$SCRIPT_DIR/identity.py" ]; then
  IDENTITY_TOOL="$SCRIPT_DIR/identity.py"
fi

[ -f "$ESP_IMG" ] || { echo "Error: missing $ESP_IMG" >&2; exit 1; }
[ -f "$LAYOUT_JSON" ] || { echo "Error: missing $LAYOUT_JSON" >&2; exit 1; }
[ -f "$SUMS_FILE" ] || { echo "Error: missing $SUMS_FILE (required for integrity verification)." >&2; exit 1; }

WORK_TMP="$(mktemp -d "${TMPDIR:-/tmp}/gk3-flash.XXXXXX")"
cleanup() {
  if [ -d "$WORK_TMP/mnt" ] && findmnt -rn "$WORK_TMP/mnt" >/dev/null 2>&1; then
    umount "$WORK_TMP/mnt" 2>/dev/null || true
  fi
  rm -rf "$WORK_TMP"
}
trap cleanup EXIT

probe_existing_identity() {
  local dev="$1"
  local out_id="$2"
  rm -f "$out_id"
  if command -v mcopy >/dev/null 2>&1; then
    if mcopy -n -i "$dev" "::/EFI/UniXNU/IDENTITY.BIN" "$out_id" >/dev/null 2>&1; then
      if python3 -B "$IDENTITY_TOOL" inspect "$out_id" >/dev/null 2>&1; then
        return 0
      fi
      rm -f "$out_id"
    fi
    local cand adt_tmp="$WORK_TMP/old.adt"
    for cand in "EFI/UniXNU/Payloads/kernel-rw2.macho.adt" "EFI/UniXNU/Payloads/kernel-d31.macho.adt"; do
      rm -f "$adt_tmp"
      if mcopy -n -i "$dev" "::/$cand" "$adt_tmp" >/dev/null 2>&1; then
        if python3 -B "$IDENTITY_TOOL" extract-adt --adt "$adt_tmp" --out "$out_id" >/dev/null 2>&1; then
          return 0
        fi
      fi
    done
    return 1
  fi
  if [ "$(id -u)" -eq 0 ] && command -v mount >/dev/null 2>&1; then
    mkdir -p "$WORK_TMP/mnt"
    if mount -t vfat -o ro "$dev" "$WORK_TMP/mnt" >/dev/null 2>&1; then
      local found=1
      if [ -f "$WORK_TMP/mnt/EFI/UniXNU/IDENTITY.BIN" ] && \
         python3 -B "$IDENTITY_TOOL" inspect "$WORK_TMP/mnt/EFI/UniXNU/IDENTITY.BIN" >/dev/null 2>&1; then
        cp "$WORK_TMP/mnt/EFI/UniXNU/IDENTITY.BIN" "$out_id"
        found=0
      else
        local cand
        for cand in "EFI/UniXNU/Payloads/kernel-rw2.macho.adt" "EFI/UniXNU/Payloads/kernel-d31.macho.adt"; do
          if [ -f "$WORK_TMP/mnt/$cand" ] && \
             python3 -B "$IDENTITY_TOOL" extract-adt --adt "$WORK_TMP/mnt/$cand" --out "$out_id" >/dev/null 2>&1; then
            found=0
            break
          fi
        done
      fi
      umount "$WORK_TMP/mnt" >/dev/null 2>&1 || true
      return "$found"
    fi
  fi
  return 1
}

echo "[preflight] Checking target devices and mount state..."
check_block_and_unmounted "$ESP_DEV"
ESP_DISK="$(part_parent_disk "$ESP_DEV")"
ESP_NUM="$(part_number "$ESP_DEV")"
ESP_BYTES="$(blockdev --getsize64 "$ESP_DEV")"
if [ "$ESP_BYTES" -ne 1073741824 ]; then
  echo "Error: $ESP_DEV size is $ESP_BYTES bytes; expected exactly 1073741824 bytes (1 GiB)." >&2
  exit 1
fi

if [ -n "$MACOS_DEV" ]; then
  check_block_and_unmounted "$MACOS_DEV"
  [ "$(readlink -f "$ESP_DEV")" != "$(readlink -f "$MACOS_DEV")" ] || {
    echo "Error: --esp-dev and --macos-dev must be different partitions." >&2; exit 1;
  }
  MACOS_DISK="$(part_parent_disk "$MACOS_DEV")"
  MACOS_NUM="$(part_number "$MACOS_DEV")"
  if [ "$(readlink -f "$ESP_DISK")" != "$(readlink -f "$MACOS_DISK")" ]; then
    echo "Error: --esp-dev ($ESP_DISK) and --macos-dev ($MACOS_DISK) must be on the same NVMe disk." >&2
    exit 1
  fi
fi

# Run strict Python preflight for layout.json, SHA256SUMS, Shared.raw.zst.sha256,
# split part sequence, zstd stream integrity, FAT32 BPB, APFS NXSB superblock,
# and GPT non-overlap / type / label checks.
echo "[preflight] Verifying checksums, compressed streams, APFS NXSB, and GPT metadata..."
PREFLIGHT_INFO="$(python3 - "$IMG_DIR" "$ESP_DEV" "${MACOS_DEV:-}" "$ESP_DISK" "$ESP_NUM" "${MACOS_NUM:-}" "$ESP_ONLY" "$RELABEL_GPT" <<'PY'
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import uuid
import zlib
from pathlib import Path

img_dir = Path(sys.argv[1])
esp_dev = Path(sys.argv[2])
macos_dev = Path(sys.argv[3]) if sys.argv[3] else None
esp_disk = Path(sys.argv[4])
esp_num = int(sys.argv[5])
macos_num = int(sys.argv[6]) if sys.argv[6] else None
esp_only = sys.argv[7] == "1"
relabel_gpt = sys.argv[8] == "1"

ESP_TYPE = uuid.UUID("C12A7328-F81F-11D2-BA4B-00A0C93EC93B").bytes_le
APFS_TYPE = uuid.UUID("7C3457EF-0000-11AA-AA11-00306543ECAC").bytes_le

def fail(msg: str) -> None:
    print(f"Error: {msg}", file=sys.stderr)
    sys.exit(1)

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()

def parse_sha256_file(path: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        m = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?(.+)", line)
        if not m:
            fail(f"malformed checksum line {lineno} in {path}")
        digest, name = m.group(1).lower(), m.group(2).strip()
        if "/" in name or "\\" in name:
            fail(f"checksum file {path} line {lineno} contains unsafe path prefix: {name}")
        if name in entries:
            fail(f"duplicate entry '{name}' in {path}")
        entries[name] = digest
    if not entries:
        fail(f"empty checksum file: {path}")
    return entries

def apfs_fletcher64_ok(block: bytes) -> bool:
    if len(block) != 4096:
        return False
    c1, c2 = struct.unpack_from("<II", block, 0)
    a = b = 0
    for w in struct.unpack_from("<1022I", block, 8):
        a += w
        b += a
    mask = 0xFFFFFFFF
    lo = mask - (a + b) % mask
    hi = mask - (a + lo) % mask
    return (c1, c2) == (lo, hi)

def check_nxsb(block: bytes, expected_bytes: int, expected_container: str, label: str) -> None:
    if len(block) != 4096:
        fail(f"{label}: could not read 4096-byte APFS superblock")
    if not apfs_fletcher64_ok(block):
        fail(f"{label}: invalid APFS NXSB Fletcher-64 checksum")
    magic, blk_size, blk_count = struct.unpack_from("<4sIQ", block, 32)
    if magic != b"NXSB" or blk_size != 4096:
        fail(f"{label}: missing APFS NXSB magic or wrong block size ({magic!r}, {blk_size})")
    if blk_count != expected_bytes // 4096:
        fail(f"{label}: APFS container blocks {blk_count} != expected {expected_bytes // 4096}")
    got_uuid = str(uuid.UUID(bytes=block[72:88])).upper()
    if got_uuid != expected_container.upper():
        fail(f"{label}: APFS container UUID {got_uuid} != layout.json {expected_container.upper()}")

# 1. Validate layout.json structure
try:
    layout = json.loads((img_dir / "layout.json").read_text(encoding="utf-8"))
except Exception as exc:
    fail(f"invalid layout.json: {exc}")

for key in ("os", "data", "app", "systemos", "container", "esp_guid", "store_guid"):
    val = layout.get(key)
    if not isinstance(val, str):
        fail(f"layout.json missing string field '{key}'")
    try:
        uuid.UUID(val)
    except ValueError:
        fail(f"layout.json invalid UUID for '{key}': {val}")

need_bytes = layout.get("bytes")
if type(need_bytes) is not int or need_bytes <= 0 or need_bytes % 4096 != 0:
    fail(f"layout.json invalid bytes value: {need_bytes!r}")

esp_serial_hex = layout.get("esp_serial")
if not isinstance(esp_serial_hex, str) or not re.fullmatch(r"[0-9a-fA-F]{8}", esp_serial_hex):
    fail(f"layout.json invalid esp_serial: {esp_serial_hex!r}")
esp_serial = int(esp_serial_hex, 16)

# 2. Validate SHA256SUMS (required for MAC27EFI.img.zst and layout.json)
sums = parse_sha256_file(img_dir / "SHA256SUMS")
for req_name in ("MAC27EFI.img.zst", "layout.json"):
    if req_name not in sums:
        fail(f"SHA256SUMS is missing required entry '{req_name}'")
for name, expected in sums.items():
    target = img_dir / name
    if not target.is_file():
        if name in ("MAC27EFI.img.zst", "layout.json"):
            fail(f"missing file referenced by SHA256SUMS: {target}")
        continue
    actual = sha256_file(target)
    if actual != expected:
        fail(f"SHA-256 mismatch for {name}: expected {expected}, got {actual}")

# 3. Stream-verify MAC27EFI.img.zst decompression, exact 1 GiB size, and FAT32 BPB
esp_img = img_dir / "MAC27EFI.img.zst"
p = subprocess.Popen(["zstd", "-dc", str(esp_img)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
esp_hash = hashlib.sha256()
esp_total = 0
bpb = bytearray()
assert p.stdout is not None and p.stderr is not None
while chunk := p.stdout.read(1 << 20):
    if len(bpb) < 512:
        bpb.extend(chunk[: 512 - len(bpb)])
    esp_hash.update(chunk)
    esp_total += len(chunk)
err_msg = p.stderr.read().decode("utf-8", "replace").strip()
if p.wait() != 0:
    fail(f"MAC27EFI.img.zst decompression failed: {err_msg}")
if esp_total != 1073741824:
    fail(f"decompressed MAC27EFI.img size is {esp_total} bytes; expected 1073741824 bytes")
if len(bpb) != 512 or bpb[510:512] != b"\x55\xaa" or bpb[71:90] != b"MAC27EFI   FAT32   ":
    fail("decompressed MAC27EFI.img does not have a valid MAC27EFI FAT32 BPB")
if struct.unpack_from("<I", bpb, 67)[0] != esp_serial:
    fail("decompressed MAC27EFI.img FAT serial does not match layout.json esp_serial")
esp_raw_sha = esp_hash.hexdigest()

# 4. Validate GPT on parent disk (non-overlapping, valid CRCs, partition type/name)
gpt_needs_relabel = False
discovered_macos_slot = None
if esp_disk.exists():
    try:
        with esp_disk.open("rb") as f:
            mbr = f.read(512)
            hdr = f.read(512)
            if len(hdr) == 512 and hdr[:8] == b"EFI PART":
                hdr_size = struct.unpack_from("<I", hdr, 12)[0]
                hdr_crc = struct.unpack_from("<I", hdr, 16)[0]
                hdr_zero = bytearray(hdr[:hdr_size])
                hdr_zero[16:20] = b"\0\0\0\0"
                if (zlib.crc32(hdr_zero) & 0xFFFFFFFF) != hdr_crc:
                    fail(f"corrupt primary GPT header CRC on {esp_disk}")
                table_lba, part_count, part_stride, arr_crc = struct.unpack_from("<QIII", hdr, 72)
                if part_stride != 128 or part_count == 0 or part_count > 1024:
                    fail(f"unsupported GPT entry layout on {esp_disk}")
                f.seek(table_lba * 512)
                entries = f.read(part_count * part_stride)
                if (zlib.crc32(entries) & 0xFFFFFFFF) != arr_crc:
                    fail(f"corrupt primary GPT partition array CRC on {esp_disk}")
                # Check backup GPT if seekable
                backup_lba = struct.unpack_from("<Q", hdr, 32)[0]
                f.seek(backup_lba * 512)
                bhdr = f.read(512)
                if len(bhdr) == 512 and bhdr[:8] == b"EFI PART":
                    bhdr_crc = struct.unpack_from("<I", bhdr, 16)[0]
                    bhdr_zero = bytearray(bhdr[:hdr_size])
                    bhdr_zero[16:20] = b"\0\0\0\0"
                    if (zlib.crc32(bhdr_zero) & 0xFFFFFFFF) != bhdr_crc:
                        fail(f"corrupt backup GPT header CRC on {esp_disk}")
                    btable_lba, _, _, barr_crc = struct.unpack_from("<QIII", bhdr, 72)
                    f.seek(btable_lba * 512)
                    bentries = f.read(part_count * part_stride)
                    if (zlib.crc32(bentries) & 0xFFFFFFFF) != arr_crc or barr_crc != arr_crc:
                        fail(f"backup GPT partition array mismatch on {esp_disk}")
                parts = []
                by_slot = {}
                for idx in range(part_count):
                    ent = entries[idx * 128 : (idx + 1) * 128]
                    ptype = ent[:16]
                    if ptype == b"\0" * 16:
                        continue
                    lo, hi = struct.unpack_from("<QQ", ent, 32)
                    name = ent[56:128].decode("utf-16le", "ignore").rstrip("\0")
                    slot = idx + 1
                    parts.append((slot, lo, hi, ptype, name))
                    by_slot[slot] = (lo, hi, ptype, name)
                for i in range(len(parts)):
                    for j in range(i):
                        if parts[i][1] <= parts[j][2] and parts[j][1] <= parts[i][2]:
                            fail(f"overlapping GPT partitions {parts[j][0]} and {parts[i][0]} on {esp_disk}")
                if esp_num not in by_slot:
                    fail(f"ESP partition slot {esp_num} not found in GPT on {esp_disk}")
                e_lo, e_hi, e_type, e_name = by_slot[esp_num]
                if e_type != ESP_TYPE or e_name.upper() != "MAC27EFI":
                    gpt_needs_relabel = True
                if macos_num is not None:
                    if macos_num not in by_slot:
                        fail(f"macOS partition slot {macos_num} not found in GPT on {esp_disk}")
                    m_lo, m_hi, m_type, m_name = by_slot[macos_num]
                    if m_type != APFS_TYPE or m_name != "macOS":
                        gpt_needs_relabel = True
                elif esp_only:
                    apfs_matches = [s for (s, lo, hi, pt, nm) in parts if pt == APFS_TYPE and nm == "macOS"]
                    if len(apfs_matches) != 1:
                        fail(
                            f"--esp-only expected 1 Apple_APFS 'macOS' partition on {esp_disk}, found {len(apfs_matches)}; "
                            "pass --macos-dev <DEV> explicitly to verify the target APFS container"
                        )
                    discovered_macos_slot = apfs_matches[0]
                    m_lo, m_hi, _, _ = by_slot[discovered_macos_slot]
                    if (m_hi - m_lo + 1) * 512 != need_bytes:
                        fail(
                            f"existing macOS partition p{discovered_macos_slot} size {(m_hi - m_lo + 1) * 512} B "
                            f"!= layout.json {need_bytes} B; refusing to overwrite EFI"
                        )
                    f.seek(m_lo * 512)
                    check_nxsb(f.read(4096), need_bytes, layout["container"], f"existing APFS p{discovered_macos_slot}")
    except PermissionError:
        fail(f"cannot read GPT from {esp_disk} (run preflight with sudo to verify GPT & APFS headers)")

if gpt_needs_relabel and not relabel_gpt:
    fail(
        "target GPT partition type/name does not match EF00/'MAC27EFI' and AF0A/'macOS'. "
        "Re-run with --relabel-gpt to explicitly authorize sgdisk relabeling."
    )

# 5. Full-install vs --esp-only APFS verification
shared_mode = "none"
shared_parts: list[str] = []
if esp_only:
    if macos_dev is not None:
        got_size = int(subprocess.check_output(["blockdev", "--getsize64", str(macos_dev)], text=True).strip())
        if got_size != need_bytes:
            fail(f"existing {macos_dev} size {got_size} B != layout.json {need_bytes} B; refusing to overwrite EFI")
        with macos_dev.open("rb") as f:
            check_nxsb(f.read(4096), need_bytes, layout["container"], f"existing {macos_dev}")
    elif discovered_macos_slot is None:
        fail("--esp-only could not verify existing APFS container; pass --macos-dev <DEV>")
else:
    assert macos_dev is not None
    got_size = int(subprocess.check_output(["blockdev", "--getsize64", str(macos_dev)], text=True).strip())
    if got_size != need_bytes:
        fail(f"{macos_dev} size is {got_size} bytes; layout.json requires exactly {need_bytes} bytes")
    shared_sums_path = img_dir / "Shared.raw.zst.sha256"
    if not shared_sums_path.is_file():
        fail(f"missing {shared_sums_path} (required to verify Shared.raw.zst integrity)")
    shared_sums = parse_sha256_file(shared_sums_path)
    if "Shared.raw.zst" not in shared_sums:
        fail("Shared.raw.zst.sha256 is missing the whole-stream 'Shared.raw.zst' checksum")
    single = img_dir / "Shared.raw.zst"
    listed_parts = sorted(k for k in shared_sums if k.startswith("Shared.raw.zst.part-"))
    found_parts = sorted(p.name for p in img_dir.glob("Shared.raw.zst.part-*") if p.is_file())
    if single.is_file():
        shared_mode = "single"
        actual = sha256_file(single)
        if actual != shared_sums["Shared.raw.zst"]:
            fail(f"Shared.raw.zst SHA-256 mismatch: expected {shared_sums['Shared.raw.zst']}, got {actual}")
        stream_paths = [single]
    elif found_parts or listed_parts:
        shared_mode = "split"
        if not listed_parts:
            fail("Shared.raw.zst.sha256 lists no Shared.raw.zst.part-* entries for split archive")
        if found_parts != listed_parts:
            missing = sorted(set(listed_parts) - set(found_parts))
            extra = sorted(set(found_parts) - set(listed_parts))
            fail(f"split part mismatch (missing={missing}, extra={extra})")
        # Ensure contiguous two-letter split suffixes (aa, ab, ac, ...)
        def next_suffix(s: str) -> str:
            chars = list(s)
            i = len(chars) - 1
            while i >= 0:
                if chars[i] != "z":
                    chars[i] = chr(ord(chars[i]) + 1)
                    return "".join(chars)
                chars[i] = "a"
                i -= 1
            return "a" * (len(s) + 1)
        expected_sfx = "aa"
        whole_hash = hashlib.sha256()
        stream_paths = []
        for pname in listed_parts:
            sfx = pname.removeprefix("Shared.raw.zst.part-")
            if sfx != expected_sfx:
                fail(f"non-contiguous split part sequence: expected part-{expected_sfx}, got {pname}")
            expected_sfx = next_suffix(expected_sfx)
            ppath = img_dir / pname
            ph = hashlib.sha256()
            with ppath.open("rb") as pf:
                while chunk := pf.read(1 << 20):
                    ph.update(chunk)
                    whole_hash.update(chunk)
            if ph.hexdigest() != shared_sums[pname]:
                fail(f"SHA-256 mismatch for {pname}: expected {shared_sums[pname]}, got {ph.hexdigest()}")
            stream_paths.append(ppath)
        if whole_hash.hexdigest() != shared_sums["Shared.raw.zst"]:
            fail("concatenated split parts do not match Shared.raw.zst checksum")
        shared_parts = [str(p) for p in stream_paths]
    else:
        fail(f"missing Shared.raw.zst or Shared.raw.zst.part-* in {img_dir}")

    # Stream-decompress Shared.raw.zst* to verify full zstd integrity, exact length, and APFS NXSB
    zproc = subprocess.Popen(["zstd", "-dc"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert zproc.stdin is not None and zproc.stdout is not None and zproc.stderr is not None
    import threading
    feed_err: list[Exception] = []
    def feeder() -> None:
        try:
            for sp in stream_paths:
                with sp.open("rb") as sf:
                    while chunk := sf.read(1 << 20):
                        zproc.stdin.write(chunk)
            zproc.stdin.close()
        except Exception as exc:
            feed_err.append(exc)
    t = threading.Thread(target=feeder, daemon=True)
    t.start()
    apfs_total = 0
    nxsb = bytearray()
    while chunk := zproc.stdout.read(1 << 20):
        if len(nxsb) < 4096:
            nxsb.extend(chunk[: 4096 - len(nxsb)])
        apfs_total += len(chunk)
    t.join()
    zerr = zproc.stderr.read().decode("utf-8", "replace").strip()
    if feed_err or zproc.wait() != 0:
        fail(f"Shared.raw.zst decompression failed: {zerr or feed_err[0]}")
    if apfs_total != need_bytes:
        fail(f"decompressed Shared.raw size is {apfs_total} bytes; layout.json requires {need_bytes} bytes")
    check_nxsb(bytes(nxsb), need_bytes, layout["container"], "decompressed Shared.raw")

print(json.dumps({
    "need_bytes": need_bytes,
    "container": layout["container"],
    "esp_raw_sha": esp_raw_sha,
    "shared_mode": shared_mode,
    "shared_parts": shared_parts,
    "gpt_needs_relabel": gpt_needs_relabel,
}))
PY
)"

NEED_BYTES="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["need_bytes"])' "$PREFLIGHT_INFO")"
CONTAINER_UUID="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["container"])' "$PREFLIGHT_INFO")"
ESP_RAW_SHA="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["esp_raw_sha"])' "$PREFLIGHT_INFO")"
SHARED_MODE="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["shared_mode"])' "$PREFLIGHT_INFO")"

RESOLVED_IDENTITY="$WORK_TMP/IDENTITY.BIN"
IDENTITY_SUMMARY=""
if [ "$NO_IDENTITY" -eq 1 ]; then
  IDENTITY_SUMMARY="disabled (--no-identity, generic placeholder ADT)"
else
  [ -n "$IDENTITY_TOOL" ] || {
    echo "Error: missing identity.py alongside $IMG_DIR or $SCRIPT_DIR (pass --no-identity to skip per-device identity)." >&2
    exit 1
  }
  if [ -n "$IDENTITY_FILE" ]; then
    [ -f "$IDENTITY_FILE" ] || { echo "Error: missing --identity file: $IDENTITY_FILE" >&2; exit 1; }
    desc="$(python3 -B "$IDENTITY_TOOL" inspect "$IDENTITY_FILE")"
    cp "$IDENTITY_FILE" "$RESOLVED_IDENTITY"
    chmod 600 "$RESOLVED_IDENTITY"
    IDENTITY_SUMMARY="provided $IDENTITY_FILE ($desc)"
  elif probe_existing_identity "$ESP_DEV" "$RESOLVED_IDENTITY"; then
    chmod 600 "$RESOLVED_IDENTITY"
    desc="$(python3 -B "$IDENTITY_TOOL" inspect "$RESOLVED_IDENTITY")"
    IDENTITY_SUMMARY="inherit existing tablet identity ($desc)"
  else
    rm -f "$RESOLVED_IDENTITY"
    IDENTITY_SUMMARY="will generate fresh per-device IDENTITY.BIN on write"
  fi
fi

echo "Preflight summary (ALL CHECKS PASSED):"
echo "  MAC27EFI  : $ESP_DEV ($ESP_BYTES bytes) <- $ESP_IMG"
if [ "$ESP_ONLY" -eq 0 ]; then
  echo "  macOS     : $MACOS_DEV ($NEED_BYTES bytes, container $CONTAINER_UUID) <- $IMG_DIR/Shared.raw.zst* ($SHARED_MODE)"
else
  echo "  macOS     : preserved (verified container $CONTAINER_UUID, $NEED_BYTES bytes)"
fi
echo "  Identity  : $IDENTITY_SUMMARY"
if [ "$RELABEL_GPT" -eq 1 ]; then
  echo "  GPT edit  : authorized (--relabel-gpt)"
else
  echo "  GPT edit  : none (existing partition types/names already match)"
fi

if [ "$DO_WRITE" -eq 0 ]; then
  echo "[preflight] Read-only check passed. No disk or GPT changes were made. Re-run with --yes to flash."
  exit 0
fi

# Resolve/generate the final 64-byte IDENTITY.BIN before writing anything.
if [ "$NO_IDENTITY" -eq 0 ] && [ ! -f "$RESOLVED_IDENTITY" ]; then
  python3 -B "$IDENTITY_TOOL" generate --out "$RESOLVED_IDENTITY"
fi

# Backup existing MAC27EFI before overwriting in --esp-only mode
if [ "$ESP_ONLY" -eq 1 ] && [ "$NO_BACKUP" -eq 0 ]; then
  BACKUP_DIR="${BACKUP_DIR:-./esp-backup-$(date +%Y%m%d-%H%M%S)}"
  mkdir -p "$BACKUP_DIR"
  echo "[backup] Saving current $ESP_DEV -> $BACKUP_DIR/MAC27EFI.backup.img.zst..."
  dd if="$ESP_DEV" bs=4M count=256 status=none | zstd -T0 -3 -o "$BACKUP_DIR/MAC27EFI.backup.img.zst"
fi

# Optional explicit GPT relabeling (only when user passed --relabel-gpt)
if [ "$RELABEL_GPT" -eq 1 ]; then
  echo "[gpt] Labeling $ESP_DEV as MAC27EFI (type EF00)..."
  sgdisk -t "${ESP_NUM}:ef00" -c "${ESP_NUM}:MAC27EFI" "$ESP_DISK" >/dev/null
  if [ "$ESP_ONLY" -eq 0 ]; then
    echo "[gpt] Labeling $MACOS_DEV as macOS (type AF0A / Apple_APFS)..."
    sgdisk -t "${MACOS_NUM}:af0a" -c "${MACOS_NUM}:macOS" "$ESP_DISK" >/dev/null
  fi
  partprobe "$ESP_DISK" 2>/dev/null || true
fi

if [ "$NO_IDENTITY" -eq 0 ] && command -v mcopy >/dev/null 2>&1; then
  echo "[identity] Personalizing MAC27EFI.img offline with per-device IDENTITY.BIN..."
  PATCHED_ESP="$WORK_TMP/MAC27EFI.patched.img"
  zstd -dc "$ESP_IMG" > "$PATCHED_ESP"
  ADT_REL=""
  for cand in "EFI/UniXNU/Payloads/kernel-rw2.macho.adt" "EFI/UniXNU/Payloads/kernel-d31.macho.adt"; do
    if mcopy -n -i "$PATCHED_ESP" "::/$cand" "$WORK_TMP/base.adt" >/dev/null 2>&1; then
      ADT_REL="$cand"
      break
    fi
  done
  if [ -n "$ADT_REL" ]; then
    python3 -B "$IDENTITY_TOOL" patch-adt \
      --identity "$RESOLVED_IDENTITY" \
      --adt-in "$WORK_TMP/base.adt" \
      --adt-out "$WORK_TMP/patched.adt"
    mcopy -o -i "$PATCHED_ESP" "$WORK_TMP/patched.adt" "::/$ADT_REL"
    mcopy -o -i "$PATCHED_ESP" "$RESOLVED_IDENTITY" "::/EFI/UniXNU/IDENTITY.BIN"
    ESP_RAW_SHA="$(sha256sum "$PATCHED_ESP" | awk '{print $1}')"
  else
    echo "Warning: no kernel ADT found inside $ESP_IMG; storing IDENTITY.BIN only." >&2
    mcopy -o -i "$PATCHED_ESP" "$RESOLVED_IDENTITY" "::/EFI/UniXNU/IDENTITY.BIN"
    ESP_RAW_SHA="$(sha256sum "$PATCHED_ESP" | awk '{print $1}')"
  fi
  echo "[flash] Writing personalized MAC27EFI -> $ESP_DEV..."
  dd if="$PATCHED_ESP" of="$ESP_DEV" bs=4M conv=fsync status=progress
else
  echo "[flash] Writing $ESP_IMG -> $ESP_DEV..."
  zstd -dc "$ESP_IMG" | dd of="$ESP_DEV" bs=4M conv=fsync status=progress
fi

echo "[verify] Read-back verifying $ESP_DEV..."
READBACK_ESP_SHA="$(dd if="$ESP_DEV" bs=4M count=256 status=none | sha256sum | awk '{print $1}')"
if [ "$READBACK_ESP_SHA" != "$ESP_RAW_SHA" ]; then
  echo "Error: post-write readback SHA-256 mismatch on $ESP_DEV (expected $ESP_RAW_SHA, got $READBACK_ESP_SHA)!" >&2
  exit 1
fi

if [ "$NO_IDENTITY" -eq 0 ] && ! command -v mcopy >/dev/null 2>&1; then
  echo "[identity] Personalizing mounted $ESP_DEV with per-device IDENTITY.BIN..."
  mkdir -p "$WORK_TMP/mnt"
  mount -t vfat "$ESP_DEV" "$WORK_TMP/mnt"
  ADT_PATH=""
  for cand in "EFI/UniXNU/Payloads/kernel-rw2.macho.adt" "EFI/UniXNU/Payloads/kernel-d31.macho.adt"; do
    if [ -f "$WORK_TMP/mnt/$cand" ]; then
      ADT_PATH="$WORK_TMP/mnt/$cand"
      break
    fi
  done
  [ -n "$ADT_PATH" ] || { echo "Error: no kernel ADT found on mounted $ESP_DEV" >&2; exit 1; }
  python3 -B "$IDENTITY_TOOL" patch-adt \
    --identity "$RESOLVED_IDENTITY" \
    --adt-in "$ADT_PATH" \
    --adt-out "$ADT_PATH"
  cp "$RESOLVED_IDENTITY" "$WORK_TMP/mnt/EFI/UniXNU/IDENTITY.BIN"
  python3 -B "$IDENTITY_TOOL" extract-adt --adt "$ADT_PATH" --out "$WORK_TMP/verify.id" >/dev/null
  cmp -s "$RESOLVED_IDENTITY" "$WORK_TMP/verify.id" || { echo "Error: post-mount ADT identity readback failed" >&2; exit 1; }
  sync
  umount "$WORK_TMP/mnt"
fi

if [ "$ESP_ONLY" -eq 0 ]; then
  echo "[flash] Writing Shared.raw -> $MACOS_DEV..."
  if [ "$SHARED_MODE" = "single" ]; then
    zstd -dc "$IMG_DIR/Shared.raw.zst" | dd of="$MACOS_DEV" bs=4M conv=fsync status=progress
  else
    cat "$IMG_DIR"/Shared.raw.zst.part-* | zstd -dc | dd of="$MACOS_DEV" bs=4M conv=fsync status=progress
  fi
  echo "[verify] Read-back verifying APFS NXSB superblock on $MACOS_DEV..."
  python3 - "$MACOS_DEV" "$NEED_BYTES" "$CONTAINER_UUID" <<'PY'
import struct, sys, uuid
dev, need_bytes, want = sys.argv[1], int(sys.argv[2]), sys.argv[3].upper()
with open(dev, "rb") as f:
    b = f.read(4096)
c1, c2 = struct.unpack_from("<II", b, 0)
a = c = 0
for w in struct.unpack_from("<1022I", b, 8):
    a += w; c += a
m = 0xFFFFFFFF; lo = m - (a + c) % m; hi = m - (a + lo) % m
magic, bs, cnt = struct.unpack_from("<4sIQ", b, 32)
got = str(uuid.UUID(bytes=b[72:88])).upper()
if (c1, c2) != (lo, hi) or magic != b"NXSB" or bs != 4096 or cnt != need_bytes // 4096 or got != want:
    print(f"Error: post-write APFS NXSB verification failed on {dev} (got uuid={got}, blocks={cnt})", file=sys.stderr)
    sys.exit(1)
PY
fi

sync
echo "[done] Flashing and read-back verification succeeded!"
echo "       Reboot and choose the UniXNU macOS 27.3.1 entry (speakers, mic, and Iris video decode are pre-installed)."
