#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Resolve declarative build configuration from build.env, build.local.env, env vars, and CI overrides.

Precedence (highest wins):
  1. Explicit --override KEY=VALUE (e.g. non-empty workflow_dispatch inputs)
  2. Explicit shell environment variables (non-empty)
  3. build.local.env (optional, gitignored local developer overrides)
  4. build.env (tracked repository defaults)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

MIN_GIB = 22
MAX_GIB = 1354
USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,30}$")
OUTPUT_MODES = ("efi-only", "private-artifact", "rclone-remote")

KEYS = (
    "IMAGE_SIZE_GIB",
    "IMAGE_USERNAME",
    "IMAGE_REAL_NAME",
    "IMAGE_NO_USER",
    "IMAGE_DEFAULT_PASSWORD",
    "IMAGE_OUTPUT_MODE",
    "TCBLAUNCH_URL",
    "TCBLAUNCH_SHA256",
)

# Mapping from env key to GitHub Actions job output name (password intentionally excluded).
GITHUB_OUTPUT_KEYS = {
    "IMAGE_SIZE_GIB": "size_gib",
    "IMAGE_USERNAME": "username",
    "IMAGE_REAL_NAME": "real_name",
    "IMAGE_NO_USER": "no_user",
    "IMAGE_OUTPUT_MODE": "output_mode",
    "TCBLAUNCH_URL": "tcblaunch_url",
    "TCBLAUNCH_SHA256": "tcblaunch_sha256",
}

INHERIT_SENTINELS = frozenset({"", "inherit"})


def _parse_bool(key: str, raw: str) -> bool:
    low = raw.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{key} must be a boolean (true/false), got {raw!r}")


