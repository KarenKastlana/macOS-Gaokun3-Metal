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

    def test_wifi_power_idempotent(self):
        stub = (
            'enum { kEvPowerChanged = 1, kEvSsidChanged = 2, kEvBssidChanged = 3, kEvLinkChanged = 4, kEvAssocDone = 9, kEvScanDone = 10 };\n'
            '  if (code != kEvScanDone || error) log(6, "wifi-net: event %u bytes %u -> %d", code, static_cast<unsigned>(length), error);\n'
            '  mbuf_pkthdr_setlen(m, length); mbuf_pkthdr_setrcvif(m, gIf);\n'
            '  mbuf_pkthdr_setheader(m, mbuf_data(m)); mbuf_adj(m, 14);   // the stack wants the Ethernet header apart from the payload\n'
            '    case kPower: { uint32_t in[6]; if (copy_in(rq, in, sizeof in)) return EFAULT; '
            'gUserJoin = true; gPower = in[2] != 0; log(6, "wifi-net: power set %u", in[2]); '
            'if (!gPower) disconnect_user(); nw_wifi_power(gPower); sheng_wifi_wake(); '
            'post_event(kEvPowerChanged, nullptr, 0); return 0; }\n'
            '  case kPhyMode: w[0] = 1; w[1] = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x20 | 0x40; w[2] = st.state == NW_STA_UP ? 0x8 : 0; return copy_out(rq, w, 12);\n'
            '      if (gScanCursor >= static_cast<unsigned>(count) || nw_wifi_bss_get(static_cast<int>(gScanCursor), &b)) { gScanCursor = 0; return EIO; }   // after the last record\n'
        )
        adapted = adapt_net(stub)
        self.assertIn('kEvScanCacheUpdated = 15', adapted)
        self.assertIn('code != kEvScanDone && code != kEvScanCacheUpdated', adapted)
        tap_pos = adapted.index('bpf_tap_in(gIf, DLT_EN10MB, m, nullptr, 0);')
        adj_pos = adapted.index('mbuf_adj(m, 14);')
        self.assertLess(tap_pos, adj_pos)
        case_body = adapted[adapted.index('    case kPower: {'):adapted.index('  case kPhyMode: {')]
        phy_body = adapted[adapted.index('  case kPhyMode: {'):adapted.index('      if (gScanCursor >=')]
        scan_line = adapted[adapted.index('      if (gScanCursor >='):adapted.index('\nextern "C" void gaokun_wifi_power_ready')]
        harness = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <string.h>
