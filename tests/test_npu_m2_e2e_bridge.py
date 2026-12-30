#!/usr/bin/env python3
"""Offline ASan+UBSan+TSan full-stack Layers 1-4 E2E verification for gaokun_ane_npu_bridge."""
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

INCLUDES = [
    "-I", str(ROOT / "tools/cdsp-npu/ane"),
    "-I", str(ROOT / "tools/cdsp-npu/dsp"),
    "-I", str(ROOT / "tools/cdsp-npu/host"),
    "-I", str(ROOT / "tools/cdsp-npu/rpc"),
]

SOURCES = [
    str(ROOT / "tests/npu_m2_e2e_bridge_host.c"),
    str(ROOT / "tools/cdsp-npu/ane/gaokun_ane_npu_bridge.c"),
    str(ROOT / "tools/cdsp-npu/ane/gaokun_aned_core.c"),
    str(ROOT / "tools/cdsp-npu/host/gaokun_npu_runtime.c"),
    str(ROOT / "tools/cdsp-npu/host/gaokun_mil_frontend.c"),
    str(ROOT / "tools/cdsp-npu/host/gaokun_fastrpc_runner.c"),
    str(ROOT / "tools/cdsp-npu/host/gaokun_npu_builder.c"),
    str(ROOT / "tools/cdsp-npu/rpc/libgaokun_cdsprpc.c"),
    str(ROOT / "tools/cdsp-npu/rpc/gaokun_apps_std_vfs.c"),
    str(ROOT / "tools/cdsp-npu/dsp/npu_v68_skel.c"),
]


class TestNpuM2E2eBridgeOffline(unittest.TestCase):
    def test_c11_and_cpp17_four_layer_header_coexistence(self):
        orders = [
            ('#include "gaokun_ane_npu_bridge.h"\n', "bridge_first"),
            ('#include "libgaokun_cdsprpc.h"\n#include "gaokun_npu_runtime.h"\n#include "gaokun_ane_npu_bridge.h"\n',
             "rpc_rt_bridge"),
            ('#include "gaokun_npu_runtime.h"\n#include "gaokun_aned_core.h"\n#include "libgaokun_cdsprpc.h"\n#include "gaokun_ane_npu_bridge.h"\n',
             "rt_ane_rpc_bridge"),
        ]
        with tempfile.TemporaryDirectory() as td:
            for hdrs, tag in orders:
                c_src = Path(td) / f"coex_{tag}.c"
                cpp_src = Path(td) / f"coex_{tag}.cpp"
                body = hdrs + (
                    "int main(void) {\n"
                    "    gaokun_ane_npu_bridge_t b;\n"
                    "    gaokun_ane_cdsprpc_ctx_t c;\n"
                    "    return (int)(sizeof(b) == 0 || sizeof(c) == 0);\n"
                    "}\n"
                )
                c_src.write_text(body, encoding="utf-8")
                cpp_src.write_text(body, encoding="utf-8")
                subprocess.run(
                    ["clang", "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsyntax-only",
                     *INCLUDES, str(c_src)],
                    check=True,
                )
                subprocess.run(
                    ["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsyntax-only",
                     *INCLUDES, str(cpp_src)],
                    check=True,
                )

    def test_full_stack_asan_ubsan_e2e(self):
        with tempfile.TemporaryDirectory() as td:
            bin_path = Path(td) / "npu_m2_e2e_bridge_asan"
            subprocess.run(
                ["clang", "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                 "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                 "-DGK_CDSPRPC_NO_IOKIT=1", *INCLUDES, *SOURCES,
                 "-pthread", "-lm", "-o", str(bin_path)],
                check=True,
            )
            res = subprocess.run([str(bin_path)], capture_output=True, text=True, check=True)
            self.assertIn("PASS npu_m2_e2e_bridge_host", res.stdout)

    def test_full_stack_tsan_e2e(self):
        with tempfile.TemporaryDirectory() as td:
            bin_path = Path(td) / "npu_m2_e2e_bridge_tsan"
            subprocess.run(
                ["clang", "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                 "-fsanitize=thread", "-fno-omit-frame-pointer",
                 "-DGK_CDSPRPC_NO_IOKIT=1", *INCLUDES, *SOURCES,
                 "-pthread", "-lm", "-o", str(bin_path)],
                check=True,
            )
            res = subprocess.run([str(bin_path)], capture_output=True, text=True, check=True)
            self.assertIn("PASS npu_m2_e2e_bridge_host", res.stdout)

    def test_zero_daily_boot_args_change(self):
        res = subprocess.run(
            ["git", "-C", str(ROOT), "diff", "origin/rework", "--",
             "board/gaokun3/configs/rework-daily.args"],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(res.stdout, "")


if __name__ == "__main__":
    unittest.main()
