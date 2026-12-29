"""Gaokun3 GK3LOG01 header marker and CRC-checked ring record reader."""

import collections
import struct
import uuid
import zlib

from board import PROFILE, require

BLOCK = 4096
SLOTS = 1023
HEADER = struct.Struct("<8sQQQQII")
PREFIX = b"GK3LOG01" + struct.pack("<II", BLOCK, SLOTS + 1)


def marker(partuuid):
    guid = uuid.UUID(partuuid)
    require(guid.int, "missing ESP GUID")
    return PREFIX + guid.bytes_le


def records(data, expected=None):
    if expected is not None:
        require(
            len(data) == BLOCK * (SLOTS + 1) and len(expected) == 32 and data.startswith(expected),
            "wrong journal or partition",
        )
    else:
        require(
            len(data) == BLOCK * (SLOTS + 1)
            and data.startswith(PREFIX)
            and any(data[len(PREFIX) : 32]),
            "wrong journal or partition",
        )
    boots = collections.defaultdict(list)
    corrupt = []
    for slot in range(1, SLOTS + 1):
        b = data[slot * BLOCK : (slot + 1) * BLOCK]
        if not any(b):
            continue
        magic, seq, boot, ms, offset, kind, n = HEADER.unpack_from(b)
        if (
            magic != b"GK3REC01"
            or not 0 < boot <= seq
            or (seq - 1) % SLOTS + 1 != slot
            or not 1 <= kind <= 5
            or n > 4044
            or (kind == 1 and boot != seq)
            or zlib.crc32(b[:-4]) != int.from_bytes(b[-4:], "little")
        ):
            corrupt.append(slot)
            continue
        boots[boot].append((seq, ms, offset, kind, b[HEADER.size : HEADER.size + n]))
    return {k: sorted(v) for k, v in boots.items()}, corrupt
