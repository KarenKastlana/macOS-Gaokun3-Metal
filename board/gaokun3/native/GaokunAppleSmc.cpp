// SPDX-License-Identifier: MIT
// Clean-room read-only telemetry AppleSMC IOKit service for SC8280XP (gaokun3) macOS 27.3.
// Registers AppleSMCFamily / AppleSMC / AppleSMCClient via late metaclass init,
// accepting type-0 (libSMC / PerfPowerServices / Stats.app) and type-1 (powerd)
// user clients with zero refused clients and real SC8280XP TSENS + EC telemetry.
#include "GaokunAppleSmcProto.h"
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IOService.h>
#include <IOKit/IOUserClient.h>
#include <kern/task.h>
#include <mach/kmod.h>
#include <pexpert/pexpert.h>

extern "C" {
extern kmod_info_t g_kernel_kmod_info;
void proc_selfname(char *, int);
void gaokun_smc_static_init(void) __asm__("__GLOBAL__sub_I_GaokunAppleSmc.cpp");
void gaokun_smc_start(void);

__attribute__((weak)) unsigned gaokun_cpu_temperatures(int outDeciC[10]) {
    (void)outDeciC;
    return 0u;
}
__attribute__((weak)) unsigned gaokun_gpuss_temperature_stats(int *peakDeciC, int *avgDeciC) {
    if (peakDeciC) *peakDeciC = 0;
    if (avgDeciC) *avgDeciC = 0;
    return 0u;
}
__attribute__((weak)) bool gaokun_ec_battery_telemetry(
    int *tempDeciC, bool *tempValid, unsigned *voltageMv, int *currentMa,
    unsigned *percent, bool *acOnline, bool *charging) {
    (void)tempDeciC; (void)tempValid; (void)voltageMv;
    (void)currentMa; (void)percent; (void)acOnline; (void)charging;
    return false;
}
__attribute__((weak)) bool gaokun_pm_policy_on_smc_zetm(const uint8_t *payload, size_t len) {
    (void)payload;
    (void)len;
    return false;
}
}

namespace {

struct __attribute__((packed)) SmcParam168 {
    uint32_t key;
    uint8_t  pad0[24];
    uint32_t dataSize;
    uint32_t dataType;
    uint8_t  dataAttributes;
    uint8_t  pad1[3];
    uint8_t  result;
    uint8_t  status;
    uint8_t  data8;
    uint8_t  pad2;
    uint32_t data32;
    uint8_t  bytes[120];
};
static_assert(sizeof(SmcParam168) == gaokun_smc::kStructSize168, "SmcParam168 must be 168 bytes");
static_assert(offsetof(SmcParam168, key) == 0x00u, "SmcParam168 key offset");
static_assert(offsetof(SmcParam168, dataSize) == 0x1cu, "SmcParam168 dataSize offset");
static_assert(offsetof(SmcParam168, result) == 0x28u, "SmcParam168 result offset");
static_assert(offsetof(SmcParam168, data8) == 0x2au, "SmcParam168 data8 offset");
static_assert(offsetof(SmcParam168, bytes) == 0x30u, "SmcParam168 bytes offset");

static constexpr uint32_t kKeyZetm   = gaokun_smc::fourcc('z', 'E', 'T', 'M');
static constexpr uint32_t kZetmBytes = 120u;

inline IOReturn toIoReturn(gaokun_smc::SmcIoStatus st) {
    switch (st) {
        case gaokun_smc::SmcIoStatus::Success:     return kIOReturnSuccess;
        case gaokun_smc::SmcIoStatus::BadArgument: return kIOReturnBadArgument;
        case gaokun_smc::SmcIoStatus::NotWritable: return kIOReturnNotWritable;
        case gaokun_smc::SmcIoStatus::Unsupported:
        default:                                   return kIOReturnUnsupported;
    }
}

} // namespace

class AppleSMCFamily : public IOService {
    OSDeclareDefaultStructors(AppleSMCFamily)
};

class AppleSMC : public IOService {
    OSDeclareDefaultStructors(AppleSMC)
public:
    bool init(OSDictionary *dictionary = nullptr) override {
        if (!IOService::init(dictionary)) return false;
        fLock = IOLockAlloc();
        if (!fLock) return false;
        fRefusedClientCount = 0u;
        return true;
    }

    void free() override {
        if (fLock) {
            IOLockFree(fLock);
            fLock = nullptr;
        }
        IOService::free();
    }

