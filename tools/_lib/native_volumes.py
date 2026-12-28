"""Generate (or validate pre-staged) shared APFS read-verification table for 26C91."""

import hashlib
import os
import struct
import tomllib

import release_apfs as release
from d30 import require
from stack import U, X

DIR = X / "native"


def data_uuid():
    """Data volume UUID for the 26C91 shared APFS container."""
    return release.DATA


def __getattr__(name):
    if name == "DATA_UUID":
        return data_uuid()
    raise AttributeError(name)


def _verify_prestaged():
    """Validate GaokunImages.h + System.vroot + roots.json staged from apfs-macos."""
    hdr_path = DIR / "GaokunImages.h"
    vroot_path = DIR / "System.vroot"
    roots_path = DIR / "roots.json"
    for p in (hdr_path, vroot_path, roots_path):
        require(p.is_file(), f"missing pre-staged APFS policy artifact: {p}")
    vroot = vroot_path.read_bytes()
    require(
        len(vroot) >= 80
        and struct.unpack_from("<8sQQQ", vroot) == (b"VROOTB01", 1, 3, len(vroot)),
        "invalid pre-staged System.vroot envelope",
    )
    digest_bytes = hashlib.sha256(vroot).digest()
    expected_decl = "policyDigest[]={" + ",".join(map(str, digest_bytes)) + "};"
    hdr = hdr_path.read_text(encoding="utf-8")
    require(expected_decl in hdr, "pre-staged GaokunImages.h policyDigest mismatch")
    layout = release.layout()
    for key in ("os", "systemos", "app"):
        require(f'"{layout[key]}"' in hdr, f"pre-staged GaokunImages.h missing {key} UUID")
    print("Verified pre-staged System.vroot + GaokunImages.h for", layout["bytes"], "B container")


def build():
    if os.environ.get("GK3_PRESTAGED_VOLUMES") == "1":
        return _verify_prestaged()
    from shared_apfs import build as shared_build

    profile = U / f"profiles/os/macos-27.3-{release.BUILD}/profile.toml"
    return shared_build(DIR, tomllib.loads(profile.read_text())["root"])


if __name__ == "__main__":
    build()
