// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure C++ host-testable helper for AGXAccelerator PerformanceStatistics.
#pragma once
#include <stdint.h>

namespace gaokun::perfstats {

constexpr uint32_t kGpuCoreCount = 8u;
constexpr uint64_t kPublishIntervalUs = 500000ULL; // 2 Hz max IORegistry churn

struct Snapshot {
    uint32_t deviceUtilPct = 0u;
    uint32_t rendererUtilPct = 0u;
    uint32_t tilerUtilPct = 0u;
    uint64_t inUseBytes = 0ULL;
    uint64_t allocBytes = 0ULL;
    uint32_t recoveryCount = 0u;
};

inline Snapshot compute(unsigned busyPct, bool busyValid,
                        uint32_t poolUsedMiB, uint64_t poolBytes,
                        uint32_t recoveries, uint32_t prevUtilPct = 0u) {
    Snapshot s{};
    const uint32_t clamped = busyValid ? (busyPct > 100u ? 100u : uint32_t(busyPct))
                                       : (prevUtilPct > 100u ? 100u : prevUtilPct);
    s.deviceUtilPct = clamped;
    s.rendererUtilPct = clamped;
    s.tilerUtilPct = clamped;
    s.inUseBytes = uint64_t(poolUsedMiB) << 20;
    s.allocBytes = s.inUseBytes > poolBytes ? s.inUseBytes : poolBytes;
    s.recoveryCount = recoveries;
    return s;
}

struct Throttle {
    uint64_t lastPublishUs = 0ULL;
    uint32_t lastUtilPct = 0u;
    bool initialized = false;

    bool shouldPublish(uint64_t nowUs, bool force = false) {
        if (force || !initialized) {
            initialized = true;
            lastPublishUs = nowUs;
            return true;
        }
        if (nowUs >= lastPublishUs && (nowUs - lastPublishUs) >= kPublishIntervalUs) {
            lastPublishUs = nowUs;
            return true;
        }
        return false;
    }
};

} // namespace gaokun::perfstats