def _check_single_line(key: str, raw: str) -> str:
    if any(ord(ch) < 0x20 or ch == "\x7f" for ch in raw):
        raise ValueError(f"{key} must not contain control characters or newlines")
    return raw


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a static shell-compatible KEY=VALUE env file without executing shell code."""
    values: dict[str, str] = {}
    for lineno, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            raise ValueError(f"{path.name}:{lineno}: expected KEY=VALUE")
        key, val_part = line.split("=", 1)
        key = key.strip()
        if key not in KEYS:
            raise ValueError(f"{path.name}:{lineno}: unknown build.env key {key!r}")
        val_part = val_part.strip()
        if not val_part:
            values[key] = ""
            continue
        # Reject command substitution / variable expansion so build.env stays static data.
        if "$(" in val_part or "`" in val_part or "${" in val_part:
            raise ValueError(f"{path.name}:{lineno}: dynamic shell expansion is not allowed in {key}")
        tokens = shlex.split(val_part, comments=True)
        if not tokens:
            values[key] = ""
        elif len(tokens) == 1:
            values[key] = tokens[0]
        else:
            raise ValueError(f"{path.name}:{lineno}: quote values containing spaces for {key}")
    return values


def validate_config(raw: dict[str, str]) -> dict[str, str]:
    missing = [k for k in KEYS if k not in raw]
    if missing:
        raise ValueError(f"missing required build.env keys: {', '.join(missing)}")

    out: dict[str, str] = {}

    size_str = raw["IMAGE_SIZE_GIB"].strip()
    if not re.fullmatch(r"\d+", size_str):
        raise ValueError(f"IMAGE_SIZE_GIB must be an integer ({MIN_GIB}..{MAX_GIB}), got {size_str!r}")
    size_gib = int(size_str)
    if not (MIN_GIB <= size_gib <= MAX_GIB):
        raise ValueError(f"IMAGE_SIZE_GIB must be between {MIN_GIB} and {MAX_GIB}, got {size_gib}")
    out["IMAGE_SIZE_GIB"] = str(size_gib)

    username = raw["IMAGE_USERNAME"].strip()
    if not USERNAME_RE.match(username):
        raise ValueError(f"IMAGE_USERNAME {username!r} must match {USERNAME_RE.pattern}")
    out["IMAGE_USERNAME"] = username

    real_name = _check_single_line("IMAGE_REAL_NAME", raw["IMAGE_REAL_NAME"].strip())
    if not real_name:
        raise ValueError("IMAGE_REAL_NAME must not be empty")
    out["IMAGE_REAL_NAME"] = real_name

    out["IMAGE_NO_USER"] = "true" if _parse_bool("IMAGE_NO_USER", raw["IMAGE_NO_USER"]) else "false"

    default_pw = _check_single_line("IMAGE_DEFAULT_PASSWORD", raw["IMAGE_DEFAULT_PASSWORD"])
    if not default_pw:
        raise ValueError("IMAGE_DEFAULT_PASSWORD must not be empty")
    out["IMAGE_DEFAULT_PASSWORD"] = default_pw

    mode = raw["IMAGE_OUTPUT_MODE"].strip()
    if mode not in OUTPUT_MODES:
        raise ValueError(f"IMAGE_OUTPUT_MODE must be one of {', '.join(OUTPUT_MODES)}, got {mode!r}")
    out["IMAGE_OUTPUT_MODE"] = mode

    for url_key in ("TCBLAUNCH_URL",):
        url = _check_single_line(url_key, raw[url_key].strip())
        if not url.startswith("https://"):
            raise ValueError(f"{url_key} must start with https://, got {url!r}")
        out[url_key] = url

    tcblaunch_sha = _check_single_line("TCBLAUNCH_SHA256", raw["TCBLAUNCH_SHA256"].strip()).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", tcblaunch_sha):
        raise ValueError(f"TCBLAUNCH_SHA256 must be a 64-character hex SHA-256 digest, got {tcblaunch_sha!r}")
    out["TCBLAUNCH_SHA256"] = tcblaunch_sha

    return out


def load_config(
    *,
    root: Path = ROOT,
    env: dict[str, str] | None = None,
    overrides: dict[str, str] | None = None,
) -> dict[str, str]:
    base_file = root / "build.env"
    if not base_file.is_file():
        raise FileNotFoundError(f"missing {base_file}")
    merged = parse_env_file(base_file)

    local_file = root / "build.local.env"
    if local_file.is_file():
        merged.update(parse_env_file(local_file))

    proc_env = os.environ if env is None else env
    for key in KEYS:
        val = proc_env.get(key)
        if val is not None and val.strip() not in INHERIT_SENTINELS:
            merged[key] = val

    if overrides:
        for key, val in overrides.items():
            if key not in KEYS:
                raise ValueError(f"unknown override key {key!r}")
            if val is not None and val.strip() not in INHERIT_SENTINELS:
                merged[key] = val

    return validate_config(merged)


def write_github_output(cfg: dict[str, str], output_path: Path) -> None:
    lines = [f"{out_name}={cfg[key]}\n" for key, out_name in GITHUB_OUTPUT_KEYS.items()]
    with output_path.open("a", encoding="utf-8") as fh:
        fh.writelines(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=ROOT, help="repository root containing build.env")
    ap.add_argument(
        "--override",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="highest-priority override (empty value or 'inherit' keeps lower-priority value)",
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--get", choices=KEYS, help="print a single resolved key value")
    mode.add_argument("--json", action="store_true", help="print resolved non-secret config as JSON")
    mode.add_argument("--github-output", type=Path, help="append resolved non-secret outputs to GITHUB_OUTPUT")
    args = ap.parse_args()

    overrides: dict[str, str] = {}
    for item in args.override:
        if "=" not in item:
            ap.error(f"invalid --override {item!r}; expected KEY=VALUE")
        k, v = item.split("=", 1)
        overrides[k] = v

    cfg = load_config(root=args.root, overrides=overrides)
    if args.get:
        print(cfg[args.get])
    elif args.github_output:
        write_github_output(cfg, args.github_output)
        safe = {k: v for k, v in cfg.items() if k != "IMAGE_DEFAULT_PASSWORD"}
        print("Resolved build configuration:", json.dumps(safe, indent=2))
    else:
        safe = {k: v for k, v in cfg.items() if k != "IMAGE_DEFAULT_PASSWORD"}
        print(json.dumps(safe, indent=2))


if __name__ == "__main__":
    main()
