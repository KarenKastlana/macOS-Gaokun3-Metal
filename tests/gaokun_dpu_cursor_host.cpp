// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan+UBSan unit test suite for SC8280XP DPU 8.0 hardware cursor engine
// (GaokunDpuCursor.h) and CTL_FETCH_PIPE_ACTIVE coexistence with existing DPU clients.
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <map>
#include <vector>

#include "GaokunDpuCursor.h"
#include "GaokunDpuProbe.h"
#include "GaokunDsiProbe.h"
#include "GaokunDpuPacked.h"
#include "GaokunDpuUbwcRot.h"
#include "GaokunDpuPcc.h"

namespace cur = gaokun::dpu_cursor;

// Compile-time SSoT parity checks.
static_assert(cur::kMdss0Base == GaokunDpuProbe::kMdss0Base);
static_assert(cur::kDpu0Base == GaokunDpuProbe::kDpu0Base);
static_assert(cur::kCtl0Base == GaokunDpuProbe::kCtlBase);
static_assert(cur::kCtlFlushOff == GaokunDpuProbe::kCtlFlushRegOff);
static_assert(cur::kCtlFetchPipeOff == GaokunDpuProbe::kCtlFetchPipeOff);
static_assert(cur::kSlotPa[0] >=
              gaokun::dpu_ubwc_rot::fullUbwcBase(1U) + gaokun::ubwc4::kGaokunLandscapeLayout.totalBytes16K);
static_assert(cur::kSlotPa[0] >=
              gaokun::dpu_ubwc_rot::fullUbwcBase(1U) + gaokun::ubwc4::kGaokunPortraitLayout.totalBytes16K);
static_assert(cur::kSlotPa[0] >= gaokun::packed::plane(2U));
static_assert(cur::kSlotPa[1] + cur::kSlotBytes <= GaokunDsiProbe::kCarveoutEnd);
static_assert((cur::kAllowedFlushMask & gaokun::dpu_pcc::kCtlFlushDsppBit) == 0U);
static_assert((cur::kAllowedFlushMask & 0x3U) == 0U);
static_assert((cur::kAllowedFlushMask & (1U << 31)) == 0U);

struct FakeMdss {
    uint32_t hwVer = cur::kExpectedMdssVer;
    bool map(uint32_t, uint32_t) { return true; }
    uint32_t read(uint32_t off) const { return off == 0U ? hwVer : 0U; }
};

struct FakeDpu {
    std::map<uint32_t, uint32_t> regs;
    std::vector<std::pair<uint32_t, uint32_t>> writes;
    uint32_t deniedWrites = 0U;
    uint32_t barriers = 0U;
    bool enforceAllowlist = true;

    FakeDpu() { resetBoot(); }

    void resetBoot() {
        regs.clear();
        writes.clear();
        deniedWrites = 0U;
        barriers = 0U;

        regs[cur::kCtl0Base + cur::kCtlIntfActiveOff] = cur::kExpectedIntfActive;
        regs[cur::kCtl0Base + cur::kCtlDscActiveOff]  = cur::kExpectedDscActive;
        regs[cur::kCtl0Base + cur::kCtlFetchPipeOff]  = cur::kExpectedVigFetch;
        regs[cur::kCtl0Base + cur::kCtlLayer0Off]     = 0x01000001U;
        regs[cur::kCtl0Base + cur::kCtlLayer1Off]     = 0x01000008U;
        regs[cur::kCtl0Base + cur::kCtlLayerExt2Off[0]] = 0x00000000U;
        regs[cur::kCtl0Base + cur::kCtlLayerExt2Off[1]] = 0x00000000U;
        regs[cur::kCtl0Base + cur::kCtlFlushOff]      = 0U;

        // LM_0 left (BIT 31 = 0), LM_1 right (BIT 31 = 1), 800x2560 each.
        regs[cur::kLmBase[0] + cur::kLmOpModeOff]  = 0x00000002U;
        regs[cur::kLmBase[1] + cur::kLmOpModeOff]  = 0x80000002U;
        regs[cur::kLmBase[0] + cur::kLmOutSizeOff] = cur::kExpectedLmOutSize;
        regs[cur::kLmBase[1] + cur::kLmOutSizeOff] = cur::kExpectedLmOutSize;

        // VIG0 & VIG1 boot desktop scanout registers (for coexistence checks).
        constexpr uint32_t half = (2560U << 16) | 800U;
        for (unsigned i = 0U; i < 2U; ++i) {
            const uint32_t b = GaokunDpuProbe::kVigBase + i * GaokunDpuProbe::kSsppStride;
            regs[b + GaokunDpuProbe::kSsppSrc0AddrOff] = 0xc6200000U;
            regs[b + GaokunDpuProbe::kSsppSrcXyOff]    = i * 800U;
            regs[b + GaokunDpuProbe::kSsppSrcSizeOff]  = half;
            regs[b + GaokunDpuProbe::kSsppOutSizeOff]  = half;
            regs[b + GaokunDpuProbe::kSsppYStride0Off] = 1600U * 4U;
            regs[b + GaokunDpuProbe::kSsppSrcFmtOff]   = 0x000237ffU;
            regs[b + GaokunDpuProbe::kSsppUnpackOff]   = 0x03020001U;
            regs[b + GaokunDpuProbe::kSsppOpModeOff]   = 0x80000000U;
            regs[b + cur::kSsppFetchCfgOff]            = 0x00000087U;
            regs[b + cur::kSsppQosCtrlOff]             = 0x00000001U;
        }
        // INTF_1 & INTF_2 active scan state (for GaokunDpuProbe::survey).
        regs[GaokunDpuProbe::kIntf1Base + GaokunDpuProbe::kIntfStatusOff] = 1U;
        regs[GaokunDpuProbe::kIntf2Base + GaokunDpuProbe::kIntfStatusOff] = 1U;
        // DSPP_0 & DSPP_1 PCC OP (for GaokunDpuPcc coexistence).
        regs[gaokun::dpu_pcc::dsppPccBase(0U)] = 0U;
        regs[gaokun::dpu_pcc::dsppPccBase(1U)] = 0U;
    }

