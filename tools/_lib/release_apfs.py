"""Pinned release inputs and shared-container bindings for the selected build."""

import hashlib
import json
import os
import re
import shutil
import struct
import sys
import tomllib
import uuid
from functools import lru_cache
from pathlib import Path

from board import digest, require
from paths import SOURCES_LOCK, upstream_repo
from stack import R, U, X, read

# The pinned UniXNU profile supplies SDK settings and ABI generator templates only.
TEMPLATE = "26C5035r"
BETA = TEMPLATE
BUILD = "26C91"
ACTIVE = True
PINS = tomllib.loads((R / "pins/apple.lock.toml").read_text())
VERSION = PINS["ipsw"]["version"]
require((VERSION, PINS["ipsw"]["build"]) == ("27.3.1", BUILD), "mismatched Apple release")
require(os.getenv("GK3_OS", BUILD) == BUILD, f"this branch only builds {BUILD}")
ROOT = X / BUILD
IPSW = X / "gaokun3/ipsw" / BUILD
KC = PINS["kernelcache"]["uncompressed_sha256"]
CAI = upstream_repo("UniXNU-caihong-26C91")
REV = tomllib.loads(SOURCES_LOCK.read_text())["upstream"]["olivezane/UniXNU-caihong"]["commit"]
CANDIDATE = "candidate"
BASE_UUID = b"84581E99-85BE-4957-AC53-2947E887B3E4"  # beta template image UUID replaced in an old D30 dump
LAYOUT_PATH = Path(os.environ.get("GK3_APFS_LAYOUT", ROOT / "layout.json")).expanduser().absolute()


VOLUMES = ("os", "data", "app", "systemos", "container")
PARTITIONS = ("store_guid", "esp_guid")


def normalize(layout, *, target=False, volumes=True):
    """Normalize only the fields consumed by the driver. Do not copy disk dumps."""
    require(isinstance(layout, dict), "APFS layout must be a JSON object")
    keys = VOLUMES if volumes else ()
    if volumes and "preboot" in layout:
        keys += ("preboot",)
    keys += tuple(k for k in PARTITIONS if target or k in layout)
    result = {}
    for key in keys:
        require(isinstance(layout.get(key), str), "APFS layout missing " + key)
        try:
            result[key] = str(uuid.UUID(layout[key])).upper()
        except ValueError as exc:
            raise ValueError(f"APFS layout {key} is not a UUID") from exc
    require(len(set(result.values())) == len(keys) and all(uuid.UUID(v).int for v in result.values()),
            "APFS layout needs distinct nonzero UUIDs")
    if volumes:
        require(layout.get("build", BUILD) == BUILD, "APFS layout for a different release")
        result["build"] = BUILD
    size = layout.get("bytes")
    # VROOTB01 stores 4 KiB page numbers in uint32_t.
    require(type(size) is int and 0 < size <= (1 << 44) and size % 4096 == 0,
            "APFS layout bytes must be a positive 4 KiB multiple within 32-bit page indices")
    result["bytes"] = size
    if target or "esp_serial" in layout:
        serial = layout.get("esp_serial")
        require(isinstance(serial, str) and re.fullmatch("[a-fA-F0-9]{8}", serial) and int(serial, 16),
                "APFS layout needs esp_serial (nonzero FAT32 volume ID, eight hex digits)")
        result["esp_serial"] = serial.upper()
    return result


def target_fields(fields):
    return normalize(fields, target=True, volumes=False)


def load_layout(path=None, *, target=False):
    path = Path(path) if path is not None else LAYOUT_PATH
    require(path.is_file(), f"missing APFS layout {path}; run make layout before building")
    try:
        layout = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"invalid APFS layout JSON {path}: {exc}") from exc
    require(isinstance(layout, dict) and layout.get("build") == BUILD,
            "APFS layout for a different release")
    return normalize(layout, target=target)


def binding(layout):
    raw = json.dumps(normalize(layout, target=True), sort_keys=True, separators=(",", ":"))
    return "GK3LAY01-" + hashlib.sha256(raw.encode("ascii")).hexdigest()


@lru_cache(maxsize=1)
def layout():
    """Read once when a target-specific operation actually needs volume IDs."""
    return load_layout(target=True)


def __getattr__(name):
    if name == "LAYOUT":
        return layout()
    if name == "SYSTEM":
        return layout()["os"].encode("ascii")
    if name == "DATA":
        return layout()["data"]
    if name == "SECTORS":
        return int(layout()["bytes"]) // 512
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


TRUST = {
    PINS["volumes"][key]["member"]: PINS["volumes"][key]["trustcache_payload_sha256"]
    for key in ("os", "systemos", "appos")
}


@lru_cache
def source(name):
    return read("git", "-C", CAI, "show", REV + ":" + name)