    IOReturn newUserClient(task_t owningTask, void *securityID, UInt32 type,
                           OSDictionary *properties, IOUserClient **handler) override;
    IOReturn newUserClient(task_t owningTask, void *securityID, UInt32 type,
                           IOUserClient **handler) override;

    IOReturn handleStructCall(const void *inBuf, size_t inSize,
                              void *outBuf, size_t outSize,
                              bool callerIsAdmin = false) {
        if (!inBuf || !outBuf || !gaokun_smc::isValidStructSize(inSize, outSize))
            return kIOReturnBadArgument;

        gaokun_smc::SmcParam80 peek{};
        memcpy(&peek, inBuf, sizeof(peek));

        // Admin-only thermalmonitord -> AppleSMC 'zETM' SensorExchange write (120B).
        // Unlisted in #KEY; delegates to GaokunPmPolicy (EPSS Gear 3 LPM cap).
        // Non-admin, disabled (gk-lpm=0), unlinked, or malformed writes fall through
        // cleanly to evaluateStructCall() -> kIOReturnNotWritable.
        if (callerIsAdmin &&
            inSize == gaokun_smc::kStructSize168 &&
            outSize == gaokun_smc::kStructSize168 &&
            peek.data8 == gaokun_smc::kCmdWriteKey &&
            peek.key == kKeyZetm &&
            peek.dataSize == kZetmBytes) {
            const uint8_t *payload =
                static_cast<const uint8_t *>(inBuf) + offsetof(SmcParam168, bytes);
            if (gaokun_pm_policy_on_smc_zetm(payload, kZetmBytes)) {
                memset(outBuf, 0, outSize);
                gaokun_smc::SmcParam80 out{};
                out.key      = kKeyZetm;
                out.dataSize = kZetmBytes;
                out.data8    = gaokun_smc::kCmdWriteKey;
                out.result   = gaokun_smc::kSmcSuccess;
                memcpy(outBuf, &out, sizeof(out));
                return kIOReturnSuccess;
            }
        }

        gaokun_smc::SensorSnapshot snap{};
        if (peek.data8 == gaokun_smc::kCmdReadKey) {
            int cpuRaw[10]{};
            const unsigned cpuMask = gaokun_cpu_temperatures(cpuRaw);
            snap.cpuMask = cpuMask;
            for (unsigned i = 0; i < 10u; ++i) snap.cpuDeciC[i] = cpuRaw[i];

            int gpuPeak = 0, gpuAvg = 0;
            if (gaokun_gpuss_temperature_stats(&gpuPeak, &gpuAvg) != 0u) {
                snap.gpuValid = true;
                snap.gpuPeakDeciC = gpuPeak;
                snap.gpuAvgDeciC = gpuAvg;
            }

            int bTemp = 0, bMa = 0;
            bool bTempValid = false;
            unsigned bMv = 0u;
            if (gaokun_ec_battery_telemetry(&bTemp, &bTempValid, &bMv, &bMa,
                                            nullptr, nullptr, nullptr)) {
                snap.batValid = true;
                snap.batTempValid = bTempValid;
                snap.batTempDeciC = bTemp;
                snap.batVoltageMv = bMv > 0xFFFFu ? 0xFFFFu : static_cast<uint16_t>(bMv);
                if (bMa > 32767) bMa = 32767;
                if (bMa < -32768) bMa = -32768;
                snap.batCurrentMa = static_cast<int16_t>(bMa);
            }
        }

        const gaokun_smc::SmcCallPlan plan =
            gaokun_smc::evaluateStructCall(inBuf, inSize, outBuf, outSize, snap);
        return toIoReturn(plan.ioStatus);
    }

private:
    IOLock   *fLock = nullptr;
    uint32_t  fRefusedClientCount = 0u;
};

class AppleSMCClient : public IOUserClient {
    OSDeclareDefaultStructors(AppleSMCClient)
public:
    bool start(IOService *provider) override {
        if (!IOUserClient::start(provider)) return false;
        fOwner = OSDynamicCast(AppleSMC, provider);
        return fOwner != nullptr;
    }

    IOReturn clientClose() override {
        terminate();
        return kIOReturnSuccess;
    }

    void setAdmin(bool isAdmin) { fIsAdmin = isAdmin; }

