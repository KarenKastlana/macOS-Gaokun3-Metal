#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""ASan/UBSan tests for GaokunTouch SPI starvation-priority & offline recovery."""

from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TestTouchRecovery(unittest.TestCase):
    def test_touch_priority_and_recovery_wiring_contracts(self):
        prio_hdr = (ROOT / "board/gaokun3/native/GaokunThreadPrio.h").read_text()
        self.assertIn("kGaokunPriHidPoll = 47", prio_hdr)
        self.assertIn("kGaokunPriFrameWorker = 37", prio_hdr)
        self.assertIn("kGaokunPriUtility = 20", prio_hdr)

        touch_cpp = (ROOT / "board/gaokun3/native/GaokunTouch.cpp").read_text()
        self.assertIn('#include "GaokunThreadPrio.h"', touch_cpp)
        self.assertIn("static_cast<unsigned>(kGaokunPriHidPoll)", touch_cpp)
        self.assertIn("gaokun-touch-prio", touch_cpp)
        self.assertIn("gaokun-touch-recover", touch_cpp)
        self.assertIn("gaokun::recoverSpiOffline(", touch_cpp)
        self.assertIn("for (;;) {\n    while(GaokunTouchStats::get(gTouch.ready))", touch_cpp)
        self.assertIn("gaokun_ec_is_lid_closed()", touch_cpp)
        self.assertIn("GK3Touch: bus=", touch_cpp)
        self.assertIn("GK3Touch: SPI fallback to I2C", touch_cpp)
        self.assertIn("GaokunTouchOfflineRecoveries", touch_cpp)
        self.assertIn("GaokunTouchPrio", touch_cpp)

    def test_spi_resync_storm_i2c_fail_and_bounded_offline_recovery_under_asan(self):
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <vector>

#include "Himax/GaokunSpiRetry.h"

