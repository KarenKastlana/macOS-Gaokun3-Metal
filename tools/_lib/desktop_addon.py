"""Stage and validate the signed NativeMetal A690 GPU bundle and shared-APFS boot helper."""

import hashlib
import itertools
import json
import os
import plistlib
import shutil
import struct
import subprocess as sp
import sys
import tempfile
import zlib
from pathlib import Path

import release_apfs as release_os
from board import R, digest, require

BUILD = R / ".build"
TOOLS = BUILD / "src/UniXNU/scripts"
NM_A690_PLUGIN = BUILD / "nm_a690_plugin"
NM_RELEASES = BUILD / "nm_a690_releases"
NAME = "NativeAdrenoMetal.bundle"
BOOT_NAME = "bootshim/apfs_boot_util"
BOOT_SHA = "2a5d3d576d873eaa6d615f846718f5fa3d836f1a2c98808d8af48aa89a2b39ae"
BOOT_CD = "51fefb0e79acd81782e8cbf35d8d084a2f711404"


def modules(blob):
    (n,) = struct.unpack_from("<I", blob)
    offsets = [*struct.unpack_from(f"<{n}I", blob, 4), len(blob)]
    require(
        offsets[0] == 4 * (n + 1) and offsets == sorted(set(offsets)),
        "bad trust offsets",
    )
    return [blob[a:b] for a, b in itertools.pairwise(offsets)]


def _extract_boot_cd(exe):
    sp.run(["codesign", "--verify", "--strict", exe], check=True)
    facts = sp.check_output(["codesign", "-dvvv", exe], stderr=sp.STDOUT, text=True)
    require(
        "thin (arm64e)" in facts and "Identifier=org.gaokun3.apfs_boot_util" in facts.splitlines(),
        "unrecognized APFS boot helper",
    )
    cd = next((line.split("=", 1)[1] for line in facts.splitlines() if line.startswith("CDHash=")), "")
    require(len(cd) == 40, "missing APFS boot helper CDHash")
    return cd


def append_boot_shim(work, addon):
    """Build and append apfs_boot_util for the 4-volume shared APFS container."""
    exe = work / BOOT_NAME
    exe.parent.mkdir()
    sdk = sp.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
    cc = ["xcrun", "--sdk", "macosx", "clang", "-target", "arm64e-apple-macos27.0", "-isysroot", sdk]
    src = R / "board/gaokun3/storage/apfs_boot_util.c"
    sp.run([*cc, "-O2", "-Wall", "-Werror", "-c", src, "-o", "boot.o"], cwd=exe.parent, check=True)
    sp.run([*cc, "boot.o", "-framework", "CoreFoundation", "-o", exe.name], cwd=exe.parent, check=True)
    sp.run(
        ["codesign", "--force", "--sign", "-", "--pagesize", "4096",
         "--identifier", "org.gaokun3.apfs_boot_util", exe],
        check=True,
    )
    boot_cd = _extract_boot_cd(exe)
    boot_sha = digest(exe)
    (exe.parent / "boot.o").unlink()
    combined = work / "combined.bin"
    sp.run([sys.executable, TOOLS / "addon-add-dir.py", addon, combined, "bootshim", exe.parent], check=True)
    combined.replace(addon)
    return boot_sha, boot_cd


def _nm_a690_receipt(plugin):
    receipt_path = plugin / "bundle-receipt.json"
    if not receipt_path.is_file():
        return None
    r = json.loads(receipt_path.read_text())
    require(
        r.get("target") == "macos27"
        and r.get("backend") == "native_adreno690"
        and r.get("chip_id") == "0x06090000"
        and r.get("pm4") == "pm4-a690-sysmem"
        and r.get("m2v_runtime") is False
        and r.get("turnip_runtime") is False
        and r.get("signed_executable_sha256") == digest(plugin / NAME / "Contents/MacOS/NativeAdrenoMetal")
        and len(r.get("cdhash", "")) == 40,
        "invalid NativeMetal A690 bundle receipt",
    )
    return r


def _keep_nm_release(addon, plugin):
    """Retain the exact signed inputs keyed by addon digest for reproducible re-validation."""
    dest = NM_RELEASES / digest(addon)
    if dest.is_dir():
        return
    NM_RELEASES.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=NM_RELEASES) as tmp:
        stage = Path(tmp) / "release"
        shutil.copytree(plugin / NAME, stage / NAME)
        shutil.copy2(plugin / "bundle-receipt.json", stage)
        stage.rename(dest)


def _addon_entries(data):
    require(len(data) >= 24, "GPU header")
    magic, count, reserved, total = struct.unpack_from("<8sIIQ", data)
    require((magic, reserved, total) == (b"NGPUADD2", 0, len(data)) and count in (6, 7), "GPU header")
    entries = []
    at = 24
    for _ in range(count):
        require(at + 24 <= total, "addon entry header")
        n, mode, size, packed = struct.unpack_from("<IIQQ", data, at)
        at += 24
        require(1 < n <= 160 and at + n <= total and data[at + n - 1] == 0, "invalid addon name")
        key = data[at : at + n - 1].decode()
        require("\0" not in key, "invalid addon name")
        at += (n + 7) & ~7
        require(at + packed <= total, "addon payload")
        entries.append((key, mode, size, memoryview(data)[at : at + packed]))
        at += (packed + 7) & ~7
    require(at == total, "addon extent")
    return entries


