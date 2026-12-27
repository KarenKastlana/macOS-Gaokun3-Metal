// SPDX-License-Identifier: BSD-3-Clause
// Structural test data only. No signed executable, firmware or platform calls.
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../efi/slbounce/sl_bypass.h"
#include "../efi/slbounce/sl_image.h"
#include "../efi/slbounce/sl_map.h"

enum { nt = 0x80, opt = nt + 24, table = opt + 240, cert = 0x600, size = cert + 24 };
static void put32(uint8_t *p, uint32_t value) {
    for (unsigned i = 0; i != 4; ++i) p[i] = (uint8_t)(value >> (8 * i));
}
static void image_test(void) {
    uint8_t data[size] = {0};
    put32(data, 0x5a4d);
    put32(data + 0x3c, nt);
    put32(data + nt, 0x4550);
    put32(data + nt + 4, 0x2aa64);
    put32(data + nt + 20, 240);
    put32(data + opt, 0x20b);
    put32(data + opt + 56, 0x3000);
    put32(data + opt + 60, 0x200);
    put32(data + opt + 68, 16);
    put32(data + opt + 108, 16);
    put32(data + opt + 144, cert);
    put32(data + opt + 148, size - cert);
    put32(data + cert, 21);
    put32(data + cert + 4, 0x20200);
    for (unsigned i = 0; i < 2; ++i) {
        uint8_t *sec = data + table + 40 * i;
        put32(sec + 8, 0x180);
        put32(sec + 12, 0x1000 * (i + 1));
        put32(sec + 16, 0x200);
        put32(sec + 20, 0x200 * (i + 1));
    }
    sl_image_t image;
    assert(sl_validate_image(data, size, &image));
    assert(image.sections == data + table && image.count == 2 && image.headers == 0x200);
    assert(image.cert_size == 24 && image.cert_offset == cert);
    assert(!sl_validate_image(data, SL_TCB_MAX_BYTES + 1, &image));
    for (unsigned n = 1; n < size; ++n) {
        uint8_t *short_file = malloc(n);
        assert(short_file);
        memcpy(short_file, data, n);
        assert(!sl_validate_image(short_file, n, &image));
        free(short_file);
    }
    const uint32_t bad[][2] = {
        {0, 0}, {0x3c, UINT32_MAX}, {nt + 4, 0x28664}, {nt + 4, 0xaa64},
        {nt + 4, 0x61aa64}, {nt + 20, 80}, {opt, 0x10b}, {opt + 68, 10},
        {opt + 56, 0x200001}, {opt + 56, 0x2180}, {opt + 60, table + 79},
        {opt + 108, 4}, {opt + 108, 17}, {opt + 144, 0x100}, {opt + 144, cert - 8},
        {opt + 144, 0xfffffffc}, {opt + 148, 20}, {opt + 148, 32},
        {cert, 8}, {cert, 25}, {cert, 16}, {cert + 4, 0x10200},
        {table + 8, UINT32_MAX}, {table + 12, 0}, {table + 16, UINT32_MAX},
        {table + 20, 4}, {table + 20, UINT32_MAX}, {table + 40 + 12, 0x11ff},
        {table + 40 + 20, 0x3ff}, {table + 40 + 12, 0x2e01}
    };
    for (unsigned i = 0; i < sizeof(bad) / sizeof(*bad); ++i) {
        uint8_t *field = data + bad[i][0];
        uint32_t old = rd32(field);
        put32(field, bad[i][1]);
        assert(!sl_validate_image(data, size, &image));
        put32(field, old);
    }
    put32(data + table + 40 + 16, 0);
    assert(sl_validate_image(data, size, &image)); // zero-filled section
    put32(data + table + 40 + 12, 0x1100);
    assert(!sl_validate_image(data, size, &image));
}

static void copy_mem(void *dst, const void *src, UINTN n) { memcpy(dst, src, n); }

