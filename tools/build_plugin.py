#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build and verify the arm64e NativeMetal A690 M9 plugin."""

from __future__ import annotations

import argparse
import os
import tempfile
import shutil
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_LIB = Path(__file__).resolve().parent / "_lib"
sys.path.insert(0, str(_LIB))

import build_nm_a690_plugin as _impl


def _publish_latest(work: Path, target: Path) -> None:
    bundle = work / "NativeAdrenoMetal.bundle"
    receipt = work / "bundle-receipt.json"
    if not (bundle.is_dir() and receipt.is_file()):
        raise RuntimeError("missing verified M9 bundle or receipt")
    dst_bundle = target / "NativeAdrenoMetal.bundle"
    if dst_bundle.exists():
        shutil.rmtree(dst_bundle)
    shutil.copytree(bundle, dst_bundle)
    shutil.copy2(receipt, target / "bundle-receipt.json")
    print(f"[build_plugin] Published latest bundle -> {target}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work-dir", type=Path, help="keep a separate build in a new directory without publishing")
    args = ap.parse_args(argv)
    os.umask(0o077)
    if args.work_dir is not None:
        _impl.build_m9(args.work_dir.resolve())
        return
    out = _ROOT / ".build/nm_a690_plugin"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as temp:
        work = Path(temp) / "m9"
        _impl.build_m9(work)
        _publish_latest(work, out)


if __name__ == "__main__":
    main()
