// SPDX-License-Identifier: BSD-2-Clause-Patent
// SC8280XP external DWC3 ports. Share the R35 port resume sequence between
// the Apple host and the pre-root polled host. Only PP, PIC and wake enables
// survive a PORTSC write; never echo PED, a pending reset or RW1C bits.
#pragma once
#include <stdint.h>

namespace gkusb {
constexpr uint32_t portKeep = 0x0e00c200U;
constexpr uint32_t hsResumeOpmode = 1U << 10; // Linux DWC3_GUCTL1_RESUME_OPMODE_HS_HOST

template<class Write, class Delay>
inline bool resumeUsb2IfU3(uint32_t ps, Write write, Delay waitMs) {
    const uint32_t speed = (ps >> 10) & 15U;
    if (!speed || speed > 3 || (ps & 0x1e3U) != 0x63U) return false;
    const uint32_t select = (ps & portKeep) | (1U << 16);
    write(select | (15U << 5)); // Resume
    waitMs(20U);
    write(select);              // U0
    waitMs(2U);
    return true;
}
} // namespace gkusb
