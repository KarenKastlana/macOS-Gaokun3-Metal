/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Shared C11/C++17 ABI header for SC8280XP Hexagon v68 CDSP0 (remoteproc_nsp0).
 * Pure freestanding definitions — zero kernel/userland runtime dependencies. */
#ifndef GAOKUN_CDSP_ABI_H
#define GAOKUN_CDSP_ABI_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
#define GK_CDSP_STATIC_ASSERT(cond, msg) static_assert(cond, msg)
extern "C" {
#else
#define GK_CDSP_STATIC_ASSERT(cond, msg) _Static_assert(cond, msg)
#endif

#define GAOKUN_CDSP_ABI_VERSION      0x00010000u
#define GAOKUN_CDSP_SERVICE_NAME     "GaokunCdsp"
#define GAOKUN_ANE_DRIVER_NAME       "H11ANEIn"

/* QuRT 32-bit User PD VA ceiling: addresses >= 0xf0000000 fail with 0x8000054d
 * (AEE_EINVPROTECT, Linux drivers/misc/fastrpc.c). */
#define GAOKUN_CDSP_IOVA_MIN         0x10000000u
#define GAOKUN_CDSP_IOVA_MAX_EXCL    0xf0000000u
#define GAOKUN_CDSP_IOVA_SPAN        (GAOKUN_CDSP_IOVA_MAX_EXCL - GAOKUN_CDSP_IOVA_MIN)
#define GAOKUN_CDSP_PAGE_ALIGN       0x00004000u /* 16 KiB host page alignment */

/* SC8280XP apps_smmu@15000000 non-secure dma-coherent compute CBs for nsp0
 * (sc8280xp.dtsi:6255-6353):
 *   - Valid cb_reg: 1..8 (SID 0x3181..0x3188) and 11..15 (SID 0x318b..0x318f)
 *   - SMR mask: 0x0420 (matches {0x318x, 0x31ax, 0x358x, 0x35ax})
 *   - FORBIDDEN: cb_reg == 9 (secure compute-cb@9 -> EL2 SEA!) and 10 */
#define GAOKUN_CDSP_SID_BASE         0x3180u
#define GAOKUN_CDSP_SID_MASK         0x0420u

static inline int gaokun_cdsp_valid_cb_reg(uint32_t cb_reg) {
    return (cb_reg >= 1u && cb_reg <= 8u) || (cb_reg >= 11u && cb_reg <= 15u);
}

static inline uint32_t gaokun_cdsp_cb_reg_sid(uint32_t cb_reg) {
    return gaokun_cdsp_valid_cb_reg(cb_reg) ? (GAOKUN_CDSP_SID_BASE | cb_reg) : 0u;
}

static inline int gaokun_cdsp_valid_iova_range(uint32_t iova, uint32_t size) {
    if (size == 0u) return 0;
    if (((iova | size) & (GAOKUN_CDSP_PAGE_ALIGN - 1u)) != 0u) return 0;
    if (iova < GAOKUN_CDSP_IOVA_MIN || iova >= GAOKUN_CDSP_IOVA_MAX_EXCL) return 0;
    if (size > GAOKUN_CDSP_IOVA_MAX_EXCL - iova) return 0;
    return 1;
}

/* QuRT FastRPC physical/IOVA page encoding: high 32 bits carry DT compute-cb
 * `reg` (1..8, 11..15), NEVER the apps_smmu global CB index (e.g. 105)! */
static inline uint64_t gaokun_cdsp_encode_dma_addr(uint32_t cb_reg, uint32_t iova) {
    return ((uint64_t)cb_reg << 32) | (uint64_t)iova;
}

static inline int gaokun_cdsp_encode_checked(uint32_t cb_reg, uint32_t iova,
                                             uint32_t size, uint64_t *out_addr) {
    if (!out_addr || !gaokun_cdsp_valid_cb_reg(cb_reg) ||
        !gaokun_cdsp_valid_iova_range(iova, size)) {
        return 0;
    }
    *out_addr = gaokun_cdsp_encode_dma_addr(cb_reg, iova);
    return 1;
}

/* GaokunCdspUserClient externalMethod selectors */
enum {
    GaokunCdspMethodGetInfo         = 0u,
    GaokunCdspMethodSessionInit     = 1u,
    GaokunCdspMethodSessionClose    = 2u,
    GaokunCdspMethodAllocDma        = 3u,
    GaokunCdspMethodImportIOSurface = 4u,
    GaokunCdspMethodUnmapBuf        = 5u,
    GaokunCdspMethodInvoke          = 6u,
    GaokunCdspMethodBatchExec       = 7u,
    GaokunCdspMethodListenerNext    = 8u,
    GaokunCdspMethodDspQueueAttach  = 9u,
    GaokunCdspMethodDspQueueSignal  = 10u,
    GaokunCdspMethodAneDequeue      = 11u,
    GaokunCdspMethodAneComplete     = 12u,
};

typedef struct __attribute__((packed, aligned(8))) {
    uint32_t abi_version;
    uint32_t stage;          /* boot handshake stage (0..16) */
    uint32_t smp2p_ready;    /* slave-kernel bit 1 */
    uint32_t glink_up;       /* "fastrpcglink-apps-dsp" connected */
    uint32_t cb_reg;         /* assigned DT compute-cb reg (1..8, 11..15) */
    uint32_t smmu_cb_idx;    /* physical apps_smmu bank index (105..112) */
    uint32_t sid;            /* 0x3180 | cb_reg */
    uint32_t pd_unsigned;    /* 1 = Unsigned User PD */
    uint64_t invoke_count;
    uint64_t invoke_err_count;
    uint64_t mapped_bytes;
    uint64_t iosurface_hits; /* cached (surface_id, seed) fast hits */
} gaokun_cdsp_info_t;

GK_CDSP_STATIC_ASSERT(sizeof(gaokun_cdsp_info_t) == 64u,
                      "gaokun_cdsp_info_t ABI size must be 64 bytes");

/* Apple H11ANEIn / ANEDriver selector=2 (ANE_ProgramSendRequest) payload */
#define GAOKUN_ANE_MAX_SURFACES      255u
#define GAOKUN_ANE_REQ_MIN_BYTES     0x0820u /* 2,080 bytes */
#define GAOKUN_ANE_REQ_FULL_BYTES    0x0C50u /* 3,152 bytes */
#define GAOKUN_ANE_ASYNC_REF_CNT     13u

typedef struct __attribute__((packed)) {
    uint64_t programHandle;                            /* +0x000 */
    uint64_t transactionHandle;                        /* +0x008 */
    uint32_t requestType;                              /* +0x010 */
    uint32_t qos;                                      /* +0x014 */
    uint32_t reserved0;                                /* +0x018 */
    uint32_t procedureIndex;                           /* +0x01c */
    uint32_t numInputs;                                /* +0x020 */
    uint32_t surfaceIDs[GAOKUN_ANE_MAX_SURFACES];      /* +0x024 .. +0x41f */
    uint32_t symbolIndices[GAOKUN_ANE_MAX_SURFACES];   /* +0x420 .. +0x81b */
    uint32_t numOutputs;                               /* +0x81c */
    uint8_t  tailPad[GAOKUN_ANE_REQ_FULL_BYTES - GAOKUN_ANE_REQ_MIN_BYTES];
} gaokun_ane_send_req_args_t;

GK_CDSP_STATIC_ASSERT(sizeof(gaokun_ane_send_req_args_t) == GAOKUN_ANE_REQ_FULL_BYTES,
                      "ANEProgramRequestArgs must be 0xC50 (3152) bytes");
GK_CDSP_STATIC_ASSERT(offsetof(gaokun_ane_send_req_args_t, surfaceIDs) == 0x024u,
                      "surfaceIDs offset mismatch");
GK_CDSP_STATIC_ASSERT(offsetof(gaokun_ane_send_req_args_t, symbolIndices) == 0x420u,
                      "symbolIndices offset mismatch");
GK_CDSP_STATIC_ASSERT(offsetof(gaokun_ane_send_req_args_t, numOutputs) == 0x81cu,
                      "numOutputs offset mismatch");

/* Kernel <-> gaokun-aned tunnel request & response envelopes */
typedef struct __attribute__((packed, aligned(8))) {
    uint64_t req_id;
    uint32_t client_pid;
    uint32_t selector;       /* 0..6 on H11ANEIn UserClient */
    uint32_t is_async;
    uint32_t struct_in_sz;
    uint32_t struct_out_cap;
    uint32_t scalar_in_cnt;
    uint64_t scalar_in[8];
    uint8_t  struct_in[GAOKUN_ANE_REQ_FULL_BYTES];
} gaokun_ane_tunnel_req_t;

GK_CDSP_STATIC_ASSERT(sizeof(gaokun_ane_tunnel_req_t) == 3248u,
                      "gaokun_ane_tunnel_req_t ABI size mismatch");
GK_CDSP_STATIC_ASSERT(offsetof(gaokun_ane_tunnel_req_t, scalar_in) == 32u,
                      "scalar_in offset must be 8-byte aligned");

typedef struct __attribute__((packed, aligned(8))) {
    uint64_t req_id;
    int32_t  kr;             /* kern_return_t */
    uint32_t struct_out_sz;
    uint32_t send_async;
    int32_t  async_status;
    uint32_t async_ref_cnt;  /* MUST be GAOKUN_ANE_ASYNC_REF_CNT (13) for FrameDone */
    uint32_t pad0;
    uint64_t async_refs[16];
    uint8_t  struct_out[256];
} gaokun_ane_tunnel_resp_t;

GK_CDSP_STATIC_ASSERT(sizeof(gaokun_ane_tunnel_resp_t) == 416u,
                      "gaokun_ane_tunnel_resp_t ABI size mismatch");

#ifdef __cplusplus
} /* extern "C" */
#endif

#undef GK_CDSP_STATIC_ASSERT
#endif /* GAOKUN_CDSP_ABI_H */
