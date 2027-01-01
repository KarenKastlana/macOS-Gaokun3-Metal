"""Read a finished, unmounted release image. Bind the immutable volumes' allocated runs.

Reuse the OnePlus offline APFS reader. The two sealed Apple cryptexes have
additional physical file extent trees and no-header virtual nodes. Never edit
these trees or hash free space, Data blocks, or mutable container checkpoints.
"""

from contextlib import contextmanager
import hashlib
import importlib.util
import json
import mmap
import os
from pathlib import Path
import stat
import struct
import sys
import uuid

from board import digest, require
from stack import read

from paths import upstream_repo
REF = upstream_repo("onepluspad-2pro-macos")
PIN = "190aa67ffd3069f0e4b33e0123f2e9b8c246e615"
PAGE = 4096


def reader():
    path = REF / "image/apfs-tools/scripts"
    require((REF / ".git").is_dir(), "missing OnePlus APFS tools, run make image-tools")
    packed = REF / "image/packed_ramdisk.py"
    for target in (path / "apfs-add-volumes.py", path / "grow-data-store.py", path / "data_store.py", packed):
        require(
            target.is_file() and not target.is_symlink()
            and read("git", "-C", REF, "hash-object", target)
            == read("git", "-C", REF, "rev-parse", PIN + ":" + str(target.relative_to(REF))),
            "unreviewed APFS tool " + target.name,
        )
    def load(name, script):
        spec = importlib.util.spec_from_file_location(name, script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    # The OnePlus scripts prepend their own optional DarwinBoot checkout to
    # sys.path. Resolve both helpers explicitly, never use a neighboring tree.
    saved = sys.path[:]
    modules = {name: sys.modules.get(name) for name in ("packed_ramdisk", "data_store")}
    try:
        sys.modules["packed_ramdisk"] = load("packed_ramdisk", packed)
        sys.modules["data_store"] = load("data_store", path / "data_store.py")
        lib = load("apfstools", path / "apfs-add-volumes.py")
    finally:
        sys.path[:] = saved
        for name, module in modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    return lib


def runs(lib, bs, block, sb, sealed, store_pages):
    u = lib.u64
    require(
        not u(sb, lib.APSB_SNAPSHOTS)
        and u(sb, lib.APSB_FS_FLAGS) & lib.APFS_FS_UNENCRYPTED,
        "unexpected snapshot or encryption",
    )
    for offset, field in lib.APSB_UNSUPPORTED.items():
        require(bool(u(sb, offset)) == (sealed and offset in (1024, 1032)), field)
    om = u(sb, lib.APSB_OMAP)
    omap = lib.object_block(bs.read([om])[om], om, lib.OBJECT_TYPE_OMAP)
    require(not u(omap, 56), "omap snapshot")
    nodes = lib.read_tree(bs, u(omap, 48))
    meta = [block, om]
    for n in nodes:
        if n.level:
            continue
        for _, _, val, _ in n.records:
            flags, size, addr = struct.unpack_from("<IIQ", n.data, val)
            require(
                size == PAGE and (flags == 0 or sealed and flags == 8),
                "unsupported APFS object",
            )
            meta.append(addr)
    ext = lib.read_tree(bs, u(sb, lib.APSB_EXTENTREF))
    nodes += ext + lib.read_tree(bs, u(sb, lib.APSB_SNAP_META))
    if sealed:
        nodes += lib.read_tree(bs, u(sb, 1032))
    spans = [(x, 1) for x in meta + [n.block for n in nodes]]
    for n in ext:
        if n.level:
            continue
        for key, _, val, _ in n.records:
            k = u(n.data, key)
            require(k >> lib.TYPE_SHIFT == lib.APFS_TYPE_EXTENT, "not extent")
            spans.append((k & lib.OBJ_ID_MASK, u(n.data, val) & lib.OBJ_ID_MASK))
    require(
        sum(length for _, length in spans) == u(sb, lib.APSB_ALLOC) + 1,
        "incomplete volume",
    )
    merged = []
    for pos, length in sorted(spans):
        require(
            pos > 0 and length and pos + length <= store_pages,
            "extent outside store",
        )
        if merged and pos == sum(merged[-1]):
            merged[-1][1] += length
        else:
            require(not merged or pos > sum(merged[-1]), "aliased volume blocks")
            merged.append([pos, length])
    return merged


def inventory(image, lib, layout):
    bs = lib.Blocks(image)
    txn = lib.Transaction(bs)
    require(
        lib.u64(txn.sb, 40) * PAGE == layout["bytes"]
        and txn.sb[72:88] == uuid.UUID(layout["container"]).bytes,
        "wrong physical store",
    )
    volumes = txn.volumes()
    names = ("os", "data", "app", "systemos") + (("preboot",) if "preboot" in layout else ())
    require([v[0] for v in volumes] == list(range(len(names))), "APFS volume slots do not match layout")
    areas = {}
    for (idx, _, block, sb), name in zip(
        volumes, names, strict=True
    ):
        require(sb[240:256] == uuid.UUID(layout[name]).bytes, "wrong volume " + name)
        require(not lib.u64(sb, 72) and not lib.u64(sb, 80), "reserve or quota")
        if idx < 2:
            role = struct.unpack_from("<H", sb, lib.APSB_ROLE)[0]
            require(
                role == lib.ROLES[("S", "D")[idx]]
                and sb[1008:1024] == uuid.UUID(layout["data"]).bytes,
                "volume group mismatch",
            )
        if name == "preboot":
            require(struct.unpack_from("<H", sb, lib.APSB_ROLE)[0] == lib.ROLES["B"], "wrong Preboot role")
        areas[name] = runs(lib, bs, block, sb, name in ("app", "systemos"), layout["bytes"] // PAGE)
    spans = sorted(pair for part in areas.values() for pair in part)
    require(
        all(p + n <= t for (p, n), (t, _) in zip(spans, spans[1:])),
        "cross-volume alias",
    )
    return areas


def _uuid(block, offset):
    return str(uuid.UUID(bytes=bytes(block[offset:offset + 16])))


def _discover(lib, blob):
    # The upstream Image constructor opens r+b. Give Blocks only a read-only map,
    # as in the subsequent System.vroot build.
    image = lib.Image.__new__(lib.Image)
    image.map = blob
    page = PAGE
    head = lib.object_block(blob[:page], 0, lib.OBJECT_TYPE_NXSB)
    require(head[32:36] == b"NXSB" and struct.unpack_from("<IQ", head, 36) == (page, len(blob) // page),
            "Shared.raw NXSB geometry mismatch")
    base = lib.u64(head, lib.NX_DESC_BASE)
    count, = struct.unpack_from("<I", head, lib.NX_DESC_BLOCKS)
    require(base > 0 and 0 < count < 1 << 31 and base + count <= len(blob) // page,
            "unsupported APFS checkpoint descriptor area")

    txn = lib.Transaction(lib.Blocks(image))
    sb = txn.sb
    require(sb[24:26] == head[24:26] and sb[32:48] == head[32:48]
            and sb[72:88] == head[72:88] and sb[104:128] == head[104:128]
            and lib.u64(sb, 16) >= lib.u64(head, 16) > 0,
            "APFS checkpoint disagrees with Shared.raw header")
    result = dict(bytes=len(blob), container=_uuid(sb, 72))
    volumes = txn.volumes()
    names = ("os", "data", "app", "systemos") + (("preboot",) if len(volumes) == 5 else ())
    require([v[0] for v in volumes] == list(range(len(names))), "unexpected APFS volume slots")
    for (index, oid, _, volume), key in zip(volumes, names, strict=True):
        require(volume[32:36] == b"APSB" and lib.u64(volume, 8) == oid
                and struct.unpack_from("<I", volume, lib.APSB_FS_INDEX)[0] == index,
                f"invalid APFS {key} superblock")
        if index < 2:
            require(lib.u64(volume, lib.APSB_FEATURES) & lib.APFS_FEATURE_VOLGRP_SYSTEM_INO_SPACE,
                    f"missing APFS volume group feature on {key}")
        result[key] = _uuid(volume, lib.APSB_UUID)

    import release_apfs as rel
    result = rel.normalize(result)
    # Reuse the build's role, group UUID, seal metadata, extent and alias checks.
    areas = inventory(image, lib, result)
    # The pinned reader has no separate AppOS/SystemOS role letters. Both
    # cryptexes are sealed. Reject swapped or ambiguous slots using the sizes
    # of the selected containers, independent of editable volume labels.
    pins = rel.PINS["volumes"]
    app = sum(length for _, length in areas["app"])
    system = sum(length for _, length in areas["systemos"])
    require(0 < app <= pins["appos"]["blocks_4k"] < system <= pins["systemos"]["blocks_4k"],
            f"ambiguous or incompatible {rel.BUILD} AppOS/SystemOS allocation")
    return result, areas


@contextmanager
def checked_image(path):
    """Read a regular, unmounted image. GPT and ESP identifiers come from the target."""
    path = Path(path)
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode), "Shared.raw must be a regular file")
    require(0 < before.st_size <= 1 << 44 and before.st_size % PAGE == 0,
            "Shared.raw size must be a positive 4 KiB multiple within 32-bit page indices")

    def unchanged(info):
        return (os.path.samestat(before, info) and before.st_size == info.st_size
                and before.st_mtime_ns == info.st_mtime_ns and before.st_ctime_ns == info.st_ctime_ns)

    lib = reader()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as raw:
        require(unchanged(os.fstat(raw.fileno())), "Shared.raw changed before discovery")
        with mmap.mmap(raw.fileno(), 0, access=mmap.ACCESS_READ) as blob:
            try:
                result, areas = _discover(lib, blob)
            except (SystemExit, struct.error, KeyError, IndexError, TypeError) as exc:
                # The OnePlus CLI uses SystemExit for unsupported or damaged metadata.
                raise ValueError(f"invalid or unsupported APFS image: {exc}") from exc
            yield blob, result, areas
        require(unchanged(path.lstat()), "Shared.raw changed during discovery")


def discover(path):
    with checked_image(path) as (_, result, _):
        return result


def fields(raw):
    return "{" + ",".join(map(str, raw)) + "}"


def target_header(layout):
    """Single source of immutable storage constants for NVMe, Data, log and Wi-Fi."""
    import release_apfs as rel
    cfg = rel.normalize(layout, target=True)
    return [
        "#pragma once",
        "#include <stdint.h>",
        "namespace GkImages {",
        f'constexpr uint64_t storeBytes = {cfg["bytes"]}ULL;',
        f'constexpr uint64_t storeSectors = {cfg["bytes"] // 512}ULL;',
        f'constexpr char dataUuid[] = "{cfg["data"]}";',
        f'constexpr char prebootUuid[] = "{cfg.get("preboot", "")}";',
        f'constexpr uint32_t espSerial = 0x{cfg["esp_serial"]}U;',
        "constexpr uint8_t espGuid[]=" + fields(uuid.UUID(cfg["esp_guid"]).bytes_le) + ";",
        "constexpr uint8_t storeGuid[]=" + fields(uuid.UUID(cfg["store_guid"]).bytes_le) + ";",
        "constexpr uint8_t storeId[]=" + fields(uuid.UUID(cfg["container"]).bytes) + ";",
        f'#define GK3_LAYOUT_BINDING "{rel.binding(cfg)}"',
        "}",
    ]


def source_system_uuid(path):
    """import_data preserves the System UUID even though Data and the group change."""
    lib = reader()
    with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as blob:
        image = lib.Image.__new__(lib.Image)
        image.map = blob
        (slot, _, _, sb), = lib.Transaction(lib.Blocks(image)).volumes()
        require(slot == 0, "expected one original System volume")
        return _uuid(sb, lib.APSB_UUID).upper()


def build(out, cfg):
    import release_apfs as rel
    layout = rel.layout()
    image_path = rel.LAYOUT_PATH.with_name("Shared.raw")
    require(
        image_path.is_file() and not image_path.is_symlink()
        and image_path.stat().st_size == layout["bytes"], "store size",
    )
    header = target_header(layout) + [
        "namespace GkImages {",
        "struct Image {unsigned index,position,records; const char *uuid; uint8_t digest[48];};",
        "constexpr Image volumes[]={",
    ]
    payload = bytearray()
    report = []
    with checked_image(image_path) as (blob, found, areas):
        require(all(layout[k] == value for k, value in found.items()), "Shared.raw layout changed")
        for slot, (name, source) in enumerate(
            zip(("os", "systemos", "app"), rel.TRUST, strict=True), 6
        ):
            original = rel.IPSW / source.removesuffix(".aea")
            sha = digest(original)
            uid = layout[name]
            require(
                cfg[name + "_image_sha256"] == sha
                and cfg[name + "_volume_uuid"] == uid,
                "Apple input mismatch " + name,
            )
            if name == "os":
                require(source_system_uuid(original) == uid, "Shared.raw System belongs to a different release")
            start = len(payload)
            for page, count in areas[name]:
                end = page + count
                while page < end:
                    stop = min(page + 32, end)
                    payload.extend(struct.pack("<II", page, stop - page))
                    payload.extend(
                        hashlib.sha256(blob[page * PAGE : stop * PAGE]).digest()
                    )
                    page = stop
            rows = (len(payload) - start) // 40
            stamp = hashlib.sha384(
                f"Gaokun3/{rel.BUILD}/APFS".encode("ascii")
                + uuid.UUID(uid).bytes
                + bytes.fromhex(sha)
                + payload[start:]
            ).digest()
            header.append(f'{{{slot},{start},{rows},"{uid}",{fields(stamp)}}},')
            report.append(
                dict(
                    role=name,
                    slot=slot,
                    volume=uid,
                    records=rows,
                    sha256=sha,
                    apfs_blocks=sum(n for _, n in areas[name]),
                )
            )
    prefix = 80
    envelope = bytearray(
        struct.pack("<8sQQQ", b"VROOTB01", 1, 3, prefix + len(payload))
    )
    pos = prefix
    for item in report:
        size = item["records"] * 40
        envelope.extend(struct.pack("<QQ", pos, size))
        pos += size
    envelope.extend(payload)
    require(pos == len(envelope) and pos < 128 << 20, "invalid policy")
    header += [
        "};",
        f"constexpr unsigned hashBytes={len(payload)}, prefix={prefix};",
        "constexpr uint8_t policyDigest[]="
        + fields(hashlib.sha256(envelope).digest())
        + ";",
        "}",
    ]
    out.mkdir(exist_ok=True)
    for name, data in [
        ("GaokunImages.h", ("\n".join(header) + "\n").encode()),
        ("System.vroot", envelope),
        ("roots.json", json.dumps(report, indent=2).encode()),
    ]:
        tmp = out / (name + ".new")
        tmp.write_bytes(data)
        tmp.replace(out / name)
    print(
        "Shared APFS",
        layout["bytes"],
        "immutable blocks",
        [i["apfs_blocks"] for i in report],
    )
