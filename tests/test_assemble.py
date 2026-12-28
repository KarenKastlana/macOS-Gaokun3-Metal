# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Only an unambiguous, private attachment may reach diskutil or be removed."""
from contextlib import redirect_stderr
import errno
from io import BytesIO, StringIO
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/_lib"))
import assemble


class SeedGeometry(unittest.TestCase):
    def setUp(self):
        self.head = bytearray(4096)
        struct.pack_into("<4sIQ", self.head, 32, b"NXSB", 4096, 16)
        struct.pack_into("<IIQQ", self.head, 104, 3, 4, 1, 4)
        self.codec = Mock()
        self.lib = SimpleNamespace(PAGE=4096, NX_DESC_BLOCKS=104, OBJECT_TYPE_NXSB=1,
                                   grow=SimpleNamespace(packed_ramdisk=self.codec),
                                   object_block=Mock(side_effect=lambda data, *_: data))
        self.size = 16 * 4096

    def unpack(self, slack, *extra):
        self.codec.regions.return_value = self.size + slack, [(0, memoryview(self.head)), *extra]
        dest = BytesIO()
        assemble.unpack_seed(self.lib, b"packed", dest)
        self.lib.object_block.assert_called_with(self.head, 0, 1)
        return dest.getvalue()

    def test_exact_and_sparse_or_explicit_zero_tail(self):
        last = self.size - 4096
        payload = b"x" * 4096
        exact = self.unpack(0, (last, payload))
        self.assertEqual(len(exact), self.size)
        self.assertEqual(exact[last:], payload)
        self.assertEqual(self.unpack(64 << 20, (last, payload)), exact)
        self.assertEqual(self.unpack(8192, (last, payload + bytes(4096))), exact)
        self.assertEqual(self.unpack(8192, (last, payload), (self.size + 4096, bytes(4096))), exact)

    def test_nonzero_tail_in_partial_and_separate_extents(self):
        for extent in ((self.size - 4096, bytes(4096) + b"x" + bytes(4095)),
                       (self.size + (64 << 20) - 4096, bytes(4095) + b"x")):
            with self.subTest(offset=extent[0]), self.assertRaisesRegex(ValueError, "nonzero"):
                self.unpack(64 << 20, extent)

    def test_reject_short_oversize_and_bad_nxsb(self):
        for slack in (-4096, (64 << 20) + 4096):
            with self.assertRaisesRegex(ValueError, "seed geometry"):
                self.unpack(slack)
        for magic, page, blocks in ((b"APSB", 4096, 16), (b"NXSB", 8192, 8), (b"NXSB", 4096, 0)):
            struct.pack_into("<4sIQ", self.head, 32, magic, page, blocks)
            with self.assertRaisesRegex(ValueError, "seed geometry"):
                self.unpack(0)

    def test_checkpoint_must_fit_inside_nxsb_even_with_padding(self):
        for desc, data, start, base in ((3, 4, 1, 3), (3, 4, 0, 4), (3, 4, 1, 13), (3, 4, 14, 1)):
            struct.pack_into("<IIQQ", self.head, 104, desc, data, start, base)
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                self.unpack(64 << 20)