static void map_test(void) {
    EFI_BOOT_SERVICES bs = {.CopyMem = copy_mem};
    EFI_MEMORY_DESCRIPTOR desc = {.PhysicalStart=0x1000, .NumberOfPages=2}, saved;
    sl_map_t map = {.data=(uint8_t *)&saved, .capacity=sizeof(saved)};
    assert(sl_snapshot(&map, &bs, &desc, sizeof(desc), sizeof(desc), 123));
    desc.NumberOfPages = 0;
    assert(saved.NumberOfPages == 2 && map.key == 123);
    uint64_t end;
    assert(sl_region_end(&saved, &end) && end == 0x3000);
    assert(sl_live_stack(0x1ff0, 0x2038, end) == 96); // x29 at SP+72 in a 96-byte frame
    assert(sl_live_stack(0x1fc0, 0x1ff0, 0x2000) == 64);
    assert(!sl_live_stack(0x1ff0, 0x2038, 0x2000));
    assert(!sl_live_stack(0x1ff0, 0x1fe0, end));
    assert(!sl_live_stack(0x1ff0, 0x1ff2, end));
    assert(!sl_live_stack(0x1000, 0x5000, 0x8000));
    assert(!sl_region_end(&desc, &end));
    desc.NumberOfPages = UINT64_MAX;
    assert(!sl_region_end(&desc, &end));
    assert(!sl_snapshot(&map, &bs, &desc, sizeof(desc) + 1, sizeof(desc), 124));
    assert(!map.bytes);
    assert(!sl_snapshot(&map, &bs, &desc, sizeof(desc), 0, 125));
    assert(!sl_snapshot(&map, &bs, &desc, sizeof(desc) - 1, sizeof(desc), 126));
}

#define MOCK_VOLATILE_ATTR   (EFI_VARIABLE_BOOTSERVICE_ACCESS | EFI_VARIABLE_RUNTIME_ACCESS)
#define MOCK_PERSISTENT_ATTR (EFI_VARIABLE_NON_VOLATILE | MOCK_VOLATILE_ATTR)
#define MOCK_EFI_DEVICE_ERROR ((EFI_STATUS)(0x8000000000000000ULL | 7ULL))
#define MOCK_EFI_ABORTED      ((EFI_STATUS)(0x8000000000000000ULL | 21ULL))

static bool mock_var_present;
static uint32_t mock_var_attr;
static uint8_t mock_var_data[16];
static UINTN mock_var_len;
static EFI_STATUS mock_set_var_status;
static unsigned mock_get_var_calls;
static unsigned mock_set_var_calls;

static void mock_var_set(uint32_t attr, const uint8_t *data, UINTN len) {
    assert(len <= sizeof(mock_var_data));
    mock_var_present = true;
    mock_var_attr = attr;
    mock_var_len = len;
    if (len) memcpy(mock_var_data, data, len);
    mock_set_var_status = EFI_SUCCESS;
}

static void mock_var_reset(void) {
    mock_var_present = false;
    mock_var_attr = 0;
    mock_var_len = 0;
    mock_set_var_status = EFI_SUCCESS;
}

static EFI_STATUS EFIAPI mock_get_variable(
    const CHAR16 *name, const EFI_GUID *guid, uint32_t *attr, UINTN *sz, void *data
) {
    static const CHAR16 expected[] = u"GaokunSlDisable";
    ++mock_get_var_calls;
    assert(attr != NULL && name != NULL && guid != NULL && sz != NULL && data != NULL);
    assert(memcmp(name, expected, sizeof(expected)) == 0);
    assert(memcmp(guid, &kGaokunSlVarGuid, sizeof(EFI_GUID)) == 0);
    if (!mock_var_present) return EFI_NOT_FOUND;
    *attr = mock_var_attr;
    if (*sz < mock_var_len) {
        *sz = mock_var_len;
        return EFI_BUFFER_TOO_SMALL;
    }
    *sz = mock_var_len;
    if (mock_var_len) memcpy(data, mock_var_data, mock_var_len);
    return EFI_SUCCESS;
}

