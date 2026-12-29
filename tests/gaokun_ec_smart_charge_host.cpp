// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan unit tests for GaokunEcSmartCharge.h (strict 0xE3/0xE4-only RMW,
// zero 0xE5/0xE6 touches, bounds, boot-arg gate, readback verify, and fail-safe rollback).
#include "GaokunEcSmartCharge.h"
#include <cassert>
#include <cstdio>
#include <cstring>
#include <vector>

using namespace gaokun_ec;

static void testBootArgAndBounds() {
    bool en = true;
    uint8_t tgt = 99U;

    parseSmartChargeBootArg(0U, en, tgt);
    assert(!en && tgt == 0U);

    parseSmartChargeBootArg(1U, en, tgt);
    assert(en && tgt == 0U);

    parseSmartChargeBootArg(80U, en, tgt);
    assert(en && tgt == 80U);

    parseSmartChargeBootArg(50U, en, tgt);
    assert(en && tgt == 50U);

    parseSmartChargeBootArg(100U, en, tgt);
    assert(en && tgt == 100U);

    // Out-of-bounds boot args (e.g., typo 20 or 150) fail closed!
    for (uint32_t bad : {2U, 10U, 49U, 101U, 255U, 9999U}) {
        parseSmartChargeBootArg(bad, en, tgt);
        assert(!en && tgt == 0U);
    }

    SmartChargeConfig cfg{};
    for (uint8_t bad : {uint8_t(0), uint8_t(1), uint8_t(49), uint8_t(101), uint8_t(255)}) {
        assert(!planChargeLimit(bad, cfg));
    }
    for (uint8_t lim = 50U; lim <= 100U; ++lim) {
        assert(planChargeLimit(lim, cfg));
        assert(isValidSmartChargeWriteRange(cfg.startPct, cfg.endPct));
        assert(cfg.startPct < cfg.endPct);
        assert(cfg.mode == kSmartChargeModeNoDelay && cfg.delayHours == kSmartChargeDefaultDelay);
        if (lim == 100U) {
            assert(!cfg.limitActive && cfg.startPct == 95U && cfg.endPct == 100U);
        } else {
            assert(cfg.limitActive && cfg.endPct == lim && cfg.startPct == uint8_t(lim - 5U));
        }
    }

    assert(!isValidSmartChargeWriteRange(80U, 80U));
    assert(!isValidSmartChargeWriteRange(85U, 80U));
    assert(!isValidSmartChargeWriteRange(40U, 50U));
    assert(isValidSmartChargeWriteRange(75U, 80U));
    assert(isValidSmartChargeHwRange(10U, 80U));
    assert(!isValidSmartChargeHwRange(0U, 80U));
    assert(!isValidSmartChargeHwRange(80U, 80U));
}