class ScratchImage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.raw = self.base / "Shared.raw"
        self.raw.touch()
        self.entities = [{"dev-entry": "/dev/disk70"}, {"dev-entry": "/dev/disk71"}]
        self.attachment = {"system-entities": self.entities, "image-path": str(self.raw)}
        self.volumes = [{"DeviceIdentifier": f"disk71s{idx}", "Roles": [role]}
                        for idx, role in enumerate(("System", "Data"), 1)]
        self.container = dict(ContainerReference="disk71", PhysicalStores=[dict(DeviceIdentifier="disk70")],
                              Volumes=self.volumes)
        self.run = self.enterContext(patch.object(assemble.subprocess, "run"))
        self.info = self.enterContext(patch.object(assemble, "attached_files", return_value=[self.attachment]))
        self.plist = self.enterContext(patch.object(assemble, "plist", return_value={"Containers": [self.container]}))

    def test_must_own_both_device_and_container(self):
        disk = assemble.Scratch(self.raw, self.entities)
        self.assertEqual(disk.volumes(2), self.volumes)
        self.info.return_value = [self.attachment] * 2
        with self.assertRaisesRegex(ValueError, "exchanged"):
            disk.invert(3, self.raw, "")
        self.info.return_value = [self.attachment]
        self.container["PhysicalStores"][0]["DeviceIdentifier"] = "disk0"
        with self.assertRaisesRegex(ValueError, "physical store"):
            disk.invert(3, self.raw, "")
        self.run.assert_not_called()

    def test_mounted_or_renumbered_volumes_refuse_inversion(self):
        disk = assemble.Scratch(self.raw, self.entities)
        for key, value in (("DeviceIdentifier", "disk71s3"), ("MountPoint", "/"), ("Roles", ["VM"])):
            with self.subTest(key=key), patch.dict(self.volumes[1], {key: value}):
                with self.assertRaisesRegex(ValueError, "volume set"):
                    disk.invert(3, self.raw, "")
        self.run.assert_not_called()

    def test_never_detach_exchanged_device(self):
        self.plist.return_value = self.attachment
        with self.assertRaisesRegex(ValueError, "refusing detach"):
            with assemble.attached(self.raw):
                self.attachment["image-path"] = str(self.base / "different")
        self.run.assert_not_called()

    def test_busy_detach_rechecks_ownership_and_retries_only_detach(self):
        self.plist.return_value = self.attachment
        self.run.side_effect = [subprocess.CalledProcessError(errno.EBUSY, "detach"), None]
        with patch.object(assemble.time, "sleep") as sleep, redirect_stderr(StringIO()):
            with assemble.attached(self.raw):
                pass
        sleep.assert_called_once()
        self.assertEqual(self.info.call_count, 2)
        self.assertEqual(self.run.call_args_list,
                         [call([assemble.HDI, "detach", "/dev/disk70"], check=True)] * 2)
        self.plist.assert_called_once()

    def test_busy_detach_stops_if_device_is_reassigned(self):
        self.run.side_effect = subprocess.CalledProcessError(errno.EBUSY, "detach")
        self.info.side_effect = [[self.attachment], []]
        with patch.object(assemble.time, "sleep"), redirect_stderr(StringIO()):
            with self.assertRaisesRegex(ValueError, "refusing detach"):
                assemble.detach(self.raw, "/dev/disk70")
        self.run.assert_called_once()

    def test_persistent_busy_preserves_private_image(self):
        self.plist.return_value = self.attachment
        self.run.side_effect = subprocess.CalledProcessError(errno.EBUSY, "detach")
        with patch.object(assemble.time, "sleep") as sleep, redirect_stderr(StringIO()):
            with self.assertRaises(subprocess.CalledProcessError):
                with assemble.scratch(self.base) as work:
                    raw = work / "Shared.raw"
                    raw.touch()
                    self.attachment["image-path"] = str(raw)
                    with assemble.attached(raw, readonly=True):
                        pass
        self.assertTrue(raw.is_file())
        self.assertEqual(self.run.call_count, 5)
        self.assertEqual(sleep.call_count, 4)

    def test_checkpoint_checks_fifth_volume_before_removal(self):
        disk = assemble.Scratch(self.raw, self.entities)
        vols = [dict(APFSVolumeUUID=f"00000000-0000-0000-0000-{i:012d}", Roles=[])
                for i in range(1, 6)]
        with patch.object(disk, "add_empty", return_value=vols), patch.object(disk, "volumes") as read:
            read.return_value = vols[:-1] + [vols[0]]
            with self.assertRaisesRegex(ValueError, "checkpoint volume changed"):
                disk.checkpoint()
            self.run.assert_not_called()
            read.side_effect = [vols, vols[:4]]
            disk.checkpoint()
            self.run.assert_called_once_with([assemble.DISK, "apfs", "deleteVolume",
                                            vols[4]["APFSVolumeUUID"]], check=True)

    def test_deferred_cleanup_only_for_inverted_staging_roots(self):
        msg = """warning: orphan omap mapping found for oid 33
warning: volume omap (fs_oid 0x20): 1 orphan mappings found
warning: found orphan omap mapping (oid 33 xid 691)
Remove orphan/invalid omap mapping objects? NO"""
        check = lambda text: assemble.staging_orphans(text, self.raw, [32, 65])
        self.assertTrue(check(msg))
        self.assertFalse(check("** Container OK"))
        for bad in (msg.replace("33", "34"), msg.replace("0x20", "0x10"),
                    msg.replace("33 xid", "34 xid"), msg + "\n" + msg,
                    msg + "\nwarning: bad extent", msg + "\nFix? NO", msg[:-6]):
            with self.subTest(text=bad), self.assertRaises(ValueError):
                check(bad)

    def test_existing_file_never_enters_checkpoint(self):
        with patch.object(assemble, "attached") as attach, self.assertRaisesRegex(ValueError, "private"):
            assemble.finish_inversions(self.raw, None)
        attach.assert_not_called()

    def test_keep_scratch_if_detach_fails(self):
        self.plist.return_value = self.attachment
        self.run.side_effect = subprocess.CalledProcessError(1, "detach")
        with self.assertRaises(subprocess.CalledProcessError), redirect_stderr(StringIO()):
            with assemble.scratch(self.base) as work:
                raw = work / "Shared.raw"
                raw.touch()
                self.attachment["image-path"] = str(raw)
                with assemble.attached(raw):
                    pass
        self.assertTrue(raw.exists())
        self.run.assert_called_once_with([assemble.HDI, "detach", "/dev/disk70"], check=True)
        with assemble.scratch(self.base) as clean:
            self.assertTrue(clean.exists())
        self.assertFalse(clean.exists())
