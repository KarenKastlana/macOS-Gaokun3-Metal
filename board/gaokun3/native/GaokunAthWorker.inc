// SPDX-License-Identifier: BSD-2-Clause-Patent
// Included inside the pinned Gts8WifiStack.cpp platform adapter.
#include "GaokunWifiBoot.h"
extern "C" void gaokun_wifi_power_ready(void);
extern "C" int gaokun_ath_file(const char *, const uint8_t **, size_t *);
extern "C" bool gaokun_ath_healthy(void);
extern "C" void gaokun_ath_report(unsigned, int, unsigned, unsigned, unsigned, unsigned, unsigned);
extern "C" bool gaokun_ath_bind(const uint8_t *);
extern "C" void gaokun_ath_fail(int);
extern "C" int armcpu_spi_attach(uint32_t, bool, void (*)(void *), void *, uint32_t *, uint64_t *) __attribute__((weak_import));
extern "C" IOReturn armcpu_spi_mask(uint32_t, bool) __attribute__((weak_import));

// SC8280XP PCIe4 (WCN6855) DesignWare RC internal MSI receiver:
// DBI = 0x30000000, msi0 = GIC_SPI 141 (INTID 32 + 141 = 173, level-high).
constexpr uint64_t kWifiDbi = 0x30000000ULL;
constexpr uint32_t kMsiAddrLo = 0x820, kMsiAddrHi = 0x824, kMsiEnable0 = 0x828, kMsiMask0 = 0x82c, kMsiStatus0 = 0x830, kMsiSpi = 141;
struct MsiWindow { IOMemoryMap *map; volatile uint32_t *va; };
MsiWindow gMsiDbi;
volatile uint32_t gMsiCount, gMsiBits, gMsiPending, gMsiWake;
bool gMsiAttached;

bool cfgValid(uint32_t off, int size) {
    return (size == 1 || size == 2 || size == 4) && off < 4096 &&
        !(off & (unsigned(size)-1)) && gaokun_ath_healthy();
}
void logLine(int, const char *) {} // no Linux log containing device IDs or keys
void halt() {
    gaokun_ath_fail(EIO);
    for (;;) IOSleep(10000);
}
void gaokun_wifi_wake_irq() {
    __atomic_store_n(&gMsiWake, 1u, __ATOMIC_RELEASE);
    thread_wakeup(event_t(&gMsiWake));
}
bool msiLive() {
    return gMsiAttached &&
        __atomic_load_n(&gMsiCount, __ATOMIC_ACQUIRE) > 0 &&
        __atomic_load_n(&gMsiBits, __ATOMIC_ACQUIRE) != 0;
}
void msiIrq(void *) {
    const uint32_t status = gMsiDbi.va[kMsiStatus0 / 4];
    __asm__ volatile("dsb ld" ::: "memory");
    if (status) {
        gMsiDbi.va[kMsiStatus0 / 4] = status; // W1C before EOI
        __asm__ volatile("dsb sy" ::: "memory");
        __atomic_fetch_or(&gMsiBits, status, __ATOMIC_RELEASE);
        __atomic_fetch_or(&gMsiPending, status, __ATOMIC_RELEASE);
    }
    __atomic_add_fetch(&gMsiCount, 1u, __ATOMIC_RELEASE);
    static uint32_t empty;
    empty = status ? 0 : empty + 1;
    if (empty > 100000) {
        gMsiDbi.va[kMsiEnable0 / 4] = 0;
        __asm__ volatile("dsb sy" ::: "memory");
        if (armcpu_spi_mask) (void)armcpu_spi_mask(32 + kMsiSpi, true);
        gMsiAttached = false;
    }
    gaokun_wifi_wake_irq();
}
int msiAttach() {
    if (!armcpu_spi_attach) return -78;
    if (!gMsiDbi.va) {
        IODeviceMemory *memory = IODeviceMemory::withRange(kWifiDbi, 0x1000);
        gMsiDbi.map = memory ? memory->map(kIOMapAnywhere | kIOMapInhibitCache) : nullptr;
        if (memory) memory->release();
        gMsiDbi.va = gMsiDbi.map ? reinterpret_cast<volatile uint32_t *>(gMsiDbi.map->getVirtualAddress()) : nullptr;
        if (!gMsiDbi.va) return -12;
    }
    gMsiDbi.va[kMsiAddrLo / 4] = uint32_t(gMem.pa);
    gMsiDbi.va[kMsiAddrHi / 4] = uint32_t(gMem.pa >> 32);
    gMsiDbi.va[kMsiMask0 / 4] = 0;
    gMsiDbi.va[kMsiStatus0 / 4] = 0xffffffffu;
    gMsiDbi.va[kMsiEnable0 / 4] = 0xffffffffu;
    __asm__ volatile("dsb sy" ::: "memory");
    const int rc = armcpu_spi_attach(32 + kMsiSpi, false, msiIrq, nullptr, nullptr, nullptr);
    gMsiAttached = (rc == 0);
    if (!gMsiAttached) {
        gMsiDbi.va[kMsiEnable0 / 4] = 0;
        __asm__ volatile("dsb sy" ::: "memory");
    }
    return rc;
}
void msiWait(unsigned ms) {
    if (__atomic_exchange_n(&gMsiWake, 0u, __ATOMIC_ACQ_REL)) return;
    assert_wait_timeout(event_t(&gMsiWake), THREAD_UNINT, ms, NSEC_PER_MSEC);
    if (__atomic_exchange_n(&gMsiWake, 0u, __ATOMIC_ACQ_REL)) {
        clear_wait(current_thread(), THREAD_AWAKENED);
        return;
    }
    thread_block(THREAD_CONTINUE_NULL);
    __atomic_store_n(&gMsiWake, 0u, __ATOMIC_RELEASE);
}
void poll() {
    if (!gaokun_ath_healthy()) halt();
    nw_wifi_irq_mode(msiLive());
    const uint32_t pending = __atomic_exchange_n(&gMsiPending, 0u, __ATOMIC_ACQ_REL);
    if (pending) nw_wifi_irq_pending(pending);
    nw_wifi_poll();
}
