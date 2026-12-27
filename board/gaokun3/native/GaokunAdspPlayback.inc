// SPDX-License-Identifier: BSD-2-Clause-Patent
// Start endpoint before stream and stop in reverse, as in AudioEngine::graphCmd.
// The DMA binding owns the playback memory for the duration of this callback.
struct WsaRx {
    MacroIo::Reg &io;
    uint32_t offsets[40]{},saved[40]{};
    unsigned n=0;
    bool fault=false;
    void w32(unsigned off,uint32_t v) {
        if (fault) return;
        unsigned j=0;
        for(;j<n && offsets[j]!=off;++j) {}
        if (j==n) {
            if (n>=40 || (saved[n]=io.read(off))==UINT32_MAX) {fault=true;return;}
            offsets[n++]=off;
        }
        io.w32(off,v);
    }
    void upd32(unsigned off,unsigned mask,unsigned v) {
        const auto before=io.read(off);
        if (before==UINT32_MAX) {fault=true;return;}
        w32(off,(before&~mask)|(v&mask));
    }
    bool begin() {
        auto &wsa=*this;
#include "GaokunWsaRx.inc"
        for (unsigned b=0x400;b<=0x480;b+=0x80) {
            if ((io.read(b)&0x3f)!=0x34 || (io.read(b+0x14)&255)!=SpeakerLevel::rxValue) return false;
        }
        return !fault;
    }
    bool mute(bool on) {
        bool ok=true;
        for (unsigned b=0x400;b<=0x480;b+=0x80) {
            const unsigned v=io.read(b);
            if (v==UINT32_MAX) {ok=false;continue;}
            io.w32(b,on ? (v|16) : (v&~16u));
            if ((io.read(b)&0x3f)!=(on?0x34:0x24)) ok=false;
        }
        return ok;
    }
    bool restore() {
        bool ok=true;
        while (n) {
            --n;
            io.w32(offsets[n],saved[n]);
            if ((io.read(offsets[n])&255)!=(saved[n]&255)) ok=false;
        }
        return ok;
    }
};

unsigned streamSteps=0,streamAt=0;
uint32_t streamStatus=0;
static int playCommand(PlaybackGraph &graph,unsigned &steps,uint32_t op,uint32_t sg,unsigned step) {
    uint8_t packet[96]{};
    const uint32_t token=++gState.token;
    const auto bytes=ar_graph_command(packet,sizeof(packet),kGraphPort,token,op,sg);
    bool sent=false;
    uint32_t status=UINT32_MAX;
    int rc=graphRequest(packet,bytes,{token,AR_APM_IID,op},status,sent);
    if (rc || !sent || status) {
        if (!streamAt) {streamAt=step;streamStatus=status;}
        if (sent && status==UINT32_MAX) graph.pending=step+7;
        return -EIO;
    }
    steps|=1u<<(step-1);
    return 0;
}
static Swr *wire=nullptr;
static WsaRx *route=nullptr;