    bool map(uint32_t, uint32_t) { return true; }

    uint32_t read(uint32_t off) const {
        auto it = regs.find(off);
        return it == regs.end() ? 0U : it->second;
    }

    void write(uint32_t off, uint32_t val) {
        if (enforceAllowlist && !cur::cursorWriteAllowed(off, val)) {
            ++deniedWrites;
            return;
        }
        writes.push_back({off, val});
        if (off == cur::kCtl0Base + cur::kCtlFlushOff) {
            regs[off] |= val; // W1S hardware semantics
        } else {
            regs[off] = val;
        }
    }

    void barrier() { ++barriers; }
    void simulateVsyncLatch() { regs[cur::kCtl0Base + cur::kCtlFlushOff] = 0U; }
};

static uint32_t tagPixel(uint32_t x, uint32_t y, uint8_t alpha = 0xffU) {
    return (uint32_t(alpha) << 24) | ((y & 0xffU) << 16) | ((x & 0xffU) << 8) | (((x ^ y) & 0xffU));
}

static void testRotationAndPixelExactness() {
    // Non-square, non-multiple-of-16 glyph with padded stride.
    const uint32_t srcW = 53U, srcH = 37U;
    const uint64_t srcStride = 256U; // padded > 53*4=212
    std::vector<uint8_t> src(srcStride * srcH, 0U);
    for (uint32_t y = 0U; y < srcH; ++y) {
        for (uint32_t x = 0U; x < srcW; ++x) {
            const uint32_t px = tagPixel(x, y, 0x80U + ((x + y) & 0x7fU));
            memcpy(src.data() + y * srcStride + x * 4U, &px, 4U);
        }
    }

    std::vector<uint8_t> slot(cur::kSlotBytes, 0xaaU);
    uint32_t rotStride = 0U;
    const uint32_t gx = 7U, gy = 5U, gw = 29U, gh = 23U;
    assert(cur::rotate90CwBgra(slot.data(), slot.size(), rotStride,
                               src.data(), src.size(), srcStride,
                               srcW, srcH, gx, gy, gw, gh));
    assert(rotStride == cur::alignStride(gh));
    assert((rotStride & 63U) == 0U);

    // Check every rotated pixel (rx, ry) matches landscape (gx + ry, gy + gh - 1 - rx).
    for (uint32_t ry = 0U; ry < gw; ++ry) {
        for (uint32_t rx = 0U; rx < gh; ++rx) {
            uint32_t got = 0U;
            memcpy(&got, slot.data() + ry * rotStride + rx * 4U, 4U);
            const uint32_t sx = gx + ry;
            const uint32_t sy = gy + (gh - 1U - rx);
            uint32_t want = 0U;
            memcpy(&want, src.data() + sy * srcStride + sx * 4U, 4U);
            assert(got == want);
        }
    }

    // Verify max 512x512 exact fit inside 1 MiB slot.
    std::vector<uint32_t> big(512U * 512U, 0xff112233U);
    big[0] = 0xff010203U;                     // landscape top-left (0, 0)
    big[511] = 0xff040506U;                   // landscape top-right (511, 0)
    big[511U * 512U] = 0xff070809U;           // landscape bottom-left (0, 511)
    big[511U * 512U + 511U] = 0xff0a0b0cU;    // landscape bottom-right (511, 511)
    uint32_t bigStride = 0U;
    assert(cur::rotate90CwBgra(slot.data(), slot.size(), bigStride,
                               big.data(), big.size() * 4ULL, 512U * 4ULL,
                               512U, 512U, 0U, 0U, 512U, 512U));
    assert(bigStride == 2048U);
    auto rdRot = [&](uint32_t rx, uint32_t ry) {
        uint32_t v = 0U;
        memcpy(&v, slot.data() + ry * bigStride + rx * 4U, 4U);
        return v;
    };
    assert(rdRot(511U, 0U) == 0xff010203U);   // (0,0) -> (rx=511, ry=0)
    assert(rdRot(511U, 511U) == 0xff040506U); // (511,0) -> (rx=511, ry=511)
    assert(rdRot(0U, 0U) == 0xff070809U);     // (0,511) -> (rx=0, ry=0)
    assert(rdRot(0U, 511U) == 0xff0a0b0cU);   // (511,511) -> (rx=0, ry=511)
}

static void testScanGlyphAndTransparentHide() {
    const uint32_t w = 128U, h = 128U;
    std::vector<uint32_t> surf(w * h, 0x00ffffffU); // alpha=0 everywhere (invisible)
    cur::GlyphBounds gb{};
    assert(cur::scanGlyphAndHash(surf.data(), surf.size() * 4ULL, w * 4ULL, w, h, gb));
    assert(gb.empty());

    // Paint a sparse 23x31 glyph at (19, 41) including straight-alpha shadow pixels like 0x06555555.
    for (uint32_t y = 41U; y < 72U; ++y) {
        for (uint32_t x = 19U; x < 42U; ++x) {
            surf[y * w + x] = (x == 19U && y == 41U) ? 0x06555555U : tagPixel(x, y, 0x2aU);
        }
    }
    cur::GlyphBounds gb2{};
    assert(cur::scanGlyphAndHash(surf.data(), surf.size() * 4ULL, w * 4ULL, w, h, gb2));
    assert(!gb2.empty());
    assert(gb2.x == 19U && gb2.y == 41U && gb2.w == 23U && gb2.h == 31U);

    // Mutate one pixel in place -> hash must change.
    surf[50U * w + 25U] ^= 1U;
    cur::GlyphBounds gb3{};
    assert(cur::scanGlyphAndHash(surf.data(), surf.size() * 4ULL, w * 4ULL, w, h, gb3));
    assert(gb3.hash != gb2.hash);
}

