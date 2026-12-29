# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Droid-VM/macOS-DroidVM contributors
"""Assemble a fresh four-volume macOS image from local, verified inputs.

The System/Data transaction follows OnePlus 190aa67f, apfs-add-volumes.py
add_volumes + replace_volumes. Use Apple's inverter for sealed volumes.
Only a new private scratch image is ever attached for writing.
"""
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import uuid

from board import digest, require
import prepare_images
import release_apfs as release
import shared_apfs

APFS = Path("/System/Library/Filesystems/apfs.fs/Contents/Resources")
HDI = "/usr/bin/hdiutil"
DISK = "/usr/sbin/diskutil"


@contextmanager
def opened(lib, path):
    image = lib.Image(path)
    try:
        yield image
    finally:
        image.map.close()
        image.handle.close()


def unpack_seed(lib, blob, out):
    """Discard only the zero tail allowed by UniXNU scripts/seed-data-grow.py."""
    length, extents = lib.grow.packed_ramdisk.regions(blob)
    require(extents and extents[0][0] == 0 and len(extents[0][1]) >= lib.PAGE,
            "missing seed NXSB")
    head = lib.object_block(extents[0][1][:lib.PAGE], 0, lib.OBJECT_TYPE_NXSB)
    magic, page, blocks = struct.unpack_from("<4sIQ", head, 32)
    size = blocks * page
    require(magic == b"NXSB" and page == lib.PAGE and blocks and 0 <= length - size <= 64 << 20,
            "seed geometry")
    desc, data, start, base = struct.unpack_from("<IIQQ", head, lib.NX_DESC_BLOCKS)
    require(0 < desc < 1 << 31 and 0 < data < 1 << 31 and start and base and
            start + desc <= blocks and base + data <= blocks and
            (start + desc <= base or base + data <= start), "invalid seed checkpoint areas")
    # regions() accounts for every stored page. Gaps are implicit zeros.
    for offset, payload in extents:
        keep = max(0, size - offset)
        require(not any(payload[keep:]), "nonzero bytes after seed container")
        if keep:
            out.seek(offset)
            out.write(payload[:keep])
    out.truncate(size)
    return head