static void testApplyReadbackAndRollback() {
    struct MockEc {
        // Real Huawei EC fw=0x303 factory default: {0x01, 0x48 (72h), 0x5f (95%), 0x64 (100%)}.
        uint8_t data[4] = {0x01U, 0x48U, 0x5FU, 0x64U};
        std::vector<uint8_t> ops;
        bool corruptReadback = false;
        bool failFirstRead   = false;
        bool failSecondRead  = false;
        bool failFirstWrite  = false;
        unsigned reads       = 0U;
        unsigned writes      = 0U;
    } ec;

    auto readData = [&](uint8_t out[4]) -> int {
        ec.ops.push_back(kEcSmartChargeDataRead);
        ++ec.reads;
        if (ec.failFirstRead && ec.reads == 1U) return -5;
        if (ec.failSecondRead && ec.reads >= 2U) return -5;
        memcpy(out, ec.data, 4U);
        if (ec.corruptReadback && ec.reads >= 2U) out[3] = 99U; // tamper endPct on verify
        return 0;
    };
    auto writeData = [&](const uint8_t in[4]) -> int {
        ec.ops.push_back(kEcSmartChargeDataWrite);
        ++ec.writes;
        if (ec.failFirstWrite && ec.writes == 1U) return -5;
        memcpy(ec.data, in, 4U);
        return 0;
    };

    // 1. Read-only boot probe of factory state -> valid, limitActive == false.
    SmartChargeConfig probed{};
    SmartChargeReadback rb{};
    assert(probeCurrentSmartCharge(readData, probed, &rb) == SmartChargeResult::Ok);
    assert(!probed.limitActive && probed.mode == 1U && probed.delayHours == 0x48U);
    assert(probed.startPct == 95U && probed.endPct == 100U && rb.valid);

    // 2. Enable 80% limit: strictly 0xE4 -> 0xE3 (preserving delay=0x48) -> 0xE4 verify.
    ec.ops.clear(); ec.reads = 0U; ec.writes = 0U; rb = {};
    SmartChargeConfig verified{};
    auto rc = applyChargeLimitSafe(80U, readData, writeData, verified, &rb);
    assert(rc == SmartChargeResult::Ok && rb.valid);
    assert(verified.limitActive && verified.startPct == 75U && verified.endPct == 80U && verified.delayHours == 0x48U);
    assert(ec.data[0] == 0x01U && ec.data[1] == 0x48U && ec.data[2] == 75U && ec.data[3] == 80U);
    assert(ec.ops.size() == 3U && ec.ops[0] == 0xE4U && ec.ops[1] == 0xE3U && ec.ops[2] == 0xE4U);

    // 3. Disable back to 100%: strictly 0xE4 -> 0xE3 {0x01, 0x48, 95, 100} -> 0xE4 verify.
    ec.ops.clear(); ec.reads = 0U; ec.writes = 0U; rb = {};
    rc = applyChargeLimitSafe(100U, readData, writeData, verified, &rb);
    assert(rc == SmartChargeResult::Ok && rb.valid && !verified.limitActive);
    assert(verified.startPct == 95U && verified.endPct == 100U && verified.delayHours == 0x48U);
    assert(ec.data[0] == 0x01U && ec.data[1] == 0x48U && ec.data[2] == 95U && ec.data[3] == 100U);
    assert(ec.ops.size() == 3U && ec.ops[0] == 0xE4U && ec.ops[1] == 0xE3U && ec.ops[2] == 0xE4U);

    // 4. Zero firmware delay byte defaults safely to 0x48.
    ec.data[1] = 0U;
    ec.ops.clear(); ec.reads = 0U; ec.writes = 0U;
    rc = applyChargeLimitSafe(80U, readData, writeData, verified);
    assert(rc == SmartChargeResult::Ok && ec.data[1] == kSmartChargeDefaultDelay);

    // 5. Recovery to 100% still proceeds even if initial pre-read fails (fail-open recovery).
    ec.ops.clear(); ec.reads = 0U; ec.writes = 0U;
    ec.failFirstRead = true;
    rc = applyChargeLimitSafe(100U, readData, writeData, verified);
    assert(rc == SmartChargeResult::Ok && !verified.limitActive && ec.data[2] == 95U && ec.data[3] == 100U);
    ec.failFirstRead = false;

    // 6. Narrowing to 80% when initial pre-read fails MUST abort without writing!
    ec.ops.clear(); ec.reads = 0U; ec.writes = 0U;
    ec.failFirstRead = true;
    rc = applyChargeLimitSafe(80U, readData, writeData, verified);
    assert(rc == SmartChargeResult::BusError && ec.writes == 0U);
    ec.failFirstRead = false;

    // 7. Corrupt verify readback when setting 70%: MUST fail-safe rollback to {0x01, 0x48, 95, 100}!
    ec.ops.clear(); ec.reads = 0U; ec.writes = 0U;
    ec.corruptReadback = true;
    rc = applyChargeLimitSafe(70U, readData, writeData, verified);
    assert(rc == SmartChargeResult::VerifyMismatch);
    assert(ec.writes == 2U && ec.data[0] == 0x01U && ec.data[1] == 0x48U &&
           ec.data[2] == 95U && ec.data[3] == 100U);
    ec.corruptReadback = false;

    // 8. Verify readback bus failure when setting 75%: MUST fail-safe rollback to {0x01, 0x48, 95, 100}!
    ec.ops.clear(); ec.reads = 0U; ec.writes = 0U;
    ec.failSecondRead = true;
    rc = applyChargeLimitSafe(75U, readData, writeData, verified);
    assert(rc == SmartChargeResult::BusError);
    assert(ec.writes == 2U && ec.data[2] == 95U && ec.data[3] == 100U);
    ec.failSecondRead = false;

    // 9. First write failure when setting 75%: issues rollback write and returns BusError.
    ec.ops.clear(); ec.reads = 0U; ec.writes = 0U;
    ec.failFirstWrite = true;
    rc = applyChargeLimitSafe(75U, readData, writeData, verified);
    assert(rc == SmartChargeResult::BusError);
    assert(ec.writes == 2U && ec.data[2] == 95U && ec.data[3] == 100U);
    ec.failFirstWrite = false;

    // 10. Invalid args rejected before touching bus.
    ec.ops.clear();
    assert(applyChargeLimitSafe(49U, readData, writeData, verified) == SmartChargeResult::InvalidArg);
    assert(applyChargeLimitSafe(101U, readData, writeData, verified) == SmartChargeResult::InvalidArg);
    assert(ec.ops.empty());
}

static void testSchedulerAndStatusFormat() {
    SmartChargeProbeScheduler sched{};
    assert(sched.shouldProbe(0U, false));
    assert(!sched.shouldProbe(0U, true));
    sched.recordResult(0U, false);
    assert(!sched.shouldProbe(19U, false));
    assert(sched.shouldProbe(20U, false));
    sched.recordResult(20U, false);
    assert(!sched.shouldProbe(59U, false));
    assert(sched.shouldProbe(60U, false));
    sched.recordResult(60U, false);
    sched.recordResult(140U, false);
    assert(!sched.shouldProbe(10000U, false)); // capped at 4 attempts
    sched.reset();
    assert(sched.shouldProbe(0U, false));

    SmartChargeState st{};
    st.featureEnabled = true;
    st.hwVerified = true;
    st.limitActive = true;
    st.startPct = 75U;
    st.endPct = 80U;
    st.applyCount = 1U;
    st.lastReadback.valid = true;
    st.lastReadback.data[0] = 0x01U;
    st.lastReadback.data[1] = 0x48U;
    st.lastReadback.data[2] = 0x4BU;
    st.lastReadback.data[3] = 0x50U;
    char buf[160]{};
    const size_t n = formatSmartChargeStatus(st, buf, sizeof(buf));
    assert(n > 0U && n < sizeof(buf));
    assert(strstr(buf, "en=1 ver=1 lim=1 range=75..80 rc=0 apply=1 fail=0 rb=(1:01,48,4b,50)") != nullptr);
}

int main() {
    testBootArgAndBounds();
    testApplyReadbackAndRollback();
    testSchedulerAndStatusFormat();
    puts("PASS gaokun_ec_smart_charge_host");
    return 0;
}
