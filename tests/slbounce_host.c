// SPDX-License-Identifier: BSD-3-Clause
// Structural test data only. No signed executable, firmware or platform calls.
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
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

int main(void) {
    image_test();
    map_test();
    puts("PASS slbounce PE ranges, certificates, map snapshots and live stack frames");
}
