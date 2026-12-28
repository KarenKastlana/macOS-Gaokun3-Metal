#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Inspect an existing target read-only, bind a layout, or assemble a private macOS disk image."""
import argparse
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import uuid
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent / "_lib"))
from d30 import require
import release_apfs as release

ESP = uuid.UUID("C12A7328-F81F-11D2-BA4B-00A0C93EC93B").bytes_le
APFS = uuid.UUID("7C3457EF-0000-11AA-AA11-00306543ECAC").bytes_le
TARGET_KEYS = {"store_guid", "esp_guid", "esp_serial", "bytes"}


def read_at(disk, lba, size=512):
    disk.seek(lba * 512)
    data = disk.read(size)
    require(len(data) == size, "short disk read")
    return data


def gpt(disk, blocks):
    mbr = read_at(disk, 0)
    require(blocks >= 68 and mbr[510:] == b"\x55\xaa" and any(
        mbr[i+4] == 0xee and struct.unpack_from("<I", mbr, i+8)[0] == 1
        for i in range(446, 510, 16)), "invalid protective MBR")

    def copy(lba, other):
        head = bytearray(read_at(disk, lba))
        size, crc = struct.unpack_from("<II", head, 12)
        head[16:20] = bytes(4)
        require(head[:8] == b"EFI PART" and 92 <= size <= 512 and
                zlib.crc32(head[:size]) == crc, "GPT header or checksum")
        cur, backup, first, last, guid, table, count, stride, checksum = struct.unpack_from(
            "<QQQQ16sQIII", head, 24)
        require((cur, backup) == (lba, other) and 0 < count <= 1024 and stride == 128, "GPT geometry")
        sectors = (count * stride + 511) // 512
        require(2 + sectors <= first <= last < blocks - 1 - sectors and
                (2 <= table <= first - sectors if lba == 1 else table == blocks - 1 - sectors),
                "GPT array bounds")
        data = read_at(disk, table, count * stride)
        require(zlib.crc32(data) == checksum, "GPT array checksum")
        return size, first, last, guid, data

    primary = copy(1, blocks - 1)
    require(primary == copy(blocks - 1, 1), "GPT copies disagree")
    _, first, last, _, data = primary
    parts = []
    ids = set()
    for kind, guid, start, end, name in struct.iter_unpack("<16s16sQQ8x72s", data):
        if kind == bytes(16):
            continue
        require(first <= start <= end <= last, "partition bounds")
        require(guid != bytes(16) and guid not in ids, "duplicate or empty partition UUID")
        ids.add(guid)
        parts.append((start, end, kind, str(uuid.UUID(bytes_le=guid)).upper(), name))
    parts.sort()
    require(len(parts) <= 32 and all(a[1] < b[0] for a, b in zip(parts, parts[1:])),
            "overlap or too many partitions")
    return parts


def inspect(disk, blocks, *, location=False):
    """Retain only target identifiers. Do not export the disk ID or unrelated partitions."""
    stores, esps = [], []
    for start, end, kind, guid, name in gpt(disk, blocks):
        n = end - start + 1
        if kind == APFS and name.startswith("macOS\0".encode("utf-16le")):
            stores.append((guid, n * 512))
        elif kind == ESP and n == 2097152:
            b = read_at(disk, start)
            if b[71:90] != b"MAC27EFI   FAT32   ":
                continue
            require(b[510:] == b"\x55\xaa" and struct.unpack_from("<HBHB", b, 11) == (512, 8, 32, 2)
                    and not any(b[17:21] + b[22:24])
                    and struct.unpack_from("<IIII", b, 32) == (n, 2048, 0, 2), "unsupported MAC27EFI BPB")
            serial = struct.unpack_from("<I", b, 67)[0]
            require(serial, "missing FAT volume ID")
            esps.append((guid, f"{serial:08X}", start))
    require(len(stores) == len(esps) == 1, "need exactly one macOS APFS store and one 1 GiB MAC27EFI")
    store, size = stores[0]
    require(size % 4096 == 0 and size <= 1 << 44, "unsupported store size")
    target = dict(bytes=size, store_guid=store, esp_guid=esps[0][0], esp_serial=esps[0][1])
    return (target, esps[0][2]) if location else target


