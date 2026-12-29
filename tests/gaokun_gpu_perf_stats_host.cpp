// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "../gpu/native/GaokunGpuPerfStats.h"
#include <cassert>
#include <cstdio>

using namespace gaokun::perfstats;

int main() {
    // 1. Initial publish before any GMU sample omits utilization (utilValid=false)
    //    while still publishing pool memory and recovery count.
    Tracker tr{};
    Snapshot s{};
    assert(tr.observe(0, false, 0ULL, 128, 512ULL << 20, 0, s, true));
    assert(!s.utilValid && s.deviceUtilPct == 0);
    assert(s.inUseBytes == (128ULL << 20) && s.allocBytes == (512ULL << 20) && s.recoveryCount == 0);

    // 2. Valid GMU sample clamps >100 to 100 and lifts allocBytes when inUse > poolBytes.
    assert(tr.observe(155, true, 600000ULL, 900, 512ULL << 20, 3, s, false));
    assert(s.utilValid && s.deviceUtilPct == 100);
    assert(s.inUseBytes == (900ULL << 20) && s.allocBytes == s.inUseBytes && s.recoveryCount == 3);

    // 3. Throttle suppresses redundant IORegistry updates inside 500 ms while
    //    integrating ALL valid samples across the window: [85, 88] -> 87%.
    assert(!tr.observe(85, true, 900000ULL, 128, 512ULL << 20, 3, s, false));
    assert(tr.observe(88, true, 1100000ULL, 128, 512ULL << 20, 3, s, false));
    assert(s.utilValid && s.deviceUtilPct == 87 && tr.windowCount == 0 && tr.windowSum == 0);

    // 4. Burst-then-idle aliasing regression: [40, 35, 30, 0] across 500 ms MUST
    //    publish 26% (exact rounded mean 105/4), NEVER alias to 0% on the trailing idle tick!
    assert(!tr.observe(40, true, 1225000ULL, 128, 512ULL << 20, 3, s, false));
    assert(!tr.observe(35, true, 1350000ULL, 128, 512ULL << 20, 3, s, false));
    assert(!tr.observe(30, true, 1475000ULL, 128, 512ULL << 20, 3, s, false));
    assert(tr.observe(0, true, 1600000ULL, 128, 512ULL << 20, 3, s, false));
    assert(s.utilValid && s.deviceUtilPct == 26 && tr.windowCount == 0 && tr.windowSum == 0);

    // 5. Small non-zero hardware activity floor: [0, 0, 0, 1] -> 1% (not truncated to 0%).
    assert(!tr.observe(0, true, 1725000ULL, 128, 512ULL << 20, 3, s, false));
    assert(!tr.observe(0, true, 1850000ULL, 128, 512ULL << 20, 3, s, false));
    assert(!tr.observe(0, true, 1975000ULL, 128, 512ULL << 20, 3, s, false));
    assert(tr.observe(1, true, 2100000ULL, 128, 512ULL << 20, 3, s, false));
    assert(s.utilValid && s.deviceUtilPct == 1);

    // 6. True idle window: [0, 0, 0, 0] -> 0% (accumulators cleanly reset on publish).
    assert(!tr.observe(0, true, 2225000ULL, 128, 512ULL << 20, 3, s, false));
    assert(!tr.observe(0, true, 2350000ULL, 128, 512ULL << 20, 3, s, false));
    assert(!tr.observe(0, true, 2475000ULL, 128, 512ULL << 20, 3, s, false));
    assert(tr.observe(0, true, 2600000ULL, 128, 512ULL << 20, 3, s, false));
    assert(s.utilValid && s.deviceUtilPct == 0);

    // 7. Partial-window valid samples followed by 1 transient invalid at 500 ms boundary:
    //    [40, 35, invalid] -> publishes real window mean 38% (not stale 0% from prior window).
    assert(!tr.observe(40, true, 2750000ULL, 128, 512ULL << 20, 3, s, false));
    assert(!tr.observe(35, true, 2900000ULL, 128, 512ULL << 20, 3, s, false));
    assert(tr.observe(101, false, 3100000ULL, 128, 512ULL << 20, 3, s, false));
    assert(s.utilValid && s.deviceUtilPct == 38 && tr.windowCount == 0 && tr.windowSum == 0);

    // 8. Bounded invalid-sample expiry by consecutive count (kMaxInvalidHold = 3):
    //    miss 1 already occurred at 3100000; miss 2 at the next +500 ms boundary
    //    (with windowCount == 0) holds lastUtilPct == 38%; miss 3 immediately expires
    //    utilValid -> false (bypassing throttle and clearing accumulators).
    assert(tr.observe(101, false, 3600000ULL, 128, 512ULL << 20, 3, s, false));
    assert(s.utilValid && s.deviceUtilPct == 38 && tr.windowCount == 0);
    assert(tr.observe(101, false, 3650000ULL, 128, 512ULL << 20, 3, s, false));
    assert(!s.utilValid && s.deviceUtilPct == 0 && tr.windowCount == 0 && tr.windowSum == 0);

    // 9. Clean recovery on next valid sample once throttle window opens (no stale sum).
    assert(tr.observe(42, true, 4200000ULL, 256, 512ULL << 20, 4, s, false));
    assert(s.utilValid && s.deviceUtilPct == 42 && s.recoveryCount == 4);

    // 10. Mid-window force=true flushes accumulated valid samples cleanly.
    assert(!tr.observe(20, true, 4300000ULL, 256, 512ULL << 20, 4, s, false));
    assert(tr.observe(60, true, 4400000ULL, 256, 512ULL << 20, 4, s, true));
    assert(s.utilValid && s.deviceUtilPct == 40 && tr.windowCount == 0 && tr.windowSum == 0);

    // 11. Bounded invalid-sample expiry by wall age (>= kInvalidExpireUs = 1.5 s)
    //     even on a single slow invalid poll (also clears any partial accumulator).
    assert(!tr.observe(90, true, 4500000ULL, 256, 512ULL << 20, 4, s, false));
    assert(tr.observe(101, false, 4500000ULL + kInvalidExpireUs, 256, 512ULL << 20, 4, s, false));
    assert(!s.utilValid && s.deviceUtilPct == 0 && tr.windowCount == 0 && tr.windowSum == 0);

    // 12. Direct helper boundary checks (empty, 13-sample 36 ms non-zero floor, full clamp).
    assert(Tracker::computeWindowAvg(0ULL, 0u) == 0u);
    assert(Tracker::computeWindowAvg(0ULL, 13u) == 0u);
    assert(Tracker::computeWindowAvg(1ULL, 13u) == 1u);
    assert(Tracker::computeWindowAvg(1300ULL, 13u) == 100u);
    assert(Tracker::computeWindowAvg(2000ULL, 13u) == 100u);

    puts("PASS gaokun_gpu_perf_stats_host");
    return 0;
}
