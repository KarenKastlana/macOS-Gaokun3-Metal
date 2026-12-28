// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <assert.h>
#include <stdio.h>
#include <stdint.h>
#include "GaokunEpss.h"
#include "GaokunEpssPolicy.h"

namespace {

void testCpuSampler() {
    gkepss::CpuSampler s{};
    // First sample establishes baseline -> 0.
    assert(s.update({100, 50, 1000, 0}) == 0u);
    // Too-short window (<16 ticks) preserves previous value without moving baseline.
    assert(s.update({102, 50, 1008, 0}) == 0u);
    // First real window seeds EWMA directly: 40 idle + 40 user = 500 permille (50%).
    assert(s.update({140, 50, 1040, 0}) == 500u);
    // Subsequent windows apply 1/2 EWMA: raw 50 permille -> (500 + 50 + 1)/2 = 275.
    assert(s.update({144, 50, 1116, 0}) == 275u);
    // Single idle jitter spike (raw 100 from steady 75) stays well below normal-enter (125).
    gkepss::CpuSampler jitter{};
    assert(jitter.update({0, 0, 0, 0}) == 0u);
    assert(jitter.update({6, 0, 74, 0}) == 75u);    // seed 75 permille
    assert(jitter.update({14, 0, 146, 0}) == 88u);  // +8/80 = 100 raw -> EWMA 88 (<125)
    assert(jitter.update({20, 0, 220, 0}) == 82u);  // +6/80 = 75 raw -> EWMA 82
    // Unsigned 32-bit wraparound handling:
    gkepss::CpuSampler wrap{};
    assert(wrap.update({0xfffffff0u, 0xfffffff8u, 0xffffff00u, 0u}) == 0u);
    // +32 user, +16 sys, +152 idle -> 48/200 = 240 permille.
    assert(wrap.update({0x10u, 0x08u, 0xffffff98u, 0u}) == 240u);
}

void testBootAndIdleDownscale() {
    gkepss::Governor gov{};
    // Boot starts at foreground tier 2 and holds for 1500 ms.
    auto d = gov.step({1000, 400, 0, 0, 40, false, false});
    assert(d.tier == 2u && d.mode == 3u && !d.hot && !d.sensorBad);
    assert(!gov.allowEarlyInputWake(false, false));

    d = gov.step({2400, 400, 0, 0, 40, false, false});
    assert(d.tier == 2u);

    // At 1500 ms, steps down gracefully to normal tier 1 for another 1500 ms cooldown.
    d = gov.step({2500, 400, 0, 0, 40, false, false});
    assert(d.tier == 1u && d.mode == 2u);
    assert(gov.allowEarlyInputWake(false, false));

    d = gov.step({3900, 400, 0, 0, 40, false, false});
    assert(d.tier == 1u);

    // At 3000 ms total idle (busy=40 < 90), steps down to idle tier 0.
    d = gov.step({4000, 400, 0, 0, 40, false, false});
    assert(d.tier == 0u && d.mode == 1u);
    assert(gov.allowEarlyInputWake(false, false));
}

void testInstantInputWakeAndRenderBoost() {
    gkepss::Governor gov{};
    (void)gov.step({1000, 400, 5, 0, 40, false, false});
    auto d = gov.step({5000, 400, 5, 0, 40, false, false});
    assert(d.tier == 0u);

    // Input increments inputSeq -> instant boost to tier 2 for 1500 ms.
    d = gov.step({5050, 400, 6, 0, 40, false, false});
    assert(d.tier == 2u && !gov.allowEarlyInputWake(false, false));

    // Expire boost + cooldown -> back to idle 0.
    d = gov.step({9000, 400, 6, 0, 40, false, false});
    assert(d.tier == 0u);

    // Light rendering (1 frame/100ms) lifts to normal tier 1 without triggering tier 2.
    d = gov.step({9100, 400, 6, 1, 40, false, false});
    assert(d.tier == 1u);

    // Active animation/scroll (>=3 frames/100ms) boosts to tier 2 for 600 ms.
    d = gov.step({9200, 400, 6, 3, 40, false, false});
    assert(d.tier == 2u);
    d = gov.step({9700, 400, 6, 0, 40, false, false});
    assert(d.tier == 2u);
    d = gov.step({9800, 400, 6, 0, 40, false, false});
    assert(d.tier == 1u);
}

void testCpuBusyScalingWithoutInput() {
    gkepss::Governor gov{};
    (void)gov.step({1000, 400, 0, 0, 75, false, false});
    auto d = gov.step({5000, 400, 0, 0, 80, false, false});
    assert(d.tier == 0u);

    // Idle jitter up to 124 permille stays in tier 0 (no chatter).
    d = gov.step({5050, 400, 0, 0, 120, false, false});
    assert(d.tier == 0u);

    // Crossing kNormalEnterPermille (125) enters normal tier 1.
    d = gov.step({5100, 400, 0, 0, 130, false, false});
    assert(d.tier == 1u);

    // Hysteresis: staying at 105 permille (>= kNormalExitPermille 95) remains tier 1.
    d = gov.step({5150, 400, 0, 0, 105, false, false});
    assert(d.tier == 1u);

    // Dropping below kNormalExitPermille (95) returns to tier 0.
    d = gov.step({5175, 400, 0, 0, 90, false, false});
    assert(d.tier == 0u);

    // Heavy CPU utilization (>=190 permille) -> boost tier 2 even with zero input/frames.
    d = gov.step({5200, 400, 0, 0, 220, false, false});
    assert(d.tier == 2u);

    // Holds 500 ms after load drops, then cools down 2 -> 1 -> 0.
    d = gov.step({5600, 400, 0, 0, 75, false, false});
    assert(d.tier == 2u);
    d = gov.step({5700, 400, 0, 0, 75, false, false});
    assert(d.tier == 1u);
    d = gov.step({7200, 400, 0, 0, 75, false, false});
    assert(d.tier == 0u);
}

void testPanelOffStandby() {
    gkepss::Governor gov{};
    // Even mid-input-boost, blanking the panel drops immediately to tier 0.
    auto d = gov.step({1000, 400, 1, 5, 100, false, false});
    assert(d.tier == 2u);
    d = gov.step({1100, 400, 2, 0, 100, true, false});
    assert(d.tier == 0u && d.mode == 1u);
    // Early wake MUST remain armed while panelOff so unblanking wakes EPSS immediately.
    assert(gov.allowEarlyWake(false, true));
    assert(!gov.allowEarlyWake(true, true));

    // Heavy background compute while panel off is capped at tier 1 (never tier 2).
    d = gov.step({1200, 400, 2, 0, 350, true, false});
    assert(d.tier == 1u && d.mode == 2u);
    assert(gov.allowEarlyWake(false, true));

    // Panel unblanks even WITHOUT new input (e.g. lid open / caffeinate -u) -> wakes straight to tier 2.
    d = gov.step({1300, 400, 2, 0, 40, false, false});
    assert(d.tier == 2u);
    // Cools down cleanly after the unblank wake hold expires.
    d = gov.step({1900, 400, 2, 0, 40, false, false});
    assert(d.tier == 1u);
    d = gov.step({3400, 400, 2, 0, 40, false, false});
    assert(d.tier == 0u);
}

void testThermalHysteresisAndFailSafe() {
    gkepss::Governor gov{};
    auto d = gov.step({1000, 719, 1, 5, 400, false, false});
    assert(d.tier == 2u && !d.hot);

    // Hit 72.0 C -> latch hot, force tier 0 (mode 4) despite input + load.
    d = gov.step({1100, 720, 2, 5, 400, false, false});
    assert(d.tier == 0u && d.mode == 4u && d.hot);
    assert(!gov.allowEarlyInputWake(false, false));

    // Stays hot at 63.1 C.
    d = gov.step({1200, 631, 3, 5, 400, false, false});
    assert(d.tier == 0u && d.mode == 4u && d.hot);

    // Releases at <= 63.0 C.
    d = gov.step({1300, 630, 4, 0, 40, false, false});
    assert(d.tier == 2u && d.mode == 3u && !d.hot);

    // Unreadable TSENS (0) -> fail-safe tier 0 (mode 7), even in staticPin mode.
    d = gov.step({1400, 0, 5, 5, 400, false, true});
    assert(d.tier == 0u && d.mode == 7u && d.sensorBad);
}

void testStaticPinOverride() {
    gkepss::Governor gov{};
    // gkfq=2 stays pinned at tier 2 when idle and cool, but still respects thermal limit.
    auto d = gov.step({1000, 400, 0, 0, 0, false, true});
    assert(d.tier == 2u && d.mode == 3u);
    d = gov.step({50000, 400, 0, 0, 0, true, true});
    assert(d.tier == 2u && d.mode == 3u);
    assert(!gov.allowEarlyInputWake(true, false));

    d = gov.step({50100, 720, 0, 0, 0, false, true});
    assert(d.tier == 0u && d.mode == 4u && d.hot);
}

} // namespace

int main() {
    testCpuSampler();
    testBootAndIdleDownscale();
    testInstantInputWakeAndRenderBoost();
    testCpuBusyScalingWithoutInput();
    testPanelOffStandby();
    testThermalHysteresisAndFailSafe();
    testStaticPinOverride();
    puts("PASS gaokun_epss_host (cpu ticks, boot, idle downscale, input wake, render/busy boost, standby, thermal, staticPin)");
    return 0;
}
