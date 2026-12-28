// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>
#include "GaokunEpss.h"

// SC8280XP EPSS dynamic frequency governor (pure C++, host-testable).
// Combines:
//   - 6-gear hardware LUT ladder (built via slotCeil, excluding single-core boost)
//   - 120 Hz / 60 Hz frame-deadline closed loop + input pre-boost + CPU busy EWMA
//   - Progressive CPU/GPU joint thermal caps with 2.5 C release hysteresis
//   - GPU-priority thermal yield (caps CPU to Gear 3 when GPU is heavy & >=57.5 C)
//   - Hardware LMh anti-windup (freezes Burst chase when observedBig < requestedBig)
//   - Panel-off standby with instant early wake on unblank
namespace gkepss {

constexpr unsigned kGearCount            = 6u;
constexpr unsigned kQuietGear            = 0u; // ~0.80 / 0.90 GHz + L3 floor
constexpr unsigned kLightGear            = 1u; // ~1.11 / 1.29 / 1.27 GHz
constexpr unsigned kBalancedGear         = 2u; // ~1.45 / 1.55 / 1.48 GHz
constexpr unsigned kNormalGear           = 3u; // ~1.67 / 1.75 / 1.69 GHz (GPU thermal yield cap)
constexpr unsigned kForegroundGear       = 4u; // ~2.11 / 2.40 / 1.69 GHz (interactive / gkfq=2 pin)
constexpr unsigned kBurstGear            = 5u; // max valid all-core LUT (cool & non-LMh only)

constexpr uint32_t kFrame120GapMaxUs     = 11500u;
constexpr uint32_t kFrame120TargetUs     = 5800u;
constexpr uint32_t kFrame120OverUs       = 7200u;
constexpr uint32_t kFrame60TargetUs      = 11500u;
constexpr uint32_t kFrame60OverUs        = 14500u;
constexpr uint32_t kCalmFrameCount       = 4u;
constexpr uint32_t kBurstReleaseFrames   = 4u;

constexpr uint64_t kInputBoostHoldMs     = 150u;
constexpr uint64_t kUnblankBoostHoldMs   = 600u;
constexpr uint64_t kFrameBoostHoldMs     = 500u;
constexpr uint64_t kLoadBoostHoldMs      = 500u;
constexpr uint64_t kNormalCooldownMs     = 1200u;
constexpr uint64_t kQuietFrameIdleMs     = 100u;
constexpr uint64_t kQuietStepDecayMs     = 60u;
constexpr uint64_t kUnmeasuredStepDecayMs = 120u;

// Progressive joint CPU/GPU thermal cap thresholds (0.1 C) with 2.5 C release hysteresis.
constexpr uint32_t kThermCap4Enter       = 610u; // >= 61.0 C -> cap Gear 4
constexpr uint32_t kThermCap4Exit        = 585u;
constexpr uint32_t kThermCap3Enter       = 650u; // >= 65.0 C -> cap Gear 3
constexpr uint32_t kThermCap3Exit        = 625u;
constexpr uint32_t kThermCap2Enter       = 690u; // >= 69.0 C -> cap Gear 2
constexpr uint32_t kThermCap2Exit        = 665u;
constexpr uint32_t kThermCap1Enter       = 730u; // >= 73.0 C -> cap Gear 1 (hot)
constexpr uint32_t kThermCap1Exit        = 705u;

// GPU-priority thermal yield: when Adreno 690 runs heavy (Level >= 5) near its
// 60.0 C Warm wall while CPU flush isn't bottlenecked, cap CPU at Gear 3.
constexpr uint32_t kGpuYieldLevel        = 5u;
constexpr uint32_t kGpuYieldTempEnter    = 575u; // 57.5 C
constexpr uint32_t kGpuYieldTempExit     = 555u; // 55.5 C
constexpr uint32_t kGpuYieldFlushMaxUs   = 2500u;
constexpr uint32_t kGpuYieldFlushRelease = 3500u;

// Hardware LMh anti-windup delta (kHz) and latched backoff cooldown (ms).
constexpr uint32_t kLmhGapKHz            = 100000u;
constexpr uint64_t kLmhHoldMs            = 1000u;
constexpr uint64_t kLmhMaxHoldMs         = 4000u;
constexpr uint64_t kLmhProbeWindowMs     = 200u;

// Measured via host_statistics(HOST_CPU_LOAD_INFO) across all 8 cores (0..1000).
// True desktop idle on SC8280XP measures ~67-80 permille; 1 full core adds +125.
constexpr uint32_t kNormalEnterPermille  = 125u;
constexpr uint32_t kNormalExitPermille   = 95u;
constexpr uint32_t kBoostEnterPermille   = 190u;
constexpr uint32_t kBurstEnterPermille   = 280u;
constexpr uint32_t kStandbyBusyPermille  = 300u;
constexpr uint32_t kStandbyExitPermille  = 160u;
constexpr uint64_t kStandbyHoldMs        = 600u;
constexpr uint32_t kMinTickWindow        = 16u;

struct GearTarget {
    unsigned eSlot = 0, pSlot = 0, lSlot = 0;
    unsigned eKHz = 0, pKHz = 0, lKHz = 0;
};

struct PerfLadder {
    GearTarget gear[kGearCount]{};
    bool valid = false;

