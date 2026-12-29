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

safe_umount() {
  local mnt="$1"
  local rc=0
  findmnt -rn "$mnt" >/dev/null 2>&1 || rc=$?
  if [ "$rc" -eq 1 ]; then
    return 0
  elif [ "$rc" -ne 0 ]; then
    echo "Error: findmnt failed (exit $rc) checking $mnt; refusing to continue." >&2
    return 1
  fi
  sync
  if ! umount "$mnt"; then
    echo "Error: failed to unmount $mnt; refusing to continue or delete mount directory." >&2
    return 1
  fi
  rc=0
  findmnt -rn "$mnt" >/dev/null 2>&1 || rc=$?
  if [ "$rc" -ne 1 ]; then
    echo "Error: $mnt is still mounted or mount state uncertain after umount (findmnt exit $rc)." >&2
    return 1
  fi
  return 0
}

cleanup() {
  if [ -n "${WORK_TMP:-}" ] && [ -d "$WORK_TMP/mnt" ]; then
    local rc=0
    findmnt -rn "$WORK_TMP/mnt" >/dev/null 2>&1 || rc=$?
    if [ "$rc" -eq 0 ]; then
      local um_rc=0
      umount "$WORK_TMP/mnt" 2>/dev/null || um_rc=$?
      if [ "$um_rc" -ne 0 ]; then
        echo "Warning: failed to unmount $WORK_TMP/mnt; preserving $WORK_TMP to protect mounted files." >&2
        return 0
      fi
      rc=0
      findmnt -rn "$WORK_TMP/mnt" >/dev/null 2>&1 || rc=$?
    fi
    if [ "$rc" -ne 1 ]; then
      echo "Warning: mount state of $WORK_TMP/mnt is uncertain (findmnt exit $rc); preserving $WORK_TMP." >&2
      return 0
    fi
  fi
  if [ -n "${WORK_TMP:-}" ]; then
    rm -rf "$WORK_TMP"
  fi
}
trap cleanup EXIT

# Inspect an existing ESP (device or image) for IDENTITY.BIN + active-slot ADT.
# Exit codes:
#   0  = valid identity written to $out_id
#   10 = generic / empty ESP (no identity present; safe to generate fresh)
#   2  = corrupt, conflicting, partial/ECID-only identity, or unmount failure (MUST ABORT)
#   other (including 1) = unexpected tool/Python error (MUST ABORT)
probe_existing_identity() {
  local dev="$1"
  local out_id="$2"
  local require_pair="${3:-0}"
  rm -f "$out_id"
  local stage="$WORK_TMP/probe_esp"
  rm -rf "$stage"
  mkdir -p "$stage"
  local mode="none"

  if command -v mcopy >/dev/null 2>&1; then
    mode="mtools"
    # Extract unixnu.toml, IDENTITY.BIN, and candidate/listed ADTs via mtools
    mcopy -n -i "$dev" "::/EFI/UniXNU/unixnu.toml" "$stage/unixnu.toml" >/dev/null 2>&1 || true
    mcopy -n -i "$dev" "::/EFI/UniXNU/IDENTITY.BIN" "$stage/IDENTITY.BIN" >/dev/null 2>&1 || true
    local adt_list
    adt_list="$(python3 - "$stage" <<'PY'
import pathlib, re, sys
stage = pathlib.Path(sys.argv[1])
cands = []
toml_p = stage / "unixnu.toml"
if toml_p.is_file():
    txt = toml_p.read_text("utf-8", "ignore")
    m_def = re.search(r'^\s*default\s*=\s*"([^"]+)"', txt, re.M)
    def_id = m_def.group(1) if m_def else None
    blocks = txt.split("[[entry]]")[1:]
    chosen = None
    for b in blocks:
        mid = re.search(r'^\s*id\s*=\s*"([^"]+)"', b, re.M)
        if def_id and mid and mid.group(1) == def_id:
            chosen = b
            break
    if chosen is None and blocks:
        chosen = blocks[0]
    if chosen:
        mp = re.search(r'^\s*path\s*=\s*"([^"]+)"', chosen, re.M)
        if mp:
            p = mp.group(1).lstrip("/")
            if p == "Payloads/AdspTrial.efi":
                cands.append("EFI/UniXNU/Payloads/kernel-rw2.macho.adt")
            elif p.endswith(".macho"):
                cands.append(f"EFI/UniXNU/{p}.adt")
for fallback in ("EFI/UniXNU/Payloads/kernel-rw2.macho.adt", "EFI/UniXNU/Payloads/kernel-d31.macho.adt"):
    if fallback not in cands:
        cands.append(fallback)
for c in cands:
    print(c)
PY
)"
    local cand idx=0
    while IFS= read -r cand; do
      [ -n "$cand" ] || continue
      if mcopy -n -i "$dev" "::/$cand" "$stage/adt_${idx}.bin" >/dev/null 2>&1; then
        printf '%s\n' "$cand" > "$stage/adt_${idx}.name"
        idx=$((idx + 1))
        break
      fi
    done <<< "$adt_list"
    # If none of menu/rw2/d31 matched, scan ::/EFI/UniXNU/Payloads for any *.adt via mdir
    if [ "$idx" -eq 0 ] && command -v mdir >/dev/null 2>&1; then
      local found_adt
      found_adt="$(mdir -b -i "$dev" "::/EFI/UniXNU/Payloads" 2>/dev/null | tr -d '\r' | grep -i '\.adt$' | head -n 1 || true)"
      if [ -n "$found_adt" ]; then
        found_adt="${found_adt#::/}"
        if mcopy -n -i "$dev" "::/$found_adt" "$stage/adt_0.bin" >/dev/null 2>&1; then
          printf '%s\n' "$found_adt" > "$stage/adt_0.name"
        fi
      fi
    fi
  elif { [ "$(id -u)" -eq 0 ] || [ "${GK3_FLASH_ALLOW_NONROOT:-0}" = "1" ]; } && command -v mount >/dev/null 2>&1; then
    mkdir -p "$WORK_TMP/mnt"
    if mount -t vfat -o ro "$dev" "$WORK_TMP/mnt" >/dev/null 2>&1; then
      mode="mount"
      [ -f "$WORK_TMP/mnt/EFI/UniXNU/unixnu.toml" ] && cp "$WORK_TMP/mnt/EFI/UniXNU/unixnu.toml" "$stage/unixnu.toml"
      [ -f "$WORK_TMP/mnt/EFI/UniXNU/IDENTITY.BIN" ] && cp "$WORK_TMP/mnt/EFI/UniXNU/IDENTITY.BIN" "$stage/IDENTITY.BIN"
      python3 - "$WORK_TMP/mnt" "$stage" <<'PY'