static void testGeometryEdgesAndSeamReconstruction() {
    // 1. Top-left (0, 0) -> LM_1 / DMA3 only (portrait px in [1536, 1600), py in [0, 64)).
    auto t = cur::planLandscape(cur::kSlotPa[0], 256U, 0, 0, 0U, 0U, 64U, 64U);
    assert(!t.half[0].active && t.half[1].active);
    assert(t.half[1].outX == 736U && t.half[1].outY == 0U && t.half[1].w == 64U && t.half[1].h == 64U);
    assert(t.half[1].srcX == 0U && t.half[1].srcY == 0U);

    // 2. Bottom-left (0, 1536) -> LM_0 / DMA2 only (portrait px in [0, 64), py in [0, 64)).
    t = cur::planLandscape(cur::kSlotPa[0], 256U, 0, 1536, 0U, 0U, 64U, 64U);
    assert(t.half[0].active && !t.half[1].active);
    assert(t.half[0].outX == 0U && t.half[0].outY == 0U && t.half[0].w == 64U && t.half[0].h == 64U);
    assert(t.half[0].srcX == 0U && t.half[0].srcY == 0U);

    // 3. Negative top-left clip (-12, -8), 64x64 -> visible lx in [0, 52), ly in [0, 56).
    t = cur::planLandscape(cur::kSlotPa[0], 256U, -12, -8, 0U, 0U, 64U, 64U);
    assert(!t.half[0].active && t.half[1].active);
    assert(t.half[1].outX == 744U && t.half[1].outY == 0U && t.half[1].w == 56U && t.half[1].h == 52U);
    assert(t.half[1].srcX == 0U && t.half[1].srcY == 12U);

    // 4. Bottom-right clip (2540, 1580), 64x64 -> visible lx in [2540, 2560), ly in [1580, 1600).
    t = cur::planLandscape(cur::kSlotPa[0], 256U, 2540, 1580, 0U, 0U, 64U, 64U);
    assert(t.half[0].active && !t.half[1].active);
    assert(t.half[0].outX == 0U && t.half[0].outY == 2540U && t.half[0].w == 20U && t.half[0].h == 64U - 44U);
    assert(t.half[0].srcX == 44U && t.half[0].srcY == 0U);

    // 5. Completely off-screen at all 4 edges -> hidden, zero 0-size pipes.
    assert(!cur::planLandscape(cur::kSlotPa[0], 256U, -64, 100, 0U, 0U, 64U, 64U).visible());
    assert(!cur::planLandscape(cur::kSlotPa[0], 256U, 2560, 100, 0U, 0U, 64U, 64U).visible());
    assert(!cur::planLandscape(cur::kSlotPa[0], 256U, 100, -64, 0U, 0U, 64U, 64U).visible());
    assert(!cur::planLandscape(cur::kSlotPa[0], 256U, 100, 1600, 0U, 0U, 64U, 64U).visible());

    // 6. Full end-to-end pixel reconstruction across center seam ly=800 (px=800) with non-zero glyph offset & negative X clip!
    const uint32_t surfW = 80U, surfH = 80U;
    std::vector<uint32_t> surf(surfW * surfH, 0U);
    const uint32_t gx = 10U, gy = 12U, gw = 40U, gh = 50U;
    for (uint32_t y = gy; y < gy + gh; ++y) {
        for (uint32_t x = gx; x < gx + gw; ++x) {
            surf[y * surfW + x] = tagPixel(x, y, 0xffU);
        }
    }
    std::vector<uint8_t> slot(cur::kSlotBytes, 0U);
    uint32_t rotStride = 0U;
    assert(cur::rotate90CwBgra(slot.data(), slot.size(), rotStride,
                               surf.data(), surf.size() * 4ULL, surfW * 4ULL,
                               surfW, surfH, gx, gy, gw, gh));

    // Place surface at panelX = -15 (clips left of glyph!), panelY = 768 (glyph ly in [780, 830) crosses seam 800!).
    const int32_t panelX = -15, panelY = 768;
    t = cur::planLandscape(cur::kSlotPa[0], rotStride, panelX, panelY, gx, gy, gw, gh);
    assert(t.split());
    assert(t.half[0].w + t.half[1].w == gh);
    assert(t.half[0].outX + t.half[0].w == 800U && t.half[1].outX == 0U);

    // Simulate portrait dual-LM scanout into a 1600x2560 frame and check EVERY visible pixel against GaokunLandscape mapping.
    uint32_t hits = 0U;
    for (unsigned s = 0U; s < 2U; ++s) {
        const auto &h = t.half[s];
        assert(h.active && h.w > 0U && h.h > 0U);
        for (uint32_t dy = 0U; dy < h.h; ++dy) {
            for (uint32_t dx = 0U; dx < h.w; ++dx) {
                const uint32_t px = s * 800U + h.outX + dx;
                const uint32_t py = h.outY + dy;
                const uint32_t rx = h.srcX + dx;
                const uint32_t ry = h.srcY + dy;
                uint32_t scanned = 0U;
                memcpy(&scanned, slot.data() + ry * rotStride + rx * 4U, 4U);
                // Invert GaokunLandscape (px, py) = (1599 - ly, lx):
                const int32_t lx = int32_t(py);
                const int32_t ly = 1599 - int32_t(px);
                const uint32_t sx = uint32_t(lx - panelX);
                const uint32_t sy = uint32_t(ly - panelY);
                assert(scanned == surf[sy * surfW + sx]);
                ++hits;
            }
        }
    }
    // Visible lx in [0, 35) -> width 35; ly in [780, 830) -> height 50 -> 1750 pixels exact.
    assert(hits == 35U * 50U);
}

