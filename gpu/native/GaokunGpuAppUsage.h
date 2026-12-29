// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure C++ host-testable per-process GPU time accounting for AGXDeviceUserClient
// (IORegistry IOUserClientCreator + AppUsage[].accumulatedGPUTime) and XNU
// coalition gpu_time (ml_gpu_stat_update). Strictly integer-only (-mgeneral-regs-only).
//
// Lifetime safety: ClientSlot objects live in an immortal static LedgerPool (.bss)
// indexed by a monotonic 64-bit 3-state generation token (gen % 4: 0=FREE, 1=INIT,
// 2=LIVE). OSSerializer::forTarget() (which does not retain its void* target) and
// NativeAdrenoSubmit::Job hold only (ClientSlot*, expectedGen), making use-after-free
// and cross-client ABA reuse impossible even if copyProperty("AppUsage") outlives
// AGXDeviceUserClient::free().
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

namespace gaokun::appusage {

// Single-job accounting ceiling matches NativeAdrenoUserClient::releaseAll() timeout (2 s).
constexpr uint64_t kMaxSingleJobNs = 2000000000ULL;
constexpr size_t   kCreatorBytes   = 48u;
constexpr size_t   kMaxClients     = 256u;

inline void formatCreator(int32_t pid, const char *name, char out[kCreatorBytes]) {
    if (!out) return;
    size_t pos = 0;
    const auto put = [&](char c) {
        if (pos + 1 < kCreatorBytes) out[pos++] = c;
    };
    const auto putStr = [&](const char *s) {
        if (!s) return;
        for (; *s && pos + 1 < kCreatorBytes; ++s) out[pos++] = *s;
    };

    putStr("pid ");
    uint64_t mag = 0;
    if (pid < 0) {
        put('-');
        mag = uint64_t(-(int64_t(pid)));
    } else {
        mag = uint64_t(pid);
    }
    char digits[20]{};
    unsigned nd = 0;
    do {
        digits[nd++] = char('0' + (mag % 10u));
        mag /= 10u;
    } while (mag && nd < sizeof(digits));
    while (nd) put(digits[--nd]);

    putStr(", ");
    putStr((name && name[0]) ? name : "unknown");
    out[pos] = '\0';
}

struct ClientLedger {
    int32_t  pid                = 0;
    char     creator[kCreatorBytes]{};
    uint32_t queueCount         = 1u;
    uint64_t accumulatedGpuNs   = 0ULL;
    uint64_t pendingCoalitionNs = 0ULL;

    void init(int32_t p, const char *name) {
        pid = p;
        formatCreator(p, name, creator);
        __atomic_store_n(&queueCount, 1u, __ATOMIC_RELAXED);
        __atomic_store_n(&accumulatedGpuNs, 0ULL, __ATOMIC_RELAXED);
        __atomic_store_n(&pendingCoalitionNs, 0ULL, __ATOMIC_RELAXED);
    }

    void addGpuTime(uint64_t deltaNs) {
        if (!deltaNs) return;
        __atomic_fetch_add(&accumulatedGpuNs, deltaNs, __ATOMIC_RELAXED);
        __atomic_fetch_add(&pendingCoalitionNs, deltaNs, __ATOMIC_RELAXED);
    }

    uint64_t readAccumulatedGpuNs() const {
        return __atomic_load_n(&accumulatedGpuNs, __ATOMIC_RELAXED);
    }

    uint32_t readQueueCount() const {
        const uint32_t q = __atomic_load_n(&queueCount, __ATOMIC_RELAXED);
        return q ? q : 1u;
    }

    void setQueueCount(uint32_t n) {
        __atomic_store_n(&queueCount, n ? n : 1u, __ATOMIC_RELAXED);
    }

    // Caller MUST verify current_task() == ownerTask before passing this delta
    // to XNU ml_gpu_stat_update() so kernel_task is never billed for user work.
    uint64_t drainPendingCoalitionNs() {
        return __atomic_exchange_n(&pendingCoalitionNs, 0ULL, __ATOMIC_ACQ_REL);
    }
};

struct ClientSlot {
    // 4-state monotonic generation (mod 4):
    //   0 = FREE, 1 = INIT, 2 = LIVE, 3 = CLOSING (stops OSSerializer & retire
    //   on clientClose while keeping the slot unrecycled until free() so racing
    //   run() coalition flushes never touch another client's slot).
    uint64_t     gen = 0ULL;
    ClientLedger ledger{};
};

struct LedgerPool {
    ClientSlot slots[kMaxClients]{};

    static bool isLiveGen(uint64_t gen) {
        return gen != 0ULL && (gen & 3ULL) == 2ULL;
    }

