#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Rootless (zero-sudo) automated builder for .build/<BUILD>/{Shared.raw,layout.json}.

Executes the full shared-APFS workflow automatically on macOS without sudo:
  1. Unpacks & AEA-decrypts Apple IPSW payloads into .build/gaokun3/ipsw/<BUILD>/
     (or reuses verified plaintext DMGs staged by `make images REMOTE=1` via --from-cache).
  2. Creates a clean Data volume from /System/Library/Templates/Data with
     Setup Assistant skipped, an optional admin account (UID 501, admin + staff,
     .skipbuddy), ANSI keyboard preset for Huawei 12d1:10b8 cover, and exact Apple
     UID/GID/mode/bsd_flags rewritten directly in the APFS fsroot B-tree + verified
     by /sbin/fsck_apfs -n.
  3. Clones OS into Shared.raw, grows container to target size (--gib or exact --bytes),
     merges Data (role D, grouped with System role S) via apfs-add-volumes.py, adds and
     inverts AppOS and SystemOS via diskutil + apfs_invert, drains the APFS reaper, and
     verifies the five-volume container with /sbin/fsck_apfs -n, apfs_checkseal, and
     tools/_lib/shared_apfs.py inventory().
  4. Writes layout.json with exact build, container/volume UUIDs, bytes, and store_guid.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import fcntl
import getpass
import hashlib
import hmac
import json
import mmap
import os
import plistlib
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import tomllib
import unicodedata
import urllib.request
import uuid
import zipfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = 4096
UF_COMPRESSED = 0x00000020
SF_RESTRICTED = 0x00080000
APFS_TYPE_XATTR = 4
APFS_XATTR_DATA_EMBEDDED = 0x0002
ROOTLESS_XATTR = "com.apple.rootless"
XATTR_NOFOLLOW = 0x0001

# Library/GPUBundles is populated at PID 1 boot via mkdir(p, ...) in
# native_gpu_addon_parents() before native_gpu_bundle_protect() applies
# com.apple.rootless=KernelExtensionManagement + SF_RESTRICTED to the bundle
# itself; keep its com.apple.rootless xattr while omitting SF_RESTRICTED on the
# parent directory so first-boot plugin installation always succeeds.
UNRESTRICTED_BOOTSTRAP_DIRS = frozenset({"Library/GPUBundles"})

DEFAULT_GIB = 36
MIN_STORE_BYTES = 22 << 30
# grow-data-store.py single-page internal-pool bitmap limit: 3*(chunks+cibs) < 32768
MAX_STORE_BYTES = 1354 << 30
DEFAULT_DATA_UUID = "E7B1C4A2-8280-4A01-9D3E-6A0C00160001"
DEFAULT_STORE_GUID = "6A0C8280-2730-4C62-9A69-000026C62006"
USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,30}$")

APPLE_LOCKS = tomllib.loads((ROOT / "pins/apple.lock.toml").read_text())
APPLE_BUILD = APPLE_LOCKS["ipsw"]["build"]
APPLE_IPSW_NAME = APPLE_LOCKS["ipsw"]["filename"]
TRUST_PINS = {
    v["member"]: v["trustcache_payload_sha256"]
    for v in APPLE_LOCKS["volumes"].values()
}

TEMPLATE_REL = "System/Library/Templates/Data"
# /Library is on Data. In particular, Apple's installer creates its
# sandbox below /Library/Apple/System/Library before placing packages.
KEEP_PREFIXES = ("private/", "Users/", "Library/")
APPLE_INSTALL_ROOT = "Library/Apple"
INSTALLER_SANDBOX = "Library/Apple/System/Library/InstallerSandboxes"
DSLOCAL_REL = "private/var/db/dslocal/nodes/Default"
SETUP_SKIP_REL = "Library/Managed Preferences/com.apple.SetupAssistant.managed.plist"
FIRST_USER_DISABLED = "private/var/db/com.apple.xpc.launchd/disabled.501.plist"
PASSKEY_SERVICE = "com.apple.AuthenticationServicesCore.AuthenticationServicesAgent"
KEYBOARD_TYPE_REL = "Library/Preferences/com.apple.keyboardtype.plist"
USER_TEMPLATE_REL = "Library/User Template"
SETUP_SKIP_ITEMS = [
    "Accessibility", "AdditionalPrivacySettings", "Appearance", "AppleID", "AppStore",
    "Biometric", "Diagnostics", "DisplayTone", "EnableLockdownMode", "FileVault",
    "iCloudDiagnostics", "iCloudStorage", "Intelligence", "Location", "OSShowcase",
    "Privacy", "Restore", "Safety", "ScreenTime", "Siri", "SoftwareUpdate",
    "TermsOfAddress", "TextSize", "TOS", "TouchIDPrompt", "UnlockWithWatch",
    "Wallpaper", "Welcome",
]


PASSKEY_COMPAT_LABEL = "org.gaokun3.browser-compat"
PASSKEY_COMPAT_PATH = f"Library/LaunchAgents/{PASSKEY_COMPAT_LABEL}.plist"


def browser_compat_agent() -> bytes:
    """Set the per-user override on first Aqua login, including later accounts."""
    # Respect a user's explicit launchctl enable/disable, including the seed.
    # Use the login user's own GUI domain. No daemon or privileged helper.
    command = r"""set -eu
uid=$(/usr/bin/id -u)
[ "$uid" -ge 501 ] && [ "$uid" -lt 65000 ] || exit 0
domain=gui/$uid
service=$1
overrides=$(/bin/launchctl print-disabled "$domain")
case "$overrides" in
    *\"$service\"*) exit 0 ;;
esac
/bin/launchctl disable "$domain/$service"
if /bin/launchctl print "$domain/$service" >/dev/null 2>&1; then
    /bin/launchctl bootout "$domain/$service"
fi
"""
    return plistlib.dumps({
        "Label": PASSKEY_COMPAT_LABEL,
        "LimitLoadToSessionType": "Aqua",
        "RunAtLoad": True,
        "ProgramArguments": ["/bin/sh", "-c", command, PASSKEY_COMPAT_LABEL, PASSKEY_SERVICE],
    }, fmt=plistlib.FMT_XML)


def first_user_services(path: Path) -> bytes:
    """Seed the first admin only. Do not change existing users or system services.

    The 26C91 App cryptex lacks native system-service classification. A failed
    passkey query blocks Chromium startup. Scope the OnePlus Pad Pro workaround
    (xin1104/oneplus-pad-pro-macos, installer/macos_seed.py) to this agent.
    """
    if path.is_symlink():
        raise ValueError("unexpected launchd override symlink")
    overrides = plistlib.loads(path.read_bytes()) if path.exists() else {}
    if not isinstance(overrides, dict):
        raise ValueError("invalid launchd overrides")
    overrides[PASSKEY_SERVICE] = True
    return plistlib.dumps(overrides, fmt=plistlib.FMT_BINARY)


def log(msg: str) -> None:
    print(f"[make_shared_apfs] {msg}", flush=True)


def sha256_file(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def parse_im4p_payload(data: bytes) -> bytes:
    def _der(buf: bytes, at: int) -> tuple[int, int, int]:
        tag, length = buf[at], buf[at + 1]
        at += 2
        if length & 0x80:
            cnt = length & 0x7F
            length = int.from_bytes(buf[at : at + cnt], "big")
            at += cnt
        return tag, at, length

    tag, start, length = _der(data, 0)
    if tag != 0x30:
        raise ValueError("invalid DER sequence in IM4P")
    at, items = start, []
    while at < start + length:
        _, body, sz = _der(data, at)
        items.append(data[body : body + sz])
        at = body + sz
    if len(items) < 4 or items[0] != b"IM4P":
        raise ValueError("not an IM4P container")
    return items[3]


def parse_aea_auth_data(header_bytes: bytes) -> dict[str, str]:
    if header_bytes[:4] != b"AEA1":
        raise ValueError("not an AEA1 archive")
    auth_len = int.from_bytes(header_bytes[8:12], "little")
    ad = header_bytes[12 : 12 + auth_len]
    pos = 0
    out: dict[str, str] = {}
    while pos + 4 <= len(ad):
        elen = int.from_bytes(ad[pos : pos + 4], "little")
        if elen <= 4 or pos + elen > len(ad):
            break
        k, v = ad[pos + 4 : pos + elen].split(b"\x00", 1)
        out[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
        pos += elen
    return out


def hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt if salt else (b"\x00" * 32), ikm, hashlib.sha256).digest()


def hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    out = bytearray()
    prev = b""
    counter = 1
    while len(out) < length:
        prev = hmac.new(prk, prev + info + bytes([counter]), hashlib.sha256).digest()
        out.extend(prev)
        counter += 1
    return bytes(out[:length])


def load_cryptography_primitives():
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "missing optional dependency 'cryptography' required to unwrap Apple AEA1 FCS keys; "
            "install it with: python3 -m pip install cryptography"
        ) from exc
    return serialization, ec, AESGCM


def unwrap_aea_main_key(aea_path: Path, fcs_key_cache: Path | None = None) -> bytes:
    serialization, ec, AESGCM = load_cryptography_primitives()

    with aea_path.open("rb") as f:
        hdr = f.read(16384)
    meta = parse_aea_auth_data(hdr)
    fcs_resp = json.loads(meta["com.apple.wkms.fcs-response"])
    key_url = meta["com.apple.wkms.fcs-key-url"]

    pem_bytes: bytes | None = None
    if fcs_key_cache and fcs_key_cache.is_file():
        pem_bytes = fcs_key_cache.read_bytes()
    if not pem_bytes:
        if not key_url.startswith("https://"):
            raise ValueError(f"refusing non-HTTPS FCS key URL: {key_url}")
        with urllib.request.urlopen(key_url, timeout=30) as resp:
            pem_bytes = resp.read()
        if fcs_key_cache:
            fcs_key_cache.parent.mkdir(parents=True, exist_ok=True)
            fcs_key_cache.write_bytes(pem_bytes)

    priv = serialization.load_pem_private_key(pem_bytes.strip(), password=None)
    assert isinstance(priv, ec.EllipticCurvePrivateKey)
    enc = base64.b64decode(fcs_resp["enc-request"])
    ct = base64.b64decode(fcs_resp["wrapped-key"])
    peer_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), enc)
    dh = priv.exchange(ec.ECDH(), peer_pub)
    pk_rm = priv.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )

    kem_suite = b"KEM\x00\x10"
    hpke_suite = b"HPKE\x00\x10\x00\x01\x00\x02"

    def l_extract(suite: bytes, salt: bytes, label: bytes, ikm: bytes) -> bytes:
        return hkdf_extract(salt, b"HPKE-v1" + suite + label + ikm)

    def l_expand(suite: bytes, prk: bytes, label: bytes, info: bytes, length: int) -> bytes:
        return hkdf_expand(prk, struct.pack(">H", length) + b"HPKE-v1" + suite + label + info, length)

    eae_prk = l_extract(kem_suite, b"", b"eae_prk", dh)
    shared = l_expand(kem_suite, eae_prk, b"shared_secret", enc + pk_rm, 32)
    ctx = b"\x00" + l_extract(hpke_suite, b"", b"psk_id_hash", b"") + l_extract(hpke_suite, b"", b"info_hash", b"")
    secret = l_extract(hpke_suite, shared, b"secret", b"")
    key = l_expand(hpke_suite, secret, b"key", ctx, 32)
    nonce = l_expand(hpke_suite, secret, b"base_nonce", ctx, 12)
    return AESGCM(key).decrypt(nonce, ct, b"")


