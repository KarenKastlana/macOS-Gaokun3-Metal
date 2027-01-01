# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build a fresh offline MAC27EFI image. Never open an existing destination."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import tomllib

import journal
from board import PROFILE

SECTORS = 2097152
LOG = "GK3LOG.BIN"
CLUSTERS = journal.SLOTS + 1
LOG_BYTES = journal.BLOCK * CLUSTERS


WIFI_PATHS = tuple("WIFI_FW/" + name for name in ("amss.bin", "board-2.bin", "m3.bin", "regdb.bin"))


def wifi_paths(args: str) -> tuple[str, ...]:
    """Use the final boot entry for both directory export and FAT image creation."""
    modes = [word.partition("=")[2] for word in args.split() if word.startswith("gaokun-wifi=")]
    if not modes:
        return ()
    if len(modes) != 1 or modes[0] not in ("0", "1", "2", "3", "4", "5", "6"):
        raise ValueError("invalid or duplicate Wi-Fi mode")
    if modes[0] in ("5", "6"):
        return WIFI_PATHS
    return WIFI_PATHS[:1] if modes[0] == "4" else ()


def wifi_images(args: str, directory: Path) -> dict[str, bytes]:
    """Only return verified firmware bytes. Never copy a saved connection profile."""
    result = {}
    for rel in wifi_paths(args):
        name = Path(rel).name
        source = directory / name
        if not source.is_file():
            raise ValueError(f"missing Wi-Fi firmware: {source}")
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != PROFILE["firmware_sha256"]["wcn6855/" + name]:
            raise ValueError(f"unexpected WCN6855 firmware: {source}")
        result[rel] = data
    return result


def boot_entry(menu: bytes) -> dict:
    """Apply PR #15's default-slot check to the single-entry dev export."""
    cfg = tomllib.loads(menu.decode("utf-8"))
    entries, boot = cfg.get("entry"), cfg.get("boot")
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
        raise ValueError("expected a single ESP boot entry")
    entry = entries[0]
    if (not isinstance(boot, dict) or not isinstance(entry.get("id"), str) or
            not entry["id"] or boot.get("default") != entry["id"]):
        raise ValueError("missing default boot entry")
    valid_xnu = entry.get("type") == "xnu" and entry.get("path") == "Payloads/kernel-d31.macho"
    valid_audio = entry.get("type") == "efi" and entry.get("path") == "Payloads/AdspTrial.efi"
    if not (valid_xnu or valid_audio):
        raise ValueError("unexpected kernel payload path")
    args = entry.get("args")
    if not isinstance(args, str) or not args or len(args.encode()) >= 1024 or "\0" in args:
        raise ValueError("invalid boot arguments")
    if valid_audio and (not args.isascii() or len(args) + len(" gk-adsp-pre=0") > 935):
        raise ValueError("ADSP handoff would exceed the 935-character boot limit")
    drivers = cfg.get("driver")
    if (not isinstance(drivers, list) or not all(isinstance(d, dict) for d in drivers) or
            [d.get("path") for d in drivers] != ["Drivers/Gaokun3SlBounce.efi", "Drivers/DarwinBoot.efi"]):
        raise ValueError("unexpected driver order")
    return entry


def _verify_fat(image: Path, serial: int, first_lba: int) -> None:
    """Mirror GaokunBootLog.h::checkFile, with the log allocated first at cluster 3."""
    if image.stat().st_size != SECTORS * 512:
        raise ValueError("wrong ESP image size")
    with image.open("rb") as f:
        b = f.read(512)
        if (b[510:] != b"\x55\xaa" or struct.unpack_from("<HBHB", b, 11) != (512, 8, 32, 2)
                or any(b[17:21] + b[22:24]) or b[71:90] != b"MAC27EFI   FAT32   "
                or struct.unpack_from("<IIIII", b, 28) != (first_lba, SECTORS, 2048, 0, 2)
                or struct.unpack_from("<I", b, 67)[0] != serial):
            raise ValueError("wrong MAC27EFI BPB")
        f.seek(32 * 512)
        fat = f.read(2048 * 512)
        if fat != f.read(len(fat)):
            raise ValueError("ESP FAT copies differ")
        root = f.read(journal.BLOCK)
    entries = []
    for i in range(0, len(root), 32):
        if not root[i]:
            break
        if root[i:i+11] == b"GK3LOG  BIN":
            entries.append(root[i:i+32])
    if (len(entries) != 1 or entries[0][11] != 32 or entries[0][20:22] != bytes(2)
            or struct.unpack_from("<HI", entries[0], 26) != (3, LOG_BYTES)):
        raise ValueError("wrong GK3LOG.BIN root entry")
    flags, end = struct.unpack_from("<II", fat, 4)
    links = struct.unpack_from(f"<{CLUSTERS}I", fat, 12)
    if (flags & 0x0c000000 != 0x0c000000 or not 0xffffff8 <= end <= 0xfffffff
            or links[:-1] != tuple(range(4, 3 + CLUSTERS)) or not 0xffffff8 <= links[-1] <= 0xfffffff):
        raise ValueError("unsafe root or non-contiguous GK3LOG.BIN chain")


