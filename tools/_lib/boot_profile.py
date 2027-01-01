# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Shared defaults for Gaokun3 kernel readers outside GaokunBootArgs.h."""

import tomllib

# Only integer options read through PE_parse_boot_argn. Loader, userspace and
# firmware selectors must stay on the actual command line. No implicit
# security policy, hardware identity, recovery or passcode-reset switches.
DEFAULTS = (
    "offline-mobile-graphics-load=1 offline-legacy-register=1 offline-legacy-gop=1 "
    "offline-legacy-unit-scale=2 offline-legacy-pm=1 offline-legacy-validate=1 "
    "offline-legacy-transfer=1 offline-legacy-phase=4 gkcp=1 gkpf=1 "
    "apfs-boot-shim=1 gpu-prime-system=0 gaokun-nvme=9 ethernet=1 "
    "armcpu-self-ipi=1 armcpu-edge=1 gaokun-landscape=1 gaokun-touch=1 "
    "gpu-addon=1 fb-half=2 legacy-hw-color=1 gaokun-bl=1 gaokun-ec=1 "
    "gaokun-buttons=1 gaokun-cover=1 gaokun-pmap-slice=1 gkp=1 gw=1 "
    "gaokun-ec-info=1 gpu-ttbr=2 gk-live-cover=1"
)


def kernel_patch():
    # Use the same integer parser as an explicit argument. The second parse
    # only runs on a miss and never feeds the user-visible kern.bootargs.
    return f"""--- a/pexpert/gen/bootargs.c
+++ b/pexpert/gen/bootargs.c
@@ -194,5 +194,13 @@ PE_parse_boot_argn(
 \tvoid            *arg_ptr,
 \tint                     max_len)
 {{
-\treturn PE_parse_boot_argn_internal(PE_boot_args(), arg_string, arg_ptr, max_len, FALSE);
+\tstatic char gaokun_defaults[] = "{DEFAULTS}";
+\tchar *boot = PE_boot_args();
+\tif (PE_parse_boot_argn_internal(boot, arg_string, arg_ptr, max_len, FALSE)) {{
+\t\treturn TRUE;
+\t}}
+\tuint32_t profile = 0;
+\treturn PE_parse_boot_argn_internal(boot, "gk3", &profile, sizeof(profile), FALSE) &&
+\t       profile == 1 &&
+\t       PE_parse_boot_argn_internal(gaokun_defaults, arg_string, arg_ptr, max_len, FALSE);
 }}
"""


def compact_entry(menu, kernel):
    """Keep legacy kernels usable. Drop only the exact compiled-in defaults."""
    if DEFAULTS.encode() + b"\0" not in kernel:
        return menu
    text = menu.decode()
    entry, = tomllib.loads(text)["entry"]
    args = entry["args"]
    tokens = args.split()
    if "gk3=1" not in tokens:
        return menu
    defaults = set(DEFAULTS.split())
    short = " ".join(word for word in tokens if word not in defaults)
    field = f'args = "{args}"'
    if text.count(field) != 1:
        raise ValueError("expected one generated boot argument line")
    return text.replace(field, f'args = "{short}"').encode()
