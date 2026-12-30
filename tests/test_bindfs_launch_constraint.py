#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline security and XNU patch tests for scoped read-only bindfs Launch Constraints."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "board/gaokun3/patches/xnu/scoped-bindfs-launch-constraint.patch"
DEVICE = ROOT / "tools/_lib/device.py"
XNU_FEED_ROOT_CANDIDATES = (
    ROOT / ".build/gaokun3/feeds/xnu-3199e8bc",
    ROOT.parents[1] / "gaokun3-macos/.build/gaokun3/feeds/xnu-3199e8bc",
)
XNU_PATCHLIST_CANDIDATES = (
    ROOT / ".build/gaokun3/gaokun3/macos-27.3-26C62/gaokun3_macos/xnu-patches.list",
    ROOT.parents[1] / "gaokun3-macos/.build/gaokun3/gaokun3/macos-27.3-26C62/gaokun3_macos/xnu-patches.list",
)


def _extract_added_c_from_patch() -> str:
    """Extract the exact C implementation added to bsd/kern/kern_exec.c by the patch."""
    lines = PATCH.read_text().splitlines()
    blocks: list[str] = []
    collecting = False
    for line in lines:
        if line.startswith("--- a/security/mac_process.c"):
            break
        if line.startswith("+static volatile int gaokun_bindfs_lc_sealed"):
            collecting = True
        if collecting:
            if line.startswith("+"):
                blocks.append(line[1:])
            elif line.startswith(" static int") or line.startswith("@@"):
                collecting = False
    code = "\n".join(blocks) + "\n"
    assert "gaokun_bindfs_lc_register" in code
    assert "gaokun_bindfs_lc_seal" in code
    assert "gaokun_bindfs_launch_constraint_match" in code
    assert "gaokun_bindfs_lc_sysctl" in code
    return code


class TestScopedBindfsLaunchConstraint(unittest.TestCase):
    def test_patch_wired_and_daily_args_untouched(self):
        self.assertTrue(PATCH.is_file())
        daily = (ROOT / "board/gaokun3/configs/rework-daily.args").read_text().strip()
        self.assertNotIn("no-lc", daily)
        self.assertNotIn("gk-di", daily)

        dev_text = DEVICE.read_text()
        self.assertIn('"scoped-bindfs-launch-constraint.patch"', dev_text)

        env = dict(os.environ)
        if not (ROOT / ".build/26C62/layout.json").is_file() and not env.get("GK3_APFS_LAYOUT"):
            env.setdefault("GK3_OS", "26C5035r")
        subprocess.run(
            [
                sys.executable, "-B", "-c",
                f"import sys; sys.path.insert(0, {str(ROOT / 'tools/_lib')!r}); "
                "import device\n"
                "for assertions in (False, True):\n"
                "    patches = device.xnu_base_patches(assertions=assertions)\n"
                "    assert 'scoped-bindfs-launch-constraint.patch' in patches\n",
            ],
            env=env,
            check=True,
        )

    def test_patch_applies_zero_fuzz_and_preserves_downstream_patches(self):
        patch_text = PATCH.read_text()
        self.assertIn("--- a/bsd/kern/kern_exec.c", patch_text)
        self.assertIn("--- a/security/mac_process.c", patch_text)
        self.assertIn("+\tgaokun_bindfs_lc_seal();", patch_text)
        self.assertIn("+\tif (gaokun_bindfs_launch_constraint_match(curp, imgp)) {", patch_text)
        self.assertNotIn("no-lc=1", patch_text)
        self.assertNotIn("MenuBarAgent", patch_text)

        feed_root = next((p for p in XNU_FEED_ROOT_CANDIDATES if (p / "bsd/kern/kern_exec.c").is_file()), None)
        plist_path = next((p for p in XNU_PATCHLIST_CANDIDATES if p.is_file()), None)
        if feed_root is None or plist_path is None:
            self.skipTest("26C62 XNU feed not staged locally")

        targets = ("bsd/kern/kern_exec.c", "security/mac_process.c")

        def extract_target_diffs(p: Path) -> str:
            txt = p.read_text(errors="replace")
            if not any(rel in txt for rel in targets):
                return ""
            out, keep = [], False
            for line in txt.splitlines(True):
                if line.startswith("diff --git "):
                    keep = any(rel in line for rel in targets)
                elif line.startswith("--- a/"):
                    keep = any(line.startswith(f"--- a/{rel}") for rel in targets)
                if keep:
                    out.append(line)
            return "".join(out)

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            for rel in targets:
                dst = t / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes((feed_root / rel).read_bytes())

            pre, post = [], []
            seen_scanout = False
            for pstr in plist_path.read_text().splitlines():
                p = Path(pstr)
                if p.name == "scanout.patch":
                    seen_scanout = True
                (post if seen_scanout else pre).append(p)

            for p in pre:
                sub = extract_target_diffs(p)
                if sub:
                    subprocess.run(
                        ["patch", "-p1", "--batch", "--no-backup-if-mismatch"],
                        input=sub, text=True, cwd=t, check=True, capture_output=True,
                    )

            # Zero-fuzz apply of scoped-bindfs-launch-constraint.patch across both files.
            subprocess.run(["git", "apply", "--check", str(PATCH)], cwd=t, check=True, capture_output=True, text=True)
            subprocess.run(
                ["patch", "-p1", "--fuzz=0", "--batch", "--no-backup-if-mismatch"],
                input=patch_text, text=True, cwd=t, check=True, capture_output=True,
            )

            # Every subsequent board patch touching kern_exec.c or mac_process.c must still apply cleanly.
            for p in post:
                sub = extract_target_diffs(p)
                if sub:
                    subprocess.run(
                        ["patch", "-p1", "--batch", "--no-backup-if-mismatch"],
                        input=sub, text=True, cwd=t, check=True, capture_output=True,
                    )

    def test_bindfs_lc_c_logic_under_asan_ubsan_and_tsan(self):
        """Compile the exact C code from scoped-bindfs-launch-constraint.patch under
        ASan+UBSan and TSan and exhaustively verify registration, sealing, and matching."""
        added_c = _extract_added_c_from_patch()
        harness = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define XNU_OWNER_DATA_MOUNT 1
