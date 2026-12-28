#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build the NativeMetal A690 GPU plugin (arm64e) from pinned upstream sources.

Usage:
    python3 tools/build_plugin.py                    # default M9 build (--ws-gmem --ws-capture-fix --sync-video-planes)
    python3 tools/build_plugin.py --help             # show all plugin build options
"""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_LIB = Path(__file__).resolve().parent / "_lib"
sys.path.insert(0, str(_LIB))

import build_nm_a690_plugin as _impl

DEFAULT_M9_ARGS = ("--ws-gmem", "--ws-capture-fix", "--sync-video-planes")


def _publish_latest(work: Path, target: Path) -> None:
    bundle = work / "NativeAdrenoMetal.bundle"
    receipt = work / "bundle-receipt.json"
    if not (bundle.is_dir() and receipt.is_file()):
        return
    dst_bundle = target / "NativeAdrenoMetal.bundle"
    if dst_bundle.exists():
        shutil.rmtree(dst_bundle)
    shutil.copytree(bundle, dst_bundle)
    shutil.copy2(receipt, target / "bundle-receipt.json")
    print(f"[build_plugin] Published latest bundle -> {target}")


def _has_flag(argv: list[str], *names: str) -> bool:
    for arg in argv:
        for name in names:
            if arg == name or arg.startswith(name + "="):
                return True
    return False


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    out_root = _ROOT / ".build/nm_a690_plugin"
    publish_work: Path | None = None
    if _has_flag(args, "-h", "--help"):
        sys.argv = [sys.argv[0], *args]
    else:
        if not args:
            args = list(DEFAULT_M9_ARGS)
        if not _has_flag(args, "--work-dir"):
            tag = "m9" if "--ws-gmem" in args else ("m8b" if "--ws-tiles" in args else "custom")
            publish_work = out_root / f"{tag}-{int(time.time())}"
            args = [*args, "--work-dir", str(publish_work)]
        sys.argv = [sys.argv[0], *args]
    _impl.main()
    if publish_work is not None:
        _publish_latest(publish_work, out_root)


if __name__ == "__main__":
    main()
