// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace ego_pen {
constexpr unsigned FrameBytes = 336;

// Versioned, pointer-free payload shared by the kernel and userspace clients.
// Layout kept 100% compatible with E Go InkPDF (384 bytes).
struct Snapshot {
    uint32_t version, sequence;
    uint64_t time, frames, errors, pressureTime;
    uint32_t state, pressure;
    uint8_t frame[FrameBytes];
};
static_assert(sizeof(Snapshot) == 384);

enum State : uint32_t {
    ready = 1,
    waitingForTouch,
    badPins,
    badId,
    initFailed,
    disabled,
};

// Control flags for sysctl kern.gaokun_pen_ctrl.
constexpr uint32_t kCtrlHidEnable  = 1u << 0;
constexpr uint32_t kCtrlPalmReject = 1u << 1;
constexpr uint32_t kCtrlFlipX      = 1u << 2;
constexpr uint32_t kCtrlFlipY      = 1u << 3;
constexpr uint32_t kCtrlTiltEnable = 1u << 4;
constexpr uint32_t kCtrlEraser     = 1u << 5;
constexpr uint32_t kCtrlHintActive = 1u << 6;
constexpr uint32_t kCtrlBarrel     = 1u << 7;

struct PenCtrl {
    uint32_t version;    // 1
    uint32_t flags;      // kCtrl* bitmask
    int32_t  battery;    // -1 unknown, 0..100%
    uint32_t charging;   // 0 or 1
    uint32_t panelKind;  // 0=even, 1=BOE, 2=CSOT
    uint32_t reserved[3];
};
static_assert(sizeof(PenCtrl) == 32);

struct PenDiag {
    uint32_t version;
    uint32_t state;
    uint32_t icid;
    uint32_t rawOutSel;
    uint32_t pinMux[5];
    uint32_t hidReady;
    uint32_t inRange;
    uint32_t touching;
    uint32_t eraser;
    uint32_t lastPressure;
    int32_t  x;          // 0..25599 (1/10 landscape px)
    int32_t  y;          // 0..15999 (1/10 landscape px)
    int32_t  tiltX;      // -90..90 deg
    int32_t  tiltY;      // -90..90 deg
    uint64_t frames;
    uint64_t validPenFrames;
    uint64_t hdrBad;
    uint64_t reinits;
    uint64_t rx0Pkts;
    uint64_t pressurePkts;
    uint64_t hidReports;
    uint64_t palmBlocked;
    uint8_t  rawHdr[4];
    uint32_t ctrlFlags;
};

inline unsigned le16(const uint8_t *p) {
    return unsigned(p[0]) | (unsigned(p[1]) << 8);
}

// Himax HX83121A slave frame: 4-byte IC header (0x5a, 0xa5, ...) + 166 s16 words.
// Matches Linux himax_hx83121a_pen.c HDR_OK() (no 16-bit zero-sum checksum).
inline bool frameValid(const uint8_t *bytes, size_t size) {
    if (!bytes || size != FrameBytes || bytes[0] != 0x5a || bytes[1] != 0xa5)
        return false;
    for (unsigned offset = 4; offset < FrameBytes; offset += 2) {
        if (bytes[offset] || bytes[offset + 1]) return true;
    }
    return false;
}

inline bool decodePressure4(unsigned id, const uint8_t *bytes, size_t size,
                            uint16_t slots[4]) {
    if (!bytes || id != 0x55 || size < 11 || bytes[0] != 0x55)
        return false;
    for (unsigned k = 0; k < 4; ++k)
        slots[k] = uint16_t(le16(bytes + 3 + 2 * k));
    return true;
}

inline bool decodePressure(unsigned id, const uint8_t *bytes, size_t size,
                           unsigned &pressure) {
    uint16_t slots[4];
    if (!decodePressure4(id, bytes, size, slots)) return false;
    pressure = slots[3];
    return true;
}

inline bool anchor(const uint8_t *frame, unsigned &row, unsigned &column) {
    row = frame[4];
    column = frame[6];
    return row < 40 && column < 60 && int16_t(le16(frame + 4 + 2 * 42)) >= 200;
}

inline bool isRecent(uint64_t now, uint64_t event, uint64_t limit) {
    return event && now >= event && now - event <= limit;
}
} // namespace ego_pen
