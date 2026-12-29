// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan tests for per-process GPU time accounting (GaokunGpuAppUsage.h).
#include "GaokunGpuAppUsage.h"
#include <cassert>
#include <cstdio>
#include <cstring>

using namespace gaokun::appusage;

int main() {
    // 1. IOUserClientCreator formatting (normal, empty/null fallback, long truncation, negative pid).
    {
        char buf[kCreatorBytes]{};
        formatCreator(512, "WindowServer", buf);
        assert(strcmp(buf, "pid 512, WindowServer") == 0);

        formatCreator(0, "", buf);
        assert(strcmp(buf, "pid 0, unknown") == 0);

        formatCreator(42, nullptr, buf);
        assert(strcmp(buf, "pid 42, unknown") == 0);

        formatCreator(123456, "AVeryLongProcessNameThatExceedsFortyEightBytesEasily", buf);
        assert(strlen(buf) == kCreatorBytes - 1);
        assert(strncmp(buf, "pid 123456, AVeryLong", 21) == 0);
    }

    // 2. Overlapping concurrent clients on the single ring: sum(delta) <= wall interval (% GPU <= 100%).
    {
        ClientLedger ws{}, app{};
        ws.init(200, "WindowServer");
        app.init(900, "Finder");
        assert(strcmp(ws.creator, "pid 200, WindowServer") == 0);
        assert(ws.readQueueCount() == 1u);

        RingTimeline tl{};
        // WS submits at 100, retires at 300 -> 200 ns.
        assert(tl.retire(&ws, 100ULL, 300ULL) == 200ULL);
        // App submitted at 200 (overlapped!), retires at 450 -> execStart = max(200, 300) = 300 -> 150 ns.
        assert(tl.retire(&app, 200ULL, 450ULL) == 150ULL);
        assert(ws.readAccumulatedGpuNs() == 200ULL);
        assert(app.readAccumulatedGpuNs() == 150ULL);
        assert(ws.readAccumulatedGpuNs() + app.readAccumulatedGpuNs() == 350ULL);
        assert(tl.lastRetiredEndNs == 450ULL);

        // Coalition drain is atomic and conserving.
        assert(ws.drainPendingCoalitionNs() == 200ULL);
        assert(ws.drainPendingCoalitionNs() == 0ULL);
        assert(app.drainPendingCoalitionNs() == 150ULL);
        assert(app.drainPendingCoalitionNs() == 0ULL);
        // Accumulated IORegistry counter remains monotonic after coalition drain.
        assert(ws.readAccumulatedGpuNs() == 200ULL);
        assert(app.readAccumulatedGpuNs() == 150ULL);
    }

    // 3. Delayed fire-and-forget retireCompleted(): IRQ timestamp prevents idle gap inflation.
    {
        ClientLedger app{};
        app.init(1001, "MetalBench");
        RingTimeline tl{};
        // Submitted at 1_000_000 ns, GPU finished IRQ at 3_000_000 ns (2 ms),
        // client didn't sweep until 501_000_000 ns (500 ms later).
        const uint64_t delta = tl.retire(&app, 1000000ULL, 501000000ULL, 3000000ULL);
        assert(delta == 2000000ULL);
        assert(app.readAccumulatedGpuNs() == 2000000ULL);
        assert(tl.lastRetiredEndNs == 3000000ULL);

        // Stale irqEndNs (< submitNs) falls back cleanly to nowNs.
        const uint64_t d2 = tl.retire(&app, 502000000ULL, 504000000ULL, 3000000ULL);
        assert(d2 == 2000000ULL);
        assert(app.readAccumulatedGpuNs() == 4000000ULL);
    }

    // 4. Out-of-order / zero / clock-skew / >2s single-job clamp safety.
    {
        ClientLedger c{};
        c.init(77, "ShaderTest");
        RingTimeline tl{};
        assert(tl.retire(&c, 0ULL, 1000ULL) == 0ULL);
        assert(tl.retire(&c, 5000ULL, 5000ULL) == 0ULL);
        assert(tl.retire(&c, 5000ULL, 4000ULL) == 0ULL);
        // Single job spanning 10 s is clamped to kMaxSingleJobNs (2 s).
        assert(tl.retire(&c, 1000ULL, 10000001000ULL) == kMaxSingleJobNs);
        assert(c.readAccumulatedGpuNs() == kMaxSingleJobNs);
        // Earlier-ended job after cursor does not underflow or credit negative time.
        assert(tl.retire(&c, 2000ULL, 50000ULL) == 0ULL);
        assert(c.readAccumulatedGpuNs() == kMaxSingleJobNs);
    }

    // 5. Queue count clamp (0 -> 1, >1 preserved).
    {
        ClientLedger c{};
        c.init(88, "QueueApp");
        c.setQueueCount(0u);
        assert(c.readQueueCount() == 1u);
        c.setQueueCount(4u);
        assert(c.readQueueCount() == 4u);
    }

    // 6. Immortal LedgerPool lifetime & generation ABA safety (OSSerializer after free/reuse).
    {
        static LedgerPool pool{};
        uint64_t g1 = 0;
        ClientSlot *s1 = pool.acquire(500, "Safari", g1);
        assert(s1 != nullptr && LedgerPool::isLiveGen(g1));

        RingTimeline tl{};
        assert(tl.retireSlot(s1, g1, 1000ULL, 6000ULL) == 5000ULL);
        uint64_t gpuNs = 0;
        uint32_t qCnt = 0;
        assert(LedgerPool::readSnapshot(s1, g1, gpuNs, qCnt) && gpuNs == 5000ULL && qCnt == 1u);

        // Client enters clientClose() -> markClosing() stops OSSerializer & retire while
        // preventing slot reuse until free() runs!
        pool.markClosing(s1, g1);
        assert(!LedgerPool::readSnapshot(s1, g1, gpuNs, qCnt));
        assert(tl.retireSlot(s1, g1, 6500ULL, 7000ULL) == 500ULL);
        // Pending coalition drain from racing run() still reads s1's own unrecycled slot safely!
        assert(s1->ledger.drainPendingCoalitionNs() == 5000ULL);
        // Acquiring another client while s1 is CLOSING MUST NOT reuse s1!
        uint64_t gOther = 0;
        ClientSlot *sOther = pool.acquire(600, "Other", gOther);
        assert(sOther != nullptr && sOther != s1);
        pool.release(sOther, gOther);

        // Client reaches free() -> release() transitions CLOSING -> FREE; double release is idempotent.
        pool.release(s1, g1);
        pool.release(s1, g1);

        // Stale OSSerializer holding (s1, g1) reads cleanly without UAF and sees stale=false!
        assert(!LedgerPool::readSnapshot(s1, g1, gpuNs, qCnt));
        // Late retire against released slot does not mutate counters.
        assert(tl.retireSlot(s1, g1, 7000ULL, 9000ULL) == 2000ULL);

        // New client reuses the same physical slot with a strictly higher generation g2 != g1.
        uint64_t g2 = 0;
        ClientSlot *s2 = pool.acquire(900, "Finder", g2);
        assert(s2 == s1 && g2 != g1 && LedgerPool::isLiveGen(g2));
        // Stale OSSerializer holding g1 STILL sees false (zero ABA cross-client leakage)!
        assert(!LedgerPool::readSnapshot(s1, g1, gpuNs, qCnt));
        // Fresh client reads 0 ns (cleanly reset).
        assert(LedgerPool::readSnapshot(s2, g2, gpuNs, qCnt) && gpuNs == 0ULL && qCnt == 1u);
        // Stale double-release with g1 CANNOT release g2's live slot!
        pool.release(s1, g1);
        assert(LedgerPool::readSnapshot(s2, g2, gpuNs, qCnt));
        pool.release(s2, g2);
    }

    puts("PASS gaokun_gpu_appusage_host");
    return 0;
}