#define XNU_TARGET_OS_OSX 1
#define MNT_RDONLY 0x00000001u
#define CTLTYPE_STRING 3
#define CTLFLAG_RD 0x80000000
#define CTLFLAG_LOCKED 0x00400000
#define OID_AUTO (-1)
#define NULLVP ((vnode_t)NULL)
#define OS_REASON_NULL NULL
#define IMGPF_SPAWN 0x00000010u
#define IMGPF_EXEC 0x00000100u
#define CS_VALID 0x00000001u
#define CS_SIGNED 0x20000000u
#define CS_LAUNCH_TYPE_NONE 0
#define CS_LAUNCH_TYPE_SYSTEM_SERVICE 1
#define CS_VALIDATION_CATEGORY_INVALID 0u
#define CS_VALIDATION_CATEGORY_PLATFORM 1u

typedef int pid_t;
typedef struct vfs_context *vfs_context_t;
typedef struct statfs_mock { char f_fstypename[16]; } statfs_mock_t;
typedef struct mount { statfs_mock_t sfs; uint32_t flags; } *mount_t;
enum vtype { VNON, VREG, VDIR, VLNK };
typedef struct vnode {
    mount_t mnt;
    enum vtype type;
    uint64_t fileid;
} *vnode_t;

struct cs_blob {
    int platform_binary;
    unsigned int validation_category;
    const char *identity;
};

struct proc {
    pid_t pid;
    pid_t orig_ppid;
    uint32_t csflags;
    struct cs_blob *blob;
};
typedef struct proc *proc_t;

struct _posix_spawnattr {
    uint8_t psa_launch_type;
};

struct image_params {
    vnode_t ip_vp;
    uint32_t ip_flags;
    int ip_mac_return;
    void *ip_cs_error;
    void *ip_px_sa;
};

struct vnode_attr {
    uint32_t wanted;
    uint32_t supported;
    uint64_t va_fileid;
};
#define VATTR_INIT(v) memset((v), 0, sizeof(*(v)))
#define VATTR_BIT_va_fileid 1u
#define VATTR_WANTED(v, f) ((v)->wanted |= VATTR_BIT_##f)
#define VATTR_IS_SUPPORTED(v, f) (((v)->supported & VATTR_BIT_##f) != 0)