static void testAllowlistAndDpu8Registers() {
    // Allowlist rejections (DPU 12.0 regs, VIG0, DSPP, INTF, bad DMA addr, bad flush, bad LM_OP_MODE).
    assert(!cur::cursorWriteAllowed(cur::kCtl0Base + 0x12cU, 0x30004U)); // DPU12 CTL_PIPE_ACTIVE forbidden
    assert(!cur::cursorWriteAllowed(cur::kCtl0Base + 0x130U, 0x3U));     // DPU12 CTL_LAYER_ACTIVE forbidden
    assert(!cur::cursorWriteAllowed(GaokunDpuProbe::kVigBase + 0x14U, cur::kSlotPa[0])); // VIG0 forbidden
    assert(!cur::cursorWriteAllowed(gaokun::dpu_pcc::dsppPccBase(0U), 1U)); // DSPP forbidden
    assert(!cur::cursorWriteAllowed(GaokunDpuProbe::kIntf1Base, 1U)); // INTF forbidden
    assert(!cur::cursorWriteAllowed(cur::kCtl0Base + cur::kCtlFlushOff, 0x3U)); // VIG0/1 flush forbidden
    assert(!cur::cursorWriteAllowed(cur::kCtl0Base + cur::kCtlFlushOff, 1U << 29)); // DSPP flush forbidden
    assert(!cur::cursorWriteAllowed(cur::kCtl0Base + cur::kCtlFlushOff, 1U << 31)); // INTF flush forbidden
    assert(!cur::cursorWriteAllowed(cur::kCtl0Base + cur::kCtlFlushOff, 0U)); // zero flush forbidden
    assert(!cur::cursorWriteAllowed(cur::kCtl0Base + cur::kCtlFetchPipeOff, 0x00004U)); // clearing VIG0/1 forbidden
    assert(!cur::cursorWriteAllowed(cur::kCtl0Base + cur::kCtlFetchPipeOff, 0x30001U)); // enabling DMA0 forbidden
    assert(!cur::cursorWriteAllowed(cur::kPipeBase[0] + cur::kSsppSrc0AddrOff, 0xc6200000U)); // GOP/UBWC addr forbidden
    assert(!cur::cursorWriteAllowed(cur::kPipeBase[0] + cur::kSsppSrc0AddrOff, 0xc8400000U)); // past cursor slots forbidden
    assert(!cur::cursorWriteAllowed(cur::kPipeBase[0] + cur::kSsppSrcSizeOff, 0U)); // 0x0 size forbidden
    assert(!cur::cursorWriteAllowed(cur::kLmBase[0] + cur::kLmOpModeOff, cur::kLmSplitRightBit)); // LM_0 right bit forbidden
    assert(!cur::cursorWriteAllowed(cur::kLmBase[1] + cur::kLmOpModeOff, 0U)); // LM_1 clearing right bit forbidden
    assert(!cur::cursorWriteAllowed(cur::kLmBase[0] + cur::kLmBlendOpOff, 0x40000602U)); // DPU12 BIT(30) blend_op forbidden
    assert(!cur::cursorWriteAllowed(cur::kLmBase[0] + cur::kLmBlendConstOff, 0x03ff0000U)); // DPU12 10-bit alpha forbidden

    // Valid DPU 8.0 writes accepted.
    assert(cur::cursorWriteAllowed(cur::kPipeBase[0] + cur::kSsppSrc0AddrOff, cur::kSlotPa[0]));
    assert(cur::cursorWriteAllowed(cur::kPipeBase[1] + cur::kSsppSrc0AddrOff, cur::kSlotPa[1]));
    assert(cur::cursorWriteAllowed(cur::kLmBase[0] + cur::kLmBlendOpOff, cur::kBlendOpCoverage));
    assert(cur::cursorWriteAllowed(cur::kLmBase[0] + cur::kLmBlendConstOff, cur::kConstAlphaOpaque));
    assert(cur::cursorWriteAllowed(cur::kCtl0Base + cur::kCtlFlushOff, cur::kAllowedFlushMask));
}