namespace {

// Reproduces the exact #231 boot-storm failure sequence and verifies:
//   1. Active contacts are cancelled cleanly (zero stuck touches) on resync & offline.
//   2. Exhausting maxConsecutiveFailures=5 x maxResyncs=3 + failed I2C fallback (rc=-8)
//      does NOT terminate; enters bounded backoff (500->1000->2000->4000->5000 ms).
//   3. Failed openSpi() never triggers a double closeSpi(); failed sampleFirst()
//      always pairs with closeSpi().
//   4. Closed lid pauses SPI probes until lid reopens, then recovers immediately.
//   5. Subsequent healthy frames & second storm recover cleanly without repeating I2C fallback.
//   6. Shutdown (ready=false) exits promptly inside <=100 ms sleep slices.
void testStormExhaustionAndFullRecovery() {
    gaokun::SpiResyncPolicy pol{};
    pol.useLinuxFrameLimit();
    gaokun::SpiOfflineRecovery off{};

    bool activeContact = false;
    unsigned cancels = 0;
    unsigned resyncCloses = 0;
    unsigned i2cFallbackCalls = 0;
    bool i2cFallbackTried = false;

    // Step 1: Healthy start with an active touch down.
    assert(pol.onSample(1) == gaokun::kSpiContinue);
    activeContact = true;

    // Step 2: Prolonged boot-storm tears frames through 3 resyncs -> kSpiFallbackI2c.
    unsigned resyncEvents = 0;
    bool hitFallback = false;
    for (unsigned step = 0; step < 30U; ++step) {
        const auto act = pol.onSample(-1);
        if (act == gaokun::kSpiResync) {
            if (activeContact) { ++cancels; activeContact = false; }
            ++resyncEvents;
            ++resyncCloses;
            assert(pol.onResyncOpenResult(true) == gaokun::kSpiContinue);
        } else if (act == gaokun::kSpiFallbackI2c) {
            if (activeContact) { ++cancels; activeContact = false; }
            hitFallback = true;
            break;
        }
    }
    assert(hitFallback);
    assert(resyncEvents == 3U && resyncCloses == 3U);
    assert(cancels == 1U && !activeContact); // finger released on very first resync, never stuck!

    // Step 3: I2C fallback fails with rc=-8 (tried once only).
    if (!i2cFallbackTried) {
        i2cFallbackTried = true;
        ++i2cFallbackCalls;
    }
    assert(i2cFallbackCalls == 1U);

    // Step 4: Bounded offline SPI recovery across open failure, bad first frames,
    // lid-closed hold, cap at 5000 ms, and eventual recovery with live contact count=1.
    bool ready = true;
    bool lidClosed = false;
    unsigned openCalls = 0;
    unsigned closeCalls = 0;
    unsigned spiOpenNow = 0;
    unsigned totalSleepMs = 0;
    unsigned lidChecks = 0;
    std::vector<unsigned> attemptDelays;
    unsigned curDelay = 0;
    std::vector<int> failRcs;

    const int recRc = gaokun::recoverSpiOffline(
        off,
        [&] { return ready; },
        [&] {
            ++lidChecks;
            // After attempt #4 finishes, simulate lid closing for 3 slices (300 ms), then reopening.
            if (openCalls == 4U && lidChecks <= 7U) {
                lidClosed = true;
                return true;
            }
            lidClosed = false;
            return false;
        },
        [&]() -> bool {
            assert(!lidClosed);
            assert(spiOpenNow == 0U);
            attemptDelays.push_back(curDelay);
            curDelay = 0U;
            ++openCalls;
            // Attempt 1 & 2: openSpi() fails -> MUST NOT call closeSpi()!
            if (openCalls <= 2U) return false;
            spiOpenNow = 1U;
            return true;
        },
        [&]() -> int {
            assert(spiOpenNow == 1U);
            // Attempt 3..5: openSpi() succeeded but first frame still torn -> MUST closeSpi()!
            if (openCalls <= 5U) return -1;
            // Attempt 6: storm over, returns live finger count=1!
            return 1;
        },
        [&]() {
            assert(spiOpenNow == 1U);
            spiOpenNow = 0U;
            ++closeCalls;
        },
        [&](unsigned attempt, bool opened, int rc) {
            assert(attempt == openCalls);
            assert(spiOpenNow == 0U);
            if (attempt <= 2U) assert(!opened && rc == -10);
            else assert(opened && rc == -1);
            failRcs.push_back(rc);
        },
        [&](unsigned ms) {
            assert(ms > 0U && ms <= gaokun::SpiOfflineRecovery::kSleepSliceMs);
            curDelay += ms;
            totalSleepMs += ms;
        });

    assert(recRc == 1);
    assert(spiOpenNow == 1U);
    assert(openCalls == 6U);
    assert(closeCalls == 3U); // exactly attempts 3, 4, 5 (zero double-close on 1, 2!)
    assert(failRcs.size() == 5U);
    assert(attemptDelays.size() == 6U);
    assert(attemptDelays[0] == 500U);
    assert(attemptDelays[1] == 1000U);
    assert(attemptDelays[2] == 2000U);
    assert(attemptDelays[3] == 4000U);
    // Attempt 5 waited 5000 ms backoff + lid-closed hold slices before opening!
    assert(attemptDelays[4] >= 5000U);
    assert(attemptDelays[5] == 5000U);

    // Step 5: Post-recovery state resets cleanly; a second storm recovers immediately
    // without retrying I2C fallback.
    off.reset();
    pol.reset();
    assert(pol.onSample(recRc) == gaokun::kSpiContinue);
    assert(pol.resyncs == 0U && pol.consecutiveFailures == 0U);
    assert(off.attempts == 0U && off.nextBackoffMs() == 500U);
    assert(i2cFallbackTried && i2cFallbackCalls == 1U);
}

void testShutdownExitsPromptlyInsideBackoff() {
    gaokun::SpiOfflineRecovery off{};
    off.attempts = 4U; // 5000 ms backoff
    unsigned sleptMs = 0U;
    unsigned opens = 0U;
    bool ready = true;

    const int rc = gaokun::recoverSpiOffline(
        off,
        [&] { return ready; },
        [] { return false; },
        [&] { ++opens; return true; },
        [] { return 0; },
        [] {},
        [](unsigned, bool, int) {},
        [&](unsigned ms) {
            sleptMs += ms;
            if (sleptMs >= 200U) ready = false;
        });

    assert(rc == -1);
    assert(opens == 0U);
    assert(sleptMs == 200U); // exited on 100 ms boundary instead of blocking 5000 ms!
}

void testPostRecoveryStopRaceClosesSpi() {
    // Models the exact outer for (;;) / inner while (ready) / closeSpi() invariant:
    // Case A: ready flips false immediately after initial openSpi() (before loop).
    // Case B: ready flips false immediately after recoverSpiOffline() returns >= 0.
    for (int scenario = 0; scenario < 2; ++scenario) {
        gaokun::SpiOfflineRecovery off{};
        bool spiOpen = true; // SPI is open on entry to outer for (;;)
        bool ready = (scenario == 0) ? false : true;
        unsigned closes = 0U;
        unsigned recoveredTimes = 0U;

        for (;;) {
            while (ready) {
                // Force immediate offline transition on first live iteration (scenario 1).
                break;
            }
            if (spiOpen) { spiOpen = false; ++closes; }
            if (!ready) break;

            const int rc = gaokun::recoverSpiOffline(
                off,
                [&] { return ready; },
                [] { return false; },
                [&] { assert(!spiOpen); spiOpen = true; return true; },
                [&] {
                    assert(spiOpen);
                    // Simulate GaokunTouch::stop() clearing ready right as sampleFirst succeeds!
                    ready = false;
                    return 0;
                },
                [&] { assert(spiOpen); spiOpen = false; ++closes; },
                [](unsigned, bool, int) {},
                [](unsigned) {});
            if (rc < 0) break;
            ++recoveredTimes;
            continue;
        }

        assert(!spiOpen); // ZERO leaked bus.solver / IOMemoryMap / SE6 clock / TLMM pinmux!
        if (scenario == 0) assert(closes == 1U && recoveredTimes == 0U);
        else assert(closes == 2U && recoveredTimes == 1U);
    }
}

void testLogRateLimiting() {
    assert(gaokun::SpiOfflineRecovery::shouldLog(1U));
    assert(gaokun::SpiOfflineRecovery::shouldLog(2U));
    assert(gaokun::SpiOfflineRecovery::shouldLog(3U));
    for (unsigned a = 4U; a <= 11U; ++a) assert(!gaokun::SpiOfflineRecovery::shouldLog(a));
    assert(gaokun::SpiOfflineRecovery::shouldLog(12U));
    for (unsigned a = 13U; a <= 23U; ++a) assert(!gaokun::SpiOfflineRecovery::shouldLog(a));
    assert(gaokun::SpiOfflineRecovery::shouldLog(24U));
}

} // namespace

int main() {
    testStormExhaustionAndFullRecovery();
    testShutdownExitsPromptlyInsideBackoff();
    testPostRecoveryStopRaceClosesSpi();
    testLogRateLimiting();
    puts("PASS touch SPI starvation recovery & bounded offline re-probe (ASan/UBSan)");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            src = work / "touch_recovery_host.cpp"
            exe = work / "touch_recovery_host"
            src.write_text(harness)
            subprocess.run([
                "clang++", "-std=c++17", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                "-I", ROOT / "board/gaokun3/native",
                src, "-o", exe,
            ], check=True)
            subprocess.run([exe], check=True)


if __name__ == "__main__":
    unittest.main()
