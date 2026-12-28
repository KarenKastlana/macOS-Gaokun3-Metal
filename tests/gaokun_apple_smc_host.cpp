// SPDX-License-Identifier: MIT
// Host ASan/UBSan unit test for GaokunAppleSmcProto.h (wire layout, pure-integer
// IEEE-754 encoder, #KEY enumeration, cmd 8/9/5/6, TSENS + EC telemetry keys).
#include "GaokunAppleSmcProto.h"
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>

using namespace gaokun_smc;

static float decodeLeFloat(const uint8_t b[4]) {
    uint32_t bits = uint32_t(b[0]) | (uint32_t(b[1]) << 8) |
                    (uint32_t(b[2]) << 16) | (uint32_t(b[3]) << 24);
    float f = 0.0f;
    memcpy(&f, &bits, sizeof(f));
    return f;
}

static uint16_t decodeLe16(const uint8_t b[2]) {
    return uint16_t(uint16_t(b[0]) | (uint16_t(b[1]) << 8));
}

static uint32_t decodeBe32(const uint8_t b[4]) {
    return (uint32_t(b[0]) << 24) | (uint32_t(b[1]) << 16) |
           (uint32_t(b[2]) << 8)  |  uint32_t(b[3]);
}

static void testFloatEncoder() {
    assert(encodeFloat32Bits(0, 10u) == 0u);
    assert(encodeFloat32Bits(100, 0u) == 0u);

    // Exhaustive check across -40.0 C .. +125.0 C in 0.1 C steps against real IEEE-754 float.
    for (int dC = -400; dC <= 1250; ++dC) {
        uint8_t le[4]{};
        putFloatRatioLe(le, dC, 10u);
        const float got = decodeLeFloat(le);
        const float expected = static_cast<float>(dC) / 10.0f;
        uint32_t gBits = 0, eBits = 0;
        memcpy(&gBits, &got, 4);
        memcpy(&eBits, &expected, 4);
        const uint32_t diff = gBits >= eBits ? (gBits - eBits) : (eBits - gBits);
        assert(diff <= 1u);
    }

    // Power watts range: 0.000 W .. 65.000 W in uW.
    const int64_t wattsUw[] = {0, 125000, 1500000, 8703LL * 1200LL, 12884LL * 3390LL, 65000000LL};
    for (int64_t uW : wattsUw) {
        uint8_t le[4]{};
        putFloatRatioLe(le, uW, 1000000u);
        const float got = decodeLeFloat(le);
        const float expected = static_cast<float>(static_cast<double>(uW) / 1000000.0);
        assert(fabsf(got - expected) <= 1e-4f);
    }
}