def capture(path, *, location=False):
    path = path.resolve(strict=True)
    mode = path.stat().st_mode
    if stat.S_ISBLK(mode) and sys.platform == "linux":
        def query(option):
            return int(subprocess.check_output(["blockdev", option, path], text=True))
        require(query("--getss") == 512, "need 512-byte logical sectors")
        size = query("--getsize64")
    else:
        require(stat.S_ISREG(mode), "expected a raw disk file or a Linux block device")
        size = path.stat().st_size
    require(size % 512 == 0, "invalid disk size")
    with path.open("rb", buffering=0) as disk:
        return inspect(disk, size // 512, location=location)


def stage_esp(disk, tree, output, layout):
    """Check a private daily export against the target before creating a local image."""
    from d30 import KERNEL, MENU, digest
    from esp_fat import LOG, boot_entry, build_image, wifi_paths, wifi_images
    import efi_pair
    target, first = capture(disk, location=True)
    require(target == release.target_fields(layout), "target disk differs from the build layout")
    paths = list(tree.rglob("*"))
    require(not tree.is_symlink() and all(not p.is_symlink() and (p.is_file() or p.is_dir()) for p in paths),
            "links or special files in export")
    files = {p.relative_to(tree).as_posix() for p in paths if p.is_file()}
    require(MENU in files, "missing ESP boot menu")
    entry = boot_entry((tree / MENU).read_bytes())
    audio_boot = entry["path"] == "Payloads/AdspTrial.efi"
    kernel = KERNEL.replace("kernel-test", "kernel-rw2" if audio_boot else "kernel-d31")
    expected = {kernel + ext for ext in ("", ".adt", ".vroot", ".trustcache", ".gpuaddon")}
    if audio_boot:
        expected.add("EFI/UniXNU/Payloads/AdspTrial.efi")
    expected.update({MENU, LOG, "loader/entries/gaokun3-unixnu.conf", "tcblaunch.exe", *efi_pair.ESP_PATHS})
    expected.update(wifi_paths(entry["args"]))
    paired = efi_pair.ESP_RECEIPT in files
    if paired:
        expected.add(efi_pair.ESP_RECEIPT)
    require(files == expected | {"SHA256SUMS"}, "expected the selected ESP export with --new-log")
    manifest = "".join(f"{digest(tree / name)}  {name}\n" for name in sorted(expected))
    require(manifest.encode() == (tree / "SHA256SUMS").read_bytes(), "export checksum mismatch")
    require(release.binding(layout).encode() in (tree / kernel).read_bytes(), "kernel/storage layout mismatch")
    efi_pair.read_set(tuple(tree / name for name in efi_pair.ESP_PATHS), paired=paired)
    wifi_images(entry["args"], tree / "WIFI_FW")
    build_image(tree, output, layout, first)


def bind(target, image):
    from shared_apfs import discover
    require(isinstance(target, dict) and set(target) == TARGET_KEYS, "invalid target description")
    require(type(target["bytes"]) is int and image.stat().st_size == target["bytes"],
            "Shared.raw must fill the macOS GPT partition exactly")
    volumes = discover(image)
    require(volumes["bytes"] == target["bytes"], "store size mismatch")
    return release.normalize({**volumes, **target}, target=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    commands = ap.add_subparsers(dest="command", required=True)
    show = commands.add_parser("inspect", help="print minimal target JSON for an already partitioned disk")
    show.add_argument("disk", type=Path, help="explicit whole-disk Linux path or GPT image, read only")
    esp = commands.add_parser("esp", help="read the target GPT and stage a new FAT image for first install only")
    esp.add_argument("disk", type=Path, help="whole-disk Linux path or GPT image, opened read only")
    esp.add_argument("tree", type=Path, help="unmodified daily export with --new-log")
    esp.add_argument("output", type=Path, help="new regular file outside the export tree")
    esp.add_argument("--layout", type=Path, default=release.LAYOUT_PATH)
    make = commands.add_parser("bind", help="create a private layout.json beside an existing Shared.raw")
    build = commands.add_parser("assemble", help="build a fresh Shared.raw on macOS from Data.dbr and staged DMGs")
    for action in (make, build):
        action.add_argument("--target", type=Path, default=release.LAYOUT_PATH.with_name("target.json"))
    build.add_argument("--seed", type=Path, default=release.LAYOUT_PATH.with_name("Data.dbr"))
    try:
        args = ap.parse_args()
        if args.command == "inspect":
            print(json.dumps(capture(args.disk), indent=2))
            return
        if args.command == "esp":
            stage_esp(args.disk, args.tree, args.output, release.load_layout(args.layout, target=True))
            print(f"Verified offline MAC27EFI image {args.output}. No device writes.")
            return
        path = release.LAYOUT_PATH
        require(not path.exists() and not path.is_symlink(), f"refusing to overwrite {path}")
        target = json.loads(args.target.read_text())
        if args.command == "assemble":
            from assemble import assemble as build_store
            require(isinstance(target, dict) and set(target) == TARGET_KEYS, "invalid target description")
            result = build_store(release.target_fields(target), args.seed, path)
        else:
            result = bind(target, path.with_name("Shared.raw"))
        # Publish complete JSON only and never overwrite a concurrently generated target.
        import tempfile
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent) as output:
            output.write(json.dumps(result, indent=2) + "\n")
            output.flush()
            path.hardlink_to(output.name)
        print(f"Saved {path} for {result['bytes'] // 4096} APFS blocks")
    except (OSError, ValueError, subprocess.CalledProcessError, struct.error, KeyError) as exc:
        ap.error(str(exc))


if __name__ == "__main__":
    os.umask(0o077)
    main()
