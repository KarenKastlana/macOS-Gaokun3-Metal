#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Per-device Gaokun3 identity (IDENTITY.BIN v2) and pure-Python ADT/V3-NVRAM patcher.

Binary format (64 bytes, compatible with onepluspad-2pro-macos IDENTITY.BIN v2):
  offset  bytes  field
       0      4  magic "DRID"
       4      2  version = 2 (u16 LE)
       6      2  zero
       8      8  ECID (/chosen/unique-chip-id, u64 LE, non-zero)
      16      6  ROM / locally-administered unicast MAC (6 bytes, non-zero, bit 0 clear)
      22      6  zero
      28     10  serial number (10 uppercase ASCII alphanumeric chars, Apple 2021+ style)
      38     17  MLB (17 uppercase ASCII alphanumeric chars)
      55      5  zero
      60      4  IEEE CRC-32 of bytes 0..59 (u32 LE)

Standalone stdlib-only tool: runs on both macOS and minimal Linux rescue systems
with zero C compiler or repository checkout required.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import secrets
import struct
import sys
import uuid
import zlib

MAGIC = b"DRID"
VERSION = 2
BYTES = 64
SERIAL_LEN = 10
MLB_LEN = 17
ROM_LEN = 6
ECID_LEN = 8

# Crockford-style uppercase alphanumeric alphabet (omits I, L, O, U like Apple 2021+ serials).
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_VALID = frozenset(b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")

# Apple NVRAM GUID used for MLB and ROM records inside XNU V3 NVRAM bank.
NVRAM_GUID = uuid.UUID("4D1EDE05-38C7-4A6A-9CC6-4BCCA8B38C14")
NVRAM_V3_SIGNATURE = 0x4E565633  # "NVV3"
NVRAM_V3_VERSION = 1
NVRAM_V3_BANK_SIZE = 8192
NVRAM_V3_SYSTEM_SIZE = 2048
NVRAM_V3_COMMON_SIZE = 6144


def _check_ecid_rom(ecid: bytes, rom: bytes) -> None:
    if len(ecid) != ECID_LEN or not any(ecid):
        raise ValueError("ECID must be 8 non-zero bytes")
    if len(rom) != ROM_LEN or (rom[0] & 1) or not any(rom):
        raise ValueError("ROM must be a 6-byte non-zero unicast address")


def _check_token(value: str | bytes, length: int, label: str) -> bytes:
    raw = value.encode("ascii") if isinstance(value, str) else bytes(value)
    if len(raw) != length or any(b not in _VALID for b in raw):
        raise ValueError(f"{label} must be {length} uppercase ASCII alphanumeric characters")
    return raw


def _random_token(length: int) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def pack(ecid: bytes, rom: bytes, serial: str | bytes, mlb: str | bytes) -> bytes:
    """Pack a 64-byte IDENTITY.BIN v2 record."""
    _check_ecid_rom(ecid, rom)
    serial_b = _check_token(serial, SERIAL_LEN, "serial")
    mlb_b = _check_token(mlb, MLB_LEN, "MLB")
    body = (
        MAGIC
        + struct.pack("<HH", VERSION, 0)
        + bytes(ecid)
        + bytes(rom)
        + bytes(6)
        + serial_b
        + mlb_b
        + bytes(5)
    )
    return body + struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)


def unpack(data: bytes) -> tuple[bytes, bytes, str, str]:
    """Validate and unpack a 64-byte IDENTITY.BIN v2 record -> (ecid, rom, serial, mlb)."""
    if len(data) != BYTES:
        raise ValueError(f"IDENTITY.BIN must be {BYTES} bytes, got {len(data)}")
    if data[:4] != MAGIC:
        raise ValueError("invalid IDENTITY.BIN magic")
    ver, res = struct.unpack_from("<HH", data, 4)
    if ver != VERSION or res or any(data[22:28]) or any(data[55:60]):
        raise ValueError("unsupported IDENTITY.BIN version or non-zero reserved bytes")
    if struct.unpack_from("<I", data, 60)[0] != (zlib.crc32(data[:60]) & 0xFFFFFFFF):
        raise ValueError("IDENTITY.BIN CRC-32 mismatch")
    ecid = bytes(data[8:16])
    rom = bytes(data[16:22])
    _check_ecid_rom(ecid, rom)
    serial = _check_token(data[28:38], SERIAL_LEN, "serial").decode("ascii")
    mlb = _check_token(data[38:55], MLB_LEN, "MLB").decode("ascii")
    return ecid, rom, serial, mlb