def fixture(name):
    raw = source(f"scripts/abi-{BUILD}/{name}-{BUILD}.json")
    require(json.loads(raw)["kernelcache_sha256"] == KC, "release ABI " + name)
    if name == "legacy-display":
        spec = json.loads(raw)
        pinned = json.loads(
            (X / "src/UniXNU-sheng/scripts/legacy-display-26C5035r.json").read_text()
        )
        require(
            [e[1] for e in spec["slots"]] == [e[1] for e in pinned["slots"]],
            "display PAC drift",
        )
        # Preserve slot 309 (IOMobileFramebufferLegacy::set_matrix, PAC 0x8901)
        # from the pinned 26C62 ABI so NativeLegacyDisplay can hook Night Shift.
        slot309_method = spec["methods"]["setDisplayMatrix"]
        slot309_proto = spec["prototypes"]["setDisplayMatrix"]
        slot309_name = spec["names"]["setDisplayMatrix"]
        require(
            slot309_method == 309
            and slot309_proto == "IOReturn setDisplayMatrix(uint32_t,const void *)"
            and spec["slots"][309][1] == "0x8901",
            "display setDisplayMatrix ABI drift",
        )
        for key in ("methods", "prototypes", "names"):
            spec[key] = dict(pinned[key])
        spec["methods"]["setDisplayMatrix"] = slot309_method
        spec["prototypes"]["setDisplayMatrix"] = slot309_proto
        spec["names"].pop("opaque309", None)
        spec["names"]["setDisplayMatrix"] = slot309_name
        old = json.loads(source("scripts/legacy-display-26C5035r.json"))
        alias = "_native_legacy_relbufinfo_notify_dispatch"
        upstream = "_native_legacy_relbuf_notify"
        require(
            pinned["bindings"][alias] == old["bindings"][upstream],
            "release buffer alias",
        )
        spec["bindings"] = {
            key: spec["bindings"][upstream if key == alias else key]
            for key in pinned["bindings"]
        }
        return json.dumps(spec)
    return raw


def profile():
    base = U / "profiles/os/macos-27.3-26C5035r"
    dest = base.with_name("macos-27.3-" + BUILD)
    text = (base / "profile.toml").read_text()
    old = tomllib.loads(text)
    upstream = tomllib.loads(source("board.toml"))
    require(upstream["kernel"]["prelink"]["kernelcache_sha256"] == KC
            and all(upstream["ipsw"][k] == PINS["ipsw"][k] for k in ("url", "build"))
            and upstream["ipsw"].get("version", "27.3") == VERSION,
            "release pin")
    target = layout()
    for key in ("kernelcache_sha256", "early_security_init"):
        text = text.replace(
            old["kernel"]["prelink"][key], upstream["kernel"]["prelink"][key]
        )
    for key in ("os", "systemos", "app"):
        item = PINS["volumes"]["appos" if key == "app" else key]
        require(item["plaintext_sha256"] == upstream["root"][key + "_image_sha256"],
                "release image mismatch " + key)
        text = text.replace(old["root"][key + "_volume_uuid"], target[key])
        text = text.replace(
            old["root"][key + "_image_sha256"], upstream["root"][key + "_image_sha256"]
        )
    text = text.replace(old["ipsw"]["url"], upstream["ipsw"]["url"]).replace(
        TEMPLATE, BUILD
    )
    # The profile directory denotes the 27.3 family. Only the IPSW version
    # follows the point release, not the SDK or XNU deployment target.
    text = text.replace('"version" = "' + old["ipsw"]["version"] + '"', f'"version" = "{VERSION}"')
    cooked = tomllib.loads(text)
    require(all(cooked["ipsw"][k] == PINS["ipsw"][k] for k in ("url", "build", "version"))
            and cooked["kernel"]["prelink"]["kernelcache_sha256"] == KC, "generated profile mismatch")
    if not dest.exists():
        shutil.copytree(base, dest)
    require(
        not dest.is_symlink() and not (dest / "profile.toml").is_symlink(),
        "profile link",
    )
    if '"com.apple.driver.AppleUSBAudio"' not in text and '"com.apple.iokit.IOUSBMassStorageDriver"' in text:
        text = text.replace(
            '"com.apple.iokit.IOUSBMassStorageDriver"',
            '"com.apple.iokit.IOUSBMassStorageDriver", "com.apple.driver.AppleUSBAudio"',
            1,
        )
    (dest / "profile.toml").write_text(text)


def trustcache():
    sys.path.insert(0, str(U / "scripts"))
    from unixnu.ipsw import im4p_payload

    parts = []
    for name, pin in TRUST.items():
        part = im4p_payload((IPSW / (name + ".trustcache")).read_bytes())
        require(hashlib.sha256(part).hexdigest() == pin, "trustcache " + name)
        parts.append(part)
    return struct.pack(
        "<4I", 3, 16, 16 + len(parts[0]), 16 + len(parts[0]) + len(parts[1])
    ) + b"".join(parts)