static void testControllerLifecycleDoubleBufferAndCoexistence() {
    FakeMdss mdss;
    FakeDpu dpu;
    cur::ProbeSnapshot snap{};
    assert(cur::probeHardware(mdss, dpu, snap) && snap.capable);

    // Negative probe tests.
    mdss.hwVer = 0x90000000U;
    assert(!cur::probeHardware(mdss, dpu, snap));
    mdss.hwVer = cur::kExpectedMdssVer;
    dpu.regs[cur::kCtl0Base + cur::kCtlFetchPipeOff] = 0x30004U; // DMA2 already busy
    assert(!cur::probeHardware(mdss, dpu, snap));
    dpu.resetBoot();
    assert(cur::probeHardware(mdss, dpu, snap) && snap.capable);

    std::vector<uint8_t> slot0(cur::kSlotBytes, 0U), slot1(cur::kSlotBytes, 0U);
    volatile void *slots[2] = {slot0.data(), slot1.data()};

    cur::Controller ctrl{};
    ctrl.defaults = snap.defaults;

    std::vector<uint32_t> arrow(64U * 64U, 0U);
    for (uint32_t i = 0U; i < 32U; ++i) arrow[i * 64U + i] = 0xffffffffU;
    const int surfTokenA = 1;

    // 1. Show on LM_1 (top-left landscape (100, 100) -> px in [1468, 1500), LM_1 only).
    assert(ctrl.update(dpu, slots, &surfTokenA, arrow.data(), arrow.size() * 4ULL, 64U * 4ULL,
                       64U, 64U, 100, 100));
    assert(dpu.deniedWrites == 0U);
    assert(ctrl.shows == 1U && ctrl.rots == 1U && ctrl.moves == 0U && ctrl.queuedSlot == 0U);
    assert(dpu.read(cur::kCtl0Base + cur::kCtlFetchPipeOff) == (0x30000U | cur::kFetchBit[1]));
    assert((dpu.read(cur::kCtl0Base + cur::kCtlLayerExt2Off[1]) & cur::kCtlExt2Mask[1]) == (cur::kCtlExt2Val << 4));
    assert((dpu.read(cur::kCtl0Base + cur::kCtlLayerExt2Off[0]) & cur::kCtlExt2Mask[0]) == 0U);
    assert(dpu.read(cur::kLmBase[1] + cur::kLmBlendOpOff) == cur::kBlendOpCoverage);
    assert(dpu.read(cur::kLmBase[1] + cur::kLmBlendConstOff) == cur::kConstAlphaOpaque);
    assert((dpu.read(cur::kLmBase[1] + cur::kLmOpModeOff) & (cur::kLmSplitRightBit | cur::kLmColor3StageBit)) ==
           (cur::kLmSplitRightBit | cur::kLmColor3StageBit));
    assert(dpu.read(cur::kCtl0Base + cur::kCtlFlushOff) == cur::kStageFlush[1]);
    dpu.simulateVsyncLatch();

    // 2. Pure move within LM_1 -> ZERO re-rotation, ONLY DMA3 pipe flush bit (no LM/CTL flush!).
    dpu.writes.clear();
    assert(ctrl.update(dpu, slots, &surfTokenA, arrow.data(), arrow.size() * 4ULL, 64U * 4ULL,
                       64U, 64U, 200, 120));
    assert(ctrl.rots == 1U && ctrl.moves == 1U && ctrl.queuedSlot == 0U);
    assert(dpu.read(cur::kCtl0Base + cur::kCtlFlushOff) == cur::kPipeFlushBit[1]);
    assert(dpu.writes.size() <= 3U); // OUT_XY + CTL_FLUSH only!
    dpu.simulateVsyncLatch();

    // 3. Move across seam (panelY = 785 -> glyph ly [785, 817) crosses px=800 -> BOTH DMA2 & DMA3 active!).
    assert(ctrl.update(dpu, slots, &surfTokenA, arrow.data(), arrow.size() * 4ULL, 64U * 4ULL,
                       64U, 64U, 200, 785));
    assert(ctrl.splitHits == 1U && ctrl.rots == 1U);
    assert(dpu.read(cur::kCtl0Base + cur::kCtlFetchPipeOff) == 0x3000cU);
    assert(dpu.read(cur::kCtl0Base + cur::kCtlFlushOff) == (cur::kStageFlush[0] | cur::kPipeFlushBit[1]));
    dpu.simulateVsyncLatch();

    // 4. COEXISTENCE CHECK while BOTH DMA2 & DMA3 are active (CTL_FETCH_PIPE_ACTIVE == 0x3000c)!
    GaokunDpuProbe::Survey probeSurvey{};
    const char *probeRes = GaokunDpuProbe::survey(mdss, dpu, probeSurvey);
    assert(strcmp(probeRes, "ready") == 0 && probeSurvey.splitValid);
    gaokun::dpu_pcc::ProbeSnapshot pccSnap{};
    assert(gaokun::dpu_pcc::probeHardware(mdss, dpu, pccSnap) && pccSnap.topologyOk);
    assert(gaokun::dpu_pcc::Controller::topologyMatches(dpu));
    // Verify DMA0 (bit 0) or VIG2 (bit 18) is STILL strictly rejected!
    dpu.regs[cur::kCtl0Base + cur::kCtlFetchPipeOff] = 0x30001U;
    assert(!gaokun::dpu_pcc::Controller::topologyMatches(dpu));
    GaokunDpuProbe::Survey badSurvey{};
    (void)GaokunDpuProbe::survey(mdss, dpu, badSurvey);
    assert(!badSurvey.splitValid);
    dpu.regs[cur::kCtl0Base + cur::kCtlFetchPipeOff] = 0x3000cU;

    // 5. In-place glyph redraw into SAME surface pointer after VSync latched -> switches slot 0 -> slot 1!
    arrow[10U * 64U + 5U] = 0xff00ff00U;
    assert(ctrl.update(dpu, slots, &surfTokenA, arrow.data(), arrow.size() * 4ULL, 64U * 4ULL,
                       64U, 64U, 200, 785));
    assert(ctrl.rots == 2U && ctrl.scannedSlot == 0U && ctrl.queuedSlot == 1U);
    assert(dpu.read(cur::kPipeBase[0] + cur::kSsppSrc0AddrOff) == cur::kSlotPa[1]);
    assert(dpu.read(cur::kPipeBase[1] + cur::kSsppSrc0AddrOff) == cur::kSlotPa[1]);
    // CTL_FLUSH still pending (NOT latched yet!) -> another glyph change MUST stay on slot 1 (NEVER clobber scannedSlot 0)!
    arrow[10U * 64U + 6U] = 0xffff0000U;
    assert(ctrl.update(dpu, slots, &surfTokenA, arrow.data(), arrow.size() * 4ULL, 64U * 4ULL,
                       64U, 64U, 200, 785));
    assert(ctrl.rots == 3U && ctrl.scannedSlot == 0U && ctrl.queuedSlot == 1U);
    // Now simulate VSync latch -> next glyph change cleanly advances scannedSlot=1 and writes slot 0!
    dpu.simulateVsyncLatch();
    arrow[10U * 64U + 7U] = 0xff0000ffU;
    assert(ctrl.update(dpu, slots, &surfTokenA, arrow.data(), arrow.size() * 4ULL, 64U * 4ULL,
                       64U, 64U, 200, 785));
    assert(ctrl.rots == 4U && ctrl.scannedSlot == 1U && ctrl.queuedSlot == 0U);
    assert(dpu.read(cur::kPipeBase[0] + cur::kSsppSrc0AddrOff) == cur::kSlotPa[0]);
    dpu.simulateVsyncLatch();

    // 6. Hide -> cleanly detaches BOTH DMA2 & DMA3 and restores CTL/LM registers to boot state.
    assert(ctrl.hide(dpu));
    assert(ctrl.hides == 1U && !ctrl.current.visible());
    assert(dpu.read(cur::kCtl0Base + cur::kCtlFetchPipeOff) == 0x30000U);
    assert(dpu.read(cur::kCtl0Base + cur::kCtlLayerExt2Off[0]) == 0U);
    assert(dpu.read(cur::kCtl0Base + cur::kCtlLayerExt2Off[1]) == 0U);
    assert(dpu.read(cur::kLmBase[0] + cur::kLmBlendOpOff) == 0U);
    assert(dpu.read(cur::kLmBase[1] + cur::kLmBlendOpOff) == 0U);
    assert((dpu.read(cur::kLmBase[0] + cur::kLmOpModeOff) & cur::kLmColor3StageBit) == 0U);
    assert((dpu.read(cur::kLmBase[1] + cur::kLmOpModeOff) & cur::kLmColor3StageBit) == 0U);
    assert((dpu.read(cur::kLmBase[1] + cur::kLmOpModeOff) & cur::kLmSplitRightBit) != 0U);
    assert(dpu.read(cur::kCtl0Base + cur::kCtlFlushOff) == cur::kAllowedFlushMask);
    dpu.simulateVsyncLatch();

    // 7. Re-show same glyph after hide -> zero re-rotation, re-attaches cleanly.
    assert(ctrl.update(dpu, slots, &surfTokenA, arrow.data(), arrow.size() * 4ULL, 64U * 4ULL,
                       64U, 64U, 100, 1400));
    assert(ctrl.rots == 4U && ctrl.shows == 2U);
    assert(dpu.read(cur::kCtl0Base + cur::kCtlFetchPipeOff) == (0x30000U | cur::kFetchBit[0]));

    // 8. Runtime topology fault latch: corrupt CTL_INTF_ACTIVE -> refuses writes cleanly.
    dpu.writes.clear();
    dpu.regs[cur::kCtl0Base + cur::kCtlIntfActiveOff] = 0U;
    assert(!ctrl.update(dpu, slots, &surfTokenA, arrow.data(), arrow.size() * 4ULL, 64U * 4ULL,
                        64U, 64U, 150, 1400));
    assert(ctrl.faultLatched && ctrl.errs == 1U && ctrl.fallbacks == 1U && dpu.writes.empty());
    // Subsequent calls remain latched with zero MMIO writes.
    assert(!ctrl.update(dpu, slots, &surfTokenA, arrow.data(), arrow.size() * 4ULL, 64U * 4ULL,
                        64U, 64U, 160, 1400));
    assert(dpu.writes.empty() && dpu.deniedWrites == 0U);
}