def import_data(lib, raw, seed, size):
    """Grow the disposable OS copy and move a populated DBRDISK1 Data volume."""
    codec = lib.grow.packed_ramdisk
    require(seed.is_file() and not seed.is_symlink() and seed.stat().st_size <= codec.MAX_INPUT,
            "expected a local UniXNU Data.dbr seed")
    unpacked = raw.with_name("Data.raw")
    with unpacked.open("xb") as out:
        head = unpack_seed(lib, seed.read_bytes(), out)
    with raw.open("r+b") as out:
        require(size > os.fstat(out.fileno()).st_size and size % lib.PAGE == 0, "invalid resize")
        out.truncate(size)
    with opened(lib, unpacked) as source, opened(lib, raw) as out:
        src = lib.Transaction(lib.Blocks(source))
        sb = src.sb
        require(sb[24:26] == head[24:26] and sb[32:48] == head[32:48] and
                sb[72:88] == head[72:88] and sb[104:128] == head[104:128] and
                lib.u64(sb, 16) >= lib.u64(head, 16) > 0, "seed checkpoint disagrees with NXSB")
        (index, _, block, apsb), = src.volumes()
        require(index == 0 and struct.unpack_from("<H", apsb, lib.APSB_ROLE)[0] in (0, lib.ROLES["D"]),
                "expected a single Data seed volume")
        data = lib.Volume(lib.Blocks(source), block, apsb, files=True)
        group = uuid.UUID(bytes=bytes(apsb[lib.APSB_UUID:lib.APSB_UUID+16]))
        require(group.int and not lib.u64(apsb, 72) and not lib.u64(apsb, 80), "seed identity or quota")
        lib.grow.grow_container(out, size // lib.PAGE)
        txn = lib.Transaction(lib.Blocks(out), xid_floor=data.max_xid())
        require(struct.unpack_from("<I", txn.sb, lib.NX_MAX_FS)[0] >= 4, "need four APFS slots")
        (slot, oid, old, system), = txn.volumes()
        require(slot == 0 and struct.unpack_from("<H", system, lib.APSB_ROLE)[0] in (0, lib.ROLES["S"]),
                "expected a single System volume")
        for sb, role in ((system, "S"), (data.apsb, "D")):
            struct.pack_into("<H", sb, lib.APSB_ROLE, lib.ROLES[role])
            lib.set_group(sb, group)
        struct.pack_into("<Q", system, 16, txn.xid)
        new, = txn.place([(0, 1)])
        txn.put(new, system)
        txn.map_object(oid, new)
        txn.free([(old, 1)])
        data_oid = txn.next_oid()
        nxt = lib.move_volume(data, txn, 1, data_oid, lib.u64(txn.sb, lib.NX_NEXT_OID))
        struct.pack_into("<Q", txn.sb, lib.NX_NEXT_OID, nxt)
        txn.apply(out)
    unpacked.unlink()
    return str(group).upper()


def plist(*cmd):
    return plistlib.loads(subprocess.check_output(cmd))


def attached_files():
    return plist(HDI, "info", "-plist")["images"]


@contextmanager
def scratch(parent):
    work = Path(tempfile.mkdtemp(dir=parent, prefix=".assemble-")).resolve()
    try:
        yield work
    finally:
        # A detach can fail even on the error path. Keep the backing store in
        # that case, including for the synthetic integration test.
        if any(Path(e.get("image-path", "")).resolve().is_relative_to(work) for e in attached_files()):
            print(f"Kept attached private scratch image in {work}", file=sys.stderr)
        else:
            shutil.rmtree(work)


def owns(raw, node):
    paths = [Path(item["image-path"]).resolve() for item in attached_files()
             if any(e.get("dev-entry") == node for e in item.get("system-entities", []))]
    return paths == [raw]


class Scratch:
    """Resolve every disk identifier from this specific attach, never from the host disk list."""
    def __init__(self, raw, entities):
        self.raw = raw
        self.device = entities[0]["dev-entry"]
        require(re.fullmatch(r"/dev/disk\d+", self.device), "invalid backing device")
        refs = {e["dev-entry"] for e in entities if re.fullmatch(r"/dev/disk\d+", e["dev-entry"])}
        refs.discard(self.device)
        require(len(refs) == 1 and not any(e.get("mount-point") for e in entities),
                "expected one unmounted synthesized APFS container")
        self.container = refs.pop()

    def volumes(self, n):
        require(owns(self.raw, self.device), "scratch image detached or exchanged")
        container, = plist(DISK, "apfs", "list", "-plist", self.container)["Containers"]
        require(container["ContainerReference"] == self.container[5:] and
                [p["DeviceIdentifier"] for p in container["PhysicalStores"]] == [self.device[5:]],
                "unexpected physical store")
        vols = sorted(container["Volumes"], key=lambda v: v["DeviceIdentifier"])
        require([v["DeviceIdentifier"] for v in vols] ==
                [self.container[5:] + "s" + str(i+1) for i in range(n)] and
                [v["Roles"] for v in vols[:2]] == [["System"], ["Data"]] and
                not any(v.get("MountPoint") for v in vols), "wrong volume set or volume still mounted")
        return vols

    def add_empty(self, slot):
        require(slot in (3, 4, 5), "invalid staging slice")
        before = self.volumes(slot-1)
        name = "GK3-" + uuid.uuid4().hex[:12]
        subprocess.run([DISK, "apfs", "addVolume", self.container, "APFS", name, "-nomount"], check=True)
        after = self.volumes(slot)
        require(after[-1]["Name"] == name and [v["APFSVolumeUUID"] for v in before] ==
                [v["APFSVolumeUUID"] for v in after[:-1]], "unexpected new volume")
        return after

    def checkpoint(self):
        # 27.2.1 leaves the last inverted volume one transaction behind.
        # Never mount Data to force a checkpoint. Use a fresh, empty fifth
        # volume and delete it by its unique UUID, never by a disk number.
        volumes = self.add_empty(5)
        ids = [v["APFSVolumeUUID"] for v in volumes]
        identity = uuid.UUID(ids[-1])
        require(identity.int and len({uuid.UUID(i) for i in ids}) == 5
                and not volumes[-1]["Roles"] and self.volumes(5) == volumes,
                "temporary checkpoint volume changed")
        subprocess.run([DISK, "apfs", "deleteVolume", str(identity).upper()], check=True)
        require([v["APFSVolumeUUID"] for v in self.volumes(4)] == ids[:4],
                "changed APFS volume after checkpoint")

    def invert(self, slot, source, expected):
        require(slot in (3, 4), "invalid inversion slice")
        name = self.add_empty(slot)[-1]["Name"]
        node = self.container + "s" + str(slot)
        subprocess.run([DISK, "mount", "nobrowse", node], check=True)
        try:
            info = plist(DISK, "info", "-plist", node)
            mount = Path(info["MountPoint"])
            require(mount.is_mount() and mount.parent == Path("/Volumes") and mount.name == name and
                    info["DeviceIdentifier"] == node[5:] and owns(self.raw, self.device),
                    "unexpected scratch mount")
            with source.open("rb") as src, (mount / "input.dmg").open("xb") as dest:
                shutil.copyfileobj(src, dest, 4 << 20)
            require(digest(mount / "input.dmg") == expected, "staged cryptex changed")
        finally:
            if owns(self.raw, self.device):
                subprocess.run([DISK, "unmount", node], check=True)
        require(self.volumes(slot)[-1]["Name"] == name, "inversion target changed")
        subprocess.run([APFS / "apfs_invert", "-d", "/dev/r" + self.device[5:],
                        "-s", str(slot), "-n", "input.dmg"], check=True)


def detach(raw, node):
    # apfs_invert can finish before the backing disk is released on macOS 15.
    # Recheck the binding after each delay. Never force eject or retry the inversion.
    for delay in (0.25, 0.5, 1, 2, None):
        require(owns(raw, node), "cannot confirm scratch attachment, refusing detach")
        try:
            subprocess.run([HDI, "detach", node], check=True)
            return
        except subprocess.CalledProcessError as exc:
            if exc.returncode != errno.EBUSY or delay is None:
                raise
            print(f"Scratch image busy, retrying detach in {delay}s", file=sys.stderr)
            time.sleep(delay)


@contextmanager
def attached(raw, *, readonly=False):
    # Only called for files inside a fresh private temporary directory.
    require(raw.is_file() and not raw.is_symlink() and raw == raw.resolve(), "expected private raw image")
    result = plist(HDI, "attach", "-nomount", "-nobrowse", *(["-readonly"] if readonly else []),
                   "-imagekey", "diskimage-class=CRawDiskImage", "-plist", raw)
    entities = result["system-entities"]
    node = entities[0]["dev-entry"]
    try:
        yield Scratch(raw, entities)
    finally:
        detach(raw, node)


def check_seals(raw):
    with attached(raw, readonly=True) as disk:
        for slot in (3, 4):
            disk.volumes(4)
            result = subprocess.run([APFS / "apfs_checkseal", disk.container + "s" + str(slot)],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            print(result.stdout, end="", file=sys.stderr)
            result.check_returncode()


def staging_orphans(report, raw, owners):
    """Allow only the replaced staging root of each inverted volume."""
    stale, volumes, deferred = [], [], []
    for line in report.splitlines():
        if line == f"warning: {raw}: not a valid disk name/path":
            continue  # fsck_apfs expects a device name even for regular files
        if m := re.fullmatch(r"warning: orphan omap mapping found for oid (\d+)", line):
            stale.append(int(m[1]))
        elif m := re.fullmatch(r"warning: volume omap \(fs_oid (0x[\da-f]+)\): 1 orphan mappings found", line):
            volumes.append(int(m[1], 16))
        elif m := re.fullmatch(r"warning: found orphan omap mapping \(oid (\d+) xid \d+\)", line):
            deferred.append(int(m[1]))
        elif re.search(r"warning:|error:", line, re.I):
            raise ValueError(f"unexpected APFS diagnostic: {line}")
    require(len(volumes) == len(set(volumes)) and set(volumes) <= set(owners)
            and stale == [oid + 1 for oid in volumes]
            and sorted(stale) == sorted(deferred)
            and report.count("?") == report.count("Remove orphan/invalid omap mapping objects? NO") == len(stale),
            "unexpected APFS repair; refusing changes")
    return bool(stale)


def finish_inversions(raw, lib):
    """Only for an unpublished scratch file. Existing stores never enter here."""
    require(raw.is_file() and not raw.is_symlink() and raw.parent.name.startswith(".assemble-")
            and raw.name == "Shared.raw" and raw.stat().st_nlink == 1, "expected a new private Shared.raw")
    initial = raw.stat()
    with attached(raw) as disk:
        disk.checkpoint()

    def verify():
        require(os.path.samestat(initial, raw.lstat()) and raw.stat().st_nlink == 1, "scratch changed")
        check = subprocess.run(["/sbin/fsck_apfs", "-n", raw], check=True,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        print(check.stdout, end="", file=sys.stderr)
        return check.stdout

    report = verify()
    with opened(lib, raw) as image:
        vols = lib.Transaction(lib.Blocks(image)).volumes()
        require([v[0] for v in vols] == [0, 1, 2, 3], "unexpected APFS slots")
        owners = [v[1] for v in vols[2:]]
    if staging_orphans(report, raw, owners):
        require(raw.stat().st_nlink == 1 and os.path.samestat(initial, raw.lstat())
                and not any(Path(i.get("image-path", "")).resolve() == raw for i in attached_files()),
                "scratch changed or reattached")
        subprocess.run(["/sbin/fsck_apfs", "-y", raw], check=True)
        require(not staging_orphans(verify(), raw, owners), "staging roots remain")


def assemble(target, seed, path):
    """Return the validated layout. Publish only after both seal checks and inventory."""
    require(sys.platform == "darwin" and os.geteuid() != 0,
            "assemble as your normal macOS user, only the separate Data seed step needs sudo")
    require(all(os.access(APFS / tool, os.X_OK) for tool in ("apfs_checkseal", "apfs_invert")),
            "need Apple APFS seal and inversion tools")
    require(not any(p.exists() or p.is_symlink() for p in (path.with_name("Shared.raw"), path)),
            "refusing to replace a layout or Shared.raw")
    os_image, systemos, app = prepare_images.images(release.PINS)
    images = [release.IPSW / i.name for i in (os_image, app, systemos)]
    for source, spec in zip(images, (os_image, app, systemos), strict=True):
        spec.verify(source)
    require(target["bytes"] > sum(i.stat().st_size for i in images), f"store too small for {release.BUILD}")
    lib = shared_apfs.reader()
    with scratch(path.parent) as work:
        raw = work / "Shared.raw"
        shutil.copyfile(images[0], raw)
        os_image.verify(raw)
        data_id = import_data(lib, raw, seed, target["bytes"])
        subprocess.run(["/sbin/fsck_apfs", "-n", raw], check=True)
        for slot, spec in enumerate((app, systemos), 3):
            with attached(raw) as disk:
                disk.invert(slot, release.IPSW / spec.name, spec.sha256)
        finish_inversions(raw, lib)
        check_seals(raw)
        result = shared_apfs.discover(raw)
        require(result["bytes"] == target["bytes"] and result["data"] == data_id, "changed Data or store")
        result = release.normalize({**result, **target}, target=True)
        path.with_name("Shared.raw").hardlink_to(raw)
        return result