static EFI_STATUS EFIAPI mock_set_variable(
    const CHAR16 *name, const EFI_GUID *guid, uint32_t attr, UINTN sz, void *data
) {
    static const CHAR16 expected[] = u"GaokunSlDisable";
    ++mock_set_var_calls;
    assert(name != NULL && guid != NULL);
    assert(memcmp(name, expected, sizeof(expected)) == 0);
    assert(memcmp(guid, &kGaokunSlVarGuid, sizeof(EFI_GUID)) == 0);
    if (EFI_ERROR(mock_set_var_status)) return mock_set_var_status;
    if (sz == 0) {
        assert(attr == 0 && data == NULL);
        if (!mock_var_present) return EFI_NOT_FOUND;
        mock_var_present = false;
        mock_var_attr = 0;
        mock_var_len = 0;
        return EFI_SUCCESS;
    }
    assert(data != NULL && sz <= sizeof(mock_var_data));
    mock_var_set(attr, (const uint8_t *)data, sz);
    return EFI_SUCCESS;
}

typedef struct {
    EFI_BOOT_SERVICES bs;
    EFI_RUNTIME_SERVICES rt;
    sl_bypass_state_t bypass;
    EFI_MEMORY_DESCRIPTOR saved_desc;
    sl_map_t map;
    EFI_STATUS next_load_status;
    UINTN next_map_key;
    EFI_STATUS ebs_results[4];
    unsigned ebs_idx;
    unsigned orig_gmm_calls;
    unsigned orig_ebs_calls;
    unsigned el2_launches;
    EFI_STATUS (*app_body)(void *ctx);
} mock_fw_t;

static mock_fw_t *g_fw;

static EFI_STATUS EFIAPI fw_orig_load_image(
    uint8_t boot_policy, EFI_HANDLE parent, void *dp, void *buf, UINTN sz, EFI_HANDLE *img
) {
    (void)boot_policy; (void)parent; (void)dp; (void)buf; (void)sz;
    if (EFI_ERROR(g_fw->next_load_status)) {
        *img = NULL;
        return g_fw->next_load_status;
    }
    *img = (EFI_HANDLE)(uintptr_t)0x1234;
    return EFI_SUCCESS;
}

static EFI_STATUS EFIAPI fw_orig_start_image(
    EFI_HANDLE img, UINTN *exit_sz, CHAR16 **exit_data
) {
    (void)img; (void)exit_sz; (void)exit_data;
    assert(g_fw->app_body != NULL);
    return g_fw->app_body(g_fw);
}

static EFI_STATUS EFIAPI fw_orig_get_memory_map(
    UINTN *sz, EFI_MEMORY_DESCRIPTOR *map, UINTN *key, UINTN *stride, uint32_t *ver
) {
    ++g_fw->orig_gmm_calls;
    if (!sz) return EFI_INVALID_PARAMETER;
    if (*sz < sizeof(EFI_MEMORY_DESCRIPTOR) || map == NULL) {
        *sz = sizeof(EFI_MEMORY_DESCRIPTOR);
        return EFI_BUFFER_TOO_SMALL;
    }
    *sz = sizeof(EFI_MEMORY_DESCRIPTOR);
    memset(map, 0, sizeof(*map));
    map->Type = EfiLoaderData;
    map->PhysicalStart = 0x10000;
    map->NumberOfPages = 4;
    *key = ++g_fw->next_map_key;
    *stride = sizeof(EFI_MEMORY_DESCRIPTOR);
    *ver = 1;
    return EFI_SUCCESS;
}

static EFI_STATUS EFIAPI fw_orig_exit_boot_services(EFI_HANDLE img, UINTN key) {
    (void)img; (void)key;
    ++g_fw->orig_ebs_calls;
    assert(g_fw->ebs_idx < 4);
    return g_fw->ebs_results[g_fw->ebs_idx++];
}

static EFI_STATUS fw_launch_el2(void *ctx, EFI_HANDLE img, UINTN key) {
    mock_fw_t *fw = (mock_fw_t *)ctx;
    EFI_STATUS st = fw_orig_exit_boot_services(img, key);
    if (EFI_ERROR(st)) return st;
    ++fw->el2_launches;
    return EFI_SUCCESS;
}

