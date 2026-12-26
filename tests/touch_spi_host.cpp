// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan test for GaokunGeniSpi FIFO fast path, SpiReportPace /
// waitForReport edge-latch synchronization, and gk_hx_frame_hash dedupe.
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <vector>

#include "GaokunGeniSpi.h"
#include "Himax/GaokunSpiRetry.h"
#include "Himax/HimaxFrame.h"

namespace {

struct MockSeBus {
    std::vector<uint8_t> txLog;
    std::vector<uint8_t> rxSrc;
    size_t rxCursor = 0;
    size_t rxFifoBytes = 0;
    uint32_t txLen = 0, rxLen = 0;
    uint32_t mIrq = 0;
    uint32_t statusReads = 0;
    bool injectErr = false;
    bool active = false;

    uint32_t read(uint32_t off) {
        if (off == GaokunGeniSpi::kGeniStatus) {
            ++statusReads;
            return active ? GaokunGeniSpi::kStatusMActive : 0U;
        }
        if (off == GaokunGeniSpi::kGeniMIrqStatus) {
            return mIrq;
        }
        if (off == GaokunGeniSpi::kGeniTxFifoStatus) {
            return 0U; // always room in mock TX FIFO
        }
        if (off == GaokunGeniSpi::kGeniRxFifoStatus) {
            const size_t avail = rxFifoBytes;
            const size_t wc = (avail + 3U) / 4U;
            uint32_t v = static_cast<uint32_t>(wc);
            if (avail > 0 && rxCursor + avail == rxLen && (avail & 3U)) {
                v |= GaokunGeniSpi::kRxFifoLast | (static_cast<uint32_t>(avail & 3U) << 28);
            }
            return v;
        }
        if (off == GaokunGeniSpi::kGeniRxFifo0) {
            uint32_t word = 0;
            const size_t take = rxFifoBytes < 4U ? rxFifoBytes : 4U;
            for (size_t i = 0; i < take; ++i) {
                word |= uint32_t(rxSrc[rxCursor++]) << (i * 8U);
            }
            rxFifoBytes -= take;
            if (rxCursor == rxLen && txLog.size() == txLen) {
                mIrq |= GaokunGeniSpi::kMIrqCmdDone;
                active = false;
            }
            return word;
        }
        return 0U;
    }

    void write(uint32_t off, uint32_t val) {
        if (off == GaokunGeniSpi::kSpiTxTransLen) txLen = val;
        else if (off == GaokunGeniSpi::kSpiRxTransLen) rxLen = val;
        else if (off == GaokunGeniSpi::kGeniMIrqClear) mIrq &= ~val;
        else if (off == GaokunGeniSpi::kGeniMCmd0) {
            active = true;
            mIrq = injectErr ? (1U << 24) : 0U;
        } else if (off == GaokunGeniSpi::kGeniMCmdCtrl) {
            active = false;
            mIrq |= GaokunGeniSpi::kMIrqCancelDone;
        } else if (off == GaokunGeniSpi::kGeniTxFifo0) {
            const size_t rem = txLen - txLog.size();
            const size_t take = rem < 4U ? rem : 4U;
            for (size_t i = 0; i < take; ++i) {
                txLog.push_back(static_cast<uint8_t>((val >> (i * 8U)) & 0xffU));
            }
            if (rxLen > 0) rxFifoBytes += take;
            if (txLog.size() == txLen && rxLen == 0) {
                mIrq |= GaokunGeniSpi::kMIrqCmdDone;
                active = false;
            }
        }
    }

