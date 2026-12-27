// SPDX-License-Identifier: BSD-2-Clause-Patent
// Mono HAL adapter under host test. The caller supplies one stable ring snapshot.
#pragma once
#include "ShengAudioMic.h"

static inline uint32_t gk_mic_read_frames(const int16_t *ring, uint32_t capacity,
        uint64_t written, uint32_t ready, uint64_t time, uint32_t count,
        float gain, float *dst)
{
    if (!dst || !count) return 0;
    // sheng fills future frames with silence, but indexes overwritten frames
    // modulo capacity. Silence the missing prefix before handing it a range.
    if (time >= written || count - 1u > UINT64_MAX - time)
        ready = 0;
    const uint64_t first = written > capacity ? written - capacity : 0;
    uint32_t skip = 0;
    if (ready && time < first) {
        const uint64_t lost = first - time;
        skip = lost < count ? (uint32_t)lost : count;
        for (uint32_t i = 0; i < skip; ++i) dst[i] = 0.0f;
    }
    const uint32_t missed = sheng_mic_read_frames(ring, capacity, written, ready,
            time + skip, count - skip, gain, dst + skip);
    return skip || missed;
}
