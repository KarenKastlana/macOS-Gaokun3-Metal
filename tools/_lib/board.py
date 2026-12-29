"""Shared Gaokun3 board metadata and lightweight validation helpers."""

from __future__ import annotations

import hashlib
import json

from paths import ROOT as R

B = R / "board"
PROFILE = json.loads((B / "gaokun3.json").read_text(encoding="utf-8"))
MENU = "EFI/UniXNU/unixnu.toml"
KERNEL = "EFI/UniXNU/Payloads/kernel-d31.macho"
KERNEL_AUDIO = "EFI/UniXNU/Payloads/kernel-rw2.macho"


def require(condition, why):
    if not condition:
        raise ValueError(why)


def digest(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()
