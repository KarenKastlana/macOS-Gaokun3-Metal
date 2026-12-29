// SPDX-License-Identifier: BSD-2-Clause-Patent
// SC8280XP (DPU 8.0) dual-pipe DSPP_0 / DSPP_1 PCC v4 hardware color matrix
// encoder and controller for HUAWEI MateBook E Go (gaokun3).
//
// Hardware register map grounded in Linux torvalds/linux:
//   - drivers/gpu/drm/msm/disp/dpu1/catalog/dpu_8_0_sc8280xp.h:
//       mdp@0x0ae01000, CTL_0=0x15000 (len 0x204),
//       LM_0=0x44000 -> DSPP_0=0x54000 (len 0x1800),
//       LM_1=0x45000 -> DSPP_1=0x56000 (len 0x1800).
//   - drivers/gpu/drm/msm/disp/dpu1/dpu_hw_catalog.c (sdm845_dspp_sblk):
//       PCC v4.0 sub-block @ DSPP + 0x1700 (len 0x90, version 0x40000).
//   - drivers/gpu/drm/msm/disp/dpu1/dpu_hw_ctl.c (DPU core_major_ver >= 7):
//       CTL_DSPP_n_FLUSH(n) = 0x13c + 4*n, DPU_DSPP_PCC = BIT(4) (0x10),
//       CTL_FLUSH (0x018) DSPP_IDX = BIT(29) (W1S; orthogonal to VIG 0..1 & INTF 31).
//   - drivers/gpu/drm/msm/disp/dpu1/dpu_hw_dspp.c + UniXNU-caihong PadDpuColor:
//       PCC v4 uses 18-bit signed S3.15 coefficients (1.0 = 0x08000, -1.0 = 0x38000,
//       mask 0x3ffff) stored column-major across 34 x 32-bit registers:
//         +0x00 PCC_OP (BIT(0)=enable, 0=bypass)
//         +0x04/+0x08/+0x0C constant C_{R,G,B}
//         +0x10/+0x14/+0x18 R_in column (R_out, G_out, B_out)
//         +0x1C/+0x20/+0x24 G_in column (R_out, G_out, B_out)
//         +0x28/+0x2C/+0x30 B_in column (R_out, G_out, B_out)
//         +0x34..+0x84 quadratic/cubic polynomial terms (0 for linear/affine).
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