struct sysctl_oid;
struct sysctl_req {
    void *newptr;
    char out[128];
    size_t out_len;
};
#define SYSCTL_HANDLER_ARGS (struct sysctl_oid *oidp, void *arg1, int arg2, struct sysctl_req *req)
#define SYSCTL_PROC(parent, nbr, name, kind, a1, a2, fn, fmt, desc) static int (*const _reg_##name) SYSCTL_HANDLER_ARGS = (fn);
static int SYSCTL_OUT(struct sysctl_req *req, const void *p, size_t n) {
    assert(n <= sizeof(req->out));
    memcpy(req->out, p, n);
    req->out_len = n;
    return 0;
}

static proc_t g_current_proc = NULL;
static int g_getattr_err = 0;
static bool g_getattr_unsupported = false;

static vfs_context_t vfs_context_current(void) { return (vfs_context_t)1; }
static mount_t vnode_mount(vnode_t vp) { return vp->mnt; }
static enum vtype vnode_vtype(vnode_t vp) { return vp->type; }
static uint32_t vfs_flags(mount_t m) { return m->flags; }
static statfs_mock_t *vfs_statfs(mount_t m) { return &m->sfs; }
static proc_t current_proc(void) { return g_current_proc; }
static pid_t proc_getpid(proc_t p) { return p->pid; }
static pid_t proc_original_ppid(proc_t p) { return p->orig_ppid; }
static uint32_t proc_getcsflags(proc_t p) { return p->csflags; }
static struct cs_blob *csproc_get_blob(proc_t p) { return p ? p->blob : NULL; }
static int csproc_get_platform_binary(proc_t p) { return (p && p->blob) ? p->blob->platform_binary : 0; }
static unsigned int csblob_get_validation_category(struct cs_blob *b) { return b->validation_category; }
static const char *csblob_get_identity(struct cs_blob *b) { return b->identity; }

static int vnode_getattr(vnode_t vp, struct vnode_attr *va, vfs_context_t ctx) {
    (void)ctx;
    if (g_getattr_err) return g_getattr_err;
    va->va_fileid = vp->fileid;
    va->supported = g_getattr_unsupported ? 0u : va->wanted;
    return 0;
}

/* Exact kernel code under test from scoped-bindfs-launch-constraint.patch */
""" + added_c + r"""

static void reset_lc(void) {
    gaokun_bindfs_lc_sealed = 0;
    gaokun_bindfs_lc_claimed = 0;
    gaokun_bindfs_lc_active = 0;
    gaokun_bindfs_lc_allowed = 0;
    gaokun_bindfs_lc_mount = NULL;
    gaokun_bindfs_lc_fileid = 0;
    memset(gaokun_bindfs_lc_identity, 0, sizeof(gaokun_bindfs_lc_identity));
    g_current_proc = NULL;
    g_getattr_err = 0;
    g_getattr_unsupported = false;
}

static void check_sysctl(const char *expected) {
    struct sysctl_req req;
    memset(&req, 0, sizeof(req));
    assert(_reg_gaokun_bindfs_lc(NULL, NULL, 0, &req) == 0);
    assert(req.out_len == strlen(expected) + 1);
    assert(strcmp(req.out, expected) == 0);
    req.newptr = (void *)1;
    assert(_reg_gaokun_bindfs_lc(NULL, NULL, 0, &req) == EPERM);
}

