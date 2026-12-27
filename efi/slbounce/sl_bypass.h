// SPDX-License-Identifier: BSD-3-Clause
// Opt-in one-shot volatile UEFI variable bypass for dual-booting an EL1 OS
// (such as Windows 11) from the same UniXNU menu when Gaokun3SlBounce.efi is
// resident. The bypass is strictly scoped to a single StartImage() execution:
// hooks and Secure Launch allocations stay intact so returning to the menu
// (missing EFI file, diagnostic EFI app, or failed ExitBootServices) leaves
// SlBounce fully armed for subsequent macOS boots.
#ifndef GAOKUN3_SL_BYPASS_H
#define GAOKUN3_SL_BYPASS_H

#include "efi_min.h"
#include "sl_map.h"

// Vendor GUID 6a0c8280-2730-4c62-9a69-474b33534c01 for volatile boot-entry
// control variable "GaokunSlDisable" (non-zero first byte disables EL2 bounce).
static const EFI_GUID kGaokunSlVarGuid = {
    0x6a0c8280U, 0x2730U, 0x4c62U, {0x9a, 0x69, 0x47, 0x4b, 0x33, 0x53, 0x4c, 0x01}
};

typedef struct {
    UINTN bypass_depth;
} sl_bypass_state_t;

typedef EFI_STATUS (*sl_launch_fn)(void *ctx, EFI_HANDLE image_handle, UINTN map_key);

// Return true only when GaokunSlDisable is a volatile boot-services variable
// whose first byte is non-zero. Persistent (EFI_VARIABLE_NON_VOLATILE) values
// are refused so stale NVRAM state can never disable SlBounce across boots.
static inline bool sl_bypass_requested(const EFI_RUNTIME_SERVICES *rt) {
    if (!rt || !rt->GetVariable) {
        return false;
    }
    uint32_t attr = 0;
    uint8_t val[8] = {0};
    UINTN sz = sizeof(val);
    EFI_STATUS st = rt->GetVariable(u"GaokunSlDisable", &kGaokunSlVarGuid, &attr, &sz, val);
    if (EFI_ERROR(st) ||
        (attr & EFI_VARIABLE_NON_VOLATILE) != 0U ||
        (attr & EFI_VARIABLE_BOOTSERVICE_ACCESS) == 0U) {
        return false;
    }
    return sz >= 1 && sz <= sizeof(val) && val[0] != 0;
}

// Clear a volatile GaokunSlDisable variable if present, leaving any persistent
// variable untouched.
static inline void sl_clear_bypass(const EFI_RUNTIME_SERVICES *rt) {
    if (!rt || !rt->GetVariable || !rt->SetVariable) {
        return;
    }
    uint32_t attr = 0;
    uint8_t val[8] = {0};
    UINTN sz = sizeof(val);
    EFI_STATUS st = rt->GetVariable(u"GaokunSlDisable", &kGaokunSlVarGuid, &attr, &sz, val);
    if (!EFI_ERROR(st) && (attr & EFI_VARIABLE_NON_VOLATILE) == 0U) {
        (void)rt->SetVariable(u"GaokunSlDisable", &kGaokunSlVarGuid, 0, 0, NULL);
    }
}

// Atomically validate and consume a volatile GaokunSlDisable request. Refuses
// bypass if deletion fails so one variable write can never disable two boots.
static inline bool sl_consume_bypass(const EFI_RUNTIME_SERVICES *rt) {
    if (!rt || !rt->SetVariable || !sl_bypass_requested(rt)) {
        return false;
    }
    EFI_STATUS st = rt->SetVariable(u"GaokunSlDisable", &kGaokunSlVarGuid, 0, 0, NULL);
    return !EFI_ERROR(st);
}

static inline EFI_STATUS sl_hook_load_image(
    sl_bypass_state_t *state,
    const EFI_RUNTIME_SERVICES *rt,
    EFI_IMAGE_LOAD orig_load_image,
    uint8_t boot_policy,
    EFI_HANDLE parent_image,
    void *device_path,
    void *source_buffer,
    UINTN source_size,
    EFI_HANDLE *image_handle
) {
    EFI_STATUS status = orig_load_image(
        boot_policy, parent_image, device_path, source_buffer, source_size, image_handle
    );
    // If a top-level EFI boot entry failed to load (e.g. missing bootmgfw.efi),
    // clear any volatile GaokunSlDisable set before LoadImage so returning to
    // the menu cannot leak the opt-out into the next boot selection.
    if (state->bypass_depth == 0 && EFI_ERROR(status)) {
        sl_clear_bypass(rt);
    }
    return status;
}

static inline EFI_STATUS sl_hook_start_image(
    sl_bypass_state_t *state,
    const EFI_RUNTIME_SERVICES *rt,
    EFI_IMAGE_START orig_start_image,
    EFI_HANDLE image_handle,
    UINTN *exit_data_size,
    CHAR16 **exit_data
) {
    bool entered_bypass = false;
    if (state->bypass_depth == 0 && sl_consume_bypass(rt)) {
        entered_bypass = true;
        state->bypass_depth = 1;
    }
    EFI_STATUS status = orig_start_image(image_handle, exit_data_size, exit_data);
    if (entered_bypass) {
        state->bypass_depth = 0;
    }
    return status;
}

static inline EFI_STATUS sl_hook_get_memory_map(
    const sl_bypass_state_t *state,
    EFI_BOOT_SERVICES *bs,
    sl_map_t *map,
    EFI_GET_MEMORY_MAP orig_get_memory_map,
    UINTN *memory_map_size,
    EFI_MEMORY_DESCRIPTOR *memory_map,
    UINTN *map_key,
    UINTN *descriptor_size,
    uint32_t *descriptor_version
) {
    if (state->bypass_depth > 0) {
        return orig_get_memory_map(
            memory_map_size, memory_map, map_key, descriptor_size, descriptor_version
        );
    }
    EFI_STATUS status = orig_get_memory_map(
        memory_map_size, memory_map, map_key, descriptor_size, descriptor_version
    );
    map->bytes = 0;
    if (EFI_ERROR(status)) return status;
    if (!memory_map_size || !descriptor_size || !map_key ||
        !sl_snapshot(map, bs, memory_map, *memory_map_size, *descriptor_size, *map_key)) {
        return EFI_OUT_OF_RESOURCES;
    }
    return status;
}

static inline bool sl_bypass_active(const sl_bypass_state_t *state) {
    return state && state->bypass_depth > 0;
}

static inline EFI_STATUS sl_hook_exit_boot_services(
    const sl_bypass_state_t *state,
    const sl_map_t *map,
    EFI_EXIT_BOOT_SERVICES orig_exit_boot_services,
    sl_launch_fn launch_el2,
    void *launch_ctx,
    EFI_HANDLE image_handle,
    UINTN map_key
) {
    if (sl_bypass_active(state)) {
        return orig_exit_boot_services(image_handle, map_key);
    }
    if (!map->bytes || map->key != map_key) {
        return EFI_INVALID_PARAMETER;
    }
    return launch_el2(launch_ctx, image_handle, map_key);
}

#endif // GAOKUN3_SL_BYPASS_H
