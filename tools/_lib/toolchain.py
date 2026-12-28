# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Discover build tools only when the calling target needs them."""

from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def _probe(command, *args):
    try:
        result = subprocess.run([command, *args], capture_output=True, text=True,
                                timeout=15, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    return Path(value) if value else None


@lru_cache(maxsize=8)
def _brew_prefix(brew, formula):
    return _probe(brew, "--prefix", formula) if brew else None


def llvm_tool(name: str) -> Path:
    """Keep the executable basename intact (llvm-lib and lld-link are aliases)."""
    if not name or Path(name).name != name:
        raise ValueError("expected an LLVM executable name")
    override = os.getenv("GK3_LLVM_BIN") or os.getenv("LLVM_BIN")
    if override:
        path = shutil.which(name, path=str(Path(override).expanduser()))
        if path:
            return Path(path).absolute()
    path = shutil.which(name)
    if not path:
        prefix = _brew_prefix(shutil.which("brew"), "lld" if name == "lld-link" else "llvm")
        if prefix:
            path = shutil.which(name, path=str(prefix / "bin"))
    if not path:
        raise FileNotFoundError(f"{name} missing. Set GK3_LLVM_BIN or add it to PATH")
    return Path(path).absolute()


def verify_arm64e(archive: Path, expected: int | None = None) -> int:
    """Check each Mach-O member. Linux lipo cannot reliably inspect Darwin archives."""
    headers = subprocess.check_output([llvm_tool("llvm-readobj"), "--file-headers", archive], text=True)
    count = headers.count("File: ")
    if not count or (expected is not None and count != expected) or any(
        headers.count(field) != count for field in (
            "Magic: Magic64 (0xFEEDFACF)", "CpuType: Arm64 (0x100000C)",
            "CpuSubType: CPU_SUBTYPE_ARM64E ", "FileType: Relocatable (0x1)",
        )
    ):
        raise ValueError(f"expected arm64e Mach-O objects in {archive}")
    return count


def bison_tool() -> Path:
    """Find a Mesa-compatible Bison even when the older system parser is first."""
    def candidates():
        override = os.getenv("GK3_BISON")
        if override:
            yield Path(override).expanduser().absolute()
            return
        on_path = shutil.which("bison")
        if on_path:
            yield Path(on_path).absolute()
        prefix = _brew_prefix(shutil.which("brew"), "bison")
        if prefix:
            yield prefix / "bin/bison"

    for path in candidates():
        if path.is_file() and os.access(path, os.X_OK):
            try:
                text = subprocess.check_output([path, "--version"], text=True,
                                               stderr=subprocess.STDOUT, timeout=15)
            except (OSError, subprocess.SubprocessError):
                continue
            version = re.search(r"\b(\d+)\.(\d+)", text)
            if version and tuple(map(int, version.groups())) >= (3, 7):
                return path
    raise ValueError("need Bison >= 3.7 for Mesa IR3. Set GK3_BISON to its executable or update PATH")


def host_clangxx() -> Path:
    """Locate the host driver for preflight (compile with host_cxx_command)."""
    if sys.platform != "darwin":
        return llvm_tool("clang++")
    driver = _probe("xcrun", "--sdk", "macosx", "--find", "clang++")
    if not driver or not driver.is_file() or not os.access(driver, os.X_OK):
        raise FileNotFoundError("macOS host clang++ missing. Check xcrun and xcode-select")
    return driver.absolute()


def host_cxx_command() -> list[str]:
    # xcrun sets SDKROOT. Running the raw Xcode binary can lose libc++ headers.
    # Force the macOS ASan runtime even when XNU prepends a different LLVM.
    if sys.platform == "darwin":
        return ["xcrun", "--sdk", "macosx", "clang++"]
    return [str(host_clangxx())]


def _has_zstd(path: Path | None) -> bool:
    if not path:
        return False
    names = ("libzstd.a",) if sys.platform == "darwin" else ("libzstd.a", "libzstd.so")
    return any((path / name).is_file() for name in names)


def zstd_libdir() -> Path:
    """Find the host libzstd archive used by the Mesa and AIR tests."""
    override = os.getenv("GK3_ZSTD_LIBDIR")
    if override:
        path = Path(override).expanduser()
    else:
        path = _probe("pkg-config", "--variable=libdir", "libzstd")
        if path and not _has_zstd(path):
            # Ubuntu/Debian libzstd.pc can report /usr/lib while the archive
            # lives under a multiarch subdirectory (/usr/lib/<triplet>).
            for sub in ("aarch64-linux-gnu", "x86_64-linux-gnu"):
                if _has_zstd(path / sub):
                    path = path / sub
                    break
        if not _has_zstd(path):
            prefix = _brew_prefix(shutil.which("brew"), "zstd")
            path = prefix / "lib" if prefix else None
    if not _has_zstd(path):
        raise FileNotFoundError("host libzstd.a missing. Set GK3_ZSTD_LIBDIR or install zstd")
    return path.absolute()


def rust_env():
    """Use a private toolchain by default and preserve an explicit developer location."""
    home = os.getenv("RUSTUP_HOME") or Path(__file__).resolve().parents[2] / ".build/rustup"
    return {"RUSTUP_HOME": str(Path(home).expanduser().resolve()), "RUSTUP_TOOLCHAIN": "1.98.0"}


def install_rust():
    env = rust_env()
    subprocess.run(["rustup", "toolchain", "install", env["RUSTUP_TOOLCHAIN"], "--profile", "minimal",
                    "--component", "rust-src", "--no-self-update"], check=True, env={**os.environ, **env})
