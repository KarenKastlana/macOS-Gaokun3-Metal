// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host-tested capture protocol only. This header is not part of the boot
// path and never grants the DSP write access to the speaker buffer.
#pragma once
#include "GaokunAdspBoard.h"
#include "GaokunAdspGraph.h"

namespace gaokun::adsp_board {
struct MicPeriod {
    static constexpr uint32_t frames=480, bytes=frames*sizeof(int16_t);
    uint64_t address;
    uint32_t handle,token;

    uint32_t request(uint8_t *out,uint32_t capacity) const {
        if (!out || !address || (address&4095) || !handle || !token) return 0;
        return ar_read(out,capacity,kGraphPort,token,address,handle,bytes);
    }

    struct Samples { uint32_t offset, frames; };
    enum class Result { Ignore, Error, Complete };
    Result complete(const uint8_t *msg,uint32_t length,Samples &samples) const {
        samples={};
        GprPacket p{};
        if (!msg || !token || !handle || !address || (address&4095) ||
            gpr_decode(msg,length,&p)!=GprOk || p.size!=length ||
            p.src_domain!=GPR_DOMAIN_ADSP || p.dst_domain!=GPR_DOMAIN_APPS ||
            p.src_port!=AR_IID_REC_SHMEM || p.dst_port!=kGraphPort ||
            p.token!=token) return Result::Ignore;
        ArAnswer a{};
        if (p.opcode==GPR_OP_BASIC_RESULT && ar_parse(msg,length,&a)==ArBasicResult &&
            a.result_opcode==AR_OP_READ && a.status) return Result::Error;
        if (p.opcode!=AR_OP_READ_DONE) return Result::Ignore;
        // Linux audioreach.h, data_cmd_rsp_rd_sh_mem_ep_data_buffer_done_v2.
        // The R35 parser returns zero for offset. On V2 word 5 is the
        // byte offset, followed by the timestamp. No metadata was queued.
        if (p.payload_bytes!=60 || ar_parse(msg,length,&a)!=ArReadDone ||
            a.status || a.handle!=handle || a.address!=address || !a.data_bytes ||
            readLe32(p.payload+40) || readLe32(p.payload+56)) return Result::Error;
        const auto offset=readLe32(p.payload+20);
        if (((offset|a.data_bytes)&1) || offset>=bytes || a.data_bytes>bytes-offset)
            return Result::Error;
        samples={offset,a.data_bytes/2};
        return Result::Complete;
    }
};
} // namespace gaokun::adsp_board
