// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "../gpu/native/GaokunPerProcPace.h"
#include <cassert>
#include <cstdio>

int main() {
    // 1. Fence ordering and 32-bit wraparound.
    assert(!gkpace::ringBusy(0, 0));
    assert(!gkpace::ringBusy(10, 0));
    assert(!gkpace::ringBusy(10, 10));
    assert(!gkpace::ringBusy(11, 10));
    assert(gkpace::ringBusy(9, 10));
    assert(gkpace::ringBusy(0xffffffffu, 1u));
    assert(!gkpace::ringBusy(1u, 1u));
    assert(!gkpace::ringBusy(2u, 0xffffffffu));
    assert(gkpace::ringBusy(0xfffffffeu, 0xffffffffu));

    // 2. Bounded wait-budget calculation and clock safety.
    assert(gkpace::waitLeftUs(1000, 1000, 50000) == 50000);
    assert(gkpace::waitLeftUs(1000, 11000, 50000) == 40000);
    assert(gkpace::waitLeftUs(1000, 51000, 50000) == 0);
    assert(gkpace::waitLeftUs(1000, 99999, 50000) == 0);
    assert(gkpace::waitLeftUs(1000, 999, 50000) == 0); // backwards clock fails closed
    assert(gkpace::waitLeftUs(1000, 1000, 0) == 0);
    assert(gkpace::waitLeftUs(UINT64_MAX - 10, UINT64_MAX, 50) == 40);

    // 3. Fast path: idle ring performs zero clock reads and zero sleeps.
    {
        unsigned clockCalls = 0, pauseCalls = 0;
        const unsigned sleeps = gkpace::throttleForeign(
            [&]() -> uint64_t { ++clockCalls; return 1000; },
            [&](uint32_t &epoch) { epoch = 7; return gkpace::ringBusy(42, 42); },
            [&](uint32_t, uint32_t) { ++pauseCalls; return true; });
        assert(sleeps == 0 && clockCalls == 0 && pauseCalls == 0);
    }

    // 4. Normal completion: yields across 3 wakeups until foreign job completes.
    {
        uint64_t t = 5000;
        uint32_t done = 100, submitted = 101, curEpoch = 10;
        uint32_t lastEpochSeen = 0, lastLeftSeen = 0;
        const unsigned sleeps = gkpace::throttleForeign(
            [&]() { return t; },
            [&](uint32_t &epoch) {
                epoch = curEpoch;
                return gkpace::ringBusy(done, submitted);
            },
            [&](uint32_t epoch, uint32_t left) {
                lastEpochSeen = epoch;
                lastLeftSeen = left;
                t += 8000;
                ++curEpoch;
                if (curEpoch == 13) done = 101;
                return true;
            },
            50000);
        assert(sleeps == 3);
        assert(lastEpochSeen == 12);
        assert(lastLeftSeen == 50000 - 16000);
    }

    // 5. Compositor priority: while WebGL sleeps for foreign job 101, WindowServer
    //    queues compositor frame 102; WebGL continues yielding until 102 also finishes.
    {
        uint64_t t = 10000;
        uint32_t done = 100, submitted = 101, curEpoch = 1;
        unsigned step = 0;
        const unsigned sleeps = gkpace::throttleForeign(
            [&]() { return t; },
            [&](uint32_t &epoch) {
                epoch = curEpoch;
                return gkpace::ringBusy(done, submitted);
            },
            [&](uint32_t, uint32_t) {
                ++step;
                t += 5000;
                ++curEpoch;
                if (step == 1) {
                    // WindowServer submits 102 while foreign job 101 finishes.
                    submitted = 102;
                    done = 101;
                } else if (step == 2) {
                    // Compositor frame 102 finishes -> ring idle.
                    done = 102;
                }
                return true;
            },
            50000);
        assert(sleeps == 2 && done == 102 && submitted == 102);
    }

    // 6. Multi-client contention: two foreign clients wake on the same completion;
    //    client A submits 202 under the lock, so client B sees ringBusy and sleeps again.
    {
        uint32_t done = 201, submitted = 201;
        // Client A acquires lock first: idle -> submits 202.
        const unsigned sleepsA = gkpace::throttleForeign(
            []() -> uint64_t { return 1000; },
            [&](uint32_t &epoch) { epoch = 1; return gkpace::ringBusy(done, submitted); },
            [](uint32_t, uint32_t) { return true; });
        assert(sleepsA == 0);
        submitted = 202;

        // Client B acquires lock next: sees 202 in flight -> must yield until 202 completes.
        uint64_t t = 2000;
        const unsigned sleepsB = gkpace::throttleForeign(
            [&]() { return t; },
            [&](uint32_t &epoch) { epoch = 2; return gkpace::ringBusy(done, submitted); },
            [&](uint32_t, uint32_t) { t += 1000; done = 202; return true; });
        assert(sleepsB == 1);
    }

    // 7. Budget cap: wedged GPU never blocks forever.
    {
        uint64_t t = 0;
        const unsigned sleeps = gkpace::throttleForeign(
            [&]() { return t; },
            [&](uint32_t &epoch) { epoch = 1; return gkpace::ringBusy(5, 6); },
            [&](uint32_t, uint32_t left) {
                assert(left > 0 && left <= gkpace::kForeignBudgetUs);
                t += 1000;
                return true;
            },
            5000);
        assert(sleeps == 5 && t == 5000);
    }

    // 8. Connection close or ring poison during sleep exits immediately.
    {
        uint64_t t = 100;
        bool live = true;
        const unsigned sleeps = gkpace::throttleForeign(
            [&]() { return t; },
            [&](uint32_t &epoch) {
                if (!live) return false;
                epoch = 3;
                return gkpace::ringBusy(1, 2);
            },
            [&](uint32_t, uint32_t) {
                t += 500;
                live = false;
                return true;
            });
        assert(sleeps == 1);
    }

    // 9. Non-sleepable caller exits cleanly without spinning.
    {
        unsigned pauseCalls = 0;
        const unsigned sleeps = gkpace::throttleForeign(
            []() -> uint64_t { return 100; },
            [](uint32_t &epoch) { epoch = 9; return gkpace::ringBusy(1, 2); },
            [&](uint32_t, uint32_t) { ++pauseCalls; return false; });
        assert(sleeps == 0 && pauseCalls == 1);
    }

    std::puts("PASS per-process ring backpressure");
    return 0;
}
