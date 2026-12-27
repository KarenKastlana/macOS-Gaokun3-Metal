// SPDX-License-Identifier: GPL-2.0-only
#include <stdint.h>
#include <assert.h>
#include <stdio.h>
typedef uintptr_t UINTN;
typedef uint8_t UINT8;
typedef uint64_t UINT64;
enum {EfiReservedMemoryType = 0, EfiConventionalMemory = 7};
#define EFI_MEMORY_RUNTIME (UINT64_C(1)<<63)
typedef struct {
    uint32_t Type, pad;
    UINT64 PhysicalStart, VirtualStart, NumberOfPages, Attribute;
} EFI_MEMORY_DESCRIPTOR;
#include "../efi/adsp/GaokunAdspMap.h"
int main(void) {
    struct {EFI_MEMORY_DESCRIPTOR d; UINT64 tail;} map[3]={
        {{.PhysicalStart=GK_ADSP_BASE+0x1000, .NumberOfPages=(GK_ADSP_SIZE>>12)-1}, 0},
        {{.PhysicalStart=GK_ADSP_BASE-0x2000, .NumberOfPages=3}, 0},
        {{.PhysicalStart=GK_ADSP_BASE+GK_ADSP_SIZE, .NumberOfPages=400, .Type=EfiConventionalMemory}, 0},
    };
    const UINTN stride=sizeof(map[0]);
#define VALID() gk_adsp_reserved(map,sizeof(map),stride)
    assert(VALID());
    assert(!gk_adsp_reserved(map,sizeof(map)-1,stride));
    assert(!gk_adsp_reserved(map,sizeof(map),0));
    assert(!gk_adsp_reserved((UINT8 *)map+1,sizeof(map),stride));
    --map[1].d.NumberOfPages;
    assert(!VALID());
    map[1].d.NumberOfPages+=2;
    assert(!VALID());
    --map[1].d.NumberOfPages;
    map[1].d.Type=EfiConventionalMemory;
    assert(!VALID());
    map[1].d.Type=0;
    map[0].d.Attribute=EFI_MEMORY_RUNTIME;
    assert(!VALID());
    map[0].d.Attribute=0;
    assert(VALID());
    map[2].d.Type=0; map[2].d.PhysicalStart=GK_ADSP_BASE+0x2000;
    assert(!VALID());
    map[2].d.NumberOfPages=UINT64_MAX;
    assert(!VALID());
    puts("PASS ADSP reserved memory, gaps, aliases and malformed descriptors");
}