    void delayUs(unsigned) {}
};

void testGeniFifoFastPath() {
    GaokunGeniSpi::Info info{};
    info.txFifoDepth = 16U;
    info.rxFifoDepth = 16U;
    info.fifoWidthBits = 32U;

    // Test 5135-byte HX83121A full-duplex transfer (3-byte tail, non-multiple of 4).
    constexpr size_t kLen = 5135U;
    std::vector<uint8_t> tx(kLen, 0U), rx(kLen, 0xeeU), expected(kLen, 0U);
    tx[0] = 0xf3U; tx[1] = 0x30U; tx[2] = 0x00U;
    for (size_t i = 0; i < kLen; ++i) expected[i] = static_cast<uint8_t>((i * 37U + 13U) & 0xffU);

    MockSeBus bus;
    bus.rxSrc = expected;
    GaokunGeniSpi::TransferStats st{};
    const char *err = GaokunGeniSpi::transferFifo(bus, info, tx.data(), rx.data(), kLen, false, 10000U, st);
    assert(err == nullptr);
    assert(st.txBytes == kLen && st.rxBytes == kLen);
    assert(bus.txLog == tx);
    assert(rx == expected);
    // kGeniStatus should only be read twice: initial idle check + CMD_DONE.
    assert(bus.statusReads == 2U);

    // Test odd short lengths 1..7 bytes.
    for (size_t len = 1U; len <= 7U; ++len) {
        std::vector<uint8_t> stx(len), srx(len, 0), sexp(len);
        for (size_t i = 0; i < len; ++i) { stx[i] = uint8_t(0x10 + i); sexp[i] = uint8_t(0xa0 + i); }
        MockSeBus sb;
        sb.rxSrc = sexp;
        GaokunGeniSpi::TransferStats sst{};
        assert(GaokunGeniSpi::transferFifo(sb, info, stx.data(), srx.data(), len, false, 100U, sst) == nullptr);
        assert(sb.txLog == stx && srx == sexp);
    }

    // Test error path triggers cancellation.
    MockSeBus ebus;
    ebus.rxSrc = expected;
    ebus.injectErr = true;
    GaokunGeniSpi::TransferStats est{};
    assert(strcmp(GaokunGeniSpi::transferFifo(ebus, info, tx.data(), rx.data(), 16U, false, 100U, est), "geni-err") == 0);
    assert(est.cancelled);
}

void testPaceAndWait() {
    gaokun::SpiReportPace pace{};
    assert(pace.isIdle(false, 0));
    assert(pace.waitMs(true, 0) == 18U);
    assert(!pace.isIdle(false, 0)); // warm == 25
    assert(pace.waitMs(true, 1) == 10U);
    assert(pace.waitMs(true, 2) == 12U);
    assert(pace.waitMs(true, 3) == 20U);
    assert(pace.waitMs(true, 4) == 40U);

    // Already-latched edge returns immediately with 0 sleeps.
    unsigned slept = 0;
    assert(gaokun::waitForReport(18U, [] { return true; }, [&](unsigned ms) { slept += ms; }, true));
    assert(slept == 0U);

    // Fine 1 ms stepping catches edge at 4 ms cleanly.
    slept = 0;
    unsigned ticks = 0;
    assert(gaokun::waitForReport(18U, [&] { return ticks >= 4U; }, [&](unsigned ms) {
        assert(ms == 1U);
        slept += ms;
        ++ticks;
    }, true));
    assert(slept == 4U);

    // Guard timeout returns false after full limit.
    slept = 0;
    assert(!gaokun::waitForReport(18U, [] { return false; }, [&](unsigned ms) { slept += ms; }, true));
    assert(slept == 18U);
}

void testFrameHash() {
    uint16_t frame[5132 / 2] = {};
    uint64_t h1 = 0, h2 = 0;
    assert(gk_hx_frame_hash(frame, sizeof(frame), &h1) == -1); // missing 0xa55a

    frame[0] = 0xa55a;
    assert(gk_hx_frame_hash(frame, sizeof(frame), &h1) == -2); // all-zero sum rejected

    frame[2] = 0x1234;
    frame[100] = 0x5678;
    uint32_t sum = 0;
    for (unsigned i = 2; i < 2 + 2400 + 128; ++i) sum += frame[i];
    frame[1] = static_cast<uint16_t>(0U - sum);
    assert(gk_hx_frame_hash(frame, sizeof(frame), &h1) == 0);
    assert(gk_hx_frame_hash(frame, sizeof(frame), &h2) == 0);
    assert(h1 == h2); // bit-for-bit duplicate frame matches

    // Single-LSB pixel change produces a different hash.
    frame[2] ^= 1U;
    frame[1] = static_cast<uint16_t>(frame[1] - 1U);
    assert(gk_hx_frame_hash(frame, sizeof(frame), &h2) == 0);
    assert(h1 != h2);

    // Corrupt checksum rejected.
    frame[1] ^= 1U;
    assert(gk_hx_frame_hash(frame, sizeof(frame), &h2) == -2);
}

} // namespace

int main() {
    testGeniFifoFastPath();
    testPaceAndWait();
    testFrameHash();
    puts("PASS touch_spi_host (GENI FIFO fast path, edge-latch pace, frame hash dedupe)");
    return 0;
}
