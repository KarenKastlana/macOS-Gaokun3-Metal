#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build real arm64e components on Linux, without producing a bootable kernel or a signed plugin."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import fetch
from paths import BUILD, ROOT, SOURCES_LOCK, upstream_root
from stack import U, link
from toolchain import llvm_tool, rust_env

OUT = BUILD / "cross"
XNU = OUT / "xnu"


def sources(with_sdk):
    pins = tomllib.loads(SOURCES_LOCK.read_text())
    drivers = ["UniXNU/UniXNU"]
    if with_sdk:
        drivers.extend(["UniXNU/Adreno740", "xVanTuring/Adreno650", "xVanTuring/UniXNU-pipa",
                        "MisaZhu/ewokos.hardwares", "grayawa/Gaokun3-UniXNU"])
    subset = {section: {repo: pins[section][repo] for repo in names}
              for section, names in (("upstream", ("UniXNU/NativeMetal", "UniXNU/metal2vulkan")),
                                     ("kernel_src", drivers))}
    fetch.fetch_all(subset, upstream_root(), BUILD / "src", dry_run=False)
    subprocess.run([sys.executable, "-B", ROOT / "tools/fetch.py", "--video-planes"], check=True)
    lock = tomllib.loads((ROOT / "board/gaokun3/unixnu.lock").read_text())
    fetch.fetch_repo(XNU, "https://github.com/apple-oss-distributions/xnu.git", lock["source"]["xnu"]["commit"])
    kits = ["kits/AdrenoPM4"]
    if with_sdk:
        kits.extend(["kits/AdrenoFirmware", "kits/ArmSmmu4K"])
    subprocess.run([*fetch.GIT, "-C", U, "submodule", "update", "--init", "--depth=1", "--", *kits], check=True)
    link(BUILD / "kits", U / "kits")


def objects(work, name, files, cwd, args):
    from toolchain import verify_arm64e
    objs = []
    for src in files:
        obj = work / (src.name + ".o")
        subprocess.run([llvm_tool("clang"), "-ffreestanding", "-DKERNEL=1", "-Werror",
                        *args, "-c", src, "-o", obj], cwd=cwd, check=True)
        objs.append(obj)
    archive = work / ("lib" + name + ".a")
    subprocess.run([llvm_tool("llvm-ar"), "--format=darwin", "rcsD", archive, *objs], check=True)
    verify_arm64e(archive, len(objs))
    print(f"PASS {name}: {len(objs)} arm64e objects", flush=True)
    return archive


def kernel_parts(work):
    # The pinned macOS port builds on the ARM64 iOS platform with a 16 KiB page.
    asm = ["WKdmData", "WKdmCompress_16k", "WKdmDecompress_16k", "strnlen",
           "lz4_decode_arm64", "lz4_encode_arm64", "bzero", "bcopy", "memcmp_zero"]
    archive = objects(work, "XnuAsm", [Path("arm64", k + ".s") for k in asm], XNU / "osfmk", [
        "-target", "arm64e-apple-ios27.0", "-I.", "-I../pexpert", "-I../EXTERNAL_HEADERS",
        "-DKERNEL_PRIVATE=1", "-DXNU_KERNEL_PRIVATE=1", "-DARM64_BOARD_CONFIG_BCM2837=1",
        "-DPAGES_SIZE_IN_KBYTES=16", "-DASSEMBLER", "-x", "assembler-with-cpp"])
    nm = subprocess.check_output([llvm_tool("llvm-nm"), "-g", archive], text=True)
    defined = set(re.findall(r" [TS] (_\w+)", nm))
    if not {"_WKdm_compress_16k", "_WKdm_decompress_16k", "_memcpy", "_bzero"} <= defined or (
            set(re.findall(r" U (_\w+)", nm)) - defined):
        raise ValueError("incomplete XNU assembly symbol set")
    pm4 = U / "kits/AdrenoPM4"
    objects(work, "AdrenoPM4", sorted(pm4.glob("Adreno*.c")), pm4, [
        "-target", "arm64e-apple-macos27.0", "-std=c11", "-O2", "-DKERNEL_EXTENSION",
        "-mgeneral-regs-only", "-Wall"])


def m9(work, sdk):
    import build_nm_a690_plugin as plugin
    import build_pm4_a690 as pm4
    from toolchain import verify_arm64e
    src = plugin.stage_m9(work)
    pm4.build_library(src / "cpp/pm4-a740", work, arm64e=bool(sdk), sdk=sdk)

    target = "arm64e-apple-darwin"
    cargo = OUT / "cargo"
    env = dict(os.environ, **rust_env(), RUSTC_BOOTSTRAP="1", MACOSX_DEPLOYMENT_TARGET="27.0")
    env.pop("SDKROOT", None)
    subprocess.run(["cargo", "build", "--release", "--locked", "-Z", "build-std=std,panic_unwind",
                    "--target", target, "--manifest-path", src / "Cargo.toml",
                    "-p", "native-metal-v2-ffi", "--target-dir", cargo], env=env, check=True)
    archive = cargo / target / "release/libnative_metal_v2_ffi.a"
    count = verify_arm64e(archive)
    # Read the Mach-O symbol table, not the newer embedded LLVM bitcode.
    symbols = subprocess.check_output([llvm_tool("llvm-readobj"), "--symbols", archive], text=True)
    for symbol in ("_nm_v2_a690_set_m9_flags", "_nm_v2_batch_begin_render_pass"):
        if not re.search(r"Name: " + symbol + r" \(\d+\)\s+Extern\s+Type: Section", symbols):
            raise ValueError(f"missing M9 export {symbol}")
    print(f"PASS M9 Rust staticlib: {count} arm64e objects and compositor exports")


def main():
    os.umask(0o077)
    sdk = os.environ.get("GK3_MACOS_SDK")
    if sdk:
        sdk = Path(sdk).expanduser().absolute()
        if not (sdk / "System/Library/Frameworks/Kernel.framework/Headers").is_dir():
            raise ValueError("GK3_MACOS_SDK must point to a MacOSX.sdk with Kernel.framework")
    sources(bool(sdk))
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        work = Path(tmp)
        kernel_parts(work)
        if sdk:
            import native
            native.build(sdk=sdk, dest=work)
        m9(work, sdk)
    print("PASS cross checks. No XNU link, plugin signing, APFS or device operations.")


if __name__ == "__main__":
    main()
