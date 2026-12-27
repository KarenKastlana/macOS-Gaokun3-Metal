// SPDX-License-Identifier: BSD-2-Clause-Patent
// SC8280XP board envelope for UniXNU-sm8550-common's video clock sequencer.
// Keep discovery, clocks, translation, PAS and the VT service separate.
#pragma once
#include "GaokunVideoBoard.h"
#include "Sm8550VideoCc.h"

namespace gaokun::video {
static_assert(SM8550_GCC_BASE == kGccVideoPagePa && SM8550_GCC_SIZE == kGccVideoPageSize);
static_assert(SM8550_VIDEO_CC_BASE == kVideoccBasePa && SM8550_VIDEO_CC_SIZE == kVideoccSize);

inline bool firmwareRoute(const SmmuAudit &a) {
    // Initial readback on this UEFI: only the firmware stream is live.
    // Neither the clock test nor the DMA path may retarget CB120.
    return a.ok && !a.dma.hits && a.fw.hits == 3 && a.fw.smr == 0x84002a02u &&
           a.fw.s2cr == 0x03000078u;
}

struct ClockRun {
    sm8550_video_cc_state cc{};
    uint32_t gccAhb = 0, gccXo = 0, ahb = 0, xo = 0, pllOp = 0, pllUser = 0;
    uint32_t divC = 0, div = 0, cfg = 0;
    bool gccTouched = false, vccTouched = false, restored = false;

    bool prepare(const sm8550_video_cc_io &io) {
        auto read = [&](unsigned offset) { return io.read(io.context, Sm8550VideoGcc, offset); };
        gccAhb = read(kGccVideoAhbCbcr);
        gccXo = read(kGccVideoXoCbcr);
        const unsigned axi = read(kGccVideoAxi0Cbcr);
        if (gccAhb == UINT32_MAX || gccXo == UINT32_MAX ||
            (read(kGccVideoBcr) & 1u) || (axi & (kCbcrEnable | kCbcrAres)) ||
            !(axi & kCbcrClkOff)) return false;
        gccTouched = true;
        return sc8280_video_gcc_on(&io, &cc) && cbcrRunning(read(kGccVideoAhbCbcr)) &&
               cbcrRunning(read(kGccVideoXoCbcr));
    }

    bool inspect(const sm8550_video_cc_io &io) {
        auto read = [&](unsigned offset) { return io.read(io.context, Sm8550VideoCc, offset); };
        ahb = read(kVccAhbCbcr);
        xo = read(kVccXoCbcr);
        divC = read(kVccMvs0cDiv);
        div = read(kVccMvs0Div);
        cfg = read(kVccMvs0CfgRcgr);
        pllOp = read(kVccPll0Base+kVccPllOpmodeOff);
        pllUser = read(kVccPll0Base+0x0c);
        return ahb != UINT32_MAX && xo != UINT32_MAX && divC != UINT32_MAX &&
               div != UINT32_MAX && cfg != UINT32_MAX && pllOp != UINT32_MAX && pllUser != UINT32_MAX;
    }

    bool start(const sm8550_video_cc_io &io) {
        vccTouched = true;
        return sm8550_video_cc_configure(&io, &cc, 720000000u) &&
               sm8550_video_cc_controller_on(&io, &cc) &&
               sm8550_video_cc_hardware_on(&io, &cc);
    }

    bool finish(const sm8550_video_cc_io &io) {
        if (restored) return true;
        auto putBack = [&](sm8550_video_cc_window win, unsigned off, uint32_t saved) {
            uint32_t now = io.read(io.context, win, off);
            if (now == UINT32_MAX) return false;
            if ((now^saved) & kCbcrEnable) {
                io.write(io.context, win, off, (now & ~kCbcrEnable) | (saved & kCbcrEnable));
                for (unsigned wait=0; wait<200; ++wait) {
                    now = io.read(io.context, win, off);
                    if (now == UINT32_MAX) return false;
                    if (!((now^saved) & (kCbcrEnable|kCbcrClkOff))) return true;
                    io.delay_us(io.context, 1);
                }
                return false;
            }
            return !((now ^ saved) & kCbcrClkOff);
        };
        if (vccTouched) {
            sm8550_video_cc_hardware_off(&io, &cc);
            sm8550_video_cc_controller_off(&io, &cc);
            auto read = [&](unsigned offset) { return io.read(io.context, Sm8550VideoCc, offset); };
            if ((read(kVccMvs0Gdscr) | read(kVccMvs0cGdscr)) & kGdscPwrOn ||
                ((read(kVccMvs0cCbcr) | read(kVccMvs0Cbcr)) & (kCbcrEnable | kCbcrAres)) ||
                (io.read(io.context, Sm8550VideoGcc, kGccVideoAxi0Cbcr) & (kCbcrEnable | kCbcrAres)) ||
                (read(kVccPll0Base) & 1u) || (read(kVccPll0Base+kVccPllOpmodeOff) & 1u) ||
                (read(kVccMvs0CmdRcgr) & 3u) ||
                (cc.configured && (read(kVccMvs0CfgRcgr) & (7u << 8))))
                return false;
            if (!putBack(Sm8550VideoCc, kVccXoCbcr, xo) || !putBack(Sm8550VideoCc, kVccAhbCbcr, ahb))
                return false;
        }
        if (gccTouched && (!putBack(Sm8550VideoGcc, kGccVideoXoCbcr, gccXo) ||
                           !putBack(Sm8550VideoGcc, kGccVideoAhbCbcr, gccAhb))) return false;
        restored = true;
        return true;
    }
};
// Linux iris_vpu_power_off: the hardware island is collapsed before
// the controller's LPI sequence. Do not gate MVS0C or its MMIO here.
struct VideoShutdown {
    ClockRun &run;
    const sm8550_video_cc_io &io;
    bool hardwareMode(bool enabled) const {
        if (!run.cc.hardware_on || !run.cc.controller_on || !run.cc.mvs0_div ||
            run.cc.mvs0_hz/run.cc.mvs0_div>444000000u) return false;
        if (!sm8550_video_cc_hardware_mode(&io,&run.cc,enabled)) return false;
        const auto gdsc=io.read(io.context,Sm8550VideoCc,kVccMvs0Gdscr);
        return gdsc!=UINT32_MAX && bool(gdsc&kGdscHwControl)==enabled &&
               !(gdsc&kGdscSwCollapse) && (enabled || gdscPowered(gdsc));
    }
    bool stopHardware() const {
        if (!run.cc.controller_on || !run.cc.hardware_on) return false;
        sm8550_video_cc_hardware_off(&io,&run.cc);
        const auto read=[&](unsigned off){return io.read(io.context,Sm8550VideoCc,off);};
        const auto ctl=read(kVccMvs0cGdscr);
        const auto hw=read(kVccMvs0Gdscr);
        return !run.cc.hardware_on && run.cc.controller_on && gdscPowered(ctl) &&
            !(ctl&kGdscSwCollapse) && cbcrRunning(read(kVccMvs0cCbcr)) &&
            (hw&(kGdscSwCollapse|kGdscPwrOn))==kGdscSwCollapse &&
            !(read(kVccMvs0Cbcr)&(kCbcrEnable|kCbcrAres));
    }
};
} // namespace gaokun::video
