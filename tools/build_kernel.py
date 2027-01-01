#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build the Gaokun3 macOS 27.3.1 (26C91) kernel, Wi-Fi core, and bootable EFI package.

Usage:
    python3 tools/build_kernel.py              # build ath11k core + XNU kernel + boot package
    python3 tools/build_kernel.py --skip-wifi  # rebuild kernel and package without rebuilding ath11k
    python3 tools/build_kernel.py --assertions # diagnostic DEVELOPMENT kernel with MACH_ASSERT/IOASSERT/PROC_REF_DEBUG enabled
    python3 tools/build_kernel.py --system-keychain  # see board/gaokun3/SYSTEM_KEYCHAIN.md
    python3 tools/build_kernel.py --package-only  # validate and package the current candidate only
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_LIB = Path(__file__).resolve().parent / "_lib"
sys.path.insert(0, str(_LIB))


def _run_lib(script: str, *args: str) -> None:
    env = dict(os.environ)
    pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{_LIB}:{pp}" if pp else str(_LIB)
    subprocess.run([sys.executable, "-B", str(_LIB / script), *args], cwd=_ROOT, env=env, check=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skip-wifi", action="store_true", help="skip rebuilding the ath11k Wi-Fi core")
    ap.add_argument("--package-only", action="store_true", help="skip compiling and only validate/package the current candidate")
    ap.add_argument("--system-keychain", action="store_true",
                    help="build a separate AKS development candidate without deploying it")
    ap.add_argument("--assertions", action="store_true",
                    help="keep XNU MACH_ASSERT, proc_ref_debug, and IOASSERT enabled (diagnostic DEVELOPMENT build)")
    ap.add_argument("--iris-arp-check",action="store_true",help="add a root-only one-shot memory ownership test")
    args = ap.parse_args()
    if args.package_only:
        if args.assertions or args.system_keychain or args.iris_arp_check:
            ap.error("--package-only cannot build a diagnostic kernel")
        _run_lib("device_package.py")
        return
    if args.system_keychain and os.environ.get("GK3_OS", "26C91") != "26C91":
        ap.error("--system-keychain requires a full 26C91 build")
    if not args.skip_wifi:
        if not (_ROOT / ".build/wifi/Ath12kWifi").is_dir():
            _run_lib("wifi/ath11k.py", "--fetch")
        _run_lib("wifi/ath11k.py")
    # device.build verifies the package by digest before updating its marker.
    options = ("iris_arp_check", "assertions", "system_keychain")
    _run_lib("device.py", *("--" + key.replace("_", "-") for key in options if getattr(args, key)))


if __name__ == "__main__":
    main()