namespace gaokun::dpu_pcc {

constexpr uint32_t kMdss0Base = 0x0ae00000U;
constexpr uint32_t kMdss0Len  = 0x00001000U;
constexpr uint32_t kDpu0Base  = 0x0ae01000U;
constexpr uint32_t kDpu0PccLen = 0x00058000U; // Covers CTL_0 (0x15000) .. DSPP_1 (0x57800)

// CTL_0 (relative to kDpu0Base)
constexpr uint32_t kCtl0Base         = 0x15000U;
constexpr uint32_t kCtlLayer0Off     = 0x000U;
constexpr uint32_t kCtlLayer1Off     = 0x004U;
constexpr uint32_t kCtlFlushOff      = 0x018U;
constexpr uint32_t kCtlDscActiveOff  = 0x0e8U;
constexpr uint32_t kCtlIntfActiveOff = 0x0f4U;
constexpr uint32_t kCtlFetchPipeOff  = 0x0fcU;
constexpr uint32_t kCtlDsppFlushBase = 0x13cU; // CTL_DSPP_n_FLUSH(n) = 0x13c + 4*n

constexpr uint32_t kCtlFlushDsppBit  = 1U << 29; // DPU >= 7.0 DSPP_IDX
constexpr uint32_t kDsppFlushPccBit  = 1U << 4;  // DPU_DSPP_PCC

// Expected dual-VIG / dual-DSI DSC topology on gaokun3 (matches GaokunDpuProbe.h)
constexpr uint32_t kExpectedIntfActive = 0x6U;
constexpr uint32_t kExpectedDscActive  = 0x3U;
constexpr uint32_t kExpectedFetchPipe  = 0x30000U;

// SC8280XP DSPP_0 & DSPP_1 PCC v4 sub-blocks (relative to kDpu0Base)
constexpr unsigned kDsppCount   = 2U;
constexpr uint32_t kDsppBase    = 0x54000U;
constexpr uint32_t kDsppStride  = 0x02000U;
constexpr uint32_t kPccSubOff   = 0x01700U;
constexpr unsigned kPccRegCount = 34U; // PCC_OP + 11 polynomial terms * 3 channels
constexpr uint32_t kPccEnBit    = 1U;

constexpr uint32_t dsppPccBase(unsigned pipe) {
    return kDsppBase + pipe * kDsppStride + kPccSubOff;
}

constexpr uint32_t ctlDsppFlushReg(unsigned pipe) {
    return kCtl0Base + kCtlDsppFlushBase + pipe * 4U;
}

static_assert(dsppPccBase(0U) == 0x55700U);
static_assert(dsppPccBase(1U) == 0x57700U);
static_assert(dsppPccBase(kDsppCount - 1U) + kPccRegCount * 4U <= kDpu0PccLen);
static_assert(ctlDsppFlushReg(0U) == 0x1513cU && ctlDsppFlushReg(1U) == 0x15140U);

// Strict MMIO write allowlist: ONLY DSPP_0/1 PCC v4 registers, CTL_DSPP_0/1_FLUSH
// (PCC bit only), and CTL_0 FLUSH (DSPP bit 29 only). Zero SSPP/INTF/DSC/LM writes.
constexpr bool pccWriteAllowed(uint32_t offset, uint32_t value) {
    if ((offset & 3U) != 0U || offset >= kDpu0PccLen) return false;
    if (offset == kCtl0Base + kCtlFlushOff) return value == kCtlFlushDsppBit;
    if (offset == ctlDsppFlushReg(0U) || offset == ctlDsppFlushReg(1U))
        return value == kDsppFlushPccBit;
    for (unsigned i = 0U; i < kDsppCount; ++i) {
        const uint32_t base = dsppPccBase(i);
        if (offset >= base && offset < base + kPccRegCount * 4U) return true;
    }
    return false;
}

// Apple IOMobileFramebuffer Q32.32 fixed-point color matrix ABI (matches PadDpuColor.h)
struct Matrix {
    int64_t q[9];
};
static_assert(sizeof(Matrix) == 72U);

struct SwapMatrix {
    int64_t pre[3];
    Matrix transform;
    int64_t post[3];
};
static_assert(sizeof(SwapMatrix) == 120U);

struct AffineMatrix {
    Matrix m;
    int64_t offset[3];
};

constexpr int64_t kQ32One = 1LL << 32;
constexpr Matrix kUnityMatrix = {{kQ32One, 0, 0, 0, kQ32One, 0, 0, 0, kQ32One}};
constexpr AffineMatrix kUnityAffine = {kUnityMatrix, {0, 0, 0}};

// PCC v4.0 signed S3.15 representable range: [-4.0, +4.0 - 2^-15].
// Upper bound rejects values that would round to +4.0 (0x20000) and wrap to -4.0.
constexpr bool validCoeff(int64_t x) {
    return x >= -4LL * kQ32One && x <= 4LL * kQ32One - (1LL << 17);
}

inline bool validMatrix(const Matrix &m) {
    for (int64_t x : m.q) {
        if (!validCoeff(x)) return false;
    }
    return true;
}

inline bool validAffine(const AffineMatrix &a) {
    if (!validMatrix(a.m)) return false;
    for (int64_t c : a.offset) {
        if (!validCoeff(c)) return false;
    }
    return true;
}

inline bool isUnityAffine(const AffineMatrix &a) {
    for (unsigned i = 0U; i < 9U; ++i) {
        if (a.m.q[i] != kUnityMatrix.q[i]) return false;
    }
    for (unsigned i = 0U; i < 3U; ++i) {
        if (a.offset[i] != 0) return false;
    }
    return true;
}

inline bool hasOffDiagOrOffset(const AffineMatrix &a) {
    for (unsigned r = 0U; r < 3U; ++r) {
        if (a.offset[r] != 0) return true;
        for (unsigned c = 0U; c < 3U; ++c) {
            if (r != c && a.m.q[3U * r + c] != 0) return true;
        }
    }
    return false;
}

// Convert validated Q32.32 value to 18-bit two's-complement S3.15 (0x08000 = +1.0,
// 0x38000 = -1.0) using unsigned shifts only (zero UB on negative inputs).
inline uint32_t encodeS315(int64_t x) {
    if (x >= 0) {
        const uint64_t q = (static_cast<uint64_t>(x) + (1ULL << 16)) >> 17;
        return static_cast<uint32_t>(q) & 0x3ffffU;
    }
    const uint64_t mag = 0ULL - static_cast<uint64_t>(x);
    const uint64_t q = (mag + (1ULL << 16)) >> 17;
    return static_cast<uint32_t>(0U - static_cast<uint32_t>(q)) & 0x3ffffU;
}

// Fold Apple SwapMatrix y = M * (x + pre) + post into y = M * x + (M * pre + post).
// Inputs are bounded to [-4.0, +4.0), so Q27 intermediate products stay well inside
// signed 64-bit without needing 128-bit runtime helpers.
inline bool swapToAffine(const SwapMatrix &s, AffineMatrix &out) {
    if (!validMatrix(s.transform)) return false;
    for (unsigned i = 0U; i < 3U; ++i) {
        if (!validCoeff(s.pre[i]) || !validCoeff(s.post[i])) return false;
    }
    out.m = s.transform;
    for (unsigned i = 0U; i < 3U; ++i) {
        int64_t acc = 0;
        for (unsigned k = 0U; k < 3U; ++k) {
            const int64_t a = s.transform.q[3U * i + k];
            const int64_t b = s.pre[k];
            const int64_t a27 = (a >= 0) ? ((a + 16) / 32) : -((-a + 16) / 32);
            const int64_t b27 = (b >= 0) ? ((b + 16) / 32) : -((-b + 16) / 32);
            acc += a27 * b27; // |a27| <= 2^29, |b27| <= 2^29 -> |3 * a27 * b27| <= 3*2^58
        }
        const int64_t prod = (acc >= 0)
            ? static_cast<int64_t>((static_cast<uint64_t>(acc) + (1ULL << 21)) >> 22)
            : -static_cast<int64_t>((static_cast<uint64_t>(-acc) + (1ULL << 21)) >> 22);
        out.offset[i] = prod + s.post[i];
    }
    return validAffine(out);
}

// Encode affine color transform into the 34-register PCC v4 column-major block.
// regs[0] = PCC_OP (1 if non-unity, 0 if unity bypass);
// regs[1..3]   = C_{R,G,B} (+0x04..+0x0c);
// regs[4..6]   = R_in col  (+0x10..+0x18: m[0][0], m[1][0], m[2][0]);
// regs[7..9]   = G_in col  (+0x1c..+0x24: m[0][1], m[1][1], m[2][1]);
// regs[10..12] = B_in col  (+0x28..+0x30: m[0][2], m[1][2], m[2][2]);
// regs[13..33] = 0 (higher-order polynomial terms).
inline void encodePccRegs(const AffineMatrix &a, uint32_t (&regs)[kPccRegCount]) {
    memset(regs, 0, sizeof(regs));
    if (isUnityAffine(a)) {
        regs[0] = 0U;
        regs[4] = encodeS315(kQ32One);
        regs[8] = encodeS315(kQ32One);
        regs[12] = encodeS315(kQ32One);
        return;
    }
    regs[0] = kPccEnBit;
    for (unsigned c = 0U; c < 3U; ++c) {
        regs[1U + c] = encodeS315(a.offset[c]);
        regs[4U + c] = encodeS315(a.m.q[3U * c + 0U]);
        regs[7U + c] = encodeS315(a.m.q[3U * c + 1U]);
        regs[10U + c] = encodeS315(a.m.q[3U * c + 2U]);
    }
}

struct ProbeSnapshot {
    bool valid = false;
    bool topologyOk = false;
    uint32_t mdssHwVer = 0U;
    uint32_t ctlIntfActive = 0U;
    uint32_t ctlDscActive = 0U;
    uint32_t ctlFetchPipe = 0U;
    uint32_t ctlLayer[2]{};
    uint32_t ctlFlush = 0U;
    uint32_t ctlDsppFlush[4]{};
    uint32_t dsppPccOp[kDsppCount]{};
    uint32_t dsppPccDiag[kDsppCount][3]{}; // R_R, G_G, B_B at +0x10, +0x20, +0x30
};

template <typename MdssBus, typename DpuBus>
inline bool probeHardware(const MdssBus &mdss, const DpuBus &dpu, ProbeSnapshot &out) {
    out = {};
    const uint32_t hw = mdss.read(0U);
    if (!hw || hw == UINT32_MAX) return false;
    out.mdssHwVer = hw;
    out.ctlIntfActive = dpu.read(kCtl0Base + kCtlIntfActiveOff);
    out.ctlDscActive  = dpu.read(kCtl0Base + kCtlDscActiveOff);
    out.ctlFetchPipe  = dpu.read(kCtl0Base + kCtlFetchPipeOff);
    out.ctlLayer[0]   = dpu.read(kCtl0Base + kCtlLayer0Off);
    out.ctlLayer[1]   = dpu.read(kCtl0Base + kCtlLayer1Off);
    out.ctlFlush      = dpu.read(kCtl0Base + kCtlFlushOff);
    for (unsigned i = 0U; i < 4U; ++i)
        out.ctlDsppFlush[i] = dpu.read(ctlDsppFlushReg(i));
    bool pccReadable = true;
    for (unsigned i = 0U; i < kDsppCount; ++i) {
        const uint32_t b = dsppPccBase(i);
        out.dsppPccOp[i] = dpu.read(b);
        out.dsppPccDiag[i][0] = dpu.read(b + 0x10U);
        out.dsppPccDiag[i][1] = dpu.read(b + 0x20U);
        out.dsppPccDiag[i][2] = dpu.read(b + 0x30U);
        if (out.dsppPccOp[i] == UINT32_MAX) pccReadable = false;
    }
    out.valid = true;
    out.topologyOk = pccReadable &&
                     out.ctlIntfActive == kExpectedIntfActive &&
                     out.ctlDscActive == kExpectedDscActive &&
                     out.ctlFetchPipe == kExpectedFetchPipe;
    return out.topologyOk;
}

enum class ApplyStatus : uint8_t {
    Ok = 0,
    NoOp,
    BadArgument,
    Unsupported,
    NotReady,
    Timeout,
    ReadbackError,
    FaultLatched,
};

// Stateful single-lock PCC v4 controller (owns UEFI register snapshot + dedup cache).
struct Controller {
    static constexpr unsigned kFlushTimeoutMs = 55U;
    static constexpr unsigned kMaxConsecutiveFaults = 2U;

