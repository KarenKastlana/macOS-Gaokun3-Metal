// SPDX-License-Identifier: BSD-2-Clause-Patent
// ASan/UBSan host regression test for staged A690 MTLHeap color layout selection:
// verifies WindowServer backdrop usage 0x10005 and ShaderWrite 0x7 are excluded
// from UBWC 4.0 on both single-mip and multi-mip heap paths while 0x5 uses UBWC 4.0.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include "pm4_a740/ubwc_a740.h"

static std::atomic<uint32_t> gGkM9Flags{3u};

enum { NM_V2_OK = 0 };
struct NmV2LinearMipLayout {};

static inline BOOL nm_v2_cpu_accessible_storage(MTLStorageMode m) {
    return m == MTLStorageModeShared;
}
static inline BOOL nm_v2_shared_rt_ubwc_allowed(uint32_t) { return NO; }
static inline uint32_t nm_v2_is_bc_format(uint16_t) { return 0u; }
static inline BOOL nm_v2_tiled63_mips_enabled(uint32_t) { return NO; }
static inline int nm_v2_compute_tiled63_mip_layout(
    uint32_t, uint32_t, uint16_t, uint32_t, uint32_t, NmV2LinearMipLayout *) {
    return -1;
}

#include "heap_ubwc.inc"

static MTLTextureDescriptor *makeDesc(NSUInteger mips, MTLTextureUsage usage) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float width:512 height:512 mipmapped:(mips > 1)];
    d.mipmapLevelCount = mips;
    d.storageMode = MTLStorageModePrivate;
    d.allowGPUOptimizedContents = YES;
    d.usage = usage;
    return d;
}

int main() {
    @autoreleasepool {
        constexpr uint32_t a690 = 0x06090000u;
        constexpr uint16_t fmt = NM_FMT_RGBA16_FLOAT;

        gGkM9Flags.store(3u, std::memory_order_release);

        // 0x10005 (WindowServer backdrop: RenderTarget | ShaderRead | 0x10000): MUST NOT use UBWC on 1-mip or 3-mip
        assert(nm_v2_heap_color_layout_for_desc(makeDesc(1, (MTLTextureUsage)0x10005u), fmt, 1, 1, NO, 1, a690) != NM_LAYOUT_UBWC_4);
        assert(nm_v2_heap_color_layout_for_desc(makeDesc(3, (MTLTextureUsage)0x10005u), fmt, 1, 3, NO, 1, a690) != NM_LAYOUT_UBWC_4);

        // Control 0x5 (RenderTarget | ShaderRead): MUST use UBWC 4.0 on both 1-mip and 3-mip
        assert(nm_v2_heap_color_layout_for_desc(makeDesc(1, (MTLTextureUsage)0x5u), fmt, 1, 1, NO, 1, a690) == NM_LAYOUT_UBWC_4);
        assert(nm_v2_heap_color_layout_for_desc(makeDesc(3, (MTLTextureUsage)0x5u), fmt, 1, 3, NO, 1, a690) == NM_LAYOUT_UBWC_4);

        // Control 0x7 (RenderTarget | ShaderRead | ShaderWrite): MUST NOT use UBWC (no supports_uav_ubwc on A690)
        assert(nm_v2_heap_color_layout_for_desc(makeDesc(1, (MTLTextureUsage)0x7u), fmt, 1, 1, NO, 1, a690) != NM_LAYOUT_UBWC_4);
        assert(nm_v2_heap_color_layout_for_desc(makeDesc(3, (MTLTextureUsage)0x7u), fmt, 1, 3, NO, 1, a690) != NM_LAYOUT_UBWC_4);

        // With M9 UBWC disabled (gGkM9Flags=0), 0x5 falls back to non-UBWC
        gGkM9Flags.store(0u, std::memory_order_release);
        assert(nm_v2_heap_color_layout_for_desc(makeDesc(1, (MTLTextureUsage)0x5u), fmt, 1, 1, NO, 1, a690) != NM_LAYOUT_UBWC_4);
        assert(nm_v2_heap_color_layout_for_desc(makeDesc(3, (MTLTextureUsage)0x5u), fmt, 1, 3, NO, 1, a690) != NM_LAYOUT_UBWC_4);

        printf("[m9-heap-ubwc] PASS: A690 0x10005 & 0x7 excluded (1-mip & 3-mip), 0x5 UBWC4 enabled (ASan/UBSan)\n");
        return 0;
    }
}
