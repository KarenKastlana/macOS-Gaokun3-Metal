#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the XNU Wi-Fi boot gate and directory preparation on the host."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/_lib"))
from wifi.port import adapt_net


class WifiService(unittest.TestCase):
    def test_wifi_without_keyboard(self):
        patch = (ROOT / "board/gaokun3/patches/xnu/wifi-service.patch").read_text()
        body = "\n".join(row[1:] for row in patch.splitlines()
                         if row.startswith("+") and not row.startswith("+++"))
        gate = body[body.index("unsigned gk_radio = 0;"):]
        dirs = body[body.index("for (unsigned i = 0; i < 3; i++)"):
                    body.index("for (unsigned i = 0; i < 4; i++)")]
        harness = r"""
#include <assert.h>
#include <errno.h>
#include <string.h>
#define printf(...) ((void)0)
static int result, radio, calls;
#define gaokun_wifi_service_result result
#define gaokun_wifi_prepare(...) (++calls, 0)
#define PE_parse_boot_argn(key, out, n) (assert(!strcmp(key,"gaokun-wifi")), *(out)=radio, radio!=0)
static void prepare(int error, int osk_mode, int gaokun_osk_result) {
    (void)osk_mode; (void)gaokun_osk_result;
    calls=0; result=ENXIO;
    @GATE@
}
static int missing, creates, denial, raced;
static int check_dir(int dir) {
    return dir==missing ? (denial ? EPERM : ENOENT) : 0;
}
struct mkdir_args {char *path; int mode;};
static int create(struct mkdir_args *args) {
    assert(!strcmp(args->path,"/Library/Gaokun3") && args->mode==0755);
    ++creates; missing=-1;
    return raced ? EEXIST : 0;
}
#define mkdir(p,a,r) ((void)(r),create(a))
#define gaokun_osk_check(path,...) check_dir(i)
#define copyout(src,dst,len) (memcpy(dst,src,len),0)
static int dirs_check(void) {
    int error;
    char name[80];
    const char *dirs[]={"/Library","/Library/Gaokun3","/Library/LaunchDaemons"};
    @DIRS@
    return 0;
}
int main(void) {
    for (int osk=0;osk<=2;++osk) for (int status=-1;status<=1;++status) {
        radio=5;prepare(0,osk,status);assert(result==0 && calls==1);
        prepare(EIO,osk,status);assert(result==ENXIO && !calls);
        radio=4;prepare(0,osk,status);assert(result==ENXIO && !calls);
        radio=0;prepare(0,osk,status);assert(result==ENXIO && !calls);
    }
    missing=-1;assert(!dirs_check() && !creates);
    missing=0;assert(dirs_check()==ENOENT && !creates);
    missing=2;assert(dirs_check()==ENOENT && !creates);
    missing=1;denial=1;assert(dirs_check()==EPERM && !creates);
    denial=0;assert(!dirs_check() && creates==1);
    missing=1;raced=1;assert(!dirs_check() && creates==2);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "gate"
            subprocess.run(["clang", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O1",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                            "-x", "c", "-", "-o", exe], text=True, check=True,
                           input=harness.replace("@DIRS@", dirs).replace("@GATE@", gate))
            subprocess.run([exe], check=True)

    def test_wifi_power_scan_phy_and_handover(self):
        stub = (
            'enum { kEvPowerChanged = 1, kEvSsidChanged = 2, kEvBssidChanged = 3, kEvLinkChanged = 4, kEvAssocDone = 9, kEvScanDone = 10 };\n'
            'unsigned gScanCursor, gScanning;\n'
            'void on_scan_done() { __atomic_store_n(&gScanning, 0u, __ATOMIC_RELEASE); gScanCursor = 0; post_event(kEvScanDone, nullptr, 0); }\n'
            '  if (code != kEvScanDone || error) log(6, "wifi-net: event %u bytes %u -> %d", code, static_cast<unsigned>(length), error);\n'
            '  mbuf_pkthdr_setlen(m, length); mbuf_pkthdr_setrcvif(m, gIf);\n'
            '  mbuf_pkthdr_setheader(m, mbuf_data(m)); mbuf_adj(m, 14);   // the stack wants the Ethernet header apart from the payload\n'
            '    case kPower: { uint32_t in[6]; if (copy_in(rq, in, sizeof in)) return EFAULT; '
            'gUserJoin = true; gPower = in[2] != 0; log(6, "wifi-net: power set %u", in[2]); '
            'if (!gPower) disconnect_user(); nw_wifi_power(gPower); sheng_wifi_wake(); '
            'post_event(kEvPowerChanged, nullptr, 0); return 0; }\n'
            '      if (scanType == kScanTypeCached && nw_wifi_bss_count() > 0) { gScanCursor = 0; gResultsShown = 24; return 0; }\n'
            '        gScanning = 1; gScanCursor = 0;\n'
            '      gScanning = 1; gScanCursor = 0;\n'
            '    case kScanCacheClear: case kLocale: case kCountryCode: case kPowerSave: case kAuthType: case kCipherKey: return 0;\n'
            '  case kPhyMode: w[0] = 1; w[1] = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x20 | 0x40; w[2] = st.state == NW_STA_UP ? 0x8 : 0; return copy_out(rq, w, 12);\n'
            '  case kScanResult: {\n'
            '    // A held network that has not been heard for a minute is passed over (WifiScanPolicy.h).\n'
            '    nw_bss_info b; const int count = nw_wifi_bss_count();\n'
            '    do {\n'
            '      if (gScanCursor >= static_cast<unsigned>(count) || nw_wifi_bss_get(static_cast<int>(gScanCursor), &b)) { gScanCursor = 0; return EIO; }   // after the last record\n'
            '      gScanCursor++;\n'
            '    } while (sheng_wifi_held_stale(b.age_ms));\n'
            '    fill_result(out.res, b, rq.req_len);\n'
            '    if (gResultsShown < 24) { ++gResultsShown; log(6, "wifi-net: scan result %u: %u MHz, %d dBm, name of %u bytes", gScanCursor, b.freq_mhz, b.signal_dbm, b.ssid_len); }\n'
            '    return copy_out(rq, &out.res, sizeof out.res); }\n'
            '  bool attached = false;\n'
            '  for (unsigned waited = 0; !(attached = sheng_ethernet_wifi_attach(ethernet_output, request, kernelRequest)) && waited < 30000; waited += 100) IOSleep(100);\n'
            '  if (!attached) { log(3, "wifi-net: no Ethernet controller (ethernet=1) to carry the module\'s frames"); return; }\n'
            '  gIf = sheng_ethernet_ifnet();\n'
            'void post_link(bool up) {\n'
            '  gLinkUpMs = up ? continuous_ms() : 0;\n'
            '  sheng_ethernet_wifi_link(up);   // the family posts the link events and sets the interface\'s flags\n'
            '}\n'
            '    link_event ev; memset(&ev, 0, sizeof ev); ev.rssi = st.signal_dbm; ev.noise = static_cast<uint16_t>(-95); ev.snr = st.signal_dbm > -95 ? st.signal_dbm + 95 : 0;\n'
            '    post_event(kEvLinkChanged, &ev, sizeof ev);\n'
            '  link_event event{}; event.rssi = status->signal_dbm;\n'
            '  event.noise = static_cast<uint16_t>(-95); event.snr = status->signal_dbm > -95 ? status->signal_dbm + 95 : 0;\n'
            '  post_event(kEvLinkChanged, &event, sizeof event);\n'
        )
        adapted = adapt_net(stub)
        self.assertIn('kEvScanCacheUpdated = 15', adapted)
        self.assertIn('code != kEvScanDone && code != kEvScanCacheUpdated', adapted)
        self.assertIn('gaokun_wifi_consume_preready_power', adapted)
        self.assertIn('ifnet_set_link_quality(gIf, q)', adapted)
        self.assertEqual(adapted.count('update_link_quality(true, '), 2)
        tap_pos = adapted.index('bpf_tap_in(gIf, DLT_EN10MB, m, nullptr, 0);')
        adj_pos = adapted.index('mbuf_adj(m, 14);')
        self.assertLess(tap_pos, adj_pos)

        cursor_decl = adapted[adapted.index('unsigned gScanCursor'):adapted.index('void on_scan_done')]
        on_scan_done = adapted[adapted.index('void on_scan_done'):adapted.index('  if ((code !=')]
        case_body = adapted[adapted.index('    case kPower: {'):adapted.index('      if (scanType ==')]
        clear_body = adapted[adapted.index('    case kScanCacheClear:'):adapted.index('  case kPhyMode: {')]
        phy_body = adapted[adapted.index('  case kPhyMode: {'):adapted.index('  case kScanResult: {')]
        scan_body = adapted[adapted.index('  case kScanResult: {'):adapted.index('  auto applyPreReadyPower')]
        attach_body = adapted[adapted.index('  auto applyPreReadyPower'):adapted.index('int gLastLinkQuality')]
        lqm_body = adapted[adapted.index('int gLastLinkQuality'):adapted.index('    link_event ev;')]

        harness = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <string.h>
enum {
    kPower = 1, kPhyMode = 14, kScanResult = 11, kScanCacheClear = 90,
    kLocale = 28, kCountryCode = 51, kPowerSave = 5, kAuthType = 2, kCipherKey = 3,
    kEvPowerChanged = 1, kEvScanDone = 10, kEvScanCacheUpdated = 15
};
enum { NW_STA_OFF = 0, NW_STA_IDLE = 1, NW_STA_SCAN = 2, NW_STA_UP = 5 };
struct nw_wifi_status { uint32_t state; uint8_t bssid[6]; uint32_t freq_mhz; };
struct nw_bss_info { uint8_t bssid[6]; uint32_t freq_mhz; int8_t signal_dbm; uint8_t ssid_len; uint32_t age_ms; uint16_t ie_len; uint8_t ie[384]; };
struct apple80211req { uint32_t val; bool fail; uint32_t req_len; };
struct scan_result { uint32_t freq_mhz; };
struct Out { scan_result res; };

static bool gUserJoin = false, gPower = true;
static uint32_t gRawState = NW_STA_UP;
static int gDisconnects = 0, gPowerCalls = 0, gLastPowerArg = -1, gWakes = 0;
static int gEvents = 0, gLastEvent = 0, gScanCacheEvents = 0, gScanDoneEvents = 0;
static nw_bss_info gBss[8]{};
static int gBssCount = 0;
static int gFailBssIndex = -1;
static bool gFailCopyOut = false;
static uint32_t gCopyOutWords[4]{};
static unsigned gResultsShown = 0;
static int gPreReadyConsumeQueue[4] = {-1, -1, -1, -1};
static int gPreReadyConsumeIdx = 0;
static int gLock = 0, gIf = 0;
static int ethernet_output = 0, request = 0, kernelRequest = 0;
static uint64_t gLinkUpMs = 0;
static int gLqmCalls = 0, gLastLqmSet = -999;
static uint64_t continuous_ms() { return 1234; }
static void sheng_ethernet_wifi_link(bool) {}
static int ifnet_set_link_quality(int ifp, int q) {
    if (!ifp) return EINVAL;
    ++gLqmCalls;
    gLastLqmSet = q;
    return 0;
}

static void post_event(int ev, const void *, size_t) {
    gLastEvent = ev;
    ++gEvents;
    if (ev == kEvScanCacheUpdated) ++gScanCacheEvents;
    if (ev == kEvScanDone) ++gScanDoneEvents;
}
@CURSOR_DECL@
@ON_SCAN_DONE@

extern "C" int gaokun_wifi_consume_preready_power(void) {
    if (gPreReadyConsumeIdx >= 4) return -1;
    return gPreReadyConsumeQueue[gPreReadyConsumeIdx++];
}
static int copy_in(apple80211req &rq, uint32_t *in, size_t n) {
    if (rq.fail) return EFAULT;
    memset(in, 0, n);
    in[2] = rq.val;
    return 0;
}
static int copy_out(apple80211req &, const void *src, size_t n) {
    if (gFailCopyOut) return EFAULT;
    if (n == 12) memcpy(gCopyOutWords, src, n);
    return 0;
}
static void log(int, const char *, ...) {}
static void nw_wifi_status_get(nw_wifi_status *out) { out->state = gRawState; }
static int nw_wifi_bss_count() { return gBssCount; }
static int nw_wifi_bss_get(int i, nw_bss_info *out) {
    if (i < 0 || i >= gBssCount || i == gFailBssIndex) return ENOENT;
    *out = gBss[i];
    return 0;
}
static bool sheng_wifi_held_stale(uint32_t age_ms) { return age_ms > 60000u; }
static void fill_result(scan_result &r, const nw_bss_info &b, uint32_t) { r.freq_mhz = b.freq_mhz; }
static void disconnect_user() { ++gDisconnects; }
static void nw_wifi_power(bool on) { ++gPowerCalls; gLastPowerArg = on ? 1 : 0; gRawState = on ? NW_STA_IDLE : NW_STA_OFF; }
static void sheng_wifi_wake() { ++gWakes; }
static bool sheng_ethernet_wifi_attach(int, int, int);
static int sheng_ethernet_ifnet() { return 1; }
static void IOSleep(int) {}
static int gLockDepth = 0, gLockAcquires = 0;
static void (*gDuringAttachHook)() = nullptr;
static void lck_mtx_lock(int &) { assert(gLockDepth == 0); ++gLockDepth; ++gLockAcquires; }
static void lck_mtx_unlock(int &) { assert(gLockDepth == 1); --gLockDepth; }
static bool sheng_ethernet_wifi_attach(int, int, int) {
    assert(gLockDepth == 0);
    if (gDuringAttachHook) gDuringAttachHook();
    return true;
}

static int handle_power(apple80211req &rq) {
    switch (kPower) {
@CASE@
    }
    return EINVAL;
}
static int handle_clear() {
    switch (kScanCacheClear) {
@CLEAR@
    }
    return EINVAL;
}
static int handle_phy(const nw_wifi_status &st, apple80211req &rq) {
    uint32_t w[4]{};
    switch (kPhyMode) {
@PHY@
    }
    return EINVAL;
}
static int handle_scan_step(apple80211req &rq) {
    Out out{};
    switch (kScanResult) {
@SCAN@
    }
    return EINVAL;
}
static void run_attach_handover() {
@ATTACH@
}
@LQM@
static void reset_counts() {
    gDisconnects = gPowerCalls = gWakes = gEvents = gLastEvent = gScanCacheEvents = gScanDoneEvents = 0;
    gLockAcquires = 0;
    gLastPowerArg = -1;
    gDuringAttachHook = nullptr;
}
int main() {
    // 1. Power idempotency checks.
    gUserJoin = false; gLivePowerSet = false; gPower = true; gRawState = NW_STA_UP; reset_counts();
    apple80211req r1{1, false, 24};
    assert(handle_power(r1) == 0 && gUserJoin && gLivePowerSet && gPower && gRawState == NW_STA_UP);
    assert(gPowerCalls == 0 && gDisconnects == 0 && gWakes == 0 && gEvents == 1 && gLastEvent == kEvPowerChanged);

    gPower = true; gRawState = NW_STA_OFF; reset_counts();
    apple80211req r3{1, false, 24};
    assert(handle_power(r3) == 0 && gPower && gRawState == NW_STA_IDLE && gPowerCalls == 1 && gLastPowerArg == 1);

    gPower = true; gRawState = NW_STA_UP; reset_counts();
    apple80211req r4{0, false, 24};
    assert(handle_power(r4) == 0 && !gPower && gRawState == NW_STA_OFF && gDisconnects == 1 && gPowerCalls == 1 && gLastPowerArg == 0);

    apple80211req r6{0, true, 24};
    reset_counts();
    assert(handle_power(r6) == EFAULT && gPowerCalls == 0 && gEvents == 0);

    // 2. Full kScanResult walk: aged-only BSS (>60,000 ms) returns 0 records and posts 0 events.
    apple80211req scanRq{0, false, sizeof(scan_result)};
    reset_counts(); gScanCursor = 0; gScanDelivered = false; gScanCacheGen = 1; gScanNotifiedGen = 0;
    gFailBssIndex = -1; gFailCopyOut = false;
    gBssCount = 1; gBss[0] = {}; gBss[0].age_ms = 60001u;
    assert(handle_scan_step(scanRq) == EIO);
    assert(gScanCursor == 0 && gScanCacheEvents == 0);

    // 3. Full kScanResult walk: reading the same unchanged cache 3 times posts event 15 only ONCE.
    reset_counts(); gBssCount = 2;
    gBss[0] = {}; gBss[0].freq_mhz = 5745; gBss[0].age_ms = 1000u;
    gBss[1] = {}; gBss[1].freq_mhz = 5180; gBss[1].age_ms = 2000u;
    for (int walk = 0; walk < 3; ++walk) {
        assert(handle_scan_step(scanRq) == 0);
        assert(handle_scan_step(scanRq) == 0);
        assert(handle_scan_step(scanRq) == EIO);
    }
    assert(gScanCacheEvents == 1);

    // 4. New scan completion (on_scan_done) advances generation -> next full walk posts 1 new event.
    on_scan_done();
    assert(gScanDoneEvents == 1);
    assert(handle_scan_step(scanRq) == 0);
    assert(handle_scan_step(scanRq) == 0);
    assert(handle_scan_step(scanRq) == EIO);
    assert(gScanCacheEvents == 2);

    // 5. Failed second BSS lookup mid-walk posts 0 events even after first record succeeded.
    on_scan_done();
    reset_counts();
    gFailBssIndex = 1;
    assert(handle_scan_step(scanRq) == 0);   // index 0 delivered
    assert(handle_scan_step(scanRq) == EIO); // index 1 lookup failure -> NO event 15!
    assert(gScanCursor == 0 && !gScanDelivered && gScanCacheEvents == 0);
    gFailBssIndex = -1;

    // 6. copy_out failure does not mark delivered and posts 0 events.
    on_scan_done();
    reset_counts();
    gBssCount = 1; gFailCopyOut = true;
    assert(handle_scan_step(scanRq) == EFAULT);
    gFailCopyOut = false;
    assert(handle_scan_step(scanRq) == EIO);
    assert(gScanCacheEvents == 0);

    // 7. kScanCacheClear resets cursor/delivery and marks current generation notified.
    on_scan_done();
    reset_counts();
    assert(handle_clear() == 0);
    assert(handle_scan_step(scanRq) == 0);
    assert(handle_scan_step(scanRq) == EIO);
    assert(gScanCacheEvents == 0);

    // 8. kPhyMode strict IE capability length validation matching nw_sta.c (HT>=26, 5GHz VHT>=12+HT, no HE overclaim).
    apple80211req dummy{};
    nw_wifi_status st{};
    const uint8_t bssid[6] = {0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff};
    memcpy(st.bssid, bssid, 6);
    gBss[0] = {}; memcpy(gBss[0].bssid, bssid, 6);
    constexpr uint32_t kSup = 0x1u | 0x2u | 0x4u | 0x8u | 0x10u | 0x80u;

    st.state = NW_STA_IDLE; st.freq_mhz = 5745; gBssCount = 0;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[0] == 1 && gCopyOutWords[1] == kSup && gCopyOutWords[2] == 0);

    st.state = NW_STA_UP; gBssCount = 1;

    // Empty HT (45,0), empty VHT (191,0), extension-only HE (255,1,35) MUST NOT report n/ac/ax!
    const uint8_t emptyIes[] = {45, 0, 191, 0, 255, 1, 35};
    memcpy(gBss[0].ie, emptyIes, sizeof emptyIes); gBss[0].ie_len = sizeof emptyIes;
    st.freq_mhz = 5745;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[2] == 0x2u);
    st.freq_mhz = 2437;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[2] == 0x8u);

    // Short HT (len=25) + short VHT (len=11) MUST NOT report n/ac!
    uint8_t shortIes[2 + 25 + 2 + 11]{};
    shortIes[0] = 45; shortIes[1] = 25;
    shortIes[27] = 191; shortIes[28] = 11;
    memcpy(gBss[0].ie, shortIes, sizeof shortIes); gBss[0].ie_len = sizeof shortIes;
    st.freq_mhz = 5745;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[2] == 0x2u);

    // Full 26-byte HT on 2.4 GHz -> 802.11n (0x10); VHT on 2.4 GHz ignored.
    uint8_t htVhtIes[2 + 26 + 2 + 12 + 2 + 22]{};
    htVhtIes[0] = 45; htVhtIes[1] = 26;
    htVhtIes[28] = 191; htVhtIes[29] = 12;
    htVhtIes[42] = 255; htVhtIes[43] = 22; htVhtIes[44] = 35; // AP HE cap present
    memcpy(gBss[0].ie, htVhtIes, sizeof htVhtIes); gBss[0].ie_len = sizeof htVhtIes;
    st.freq_mhz = 2437;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[2] == 0x10u);
    // On 5 GHz with valid HT(26) + VHT(12) + AP HE(22): reports negotiated 802.11ac (0x80), never overclaims 11ax.
    st.freq_mhz = 5745;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[2] == 0x80u);

    // Valid VHT(12) WITHOUT valid HT(26) falls back to 11a (matches nw_sta.c line 285).
    uint8_t vhtOnly[2 + 12]{};
    vhtOnly[0] = 191; vhtOnly[1] = 12;
    memcpy(gBss[0].ie, vhtOnly, sizeof vhtOnly); gBss[0].ie_len = sizeof vhtOnly;
    st.freq_mhz = 5745;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[2] == 0x2u);

    // 9. Deferred pre-ready power handover at attach (both directions + gLock serialization):
    // 9a. Pre-ready power-off only -> applies gPower=false before auto-join.
    reset_counts(); gUserJoin = false; gLivePowerSet = false; gPower = true; gRawState = NW_STA_IDLE;
    gPreReadyConsumeIdx = 0; gPreReadyConsumeQueue[0] = 0; gPreReadyConsumeQueue[1] = -1;
    run_attach_handover();
    assert(gIf == 1 && !gPower && gUserJoin && gPowerCalls == 1 && gLastPowerArg == 0 && gWakes == 1 && gRawState == NW_STA_OFF && gLockDepth == 0 && gLockAcquires == 2);

    // 9b. ON -> OFF during attach loop applies power-off once without cycling initial ON radio.
    reset_counts(); gUserJoin = false; gLivePowerSet = false; gPower = true; gRawState = NW_STA_IDLE;
    gPreReadyConsumeIdx = 0; gPreReadyConsumeQueue[0] = 1; gPreReadyConsumeQueue[1] = 0;
    run_attach_handover();
    assert(!gPower && gUserJoin && gPowerCalls == 1 && gLastPowerArg == 0 && gRawState == NW_STA_OFF && gLockDepth == 0);

    // 9c. OFF -> ON during attach loop restores radio back ON (reversing queued requests).
    reset_counts(); gUserJoin = false; gLivePowerSet = false; gPower = true; gRawState = NW_STA_IDLE;
    gPreReadyConsumeIdx = 0; gPreReadyConsumeQueue[0] = 0; gPreReadyConsumeQueue[1] = 1;
    run_attach_handover();
    assert(gPreReadyConsumeIdx == 2 && !gLivePowerSet && gPower && gUserJoin &&
           gPowerCalls == 2 && gLastPowerArg == 1 && gWakes == 2 && gRawState == NW_STA_IDLE && gLockDepth == 0);

    // 9d. ON -> ON on already-on radio never cycles nw_wifi_power().
    reset_counts(); gUserJoin = false; gLivePowerSet = false; gPower = true; gRawState = NW_STA_IDLE;
    gPreReadyConsumeIdx = 0; gPreReadyConsumeQueue[0] = 1; gPreReadyConsumeQueue[1] = 1;
    run_attach_handover();
    assert(gPower && gPowerCalls == 0 && gRawState == NW_STA_IDLE && gLockDepth == 0);

    // 9e. OFF -> OFF never double-toggles an already-off radio.
    reset_counts(); gUserJoin = false; gLivePowerSet = false; gPower = true; gRawState = NW_STA_IDLE;
    gPreReadyConsumeIdx = 0; gPreReadyConsumeQueue[0] = 0; gPreReadyConsumeQueue[1] = 0;
    run_attach_handover();
    assert(!gPower && gPowerCalls == 1 && gLastPowerArg == 0 && gRawState == NW_STA_OFF && gLockDepth == 0);

    // 9f. Live kPower SET(1) during attachment takes gLock and wins over a stale queued pre-ready OFF.
    reset_counts(); gUserJoin = false; gLivePowerSet = false; gPower = true; gRawState = NW_STA_IDLE;
    gPreReadyConsumeIdx = 0; gPreReadyConsumeQueue[0] = 0; gPreReadyConsumeQueue[1] = 0;
    gDuringAttachHook = []() {
        apple80211req onRq{1, false, 24};
        assert(handle_power(onRq) == 0);
    };
    run_attach_handover();
    assert(gLivePowerSet && gPower && gLastPowerArg == 1 && gPowerCalls == 2 && gRawState == NW_STA_IDLE &&
           gPreReadyConsumeIdx == 2 && gLockDepth == 0 && gLockAcquires == 3);

    // 9g. Live kPower SET(0) during attachment takes gLock and wins over a stale queued pre-ready ON.
    reset_counts(); gUserJoin = false; gLivePowerSet = false; gPower = true; gRawState = NW_STA_IDLE;
    gPreReadyConsumeIdx = 0; gPreReadyConsumeQueue[0] = 1; gPreReadyConsumeQueue[1] = 1;
    gDuringAttachHook = []() {
        apple80211req offRq{0, false, 24};
        assert(handle_power(offRq) == 0);
    };
    run_attach_handover();
    assert(gLivePowerSet && !gPower && gLastPowerArg == 0 && gPowerCalls == 1 && gRawState == NW_STA_OFF &&
           gPreReadyConsumeIdx == 2 && gLockDepth == 0 && gLockAcquires == 3);

    // 10. Link quality (State:/Network/Interface/en0/LinkQuality) thresholds and coalescing:
    gIf = 1; gPower = true; gLqmCalls = 0; gLastLqmSet = -999; gLastLinkQuality = -99;
    update_link_quality(true, -55);
    assert(gLastLqmSet == 100 && gLqmCalls == 1);
    update_link_quality(true, -60); // still GOOD -> coalesced
    assert(gLqmCalls == 1);
    update_link_quality(true, -75);
    assert(gLastLqmSet == 50 && gLqmCalls == 2);
    update_link_quality(true, -88);
    assert(gLastLqmSet == 20 && gLqmCalls == 3);
    update_link_quality(true, 0); // unknown initial RSSI on UP -> GOOD (100)
    assert(gLastLqmSet == 100 && gLqmCalls == 4);
    post_link(false); // radio still ON -> UNKNOWN (-1)
    assert(gLastLqmSet == -1 && gLqmCalls == 5);
    gPower = false;
    post_link(false); // radio OFF -> OFF (-2)
    assert(gLastLqmSet == -2 && gLqmCalls == 6 && gLinkUpMs == 0);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "wifi_power"
            subprocess.run(["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O1",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                            "-x", "c++", "-", "-o", exe], text=True, check=True,
                           input=harness.replace("@CURSOR_DECL@", cursor_decl)
                                        .replace("@ON_SCAN_DONE@", on_scan_done)
                                        .replace("@CASE@", case_body)
                                        .replace("@CLEAR@", clear_body)
                                        .replace("@PHY@", phy_body)
                                        .replace("@SCAN@", scan_body)
                                        .replace("@ATTACH@", attach_body)
                                        .replace("@LQM@", lqm_body))
            subprocess.run([exe], check=True)

    def test_wifi_preready_request(self):
        harness = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <string.h>
#define SHENG_WIFI_SCAN_RESULT_BYTES 0x8e8
#define SHENG_WIFI_SCAN_ELEMENTS 0x8c
#define SHENG_WIFI_SCAN_ELEMENTS_BYTES 0x840
#define SHENG_WIFI_SCAN_TIMESTAMP 0x8d0
#define SHENG_WIFI_CAPS_BYTES 16
struct sheng_wifi_channel { uint32_t version, channel, flags; };
struct sheng_wifi_scan_result {
    uint32_t version;
    sheng_wifi_channel ch;
    int16_t rssi;
    uint16_t beacon_interval, capability;
    uint8_t bssid[6];
    uint8_t pad0[0x60 - 28];
    uint8_t ssid_length;
    uint8_t ssid[32];
    uint8_t pad1[0x8c - 0x60 - 33];
    uint8_t elements[SHENG_WIFI_SCAN_ELEMENTS_BYTES];
    uint16_t elements_length;
    uint8_t pad2[0x8d0 - 0x8c - SHENG_WIFI_SCAN_ELEMENTS_BYTES - 2];
    uint64_t timestamp;
    uint8_t pad3[0x8e8 - 0x8d0 - 8];
};
static inline void sheng_wifi_caps_fill(uint8_t *out) { memset(out, 0, SHENG_WIFI_CAPS_BYTES); out[0] = 0x55; }
static inline bool sheng_wifi_held_stale(uint32_t) { return false; }
static inline void sheng_wifi_scan_result_stamp(sheng_wifi_scan_result *, const uint8_t *, uint16_t, uint32_t, uint64_t, uint32_t) {}
#include "GaokunWifiMenu.h"

int main() {
    using namespace gkwlan;
    Reply out{};
    unsigned size = 0;
    PreReadyPower pwrState{};

    // Early read-only bind queries succeed cleanly while WCN6855 firmware is still loading.
    Request drv{}; drv.type = Driver; drv.len = 256;
    assert(preReadyRequest(drv, false, nullptr, 0, out, size, &pwrState) == 0 && size == 256 && !strcmp((char *)out.bytes, "nativewifi 1"));

    Request hw{}; hw.type = Hardware; hw.len = 256;
    assert(preReadyRequest(hw, false, nullptr, 0, out, size, &pwrState) == 0 && size == 256 && !strcmp((char *)out.bytes, "WCN6855"));

    Request pwr{}; pwr.type = Power; pwr.len = 24;
    assert(preReadyRequest(pwr, false, nullptr, 0, out, size, &pwrState) == 0 && size == 24 && out.word[0] == 1 && out.word[1] == 1 && out.word[2] == 0);

    Request st{}; st.type = State; st.len = 0;
    assert(preReadyRequest(st, false, nullptr, 0, out, size, &pwrState) == 0 && size == 0 && st.value == 0);

    Request op{}; op.type = Op; op.len = 0;
    assert(preReadyRequest(op, false, nullptr, 0, out, size, &pwrState) == 0 && op.value == 1);

    Request phy{}; phy.type = Phy; phy.len = 12;
    assert(preReadyRequest(phy, false, nullptr, 0, out, size, &pwrState) == 0 && size == 12 && out.word[0] == 1 && out.word[1] == kPhySupported && out.word[2] == 0);

    Request caps{}; caps.type = Caps; caps.len = SHENG_WIFI_CAPS_BYTES;
    assert(preReadyRequest(caps, false, nullptr, 0, out, size, &pwrState) == 0 && size == SHENG_WIFI_CAPS_BYTES && out.bytes[0] == 0x55);

    Request cc{}; cc.type = CountryCode; cc.len = 3;
    assert(preReadyRequest(cc, false, nullptr, 0, out, size, &pwrState) == 0 && size == 3 && !memcmp(out.bytes, "00\0", 3));

    Request ch{}; ch.type = Supported; ch.len = sizeof(Channels);
    assert(preReadyRequest(ch, false, nullptr, 0, out, size, &pwrState) == 0 && size == sizeof(Channels) && out.bands.version == 1 && out.bands.count == 20);
    assert((out.bands.list[0].flags & 0x80u) != 0);

    Request ssid{}; ssid.type = Ssid; ssid.len = 32;
    assert(preReadyRequest(ssid, false, nullptr, 0, out, size, &pwrState) == ENOENT);

    Request next{}; next.type = Next; next.len = sizeof(Result);
    assert(preReadyRequest(next, false, nullptr, 0, out, size, &pwrState) == EIO);

    // Set operations: radio actions report ENETDOWN; zero-length / short Power SET rejected with EINVAL.
    Request scan{}; scan.type = Scan; scan.len = 64;
    assert(preReadyRequest(scan, true, nullptr, 0, out, size, &pwrState) == ENETDOWN);
    Request assoc{}; assoc.type = Assoc; assoc.len = 64;
    assert(preReadyRequest(assoc, true, nullptr, 0, out, size, &pwrState) == ENETDOWN);

    Request pwrSetZero{}; pwrSetZero.type = Power; pwrSetZero.len = 0;
    assert(preReadyRequest(pwrSetZero, true, nullptr, 0, out, size, &pwrState) == EINVAL);
    uint8_t shortBuf[8]{};
    Request pwrSetShort{}; pwrSetShort.type = Power; pwrSetShort.len = 8;
    assert(preReadyRequest(pwrSetShort, true, shortBuf, 8, out, size, &pwrState) == EINVAL);
    assert(pwrState.consume() == -1);

    // Valid Power SET(0) is retained and consumed cleanly; last valid request wins.
    uint32_t offWords[6] = {1, 1, 0, 0, 0, 0};
    uint32_t onWords[6] = {1, 1, 1, 0, 0, 0};
    Request pwrSet{}; pwrSet.type = Power; pwrSet.len = 24;
    assert(preReadyRequest(pwrSet, true, reinterpret_cast<const uint8_t *>(offWords), 24, out, size, &pwrState) == 0);
    assert(pwrState.consume() == 0);
    assert(pwrState.consume() == -1);
    assert(preReadyRequest(pwrSet, true, reinterpret_cast<const uint8_t *>(offWords), 24, out, size, &pwrState) == 0);
    assert(preReadyRequest(pwrSet, true, reinterpret_cast<const uint8_t *>(onWords), 24, out, size, &pwrState) == 0);
    assert(pwrState.consume() == 1);
    assert(preReadyRequest(pwrSet, true, reinterpret_cast<const uint8_t *>(onWords), 24, out, size, &pwrState) == 0);
    assert(preReadyRequest(pwrSet, true, reinterpret_cast<const uint8_t *>(offWords), 24, out, size, &pwrState) == 0);
    assert(pwrState.consume() == 0);

    // Bounds checks
    Request badLen{}; badLen.type = Driver; badLen.len = dataMax + 1;
    assert(preReadyRequest(badLen, false, nullptr, 0, out, size, &pwrState) == EINVAL);
    Request zeroBuf{}; zeroBuf.type = Power; zeroBuf.len = 0;
    assert(preReadyRequest(zeroBuf, false, nullptr, 0, out, size, &pwrState) == EINVAL);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            for hdr in ("WifiScan.h", "WifiScanPolicy.h", "WifiScanResult.h"):
                (Path(tmp) / hdr).write_text("#pragma once\n")
            exe = Path(tmp) / "wifi_preready"
            subprocess.run(["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O1",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                            f"-I{tmp}", f"-I{ROOT / 'board/gaokun3/package'}",
                            "-x", "c++", "-", "-o", exe], text=True, check=True,
                           input=harness)
            subprocess.run([exe], check=True)

    def test_wifi_mrrs_cfgwrite(self):
        # Verify adapt() lifts Ath12kWifi@61c3fac's 128 B MRRS clamp (0x80000008) to 512 B
        # without clobbering other Device Control bits or non-zero MRRS settings.
        harness = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
static uint32_t gCfg[1024]{};
static uint32_t gPcieCap = 0x70;
static bool cfgValid(uint32_t off, int size) { return (size == 1 || size == 2 || size == 4) && off < 4096 && !(off & (unsigned(size) - 1)); }
static uint32_t cfgOffset(int off) { const uint32_t o = uint32_t(off); return o & 0x80000000u ? gPcieCap + (o & 0x7fffffffu) : o; }
static int cfgWrite(int off, int size, uint32_t v) {
  if (!cfgValid(cfgOffset(off), size)) return EINVAL;
  if (uint32_t(off) == 0x80000008u && size == 2 && !(v & 0x7000u)) v |= 2u << 12;
  const uint32_t o = cfgOffset(off), at = (o & 0xffcu) / 4;
  if (size != 4) {
    const unsigned shift = (size == 2 ? (o & 2) : (o & 3)) * 8;
    const uint32_t mask = (size == 2 ? 0xffffu : 0xffu) << shift;
    v = (gCfg[at] & ~mask) | ((v << shift) & mask);
  }
  gCfg[at] = v;
  return 0;
}
int main() {
  // 128 B clamp (bits 14:12 == 0) is lifted to 512 B (code 2) while preserving lower bits.
  assert(cfgWrite(int(0x80000008u), 2, 0x081fu) == 0);
  assert((gCfg[0x78 / 4] & 0xffffu) == 0x281fu);
  // Explicit non-zero MRRS (e.g. 256 B, code 1) is preserved untouched.
  assert(cfgWrite(int(0x80000008u), 2, 0x181fu) == 0);
  assert((gCfg[0x78 / 4] & 0xffffu) == 0x181fu);
  // Unrelated register writes are untouched.
  assert(cfgWrite(0x04, 2, 0x0006u) == 0);
  assert((gCfg[1] & 0xffffu) == 0x0006u);
  return 0;
}
"""
        port_src = (ROOT / "tools/_lib/wifi/port.py").read_text()
        self.assertIn("if (uint32_t(off) == 0x80000008u && size == 2 && !(v & 0x7000u)) v |= 2u << 12;", port_src)
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "wifi_mrrs"
            subprocess.run(["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O1",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                            "-x", "c++", "-", "-o", exe], text=True, check=True,
                           input=harness)
            subprocess.run([exe], check=True)


if __name__ == "__main__":
    unittest.main()