static void testProtocolAndSensors() {
    assert(isValidClientType(0u));
    assert(isValidClientType(1u));
    assert(!isValidClientType(2u));
    assert(isValidStructSize(80u, 80u));
    assert(isValidStructSize(168u, 168u));
    assert(!isValidStructSize(80u, 168u));

    SensorSnapshot snap{};
    snap.cpuMask = 0x3FFu;
    snap.cpuDeciC[0] = 335; // Ts0P: 33.5 C
    snap.cpuDeciC[1] = 341; // Te05: 34.1 C
    snap.cpuDeciC[2] = 345; // Te07: 34.5 C
    snap.cpuDeciC[3] = 349; // Te08: 34.9 C
    snap.cpuDeciC[4] = 352; // Te09: 35.2 C
    snap.cpuDeciC[5] = 378; // Tp00: 37.8 C
    snap.cpuDeciC[6] = 381; // Tp01: 38.1 C
    snap.cpuDeciC[7] = 384; // Tp04: 38.4 C
    snap.cpuDeciC[8] = 389; // Tp05: 38.9 C
    snap.cpuDeciC[9] = 360;
    snap.gpuValid = true;
    snap.gpuPeakDeciC = 412; // Tg05: 41.2 C
    snap.gpuAvgDeciC = 396;  // Tg0D: 39.6 C
    snap.batValid = true;
    snap.batTempValid = true;
    snap.batTempDeciC = 253; // TB0T/TB1T/TB2T: 25.3 C
    snap.batVoltageMv = 8703u;
    snap.batCurrentMa = -1250; // discharging 10.87875 W

    // 1. Read #KEY -> UI32 BE kKeyCount.
    SmcParam80 in{}, out{};
    in.key = kKeyCountKey;
    in.data8 = kCmdReadKey;
    auto plan = evaluateStructCall(&in, sizeof(in), &out, sizeof(out), snap, false);
    assert(plan.ioStatus == SmcIoStatus::Success && out.result == kSmcSuccess);
    assert(out.dataSize == 4u && out.dataType == kTypeUi32);
    assert(decodeBe32(out.bytes) == kKeyCount);

    // 2. Enumerate every index via cmd 8 and verify 0xb8 past end.
    for (uint32_t i = 0; i < kKeyCount; ++i) {
        memset(&in, 0, sizeof(in));
        in.data8 = kCmdGetKeyFromIndex;
        in.data32 = i;
        plan = evaluateStructCall(&in, sizeof(in), &out, sizeof(out), snap, false);
        assert(plan.ioStatus == SmcIoStatus::Success && out.result == kSmcSuccess);
        assert(out.key == kKeyTable[i].key);
    }
    memset(&in, 0, sizeof(in));
    in.data8 = kCmdGetKeyFromIndex;
    in.data32 = kKeyCount;
    plan = evaluateStructCall(&in, sizeof(in), &out, sizeof(out), snap, false);
    assert(plan.ioStatus == SmcIoStatus::Success && out.result == kSmcKeyIndexOutOfBounds && out.key == 0u);

    // 3. Verify FNum, CPU, GPU, Battery, and Power reads.
    auto readKey = [&](uint32_t k, const SensorSnapshot &s) {
        memset(&in, 0, sizeof(in));
        in.key = k;
        in.data8 = kCmdReadKey;
        return evaluateStructCall(&in, sizeof(in), &out, sizeof(out), s, false);
    };

    plan = readKey(kKeyFNum, snap);
    assert(out.result == kSmcSuccess && out.dataSize == 1u && out.dataType == kTypeUi8 && out.bytes[0] == 0u);

    plan = readKey(kKeyTe05, snap);
    assert(out.result == kSmcSuccess && out.dataType == kTypeFlt && fabsf(decodeLeFloat(out.bytes) - 34.1f) < 0.01f);

    plan = readKey(kKeyTp05, snap);
    assert(out.result == kSmcSuccess && fabsf(decodeLeFloat(out.bytes) - 38.9f) < 0.01f);

    plan = readKey(kKeyTs0P, snap);
    assert(out.result == kSmcSuccess && fabsf(decodeLeFloat(out.bytes) - 33.5f) < 0.01f);

    plan = readKey(kKeyTg05, snap);
    assert(out.result == kSmcSuccess && fabsf(decodeLeFloat(out.bytes) - 41.2f) < 0.01f);

    plan = readKey(kKeyTg0D, snap);
    assert(out.result == kSmcSuccess && fabsf(decodeLeFloat(out.bytes) - 39.6f) < 0.01f);

    plan = readKey(kKeyTB1T, snap);
    assert(out.result == kSmcSuccess && fabsf(decodeLeFloat(out.bytes) - 25.3f) < 0.01f);

    plan = readKey(kKeyB0AV, snap);
    assert(out.result == kSmcSuccess && out.dataType == kTypeUi16 && decodeLe16(out.bytes) == 8703u);

    plan = readKey(kKeyB0AC, snap);
    assert(out.result == kSmcSuccess && out.dataType == kTypeSi16 && static_cast<int16_t>(decodeLe16(out.bytes)) == -1250);

    plan = readKey(kKeyPSTR, snap);
    assert(out.result == kSmcSuccess && fabsf(decodeLeFloat(out.bytes) - 10.87875f) < 0.001f);

    // 4. Unavailable sensor returns kSmcKeyNotFound (0x84) instead of synthetic zero.
    SensorSnapshot empty{};
    plan = readKey(kKeyTp00, empty);
    assert(plan.ioStatus == SmcIoStatus::Success && out.result == kSmcKeyNotFound);
    plan = readKey(kKeyTg05, empty);
    assert(plan.ioStatus == SmcIoStatus::Success && out.result == kSmcKeyNotFound);
    plan = readKey(kKeyTB1T, empty);
    assert(plan.ioStatus == SmcIoStatus::Success && out.result == kSmcKeyNotFound);

    // 5. Write privilege and RO enforcement.
    memset(&in, 0, sizeof(in));
    in.key = kKeyChls;
    in.data8 = kCmdWriteKey;
    in.dataSize = 2u;
    in.bytes[0] = 80u;
    in.bytes[1] = 1u;
    plan = evaluateStructCall(&in, sizeof(in), &out, sizeof(out), snap, false);
    assert(plan.ioStatus == SmcIoStatus::NotPrivileged);
    plan = evaluateStructCall(&in, sizeof(in), &out, sizeof(out), snap, true);
    assert(plan.ioStatus == SmcIoStatus::Success && plan.writeAction == SmcWriteAction::WriteChls &&
           plan.writeChlsSoc == 80u && plan.writeChlsFlags == 1u);

    in.key = kKeyFNum;
    in.dataSize = 1u;
    plan = evaluateStructCall(&in, sizeof(in), &out, sizeof(out), snap, true);
    assert(plan.ioStatus == SmcIoStatus::NotWritable);

    // 6. 168-byte struct calls accepted cleanly.
    uint8_t in168[168]{}, out168[168]{};
    SmcParam80 req{};
    req.key = kKeyFNum;
    req.data8 = kCmdGetKeyInfo;
    memcpy(in168, &req, sizeof(req));
    plan = evaluateStructCall(in168, sizeof(in168), out168, sizeof(out168), snap, false);
    assert(plan.ioStatus == SmcIoStatus::Success && plan.smcResult == kSmcSuccess);
}

int main() {
    testFloatEncoder();
    testProtocolAndSensors();
    puts("PASS gaokun_apple_smc_host");
    return 0;
}