enum { kPower = 1, kPhyMode = 14, kEvPowerChanged = 1, kEvScanCacheUpdated = 15 };
enum { NW_STA_OFF = 0, NW_STA_IDLE = 1, NW_STA_SCAN = 2, NW_STA_UP = 5 };
struct nw_wifi_status { uint32_t state; uint8_t bssid[6]; uint32_t freq_mhz; };
struct nw_bss_info { uint8_t bssid[6]; uint16_t ie_len; uint8_t ie[384]; };
struct apple80211req { uint32_t val; bool fail; };
static bool gUserJoin = false, gPower = true;
static uint32_t gRawState = NW_STA_UP;
static int gDisconnects = 0, gPowerCalls = 0, gLastPowerArg = -1, gWakes = 0, gEvents = 0, gLastEvent = 0;
static nw_bss_info gBss{};
static int gBssCount = 0;
static uint32_t gCopyOutWords[4]{};
static unsigned gScanCursor = 0;
static int copy_in(apple80211req &rq, uint32_t *in, size_t n) {
    if (rq.fail) return EFAULT;
    memset(in, 0, n);
    in[2] = rq.val;
    return 0;
}
static int copy_out(apple80211req &, const void *src, size_t n) {
    assert(n == 12);
    memcpy(gCopyOutWords, src, n);
    return 0;
}
static void log(int, const char *, ...) {}
static void nw_wifi_status_get(nw_wifi_status *out) { out->state = gRawState; }
static int nw_wifi_bss_count() { return gBssCount; }
static int nw_wifi_bss_get(int i, nw_bss_info *out) {
    if (i < 0 || i >= gBssCount) return ENOENT;
    *out = gBss;
    return 0;
}
static void disconnect_user() { ++gDisconnects; }
static void nw_wifi_power(bool on) { ++gPowerCalls; gLastPowerArg = on ? 1 : 0; gRawState = on ? NW_STA_IDLE : NW_STA_OFF; }
static void sheng_wifi_wake() { ++gWakes; }
static void post_event(int ev, const void *, size_t) { gLastEvent = ev; ++gEvents; }
static int handle(apple80211req &rq) {
    switch (kPower) {
@CASE@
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
static int handle_scan_end(int count) {
    nw_bss_info b{};
@SCAN@
    return 0;
}
static void reset_counts() { gDisconnects = gPowerCalls = gWakes = gEvents = gLastEvent = 0; gLastPowerArg = -1; }
int main() {
    // 1. Redundant power=1 while associated: must NOT clear connection or wake worker.
    gUserJoin = false; gPower = true; gRawState = NW_STA_UP; reset_counts();
    apple80211req r1{1, false};
    assert(handle(r1) == 0 && gUserJoin && gPower && gRawState == NW_STA_UP);
    assert(gPowerCalls == 0 && gDisconnects == 0 && gWakes == 0 && gEvents == 1 && gLastEvent == kEvPowerChanged);

    // 2. Redundant power=1 during scan/idle: must NOT abort scan.
    const uint32_t onStates[] = {NW_STA_SCAN, NW_STA_IDLE};
    for (uint32_t st : onStates) {
        gPower = true; gRawState = st; reset_counts();
        apple80211req r{1, false};
        assert(handle(r) == 0 && gPower && gRawState == st && gPowerCalls == 0 && gEvents == 1);
    }

    // 3. power=1 while underlying radio is OFF: must still power radio on.
    gPower = true; gRawState = NW_STA_OFF; reset_counts();
    apple80211req r3{1, false};
    assert(handle(r3) == 0 && gPower && gRawState == NW_STA_IDLE);
    assert(gPowerCalls == 1 && gLastPowerArg == 1 && gWakes == 1 && gEvents == 1);

    // 4. power=0 while associated: must disconnect and power radio off.
    gPower = true; gRawState = NW_STA_UP; reset_counts();
    apple80211req r4{0, false};
    assert(handle(r4) == 0 && !gPower && gRawState == NW_STA_OFF);
    assert(gDisconnects == 1 && gPowerCalls == 1 && gLastPowerArg == 0 && gWakes == 1 && gEvents == 1);

    // 5. power=1 after power=0: must power radio back on.
    reset_counts();
    apple80211req r5{1, false};
    assert(handle(r5) == 0 && gPower && gRawState == NW_STA_IDLE);
    assert(gDisconnects == 0 && gPowerCalls == 1 && gLastPowerArg == 1 && gWakes == 1 && gEvents == 1);

    // 6. copy_in failure returns EFAULT with zero side effects.
    gPower = true; gRawState = NW_STA_UP; reset_counts();
    apple80211req r6{0, true};
    assert(handle(r6) == EFAULT && gPower && gPowerCalls == 0 && gEvents == 0);

    // 7. kPhyMode derives active PHY from associated BSS IEs (ax/ac/n/a/g) and tolerates truncated IEs.
    apple80211req dummy{};
    nw_wifi_status st{};
    const uint8_t bssid[6] = {0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff};
    memcpy(st.bssid, bssid, 6);
    memcpy(gBss.bssid, bssid, 6);
    constexpr uint32_t kSup = 0x1u | 0x2u | 0x4u | 0x8u | 0x10u | 0x80u | 0x100u;

    st.state = NW_STA_IDLE; st.freq_mhz = 5745; gBssCount = 0;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[0] == 1 && gCopyOutWords[1] == kSup && gCopyOutWords[2] == 0);

    st.state = NW_STA_UP; gBssCount = 1;
    // HE (802.11ax): Ext IE 255 + 35
    const uint8_t heIe[] = {45, 2, 0, 0, 191, 2, 0, 0, 255, 3, 35, 1, 2};
    memcpy(gBss.ie, heIe, sizeof heIe); gBss.ie_len = sizeof heIe;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[2] == 0x100u);

    // VHT (802.11ac): IE 191
    const uint8_t vhtIe[] = {45, 2, 0, 0, 191, 4, 1, 2, 3, 4};
    memcpy(gBss.ie, vhtIe, sizeof vhtIe); gBss.ie_len = sizeof vhtIe;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[2] == 0x80u);

    // HT (802.11n): IE 45
    const uint8_t htIe[] = {45, 2, 0, 0};
    memcpy(gBss.ie, htIe, sizeof htIe); gBss.ie_len = sizeof htIe;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[2] == 0x10u);

    // Truncated IE falls back cleanly by band (5 GHz -> 11a, 2.4 GHz -> 11g)
    const uint8_t badIe[] = {191, 200, 1, 2};
    memcpy(gBss.ie, badIe, sizeof badIe); gBss.ie_len = sizeof badIe;
    st.freq_mhz = 5745;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[2] == 0x2u);
    st.freq_mhz = 2437;
    assert(handle_phy(st, dummy) == 0 && gCopyOutWords[2] == 0x8u);

    // 8. kScanResult posts kEvScanCacheUpdated only when a non-empty walk finishes.
    reset_counts(); gScanCursor = 0; gBssCount = 0;
    assert(handle_scan_end(0) == EIO && gScanCursor == 0 && gEvents == 0);
    reset_counts(); gScanCursor = 3; gBssCount = 3;
    assert(handle_scan_end(3) == EIO && gScanCursor == 0 && gEvents == 1 && gLastEvent == kEvScanCacheUpdated);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "wifi_power"
            subprocess.run(["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O1",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                            "-x", "c++", "-", "-o", exe], text=True, check=True,
                           input=harness.replace("@CASE@", case_body)
                                        .replace("@PHY@", phy_body)
                                        .replace("@SCAN@", scan_line))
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

    // Early bind queries succeed cleanly while WCN6855 firmware is still loading.
    Request drv{}; drv.type = Driver; drv.len = 256;
    assert(preReadyRequest(drv, false, out, size) == 0 && size == 256 && !strcmp((char *)out.bytes, "nativewifi 1"));

    Request hw{}; hw.type = Hardware; hw.len = 256;
    assert(preReadyRequest(hw, false, out, size) == 0 && size == 256 && !strcmp((char *)out.bytes, "WCN6855"));

    Request pwr{}; pwr.type = Power; pwr.len = 24;
    assert(preReadyRequest(pwr, false, out, size) == 0 && size == 24 && out.word[0] == 1 && out.word[1] == 1 && out.word[2] == 0);

    Request st{}; st.type = State; st.len = 0;
    assert(preReadyRequest(st, false, out, size) == 0 && size == 0 && st.value == 0);

    Request op{}; op.type = Op; op.len = 0;
    assert(preReadyRequest(op, false, out, size) == 0 && op.value == 1);

    Request phy{}; phy.type = Phy; phy.len = 12;
    assert(preReadyRequest(phy, false, out, size) == 0 && size == 12 && out.word[0] == 1 && out.word[1] == kPhySupported && out.word[2] == 0);

    Request caps{}; caps.type = Caps; caps.len = SHENG_WIFI_CAPS_BYTES;
    assert(preReadyRequest(caps, false, out, size) == 0 && size == SHENG_WIFI_CAPS_BYTES && out.bytes[0] == 0x55);

    Request cc{}; cc.type = CountryCode; cc.len = 3;
    assert(preReadyRequest(cc, false, out, size) == 0 && size == 3 && !memcmp(out.bytes, "00\0", 3));

    Request ch{}; ch.type = Supported; ch.len = sizeof(Channels);
    assert(preReadyRequest(ch, false, out, size) == 0 && size == sizeof(Channels) && out.bands.version == 1 && out.bands.count == 20);
    assert((out.bands.list[0].flags & 0x80u) != 0);

    Request ssid{}; ssid.type = Ssid; ssid.len = 32;
    assert(preReadyRequest(ssid, false, out, size) == ENOENT);

    Request next{}; next.type = Next; next.len = sizeof(Result);
    assert(preReadyRequest(next, false, out, size) == EIO);

    // Set operations: radio actions report ENETDOWN, harmless state setters succeed.
    Request scan{}; scan.type = Scan; scan.len = 64;
    assert(preReadyRequest(scan, true, out, size) == ENETDOWN);
    Request assoc{}; assoc.type = Assoc; assoc.len = 64;
    assert(preReadyRequest(assoc, true, out, size) == ENETDOWN);
    Request pwrSet{}; pwrSet.type = Power; pwrSet.len = 24;
    assert(preReadyRequest(pwrSet, true, out, size) == 0);

    // Bounds checks
    Request badLen{}; badLen.type = Driver; badLen.len = dataMax + 1;
    assert(preReadyRequest(badLen, false, out, size) == EINVAL);
    Request zeroBuf{}; zeroBuf.type = Power; zeroBuf.len = 0;
    assert(preReadyRequest(zeroBuf, false, out, size) == EINVAL);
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