import pathlib, re, shutil, sys
mnt, stage = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
cands = []
toml_p = stage / "unixnu.toml"
if toml_p.is_file():
    txt = toml_p.read_text("utf-8", "ignore")
    m_def = re.search(r'^\s*default\s*=\s*"([^"]+)"', txt, re.M)
    def_id = m_def.group(1) if m_def else None
    blocks = txt.split("[[entry]]")[1:]
    chosen = None
    for b in blocks:
        mid = re.search(r'^\s*id\s*=\s*"([^"]+)"', b, re.M)
        if def_id and mid and mid.group(1) == def_id:
            chosen = b
            break
    if chosen is None and blocks:
        chosen = blocks[0]
    if chosen:
        mp = re.search(r'^\s*path\s*=\s*"([^"]+)"', chosen, re.M)
        if mp:
            p = mp.group(1).lstrip("/")
            if p == "Payloads/AdspTrial.efi":
                cands.append("EFI/UniXNU/Payloads/kernel-rw2.macho.adt")
            elif p.endswith(".macho"):
                cands.append(f"EFI/UniXNU/{p}.adt")
for fb in ("EFI/UniXNU/Payloads/kernel-rw2.macho.adt", "EFI/UniXNU/Payloads/kernel-d31.macho.adt"):
    if fb not in cands:
        cands.append(fb)
payload_dir = mnt / "EFI/UniXNU/Payloads"
if payload_dir.is_dir():
    for p in sorted(payload_dir.glob("*.adt")):
        rel = p.relative_to(mnt).as_posix()
        if rel not in cands:
            cands.append(rel)
for rel in cands:
    src = mnt / rel
    if src.is_file():
        shutil.copyfile(src, stage / "adt_0.bin")
        (stage / "adt_0.name").write_text(rel + "\n", encoding="utf-8")
        break
PY
      if ! safe_umount "$WORK_TMP/mnt"; then
        return 2
      fi
    fi
  fi

  if [ "$mode" = "none" ]; then
    return 10
  fi

  local py_rc=0
  python3 - "$IDENTITY_TOOL" "$stage" "$out_id" "$require_pair" <<'PY' || py_rc=$?
import importlib.util, pathlib, struct, sys

id_path, stage, out_id = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
require_pair = sys.argv[4] == "1"
spec = importlib.util.spec_from_file_location("identity_mod", id_path)
assert spec and spec.loader
id_mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = id_mod
spec.loader.exec_module(id_mod)

bin_path = stage / "IDENTITY.BIN"
adt_path = stage / "adt_0.bin"
adt_name = (stage / "adt_0.name").read_text().strip() if (stage / "adt_0.name").is_file() else "active ADT"

bin_prof = None
if bin_path.is_file():
    raw_bin = bin_path.read_bytes()
    try:
        id_mod.unpack(raw_bin)
        bin_prof = raw_bin
    except Exception as exc:
        print(f"Error: existing EFI/UniXNU/IDENTITY.BIN is corrupt ({exc}); refusing to silently overwrite. Pass --identity <file> or --no-identity explicitly.", file=sys.stderr)
        sys.exit(2)

adt_prof = None
adt_partial = False
adt_ecid = None
if adt_path.is_file():
    raw_adt = adt_path.read_bytes()
    try:
        adt_prof = id_mod.extract_from_adt(raw_adt)
        if adt_prof is None:
            adt_partial = id_mod.has_partial_identity(raw_adt)
            tree = id_mod.parse_adt(raw_adt)
            chosen = next((c for c in tree.children if c.node_name() == "chosen"), None)
            if chosen is not None:
                ec = chosen.get_prop("unique-chip-id")
                if ec and len(ec) == 8 and struct.unpack("<Q", ec)[0] not in (0, 1):
                    adt_ecid = ec
    except Exception as exc:
        print(f"Error: failed to parse existing {adt_name} ({exc}); refusing to silently regenerate identity.", file=sys.stderr)
        sys.exit(2)

if bin_prof is not None and adt_prof is not None:
    if bin_prof != adt_prof:
        print(
            f"Error: existing EFI/UniXNU/IDENTITY.BIN (fp={id_mod.fingerprint(bin_prof)}) conflicts with "
            f"{adt_name} (fp={id_mod.fingerprint(adt_prof)}); pass --identity <file> to choose explicitly.",
            file=sys.stderr,
        )
        sys.exit(2)
    id_mod.write_private_file(out_id, bin_prof)
    sys.exit(0)

if bin_prof is not None:
    if require_pair:
        print(
            f"Error: input ESP image has EFI/UniXNU/IDENTITY.BIN but {adt_name} is not personalized to match it.",
            file=sys.stderr,
        )
        sys.exit(2)
    if adt_ecid is not None and id_mod.unpack(bin_prof)[0] != adt_ecid:
        print(
            f"Error: existing EFI/UniXNU/IDENTITY.BIN ECID conflicts with {adt_name} unique-chip-id; "
            "pass --identity <file> to choose explicitly.",
            file=sys.stderr,
        )
        sys.exit(2)
    id_mod.write_private_file(out_id, bin_prof)
    sys.exit(0)