def load_cached_plain_dmgs(cache_dir: Path) -> dict[str, Path]:
    """Load and verify plaintext OS/SystemOS/AppOS DMGs already staged in cache_dir."""
    locks = tomllib.loads((ROOT / "pins/apple.lock.toml").read_text())
    plain_paths: dict[str, Path] = {}
    for role, key in (("os", "os"), ("systemos", "systemos"), ("app", "appos")):
        vol_cfg = locks["volumes"][key]
        plain_name = vol_cfg["member"].removesuffix(".aea")
        plain_out = cache_dir / plain_name
        want_bytes = int(vol_cfg["plaintext_bytes"])
        if not plain_out.is_file() or plain_out.is_symlink():
            raise RuntimeError(f"missing cached plaintext DMG: {plain_out} (run `make images REMOTE=1` first)")
        if plain_out.stat().st_size != want_bytes:
            raise RuntimeError(f"{plain_name} size {plain_out.stat().st_size} != {want_bytes}")
        want_sha = vol_cfg.get("plaintext_sha256")
        if want_sha and sha256_file(plain_out) != want_sha:
            raise RuntimeError(f"{plain_name} SHA-256 mismatch")
        log(f"verified cached plaintext {plain_name} ({want_bytes >> 20} MiB)")
        plain_paths[role] = plain_out
    return plain_paths


def resolve_store_bytes(*, gib: int | None, exact_bytes: int | None) -> int:
    if gib is not None and exact_bytes is not None:
        raise ValueError("specify only one of --gib or --bytes")
    size_bytes = exact_bytes if exact_bytes is not None else (DEFAULT_GIB if gib is None else gib) * (1 << 30)
    if size_bytes < MIN_STORE_BYTES or size_bytes > MAX_STORE_BYTES or (size_bytes % PAGE) != 0:
        raise ValueError(
            f"store size must be 4 KiB aligned and within "
            f"[{MIN_STORE_BYTES >> 30} GiB, {MAX_STORE_BYTES >> 30} GiB]: {size_bytes}"
        )
    return size_bytes


def unpack_ipsw_26c62(ipsw_path: Path, cache_dir: Path, fcs_key_cache: Path | None) -> dict[str, Path]:
    locks = tomllib.loads((ROOT / "pins/apple.lock.toml").read_text())
    expected_kc_sha = locks["kernelcache"]["uncompressed_sha256"]
    kc_member = locks["kernelcache"]["member"]
    cache_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(ipsw_path, "r") as zf:
        names = set(zf.namelist())

        def find_member(leaf: str) -> str:
            if leaf in names:
                return leaf
            matches = [n for n in names if Path(n).name == leaf]
            if len(matches) != 1:
                raise RuntimeError(f"member {leaf} not uniquely found in IPSW: {matches}")
            return matches[0]

        # 1. Decompress kernelcache.release.mac17j -> kernelcache.decompressed
        kc_out = cache_dir / "kernelcache.decompressed"
        if not kc_out.is_file() or sha256_file(kc_out) != expected_kc_sha:
            log(f"extracting & LZFSE-decoding {kc_member}...")
            im4p_raw = zf.read(find_member(kc_member))
            payload = parse_im4p_payload(im4p_raw)
            lzfse_tmp = cache_dir / "kernelcache.lzfse.tmp"
            fat_tmp = cache_dir / "kernelcache.fat.tmp"
            lzfse_tmp.write_bytes(payload)
            subprocess.run(
                ["/usr/bin/compression_tool", "-decode", "-a", "lzfse", "-i", str(lzfse_tmp), "-o", str(fat_tmp)],
                check=True,
            )
            fat = fat_tmp.read_bytes()
            lzfse_tmp.unlink(missing_ok=True)
            fat_tmp.unlink(missing_ok=True)
            if fat[:4] == b"\xca\xfe\xba\xbe":
                cnt = struct.unpack(">I", fat[4:8])[0]
                slices = [struct.unpack(">5I", fat[8 + 20 * i : 28 + 20 * i]) for i in range(cnt)]
                arm64 = [s for s in slices if s[0] == 0x0100000C]
                if len(arm64) != 1:
                    raise RuntimeError("expected single arm64 slice in kernelcache")
                _, _, off, sz, _ = arm64[0]
                fat = fat[off : off + sz]
            kc_out.write_bytes(fat)
            if sha256_file(kc_out) != expected_kc_sha:
                raise RuntimeError("kernelcache.decompressed SHA-256 mismatch")
        log(f"verified {kc_out.name} ({expected_kc_sha[:16]}...)")

        # 2. Extract 3 trustcaches + write .trustcache.json metadata for rebuild.configure()
        for base_name, expected_payload_sha in TRUST_PINS.items():
            tc_leaf = base_name + ".trustcache"
            tc_member = find_member(tc_leaf)
            tc_out = cache_dir / tc_leaf
            tc_json = cache_dir / (tc_leaf + ".json")
            if not tc_out.is_file():
                tc_out.write_bytes(zf.read(tc_member))
            payload_sha = hashlib.sha256(parse_im4p_payload(tc_out.read_bytes())).hexdigest()
            if payload_sha != expected_payload_sha:
                raise RuntimeError(f"trustcache payload SHA-256 mismatch for {tc_leaf}: {payload_sha}")
            tc_json.write_text(
                json.dumps(
                    {
                        "component": tc_leaf,
                        "member": tc_member,
                        "size": tc_out.stat().st_size,
                        "sha256": sha256_file(tc_out),
                        "source": "local",
                    },
                    indent=2,
                )
                + "\n"
            )

        # 3. Extract & decrypt OS, SystemOS, AppOS DMGs
        plain_paths: dict[str, Path] = {}
        for role, key in (("os", "os"), ("systemos", "systemos"), ("app", "appos")):
            vol_cfg = locks["volumes"][key]
            member_leaf = vol_cfg["member"]
            want_bytes = int(vol_cfg["plaintext_bytes"])
            member_path = find_member(member_leaf)
            plain_name = member_leaf.removesuffix(".aea")
            plain_out = cache_dir / plain_name
            plain_json = cache_dir / (plain_name + ".json")

            if plain_out.is_file() and plain_out.stat().st_size == want_bytes:
                log(f"reusing verified plaintext {plain_name} ({want_bytes >> 20} MiB)")
                plain_paths[role] = plain_out
                continue

            extracted = cache_dir / member_leaf
            info = zf.getinfo(member_path)
            if not extracted.is_file() or extracted.stat().st_size != info.file_size:
                log(f"extracting {member_leaf} ({info.file_size >> 20} MiB)...")
                part = extracted.with_suffix(extracted.suffix + ".partial")
                h = hashlib.sha256()
                with zf.open(member_path) as src, part.open("wb") as dst:
                    while chunk := src.read(8 << 20):
                        dst.write(chunk)
                        h.update(chunk)
                part.replace(extracted)
                (cache_dir / (member_leaf + ".json")).write_text(
                    json.dumps(
                        {
                            "component": role,
                            "member": member_path,
                            "size": extracted.stat().st_size,
                            "sha256": h.hexdigest(),
                            "source": "local",
                        },
                        indent=2,
                    )
                    + "\n"
                )

            if member_leaf.endswith(".aea"):
                aea_sha = sha256_file(extracted)
                main_key = unwrap_aea_main_key(extracted, fcs_key_cache)
                key_b64 = "base64:" + base64.b64encode(main_key).decode("ascii")
                log(f"decrypting {member_leaf} via /usr/bin/aea...")
                part_plain = plain_out.with_suffix(".dmg.partial")
                part_plain.unlink(missing_ok=True)
                subprocess.run(
                    [
                        "/usr/bin/aea",
                        "decrypt",
                        "-i",
                        str(extracted),
                        "-o",
                        str(part_plain),
                        "-key-value",
                        key_b64,
                    ],
                    check=True,
                )
                if part_plain.stat().st_size != want_bytes:
                    raise RuntimeError(f"decrypted {plain_name} size {part_plain.stat().st_size} != {want_bytes}")
                part_plain.replace(plain_out)
                plain_sha = sha256_file(plain_out)
                plain_json.write_text(
                    json.dumps(
                        {
                            "member": member_path,
                            "aea_sha256": aea_sha,
                            "size": want_bytes,
                            "sha256": plain_sha,
                        },
                        indent=2,
                    )
                    + "\n"
                )
                # Remove multi-GB .aea archive once plaintext DMG + JSON receipts are verified.
                extracted.unlink(missing_ok=True)
            else:
                if plain_out.stat().st_size != want_bytes:
                    raise RuntimeError(f"{plain_name} size {plain_out.stat().st_size} != {want_bytes}")

            plain_paths[role] = plain_out

    return plain_paths


def load_apfstools():
    # Use the same pinned OnePlus reader and revision checks as the kernel build.
    sys.path.insert(0, str(ROOT / "tools/_lib"))
    import shared_apfs
    return shared_apfs.reader()


def compute_preserved_data_flags(rel: str, bflags: int, rootless_val: bytes | None) -> int:
    """Return APFS bsd_flags to persist on a Data volume template entry.

    Preserves SF_RESTRICTED on service-owned com.apple.rootless storage roots
    (such as MobileAsset on System/Library/AssetsV2) so SIP recognizes the
    storage class and allows daemons like mobileassetd to commit and unlink
    restricted staging directories instead of leaking duplicates. Excludes
    UNRESTRICTED_BOOTSTRAP_DIRS written via PID 1 mkdir() during early boot.
    """
    keep_restricted = bool(
        (bflags & SF_RESTRICTED)
        and (rootless_val or rel == APPLE_INSTALL_ROOT or rel.startswith(APPLE_INSTALL_ROOT + "/"))
        and rel not in UNRESTRICTED_BOOTSTRAP_DIRS
    )
    return (bflags & ~(SF_RESTRICTED | UF_COMPRESSED)) | (SF_RESTRICTED if keep_restricted else 0)