template<class Pump> static int deliverPeriods(uint8_t *cpu,Pump capture) {
    const bool duplex=sourceMode==26;
    bool drained=!duplex;
    const bool live=sourceMode==14 || duplex, audible=sourceMode==12 || live;
    unsigned limit=live ? UINT32_MAX : (audible ? 88u : 16u);
    uint64_t next=0,until=timeUs()+500000;
    peak=periods=sound=under=0;
    bool powered=false;
    unsigned silence=0;
    SpeakerLevel level{};
    amp={};
    auto run=[&]() -> int {
        while (pcm.done<limit || !drained) {
            if (serviceSlave() || !gAudioCh || !gAudioCh->up || qcom_glink_poll(&gGlink)<0 ||
                gGlink.broken || pcm.failed) return -EIO;
            if (periods!=pcm.done) {
                periods=pcm.done;
                until=timeUs()+250000;
            }
            if (live && limit==UINT32_MAX && (!requested(want) || requested(micWant)!=duplex))
                limit=pcm.sent+6;
            if (duplex && !drained) {
                const int err=capture(limit!=UINT32_MAX,drained);
                if (err) return err;
            }
            if (audible && !powered && pcm.done>=4 && (!live || limit==UINT32_MAX)) {
                if (!wire || !route || !wire->waitWrDone() || spk.checked!=3 ||
                    !amp.enable(*wire,spk.dev,timeUs,reinterpret_cast<volatile uint32_t *>(cpu)))
                    return -82;
                // Both paths are muted while the PA settles. DMA is still zero.
                IOSleep(20);
                if (!route->mute(false)) return -83;
                powered=true;
                if (live) {
                    next=(framesNow()+479)/480;
                    __atomic_or_fetch(&ctl->state,ShengAudioOutputRunning,__ATOMIC_RELEASE);
                }
            }
            if (powered && pcm.done>=32 && !(pcm.done%32)) {
                for(unsigned i=0;i<2;++i) {
                    if (!amp.check(*wire,spk.dev[i],0x3414,255,0) ||
                        !amp.check(*wire,spk.dev[i],0x3410,1,1)) return -84;
                }
            }
            while (pcm.sent<limit && pcm.count<PcmQueue::depth) {
                const auto token=++gState.token;
                uint8_t pkt[96]{};
                uint32_t size=pcm.packet(pkt,sizeof(pkt),token);
                if (!size) return -EIO;
                auto *dst=reinterpret_cast<int16_t *>(cpu+pcm.slot()*PcmQueue::stride);
                bzero(dst,PcmQueue::bytes);
                if (powered && !live) {
                    for (unsigned i=0;i<480;++i) {
                        dst[i*2]=tone(pcm.sent,i,0);
                        dst[i*2+1]=tone(pcm.sent,i,1);
                    }
                } else if (live && powered && limit==UINT32_MAX) {
                    mixPeriod(next++,dst,level);
                }
                uint32_t maxSample=0;
                for (unsigned i=0;i<960;++i) {
                    const int v=dst[i];
                    const auto a=uint32_t(v<0?-v:v);
                    if (a>maxSample) maxSample=a;
                }
                if (maxSample>(live?SpeakerLevel::limit:1024u)) return -85;
                if (maxSample>peak) peak=maxSample;
                if (maxSample) {++sound;silence=0;} else ++silence;
                __asm__ volatile("dsb sy":::"memory");
                int rc=qcom_glink_send(&gGlink,gAudioCh,pkt,size);
                if (rc!=QcomGlinkOk) return -EIO;
                pcm.accepted(token);
                if (live && powered && silence>100 && limit==UINT32_MAX) limit=pcm.sent+4;
            }
            if (live && ctl) ctl->out_frames=uint64_t(pcm.done)*480;
            if (timeUs()>=until) return -ETIMEDOUT;
            if (pcm.done<limit || !drained) (void)waitMs(3);
        }
        return 0;
    };
    int rc=run();
    if (audible) {
        const bool muted=route && route->mute(true);
        const bool off=wire && amp.stop(*wire,spk.dev);
        if (live) __atomic_and_fetch(&ctl->state,~uint32_t(ShengAudioOutputRunning),__ATOMIC_RELEASE);
        if (!muted || !off || rc) {
            if (activePins) activePins->reset(true);
            speakerFault=true;
            if (!rc) rc=-86;
        }
    }
    return rc;
}
// Gaokun3 R35 graphCmd / capGraphCmd. Both streams must stop before
// their endpoints. Do not issue another command past a lost acknowledgement.
template<class Work>
static int runPcmGraph(uint32_t device,uint32_t stream,Work work,
                       PlaybackGraph &graph=gGraph,unsigned &steps=streamSteps) {
    auto call=[&](uint32_t op,uint32_t sg,unsigned n) {return playCommand(graph,steps,op,sg,n);};
    int err=call(AR_OP_GRAPH_PREPARE,device,1);
    if (!err) err=call(AR_OP_GRAPH_PREPARE,stream,2);
    if (!err) err=call(AR_OP_GRAPH_START,device,3);
    if (!err) err=call(AR_OP_GRAPH_START,stream,4);
    if (!err) err=work();
    if ((steps&8) && !graph.pending && call(AR_OP_GRAPH_STOP,stream,5)) err=-EIO;
    if ((steps&4) && !graph.pending && call(AR_OP_GRAPH_STOP,device,6)) err=-EIO;
    return err;
}
static int startPcm(AudioMapResult &r,void *cpu) {
    return withAudioMap<AudioDma>(r,gState.token,gGraphReply,exchange<GraphReply>,[&](uint32_t handle) {
        pcm={};pcm.base=AudioDma::address;pcm.handle=handle;
        const int rc=gGraph.withStream(gState.token,graphRequest,[&]() {
            int err=runPcmGraph(AR_SG_SPEAKER,AR_SG_PLAY,[&]{
                return deliverPeriods(static_cast<uint8_t *>(cpu),[](bool,bool &){return 0;});
            });
            if (pcm.count || pcm.failed) err=-EIO;
            return err;
        });
        if (pcm.count || gGraph.uncertain()) r.pending=true;
        pcm.handle=0;
        return rc;
    });
}
static int startDuplex(AudioMapResult &,void *);
static int runPlayback(Swr &s,MacroIo &io) {
    const auto ready=spk.configure(s);
    if (ready) return ready;
    WsaRx rx{io.wsa};
    streamSteps=streamAt=streamStatus=0;
    int rc=-80;
    if (rx.begin()) {
        audioMap={};
        wire=&s;route=&rx;
        rc=sourceMode==26 ? withPcmDma(audioRoute,audioMap,startDuplex,AudioAccess::Duplex) :
                            probePlaybackDma(audioRoute,audioMap,startPcm);
        wire=nullptr;route=nullptr;
    }
    if (!rx.restore()) {speakerFault=true;return -81;}
    return rc;
}
