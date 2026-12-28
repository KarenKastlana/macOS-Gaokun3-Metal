// Offline A690 (A6XX Gen4) LRZ emission & hardware boundary tests:
// 1. A6XX 512 B fast-clear bitmap cap (exact 512 B pass vs 513/516/528 B fallback)
// 2. StdZ (clear 1.0f + LESS) and RevZ (clear 0.0f + GREATER) emit fc_enable=1
// 3. Mismatched direction (clear 1.0f + GREATER, clear 0.0f + LESS) disables fc_enable
// 4. Cross-pass reuse (is_reuse=true) guards fc_enable when direction mismatches
#include <cassert>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <tuple>
#include <vector>

#include "pm4_a740/ib_writer.hpp"


namespace {

constexpr uint32_t kRegGrasLrzCntl = 0x8100u;
constexpr uint32_t kLrzBitEnable   = 1u << 0;
constexpr uint32_t kLrzBitGreater  = 1u << 2;
constexpr uint32_t kLrzBitFcEnable = 1u << 3;
constexpr uint32_t kClearOne       = 0x3F800000u; // 1.0f
constexpr uint32_t kClearZero      = 0x00000000u; // 0.0f

struct RegWrite {
    uint32_t reg;
    uint32_t val;
};

static std::vector<RegWrite> scan_reg_writes(const nm::pm4::SegmentedBatch &batch) {
    std::vector<RegWrite> out;
    const auto &w = batch.words;
    size_t i = 0;
    while (i < w.size()) {
        const uint32_t hdr = w[i];
        const uint32_t type = (hdr >> 28) & 0xFu;
        if (type == 4u) {
            const uint32_t cnt = hdr & 0x7Fu;
            const uint32_t base = (hdr >> 8) & 0x3FFFFu;
            for (uint32_t k = 0; k < cnt && (i + 1 + k) < w.size(); ++k) {
                out.push_back({base + k, w[i + 1 + k]});
            }
            i += 1u + cnt;
        } else if (type == 7u) {
            const uint32_t cnt = hdr & 0x7FFFu;
            const uint32_t op = (hdr >> 16) & 0x7Fu;
            if (op == 0x5Cu /* CP_CONTEXT_REG_BUNCH */) {
                for (uint32_t k = 0; k + 1 < cnt && (i + 2 + k) < w.size(); k += 2u) {
                    out.push_back({w[i + 1 + k], w[i + 2 + k]});
                }
            }
            i += 1u + cnt;
        } else {
            ++i;
        }
    }
    return out;
}

static bool last_lrz_cntl(const nm::pm4::SegmentedBatch &batch, uint32_t &out_val) {
    auto writes = scan_reg_writes(batch);
    bool found = false;
    for (const auto &rw : writes) {
        if (rw.reg == kRegGrasLrzCntl) {
            out_val = rw.val;
            found = true;
        }
    }
    return found;
}

static NmRenderPassBeginPayload make_depth_rp(uint32_t w, uint32_t h, uint32_t clear_bits, bool is_reuse = false) {
    NmRenderPassBeginPayload rp{};
    rp.has_depth_stencil = 1u;
    rp.sample_count = 1u;
    rp.render_width = w;
    rp.render_height = h;
    rp.depth_stencil.pixel_format = NM_FMT_DEPTH32_FLOAT;
    rp.depth_stencil.load_action = is_reuse ? NM_LOAD_ACTION_LOAD : NM_LOAD_ACTION_CLEAR;
    rp.depth_stencil.store_action = NM_STORE_ACTION_STORE;
    rp.depth_stencil.clear_value[0] = clear_bits;
    return rp;
}

static NmDepthStencilPayload make_ds(uint8_t cmp_func) {
    NmDepthStencilPayload ds{};
    ds.depth_test_enable = 1u;
    ds.depth_write_enable = 1u;
    ds.depth_compare_func = cmp_func;
    return ds;
}

static nm::pm4::IbLimits make_limits() {
    nm::pm4::IbLimits lim{};
    lim.chip_id = 0x06090000u;
    lim.lrz_scratch_va = 0x20000000ULL;
    lim.lrz_scratch_bytes = 8u * 1024u * 1024u;
    return lim;
}

static void test_fc_cap_512_boundary() {
    const auto lim = make_limits();
    // Exact 512 B: 4096x4096 -> blk=512x512, nbx=32, nby=128 -> (32*128+7)/8 = 512 B (PASS)
    {
        nm::pm4::IbWriter w(lim);
        assert(w.ensure_budget(64, 0, 0, 0) == NM_EMIT_OK);
        nm::pm4::NmSysmemLrzState st{};
        auto rp = make_depth_rp(4096u, 4096u, kClearOne);
        assert(nm::pm4::emit_sysmem_lrz_begin(w, lim.lrz_scratch_va, lim.lrz_scratch_bytes,
                                              rp, st, false, kClearOne) == NM_EMIT_OK);
        assert(st.active && st.valid);
    }
    // > 512 B: 513 B (5248x3200), 516 B (4096x4104), 528 B (4104x4096) -> FALLBACK
    for (const auto &[tw, th, expected_fc] : std::vector<std::tuple<uint32_t, uint32_t, uint32_t>>{
             {5248u, 3200u, 513u},
             {4096u, 4104u, 516u},
             {4104u, 4096u, 528u},
         }) {
        const uint32_t blk_w = (tw + 7u) / 8u;
        const uint32_t blk_h = (th + 7u) / 8u;
        const uint32_t fc = (((blk_w + 15u) / 16u) * ((blk_h + 3u) / 4u) + 7u) / 8u;
        assert(fc == expected_fc);
        nm::pm4::IbWriter w(lim);
        assert(w.ensure_budget(64, 0, 0, 0) == NM_EMIT_OK);
        nm::pm4::NmSysmemLrzState st{};
        auto rp = make_depth_rp(tw, th, kClearOne);
        assert(nm::pm4::emit_sysmem_lrz_begin(w, lim.lrz_scratch_va, lim.lrz_scratch_bytes,
                                              rp, st, false, kClearOne) == NM_EMIT_OK);
        assert(!st.active && !st.valid);
    }
    std::printf("PASS test_fc_cap_512_boundary (512B enable vs 513B/516B/528B fallback)\n");
}

static uint32_t run_draw_case(uint32_t clear_bits, uint8_t cmp_func, bool is_reuse) {
    const auto lim = make_limits();
    nm::pm4::IbWriter w(lim);
    assert(w.ensure_budget(128, 0, 0, 0) == NM_EMIT_OK);
    nm::pm4::NmSysmemLrzState st{};
    auto rp = make_depth_rp(1920u, 1080u, clear_bits, is_reuse);
    assert(nm::pm4::emit_sysmem_lrz_begin(w, lim.lrz_scratch_va, lim.lrz_scratch_bytes,
                                          rp, st, is_reuse, clear_bits) == NM_EMIT_OK);
    assert(st.active && st.valid);
    st.is_reuse = is_reuse;
    auto ds = make_ds(cmp_func);
    assert(nm::pm4::emit_sysmem_lrz_update_for_draw(w, st, ds, true) == NM_EMIT_OK);
    nm::pm4::SegmentedBatch batch{};
    assert(w.finish(batch) == NM_EMIT_OK);
    uint32_t cntl = 0u;
    assert(last_lrz_cntl(batch, cntl));
    return cntl;
}

static void test_clear_depth_direction_guard() {
    // StdZ: clear=1.0f + LESS -> enable=1, greater=0, fc_enable=1
    const uint32_t stdz = run_draw_case(kClearOne, NM_COMPARE_LESS, false);
    assert((stdz & kLrzBitEnable) != 0u);
    assert((stdz & kLrzBitGreater) == 0u);
    assert((stdz & kLrzBitFcEnable) != 0u);

    // RevZ: clear=0.0f + GREATER -> enable=1, greater=1, fc_enable=1
    const uint32_t revz = run_draw_case(kClearZero, NM_COMPARE_GREATER, false);
    assert((revz & kLrzBitEnable) != 0u);
    assert((revz & kLrzBitGreater) != 0u);
    assert((revz & kLrzBitFcEnable) != 0u);

    // Mismatched non-reuse: clear=1.0f + GREATER -> disabled (enable=0, fc_enable=0)
    const uint32_t bad_std = run_draw_case(kClearOne, NM_COMPARE_GREATER, false);
    assert((bad_std & kLrzBitFcEnable) == 0u);
    assert((bad_std & kLrzBitEnable) == 0u);

    // Mismatched non-reuse: clear=0.0f + LESS -> disabled (enable=0, fc_enable=0)
    const uint32_t bad_rev = run_draw_case(kClearZero, NM_COMPARE_LESS, false);
    assert((bad_rev & kLrzBitFcEnable) == 0u);
    assert((bad_rev & kLrzBitEnable) == 0u);

    // Mismatched cross-pass reuse: clear=1.0f + GREATER -> enable=1, fc_enable=0
    const uint32_t reuse_bad = run_draw_case(kClearOne, NM_COMPARE_GREATER, true);
    assert((reuse_bad & kLrzBitEnable) != 0u);
    assert((reuse_bad & kLrzBitFcEnable) == 0u);

    std::printf("PASS test_clear_depth_direction_guard (StdZ/RevZ/mismatch/reuse)\n");
}

} // namespace

int main() {
    test_fc_cap_512_boundary();
    test_clear_depth_direction_guard();
    std::printf("ALL A690 LRZ TESTS PASSED!\n");
    return 0;
}
