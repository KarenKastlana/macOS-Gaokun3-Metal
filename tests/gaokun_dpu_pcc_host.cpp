// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan tests for SC8280XP DPU 8.0 DSPP_0/DSPP_1 PCC v4 encoder & controller.
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <map>
#include <vector>

#include "GaokunDpuPcc.h"

namespace {
using namespace gaokun::dpu_pcc;

struct MockMdss {
    uint32_t hwVer = 0x80000000U;
    uint32_t read(uint32_t off) const { return off == 0U ? hwVer : UINT32_MAX; }
};

struct MockDpu {
    std::map<uint32_t, uint32_t> regs;
    std::vector<std::pair<uint32_t, uint32_t>> writes;
    unsigned barriers = 0U;
    unsigned sleeps = 0U;
    unsigned clearFlushAfterPolls = 1U;
    unsigned flushPolls = 0U;
    bool stickyBit29 = false;
    bool corruptReadback = false;

    MockDpu() {
        regs[kCtl0Base + kCtlIntfActiveOff] = kExpectedIntfActive;
        regs[kCtl0Base + kCtlDscActiveOff]  = kExpectedDscActive;
        regs[kCtl0Base + kCtlFetchPipeOff]  = kExpectedFetchPipe;
        regs[kCtl0Base + kCtlLayer0Off]     = 0x00000001U;
        regs[kCtl0Base + kCtlLayer1Off]     = 0x00000002U;
        regs[kCtl0Base + kCtlFlushOff]      = 0U;
        for (unsigned i = 0U; i < 4U; ++i) regs[ctlDsppFlushReg(i)] = 0U;
        for (unsigned i = 0U; i < kDsppCount; ++i) {
            const uint32_t b = dsppPccBase(i);
            for (unsigned n = 0U; n < kPccRegCount; ++n) regs[b + n * 4U] = 0U;
        }
    }

    uint32_t read(uint32_t off) const {
        if (off == kCtl0Base + kCtlFlushOff) {
            auto it = regs.find(off);
            uint32_t v = (it != regs.end()) ? it->second : 0U;
            if ((v & kCtlFlushDsppBit) && !stickyBit29) {
                auto *self = const_cast<MockDpu *>(this);
                ++self->flushPolls;
                if (self->flushPolls > clearFlushAfterPolls) {
                    v &= ~kCtlFlushDsppBit;
                    self->regs[off] = v;
                    for (unsigned i = 0U; i < kDsppCount; ++i)
                        self->regs[ctlDsppFlushReg(i)] = 0U;
                }
            }
            return v;
        }
        if (corruptReadback && (off == dsppPccBase(0U) || off == dsppPccBase(1U)))
            return 0U;
        auto it = regs.find(off);
        return (it != regs.end()) ? it->second : 0U;
    }

    void write(uint32_t off, uint32_t val) {
        assert(pccWriteAllowed(off, val));
        writes.push_back({off, val});
        if (off == kCtl0Base + kCtlFlushOff) {
            regs[off] |= val; // W1S hardware semantics
            flushPolls = 0U;
        } else {
            regs[off] = val;
        }
    }

