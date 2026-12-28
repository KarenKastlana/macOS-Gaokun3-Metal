#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Fetch pinned public upstream repositories declared in pins/sources.lock.toml.

Usage:
    python3 tools/fetch.py              # clone/checkout all pinned upstreams into .build/{upstream,src}/
    python3 tools/fetch.py --dry-run    # list pinned repositories and commits without cloning
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "_lib"))

from paths import ROOT, SOURCES_LOCK, upstream_root

GIT = [
    "git",
    "--no-optional-locks",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "submodule.recurse=false",
    "-c",
    "filter.lfs.smudge=",
    "-c",
    "filter.lfs.clean=",
    "-c",
    "filter.lfs.process=",
    "-c",
    "filter.lfs.required=false",
]

# NativeMetal consumes multiple revisions, including one newer than its base.
FULL_HISTORY = {"UniXNU/NativeMetal"}

# Keep only the A690 table in the worktree. Iris consumes a few other
# pinned blobs by object ID to avoid path collisions on case-insensitive APFS.
SPARSE_FILES = {"gaokun3/linux": "drivers/gpu/drm/msm/adreno/a6xx_catalog.c"}

# Local directory aliases expected by NativeMetal build scripts (relative to upstream_root()).
LOCAL_NAMES = {
    "olivezane/UniXNU-caihong": "UniXNU-caihong-26C91",
    "UniXNU/UniXNU": "UniXNU-latest",
    "UniXNU/NativeMetal": "NativeMetal-latest",
    "UniXNU/Adreno740": "Adreno740-latest",
    "UniXNU/AdrenoMetal": "AdrenoMetal-latest",
    "UniXNU/metal2vulkan": "metal2vulkan-latest",
    "UniXNU/GopFramebuffer": "GopFramebuffer-latest",
    "UniXNU/UniXNU-sheng": "UniXNU-sheng-latest",
    "gaokun3/linux": "gaokun3-linux",
}


def fetch_repo(dest: Path, url: str, commit: str, *, history: bool = False,
               source: Path | None = None, required: tuple[str, ...] = (),
               sparse: str | None = None, blobs: tuple[str, ...] = ()) -> None:
    """Fetch the exact pin. A local source supplies objects, never a shared worktree."""
    fetch_url = source.resolve().as_uri() if source else url
    if dest.is_symlink():
        raise ValueError(f"refusing to change linked checkout: {dest}")
    if not dest.exists():
        # Publish only a complete checkout, so a failed first fetch can be retried.
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            stage = Path(tmp) / dest.name
            subprocess.run([*GIT, "init", "-q", stage], check=True)
            subprocess.run([*GIT, "-C", stage, "remote", "add", "origin", url], check=True)
            if sparse:
                git = [*GIT, "-C", stage]
                subprocess.run([*git, "sparse-checkout", "set", "--no-cone", "/" + sparse], check=True)
                subprocess.run([*git, "config", "remote.origin.promisor", "true"], check=True)
                subprocess.run([*git, "config", "remote.origin.partialclonefilter", "blob:none"], check=True)
            _checkout(stage, fetch_url, commit, history, required, sparse=sparse)
            cache_blobs(stage, url, commit, blobs)
            stage.rename(dest)
        return

    if not (dest / ".git").is_dir():
        raise ValueError(f"expected a standalone git checkout: {dest}")
    git = [*GIT, "-C", dest]
    current = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    # Rebuilding the same pin may have left generated, untracked profiles.
    untracked = "no" if current == commit else "normal"
    # Leave pre-existing full checkouts intact. At the same Linux pin we
    # consume only the catalog, so case collisions elsewhere are harmless.
    scope = ["--", sparse] if sparse and current == commit else []
    if subprocess.check_output([*git, "status", "--porcelain", f"--untracked-files={untracked}", *scope]):
        raise ValueError(f"local changes in {dest}, refusing to update")
    if current != commit or required or sparse or (history and (dest / ".git/shallow").exists()):
        _checkout(dest, fetch_url, commit, history, required, current=current, sparse=sparse)
    cache_blobs(dest, url, commit, blobs)


