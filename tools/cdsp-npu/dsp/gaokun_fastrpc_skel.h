/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Standard Qualcomm FastRPC Skeleton ABI for Hexagon v68 ('libgaokun_htp_v68_skel.so').
 * Shared between DSP skeleton (ELF32 ILP32) and macOS host runner (arm64 LP64).
 * Pure freestanding C11/C++17 — zero external SDK or libc headers required. */
#ifndef GAOKUN_FASTRPC_SKEL_H
#define GAOKUN_FASTRPC_SKEL_H

#include <stddef.h>
#include <stdint.h>
#include "gaokun_npu_graph.h"

#ifdef __cplusplus
#define GK_FRPC_STATIC_ASSERT(cond, msg) static_assert(cond, msg)
extern "C" {
#else
#define GK_FRPC_STATIC_ASSERT(cond, msg) _Static_assert(cond, msg)
#endif

/* Standard Qualcomm remote.h argument types (8 B on Hexagon ILP32, 16 B on arm64 LP64) */
typedef struct {
    void  *pv;
    size_t nLen;
} gk_remote_buf_t;

typedef struct {
    int32_t  fd;
    uint32_t offset;
} gk_remote_dma_handle_t;

typedef union {
    gk_remote_buf_t        buf;
    uint32_t               h;
    gk_remote_dma_handle_t dma;
} gk_remote_arg_t;

#ifdef __hexagon__
GK_FRPC_STATIC_ASSERT(sizeof(gk_remote_buf_t) == 8u && sizeof(gk_remote_arg_t) == 8u,
                      "Hexagon ILP32 remote_arg must be 8 bytes");
#else
GK_FRPC_STATIC_ASSERT(sizeof(gk_remote_buf_t) == 16u && sizeof(gk_remote_arg_t) == 16u,
                      "LP64 host remote_arg must be 16 bytes");
#endif

/* Exact Qualcomm REMOTE_SCALARS bitfield layout (drivers/misc/fastrpc.c:92-117) */
#define GK_REMOTE_SCALARS_MAKEX(attr, method, in, out, oin, oout) \
    ((((uint32_t)(attr)   & 0x07u) << 29) |                       \
     (((uint32_t)(method) & 0x1Fu) << 24) |                       \
     (((uint32_t)(in)     & 0xFFu) << 16) |                       \
     (((uint32_t)(out)    & 0xFFu) <<  8) |                       \
     (((uint32_t)(oin)    & 0x0Fu) <<  4) |                       \
     (((uint32_t)(oout)   & 0x0Fu)))

#define GK_REMOTE_SCALARS(method, in, out) \
    GK_REMOTE_SCALARS_MAKEX(0u, (method), (in), (out), 0u, 0u)

#define GK_SC_ATTR(sc)       (((uint32_t)(sc) >> 29) & 0x07u)
#define GK_SC_METHOD(sc)     (((uint32_t)(sc) >> 24) & 0x1Fu)
#define GK_SC_INBUFS(sc)     (((uint32_t)(sc) >> 16) & 0xFFu)
#define GK_SC_OUTBUFS(sc)    (((uint32_t)(sc) >>  8) & 0xFFu)
#define GK_SC_INHANDLES(sc)  (((uint32_t)(sc) >>  4) & 0x0Fu)
#define GK_SC_OUTHANDLES(sc) (((uint32_t)(sc))       & 0x0Fu)

/* Standard Qualcomm AEEStdErr status codes */
enum GaokunAeeErr {
    GK_AEE_SUCCESS         = 0,
    GK_AEE_EFAILED         = 1,
    GK_AEE_ENOMEMORY       = 2,
    GK_AEE_EBADPARM        = 14,
    GK_AEE_EBADSTATE       = 15,
    GK_AEE_EUNSUPPORTED    = 20,
    GK_AEE_EBUFFERTOOSMALL = 38,
};

/* Skeleton RPC method IDs */
enum GaokunFrpcMethod {
    GK_FRPC_METHOD_ECHO       = 0u, /* 1-in/1-out raw copy OR 2-in/2-out XOR + CRC32 + pcycles */
    GK_FRPC_METHOD_GET_CAPS   = 1u, /* 0-in/1-out -> gk_frpc_caps_t (64 B) */
    GK_FRPC_METHOD_EXEC_GRAPH = 2u, /* [req, plan, in_ext...] -> [resp, out_ext..., opt vtcm] */
};

#define GK_FRPC_CAPS_MAGIC               0x474B4350u /* "GKCP" */
#define GK_FRPC_REQ_MAGIC                0x474B5251u /* "GKRQ" */
#define GK_FRPC_RESP_MAGIC               0x474B5253u /* "GKRS" */
#define GK_FRPC_MAX_EXT_BUFS             32u
#define GK_FRPC_MAX_ECHO_BYTES           (16u * 1024u * 1024u)
#define GK_FRPC_MAX_PLAN_BYTES           (16u * 1024u * 1024u)
#define GK_FRPC_STATIC_VTCM_BYTES        (256u * 1024u)

/* gk_frpc_exec_req_t flags */
#define GK_FRPC_EXEC_FLAG_CALLER_VTCM      (1u << 0) /* last outbuf is caller VTCM scratchpad */
#define GK_FRPC_EXEC_FLAG_ALLOW_INBUF0_PROF (1u << 1) /* permit hdr->flags&1 prof write to EXT_BUF[0] */
#define GK_FRPC_EXEC_FLAGS_MASK            (GK_FRPC_EXEC_FLAG_CALLER_VTCM | GK_FRPC_EXEC_FLAG_ALLOW_INBUF0_PROF)

/* gk_frpc_caps_t feature_flags */
#define GK_FRPC_FEAT_HVX_128B   (1u << 0)
#define GK_FRPC_FEAT_FWHT_W8A8  (1u << 1)
#define GK_FRPC_FEAT_VQF32      (1u << 2)
#define GK_FRPC_FEAT_UPCYCLE    (1u << 3)

typedef struct __attribute__((packed, aligned(4))) {
    uint32_t bytes_echoed;
    uint32_t crc32;
    uint64_t pcycles;
} gk_frpc_echo_stat_t;

GK_FRPC_STATIC_ASSERT(sizeof(gk_frpc_echo_stat_t) == 16u,
                      "gk_frpc_echo_stat_t must be 16 bytes");

typedef struct __attribute__((packed, aligned(4))) {
    uint32_t magic;              /* GK_FRPC_CAPS_MAGIC */
    uint32_t abi_version;        /* GAOKUN_NPU_GRAPH_VERSION */
    uint32_t arch_version;       /* 0x68 on Hexagon v68, 0 on host reference */
    uint32_t hvx_width_bytes;    /* 128 on HVX-128B, 0 on scalar host */
    uint32_t hvx_threads;        /* 4 on SC8280XP v68, 1 on host */
    uint32_t hmx_supported;      /* 1 = Block-32 FWHT+W8A8 U8xS8 ready */
    uint32_t vtcm_scratch_bytes; /* Built-in static scratchpad bytes */
    uint32_t max_quant_k;        /* 4096 */
    uint32_t max_tensors;        /* GK_NPU_MAX_TENSORS */
    uint32_t max_ops;            /* GK_NPU_MAX_OPS */
    uint32_t op_mask;            /* Bitmask of supported GaokunGraphOpcode bits */
    uint32_t feature_flags;      /* GK_FRPC_FEAT_* */
    uint64_t pcycles_now;        /* Live Hexagon c31:30 cycle counter read */
    uint32_t reserved[2];
} gk_frpc_caps_t;

GK_FRPC_STATIC_ASSERT(sizeof(gk_frpc_caps_t) == 64u,
                      "gk_frpc_caps_t must be 64 bytes");

typedef struct __attribute__((packed, aligned(4))) {
    uint32_t magic;              /* GK_FRPC_REQ_MAGIC */
    uint32_t abi_version;        /* GAOKUN_NPU_GRAPH_VERSION */
    uint32_t flags;              /* GK_FRPC_EXEC_FLAG_* */
    uint32_t n_ext_in;           /* Number of read-only input EXT_BUFs in pra[2..] */
    uint32_t n_ext_out;          /* Number of writable output EXT_BUFs in pra[inbufs+1..] */
    uint32_t reserved[3];
} gk_frpc_exec_req_t;

GK_FRPC_STATIC_ASSERT(sizeof(gk_frpc_exec_req_t) == 32u,
                      "gk_frpc_exec_req_t must be 32 bytes");

typedef struct __attribute__((packed, aligned(4))) {
    uint32_t magic;              /* GK_FRPC_RESP_MAGIC */
    uint32_t abi_version;        /* GAOKUN_NPU_GRAPH_VERSION */
    int32_t  graph_rc;           /* GaokunGraphErr (0 = GK_GRAPH_OK) */
    uint32_t ops_executed;       /* hdr->n_ops on GK_GRAPH_OK */
    uint64_t total_pcycles;      /* Hexagon c31:30 delta across graph execution */
    uint32_t vtcm_used;          /* hdr->vtcm_arena_bytes */
    uint32_t reserved;
} gk_frpc_exec_resp_t;

GK_FRPC_STATIC_ASSERT(sizeof(gk_frpc_exec_resp_t) == 32u,
                      "gk_frpc_exec_resp_t must be 32 bytes");

#define GK_FRPC_QAIC_VERSION             10040u      /* 0x00002738, matches SC8280XP libloadalgo_skel.so */

/* Exported FastRPC skeleton entry points & QAIC ABI version objects (npu_v68_skel.c) */
extern const uint32_t gaokun_htp_v68_skel_invoke_qaic_version;
extern const uint32_t skel_handle_invoke_qaic_version;
int32_t gaokun_htp_v68_skel_invoke(uint32_t sc, gk_remote_arg_t *pra);
int32_t skel_handle_invoke(uint32_t sc, gk_remote_arg_t *pra);

#ifdef __cplusplus
} /* extern "C" */
#endif

#undef GK_FRPC_STATIC_ASSERT
#endif /* GAOKUN_FASTRPC_SKEL_H */