_LIBSYSTEM = None


def set_xattr_nofollow(path: Path, name: str, value: bytes) -> None:
    """Write an extended attribute directly on path without following symlinks."""
    global _LIBSYSTEM
    if _LIBSYSTEM is None:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        lib.setxattr.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_int,
        ]
        lib.setxattr.restype = ctypes.c_int
        _LIBSYSTEM = lib
    raw_path = os.fsencode(path)
    raw_name = name.encode("utf-8")
    buf = ctypes.create_string_buffer(value, len(value)) if value else None
    rc = _LIBSYSTEM.setxattr(raw_path, raw_name, buf, len(value), 0, XATTR_NOFOLLOW)
    if rc != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(path))


def get_xattr_nofollow(path: Path, name: str) -> bytes | None:
    """Read an extended attribute on path without following symlinks, or None if absent."""
    global _LIBSYSTEM
    if _LIBSYSTEM is None:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        lib.setxattr.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_int,
        ]
        lib.setxattr.restype = ctypes.c_int
        _LIBSYSTEM = lib
    if not hasattr(_LIBSYSTEM, "_getxattr_configured"):
        _LIBSYSTEM.getxattr.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_int,
        ]
        _LIBSYSTEM.getxattr.restype = ctypes.c_ssize_t
        _LIBSYSTEM._getxattr_configured = True
    raw_path = os.fsencode(path)
    raw_name = name.encode("utf-8")
    size = _LIBSYSTEM.getxattr(raw_path, raw_name, None, 0, 0, XATTR_NOFOLLOW)
    if size < 0:
        err = ctypes.get_errno()
        if err == 93:  # ENOATTR on Darwin
            return None
        raise OSError(err, os.strerror(err), str(path))
    if size == 0:
        return b""
    buf = ctypes.create_string_buffer(size)
    got = _LIBSYSTEM.getxattr(raw_path, raw_name, buf, size, 0, XATTR_NOFOLLOW)
    if got < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(path))
    return buf.raw[:got]


def parse_fsroot_rootless_xattrs(fs_nodes, lib) -> dict[int, bytes]:
    """Extract inline com.apple.rootless xattr values keyed by APFS inode ID."""
    rootless_by_ino: dict[int, bytes] = {}
    for node in fs_nodes:
        if node.level:
            continue
        for ko, _, vo, _ in node.records:
            k = lib.u64(node.data, ko)
            if (k >> lib.TYPE_SHIFT) != APFS_TYPE_XATTR:
                continue
            oid = k & lib.OBJ_ID_MASK
            nlen = struct.unpack_from("<H", node.data, ko + 8)[0]
            xname = bytes(node.data[ko + 10 : ko + 10 + nlen]).rstrip(b"\0").decode("utf-8", "replace")
            if xname != ROOTLESS_XATTR:
                continue
            xflags, xdlen = struct.unpack_from("<HH", node.data, vo)
            if xflags & APFS_XATTR_DATA_EMBEDDED:
                rootless_by_ino[oid] = bytes(node.data[vo + 4 : vo + 4 + xdlen])
    return rootless_by_ino


def verify_restricted_rootless_invariant(
    rel_path: str,
    want_flags: int,
    want_rootless: bytes | None,
    got_rootless: bytes | None,
) -> None:
    """Refuse to persist SF_RESTRICTED unless the matching com.apple.rootless xattr is on disk."""
    if not (want_flags & SF_RESTRICTED):
        return
    # Apple's installer tree has an empty marker on its root. Protected
    # descendants may inherit that marker rather than carrying their own.
    installer_child = rel_path.startswith(APPLE_INSTALL_ROOT + "/")
    installer_root = rel_path == APPLE_INSTALL_ROOT and want_rootless is not None
    if got_rootless != want_rootless or (not want_rootless and not (installer_root or installer_child)):
        raise RuntimeError(
            f"refusing to set SF_RESTRICTED without verified {ROOTLESS_XATTR} on {rel_path}: "
            f"want={want_rootless!r} got={got_rootless!r}"
        )


def prepare_readable_os_clone(
    os_dmg: Path, clone_dmg: Path, lib
) -> tuple[dict[str, tuple[int, int, int, int]], dict[str, bytes]]:
    """Create an instant APFS CoW clone of os_dmg, capture exact Apple (uid, gid, imode, flags)
    and service com.apple.rootless xattrs for every inode under /System/Library/Templates/Data
    from the raw fsroot B-tree, and relax permissions in the throwaway clone so non-root VFS
    mounts can read 0700/0440 entries and transparently decompress UF_COMPRESSED (decmpfs) files
    without sudo."""
    if subprocess.run(["/bin/cp", "-c", str(os_dmg), str(clone_dmg)]).returncode != 0:
        shutil.copyfile(os_dmg, clone_dmg)

    img = lib.Image(clone_dmg)
    bs = lib.Blocks(img)
    txn = lib.Transaction(bs)
    (_, _, _, apsb), = txn.volumes()
    om_blk = lib.u64(apsb, lib.APSB_OMAP)
    om = lib.object_block(bs.read([om_blk])[om_blk], om_blk, lib.OBJECT_TYPE_OMAP)
    omap: dict[int, int] = {}
    for n in lib.read_tree(bs, lib.u64(om, 48)):
        if not n.level:
            for ko, _, vo, _ in n.records:
                omap[lib.u64(n.data, ko)] = lib.u64(n.data, vo + 8)

    fs_nodes = lib.read_tree(bs, lib.u64(apsb, lib.APSB_ROOT_TREE), omap)
    inodes: dict[int, tuple[object, int]] = {}
    children: dict[int, list[tuple[str, int]]] = {}
    rootless_by_ino = parse_fsroot_rootless_xattrs(fs_nodes, lib)
    for n in fs_nodes:
        if n.level:
            continue
        for ko, _, vo, _ in n.records:
            k = lib.u64(n.data, ko)
            rt = k >> lib.TYPE_SHIFT
            oid = k & lib.OBJ_ID_MASK
            if rt == 3:
                inodes[oid] = (n, vo)
            elif rt == 9:
                nlen = struct.unpack_from("<I", n.data, ko + 8)[0] & 0x3FF
                name = bytes(n.data[ko + 12 : ko + 12 + nlen]).rstrip(b"\0").decode("utf-8", "surrogateescape")
                cino = struct.unpack_from("<Q", n.data, vo)[0]
                children.setdefault(oid, []).append((name, cino))

    my_uid, my_gid = os.getuid(), os.getgid()
    dirty = set()
    cur = 2
    for part in TEMPLATE_REL.split("/"):
        n, vo = inodes[cur]
        cm = struct.unpack_from("<H", n.data, vo + 80)[0]
        struct.pack_into("<IIH", n.data, vo + 72, my_uid, my_gid, (cm & 0o170000) | 0o755)
        dirty.add(n)
        cur = dict(children[cur])[part]

    orig_meta: dict[str, tuple[int, int, int, int]] = {}
    orig_rootless: dict[str, bytes] = {}
    stack = [("", cur)]
    while stack:
        rel, ino = stack.pop()
        n, vo = inodes[ino]
        bflags, uid, gid, cm = struct.unpack_from("<IIIH", n.data, vo + 68)
        rval = rootless_by_ino.get(ino)
        if rval or (rval is not None and (rel == APPLE_INSTALL_ROOT or rel.startswith(APPLE_INSTALL_ROOT + "/"))):
            orig_rootless[rel] = rval
        orig_meta[rel] = (
            uid,
            gid,
            stat.S_IMODE(cm),
            compute_preserved_data_flags(rel, bflags, rval),
        )
        struct.pack_into("<IIH", n.data, vo + 72, my_uid, my_gid, (cm & 0o170000) | 0o755)
        dirty.add(n)
        if stat.S_ISDIR(cm):
            for cname, cino in children.get(ino, ()):
                stack.append((f"{rel}/{cname}" if rel else cname, cino))

    for n in dirty:
        img.put(omap[n.name], n.data)
    img.map.flush()
    img.map.close()
    img.handle.close()
    return orig_meta, orig_rootless


def remove_volume_logs(mount: Path) -> None:
    """Remove host fseventsd / Spotlight state before detaching a staging Data volume."""
    for name in (".fseventsd", ".Spotlight-V100"):
        path = mount / name
        if name == ".fseventsd" and path.is_dir():
            (path / "no_log").touch()
        for _ in range(10):
            if subprocess.run(["rm", "-rf", str(path)]).returncode == 0 and not path.exists():
                break
            subprocess.run(["sleep", "1"])


_EXPECTED_HALS = {
    "GaokunAudio.driver": ("GaokunAudio", "org.gaokun3.audio"),
    "GaokunMic.driver": ("GaokunMic", "org.gaokun3.microphone"),
}


def _validate_hal_bundle(bundle: Path) -> None:
    """Reject empty, unsigned, or non-arm64e CoreAudio HAL .driver bundles."""
    expected = _EXPECTED_HALS.get(bundle.name)
    if expected is None:
        raise ValueError(f"unexpected audio HAL bundle name: {bundle.name}")
    exp_exe, exp_bid = expected
    plist_path = bundle / "Contents/Info.plist"
    if not plist_path.is_file():
        raise ValueError(f"invalid audio HAL bundle {bundle}: missing Contents/Info.plist")
    try:
        meta = plistlib.loads(plist_path.read_bytes())
    except Exception as exc:
        raise ValueError(f"invalid Info.plist in {bundle}: {exc}") from exc
    if not isinstance(meta, dict):
        raise ValueError(f"invalid Info.plist root in {bundle}")
    if meta.get("CFBundleExecutable") != exp_exe or meta.get("CFBundleIdentifier") != exp_bid:
        raise ValueError(
            f"HAL bundle {bundle} metadata mismatch: got executable={meta.get('CFBundleExecutable')!r} "
            f"id={meta.get('CFBundleIdentifier')!r}, expected ({exp_exe!r}, {exp_bid!r})"
        )
    exe_path = bundle / "Contents/MacOS" / exp_exe
    if not exe_path.is_file():
        raise ValueError(f"invalid audio HAL bundle {bundle}: missing Contents/MacOS/{exp_exe}")
    hdr = exe_path.read_bytes()[:16]
    if len(hdr) < 12:
        raise ValueError(f"truncated Mach-O executable in {exe_path}")
    magic, cputype, cpusubtype = struct.unpack_from("<III", hdr, 0)
    # MH_MAGIC_64 (0xFEEDFACF), CPU_TYPE_ARM64 (0x0100000C), CPU_SUBTYPE_ARM64E (low byte == 2)
    if magic != 0xFEEDFACF or cputype != 0x0100000C or (cpusubtype & 0xFF) != 2:
        raise ValueError(
            f"audio HAL executable {exe_path} is not a thin arm64e Mach-O "
            f"(magic={magic:#x}, cputype={cputype:#x}, cpusubtype={cpusubtype:#x})"
        )
    sig_path = bundle / "Contents/_CodeSignature/CodeResources"
    if not sig_path.is_file() or sig_path.stat().st_size == 0:
        raise ValueError(f"audio HAL bundle {bundle} is missing Contents/_CodeSignature/CodeResources")


