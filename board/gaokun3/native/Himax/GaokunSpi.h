// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "HimaxFrame.h"
namespace gaokun {
// One touch worker owns this bus, the early I2C path is never active at the same time.
bool openSpi();
#if GK3_MAIN
inline constexpr int kSpiDuplicate = -20;
bool geniTrunks();
bool geniPending();
void geniAckPending();
bool geniIrqLatched();
bool geniIrqArmed();
bool waitForGeniIrq(unsigned limitMs, bool (*externalWake)(void *), void *ctx, bool &externalWoke);
void wakeSpiWaiter();
bool geniStartingContact();
bool geniFrameIdle();
bool geniFrameQuiet();
// Returns >0 on Sent, 0 on transient busy/ineligible, <0 when ScanMailbox
// latched failed/Uncertain (no further commands until openSpi/restartRaw).
int requestEnterIdle();
bool requestScan120();
bool reprobeScan120();
bool armRawScan120();
bool restoreRawScan60();
int sampleScan120(GkContact contacts[10], bool dedupe = false);
#endif
int sampleSpiFirst(GkContact contacts[10], uint16_t hdr[2]);
int sampleSpi(GkContact contacts[10], bool dedupe = false);
void closeSpi();
}
#if GK3_MAIN
extern "C" void gaokun_touch_wake_waiter(void);
#endif
