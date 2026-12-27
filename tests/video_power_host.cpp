// SPDX-License-Identifier: GPL-2.0-only
// Adapted from UniXNU-sheng/package/tests/video_platform.c for the SC8280XP
// Lucid 5LPE, shared RCG and GDSCR (without POLL_CFG_GDSCR) model.
#include "GaokunVideoPower.h"
#include <assert.h>
#include <stdio.h>
using namespace gaokun::video;

namespace {
using Window = sm8550_video_cc_window;
struct Model {
    uint32_t gcc[kGccVideoPageSize/4]{}, cc[kVideoccSize/4]{};
    unsigned stuck = UINT32_MAX, delays = 0, pulses = 0, writes = 0, ccWrites = 0;
    bool jamOff = false;

    Model() {
        gcc[kGccVideoAxi0Cbcr/4] = 0x80000220;
        gcc[kGccVideoAhbCbcr/4] = 0x80000008;
        gcc[kGccVideoXoCbcr/4] = kCbcrClkOff;
        cc[kVccMvs0cGdscr/4] = cc[kVccMvs0Gdscr/4] = kGdscSwCollapse;
        cc[kVccMvs0cDiv/4] = 1;
        cc[kVccMvs0Div/4] = 2;
    }
    uint32_t &reg(Window w, uint32_t off) {
        assert(!(off & 3));
        if (w == Sm8550VideoGcc) { assert(off < sizeof gcc); return gcc[off/4]; }
        assert(w == Sm8550VideoCc && off < sizeof cc);
        assert(cbcrRunning(gcc[kGccVideoAhbCbcr/4]) && cbcrRunning(gcc[kGccVideoXoCbcr/4]));
        return cc[off/4];
    }
    static uint32_t rd(void *p, Window w, uint32_t off) {
        auto &m = *static_cast<Model *>(p);
        uint32_t &r = m.reg(w, off);
        auto high = [&](bool set) { r = (r & 0x7fffffff) | (uint32_t(set) << 31); };
        if (w == Sm8550VideoCc) {
            if (off == kVccPll0Base)
                high(m.stuck != off && (m.cc[(off+kVccPllOpmodeOff)/4] & 1));
            if (off == kVccMvs0CmdRcgr) {
                if (m.stuck != off) r &= ~1u;
                high(!(r & 2));
            }
            if (off == kVccMvs0cGdscr || off == kVccMvs0Gdscr)
                high(m.stuck != off && !(r & kGdscSwCollapse));
        }
        if ((w == Sm8550VideoGcc && off != 0) || off == kVccMvs0cCbcr ||
            off == kVccMvs0Cbcr || off == kVccAhbCbcr || off == kVccXoCbcr)
            high(m.stuck == off || !(r & kCbcrEnable));
        return r;
    }
    static void wr(void *p, Window w, uint32_t off, uint32_t val) {
        auto &m = *static_cast<Model *>(p);
        auto &r = m.reg(w, off);
        ++m.writes;
        if (w == Sm8550VideoCc) ++m.ccWrites;
        if (m.jamOff && off == kVccMvs0Cbcr && (r & 1)) return;
        r = val;
    }
    static void delay(void *p, unsigned us) {
        auto &m = *static_cast<Model *>(p);
        m.delays += us;
        if (us == 400) ++m.pulses;
    }
    sm8550_video_cc_io io{this, rd, wr, delay};
    void checkOff() {
        assert(gcc[kGccVideoAxi0Cbcr/4] == 0x80000220);
        assert(gcc[kGccVideoAhbCbcr/4] == 0x80000008);
        assert(gcc[kGccVideoXoCbcr/4] == kCbcrClkOff);
        assert(!(cc[kVccPll0Base/4] & 1));
        assert((cc[kVccMvs0cGdscr/4] & 1) && (cc[kVccMvs0Gdscr/4] & 1));
    }
};
}

int main() {
    Model m;
    for (unsigned pass = 0; pass < 3; ++pass) {
        ClockRun run;
        assert(run.prepare(m.io) && run.inspect(m.io));
        if (pass) {
            assert(run.start(m.io) && run.cc.hardware_on && run.cc.controller_on);
            assert(run.cc.mvs0_hz / run.cc.mvs0_div == 240000000);
            if (pass==2) {
                const VideoShutdown shutdown{run,m.io};
                assert(shutdown.hardwareMode(true));
                assert(m.cc[kVccMvs0Gdscr/4]&kGdscHwControl);
                assert(shutdown.hardwareMode(false));
                assert(!(m.cc[kVccMvs0Gdscr/4]&kGdscHwControl));
                assert(shutdown.stopHardware());
                assert(!run.cc.hardware_on && run.cc.controller_on && !run.restored);
                assert(!shutdown.stopHardware() && !shutdown.hardwareMode(true));
            }
            assert(m.pulses == 4*pass && (m.cc[kVccPll0Base/4] & (1u << 23)));
        }
        assert(run.finish(m.io) && run.restored);
        if (!pass) assert(!m.ccWrites);
        m.checkOff();
    }
    const unsigned faults[] = {kGccVideoXoCbcr, kGccVideoAhbCbcr, kVccAhbCbcr, kVccXoCbcr,
        kVccMvs0cGdscr, kGccVideoAxi0Cbcr, kVccPll0Base, kVccMvs0CmdRcgr, kVccMvs0cCbcr,
        kVccMvs0Gdscr, kVccMvs0Cbcr};
    for (unsigned off : faults) {
        ClockRun run;
        Model f;
        f.stuck = off;
        assert(!(run.prepare(f.io) && run.inspect(f.io) && run.start(f.io)));
        assert(run.cc.failed_step && f.delays < 10000);
        assert(run.finish(f.io) == (off != kVccMvs0CmdRcgr));
        if (run.restored) f.checkOff();
    }
    {
        ClockRun run;
        Model f;
        f.gcc[kGccVideoBcr/4] = 1;
        assert(!run.prepare(f.io) && !f.writes);
        f.gcc[kGccVideoBcr/4] = 0;
        f.cc[kVccMvs0Div/4] = UINT32_MAX;
        assert(run.prepare(f.io) && !run.inspect(f.io));
        f.cc[kVccMvs0Div/4] = 0;
        assert(run.inspect(f.io) && !run.start(f.io) && run.cc.failed_step == VideoStepDivider);
        f.cc[kVccPll0Base/4] = 1;
        assert(!run.start(f.io) && run.cc.failed_step == VideoStepOwned && !f.ccWrites);
    }
    {
        ClockRun run;
        Model f;
        assert(run.prepare(f.io) && run.inspect(f.io) && run.start(f.io));
        f.jamOff = true;
        assert(!run.finish(f.io) && !run.restored);
    }
    puts("PASS SC8280XP video clock sequencing, timeouts, ownership and shutdown");
}
