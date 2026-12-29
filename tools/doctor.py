#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline preflight. Only make build opts into installing a missing Rust toolchain."""

import sys

if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer is required. Set PYTHON to a suitable interpreter.")

import argparse
import importlib.util
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import uuid
import zipfile

if __name__ == "__main__":
    sys.dont_write_bytecode = True

sys.path.insert(0, str(Path(__file__).resolve().parent / "_lib"))
import release_apfs as release
from board import PROFILE, digest, require
from paths import BUILD, ROOT, firmware_file
from toolchain import bison_tool, llvm_tool, install_rust, rust_env, zstd_libdir


def output(*command):
    return subprocess.check_output(command, text=True, stderr=subprocess.STDOUT, timeout=15).strip()


def version(text, minimum):
    # glslang prints an ABI prefix, e.g. "Glslang Version: 11:16.6.0".
    found = re.search(r"\b\d+\.\d+(?:\.\d+)?\b", text)
    require(found and tuple(map(int, found[0].split("."))) >= tuple(map(int, minimum.split("."))),
            f"need >= {minimum}, found {text.splitlines()[0] if text else 'no version'}")
    return found[0]


def host():
    require(sys.platform == "darwin" and platform.machine() == "arm64",
            "the complete build needs native Apple Silicon macOS and Xcode")
    for module in ("venv", "ensurepip"):
        require(importlib.util.find_spec(module), f"Python module {module} missing for Mesa")
    return f"macOS {platform.mac_ver()[0]} arm64, Python {platform.python_version()}"


def xcode():
    versions = []
    for sdk in ("macosx", "iphoneos"):
        path = Path(output("xcrun", "--sdk", sdk, "--show-sdk-path"))
        require((path / "SDKSettings.plist").is_file(), f"{sdk} SDK missing")
        versions.append(sdk + " " + version(output("xcrun", "--sdk", sdk, "--show-sdk-version"), "27.0"))
        if sdk == "macosx":
            require((path / "System/Library/PrivateFrameworks/IOGPU.framework/IOGPU.tbd").is_file(),
                    "missing IOGPU.tbd in macOS SDK")
    for name in "clang clang++ ar ld libtool strip nm otool lipo iig migcom".split():
        require(Path(output("xcrun", "--find", name)).is_file(), f"Xcode {name} missing")
    return ", ".join(versions)


def rust(*, bootstrap=False):
    # Do not run rustup shims. They can download tools even for --version.
    env = rust_env()
    home, toolchain = Path(env["RUSTUP_HOME"]), env["RUSTUP_TOOLCHAIN"]
    base = home / "toolchains" / (toolchain + "-aarch64-apple-darwin")
    files = [base / rel for rel in ("bin/cargo", "bin/rustc", "lib/rustlib/src/rust/library/core/src/lib.rs")]
    if bootstrap and not all(path.is_file() for path in files):
        install_rust()
    for path in files:
        require(path.is_file(), f"missing {path}. Run make rust")
    return f"{toolchain} + rust-src under {home}"


def ipsw(pins, source):
    if source.startswith(("http://", "https://")):
        return "remote UNIXNU_IPSW configured, URL not probed"
    path = Path(source).expanduser() if source else BUILD / "ipsw" / pins["ipsw"]["filename"]
    if not source and not path.exists():
        return "no local archive, UniXNU can fetch kernel and trust caches from Apple"
    require(path.is_file(), f"missing local IPSW {path}")
    require(path.stat().st_size == pins["ipsw"]["bytes"], f"IPSW size mismatch for {path}")
    expected = {"BuildManifest.plist", pins["kernelcache"]["member"]}
    expected.update(item["member"] for item in pins["volumes"].values())
    with zipfile.ZipFile(path) as archive:
        missing = expected.difference(archive.namelist())
        require(not missing, "missing IPSW entries " + ", ".join(sorted(missing)))
    return f"{path.name} (size and ZIP directory only)"


