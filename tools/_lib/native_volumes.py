"""Generate (or validate pre-staged) shared APFS read-verification table for 26C91."""

import hashlib
import json
import os
import re
import struct
import tomllib
import uuid

import release_apfs as release
import shared_apfs
from board import require
from stack import U, X

DIR = X / "native"


def data_uuid():
    """Data volume UUID for the 26C91 shared APFS container."""
    return release.DATA


def __getattr__(name):
    if name == "DATA_UUID":
        return data_uuid()
    raise AttributeError(name)


def _verify_prestaged(dir_path=None, layout=None):
    """Validate GaokunImages.h + System.vroot + roots.json staged from apfs-macos."""
    base = DIR if dir_path is None else dir_path
    hdr_path = base / "GaokunImages.h"
    vroot_path = base / "System.vroot"
    roots_path = base / "roots.json"
    for p in (hdr_path, vroot_path, roots_path):
        require(p.is_file(), f"missing pre-staged APFS policy artifact: {p}")

    cfg = release.layout() if layout is None else release.normalize(layout, target=True)
    hdr = hdr_path.read_text(encoding="utf-8")
    # Every target storage constant and the layout binding must match layout.json verbatim.
    for expected_line in shared_apfs.target_header(cfg):
        require(expected_line in hdr, f"pre-staged GaokunImages.h mismatch: missing {expected_line!r}")

    vroot = vroot_path.read_bytes()
    prefix = 80
    require(
        len(vroot) >= prefix
        and len(vroot) < (128 << 20)
        and struct.unpack_from("<8sQQQ", vroot) == (b"VROOTB01", 1, 3, len(vroot)),
        "invalid pre-staged System.vroot envelope",
    )

    roots = json.loads(roots_path.read_text(encoding="utf-8"))
    require(isinstance(roots, list) and len(roots) == 3, "pre-staged roots.json must contain 3 volumes")
    store_pages = cfg["bytes"] // shared_apfs.PAGE
    pins = release.PINS["volumes"]
    pos = prefix
    all_extents: list[tuple[int, int]] = []
    expected_roles = (("os", 6, "os"), ("systemos", 7, "systemos"), ("app", 8, "appos"))
    for idx, ((role, slot, pin_key), item) in enumerate(zip(expected_roles, roots, strict=True)):
        require(isinstance(item, dict), f"invalid roots.json entry {idx}")
        require(item.get("role") == role and item.get("slot") == slot, f"unexpected roots.json role/slot at {idx}")
        require(item.get("volume") == cfg[role], f"roots.json volume UUID mismatch for {role}")
        recs = item.get("records")
        blks = item.get("apfs_blocks")
        sha = item.get("sha256")
        require(type(recs) is int and recs > 0, f"invalid roots.json records for {role}")
        require(type(blks) is int and 0 < blks <= pins[pin_key]["blocks_4k"], f"invalid roots.json apfs_blocks for {role}")
        require(isinstance(sha, str) and bool(re.fullmatch(r"[0-9a-f]{64}", sha)), f"invalid roots.json sha256 for {role}")
        require(sha == pins[pin_key]["plaintext_sha256"], f"roots.json source sha256 does not match pinned {release.BUILD} {role}")
        v_pos, v_size = struct.unpack_from("<QQ", vroot, 32 + idx * 16)
        require(v_pos == pos and v_size == recs * 40, f"System.vroot range mismatch for {role}")
        require(pos + v_size <= len(vroot), f"System.vroot truncated for {role}")

        vol_payload = vroot[pos : pos + v_size]
        vol_blocks = 0
        prev_end = 0
        for r_off in range(0, v_size, 40):
            page, count = struct.unpack_from("<II", vol_payload, r_off)
            require(
                page > 0 and 0 < count <= 32 and page + count <= store_pages,
                f"System.vroot extent out of store range for {role}: page={page} count={count} store_pages={store_pages}",
            )
            require(page >= prev_end, f"System.vroot unsorted or overlapping extent for {role}")
            prev_end = page + count
            vol_blocks += count
            all_extents.append((page, count))
        require(vol_blocks == blks, f"System.vroot block count {vol_blocks} != roots.json apfs_blocks {blks} for {role}")

        stamp = hashlib.sha384(
            f"Gaokun3/{release.BUILD}/APFS".encode("ascii")
            + uuid.UUID(cfg[role]).bytes
            + bytes.fromhex(sha)
            + vol_payload
        ).digest()
        vol_line = f'{{{slot},{pos - prefix},{recs},"{cfg[role]}",{shared_apfs.fields(stamp)}}},'
        require(vol_line in hdr, f"pre-staged GaokunImages.h volume descriptor/stamp mismatch for {role}")
        pos += v_size

    all_extents.sort()
    require(
        all(p + n <= nxt for (p, n), (nxt, _) in zip(all_extents, all_extents[1:])),
        "System.vroot cross-volume overlapping extents",
    )
    require(pos == len(vroot), "System.vroot trailing or truncated payload bytes")
    require(f"constexpr unsigned hashBytes={len(vroot) - prefix}, prefix={prefix};" in hdr,
            "pre-staged GaokunImages.h hashBytes/prefix mismatch")
    digest_bytes = hashlib.sha256(vroot).digest()
    expected_decl = "policyDigest[]={" + ",".join(map(str, digest_bytes)) + "};"
    require(expected_decl in hdr, "pre-staged GaokunImages.h policyDigest mismatch")
    print("Verified pre-staged System.vroot + roots.json + GaokunImages.h for", cfg["bytes"], "B container")


def build():
    require("preboot" in release.layout(),
            "The current kernel needs a Preboot volume. Build a new base with make image-all, keeping older images separate.")
    if os.environ.get("GK3_PRESTAGED_VOLUMES") == "1":
        return _verify_prestaged()
    profile = U / f"profiles/os/macos-27.3-{release.BUILD}/profile.toml"
    return shared_apfs.build(DIR, tomllib.loads(profile.read_text())["root"])


if __name__ == "__main__":
    build()
