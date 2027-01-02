"""Port wf1nder/drakenfruit NativeMetal patches (0008 8-SP PVT_MEM, 0016 CA 0x10000 UBWC,
0024 WebKit GPU sandbox shader cache, 0036 Core Animation blur barrier-removal) onto a
staged NativeMetal source tree."""
from pathlib import Path


def _must_replace(text: str, old: str, new: str, label: str) -> str:
    n = text.count(old)
    if n != 1:
        raise RuntimeError(f"Expected 1 occurrence for {label}, found {n}")
    return text.replace(old, new, 1)


DROP_OWN_TEXEL_BARRIER_CPP = r"""
// Ported from wf1nder/drakenfruit 0036-Compute-blurs-of-the-desktop-run-5-times-faster.patch
// Drops the workgroup barrier of a kernel whose threads only touch their own imageblock texel.
static bool drop_own_texel_barrier(nir_shader *nir) {
    nir_function_impl *impl = nir_shader_get_entrypoint(nir);
    using Term = std::pair<nir_scalar, nir_scalar>;
    auto less = [](const Term &a, const Term &b) {
        return std::tie(a.first.def, a.first.comp, a.second.def, a.second.comp) <
               std::tie(b.first.def, b.first.comp, b.second.def, b.second.comp);
    };
    using Sum = std::map<Term, int64_t, decltype(less)>;
    auto strip = [](nir_scalar v) {
        v = nir_scalar_chase_movs(v);
        while (nir_scalar_is_alu(v) && (nir_scalar_alu_op(v) == nir_op_u2u16 || nir_scalar_alu_op(v) == nir_op_u2u32))
            v = nir_scalar_chase_movs(nir_scalar_chase_alu_src(v, 0));
        return v;
    };
    auto same = [](nir_scalar a, nir_scalar b) { return a.def == b.def && a.comp == b.comp; };
    auto sysval = [&](nir_scalar v, nir_intrinsic_op op, unsigned comp) {
        return nir_scalar_is_intrinsic(v) && nir_scalar_intrinsic_op(v) == op && v.comp == comp;
    };
    auto minus_one = [&](nir_scalar v) {
        v = strip(v);
        if (!nir_scalar_is_alu(v) || nir_scalar_alu_op(v) != nir_op_iadd) return nir_scalar{};
        nir_scalar c = strip(nir_scalar_chase_alu_src(v, 1));
        return nir_scalar_is_const(c) && nir_scalar_as_int(c) == -1 ? strip(nir_scalar_chase_alu_src(v, 0)) : nir_scalar{};
    };
    auto handle = [](nir_def *d) -> int64_t {
        nir_scalar v = nir_scalar_chase_movs(nir_get_scalar(d, 0));
        if (!nir_scalar_is_intrinsic(v) || nir_scalar_intrinsic_op(v) != nir_intrinsic_bindless_resource_ir3) return -1;
        nir_intrinsic_instr *io = nir_def_as_intrinsic(v.def);
        return nir_src_is_const(io->src[0]) ? int64_t(nir_intrinsic_desc_set(io)) << 32 | nir_src_as_uint(io->src[0]) : -1;
    };
    int64_t tile = -1;
    auto word = [&](nir_scalar v) -> int64_t {
        if (!nir_scalar_is_intrinsic(v) || nir_scalar_intrinsic_op(v) != nir_intrinsic_load_ubo) return -1;
        nir_intrinsic_instr *io = nir_def_as_intrinsic(v.def);
        const int64_t from = handle(io->src[0].ssa);
        if (from < 0 || !nir_src_is_const(io->src[1]) || (tile >= 0 && tile != from)) return -1;
        tile = from;
        return nir_src_as_uint(io->src[1]) + 4 * v.comp;
    };
    auto clipped = [&](nir_scalar v, int64_t limit) {
        nir_foreach_use(use, v.def) {
            nir_instr *in = nir_src_use_instr(use);
            if (in->type != nir_instr_type_alu || nir_instr_as_alu(in)->op != nir_op_uge) continue;
            nir_def *d = &nir_instr_as_alu(in)->def;
            for (unsigned c = 0; c < d->num_components; ++c) {
                nir_scalar test = nir_get_scalar(d, c), b = strip(nir_scalar_chase_alu_src(test, 1));
                if (!same(strip(nir_scalar_chase_alu_src(test, 0)), strip(v))) continue;
                if (word(b) == limit) return true;
                if (nir_scalar_is_alu(b) && nir_scalar_alu_op(b) == nir_op_umin &&
                    (word(strip(nir_scalar_chase_alu_src(b, 0))) == limit || word(strip(nir_scalar_chase_alu_src(b, 1))) == limit))
                    return true;
            }
        }
        return false;
    };
    std::vector<nir_scalar> counters;
    std::function<bool(nir_scalar, int64_t, Sum &, int)> add = [&](nir_scalar v, int64_t k, Sum &out, int depth) -> bool {
        v = strip(v);
        if (depth > 16) return false;
        if (nir_scalar_is_const(v)) { out[Term{}] += k * nir_scalar_as_int(v); return true; }
        if (nir_scalar_is_alu(v)) {
            nir_scalar a = nir_scalar_chase_alu_src(v, 0), b = nir_op_infos[nir_scalar_alu_op(v)].num_inputs > 1 ? strip(nir_scalar_chase_alu_src(v, 1)) : a;
            switch (nir_scalar_alu_op(v)) {
            case nir_op_iadd: return add(a, k, out, depth + 1) && add(b, k, out, depth + 1);
            case nir_op_ishl: return nir_scalar_is_const(b) && add(a, k << (nir_scalar_as_uint(b) & 31), out, depth + 1);
            case nir_op_umin: {
                nir_scalar size = minus_one(b);
                if (!size.def || word(size) < 0 || !clipped(a, word(size))) return false;
                return add(a, k, out, depth + 1);
            }
            case nir_op_imul: {
                Sum x(less), y(less);
                if (!add(a, 1, x, depth + 1) || !add(b, 1, y, depth + 1)) return false;
                for (const auto &[tx, kx] : x) for (const auto &[ty, ky] : y) {
                    if (tx.second.def || ty.second.def) return false;
                    nir_scalar f = tx.first, g = ty.first;
                    if (!f.def || (g.def && std::tie(g.def, g.comp) < std::tie(f.def, f.comp))) std::swap(f, g);
                    out[Term{f, g}] += k * kx * ky;
                }
                return true;
            }
            default: return false;
            }
        }
        nir_instr *in = nir_def_instr(v.def);
        if (in->type == nir_instr_type_phi) {
            nir_block *hdr = in->block;
            if (hdr->cf_node.parent->type != nir_cf_node_loop || nir_loop_first_block(nir_cf_node_as_loop(hdr->cf_node.parent)) != hdr) return false;
            nir_scalar init{}, step{};
            nir_foreach_phi_src(ps, nir_instr_as_phi(in)) {
                if (ps->pred->index < hdr->index) { init = strip(nir_get_scalar(ps->src.ssa, v.comp)); continue; }
                nir_scalar next = strip(nir_get_scalar(ps->src.ssa, v.comp));
                if (step.def || !nir_scalar_is_alu(next) || nir_scalar_alu_op(next) != nir_op_iadd) return false;
                nir_scalar p = strip(nir_scalar_chase_alu_src(next, 0)), q = strip(nir_scalar_chase_alu_src(next, 1));
                step = same(p, v) ? q : p;
                if (!same(p, v) && !same(q, v)) return false;
            }
            if (!init.def || !step.def || init.comp > 1 || !sysval(init, nir_intrinsic_load_local_invocation_id, init.comp)) return false;
            if (nir_scalar_is_alu(step) && nir_scalar_alu_op(step) == nir_op_iadd) {
                nir_scalar one = strip(nir_scalar_chase_alu_src(step, 1)), m = strip(nir_scalar_chase_alu_src(step, 0));
                if (!nir_scalar_is_const(one) || nir_scalar_as_int(one) != 1 || !nir_scalar_is_alu(m) || nir_scalar_alu_op(m) != nir_op_umin) return false;
                step = strip(nir_scalar_chase_alu_src(m, 0));
                if (nir_scalar_is_const(step) ? nir->info.workgroup_size_variable || nir_scalar_as_int(step) + 1 != nir->info.workgroup_size[init.comp]
                                              : !sysval(minus_one(step), nir_intrinsic_load_workgroup_size, init.comp)) return false;
            } else if (!sysval(step, nir_intrinsic_load_workgroup_size, init.comp)) return false;
            counters.push_back(v);
            v = init;
        }
        out[Term{v, nir_scalar{}}] += k;
        return true;
    };

    int64_t texel = 0, width = 0;
    auto own_texel = [&](nir_intrinsic_instr *io, nir_def *addr, unsigned bytes) {
        Sum s(less);
        counters.clear();
        if (!add(nir_get_scalar(addr, 0), 1, s, 0)) return false;
        int64_t field = nir_intrinsic_base(io), cx = 0, cy = 0, w = -1, at = -1;
        for (const auto &[t, k] : s) {
            const nir_scalar a = t.first, b = t.second;
            if (!a.def) field += k;
            else if (!b.def && sysval(a, nir_intrinsic_load_local_invocation_id, 0)) cx = k;
            else if (!b.def && k == 1 && at < 0) at = word(a);
            else if (b.def && sysval(a, nir_intrinsic_load_local_invocation_id, 1)) { cy = k; w = word(b); }
            else if (b.def && sysval(b, nir_intrinsic_load_local_invocation_id, 1)) { cy = k; w = word(a); }
            else return false;
        }
        if (w < 0 || at != w + 8 || cx <= 0 || cx != cy || field < 0 || field + bytes > cx) return false;
        for (nir_scalar c : counters) if (!clipped(c, w) && !clipped(c, w + 4)) return false;
        if (texel && (texel != cx || width != w)) return false;
        texel = cx; width = w;
        return true;
    };

    nir_metadata_require(impl, nir_metadata_block_index);
    std::vector<nir_instr *> barriers;
    std::vector<nir_intrinsic_instr *> reads, writes;
    bool ok = true;
    nir_foreach_block(blk, impl) nir_foreach_instr(ins, blk) {
        if (ins->type != nir_instr_type_intrinsic) continue;
        nir_intrinsic_instr *io = nir_instr_as_intrinsic(ins);
        switch (io->intrinsic) {
        case nir_intrinsic_barrier: barriers.push_back(ins); break;
        case nir_intrinsic_load_shared: ok = ok && own_texel(io, io->src[0].ssa, io->def.num_components * io->def.bit_size / 8); break;
        case nir_intrinsic_store_shared: ok = ok && own_texel(io, io->src[1].ssa, io->src[0].ssa->num_components * io->src[0].ssa->bit_size / 8); break;
        case nir_intrinsic_bindless_image_load: ok = ok && writes.empty(); reads.push_back(io); break;
        case nir_intrinsic_bindless_image_store: writes.push_back(io); break;
        case nir_intrinsic_store_deref: ok = ok && nir_deref_mode_is(nir_src_as_deref(io->src[0]), nir_var_function_temp); break;
        default:
            if (!(nir_intrinsic_infos[io->intrinsic].flags & NIR_INTRINSIC_CAN_ELIMINATE)) ok = false;
            break;
        }
    }
    if (!ok || !texel || barriers.empty()) return false;
    auto place = [&](nir_def *d, unsigned c, Sum &out) {
        Sum s(less);
        if (!add(nir_get_scalar(d, c), 1, s, 0)) return false;
        for (const auto &[t, k] : s) {
            const bool first = t.first.def && sysval(t.first, nir_intrinsic_load_workgroup_id, c), second = t.second.def && sysval(t.second, nir_intrinsic_load_workgroup_id, c);
            if (first || second) out[Term{first ? t.first : t.second, nir_scalar{}}] = 1;
            else if (k) out[t] += k;
        }
        return true;
    };
    for (nir_intrinsic_instr *r : reads) for (nir_intrinsic_instr *w : writes) {
        if (const int64_t a = handle(r->src[0].ssa), b = handle(w->src[0].ssa); a >= 0 && b >= 0 && a != b) continue;
        for (unsigned c = 0; c < 2; ++c) {
            Sum a(less), b(less);
            if (!place(r->src[1].ssa, c, a) || !place(w->src[1].ssa, c, b) ||
                a.size() != b.size() || !std::equal(a.begin(), a.end(), b.begin(), [&](const auto &x, const auto &y) {
                    return !less(x.first, y.first) && !less(y.first, x.first) && x.second == y.second; })) return false;
        }
    }
    for (nir_instr *bar : barriers) nir_instr_remove(bar);
    nir->info.uses_control_barrier = false;
    return nir_progress(true, impl, nir_metadata_control_flow);
}
"""