    void barrier() { ++barriers; }
};

void testS315EncodingAndBounds() {
    assert(validCoeff(0));
    assert(validCoeff(kQ32One));
    assert(validCoeff(-kQ32One));
    assert(validCoeff(-4LL * kQ32One));
    assert(validCoeff(4LL * kQ32One - (1LL << 17)));
    // Reject values outside [-4.0, +4.0 - 2^-15] (prevents 18-bit wrap to -4.0!).
    assert(!validCoeff(4LL * kQ32One - (1LL << 16)));
    assert(!validCoeff(4LL * kQ32One));
    assert(!validCoeff(-4LL * kQ32One - 1LL));
    assert(!validCoeff(INT64_MIN));
    assert(!validCoeff(INT64_MAX));

    assert(encodeS315(0) == 0x00000U);
    assert(encodeS315(kQ32One) == 0x08000U);          // +1.0 (S3.15, NOT 0x40000!)
    assert(encodeS315(kQ32One / 2) == 0x04000U);      // +0.5
    assert(encodeS315(-kQ32One) == 0x38000U);         // -1.0
    assert(encodeS315(-kQ32One / 2) == 0x3c000U);     // -0.5
    assert(encodeS315(-4LL * kQ32One) == 0x20000U);   // -4.0 (min 18-bit signed)
    assert(encodeS315(4LL * kQ32One - (1LL << 17)) == 0x1ffffU); // max 18-bit signed
    // Round-to-nearest checks
    assert(encodeS315(1LL << 16) == 0x00001U);        // +0.5 LSB -> +1
    assert(encodeS315((1LL << 16) - 1) == 0x00000U);  // <0.5 LSB -> 0
    assert(encodeS315(-(1LL << 16)) == 0x3ffffU);     // -0.5 LSB -> -1
    assert(encodeS315(-1) == 0x00000U);               // tiny neg -> 0
}

void testWriteAllowlist() {
    // Allowed targets
    assert(pccWriteAllowed(dsppPccBase(0U), 1U));
    assert(pccWriteAllowed(dsppPccBase(0U) + 0x84U, 0x3ffffU));
    assert(pccWriteAllowed(dsppPccBase(1U), 0U));
    assert(pccWriteAllowed(dsppPccBase(1U) + 0x84U, 0U));
    assert(pccWriteAllowed(ctlDsppFlushReg(0U), kDsppFlushPccBit));
    assert(pccWriteAllowed(ctlDsppFlushReg(1U), kDsppFlushPccBit));
    assert(pccWriteAllowed(kCtl0Base + kCtlFlushOff, kCtlFlushDsppBit));

    // Rejected targets: unaligned, out-of-range, SSPP, INTF, DSC, LM, wrong flush bits, DSPP2/3
    assert(!pccWriteAllowed(dsppPccBase(0U) + 1U, 0U));
    assert(!pccWriteAllowed(dsppPccBase(0U) + kPccRegCount * 4U, 0U));
    assert(!pccWriteAllowed(dsppPccBase(2U), 1U));               // DSPP_2 out of range
    assert(!pccWriteAllowed(ctlDsppFlushReg(0U), 1U << 5));      // GC bit forbidden
    assert(!pccWriteAllowed(ctlDsppFlushReg(2U), kDsppFlushPccBit));
    assert(!pccWriteAllowed(kCtl0Base + kCtlFlushOff, 3U));      // VIG flush forbidden
    assert(!pccWriteAllowed(kCtl0Base + kCtlFlushOff, 1U << 31));// INTF flush forbidden
    assert(!pccWriteAllowed(kCtl0Base + kCtlFlushOff, 1U << 13));// legacy DSPP0 bit forbidden
    assert(!pccWriteAllowed(0x04014U, 0U));                      // VIG0 SRC0_ADDR forbidden
    assert(!pccWriteAllowed(0x3500cU, 0U));                      // INTF1 VSYNC forbidden
    assert(!pccWriteAllowed(kDpu0PccLen, 0U));
}

void testAffineFoldingAndColumnMajorEncoding() {
    // 1. Unity bypass
    uint32_t regs[kPccRegCount]{};
    encodePccRegs(kUnityAffine, regs);
    assert(regs[0] == 0U);
    assert(regs[4] == 0x08000U && regs[8] == 0x08000U && regs[12] == 0x08000U);

    // 2. Night Shift warm diagonal: R=1.0, G=0.875, B=0.625
    SwapMatrix warm{};
    warm.transform.q[0] = kQ32One;
    warm.transform.q[4] = (kQ32One * 7) / 8;
    warm.transform.q[8] = (kQ32One * 5) / 8;
    AffineMatrix aff{};
    assert(swapToAffine(warm, aff));
    assert(!isUnityAffine(aff) && !hasOffDiagOrOffset(aff));
    encodePccRegs(aff, regs);
    assert(regs[0] == kPccEnBit);
    assert(regs[1] == 0U && regs[2] == 0U && regs[3] == 0U);
    assert(regs[4] == 0x08000U && regs[8] == 0x07000U && regs[12] == 0x05000U);
    for (unsigned i = 13U; i < kPccRegCount; ++i) assert(regs[i] == 0U);

    // 3. Accessibility Invert Colors: y = -I * (x - 1) = -I * x + 1
    SwapMatrix invert{};
    invert.pre[0] = invert.pre[1] = invert.pre[2] = -kQ32One;
    invert.transform.q[0] = invert.transform.q[4] = invert.transform.q[8] = -kQ32One;
    assert(swapToAffine(invert, aff));
    assert(aff.offset[0] == kQ32One && aff.offset[1] == kQ32One && aff.offset[2] == kQ32One);
    encodePccRegs(aff, regs);
    assert(regs[0] == kPccEnBit);
    assert(regs[1] == 0x08000U && regs[2] == 0x08000U && regs[3] == 0x08000U);
    assert(regs[4] == 0x38000U && regs[8] == 0x38000U && regs[12] == 0x38000U);

    // 4. Asymmetric off-diagonal matrix: verify column-major PCC v4 register placement!
    //    R_out = 0.5*R + 0.25*G + 0.125*B + 0.0625
    //    G_out = -0.25*R + 1.0*G + 0.0*B  + 0.0
    //    B_out = 0.0*R   + 0.5*G + 0.75*B - 0.125
    SwapMatrix asym{};
    asym.transform = {{
        kQ32One / 2,   kQ32One / 4,  kQ32One / 8,
        -kQ32One / 4,  kQ32One,      0,
        0,             kQ32One / 2,  (kQ32One * 3) / 4,
    }};
    asym.post[0] = kQ32One / 16;
    asym.post[1] = 0;
    asym.post[2] = -kQ32One / 8;
    assert(swapToAffine(asym, aff));
    assert(hasOffDiagOrOffset(aff));
    encodePccRegs(aff, regs);
    // Constant terms (+0x04/+0x08/+0x0c)
    assert(regs[1] == 0x00800U && regs[2] == 0x00000U && regs[3] == 0x3f000U);
    // R_in column (+0x10/+0x14/+0x18): R_out=0.5, G_out=-0.25, B_out=0
    assert(regs[4] == 0x04000U && regs[5] == 0x3e000U && regs[6] == 0x00000U);
    // G_in column (+0x1c/+0x20/+0x24): R_out=0.25, G_out=1.0, B_out=0.5
    assert(regs[7] == 0x02000U && regs[8] == 0x08000U && regs[9] == 0x04000U);
    // B_in column (+0x28/+0x2c/+0x30): R_out=0.125, G_out=0, B_out=0.75
    assert(regs[10] == 0x01000U && regs[11] == 0x00000U && regs[12] == 0x06000U);

    // 5. Overflow in M*pre + post rejected cleanly
    SwapMatrix ovf{};
    ovf.transform.q[0] = 2LL * kQ32One;
    ovf.pre[0] = 2LL * kQ32One;
    ovf.post[0] = kQ32One; // 2*2 + 1 = +5.0 > +4.0!
    assert(!swapToAffine(ovf, aff));
}

void testControllerLifecycleSaveRestoreAndErrors() {
    MockMdss mdss{};
    MockDpu dpu{};

    // Seed non-zero UEFI factory PCC state on DSPP_0/1 to prove save & exact restore!
    dpu.regs[dsppPccBase(0U)] = 1U;
    dpu.regs[dsppPccBase(0U) + 0x10U] = 0x07f00U;
    dpu.regs[dsppPccBase(1U)] = 1U;
    dpu.regs[dsppPccBase(1U) + 0x10U] = 0x07f00U;

    ProbeSnapshot snap{};
    assert(probeHardware(mdss, dpu, snap));
    assert(snap.valid && snap.topologyOk && snap.mdssHwVer == 0x80000000U);
    assert(snap.dsppPccOp[0] == 1U && snap.dsppPccDiag[0][0] == 0x07f00U);

    Controller ctrl{};
    auto sleep = [&](unsigned ms) { dpu.sleeps += ms; };

    // 1. Apply Night Shift warm matrix
    SwapMatrix warm{};
    warm.transform.q[0] = kQ32One;
    warm.transform.q[4] = (kQ32One * 3) / 4;
    warm.transform.q[8] = kQ32One / 2;
    assert(ctrl.apply(dpu, sleep, &warm, 0U, 0U) == ApplyStatus::Ok);
    assert(ctrl.saved && ctrl.active && !ctrl.dirty && ctrl.flushed == 1U);
    // Verify BOTH DSPP_0 & DSPP_1 programmed identically + sub-flush + BIT(29)
    assert(dpu.regs[dsppPccBase(0U)] == 1U && dpu.regs[dsppPccBase(1U)] == 1U);
    assert(dpu.regs[dsppPccBase(0U) + 0x20U] == 0x06000U);
    assert(dpu.regs[dsppPccBase(1U) + 0x30U] == 0x04000U);
    assert(dpu.barriers == 3U);
    // Last 3 writes must be CTL_DSPP_0_FLUSH=0x10, CTL_DSPP_1_FLUSH=0x10, CTL_FLUSH=BIT(29)!
    const size_t nw = dpu.writes.size();
    assert(nw == kDsppCount * kPccRegCount + 3U);
    assert(dpu.writes[nw - 3U] == std::make_pair(ctlDsppFlushReg(0U), kDsppFlushPccBit));
    assert(dpu.writes[nw - 2U] == std::make_pair(ctlDsppFlushReg(1U), kDsppFlushPccBit));
    assert(dpu.writes[nw - 1U] == std::make_pair(kCtl0Base + kCtlFlushOff, kCtlFlushDsppBit));

    // 2. Deduplication: identical matrix emits 0 MMIO writes!
    assert(ctrl.apply(dpu, sleep, &warm, 0U, 0U) == ApplyStatus::NoOp);
    assert(dpu.writes.size() == nw && ctrl.flushed == 1U);

    // 3. Reset to unity via nullptr -> restores exact saved UEFI PCC registers!
    assert(ctrl.apply(dpu, sleep, nullptr, 0U, 0U) == ApplyStatus::Ok);
    assert(!ctrl.active && !ctrl.dirty && ctrl.flushed == 2U);
    assert(dpu.regs[dsppPccBase(0U)] == 1U && dpu.regs[dsppPccBase(0U) + 0x10U] == 0x07f00U);
    assert(dpu.regs[dsppPccBase(1U)] == 1U && dpu.regs[dsppPccBase(1U) + 0x10U] == 0x07f00U);

    // 4. Sticky BIT(29) pre-flush timeout -> ZERO MMIO writes, dirty=true!
    dpu.regs[kCtl0Base + kCtlFlushOff] = kCtlFlushDsppBit;
    dpu.stickyBit29 = true;
    const size_t beforeTo = dpu.writes.size();
    assert(ctrl.apply(dpu, sleep, &warm, 0U, 0U) == ApplyStatus::Timeout);
    assert(dpu.writes.size() == beforeTo && ctrl.timeouts == 1U && ctrl.dirty);

    // 5. Once BIT(29) clears, dirty flag allows retry of same warm matrix;
    //    inject corrupt readback -> ReadbackError & dirty stays true.
    dpu.stickyBit29 = false;
    dpu.regs[kCtl0Base + kCtlFlushOff] = 0U;
    dpu.corruptReadback = true;
    assert(ctrl.apply(dpu, sleep, &warm, 0U, 0U) == ApplyStatus::ReadbackError);
    assert(ctrl.readbackErrors == 1U && ctrl.dirty);

    // 6. Clean retry succeeds and clears dirty!
    dpu.corruptReadback = false;
    assert(ctrl.apply(dpu, sleep, &warm, 0U, 0U) == ApplyStatus::Ok);
    assert(!ctrl.dirty && ctrl.active && ctrl.flushed == 3U);

    // 7. Bad function/index and out-of-range coefficients rejected with 0 MMIO writes
    const size_t beforeBad = dpu.writes.size();
    assert(ctrl.apply(dpu, sleep, &warm, 4U, 0U) == ApplyStatus::BadArgument);
    SwapMatrix bad{};
    bad.transform.q[0] = 8LL * kQ32One;
    assert(ctrl.apply(dpu, sleep, &bad, 0U, 0U) == ApplyStatus::Unsupported);
    assert(dpu.writes.size() == beforeBad && ctrl.denied == 2U);

    // 8. Topology mismatch refuses writes safely
    dpu.regs[kCtl0Base + kCtlFetchPipeOff] = 0U;
    assert(ctrl.apply(dpu, sleep, nullptr, 0U, 0U) == ApplyStatus::NotReady);
    assert(dpu.writes.size() == beforeBad && ctrl.dirty);
}

} // namespace

int main() {
    testS315EncodingAndBounds();
    testWriteAllowlist();
    testAffineFoldingAndColumnMajorEncoding();
    testControllerLifecycleSaveRestoreAndErrors();
    puts("PASS gaokun_dpu_pcc_host");
    return 0;
}
