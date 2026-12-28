// SPDX-License-Identifier: BSD-2-Clause-Patent
// Backpressure for per-process (non-compositor) GPU submissions on the single
// non-preemptive Adreno 690 CP FIFO ring.
//
// Without a depth limit, a heavy WebGL/Metal app can enqueue several tens of
// milliseconds of work ahead of WindowServer, exhausting LivePanel::catchUp()'s
// 32 ms ScanFence budget and starving desktop presentation until the app exits.
// Keeping per-process submissions behind an idle ring bounds FIFO latency to at
// most one foreign job while still letting the CPU encode frame N+1 during
// frame N and never throttling the compositor itself.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace gkpace {

// Upper bound on a single per-process backpressure wait so a wedged GPU ring
// can never hang a submitter indefinitely (WaitFence / ring poison handle it).
constexpr uint32_t kForeignBudgetUs = 250000u;

inline bool fencePassed(uint32_t observed, uint32_t target) {
    return static_cast<int32_t>(observed - target) >= 0;
}

inline bool ringBusy(uint32_t observed, uint32_t submitted) {
    return submitted != 0u && !fencePassed(observed, submitted);
}

inline uint32_t waitLeftUs(uint64_t arrival, uint64_t now,
                           uint32_t budget = kForeignBudgetUs) {
    if (!budget || now < arrival || now - arrival >= budget) return 0u;
    return budget - static_cast<uint32_t>(now - arrival);
}

// Called with g.lock held.
// - busy(epoch) checks connection/ring health, yields to any active display
//   handoff/scanFence, captures the flush epoch BEFORE sampling the hardware
//   fence, and returns true iff the single CP FIFO ring still has uncompleted
//   work ahead of this per-process submit.
// - pause(epoch, leftUs) drops g.lock, notifies display gate waiters, sleeps
//   bounded by leftUs on the flush epoch, reacquires g.lock, and returns false
//   only if the caller cannot sleep.
// Returns the number of sleep iterations performed.
template <class Clock, class Busy, class Pause>
inline unsigned throttleForeign(Clock now, Busy busy, Pause pause,
                                uint32_t budget = kForeignBudgetUs) {
    if (!budget) return 0u;
    uint32_t epoch = 0u;
    if (!busy(epoch)) return 0u;
    const uint64_t arrival = now();
    unsigned sleeps = 0u;
    for (;;) {
        const uint32_t left = waitLeftUs(arrival, now(), budget);
        if (!left || !pause(epoch, left)) break;
        ++sleeps;
        if (!busy(epoch)) break;
    }
    return sleeps;
}

} // namespace gkpace