def validate(addon, trust, base, *, require_shim=True):
    require(base.name == "Release.trustcache", "expected 26C91 Release.trustcache")
    data = addon.read_bytes()
    entries = _addon_entries(data)
    count = len(entries)
    prefix = f"GPUBundles/{NAME}/Contents/"
    seed = "Resources/air-cache.nmpack"
    seeded = count == 7 and any(key == prefix + seed for key, *_ in entries)
    require(count == 6 or seeded, "unexpected NativeMetal A690 addon entry count")
    addon_sha = hashlib.sha256(data).hexdigest()
    active_plugin = NM_RELEASES / addon_sha
    if not active_plugin.is_dir():
        active_plugin = NM_A690_PLUGIN
    receipt = _nm_a690_receipt(active_plugin)
    require(receipt is not None, "missing NativeMetal A690 release receipt")
    active_cdhash = {"NativeAdrenoMetal": receipt["cdhash"]}
    names = {
        "Info.plist",
        "_CodeSignature/CodeResources",
        "Resources/gpu-build.json",
        "MacOS/NativeAdrenoMetal",
    }
    if seeded:
        names.add(seed)
    boot_cd = BOOT_CD
    published = False
    for i, (key, mode, size, packed) in enumerate(entries):
        file = key.removeprefix(prefix)
        payload = zlib.decompress(packed)
        if i == count - 1:
            require(key == BOOT_NAME and mode == 0o755 and len(payload) == size, "APFS helper mismatch")
            helper = hashlib.sha256(payload).hexdigest()
            if helper == BOOT_SHA:
                boot_cd = BOOT_CD
            else:
                with tempfile.NamedTemporaryFile(delete=False) as tf:
                    tf.write(payload)
                    tmp_exe = Path(tf.name)
                try:
                    boot_cd = _extract_boot_cd(tmp_exe)
                finally:
                    tmp_exe.unlink(missing_ok=True)
        elif key == "GPUBundles/NativeAdrenoMetal.publish":
            require(
                not published and (payload, size, mode) == (b"1\n", 2, 0o644),
                "publication marker",
            )
            published = True
        else:
            require(key.startswith(prefix) and file in names, "unexpected addon file")
            names.remove(file)
            require(
                len(payload) == size
                and payload == (active_plugin / NAME / "Contents" / file).read_bytes()
                and mode == (0o755 if file.startswith("MacOS/") else 0o644),
                "addon roundtrip",
            )
    require(published and not names, "addon extent")
    old, new = modules(base.read_bytes()), modules(trust.read_bytes())
    require(base.read_bytes() == release_os.trustcache() and old == new[:-1], "base trust changed")
    v, _, mod_count = struct.unpack_from("<I16sI", new[-1])
    hashes = [*active_cdhash.values(), boot_cd]
    require(
        (v, mod_count) == (2, len(hashes))
        and new[-1][24:] == b"".join(bytes.fromhex(h) + bytes([2, 0, 0, 0]) for h in sorted(hashes)),
        "unexpected additional trust entries",
    )


def stage(out):
    plugin_dir = Path(os.environ.get("GK3_NM_BUNDLE_DIR", NM_A690_PLUGIN)).resolve()
    receipt = _nm_a690_receipt(plugin_dir)
    require(receipt is not None, "missing NativeMetal A690 bundle receipt (run `make plugin` first)")
    cdhash = receipt["cdhash"]
    bundle = plugin_dir / NAME
    contents = bundle / "Contents"
    require(
        plistlib.loads((contents / "Info.plist").read_bytes())["NSPrincipalClass"] == "NativeAdrenoMetalDevice"
        and json.loads((contents / "Resources/gpu-build.json").read_text())["target"] == "macos27",
        "target",
    )
    image = contents / "MacOS/NativeAdrenoMetal"
    sp.run(["codesign", "--verify", "--strict", image], check=True)
    facts = sp.check_output(["codesign", "-dvvv", image], stderr=sp.STDOUT, text=True)
    require("thin (arm64e)" in facts and "CDHash=" + cdhash in facts.splitlines(), "unrecognized GPU image")
    out.mkdir(exist_ok=True, parents=True)
    base = out / "Release.trustcache"
    base.write_bytes(release_os.trustcache())
    with tempfile.TemporaryDirectory(dir=out) as t:
        work = Path(t)
        (work / NAME).symlink_to(bundle)
        addon, cache = work / "Desktop.gpuaddon", work / "Desktop.trustcache"
        sp.run(
            [
                sys.executable,
                TOOLS / "make-gpu-addon.py",
                "--publish",
                "--no-daemon",
                "--allow-no-shader-cache",
                "--prefix",
                "GPUBundles",
                addon,
            ],
            check=True,
            env=dict(os.environ, ADRENO_PLUGIN_DIR=t),
        )
        _, boot_cd = append_boot_shim(work, addon)
        sp.run(
            [sys.executable, TOOLS / "trust-append-module.py", base, cache, cdhash, boot_cd],
            check=True,
        )
        _keep_nm_release(addon, plugin_dir)
        validate(addon, cache, base, require_shim=True)
        header = work / "DesktopPayload.h"
        header.write_text(
            f"constexpr uint64_t addonLength={addon.stat().st_size};\n"
            + "constexpr uint8_t addonDigest[]={"
            + ",".join(map(str, hashlib.sha256(addon.read_bytes()).digest()))
            + "};\n"
        )
        for file in (addon, cache, header):
            file.replace(out / file.name)
