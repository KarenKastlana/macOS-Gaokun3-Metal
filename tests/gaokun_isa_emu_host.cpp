// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host unit tests for GaokunIsaEmuOps.h (ARMv8.5 FEAT_FlagM2, FEAT_SPECRES, FEAT_DPB).
//
// Build & run:
//   clang++ -std=c++17 -Wall -Wextra -Werror -fsanitize=address,undefined \
//     -Iboard/gaokun3/native tests/gaokun_isa_emu_host.cpp -o /tmp/gaokun_isa_emu_host && \
//     /tmp/gaokun_isa_emu_host

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#include "GaokunIsaEmuOps.h"

namespace {

int gFailures = 0;

void check(bool cond, const char *msg) {
    if (!cond) {
        fprintf(stderr, "FAIL: %s\n", msg);
        ++gFailures;
    }
}

uint32_t nzcv(uint32_t n, uint32_t z, uint32_t c, uint32_t v) {
    return (n << 31) | (z << 30) | (c << 29) | (v << 28);
}

void testAxflagAll16States() {
    // Non-NZCV bits (e.g. DAIF, EL, DIT, SSBS) must be preserved verbatim.
    constexpr uint32_t kPreserveMask = 0x05A313C0U;
    for (uint32_t bits = 0U; bits < 16U; ++bits) {
        uint32_t n = (bits >> 3) & 1U;
        uint32_t z = (bits >> 2) & 1U;
        uint32_t c = (bits >> 1) & 1U;
        uint32_t v = bits & 1U;
        uint32_t in = nzcv(n, z, c, v) | kPreserveMask;
        uint32_t got = gaokun_isa::applyAxflag(in);
        uint32_t expect = nzcv(0U, z | v, c & (v ^ 1U), 0U) | kPreserveMask;
        check(got == expect, "AXFLAG NZCV truth table mismatch");
    }
}

void testXaflagAll16StatesAndFcmpRoundTrip() {
    constexpr uint32_t kPreserveMask = 0x01001005U;
    for (uint32_t bits = 0U; bits < 16U; ++bits) {
        uint32_t n = (bits >> 3) & 1U;
        uint32_t z = (bits >> 2) & 1U;
        uint32_t c = (bits >> 1) & 1U;
        uint32_t v = bits & 1U;
        uint32_t in = nzcv(n, z, c, v) | kPreserveMask;
        uint32_t got = gaokun_isa::applyXaflag(in);
        uint32_t expect = nzcv((c ^ 1U) & (z ^ 1U), z & c, c | z, (c ^ 1U) & z) | kPreserveMask;
        check(got == expect, "XAFLAG NZCV truth table mismatch");
    }

    // All four ARM FCMP outcomes must round-trip cleanly across AXFLAG -> XAFLAG.
    const uint32_t kFcmpLT = nzcv(1U, 0U, 0U, 0U);
    const uint32_t kFcmpEQ = nzcv(0U, 1U, 1U, 0U);
    const uint32_t kFcmpGT = nzcv(0U, 0U, 1U, 0U);
    const uint32_t kFcmpUN = nzcv(0U, 0U, 1U, 1U);

    // Specifically catch the previous Z = Z | C bug that corrupted GT into EQ.
    check(gaokun_isa::applyAxflag(kFcmpGT) == nzcv(0U, 0U, 1U, 0U), "AXFLAG(GT) must keep Z=0, C=1");
    check(gaokun_isa::applyAxflag(kFcmpEQ) == nzcv(0U, 1U, 1U, 0U), "AXFLAG(EQ) must yield Z=1, C=1");
    check(gaokun_isa::applyAxflag(kFcmpLT) == nzcv(0U, 0U, 0U, 0U), "AXFLAG(LT) must yield Z=0, C=0");
    check(gaokun_isa::applyAxflag(kFcmpUN) == nzcv(0U, 1U, 0U, 0U), "AXFLAG(UN) must yield Z=1, C=0");

    check(gaokun_isa::applyXaflag(gaokun_isa::applyAxflag(kFcmpLT)) == kFcmpLT, "FCMP LT round-trip");
    check(gaokun_isa::applyXaflag(gaokun_isa::applyAxflag(kFcmpEQ)) == kFcmpEQ, "FCMP EQ round-trip");
    check(gaokun_isa::applyXaflag(gaokun_isa::applyAxflag(kFcmpGT)) == kFcmpGT, "FCMP GT round-trip");
    check(gaokun_isa::applyXaflag(gaokun_isa::applyAxflag(kFcmpUN)) == kFcmpUN, "FCMP UN round-trip");
}

void testSpecresAndDpbEncodings() {
    for (uint32_t rt = 0U; rt < 32U; ++rt) {
        check(gaokun_isa::isSpecresRctx(0xD50B7380U | rt), "CFP RCTX decode");
        check(gaokun_isa::isSpecresRctx(0xD50B73A0U | rt), "DVP RCTX decode");
        check(gaokun_isa::isSpecresRctx(0xD50B73E0U | rt), "CPP RCTX decode");
        check(!gaokun_isa::isSpecresRctx(0xD50B73C0U | rt), "unallocated op2=6 must not match SPECRES");
        check(!gaokun_isa::isSpecresRctx(0xD50B7C20U | rt), "DC CVAP must not match SPECRES");

        check(gaokun_isa::isDcCvapOrCvadp(0xD50B7C20U | rt), "DC CVAP decode");
        check(gaokun_isa::isDcCvapOrCvadp(0xD50B7D20U | rt), "DC CVADP decode");
        check(!gaokun_isa::isDcCvapOrCvadp(0xD50B7A20U | rt), "DC CVAC must not match CVAP/CVADP");
        check(!gaokun_isa::isDcCvapOrCvadp(0xD50B7E20U | rt), "DC CIVAC must not match CVAP/CVADP");
        check(!gaokun_isa::isDcCvapOrCvadp(0xD50B7420U | rt), "DC ZVA must not match CVAP/CVADP");
    }
}

void testEl0UserVaBoundary() {
    check(gaokun_isa::isEl0UserVa(0x0000000100004000ULL), "normal EL0 VA");
    check(gaokun_isa::isEl0UserVa(0xB400000100004000ULL), "TBI-tagged EL0 VA");
    check(!gaokun_isa::isEl0UserVa(0xFFFFFFF007004000ULL), "kernel TTBR1 VA rejected");
    check(!gaokun_isa::isEl0UserVa(0x0080000000000000ULL), "VA bit 55 set rejected");
}

} // namespace

int main() {
    testAxflagAll16States();
    testXaflagAll16StatesAndFcmpRoundTrip();
    testSpecresAndDpbEncodings();
    testEl0UserVaBoundary();
    if (gFailures != 0) {
        fprintf(stderr, "gaokun_isa_emu_host: %d failure(s)\n", gFailures);
        return 1;
    }
    printf("gaokun_isa_emu_host: all tests passed\n");
    return 0;
}
