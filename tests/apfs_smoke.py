#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Opt-in Mac integration test with temporary APFS files, no Apple images or tablet."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/_lib"))
import assemble
import shared_apfs
from board import digest, require


def test(work):
    lib = shared_apfs.reader()
    source = work / "contents"
    source.mkdir()
    (source / "check").write_bytes(b"gk3-test" * 4096)
    for name in ("System", "Data", "App", "SystemOS"):
        subprocess.run([assemble.HDI, "create", "-size", "128m", "-layout", "NONE",
                        "-fs", "APFS", "-volname", name, "-format", "UDTO",
                        "-srcfolder", source, work / (name + ".cdr")], check=True)
    raw = (work / "System.cdr").rename(work / "Shared.raw")
    seed = work / "seed.dbr"
    lib.grow.packed_ramdisk.pack(work / "Data.cdr", seed)
    assemble.import_data(lib, raw, seed, 8 << 30)
    subprocess.run(["/sbin/fsck_apfs", "-n", raw], check=True)
    for slot, name in enumerate(("App", "SystemOS"), 3):
        image = work / (name + ".cdr")
        with assemble.attached(raw) as disk:
            disk.invert(slot, image, digest(image))
    subprocess.run(["/sbin/fsck_apfs", "-n", raw], check=True)
    assemble.finish_inversions(raw, lib)
    with assemble.opened(lib, raw) as image:
        vols = lib.Container(image).volumes()
        require(len(vols) == 4 and vols[0][3][1008:1024] == vols[1][3][1008:1024] ==
                vols[1][3][240:256], "wrong System/Data group")
    try:
        shared_apfs.discover(raw)
    except ValueError as exc:
        if str(exc) != "integrity_meta_oid":
            raise
    else:
        raise ValueError("missing cryptex integrity metadata was accepted")
    try:
        assemble.check_seals(raw)
    except subprocess.CalledProcessError as exc:
        if Path(exc.cmd[0]).name != "apfs_checkseal" or "unsealed volume" not in (exc.output or ""):
            raise
        print("PASS local APFS: populated Data, four volumes, two inversions, fsck and unsealed rejection")
        return
    raise ValueError("unsealed test volume was accepted")


if __name__ == "__main__":
    if sys.platform != "darwin":
        sys.exit("check-images requires macOS")
    with assemble.scratch(ROOT / ".build") as work:
        test(work)