static void testSwapClassifierAndLayer1Validation() {
    using SK = cur::SwapKind;

    // Legacy 1-layer mode / post-fault-latch (hwCursorEnabled = false):
    assert(cur::classifySwap(1U, 0U, 0U, true, false, false, false, false) == SK::Layer0Only);
    assert(cur::classifySwap(3U, 0U, 0U, true, true, false, false, false) == SK::Reject);
    assert(cur::classifySwap(2U, 0U, 0U, false, true, false, false, false) == SK::Reject);
    assert(!cur::swapIsBlank(cur::classifySwap(2U, 0U, 0U, false, true, false, false, false)));
    // CRITICAL (#806): post-fault-latch CursorOnlyHide (updated=2, disabled=2) MUST NOT become Blank!
    assert(cur::classifySwap(2U, 2U, 0U, false, false, false, false, false) == SK::Reject);
    assert(!cur::swapIsBlank(cur::classifySwap(2U, 2U, 0U, false, false, false, false, false)));
    assert(cur::classifySwap(0x80000002U, 0x80000002U, 0xff000000U, false, false, false, false, false) == SK::Reject);
    // Real Layer-0 blanks and background-only blanks still classify as Blank:
    assert(cur::classifySwap(1U, 1U, 0U, false, false, false, false, false) == SK::Blank);
    assert(cur::classifySwap(3U, 3U, 0U, false, false, false, false, false) == SK::Blank);
    assert(cur::classifySwap(0x80000001U, 0x80000001U, 0xff000000U, false, false, false, false, false) == SK::Blank);
    assert(cur::classifySwap(0x80000000U, 0x80000000U, 0xff000000U, false, false, false, false, false) == SK::Blank);

    // 2-layer HW cursor mode (hwCursorEnabled = true):
    assert(cur::classifySwap(1U, 0U, 0U, true, false, false, false, true) == SK::Layer0Only);
    assert(cur::classifySwap(3U, 0U, 0U, true, true, false, false, true) == SK::Layer0AndCursorShow);
    assert(cur::classifySwap(3U, 2U, 0U, true, false, false, false, true) == SK::Layer0AndCursorHide);
    assert(cur::classifySwap(2U, 0U, 0U, false, true, false, false, true) == SK::CursorOnlyShow);
    // CRITICAL: cursor-only hide (updated=2, disabled=2) MUST NOT classify as Blank!
    assert(cur::classifySwap(2U, 2U, 0U, false, false, false, false, true) == SK::CursorOnlyHide);
    assert(!cur::swapIsBlank(SK::CursorOnlyHide));
    assert(cur::swapIsCursorOnly(SK::CursorOnlyHide));
    assert(cur::classifySwap(1U, 1U, 0U, false, false, false, false, true) == SK::Blank);
    assert(cur::classifySwap(3U, 3U, 0U, false, false, false, false, true) == SK::Blank);
    assert(cur::classifySwap(3U, 1U, 0U, false, true, false, false, true) == SK::BlankAndCursorShow);
    // Background bit 31 with opaque black allowed; non-black rejected; layers 2/3 rejected.
    assert(cur::classifySwap(0x80000003U, 0x80000000U, 0xff000000U, true, true, false, false, true) == SK::Layer0AndCursorShow);
    assert(cur::classifySwap(0x80000003U, 0x80000000U, 0xff112233U, true, true, false, false, true) == SK::Reject);
    assert(cur::classifySwap(7U, 0U, 0U, true, true, true, false, true) == SK::Reject);
    // AppleParavirtDisplay / WindowServer null Layer-1 surface hide (updated bit 1, !hasSurf1):
    assert(cur::classifySwap(2U, 0U, 0U, false, false, false, false, true) == SK::CursorOnlyHide);
    assert(cur::classifySwap(3U, 0U, 0U, true, false, false, false, true) == SK::Layer0AndCursorHide);
    assert(cur::classifySwap(3U, 1U, 0U, false, false, false, false, true) == SK::Blank);
    // Surface pointer inconsistencies remain rejected:
    assert(cur::classifySwap(2U, 2U, 0U, false, true, false, false, true) == SK::Reject);
    assert(cur::classifySwap(1U, 0U, 0U, true, true, false, false, true) == SK::Reject);

    // Layer 1 surface & geometry validation (srcX, srcY, srcW, srcH, dstX, dstY, dstW, dstH).
    // 1. Fully clipped off-screen cursor (kern_SwapSetLayer zeroes r1s and r1d) -> accepted (hides).
    assert(cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, cur::kFourccBgra, 0,
                                       0, 0, 0, 0, -12, -8, 0, 0));
    // 2. Full 512x512 1:1 unscaled cursor -> accepted.
    assert(cur::validateLayer1Geometry(512, 512, 2048, 1048576, 1048576, cur::kFourccBgra, 0,
                                       0, 0, 512, 512, 100, 200, 512, 512));
    // 3. Edge-clipped 1:1 cursor (kern_SwapSetLayer clips left/top/right/bottom screen edges) -> accepted!
    assert(cur::validateLayer1Geometry(128, 128, 512, 65536, 65536, cur::kFourccBgra, 0,
                                       10, 0, 118, 128, 0, 20, 118, 128));
    assert(cur::validateLayer1Geometry(128, 128, 512, 65536, 65536, cur::kFourccBgra, 0,
                                       0, 16, 128, 112, 200, 0, 128, 112));
    assert(cur::validateLayer1Geometry(128, 128, 512, 65536, 65536, cur::kFourccBgra, 0,
                                       0, 0, 48, 60, 2512, 1540, 48, 60));
    // 4. Reject >512, non-BGRA, planar, scaled, out-of-bounds crop, negative extents, excessive stride.
    assert(!cur::validateLayer1Geometry(513, 64, 513 * 4, 513 * 4 * 64, 513 * 4 * 64, cur::kFourccBgra, 0,
                                        0, 0, 0, 0, 0, 0, 0, 0)); // >512
    assert(!cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, 0x52476841U, 0,
                                        0, 0, 64, 64, 0, 0, 64, 64)); // RGhA rejected
    assert(!cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, 0x26424741U, 1,
                                        0, 0, 64, 64, 0, 0, 64, 64)); // &BGA rejected
    assert(!cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, cur::kFourccBgra, 1,
                                        0, 0, 64, 64, 0, 0, 64, 64)); // planar rejected
    assert(!cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, cur::kFourccBgra, 0,
                                        0, 0, 64, 64, 0, 0, 128, 128)); // scaled rejected
    assert(!cur::validateLayer1Geometry(64, 64, 65536, 65536ULL * 64, 65536ULL * 64, cur::kFourccBgra, 0,
                                        0, 0, 64, 64, 0, 0, 64, 64)); // >32KiB stride
    assert(!cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, cur::kFourccBgra, 0,
                                        1, 0, 64, 64, 0, 0, 64, 64)); // srcX+srcW > surfW
    assert(!cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, cur::kFourccBgra, 0,
                                        0, 4, 64, 64, 0, 0, 64, 64)); // srcY+srcH > surfH
    assert(!cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, cur::kFourccBgra, 0,
                                        0, 0, 0, 0, 0, 0, -64, 64)); // negative dstW
    assert(!cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, cur::kFourccBgra, 0,
                                        0, 0, 0, 0, 0, 0, 64, -1)); // negative dstH
    assert(!cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, cur::kFourccBgra, 0,
                                        0, 0, 0, 0, 0, 0, 64, 64)); // srcW=0 with dstW!=0
    assert(!cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, cur::kFourccBgra, 0,
                                        0, 0, 32, 64, 0, 0, 64, 64)); // mismatched srcW/dstW
    assert(!cur::validateLayer1Geometry(64, 64, 256, 16384, 16384, cur::kFourccBgra, 0,
                                        1, 0, 0, 0, 0, 0, 0, 0)); // non-zero origin on zeroed rect

    // Batch 72a hard safety invariant: never let a small cursor-sized Layer-0 surface
    // fall through to gaokunLandscapeScaled() and blank the 2560x1600 desktop!
    assert(!cur::layer0RectSafeForCursorMode(128, 128, 128, 128, 2560, 1600, 0));
    assert(!cur::layer0RectSafeForCursorMode(512, 512, 512, 512, 2560, 1600, 0));
    assert(!cur::layer0RectSafeForCursorMode(640, 480, 640, 480, 2560, 1600, 0));
    // Legitimate full-screen 1x/2x and scaled/letterboxed desktop modes stay allowed:
    assert(cur::layer0RectSafeForCursorMode(2560, 1600, 2560, 1600, 2560, 1600, 1));
    assert(cur::layer0RectSafeForCursorMode(5120, 3200, 2560, 1600, 2560, 1600, 2));
    assert(cur::layer0RectSafeForCursorMode(1920, 1200, 2560, 1600, 2560, 1600, 0));
    assert(cur::layer0RectSafeForCursorMode(1920, 1080, 2560, 1440, 2560, 1600, 0));
}

