# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Shared workspace paths and source pins for macos-gaokun3.

Unifies all upstream checkouts under `.build/upstream/` (override via
GK3_UPSTREAM_DIR), hardware firmware blobs under `firmware/` (override via
GK3_FIRMWARE_DIR), and pinned commits in `pins/sources.lock.toml`.
"""

from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / ".build"
SOURCES_LOCK = ROOT / "pins/sources.lock.toml"


@lru_cache(maxsize=1)
def kernel_src_pins() -> dict[str, str]:
    """Return pinned kernel/driver source commits from pins/sources.lock.toml."""
    import tomllib

    data = tomllib.loads(SOURCES_LOCK.read_text(encoding="utf-8"))
    return {name: entry["commit"] for name, entry in data["kernel_src"].items()}


def upstream_root() -> Path:
    env = os.environ.get("GK3_UPSTREAM_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return BUILD / "upstream"


def upstream_repo(name: str) -> Path:
    return upstream_root() / name


def firmware_root() -> Path:
    env = os.environ.get("GK3_FIRMWARE_DIR")
    return Path(env).expanduser().resolve() if env else ROOT / "firmware"


def firmware_file(rel: str) -> Path:
    return firmware_root() / rel


def runtime_dir(name: str) -> Path:
    p = BUILD / name
    p.mkdir(parents=True, exist_ok=True)
    return p


def optional_d30_backup() -> Path | None:
    for parent in (BUILD / "backups", ROOT / ".local/backups"):
        if parent.is_dir():
            matches = sorted(parent.glob("D30-Screen-*"))
            if matches:
                return matches[-1]
    return None


def deployment_dir(root=ROOT):
    """Never split an existing install across state directories or change its lock."""
    old, new = root / ".build/native", root / ".local/deploy"
    markers = ("installed", "installed-slot", "installed-options.json",
               "journal-before", "mac-update.lock")
    def occupied(folder):
        return any((folder / name).exists() for name in markers)

    if occupied(old):
        if occupied(new):
            raise ValueError("conflicting deployment records in .local/deploy and .build/native")
        return old
    return new


def clean_generated(root=ROOT):
    """Delete only known intermediate products. Keep slots, receipts, sources and state."""
    import shutil
    build = root / ".build"
    if build.is_symlink():
        raise ValueError("refusing to clean a linked .build")
    for name in ("efi", "pm4_a690", "gaokun3-device", "reports"):
        path = build / name
        if path.is_symlink():
            raise ValueError(f"refusing to clean a linked {path}")
        if name == "efi" and (path / "Mu_Basecore").exists():
            raise ValueError("preserve the older .build/efi/Mu_Basecore checkout before cleaning")
        if path.is_dir():
            shutil.rmtree(path)