def check_account_service(tokens, kernel, adt):
    """A valid kernel alone does not establish first-login account persistence."""
    from rebuild import props
    for key in ("offline-key-events", "piano-aks"):
        if [t for t in tokens if t.partition("=")[0] == key] != [key + "=1"]:
            raise ValueError("missing or conflicting daily boot option " + key)
    if any(t.partition("=")[0] == "offline-keystore" for t in tokens):
        raise ValueError("conflicting key store provider")
    for marker in (b"SoftwareSecureToken", b"KeyOperationsAvailable", b"piano-aks"):
        if marker not in kernel:
            raise ValueError("missing account provider " + marker.decode())
    defaults = props(adt).get("/device-tree/defaults", {})
    if defaults.get("no-effaceable-storage") != struct.pack("<I", 1):
        raise ValueError("missing APFS software storage declaration")


def build_daily(tree: Path, output: Path, layout: dict) -> None:
    """Check the boot entry and its actual kernel before making a daily image."""
    import release_apfs

    base = tree / "EFI/UniXNU"
    entry = boot_entry((base / "unixnu.toml").read_bytes())
    if entry["type"] != "efi" or entry["path"] != "Payloads/AdspTrial.efi":
        raise ValueError("missing daily ADSP loader")
    tokens = entry["args"].split()
    for token in ("gk3=1", "cpus=8", "gk8=2", "gkh=8", "gk-pair=9", "gk-ubwc-scan=1",
                  "gk-dpu-rot=1", "gk-pcc=1", "gk-spk=1", "gk-mic=1", "gk-vfw=1",
                  "gk-vt=1", "gk-vp9=1", "gaokun-wifi=5"):
        key = token.partition("=")[0]
        if [t for t in tokens if t.partition("=")[0] == key] != [token]:
            raise ValueError(f"missing or conflicting daily boot option {key}")
    kernel = (base / "Payloads/kernel-rw2.macho").read_bytes()
    if "preboot" in layout:
        check_account_service(tokens, kernel, (base / "Payloads/kernel-rw2.macho.adt").read_bytes())
    if release_apfs.binding(layout).encode("ascii") not in kernel:
        raise ValueError("kernel and APFS layout do not match")
    for interface in (b"gaokun_hz", b"gaokun_vt_info", b"gaokun_avc_info"):
        if interface not in kernel:
            raise ValueError(f"missing daily kernel interface {interface!r}")
    build_image(tree, output, layout, 2048)


def build_image(tree: Path, output: Path, layout: dict, first_lba: int) -> None:
    """Adapt onepluspad-2pro-macos/tools/esp-image to Gaokun3's 512-byte sectors."""
    if tree.is_symlink() or not tree.is_dir():
        raise ValueError("expected an exported ESP directory")
    tree = tree.resolve()
    if output.is_symlink() or output.exists() or output.parent.resolve().is_relative_to(tree):
        raise ValueError("use a new image path outside the ESP directory")
    serial = int(layout["esp_serial"], 16)
    if not 0 < serial <= 0xffffffff or type(first_lba) is not int or not 0 < first_lba <= 0xffffffff:
        raise ValueError("invalid FAT serial or first LBA")
    hashes = {}
    seen = set()
    for path in tree.rglob("*"):
        rel = path.relative_to(tree).as_posix()
        if (path.is_symlink() or not (path.is_dir() or path.is_file()) or rel.casefold() in seen
                or path.name.endswith((".", " ")) or any(c in path.name for c in '*?[]:\\<>|"')):
            raise ValueError(f"unsafe export entry: {path}")
        seen.add(rel.casefold())
        if path.is_file():
            with path.open("rb") as f:
                hashes[rel] = hashlib.file_digest(f, "sha256").digest()
    marker = journal.marker(layout["esp_guid"]).ljust(LOG_BYTES, b"\0")
    header_hash = hashlib.sha256(marker).digest()
    if hashes.setdefault(LOG, header_hash) != header_hash:
        raise ValueError("expected a fresh GK3LOG.BIN matching the ESP PARTUUID")
    payload = sorted(p for p in tree.iterdir() if p.name != LOG)
    if len(hashes) < 2 or (tree / LOG).is_dir() or any(p.name.upper() == LOG for p in payload):
        raise ValueError("empty ESP tree or conflicting log name")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        image = Path(tmp) / "esp.fat"
        log = Path(tmp) / LOG
        log.write_bytes(marker)
        commands = [
            ["mformat", "-i", image.name, "-C", "-F", "-T", str(SECTORS), "-c", "8", "-R", "32",
             "-L", "2048", "-H", str(first_lba), "-N", f"0x{serial:08X}", "-v", "MAC27EFI", "::"],
            ["mcopy", "-i", image.name, LOG, "::/" + LOG],
            ["mcopy", "-s", "-i", image.name, *payload, "::/"],
        ]
        for cmd in commands:
            if subprocess.run(cmd, cwd=tmp, stdin=subprocess.DEVNULL).returncode:
                raise ValueError(f"{cmd[0]} failed creating MAC27EFI")
        _verify_fat(image, serial, first_lba)
        for rel, expected in hashes.items():
            with subprocess.Popen(["mcopy", "-i", image.name, "::/" + rel, "-"], cwd=tmp, stdout=subprocess.PIPE) as copy:
                actual = hashlib.file_digest(copy.stdout, "sha256").digest()
                if copy.wait() or actual != expected:
                    raise ValueError(f"FAT readback mismatch: {rel}")
        image.chmod(0o600)
        os.link(image, output)  # Atomic publish without replacing a concurrent creator.


if __name__ == "__main__":
    import argparse
    import release_apfs

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build_daily(args.tree, args.output, release_apfs.load_layout(target=True))