    IOReturn externalMethod(uint32_t selector, IOExternalMethodArguments *args,
                            IOExternalMethodDispatch *dispatch, OSObject *target,
                            void *reference) override {
        (void)dispatch;
        (void)target;
        (void)reference;
        if (selector == 0u || selector == 1u) return kIOReturnSuccess;
        if (selector == 2u) {
            if (!fOwner || !args) return kIOReturnBadArgument;
            const bool isAdmin =
                fIsAdmin &&
                (IOUserClient::clientHasPrivilege(
                     reinterpret_cast<void *>(current_task()),
                     kIOClientPrivilegeAdministrator) == kIOReturnSuccess);
            return fOwner->handleStructCall(args->structureInput, args->structureInputSize,
                                            args->structureOutput, args->structureOutputSize,
                                            isAdmin);
        }
        return kIOReturnUnsupported;
    }

private:
    AppleSMC *fOwner = nullptr;
    bool      fIsAdmin = false;
};

OSDefineMetaClassAndStructors(AppleSMCFamily, IOService)
OSDefineMetaClassAndStructors(AppleSMC, IOService)
OSDefineMetaClassAndStructors(AppleSMCClient, IOUserClient)

IOReturn AppleSMC::newUserClient(task_t owningTask, void *securityID, UInt32 type,
                                 OSDictionary *properties, IOUserClient **handler) {
    if (!handler) return kIOReturnBadArgument;
    *handler = nullptr;
    if (!gaokun_smc::isValidClientType(type)) {
        char caller[24] = {};
        proc_selfname(caller, sizeof(caller));
        if (fLock) {
            IOLockLock(fLock);
            ++fRefusedClientCount;
            setProperty("GaokunAppleSmcRefusedClients",
                        static_cast<unsigned long long>(fRefusedClientCount), 32u);
            IOLockUnlock(fLock);
        }
        IOLog("GaokunAppleSmc: refused client type=%u caller=%s\n",
              static_cast<unsigned>(type), caller[0] ? caller : "unknown");
        return kIOReturnUnsupported;
    }

    AppleSMCClient *client = OSTypeAlloc(AppleSMCClient);
    if (!client) return kIOReturnNoMemory;
    if (!client->initWithTask(owningTask, securityID, type, properties)) {
        client->release();
        return kIOReturnError;
    }
    const bool isAdmin = (owningTask != nullptr) &&
                         (IOUserClient::clientHasPrivilege(
                              reinterpret_cast<void *>(owningTask),
                              kIOClientPrivilegeAdministrator) == kIOReturnSuccess);
    client->setAdmin(isAdmin);
    if (!client->attach(this)) {
        client->release();
        return kIOReturnError;
    }
    if (!client->start(this)) {
        client->detach(this);
        client->release();
        return kIOReturnError;
    }
    *handler = client;
    return kIOReturnSuccess;
}

IOReturn AppleSMC::newUserClient(task_t owningTask, void *securityID, UInt32 type,
                                 IOUserClient **handler) {
    return newUserClient(owningTask, securityID, type, nullptr, handler);
}

namespace {
static AppleSMC *g_smc = nullptr;
static volatile uint32_t g_smcStarted = 0u;
}

extern "C" void gaokun_smc_start(void) {
    unsigned en = 1u;
    PE_parse_boot_argn("gaokun-smc", &en, sizeof(en));
    if (en == 0u) return;
    if (__atomic_exchange_n(&g_smcStarted, 1u, __ATOMIC_ACQ_REL) != 0u) return;

    IOService *plat = IOService::getPlatform();
    if (!plat) {
        __atomic_store_n(&g_smcStarted, 0u, __ATOMIC_RELEASE);
        return;
    }
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) {
        IOLog("GaokunAppleSmc: preModLoad failed\n");
        return;
    }
    gaokun_smc_static_init();
    if (OSMetaClass::postModLoad(handle)) {
        IOLog("GaokunAppleSmc: postModLoad failed\n");
        return;
    }

    g_smc = OSTypeAlloc(AppleSMC);
    if (!g_smc || !g_smc->init() || !g_smc->attach(plat)) {
        OSSafeReleaseNULL(g_smc);
        IOLog("GaokunAppleSmc: attach failed\n");
        return;
    }
    g_smc->setName("AppleSMC");
    g_smc->setProperty("smc-keys", static_cast<unsigned long long>(gaokun_smc::kKeyCount), 32u);
    g_smc->registerService();
    IOLog("GaokunAppleSmc: registered AppleSMC (%u read-only telemetry keys)\n",
          static_cast<unsigned>(gaokun_smc::kKeyCount));
}
