// SPDX-License-Identifier: BSD-2-Clause-Patent
// An independent CoreAudio input connection, with its own read-only control
// and sample mappings. The client cannot write positions or DMA addresses.
constexpr unsigned micBytes=kRingFrames*sizeof(int16_t);
IOBufferMemoryDescriptor *micControlPage=nullptr,*micSamplePages=nullptr;
ShengAudioControl *micControl=nullptr;
int16_t *micRing=nullptr;
uint32_t micReady=0,micOpens=0,micStops=0;
uint64_t micCursor=0;

int64_t micLag=0;

static int publishMic() {
    if (__atomic_load_n(&micReady,__ATOMIC_ACQUIRE) || !ctl || !anchor) return -EBUSY;
    const IOOptionBits opts=IOOptionBits(kIODirectionInOut)|kIOMemoryKernelUserShared;
    auto *cm=IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,opts,16384,16384);
    auto *sm=IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,opts,micBytes,16384);
    const bool c=cm && cm->getBytesNoCopy() && cm->prepare()==kIOReturnSuccess;
    const bool s=sm && sm->getBytesNoCopy() && sm->prepare()==kIOReturnSuccess;
    if (!c || !s) {
        if (c) cm->complete();
        if (s) sm->complete();
        OSSafeReleaseNULL(cm);OSSafeReleaseNULL(sm);
        return -ENOMEM;
    }
    bzero(cm->getBytesNoCopy(),16384);
    bzero(sm->getBytesNoCopy(),micBytes);
    micControlPage=cm;micSamplePages=sm;
    micControl=static_cast<ShengAudioControl *>(cm->getBytesNoCopy());
    micRing=static_cast<int16_t *>(sm->getBytesNoCopy());
    micControl->rate=48000;micControl->in_channels=1;
    micControl->period_frames=kPeriodFrames;micControl->ring_frames=kRingFrames;
    uint64_t ticks=0;
    nanoseconds_to_absolutetime(1000000000ULL,&ticks);
    micControl->ticks_per_frame_q32=(ticks<<32)/48000;
    micControl->in_anchor_host=anchor;
    micControl->state=ShengAudioInputReady;
    micControl->version=SHENG_AUDIO_VERSION;
    __atomic_store_n(&micControl->magic,SHENG_AUDIO_MAGIC,__ATOMIC_RELEASE);
    __atomic_store_n(&micReady,1u,__ATOMIC_RELEASE);
    return 0;
}
static void sendMicPeriod(const int16_t *src,unsigned frames) {
    if (!__atomic_load_n(&micWant,__ATOMIC_ACQUIRE)) return;
    // R35 AudioEngine::handleAnswer: follow the hardware rate. A large
    // discontinuity needs silence rather than replay from the previous lap.
    const int64_t now=static_cast<int64_t>(framesNow());
    const int64_t lag=now-static_cast<int64_t>(micCursor+frames);
    if (input.done==7) micLag=lag;
    if (input.done>7 && (lag-micLag>1440 || lag-micLag< -1440)) {
        const int64_t next=now-micLag-frames;
        if (next>0) {
            __atomic_store_n(&micControl->in_written,0ULL,__ATOMIC_RELEASE);
            bzero(micRing,micBytes);
            micCursor=uint64_t(next);
        }
    }
    const unsigned at=micCursor%kRingFrames;
    const unsigned first=frames<kRingFrames-at?frames:kRingFrames-at;
    memcpy(micRing+at,src,first*sizeof(int16_t));
    if (frames>first) memcpy(micRing,src+first,(frames-first)*sizeof(int16_t));
    micCursor+=frames;
    micControl->in_frames+=frames;
    __atomic_store_n(&micControl->in_written,micCursor,__ATOMIC_RELEASE);
    __atomic_or_fetch(&micControl->state,ShengAudioInputRunning,__ATOMIC_RELEASE);
}

struct DuplexStats {
    uint32_t runs=0,reads=0,writes=0,overlap=0,signal=0;
    int result=0;
};
DuplexStats both{};
static int serveInput(bool together) {
    if (micFault || !micControl || audioMap.pending || audioMap.retained ||
        gGraph.uncertain() || gVotes.uncertain()) return -EBUSY;
    mic={};mic.mode=together?26:25;
    bias={};input={};audioMap={};
    streamSteps=streamAt=streamStatus=0;
    ++micOpens;
    int rc=runClocks(mic.mode);
    __atomic_and_fetch(&micControl->state,~uint32_t(ShengAudioInputRunning),__ATOMIC_RELEASE);
    __atomic_store_n(&micControl->in_written,0ULL,__ATOMIC_RELEASE);
    bzero(micRing,micBytes);
    micControl->in_frames=0;
    if (!mic.error) mic.error=rc;
    gState.stage=16;
    ++micStops;
    if (together) {
        ++both.runs;
        both.reads=input.done;both.writes=pcm.done;both.result=rc;
    }
    return rc;
}