def cache_blobs(dest: Path, url: str, commit: str, blobs: tuple[str, ...]) -> None:
    """Prefetch immutable inputs excluded from a sparse checkout during make fetch."""
    if not blobs:
        return
    git = [*GIT, "-C", dest]
    if (dest / ".git/info/sparse-checkout").exists() and subprocess.check_output(
            [*git, "config", "remote.origin.url"], text=True).strip() != url:
        raise ValueError(f"unexpected partial clone origin: {dest}")
    for name in blobs:
        record = subprocess.check_output([*git, "ls-tree", "-z", commit, "--", name])
        if not re.fullmatch(rb"100644 blob [0-9a-f]{40}\t" + re.escape(name.encode()) + b"\0", record):
            raise ValueError(f"missing or linked pinned blob: {name}")
        subprocess.run([*git, "cat-file", "blob", f"{commit}:{name}"], stdout=subprocess.DEVNULL, check=True)


def _checkout(dest: Path, source: str, commit: str, history: bool,
              required: tuple[str, ...], *, current: str | None = None, sparse: str | None = None) -> None:
    git = [*GIT, "-C", dest]
    deepen = history and (dest / ".git/shallow").exists()
    pins = (commit, *required)
    # Avoid a lazy, potentially unbounded fetch from cat-file on a partial clone.
    if deepen or (sparse and current != commit) or any(
            subprocess.run([*git, "cat-file", "-e", f"{pin}^{{commit}}"],
                           stderr=subprocess.DEVNULL).returncode for pin in pins):
        depth = [] if history else ["--depth=1"]
        if sparse and (dest / ".git/info/sparse-checkout").exists():
            if subprocess.check_output([*git, "config", "remote.origin.url"], text=True).strip() != source:
                raise ValueError(f"unexpected partial clone origin: {dest}")
            # Named remote honors partialclonefilter for initial and later pins.
            source = "origin"
        subprocess.run([*git, "fetch", "-q", "--no-tags", *(["--unshallow"] if deepen else depth),
                        source, *pins], check=True)
    # Keep non-ancestor pins reachable even after FETCH_HEAD changes or git gc runs.
    for pin in required:
        subprocess.run([*git, "update-ref", f"refs/gaokun3/pins/{pin}", pin], check=True)
    if current != commit:
        if sparse and not subprocess.check_output(
                [*git, "ls-tree", commit, "--", sparse]).startswith(b"100644 blob "):
            raise ValueError(f"missing or linked pinned source: {sparse}")
        subprocess.run([*git, "checkout", "-q", "--no-overwrite-ignore", "--detach", commit], check=True)
    if sparse and ((dest / sparse).is_symlink() or not (dest / sparse).is_file()):
        raise ValueError(f"missing or linked pinned source: {dest / sparse}")


def fetch_all(data, base: Path, src_base: Path, *, dry_run: bool) -> None:
    plan = {}
    for section, root in (("upstream", base), ("kernel_src", src_base)):
        for name, entry in data.get(section, {}).items():
            commit = entry.get("commit", "")
            required = tuple(entry.get("required_commits", ()))
            if any(not re.fullmatch(r"[0-9a-f]{40}", pin) for pin in (commit, *required)):
                raise ValueError(f"missing or invalid pin: {section}.{name}")
            local = name.rsplit("/", 1)[-1]
            if section == "upstream":
                local = LOCAL_NAMES.get(name, local)
            dest = root / local
            if dest in plan or local in ("", ".", ".."):
                raise ValueError(f"invalid or duplicate checkout path: {dest}")
            plan[dest] = name, entry["url"], commit, required, tuple(entry.get("required_blobs", ()))

    # Two slots may patch the same commit differently. A file:// fetch copies
    # its objects once locally without hardlinks, alternates or a second download.
    sources = {}
    section = None
    for dest, (name, url, commit, required, blobs) in plan.items():
        sparse = SPARSE_FILES.get(name) if dest.parent == base else None
        source = None if sparse else sources.get((url, commit))
        if dry_run:
            if dest.parent != section:
                section = dest.parent
                print("#", "NativeMetal / reference upstreams" if section == base
                      else "Kernel / driver patch baseline", "->", section)
            print(f"{dest.name:28s} {commit} {url}", *required, *([sparse] if sparse else []), *blobs)
        else:
            print(f"[fetch] {name} -> {dest}" + (f" (from {source})" if source else ""), flush=True)
            fetch_repo(dest, url, commit, history=name in FULL_HISTORY, source=source, required=required,
                       sparse=sparse, blobs=blobs)
        if not sparse:
            sources.setdefault((url, commit), dest)