    bool saved = false;
    bool active = false;
    bool dirty = false;
    bool faultLatched = false;
    bool lastBit29Resident = false;
    unsigned consecutiveFaults = 0U;
    uint32_t originalPcc[kDsppCount][kPccRegCount]{};
    AffineMatrix applied = kUnityAffine;

    // Telemetry
    uint32_t calls = 0U;
    uint32_t unityCalls = 0U;
    uint32_t flushed = 0U;
    uint32_t timeouts = 0U;
    uint32_t readbackErrors = 0U;
    uint32_t denied = 0U;
    uint32_t lastFunc = 0U;
    uint32_t lastIndex = 0U;
    uint32_t lastDiag[3]{0x8000U, 0x8000U, 0x8000U};
    bool lastOffDiag = false;

    template <typename DpuBus>
    static bool topologyMatches(const DpuBus &dpu) {
        return dpu.read(kCtl0Base + kCtlIntfActiveOff) == kExpectedIntfActive &&
               dpu.read(kCtl0Base + kCtlDscActiveOff) == kExpectedDscActive &&
               dpu.read(kCtl0Base + kCtlFetchPipeOff) == kExpectedFetchPipe;
    }

    // Check per-pipe CTL_DSPP_0/1_FLUSH PCC bits (BIT(4)). On real gaokun3 UEFI,
    // CTL_FLUSH BIT(29) can remain residently set across VBlanks (#36924/#49028);
    // require BIT(29) clear only when it was not already resident pre-write.
    template <typename DpuBus, typename SleepMs>
    bool waitPccSubFlushIdle(const DpuBus &dpu, SleepMs sleepMs, bool requireBit29Clear) {
        for (unsigned i = 0U; i < kFlushTimeoutMs; ++i) {
            const uint32_t df0 = dpu.read(ctlDsppFlushReg(0U));
            const uint32_t df1 = dpu.read(ctlDsppFlushReg(1U));
            const uint32_t fl  = dpu.read(kCtl0Base + kCtlFlushOff);
            if (df0 != UINT32_MAX && df1 != UINT32_MAX && fl != UINT32_MAX &&
                !(df0 & kDsppFlushPccBit) && !(df1 & kDsppFlushPccBit) &&
                (!requireBit29Clear || !(fl & kCtlFlushDsppBit))) {
                return true;
            }
            sleepMs(1U);
        }
        ++timeouts;
        return false;
    }