def generate(*, ecid: bytes | None = None) -> bytes:
    """Generate a fresh random per-device identity (preserving optional fixed ECID)."""
    if ecid is None:
        ecid = bytes(ECID_LEN)
        while not any(ecid):
            ecid = secrets.token_bytes(ECID_LEN)
    rom = bytearray(secrets.token_bytes(ROM_LEN))
    rom[0] = (rom[0] | 0x02) & ~0x01  # locally administered unicast
    while not any(rom):
        rom = bytearray(secrets.token_bytes(ROM_LEN))
        rom[0] = (rom[0] | 0x02) & ~0x01
    return pack(ecid, bytes(rom), _random_token(SERIAL_LEN), _random_token(MLB_LEN))


def build_v3_nvram_bank(mlb: str, rom: bytes) -> bytes:
    """Build an 8 KiB XNU Apple Silicon V3 NVRAM bank containing MLB and ROM."""
    mlb_b = _check_token(mlb, MLB_LEN, "MLB")
    if len(rom) != ROM_LEN or (rom[0] & 1) or not any(rom):
        raise ValueError("invalid ROM")
    image = bytearray(b"\xff" * NVRAM_V3_BANK_SIZE)
    struct.pack_into(
        "<IIIBBBBII",
        image,
        0,
        NVRAM_V3_SIGNATURE,
        NVRAM_V3_BANK_SIZE,
        1,  # generation
        0,  # state
        0,  # flags
        NVRAM_V3_VERSION,
        0,  # reserved
        NVRAM_V3_SYSTEM_SIZE,
        NVRAM_V3_COMMON_SIZE,
    )
    pos = 24
    for name, value in (("MLB", mlb_b), ("ROM", rom)):
        key = name.encode("ascii") + b"\0"
        rec_hdr = struct.pack(
            "<HBBIII16sI",
            0x55AA,
            0x7F,
            0,
            0,
            len(key),
            len(value),
            NVRAM_GUID.bytes,
            zlib.crc32(value) & 0xFFFFFFFF,
        )
        end = pos + len(rec_hdr) + len(key) + len(value)
        if end > NVRAM_V3_BANK_SIZE:
            raise ValueError("V3 NVRAM bank overflow")
        image[pos:end] = rec_hdr + key + value
        pos = end
    result = bytes(image)
    verify_v3_nvram_bank(result, mlb, rom)
    return result


def parse_v3_nvram_vars(data: bytes) -> dict[str, bytes]:
    """Parse variable records from an 8 KiB XNU V3 NVRAM bank."""
    if len(data) != NVRAM_V3_BANK_SIZE:
        raise ValueError("unexpected V3 NVRAM bank size")
    hdr = struct.unpack_from("<IIIBBBBII", data, 0)
    if hdr != (
        NVRAM_V3_SIGNATURE,
        NVRAM_V3_BANK_SIZE,
        1,
        0,
        0,
        NVRAM_V3_VERSION,
        0,
        NVRAM_V3_SYSTEM_SIZE,
        NVRAM_V3_COMMON_SIZE,
    ):
        raise ValueError("invalid V3 NVRAM header")
    found: dict[str, bytes] = {}
    pos = 24
    while pos + 36 <= NVRAM_V3_BANK_SIZE:
        if data[pos : pos + 2] == b"\xff\xff":
            if any(b != 0xFF for b in data[pos:]):
                raise ValueError("non-0xFF trailing bytes in V3 NVRAM bank")
            break
        magic, state, _, _, klen, vlen, guid_raw, crc = struct.unpack_from("<HBBIII16sI", data, pos)
        if magic != 0x55AA or state != 0x7F or klen == 0 or pos + 36 + klen + vlen > NVRAM_V3_BANK_SIZE:
            raise ValueError("corrupt V3 NVRAM record")
        pos += 36
        key_raw = data[pos : pos + klen]
        pos += klen
        val_raw = data[pos : pos + vlen]
        pos += vlen
        if (zlib.crc32(val_raw) & 0xFFFFFFFF) != crc:
            raise ValueError("V3 NVRAM record CRC-32 mismatch")
        if guid_raw == NVRAM_GUID.bytes and key_raw.endswith(b"\0"):
            found[key_raw[:-1].decode("ascii", "strict")] = val_raw
    return found