int main(void) {
    struct mount bind_ro = {{"bindfs"}, MNT_RDONLY};
    struct mount bind_rw = {{"bindfs"}, 0u};
    struct mount apfs_ro = {{"apfs"}, MNT_RDONLY};
    struct proc init_proc = { 1, 0, CS_VALID | CS_SIGNED, NULL };
    struct proc user_proc = { 501, 1, CS_VALID | CS_SIGNED, NULL };
    struct cs_blob xpcproxy_blob = { 1, CS_VALIDATION_CATEGORY_PLATFORM, "com.apple.xpc.proxy" };
    struct proc xpcproxy = { 314, 1, CS_VALID | CS_SIGNED, &xpcproxy_blob };
    struct cs_blob svc_blob = { 1, CS_VALIDATION_CATEGORY_PLATFORM, "com.apple.test.service" };
    struct proc child = { 409, 1, CS_VALID | CS_SIGNED, &svc_blob };
    struct _posix_spawnattr psa = { CS_LAUNCH_TYPE_SYSTEM_SERVICE };
    struct vnode target_vp = { &bind_ro, VREG, 0x51a7f00du };
    struct image_params imgp = { &target_vp, IMGPF_SPAWN, 0, OS_REASON_NULL, &psa };

    /* 1. Default unregistered boot: seal without register -> active=0, matcher ALWAYS false, post-seal register EPERM. */
    reset_lc();
    check_sysctl("GK3LC sealed=0 active=0 lc=0");
    gaokun_bindfs_lc_seal();
    check_sysctl("GK3LC sealed=1 active=0 lc=0");
    g_current_proc = &init_proc;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    assert(gaokun_bindfs_lc_register(&bind_ro, 0x51a7f00du, "com.apple.test.service") == EPERM);
    assert(gaokun_bindfs_lc_allowed_count() == 0);
    check_sysctl("GK3LC sealed=1 active=0 lc=0");

    /* 2. Registration fail-closed checks (failed registrations MUST NOT claim or activate the slot). */
    reset_lc();
    /* Null caller / non-PID-1 caller */
    g_current_proc = NULL;
    assert(gaokun_bindfs_lc_register(&bind_ro, 0x51a7f00du, "com.apple.test.service") == EPERM);
    g_current_proc = &user_proc;
    assert(gaokun_bindfs_lc_register(&bind_ro, 0x51a7f00du, "com.apple.test.service") == EPERM);
    g_current_proc = &init_proc;
    /* Invalid mount / fileid / identity / length >= 64 */
    assert(gaokun_bindfs_lc_register(NULL, 0x51a7f00du, "com.apple.test.service") == EINVAL);
    assert(gaokun_bindfs_lc_register(&bind_ro, 0u, "com.apple.test.service") == EINVAL);
    assert(gaokun_bindfs_lc_register(&bind_ro, 0x51a7f00du, NULL) == EINVAL);
    assert(gaokun_bindfs_lc_register(&bind_ro, 0x51a7f00du, "") == EINVAL);
    char long_id[65];
    memset(long_id, 'a', 64);
    long_id[64] = '\0';
    assert(gaokun_bindfs_lc_register(&bind_ro, 0x51a7f00du, long_id) == EINVAL);
    /* Non-RO bindfs and non-bindfs mounts MUST be refused */
    assert(gaokun_bindfs_lc_register(&bind_rw, 0x51a7f00du, "com.apple.test.service") == EPERM);
    assert(gaokun_bindfs_lc_register(&apfs_ro, 0x51a7f00du, "com.apple.test.service") == EPERM);
    check_sysctl("GK3LC sealed=0 active=0 lc=0");

    /* 3. Valid PID-1 registration succeeds once; double registration rejected (EEXIST); matcher stays false until sealed. */
    assert(gaokun_bindfs_lc_register(&bind_ro, 0x51a7f00du, "com.apple.test.service") == 0);
    assert(gaokun_bindfs_lc_register(&bind_ro, 0x99999999u, "com.apple.other") == EEXIST);
    check_sysctl("GK3LC sealed=0 active=1 lc=0");
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);

    /* Seal before /sbin/launchd: post-seal register rejected (EPERM). */
    gaokun_bindfs_lc_seal();
    assert(gaokun_bindfs_lc_register(&bind_ro, 0x99999999u, "com.apple.other") == EPERM);
    check_sysctl("GK3LC sealed=1 active=1 lc=0");

    /* 4. Positive matches: PID 1 launchd (IMGPF_SPAWN) and PID-1-spawned platform xpcproxy (IMGPF_EXEC). */
    g_current_proc = &init_proc;
    imgp.ip_flags = IMGPF_SPAWN;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == true);
    assert(gaokun_bindfs_lc_allowed_count() == 1);
    check_sysctl("GK3LC sealed=1 active=1 lc=1");

    g_current_proc = &xpcproxy;
    imgp.ip_flags = IMGPF_EXEC;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == true);
    assert(gaokun_bindfs_lc_allowed_count() == 2);
    check_sysctl("GK3LC sealed=1 active=1 lc=2");

    /* 5. Exhaustive negative xpcproxy checks. */
    imgp.ip_flags = IMGPF_SPAWN;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    imgp.ip_flags = IMGPF_EXEC;
    imgp.ip_px_sa = NULL;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    imgp.ip_px_sa = &psa;
    xpcproxy_blob.identity = "com.apple.loginwindow";
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    xpcproxy_blob.identity = NULL;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    xpcproxy_blob.identity = "com.apple.xpc.proxy";
    xpcproxy.csflags = CS_VALID;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    xpcproxy.csflags = CS_SIGNED;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    xpcproxy.csflags = CS_VALID | CS_SIGNED;
    xpcproxy_blob.platform_binary = 0;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    xpcproxy_blob.platform_binary = 1;
    xpcproxy_blob.validation_category = CS_VALIDATION_CATEGORY_INVALID;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    xpcproxy_blob.validation_category = CS_VALIDATION_CATEGORY_PLATFORM;
    xpcproxy.blob = NULL;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    xpcproxy.blob = &xpcproxy_blob;
    xpcproxy.orig_ppid = 501;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    xpcproxy.orig_ppid = 1;

    /* 6. Exhaustive negative direct-launchd, mount, fileid, and CS checks. */
    g_current_proc = &init_proc;
    imgp.ip_flags = IMGPF_SPAWN;

    assert(gaokun_bindfs_launch_constraint_match(NULL, &imgp) == false);
    assert(gaokun_bindfs_launch_constraint_match(&child, NULL) == false);
    imgp.ip_mac_return = EACCES;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    imgp.ip_mac_return = 0;
    imgp.ip_cs_error = (void *)1;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    imgp.ip_cs_error = OS_REASON_NULL;

    imgp.ip_vp = NULLVP;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    imgp.ip_vp = &target_vp;
    target_vp.type = VDIR;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    target_vp.type = VREG;
    target_vp.mnt = &apfs_ro;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    target_vp.mnt = &bind_ro;
    /* Remounted RW or non-bindfs mount reuse MUST fail closed */
    bind_ro.flags = 0u;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    bind_ro.flags = MNT_RDONLY;
    strcpy(bind_ro.sfs.f_fstypename, "apfs");
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    strcpy(bind_ro.sfs.f_fstypename, "bindfs");
    /* Fileid mismatch / getattr failure / unsupported fileid */
    target_vp.fileid = 0xdeadbeefu;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    target_vp.fileid = 0x51a7f00du;
    g_getattr_err = EIO;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    g_getattr_err = 0;
    g_getattr_unsupported = true;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    g_getattr_unsupported = false;

    /* Flags / caller / orig_ppid / launch_type checks */
    imgp.ip_flags = 0u;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    imgp.ip_flags = IMGPF_SPAWN;
    g_current_proc = NULL;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    g_current_proc = &user_proc;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    g_current_proc = &init_proc;
    child.orig_ppid = 501;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    child.orig_ppid = 1;
    imgp.ip_px_sa = NULL;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    imgp.ip_px_sa = &psa;
    psa.psa_launch_type = CS_LAUNCH_TYPE_NONE;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    psa.psa_launch_type = 3;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    psa.psa_launch_type = CS_LAUNCH_TYPE_SYSTEM_SERVICE;

    /* Target CS checks */
    child.blob = NULL;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    child.blob = &svc_blob;
    svc_blob.platform_binary = 0;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    svc_blob.platform_binary = 1;
    svc_blob.validation_category = CS_VALIDATION_CATEGORY_INVALID;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    svc_blob.validation_category = CS_VALIDATION_CATEGORY_PLATFORM;
    child.csflags = CS_VALID;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    child.csflags = CS_SIGNED;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    child.csflags = CS_VALID | CS_SIGNED;
    svc_blob.identity = "com.apple.Safari";
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    svc_blob.identity = NULL;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == false);
    svc_blob.identity = "com.apple.test.service";

    /* None of the negative checks incremented lc. */
    assert(gaokun_bindfs_lc_allowed_count() == 2);
    check_sysctl("GK3LC sealed=1 active=1 lc=2");

    /* Subsequent valid relaunch still succeeds. */
    g_current_proc = &xpcproxy;
    imgp.ip_flags = IMGPF_EXEC;
    assert(gaokun_bindfs_launch_constraint_match(&child, &imgp) == true);
    assert(gaokun_bindfs_lc_allowed_count() == 3);
    check_sysctl("GK3LC sealed=1 active=1 lc=3");

    puts("PASS scoped_bindfs_lc_c_host");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "bindfs_lc_host.c"
            src.write_text(harness)
            for label, san in (("asan_ubsan", "address,undefined"), ("tsan", "thread")):
                exe = Path(td) / f"bindfs_lc_host_{label}"
                subprocess.run(
                    [
                        "clang", "-std=c11", "-O1", "-g",
                        "-Wall", "-Wextra", "-Werror", "-Wconversion", "-Wsign-compare",
                        f"-fsanitize={san}", "-fno-sanitize-recover=all",
                        str(src), "-o", str(exe),
                    ],
                    check=True,
                )
                subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    unittest.main()
