#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Standalone lossless in-place APFS container grower for Gaokun3 (Linux & macOS).

Grows an unmounted single-physical-store APFS container (raw image file or block
device such as /dev/nvme0n1p8) to a larger 4 KiB-aligned size up to 1354 GiB,
without touching any existing volume data or sealed System/SystemOS/AppOS extents.

Matches Apple macOS 27 apfs.kext spaceman_sanity_check invariants (same layout
verified by /sbin/fsck_apfs -n and used by make_shared_apfs.py).

Usage:
  python3 grow_apfs.py inspect <DEV_OR_IMG>
  python3 grow_apfs.py grow <DEV_OR_IMG> [--dry-run] [--target-bytes BYTES] [--expect-container UUID]
"""

from __future__ import annotations

import argparse
import json
import mmap
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import uuid

PAGE = 4096
NXSB = 0x1
SPACEMAN = 0x5
CIB = 0x7
CHECKPOINT_MAP = 0xC
OBJECT_TYPE_OMAP = 0xB
OBJECT_TYPE_FS = 0xD

# Single-page internal-pool bitmap limit: 3 * (chunks + cibs) < 32768 blocks (~1354 GiB).
MAX_CONTAINER_BYTES = 1354 << 30


def fletcher64(data: bytes | bytearray | memoryview) -> bytes:
    lo = hi = 0
    for (word,) in struct.iter_unpack("<I", data):
        lo = (lo + word) % 0xFFFFFFFF
        hi = (hi + lo) % 0xFFFFFFFF
    c0 = 0xFFFFFFFF - ((lo + hi) % 0xFFFFFFFF)
    c1 = 0xFFFFFFFF - ((lo + c0) % 0xFFFFFFFF)
    return struct.pack("<II", c0, c1)


def fletcher64_ok(block: bytes | bytearray | memoryview) -> bool:
    return len(block) == PAGE and fletcher64(block[8:]) == bytes(block[:8])


def bit_get(data: bytes | bytearray | memoryview, index: int) -> int:
    return (data[index >> 3] >> (index & 7)) & 1


def bit_set(data: bytearray, index: int, value: int) -> None:
    if value:
        data[index >> 3] |= 1 << (index & 7)
    else:
        data[index >> 3] &= ~(1 << (index & 7)) & 0xFF


def spaceman_expect(block_size: int, blocks: int) -> dict[str, int]:
    """Space manager geometry validated by macOS 27 apfs.kext spaceman_sanity_check."""
    per_chunk = 8 * block_size
    per_cib = (block_size - 40) >> 5
    per_cab = (block_size - 40) >> 3
    chunks = (blocks + per_chunk - 1) // per_chunk
    cibs = (chunks + per_cib - 1) // per_cib
    cabs = (cibs + per_cab - 1) // per_cab
    cabs = 0 if cabs == 1 else cabs
    ip_blocks = 3 * (cibs + chunks + cabs)
    ip_bm_blocks = (((ip_blocks + 63) >> 3 & ~7) + block_size - 1) // block_size
    unit = (block_size - 96) & 0xFFFF
    per_node = (block_size - 96 - (((((18725 * (unit >> 2)) >> 15) & 0x3FFC) + 28) & 0x7FE0)) // 0x30
    cap = 0x200000 // block_size
    rounding, shift = (15, 4) if blocks >= 0x100000 else (31, 5) if blocks >= 0x40000 else (63, 6)

    def node_limit(entries: int) -> int:
        limit = min((per_node - 1 + entries) // per_node, cap)
        return 3 if limit == 2 else limit

    main_limit = node_limit((blocks + rounding) >> shift)
    ip_entries = (
        (ip_blocks + 15) >> 4
        if blocks >> 20
        else (ip_blocks + 31) >> 5
        if blocks >> 18
        else (ip_blocks + 63) >> 6
    )
    return {
        "per_chunk": per_chunk,
        "per_cib": per_cib,
        "per_cab": per_cab,
        "chunks": chunks,
        "cibs": cibs,
        "cabs": cabs,
        "ip_blocks": ip_blocks,
        "ip_bm_blocks": ip_bm_blocks,
        "ip_fq_node_limit": node_limit(ip_entries),
        "main_fq_node_limit": main_limit,
    }


def max_volumes(size_bytes: int) -> int:
    volumes = (size_bytes + 512 * 1024 * 1024 - 1) // (512 * 1024 * 1024)
    return min(max(volumes, 1), 100)


def device_size_bytes(path: Path) -> int:
    st = path.stat()
    if stat.S_ISBLK(st.st_mode):
        if sys.platform == "linux":
            out = subprocess.check_output(["blockdev", "--getsize64", str(path)], text=True).strip()
            return int(out)
        with path.open("rb") as f:
            return os.lseek(f.fileno(), 0, os.SEEK_END)
    if stat.S_ISREG(st.st_mode):
        return st.st_size
    raise ValueError(f"{path} is neither a regular file nor a block device")


class ContainerImage:
    """Block-addressed reader/writer supporting both raw files and Linux block devices.

    Uses pread/pwrite (not full-device mmap) so growing huge partitions works even on
    32-bit address limits or systems with strict vm.overcommit settings.
    """

    def __init__(self, path: Path, *, writable: bool, size_bytes: int | None = None):
        self.path = path
        self.writable = writable
        self.size_bytes = device_size_bytes(path) if size_bytes is None else size_bytes
        flags = os.O_RDWR if writable else os.O_RDONLY
        self.fd = os.open(str(path), flags)
        self.changed: set[int] = set()

    def close(self) -> None:
        if self.fd >= 0:
            if self.writable:
                os.fsync(self.fd)
            os.close(self.fd)
            self.fd = -1

    def __enter__(self) -> "ContainerImage":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def raw_read(self, number: int) -> bytearray:
        off = number * PAGE
        if number < 0 or off + PAGE > self.size_bytes:
            raise ValueError(f"block {number} out of range for size {self.size_bytes}")
        data = os.pread(self.fd, PAGE, off)
        if len(data) != PAGE:
            raise ValueError(f"short read at block {number}: got {len(data)} bytes")
        return bytearray(data)

    def raw_write(self, number: int, data: bytes | bytearray) -> None:
        if not self.writable:
            raise RuntimeError("attempted write on read-only image")
        if len(data) != PAGE:
            raise ValueError(f"block {number} write length {len(data)} != {PAGE}")
        off = number * PAGE
        if number < 0 or off + PAGE > self.size_bytes:
            raise ValueError(f"block {number} out of range for size {self.size_bytes}")
        written = os.pwrite(self.fd, bytes(data), off)
        if written != PAGE:
            raise OSError(f"short write at block {number}: wrote {written}/{PAGE}")
        self.changed.add(number)

    def block(self, number: int, kind: int | None = None) -> bytearray:
        data = self.raw_read(number)
        if not fletcher64_ok(data):
            raise ValueError(f"Fletcher-64 checksum mismatch at block {number}")
        if kind is not None and (struct.unpack_from("<I", data, 24)[0] & 0xFFFF) != kind:
            raise ValueError(f"block {number}: expected object type {kind:#x}")
        return data

    def put(self, number: int, data: bytearray) -> None:
        data[:8] = fletcher64(memoryview(data)[8:])
        self.raw_write(number, data)


def read_checkpoint(image: ContainerImage) -> dict:
    block0 = image.block(0, NXSB)
    if block0[32:36] != b"NXSB":
        raise ValueError("block 0 missing NXSB magic")
    desc_blocks = struct.unpack_from("<I", block0, 104)[0]
    desc_base = struct.unpack_from("<q", block0, 112)[0]
    if desc_blocks == 0 or (desc_blocks & 0x80000000) or desc_base <= 0:
        raise ValueError(f"unsupported checkpoint descriptor area (base={desc_base}, blocks={desc_blocks})")
    latest = None
    for idx in range(desc_blocks):
        cand = image.raw_read(desc_base + idx)
        if cand[32:36] == b"NXSB" and fletcher64_ok(cand):
            xid = struct.unpack_from("<Q", cand, 16)[0]
            if latest is None or xid > latest[0]:
                latest = (xid, desc_base + idx, cand)
    if latest is None:
        raise ValueError("no valid NXSB found in checkpoint descriptor area")
    xid, sb_block, sb = latest
    desc_index, desc_len = struct.unpack_from("<II", sb, 136)
    maps: dict[int, tuple[int, int]] = {}
    for k in range(desc_len):
        cpm = image.block(desc_base + (desc_index + k) % desc_blocks)
        if (struct.unpack_from("<I", cpm, 24)[0] & 0xFFFF) != CHECKPOINT_MAP:
            continue
        count = struct.unpack_from("<I", cpm, 36)[0]
        for e in range(count):
            _, _, size, _, _, oid, paddr = struct.unpack_from("<IIIIQQQ", cpm, 40 + 40 * e)
            maps[oid] = (paddr, size)
    return {
        "block0": block0,
        "xid": xid,
        "sb_block": sb_block,
        "sb": sb,
        "maps": maps,
    }


def read_volumes(image: ContainerImage, sb: bytearray, xid: int) -> list[dict[str, object]]:
    omap_oid = struct.unpack_from("<Q", sb, 160)[0]
    omap = image.block(omap_oid, OBJECT_TYPE_OMAP)
    tree_oid = struct.unpack_from("<Q", omap, 48)[0]
    fs_oids = [struct.unpack_from("<Q", sb, 184 + i * 8)[0] for i in range(100)]
    fs_oids = [oid for oid in fs_oids if oid != 0]

    def lookup(node_paddr: int, target_oid: int, depth: int = 0) -> int | None:
        if depth > 8:
            return None
        nb = image.block(node_paddr)
        btn_flags, btn_level, btn_nkeys = struct.unpack_from("<HHI", nb, 32)
        toc_off, toc_len = struct.unpack_from("<HH", nb, 40)
        key_base = 56 + toc_off + toc_len
        val_base = PAGE - (40 if (btn_flags & 1) else 0)
        fixed = bool(btn_flags & 4)
        best_paddr = None
        best_key_xid = -1
        child_paddr = None
        for idx in range(btn_nkeys):
            if fixed:
                k_off, v_off = struct.unpack_from("<HH", nb, 56 + toc_off + idx * 4)
            else:
                k_off, _, v_off, _ = struct.unpack_from("<HHHH", nb, 56 + toc_off + idx * 8)
            k_oid, k_xid = struct.unpack_from("<QQ", nb, key_base + k_off)
            if btn_level == 0:
                if k_oid == target_oid and k_xid <= xid and k_xid >= best_key_xid:
                    v_flags, _, paddr = struct.unpack_from("<IIQ", nb, val_base - v_off)
                    best_key_xid = k_xid
                    best_paddr = None if (v_flags & 2) else paddr
            else:
                if (k_oid, k_xid) <= (target_oid, xid):
                    child_paddr = struct.unpack_from("<Q", nb, val_base - v_off)[0]
        if btn_level == 0:
            return best_paddr
        return lookup(child_paddr, target_oid, depth + 1) if child_paddr is not None else None

    vols = []
    for slot, foid in enumerate(fs_oids):
        vpaddr = lookup(tree_oid, foid)
        if vpaddr is None:
            raise ValueError(f"cannot resolve APFS volume oid={foid} in container OMAP")
        apsb = image.block(vpaddr, OBJECT_TYPE_FS)
        if apsb[32:36] != b"APSB":
            raise ValueError(f"volume slot {slot} block {vpaddr} missing APSB magic")
        vuuid = str(uuid.UUID(bytes=bytes(apsb[240:256]))).upper()
        vname = bytes(apsb[704:960]).split(b"\0", 1)[0].decode("utf-8", "replace")
        vols.append({"slot": slot, "oid": foid, "paddr": vpaddr, "uuid": vuuid, "name": vname})
    return vols


def inspect_container(path: Path) -> dict[str, object]:
    size_bytes = device_size_bytes(path)
    with ContainerImage(path, writable=False, size_bytes=size_bytes) as img:
        cp = read_checkpoint(img)
        sb = cp["sb"]
        block_size, blocks = struct.unpack_from("<IQ", sb, 36)
        container_uuid = str(uuid.UUID(bytes=bytes(sb[72:88]))).upper()
        sm_oid = struct.unpack_from("<Q", sb, 152)[0]
        sm_block, sm_size = cp["maps"].get(sm_oid, (None, 0))
        if sm_block is None or sm_size != PAGE:
            raise ValueError(f"unsupported space manager location ({sm_block}, {sm_size})")
        sm = img.block(sm_block, SPACEMAN)
        sm_bs, per_chunk, per_cib = struct.unpack_from("<III", sm, 32)
        dev_blocks, dev_chunks, cib_count, cab_count, dev_free, _ = struct.unpack_from("<QQIIQI", sm, 48)
        vols = read_volumes(img, sb, cp["xid"])
        return {
            "path": str(path),
            "device_bytes": size_bytes,
            "container_uuid": container_uuid,
            "xid": cp["xid"],
            "block_size": block_size,
            "blocks": blocks,
            "container_bytes": blocks * block_size,
            "free_blocks": dev_free,
            "free_bytes": dev_free * block_size,
            "chunks": dev_chunks,
            "cibs": cib_count,
            "cabs": cab_count,
            "sm_block_size": sm_bs,
            "per_chunk": per_chunk,
            "per_cib": per_cib,
            "volumes": vols,
        }


def grow_container(
    path: Path,
    *,
    target_bytes: int | None = None,
    expect_container: str | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Validate and (unless dry_run) grow an APFS container in place to target_bytes."""
    dev_bytes = device_size_bytes(path)
    want_bytes = dev_bytes if target_bytes is None else target_bytes
    if want_bytes <= 0 or (want_bytes % PAGE) != 0:
        raise ValueError(f"target size {want_bytes} must be a positive multiple of {PAGE}")
    if want_bytes > MAX_CONTAINER_BYTES:
        raise ValueError(
            f"target size {want_bytes} exceeds single-page APFS internal-pool limit {MAX_CONTAINER_BYTES} (1354 GiB)"
        )
    if not dry_run and want_bytes > dev_bytes:
        raise ValueError(f"target size {want_bytes} exceeds underlying device/file size {dev_bytes}")

    new_blocks = want_bytes // PAGE
    # In dry_run mode, target_bytes may exceed current device size (planning before GPT expansion).
    open_size = dev_bytes
    with ContainerImage(path, writable=not dry_run, size_bytes=open_size) as image:
        cp = read_checkpoint(image)
        xid, sb_block, sb, maps, block0 = cp["xid"], cp["sb_block"], cp["sb"], cp["maps"], cp["block0"]
        got_uuid = str(uuid.UUID(bytes=bytes(sb[72:88]))).upper()
        if expect_container and got_uuid != expect_container.upper():
            raise ValueError(f"APFS container UUID {got_uuid} != expected {expect_container.upper()}")
        block_size, old_blocks = struct.unpack_from("<IQ", sb, 36)
        if block_size != PAGE:
            raise ValueError(f"unsupported APFS block size {block_size}")
        if new_blocks <= old_blocks:
            raise ValueError(
                f"container already has {old_blocks} blocks ({old_blocks * PAGE} B); "
                f"target {new_blocks} blocks ({want_bytes} B) must be strictly larger"
            )
        # Verify block 0 agrees with checkpoint container UUID and geometry
        b0_blocks = struct.unpack_from("<Q", block0, 40)[0]
        if b0_blocks != old_blocks or block0[72:88] != sb[72:88]:
            raise ValueError(f"block 0 NXSB ({b0_blocks} blocks) disagrees with checkpoint xid={xid} ({old_blocks} blocks)")

        # Verify all existing volumes resolve cleanly before any mutation
        vols_before = read_volumes(image, sb, xid)
        if len(vols_before) < 1:
            raise ValueError("APFS container has no volumes")

        spaceman_oid = struct.unpack_from("<Q", sb, 152)[0]
        spaceman_block, sm_size = maps.get(spaceman_oid, (None, 0))
        if spaceman_block is None or sm_size != PAGE:
            raise ValueError(f"unsupported space manager: block={spaceman_block}, size={sm_size}")
        sm = image.block(spaceman_block, SPACEMAN)
        sm_bs, per_chunk, per_cib = struct.unpack_from("<III", sm, 32)
        dev_blocks, dev_chunks, cib_count, cab_count, dev_free, addr_offset = struct.unpack_from("<QQIIQI", sm, 48)
        if sm_bs != PAGE or dev_blocks != old_blocks or cab_count != 0:
            raise ValueError(f"unsupported space manager layout: bs={sm_bs} blocks={dev_blocks} cabs={cab_count}")

        chunks = (new_blocks + per_chunk - 1) // per_chunk
        new_cib_count = (chunks + per_cib - 1) // per_cib
        if new_cib_count != cib_count and addr_offset + 8 * new_cib_count > PAGE:
            raise ValueError(f"{chunks} chunks need {new_cib_count} chunk-info blocks: no room in spaceman")

        tier2_cibs, tier2_cabs = struct.unpack_from("<II", sm, 96 + 16)
        tier2_offset = struct.unpack_from("<I", sm, 96 + 32)[0]
        if tier2_offset < addr_offset + 8 * new_cib_count:
            if tier2_cibs or tier2_cabs or addr_offset + 8 * new_cib_count > PAGE:
                raise ValueError(f"no room for {new_cib_count} CIB pointers before tier-2 array at {tier2_offset}")

        expect = spaceman_expect(block_size, new_blocks)
        if (expect["chunks"], expect["cibs"], expect["cabs"], expect["per_chunk"], expect["per_cib"]) != (
            chunks,
            new_cib_count,
            0,
            per_chunk,
            per_cib,
        ):
            raise ValueError(f"APFS spaceman expectations {expect} disagree with computed geometry")

        cibs: list[list] = [[blk, image.block(blk, CIB)] for blk in struct.unpack_from(f"<{cib_count}Q", sm, addr_offset)]
        cib_xid = struct.unpack_from("<Q", cibs[-1][1], 16)[0]
        cibs += [[None, bytearray(PAGE)] for _ in range(new_cib_count - cib_count)]

        added = 0
        if old_blocks % per_chunk:
            last = dev_chunks - 1
            cib_data, at = cibs[last // per_cib][1], 40 + 32 * (last % per_cib)
            _, addr, count, free, bitmap = struct.unpack_from("<QQIIQ", cib_data, at)
            grown = min(per_chunk, new_blocks - addr)
            if bitmap:
                bdata = image.raw_read(bitmap)
                if any(bit_get(bdata, b) for b in range(count, grown)):
                    raise ValueError(f"chunk {last}: blocks past old end are marked allocated")
            struct.pack_into("<QQIIQ", cib_data, at, cib_xid, addr, grown, free + grown - count, bitmap)
            added += grown - count

        for chunk in range(dev_chunks, chunks):
            count = min(per_chunk, new_blocks - chunk * per_chunk)
            struct.pack_into(
                "<QQIIQ",
                cibs[chunk // per_cib][1],
                40 + 32 * (chunk % per_cib),
                cib_xid,
                chunk * per_chunk,
                count,
                count,
                0,
            )
            added += count

        for number, (_, data) in enumerate(cibs):
            if number >= cib_count:
                struct.pack_into("<QII", data, 16, cib_xid, 0x40000000 | CIB, 0)
            struct.pack_into("<II", data, 32, number, min(per_cib, chunks - number * per_cib))

        # Validate internal pool growth invariants before writing anything
        old_ip_count = struct.unpack_from("<Q", sm, 152)[0]
        bm_size, bm_blocks, bm_base, old_ip_base = struct.unpack_from("<IIQQ", sm, 160)
        new_cib_entries = [entry for entry in cibs if entry[0] is None]
        need_ip = 3 * (chunks + new_cib_count)
        need_pool_move = not (old_ip_count >= need_ip and not new_cib_entries)
        if need_pool_move:
            if old_ip_count >= need_ip or old_ip_count + 1 + len(new_cib_entries) > need_ip:
                raise ValueError(
                    f"internal pool of {old_ip_count} blocks cannot grow to {need_ip} with {len(new_cib_entries)} new CIBs"
                )
            if bm_size != 1 or need_ip > 8 * PAGE or need_ip >= per_chunk:
                raise ValueError(f"internal pool size {need_ip} exceeds single-page/single-chunk limit")
            if need_ip != expect["ip_blocks"] or bm_size != expect["ip_bm_blocks"]:
                raise ValueError(f"internal pool ({need_ip}, bm={bm_size}) disagrees with APFS expectation {expect}")
            old_chunk = old_ip_base // per_chunk
            if (old_ip_base + old_ip_count - 1) // per_chunk != old_chunk:
                raise ValueError("existing internal pool spans multiple chunks: unsupported")
            fq_oid = struct.unpack_from("<Q", sm, 200 + 8)[0]
            if fq_oid not in maps:
                raise ValueError(f"missing internal-pool free-queue oid {fq_oid} in checkpoint map")
            fq_block, fq_size = maps[fq_oid]
            fq_node = image.block(fq_block)
            fq_flags, fq_level, fq_nkeys = struct.unpack_from("<HHI", fq_node, 32)
            fq_toc_off, fq_toc_len = struct.unpack_from("<HH", fq_node, 40)
            if fq_size != PAGE or (fq_flags & 7) != 7 or fq_level != 0:
                raise ValueError(f"unsupported internal-pool free queue (flags={fq_flags:#x}, level={fq_level})")
            bm_index = struct.unpack_from("<H", sm, struct.unpack_from("<I", sm, 328)[0])[0]
            pool_bitmap = image.raw_read(bm_base + bm_index)
            if any(bit_get(pool_bitmap, b) for b in range(old_ip_count, need_ip)):
                raise ValueError("internal-pool bitmap has unexpected allocated bits past old_count")
            # Check old internal pool blocks are marked allocated in their chunk bitmap
            old_cib_data = cibs[old_chunk // per_cib][1]
            old_cib_at = 40 + 32 * (old_chunk % per_cib)
            _, _, _, old_c_free, old_c_bitmap = struct.unpack_from("<QQIIQ", old_cib_data, old_cib_at)
            if old_c_bitmap == 0:
                raise ValueError(f"chunk {old_chunk} holding internal pool has no bitmap")
            old_chunk_bm = image.raw_read(old_c_bitmap)
            for b in range(old_ip_base, old_ip_base + old_ip_count):
                if not bit_get(old_chunk_bm, b - old_chunk * per_chunk):
                    raise ValueError(f"internal pool block {b} is unexpectedly free in chunk {old_chunk}")
        else:
            if old_ip_count != expect["ip_blocks"] or bm_size != expect["ip_bm_blocks"]:
                raise ValueError(f"internal pool ({old_ip_count}, bm={bm_size}) disagrees with APFS expectation {expect}")

        summary = {
            "path": str(path),
            "container_uuid": got_uuid,
            "xid": xid,
            "old_blocks": old_blocks,
            "new_blocks": new_blocks,
            "old_bytes": old_blocks * PAGE,
            "new_bytes": new_blocks * PAGE,
            "added_bytes": (new_blocks - old_blocks) * PAGE,
            "old_chunks": dev_chunks,
            "new_chunks": chunks,
            "old_cibs": cib_count,
            "new_cibs": new_cib_count,
            "old_ip_blocks": old_ip_count,
            "new_ip_blocks": need_ip if need_pool_move else old_ip_count,
            "volumes": [{"slot": v["slot"], "uuid": v["uuid"], "name": v["name"]} for v in vols_before],
            "dry_run": dry_run,
        }
        if dry_run:
            return summary

        # Apply growth to spaceman, internal pool, CIBs, and superblocks
        struct.pack_into("<QQI", sm, 48, new_blocks, chunks, new_cib_count)
        if tier2_offset < addr_offset + 8 * new_cib_count:
            struct.pack_into("<I", sm, 96 + 32, addr_offset + 8 * new_cib_count)
        struct.pack_into("<Q", sm, 48 + 24, dev_free + added)
        struct.pack_into("<H", sm, 200 + 24, expect["ip_fq_node_limit"])
        struct.pack_into("<H", sm, 200 + 40 + 24, expect["main_fq_node_limit"])

        if need_pool_move:
            new_ip_base = dev_chunks * per_chunk
            shift = new_ip_base - old_ip_base

            def moved(addr: int) -> int:
                return addr + shift if old_ip_base <= addr < old_ip_base + old_ip_count else addr

            # 1. Copy old internal pool blocks to the start of the first new chunk
            for offset in range(old_ip_count):
                image.raw_write(new_ip_base + offset, image.raw_read(old_ip_base + offset))

            # 2. Shift internal-pool free-queue leaf keys
            keys_base = 56 + fq_toc_off + fq_toc_len
            for index in range(fq_nkeys):
                k_off, _ = struct.unpack_from("<HH", fq_node, 56 + fq_toc_off + 4 * index)
                _, paddr = struct.unpack_from("<QQ", fq_node, keys_base + k_off)
                struct.pack_into("<Q", fq_node, keys_base + k_off + 8, moved(paddr))
            image.put(fq_block, fq_node)

            # 3. Shift CIB addresses and chunk bitmap pointers inside every CIB
            for entry in cibs:
                if entry[0] is not None:
                    entry[0] = moved(entry[0])
                cdata = entry[1]
                for i in range(struct.unpack_from("<I", cdata, 36)[0]):
                    at = 40 + 32 * i
                    struct.pack_into("<Q", cdata, at + 24, moved(struct.unpack_from("<Q", cdata, at + 24)[0]))

            # 4. Allocate bitmap for first new chunk + new CIB blocks from internal-pool bitmap
            chunk_bitmap_blk = new_ip_base + old_ip_count
            bit_set(pool_bitmap, old_ip_count, 1)
            for i, entry in enumerate(new_cib_entries):
                entry[0] = chunk_bitmap_blk + 1 + i
                bit_set(pool_bitmap, old_ip_count + 1 + i, 1)
            image.raw_write(bm_base + bm_index, pool_bitmap)

            # 5. Free old internal pool in its old chunk's bitmap (now at moved address!)
            moved_old_bm = moved(old_c_bitmap)
            old_chunk_bm = image.raw_read(moved_old_bm)
            for b in range(old_ip_base, old_ip_base + old_ip_count):
                bit_set(old_chunk_bm, b - old_chunk * per_chunk, 0)
            image.raw_write(moved_old_bm, old_chunk_bm)
            struct.pack_into("<Q", old_cib_data, old_cib_at, cib_xid)
            struct.pack_into("<I", old_cib_data, old_cib_at + 20, old_c_free + old_ip_count)

            # 6. Write bitmap for first new chunk marking new internal pool allocated
            new_chunk_bm = bytearray(PAGE)
            for b in range(need_ip):
                bit_set(new_chunk_bm, b, 1)
            image.raw_write(chunk_bitmap_blk, new_chunk_bm)
            new_cib_data = cibs[dev_chunks // per_cib][1]
            new_cib_at = 40 + 32 * (dev_chunks % per_cib)
            _, _, nc_count, nc_free, _ = struct.unpack_from("<QQIIQ", new_cib_data, new_cib_at)
            struct.pack_into("<QQIIQ", new_cib_data, new_cib_at, cib_xid, dev_chunks * per_chunk, nc_count, nc_free - need_ip, chunk_bitmap_blk)

            cur_free = struct.unpack_from("<Q", sm, 48 + 24)[0]
            struct.pack_into("<Q", sm, 48 + 24, cur_free + old_ip_count - need_ip)
            struct.pack_into("<Q", sm, 152, need_ip)
            struct.pack_into("<Q", sm, 176, new_ip_base)

        # Write all CIBs and update spaceman CIB address array
        for number, (blk, cdata) in enumerate(cibs):
            struct.pack_into("<Q", cdata, 8, blk)
            struct.pack_into("<Q", sm, addr_offset + 8 * number, blk)
            image.put(blk, cdata)

        # Write spaceman BEFORE committing updated superblocks
        image.put(spaceman_block, sm)
        os.fsync(image.fd)

        # Commit updated checkpoint NXSB and block 0 NXSB
        new_max_vols = max_volumes(want_bytes)
        for blk_num, sdata in ((sb_block, sb), (0, block0)):
            struct.pack_into("<Q", sdata, 40, new_blocks)
            struct.pack_into("<I", sdata, 180, new_max_vols)
            image.put(blk_num, sdata)
        summary["changed_blocks"] = len(image.changed)

    # Post-write readback verification (re-open read-only after fsync)
    after = inspect_container(path)
    if after["blocks"] != new_blocks or after["container_uuid"] != got_uuid:
        raise RuntimeError(
            f"post-grow readback mismatch: got {after['blocks']} blocks / {after['container_uuid']}, "
            f"expected {new_blocks} / {got_uuid}"
        )
    after_uuids = [(v["slot"], v["uuid"]) for v in after["volumes"]]
    before_uuids = [(v["slot"], v["uuid"]) for v in vols_before]
    if after_uuids != before_uuids:
        raise RuntimeError(f"post-grow volume set mismatch: {after_uuids} != {before_uuids}")
    summary["free_bytes_after"] = after["free_bytes"]
    return summary


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    ins = sub.add_parser("inspect", help="read-only inspection of an APFS container")
    ins.add_argument("target", type=Path, help="APFS raw image or block device")
    ins.add_argument("--json", action="store_true", help="emit JSON output")

    gr = sub.add_parser("grow", help="grow an unmounted APFS container in place")
    gr.add_argument("target", type=Path, help="APFS raw image or block device")
    gr.add_argument("--target-bytes", type=int, default=None, help="exact target size in bytes (default: device/file size)")
    gr.add_argument("--expect-container", default=None, help="require matching APFS container UUID")
    gr.add_argument("--dry-run", action="store_true", help="validate only without writing")
    gr.add_argument("--json", action="store_true", help="emit JSON output")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "inspect":
            info = inspect_container(args.target)
            if args.json:
                print(json.dumps(info, indent=2))
            else:
                print(
                    f"[grow_apfs] {info['path']}: container={info['container_uuid']} "
                    f"size={info['container_bytes'] / (1 << 30):.2f} GiB ({info['blocks']} blocks), "
                    f"free={info['free_bytes'] / (1 << 30):.2f} GiB, "
                    f"device={info['device_bytes'] / (1 << 30):.2f} GiB, "
                    f"volumes={len(info['volumes'])}"
                )
        else:
            res = grow_container(
                args.target,
                target_bytes=args.target_bytes,
                expect_container=args.expect_container,
                dry_run=args.dry_run,
            )
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                mode = "DRY-RUN OK" if res["dry_run"] else "GROWN & VERIFIED"
                print(
                    f"[grow_apfs] {mode}: {res['path']} ({res['container_uuid']}) "
                    f"{res['old_bytes'] / (1 << 30):.2f} GiB -> {res['new_bytes'] / (1 << 30):.2f} GiB "
                    f"(+{res['added_bytes'] / (1 << 30):.2f} GiB, chunks {res['old_chunks']}->{res['new_chunks']}, "
                    f"cibs {res['old_cibs']}->{res['new_cibs']}, volumes={len(res['volumes'])})"
                )
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f"[grow_apfs] error: {exc}") from exc


if __name__ == "__main__":
    main()
