# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline unit & ASan/UBSan tests for WCN6855 connected-state background scan suppression."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/_lib"))

import device_package
from wifi.port import adapt_net, adapt_net_ps, adapt_net_scan
from wifi.upstream import GTS, GTS_REV, export


WIFI_SCAN_POLICY_STUB = r"""
#ifndef SHENG_WIFI_SCAN_POLICY_H
#define SHENG_WIFI_SCAN_POLICY_H
#include <stddef.h>
#include <stdint.h>
#ifndef __cplusplus
#include <stdbool.h>
#endif

#define SHENG_WIFI_HELD_MS 60000u
#define SHENG_WIFI_LINK_SETTLE_MS 15000u
#define SHENG_WIFI_RESCAN_MS 20000u
#define SHENG_WIFI_AIR_CHANNELS 64u

struct sheng_wifi_air {
    uint64_t every_ms;
    uint32_t mhz[SHENG_WIFI_AIR_CHANNELS];
    uint64_t at_ms[SHENG_WIFI_AIR_CHANNELS];
};
enum sheng_wifi_link {ShengWifiLinkNone, ShengWifiLinkJoining, ShengWifiLinkUp};

static inline bool sheng_wifi_held_stale(uint32_t age_ms) {return age_ms > SHENG_WIFI_HELD_MS;}

static inline void sheng_wifi_air_mark(struct sheng_wifi_air *air, const uint32_t *mhz, size_t count, uint64_t now_ms)
{
    if (!count) {
        air->every_ms = now_ms;
        return;
    }
    for (size_t i = 0; i < count; ++i) {
        size_t place = 0;
        for (size_t slot = 0; slot < SHENG_WIFI_AIR_CHANNELS; ++slot) {
            if (air->mhz[slot] == mhz[i]) {
                place = slot;
                break;
            }
            if (air->at_ms[slot] < air->at_ms[place]) place = slot;
        }
        air->mhz[place] = mhz[i];
        air->at_ms[place] = now_ms;
    }
}

static inline bool sheng_wifi_air_recent(uint64_t at_ms, uint64_t now_ms)
{
    return at_ms && now_ms >= at_ms && now_ms - at_ms < SHENG_WIFI_RESCAN_MS;
}

static inline bool sheng_wifi_scan_on_air(const struct sheng_wifi_air *air, enum sheng_wifi_link link, uint64_t link_ms, bool held,
                                          const uint32_t *mhz, size_t count, uint64_t now_ms)
{
    if (link == ShengWifiLinkNone || !held) return true;
    if (link == ShengWifiLinkJoining || link_ms < SHENG_WIFI_LINK_SETTLE_MS) return false;
    if (sheng_wifi_air_recent(air->every_ms, now_ms)) return false;
    if (!count) return true;
    for (size_t i = 0; i < count; ++i) {
        size_t slot = 0;
        while (slot < SHENG_WIFI_AIR_CHANNELS && air->mhz[slot] != mhz[i]) ++slot;
        if (slot == SHENG_WIFI_AIR_CHANNELS || !sheng_wifi_air_recent(air->at_ms[slot], now_ms)) return true;
    }
    return false;
}
#endif
"""


class WifiConnectedScanSuppressTests(unittest.TestCase):
    def test_boot_arg_whitelist_and_zero_daily_delta(self):
        opts_off = device_package.options("gk-wifi-cscan=0")
        self.assertEqual(opts_off.get("gk-wifi-cscan"), "0")
        opts_on = device_package.options("gk-wifi-cscan=1")
        self.assertEqual(opts_on.get("gk-wifi-cscan"), "1")
        with self.assertRaises(ValueError):
            device_package.options("gk-wifi-cscan=2")

        daily = (ROOT / "board/gaokun3/configs/rework-daily.args").read_text()
        profile = (ROOT / "board/gaokun3/native/GaokunProfile.def").read_text()
        self.assertNotIn("gk-wifi-cscan", daily)
        self.assertNotIn("gk-wifi-cscan", profile)

    def test_device_package_and_install_validate_cscan_markers(self):
        pkg_text = (ROOT / "tools/_lib/device_package.py").read_text()
        inst_text = (ROOT / "tools/_lib/device_install.py").read_text()
        for txt in (pkg_text, inst_text):
            self.assertIn("WIFI_CSCAN", txt)
            self.assertIn('b"gk-wifi-cscan\\0"', txt)
            self.assertIn('b"gaokun_wifi_scan\\0"', txt)

    def test_policy_header_host_asan_ubsan_cpp17_and_cpp20(self):
        harness = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "GaokunWifiScanPolicy.h"