def verify_v3_nvram_bank(data: bytes, mlb: str, rom: bytes) -> None:
    parsed = parse_v3_nvram_vars(data)
    if parsed.get("MLB") != mlb.encode("ascii") or parsed.get("ROM") != rom:
        raise ValueError("V3 NVRAM bank verification mismatch")


@dataclass
class AdtProp:
    name: str
    value: bytes
    flags: int = 0  # preserves bit 31 if set in original ADT


@dataclass
class AdtNode:
    props: list[AdtProp]
    children: list["AdtNode"]

    def node_name(self) -> str:
        for p in self.props:
            if p.name == "name":
                return p.value.rstrip(b"\0").decode("ascii", "strict")
        raise ValueError("ADT node missing 'name' property")

    def get_prop(self, key: str) -> bytes | None:
        for p in self.props:
            if p.name == key:
                return p.value
        return None

    def set_prop(self, key: str, value: bytes) -> None:
        if len(key.encode("ascii")) >= 32:
            raise ValueError(f"ADT property name too long: {key}")
        for p in self.props:
            if p.name == key:
                p.value = bytes(value)
                p.flags = 0
                return
        self.props.append(AdtProp(key, bytes(value), 0))


def parse_adt(blob: bytes) -> AdtNode:
    """Losslessly parse an Apple Device Tree (ADT) binary blob."""
    def visit(offset: int, depth: int = 0) -> tuple[AdtNode, int]:
        if depth > 24 or offset + 8 > len(blob):
            raise ValueError("truncated or overly deep ADT")
        prop_count, child_count = struct.unpack_from("<II", blob, offset)
        offset += 8
        props: list[AdtProp] = []
        seen: set[str] = set()
        for _ in range(prop_count):
            if offset + 36 > len(blob):
                raise ValueError("truncated ADT property header")
            raw_name, raw_len = struct.unpack_from("<32sI", blob, offset)
            offset += 36
            flags = raw_len & 0x80000000
            length = raw_len & 0x7FFFFFFF
            if offset + length > len(blob):
                raise ValueError("truncated ADT property value")
            key = raw_name.split(b"\0", 1)[0].decode("ascii", "strict")
            if key in seen:
                raise ValueError(f"duplicate ADT property {key!r}")
            seen.add(key)
            val = bytes(blob[offset : offset + length])
            offset += (length + 3) & ~3
            props.append(AdtProp(key, val, flags))
        children: list[AdtNode] = []
        for _ in range(child_count):
            child, offset = visit(offset, depth + 1)
            children.append(child)
        return AdtNode(props, children), offset

    root, end = visit(0)
    if end != len(blob):
        raise ValueError(f"ADT trailing bytes: parsed {end}, total {len(blob)}")
    return root


def serialize_adt(root: AdtNode) -> bytes:
    """Serialize an AdtNode tree back into a binary Apple Device Tree blob."""
    out = bytearray()

    def emit(node: AdtNode) -> None:
        out.extend(struct.pack("<II", len(node.props), len(node.children)))
        for p in node.props:
            name_b = p.name.encode("ascii")
            if len(name_b) >= 32:
                raise ValueError(f"ADT property name too long: {p.name}")
            out.extend(struct.pack("<32sI", name_b.ljust(32, b"\0"), len(p.value) | p.flags))
            out.extend(p.value)
            pad = (-len(p.value)) & 3
            if pad:
                out.extend(bytes(pad))
        for child in node.children:
            emit(child)

    emit(root)
    return bytes(out)


def _find_child(node: AdtNode, name: str) -> AdtNode:
    for child in node.children:
        if child.node_name() == name:
            return child
    raise ValueError(f"ADT missing child node /{name}")


