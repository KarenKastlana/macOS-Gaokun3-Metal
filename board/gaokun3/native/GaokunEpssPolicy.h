// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

// SC8280XP EPSS dynamic frequency governor (pure C++, host-testable).
// Scales across the three verified cluster OPP tiers:
//   0 = idle / thermal limit (1.11 / 1.29 / 1.27 GHz)
//   1 = normal               (1.67 / 1.75 / 1.69 GHz)
//   2 = foreground / boost   (2.11 / 2.40 / 1.69 GHz)
namespace gkepss {

constexpr uint32_t kThermalHotDeciC      = 720u;
constexpr uint32_t kThermalCoolDeciC     = 630u;
constexpr uint64_t kInputBoostHoldMs     = 1500u;
constexpr uint64_t kRenderBoostHoldMs    = 600u;
constexpr uint64_t kLoadBoostHoldMs      = 500u;
constexpr uint64_t kNormalCooldownMs     = 1500u;
constexpr uint32_t kRenderBoostFrames    = 3u;
// Measured via host_statistics(HOST_CPU_LOAD_INFO) across all 8 cores (0..1000).
// True desktop idle on SC8280XP measures ~67-80 permille; 1 full core adds +125.
// Smoothed with a 1/2 EWMA plus Schmitt-trigger hysteresis to prevent 0<->1 chatter.
constexpr uint32_t kNormalEnterPermille  = 125u;  // ~12.5% (~1.0 core total) enters tier 1
constexpr uint32_t kNormalExitPermille   = 95u;   // ~9.5% hysteresis floor to exit tier 1
constexpr uint32_t kBoostEnterPermille   = 190u;  // ~19.0% (~1.5 cores total) enters tier 2
constexpr uint32_t kStandbyBusyPermille  = 250u;  // heavy background compute while panel off
constexpr uint32_t kMinTickWindow        = 16u;   // >= 16 aggregate ticks (~20 ms across 8 cores)

struct CpuTicks {
    uint32_t user = 0;
    uint32_t sys = 0;
    uint32_t idle = 0;
    uint32_t nice = 0;
};

struct CpuSampler {
    bool initialized = false;
    bool hasSample = false;
    CpuTicks prev{};
    uint32_t lastBusyPermille = 0;

    uint32_t update(const CpuTicks &cur) {
        if (!initialized) {
            initialized = true;
            prev = cur;
            lastBusyPermille = 0;
            return 0;
        }
        const uint64_t dUser = uint32_t(cur.user - prev.user);
        const uint64_t dSys  = uint32_t(cur.sys  - prev.sys);
        const uint64_t dIdle = uint32_t(cur.idle - prev.idle);
        const uint64_t dNice = uint32_t(cur.nice - prev.nice);
        const uint64_t busy  = dUser + dSys + dNice;
        const uint64_t total = busy + dIdle;
        if (total < kMinTickWindow) return lastBusyPermille;
        prev = cur;
        const uint32_t raw = uint32_t((busy * 1000ULL + total / 2ULL) / total);
        if (!hasSample) {
            hasSample = true;
            lastBusyPermille = raw;
        } else {
            lastBusyPermille = (lastBusyPermille + raw + 1u) / 2u;
        }
        return lastBusyPermille;
    }
};

struct Sample {
    uint64_t nowMs = 0;
    uint32_t tempDeciC = 0;
    uint32_t inputSeq = 0;
    uint32_t frameDelta = 0;
    uint32_t busyPermille = 0;
    bool panelOff = false;
    bool staticPin = false;
};

struct Decision {
    unsigned tier = 0;
    unsigned mode = 7;
    bool hot = false;
    bool sensorBad = false;
};

struct Governor {
    bool initialized = false;
    bool hot = false;
    bool wasPanelOff = false;
    uint32_t lastInputSeq = 0;
    uint64_t boostUntilMs = 0;
    uint64_t normalUntilMs = 0;
    unsigned currentTier = 2u;

    static void extend(uint64_t &deadline, uint64_t target) {
        if (target > deadline) deadline = target;
    }

    Decision step(const Sample &s) {
        if (!initialized) {
            initialized = true;
            lastInputSeq = s.inputSeq;
            boostUntilMs = s.nowMs + kInputBoostHoldMs;
            normalUntilMs = boostUntilMs + kNormalCooldownMs;
        }

        const bool sensorBad = (s.tempDeciC == 0u);
        if (s.tempDeciC >= kThermalHotDeciC) hot = true;
        if (s.tempDeciC > 0u && s.tempDeciC <= kThermalCoolDeciC) hot = false;

        const bool newInput = (s.inputSeq != lastInputSeq);
        lastInputSeq = s.inputSeq;

        if (sensorBad || hot) {
            currentTier = 0u;
            return {0u, sensorBad ? 7u : 4u, hot, sensorBad};
        }

        if (s.staticPin) {
            currentTier = 2u;
            return {2u, 3u, false, false};
        }

        if (s.panelOff) {
            // Display is blanked: shed boost holds and stay at idle (or normal under heavy compute).
            wasPanelOff = true;
            boostUntilMs = s.nowMs;
            normalUntilMs = s.nowMs;
            currentTier = s.busyPermille >= kStandbyBusyPermille ? 1u : 0u;
            return {currentTier, currentTier + 1u, false, false};
        }

        if (wasPanelOff) {
            wasPanelOff = false;
            extend(boostUntilMs, s.nowMs + kRenderBoostHoldMs);
            extend(normalUntilMs, s.nowMs + kRenderBoostHoldMs + kNormalCooldownMs);
        }

        if (newInput) {
            extend(boostUntilMs, s.nowMs + kInputBoostHoldMs);
            extend(normalUntilMs, s.nowMs + kInputBoostHoldMs + kNormalCooldownMs);
        }
        if (s.frameDelta >= kRenderBoostFrames) {
            extend(boostUntilMs, s.nowMs + kRenderBoostHoldMs);
            extend(normalUntilMs, s.nowMs + kRenderBoostHoldMs + kNormalCooldownMs);
        }
        if (s.busyPermille >= kBoostEnterPermille) {
            extend(boostUntilMs, s.nowMs + kLoadBoostHoldMs);
            extend(normalUntilMs, s.nowMs + kLoadBoostHoldMs + kNormalCooldownMs);
        }

        const uint32_t normalThresh = currentTier >= 1u ? kNormalExitPermille : kNormalEnterPermille;
        unsigned want = 0u;
        if (s.nowMs < boostUntilMs) {
            want = 2u;
        } else if (s.frameDelta > 0u || s.busyPermille >= normalThresh || s.nowMs < normalUntilMs) {
            want = 1u;
        }
        currentTier = want;
        return {want, want + 1u, false, false};
    }

    bool allowEarlyWake(bool staticPin, bool panelOff) const {
        return !hot && !staticPin && (panelOff || currentTier < 2u);
    }
    bool allowEarlyInputWake(bool staticPin, bool panelOff) const {
        return allowEarlyWake(staticPin, panelOff);
    }
};

} // namespace gkepss