def target_store(path):
    layout = release.load_layout(path, target=True)
    image = path.with_name("Shared.raw")
    require(image.is_file() and not image.is_symlink(), f"need a regular file at {image}")
    require(image.stat().st_size == layout["bytes"], f"{image} size differs from layout")
    with image.open("rb") as f:
        head = f.read(4096)
    require(head[32:36] == b"NXSB" and struct.unpack_from("<IQ", head, 36) == (4096, layout["bytes"] // 4096)
            and head[72:88] == uuid.UUID(layout["container"]).bytes,
            f"{image} container header differs from layout")
    return f"{image} (size and container header only)"


def dmgs(pins, folder):
    # shared_apfs.build hashes these plaintext images even when Shared.raw exists.
    missing = []
    for item in pins["volumes"].values():
        path = folder / item["member"].removesuffix(".aea")
        if not path.is_file() or path.stat().st_size != item["plaintext_bytes"]:
            missing.append(path.name)
    require(not missing, f"need plaintext DMGs of pinned sizes in {folder}: {', '.join(missing)}")
    return f"{folder} (sizes only)"


def firmware():
    pins = PROFILE["firmware_sha256"]
    for name in ("a660_gmu.bin", "a660_sqe.fw", "qcdxkmsuc8280.mbn", *(k for k in pins if k.startswith("wcn6855/"))):
        path = firmware_file(name)
        require(path.is_file() and digest(path) == pins[name], f"missing or changed firmware {name}")
    return "A690 and WCN6855 firmware digests match board profile"


def llvm(name):
    lines = output(llvm_tool(name), "--version").splitlines()
    require(lines, f"{name} did not report a version")
    return next((line for line in lines if "version" in line.lower()), lines[0])


def minimum_version(tool, minimum):
    return version(output(tool, "--version"), minimum)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--bootstrap-rust", action="store_true",
                      help="install missing Rust inputs after all other build requirements pass")
    mode.add_argument("--tools-only", action="store_true", help="skip Apple images and firmware")
    args = parser.parse_args(argv)
    os.environ.update(HOMEBREW_NO_AUTO_UPDATE="1", HOMEBREW_NO_ANALYTICS="1")
    errors = []

    def check(label, action, *params):
        try:
            print(f"OK   {label}: {action(*params)}")
        except (OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as err:
            errors.append(label)
            print(f"FAIL {label}: {err}")

    check("Host", host)
    check("Xcode", xcode)
    names = "git make bash tar perl xcrun codesign compression_tool dtc flex rustup cargo rustc"
    missing = [name for name in names.split() if not shutil.which(name)]
    if missing:
        errors.append("PATH")
        print("FAIL PATH: missing " + ", ".join(missing))
    for tool in ("clang", "lld-link", "llvm-ar", "llvm-objcopy", "llvm-objdump", "llvm-nm", "llvm-as", "llvm-dis"):
        check(tool, llvm, tool)
    # AvailabilityVersions CMakeLists, Meson 1.9.1 and Mesa's with_freedreno_vk -> with_bvh.
    for tool, minimum in (("cmake", "3.19.6"), ("ninja", "1.8.2"), ("glslangValidator", "12.2")):
        check(tool, minimum_version, tool, minimum)
    check("bison", bison_tool)
    check("libzstd.a", zstd_libdir)
    if not args.tools_only:
        pins = release.PINS
        check("IPSW", ipsw, pins, os.getenv("UNIXNU_IPSW", ""))
        check("Shared APFS", target_store, release.LAYOUT_PATH)
        check("Raw DMGs", dmgs, pins, release.IPSW)
        check("Firmware", firmware)
    check("Rust", lambda: rust(bootstrap=args.bootstrap_rust and not errors))
    free = shutil.disk_usage(BUILD if BUILD.is_dir() else ROOT).free
    print(f"INFO Build volume has {free / 2**30:.1f} GiB free")
    print("Missing requirements: " + ", ".join(errors) if errors else "Preflight passed")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
