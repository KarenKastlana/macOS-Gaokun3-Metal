#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Split Linux-host cross-compile + iDroid Darwin link/sign builder for M9 NativeAdrenoMetal.bundle.

Keeps Python 3.9 compatibility for the `--link-darwin` phase (Xcode 27.3's bundled python3 inside iDroid).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIB = Path(__file__).resolve().parent
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from paths import BUILD, upstream_root

EXPORTED_SYMBOLS = (
    "_OBJC_CLASS_$_NativeAdrenoMetalDevice",
    "_nm_air_compiler_create",
    "_nm_air_compiler_destroy",
    "_nm_v2_device_create",
    "_nm_v2_a690_ensure_event_scratch_va",
    "_nm_pm4_a690_set_event_scratch_va",
    "_nm_pm4_a740_emit_batch_inprocess",
    "_nm_pm4_a740_result_free",
)

MESA_ABI_DEFS = (
    "-DHAVE_FUNC_ATTRIBUTE_PACKED=1",
    "-DNDEBUG",
    "-DUTIL_ARCH_LITTLE_ENDIAN=1",
    "-DUTIL_ARCH_BIG_ENDIAN=0",
    "-DHAVE_PTHREAD=1",
    "-DHAVE_TIMESPEC_GET=1",
    "-DHAVE_STRUCT_TIMESPEC=1",
)

BUNDLE_ID = "org.gaokun3.NativeAdrenoMetalA690"

FORBIDDEN_DYLIB_PATTERNS = ("libvulkan", "metal2vulkan", "freedreno", "turnip", "m2v")
FORBIDDEN_SYMBOL_REGEXES = (
    re.compile(r"metal2vulkan_runtime", re.I),
    re.compile(r"^_?vk(Create|Destroy|Allocate|Free|Queue|Cmd|GetInstanceProcAddr|GetDeviceProcAddr|_icd)"),
    re.compile(r"^_?tu_(device|queue|cmd|cs|bo|image|pipeline|shader|shader_compile|vk)"),
)
OBJC_SYNC_SYMBOLS = frozenset(("_objc_sync_enter", "_objc_sync_exit"))
CXX_OBJC_PERSONALITY_SYMBOLS = frozenset(("___gxx_personality_v0", "___objc_personality_v0"))


# LLVM 20 on Linux accepts the arm64e triple but otherwise passes raw
# callbacks to Darwin (including Mesa call_once -> pthread_once).
ARM64E_ABI_FLAGS = (
    "-fptrauth-calls", "-fptrauth-returns", "-fptrauth-intrinsics",
    "-fptrauth-indirect-gotos", "-fptrauth-auth-traps",
    "-fptrauth-vtable-pointer-address-discrimination",
    "-fptrauth-vtable-pointer-type-discrimination",
)


def check_callback_abi(compiler: str, flags: list[str], language: str) -> None:
    """Check actual codegen before building or reusing any Mesa archives."""
    source = "extern void once(void (*)(void)); static void cb(void) {} void run(void) { once(cb); }"
    asm = subprocess.run(
        [compiler, *flags, "-O2", "-S", "-x", language, "-", "-o", "-"],
        input=source, check=True, capture_output=True, text=True,
    ).stdout
    if not re.search(r"\b(?:paciza|pacia\s+x\d+,\s*xzr)\b", asm):
        raise RuntimeError(f"{compiler} did not sign the arm64e {language} callback")


def probe_signed_bundle(work_root: Path, src: Path, bundle: Path) -> Path:
    """Tier B (part 2): Live arm64e dlopen of the signed bundle + Gen6 AIR + pm4-a690 IB check."""
    exe = bundle / "Contents/MacOS/NativeAdrenoMetal"
    probe_bin = work_root / "nm_a690_dlopen_probe"
    subprocess.run(
        [
            "xcrun",
            "clang++",
            "-std=c++20",
            "-arch",
            "arm64e",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{src / 'schema/include'}",
            f"-I{src / 'cpp/pm4-a740/include'}",
            f"-I{src / 'cpp/air-to-nir/include'}",
            f"-I{src / 'objc/NativeAdrenoMetalV2'}",
            "-DNM_DLOPEN_PROBE=1",
            str(ROOT / "tests/nm_a690_e2e_host.cpp"),
            "-framework",
            "Foundation",
            "-lobjc",
            "-o",
            str(probe_bin),
        ],
        check=True,
    )
    ib_dir = work_root / "dlopen_ibs"
    if ib_dir.exists():
        shutil.rmtree(ib_dir)
    ib_dir.mkdir(parents=True)
    subprocess.run([str(probe_bin), "--dlopen", str(exe), str(ib_dir)], check=True)
    return ib_dir


def _objcxx_release_flags(sdk: str) -> list[str]:
    return [
        "-target", "arm64e-apple-macos27.0", "-isysroot", sdk,
        "-O3", "-DNDEBUG",
        "-fno-exceptions", "-fno-cxx-exceptions",
        "-fno-unwind-tables", "-fno-asynchronous-unwind-tables",
        "-fno-rtti", "-fno-stack-protector",
        "-fvisibility-inlines-hidden",
        "-fno-objc-exceptions", "-fno-objc-arc-exceptions",
        "-fno-objc-msgsend-selector-stubs",
    ]


def _audit_post_link_macho(exe: Path, otool: str, nm_tool: str) -> dict:
    """Python 3.9-compatible release Mach-O hygiene check matching UniXNU build-native-metal-plugin.py."""
    header = exe.read_bytes()[:16]
    magic, cputype, subtype = (
        int.from_bytes(header[0:4], "little"),
        int.from_bytes(header[4:8], "little"),
        int.from_bytes(header[8:12], "little"),
    )
    if (magic, cputype, subtype & 0xFFFFFF) != (0xFEEDFACF, 0x100000C, 2):
        raise RuntimeError(f"Linked executable is not arm64e Mach-O: {exe}")

    def cap(cmd):
        return subprocess.check_output([str(x) for x in cmd], text=True)

    deps = cap([otool, "-L", exe]).splitlines()[1:]
    bad_deps = []
    for line in deps:
        dep = line.strip().split(" ", 1)[0]
        if any(tok in dep.lower() for tok in FORBIDDEN_DYLIB_PATTERNS):
            bad_deps.append(dep)
        elif not (dep.startswith("/System/Library/") or dep.startswith("/usr/lib/")):
            bad_deps.append(f"non-system dylib: {dep}")
    if bad_deps:
        raise RuntimeError(f"Forbidden dylib linkage: {bad_deps}")

    load_cmds = cap([otool, "-l", exe])
    has_objc_stubs = bool(re.search(r"^\s*sectname\s+__objc_stubs\s*$", load_cmds, re.M))

    def syms(args):
        return [ln.strip().split()[-1] for ln in cap([nm_tool, *args, exe]).splitlines() if ln.strip()]

    undef_syms = syms(["-u"])
    all_syms = syms([])
    bad_syms = [s for s in set(undef_syms) | set(all_syms) if any(rx.search(s) for rx in FORBIDDEN_SYMBOL_REGEXES)]
    if bad_syms:
        raise RuntimeError(f"Forbidden Vulkan/Turnip/m2v symbols: {sorted(bad_syms)[:20]}")
    objc_sync = sorted(s for s in set(undef_syms) if s in OBJC_SYNC_SYMBOLS)
    personality = sorted(s for s in set(undef_syms) if s in CXX_OBJC_PERSONALITY_SYMBOLS)
    stubs = sorted(s for s in set(undef_syms) | set(all_syms) if s.startswith("_objc_msgSend$"))
    stub_count = len(stubs) + (1 if has_objc_stubs and not stubs else 0)
    if objc_sync or personality or stub_count or has_objc_stubs:
        raise RuntimeError(
            f"Release Mach-O hygiene failed: objc_sync={objc_sync}, personality={personality}, stubs={stub_count}"
        )
    return {
        "dylibs": [ln.strip().split(" ", 1)[0] for ln in deps if ln.strip()],
        "forbidden_symbols": 0,
        "objc_sync_imports": 0,
        "objc_msgsend_stubs": 0,
        "cxx_objc_personality_imports": 0,
    }


def _load_upstream_bnmp(up: Path):
    script = up / "scripts/build-native-metal-plugin.py"
    spec = importlib.util.spec_from_file_location("upstream_bnmp", str(script))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(cmd, **kwargs):
    subprocess.run([str(x) for x in cmd], check=True, **kwargs)


def _sanitize_sdk_tbds(sdk: Path) -> None:
    """Strip macOS 27.3 `arm64e.x1-*` TAPI target tags that Linux LLVM 18 ld64.lld does not recognize.

    Only operates on a staged workspace copy of the SDK used for Linux cross-compilation; the final
    Mach-O link inside iDroid uses Xcode 27.3's untouched native SDK and Apple ld.
    """
    if sys.platform == "darwin":
        return
    try:
        sdk.resolve().relative_to(BUILD.resolve())
    except ValueError:
        return
    re_after_comma = re.compile(r",\s*arm64e\.x[0-9]+-[a-zA-Z0-9_]+")
    re_before_comma = re.compile(r"arm64e\.x[0-9]+-[a-zA-Z0-9_]+\s*,\s*")
    re_solo = re.compile(r"\barm64e\.x[0-9]+-[a-zA-Z0-9_]+\b")
    patched = 0
    for tbd in sdk.rglob("*.tbd"):
        if tbd.is_symlink() or not tbd.is_file():
            continue
        txt = tbd.read_text(encoding="utf-8", errors="ignore")
        if "arm64e.x" not in txt:
            continue
        out = re_solo.sub("", re_before_comma.sub("", re_after_comma.sub("", txt)))
        if out != txt:
            tbd.write_text(out, encoding="utf-8")
            patched += 1
    if patched:
        print(f"[plugin-cross] Sanitized arm64e.x* TAPI tags in {patched} staged .tbd files for lld", flush=True)


def stage_and_cross(work: Path, sdk: Path) -> None:
    """Phase 1 (ARM64 Linux host): stage M9 tree, cross-compile Mesa, Rust (+PAC), pm4, shim, air-to-nir."""
    import build_nm_a690_plugin as plugin
    from toolchain import llvm_tool, rust_env, verify_arm64e

    work = work.resolve()
    sdk = sdk.resolve()
    if not (sdk / "SDKSettings.json").is_file():
        raise RuntimeError(f"invalid macOS SDK directory (missing SDKSettings.json): {sdk}")
    _sanitize_sdk_tbds(sdk)
    work.mkdir(parents=True, exist_ok=True)
    up = upstream_root() / "UniXNU-latest"
    bnmp = _load_upstream_bnmp(up)

    # 1. Stage pinned M9 NativeMetal + A690 PM4 + Gen6 AIR + Weather + video-planes tree
    #    in /tmp so `git apply --no-index` never sees the parent repository's .git directory.
    with tempfile.TemporaryDirectory(prefix="gk3-m9-stage-") as td:
        staged_src = plugin.stage_m9(Path(td))
        src = work / "src"
        if src.exists():
            shutil.rmtree(src)
        shutil.copytree(staged_src, src)
    driver_rev = (src / ".driver-rev").read_text(encoding="utf-8").strip()

    # 2. Cross-compile Rust arm64e staticlib and apply PAC renames via host llvm-objcopy.
    cargo_target = work / "cargo-target"
    cargo_env = dict(os.environ, **rust_env(), RUSTC_BOOTSTRAP="1", MACOSX_DEPLOYMENT_TARGET="27.0")
    cargo_env.pop("SDKROOT", None)
    _run(
        [
            "cargo", "build", "--release", "--locked", "-Z", "build-std=std,panic_unwind",
            "--target", "arm64e-apple-darwin",
            "--manifest-path", src / "Cargo.toml",
            "-p", "native-metal-v2-ffi",
            "--target-dir", cargo_target,
        ],
        env=cargo_env,
    )
    rust_lib = cargo_target / "arm64e-apple-darwin/release/libnative_metal_v2_ffi.a"
    verify_arm64e(rust_lib)
    rust_lib_pac = work / "libnative_metal_v2_ffi_pac.a"
    _run([
        llvm_tool("llvm-objcopy"),
        *[f"--redefine-sym={a}={b}" for a, b in bnmp.PAC_RENAMES.items()],
        rust_lib,
        rust_lib_pac,
    ])
    print("[plugin-cross] PASS Rust arm64e staticlib + PAC renames", flush=True)

    # 3. Cross-compile the 14 Mesa arm64e compiler archives natively on Linux.
    import nm_air_a690 as air_a690
    mesa_src = (up / ".cache/mesa-work").resolve()
    mesa_out = work / "mesa-arm64e-pac"
    clang = str(llvm_tool("clang"))
    clangxx = str(llvm_tool("clang++"))
    ar = str(llvm_tool("llvm-ar"))
    strip = str(llvm_tool("llvm-strip"))
    meson_bin = os.environ.get("GK3_MESON") or shutil.which("meson") or "meson"
    flags = ["-target", "arm64e-apple-macos27.0", "-isysroot", str(sdk), *ARM64E_ABI_FLAGS, "-fstack-protector-strong"]
    c_flags, cxx_flags, _ = bnmp.compiler_flag_sets(str(sdk), debug=False, target="macos27")
    c_flags = [*c_flags, *ARM64E_ABI_FLAGS]
    cxx_flags = [*cxx_flags, *ARM64E_ABI_FLAGS]
    check_callback_abi(clang, flags, "c")
    check_callback_abi(clang, c_flags, "c")
    check_callback_abi(clangxx, cxx_flags, "c++")
    mesa_archives = [mesa_out / rel for rel in bnmp.MESA_COMPILER_ARCHIVES]
    if os.environ.get("GK3_PRESTAGED_MESA") == "1" and all(a.is_file() for a in mesa_archives):
        print(f"[plugin-cross] Reusing prestaged Mesa {len(mesa_archives)} arm64e archives", flush=True)
    else:
        air_a690.ensure_mesa_ir3_patches(mesa_src)
        if not (mesa_out / "build.ninja").is_file():
            cross_file = work / "mesa-macos27.cross"
            link_flags = [*flags, "-fuse-ld=lld"]
            cross_file.write_text(
                f"[binaries]\nc = {clang!r}\ncpp = {clangxx!r}\nobjc = {clang!r}\n"
                f"ar = {ar!r}\nstrip = {strip!r}\npkg-config = '/usr/bin/false'\n"
                "[host_machine]\nsystem = 'darwin'\ncpu_family = 'aarch64'\ncpu = 'arm64'\nendian = 'little'\n"
                "[properties]\nneeds_exe_wrapper = true\n[built-in options]\n"
                + "".join(f"{k} = {flags!r}\n" for k in ("c_args", "cpp_args", "objc_args"))
                + "".join(f"{k} = {link_flags!r}\n" for k in ("c_link_args", "cpp_link_args", "objc_link_args")),
                encoding="utf-8",
            )
            opts = [
                "-Dgallium-drivers=", "-Dvulkan-drivers=freedreno", "-Dfreedreno-kmds=darwin",
                f"-Dtu-darwin-abi-dir={upstream_root() / 'Adreno740-latest'}", "-Dplatforms=macos",
                "-Dglx=disabled", "-Degl=disabled", "-Dgbm=disabled", "-Dopengl=false",
                "-Dgles1=disabled", "-Dgles2=disabled", "-Dllvm=disabled", "-Dshared-glapi=disabled",
                "-Dxmlconfig=disabled", "-Dshader-cache=enabled", "-Dtools=", "-Dbuild-tests=false",
                "-Dvideo-codecs=", "-Dvulkan-layers=", "-Dlibunwind=disabled", "-Dlmsensors=disabled",
                "-Dvalgrind=disabled", "-Dexpat=disabled", "-Dzstd=disabled",
                "-Dbuildtype=release", "-Db_ndebug=true",
                "-Dtu-builtin-source-id=gaokun3-m9-cross", "-Dtu-builtin-pack-header=",
                "-Dtu-build-id=0000000000000000000000000000000000000000",
            ]
            _run([meson_bin, "setup", mesa_out, mesa_src, "--wrap-mode=nodownload", "--cross-file", cross_file, *opts])
        _run(["ninja", "-C", mesa_out, *bnmp.MESA_COMPILER_ARCHIVES])
    for a in mesa_archives:
        verify_arm64e(a)
    print(f"[plugin-cross] PASS Mesa {len(mesa_archives)} arm64e archives", flush=True)

    # 4. Cross-compile RustPacBoundary.c, pm4-a740, compiler-shim, and air-to-nir.
    obj_dir = work / "objs"
    if obj_dir.exists():
        shutil.rmtree(obj_dir)
    obj_dir.mkdir(parents=True)

    schema_inc = src / "schema/include"
    pac_obj = obj_dir / "RustPacBoundary.o"
    _run([clang, *c_flags, "-std=c11", "-Wall", "-Wextra", "-Werror", "-c",
          src / "objc/NativeAdrenoMetalV2/RustPacBoundary.c", "-o", pac_obj])

    pm4_dir = src / "cpp/pm4-a740"
    pm4_inc = [
        "-I", schema_inc,
        "-I", pm4_dir / "include",
        "-I", pm4_dir / "third_party/mesa-registers/generated",
        "-I", pm4_dir / "third_party/mesa-registers",
    ]
    pm4_objs = []
    # Upstream Clang 20 enables -Wmissing-designated-field-initializers under -Wextra
    # (Apple Clang does not); silence it to match Xcode 27.3 warning behavior.
    cross_warn_flags = ["-Wno-missing-designated-field-initializers", "-Wno-missing-field-initializers"]
    for f in sorted((pm4_dir / "src").glob("*.cpp")):
        o = obj_dir / f"pm4_{f.stem}.o"
        _run([clangxx, *cxx_flags, "-std=c++20", "-Wall", "-Wextra", "-Werror", *cross_warn_flags, *pm4_inc, "-c", f, "-o", o])
        pm4_objs.append(o)
    pm4_lib = work / "libpm4_a740.a"
    pm4_lib.unlink(missing_ok=True)
    _run([ar, "--format=darwin", "rcsD", pm4_lib, *pm4_objs])

    mesa_inc = [
        "-isystem", mesa_src / "include",
        "-isystem", mesa_src / "src",
        "-isystem", mesa_src / "src/compiler",
        "-isystem", mesa_src / "src/compiler/nir",
        "-isystem", mesa_src / "src/compiler/spirv",
        "-isystem", mesa_src / "src/freedreno",
        "-isystem", mesa_src / "src/freedreno/common",
        "-isystem", mesa_src / "src/freedreno/ir3",
        "-isystem", mesa_out / "src",
        "-isystem", mesa_out / "src/compiler",
        "-isystem", mesa_out / "src/compiler/nir",
        "-isystem", mesa_out / "src/compiler/spirv",
        "-isystem", mesa_out / "src/freedreno/ir3",
        "-isystem", mesa_out / "src/freedreno/isa",
    ]

    shim_dir = src / "cpp/compiler-shim"
    shim_objs = []
    for f in sorted(p for p in (shim_dir / "src").glob("*") if p.suffix in (".c", ".cpp")):
        o = obj_dir / f"shim_{f.stem}.o"
        if f.suffix == ".c":
            _run([clang, *c_flags, "-std=c11", "-DNM_COMPILER_HAS_MESA=1", *MESA_ABI_DEFS,
                  "-I", schema_inc, "-I", shim_dir / "include", *mesa_inc, "-c", f, "-o", o])
        else:
            _run([clangxx, *cxx_flags, "-std=c++20", "-DNM_COMPILER_HAS_MESA=1", *MESA_ABI_DEFS,
                  "-I", schema_inc, "-I", shim_dir / "include", *mesa_inc, "-c", f, "-o", o])
        shim_objs.append(o)
    shim_lib = None
    if shim_objs:
        shim_lib = work / "libcompiler_shim.a"
        shim_lib.unlink(missing_ok=True)
        _run([ar, "--format=darwin", "rcsD", shim_lib, *shim_objs])

    math_compat = work / "cross_math_compat.h"
    math_compat.write_text("#pragma once\n#include <math.h>\n#ifndef INFINITY\n#define INFINITY __builtin_inff()\n#endif\n", encoding="utf-8")
    air_dir = src / "cpp/air-to-nir"
    air_objs = []
    for f in sorted((air_dir / "src").glob("*.cpp")):
        o = obj_dir / f"air_{f.stem}.o"
        _run([clangxx, *cxx_flags, "-std=c++20", "-Wall", "-Wextra", "-Werror", *cross_warn_flags,
              "-include", math_compat,
              "-DNM_AIR_HAS_MESA=1", *MESA_ABI_DEFS,
              "-I", schema_inc, "-I", air_dir / "include", "-I", air_dir / "src",
              *mesa_inc, "-c", f, "-o", o])
        air_objs.append(o)
    air_lib = work / "libair_to_nir.a"
    air_lib.unlink(missing_ok=True)
    _run([ar, "--format=darwin", "rcsD", air_lib, *air_objs])

    (work / "exported_symbols.txt").write_text("\n".join(EXPORTED_SYMBOLS) + "\n", encoding="utf-8")

    # Store workspace-relative paths so Darwin/iDroid (/work/workspace) resolves them identically.
    def rel(p: Path) -> str:
        return os.path.relpath(p.resolve(), ROOT.resolve())

    manifest = {
        "driver_rev": driver_rev,
        "mesa_compiler_commit": bnmp.EXPECTED_MESA_COMMIT,
        "src": rel(src),
        "adreno740_inc": rel(upstream_root() / "Adreno740-latest"),
        "gop_inc": rel(upstream_root() / "GopFramebuffer-latest"),
        "rust_pac_rewrite": rel(up / "scripts/rust-pac-rewrite.py"),
        "upstream_bnmp": rel(up / "scripts/build-native-metal-plugin.py"),
        "pac_obj": rel(pac_obj),
        "rust_lib_pac": rel(rust_lib_pac),
        "pm4_lib": rel(pm4_lib),
        "shim_lib": rel(shim_lib) if shim_lib else None,
        "air_lib": rel(air_lib),
        "mesa_archives": [rel(a) for a in mesa_archives],
        "exported_symbols": rel(work / "exported_symbols.txt"),
    }
    (work / "link-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print("[plugin-cross] PASS all arm64e static libraries cross-compiled on Linux ->", work / "link-manifest.json", flush=True)


def link_darwin(work: Path, out_dir: Path) -> None:
    """Phase 2 (Darwin/iDroid Xcode 27.3, Python 3.9 compatible): ObjC++ compile, link, PAC rewrite, audit, codesign."""
    work = work.resolve()
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    m = json.loads((work / "link-manifest.json").read_text(encoding="utf-8"))

    def abs_p(rel_s: str) -> Path:
        return (ROOT / rel_s).resolve()

    sdk = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
    clangxx = subprocess.check_output(["xcrun", "--sdk", "macosx", "--find", "clang++"], text=True).strip()
    otool = subprocess.check_output(["xcrun", "--sdk", "macosx", "--find", "otool"], text=True).strip()
    nm = subprocess.check_output(["xcrun", "--sdk", "macosx", "--find", "nm"], text=True).strip()
    strip = subprocess.check_output(["xcrun", "--sdk", "macosx", "--find", "strip"], text=True).strip()
    objcxx_flags = _objcxx_release_flags(sdk)

    src = abs_p(m["src"])
    objc_dir = src / "objc/NativeAdrenoMetalV2"
    mm_files = sorted(objc_dir.glob("*.mm"))
    out_bundle = out_dir / "NativeAdrenoMetal.bundle"
    if out_bundle.exists():
        shutil.rmtree(out_bundle)
    contents_dir = out_bundle / "Contents"
    code_dir = contents_dir / "MacOS"
    res_dir = contents_dir / "Resources"
    code_dir.mkdir(parents=True)
    res_dir.mkdir(parents=True)
    exe = code_dir / "NativeAdrenoMetal"
    link_map = work / "NativeAdrenoMetal.map"
    export_list = abs_p(m["exported_symbols"])

    link_cmd = [
        clangxx, *objcxx_flags, "-std=c++20", "-fobjc-arc", "-Wno-deprecated-declarations", "-bundle",
        "-I", abs_p(m["adreno740_inc"]),
        "-I", abs_p(m["gop_inc"]),
        "-I", src / "schema/include",
        "-I", objc_dir,
        "-I", src / "cpp/air-to-nir/include",
        "-x", "objective-c++", *mm_files,
        "-x", "none",
        abs_p(m["pac_obj"]),
        abs_p(m["rust_lib_pac"]),
        abs_p(m["pm4_lib"]),
        *([abs_p(m["shim_lib"])] if m["shim_lib"] else []),
        abs_p(m["air_lib"]),
        *[abs_p(a) for a in m["mesa_archives"]],
        "-Wl,-dead_strip",
        f"-Wl,-map,{link_map}",
        "-lobjc", "-lz",
        "-framework", "Foundation", "-framework", "Metal", "-framework", "IOSurface",
        "-F", f"{sdk}/System/Library/PrivateFrameworks", "-framework", "IOGPU",
        "-framework", "IOKit",
        "-o", exe,
    ]
    _run(link_cmd)

    _run([sys.executable, abs_p(m["rust_pac_rewrite"]), exe, link_map, Path(m["rust_lib_pac"]).name])
    _audit_post_link_macho(exe, otool, nm)
    _run([strip, "-x", exe])

    plist_doc = {
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": "NativeAdrenoMetal",
        "CFBundlePackageType": "BNDL",
        "CFBundleVersion": "1",
        "CFBundleShortVersionString": "1",
        "NSPrincipalClass": "NativeAdrenoMetalDevice",
        "LSMinimumSystemVersion": "27.0",
    }
    (contents_dir / "Info.plist").write_bytes(plistlib.dumps(plist_doc, fmt=plistlib.FMT_XML))

    hygiene = _audit_post_link_macho(exe, otool, nm)
    gpu_build = {
        "backend": "native_adreno690",
        "chip_id": "0x06090000",
        "pm4": "pm4-a690-sysmem",
        "driver": "NativeAdrenoMetalV2",
        "driver_rev": m["driver_rev"],
        "target": "macos27",
        "build_mode": "release",
        "mesa_compiler_commit": m["mesa_compiler_commit"],
        "m2v_runtime": False,
        "turnip_runtime": False,
        "unsigned_executable_sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
        "linked_dylibs": hygiene["dylibs"],
        "objc_sync_imports": hygiene["objc_sync_imports"],
        "objc_msgsend_stubs": hygiene["objc_msgsend_stubs"],
        "cxx_objc_personality_imports": hygiene["cxx_objc_personality_imports"],
        "air_cache_entries": 0,
        "air_cache_tar_sha256": None,
        "page_size": 4096,
    }
    (res_dir / "gpu-build.json").write_text(json.dumps(gpu_build, indent=2) + "\n", encoding="utf-8")

    _run(["codesign", "--force", "--sign", "-", "--pagesize", "4096", "--identifier", BUNDLE_ID, out_bundle])
    _run(["codesign", "--verify", "--strict", out_bundle])
    sig = subprocess.run(["codesign", "--display", "--verbose=4", str(out_bundle)],
                         check=True, capture_output=True, text=True).stderr
    if not re.search(r"^Page size=4096$", sig, re.M):
        raise RuntimeError("Signature must use 4096-byte pages")
    cdhash = re.search(r"^CDHash=([0-9a-f]{40})$", sig, re.M)[1]
    _run(["xcrun", "lipo", exe, "-verify_arch", "arm64e"])
    _run(["xcrun", "dyld_info", "-validate_only", exe])

    # Test the exact signed bits before issuing the receipt or publishing.
    probe_signed_bundle(work, src, out_bundle)
    receipt = {
        **gpu_build,
        "cdhash": cdhash,
        "signed_executable_sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
    }
    (out_dir / "bundle-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(f"PASS iDroid arm64e M9 NativeAdrenoMetal.bundle (cdhash={cdhash})", flush=True)


def build_kernel_shaders(work: Path) -> None:
    """Build and SHA-256-verify all 5 kernel rotation IR3 headers on native ARM64 Linux."""
    import nm_kernel
    from toolchain import llvm_tool, rust_env

    work = work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    os.environ.update(rust_env())
    up = upstream_root() / "UniXNU-latest"
    bnmp = _load_upstream_bnmp(up)
    mesa_src = (up / ".cache/mesa-work").resolve()
    mesa_host = BUILD / "build/mesa-tu"
    mesa_link = BUILD / ".cache/mesa-work"
    mesa_link.parent.mkdir(parents=True, exist_ok=True)
    if not mesa_link.exists():
        mesa_link.symlink_to(os.path.relpath(mesa_src, mesa_link.parent), target_is_directory=True)

    clang = str(llvm_tool("clang"))
    clangxx = str(llvm_tool("clang++"))
    meson_bin = os.environ.get("GK3_MESON") or shutil.which("meson") or "meson"
    host_env = dict(os.environ, CC=clang, CXX=clangxx)
    if not (mesa_host / "build.ninja").is_file():
        mesa_host.mkdir(parents=True, exist_ok=True)
        opts = [
            "-Dgallium-drivers=", "-Dvulkan-drivers=freedreno", "-Dfreedreno-kmds=msm",
            "-Dplatforms=", "-Dglx=disabled", "-Degl=disabled", "-Dgbm=disabled",
            "-Dopengl=false", "-Dgles1=disabled", "-Dgles2=disabled", "-Dllvm=disabled",
            "-Dshared-glapi=disabled", "-Dxmlconfig=disabled", "-Dshader-cache=enabled",
            "-Dtools=", "-Dbuild-tests=false", "-Dvideo-codecs=", "-Dvulkan-layers=",
            "-Dlibunwind=disabled", "-Dlmsensors=disabled", "-Dvalgrind=disabled",
            "-Dexpat=disabled", "-Dzstd=disabled", "-Dbuildtype=release", "-Db_ndebug=true",
        ]
        _run([meson_bin, "setup", mesa_host, mesa_src, "--wrap-mode=nodownload", *opts], env=host_env)
    host_archives = [
        "src/freedreno/fdl/libfreedreno_layout.a",
        "src/freedreno/ir3/libfreedreno_ir3.a",
        "src/freedreno/isa/libir3encode.a",
        "src/freedreno/isa/libir3decode.a",
        "src/freedreno/common/libfreedreno_common.a",
        "src/compiler/nir/libnir.a",
        "src/compiler/isaspec/libisaspec.a",
        "src/compiler/libcompiler.a",
        "src/util/libmesa_util.a",
        "src/c11/impl/libmesa_util_c11.a",
        "src/util/libmesa_util_simd.a",
        "src/util/blake3/libblake3.a",
    ]
    _run(["ninja", "-C", mesa_host, *host_archives], env=host_env)

    # Generate all 5 rotation shaders + run their host differential tests and SHA-256 gates.
    with tempfile.TemporaryDirectory(dir=work) as td:
        nm_kernel.stage(ROOT / "gpu/nativemetal", Path(td))
    print("[plugin-cross] PASS all 5 kernel rotation IR3 headers built and SHA-256 verified on Linux", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--stage-and-cross", action="store_true")
    mode.add_argument("--link-darwin", action="store_true")
    mode.add_argument("--build-kernel-shaders", action="store_true")
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--sdk", type=Path, default=None)
    ap.add_argument("--out-dir", type=Path, default=BUILD / "nm_a690_plugin")
    args = ap.parse_args()
    if args.stage_and_cross:
        if not args.sdk:
            ap.error("--stage-and-cross requires --sdk")
        stage_and_cross(args.work_dir, args.sdk)
    elif args.build_kernel_shaders:
        build_kernel_shaders(args.work_dir)
    else:
        link_darwin(args.work_dir, args.out_dir)


if __name__ == "__main__":
    main()
