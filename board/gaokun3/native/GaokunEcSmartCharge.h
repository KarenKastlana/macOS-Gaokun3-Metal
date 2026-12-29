// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure C++17 host-testable Huawei MateBook E Go (gaokun3) EC charge threshold
// (0x02/0xE3 SBCM write & 0x02/0xE4 GBCM read) validator, readback verifier,
// and fail-safe state machine.
// Protocol verified against mainline Linux & real Huawei EC fw=0x303 (Batches 17 & 23):
//   - drivers/power/supply/huawei-gaokun-battery.c:361-403 (charge_control_*_threshold
//     uses ONLY 0xE3/0xE4 RMW preserving delay=e4[1], mode=1 NO_DELAY_MODE, 0<start<end<=100;
//     factory full-charge tuple is {0x01, 0x48, 0x5F, 0x64} = 95..100%).
//   - 0xE5/0xE6 (SBAC/GBAC adaptive charge) is orthogonal and NEVER touched here.
// Strictly integer-only (-mgeneral-regs-only safe for XNU kernel builds).
#pragma once

#include <stddef.h>
#include <stdint.h>
#if defined(KERNEL)
#include <libkern/libkern.h>
#else
#include <stdio.h>
#endif

namespace gaokun_ec {

constexpr uint8_t kEcSmartChargeGroup       = 0x02U;
constexpr uint8_t kEcSmartChargeDataWrite   = 0xE3U; // SBCM: 4B {mode, delay, start, end}
constexpr uint8_t kEcSmartChargeDataRead    = 0xE4U; // GBCM: 4B readback

constexpr size_t  kSmartChargeDataBytes     = 4U;

constexpr uint8_t kSmartChargeModeNoDelay   = 0x01U;
constexpr uint8_t kSmartChargeModeDelay     = 0x04U;
constexpr uint8_t kSmartChargeDefaultDelay  = 0x48U; // 72h factory delay preserved in RMW

// Safe write bounds: never permit programmed thresholds below 50% or start >= end.
constexpr uint8_t kSmartChargeMinEndPct     = 50U;
constexpr uint8_t kSmartChargeMaxEndPct     = 100U;
constexpr uint8_t kSmartChargeHysteresis    = 5U;
constexpr uint8_t kSmartChargeMinStartPct   = kSmartChargeMinEndPct - kSmartChargeHysteresis;

// Bounded read-only probe retries so persistent 0xE4 errors never spam EC at 4 Hz.
constexpr uint32_t kSmartChargeMaxProbeRetries = 4U;

enum class SmartChargeResult : int {
    Ok             = 0,
    BusError       = -5,
    InvalidArg     = -22,
    NotEnabled     = -45,
    VerifyMismatch = -71,
};

struct SmartChargeConfig {
    bool    limitActive = false; // true iff endPct < 100
    uint8_t mode        = kSmartChargeModeNoDelay;
    uint8_t delayHours  = kSmartChargeDefaultDelay;
    uint8_t startPct    = 95U;
    uint8_t endPct      = 100U;
};

struct SmartChargeReadback {
    bool    valid = false;
    uint8_t data[kSmartChargeDataBytes] = {};
};

struct SmartChargeState {
    bool                featureEnabled = false;
    bool                hwVerified     = false;
    bool                limitActive    = false;
    uint8_t             startPct       = 95U;
    uint8_t             endPct         = 100U;
    int                 lastError      = 0;
    uint32_t            applyCount     = 0U;
    uint32_t            verifyFailures = 0U;
    SmartChargeReadback lastReadback{};
};

// Parse `gk-smart-chg` boot-arg fail-closed:
//   0        -> feature disabled (zero 0xE3/0xE4 bus traffic)
//   1        -> feature enabled (read-only boot probe + runtime set_charge_limit)
//   50..100  -> feature enabled + apply initial threshold target at boot
//   other    -> rejected fail-closed (feature disabled, never risk bricking charging)
inline void parseSmartChargeBootArg(uint32_t rawArg, bool &outEnabled, uint8_t &outBootTargetPct) {
    outEnabled = false;
    outBootTargetPct = 0U;
    if (rawArg == 1U) {
        outEnabled = true;
    } else if (rawArg >= kSmartChargeMinEndPct && rawArg <= kSmartChargeMaxEndPct) {
        outEnabled = true;
        outBootTargetPct = static_cast<uint8_t>(rawArg);
    }
}

// Strict programmed-range invariant: 45 <= start < end <= 100 (never start == end!).
constexpr bool isValidSmartChargeWriteRange(uint8_t startPct, uint8_t endPct) {
    return endPct >= kSmartChargeMinEndPct &&
           endPct <= kSmartChargeMaxEndPct &&
           startPct >= kSmartChargeMinStartPct &&
           startPct < endPct;
}

// Hardware readback invariant (per Linux huawei-gaokun-battery.c): 0 < start < end <= 100.
constexpr bool isValidSmartChargeHwRange(uint8_t startPct, uint8_t endPct) {
    return startPct > 0U && startPct < endPct && endPct <= kSmartChargeMaxEndPct;
}

// Map single target limit percentage (50..100) into Huawei EC 0xE3 NO_DELAY_MODE parameters.
// Rejects out-of-range targets (< 50 or > 100) rather than silently clamping.
constexpr bool planChargeLimit(uint8_t targetEndPct, SmartChargeConfig &out,
                               uint8_t preservedDelay = kSmartChargeDefaultDelay) {
    if (targetEndPct < kSmartChargeMinEndPct || targetEndPct > kSmartChargeMaxEndPct) {
        return false;
    }
    const uint8_t delay = (preservedDelay != 0U) ? preservedDelay : kSmartChargeDefaultDelay;
    out.mode       = kSmartChargeModeNoDelay;
    out.delayHours = delay;
    if (targetEndPct == kSmartChargeMaxEndPct) {
        out.limitActive = false;
        out.startPct    = 95U;
        out.endPct      = 100U;
    } else {
        out.limitActive = true;
        out.startPct    = static_cast<uint8_t>(targetEndPct - kSmartChargeHysteresis);
        out.endPct      = targetEndPct;
    }
    return isValidSmartChargeWriteRange(out.startPct, out.endPct);
}

inline void encodeSmartChargeData(const SmartChargeConfig &cfg, uint8_t out4[kSmartChargeDataBytes]) {
    out4[0] = cfg.mode;
    out4[1] = cfg.delayHours;
    out4[2] = cfg.startPct;
    out4[3] = cfg.endPct;
}

inline bool decodeSmartChargeData(const uint8_t raw[kSmartChargeDataBytes], SmartChargeConfig &out) {
    if (!raw) return false;
    const uint8_t mode  = raw[0];
    const uint8_t delay = raw[1];
    const uint8_t start = raw[2];
    const uint8_t end   = raw[3];
    if (mode != kSmartChargeModeNoDelay && mode != kSmartChargeModeDelay) return false;
    if (!isValidSmartChargeHwRange(start, end)) return false;
    out.mode        = mode;
    out.delayHours  = delay;
    out.startPct    = start;
    out.endPct      = end;
    out.limitActive = (end < kSmartChargeMaxEndPct);
    return true;
}

constexpr bool matchesDesiredReadback(const SmartChargeConfig &want,
                                      const SmartChargeConfig &actual) {
    return actual.mode == want.mode &&
           actual.startPct == want.startPct &&
           actual.endPct == want.endPct &&
           actual.limitActive == want.limitActive;
}

// Read-only probe of current EC 0xE4 (GBCM) threshold tuple (never touches 0xE5/0xE6).
template <class ReadDataFn>
inline SmartChargeResult probeCurrentSmartCharge(ReadDataFn &&readData,
                                                 SmartChargeConfig &out,
                                                 SmartChargeReadback *rawOut = nullptr) {
    uint8_t raw[kSmartChargeDataBytes] = {};
    if (readData(raw) != 0) return SmartChargeResult::BusError;
    if (rawOut) {
        rawOut->valid = true;
        for (size_t i = 0U; i < kSmartChargeDataBytes; ++i) rawOut->data[i] = raw[i];
    }
    if (!decodeSmartChargeData(raw, out)) return SmartChargeResult::VerifyMismatch;
    return SmartChargeResult::Ok;
}

// Strict Linux-aligned 0xE4 -> 0xE3 -> 0xE4 RMW charge limit write with fail-safe rollback:
//   - Never touches 0xE5/0xE6 (SBAC/GBAC adaptive charge is orthogonal on fw=0x303).
//   - Preserves firmware delay byte e4[1] (defaulting to 0x48 if zero).
//   - For targetEndPct == 100: writes factory full-charge tuple {0x01, delay, 95, 100}
//     (proceeding even if the initial pre-read fails so recovery to 100% is never blocked)
//     and verifies 0xE4 readback matches {0x01, *, 95, 100}.
//   - For targetEndPct in 50..99: requires clean pre-read of 0xE4, writes {0x01, delay, L-5, L},
//     and verifies 0xE4 readback; on ANY write/readback/verify failure, issues fail-safe
//     0xE3 rollback to {0x01, delay, 95, 100} so charging can never lock at a corrupt threshold.
template <class ReadDataFn, class WriteDataFn>
inline SmartChargeResult applyChargeLimitSafe(uint8_t targetEndPct,
                                              ReadDataFn &&readData,
                                              WriteDataFn &&writeData,
                                              SmartChargeConfig &verifiedOut,
                                              SmartChargeReadback *rawOut = nullptr) {
    SmartChargeConfig want{};
    if (!planChargeLimit(targetEndPct, want)) {
        return SmartChargeResult::InvalidArg;
    }

    uint8_t delay = kSmartChargeDefaultDelay;
    uint8_t curE4[kSmartChargeDataBytes] = {};
    const int preRc = readData(curE4);
    if (preRc == 0) {
        if (curE4[1] != 0U) delay = curE4[1];
    } else if (want.limitActive) {
        // Require a healthy bus pre-read before narrowing charging below 100%.
        return SmartChargeResult::BusError;
    }

    (void)planChargeLimit(targetEndPct, want, delay);
    uint8_t payload[kSmartChargeDataBytes] = {};
    encodeSmartChargeData(want, payload);

    auto rollbackFullCharge = [&]() {
        if (!want.limitActive) return;
        const uint8_t fullTuple[kSmartChargeDataBytes] = {
            kSmartChargeModeNoDelay, delay, 95U, 100U,
        };
        (void)writeData(fullTuple);
    };

    if (writeData(payload) != 0) {
        rollbackFullCharge();
        return SmartChargeResult::BusError;
    }

    uint8_t rbData[kSmartChargeDataBytes] = {};
    if (readData(rbData) != 0) {
        rollbackFullCharge();
        return SmartChargeResult::BusError;
    }
    if (rawOut) {
        rawOut->valid = true;
        for (size_t i = 0U; i < kSmartChargeDataBytes; ++i) rawOut->data[i] = rbData[i];
    }

    SmartChargeConfig actual{};
    if (!decodeSmartChargeData(rbData, actual) || !matchesDesiredReadback(want, actual)) {
        rollbackFullCharge();
        return SmartChargeResult::VerifyMismatch;
    }

    verifiedOut = actual;
    return SmartChargeResult::Ok;
}

inline size_t formatSmartChargeStatus(const SmartChargeState &st, char *buf, size_t cap) {
    if (!buf || cap == 0U) return 0U;
    const int n = snprintf(
        buf, cap,
        "en=%u ver=%u lim=%u range=%u..%u rc=%d apply=%u fail=%u rb=(%u:%02x,%02x,%02x,%02x)",
        st.featureEnabled ? 1U : 0U, st.hwVerified ? 1U : 0U,
        st.limitActive ? 1U : 0U, unsigned(st.startPct), unsigned(st.endPct),
        st.lastError, st.applyCount, st.verifyFailures,
        st.lastReadback.valid ? 1U : 0U,
        unsigned(st.lastReadback.data[0]), unsigned(st.lastReadback.data[1]),
        unsigned(st.lastReadback.data[2]), unsigned(st.lastReadback.data[3]));
    return (n > 0 && static_cast<size_t>(n) < cap) ? static_cast<size_t>(n) : 0U;
}

// Bounded retry/backoff scheduler for read-only 0xE4 probes on ecBatteryThread (250 ms/tick).
struct SmartChargeProbeScheduler {
    uint32_t attempts = 0U;
    uint32_t nextAllowedTick = 0U;

    void reset() {
        attempts = 0U;
        nextAllowedTick = 0U;
    }

    constexpr bool shouldProbe(uint32_t tick, bool hwVerified) const {
        return !hwVerified && attempts < kSmartChargeMaxProbeRetries && tick >= nextAllowedTick;
    }

    void recordResult(uint32_t tick, bool ok) {
        if (ok) {
            attempts = 0U;
            nextAllowedTick = tick;
            return;
        }
        ++attempts;
        const uint32_t shift = attempts > 3U ? 3U : attempts;
        nextAllowedTick = tick + (10U << shift); // 20 (5s), 40 (10s), 80 (20s)
    }
};

} // namespace gaokun_ec
