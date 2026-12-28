// Offline A690 PM4 tests for LRZ direction, GMEM state and compute dispatch.
// LRZ boundary cases
// 1. A6XX 512 B fast-clear bitmap cap (exact 512 B pass vs 513/516/528 B fallback)
// 2. StdZ (clear 1.0f + LESS) and RevZ (clear 0.0f + GREATER) emit fc_enable=1
// 3. Mismatched direction (clear 1.0f + GREATER, clear 0.0f + LESS) disables fc_enable
// 4. Cross-pass reuse (is_reuse=true) guards fc_enable when direction mismatches
// 5. Full-batch end-to-end GMEM regression (gmem_emitted=1, sysmem_emitted=0):
//    - Clear 1.0f + LESS -> GRAS_LRZ_CNTL 0x0b5b
//    - Clear 0.0f + GREATER -> GRAS_LRZ_CNTL 0x239f
//    - Clear 1.0f + GREATER (mismatch) -> LRZ disabled on draws, slot invalidated
//    - Cross-pass GMEM reuse (LOAD) preserves saved clear depth & eligibility
#include <cassert>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <tuple>
#include <utility>
#include <vector>

#include "native_metal/command_batch.h"
#include "pm4_a740/ib_writer.hpp"
#include "pm4_a740/pm4_a740_cabi.h"
#include "pm4_a740/ubwc_a740.h"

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