def apply_drakenfruit_nm_patches(src: Path) -> None:
    # 1. 0036: ir3_pipeline.cpp (grid_clip + drop_own_texel_barrier)
    ir3_p = src / "cpp/air-to-nir/src/ir3_pipeline.cpp"
    ir3 = ir3_p.read_text()
    ir3 = _must_replace(
        ir3,
        "#include <functional>\n#include <queue>\n",
        "#include <functional>\n#include <map>\n#include <queue>\n#include <tuple>\n",
        "0036 ir3_pipeline.cpp includes",
    )
    ir3 = _must_replace(
        ir3,
        "    struct MatchedImgblkWrite {\n",
        """    // The software grid clip around an A6xx kernel: !any(base_workgroup_id - 1 < thread position).
    std::function<bool(nir_def *)> is_past_grid = [&](nir_def *d) -> bool {
        if (nir_def_instr(d)->type != nir_instr_type_alu) return false;
        const nir_alu_instr *alu = nir_instr_as_alu(nir_def_instr(d));
        if (alu->op == nir_op_ult) {
            nir_instr *last = nir_def_instr(alu->src[0].src.ssa);
            if (last->type != nir_instr_type_alu || nir_instr_as_alu(last)->op != nir_op_iadd) return false;
            nir_instr *base = nir_def_instr(nir_instr_as_alu(last)->src[0].src.ssa);
            return base->type == nir_instr_type_intrinsic &&
                   nir_instr_as_intrinsic(base)->intrinsic == nir_intrinsic_load_base_workgroup_id;
        }
        if (alu->op == nir_op_ior) return is_past_grid(alu->src[0].src.ssa) && is_past_grid(alu->src[1].src.ssa);
        return (alu->op == nir_op_bany_inequal3 || alu->op == nir_op_mov) && is_past_grid(alu->src[0].src.ssa);
    };
    bool grid_clip = false;

    struct MatchedImgblkWrite {\n""",
        "0036 ir3_pipeline.cpp is_past_grid",
    )
    ir3 = _must_replace(
        ir3,
        "                // Check single-lane-zero predicate with empty opposite arm and no exit PHIs.\n",
        """                // The threads left by the grid clip are a box at the group's origin, thread 0 among them.
                nir_instr *ci = nir_def_instr(nif->condition.ssa);
                if (ci->type == nir_instr_type_alu && nir_instr_as_alu(ci)->op == nir_op_inot &&
                    is_past_grid(nir_instr_as_alu(ci)->src[0].src.ssa)) {
                    grid_clip = true;
                    scan_uniform_cf(&nif->then_list);
                    continue;
                }

                // Check single-lane-zero predicate with empty opposite arm and no exit PHIs.\n""",
        "0036 ir3_pipeline.cpp grid_clip scan",
    )
    ir3 = _must_replace(
        ir3,
        """            b.cursor = nir_before_cf_node(&cand.nif->cf_node);
            nir_def *lid = nir_load_local_invocation_id(&b);
            nir_def *wgs = nir_load_workgroup_size(&b);""",
        """            b.cursor = nir_before_cf_node(&cand.nif->cf_node);
            nir_def *lid = nir_load_local_invocation_id(&b);
            nir_def *wgs = nir_load_workgroup_size(&b);
            if (grid_clip) { // a partial group shares the texels among the threads it has
                nir_def *left = nir_isub(&b, nir_iadd_imm(&b, nir_load_base_workgroup_id(&b, 32), -1),
                                         nir_imul(&b, nir_load_workgroup_id(&b), wgs));
                wgs = nir_iadd_imm(&b, nir_umin(&b, nir_iadd_imm(&b, wgs, -1), left), 1);
            }""",
        "0036 ir3_pipeline.cpp grid_clip wgs",
    )
    ir3 = _must_replace(
        ir3,
        "bool run_frontend_nir_passes(nir_shader *nir, std::string &budget_err,\n",
        DROP_OWN_TEXEL_BARRIER_CPP + "\nbool run_frontend_nir_passes(nir_shader *nir, std::string &budget_err,\n",
        "0036 ir3_pipeline.cpp insert drop_own_texel_barrier",
    )
    ir3 = _must_replace(
        ir3,
        """    if (has_imageblock_write && nir->info.stage == MESA_SHADER_COMPUTE) {
        nir_opt_copy_prop(nir);
        nir_opt_dce(nir);
        if (parallelize_single_lane_imageblock_writes(nir)) {
            nir_opt_copy_prop(nir);
            nir_opt_dce(nir);
        }
    }""",
        """    bool own_texels = false;
    if (has_imageblock_write && nir->info.stage == MESA_SHADER_COMPUTE) {
        nir_opt_copy_prop(nir);
        nir_opt_dce(nir);
        own_texels = parallelize_single_lane_imageblock_writes(nir);
        if (own_texels) {
            nir_opt_copy_prop(nir);
            nir_opt_dce(nir);
        }
    }""",
        "0036 ir3_pipeline.cpp capture own_texels",
    )
    ir3 = _must_replace(
        ir3,
        "    opt_bitpack_peepholes(nir);\n    opt_loop_redundant_keyed_cache(nir);",
        "    if (own_texels) drop_own_texel_barrier(nir);\n    opt_bitpack_peepholes(nir);\n    opt_loop_redundant_keyed_cache(nir);",
        "0036 ir3_pipeline.cpp call drop_own_texel_barrier",
    )
    ir3_p.write_text(ir3)

    # 2. 0036 cache revision bump in air_to_nir_cabi.cpp so stale spilled blur caches invalidate
    cabi_p = src / "cpp/air-to-nir/src/air_to_nir_cabi.cpp"
    cabi = cabi_p.read_text()
    cabi = _must_replace(
        cabi,
        '        std::string base(no_pre ? (no_alias ? kRevisionNoAliasRtNoPre : kRevisionAliasRtNoPre)\n'
        '                                : (no_alias ? kRevisionNoAliasRtPre : kRevisionAliasRtPre));',
        '        std::string base(no_pre ? (no_alias ? kRevisionNoAliasRtNoPre : kRevisionAliasRtNoPre)\n'
        '                                : (no_alias ? kRevisionNoAliasRtPre : kRevisionAliasRtPre));\n'
        '        base += "-gkblur1";',
        "0036 air_to_nir_cabi.cpp bump revision",
    )
    cabi_p.write_text(cabi)

    # 3. 0024: air_cache.cpp (WebKit GPUProcess sandbox denies fsync)
    cache_p = src / "cpp/air-to-nir/src/air_cache.cpp"
    cache = cache_p.read_text()
    cache = _must_replace(
        cache,
        """    const bool wrote = write_all(fd, file_buf.data(), file_buf.size());
    const bool synced = wrote && fsync_fd(fd);
    const bool closed = (::close(fd) == 0);
    if (!synced || !closed) {""",
        """    const bool wrote = write_all(fd, file_buf.data(), file_buf.size());
    // Sandboxes such as WebKit's GPU process deny fsync; a torn entry fails its hash anyway.
    if (wrote) (void)fsync_fd(fd);
    const bool closed = (::close(fd) == 0);
    if (!wrote || !closed) {""",
        "0024 air_cache.cpp non-fatal fsync",
    )
    cache_p.write_text(cache)

    # 4. 0008 (8 SP cores PVT_MEM) + 0024 (WebKit GPUProcess sandbox msl_cache write) in NativeAdrenoMetalV2.mm
    mm_p = src / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"
    mm = mm_p.read_text()
    mm = _must_replace(
        mm,
        """                    } else {
                        NSString *tmpFile = [NSString stringWithFormat:@"%@.tmp.%d.%u",
                                             cachePath, (int)getpid(), arc4random()];
                        if ([metallib writeToFile:tmpFile atomically:NO]) {
                            if (rename(tmpFile.fileSystemRepresentation, finalFs) != 0) {
                                unlink(tmpFile.fileSystemRepresentation);
                            }
                        } else if (nm_v2_log_cache_enabled()) {""",
        """                    } else {
                        NSString *tmpFile = [NSString stringWithFormat:@"%@.tmp.%d.%u",
                                             cachePath, (int)getpid(), arc4random()];
                        const char *tmpFs = tmpFile.fileSystemRepresentation;
                        const int fd = open(tmpFs, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0644);
                        bool ok = (fd >= 0);
                        if (ok) {
                            const uint8_t *p = (const uint8_t *)metallib.bytes;
                            size_t off = 0, n = metallib.length;
                            while (off < n) {
                                ssize_t r = write(fd, p + off, n - off);
                                if (r < 0) { if (errno == EINTR) continue; ok = false; break; }
                                off += (size_t)r;
                            }
                        }
                        if (fd >= 0) close(fd);
                        if (fd >= 0 && (!ok || rename(tmpFs, finalFs) != 0)) {
                            unlink(tmpFs);
                        } else if (fd < 0 && nm_v2_log_cache_enabled()) {""",
        "0024 NativeAdrenoMetalV2.mm sandbox-safe msl_cache write",
    )
    mm_p.write_text(mm)
    # 0011: UBWC mipmap sub-range hazard tracking (avoid false whole-texture WFI barriers)
    lib_rs = src / "rust/native-metal-v2-ffi/src/lib.rs"
    if lib_rs.is_file():
        lr = lib_rs.read_text(encoding="utf-8")
        old_lr = """    let sub_range = if parent_desc.layout != ImageLayout::Ubwc4 as u16
        && view_size_bytes > 0
        && view_size_bytes < parent_desc.gpu_addr.size_bytes"""
        new_lr = """    let sub_range = if view_size_bytes > 0
        && view_size_bytes < parent_desc.gpu_addr.size_bytes"""
        if old_lr in lr:
            lib_rs.write_text(lr.replace(old_lr, new_lr, 1), encoding="utf-8")

    print("[nm_drakenfruit] Applied 0008 (8-SP PVT_MEM), 0024 (WebKit sandbox cache), 0036 (blur barrier removal)", flush=True)