    bool build(const Table &little, const Table &big, const Table &l3) {
        valid = false;
        if (!little.count || !big.count || !l3.count) return false;
        const unsigned lFloor = l3.original[0] < l3.count ? l3.original[0] : 0u;
        const unsigned lFloorKHz = l3.level[lFloor];
        if (!lFloorKHz) return false;

        constexpr struct { unsigned e, p, l; } kTargets[kGearCount] = {
            { 800000u,  900000u, 1267200u}, // Gear 0: Quiet / energy-knee idle
            {1113600u, 1286400u, 1267200u}, // Gear 1: Light desktop / thermal floor
            {1450000u, 1550000u, 1480000u}, // Gear 2: Balanced
            {1670400u, 1747200u, 1689600u}, // Gear 3: Normal / GPU thermal yield cap
            {2112000u, 2400000u, 1689600u}, // Gear 4: Foreground / interactive / gkfq=2
            {      0u,       0u, 1689600u}, // Gear 5: Burst (max valid all-core LUT slot)
        };
        for (unsigned g = 0; g < kGearCount; ++g) {
            const int es = (g == kBurstGear) ? little.maxValidSlot() : little.slotCeil(kTargets[g].e);
            const int ps = (g == kBurstGear) ? big.maxValidSlot()    : big.slotCeil(kTargets[g].p);
            const int lsRaw = (g == kQuietGear) ? int(lFloor) : l3.slotCeil(kTargets[g].l);
            if (es < 0 || ps < 0 || lsRaw < 0) return false;
            const unsigned ls = unsigned(lsRaw) > lFloor ? unsigned(lsRaw) : lFloor;
            if (ls >= l3.count || !little.level[es] || !big.level[ps] || !l3.level[ls]) return false;
            gear[g] = {unsigned(es), unsigned(ps), ls, little.level[es], big.level[ps], l3.level[ls]};
        }
        valid = true;
        return true;
    }
};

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
    uint32_t lastFrameCostUs = 0;
    uint32_t lastFlushUs = 0;
    uint32_t lastGapUs = 0;
    uint32_t gpuTempDeciC = 0;
    uint32_t gpuLevel = 0;
    uint32_t observedBigKHz = 0;
    uint32_t requestedBigKHz = 0;
    bool mediaBoost = false;
};

struct Decision {
    unsigned tier = kQuietGear;
    unsigned mode = 7;
    unsigned thermalCap = kBurstGear;
    bool hot = false;
    bool sensorBad = false;
    bool gpuYield = false;
    bool lmhLimited = false;
};

struct Governor {
    bool initialized = false;
    bool hot = false;
    bool wasPanelOff = false;
    bool standbyBoost = false;
    bool gpuYield = false;
    bool lmhLatched = false;
    bool lmhHasPriorHold = false;
    uint32_t lastInputSeq = 0;
    uint32_t calmFrames = 0;
    uint32_t burstSubTargetFrames = 0;
    uint64_t inputUntilMs = 0;
    uint64_t boostUntilMs = 0;
    uint64_t normalUntilMs = 0;
    uint64_t standbyUntilMs = 0;
    uint64_t lmhHoldUntilMs = 0;
    uint64_t lmhHoldDurationMs = kLmhHoldMs;
    uint64_t lastFrameMs = 0;
    uint64_t lastMeasuredFrameMs = 0;
    uint64_t lastDecayMs = 0;
    unsigned thermalCap = kBurstGear;
    unsigned currentTier = kForegroundGear;

    static void extend(uint64_t &deadline, uint64_t target) {
        if (target > deadline) deadline = target;
    }

    static bool isHeavyFrame(uint32_t costUs, uint32_t gapUs) {
        const bool fast = (gapUs > 0u && gapUs <= kFrame120GapMaxUs);
        return costUs >= (fast ? kFrame120TargetUs : kFrame60TargetUs);
    }

