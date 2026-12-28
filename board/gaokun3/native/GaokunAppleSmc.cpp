// SPDX-License-Identifier: MIT
// Clean-room AppleSMC IOKit service for SC8280XP (gaokun3) macOS 27.3.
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
}

namespace {

inline IOReturn toIoReturn(gaokun_smc::SmcIoStatus st) {
    switch (st) {
        case gaokun_smc::SmcIoStatus::Success:       return kIOReturnSuccess;
        case gaokun_smc::SmcIoStatus::BadArgument:   return kIOReturnBadArgument;
        case gaokun_smc::SmcIoStatus::NotPrivileged: return kIOReturnNotPrivileged;
        case gaokun_smc::SmcIoStatus::NotWritable:   return kIOReturnNotWritable;
        case gaokun_smc::SmcIoStatus::Unsupported:
        default:                                     return kIOReturnUnsupported;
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
        fChlsSoc = 0u;
        fChlsFlags = 0u;
        fShipEnabled = false;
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

    IOReturn handleStructCall(task_t task, const void *inBuf, size_t inSize,
                              void *outBuf, size_t outSize) {
        if (!inBuf || !outBuf || !gaokun_smc::isValidStructSize(inSize, outSize))
            return kIOReturnBadArgument;

        gaokun_smc::SmcParam80 peek{};
        memcpy(&peek, inBuf, sizeof(peek));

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

        if (fLock) {
            IOLockLock(fLock);
            snap.chlsSoc = fChlsSoc;
            snap.chlsFlags = fChlsFlags;
            snap.shipEnabled = fShipEnabled;
            snap.shipHeld = false;
            IOLockUnlock(fLock);
        }

        bool isAdmin = false;
        if (peek.data8 == gaokun_smc::kCmdWriteKey) {
            isAdmin = (IOUserClient::clientHasPrivilege(
                reinterpret_cast<void *>(task ? task : current_task()),
                kIOClientPrivilegeAdministrator) == kIOReturnSuccess);
        }

        const gaokun_smc::SmcCallPlan plan =
            gaokun_smc::evaluateStructCall(inBuf, inSize, outBuf, outSize, snap, isAdmin);
        IOReturn ioStatus = toIoReturn(plan.ioStatus);

        if (ioStatus == kIOReturnSuccess) {
            if (plan.writeAction == gaokun_smc::SmcWriteAction::WriteChls) {
                if (fLock) {
                    IOLockLock(fLock);
                    fChlsSoc = plan.writeChlsSoc;
                    fChlsFlags = plan.writeChlsFlags;
                    IOLockUnlock(fLock);
                }
                memcpy(outBuf, &plan.out, sizeof(plan.out));
            } else if (plan.writeAction == gaokun_smc::SmcWriteAction::WriteBscl) {
                if (fLock) {
                    IOLockLock(fLock);
                    fShipEnabled = (plan.writeBsclVal != 0u);
                    IOLockUnlock(fLock);
                }
                memcpy(outBuf, &plan.out, sizeof(plan.out));
            }
        }
        return ioStatus;
    }

private:
    IOLock   *fLock = nullptr;
    uint8_t   fChlsSoc = 0u;
    uint8_t   fChlsFlags = 0u;
    bool      fShipEnabled = false;
    uint32_t  fRefusedClientCount = 0u;
};

class AppleSMCClient : public IOUserClient {
    OSDeclareDefaultStructors(AppleSMCClient)
public:
    bool initWithTask(task_t owningTask, void *securityID, UInt32 type,
                      OSDictionary *properties) override {
        if (!IOUserClient::initWithTask(owningTask, securityID, type, properties))
            return false;
        fTask = owningTask;
        return true;
    }

    bool start(IOService *provider) override {
        if (!IOUserClient::start(provider)) return false;
        fOwner = OSDynamicCast(AppleSMC, provider);
        return fOwner != nullptr;
    }

    IOReturn clientClose() override {
        terminate();
        return kIOReturnSuccess;
    }

    IOReturn externalMethod(uint32_t selector, IOExternalMethodArguments *args,
                            IOExternalMethodDispatch *dispatch, OSObject *target,
                            void *reference) override {
        (void)dispatch;
        (void)target;
        (void)reference;
        if (selector == 0u || selector == 1u) return kIOReturnSuccess;
        if (selector == 2u) {
            if (!fOwner || !args) return kIOReturnBadArgument;
            return fOwner->handleStructCall(fTask,
                                            args->structureInput, args->structureInputSize,
                                            args->structureOutput, args->structureOutputSize);
        }
        return kIOReturnUnsupported;
    }

private:
    task_t    fTask = TASK_NULL;
    AppleSMC *fOwner = nullptr;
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
    IOLog("GaokunAppleSmc: registered AppleSMC (%u keys)\n", static_cast<unsigned>(gaokun_smc::kKeyCount));
}
