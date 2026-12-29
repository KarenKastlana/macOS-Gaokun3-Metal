// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure integer GICv3 peripheral SPI E-cluster affinity policy for SC8280XP (gaokun3).
// Distributes high-frequency peripheral SPIs across online Cortex-A78C E-cores (cpu0..3)
// so GPU fences, touch/USB, and Wi-Fi/Iris DMA no longer contend on cpu0 while keeping
// all four Cortex-X1C P-cores (cpu4..7) free of peripheral IRQ wakeups.
#pragma once

#include <stdint.h>

namespace gaokun_spi {

constexpr uint32_t kFirstSpi      = 32u;
constexpr uint32_t kIpiSpiBase    = 1008u; // INTID 1008..1015: software SPI-IPI (never touch)
constexpr uint32_t kRscDrv2Spi    = 37u;   // GPU RSC DRV2 stays disabled/polled (never touch)
constexpr uint64_t kAffMask       = 0xff00ffffffULL;
constexpr unsigned kMaxECluster   = 4u;    // SC8280XP E-cluster logical CPUs 0..3

enum class Role : uint8_t {
    Boot = 0,        // cpu0: platform/default low-rate & sleep-wake SPIs
    Gpu = 1,         // cpu1 (fallback cpu2/3): Adreno 690 exclusive GPU/GMU/SMMU SPIs
    Interactive = 2, // cpu2 (fallback cpu3/1): Cover USB, USB-C hosts, ADSP IPCC
    Dma = 3,         // cpu3 (fallback cpu2/1): WCN6855 Wi-Fi MSI, Iris VPU2
};

constexpr bool isProtected(uint32_t intid) {
    return intid < kFirstSpi || intid >= kIpiSpiBase || intid == kRscDrv2Spi;
}

constexpr Role classify(uint32_t intid) {
    if (isProtected(intid)) return Role::Boot;
    switch (intid) {
        // Adreno 690 GPU / GMU / GPU SMMU exclusive SPIs (gpu-exclusive.patch, excl. 37).
        case 332u:
        case 336u:
        case 337u:
        case 704u:
        case 705u:
        case 712u:
        case 713u:
            return Role::Gpu;
        // Interactive USB cover (165), USB-C C0/C1 (835, 842), ADSP IPCC (261).
        case 165u:
        case 261u:
        case 835u:
        case 842u:
            return Role::Interactive;
        // High-throughput DMA: WCN6855 Wi-Fi MSI (32 + 141 = 173), Iris VPU2 (32 + 174 = 206).
        case 173u:
        case 206u:
            return Role::Dma;
        default:
            return Role::Boot;
    }
}

// Select the GICD_IROUTER affinity value for `intid`.
// Only targets secondary E-cluster cores (logical CPUs 1..3) marked online in `onlineMask`;
// never routes peripheral SPIs to P-cluster CPUs 4..7, and always returns `bootAff` when
// disabled, protected, or before secondary E-cores are online.
inline uint64_t targetAffinity(uint32_t intid, bool enabled, uint32_t onlineMask,
                               const uint64_t cpuAff[8], uint64_t bootAff) {
    const uint64_t cleanBoot = bootAff & kAffMask;
    if (!enabled || isProtected(intid)) return cleanBoot;

    uint8_t order[3] = {0u, 0u, 0u};
    switch (classify(intid)) {
        case Role::Gpu:         order[0] = 1u; order[1] = 2u; order[2] = 3u; break;
        case Role::Interactive: order[0] = 2u; order[1] = 3u; order[2] = 1u; break;
        case Role::Dma:         order[0] = 3u; order[1] = 2u; order[2] = 1u; break;
        case Role::Boot:
        default:
            return cleanBoot;
    }
    for (unsigned i = 0; i < 3u; ++i) {
        const unsigned cpu = order[i];
        if (cpu == 0u || cpu >= kMaxECluster) continue;
        if ((onlineMask & (1u << cpu)) == 0u) continue;
        const uint64_t aff = cpuAff[cpu] & kAffMask;
        if (aff != cleanBoot) return aff;
    }
    return cleanBoot;
}

} // namespace gaokun_spi
