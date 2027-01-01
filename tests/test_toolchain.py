# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Tool selection tests. No SDK, source checkout, or actual package manager needed."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/_lib"))
import toolchain


class ToolchainSelection(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.bin = self.root / "path with space"
        env = patch.dict(os.environ, {"PATH": str(self.bin)}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def executable(self, path, body="exit 1"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
        return path

    def test_cdsp_uses_staged_objcopy(self):
        import cdsp
        staged = self.executable(self.root / "darwin-tools/llvm/bin/llvm-objcopy")
        os.environ["GK3_LLVM_BIN"] = str(staged.parent)
        with patch.object(cdsp, "run") as run:
            cdsp.objects(self.root, self.root, lambda *a: None, [], [], self.root)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], staged)
        self.assertIn("--remove-section=__DATA,__mod_init_func", run.call_args.args)

    def test_llvm_priority(self):
        path = self.executable(self.bin / "llvm-nm")
        generic = self.executable(self.root / "llvm" / "llvm-nm")
        project = self.executable(self.root / "custom llvm" / "llvm-nm")
        self.assertEqual(toolchain.llvm_tool("llvm-nm"), path)
        os.environ["LLVM_BIN"] = str(generic.parent)
        self.assertEqual(toolchain.llvm_tool("llvm-nm"), generic)
        os.environ["GK3_LLVM_BIN"] = str(project.parent)
        self.assertEqual(toolchain.llvm_tool("llvm-nm"), project)
        # Homebrew packages lld separately, so it may still come from PATH.
        linker = self.executable(self.bin / "lld-link")
        self.assertEqual(toolchain.llvm_tool("lld-link"), linker)

    def test_arm64e_archive(self):
        self.executable(self.bin / "llvm-readobj")
        header = """File: lib.a(test.o)
Magic: Magic64 (0xFEEDFACF)
CpuType: Arm64 (0x100000C)
CpuSubType: CPU_SUBTYPE_ARM64E (0x2)
FileType: Relocatable (0x1)
"""
        with patch.object(toolchain.subprocess, "check_output", return_value=header * 2) as headers:
            self.assertEqual(toolchain.verify_arm64e(self.root / "lib.a", 2), 2)
            for invalid in ("", header, header + header.replace("ARM64E", "ARM64_ALL"),
                            header + header.replace("Relocatable", "Executable")):
                headers.return_value = invalid
                with self.assertRaises(ValueError):
                    toolchain.verify_arm64e(self.root / "lib.a", 2)

    def test_brew_and_aliases(self):
        self.executable(self.bin / "brew", 'test "$1" = --prefix && echo "$PATH/$2"')
        self.executable(self.bin / "llvm/bin/llvm-ar")
        alias = self.bin / "llvm/bin/llvm-lib"
        alias.symlink_to("llvm-ar")
        linker = self.executable(self.bin / "lld/bin/lld-link")
        self.assertEqual(toolchain.llvm_tool("llvm-lib"), alias)
        self.assertEqual(toolchain.llvm_tool("lld-link"), linker)

    def test_missing(self):
        path = self.executable(self.bin / "llvm-nm")
        path.chmod(0o600)
        with self.assertRaisesRegex(FileNotFoundError, "llvm-nm"):
            toolchain.llvm_tool("llvm-nm")
        with self.assertRaisesRegex(FileNotFoundError, "libzstd.a"):
            toolchain.zstd_libdir()

    def test_bison_darwin_system_fallback_and_override(self):
        path = self.executable(self.bin / "bison", "echo bison 2.3")
        self.executable(self.bin / "brew", 'test "$1" = --prefix && echo "$PATH/prefix/$2"')
        brew = self.executable(self.bin / "prefix/bison/bin/bison", "echo bison 3.8.2")
        self.assertEqual(toolchain.bison_tool(), brew)
        self.executable(path, "echo bison 3.7")
        self.assertEqual(toolchain.bison_tool(), path)
        custom = self.executable(self.root / "custom tools/bison-3", "echo bison 3.8")
        os.environ["GK3_BISON"] = str(custom)
        self.assertEqual(toolchain.bison_tool(), custom)
        self.executable(custom, "echo bison 2.3")
        with self.assertRaisesRegex(ValueError, "GK3_BISON"):
            toolchain.bison_tool()

    @patch.object(toolchain.sys, "platform", "darwin")
    def test_mac_host_avoids_xnu_path(self):
        self.executable(self.bin / "clang++")
        self.executable(self.bin / "Xcode/clang")
        driver = self.bin / "Xcode/clang++"
        driver.symlink_to("clang")
        self.executable(self.bin / "xcrun",
                        'test "$*" = "--sdk macosx --find clang++" && echo "$PATH/Xcode/clang++"')
        self.assertEqual(toolchain.host_clangxx(), driver)
        self.assertEqual(toolchain.host_cxx_command(), ["xcrun", "--sdk", "macosx", "clang++"])
        driver.unlink()
        with self.assertRaisesRegex(FileNotFoundError, "clang"):
            toolchain.host_clangxx()

    @patch.object(toolchain.sys, "platform", "linux")
    def test_linux_host_uses_path(self):
        driver = self.executable(self.bin / "clang++")
        self.assertEqual(toolchain.host_clangxx(), driver)
        self.assertEqual(toolchain.host_cxx_command(), [str(driver)])

    def test_zstd_priority(self):
        brew = self.bin / "zstd/lib"
        pkg = self.bin / "pkg"
        for folder in (brew, pkg):
            folder.mkdir(parents=True)
            (folder / "libzstd.a").touch()
        self.executable(self.bin / "brew", 'test "$1" = --prefix && echo "$PATH/$2"')
        self.assertEqual(toolchain.zstd_libdir(), brew)
        self.executable(self.bin / "pkg-config",
                        'test "$*" = "--variable=libdir libzstd" && echo "$PATH/pkg"')
        self.assertEqual(toolchain.zstd_libdir(), pkg)
        os.environ["GK3_ZSTD_LIBDIR"] = str(brew)
        self.assertEqual(toolchain.zstd_libdir(), brew)
        (brew / "libzstd.a").unlink()
        with self.assertRaisesRegex(FileNotFoundError, "libzstd.a"):
            toolchain.zstd_libdir()


if __name__ == "__main__":
    unittest.main()