static void fw_init(mock_fw_t *fw) {
    memset(fw, 0, sizeof(*fw));
    fw->bs.CopyMem = copy_mem;
    fw->rt.GetVariable = mock_get_variable;
    fw->rt.SetVariable = mock_set_variable;
    fw->map.data = (uint8_t *)&fw->saved_desc;
    fw->map.capacity = sizeof(fw->saved_desc);
    fw->next_map_key = 100;
    g_fw = fw;
    mock_var_reset();
}

static EFI_STATUS fw_call_gmm(mock_fw_t *fw, EFI_MEMORY_DESCRIPTOR *out, UINTN *key) {
    UINTN sz = out ? sizeof(*out) : 0;
    UINTN stride = 0;
    uint32_t ver = 0;
    return sl_hook_get_memory_map(
        &fw->bypass, &fw->bs, &fw->map, fw_orig_get_memory_map,
        &sz, out, key, &stride, &ver
    );
}

static EFI_STATUS fw_call_ebs(mock_fw_t *fw, UINTN key) {
    return sl_hook_exit_boot_services(
        &fw->bypass, &fw->map, fw_orig_exit_boot_services, fw_launch_el2, fw,
        (EFI_HANDLE)(uintptr_t)0x1234, key
    );
}

static EFI_STATUS app_query_map_and_return(void *ctx) {
    mock_fw_t *fw = (mock_fw_t *)ctx;
    assert(fw->bypass.bypass_depth == 1 && !mock_var_present);
    UINTN key = 0;
    EFI_MEMORY_DESCRIPTOR desc;
    // First query size (EFI_BUFFER_TOO_SMALL), then read map, then return to menu.
    assert(fw_call_gmm(fw, NULL, &key) == EFI_BUFFER_TOO_SMALL);
    assert(fw_call_gmm(fw, &desc, &key) == EFI_SUCCESS);
    return EFI_SUCCESS;
}

static EFI_STATUS app_ebs_retry_succeed(void *ctx) {
    mock_fw_t *fw = (mock_fw_t *)ctx;
    assert(fw->bypass.bypass_depth == 1 && !mock_var_present);
    UINTN key1 = 0, key2 = 0;
    EFI_MEMORY_DESCRIPTOR desc;
    assert(fw_call_gmm(fw, &desc, &key1) == EFI_SUCCESS);
    assert(fw_call_ebs(fw, key1) == EFI_INVALID_PARAMETER);
    assert(fw->bypass.bypass_depth == 1 && fw->el2_launches == 0);
    assert(fw_call_gmm(fw, &desc, &key2) == EFI_SUCCESS && key2 != key1);
    assert(fw_call_ebs(fw, key2) == EFI_SUCCESS);
    assert(fw->el2_launches == 0);
    return EFI_SUCCESS;
}

static EFI_STATUS app_ebs_fail_and_return(void *ctx) {
    mock_fw_t *fw = (mock_fw_t *)ctx;
    assert(fw->bypass.bypass_depth == 1);
    UINTN key = 0;
    EFI_MEMORY_DESCRIPTOR desc;
    assert(fw_call_gmm(fw, &desc, &key) == EFI_SUCCESS);
    assert(fw_call_ebs(fw, key) == EFI_INVALID_PARAMETER);
    assert(fw->el2_launches == 0);
    return MOCK_EFI_ABORTED;
}

static EFI_STATUS app_nested_winload(void *ctx) {
    mock_fw_t *fw = (mock_fw_t *)ctx;
    assert(fw->bypass.bypass_depth == 1);
    return MOCK_EFI_ABORTED;
}