static std::vector<RegWrite> scan_reg_writes_words(const uint32_t *w, size_t n) {
    std::vector<RegWrite> out;
    size_t i = 0;
    while (i < n) {
        const uint32_t hdr = w[i];
        const uint32_t type = (hdr >> 28) & 0xFu;
        if (type == 4u) {
            const uint32_t cnt = hdr & 0x7Fu;
            const uint32_t base = (hdr >> 8) & 0x3FFFFu;
            for (uint32_t k = 0; k < cnt && (i + 1 + k) < n; ++k) {
                out.push_back({base + k, w[i + 1 + k]});
            }
            i += 1u + cnt;
        } else if (type == 7u) {
            const uint32_t cnt = hdr & 0x7FFFu;
            const uint32_t op = (hdr >> 16) & 0x7Fu;
            if (op == 0x5Cu /* CP_CONTEXT_REG_BUNCH */) {
                for (uint32_t k = 0; k + 1 < cnt && (i + 2 + k) < n; k += 2u) {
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
    auto writes = scan_reg_writes_words(batch.words.data(), batch.words.size());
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
    const uint32_t stdz = run_draw_case(kClearOne, NM_COMPARE_LESS, false);
    assert((stdz & kLrzBitEnable) != 0u);
    assert((stdz & kLrzBitGreater) == 0u);
    assert((stdz & kLrzBitFcEnable) != 0u);

    const uint32_t revz = run_draw_case(kClearZero, NM_COMPARE_GREATER, false);
    assert((revz & kLrzBitEnable) != 0u);
    assert((revz & kLrzBitGreater) != 0u);
    assert((revz & kLrzBitFcEnable) != 0u);

    const uint32_t bad_std = run_draw_case(kClearOne, NM_COMPARE_GREATER, false);
    assert((bad_std & kLrzBitFcEnable) == 0u);
    assert((bad_std & kLrzBitEnable) == 0u);

    const uint32_t bad_rev = run_draw_case(kClearZero, NM_COMPARE_LESS, false);
    assert((bad_rev & kLrzBitFcEnable) == 0u);
    assert((bad_rev & kLrzBitEnable) == 0u);

    const uint32_t reuse_bad = run_draw_case(kClearOne, NM_COMPARE_GREATER, true);
    assert((reuse_bad & kLrzBitEnable) != 0u);
    assert((reuse_bad & kLrzBitFcEnable) == 0u);

    std::printf("PASS test_clear_depth_direction_guard (StdZ/RevZ/mismatch/reuse)\n");
}

static NmResourceDescriptor make_res(uint64_t id, uint16_t kind, uint64_t va, uint64_t size,
                                     uint64_t as_gen, uint16_t fmt = NM_FMT_NONE,
                                     uint32_t w = 0, uint32_t h = 0, uint32_t stride = 0,
                                     uint16_t layout = NM_LAYOUT_LINEAR) {
    NmResourceDescriptor d{};
    d.token.id = id;
    d.token.generation = 1;
    d.token.kind = kind;
    d.gpu_addr.va = va;
    d.gpu_addr.address_space_generation = as_gen;
    d.gpu_addr.size_bytes = size;
    d.gpu_addr.align_bytes = 4096;
    d.visibility.coherency_mode = NM_COHERENCY_OWNED_COHERENT;
    d.visibility.cpu_access_mask = 3;
    d.visibility.gpu_access_mask = 3;
    d.layout = layout;
    d.pixel_format = fmt;
    d.width = w;
    d.height = h;
    d.stride_bytes = stride;
    return d;
}

static std::vector<uint8_t> build_batch(uint64_t as_gen,
                                        const std::vector<NmCommandRecord> &cmds,
                                        const std::vector<NmResourceDescriptor> &ress,
                                        const std::vector<uint8_t> &payload) {
    NmCommandBatchHeader hdr{};
    hdr.magic = NM_COMMAND_BATCH_MAGIC;
    hdr.abi_major = NM_COMMAND_BATCH_ABI_MAJOR;
    hdr.abi_minor = NM_COMMAND_BATCH_ABI_MINOR;
    hdr.header_bytes = sizeof(NmCommandBatchHeader);
    hdr.feature_bits = 1;
    hdr.backend_kind = NM_BACKEND_LINUX_MSM;
    hdr.flags = NM_BATCH_FLAG_RELEASE_NO_SAMPLING;
    hdr.address_space_generation = as_gen;
    hdr.batch_id = 56;
    hdr.command_count = static_cast<uint32_t>(cmds.size());
    hdr.resource_count = static_cast<uint32_t>(ress.size());

    uint32_t off = sizeof(NmCommandBatchHeader);
    hdr.commands_offset = off;
    hdr.commands_bytes = hdr.command_count * static_cast<uint32_t>(sizeof(NmCommandRecord));
    off += hdr.commands_bytes;

    hdr.resources_offset = off;
    hdr.resources_bytes = hdr.resource_count * static_cast<uint32_t>(sizeof(NmResourceDescriptor));
    off += hdr.resources_bytes;

    hdr.relocs_offset = off;
    hdr.fences_offset = off;
    hdr.payload_offset = off;
    hdr.payload_bytes = static_cast<uint32_t>(payload.size());
    off += hdr.payload_bytes;
    hdr.total_bytes = off;

    std::vector<uint8_t> out(off, 0);
    std::memcpy(out.data(), &hdr, sizeof(hdr));
    if (!cmds.empty()) std::memcpy(out.data() + hdr.commands_offset, cmds.data(), hdr.commands_bytes);
    if (!ress.empty()) std::memcpy(out.data() + hdr.resources_offset, ress.data(), hdr.resources_bytes);
    if (!payload.empty()) std::memcpy(out.data() + hdr.payload_offset, payload.data(), hdr.payload_bytes);

    const uint32_t crc = nm_command_batch_compute_checksum(out.data(), out.size());
    std::memcpy(out.data() + offsetof(NmCommandBatchHeader, checksum), &crc, sizeof(crc));
    return out;
}

static std::vector<uint32_t> emit_gmem_single_tile_lrz(NmPm4LrzTracker &tracker,
                                                       uint32_t clear_bits,
                                                       uint8_t cmp_func,
                                                       bool is_reuse,
                                                       NmPm4PassEmitStats &out_stats) {
    constexpr uint64_t as_gen = 1ULL;
    constexpr uint32_t W = 256u, H = 192u;
    NmA740Tiled63Layout d_t63{};
    assert(nm_a740_compute_tiled63_layout(W, H, NM_FMT_DEPTH32_FLOAT, 1u, 1u, &d_t63) == NM_EMIT_OK);

    std::vector<NmResourceDescriptor> ress;
    ress.push_back(make_res(1, NM_RES_TEXTURE_2D, 0x0000000101000000ULL, d_t63.total_bo_bytes,
                            as_gen, NM_FMT_DEPTH32_FLOAT, W, H, d_t63.pixel_pitch, NM_LAYOUT_TILED_6_3));
    ress.push_back(make_res(2, NM_RES_SHADER_BINARY, 0x0000000102000000ULL, 4096u, as_gen));
    ress.push_back(make_res(3, NM_RES_SHADER_BINARY, 0x0000000102010000ULL, 4096u, as_gen));

    std::vector<uint8_t> pay;
    auto push_pod = [&](const auto &v) {
        while (pay.size() % 8u != 0u) pay.push_back(0u);
        const uint32_t off = static_cast<uint32_t>(pay.size());
        pay.resize(off + sizeof(v));
        std::memcpy(pay.data() + off, &v, sizeof(v));
        return std::pair<uint32_t, uint32_t>{off, static_cast<uint32_t>(sizeof(v))};
    };

    NmRenderPassBeginPayload rp{};
    rp.render_width = W;
    rp.render_height = H;
    rp.color_count = 1u;
    rp.has_depth_stencil = 1u;
    rp.sample_count = 1u;
    rp.render_mode = NM_RENDER_MODE_GMEM;
    // Memoryless BGRA8 color with DONT_CARE store guarantees single-tile GMEM path on A690.
    rp.colors[0].va = 0ULL;
    rp.colors[0].width = W;
    rp.colors[0].height = H;
    rp.colors[0].stride_bytes = W * 4u;
    rp.colors[0].pixel_format = NM_FMT_BGRA8_UNORM;
    rp.colors[0].layout = NM_LAYOUT_LINEAR;
    rp.colors[0].load_action = NM_LOAD_ACTION_CLEAR;
    rp.colors[0].store_action = NM_STORE_ACTION_DONT_CARE;
    // Backed D32F depth with STORE so cross-pass reuse can be tested.
    rp.depth_stencil.va = ress[0].gpu_addr.va;
    rp.depth_stencil.size_bytes = ress[0].gpu_addr.size_bytes;
    rp.depth_stencil.width = W;
    rp.depth_stencil.height = H;
    rp.depth_stencil.stride_bytes = d_t63.pixel_pitch;
    rp.depth_stencil.array_pitch_bytes = d_t63.layer_size;
    rp.depth_stencil.pixel_format = NM_FMT_DEPTH32_FLOAT;
    rp.depth_stencil.layout = NM_LAYOUT_TILED_6_3;
    rp.depth_stencil.load_action = is_reuse ? NM_LOAD_ACTION_LOAD : NM_LOAD_ACTION_CLEAR;
    rp.depth_stencil.store_action = NM_STORE_ACTION_STORE;
    rp.depth_stencil.clear_value[0] = clear_bits;
    auto [rp_off, rp_sz] = push_pod(rp);

    NmRenderPipelinePayload pso{};
    pso.vs_va = ress[1].gpu_addr.va;
    pso.fs_va = ress[2].gpu_addr.va;
    pso.vs_instrlen = 1u;
    pso.fs_instrlen = 1u;
    pso.vs_constlen_vec4s = 4u;
    pso.fs_constlen_vec4s = 4u;
    pso.vs_full_regs = 4u;
    pso.fs_full_regs = 4u;
    pso.vpc_stride = 4u;
    pso.pos_loc = 0u;
    pso.psize_loc = 255u;
    pso.vs_out_count = 1u;
    pso.vfd_vertex_regid = 0xFCu;
    pso.vfd_instance_regid = 0xFCu;
    pso.ps_ij_persp_pixel_regid = 0xFCu;
    pso.ps_output_regid = 0u;
    pso.color_write_mask = 0xFu;
    pso.sample_count = 1u;
    pso.mrt0_format = NM_FMT_BGRA8_UNORM;
    auto [pso_off, pso_sz] = push_pod(pso);

    auto ds = make_ds(cmp_func);
    auto [ds_off, ds_sz] = push_pod(ds);

    std::vector<NmCommandRecord> cmds;
    NmCommandRecord bp{};
    bp.opcode = NM_CMD_BEGIN_PASS;
    bp.flags = NM_CMD_FLAG_IN_UNSPLITTABLE_PASS;
    bp.pass_id = 1u;
    bp.resource_start = 0u;
    bp.resource_count = 1u;
    bp.payload_offset = rp_off;
    bp.payload_bytes = rp_sz;
    bp.inline_args[0] = 1u;
    bp.inline_args[1] = 1u;
    cmds.push_back(bp);

    NmCommandRecord bind{};
    bind.opcode = NM_CMD_BIND_RENDER_PIPELINE;
    bind.flags = NM_CMD_FLAG_IN_UNSPLITTABLE_PASS;
    bind.pass_id = 1u;
    bind.resource_start = 1u;
    bind.resource_count = 2u;
    bind.payload_offset = pso_off;
    bind.payload_bytes = pso_sz;
    cmds.push_back(bind);

    NmCommandRecord set_ds{};
    set_ds.opcode = NM_CMD_SET_DEPTH_STENCIL_STATE;
    set_ds.flags = NM_CMD_FLAG_IN_UNSPLITTABLE_PASS;
    set_ds.pass_id = 1u;
    set_ds.payload_offset = ds_off;
    set_ds.payload_bytes = ds_sz;
    cmds.push_back(set_ds);

    for (uint32_t d = 0u; d < 8u; ++d) {
        NmCommandRecord drw{};
        drw.opcode = NM_CMD_DRAW_PRIMITIVES;
        drw.flags = NM_CMD_FLAG_IN_UNSPLITTABLE_PASS;
        drw.pass_id = 1u;
        drw.inline_args[0] = NM_PRIM_TRIANGLE_LIST;
        drw.inline_args[1] = (3ULL << 32u);
        drw.inline_args[2] = 1ULL;
        cmds.push_back(drw);
    }

    NmCommandRecord ep{};
    ep.opcode = NM_CMD_END_PASS;
    ep.flags = NM_CMD_FLAG_SAFE_SPLIT_POINT;
    ep.pass_id = 1u;
    ep.inline_args[0] = 1u;
    cmds.push_back(ep);

    auto blob = build_batch(as_gen, cmds, ress, pay);

    NmPm4EmitConfig cfg{};
    cfg.max_dwords_per_ib = 65536u;
    cfg.max_bo_refs_per_ib = 256u;
    cfg.max_relocs_per_ib = 1024u;
    cfg.max_segments = 128u;
    cfg.chip_id = 0x06090000u;
    cfg.flags = NM_PM4_EMIT_FLAG_NO_RELOC_TABLES;
    cfg.lrz_scratch_va = 0x00000001B0000000ULL;
    cfg.lrz_scratch_bytes = NM_PM4_LRZ_MAX_SLOTS * 512u * 1024u;
    cfg.lrz_tracker = &tracker;
    cfg.vsc_bo_va = 0x00000001C0000000ULL;
    cfg.vsc_bo_bytes = 4u * 1024u * 1024u;

    nm_pm4_a740_reset_pass_emit_stats();
    NmPm4SegmentedResult res{};
    assert(nm_pm4_a740_emit_batch(blob.data(), blob.size(), as_gen, &cfg, &res) == NM_EMIT_OK);
    nm_pm4_a740_get_pass_emit_stats(&out_stats);

    std::vector<uint32_t> lrz_vals;
    for (const auto &rw : scan_reg_writes_words(res.words, res.word_count)) {
        if (rw.reg == kRegGrasLrzCntl) {
            lrz_vals.push_back(rw.val);
        }
    }
    nm_pm4_a740_result_free(&res);
    return lrz_vals;
}

static NmPm4LrzTracker make_tracker() {
    NmPm4LrzTracker t{};
    t.slot_bytes = 512u * 1024u;
    for (uint32_t si = 0u; si < NM_PM4_LRZ_MAX_SLOTS; ++si) {
        t.slots[si].lrz_buf_va = 0x00000001B0000000ULL + static_cast<uint64_t>(si) * 512ULL * 1024ULL;
    }
    return t;
}

static bool contains_val(const std::vector<uint32_t> &v, uint32_t needle) {
    for (uint32_t x : v) {
        if (x == needle) return true;
    }
    return false;
}

static void test_gmem_full_batch_lrz() {
    // 1. Fresh single-tile GMEM: clear 1.0f + LESS -> must emit 0x0b5b during draws
    {
        auto tr = make_tracker();
        NmPm4PassEmitStats st{};
        auto vals = emit_gmem_single_tile_lrz(tr, kClearOne, NM_COMPARE_LESS, false, st);
        assert(st.gmem_emitted == 1u && st.sysmem_emitted == 0u);
        assert(contains_val(vals, 0x00000b5bu));

        // 4. Cross-pass GMEM reuse (LOAD) matching direction -> preserves saved clear_depth_bits & emits 0x0b5b
        NmPm4PassEmitStats st_reuse{};
        auto vals_reuse = emit_gmem_single_tile_lrz(tr, 0u, NM_COMPARE_LESS, true, st_reuse);
        assert(st_reuse.gmem_emitted == 1u && st_reuse.sysmem_emitted == 0u);
        assert(contains_val(vals_reuse, 0x00000b5bu));

        // 5. Cross-pass GMEM reuse (LOAD) reversing direction (LESS -> GREATER) -> LRZ disabled & slot invalidated
        NmPm4PassEmitStats st_reuse_bad{};
        auto vals_reuse_bad = emit_gmem_single_tile_lrz(tr, 0u, NM_COMPARE_GREATER, true, st_reuse_bad);
        assert(st_reuse_bad.gmem_emitted == 1u && st_reuse_bad.sysmem_emitted == 0u);
        for (uint32_t x : vals_reuse_bad) {
            assert((x & kLrzBitEnable) == 0u);
        }
        for (uint32_t si = 0u; si < NM_PM4_LRZ_MAX_SLOTS; ++si) {
            assert(tr.slots[si].valid == 0u);
        }
    }

    // 2. Fresh single-tile GMEM: clear 0.0f + GREATER -> must emit 0x239f during draws
    {
        auto tr = make_tracker();
        NmPm4PassEmitStats st{};
        auto vals = emit_gmem_single_tile_lrz(tr, kClearZero, NM_COMPARE_GREATER, false, st);
        assert(st.gmem_emitted == 1u && st.sysmem_emitted == 0u);
        assert(contains_val(vals, 0x0000239fu));
    }

    // 3. Fresh single-tile GMEM: clear 1.0f + GREATER (mismatch) -> draws disable LRZ & invalidate tracker slot
    {
        auto tr = make_tracker();
        NmPm4PassEmitStats st{};
        auto vals = emit_gmem_single_tile_lrz(tr, kClearOne, NM_COMPARE_GREATER, false, st);
        assert(st.gmem_emitted == 1u && st.sysmem_emitted == 0u);
        assert(!contains_val(vals, 0x0000239fu));
        assert(!contains_val(vals, 0x00000b5bu));
        // Tracker slot must not remain valid after a mismatched non-reuse depth-writing pass.
        for (uint32_t si = 0u; si < NM_PM4_LRZ_MAX_SLOTS; ++si) {
            assert(tr.slots[si].valid == 0u);
        }
    }

    std::printf("PASS test_gmem_full_batch_lrz (GMEM clear 1+LESS=0xb5b, 0+GREATER=0x239f, mismatch, reuse)\n");
}

// A690 LPAC, based on NativeMetal's pm4_a740_test.cpp indirect dispatch fixture.
// Exercise explicit Metal bindings, inline direct/indirect VAs and segment restore.
static void test_compute_bindless(uint32_t blocks, bool split) {
    const std::vector<NmResourceDescriptor> resources = {
        make_res(1, NM_RES_SHADER_BINARY, 0x20000000, blocks * 128u, 1),
        make_res(2, NM_RES_BUFFER, 0x20010000, 4096, 1),
    };
    NmCommandRecord pipe{};
    pipe.opcode = NM_CMD_BIND_COMPUTE_PIPELINE;
    pipe.flags = NM_CMD_FLAG_SAFE_SPLIT_POINT;
    pipe.resource_count = 1;
    pipe.inline_args[0] = resources[0].gpu_addr.va;
    pipe.inline_args[1] = 4;
    pipe.inline_args[2] = 4;
    pipe.inline_args[3] = 2;
    pipe.inline_args[4] = 1;
    NmCommandRecord bind{};
    bind.opcode = NM_CMD_SET_COMPUTE_BINDLESS;
    bind.flags = NM_CMD_FLAG_SAFE_SPLIT_POINT;
    bind.inline_args[1] = 0x20020040u;
    NmCommandRecord direct{};
    direct.opcode = NM_CMD_DISPATCH_COMPUTE;
    direct.flags = NM_CMD_FLAG_SAFE_SPLIT_POINT;
    direct.inline_args[0] = 1ull | (1ull << 32);
    direct.inline_args[1] = 1;
    direct.inline_args[2] = 8ull | (8ull << 32);
    direct.inline_args[3] = 1;
    direct.inline_args[4] = 0x20030040u;
    NmCommandRecord indirect{};
    indirect.opcode = NM_CMD_DISPATCH_COMPUTE_INDIRECT;
    indirect.flags = NM_CMD_FLAG_SAFE_SPLIT_POINT;
    indirect.resource_start = 1;
    indirect.resource_count = 1;
    indirect.inline_args[0] = resources[1].gpu_addr.va;
    indirect.inline_args[1] = direct.inline_args[2];
    indirect.inline_args[2] = 1ull | (0xFCull << 32);
    indirect.inline_args[3] = 0x20040040u;

    std::vector<NmCommandRecord> cmds{pipe, bind};
    const unsigned pairs = split ? 16 : 1;
    for (unsigned i = 0; i < pairs; ++i) {
        cmds.push_back(direct);
        cmds.push_back(indirect);
    }
    auto blob = build_batch(1, cmds, resources, {});
    NmPm4EmitConfig cfg{};
    cfg.flags = NM_PM4_EMIT_FLAG_NO_RELOC_TABLES;
    cfg.chip_id = 0x06090000u;
    cfg.max_dwords_per_ib = split ? 640 : 4096;
    NmPm4SegmentedResult out{};
    assert(nm_pm4_a740_emit_batch(blob.data(), blob.size(), 1, &cfg, &out) == NM_EMIT_OK);
    assert((out.segment_count > 1) == split);
    const auto writes = scan_reg_writes_words(out.words, out.word_count);
    unsigned bases = 0, updates = 0, invalidations = 0, lpac = 0, wg = 0, wa = 0;
    for (const auto &w : writes) {
        if (w.reg == 0xa9e8) ++bases; // SP_CS_BINDLESS_BASE[0]
        if (w.reg == 0xbb08 && w.val == 0x3e00) { // SP_UPDATE_CNTL.cs_bindless
            ++updates;
            assert(updates == bases);
            assert(invalidations + 1 == updates);
        }
        if (w.reg == 0xa9c0) {
            assert(w.val == 1);
            ++invalidations;
            assert(invalidations == updates);
        }
        if (w.reg == 0xb9d0 && w.val == 1) ++lpac;
        if (w.reg == 0xb997 && w.val == 0xfcfcfcfc) ++wg;
        if (w.reg == 0xab05 && w.val == blocks) ++wa;
    }
    assert(bases == 2 * pairs + out.segment_count);
    assert(invalidations == bases);
    assert(lpac == out.segment_count && wg == lpac);
    assert(wa == (blocks > 127 ? 2 * pairs : 0));
    std::printf("PASS compute blocks=%u segments=%u updates=%u invalidations=%u wa=%u\n",
                blocks, unsigned(out.segment_count), updates, invalidations, wa);
    nm_pm4_a740_result_free(&out);
}

} // namespace

int main() {
    test_fc_cap_512_boundary();
    test_clear_depth_direction_guard();
    test_gmem_full_batch_lrz();
    test_compute_bindless(127, false);
    test_compute_bindless(128, false);
    test_compute_bindless(264, true);
    std::printf("ALL A690 PM4 TESTS PASSED!\n");
    return 0;
}