def personalize_adt(adt_bytes: bytes, profile_bytes: bytes, *, keep_ecid: bool = False) -> bytes:
    """Inject IDENTITY.BIN v2 (ECID, ROM, serial, MLB + V3 NVRAM) into an ADT blob."""
    ecid, rom, serial, mlb = unpack(profile_bytes)
    tree = parse_adt(adt_bytes)
    chosen = _find_child(tree, "chosen")

    if not keep_ecid:
        chosen.set_prop("unique-chip-id", ecid)
    bank = build_v3_nvram_bank(mlb, rom)
    tree.set_prop("serial-number", serial.encode("ascii") + b"\0")
    tree.set_prop("mlb-serial-number", mlb.encode("ascii") + b"\0")
    chosen.set_prop("nvram-proxy-data", bank)
    chosen.set_prop("nvram-raw", struct.pack("<I", 0))
    chosen.set_prop("nvram-bank-size", struct.pack("<I", NVRAM_V3_BANK_SIZE))
    chosen.set_prop("nvram-bank-count", struct.pack("<I", 1))
    chosen.set_prop("nvram-current-bank", struct.pack("<I", 0))

    result = serialize_adt(tree)
    # Round-trip verify that the resulting ADT parses cleanly with all expected identity fields.
    check_tree = parse_adt(result)
    check_chosen = _find_child(check_tree, "chosen")
    if check_tree.get_prop("serial-number") != serial.encode("ascii") + b"\0":
        raise RuntimeError("ADT serial-number round-trip failed")
    if check_tree.get_prop("mlb-serial-number") != mlb.encode("ascii") + b"\0":
        raise RuntimeError("ADT mlb-serial-number round-trip failed")
    if not keep_ecid and check_chosen.get_prop("unique-chip-id") != ecid:
        raise RuntimeError("ADT unique-chip-id round-trip failed")
    verify_v3_nvram_bank(check_chosen.get_prop("nvram-proxy-data") or b"", mlb, rom)
    return result


def extract_from_adt(adt_bytes: bytes) -> bytes | None:
    """Recover a 64-byte IDENTITY.BIN v2 from an already-personalized ADT, or None if generic."""
    tree = parse_adt(adt_bytes)
    chosen = _find_child(tree, "chosen")
    raw_serial = tree.get_prop("serial-number")
    raw_mlb = tree.get_prop("mlb-serial-number")
    ecid = chosen.get_prop("unique-chip-id")
    nvram = chosen.get_prop("nvram-proxy-data")
    if not (raw_serial and raw_mlb and ecid and nvram):
        return None
    serial = raw_serial.rstrip(b"\0").decode("ascii", "strict")
    mlb = raw_mlb.rstrip(b"\0").decode("ascii", "strict")
    try:
        vars_map = parse_v3_nvram_vars(nvram)
    except ValueError:
        return None
    rom = vars_map.get("ROM")
    if not rom:
        return None
    if vars_map.get("MLB") != mlb.encode("ascii"):
        return None
    return pack(ecid, rom, serial, mlb)


def _is_empty_chrp_nvram(data: bytes) -> bool:
    """Return True if data is a valid empty CHRP NVRAM bank (stock UniXNU empty_nvram_proxy)."""
    if len(data) < 48 or (len(data) & 15) != 0:
        return False
    pos = 0
    seen_nvram = False
    seen_common = False
    while pos < len(data):
        if pos + 16 > len(data):
            return False
        hdr = bytearray(data[pos : pos + 16])
        sig, csum, blocks = hdr[0], hdr[1], struct.unpack_from("<H", hdr, 2)[0]
        if sig not in (0x70, 0x7F) or blocks == 0:
            return False
        size = blocks * 16
        if pos + size > len(data):
            return False
        hdr[1] = 0
        s = sum(hdr)
        while s > 255:
            s = (s & 255) + (s >> 8)
        if s != csum:
            return False
        name = bytes(hdr[4:16]).split(b"\0", 1)[0]
        body = data[pos + 16 : pos + size]
        if pos == 0:
            if name != b"nvram" or size != 32:
                return False
            if struct.unpack_from("<I", data, 16)[0] != (zlib.adler32(data[20:]) & 0xFFFFFFFF):
                return False
            if any(data[20:32]):
                return False
            seen_nvram = True
        else:
            if name not in (b"common", b"system", b"free") or any(body):
                return False
            if name == b"common":
                seen_common = True
        pos += size
    return seen_nvram and seen_common


