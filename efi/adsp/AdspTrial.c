// SPDX-License-Identifier: GPL-2.0-only
// Optional UniXNU EFI application. Use the qebspil implementation on
// exactly one board-owned ADSP, with its normal firmware authentication.
// No public FDT, global boot hook, PAS stop, or change to the XNU loader.
#include <efi.h>
#include <efilib.h>
#include "UniXNULoader.h"
#include "qebspil.h"
#include "GaokunAdspMap.h"
#undef CopyMem

extern const UINT8 gAdspFirmware[];
extern const UINT8 gAdspFirmwareEnd[];
static EFI_GUID loaderGuid = UNIXNU_LOADER_PROTOCOL_GUID;
static EFI_GUID dtbGuid = EFI_DTB_TABLE_GUID;
static EFI_GUID loadedGuid = EFI_LOADED_IMAGE_PROTOCOL_GUID;
static EFI_EVENT event;
static struct pil *adsp;
static BOOLEAN finished;
static CHAR16 arguments[1024];
static CHAR16 kernel[] = L"\\EFI\\UniXNU\\Payloads\\kernel-rw2.macho";
static CHAR16 handoff[] = L" gk-adsp-pre=0";
EFI_BOOT_SERVICES *BS;

// Only the small part of gnu-efi's library needed by the COFF build.
// No allocation, formatted console output or file IO during EBS.
EFI_STATUS LibLocateProtocol(EFI_GUID *guid, VOID **out) { return BS->LocateProtocol(guid, NULL, out); }
UINTN Print(const CHAR16 *fmt, ...) { (void)fmt; return 0; }
VOID CopyMem_1(VOID *dest, VOID *src, UINTN bytes) { BS->CopyMem(dest,src,bytes); }
VOID ZeroMem(VOID *dest, UINTN bytes) { BS->SetMem(dest,bytes,0); }
void *memcpy(void *dest, const void *src, size_t bytes) { BS->CopyMem(dest,(void *)src,bytes); return dest; }
INTN CompareMem(const VOID *left, const VOID *right, UINTN size) {
    const UINT8 *l=left, *r=right;
    while (size--) { int diff=(int)*l++ - *r++; if (diff) return diff; }
    return 0;
}
BOOLEAN EFIAPI IsZeroGuid(const EFI_GUID *id) {
    static const EFI_GUID zero;
    return CompareMem(id,&zero,sizeof(zero))==0;
}
int strcmp(const char *a, const char *b) {
    while (*a && *a==*b) { ++a; ++b; }
    return (int)(UINT8)*a - (UINT8)*b;
}

static BOOLEAN reserved(void) {
    UINTN size=0,key=0,stride=0;
    UINT32 version=0;
    EFI_MEMORY_DESCRIPTOR *map=NULL;
    if (BS->GetMemoryMap(&size,NULL,&key,&stride,&version)!=EFI_BUFFER_TOO_SMALL ||
        !size || size>(1u<<20)) return FALSE;
    size+=4096;
    if (EFI_ERROR(BS->AllocatePool(EfiLoaderData,size,(VOID **)&map))) return FALSE;
    EFI_STATUS rc=BS->GetMemoryMap(&size,map,&key,&stride,&version);
    BOOLEAN ok=!EFI_ERROR(rc) && version==EFI_MEMORY_DESCRIPTOR_VERSION &&
               gk_adsp_reserved(map,size,stride);
    BS->FreePool(map);
    return ok;
}

static EFI_STATUS late(void) {
    if (finished) return EFI_ALREADY_STARTED;
    finished=TRUE;
    return pil_finish_all();
}

