#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build the isolated ADSP test entry. Does not change an ESP, menu or EFI pair."""
from __future__ import annotations

import argparse
from hashlib import sha256
import os
from pathlib import Path
import shutil
import struct
import subprocess as sp
import tempfile
import tomllib

from build_efi import archive, efi_pair, git, source
from paths import BUILD, ROOT, SOURCES_LOCK, firmware_file, upstream_root


def stage(root, qeb):
    pins = efi_pair.pins()
    adsp = tomllib.loads(SOURCES_LOCK.read_text())["adsp"]
    pin = adsp["stephan-gh/qebspil"]
    repo = source("qebspil", pin, [qeb])
    archive(repo, pin["commit"], root, "src", "COPYING")
    gnu = adsp["ncroxon/gnu-efi"]
    gitlink = sp.check_output(git(repo, "rev-parse", pin["commit"]+":external/gnu-efi"), text=True).strip()
    if gnu["commit"] != gitlink:
        raise ValueError("gnu-efi does not match qebspil")
    headers = source("gnu-efi", gnu, [repo/"external/gnu-efi"])
    archive(headers, gnu["commit"], root, "inc")
    ux = pins["UniXNU/UniXNU"]
    unixnu = source("UniXNU", ux, [upstream_root()/"UniXNU-latest"])
    protocol = "package/UniXNUPkg/Include/Protocol/UniXNULoader.h"
    archive(unixnu, ux["commit"], root, protocol)
    (root/protocol).rename(root/"UniXNULoader.h")
    (root/"Uefi.h").write_text("#include <efi.h>\n")
    mu = pins["microsoft/mu_basecore"]
    edk = source("mu_basecore", mu, (BUILD/"gaokun3/feeds").glob("mu_basecore-*"))
    for suffix in ("elf_common.h", "elf32.h"):
        rel = "BaseTools/Source/C/GenFw/"+suffix
        archive(edk, mu["commit"], root, rel)
        (root/rel).rename(root/suffix)
    (root/"elf.h").write_text('#include "elf_common.h"\n#include "elf32.h"\n')
    (root/"string.h").write_text('#include <stddef.h>\nint strcmp(const char *, const char *);\n')
    # The authenticated firmware is already present in the selected EFI
    # image. Exclude only filesystem helpers and freeing of embedded data.
    fw = root/"src/fw.c"
    text = fw.read_text()
    fw.write_text(text[:text.index("static EFI_STATUS fw_read_file")] +
                  text[text.index("/* Used to upgrade"):text.index("void fw_free(")])
    pil = root/"src/pil.c"
    text = pil.read_text()
    pil.write_text(text[:text.index("void pil_free(")])


def build(firmware, qeb):
    expected = tomllib.loads(SOURCES_LOCK.read_text())["adsp"]["firmware"]
    if not firmware.is_file():
        raise SystemExit(f"Supply --firmware qcadsp8280.mbn from {expected['source']}")
    blob = firmware.read_bytes()
    if len(blob) != 12950508 or sha256(blob).hexdigest() != expected["sha256"]:
        raise ValueError("unexpected SC8280XP ADSP firmware")
    llvm = Path("/opt/homebrew/opt/llvm/bin/clang")
    cc = os.getenv("CLANG", str(llvm) if llvm.is_file() else "clang")
    ld = os.getenv("LLD_LINK", "lld-link")
    dest = BUILD/"efi/adsp"
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        obj = Path(tmp)
        stage(obj, qeb)
        (obj/"adsp.mbn").write_bytes(blob)
        (obj/"firmware.S").write_text(
            '.section .rdata,"dr"\n.p2align 12\n.globl gAdspFirmware\ngAdspFirmware:\n'
            '.incbin "adsp.mbn"\n.globl gAdspFirmwareEnd\ngAdspFirmwareEnd:\n')
        target = "--target=aarch64-unknown-windows"
        flags = [target, "-ffreestanding", "-fno-stack-protector", "-fno-stack-check",
                 "-mno-stack-arg-probe", "-fshort-wchar", "-fno-builtin", "-O2", "-std=gnu11",
                 "-ffunction-sections", "-fdata-sections", "-I.", "-Iinc", "-Iinc/aarch64",
                 "-Iinc/protocol", "-Isrc", "-Wall", "-Wextra", "-Werror", "-Wno-gnu-alignof-expression"]
        objects = []
        for name in ("scm", "external/cache", "event", "pil-types", "pil", "fw", "app"):
            src = ROOT/"efi/adsp/AdspTrial.c" if name == "app" else obj/f"src/{name}.c"
            objects.append(src.stem+".o")
            sp.run([cc, *flags, "-c", src, "-o", objects[-1]], check=True, cwd=obj)
        sp.run([cc, target, "-c", "firmware.S", "-o", "firmware.o"], check=True, cwd=obj)
        out = obj/"AdspTrial.efi"
        sp.run([ld, "/subsystem:efi_application", "/nodefaultlib", "/entry:AdspEntry",
                "/filealign:512", "/base:0", "/opt:ref", "/timestamp:0", "/out:"+out.name,
                *objects, "firmware.o"], check=True, cwd=obj)
        image = out.read_bytes()
        pe = struct.unpack_from("<I", image, 0x3c)[0]
        rva, size = struct.unpack_from("<II", image, pe+24+112+5*8)
        if efi_pair.subsystem(image) != 10 or not rva or not size or image.count(blob) != 1:
            raise ValueError("invalid ARM64 EFI application, relocation table or ADSP payload")
        out.replace(dest/out.name)
        shutil.copyfile(obj/"COPYING", dest/"COPYING")
        print(sha256(image).hexdigest(), dest/out.name)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--firmware", type=Path, default=firmware_file("qcadsp8280.mbn"))
    cli.add_argument("--qebspil", type=Path, default=upstream_root()/"qebspil")
    args = cli.parse_args()
    build(args.firmware, args.qebspil)