using namespace gaokun_wifi_scan;

int main() {
    const uint32_t subset[4] = {2412u, 2437u, 5180u, 5240u};
    const uint32_t bgThree[3] = {2412u, 2437u, 2462u};
    const uint32_t uiNine5g[9] = {5180u, 5200u, 5220u, 5240u, 5745u, 5765u, 5785u, 5805u, 5825u};
    const uint32_t otherSubset[2] = {5745u, 5825u};
    const uint32_t homeOnly[1] = {5180u};
    sheng_wifi_air air{};

    // 1. Default-ON boot init (boot arg omitted)
    Policy p{};
    p.init(false, 0u);
    assert(!p.killSwitched && p.enabled && p.weakRssiDbm == -75 && p.suppressIntervalS == 300u);

    // 2. Unassociated scanning & initial auto-join ALWAYS allowed
    {
        Request r{kScanTypePassive, false, subset, 4};
        LinkState l{ShengWifiLinkNone, 0u, 0, 0u, true};
        auto d = p.decide(r, l, air, 1000u);
        assert(d.onAir && d.reason == Reason::AllowUnassoc);
        p.noteOnAirCommitted(1000u, d);
        assert(p.onAirCount == 1u && p.unassocAllowedCount == 1u && p.suppressedCount == 0u);
    }

    // 3. Empty held cache ALWAYS allowed even if associated
    {
        Request r{kScanTypePassive, false, subset, 4};
        LinkState l{ShengWifiLinkUp, 60000u, -45, 5180u, false};
        auto d = p.decide(r, l, air, 65000u);
        assert(d.onAir && d.reason == Reason::AllowUnassoc);
    }

    // 4. Joining and <15 s link-settle ALWAYS cached (protects EAPOL/DHCP)
    {
        Request r{kScanTypeActive, true, subset, 4};
        LinkState joining{ShengWifiLinkJoining, 0u, -50, 5180u, true};
        auto d1 = p.decide(r, joining, air, 70000u);
        assert(!d1.onAir && d1.reason == Reason::CacheJoiningOrSettle);

        p.onLinkUp(100000u, -48);
        LinkState settling{ShengWifiLinkUp, 14999u, -48, 5180u, true};
        auto d2 = p.decide(r, settling, air, 114999u);
        assert(!d2.onAir && d2.reason == Reason::CacheJoiningOrSettle);
        assert(p.suppressedCount == 0u); // settle cache is baseline, not strong-assoc suppress
    }

    // 5. Strongly associated (-48 dBm, settled >= 15 s):
    //    - passive (2, e.g. live 26C62 lt=2 lf=3), background (4), and
    //      unspecified (0) unnamed off-channel scans are suppressed within 300 s
    {
        LinkState strong{ShengWifiLinkUp, 30000u, -48, 5180u, true};
        auto dPass = p.decide(Request{kScanTypePassive, false, bgThree, 3}, strong, air, 130000u);
        assert(!dPass.onAir && dPass.reason == Reason::SuppressPassiveOrBg);

        auto dBg = p.decide(Request{kScanTypeBackground, false, subset, 4}, strong, air, 135000u);
        assert(!dBg.onAir && dBg.reason == Reason::SuppressPassiveOrBg);

        auto dSubUnspec = p.decide(Request{kScanTypeUnspecified, false, otherSubset, 2}, strong, air, 200000u);
        assert(!dSubUnspec.onAir && dSubUnspec.reason == Reason::SuppressStrongInterval);
        assert(p.suppressedCount == 3u);
    }

    // 6. Directed SSID scan (hidden network / Join Other Network) ALWAYS allowed even
    //    immediately after a wildcard scan inside baseline 20 s window!
    {
        sheng_wifi_air_mark(&air, nullptr, 0, 205000u); // recent wildcard scan
        LinkState strong{ShengWifiLinkUp, 110000u, -45, 5180u, true};
        auto dDir = p.decide(Request{kScanTypeActive, true, subset, 4}, strong, air, 210000u);
        assert(dDir.onAir && dDir.reason == Reason::AllowDirected && !dDir.markLastOnAir);
        p.noteOnAirCommitted(210000u, dDir);
        assert(p.directedAllowedCount == 1u);
    }

    // 7. Explicit kScanCacheClear (type 90) allows ONE refresh within 10 s (even passive);
    //    failed on-air scan does NOT consume cache-clear flag!
    {
        LinkState strong{ShengWifiLinkUp, 120000u, -45, 5180u, true};
        p.onCacheClear(220000u);
        auto dClr = p.decide(Request{kScanTypePassive, false, bgThree, 3}, strong, air, 225000u);
        assert(dClr.onAir && dClr.reason == Reason::AllowCacheCleared && dClr.consumeCacheClear);
        // Simulate nw_wifi_scan_frequencies failure: do NOT call noteOnAirCommitted -> still pending!
        assert(p.cacheClearPending);
        auto dClrRetry = p.decide(Request{kScanTypePassive, false, bgThree, 3}, strong, air, 229000u);
        assert(dClrRetry.onAir && dClrRetry.reason == Reason::AllowCacheCleared);
        p.noteOnAirCommitted(229000u, dClrRetry);
        assert(!p.cacheClearPending && p.cacheClearAllowedCount == 1u && p.lastOnAirMs == 229000u);
        // Next unnamed passive scan is suppressed again
        auto dNext = p.decide(Request{kScanTypePassive, false, bgThree, 3}, strong, air, 250000u);
        assert(!dNext.onAir && dNext.reason == Reason::SuppressPassiveOrBg);
        // Expired cache-clear (>10 s) does NOT bypass suppression
        p.onCacheClear(260000u);
        auto dExp = p.decide(Request{kScanTypePassive, false, bgThree, 3}, strong, air, 270001u);
        assert(!dExp.onAir && dExp.reason == Reason::SuppressPassiveOrBg);
    }

    // 8. Explicit active UI / CoreWLAN scan (scanType == 1) — BOTH channel-list
    //    System Settings -> Wi-Fi (live 26C62 lt=1 lf=9) AND full-band (lf=0) —
    //    allowed on air subject to baseline 20 s per-channel anti-storm cooldown!
    {
        LinkState strong{ShengWifiLinkUp, 200000u, -46, 5180u, true};
        // System Settings -> Wi-Fi 5 GHz 9-channel active sweep (lt=1 lf=9)
        auto dUi5g = p.decide(Request{kScanTypeActive, false, uiNine5g, 9}, strong, air, 300000u);
        assert(dUi5g.onAir && dUi5g.reason == Reason::AllowActiveScan && dUi5g.markLastOnAir);
        sheng_wifi_air_mark(&air, uiNine5g, 9, 300000u);
        p.noteOnAirCommitted(300000u, dUi5g);
        assert(p.activeAllowedCount == 1u);
        // Second System Settings sweep on 2.4 GHz (disjoint channels) ALSO allowed immediately!
        auto dUi2g = p.decide(Request{kScanTypeActive, false, bgThree, 3}, strong, air, 301000u);
        assert(dUi2g.onAir && dUi2g.reason == Reason::AllowActiveScan);
        sheng_wifi_air_mark(&air, bgThree, 3, 301000u);
        p.noteOnAirCommitted(301000u, dUi2g);
        assert(p.activeAllowedCount == 2u);
        // Immediate repeat of same 9 channels within 20 s is baseline-cached (anti-storm)
        auto dUiRepeat = p.decide(Request{kScanTypeActive, false, uiNine5g, 9}, strong, air, 305000u);
        assert(!dUiRepeat.onAir && dUiRepeat.reason == Reason::CacheActiveRecent);
        // Full-band active scan (lf=0) after 20 s is allowed
        auto dFull = p.decide(Request{kScanTypeActive, false, nullptr, 0}, strong, air, 322000u);
        assert(dFull.onAir && dFull.reason == Reason::AllowActiveScan && dFull.markLastOnAir);
        sheng_wifi_air_mark(&air, nullptr, 0, 322000u);
        p.noteOnAirCommitted(322000u, dFull);
        assert(p.activeAllowedCount == 3u && p.lastOnAirMs == 322000u);
    }

    // 9. Home-channel-only scan never leaves home channel -> allowed on baseline 20 s cadence
    {
        LinkState strong{ShengWifiLinkUp, 250000u, -46, 5180u, true};
        auto dHome = p.decide(Request{kScanTypePassive, false, homeOnly, 1}, strong, air, 350000u);
        assert(dHome.onAir && dHome.reason == Reason::AllowHomeChannel && !dHome.markLastOnAir);
        sheng_wifi_air_mark(&air, homeOnly, 1, 350000u);
        auto dHomeRepeat = p.decide(Request{kScanTypePassive, false, homeOnly, 1}, strong, air, 355000u);
        assert(!dHomeRepeat.onAir && dHomeRepeat.reason == Reason::CacheHomeRecent);
    }

    // 10. Strong-assoc passive/background scan suppressed for suppressIntervalS (300 s),
    //     then allowed once 300 s elapses (re-arming the 300 s window on commit)
    {
        LinkState strong{ShengWifiLinkUp, 550000u, -46, 5180u, true};
        // lastOnAirMs was 322000u -> at 621999u still suppressed, at 622000u allowed!
        auto dBefore = p.decide(Request{kScanTypePassive, false, bgThree, 3}, strong, air, 621999u);
        assert(!dBefore.onAir && dBefore.reason == Reason::SuppressPassiveOrBg);
        auto dAfter = p.decide(Request{kScanTypePassive, false, bgThree, 3}, strong, air, 622000u);
        assert(dAfter.onAir && dAfter.reason == Reason::AllowStrongRefresh && dAfter.markLastOnAir);
        p.noteOnAirCommitted(622000u, dAfter);
        assert(p.lastOnAirMs == 622000u);
        // Immediate follow-up passive scan is suppressed again for another 300 s
        auto dPassAgain = p.decide(Request{kScanTypePassive, false, otherSubset, 2}, strong, air, 630000u);
        assert(!dPassAgain.onAir && dPassAgain.reason == Reason::SuppressPassiveOrBg);
    }

    // 11. Weak RSSI (<= -75 dBm) + hysteresis (-75 -> -73 stays weak; -72 recovers strong)
    //     + invalid/unknown RSSI fails safe to allow!
    {
        // Unknown RSSI = 0 -> fail-safe allow!
        LinkState unk{ShengWifiLinkUp, 600000u, 0, 5180u, true};
        auto dUnk = p.decide(Request{kScanTypePassive, false, otherSubset, 2}, unk, air, 650000u);
        assert(dUnk.onAir && dUnk.reason == Reason::AllowWeakOrUnknownRssi);

        // Enter weak at -75 dBm -> clears suppression and allows roam scan immediately
        p.onRssiUpdate(-75);
        assert(p.rssiWeak && !p.hasLastOnAir);
        LinkState weak{ShengWifiLinkUp, 610000u, -75, 5180u, true};
        auto dWeak = p.decide(Request{kScanTypePassive, false, otherSubset, 2}, weak, air, 660000u);
        assert(dWeak.onAir && dWeak.reason == Reason::AllowWeakOrUnknownRssi);
        p.noteOnAirCommitted(660000u, dWeak);
        assert(p.weakAllowedCount == 1u);

        // Hysteresis: -73 dBm is still weak (needs >= -72 dBm to recover)
        p.onRssiUpdate(-73);
        assert(p.rssiWeak);
        LinkState stillWeak{ShengWifiLinkUp, 640000u, -73, 5180u, true};
        auto dStillWeak = p.decide(Request{kScanTypePassive, false, otherSubset, 2}, stillWeak, air, 690000u);
        assert(dStillWeak.onAir && dStillWeak.reason == Reason::AllowWeakOrUnknownRssi);

        // Recover at -72 dBm -> back to strong suppression (after lastOnAirMs committed at 660000u)
        p.onRssiUpdate(-72);
        assert(!p.rssiWeak);
        LinkState recovered{ShengWifiLinkUp, 650000u, -72, 5180u, true};
        auto dRec = p.decide(Request{kScanTypePassive, false, otherSubset, 2}, recovered, air, 700000u);
        assert(!dRec.onAir && dRec.reason == Reason::SuppressPassiveOrBg);
    }

    // 12. Disconnect resets state cleanly for immediate auto-rejoin
    {
        p.onLinkDown();
        assert(!p.rssiWeak && !p.hasLastOnAir && p.lastRssiDbm == 0 && !p.cacheClearPending);
        LinkState disc{ShengWifiLinkNone, 0u, 0, 0u, true};
        auto dDisc = p.decide(Request{kScanTypeActive, false, subset, 4}, disc, air, 710000u);
        assert(dDisc.onAir && dDisc.reason == Reason::AllowUnassoc);
    }

    // 13. Runtime sysctl controls & bounds validation
    {
        p.onLinkUp(800000u, -58);
        assert(p.applySysctlSuppress(-1) == EINVAL);
        assert(p.applySysctlSuppress(2) == EINVAL);
        assert(p.applySysctlSuppress(0) == 0 && !p.enabled);
        LinkState strong{ShengWifiLinkUp, 30000u, -58, 5180u, true};
        auto dBase = p.decide(Request{kScanTypePassive, false, subset, 4}, strong, air, 830000u);
        assert(dBase.onAir && dBase.reason == Reason::BaselineAllow);
        assert(p.applySysctlSuppress(1) == 0 && p.enabled);

        assert(p.applySysctlRssiDbm(-91) == EINVAL);
        assert(p.applySysctlRssiDbm(-54) == EINVAL);
        assert(p.applySysctlRssiDbm(0) == EINVAL);
        // Raising weak threshold to -55 immediately marks -58 dBm link as weak!
        assert(p.applySysctlRssiDbm(-55) == 0 && p.weakRssiDbm == -55 && p.rssiWeak);
        assert(p.applySysctlRssiDbm(-75) == 0 && !p.rssiWeak);

        assert(p.applySysctlIntervalS(0) == EINVAL);
        assert(p.applySysctlIntervalS(29) == EINVAL);
        assert(p.applySysctlIntervalS(3601) == EINVAL);
        assert(p.applySysctlIntervalS(60) == 0 && p.suppressIntervalS == 60u);
    }

    // 14. Emergency boot-arg kill-switch (gk-wifi-cscan=0) locks out sysctls with ENODEV
    {
        Policy ks{};
        ks.init(true, 0u);
        assert(ks.killSwitched && !ks.enabled);
        assert(ks.applySysctlSuppress(1) == ENODEV);
        assert(ks.applySysctlRssiDbm(-70) == ENODEV);
        assert(ks.applySysctlIntervalS(120) == ENODEV);
        LinkState strong{ShengWifiLinkUp, 60000u, -45, 5180u, true};
        auto dKs = ks.decide(Request{kScanTypePassive, false, subset, 4}, strong, air, 900000u);
        assert(dKs.onAir && dKs.reason == Reason::BaselineAllow);
    }

    // 15. Summary formatting & tiny buffer safety
    {
        char buf[kSummaryBufferBytes]{};
        const int n = p.formatSummary(buf, sizeof(buf));
        assert(n > 0 && static_cast<size_t>(n) <= sizeof(buf));
        assert(strstr(buf, "ks=0 en=1") != nullptr);
        assert(strstr(buf, "act=3") != nullptr);
        assert(strstr(buf, "thr=-75 iv=60") != nullptr);
        char tiny[8]{};
        assert(p.formatSummary(tiny, sizeof(tiny)) == -1);
        assert(p.formatSummary(nullptr, 64) == -1);
    }

    // 16. Clock monotonicity / underflow safety (nowMs < lastOnAirMs and nowMs == 0)
    {
        Policy mono{};
        mono.init(false, 0u);
        mono.onLinkUp(50000u, -50);
        LinkState s{ShengWifiLinkUp, 20000u, -50, 5180u, true};
        auto dUnder = mono.decide(Request{kScanTypePassive, false, bgThree, 3}, s, air, 1000u);
        assert(dUnder.onAir && dUnder.reason == Reason::AllowStrongRefresh);
        mono.onCacheClear(50000u);
        assert(!mono.isCacheClearFresh(1000u));
        assert(!mono.isCacheClearFresh(0u));
    }

    return 0;
}
"""
        with TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "WifiScanPolicy.h").write_text(WIFI_SCAN_POLICY_STUB)
            for std in ("c++17", "c++20"):
                exe = t / f"policy_{std}"
                subprocess.run(
                    [
                        "clang++", f"-std={std}", "-Wall", "-Wextra", "-Werror", "-O1",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        f"-I{ROOT / 'board/gaokun3/native'}", f"-I{t}",
                        "-x", "c++", "-", "-o", str(exe),
                    ],
                    input=harness,
                    text=True,
                    check=True,
                )
                subprocess.run([str(exe)], check=True)

    def test_adapt_net_scan_on_real_pinned_gts8wifinet(self):
        with TemporaryDirectory() as tmp:
            t = Path(tmp)
            export(GTS, GTS_REV, t, "package/Gts8WifiNet.cpp", "package/WifiScanPolicy.h")
            raw = (t / "package/Gts8WifiNet.cpp").read_text()
            adapted = adapt_net_scan(adapt_net_ps(adapt_net(raw)))

            for marker in (
                '#include "GaokunWifiScanPolicy.h"',
                'lck_mtx_t *gScanLock = nullptr;',
                'bool gHwScanning = false, gCachedPending = false;',
                'gaokun_wifi_scan::Policy gScanPolicy{};',
                'fire = gCachedPending && !gHwScanning;',
                'gScanPolicy.onLinkDown();',
                'gScanPolicy.onLinkUp(continuous_ms(), st.signal_dbm);',
                'gScanPolicy.onRssiUpdate(status->signal_dbm);',
                'gScanPolicy.onCacheClear(continuous_ms());',
                'decision = gScanPolicy.decide(scanReq, linkState, gAir, now);',
                'if (gCachedScan) thread_call_cancel(gCachedScan);',
                'gScanPolicy.noteOnAirCommitted(now, decision);',
                'PE_parse_boot_argn("gk-wifi-cscan"',
                'gaokun_wifi_scan_sysctl',
                'gaokun_wifi_scan_suppress_sysctl',
                'gaokun_wifi_scan_rssi_sysctl',
                'gaokun_wifi_scan_interval_sysctl',
                'SYSCTL_PROC(_kern, OID_AUTO, gaokun_wifi_scan,',
                'SYSCTL_PROC(_kern, OID_AUTO, gaokun_wifi_scan_suppress,',
                'SYSCTL_PROC(_kern, OID_AUTO, gaokun_wifi_scan_rssi_dbm,',
                'SYSCTL_PROC(_kern, OID_AUTO, gaokun_wifi_scan_interval_s,',
            ):
                self.assertIn(marker, adapted)

            # Verify lock-order safety: post_link uses leaf gScanLock, never gLock
            post_link_block = adapted[adapted.index("void post_link(bool up)"):adapted.index("void post_link_down(")]
            self.assertIn("lck_mtx_lock(gScanLock);", post_link_block)
            self.assertNotIn("lck_mtx_lock(gLock);", post_link_block)

            # Verify real WifiScanPolicy.h compiles cleanly with GaokunWifiScanPolicy.h
            exe = t / "real_hdr_check"
            subprocess.run(
                [
                    "clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O1",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    f"-I{ROOT / 'board/gaokun3/native'}", f"-I{t / 'package'}",
                    "-x", "c++", "-", "-o", str(exe),
                ],
                input='#include "GaokunWifiScanPolicy.h"\nint main(){ gaokun_wifi_scan::Policy p{}; p.init(false, 0); return p.enabled ? 0 : 1; }\n',
                text=True,
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_cached_vs_hw_scan_race_harness_asan(self):
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include "GaokunWifiScanPolicy.h"

// Model the exact gScanLock / gHwScanning / gCachedPending / cached_scan_done /
// on_scan_done state machine wired by adapt_net_scan() in tools/_lib/wifi/port.py.
static bool gHwScanning = false;
static bool gCachedPending = false;
static unsigned gScanning = 0;
static unsigned gScanEvents = 0;
static unsigned gCancelCalls = 0;
static unsigned gTimerArms = 0;
static int gScanFail = 0;
static sheng_wifi_air gAir{};
static gaokun_wifi_scan::Policy gPol{};

static void finish_scan_done() { ++gScanEvents; }

static void on_scan_done() {
    gHwScanning = false;
    gCachedPending = false;
    gScanning = 0;
    finish_scan_done();
}

static void cached_scan_done() {
    const bool fire = gCachedPending && !gHwScanning;
    if (fire) {
        gCachedPending = false;
        gScanning = 0;
    }
    if (fire) finish_scan_done();
}

static int do_scan(const gaokun_wifi_scan::Request &req,
                   const gaokun_wifi_scan::LinkState &link,
                   uint64_t now) {
    auto d = gPol.decide(req, link, gAir, now);
    bool armTimer = false, merged = false;
    if (!d.onAir) {
        if (!gHwScanning) {
            gCachedPending = true;
            gScanning = 1;
            armTimer = true;
        }
        if (armTimer) ++gTimerArms;
        return 0;
    }
    merged = gHwScanning;
    gHwScanning = true;
    gCachedPending = false;
    gScanning = 1;
    ++gCancelCalls;
    if (gScanFail) {
        if (!merged) {
            gHwScanning = false;
            gScanning = 0;
        }
        return -1;
    }
    if (!merged) sheng_wifi_air_mark(&gAir, req.mhz, req.freqCount, now);
    gPol.noteOnAirCommitted(now, d);
    return 0;
}

int main() {
    using namespace gaokun_wifi_scan;
    const uint32_t subset[2] = {2412u, 5180u};
    gPol.init(false, 0u);
    gPol.onLinkUp(10000u, -45);
    LinkState strong{ShengWifiLinkUp, 30000u, -45, 5180u, true};

    // 1. Suppressed passive scan arms cached timer, does NOT set gHwScanning.
    assert(do_scan(Request{kScanTypePassive, false, subset, 2}, strong, 40000u) == 0);
    assert(!gHwScanning && gCachedPending && gScanning == 1u && gTimerArms == 1u);

    // 2. Before cached timer fires, a directed scan arrives and goes on air:
    //    must cancel timer, clear gCachedPending, mark gHwScanning, and NOT be treated as merged!
    assert(do_scan(Request{kScanTypeActive, true, subset, 2}, strong, 40500u) == 0);
    assert(gHwScanning && !gCachedPending && gScanning == 1u && gCancelCalls == 1u);
    assert(gAir.at_ms[0] == 40500u); // not falsely skipped as merged!

    // 3. Even if a racing cached_scan_done callback STILL executes after cancel,
    //    it MUST NOT clear gHwScanning or post premature kEvScanDone!
    cached_scan_done();
    assert(gHwScanning && gScanning == 1u && gScanEvents == 0u);

    // 4. A suppressed scan arriving while real HW scan is running MUST NOT arm cached timer!
    assert(do_scan(Request{kScanTypePassive, false, subset, 2}, strong, 41000u) == 0);
    assert(gHwScanning && !gCachedPending && gTimerArms == 1u);

    // 5. A merged failing on-air scan MUST NOT clear the in-flight HW scan!
    gScanFail = 1;
    assert(do_scan(Request{kScanTypeActive, true, subset, 2}, strong, 41200u) == -1);
    assert(gHwScanning && gScanning == 1u);
    gScanFail = 0;

    // 6. Hardware scan completes -> clears gHwScanning/gScanning and fires kEvScanDone once.
    on_scan_done();
    assert(!gHwScanning && !gCachedPending && gScanning == 0u && gScanEvents == 1u);

    // 7. Standalone suppressed scan completes via cached_scan_done cleanly.
    assert(do_scan(Request{kScanTypePassive, false, subset, 2}, strong, 50000u) == 0);
    assert(!gHwScanning && gCachedPending && gTimerArms == 2u);
    cached_scan_done();
    assert(!gHwScanning && !gCachedPending && gScanning == 0u && gScanEvents == 2u);
    return 0;
}
"""
        with TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "WifiScanPolicy.h").write_text(WIFI_SCAN_POLICY_STUB)
            exe = t / "race_test"
            subprocess.run(
                [
                    "clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O1",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    f"-I{ROOT / 'board/gaokun3/native'}", f"-I{t}",
                    "-x", "c++", "-", "-o", str(exe),
                ],
                input=harness,
                text=True,
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_strict_exclusions(self):
        tracked = subprocess.check_output(
            ["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=no"], text=True
        ).splitlines()
        changed = {line[3:].strip() for line in tracked if len(line) > 3}
        forbidden = {
            "board/gaokun3/configs/rework-daily.args",
            "board/gaokun3/native/GaokunProfile.def",
            "tools/_lib/wifi/ath11k.py",
        }
        self.assertEqual(changed & forbidden, set())
        self.assertFalse(any(p.startswith("sleep/") for p in changed))


if __name__ == "__main__":
    unittest.main()