// The marker describes preparation only. A successful boot of the DSP
// must subsequently be established independently via SMP2P and GLINK.
static UINT16 prepare(void) {
    const struct pil_type *type=pil_types_find("qcom,sc8280xp-adsp-pas");
    if (!type || type->id[PIL_MAIN].full!=1 || type->id[PIL_MAIN].lite ||
        type->id[PIL_DTB].full || type->id[PIL_DTB].lite) return 1;
    if (!reserved()) return 2;
    if (EFI_ERROR(scm_init())) return 3;
    adsp=pil_alloc(type);
    if (!adsp) return 4;
    struct pil_fw *fw=&adsp->fw[PIL_MAIN];
    fw->mem_addr=GK_ADSP_BASE;
    fw->mem_size=GK_ADSP_SIZE;
    fw->elf_data=(VOID *)gAdspFirmware;
    fw->elf_size=(UINTN)gAdspFirmwareEnd-(UINTN)gAdspFirmware;
    if (fw->elf_size!=12950508 || EFI_ERROR(fw_check(fw))) return 5;
    if (EFI_ERROR(BS->AllocatePages(AllocateAnyPages,EfiLoaderData,4,&fw->metadata))) return 6;
    ZeroMem((VOID *)fw->metadata,4*EFI_PAGE_SIZE);
    if (EFI_ERROR(pil_prepare(adsp))) return 7;
    if (EFI_ERROR(event_register_late_ebs_callback(&event,late))) return 8;
    return 0;
}
static void cleanup(void) {
    if (event) { BS->CloseEvent(event); event=NULL; }
    if (adsp && adsp->fw[PIL_MAIN].metadata) {
        BS->FreePages(adsp->fw[PIL_MAIN].metadata,4);
        adsp->fw[PIL_MAIN].metadata=0;
    }
}
EFI_STATUS EFIAPI AdspEntry(EFI_HANDLE image, EFI_SYSTEM_TABLE *system) {
    if (!system || !system->BootServices) return EFI_INVALID_PARAMETER;
    BS=system->BootServices;
    EFI_LOADED_IMAGE_PROTOCOL *loaded=NULL;
    UNIXNU_LOADER_PROTOCOL *loader=NULL;
    if (EFI_ERROR(BS->HandleProtocol(image,&loadedGuid,(VOID **)&loaded)) ||
        !loaded || !loaded->DeviceHandle || !loaded->LoadOptions ||
        loaded->LoadOptionsSize<4 || (loaded->LoadOptionsSize&1) ||
        loaded->LoadOptionsSize>sizeof(arguments)-sizeof(handoff)) return EFI_INVALID_PARAMETER;
    UINTN n=loaded->LoadOptionsSize/sizeof(CHAR16)-1;
    CopyMem_1(arguments,loaded->LoadOptions,loaded->LoadOptionsSize);
    if (arguments[n]) return EFI_INVALID_PARAMETER;
    for (UINTN i=0;i<n;++i) if (arguments[i]<32 || arguments[i]>126) return EFI_INVALID_PARAMETER;
    if (EFI_ERROR(LibLocateProtocol(&loaderGuid,(VOID **)&loader)) || !loader || !loader->Boot ||
        (loader->Revision!=UNIXNU_LOADER_REVISION && loader->Revision!=UNIXNU_LOADER_REVISION_1))
        return EFI_UNSUPPORTED;
    // A Linux boot manager may already have armed its own qebspil
    // through an installed FDT. Do not schedule a second ADSP boot.
    BOOLEAN external=FALSE;
    for (UINTN i=0;i<system->NumberOfTableEntries;++i) {
        EFI_CONFIGURATION_TABLE *t=&system->ConfigurationTable[i];
        if (t->VendorTable && !CompareMem(&t->VendorGuid,&dtbGuid,sizeof(dtbGuid)))
            external=TRUE;
    }
    UINT16 rc=external ? 9 : prepare();
    if (rc) cleanup();
    handoff[ARRAY_SIZE(handoff)-2]=(CHAR16)('0'+rc);
    CopyMem_1(&arguments[n],handoff,sizeof(handoff));
    UNIXNU_LOADER_BOOT_REQUEST request={.Volume=loaded->DeviceHandle,.KernelPath=kernel,.BootArgs=arguments};
    EFI_STATUS status=loader->Boot(loader,&request);
    cleanup();
    return status;
}
