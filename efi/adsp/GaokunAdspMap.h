// SPDX-License-Identifier: GPL-2.0-only
// sc8280xp.dtsi pil_adsp_mem. No guesses about unnamed holes or RAM.
#pragma once
#define GK_ADSP_BASE 0x86c00000u
#define GK_ADSP_SIZE 0x02000000u
static inline int gk_adsp_reserved(const void *map, UINTN bytes, UINTN stride)
{
    if (!map || ((UINTN)map & 7) || stride < sizeof(EFI_MEMORY_DESCRIPTOR) || stride > 1024 ||
        (stride & 7) || bytes % stride || !bytes || bytes / stride > 4096) return 0;
    const UINT64 last=(UINT64)GK_ADSP_BASE + GK_ADSP_SIZE;
    UINT64 coverage=0;
    // Firmware descriptors need not be sorted. Reject overlapping areas
    // (including a nested reservation), runtime regions and usable RAM.
    for (UINTN i=0; i<bytes; i+=stride) {
        const EFI_MEMORY_DESCRIPTOR *d=(const EFI_MEMORY_DESCRIPTOR *)((const UINT8 *)map+i);
        if (!d->NumberOfPages || (d->PhysicalStart & 4095) ||
            d->NumberOfPages>((~(UINT64)0-d->PhysicalStart)>>12)) return 0;
        const UINT64 end=d->PhysicalStart+(d->NumberOfPages<<12);
        if (end<=GK_ADSP_BASE || d->PhysicalStart>=last) continue;
        if (d->Type!=EfiReservedMemoryType || (d->Attribute & EFI_MEMORY_RUNTIME)) return 0;
        const UINT64 lo=d->PhysicalStart<GK_ADSP_BASE ? GK_ADSP_BASE : d->PhysicalStart;
        const UINT64 hi=end>last ? last : end;
        for (UINTN j=0; j<i; j+=stride) {
            const EFI_MEMORY_DESCRIPTOR *p=(const EFI_MEMORY_DESCRIPTOR *)((const UINT8 *)map+j);
            if (p->PhysicalStart<hi && p->PhysicalStart+(p->NumberOfPages<<12)>lo) return 0;
        }
        coverage+=hi-lo;
    }
    return coverage==GK_ADSP_SIZE;
}