    void recordHwFault() {
        if (++consecutiveFaults >= kMaxConsecutiveFaults) faultLatched = true;
    }

    // Validate all 68 UEFI PCC registers before committing snapshot (all-or-nothing).
    // Rejects any UINT32_MAX read fault so unity restore can never write 0xFFFFFFFF.
    template <typename DpuBus>
    bool ensureSaved(const DpuBus &dpu) {
        if (saved) return true;
        uint32_t staged[kDsppCount][kPccRegCount]{};
        for (unsigned i = 0U; i < kDsppCount; ++i) {
            const uint32_t b = dsppPccBase(i);
            for (unsigned n = 0U; n < kPccRegCount; ++n) {
                const uint32_t v = dpu.read(b + n * 4U);
                if (v == UINT32_MAX) return false;
                staged[i][n] = v;
            }
        }
        memcpy(originalPcc, staged, sizeof(originalPcc));
        saved = true;
        return true;
    }

    // Parse & record SwapMatrix telemetry without touching DPU MMIO (used by gk-pcc=2).
    ApplyStatus parseAndRecord(const SwapMatrix *input, uint32_t function, uint32_t index,
                               AffineMatrix &outAffine) {
        ++calls;
        lastFunc = function;
        lastIndex = index;
        if (!input) {
            outAffine = kUnityAffine;
            ++unityCalls;
            lastDiag[0] = lastDiag[1] = lastDiag[2] = encodeS315(kQ32One);
            lastOffDiag = false;
            return ApplyStatus::Ok;
        }
        if (!swapToAffine(*input, outAffine)) {
            ++denied;
            return ApplyStatus::Unsupported;
        }
        if (isUnityAffine(outAffine)) ++unityCalls;
        lastDiag[0] = encodeS315(outAffine.m.q[0]);
        lastDiag[1] = encodeS315(outAffine.m.q[4]);
        lastDiag[2] = encodeS315(outAffine.m.q[8]);
        lastOffDiag = hasOffDiagOrOffset(outAffine);
        return ApplyStatus::Ok;
    }