if adt_prof is not None:
    if require_pair:
        print(
            f"Error: input ESP image has personalized {adt_name} without a matching EFI/UniXNU/IDENTITY.BIN.",
            file=sys.stderr,
        )
        sys.exit(2)
    id_mod.write_private_file(out_id, adt_prof)
    sys.exit(0)

if adt_partial:
    print(
        f"Error: existing {adt_name} carries a partial identity or device ECID without a full IDENTITY.BIN; "
        "refusing to silently regenerate and replace it. Pass --identity <file> or --no-identity explicitly.",
        file=sys.stderr,
    )
    sys.exit(2)

sys.exit(10)
PY
  return "$py_rc"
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
from __future__ import annotations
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

def check_apfs_volumes(dev_path: Path, offset_bytes: int, layout_obj: dict, label: str) -> None:
    """Strictly verify all 4 APFS volume UUIDs (os, data, app, systemos) via container checkpoint + OMAP + APSB."""
    total_blocks = layout_obj["bytes"] // 4096
    with dev_path.open("rb") as f:
        def read_blk(paddr: int) -> bytes:
            if paddr < 0 or paddr >= total_blocks:
                return b""
            f.seek(offset_bytes + paddr * 4096)
            return f.read(4096)

        sb0 = read_blk(0)
        if len(sb0) != 4096 or not apfs_fletcher64_ok(sb0):
            fail(f"{label}: invalid APFS NXSB block 0")
        desc_blocks = struct.unpack_from("<I", sb0, 104)[0]
        desc_base = struct.unpack_from("<Q", sb0, 112)[0]
        if desc_base == 0 or desc_blocks == 0 or desc_blocks >= (1 << 31) or desc_base + desc_blocks > total_blocks:
            fail(f"{label}: missing or unsupported APFS checkpoint descriptor area (base={desc_base}, blocks={desc_blocks})")
        # Find latest valid checkpoint NXSB in descriptor area
        best_sb = sb0
        best_xid = struct.unpack_from("<Q", sb0, 16)[0]
        for i in range(min(desc_blocks, 4096)):
            blk = read_blk(desc_base + i)
            if len(blk) != 4096 or not apfs_fletcher64_ok(blk):
                continue
            if blk[32:36] == b"NXSB":
                xid = struct.unpack_from("<Q", blk, 16)[0]
                if xid >= best_xid:
                    best_xid = xid
                    best_sb = blk
        omap_oid = struct.unpack_from("<Q", best_sb, 160)[0]
        omap_blk = read_blk(omap_oid)
        if omap_oid == 0 or len(omap_blk) != 4096 or not apfs_fletcher64_ok(omap_blk):
            fail(f"{label}: invalid or missing APFS container OMAP block (oid={omap_oid})")
        tree_oid = struct.unpack_from("<Q", omap_blk, 48)[0]
        fs_oids = [struct.unpack_from("<Q", best_sb, 184 + i * 8)[0] for i in range(4)]
        if not all(fs_oids):
            fail(f"{label}: APFS container does not contain all 4 expected volumes (fs_oids={fs_oids})")

        def omap_lookup(node_paddr: int, target_oid: int, depth: int = 0) -> int | None:
            if depth > 8:
                return None
            nb = read_blk(node_paddr)
            if len(nb) != 4096 or not apfs_fletcher64_ok(nb):
                return None
            btn_flags, btn_level, btn_nkeys = struct.unpack_from("<HHI", nb, 32)
            toc_off, toc_len = struct.unpack_from("<HH", nb, 40)
            key_base = 56 + toc_off + toc_len
            val_base = 4096 - (40 if (btn_flags & 1) else 0)
            fixed = bool(btn_flags & 4)
            best_paddr = None
            best_key_xid = -1
            child_paddr = None
            for idx in range(btn_nkeys):
                if fixed:
                    k_off, v_off = struct.unpack_from("<HH", nb, 56 + toc_off + idx * 4)
                else:
                    k_off, _k_len, v_off, _v_len = struct.unpack_from("<HHHH", nb, 56 + toc_off + idx * 8)
                k_oid, k_xid = struct.unpack_from("<QQ", nb, key_base + k_off)
                if btn_level == 0:
                    if k_oid == target_oid and k_xid <= best_xid and k_xid >= best_key_xid:
                        v_flags, _size, paddr = struct.unpack_from("<IIQ", nb, val_base - v_off)
                        best_key_xid = k_xid
                        best_paddr = None if (v_flags & 2) else paddr
                else:
                    if (k_oid, k_xid) <= (target_oid, best_xid):
                        child_paddr = struct.unpack_from("<Q", nb, val_base - v_off)[0]
            if btn_level == 0:
                return best_paddr
            return omap_lookup(child_paddr, target_oid, depth + 1) if child_paddr is not None else None

        roles = ("os", "data", "app", "systemos")
        for role, foid in zip(roles, fs_oids):
            vpaddr = omap_lookup(tree_oid, foid)
            if vpaddr is None:
                fail(f"{label}: could not resolve APFS volume '{role}' (oid={foid}) in container OMAP")
            apsb = read_blk(vpaddr)
            if len(apsb) != 4096 or not apfs_fletcher64_ok(apsb) or apsb[32:36] != b"APSB":
                fail(f"{label}: invalid APSB superblock for volume '{role}'")
            got_vuuid = str(uuid.UUID(bytes=apsb[240:256])).upper()
            want_vuuid = layout_obj[role].upper()
            if got_vuuid != want_vuuid:
                fail(f"{label}: existing APFS volume '{role}' UUID {got_vuuid} != layout.json {want_vuuid}")

