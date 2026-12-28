#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Safe Linux flashing helper for Huawei MateBook E Go (gaokun3) macOS 27.3.1 (26C91).
#
# Examples:
#   # Full first-time install (EFI + 4-volume APFS Shared.raw):
#   sudo ./flash-gaokun3.sh --esp /dev/nvme0n1p5 --macos /dev/nvme0n1p6 --dir .
#
#   # Kernel/driver update only (keeps your existing macOS Data & APFS container intact):
#   sudo ./flash-gaokun3.sh --esp /dev/nvme0n1p5 --esp-only --dir .

set -euo pipefail

ESP_DEV=""
MACOS_DEV=""
IMG_DIR="."
ESP_ONLY=0
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: sudo flash-gaokun3.sh --esp <ESP_PART> [--macos <APFS_PART> | --esp-only] [--dir <DIR>] [--dry-run]

Options:
  --esp <DEV>      Target 1 GiB FAT32 MAC27EFI partition (e.g. /dev/nvme0n1p5)
  --macos <DEV>    Target Apple_APFS macOS partition (e.g. /dev/nvme0n1p6)
  --esp-only       Only flash MAC27EFI.img.zst (for driver/kernel updates)
  --dir <DIR>      Directory containing MAC27EFI.img.zst, layout.json, and optional Shared.raw.zst* (default: .)
  --dry-run        Validate partitions and images without writing anything
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --esp) ESP_DEV="${2:-}"; shift 2 ;;
    --macos) MACOS_DEV="${2:-}"; shift 2 ;;
    --esp-only) ESP_ONLY=1; shift ;;
    --dir) IMG_DIR="${2:-}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

[ -n "$ESP_DEV" ] || { echo "Error: --esp is required." >&2; usage; exit 2; }
if [ "$ESP_ONLY" -eq 0 ] && [ -z "$MACOS_DEV" ]; then
  echo "Error: specify --macos <DEV> or pass --esp-only." >&2
  usage
  exit 2
fi
if [ "$DRY_RUN" -eq 0 ] && [ "$(id -u)" -ne 0 ]; then
  echo "Error: run as root (sudo) to write block devices." >&2
  exit 1
fi

for cmd in lsblk blockdev zstd dd sha256sum; do
  command -v "$cmd" >/dev/null || { echo "Error: missing required tool '$cmd'" >&2; exit 1; }
done

check_unmounted() {
  local dev="$1"
  [ -b "$dev" ] || { echo "Error: $dev is not a block device." >&2; exit 1; }
  if findmnt -rn -S "$dev" >/dev/null 2>&1; then
    echo "Error: $dev is currently mounted. Unmount it first." >&2
    exit 1
  fi
}

part_parent_and_num() {
  local dev="$1"
  local pk partnum
  pk="$(lsblk -ndo PKNAME "$dev")"
  partnum="$(cat "/sys/class/block/$(basename "$dev")/partition")"
  printf '/dev/%s %s\n' "$pk" "$partnum"
}

ESP_IMG="$IMG_DIR/MAC27EFI.img.zst"
LAYOUT_JSON="$IMG_DIR/layout.json"
[ -f "$ESP_IMG" ] || { echo "Error: missing $ESP_IMG" >&2; exit 1; }
[ -f "$LAYOUT_JSON" ] || { echo "Error: missing $LAYOUT_JSON" >&2; exit 1; }

check_unmounted "$ESP_DEV"
ESP_BYTES="$(blockdev --getsize64 "$ESP_DEV")"
if [ "$ESP_BYTES" -ne 1073741824 ]; then
  echo "Error: $ESP_DEV size is $ESP_BYTES bytes; expected exactly 1073741824 bytes (1 GiB)." >&2
  exit 1
fi

if [ "$ESP_ONLY" -eq 0 ]; then
  check_unmounted "$MACOS_DEV"
  [ "$ESP_DEV" != "$MACOS_DEV" ] || { echo "Error: --esp and --macos must be different partitions." >&2; exit 1; }
  NEED_BYTES="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["bytes"])' "$LAYOUT_JSON")"
  GOT_BYTES="$(blockdev --getsize64 "$MACOS_DEV")"
  if [ "$GOT_BYTES" -ne "$NEED_BYTES" ]; then
    echo "Error: $MACOS_DEV size is $GOT_BYTES bytes; layout.json requires exactly $NEED_BYTES bytes." >&2
    exit 1
  fi
  if [ -f "$IMG_DIR/Shared.raw.zst" ]; then
    SHARED_MODE="single"
  elif ls "$IMG_DIR"/Shared.raw.zst.part-* >/dev/null 2>&1; then
    SHARED_MODE="split"
  else
    echo "Error: missing Shared.raw.zst (or Shared.raw.zst.part-*) in $IMG_DIR" >&2
    exit 1
  fi
fi

if [ -f "$IMG_DIR/SHA256SUMS" ]; then
  echo "[verify] Checking MAC27EFI.img.zst SHA-256..."
  (cd "$IMG_DIR" && grep 'MAC27EFI\.img\.zst$' SHA256SUMS | sha256sum -c -)
fi

echo "Target summary:"
echo "  MAC27EFI : $ESP_DEV ($ESP_BYTES bytes) <- $ESP_IMG"
if [ "$ESP_ONLY" -eq 0 ]; then
  echo "  macOS    : $MACOS_DEV ($GOT_BYTES bytes) <- $IMG_DIR/Shared.raw.zst* ($SHARED_MODE)"
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] Validation passed. No data written."
  exit 0
fi

# Ensure GPT partition names & types match built-in Portable GPT rules in GaokunNvmeGpt.h
# MAC27EFI and macOS cleanly regardless of PARTUUID.
if command -v sgdisk >/dev/null 2>&1; then
  read -r esp_disk esp_num < <(part_parent_and_num "$ESP_DEV")
  echo "[gpt] Labeling $ESP_DEV as MAC27EFI (type EF00)..."
  sgdisk -t "${esp_num}:ef00" -c "${esp_num}:MAC27EFI" "$esp_disk" >/dev/null
  if [ "$ESP_ONLY" -eq 0 ]; then
    read -r mac_disk mac_num < <(part_parent_and_num "$MACOS_DEV")
    echo "[gpt] Labeling $MACOS_DEV as macOS (type AF0A / Apple_APFS)..."
    sgdisk -t "${mac_num}:af0a" -c "${mac_num}:macOS" "$mac_disk" >/dev/null
  fi
  partprobe "$esp_disk" 2>/dev/null || true
fi

echo "[flash] Writing $ESP_IMG -> $ESP_DEV..."
zstd -dc "$ESP_IMG" | dd of="$ESP_DEV" bs=4M conv=fsync status=progress

if [ "$ESP_ONLY" -eq 0 ]; then
  echo "[flash] Writing Shared.raw -> $MACOS_DEV..."
  if [ "$SHARED_MODE" = "single" ]; then
    zstd -dc "$IMG_DIR/Shared.raw.zst" | dd of="$MACOS_DEV" bs=4M conv=fsync status=progress
  else
    cat "$IMG_DIR"/Shared.raw.zst.part-* | zstd -dc | dd of="$MACOS_DEV" bs=4M conv=fsync status=progress
  fi
fi

sync
echo "[done] Flashing complete! Reboot and choose 'macOS 27.3.1 - UniXNU' in the boot menu."
echo "       (On first desktop boot, install GaokunAudio.driver + GaokunMic.driver into /Library/Audio/Plug-Ins/HAL/ if not already installed.)"
