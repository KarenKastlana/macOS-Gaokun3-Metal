#!/usr/bin/env python3
"""Offline Homebrew LLVM Hexagon v68 + HVX-128B builder & ELF verifier for libgaokun_htp_v68_skel.so."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
DSP_DIR = ROOT / "tools/cdsp-npu/dsp"
LLVM_BIN = Path("/opt/homebrew/opt/llvm/bin")
LD_LLD = Path("/opt/homebrew/bin/ld.lld")
SONAME = "libgaokun_htp_v68_skel.so"


def find_toolchain():
    clang = LLVM_BIN / "clang"
    readelf = LLVM_BIN / "llvm-readelf"
    objdump = LLVM_BIN / "llvm-objdump"
    nm = LLVM_BIN / "llvm-nm"
    lld = LD_LLD if LD_LLD.is_file() else Path(shutil.which("ld.lld") or "")
    for tool in (clang, readelf, objdump, nm, lld):
        if not tool.is_file():
            raise FileNotFoundError(f"missing Hexagon toolchain binary: {tool}")
    return clang, lld, readelf, objdump, nm


def build_and_verify(out_path: Path):
    clang, lld, readelf, objdump, nm = find_toolchain()
    out_path = out_path.resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        obj = Path(tmp) / "npu_v68_skel.o"
        subprocess.run(
            [
                str(clang),
                "--target=hexagon-unknown-elf",
                "-mv68", "-mhvx", "-mhvx-length=128b",
                "-O2", "-fPIC", "-ffreestanding", "-fno-builtin",
                "-fvisibility=hidden",
                "-Wall", "-Wextra", "-Werror", "-Wframe-larger-than=5120",
                "-I", str(DSP_DIR),
                "-c", str(DSP_DIR / "npu_v68_skel.c"),
                "-o", str(obj),
            ],
            check=True,
        )
        subprocess.run(
            [
                str(lld), "-shared", "-Bsymbolic", "--no-undefined",
                "--hash-style=sysv",
                f"-soname={SONAME}",
                str(obj), "-o", str(out_path),
            ],
            check=True,
        )

    hdr = subprocess.check_output([str(readelf), "-h", str(out_path)], text=True)
    if "DYN (Shared object file)" not in hdr or "Qualcomm Hexagon" not in hdr or "0x68" not in hdr:
        raise RuntimeError(f"unexpected Hexagon ELF header:\n{hdr}")

    dyn = subprocess.check_output([str(readelf), "-d", str(out_path)], text=True)
    if SONAME not in dyn:
        raise RuntimeError(f"missing DT_SONAME {SONAME} in dynamic table:\n{dyn}")
    if "(HASH)" not in dyn:
        raise RuntimeError(f"missing classic SysV DT_HASH required by fastrpc_shell_unsigned_3:\n{dyn}")
    if "(NEEDED)" in dyn:
        raise RuntimeError(f"unexpected DT_NEEDED entries in freestanding skel:\n{dyn}")

    undefs = subprocess.check_output([str(nm), "-u", str(out_path)], text=True).strip()
    if undefs:
        raise RuntimeError(f"unexpected undefined symbols:\n{undefs}")

    dynsym = subprocess.check_output([str(nm), "-D", "--defined-only", str(out_path)], text=True)
    required_exports = (
        "gaokun_htp_v68_skel_invoke",
        "gaokun_htp_v68_skel_invoke_qaic_version",
        "skel_handle_invoke",
        "skel_handle_invoke_qaic_version",
        "gk_npu_v68_abi_version",
        "gk_npu_v68_exec_graph",
    )
    for sym in required_exports:
        if sym not in dynsym:
            raise RuntimeError(f"missing required dynamic export {sym}:\n{dynsym}")

    dis = subprocess.check_output(
        [str(objdump), "-d", "--mcpu=hexagonv68", "--mattr=+hvxv68,+hvx-length128b", str(out_path)],
        text=True,
    )
    for insn in ("vrmpy", ".qf32", "vmemu", "c31:30", "memw_locked"):
        if insn not in dis:
            raise RuntimeError(f"missing expected Hexagon v68 instruction {insn}")

    digest = hashlib.sha256(out_path.read_bytes()).hexdigest()
    return {
        "path": str(out_path),
        "bytes": out_path.stat().st_size,
        "sha256": digest,
        "exports": list(required_exports),
        "vrmpy_count": dis.count("vrmpy"),
        "qf32_count": dis.count(".qf32"),
        "upcycle_count": dis.count("c31:30"),
    }


def main():
    ap = argparse.ArgumentParser(description="Build & verify freestanding Hexagon v68 FastRPC skel")
    ap.add_argument("-o", "--output", type=Path, required=True, help="Output .so path")
    args = ap.parse_args()
    info = build_and_verify(args.output)
    print(
        f"BUILT {info['path']} ({info['bytes']} B, sha256={info['sha256'][:16]}..., "
        f"vrmpy={info['vrmpy_count']}, qf32={info['qf32_count']}, upcycle={info['upcycle_count']}, 0 undefs)"
    )


if __name__ == "__main__":
    main()