static EFI_STATUS app_bootmgfw_nested(void *ctx) {
    mock_fw_t *fw = (mock_fw_t *)ctx;
    assert(fw->bypass.bypass_depth == 1 && !mock_var_present);
    // Optional missing file inside bootmgfw.efi must not disturb active bypass.
    EFI_HANDLE h = NULL;
    fw->next_load_status = EFI_NOT_FOUND;
    assert(sl_hook_load_image(&fw->bypass, &fw->rt, fw_orig_load_image,
                              0, NULL, NULL, NULL, 0, &h) == EFI_NOT_FOUND);
    assert(fw->bypass.bypass_depth == 1);
    // Nested StartImage (winload.efi) returns without dropping outer bypass_depth.
    fw->app_body = app_nested_winload;
    assert(sl_hook_start_image(&fw->bypass, &fw->rt, fw_orig_start_image,
                               (EFI_HANDLE)(uintptr_t)0x5678, NULL, NULL) == MOCK_EFI_ABORTED);
    assert(fw->bypass.bypass_depth == 1);
    return EFI_SUCCESS;
}

static EFI_STATUS app_el2_efi_boot(void *ctx) {
    mock_fw_t *fw = (mock_fw_t *)ctx;
    assert(fw->bypass.bypass_depth == 0);
    UINTN key = 0;
    EFI_MEMORY_DESCRIPTOR desc;
    assert(fw_call_gmm(fw, &desc, &key) == EFI_SUCCESS);
    assert(fw_call_ebs(fw, key) == EFI_SUCCESS);
    return EFI_SUCCESS;
}