def has_partial_identity(adt_bytes: bytes) -> bool:
    """Return True if an ADT carries non-generic identity fields (e.g. real ECID, serial/MLB, or ROM/MLB NVRAM)
    that cannot be recovered as a complete 64-byte IDENTITY.BIN v2."""
    if extract_from_adt(adt_bytes) is not None:
        return False
    tree = parse_adt(adt_bytes)
    chosen = _find_child(tree, "chosen")
    if (tree.get_prop("serial-number") or b"").rstrip(b"\0"):
        return True
    if (tree.get_prop("mlb-serial-number") or b"").rstrip(b"\0"):
        return True
    nvram = chosen.get_prop("nvram-proxy-data") or b""
    if any(nvram) and not _is_empty_chrp_nvram(nvram):
        try:
            vars_map = parse_v3_nvram_vars(nvram)
            if "ROM" in vars_map or "MLB" in vars_map:
                return True
        except ValueError:
            return True
    ecid = chosen.get_prop("unique-chip-id")
    if ecid and len(ecid) == 8:
        val = struct.unpack("<Q", ecid)[0]
        if val not in (0, 1):
            return True
    return False


def write_private_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def fingerprint(profile_bytes: bytes) -> str:
    unpack(profile_bytes)
    return hashlib.sha256(profile_bytes).hexdigest()[:12]


def describe(profile_bytes: bytes) -> str:
    ecid, rom, serial, mlb = unpack(profile_bytes)
    ecid_u64 = struct.unpack("<Q", ecid)[0]
    rom_str = ":".join(f"{b:02X}" for b in rom)
    fp = hashlib.sha256(profile_bytes).hexdigest()[:12]
    return f"serial={serial} mlb={mlb} rom={rom_str} ecid=0x{ecid_u64:016X} fp={fp}"


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="generate a new 64-byte IDENTITY.BIN v2 file")
    g.add_argument("--out", required=True, type=Path, help="output IDENTITY.BIN path (refuses overwrite unless --force)")
    g.add_argument("--force", action="store_true", help="overwrite existing file")
    g.add_argument("--fingerprint-only", action="store_true", help="print only the 12-hex fingerprint")

    ins = sub.add_parser("inspect", help="validate and summarize an IDENTITY.BIN v2 file")
    ins.add_argument("path", type=Path)
    ins.add_argument("--fingerprint-only", action="store_true", help="print only the 12-hex fingerprint")

    pa = sub.add_parser("patch-adt", help="inject IDENTITY.BIN into an ADT file")
    pa.add_argument("--identity", required=True, type=Path, help="64-byte IDENTITY.BIN v2 file")
    pa.add_argument("--adt-in", required=True, type=Path, help="input generic or existing ADT")
    pa.add_argument("--adt-out", required=True, type=Path, help="output personalized ADT")
    pa.add_argument("--keep-ecid", action="store_true", help="keep existing /chosen/unique-chip-id in ADT")
    pa.add_argument("--fingerprint-only", action="store_true", help="print only the 12-hex fingerprint")

    ex = sub.add_parser("extract-adt", help="extract IDENTITY.BIN v2 from an already-personalized ADT")
    ex.add_argument("--adt", required=True, type=Path)
    ex.add_argument("--out", required=True, type=Path)
    ex.add_argument("--fingerprint-only", action="store_true", help="print only the 12-hex fingerprint")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "generate":
            if args.out.exists() and not args.force:
                raise SystemExit(f"[identity] refusing to overwrite existing {args.out} (pass --force)")
            data = generate()
            write_private_file(args.out, data)
            summary = f"fp={fingerprint(data)}" if args.fingerprint_only else describe(data)
            print(f"[identity] generated {args.out}: {summary}")
        elif args.cmd == "inspect":
            data = args.path.read_bytes()
            print(f"fp={fingerprint(data)}" if args.fingerprint_only else describe(data))
        elif args.cmd == "patch-adt":
            prof = args.identity.read_bytes()
            adt_in = args.adt_in.read_bytes()
            adt_out = personalize_adt(adt_in, prof, keep_ecid=args.keep_ecid)
            write_private_file(args.adt_out, adt_out)
            summary = f"fp={fingerprint(prof)}" if args.fingerprint_only else describe(prof)
            print(f"[identity] patched {args.adt_out} ({len(adt_in)} -> {len(adt_out)} B): {summary}")
        elif args.cmd == "extract-adt":
            extracted = extract_from_adt(args.adt.read_bytes())
            if extracted is None:
                raise SystemExit(f"[identity] no personalized identity found in {args.adt}")
            write_private_file(args.out, extracted)
            summary = f"fp={fingerprint(extracted)}" if args.fingerprint_only else describe(extracted)
            print(f"[identity] extracted {args.out}: {summary}")
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f"[identity] {exc}") from exc


if __name__ == "__main__":
    main()