def _fetch_extra_pin(label: str, pin: dict, dest: Path, *, dry_run: bool) -> None:
    if dry_run:
        print(f"[{label}] {pin['commit']} {pin['url']} -> {dest}")
    elif dest.exists():
        if subprocess.run([*GIT, "-C", dest, "cat-file", "-e", pin["commit"] + "^{commit}"],
                          stderr=subprocess.DEVNULL).returncode:
            subprocess.run([*GIT, "-C", dest, "fetch", "--no-tags", pin["url"], pin["commit"]], check=True)
    else:
        print(f"[fetch] {label} -> {dest}", flush=True)
        fetch_repo(dest, pin["url"], pin["commit"])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true", help="list pinned repositories without cloning")
    optional = ap.add_mutually_exclusive_group()
    optional.add_argument("--images", action="store_true", help="fetch only IPSW and shared APFS tools")
    optional.add_argument("--audio-mic", action="store_true",
                          help="fetch only the pinned sheng input helpers")
    optional.add_argument("--audio-hal", action="store_true",
                          help="fetch only the pinned Pipa macOS speaker plug-in source")
    optional.add_argument("--video-planes", action="store_true",
                          help="fetch only the pinned TB710FU video-plane source")
    args = ap.parse_args()

    try:
        data = tomllib.loads(SOURCES_LOCK.read_text(encoding="utf-8"))
        extras = {
            "audio-mic": (data["audio_mic"], upstream_root() / LOCAL_NAMES["UniXNU/UniXNU-sheng"]),
            "audio-hal": (data["audio_hal"], upstream_root() / "UniXNU-pipa-macos27"),
            "video-planes": (data["video_planes"], ROOT / ".build/refs/UniXNU-tb710fu"),
        }
        if args.video_planes or args.audio_hal or args.audio_mic:
            key = "audio-mic" if args.audio_mic else ("audio-hal" if args.audio_hal else "video-planes")
            pin, dest = extras[key]
            _fetch_extra_pin(key, pin, dest, dry_run=args.dry_run)
            return
        if args.images:
            data = {section: {name: data[section][name] for name in names}
                    for section, names in (
                        ("upstream", ("olivezane/UniXNU-caihong",
                                      "yzddmr6/onepluspad-2pro-macos")),
                        ("kernel_src", ("UniXNU/UniXNU",)),
                    )}
        fetch_all(data, upstream_root(), ROOT / ".build/src", dry_run=args.dry_run)
        if not args.images:
            for key in ("video-planes", "audio-hal", "audio-mic"):
                pin, dest = extras[key]
                _fetch_extra_pin(key, pin, dest, dry_run=args.dry_run)
            import native_touch
            for filename, (base, sha) in native_touch.INPUTS.items():
                print("[touch]", sha, base + filename, flush=True)
                if not args.dry_run:
                    native_touch.pinned(filename, fetch=True)
        else:
            # The upstream Data seed uses DarwinBoot/Test/packed_ramdisk.py.
            tree = ROOT / ".build/src/UniXNU"
            if args.dry_run:
                print("# Data seed helper: drivers/DarwinBoot at the UniXNU gitlink")
            else:
                subprocess.run([*GIT, "-C", tree, "submodule", "update", "--init", "--depth", "1",
                                "--", "drivers/DarwinBoot"], check=True)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        ap.error(str(exc))


if __name__ == "__main__":
    main()
