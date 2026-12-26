// SPDX-License-Identifier: BSD-2-Clause-Patent
// GaokunIsaEmuOps.h: pure ARMv8.5 instruction decode and PSTATE helpers shared
// between GaokunIsaEmu.cpp and host unit tests.
#pragma once

#include <stdint.h>

namespace gaokun_isa {

// ARMv8.5 FEAT_FlagM2: AXFLAG (0xD500405F)
// Pseudocode (ARM DDI 0487 C6.2.21):
//   Z = PSTATE.Z | PSTATE.V
//   C = PSTATE.C & ~PSTATE.V
//   PSTATE.<N,Z,C,V> = <0, Z, C, 0>
static inline uint32_t applyAxflag(uint32_t cpsr) {
    uint32_t z = (cpsr >> 30) & 1U;
    uint32_t c = (cpsr >> 29) & 1U;
    uint32_t v = (cpsr >> 28) & 1U;
    uint32_t nz = z | v;
    uint32_t nc = c & (v ^ 1U);
    return (cpsr & ~0xF0000000U) | (nz << 30) | (nc << 29);
}

// ARMv8.5 FEAT_FlagM2: XAFLAG (0xD500403F)
// Pseudocode (ARM DDI 0487 C6.2.431):
//   N = ~PSTATE.C & ~PSTATE.Z
//   Z = PSTATE.Z & PSTATE.C
//   C = PSTATE.C | PSTATE.Z
//   V = ~PSTATE.C & PSTATE.Z
static inline uint32_t applyXaflag(uint32_t cpsr) {
    uint32_t z = (cpsr >> 30) & 1U;
    uint32_t c = (cpsr >> 29) & 1U;
    uint32_t nn = (c ^ 1U) & (z ^ 1U);
    uint32_t nz = z & c;
    uint32_t nc = c | z;
    uint32_t nv = (c ^ 1U) & z;
    return (cpsr & ~0xF0000000U) | (nn << 31) | (nz << 30) | (nc << 29) | (nv << 28);
}

// ARMv8.5 FEAT_SPECRES: CFP RCTX (0xD50B7380), DVP RCTX (0xD50B73A0),
// CPP RCTX (0xD50B73E0), with Rt in bits [4:0].
static inline bool isSpecresRctx(uint32_t insn) {
    uint32_t op = insn & 0xFFFFFFE0U;
    return op == 0xD50B7380U || op == 0xD50B73A0U || op == 0xD50B73E0U;
}

// ARMv8.2 FEAT_DPB / ARMv8.5 FEAT_DPB2:
// DC CVAP (0xD50B7C20) and DC CVADP (0xD50B7D20), with Rt in bits [4:0].
static inline bool isDcCvapOrCvadp(uint32_t insn) {
    uint32_t op = insn & 0xFFFFFFE0U;
    return op == 0xD50B7C20U || op == 0xD50B7D20U;
}

// ARMv8 TTBR0/TTBR1 split: EL0 user addresses have VA bit 55 == 0
// (top byte [63:56] may carry TBI tag bits).
static inline bool isEl0UserVa(uint64_t va) {
    return (va & (1ULL << 55)) == 0ULL;
}

} // namespace gaokun_isa