def _discover_hal_bundles(audio_hal_dir: Path | None) -> list[Path]:
    """Find built GaokunAudio.driver and GaokunMic.driver bundles to pre-install on Data."""
    bundles: list[Path] = []
    search_roots = [audio_hal_dir] if audio_hal_dir else [
        ROOT / ".build/idroid-audio-out",
        ROOT / ".build/audio-hal",
        ROOT / ".build/mic-hal",
    ]
    for name in ("GaokunAudio.driver", "GaokunMic.driver"):
        found: Path | None = None
        for base in search_roots:
            if not base or not base.is_dir():
                continue
            direct = base / name
            if direct.is_dir():
                found = direct
                break
            matches = sorted(
                (p for p in base.glob(f"*/{name}") if p.is_dir()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if matches:
                found = matches[0]
                break
        if found is not None:
            _validate_hal_bundle(found)
            bundles.append(found)
    return bundles


def stage_gaokun_data_overlays(
    data_mnt: Path,
    desired_meta: dict[str, tuple[int, int, int, int]],
    *,
    audio_hal_dir: Path | None = None,
    require_overlays: bool = True,
) -> list[str]:
    """Pre-install Gaokun3 runtime firmware and CoreAudio HALs into APFS Data rootlessly."""
    installed: list[str] = []
    expected_digests: dict[str, str] = {}

    # 1. Iris VPU2 hardware video decode firmware (/private/var/db/gaokun-video/qcvss8280.mbn)
    vfw_src = ROOT / "firmware/qcvss8280.mbn"
    if not vfw_src.is_file():
        if require_overlays:
            raise FileNotFoundError(
                f"missing required Iris video firmware {vfw_src} (pass --no-overlays for diagnostic-only APFS)"
            )
    else:
        board_meta = json.loads((ROOT / "board/gaokun3.json").read_text(encoding="utf-8"))
        expected_sha = board_meta["firmware_sha256"]["qcvss8280.mbn"]
        if sha256_file(vfw_src) != expected_sha:
            raise ValueError(f"unexpected qcvss8280.mbn SHA-256 in {vfw_src}")
        vfw_dir = data_mnt / "private/var/db/gaokun-video"
        vfw_dir.mkdir(parents=True, exist_ok=True)
        for rel_dir in ("private", "private/var", "private/var/db", "private/var/db/gaokun-video"):
            desired_meta.setdefault(rel_dir, (0, 0, 0o755, 0))
        vfw_dst = vfw_dir / "qcvss8280.mbn"
        shutil.copyfile(vfw_src, vfw_dst)
        vfw_rel = "private/var/db/gaokun-video/qcvss8280.mbn"
        desired_meta[vfw_rel] = (0, 0, 0o444, 0)
        expected_digests[vfw_rel] = expected_sha
        installed.append(vfw_rel)

    # 2. Built-in CoreAudio speaker & microphone HAL plugins (/Library/Audio/Plug-Ins/HAL/*.driver)
    bundles = _discover_hal_bundles(audio_hal_dir)
    if (audio_hal_dir is not None or require_overlays) and len(bundles) < 2:
        missing = {"GaokunAudio.driver", "GaokunMic.driver"} - {b.name for b in bundles}
        where = str(audio_hal_dir) if audio_hal_dir is not None else ".build/{idroid-audio-out,audio-hal,mic-hal}"
        raise FileNotFoundError(
            f"missing required audio HAL bundle(s) {sorted(missing)} in {where}; "
            "run 'make audio' or pass --audio-hal-dir <dir> (or --no-overlays for diagnostic-only APFS)"
        )
    if bundles:
        hal_root = data_mnt / "Library/Audio/Plug-Ins/HAL"
        hal_root.mkdir(parents=True, exist_ok=True)
        for rel_dir in ("Library", "Library/Audio", "Library/Audio/Plug-Ins", "Library/Audio/Plug-Ins/HAL"):
            desired_meta.setdefault(rel_dir, (0, 0, 0o755, 0))
        for src_bundle in bundles:
            dst_bundle = hal_root / src_bundle.name
            if dst_bundle.exists():
                shutil.rmtree(dst_bundle)
            shutil.copytree(src_bundle, dst_bundle, symlinks=True)
            for cur, dirs, files in os.walk(dst_bundle, followlinks=False):
                cp = Path(cur)
                rp = cp.relative_to(data_mnt).as_posix()
                desired_meta[rp] = (0, 0, 0o755, 0)
                for fn in files:
                    fp = cp / fn
                    frp = fp.relative_to(data_mnt).as_posix()
                    mode = 0o755 if fp.parent.name == "MacOS" else 0o644
                    desired_meta[frp] = (0, 0, mode, 0)
                    src_fp = src_bundle / fp.relative_to(dst_bundle)
                    if src_fp.is_file() and not src_fp.is_symlink():
                        expected_digests[frp] = sha256_file(src_fp)
            installed.append(f"Library/Audio/Plug-Ins/HAL/{src_bundle.name}")

    # Verify readback SHA-256 of every staged overlay file before unmounting Data
    for rel_file, want_sha in expected_digests.items():
        got_sha = sha256_file(data_mnt / rel_file)
        if got_sha != want_sha:
            raise RuntimeError(f"staged Data overlay SHA-256 mismatch for {rel_file}: {got_sha} != {want_sha}")

    if installed:
        log("pre-installed & verified Data overlays: " + ", ".join(installed))
    return installed


def build_rootless_data_cdr(
    os_dmg: Path,
    out_cdr: Path,
    lib,
    *,
    data_uuid: str,
    username: str | None,
    password: str | None,
    real_name: str,
    audio_hal_dir: Path | None = None,
    require_overlays: bool = True,
) -> None:
    """Create a 768 MiB APFS Data volume without sudo, fixing exact UID/GID/mode/bsd_flags in APFS fsroot."""
    with tempfile.TemporaryDirectory(prefix="gk3-data-", dir=out_cdr.parent) as td_str:
        td = Path(td_str)
        clone_dmg = td / "os_readable.dmg"
        orig_meta, orig_rootless = prepare_readable_os_clone(os_dmg, clone_dmg, lib)
        os_mnt = td / "os"
        os_mnt.mkdir()
        att_os = plistlib.loads(
            subprocess.check_output(
                ["hdiutil", "attach", "-readonly", "-nobrowse", "-noverify", "-mountpoint", str(os_mnt), "-plist", str(clone_dmg)]
            )
        )
        os_dev = att_os["system-entities"][0]["dev-entry"]
        desired_meta: dict[str, tuple[int, int, int, int]] = {"": orig_meta[""]}
        applied_rootless: dict[str, bytes] = {}
        try:
            template = os_mnt / TEMPLATE_REL
            if not (os_mnt / "sbin/launchd").is_file() or not template.is_dir():
                raise RuntimeError(f"invalid macOS OS image: {os_dmg}")

            scratch_cdr = td / "data_seed.cdr"
            subprocess.run(
                [
                    "hdiutil", "create", "-size", "768m", "-layout", "NONE",
                    "-fs", "APFS", "-volname", "Data", "-type", "UDTO", str(scratch_cdr),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            if (td / "data_seed.cdr.cdr").is_file():
                (td / "data_seed.cdr.cdr").rename(scratch_cdr)

            data_mnt = td / "data_mnt"
            data_mnt.mkdir()
            att_data = plistlib.loads(
                subprocess.check_output(
                    ["hdiutil", "attach", "-nobrowse", "-mountpoint", str(data_mnt), "-plist", str(scratch_cdr)]
                )
            )
            data_dev = att_data["system-entities"][0]["dev-entry"]
            try:
                # Keep source symlinks. Materialize writable Data trees and preserve metadata,
                # while applying exact Apple (uid, gid, mode, flags) captured from raw fsroot!
                for cur, dirs, files in os.walk(template, followlinks=False):
                    cur_path = Path(cur)
                    rel_dir = cur_path.relative_to(template).as_posix()
                    rel_dir = "" if rel_dir == "." else rel_dir

                    kept_subdirs: list[str] = []
                    for d in list(dirs):
                        src_d = cur_path / d
                        rel_d = f"{rel_dir}/{d}" if rel_dir else d
                        st = os.lstat(src_d)
                        o_uid, o_gid, o_mode, o_flags = orig_meta.get(
                            rel_d, (0, 0, stat.S_IMODE(st.st_mode), 0)
                        )
                        dst_d = data_mnt / rel_d
                        if stat.S_ISLNK(st.st_mode):
                            os.symlink(os.readlink(src_d), dst_d)
                            desired_meta[rel_d] = (o_uid, o_gid, o_mode, 0)
                        else:
                            dst_d.mkdir(exist_ok=True)
                            if rel_d in orig_rootless:
                                rval = orig_rootless[rel_d]
                                set_xattr_nofollow(dst_d, ROOTLESS_XATTR, rval)
                                applied_rootless[rel_d] = rval
                            desired_meta[rel_d] = (o_uid, o_gid, o_mode, o_flags)
                            kept_subdirs.append(d)
                    dirs[:] = kept_subdirs

                    for fname in files:
                        src_f = cur_path / fname
                        rel_f = f"{rel_dir}/{fname}" if rel_dir else fname
                        st = os.lstat(src_f)
                        o_uid, o_gid, o_mode, o_flags = orig_meta.get(
                            rel_f, (0, 0, stat.S_IMODE(st.st_mode), 0)
                        )
                        dst_f = data_mnt / rel_f
                        if stat.S_ISLNK(st.st_mode):
                            os.symlink(os.readlink(src_f), dst_f)
                            desired_meta[rel_f] = (o_uid, o_gid, o_mode, 0)
                        elif stat.S_ISREG(st.st_mode):
                            if rel_f.startswith(KEEP_PREFIXES):
                                shutil.copyfile(src_f, dst_f)
                                if rel_f in orig_rootless:
                                    rval = orig_rootless[rel_f]
                                    set_xattr_nofollow(dst_f, ROOTLESS_XATTR, rval)
                                    applied_rootless[rel_f] = rval
                                desired_meta[rel_f] = (o_uid, o_gid, o_mode, o_flags)
                            else:
                                os.symlink(f"/{TEMPLATE_REL}/{rel_f}", dst_f)
                                desired_meta[rel_f] = (o_uid, o_gid, 0o755, 0)

                for required in (APPLE_INSTALL_ROOT, INSTALLER_SANDBOX):
                    directory = data_mnt / required
                    if (not directory.is_dir() or directory.resolve() != data_mnt.resolve() / required
                            or directory.stat().st_dev != data_mnt.stat().st_dev):
                        raise RuntimeError(f"Installer needs a real Data directory at {required}")

                def ensure_root_dir(rel_p: str, mode: int = 0o755) -> Path:
                    parts = rel_p.split("/")
                    acc = ""
                    for part in parts:
                        acc = f"{acc}/{part}" if acc else part
                        p = data_mnt / acc
                        if p.is_symlink():
                            raise ValueError(f"unexpected symlink in Data template: {acc}")
                        if not p.exists():
                            p.mkdir()
                        desired_meta.setdefault(acc, orig_meta.get(acc, (0, 0, mode, 0)))
                    return data_mnt / rel_p

                def write_owned_file(rel_p: str, content: bytes, uid: int, gid: int, mode: int) -> None:
                    parent_rel = "/".join(rel_p.split("/")[:-1])
                    if parent_rel:
                        ensure_root_dir(parent_rel, 0o755)
                    target = data_mnt / rel_p
                    if target.is_symlink() or target.exists():
                        target.unlink()
                    target.write_bytes(content)
                    desired_meta[rel_p] = (uid, gid, mode, 0)

                write_owned_file(PASSKEY_COMPAT_PATH, browser_compat_agent(), 0, 0, 0o644)

                # Pre-register Huawei 12d1:10b8 cover (PID=4280, VID=4817) as ANSI (40)
                write_owned_file(
                    KEYBOARD_TYPE_REL,
                    plistlib.dumps({"keyboardtype": {"4280-4817-0": 40}}, fmt=plistlib.FMT_XML),
                    0,
                    0,
                    0o644,
                )
                # Ensure /private/etc/sudoers is strictly 0:0 0440
                if (data_mnt / "private/etc/sudoers").is_file():
                    desired_meta["private/etc/sudoers"] = (0, 0, 0o440, 0)

                if username is not None:
                    assert password is not None
                    write_owned_file(FIRST_USER_DISABLED, first_user_services(data_mnt / FIRST_USER_DISABLED),
                                     0, 0, 0o644)
                    # Mark Setup Assistant done + managed SkipSetupItems when provisioning a local admin
                    write_owned_file("private/var/db/.AppleSetupDone", b"", 0, 0, 0o644)
                    write_owned_file(
                        SETUP_SKIP_REL,
                        plistlib.dumps({"SkipSetupItems": SETUP_SKIP_ITEMS}, fmt=plistlib.FMT_XML),
                        0,
                        0,
                        0o644,
                    )

                    # Create local administrator account (UID 501, GID 20, admin + staff)
                    salt, iterations = os.urandom(32), 50000
                    entropy = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, iterations, 128)
                    shadow = plistlib.dumps(
                        {"SALTED-SHA512-PBKDF2": {"entropy": entropy, "iterations": iterations, "salt": salt}},
                        fmt=plistlib.FMT_BINARY,
                    )
                    user_guid = str(uuid.uuid4()).upper()
                    user_plist = plistlib.dumps(
                        {
                            "name": [username],
                            "realname": [real_name],
                            "uid": ["501"],
                            "gid": ["20"],
                            "home": [f"/Users/{username}"],
                            "shell": ["/bin/zsh"],
                            "generateduid": [user_guid],
                            "passwd": ["********"],
                            "authentication_authority": [";ShadowHash;HASHLIST:<SALTED-SHA512-PBKDF2>"],
                            "ShadowHashData": [shadow],
                            "_writers_passwd": [username],
                            "_writers_realname": [username],
                            "_writers_hint": [username],
                        },
                        fmt=plistlib.FMT_BINARY,
                    )
                    write_owned_file(f"{DSLOCAL_REL}/users/{username}.plist", user_plist, 0, 0, 0o600)
                    for grp in ("admin", "staff"):
                        grp_rel = f"{DSLOCAL_REL}/groups/{grp}.plist"
                        grp_path = data_mnt / grp_rel
                        rec = plistlib.loads(grp_path.read_bytes())
                        rec["users"] = [u for u in rec.get("users", []) if u != username] + [username]
                        rec["groupmembers"] = [g for g in rec.get("groupmembers", []) if g != user_guid] + [user_guid]
                        write_owned_file(grp_rel, plistlib.dumps(rec, fmt=plistlib.FMT_BINARY), 0, 0, 0o600)

                    # Create user home from User Template + .skipbuddy (prevents MiniBuddy black screen)
                    home_rel = f"Users/{username}"
                    home_dir = data_mnt / home_rel
                    home_dir.mkdir(parents=True, exist_ok=True)
                    for part in ("Non_localized", "English.lproj"):
                        ut_src = template / USER_TEMPLATE_REL / part
                        if ut_src.is_dir():
                            subprocess.run(["ditto", str(ut_src), str(home_dir)], check=True)
                    (home_dir / ".skipbuddy").touch()

                    def user_tpl_meta(sub_rel: str, fallback_mode: int) -> tuple[int, int]:
                        if not sub_rel:
                            return (0o750, 0)
                        for part in ("English.lproj", "Non_localized"):
                            key = f"{USER_TEMPLATE_REL}/{part}/{sub_rel}"
                            if key in orig_meta:
                                return (orig_meta[key][2], orig_meta[key][3] & ~SF_RESTRICTED)
                        return (fallback_mode, 0)

                    for cur_h, h_dirs, h_files in os.walk(home_dir, followlinks=False):
                        cp = Path(cur_h)
                        rp = cp.relative_to(data_mnt).as_posix()
                        sub_rp = "" if rp == home_rel else rp.removeprefix(home_rel + "/")
                        st_h = os.lstat(cp)
                        hm, hflg = user_tpl_meta(sub_rp, stat.S_IMODE(st_h.st_mode))
                        desired_meta[rp] = (501, 20, hm, hflg)
                        for hf in h_files:
                            fp = cp / hf
                            frp = fp.relative_to(data_mnt).as_posix()
                            sub_frp = frp.removeprefix(home_rel + "/")
                            st_f = os.lstat(fp)
                            fm, fflg = user_tpl_meta(sub_frp, 0o644 if hf == ".skipbuddy" else stat.S_IMODE(st_f.st_mode))
                            desired_meta[frp] = (501, 20, fm, fflg)
                        for hd in h_dirs:
                            dp = cp / hd
                            if dp.is_symlink():
                                drp = dp.relative_to(data_mnt).as_posix()
                                sub_drp = drp.removeprefix(home_rel + "/")
                                dm, dflg = user_tpl_meta(sub_drp, 0o755)
                                desired_meta[drp] = (501, 20, dm, dflg)

                    desired_meta[home_rel] = (501, 20, 0o750, 0)
                    for priv_sub in ("Desktop", "Documents", "Downloads", "Library", "Movies", "Music", "Pictures"):
                        sub_rel = f"{home_rel}/{priv_sub}"
                        if (data_mnt / sub_rel).is_dir():
                            _, cur_flg = desired_meta.get(sub_rel, (501, 20, 0o700, 0))[2:]
                            desired_meta[sub_rel] = (501, 20, 0o700, cur_flg)
                    perms_plist = template / USER_TEMPLATE_REL / "__permissions.plist"
                    if perms_plist.is_file():
                        for entry in plistlib.loads(perms_plist.read_bytes()):
                            if entry.get("Command") == "CHMOD":
                                mval = int(entry["Argument"], 8)
                                for p_item in entry.get("Paths", []):
                                    rel_item = f"{home_rel}/{p_item.lstrip('/')}"
                                    if rel_item in desired_meta:
                                        u_id, g_id, _, flg = desired_meta[rel_item]
                                        desired_meta[rel_item] = (u_id, g_id, mval, flg)
                staged_overlays = (
                    stage_gaokun_data_overlays(
                        data_mnt,
                        desired_meta,
                        audio_hal_dir=audio_hal_dir,
                        require_overlays=require_overlays,
                    )
                    if require_overlays or audio_hal_dir is not None
                    else []
                )
                remove_volume_logs(data_mnt)
            finally:
                subprocess.run(["hdiutil", "detach", data_dev], check=True, stdout=subprocess.DEVNULL)
        finally:
            subprocess.run(["hdiutil", "detach", os_dev], check=True, stdout=subprocess.DEVNULL)
            clone_dmg.unlink(missing_ok=True)

        # Rewrite APFS Volume UUID + exact UID/GID/mode/bsd_flags directly in APFS B-tree leaves
        img = lib.Image(scratch_cdr)
        bs = lib.Blocks(img)
        txn = lib.Transaction(bs)
        (idx, oid, blk, apsb), = txn.volumes()
        apsb[240:256] = uuid.UUID(data_uuid).bytes
        img.put(blk, apsb)

        vol = lib.Volume(bs, blk, apsb, files=True)
        inodes: dict[int, tuple[object, int]] = {}
        parent_map: dict[int, list[tuple[str, int]]] = {}
        data_rootless_by_ino = parse_fsroot_rootless_xattrs(vol.fs_nodes, lib)
        for node in vol.fs_nodes:
            if node.level:
                continue
            for ko, _, vo, _ in node.records:
                k = lib.u64(node.data, ko)
                rtype = k >> lib.TYPE_SHIFT
                obj_id = k & lib.OBJ_ID_MASK
                if rtype == 3:  # APFS_TYPE_INODE
                    inodes[obj_id] = (node, vo)
                elif rtype == 9:  # APFS_TYPE_DIR_REC
                    nlen = struct.unpack_from("<I", node.data, ko + 8)[0] & 0x3FF
                    name = bytes(node.data[ko + 12 : ko + 12 + nlen]).rstrip(b"\0").decode("utf-8", "surrogateescape")
                    child_ino = struct.unpack_from("<Q", node.data, vo)[0]
                    parent_map.setdefault(obj_id, []).append((name, child_ino))

        # BFS from APFS root directory inode (2) to map relative POSIX path -> inode number
        path_to_ino: dict[str, int] = {"": 2}
        queue = [("", 2)]
        while queue:
            cur_rel, cur_ino = queue.pop()
            for cname, cino in parent_map.get(cur_ino, ()):
                crel = f"{cur_rel}/{cname}" if cur_rel else cname
                path_to_ino[crel] = cino
                if cino in parent_map:
                    queue.append((crel, cino))

        dirty_nodes = set()
        rewritten = 0
        restricted_rewritten = 0
        for rel_path, (want_uid, want_gid, want_imode, want_flags) in desired_meta.items():
            ino = path_to_ino.get(rel_path)
            if ino is None or ino not in inodes:
                if rel_path in (APPLE_INSTALL_ROOT, INSTALLER_SANDBOX):
                    raise RuntimeError(f"missing installer directory {rel_path}")
                continue
            verify_restricted_rootless_invariant(
                rel_path,
                want_flags,
                applied_rootless.get(rel_path),
                data_rootless_by_ino.get(ino),
            )
            if want_flags & SF_RESTRICTED:
                restricted_rewritten += 1
            node, vo = inodes[ino]
            cur_mode = struct.unpack_from("<H", node.data, vo + 80)[0]
            new_mode = (cur_mode & 0o170000) | (want_imode & 0o7777)
            struct.pack_into("<IIIH", node.data, vo + 68, want_flags, want_uid, want_gid, new_mode)
            dirty_nodes.add(node)
            rewritten += 1

        for node in dirty_nodes:
            paddr = vol.objects[node.name][1]
            img.put(paddr, node.data)

        # Verify every pre-installed Gaokun3 overlay path exists in APFS fsroot with exact uid/gid/mode.
        for overlay_root in staged_overlays:
            matched_paths = [p for p in desired_meta if p == overlay_root or p.startswith(overlay_root + "/")]
            if not matched_paths:
                raise RuntimeError(f"missing APFS overlay metadata record for {overlay_root}")
            for rp in matched_paths:
                ino = path_to_ino.get(rp)
                if ino is None or ino not in inodes:
                    raise RuntimeError(f"APFS Data fsroot missing pre-installed overlay path: {rp}")
                node, vo = inodes[ino]
                got_flags, got_uid, got_gid, got_mode = struct.unpack_from("<IIIH", node.data, vo + 68)
                want_uid, want_gid, want_imode, want_flags = desired_meta[rp]
                if (got_uid, got_gid, got_mode & 0o7777, got_flags) != (want_uid, want_gid, want_imode & 0o7777, want_flags):
                    raise RuntimeError(f"APFS Data inode metadata mismatch for {rp}")

        img.map.flush()
        img.map.close()
        img.handle.close()
        log(
            f"rewrote {rewritten} APFS Data inodes ({len(applied_rootless)} {ROOTLESS_XATTR} xattrs, "
            f"{restricted_rewritten} SF_RESTRICTED service roots) across {len(dirty_nodes)} B-tree leaf blocks; "
            "running fsck_apfs..."
        )
        seed_chk = subprocess.run(
            ["/sbin/fsck_apfs", "-n", str(scratch_cdr)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        seed_warns = [
            line for line in seed_chk.stdout.splitlines()
            if line.lower().startswith(("warning:", "error:"))
            and line != f"warning: {scratch_cdr}: not a valid disk name/path"
        ]
        if seed_warns or "appears to be OK" not in seed_chk.stdout:
            raise RuntimeError("Data seed fsck_apfs failed: " + ("; ".join(seed_warns) or seed_chk.stdout[-512:]))
        scratch_cdr.replace(out_cdr)


def validate_layout_dict(layout: dict, *, expected_bytes: int, expected_store_guid: str) -> None:
    volume_keys = ("os", "data", "app", "systemos", "container") + (("preboot",) if "preboot" in layout else ())
    required_uuids = volume_keys + ("store_guid",)
    for key in required_uuids:
        val = layout.get(key)
        if not isinstance(val, str):
            raise ValueError(f"layout missing string UUID for '{key}'")
        canon = str(uuid.UUID(val)).upper()
        if val != canon:
            raise ValueError(f"layout '{key}' is not canonical uppercase UUID: {val}")
    if len({layout[k] for k in volume_keys}) != len(volume_keys):
        raise ValueError("layout APFS volume/container UUIDs must be distinct")
    if layout.get("bytes") != expected_bytes:
        raise ValueError(f"layout bytes {layout.get('bytes')} != expected {expected_bytes}")
    if (expected_bytes % PAGE) != 0 or expected_bytes < MIN_STORE_BYTES or expected_bytes > MAX_STORE_BYTES:
        raise ValueError(
            f"layout bytes must be 4 KiB aligned and within "
            f"[{MIN_STORE_BYTES >> 30} GiB, {MAX_STORE_BYTES >> 30} GiB]: {expected_bytes}"
        )
    want_guid = str(uuid.UUID(expected_store_guid)).upper()
    if layout["store_guid"] != want_guid:
        raise ValueError(f"layout store_guid {layout['store_guid']} != expected {want_guid}")
    if "esp_guid" in layout:
        canon_esp = str(uuid.UUID(layout["esp_guid"])).upper()
        if layout["esp_guid"] != canon_esp:
            raise ValueError(f"layout 'esp_guid' is not canonical uppercase UUID: {layout['esp_guid']}")
    if "esp_serial" in layout:
        if not isinstance(layout["esp_serial"], str) or not re.fullmatch(r"[0-9A-F]{8}", layout["esp_serial"]):
            raise ValueError(f"layout 'esp_serial' must be 8 uppercase hex digits: {layout['esp_serial']}")


def build_manifest_dict(shared_out: Path, layout: dict, areas: dict) -> dict:
    extents = {k: sum(int(n) for _, n in v) for k, v in areas.items()}
    roles = ("os", "data", "app", "systemos") + (("preboot",) if "preboot" in layout else ())
    for role in roles:
        if extents.get(role, 0) <= 0:
            raise ValueError(f"manifest missing positive block count for '{role}'")
    return {
        "image": shared_out.name,
        "bytes": layout["bytes"],
        "sectors": layout["bytes"] // 512,
        "store_guid": layout["store_guid"],
        "container": layout["container"],
        "volumes": {k: layout[k] for k in roles},
        "blocks_4k": extents,
    }


def check_paths(outputs: list[Path], inputs=()) -> None:
    """Reject ambiguous destinations before creating or replacing files."""
    names = set()
    files = set()
    for path in [*inputs, *outputs]:
        key = unicodedata.normalize("NFD", str(path.resolve())).casefold()
        if key in names:
            raise ValueError(f"paths overlap: {path}")
        names.add(key)
        if path in outputs and (path.is_symlink() or (path.exists() and not path.is_file())):
            raise ValueError(f"expected a regular file destination: {path}")
        if path.exists():
            st = path.stat()
            inode = (st.st_dev, st.st_ino)
            if inode in files:
                raise ValueError(f"file aliases another path: {path}")
            files.add(inode)


def publish_atomic_bundle(staged_pairs: list[tuple[Path, Path]]) -> None:
    """Serialize writers and roll back failed renames. Atomicity is per file."""
    for src, dst in staged_pairs:
        if not src.is_file() or src.is_symlink():
            raise FileNotFoundError(f"staged output missing before publish: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)

    with ExitStack() as stack:
        # Keep a consistent lock order even if two paths alias a directory.
        parents = {}
        for _, dst in staged_pairs:
            st = dst.parent.stat()
            parents[st.st_dev, st.st_ino] = dst.parent
        for _, parent in sorted(parents.items()):
            fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check_paths([dst for _, dst in staged_pairs], [src for src, _ in staged_pairs])
        backups = {}
        published = []
        try:
            for src, dst in staged_pairs:
                if src.stat().st_dev != dst.parent.stat().st_dev:
                    raise ValueError(f"staged file on different filesystem: {dst}")
                if dst.exists():
                    # Retain the old inode without copying a multi-GiB image.
                    backup = dst.with_name(".gk3-previous-" + uuid.uuid4().hex)
                    os.link(dst, backup, follow_symlinks=False)
                    backups[dst] = backup
            for src, dst in staged_pairs:
                os.replace(src, dst)
                published.append(dst)
        except BaseException as exc:
            failures = []
            for dst in reversed(published):
                backup = backups.pop(dst, None)
                try:
                    if backup is None:
                        dst.unlink(missing_ok=True)
                    else:
                        os.replace(backup, dst)
                except OSError as rollback:
                    failures.append(f"{dst} (previous: {backup}): {rollback}")
            if failures:
                raise RuntimeError("incomplete rollback: " + ", ".join(failures)) from exc
            raise
        finally:
            for backup in backups.values():
                backup.unlink(missing_ok=True)


def resolve_user_credentials(
    *,
    no_user: bool,
    username: str,
    password: str | None,
    password_env: str | None,
    interactive: bool | None = None,
    prompt_fn=None,
) -> tuple[str | None, str | None]:
    if no_user:
        if password is not None or password_env is not None:
            raise ValueError("--no-user cannot be combined with --password or --password-env")
        return None, None
    if not USERNAME_RE.match(username):
        raise ValueError(f"invalid --user short name {username!r}; expected {USERNAME_RE.pattern}")
    if password is not None and password_env is not None:
        raise ValueError("specify only one of --password or --password-env")
    if password_env is not None:
        env_val = os.environ.get(password_env)
        if not env_val:
            raise ValueError(f"environment variable {password_env!r} is unset or empty")
        return username, env_val
    if password is not None:
        if not password:
            raise ValueError("--password must not be empty")
        return username, password
    is_tty = sys.stdin.isatty() if interactive is None else interactive
    if not is_tty:
        raise ValueError(
            "initial admin password is required in non-interactive mode: "
            "pass --password-env VAR, --password PASS, or --no-user"
        )
    ask = getpass.getpass if prompt_fn is None else prompt_fn
    first = ask(f"Initial password for admin user '{username}': ")
    if not first:
        raise ValueError("password must not be empty")
    second = ask("Confirm password: ")
    if first != second:
        raise ValueError("passwords do not match")
    return username, first


def attached_container(attachment: dict, image: Path) -> tuple[str, dict]:
    """Restrict volume operations to the single store attached from this staging image."""
    devices = attachment["system-entities"]
    phys = devices[0]["dev-entry"]
    refs = [e["dev-entry"] for e in devices
            if e.get("content-hint") == "EF57347C-0000-11AA-AA11-00306543ECAC"]
    if len(refs) != 1 or not all(re.fullmatch(r"/dev/disk[0-9]+", x) for x in (phys, *refs)):
        raise ValueError("unexpected raw disk image attachment")
    images = plistlib.loads(subprocess.check_output(["hdiutil", "info", "-plist"]))["images"]
    if not any(Path(info["image-path"]).resolve() == image.resolve() and
               any(d.get("dev-entry") == phys for d in info.get("system-entities", []))
               for info in images if info.get("image-path")):
        raise RuntimeError("staging device does not match disk image")
    ref = refs[0].removeprefix("/dev/")
    result = plistlib.loads(subprocess.check_output(["diskutil", "apfs", "list", "-plist", ref]))
    containers = result["Containers"]
    if len(containers) != 1 or containers[0]["ContainerReference"] != ref or [
        x["DeviceIdentifier"] for x in containers[0]["PhysicalStores"]
    ] != [phys.removeprefix("/dev/")]:
        raise RuntimeError("staging container does not match disk image")
    return ref, containers[0]


@contextmanager
def staging_mount(ref: str, device: str, folder: Path):
    if not re.fullmatch(ref + r"s[0-9]+", device):
        raise RuntimeError("volume is not part of the staging container")
    folder.mkdir()
    subprocess.run(["diskutil", "mount", "nobrowse", "-mountPoint", str(folder), device], check=True)
    try:
        info = plistlib.loads(subprocess.check_output(["diskutil", "info", "-plist", device]))
        if (not folder.is_mount() or info["DeviceIdentifier"] != device or
                Path(info["MountPoint"]).resolve() != folder.resolve()):
            raise RuntimeError("unexpected staging mount")
        yield folder
    finally:
        subprocess.run(["diskutil", "unmount", device], check=True)


def create_preboot(image: Path) -> None:
    """Mount only the new Preboot volume in our disposable image."""
    att = plistlib.loads(subprocess.check_output([
        "hdiutil", "attach", "-imagekey", "diskimage-class=CRawDiskImage", "-nomount", "-plist", str(image)
    ]))
    try:
        ref, before = attached_container(att, image)
        existing = {v["DeviceIdentifier"] for v in before["Volumes"]}
        if len(existing) != 4:
            raise RuntimeError("unexpected volume count before adding Preboot")
        subprocess.run(["diskutil", "apfs", "addVolume", ref, "APFS", "Preboot", "-role", "B", "-nomount"], check=True)
        _, after = attached_container(att, image)
        new, = [v for v in after["Volumes"] if v["DeviceIdentifier"] not in existing]
        if new.get("Roles") != ["Preboot"] or new["DeviceIdentifier"] != ref + "s5":
            raise RuntimeError("unexpected Preboot role or slice")
        with staging_mount(ref, new["DeviceIdentifier"], image.parent / "Preboot") as mp:
            # These directories must be searchable by non-login services too.
            for child in ("Cryptexes", "Cryptexes/OS", "Cryptexes/App"):
                (mp / child).mkdir()
                (mp / child).chmod(0o755)
            remove_volume_logs(mp)
    finally:
        subprocess.run(["hdiutil", "detach", att["system-entities"][0]["dev-entry"]], check=True)


def check_staged_container(image: Path) -> None:
    """Allow fsck to clean only an orphaned staging OMAP on a disposable clone."""
    if (not image.parent.name.startswith(".gk3-build-") or image.is_symlink() or
            not image.is_file() or image.stat().st_nlink != 1):
        raise ValueError("expected a private staged raw image")

    def inspect():
        result = subprocess.run(["/sbin/fsck_apfs", "-n", str(image)], check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        # On a regular image file fsck also emits a device-name advisory.
        return [line for line in result.stdout.splitlines()
                if line.lower().startswith(("warning:", "error:")) and
                line != f"warning: {image}: not a valid disk name/path"], result.stdout

    warnings, text = inspect()
    # An invert can leave an old staging root in the volume object map.
    # Never normalize allocation counters or repair unrelated damage.
    if warnings and all("orphan" in line.lower() and "mapping" in line.lower()
                        and line.lower().startswith("warning:") for line in warnings):
        log("cleaning stale staging object maps on the private clone...")
        subprocess.run(["/sbin/fsck_apfs", "-y", str(image)], check=True, stdout=subprocess.DEVNULL)
        warnings, text = inspect()
    if warnings or text.count("appears to be OK") < 5 or "minor issues" in text:
        raise RuntimeError("staged APFS is not clean: " + ("; ".join(warnings) or text[-512:]))
    log("fsck_apfs: container and volumes clean")


def settle_inversions(image: Path, data_uuid: str) -> None:
    # A new writable mount lets APFS retire the previous staging roots.
    # Only the seed's Data volume on this attached image is mounted.
    att = plistlib.loads(subprocess.check_output(
        ["hdiutil", "attach", "-imagekey", "diskimage-class=CRawDiskImage", "-nomount", "-plist", str(image)]))
    try:
        ref, container = attached_container(att, image)
        ident, = [v["DeviceIdentifier"] for v in container["Volumes"]
                  if v.get("APFSVolumeUUID", "").upper() == data_uuid]
        if ident != ref + "s2":
            raise RuntimeError("unexpected Data slice on staged image")
        with staging_mount(ref, ident, image.parent / "Data-verify") as mp:
            remove_volume_logs(mp)
    finally:
        subprocess.run(["hdiutil", "detach", att["system-entities"][0]["dev-entry"]],
                       check=True, stdout=subprocess.DEVNULL)


def build_shared_raw(
    plain_paths: dict[str, Path],
    data_cdr: Path,
    shared_out: Path,
    layout_out: Path,
    lib,
    *,
    size_bytes: int,
    data_uuid: str,
    store_guid: str,
    esp_guid: str | None = None,
    esp_serial: str | None = None,
    manifest_out: Path | None = None,
) -> dict:
    destinations = [shared_out, layout_out]
    if manifest_out is not None:
        destinations.append(manifest_out)
    check_paths(destinations, [data_cdr, *plain_paths.values()])
    with ExitStack() as work:
        def staged(dst: Path) -> Path:
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = work.enter_context(tempfile.TemporaryDirectory(prefix=".gk3-build-", dir=dst.parent))
            return Path(tmp) / dst.name

        tmp_shared = staged(shared_out)
        tmp_layout = staged(layout_out)
        tmp_manifest = staged(manifest_out) if manifest_out is not None else None
        # 1. APFS-clone OS DMG -> Shared.raw.partial and sparse-extend to size_bytes
        log(f"cloning OS DMG -> {tmp_shared.name} and sparse-extending to {size_bytes >> 30} GiB...")
        if subprocess.run(["/bin/cp", "-c", str(plain_paths["os"]), str(tmp_shared)]).returncode != 0:
            shutil.copyfile(plain_paths["os"], tmp_shared)
        with tmp_shared.open("r+b") as f:
            f.truncate(size_bytes)

        # 2. Grow APFS container to size_bytes and merge Data volume (slot 1, role D, grouped with System slot 0)
        log("growing APFS container and merging Data volume into System+Data volume group...")
        img = lib.Image(tmp_shared)
        lib.grow.grow_container(img, size_bytes // PAGE)

        data_img = lib.Image(data_cdr)
        data_bs = lib.Blocks(data_img)
        (_, _, d_blk, d_apsb), = lib.Transaction(data_bs).volumes()
        data_vol = lib.Volume(data_bs, d_blk, d_apsb, files=True)

        txn = lib.Transaction(lib.Blocks(img), xid_floor=data_vol.max_xid())
        group_uuid = uuid.UUID(data_uuid)
        (_, sys_oid, sys_blk, sys_apsb), = [v for v in txn.volumes() if v[0] == 0]
        lib.set_group(sys_apsb, group_uuid)
        struct.pack_into("<Q", sys_apsb, 16, txn.xid)
        new_sys_blk, = txn.place([(0, 1)])
        txn.put(new_sys_blk, sys_apsb)
        txn.map_object(sys_oid, new_sys_blk)
        txn.free([(sys_blk, 1)])

        struct.pack_into("<H", data_vol.apsb, lib.APSB_ROLE, lib.ROLES["D"])
        lib.set_group(data_vol.apsb, group_uuid)
        new_data_oid = txn.next_oid()
        next_oid = lib.move_volume(data_vol, txn, 1, new_data_oid, lib.u64(txn.sb, lib.NX_NEXT_OID))
        struct.pack_into("<Q", txn.sb, lib.NX_NEXT_OID, next_oid)
        txn.apply(img)

        data_img.map.close()
        data_img.handle.close()
        img.map.flush()
        img.map.close()
        img.handle.close()

        # 3. Attach staged Shared.raw, create & apfs_invert AppOS (slot 2) and SystemOS (slot 3)
        log("attaching container to invert AppOS and SystemOS sealed cryptexes...")
        att = plistlib.loads(
            subprocess.check_output(
                ["hdiutil", "attach", "-imagekey", "diskimage-class=CRawDiskImage", "-nomount", "-plist", str(tmp_shared)]
            )
        )
        phys_dev = att["system-entities"][0]["dev-entry"]
        try:
            cont_ref, _ = attached_container(att, tmp_shared)
            cont_dev = "/dev/" + cont_ref
            ready = []
            for stage_name, src_dmg in (("AppOS", plain_paths["app"]), ("SystemOS", plain_paths["systemos"])):
                log(f"staging {src_dmg.name} into {stage_name}...")
                # Identify by newly allocated device, never by the label alone.
                _, before = attached_container(att, tmp_shared)
                existing = {v["DeviceIdentifier"] for v in before["Volumes"]}
                subprocess.run(["diskutil", "apfs", "addVolume", cont_ref, "APFS", stage_name, "-nomount"], check=True)
                _, container = attached_container(att, tmp_shared)
                vol_dev, = [v["DeviceIdentifier"] for v in container["Volumes"]
                            if v["DeviceIdentifier"] not in existing and v["Name"] == stage_name]
                inner_leaf = src_dmg.name
                with staging_mount(cont_ref, vol_dev, tmp_shared.parent / stage_name) as mp:
                    shutil.copyfile(src_dmg, mp / inner_leaf)
                    remove_volume_logs(mp)
                ready.append((vol_dev.rsplit("s", 1)[1], inner_leaf))

            # Do not create or mount another volume between the two inversions.
            for slice_num, inner_leaf in ready:
                log(f"inverting {inner_leaf} on slice {slice_num}")
                subprocess.run(
                    [
                        "/System/Library/Filesystems/apfs.fs/Contents/Resources/apfs_invert",
                        "-d",
                        cont_dev,
                        "-s",
                        slice_num,
                        "-n",
                        inner_leaf,
                    ],
                    check=True,
                )
        finally:
            subprocess.run(["hdiutil", "detach", phys_dev], check=True, stdout=subprocess.DEVNULL)

        settle_inversions(tmp_shared, data_uuid)
        create_preboot(tmp_shared)
        check_staged_container(tmp_shared)

        # Read the final checkpoint only after cleanup. Leave all volume
        # allocation counters to APFS and verify ownership in inventory().
        with tmp_shared.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as blob:
            img = lib.Image.__new__(lib.Image)
            img.map = blob
            txn = lib.Transaction(lib.Blocks(img))
            cont_uuid = str(uuid.UUID(bytes=bytes(txn.sb[72:88]))).upper()
            vol_uuids = {
                role: str(uuid.UUID(bytes=bytes(sb[240:256]))).upper()
                for (_, _, _, sb), role in zip(txn.volumes(), ("os", "data", "app", "systemos", "preboot"), strict=True)
            }
        if vol_uuids["data"] != data_uuid:
            raise RuntimeError("the Data UUID changed during staging")

        log("verifying sealed AppOS and SystemOS slices with apfs_checkseal...")
        att_ro = plistlib.loads(
            subprocess.check_output(
                [
                    "hdiutil", "attach", "-readonly", "-imagekey", "diskimage-class=CRawDiskImage",
                    "-nomount", "-plist", str(tmp_shared),
                ]
            )
        )
        ro_phys = att_ro["system-entities"][0]["dev-entry"]
        try:
            _, sealed = attached_container(att_ro, tmp_shared)
            sealed_targets = {vol_uuids["app"], vol_uuids["systemos"]}
            checked_seals = 0
            for v in sealed["Volumes"]:
                v_uid = str(v.get("APFSVolumeUUID", "")).upper()
                if v_uid in sealed_targets:
                    v_dev = "/dev/" + v["DeviceIdentifier"]
                    subprocess.run(
                        ["/System/Library/Filesystems/apfs.fs/Contents/Resources/apfs_checkseal", "-P", v_dev],
                        check=True,
                    )
                    checked_seals += 1
            if checked_seals != 2:
                raise RuntimeError(f"expected 2 sealed volumes verified, got {checked_seals}")
        finally:
            subprocess.run(["hdiutil", "detach", ro_phys], check=True, stdout=subprocess.DEVNULL)

        layout = {
            "build": APPLE_BUILD,
            "os": vol_uuids["os"],
            "data": vol_uuids["data"],
            "app": vol_uuids["app"],
            "systemos": vol_uuids["systemos"],
            "preboot": vol_uuids["preboot"],
            "container": cont_uuid,
            "bytes": size_bytes,
            "store_guid": str(uuid.UUID(store_guid)).upper(),
        }
        if esp_guid:
            layout["esp_guid"] = str(uuid.UUID(esp_guid)).upper()
        if esp_serial:
            layout["esp_serial"] = esp_serial.upper()
        validate_layout_dict(layout, expected_bytes=size_bytes, expected_store_guid=store_guid)

        # Cross-check with the same inventory that generates the kernel header.
        sys.path.insert(0, str(ROOT / "tools/_lib"))
        import shared_apfs  # noqa: E402

        with tmp_shared.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as blob:
            ro_img = lib.Image.__new__(lib.Image)
            ro_img.map = blob
            areas = shared_apfs.inventory(ro_img, lib, layout)

        manifest = build_manifest_dict(shared_out, layout, areas)
        tmp_layout.write_text(json.dumps(layout, indent=2) + "\n")
        staged: list[tuple[Path, Path]] = [(tmp_shared, shared_out), (tmp_layout, layout_out)]
        if tmp_manifest is not None and manifest_out is not None:
            tmp_manifest.write_text(json.dumps(manifest, indent=2) + "\n")
            staged.append((tmp_manifest, manifest_out))

        publish_atomic_bundle(staged)
        log(
            "ALL VERIFICATIONS PASSED! extents: "
            + ", ".join(f"{k}={sum(n for _, n in v)} blocks" for k, v in areas.items())
        )
        return layout


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--ipsw",
        type=Path,
        default=Path(os.environ.get("UNIXNU_IPSW", str(ROOT / ".build/ipsw" / APPLE_IPSW_NAME))),
    )
    ap.add_argument(
        "--from-cache",
        action="store_true",
        help="reuse verified plaintext DMGs already staged in --cache-dir (e.g. from `make images REMOTE=1`)",
    )
    ap.add_argument("--gib", type=int, default=None, help="Shared.raw size in GiB (default: 36, range: 22..1354)")
    ap.add_argument(
        "--bytes",
        dest="exact_bytes",
        type=int,
        default=None,
        help="exact Shared.raw size in bytes (4 KiB aligned, mutually exclusive with --gib)",
    )
    ap.add_argument(
        "--out",
        type=Path,
        default=ROOT / f".build/{APPLE_BUILD}/Shared.raw",
        help=f"output path for Shared.raw (default: .build/{APPLE_BUILD}/Shared.raw)",
    )
    ap.add_argument(
        "--layout",
        type=Path,
        default=ROOT / f".build/{APPLE_BUILD}/layout.json",
        help=f"output path for layout.json (default: .build/{APPLE_BUILD}/layout.json)",
    )
    ap.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="optional output path for build manifest JSON",
    )
    ap.add_argument(
        "--cache-dir",
        type=Path,
        default=ROOT / f".build/gaokun3/ipsw/{APPLE_BUILD}",
        help="cache directory for unpacked IPSW DMGs and trustcaches",
    )
    ap.add_argument("--user", default="gaokun", help="initial admin short username (default: gaokun)")
    ap.add_argument(
        "--password",
        default=None,
        help="initial admin password (or use --password-env / interactive prompt / --no-user)",
    )
    ap.add_argument(
        "--password-env",
        default=None,
        help="name of environment variable holding the initial admin password",
    )
    ap.add_argument(
        "--no-user",
        action="store_true",
        help="skip pre-creating a local admin account (boot into Setup Assistant instead)",
    )
    ap.add_argument("--real-name", default="gaokun", help="display name for admin user")
    ap.add_argument("--data-uuid", default=DEFAULT_DATA_UUID)
    ap.add_argument("--store-guid", default=DEFAULT_STORE_GUID)
    ap.add_argument("--esp-guid", default=None, help="optional p5 MAC27EFI GPT PARTUUID to record in layout.json")
    ap.add_argument("--esp-serial", default=None, help="optional 8-hex-digit MAC27EFI FAT32 volume serial")
    ap.add_argument(
        "--audio-hal-dir",
        type=Path,
        default=None,
        help="directory containing built GaokunAudio.driver & GaokunMic.driver to pre-install on Data (auto-discovered if built locally)",
    )
    ap.add_argument(
        "--no-overlays",
        action="store_true",
        help="diagnostic only: skip pre-installing Iris video firmware and Audio/Mic HALs on Data",
    )
    ap.add_argument(
        "--fcs-key-cache",
        "--fcs-key",
        dest="fcs_key_cache",
        type=Path,
        default=ROOT / f".build/ipsw/fcs-key-{APPLE_BUILD}.pem",
        help="path to cached Apple FCS decryption key (fetched automatically if absent)",
    )
    return ap


def main() -> None:
    ap = build_arg_parser()
    args = ap.parse_args()

    try:
        username, password = resolve_user_credentials(
            no_user=args.no_user,
            username=args.user,
            password=args.password,
            password_env=args.password_env,
        )
        data_uuid = str(uuid.UUID(args.data_uuid)).upper()
        store_guid = str(uuid.UUID(args.store_guid)).upper()
        esp_guid = str(uuid.UUID(args.esp_guid)).upper() if args.esp_guid else "2064B796-031C-422D-BAFC-A331E5832D5C"
        if args.esp_serial:
            if not re.fullmatch(r"[0-9a-fA-F]{8}", args.esp_serial) or int(args.esp_serial, 16) == 0:
                raise ValueError(f"invalid --esp-serial {args.esp_serial!r}; expected 8 nonzero hex digits")
            esp_serial = args.esp_serial.upper()
        else:
            esp_serial = "9865FA98"
        size_bytes = resolve_store_bytes(gib=args.gib, exact_bytes=args.exact_bytes)
    except ValueError as exc:
        raise SystemExit(f"[make_shared_apfs] {exc}") from exc

    ipsw_path = args.ipsw.expanduser().resolve()
    if not args.from_cache and not ipsw_path.is_file():
        raise SystemExit(f"[make_shared_apfs] missing IPSW: {ipsw_path} (or pass --from-cache after `make images REMOTE=1`)")

    try:
        if args.from_cache:
            plain_paths = load_cached_plain_dmgs(args.cache_dir.expanduser())
            inputs = list(plain_paths.values())
        else:
            plain_paths = unpack_ipsw_26c62(
                ipsw_path,
                args.cache_dir.expanduser(),
                args.fcs_key_cache.expanduser(),
            )
            inputs = [ipsw_path, *plain_paths.values()]
        lib = load_apfstools()

        shared_out = args.out.expanduser()
        layout_out = args.layout.expanduser()
        manifest_out = args.manifest.expanduser() if args.manifest is not None else None
        shared_out.parent.mkdir(parents=True, exist_ok=True)
        destinations = [shared_out, layout_out]
        if manifest_out is not None:
            destinations.append(manifest_out)
        check_paths(destinations, inputs)
        with tempfile.TemporaryDirectory(prefix=".gk3-seed-", dir=shared_out.parent) as td:
            data_cdr = Path(td) / "data.seed.cdr"
            build_rootless_data_cdr(
                plain_paths["os"],
                data_cdr,
                lib,
                data_uuid=data_uuid,
                username=username,
                password=password,
                real_name=args.real_name,
                audio_hal_dir=args.audio_hal_dir.expanduser().resolve() if args.audio_hal_dir else None,
                require_overlays=not args.no_overlays,
            )
            layout = build_shared_raw(
                plain_paths,
                data_cdr,
                shared_out,
                layout_out,
                lib,
                size_bytes=size_bytes,
                data_uuid=data_uuid,
                store_guid=store_guid,
                esp_guid=esp_guid,
                esp_serial=esp_serial,
                manifest_out=manifest_out,
            )
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"[make_shared_apfs] {exc}") from exc
    print(json.dumps(layout, indent=2))


if __name__ == "__main__":
    main()