    // Apply SwapMatrix (or nullptr -> unity restore) to DSPP_0 & DSPP_1 PCC v4.
    template <typename DpuBus, typename SleepMs>
    ApplyStatus apply(DpuBus &dpu, SleepMs sleepMs, const SwapMatrix *input,
                      uint32_t function, uint32_t index) {
        AffineMatrix next = kUnityAffine;
        const ApplyStatus parsed = parseAndRecord(input, function, index, next);
        if (parsed != ApplyStatus::Ok) return parsed;
        if (function > 3U || index > 3U) {
            ++denied;
            return ApplyStatus::BadArgument;
        }
        if (faultLatched) return ApplyStatus::FaultLatched;
        if (!dirty && memcmp(&next, &applied, sizeof(next)) == 0)
            return ApplyStatus::NoOp;
        if (!topologyMatches(dpu)) {
            dirty = true;
            return ApplyStatus::NotReady;
        }
        if (!waitPccSubFlushIdle(dpu, sleepMs, false)) {
            dirty = true;
            recordHwFault();
            return ApplyStatus::Timeout;
        }
        const uint32_t flPre = dpu.read(kCtl0Base + kCtlFlushOff);
        if (flPre == UINT32_MAX) {
            dirty = true;
            return ApplyStatus::NotReady;
        }
        const bool bit29Resident = (flPre & kCtlFlushDsppBit) != 0U;
        lastBit29Resident = bit29Resident;
        if (!ensureSaved(dpu)) {
            dirty = true;
            return ApplyStatus::NotReady;
        }

        const bool usePcc = !isUnityAffine(next);
        uint32_t regs[kPccRegCount]{};
        if (usePcc) encodePccRegs(next, regs);

        for (unsigned i = 0U; i < kDsppCount; ++i) {
            const uint32_t b = dsppPccBase(i);
            if (usePcc) {
                for (unsigned n = 1U; n < kPccRegCount; ++n)
                    dpu.write(b + n * 4U, regs[n]);
                dpu.write(b, kPccEnBit);
            } else {
                for (unsigned n = 1U; n < kPccRegCount; ++n)
                    dpu.write(b + n * 4U, originalPcc[i][n]);
                dpu.write(b, originalPcc[i][0]);
            }
        }
        dpu.barrier();
        for (unsigned i = 0U; i < kDsppCount; ++i)
            dpu.write(ctlDsppFlushReg(i), kDsppFlushPccBit);
        dpu.barrier();
        dpu.write(kCtl0Base + kCtlFlushOff, kCtlFlushDsppBit);
        dpu.barrier();

        if (!waitPccSubFlushIdle(dpu, sleepMs, !bit29Resident)) {
            dirty = true;
            recordHwFault();
            return ApplyStatus::Timeout;
        }
        for (unsigned i = 0U; i < kDsppCount; ++i) {
            const uint32_t expectedOp = usePcc ? 1U : (originalPcc[i][0] & 1U);
            const uint32_t gotOp = dpu.read(dsppPccBase(i));
            if (gotOp == UINT32_MAX || (gotOp & 1U) != expectedOp) {
                ++readbackErrors;
                dirty = true;
                recordHwFault();
                return ApplyStatus::ReadbackError;
            }
        }

        applied = next;
        active = usePcc;
        dirty = false;
        consecutiveFaults = 0U;
        ++flushed;
        return ApplyStatus::Ok;
    }
};

} // namespace gaokun::dpu_pcc
