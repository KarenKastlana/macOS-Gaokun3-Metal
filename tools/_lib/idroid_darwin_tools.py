#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage self-contained ARM64 Darwin auxiliary tools for running XNU kernel builds inside iDroid.

Downloads official prebuilt macOS ARM64 binaries onto the Linux host (total ~136 MiB):
  - Python 3.12 (astral-sh/python-build-standalone)
  - LLVM binutils (rust-lang llvm-tools: llvm-objcopy, llvm-nm, llvm-ar, llvm-objdump, llvm-readobj, llvm-as, llvm-dis)
  - CMake 4.5.2 (Kitware/CMake)
  - Ninja 1.13.2 (ninja-build/ninja)
  - dtc v1.7.2 source with pre-generated flex/bison C files (compiled in ~1s inside iDroid with xcrun clang)

Usage (on Linux host before booting iDroid):
    python3 tools/_lib/idroid_darwin_tools.py --out .build/idroid-stage/darwin-tools

Inside iDroid:
    source /work/workspace/.build/idroid-stage/darwin-tools/env.sh
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

PYTHON_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
    "cpython-3.12.16%2B20261215-aarch64-apple-darwin-install_only.tar.gz"
)
LLVM_TOOLS_URL = (
    "https://static.rust-lang.org/dist/2026-12-24/"
    "llvm-tools-1.101.0-aarch64-apple-darwin.tar.xz"
)
CMAKE_URL = (
    "https://github.com/Kitware/CMake/releases/download/v4.5.2/"
    "cmake-4.5.2-macos-universal.tar.gz"
)
NINJA_URL = (
    "https://github.com/ninja-build/ninja/releases/download/v1.13.2/"
    "ninja-mac.zip"
)
DTC_URL = "https://github.com/dgibson/dtc/archive/refs/tags/v1.7.2.tar.gz"


