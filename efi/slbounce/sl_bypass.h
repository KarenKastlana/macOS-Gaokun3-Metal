// SPDX-License-Identifier: BSD-3-Clause
// Opt-in volatile UEFI variable bypass for dual-booting an EL1 OS (such as
// Windows 11) from the same UniXNU menu when Gaokun3SlBounce.efi is resident.
#ifndef GAOKUN3_SL_BYPASS_H
#define GAOKUN3_SL_BYPASS_H

#include "efi_min.h"

// Vendor GUID 6a0c8280-2730-4c62-9a69-474b33534c01 for volatile boot-entry
// control variable "GaokunSlDisable" (non-zero first byte disables EL2 bounce).
static const EFI_GUID kGaokunSlVarGuid = {
    0x6a0c8280U, 0x2730U, 0x4c62U, {0x9a, 0x69, 0x47, 0x4b, 0x33, 0x53, 0x4c, 0x01}
};

static inline bool sl_bypass_requested(const EFI_RUNTIME_SERVICES *rt) {
    if (!rt || !rt->GetVariable) {
        return false;
    }
    uint8_t val[8] = {0};
    UINTN sz = sizeof(val);
    EFI_STATUS st = rt->GetVariable(u"GaokunSlDisable", &kGaokunSlVarGuid, NULL, &sz, val);
    return !EFI_ERROR(st) && sz >= 1 && sz <= sizeof(val) && val[0] != 0;
}

static inline void sl_unhook_boot_services(
    EFI_BOOT_SERVICES *bs,
    EFI_GET_MEMORY_MAP orig_get_memory_map,
    EFI_EXIT_BOOT_SERVICES orig_exit_boot_services,
    uint32_t orig_crc
) {
    if (!bs) {
        return;
    }
    bs->ExitBootServices = orig_exit_boot_services;
    bs->GetMemoryMap = orig_get_memory_map;
    bs->Hdr.CRC32 = 0;
    if (!bs->CalculateCrc32 ||
        EFI_ERROR(bs->CalculateCrc32(bs, bs->Hdr.HeaderSize, &bs->Hdr.CRC32))) {
        bs->Hdr.CRC32 = orig_crc;
    }
}

#endif // GAOKUN3_SL_BYPASS_H