    Decision step(const Sample &s) {
        if (!initialized) {
            initialized = true;
            lastInputSeq = s.inputSeq;
            lastFrameMs = s.nowMs;
            lastMeasuredFrameMs = s.nowMs;
            lastDecayMs = s.nowMs;
            boostUntilMs = s.nowMs + 1500u;
            normalUntilMs = boostUntilMs + kNormalCooldownMs;
        }

        const bool sensorBad = (s.tempDeciC == 0u);
        const uint32_t joint = s.gpuTempDeciC > s.tempDeciC ? s.gpuTempDeciC : s.tempDeciC;

        // Progressive joint thermal cap with 2.5 C release hysteresis.
        if (!sensorBad) {
            if (joint >= kThermCap1Enter && thermalCap > kLightGear) thermalCap = kLightGear;
            else if (joint >= kThermCap2Enter && thermalCap > kBalancedGear) thermalCap = kBalancedGear;
            else if (joint >= kThermCap3Enter && thermalCap > kNormalGear) thermalCap = kNormalGear;
            else if (joint >= kThermCap4Enter && thermalCap > kForegroundGear) thermalCap = kForegroundGear;

            if (thermalCap == kLightGear && joint <= kThermCap1Exit) thermalCap = kBalancedGear;
            if (thermalCap == kBalancedGear && joint <= kThermCap2Exit) thermalCap = kNormalGear;
            if (thermalCap == kNormalGear && joint <= kThermCap3Exit) thermalCap = kForegroundGear;
            if (thermalCap == kForegroundGear && joint <= kThermCap4Exit) thermalCap = kBurstGear;
            hot = (thermalCap <= kLightGear);
        } else {
            hot = false;
        }

        const bool newInput = (s.inputSeq != lastInputSeq);
        lastInputSeq = s.inputSeq;

        if (sensorBad) {
            currentTier = kQuietGear;
            calmFrames = 0;
            burstSubTargetFrames = 0;
            standbyBoost = false;
            standbyUntilMs = 0;
            gpuYield = false;
            lmhLatched = false;
            lmhHasPriorHold = false;
            lmhHoldUntilMs = 0;
            lmhHoldDurationMs = kLmhHoldMs;
            return {kQuietGear, 7u, kQuietGear, false, true, false, false};
        }

        // GPU-priority thermal yield: protect Adreno 690 from its 60/65 C thermal wall.
        if (s.gpuLevel >= kGpuYieldLevel && s.gpuTempDeciC >= kGpuYieldTempEnter &&
            s.lastFlushUs < kGpuYieldFlushMaxUs) {
            gpuYield = true;
        } else if (s.gpuLevel < kGpuYieldLevel || s.gpuTempDeciC <= kGpuYieldTempExit ||
                   s.lastFlushUs >= kGpuYieldFlushRelease) {
            gpuYield = false;
        }

        // Hardware LMh anti-windup: latch the G4 cap for a bounded hold with
        // exponential backoff (1 s -> 2 s -> 4 s) before probing G5 again,
        // preventing 5 <-> 4 oscillation when hardware throttle persists.
        const bool lmhGap = (s.observedBigKHz > 0u &&
                             s.requestedBigKHz > s.observedBigKHz + kLmhGapKHz);
        if (lmhGap) {
            if (!lmhLatched) {
                if (lmhHasPriorHold && s.nowMs <= lmhHoldUntilMs + kLmhProbeWindowMs) {
                    const uint64_t next = lmhHoldDurationMs * 2u;
                    lmhHoldDurationMs = next > kLmhMaxHoldMs ? kLmhMaxHoldMs : next;
                } else {
                    lmhHoldDurationMs = kLmhHoldMs;
                }
                lmhLatched = true;
                lmhHasPriorHold = true;
            }
            extend(lmhHoldUntilMs, s.nowMs + lmhHoldDurationMs);
        } else if (lmhLatched && s.nowMs >= lmhHoldUntilMs) {
            lmhLatched = false;
        } else if (!lmhLatched && lmhHasPriorHold && s.nowMs > lmhHoldUntilMs + kLmhProbeWindowMs) {
            lmhHasPriorHold = false;
            lmhHoldUntilMs = 0;
            lmhHoldDurationMs = kLmhHoldMs;
        }
        const bool lmhLimited = lmhGap || lmhLatched;

        unsigned effCap = thermalCap;
        if (gpuYield && effCap > kNormalGear) effCap = kNormalGear;
        if (lmhLimited && effCap > kForegroundGear) effCap = kForegroundGear;

        if (s.staticPin) {
            const unsigned want = kForegroundGear < thermalCap ? kForegroundGear : thermalCap;
            currentTier = want;
            return {want, hot ? 4u : 3u, thermalCap, hot, false, false, lmhLimited};
        }

        if (s.panelOff) {
            wasPanelOff = true;
            inputUntilMs = s.nowMs;
            boostUntilMs = s.nowMs;
            normalUntilMs = s.nowMs;
            calmFrames = 0;
            burstSubTargetFrames = 0;
            lmhLatched = false;
            lmhHasPriorHold = false;
            lmhHoldUntilMs = 0;
            lmhHoldDurationMs = kLmhHoldMs;
            if (s.busyPermille >= kStandbyBusyPermille) {
                standbyBoost = true;
                extend(standbyUntilMs, s.nowMs + kStandbyHoldMs);
            } else if (standbyBoost && s.busyPermille < kStandbyExitPermille && s.nowMs >= standbyUntilMs) {
                standbyBoost = false;
            }
            unsigned want = standbyBoost ? kNormalGear : kQuietGear;
            if (want > effCap) want = effCap;
            currentTier = want;
            return {want, hot ? 4u : (want ? 2u : 1u), thermalCap, hot, false, gpuYield, lmhLimited};
        }
        standbyBoost = false;
        standbyUntilMs = 0;

        if (wasPanelOff) {
            wasPanelOff = false;
            extend(boostUntilMs, s.nowMs + kUnblankBoostHoldMs);
            extend(normalUntilMs, s.nowMs + kUnblankBoostHoldMs + kNormalCooldownMs);
            calmFrames = 0;
            burstSubTargetFrames = 0;
        }

        if (newInput) {
            extend(inputUntilMs, s.nowMs + kInputBoostHoldMs);
            extend(normalUntilMs, s.nowMs + kNormalCooldownMs);
            calmFrames = 0;
            burstSubTargetFrames = 0;
        }
        if (s.mediaBoost) {
            extend(boostUntilMs, s.nowMs + 180u);
            extend(normalUntilMs, s.nowMs + kNormalCooldownMs);
            calmFrames = 0;
            burstSubTargetFrames = 0;
        }

        unsigned frameWant = 0u;
        bool calmStepDown = false;
        bool burstRelease = false;
        if (s.frameDelta > 0u) {
            lastFrameMs = s.nowMs;
            const bool is120 = (s.lastGapUs > 0u && s.lastGapUs <= kFrame120GapMaxUs);
            const uint32_t targetUs = is120 ? kFrame120TargetUs : kFrame60TargetUs;
            const uint32_t overUs   = is120 ? kFrame120OverUs   : kFrame60OverUs;
            if (s.lastFrameCostUs > 0u) {
                lastMeasuredFrameMs = s.nowMs;
                if (s.lastFrameCostUs >= overUs) {
                    frameWant = currentTier + 2u > kBurstGear ? kBurstGear : currentTier + 2u;
                    if (frameWant < kForegroundGear) frameWant = kForegroundGear;
                    extend(boostUntilMs, s.nowMs + kFrameBoostHoldMs);
                    extend(normalUntilMs, s.nowMs + kFrameBoostHoldMs + kNormalCooldownMs);
                    calmFrames = 0;
                    burstSubTargetFrames = 0;
                } else if (s.lastFrameCostUs >= targetUs) {
                    frameWant = currentTier + 1u > kBurstGear ? kBurstGear : currentTier + 1u;
                    if (frameWant < kNormalGear) frameWant = kNormalGear;
                    extend(normalUntilMs, s.nowMs + 600u);
                    calmFrames = 0;
                    burstSubTargetFrames = 0;
                } else {
                    // Measured frame met deadline (< targetUs): arm burst release
                    // (G5 -> G4) even in the 60%..100% mid-band, while holding
                    // sustainable gears (<= G4) unless firmly calm (< 60% target).
                    if (currentTier == kBurstGear) {
                        if (++burstSubTargetFrames >= kBurstReleaseFrames) {
                            burstSubTargetFrames = 0;
                            burstRelease = true;
                        }
                    } else {
                        burstSubTargetFrames = 0;
                    }
                    if (s.lastFrameCostUs < (targetUs * 60u) / 100u) {
                        if (++calmFrames >= kCalmFrameCount) {
                            calmFrames = 0;
                            calmStepDown = true;
                        }
                    } else {
                        calmFrames = 0;
                    }
                }
            } else {
                // Unmeasured swap tick (cost==0, e.g. legacy swaps without fresh
                // frameCount): do NOT refresh lastMeasuredFrameMs so bounded decay
                // still steps down from burst/high gears once demand subsides.
                // Preserve measured calm/sub-target streaks across missing
                // measurements unless a large unmeasured burst arrives, so
                // alternating measured + swap-only ticks cannot mutually block
                // both measured step-down and unmeasured decay.
                if (s.frameDelta >= 3u) {
                    frameWant = kForegroundGear;
                    extend(boostUntilMs, s.nowMs + kFrameBoostHoldMs);
                    extend(normalUntilMs, s.nowMs + kFrameBoostHoldMs + kNormalCooldownMs);
                    calmFrames = 0;
                    burstSubTargetFrames = 0;
                }
            }
        }

        // Non-GUI CPU busy demand with Schmitt hysteresis.
        unsigned busyWant = kQuietGear;
        if (s.busyPermille >= kBurstEnterPermille) {
            busyWant = kBurstGear;
            extend(boostUntilMs, s.nowMs + kLoadBoostHoldMs);
            extend(normalUntilMs, s.nowMs + kLoadBoostHoldMs + kNormalCooldownMs);
            calmFrames = 0;
            burstSubTargetFrames = 0;
        } else if (s.busyPermille >= kBoostEnterPermille) {
            busyWant = kForegroundGear;
            extend(boostUntilMs, s.nowMs + kLoadBoostHoldMs);
            extend(normalUntilMs, s.nowMs + kLoadBoostHoldMs + kNormalCooldownMs);
            // G4-only busy demand prevents calm step-down below G4, but must
            // NOT block burst release (G5 -> G4) once frames are sub-target.
            calmFrames = 0;
        } else if (s.busyPermille >= (currentTier >= kNormalGear ? kNormalExitPermille : kNormalEnterPermille)) {
            busyWant = kNormalGear;
        }

        unsigned floorWant = kQuietGear;
        if (s.nowMs < inputUntilMs || s.nowMs < boostUntilMs) floorWant = kForegroundGear;
        else if (s.nowMs < normalUntilMs) floorWant = kNormalGear;
        else if (s.frameDelta > 0u) floorWant = kLightGear;

        unsigned want = floorWant;
        if (frameWant > want) want = frameWant;
        if (busyWant > want) want = busyWant;

        // Asymmetric slow step-down: never cliff-drop from high gear in one tick.
        // - Calm measured frames (<60% target) step down 1 gear per kCalmFrameCount frames.
        // - Mid-band measured frames (<100% target) hold sustainable gears (<= G4)
        //   but release Burst (G5 -> G4) after kBurstReleaseFrames sub-target frames.
        // - Quiet frames (>= kQuietFrameIdleMs without any frame) decay per kQuietStepDecayMs.
        // - Unmeasured frames (cost==0) decay on bounded kUnmeasuredStepDecayMs cadence.
        if (want < currentTier) {
            const bool quietFrames = (s.nowMs >= lastFrameMs + kQuietFrameIdleMs);
            const bool unmeasuredFrames = (s.nowMs >= lastMeasuredFrameMs + kQuietFrameIdleMs);
            if (calmStepDown) {
                const unsigned stepped = currentTier > kLightGear ? currentTier - 1u : kLightGear;
                want = stepped > want ? stepped : want;
                lastDecayMs = s.nowMs;
            } else if (burstRelease && currentTier == kBurstGear) {
                want = kForegroundGear > want ? kForegroundGear : want;
                lastDecayMs = s.nowMs;
            } else if (quietFrames && s.nowMs >= lastDecayMs + kQuietStepDecayMs) {
                want = currentTier - 1u;
                lastDecayMs = s.nowMs;
            } else if (unmeasuredFrames && s.nowMs >= lastDecayMs + kUnmeasuredStepDecayMs) {
                want = currentTier - 1u;
                lastDecayMs = s.nowMs;
            } else {
                want = currentTier;
            }
        } else {
            lastDecayMs = s.nowMs;
        }

        if (want > effCap) want = effCap;
        currentTier = want;
        const unsigned outMode = hot ? 4u : (want >= kForegroundGear ? 3u : (want >= kBalancedGear ? 2u : 1u));
        return {want, outMode, thermalCap, hot, false, gpuYield, lmhLimited};
    }

    unsigned pollIntervalMs(bool staticPin, bool panelOff) const {
        if (staticPin) return 100u;
        if (panelOff || currentTier == kQuietGear) return 50u;
        return 20u;
    }

    bool allowEarlyWake(bool staticPin, bool panelOff) const {
        return !hot && !staticPin && (panelOff || currentTier < kForegroundGear);
    }
    bool allowEarlyInputWake(bool staticPin, bool panelOff) const {
        return allowEarlyWake(staticPin, panelOff);
    }
};

} // namespace gkepss