def _download(url: str, dest: Path) -> Path:
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"[idroid-tools] downloading {dest.name} ...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "gaokun3-macos-ci/1.0"})
    with urllib.request.urlopen(req, timeout=180) as resp, tmp.open("wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    tmp.replace(dest)
    return dest


def _stage_dtc(cache: Path, out: Path) -> None:
    dtc_dir = out / "dtc-src"
    if (dtc_dir / "dtc-lexer.lex.c").is_file() and (dtc_dir / "dtc-parser.tab.c").is_file():
        return
    tgz = _download(DTC_URL, cache / "dtc-v1.7.2.tar.gz")
    if dtc_dir.exists():
        shutil.rmtree(dtc_dir)
    tmp = out / "_dtc_tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    with tarfile.open(tgz, "r:gz") as tf:
        tf.extractall(tmp)
    src = next(tmp.glob("dtc-*"))
    src.rename(dtc_dir)
    shutil.rmtree(tmp)
    # Generate flex/bison C outputs on Linux host so iDroid only needs `xcrun clang`.
    subprocess.run(["flex", "-odtc-lexer.lex.c", "dtc-lexer.l"], cwd=dtc_dir, check=True)
    subprocess.run(["bison", "-b", "dtc-parser", "-d", "dtc-parser.y"], cwd=dtc_dir, check=True)
    (dtc_dir / "version_gen.h").write_text('#define DTC_VERSION "DTC 1.7.2"\n', encoding="utf-8")


def _write_env_sh(out: Path) -> None:
    bin_dir = out / "bin"
    bin_dir.mkdir(exist_ok=True)
    brew_shim = bin_dir / "brew"
    brew_shim.write_text(
        """#!/bin/sh
# Minimal shim so pinned upstream UniXNU scripts calling `brew --prefix llvm` find staged LLVM binutils.
if [ "${1:-}" = "--prefix" ] && [ "${2:-}" = "llvm" ] && [ -n "${GK3_LLVM_BIN:-}" ]; then
  dirname "$GK3_LLVM_BIN"
  exit 0
fi
exit 1
""",
        encoding="utf-8",
    )
    brew_shim.chmod(0o755)
    env_sh = out / "env.sh"
    env_sh.write_text(
        """#!/bin/sh
# Source this inside iDroid (sh or bash) to put Python 3.12, CMake, Ninja, LLVM binutils, and dtc on PATH.
if [ -n "${BASH_SOURCE:-}" ]; then
  _GK3_TOOLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
else
  _GK3_TOOLS_DIR="/work/workspace/.build/idroid-stage/darwin-tools"
fi
export GK3_LLVM_BIN="$_GK3_TOOLS_DIR/llvm/bin"
export PATH="$_GK3_TOOLS_DIR/python/bin:$_GK3_TOOLS_DIR/bin:$GK3_LLVM_BIN:/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/bin:/Applications/Xcode.app/Contents/Developer/usr/bin:$PATH"

if [ ! -x "$_GK3_TOOLS_DIR/bin/dtc" ] && [ -d "$_GK3_TOOLS_DIR/dtc-src" ]; then
  _sdk="$(xcrun --sdk macosx --show-sdk-path)"
  (
    cd "$_GK3_TOOLS_DIR/dtc-src"
    xcrun clang -O2 -isysroot "$_sdk" -DNO_YAML -I. -Ilibfdt \
      checks.c data.c dtc.c flattree.c fstree.c livetree.c srcpos.c treesource.c util.c \
      dtc-lexer.lex.c dtc-parser.tab.c \
      -o "$_GK3_TOOLS_DIR/bin/dtc"
  )
fi
""",
        encoding="utf-8",
    )
    env_sh.chmod(0o755)


def stage_all(out: Path, cache: Path) -> None:
    out = out.resolve()
    cache = cache.resolve()
    out.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    bin_dir = out / "bin"
    bin_dir.mkdir(exist_ok=True)

    # 1. Python 3.12 (arm64-apple-darwin)
    if not (out / "python/bin/python3").is_file():
        tgz = _download(PYTHON_URL, cache / "python312-darwin-arm64.tar.gz")
        with tarfile.open(tgz, "r:gz") as tf:
            tf.extractall(out)

    # 2. LLVM binutils from rust-lang llvm-tools (~25.6 MiB)
    llvm_bin = out / "llvm/bin"
    if not (llvm_bin / "llvm-objcopy").is_file():
        txz = _download(LLVM_TOOLS_URL, cache / "llvm-tools-darwin-arm64.tar.xz")
        tmp = out / "_llvm_tmp"
        if tmp.exists():
            shutil.rmtree(tmp)
        with tarfile.open(txz, "r:xz") as tf:
            tf.extractall(tmp)
        src_bin = next(tmp.rglob("llvm-objcopy")).parent
        llvm_dir = out / "llvm"
        if llvm_dir.exists():
            shutil.rmtree(llvm_dir)
        llvm_bin.mkdir(parents=True)
        for item in src_bin.iterdir():
            if item.is_file() or item.is_symlink():
                shutil.copy2(item, llvm_bin / item.name, follow_symlinks=False)
        # Copy any companion shared libraries if present
        for lib_candidate in (src_bin.parent / "lib", src_bin.parent.parent / "lib"):
            if lib_candidate.is_dir():
                dst_lib = llvm_dir / "lib"
                dst_lib.mkdir(exist_ok=True)
                for lib in lib_candidate.glob("*.dylib"):
                    shutil.copy2(lib, dst_lib / lib.name, follow_symlinks=False)
        shutil.rmtree(tmp)

    # 3. CMake (macos-universal)
    if not (bin_dir / "cmake").is_file():
        tgz = _download(CMAKE_URL, cache / "cmake-macos-universal.tar.gz")
        cmake_root = out / "cmake"
        if cmake_root.exists():
            shutil.rmtree(cmake_root)
        tmp = out / "_cmake_tmp"
        if tmp.exists():
            shutil.rmtree(tmp)
        with tarfile.open(tgz, "r:gz") as tf:
            tf.extractall(tmp)
        next(tmp.glob("cmake-*")).rename(cmake_root)
        shutil.rmtree(tmp)
        cmake_bin = cmake_root / "CMake.app/Contents/bin/cmake"
        if not cmake_bin.is_file():
            cmake_bin = next(cmake_root.rglob("bin/cmake"))
        (bin_dir / "cmake").symlink_to(os.path.relpath(cmake_bin, bin_dir))

    # 4. Ninja (macos-universal)
    if not (bin_dir / "ninja").is_file():
        z = _download(NINJA_URL, cache / "ninja-mac.zip")
        with zipfile.ZipFile(z) as zf:
            zf.extract("ninja", bin_dir)
        (bin_dir / "ninja").chmod((bin_dir / "ninja").stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # 5. dtc source + flex/bison pre-generated parser
    _stage_dtc(cache, out)
    _write_env_sh(out)
    print(f"[idroid-tools] PASS staged Darwin ARM64 kernel tools -> {out}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cache", type=Path, default=None)
    args = ap.parse_args()
    cache = args.cache or (args.out.parent / "downloads")
    stage_all(args.out, cache)


if __name__ == "__main__":
    main()
