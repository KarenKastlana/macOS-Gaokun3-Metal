// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "../gpu/native/GaokunGpuPerfStats.h"
#include <cassert>
#include <cstdio>

using namespace gaokun::perfstats;

int main() {
    // 1. Basic utilization clamping and pool memory reporting.
    auto s = compute(42, true, 128, 512ULL << 20, 0);
    assert(s.deviceUtilPct == 42 && s.rendererUtilPct == 42 && s.tilerUtilPct == 42);
    assert(s.inUseBytes == (128ULL << 20));
    assert(s.allocBytes == (512ULL << 20));
    assert(s.recoveryCount == 0);

    // 2. Busy > 100 clamps to 100; inUse > poolBytes lifts allocBytes to inUse.
    s = compute(155, true, 900, 512ULL << 20, 3);
    assert(s.deviceUtilPct == 100 && s.rendererUtilPct == 100 && s.tilerUtilPct == 100);
    assert(s.inUseBytes == (900ULL << 20));
    assert(s.allocBytes == s.inUseBytes);
    assert(s.recoveryCount == 3);

    // 3. Invalid busy sample preserves previous clamped utilization.
    s = compute(101, false, 64, 256ULL << 20, 1, 37);
    assert(s.deviceUtilPct == 37 && s.rendererUtilPct == 37 && s.tilerUtilPct == 37);
    s = compute(101, false, 64, 256ULL << 20, 1, 200);
    assert(s.deviceUtilPct == 100);

    // 4. Throttle enforces 500 ms cadence unless forced.
    Throttle th{};
    assert(th.shouldPublish(100000ULL, false));
    assert(!th.shouldPublish(400000ULL, false));
    assert(!th.shouldPublish(599999ULL, false));
    assert(th.shouldPublish(600000ULL, false));
    assert(!th.shouldPublish(700000ULL, false));
    assert(th.shouldPublish(700000ULL, true));

    puts("PASS gaokun_gpu_perf_stats_host");
    return 0;
}