def mtools_active_kernel_binding(img_path: Path) -> str | None:
    """Inspect active kernel inside a FAT32 ESP image/device for a GK3LAY01-<64hex> binding."""
    import shutil as _sh
    if not _sh.which("mcopy"):
        return None
    import tempfile as _tf
    with _tf.TemporaryDirectory(prefix="gk3-bind-") as td:
        td_p = Path(td)
        toml_p = td_p / "unixnu.toml"
        subprocess.run(["mcopy", "-n", "-i", str(img_path), "::/EFI/UniXNU/unixnu.toml", str(toml_p)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cands = []
        if toml_p.is_file():
            txt = toml_p.read_text("utf-8", "ignore")
            m_def = re.search(r'^\s*default\s*=\s*"([^"]+)"', txt, re.M)
            def_id = m_def.group(1) if m_def else None
            blocks = txt.split("[[entry]]")[1:]
            chosen = next((b for b in blocks if def_id and re.search(rf'^\s*id\s*=\s*"{re.escape(def_id)}"', b, re.M)), blocks[0] if blocks else None)
            if chosen:
                mp = re.search(r'^\s*path\s*=\s*"([^"]+)"', chosen, re.M)
                if mp:
                    p = mp.group(1).lstrip("/")
                    if p == "Payloads/AdspTrial.efi":
                        cands.append("EFI/UniXNU/Payloads/kernel-rw2.macho")
                    elif p.endswith(".macho"):
                        cands.append(f"EFI/UniXNU/{p}")
        for fb in ("EFI/UniXNU/Payloads/kernel-rw2.macho", "EFI/UniXNU/Payloads/kernel-d31.macho"):
            if fb not in cands:
                cands.append(fb)
        for cand in cands:
            kp = td_p / "kernel.macho"
            kp.unlink(missing_ok=True)
            r = subprocess.run(["mcopy", "-n", "-i", str(img_path), f"::/{cand}", str(kp)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if r.returncode == 0 and kp.is_file():
                m = re.search(rb"GK3LAY01-[0-9a-f]{64}", kp.read_bytes())
                if m:
                    return m.group(0).decode("ascii")
                return None
    return None

# 1. Validate layout.json structure and compute exact GK3LAY01 layout binding
try:
    layout = json.loads((img_dir / "layout.json").read_text(encoding="utf-8"))
except Exception as exc:
    fail(f"invalid layout.json: {exc}")

if layout.get("build", "26C91") != "26C91":
    fail(f"layout.json build {layout.get('build')!r} is incompatible with this 26C91 flasher")

norm_layout: dict = {"build": "26C91"}
seen_uuids: set[str] = set()
for key in ("os", "data", "app", "systemos", "container", "esp_guid", "store_guid"):
    val = layout.get(key)
    if not isinstance(val, str):
        fail(f"layout.json missing string field '{key}'")
    try:
        u = uuid.UUID(val)
    except ValueError:
        fail(f"layout.json invalid UUID for '{key}': {val}")
    if u.int == 0:
        fail(f"layout.json zero UUID for '{key}'")
    up = str(u).upper()
    if up in seen_uuids:
        fail(f"layout.json duplicate UUID for '{key}': {up}")
    seen_uuids.add(up)
    norm_layout[key] = up

need_bytes = layout.get("bytes")
if type(need_bytes) is not int or need_bytes <= 0 or need_bytes > (1 << 44) or need_bytes % 4096 != 0:
    fail(f"layout.json invalid bytes value: {need_bytes!r}")
norm_layout["bytes"] = need_bytes

esp_serial_hex = layout.get("esp_serial")
if not isinstance(esp_serial_hex, str) or not re.fullmatch(r"[0-9a-fA-F]{8}", esp_serial_hex) or int(esp_serial_hex, 16) == 0:
    fail(f"layout.json invalid esp_serial: {esp_serial_hex!r}")
esp_serial = int(esp_serial_hex, 16)
norm_layout["esp_serial"] = esp_serial_hex.upper()
expected_binding = "GK3LAY01-" + hashlib.sha256(
    json.dumps(norm_layout, sort_keys=True, separators=(",", ":")).encode("ascii")
).hexdigest()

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

# 4. Strict GPT validation on parent disk (matches storage.gpt() and kernel GaokunNvmeGpt.h)
if not esp_disk.exists():
    fail(f"parent disk {esp_disk} does not exist")

import stat as _stat
disk_mode = esp_disk.stat().st_mode
if _stat.S_ISBLK(disk_mode):
    disk_ss = int(subprocess.check_output(["blockdev", "--getss", str(esp_disk)], text=True).strip())
    if disk_ss != 512:
        fail(f"unsupported logical sector size {disk_ss} on {esp_disk}; need 512-byte sectors")
    disk_bytes = int(subprocess.check_output(["blockdev", "--getsize64", str(esp_disk)], text=True).strip())
else:
    disk_bytes = esp_disk.stat().st_size
if disk_bytes < 68 * 512 or disk_bytes % 512 != 0:
    fail(f"invalid parent disk size {disk_bytes} bytes on {esp_disk}")
disk_blocks = disk_bytes // 512

gpt_needs_relabel = False
discovered_macos_slot = None
try:
    with esp_disk.open("rb") as f:
        def read_at(lba: int, size: int = 512) -> bytes:
            f.seek(lba * 512)
            data = f.read(size)
            if len(data) != size:
                fail(f"short GPT read at LBA {lba} on {esp_disk}")
            return data

        mbr = read_at(0)
        has_pmbr = mbr[510:512] == b"\x55\xaa" and any(
            mbr[i + 4] == 0xEE and struct.unpack_from("<I", mbr, i + 8)[0] == 1
            for i in range(446, 510, 16)
        )
        if not has_pmbr:
            fail(f"missing or invalid protective MBR on {esp_disk}")

        def read_gpt_copy(cur_expected: int, alt_expected: int, label: str):
            head = bytearray(read_at(cur_expected))
            if head[:8] != b"EFI PART":
                fail(f"missing {label} GPT signature on {esp_disk}")
            hdr_size, hdr_crc = struct.unpack_from("<II", head, 12)
            if not (92 <= hdr_size <= 512):
                fail(f"invalid {label} GPT header size {hdr_size} on {esp_disk}")
            head[16:20] = b"\0\0\0\0"
            if (zlib.crc32(head[:hdr_size]) & 0xFFFFFFFF) != hdr_crc:
                fail(f"corrupt {label} GPT header CRC on {esp_disk}")
            cur_lba, alt_lba, first, last, disk_guid, table_lba, count, stride, arr_crc = struct.unpack_from(
                "<QQQQ16sQIII", head, 24
            )
            if (cur_lba, alt_lba) != (cur_expected, alt_expected):
                fail(f"invalid {label} GPT header LBA pointers ({cur_lba}, {alt_lba}) on {esp_disk}")
            if not (0 < count <= 1024 and stride == 128):
                fail(f"unsupported {label} GPT entry layout ({count} x {stride}) on {esp_disk}")
            sectors = (count * stride + 511) // 512
            if not (2 + sectors <= first <= last < disk_blocks - 1 - sectors):
                fail(f"invalid {label} GPT usable LBA bounds ({first}..{last}) on {esp_disk}")
            if cur_expected == 1:
                if not (2 <= table_lba <= first - sectors):
                    fail(f"invalid primary GPT array LBA {table_lba} on {esp_disk}")
            else:
                if table_lba != disk_blocks - 1 - sectors:
                    fail(f"invalid backup GPT array LBA {table_lba} on {esp_disk}")
            entries = read_at(table_lba, count * stride)
            if (zlib.crc32(entries) & 0xFFFFFFFF) != arr_crc:
                fail(f"corrupt {label} GPT partition array CRC on {esp_disk}")
            return hdr_size, first, last, disk_guid, count, entries

        primary = read_gpt_copy(1, disk_blocks - 1, "primary")
        backup = read_gpt_copy(disk_blocks - 1, 1, "backup")
        if primary != backup:
            fail(f"primary and backup GPT copies disagree on {esp_disk}")
        _, first_usable, last_usable, _, part_count, entries = primary

        parts = []
        by_slot = {}
        seen_pguids: set[bytes] = set()
        for idx in range(part_count):
            ent = entries[idx * 128 : (idx + 1) * 128]
            ptype = ent[:16]
            if ptype == b"\0" * 16:
                continue
            pguid = ent[16:32]
            lo, hi = struct.unpack_from("<QQ", ent, 32)
            if not (first_usable <= lo <= hi <= last_usable):
                fail(f"GPT partition {idx + 1} bounds ({lo}..{hi}) outside usable range on {esp_disk}")
            if pguid == b"\0" * 16 or pguid in seen_pguids:
                fail(f"duplicate or empty GPT partition GUID on slot {idx + 1} of {esp_disk}")
            seen_pguids.add(pguid)
            name = ent[56:128].decode("utf-16le", "ignore").rstrip("\0")
            slot = idx + 1
            parts.append((slot, lo, hi, ptype, name))
            by_slot[slot] = (lo, hi, ptype, name)

        if len(parts) > 32:
            fail(f"too many GPT partitions ({len(parts)} > 32) on {esp_disk}")
        parts_sorted = sorted(parts, key=lambda x: x[1])
        for a, b in zip(parts_sorted, parts_sorted[1:]):
            if a[2] >= b[1]:
                fail(f"overlapping GPT partitions {a[0]} and {b[0]} on {esp_disk}")

        if esp_num not in by_slot:
            fail(f"ESP partition slot {esp_num} not found in GPT on {esp_disk}")
        e_lo, e_hi, e_type, e_name = by_slot[esp_num]
        if (e_hi - e_lo + 1) * 512 != 1073741824:
            fail(f"GPT partition p{esp_num} size {(e_hi - e_lo + 1) * 512} B != 1073741824 B (1 GiB)")
        if e_type != ESP_TYPE or e_name.upper() != "MAC27EFI":
            gpt_needs_relabel = True

        if macos_num is not None:
            if macos_num not in by_slot:
                fail(f"macOS partition slot {macos_num} not found in GPT on {esp_disk}")
            m_lo, m_hi, m_type, m_name = by_slot[macos_num]
            if (m_hi - m_lo + 1) * 512 != need_bytes:
                fail(f"GPT partition p{macos_num} size {(m_hi - m_lo + 1) * 512} B != layout.json {need_bytes} B")
            if m_type != APFS_TYPE or m_name != "macOS":
                gpt_needs_relabel = True

        # Enforce unique portable-GPT candidates (mirrors GaokunNvmeGpt.h layout-mismatch checks)
        eff_esp = []
        eff_apfs = []
        for slot, lo, hi, pt, nm in parts:
            eff_pt, eff_nm = pt, nm
            if relabel_gpt:
                if slot == esp_num:
                    eff_pt, eff_nm = ESP_TYPE, "MAC27EFI"
                elif macos_num is not None and slot == macos_num:
                    eff_pt, eff_nm = APFS_TYPE, "macOS"
            if eff_pt == ESP_TYPE and eff_nm.upper() == "MAC27EFI":
                eff_esp.append(slot)
            if eff_pt == APFS_TYPE and eff_nm == "macOS":
                eff_apfs.append(slot)

        if len(eff_esp) > 1:
            fail(f"ambiguous GPT: multiple MAC27EFI EFI partitions found (slots {eff_esp}) on {esp_disk}")
        if len(eff_apfs) > 1:
            fail(f"ambiguous GPT: multiple Apple_APFS 'macOS' partitions found (slots {eff_apfs}) on {esp_disk}")

        if esp_only and macos_num is None:
            if len(eff_apfs) != 1:
                fail(
                    f"--esp-only expected 1 Apple_APFS 'macOS' partition on {esp_disk}, found {len(eff_apfs)}; "
                    "pass --macos-dev <DEV> explicitly to verify the target APFS container"
                )
            discovered_macos_slot = eff_apfs[0]
            m_lo, m_hi, _, _ = by_slot[discovered_macos_slot]
            if (m_hi - m_lo + 1) * 512 != need_bytes:
                fail(
                    f"existing macOS partition p{discovered_macos_slot} size {(m_hi - m_lo + 1) * 512} B "
                    f"!= layout.json {need_bytes} B; refusing to overwrite EFI"
                )
            f.seek(m_lo * 512)
            check_nxsb(f.read(4096), need_bytes, norm_layout["container"], f"existing APFS p{discovered_macos_slot}")
            check_apfs_volumes(esp_disk, m_lo * 512, norm_layout, f"existing APFS p{discovered_macos_slot}")
except PermissionError:
    fail(f"cannot read GPT from {esp_disk} (run preflight with sudo to verify GPT & APFS headers)")

if gpt_needs_relabel and not relabel_gpt:
    fail(
        "target GPT partition type/name does not match EF00/'MAC27EFI' and AF0A/'macOS'. "
        "Re-run with --relabel-gpt to explicitly authorize sgdisk relabeling."
    )

# 5. Full-install vs --esp-only APFS & layout binding verification
shared_mode = "none"
shared_parts: list[str] = []
if esp_only:
    if macos_dev is not None:
        got_size = int(subprocess.check_output(["blockdev", "--getsize64", str(macos_dev)], text=True).strip())
        if got_size != need_bytes:
            fail(f"existing {macos_dev} size {got_size} B != layout.json {need_bytes} B; refusing to overwrite EFI")
        with macos_dev.open("rb") as f:
            check_nxsb(f.read(4096), need_bytes, norm_layout["container"], f"existing {macos_dev}")
        check_apfs_volumes(macos_dev, 0, norm_layout, f"existing {macos_dev}")
    elif discovered_macos_slot is None:
        fail("--esp-only could not verify existing APFS container; pass --macos-dev <DEV>")
    old_binding = mtools_active_kernel_binding(esp_dev)
    if old_binding is not None and old_binding != expected_binding:
        fail(
            f"--esp-only layout binding mismatch: existing ESP kernel has {old_binding}, "
            f"new layout.json expects {expected_binding} (Data UUID, OS build, or volume set differs)"
        )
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
    check_nxsb(bytes(nxsb), need_bytes, norm_layout["container"], "decompressed Shared.raw")

print(json.dumps({
    "need_bytes": need_bytes,
    "container": norm_layout["container"],
    "expected_binding": expected_binding,
    "esp_raw_sha": esp_raw_sha,
    "shared_mode": shared_mode,
    "shared_parts": shared_parts,
    "gpt_needs_relabel": gpt_needs_relabel,
}))
PY
)"

NEED_BYTES="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["need_bytes"])' "$PREFLIGHT_INFO")"
CONTAINER_UUID="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["container"])' "$PREFLIGHT_INFO")"
EXPECTED_BINDING="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["expected_binding"])' "$PREFLIGHT_INFO")"
ESP_RAW_SHA="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["esp_raw_sha"])' "$PREFLIGHT_INFO")"
SHARED_MODE="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["shared_mode"])' "$PREFLIGHT_INFO")"

RESOLVED_IDENTITY="$WORK_TMP/IDENTITY.BIN"
IDENTITY_SUMMARY=""
IDENTITY_SOURCE="none"
if [ "$NO_IDENTITY" -eq 1 ]; then
  IDENTITY_SUMMARY="disabled (--no-identity, generic placeholder ADT)"
else
  [ -n "$IDENTITY_TOOL" ] || {
    echo "Error: missing identity.py alongside $IMG_DIR or $SCRIPT_DIR (pass --no-identity to skip per-device identity)." >&2
    exit 1
  }
  if [ -n "$IDENTITY_FILE" ]; then
    [ -f "$IDENTITY_FILE" ] || { echo "Error: missing --identity file: $IDENTITY_FILE" >&2; exit 1; }
    desc="$(python3 -B "$IDENTITY_TOOL" inspect --fingerprint-only "$IDENTITY_FILE")"
    cp "$IDENTITY_FILE" "$RESOLVED_IDENTITY"
    chmod 600 "$RESOLVED_IDENTITY"
    IDENTITY_SOURCE="explicit"
    IDENTITY_SUMMARY="provided $IDENTITY_FILE ($desc)"
  else
    probe_rc=0
    probe_existing_identity "$ESP_DEV" "$RESOLVED_IDENTITY" || probe_rc=$?
    if [ "$probe_rc" -eq 0 ]; then
      chmod 600 "$RESOLVED_IDENTITY"
      desc="$(python3 -B "$IDENTITY_TOOL" inspect --fingerprint-only "$RESOLVED_IDENTITY")"
      IDENTITY_SOURCE="inherited"
      IDENTITY_SUMMARY="inherit existing tablet identity ($desc)"
    elif [ "$probe_rc" -eq 10 ]; then
      rm -f "$RESOLVED_IDENTITY"
      IDENTITY_SOURCE="fresh"
      IDENTITY_SUMMARY="will generate fresh per-device IDENTITY.BIN on write"
    else
      exit 1
    fi
  fi
fi

# Helper: resolve active kernel ADT path inside an ESP root or image, and update internal SHA256SUMS.
resolve_esp_adt_rel() {
  local toml_file="$1"
  python3 - "$toml_file" <<'PY'
import pathlib, re, sys
cands = []
p = pathlib.Path(sys.argv[1])
if p.is_file():
    txt = p.read_text("utf-8", "ignore")
    m_def = re.search(r'^\s*default\s*=\s*"([^"]+)"', txt, re.M)
    def_id = m_def.group(1) if m_def else None
    blocks = txt.split("[[entry]]")[1:]
    chosen = next((b for b in blocks if def_id and re.search(rf'^\s*id\s*=\s*"{re.escape(def_id)}"', b, re.M)), blocks[0] if blocks else None)
    if chosen:
        mp = re.search(r'^\s*path\s*=\s*"([^"]+)"', chosen, re.M)
        if mp:
            rel = mp.group(1).lstrip("/")
            if rel == "Payloads/AdspTrial.efi":
                cands.append("EFI/UniXNU/Payloads/kernel-rw2.macho.adt")
            elif rel.endswith(".macho"):
                cands.append(f"EFI/UniXNU/{rel}.adt")
for fb in ("EFI/UniXNU/Payloads/kernel-rw2.macho.adt", "EFI/UniXNU/Payloads/kernel-d31.macho.adt"):
    if fb not in cands:
        cands.append(fb)
for c in cands:
    print(c)
PY
}

update_internal_sha256sums() {
  local sums_file="$1"
  local adt_rel="$2"
  local adt_file="$3"
  local id_file="$4"
  python3 - "$sums_file" "$adt_rel" "$adt_file" "$id_file" <<'PY'
import hashlib, pathlib, re, sys
sums_p, adt_rel, adt_p, id_p = pathlib.Path(sys.argv[1]), sys.argv[2], pathlib.Path(sys.argv[3]), pathlib.Path(sys.argv[4])
if not sums_p.is_file():
    sys.exit(0)
adt_sha = hashlib.sha256(adt_p.read_bytes()).hexdigest()
id_sha = hashlib.sha256(id_p.read_bytes()).hexdigest()
updates = {adt_rel: adt_sha, "EFI/UniXNU/IDENTITY.BIN": id_sha}
entries: dict[str, str] = {}
for line in sums_p.read_text(encoding="utf-8").splitlines():
    s = line.strip()
    if not s:
        continue
    m = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?(.+)", s)
    if m:
        entries[m.group(2).strip()] = m.group(1).lower()
entries.update(updates)
sums_p.write_text("".join(f"{entries[k]}  {k}\n" for k in sorted(entries)), encoding="utf-8")
PY
}

# Pre-validate the new ESP image's kernel layout binding & pre-embedded identity when mtools is available.
PATCHED_ESP=""
if command -v mcopy >/dev/null 2>&1; then
  PATCHED_ESP="$WORK_TMP/MAC27EFI.staged.img"
  zstd -dc "$ESP_IMG" > "$PATCHED_ESP"
  # Verify new ESP's kernel layout binding if a kernel with GK3LAY01 is present
  python3 - "$PATCHED_ESP" "$EXPECTED_BINDING" <<'PY'
import pathlib, re, subprocess, sys, tempfile
img, want = pathlib.Path(sys.argv[1]), sys.argv[2]
with tempfile.TemporaryDirectory(prefix="gk3-new-bind-") as td:
    td_p = pathlib.Path(td)
    toml_p = td_p / "unixnu.toml"
    subprocess.run(["mcopy", "-n", "-i", str(img), "::/EFI/UniXNU/unixnu.toml", str(toml_p)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    cands = []
    if toml_p.is_file():
        txt = toml_p.read_text("utf-8", "ignore")
        m_def = re.search(r'^\s*default\s*=\s*"([^"]+)"', txt, re.M)
        def_id = m_def.group(1) if m_def else None
        blocks = txt.split("[[entry]]")[1:]
        chosen = next((b for b in blocks if def_id and re.search(rf'^\s*id\s*=\s*"{re.escape(def_id)}"', b, re.M)), blocks[0] if blocks else None)
        if chosen:
            mp = re.search(r'^\s*path\s*=\s*"([^"]+)"', chosen, re.M)
            if mp:
                p = mp.group(1).lstrip("/")
                if p == "Payloads/AdspTrial.efi":
                    cands.append("EFI/UniXNU/Payloads/kernel-rw2.macho")
                elif p.endswith(".macho"):
                    cands.append(f"EFI/UniXNU/{p}")
    for fb in ("EFI/UniXNU/Payloads/kernel-rw2.macho", "EFI/UniXNU/Payloads/kernel-d31.macho"):
        if fb not in cands:
            cands.append(fb)
    for cand in cands:
        kp = td_p / "kernel.macho"
        kp.unlink(missing_ok=True)
        r = subprocess.run(["mcopy", "-n", "-i", str(img), f"::/{cand}", str(kp)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0 and kp.is_file():
            m = re.search(rb"GK3LAY01-[0-9a-f]{64}", kp.read_bytes())
            if m and m.group(0).decode("ascii") != want:
                print(f"Error: new ESP {cand} layout binding {m.group(0).decode()} != layout.json {want}", file=sys.stderr)
                sys.exit(1)
            break
PY
  # Inspect if the input ESP image already carries a valid pre-personalized IDENTITY.BIN + matching ADT
  if [ "$NO_IDENTITY" -eq 0 ] && [ "$IDENTITY_SOURCE" = "fresh" ]; then
    img_id_rc=0
    probe_existing_identity "$PATCHED_ESP" "$WORK_TMP/img.id" 1 || img_id_rc=$?
    if [ "$img_id_rc" -eq 0 ]; then
      cp "$WORK_TMP/img.id" "$RESOLVED_IDENTITY"
      chmod 600 "$RESOLVED_IDENTITY"
      desc="$(python3 -B "$IDENTITY_TOOL" inspect --fingerprint-only "$RESOLVED_IDENTITY")"
      IDENTITY_SOURCE="pre-personalized"
      IDENTITY_SUMMARY="preserve pre-personalized input ESP identity ($desc)"
    elif [ "$img_id_rc" -ne 10 ]; then
      exit 1
    fi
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

# Prepare final personalized ESP image BEFORE modifying GPT or writing any block device.
if [ "$NO_IDENTITY" -eq 0 ] && [ ! -f "$RESOLVED_IDENTITY" ]; then
  python3 -B "$IDENTITY_TOOL" generate --fingerprint-only --out "$RESOLVED_IDENTITY"
fi

if [ "$NO_IDENTITY" -eq 0 ] && [ -n "$PATCHED_ESP" ]; then
  if [ "$IDENTITY_SOURCE" != "pre-personalized" ]; then
    echo "[identity] Personalizing MAC27EFI.img offline with per-device IDENTITY.BIN..."
    mcopy -n -i "$PATCHED_ESP" "::/EFI/UniXNU/unixnu.toml" "$WORK_TMP/new_unixnu.toml" >/dev/null 2>&1 || true
    ADT_REL=""
    while IFS= read -r cand; do
      [ -n "$cand" ] || continue
      if mcopy -n -i "$PATCHED_ESP" "::/$cand" "$WORK_TMP/base.adt" >/dev/null 2>&1; then
        ADT_REL="$cand"
        break
      fi
    done <<< "$(resolve_esp_adt_rel "$WORK_TMP/new_unixnu.toml")"
    if [ -z "$ADT_REL" ] && command -v mdir >/dev/null 2>&1; then
      found_adt="$(mdir -b -i "$PATCHED_ESP" "::/EFI/UniXNU/Payloads" 2>/dev/null | tr -d '\r' | grep -i '\.adt$' | head -n 1 || true)"
      if [ -n "$found_adt" ]; then
        found_adt="${found_adt#::/}"
        if mcopy -n -i "$PATCHED_ESP" "::/$found_adt" "$WORK_TMP/base.adt" >/dev/null 2>&1; then
          ADT_REL="$found_adt"
        fi
      fi
    fi
    if [ -z "$ADT_REL" ]; then
      echo "Error: no kernel ADT found inside $ESP_IMG; refusing to write an unbootable or unpersonalized ESP." >&2
      exit 1
    fi
    python3 -B "$IDENTITY_TOOL" patch-adt --fingerprint-only \
      --identity "$RESOLVED_IDENTITY" \
      --adt-in "$WORK_TMP/base.adt" \
      --adt-out "$WORK_TMP/patched.adt"
    mcopy -o -i "$PATCHED_ESP" "$WORK_TMP/patched.adt" "::/$ADT_REL"
    mcopy -o -i "$PATCHED_ESP" "$RESOLVED_IDENTITY" "::/EFI/UniXNU/IDENTITY.BIN"
    if mcopy -n -i "$PATCHED_ESP" "::/SHA256SUMS" "$WORK_TMP/esp.sha256" >/dev/null 2>&1; then
      update_internal_sha256sums "$WORK_TMP/esp.sha256" "$ADT_REL" "$WORK_TMP/patched.adt" "$RESOLVED_IDENTITY"
      mcopy -o -i "$PATCHED_ESP" "$WORK_TMP/esp.sha256" "::/SHA256SUMS"
    fi
    # Verify offline personalization round-trip before touching the target disk
    mcopy -o -i "$PATCHED_ESP" "::/$ADT_REL" "$WORK_TMP/readback.adt" >/dev/null 2>&1
    python3 -B "$IDENTITY_TOOL" extract-adt --fingerprint-only --adt "$WORK_TMP/readback.adt" --out "$WORK_TMP/verify.id" >/dev/null
    cmp -s "$RESOLVED_IDENTITY" "$WORK_TMP/verify.id" || { echo "Error: offline ADT identity readback failed" >&2; exit 1; }
    ESP_RAW_SHA="$(sha256sum "$PATCHED_ESP" | awk '{print $1}')"
  fi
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

if [ "$NO_IDENTITY" -eq 0 ] && [ -n "$PATCHED_ESP" ]; then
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
  ADT_REL=""
  while IFS= read -r cand; do
    [ -n "$cand" ] || continue
    if [ -f "$WORK_TMP/mnt/$cand" ]; then
      ADT_REL="$cand"
      break
    fi
  done <<< "$(resolve_esp_adt_rel "$WORK_TMP/mnt/EFI/UniXNU/unixnu.toml")"
  if [ -z "$ADT_REL" ]; then
    safe_umount "$WORK_TMP/mnt" || true
    echo "Error: no kernel ADT found on mounted $ESP_DEV" >&2
    exit 1
  fi
  ADT_PATH="$WORK_TMP/mnt/$ADT_REL"
  python3 -B "$IDENTITY_TOOL" patch-adt --fingerprint-only \
    --identity "$RESOLVED_IDENTITY" \
    --adt-in "$ADT_PATH" \
    --adt-out "$ADT_PATH"
  cp "$RESOLVED_IDENTITY" "$WORK_TMP/mnt/EFI/UniXNU/IDENTITY.BIN"
  if [ -f "$WORK_TMP/mnt/SHA256SUMS" ]; then
    update_internal_sha256sums "$WORK_TMP/mnt/SHA256SUMS" "$ADT_REL" "$ADT_PATH" "$RESOLVED_IDENTITY"
  fi
  python3 -B "$IDENTITY_TOOL" extract-adt --fingerprint-only --adt "$ADT_PATH" --out "$WORK_TMP/verify.id" >/dev/null
  cmp -s "$RESOLVED_IDENTITY" "$WORK_TMP/verify.id" || {
    safe_umount "$WORK_TMP/mnt" || true
    echo "Error: post-mount ADT identity readback failed" >&2
    exit 1
  }
  safe_umount "$WORK_TMP/mnt" || exit 1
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