    // Lock-free acquisition of an immortal slot. Returns nullptr (outGen=0) when full.
    ClientSlot *acquire(int32_t pid, const char *name, uint64_t &outGen) {
        outGen = 0ULL;
        for (size_t i = 0; i < kMaxClients; ++i) {
            uint64_t g = __atomic_load_n(&slots[i].gen, __ATOMIC_ACQUIRE);
            if ((g & 3ULL) != 0ULL) continue; // INIT, LIVE, or CLOSING
            if (__atomic_compare_exchange_n(&slots[i].gen, &g, g + 1ULL, false,
                                            __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                slots[i].ledger.init(pid, name);
                const uint64_t liveGen = g + 2ULL;
                __atomic_store_n(&slots[i].gen, liveGen, __ATOMIC_RELEASE);
                outGen = liveGen;
                return &slots[i];
            }
        }
        return nullptr;
    }

    // Called on clientClose(): transitions LIVE (g%4==2) -> CLOSING (g+1, %4==3).
    // Immediately invalidates OSSerializer & retireSlot while blocking slot reuse until free().
    void markClosing(ClientSlot *slot, uint64_t expectedGen) {
        if (!slot || !isLiveGen(expectedGen)) return;
        uint64_t expected = expectedGen;
        (void)__atomic_compare_exchange_n(&slot->gen, &expected, expectedGen + 1ULL, false,
                                          __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
    }

    // Called ONLY on mount() failure or AGXDeviceUserClient::free() (zero live methods):
    // transitions LIVE (g%4==2) or CLOSING (g+1, %4==3) -> FREE (g+2, %4==0).
    void release(ClientSlot *slot, uint64_t expectedGen) {
        if (!slot || !isLiveGen(expectedGen)) return;
        const uint64_t freeGen = expectedGen + 2ULL;
        uint64_t expected = expectedGen;
        if (__atomic_compare_exchange_n(&slot->gen, &expected, freeGen, false,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            return;
        }
        expected = expectedGen + 1ULL;
        (void)__atomic_compare_exchange_n(&slot->gen, &expected, freeGen, false,
                                          __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
    }

    // Lock-free tear-proof snapshot for OSSerializer callbacks.
    // Returns false if the client closed or the slot was recycled before/during the read.
    static bool readSnapshot(const ClientSlot *slot, uint64_t expectedGen,
                             uint64_t &outGpuNs, uint32_t &outQueueCount) {
        if (!slot || !isLiveGen(expectedGen)) return false;
        if (__atomic_load_n(&slot->gen, __ATOMIC_ACQUIRE) != expectedGen) return false;
        const uint64_t gpuNs = slot->ledger.readAccumulatedGpuNs();
        const uint32_t qCnt = slot->ledger.readQueueCount();
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        if (__atomic_load_n(&slot->gen, __ATOMIC_ACQUIRE) != expectedGen) return false;
        outGpuNs = gpuNs;
        outQueueCount = qCnt;
        return true;
    }

    static void addGpuTimeIfLive(ClientSlot *slot, uint64_t expectedGen, uint64_t deltaNs) {
        if (!slot || !deltaNs || !isLiveGen(expectedGen)) return;
        if (__atomic_load_n(&slot->gen, __ATOMIC_ACQUIRE) != expectedGen) return;
        slot->ledger.addGpuTime(deltaNs);
    }
};

// Serializes non-overlapping GPU execution slices across all clients sharing
// the single Adreno 690 FIFO ring so sum(delta) <= wall interval (% GPU <= 100%).
struct RingTimeline {
    uint64_t lastRetiredEndNs = 0ULL;

    uint64_t retire(ClientLedger *client, uint64_t submitNs,
                    uint64_t nowNs, uint64_t irqEndNs = 0ULL) {
        if (!submitNs || nowNs <= submitNs) return 0ULL;
        uint64_t endNs = nowNs;
        // Prefer actual CACHE_FLUSH_TS IRQ arrival when it lies inside [submitNs, nowNs)
        // so delayed fire-and-forget retireCompleted() sweeps do not bill idle wait time.
        if (irqEndNs >= submitNs && irqEndNs < nowNs) {
            endNs = irqEndNs;
        }
        const uint64_t execStart = submitNs > lastRetiredEndNs ? submitNs : lastRetiredEndNs;
        if (endNs > lastRetiredEndNs) {
            lastRetiredEndNs = endNs;
        }
        if (endNs <= execStart) return 0ULL;
        uint64_t delta = endNs - execStart;
        if (delta > kMaxSingleJobNs) delta = kMaxSingleJobNs;
        if (client) client->addGpuTime(delta);
        return delta;
    }

    uint64_t retireSlot(ClientSlot *slot, uint64_t expectedGen, uint64_t submitNs,
                        uint64_t nowNs, uint64_t irqEndNs = 0ULL) {
        const uint64_t delta = retire(nullptr, submitNs, nowNs, irqEndNs);
        LedgerPool::addGpuTimeIfLive(slot, expectedGen, delta);
        return delta;
    }
};

} // namespace gaokun::appusage