# The opt-in account service binds these imports to the original, verified
# collection. A same-named export from a different module is not a match.
PIANO_CC = frozenset("""
    _ccec_compact_generate_key _ccec_compact_import_pub _ccec_cp_256 _ccec_cp_384
    _ccec_sign _ccec_x963_export _ccec_x963_import_priv _ccec_x963_import_pub
    _ccecdh_compute_shared_secret _cckem_decapsulate _cckem_encapsulate
    _cckem_encapsulated_key_nbytes_info _cckem_export_privkey _cckem_export_pubkey
    _cckem_full_ctx_init _cckem_generate_key _cckem_import_privkey _cckem_import_pubkey
    _cckem_kyber1024 _cckem_kyber768 _cckem_mlkem1024 _cckem_mlkem768
    _cckem_privkey_nbytes_info _cckem_pub_ctx_init _cckem_pubkey_nbytes_info
    _cckem_public_ctx _cckem_shared_key_nbytes_info _cckem_sizeof_full_ctx
    _cckem_sizeof_pub_ctx _ccrng
""".split())
PIANO_CC_ALIASES = {"_gk_core" + name: name for name in PIANO_CC}


@lru_cache
def symbols(*, keychain=False):
    """Use the original collection's unique imports, including its actual slide."""
    from collections import defaultdict

    sys.path.insert(0, str(U / "kits/XnuPrelink"))
    from kc_image import Image

    cache = IPSW / "kernelcache.decompressed"
    require(digest(cache) == KC, "unrecognized release kernel")
    raw = cache.read_bytes()
    slide = int(json.loads(fixture("usb-xhci"))["collection_slide"], 16)
    values = defaultdict(set)
    for module, (_, off) in Image(raw).entries.items():
        for addr, labels in Image(raw, off).symbols().items():
            for label in labels if isinstance(labels, list) else [labels]:
                if keychain and module == "com.apple.kec.corecrypto" and label in PIANO_CC:
                    values[label].add(addr + slide)
                    continue
                if any(
                    t in label
                    for t in (
                        "IOBlockStorageDevice",
                        "IOAccelerator",
                        "IOGPUDeviceUserClient",
                        "IOHIDDevice",
                        "IOHIDEventService",
                        "IOHIDEvent",
                        "AppleUSBXHCI",
                        "IOUSBHost",
                        "IOUSBInterface",
                    )
                ):
                    values[label].add(addr + slide)
    return {n: next(iter(v)) for n, v in values.items() if len(v) == 1}


def verify_xhci(spec):
    # As in caihong ABI generation, bind opaque virtuals by site, not
    # by guessing the name of an inherited implementation.
    imports = symbols()
    from kc_image import Image

    table = int(spec["vtable"], 16)
    slide = int(spec["collection_slide"], 16)
    first = imports["__ZTV12AppleUSBXHCI"] - slide + 16
    require(table in (first, first - 16), "xHCI vtable")
    fixups = Image((IPSW / "kernelcache.decompressed").read_bytes()).fixups()
    for i, (target, disc) in enumerate(spec["slots"]):
        va, auth, _, div, _ = fixups[first + 8 * i]
        require(
            auth and va == int(target, 16) and div == int(disc, 16),
            f"AppleUSBXHCI slot {i}",
        )
    return first + slide


def prelink():
    """Apply the existing typed per-site bindings to the pinned release KC."""
    sys.path.insert(0, str(U / "kits/XnuPrelink"))
    from kc_image import Image

    require(digest(IPSW / "kernelcache.decompressed") == KC, "KC mismatch")
    raw = (IPSW / "kernelcache.decompressed").read_bytes()
    img = Image(raw)
    fx = img.fixups()
    names = Image(raw, img.entries["com.apple.kernel"][1]).symbols()
    sites = []
    for owner, section, site, name, delta in (
        (
            "AppleMobileFileIntegrity",
            "__got",
            0xFFFFFE00081D8820,
            "_PAGE_SHIFT_CONST",
            0,
        ),
        ("FairPlayIOKit", "__const", 0xFFFFFE000846EB40, "_ipc_kernel_map", 4),
        ("FairPlayIOKit", "__const", 0xFFFFFE000846F200, "_kernel_map", 4),
    ):
        sub = Image(raw, img.entries["com.apple.driver." + owner][1])
        require(
            any(
                s["name"] == section and s["va"] <= site <= s["va"] + s["size"] - 8
                for s in sub.sections
            )
            and name in names.get(fx[site][0] - delta, ()),
            "KC site drift",
        )
        sites.append(
            dict(
                site=hex(site),
                native_symbol=name if delta else "_unixnu_kernel_stack_shift",
                addend=delta,
                evidence=f"{BUILD} {owner} {section} {name}+{delta}, same ABI as the pinned 26C5035r fixture",
            )
        )
    dest = ROOT / "XnuPrelink"
    shutil.copytree(
        U / "kits/XnuPrelink",
        dest,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(".git", "__pycache__"),
    )
    (dest / f"fixtures/fileset-{BUILD}-symbols.json").write_text(
        json.dumps(
            dict(
                inputs=dict(kernelcache_sha256=KC, entry="com.apple.kernel"),
                sites=sites,
            ),
            indent=2,
        )
    )
    return dest
