// SPDX-License-Identifier: BSD-2-Clause-Patent
// No hardware interface. Generate R35 packets and inject replies in memory.
#include "GaokunAdspCapture.h"
#include "GaokunMicInput.h"
#include <cassert>
#include <initializer_list>
#include <cstdio>

using namespace gaokun::adsp_board;

static void graph() {
    uint8_t pkt[GPR_MAX_PACKET]{};
    const ArFormat fmt{48000,16,1};
    unsigned token=0;
    auto check=[&](uint32_t n,uint32_t op) {
        GprPacket p{};
        assert(n && gpr_decode(pkt,n,&p)==GprOk && p.size==n && p.opcode==op);
        assert(p.src_port==kGraphPort && p.dst_port==AR_APM_IID && p.token==token);
        assert(p.src_domain==GPR_DOMAIN_APPS && p.dst_domain==GPR_DOMAIN_ADSP);
    };
    check(ar_open_va_mic_device(pkt,sizeof pkt,kGraphPort,++token),AR_OP_GRAPH_OPEN);
    assert(readLe32(pkt+60)==AR_SG_MIC);
    check(ar_config_va_mic_device(pkt,sizeof pkt,kGraphPort,++token,&fmt,1),AR_OP_SET_CFG);
    assert(readLe32(pkt+40)==AR_IID_MIC_DMA && readLe32(pkt+56)==48000);
    assert(readLe32(pkt+60)==(1U<<16|16u));
    assert(readLe32(pkt+96)==AR_IID_MIC_DMA && readLe32(pkt+100)==0x08001063u);
    assert(readLe32(pkt+112)==AR_LPAIF_VA && readLe32(pkt+116)==AR_CODEC_TX0);
    assert(readLe32(pkt+120)==1);
    check(ar_open_capture_stream(pkt,sizeof pkt,kGraphPort,++token),AR_OP_GRAPH_OPEN);
    assert(readLe32(pkt+60)==AR_SG_REC);
    check(ar_config_capture_stream(pkt,sizeof pkt,kGraphPort,++token,&fmt),AR_OP_SET_CFG);
    check(ar_graph_command(pkt,sizeof pkt,kGraphPort,++token,AR_OP_GRAPH_CLOSE,AR_SG_REC),AR_OP_GRAPH_CLOSE);
    assert(readLe32(pkt+60)==AR_SG_REC);
    check(ar_graph_command(pkt,sizeof pkt,kGraphPort,++token,AR_OP_GRAPH_CLOSE,AR_SG_MIC),AR_OP_GRAPH_CLOSE);
    assert(readLe32(pkt+60)==AR_SG_MIC);
}

// Feed a bounded slice of one synthetic DMA period through the HAL ring.
// The first sample is intentionally outside the returned slice.
static void readback(MicPeriod::Samples s) {
    int16_t data[MicPeriod::frames]{};
    int16_t ring[MicPeriod::frames]{};
    data[0]=32767;
    for (unsigned i=1;i<MicPeriod::frames;++i) data[i]=int16_t(i);
    const uint64_t start=MicPeriod::frames-2;
    for (unsigned i=0;i<s.frames;++i)
        ring[(start+i)%MicPeriod::frames]=data[s.offset/2+i];
    const uint64_t end=start+s.frames;
    float out[MicPeriod::frames]{};
    auto read=[&](uint64_t t,unsigned count) {
        return gk_mic_read_frames(ring,MicPeriod::frames,end,1,t,count,1.0f,out);
    };
    assert(!read(start,s.frames));
    for (unsigned i=0;i<s.frames;++i) assert(out[i]==float(i+1)/32768.0f);
    assert(read(end-1,2) && out[0]==float(s.frames)/32768.0f && out[1]==0);
    // One overwritten frame, an older valid frame and two new ones.
    ring[(start-1)%MicPeriod::frames]=-16384;
    assert(read(start-2,4) && out[0]==0 && out[1]==-0.5f);
    assert(out[2]==1.0f/32768.0f && out[3]==2.0f/32768.0f);
    assert(read(0,3) && !out[0] && !out[1] && !out[2]);
    assert(read(UINT64_MAX,2) && !out[0] && !out[1]);
}

int main() {
    static_assert(SHENG_AUDIO_VERSION==1 && SHENG_AUDIO_IN_CHANNELS==1);
    static_assert(SHENG_AUDIO_RATE==48000 && SHENG_AUDIO_PERIOD_FRAMES==MicPeriod::frames);
    graph();
    // Synthetic address. No device mapping is made.
    const MicPeriod slot{0x110208000ULL,19,7};
    uint8_t msg[96]{};
    const auto n=slot.request(msg,sizeof msg);
    GprPacket req{};
    assert(n==56 && gpr_decode(msg,n,&req)==GprOk && req.opcode==AR_OP_READ);
    assert(req.dst_port==AR_IID_REC_SHMEM && req.token==slot.token);
    assert(readLe32(msg+24)==uint32_t(slot.address) && readLe32(msg+28)==1);
    assert(readLe32(msg+32)==slot.handle && readLe32(msg+36)==960);
    for(unsigned i=40;i<n;++i) assert(!msg[i]);
    assert(!slot.request(msg,n-1));

    GprPacket reply{};
    reply.src_domain=GPR_DOMAIN_ADSP;reply.dst_domain=GPR_DOMAIN_APPS;
    reply.src_port=AR_IID_REC_SHMEM;reply.dst_port=kGraphPort;
    reply.token=slot.token;reply.opcode=AR_OP_READ_DONE;
    uint8_t payload[60]{};
    writeLe32(payload+4,uint32_t(slot.address));
    writeLe32(payload+8,1);
    writeLe32(payload+12,slot.handle);
    writeLe32(payload+16,960);
    writeLe32(payload+24,0x12345678);
    MicPeriod::Samples s{};
    using Result=MicPeriod::Result;
    auto test=[&](Result result,unsigned length=60) {
        s={1,1};
        auto size=gpr_encode(msg,sizeof msg,&reply,payload,length);
        assert(size && slot.complete(msg,size,s)==result);
        if (result!=Result::Complete) assert(!s.offset && !s.frames);
    };
    test(Result::Complete);
    assert(s.frames==480 && !s.offset);
    test(Result::Error,20);
    test(Result::Error,56);
    for (auto field:{&reply.token,&reply.src_domain,&reply.dst_domain,
                     &reply.src_port,&reply.dst_port,&reply.opcode}) {
        ++*field;test(Result::Ignore);--*field;
    }
    for (unsigned off:{0u,4u,8u,12u,16u,20u,40u,56u}) {
        payload[off]^=1;
        test(Result::Error);
        payload[off]^=1;
    }
    writeLe32(payload+20,2);
    test(Result::Error); // 2+960 would overrun the submitted period
    writeLe32(payload+16,958);
    test(Result::Complete);
    assert(s.offset==2 && s.frames==479);
    readback(s);
    writeLe32(payload+16,0xfffffffeu);test(Result::Error);
    writeLe32(payload+16,2);writeLe32(payload+20,0xfffffffeu);test(Result::Error);
    writeLe32(payload+20,958);test(Result::Complete);
    assert(s.frames==1 && s.offset==958);
    reply.opcode=GPR_OP_BASIC_RESULT;
    writeLe32(payload,AR_OP_READ);
    writeLe32(payload+4,1);test(Result::Error,8);
    writeLe32(payload+4,0);test(Result::Ignore,8);
    puts("PASS R35 VA TX0 graph, 960-byte READ, V2 reply validation and mono HAL ring readback");
}