static void testEdgeCroppedAndSameVblankCoalescing() {
    FakeDpu dpu;
    cur::Controller ctrl;
    std::vector<uint8_t> slot0(cur::kSlotBytes, 0U), slot1(cur::kSlotBytes, 0U);
    volatile void *slots[2] = {slot0.data(), slot1.data()};

    // 128x128 surface with opaque glyph in [4, 24) x [6, 36).
    std::vector<uint32_t> surf(128U * 128U, 0U);
    for (uint32_t y = 6U; y < 36U; ++y)
        for (uint32_t x = 4U; x < 24U; ++x)
            surf[y * 128U + x] = (0xffU << 24) | ((y & 0xffU) << 16) | ((x & 0xffU) << 8) | 0x5aU;
    int tok = 7;

    // 1. Edge-clipped cursor at left edge: surface (0,0) at panel (-10, 20),
    //    kern_SwapSetLayer passes r1s=(10,0,118,128), r1d=(0,20,118,128).
    assert(ctrl.updateCropped(dpu, slots, &tok, surf.data(), surf.size() * 4ULL, 128U * 4ULL,
                              128U, 128U, 10U, 0U, 118U, 128U, -10, 20, /*deferFlush=*/true));
    assert(ctrl.rots == 1U && ctrl.shows == 1U);
    // Deferred flush: DMA2/3 programmed, NO CTL_FLUSH written yet!
    assert(dpu.read(cur::kCtl0Base + cur::kCtlFlushOff) == 0U);
    assert(ctrl.pendingFlush == cur::kStageFlush[1]); // ly in [26, 56) -> px in [1544, 1574) -> LM_1 (DMA3)
    assert(!ctrl.current.half[0].active && ctrl.current.half[1].active);
    assert(ctrl.current.half[1].outX == 1544U - 800U && ctrl.current.half[1].outY == 0U);
    assert(ctrl.current.half[1].w == 30U && ctrl.current.half[1].h == 14U);
    assert(ctrl.current.half[1].srcX == 0U && ctrl.current.half[1].srcY == 6U);

    // Layer 0 takes pending cursor flush and coalesces into ONE single CTL_FLUSH = 0x3 | curMask!
    const uint32_t coalMask = ctrl.takePendingFlush();
    assert(coalMask == cur::kStageFlush[1] && ctrl.pendingFlush == 0U && ctrl.coalesced == 1U);
    // flushPending() is now a 0-MMIO no-op.
    dpu.writes.clear();
    assert(ctrl.flushPending(dpu));
    assert(dpu.writes.empty());

    // 2. Move along screen edge with same glyph -> zero re-rotation!
    dpu.writes.clear();
    assert(ctrl.updateCropped(dpu, slots, &tok, surf.data(), surf.size() * 4ULL, 128U * 4ULL,
                              128U, 128U, 0U, 0U, 128U, 128U, 100, 200, /*deferFlush=*/true));
    assert(ctrl.rots == 1U && ctrl.moves == 1U);
    assert(ctrl.pendingFlush == cur::kPipeFlushBit[1]);
    // CPU fallback path (Layer 0 did NOT call takePendingFlush): flushPending() flushes it!
    assert(ctrl.flushPending(dpu));
    assert(dpu.read(cur::kCtl0Base + cur::kCtlFlushOff) == cur::kPipeFlushBit[1]);
    assert(ctrl.pendingFlush == 0U && ctrl.coalesced == 1U);
    dpu.simulateVsyncLatch();

    // 3. Zeroed off-screen crop (cropW==0, cropH==0) with deferFlush=true stages hide cleanly
    //    and records cropZeros diagnostic counter.
    assert(ctrl.updateCropped(dpu, slots, &tok, surf.data(), surf.size() * 4ULL, 128U * 4ULL,
                              128U, 128U, 0U, 0U, 0U, 0U, -200, -200, /*deferFlush=*/true));
    assert(ctrl.hides == 1U && ctrl.cropZeros == 1U && !ctrl.current.visible());
    assert(ctrl.pendingFlush == cur::kStageFlush[1]);
    assert(dpu.read(cur::kCtl0Base + cur::kCtlFlushOff) == 0U);
    const uint32_t hideCoal = ctrl.takePendingFlush();
    assert(hideCoal == cur::kStageFlush[1] && ctrl.coalesced == 2U);

    // 4. All-transparent surface (alpha=0 everywhere) records emptyGlyphs and hides cleanly.
    std::vector<uint32_t> emptySurf(128U * 128U, 0x00123456U);
    int emptyTok = 8;
    assert(ctrl.updateCropped(dpu, slots, &emptyTok, emptySurf.data(), emptySurf.size() * 4ULL, 128U * 4ULL,
                              128U, 128U, 0U, 0U, 128U, 128U, 100, 200, /*deferFlush=*/false));
    assert(ctrl.emptyGlyphs == 1U && !ctrl.current.visible());
    assert(dpu.deniedWrites == 0U);
}

int main() {
    testRotationAndPixelExactness();
    testScanGlyphAndTransparentHide();
    testGeometryEdgesAndSeamReconstruction();
    testAllowlistAndDpu8Registers();
    testControllerLifecycleDoubleBufferAndCoexistence();
    testSwapClassifierAndLayer1Validation();
    testEdgeCroppedAndSameVblankCoalescing();
    printf("PASS gaokun_dpu_cursor_host\n");
    return 0;
}
