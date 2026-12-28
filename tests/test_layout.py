# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise discovery and the build's volume checks without a checkout or Apple data."""

import json
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/_lib"))
import release_apfs as release
import shared_apfs as shared


class Discovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "Shared.raw"
        # Match the OnePlus Transaction interface, including bytearray superblocks.
        # Keep the real shared.inventory role, group, quota and alias checks.
        self.lib = SimpleNamespace(
            Image=type("Image", (), {}), Blocks=lambda image: image,
            Transaction=self.transaction, object_block=Mock(side_effect=lambda b, *_: bytearray(b)),
            OBJECT_TYPE_NXSB=1, NX_DESC_BASE=112, NX_DESC_BLOCKS=104,
            APSB_FS_INDEX=36, APSB_FEATURES=40, APFS_FEATURE_VOLGRP_SYSTEM_INO_SPACE=16,
            APSB_UUID=240, APSB_ROLE=964, ROLES={"S": 1, "D": 64},
            u64=lambda data, pos: struct.unpack_from("<Q", data, pos)[0],
        )
        self.reader = self.enterContext(patch.object(shared, "reader", return_value=self.lib))
        self.areas = {10: [[10, 10]], 20: [[20, 10]], 30: [[30, 10]], 40: [[40, 14000]]}
        self.runs = self.enterContext(patch.object(shared, "runs", side_effect=lambda _, __, b, *a: self.areas[b]))
        self.fixture(64)

    def transaction(self, image):
        with self.assertRaises(TypeError):
            image.map[0] = 0
        return SimpleNamespace(sb=self.checkpoint, volumes=lambda: self.volumes)

    def fixture(self, mib):
        ids = {key: uuid.uuid4() for key in release.VOLUMES}
        self.expected = {key: str(value).upper() for key, value in ids.items()}
        self.expected["bytes"] = mib << 20
        self.expected["build"] = release.BUILD
        self.checkpoint = bytearray(shared.PAGE)
        struct.pack_into("<Q8x4sIQ", self.checkpoint, 16, 5, b"NXSB", 4096, mib << 8)
        self.checkpoint[72:88] = ids["container"].bytes
        struct.pack_into("<I4xQ", self.checkpoint, 104, 3, 1)
        with self.path.open("wb") as f:
            f.write(self.checkpoint)
            f.truncate(mib << 20)
        self.volumes = []
        for i, name in enumerate(("os", "data", "app", "systemos")):
            volume = bytearray(shared.PAGE)
            struct.pack_into("<Q16x4sI", volume, 8, i + 100, b"APSB", i)
            volume[240:256] = ids[name].bytes
            if i < 2:
                volume[40] = 16
                volume[964] = (1, 64)[i]
                volume[1008:1024] = ids["data"].bytes
            self.volumes.append((i, i + 100, (i + 1) * 10, volume))

    def test_two_images(self):
        for mib in (64, 100):
            self.fixture(mib)
            before = self.path.stat().st_mtime_ns
            result = shared.discover(self.path)
            self.assertEqual(result, self.expected)
            path = self.path.with_name("layout.json")
            path.write_text(json.dumps(result))
            self.assertEqual(release.load_layout(path), result)
            self.assertEqual(before, self.path.stat().st_mtime_ns)
            self.assertEqual([call.args[4] for call in self.runs.call_args_list],
                             [False, False, True, True])
            self.runs.reset_mock()

    def test_invalid_volume(self):
        for idx, offset, replacement in (
            (1, 8, b"\0"), (1, 32, b"XXXX"), (3, 36, b"\x02"), (0, 40, b"\0"),
            (2, 72, b"\x01"), (0, 964, b"\x40"), (1, 964, b"\0"),
            (0, 1008, bytes(16)), (1, 1008, bytes(16)), (2, 240, bytes(16)),
            (3, 240, self.volumes[2][3][240:256]), (1, 240, self.checkpoint[72:88]),
        ):
            with self.subTest(idx=idx, offset=offset):
                volume = self.volumes[idx][3]
                original = volume[:]
                volume[offset:offset + len(replacement)] = replacement
                with self.assertRaises(ValueError):
                    shared.discover(self.path)
                volume[:] = original
        self.volumes[2], self.volumes[3] = self.volumes[3], self.volumes[2]
        with self.assertRaisesRegex(ValueError, "slots"):
            shared.discover(self.path)
        self.volumes.pop()
        with self.assertRaisesRegex(ValueError, "slots"):
            shared.discover(self.path)

    def test_cryptex_and_overlap(self):
        for app, system, message in (([30, 10], [39, 14000], "alias"),
                                     ([40, 14000], [30, 10], "AppOS"),
                                     ([30, 10], [40, 10], "AppOS")):
            self.areas.update({30: [app], 40: [system]})
            with self.subTest(app=app, system=system), self.assertRaisesRegex(ValueError, message):
                shared.discover(self.path)

    def test_checkpoint_and_reader_errors(self):
        for off in (16, 24, 32, 36, 40, 72, 104, 112):
            self.fixture(64)
            self.checkpoint[off] ^= 1
            with self.subTest(off=off), self.assertRaisesRegex(ValueError, "checkpoint"):
                shared.discover(self.path)
        self.lib.object_block.side_effect = SystemExit("checksum mismatch")
        with self.assertRaisesRegex(ValueError, "checksum"):
            shared.discover(self.path)

    def test_replaced_image(self):
        original_inventory = shared.inventory

        def replace(*args):
            result = original_inventory(*args)
            self.path.rename(self.path.with_suffix(".old"))
            self.path.touch()
            return result

        with patch.object(shared, "inventory", replace), self.assertRaisesRegex(ValueError, "changed"):
            shared.discover(self.path)

    def test_regular_file_and_geometry(self):
        link = self.path.with_name("link")
        link.symlink_to(self.path)
        for path in (link, self.path.parent):
            with self.assertRaisesRegex(ValueError, "regular"):
                shared.discover(path)
        self.path.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "size"):
            shared.discover(self.path)
        self.reader.assert_not_called()
        self.path.write_bytes(self.checkpoint)
        with self.assertRaisesRegex(ValueError, "geometry"):
            shared.discover(self.path)
        self.fixture(64)
        with self.path.open("r+b") as f:
            f.seek(112)
            f.write(bytes(8))
        with self.assertRaisesRegex(ValueError, "descriptor"):
            shared.discover(self.path)