static void bypass_test(void) {
    const uint8_t one[1] = {1};
    const uint8_t zero[1] = {0};
    const uint8_t two[2] = {'0', '1'};
    const uint8_t nine[9] = {1, 0, 0, 0, 0, 0, 0, 0, 0};

    // 1. Variable validation: volatile accepted, persistent (NON_VOLATILE) rejected.
    EFI_RUNTIME_SERVICES rt = {.GetVariable = mock_get_variable, .SetVariable = mock_set_variable};
    EFI_RUNTIME_SERVICES rt_null = {0};
    assert(!sl_bypass_requested(NULL));
    assert(!sl_bypass_requested(&rt_null));

    mock_var_reset();
    assert(!sl_bypass_requested(&rt));

    mock_var_set(MOCK_VOLATILE_ATTR, zero, 1);
    assert(!sl_bypass_requested(&rt));

    // Same value {1}: volatile is accepted, persistent (EFI_VARIABLE_NON_VOLATILE) is refused.
    mock_var_set(MOCK_VOLATILE_ATTR, one, 1);
    assert(sl_bypass_requested(&rt));

    mock_var_set(MOCK_PERSISTENT_ATTR, one, 1);
    assert(!sl_bypass_requested(&rt));
    assert(!sl_consume_bypass(&rt));
    sl_clear_bypass(&rt);
    assert(mock_var_present); // Persistent NVRAM variable is never mutated.

    // Missing BOOTSERVICE_ACCESS attribute is also refused.
    mock_var_set(EFI_VARIABLE_RUNTIME_ACCESS, one, 1);
    assert(!sl_bypass_requested(&rt));

    // Multi-byte volatile values up to 8 bytes succeed; 0 or >8 bytes are refused.
    mock_var_set(MOCK_VOLATILE_ATTR, two, 2);
    assert(sl_bypass_requested(&rt));
    mock_var_set(MOCK_VOLATILE_ATTR, one, 0);
    assert(!sl_bypass_requested(&rt));
    mock_var_set(MOCK_VOLATILE_ATTR, nine, 9);
    assert(!sl_bypass_requested(&rt));

    // If SetVariable deletion fails during consume, refuse bypass so one write
    // cannot disable two boot attempts.
    mock_var_set(MOCK_VOLATILE_ATTR, one, 1);
    mock_set_var_status = MOCK_EFI_DEVICE_ERROR;
    assert(!sl_consume_bypass(&rt));
    assert(mock_var_present);

    // 2. Scenario A: missing Windows EFI file -> return to menu -> macOS AND EL2 EFI app.
    mock_fw_t fw;
    fw_init(&fw);
    mock_var_set(MOCK_VOLATILE_ATTR, one, 1);
    fw.next_load_status = EFI_NOT_FOUND;
    EFI_HANDLE img = NULL;
    assert(sl_hook_load_image(&fw.bypass, &fw.rt, fw_orig_load_image,
                              0, NULL, NULL, NULL, 0, &img) == EFI_NOT_FOUND);
    assert(!mock_var_present && fw.bypass.bypass_depth == 0);
    // macOS (DarwinBoot, no StartImage) gets full EL2 bounce.
    fw.ebs_results[0] = EFI_SUCCESS;
    UINTN key = 0;
    EFI_MEMORY_DESCRIPTOR desc;
    assert(fw_call_gmm(&fw, &desc, &key) == EFI_SUCCESS);
    assert(fw_call_ebs(&fw, key) == EFI_SUCCESS && fw.el2_launches == 1);

    // Subsequent EL2 EFI entry also sees cleared variable and bounces to EL2.
    fw_init(&fw);
    mock_var_set(MOCK_VOLATILE_ATTR, one, 1);
    fw.next_load_status = EFI_NOT_FOUND;
    assert(sl_hook_load_image(&fw.bypass, &fw.rt, fw_orig_load_image,
                              0, NULL, NULL, NULL, 0, &img) == EFI_NOT_FOUND);
    assert(!mock_var_present);
    fw.next_load_status = EFI_SUCCESS;
    fw.ebs_results[0] = EFI_SUCCESS;
    fw.app_body = app_el2_efi_boot;
    assert(sl_hook_load_image(&fw.bypass, &fw.rt, fw_orig_load_image,
                              0, NULL, NULL, NULL, 0, &img) == EFI_SUCCESS);
    assert(sl_hook_start_image(&fw.bypass, &fw.rt, fw_orig_start_image, img, NULL, NULL) == EFI_SUCCESS);
    assert(fw.el2_launches == 1);

    // Even if LoadImage was never reached (stale volatile variable still present),
    // macOS (no StartImage) still bounces to EL2.
    fw_init(&fw);
    mock_var_set(MOCK_VOLATILE_ATTR, one, 1);
    fw.ebs_results[0] = EFI_SUCCESS;
    assert(fw_call_gmm(&fw, &desc, &key) == EFI_SUCCESS);
    assert(fw_call_ebs(&fw, key) == EFI_SUCCESS && fw.el2_launches == 1);

    // Persistent GaokunSlDisable=1 must NOT bypass even a StartImage EFI entry.
    fw_init(&fw);
    mock_var_set(MOCK_PERSISTENT_ATTR, one, 1);
    fw.next_load_status = EFI_SUCCESS;
    fw.ebs_results[0] = EFI_SUCCESS;
    fw.app_body = app_el2_efi_boot;
    assert(sl_hook_load_image(&fw.bypass, &fw.rt, fw_orig_load_image,
                              0, NULL, NULL, NULL, 0, &img) == EFI_SUCCESS);
    assert(sl_hook_start_image(&fw.bypass, &fw.rt, fw_orig_start_image, img, NULL, NULL) == EFI_SUCCESS);
    assert(fw.el2_launches == 1 && mock_var_present);

    // 3. Scenario B: EFI test app queries GetMemoryMap and returns -> macOS still bounces.
    fw_init(&fw);
    mock_var_set(MOCK_VOLATILE_ATTR, one, 1);
    fw.next_load_status = EFI_SUCCESS;
    fw.app_body = app_query_map_and_return;
    assert(sl_hook_load_image(&fw.bypass, &fw.rt, fw_orig_load_image,
                              0, NULL, NULL, NULL, 0, &img) == EFI_SUCCESS);
    assert(sl_hook_start_image(&fw.bypass, &fw.rt, fw_orig_start_image, img, NULL, NULL) == EFI_SUCCESS);
    assert(fw.bypass.bypass_depth == 0 && !mock_var_present && fw.el2_launches == 0);
    // Back in menu, select macOS -> hooks and map buffer are still intact -> EL2 launch runs.
    fw.ebs_results[0] = EFI_SUCCESS;
    assert(fw_call_gmm(&fw, &desc, &key) == EFI_SUCCESS);
    assert(fw_call_ebs(&fw, key) == EFI_SUCCESS && fw.el2_launches == 1);

    // 4. Scenario C1: Bypassed Windows ExitBootServices fails, refreshes map, retries and succeeds in EL1.
    fw_init(&fw);
    mock_var_set(MOCK_VOLATILE_ATTR, one, 1);
    fw.next_load_status = EFI_SUCCESS;
    fw.ebs_results[0] = EFI_INVALID_PARAMETER;
    fw.ebs_results[1] = EFI_SUCCESS;
    fw.app_body = app_ebs_retry_succeed;
    assert(sl_hook_load_image(&fw.bypass, &fw.rt, fw_orig_load_image,
                              0, NULL, NULL, NULL, 0, &img) == EFI_SUCCESS);
    assert(sl_hook_start_image(&fw.bypass, &fw.rt, fw_orig_start_image, img, NULL, NULL) == EFI_SUCCESS);
    assert(fw.orig_ebs_calls == 2 && fw.el2_launches == 0 && fw.bypass.bypass_depth == 0);

    // 5. Scenario C2: Bypassed app fails ExitBootServices and returns to menu ->
    //    macOS fails first ExitBootServices, refreshes map, retries and bounces to EL2.
    fw_init(&fw);
    mock_var_set(MOCK_VOLATILE_ATTR, one, 1);
    fw.next_load_status = EFI_SUCCESS;
    fw.ebs_results[0] = EFI_INVALID_PARAMETER; // Bypassed app attempt
    fw.ebs_results[1] = EFI_INVALID_PARAMETER; // macOS first attempt (stale map)
    fw.ebs_results[2] = EFI_SUCCESS;           // macOS retry after fresh map
    fw.app_body = app_ebs_fail_and_return;
    assert(sl_hook_load_image(&fw.bypass, &fw.rt, fw_orig_load_image,
                              0, NULL, NULL, NULL, 0, &img) == EFI_SUCCESS);
    assert(sl_hook_start_image(&fw.bypass, &fw.rt, fw_orig_start_image, img, NULL, NULL) == MOCK_EFI_ABORTED);
    assert(fw.bypass.bypass_depth == 0 && fw.el2_launches == 0);
    // macOS attempt 1: fails ExitBootServices without launching EL2.
    UINTN key1 = 0, key2 = 0;
    assert(fw_call_gmm(&fw, &desc, &key1) == EFI_SUCCESS);
    assert(fw_call_ebs(&fw, key1) == EFI_INVALID_PARAMETER && fw.el2_launches == 0);
    // Wrong key rejected before firmware ExitBootServices.
    assert(fw_call_ebs(&fw, key1 + 99) == EFI_INVALID_PARAMETER && fw.orig_ebs_calls == 2);
    // macOS attempt 2: fresh map + retry succeeds and bounces to EL2.
    assert(fw_call_gmm(&fw, &desc, &key2) == EFI_SUCCESS && key2 != key1);
    assert(fw_call_ebs(&fw, key2) == EFI_SUCCESS && fw.el2_launches == 1);

    // 6. Scenario D: Nested StartImage / failed LoadImage inside bootmgfw.efi preserves outer bypass.
    fw_init(&fw);
    mock_var_set(MOCK_VOLATILE_ATTR, one, 1);
    fw.next_load_status = EFI_SUCCESS;
    fw.app_body = app_bootmgfw_nested;
    assert(sl_hook_load_image(&fw.bypass, &fw.rt, fw_orig_load_image,
                              0, NULL, NULL, NULL, 0, &img) == EFI_SUCCESS);
    assert(sl_hook_start_image(&fw.bypass, &fw.rt, fw_orig_start_image, img, NULL, NULL) == EFI_SUCCESS);
    assert(fw.bypass.bypass_depth == 0 && !mock_var_present);
}

int main(void) {
    image_test();
    map_test();
    bypass_test();
    puts("PASS slbounce PE ranges, certificates, map snapshots, live stack frames and scoped dual-boot bypass");
}
