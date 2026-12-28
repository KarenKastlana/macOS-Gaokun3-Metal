# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Two independent target bindings, GPT copies, NX checksum and journal chains."""
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import storage
import journal
import release_apfs as rel
from shared_apfs import target_header
from toolchain import host_cxx_command


def nx(layout):
    data = bytearray(4096)
    struct.pack_into("<I4x4sIQ", data, 24, 1, b"NXSB", 4096, layout["bytes"] // 4096)
    data[72:88] = uuid.UUID(layout["container"]).bytes
    a = b = 0
    for word in struct.unpack_from("<1022I", data, 8):
        a += word
        b += a
    mask = 0xffffffff
    low = mask - (a + b) % mask
    struct.pack_into("<II", data, 0, low, mask - (a + low) % mask)
    return data


def fixture(path, cfg, slots, broken=""):
    esp, store = slots
    first = esp * 2048
    base = first + 2097152 + 2048
    count = cfg["bytes"] // 512
    end = base + count + 2048
    disk_id = uuid.uuid4().bytes_le
    entries = bytearray(16384)

    def entry(slot, kind, start, size, name, guid):
        struct.pack_into("<16s16sQQ8x72s", entries, 128 * (slot - 1), kind, uuid.UUID(guid).bytes_le,
                         start, start+size-1, name.encode("utf-16le"))

    entry(1, storage.ESP, 2048, 2048, "Other", str(uuid.uuid4()))
    entry(esp, storage.ESP, first, 2097152, "ESP", cfg["esp_guid"])
    entry(store, storage.APFS, base, count, "macOS", cfg["store_guid"])
    if broken == "duplicate":
        entry(3, storage.APFS, base+count, 64, "macOS", cfg["store_guid"])
    if broken == "overlap":
        entry(3, storage.ESP, base-1, 64, "Other", str(uuid.uuid4()))
    with path.open("wb") as out:
        def put(lba, data):
            out.seek(512 * lba)
            out.write(data)

        mbr = bytearray(512)
        mbr[450], mbr[454], mbr[510:] = 238, 1, b"\x55\xaa"
        put(0, mbr)
        for current, other, table in ((1, end, 2), (end, 1, end-32)):
            header = bytearray(512)
            struct.pack_into("<8sII8xQQQQ16sQIII", header, 0, b"EFI PART", 65536, 92, current,
                             other, 34, end-33, disk_id, table, 128, 128, zlib.crc32(entries))
            struct.pack_into("<I", header, 16, zlib.crc32(header[:92]))
            put(current, header)
            put(table, entries)
        if broken == "backup":
            put(end-31, b"!")
        put(base, nx(cfg))
        if broken == "nx":
            put(base, b"BAD!")
        boot = bytearray(512)
        struct.pack_into("<HBHB", boot, 11, 512, 8, 32, 2)
        struct.pack_into("<IIII", boot, 32, 2097152, 2048, 0, 2)
        struct.pack_into("<I", boot, 67, int(cfg["esp_serial"], 16))
        boot[71:90], boot[510:] = b"MAC27EFI   FAT32   ", b"\x55\xaa"
        put(first, boot)
        start = 128 + esp
        fat = bytearray(5120)
        struct.pack_into("<II", fat, 4, 0xffffffff, 0x0fffffff)
        struct.pack_into("<1024I", fat, start*4, *range(start+1, start+1024), 0x0fffffff)
        put(first+32, fat)
        if broken == "chain":
            struct.pack_into("<I", fat, (start+500)*4, 0)
        put(first+32+2048, fat)
        directory = bytearray(512)
        directory[:12] = b"GK3LOG  BIN "
        struct.pack_into("<HI", directory, 26, start, 4194304)
        put(first+4128, directory)
        put(first+4128+8*(start-2), journal.marker(str(uuid.uuid4()) if broken == "marker" else cfg["esp_guid"]))


def sample(size=64, serial="0A1234BC"):
    return rel.normalize(dict({k: str(uuid.uuid4()) for k in (*rel.VOLUMES, *rel.PARTITIONS)},
                              bytes=size << 20, esp_serial=serial), target=True)


class Storage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.disk = self.folder / "test disk.raw"

    def test_two_targets_and_write_guards(self):
        for cfg, slots in ((sample(), (5, 6)), (sample(112, "FACE0001"), (14, 15))):
            with self.subTest(slots=slots):
                (self.folder / "GaokunImages.h").write_text("\n".join(target_header(cfg)) + "\n")
                binary = self.folder / "probe"
                subprocess.run([*host_cxx_command(), "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror",
                                "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                                "-DGK3_SHARED_APFS=1", "-I", self.folder, "-I", ROOT/"board/gaokun3/native",
                                ROOT/"tests/storage_host.cpp", "-o", binary], check=True)

                def run(result, broken="", **values):
                    fixture(self.disk, dict(cfg, **values), slots, broken)
                    subprocess.run([binary, self.disk, *map(str, slots), result], check=True)

                run("ready")
                self.assertEqual(storage.capture(self.disk), {k: cfg[k] for k in storage.TARGET_KEYS})
                if slots == (14, 15) and shutil.which("mformat") and shutil.which("mcopy"):
                    # Feed the real mtools BPB, both FATs, root and the entire
                    # contiguous journal to the production NVMe reader.
                    from esp_fat import build_image
                    tree = self.folder / "export"
                    tree.mkdir()
                    (tree / "test").write_bytes(b"ordinary file")
                    volume = self.folder / "new.fat"
                    lba = slots[0] * 2048
                    build_image(tree, volume, cfg, lba)
                    with volume.open("rb") as src, self.disk.open("r+b") as dst:
                        dst.seek(lba * 512)
                        dst.write(src.read(8 << 20))
                    subprocess.run([binary, self.disk, *map(str, slots), "ready"], check=True)
                for damage in ("overlap", "backup", "duplicate"):
                    run("reject", damage)
                    with self.assertRaises(ValueError):
                        storage.capture(self.disk)
                run("reject", "nx")
                for key in ("esp_guid", "container"):
                    run("reject", **{key: str(uuid.uuid4())})
                run("reject", bytes=cfg["bytes"] - 4096)
                run("bpb", esp_serial="00000003")
                run("marker", "marker")
                run("chain", "chain")

    def test_binding_and_journal(self):
        self.assertFalse({"partuuid", "device"} & journal.PROFILE["efi"].keys())
        with self.assertRaisesRegex(ValueError, "ESP GUID"):
            journal.marker(str(uuid.UUID(int=0)))
        cfg = sample()
        marker = journal.marker(cfg["esp_guid"])
        data = marker.ljust(4194304, b"\0")
        self.assertEqual(journal.records(data, marker), ({}, []))
        with self.assertRaisesRegex(ValueError, "wrong journal"):
            journal.records(data, journal.marker(str(uuid.uuid4())))
        self.assertEqual(rel.binding(cfg), rel.binding(dict(cfg, unrelated="not exported")))
        for key, value in (("esp_guid", cfg["store_guid"]), ("esp_serial", "00000000"),
                           ("esp_serial", "123"), ("esp_serial", 12345678), ("bytes", (1 << 44)+4096)):
            with self.assertRaises(ValueError):
                rel.binding(dict(cfg, **{key: value}))

    def test_portable_gpt_any_partuuid(self):
        cfg = sample(64, "9865FA98")
        (self.folder / "GaokunImages.h").write_text("\n".join(target_header(cfg)) + "\n")
        binary = self.folder / "probe_portable"
        subprocess.run([*host_cxx_command(), "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-DGK3_SHARED_APFS=1", "-I", self.folder, "-I", ROOT/"board/gaokun3/native",
                        ROOT/"tests/storage_host.cpp", "-o", binary], check=True)

        # Build a synthetic disk with completely different random PARTUUIDs for p5 and p6,
        # using GPT names "MAC27EFI" and "macOS".
        other_esp = str(uuid.uuid4())
        other_store = str(uuid.uuid4())
        disk_cfg = dict(cfg, esp_guid=other_esp, store_guid=other_store)
        fixture(self.disk, disk_cfg, (5, 6))
        # Rename slot 5 in GPT from "ESP" to "MAC27EFI" and fix primary/backup CRCs.
        raw = bytearray(self.disk.read_bytes())
        entries_off = 2 * 512
        entries = bytearray(raw[entries_off:entries_off + 16384])
        slot5 = 4 * 128
        entries[slot5 + 56:slot5 + 128] = "MAC27EFI".encode("utf-16le").ljust(72, b"\0")
        end_lba = len(raw) // 512 - 1
        crc_arr = zlib.crc32(entries)
        for hdr_lba, tbl_lba in ((1, 2), (end_lba, end_lba - 32)):
            raw[tbl_lba * 512:tbl_lba * 512 + 16384] = entries
            hdr = bytearray(raw[hdr_lba * 512:hdr_lba * 512 + 512])
            struct.pack_into("<I", hdr, 88, crc_arr)
            struct.pack_into("<I", hdr, 16, 0)
            struct.pack_into("<I", hdr, 16, zlib.crc32(hdr[:92]))
            raw[hdr_lba * 512:hdr_lba * 512 + 512] = hdr
        self.disk.write_bytes(raw)
        # Case 1: GK3LOG.BIN carries the tablet's own GPT PARTUUID (other_esp) -> must boot cleanly!
        subprocess.run([binary, self.disk, "5", "6", "ready"], check=True)
        # Case 2: GK3LOG.BIN carries compiled GkImages::espGuid (pre-built portable MAC27EFI.img) -> must boot cleanly!
        start_cluster = 128 + 5
        log_off = (5 * 2048 + 4128 + 8 * (start_cluster - 2)) * 512
        raw2 = bytearray(raw)
        compiled_marker = journal.marker(cfg["esp_guid"])
        raw2[log_off:log_off + len(compiled_marker)] = compiled_marker
        self.disk.write_bytes(raw2)
        subprocess.run([binary, self.disk, "5", "6", "ready"], check=True)
        # Case 3: GK3LOG.BIN carries a third unrelated UUID -> must reject with "marker"!
        raw3 = bytearray(raw)
        unrelated_marker = journal.marker(str(uuid.uuid4()))
        raw3[log_off:log_off + len(unrelated_marker)] = unrelated_marker
        self.disk.write_bytes(raw3)
        subprocess.run([binary, self.disk, "5", "6", "marker"], check=True)
        # Must still reject wrong APFS container UUID or wrong size!
        fixture(self.disk, dict(disk_cfg, container=str(uuid.uuid4())), (5, 6))
        subprocess.run([binary, self.disk, "5", "6", "reject"], check=True)
        fixture(self.disk, dict(disk_cfg, bytes=cfg["bytes"] - 4096), (5, 6))
        subprocess.run([binary, self.disk, "5", "6", "reject"], check=True)

    def test_bind(self):
        cfg = sample()
        target = {key: cfg[key] for key in storage.TARGET_KEYS}
        image = self.folder / "Shared.raw"
        with image.open("wb") as f:
            f.truncate(cfg["bytes"])
        with patch("shared_apfs.discover", return_value={k: cfg[k] for k in (*rel.VOLUMES, "bytes")}):
            self.assertEqual(storage.bind(target, image), cfg)
            with self.assertRaisesRegex(ValueError, "exactly"):
                storage.bind(dict(target, bytes=4096), image)
            with self.assertRaisesRegex(ValueError, "invalid target"):
                storage.bind(dict(target, serial="extra"), image)
