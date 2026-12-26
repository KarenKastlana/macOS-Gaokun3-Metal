// SPDX-License-Identifier: MIT
// clang++ -std=c++17 tests/gaokun_wc_frame_host.cpp -o /tmp/gk-wc
#include <cassert>
#include "../gpu/native/GaokunCache.h"

namespace {
constexpr uint64_t frame = gkproof::bytes;
constexpr uint64_t handle = 73;
constexpr uint64_t other = 82;
const int vm = 1;
const int foreign = 2;
struct Memory {
    unsigned pins = 3;
    unsigned deviceReferences() const {return pins;}
    uint64_t bytes() const {return frame;}
    bool imported() const {return true;}
    bool readOnly() const {return false;}
    bool quarantined() const {return false;}
    bool writeCombined() const {return false;}
    struct Span {uint64_t offset,physical,bytes;};
    Span span = {0,0x10000000,frame};
    unsigned spanCount() const {return 1;}
    const Span *spans() const {return &span;}
};
struct Mapping {
    Memory *memory;
    uint64_t handle, iova = gkproof::frameBase;
    unsigned jobs = 2, shareability = 2, permissions = 3, mapped_spans = 1, spans = 1;
    bool coherent = false, writeback = false;
};
} // namespace

bool gkcache::rotationReads(const void *owner, uint64_t source) {
    return owner==&vm && source==handle;
}

int main() {
    using namespace gkcache;
    Counters c{}, audit{};
    c.mode=scoped;
    c.wcFrames=2;
    c.flex=1;
    c.liveInputBytes=frame;
    struct Job {bool active,scoped;};
    Job jobs[] = {{true,true},{false,false}};
    assert(!c.idleEnabled() && knownOwners(c,jobs));
    jobs[1].active=true;
    assert(!knownOwners(c,jobs));
    jobs[1].active=false;
    Memory memory;
    Mapping m{&memory,handle};
    unsigned badPage=0;
    auto wc=[&](const Memory *mem) {
        return wcPages(mem,0,0,2,1,[&](uint64_t page){return page==badPage?1u:2u;},audit);
    };
    auto skip=[&](const void *owner,const uint64_t *ref,bool publish=true,bool known=true) {
        return skipFrame(c,m,ref,1,publish,true,wc,known,owner);
    };
    assert(skip(&vm,&handle,true,knownOwners(c,jobs)));
    assert(c.armIdle(true));
    assert(!skip(&vm,&other));
    assert(!skip(&foreign,&handle));
    assert(!skip(nullptr,&handle));
    assert(!skip(&vm,&handle,true,false));
    assert(!skip(&vm,&handle,false));
    m.handle=other;
    assert(!skip(&vm,&other));
    m.handle=handle;
    for (unsigned jobs=1;jobs<=3;++jobs) {
        for (unsigned pins=1;pins<=4;++pins) {
            m.jobs=jobs;
            memory.pins=pins;
            assert(skip(&vm,&handle)==((jobs==1 && pins==2) || (jobs==2 && pins==3)));
        }
    }
    m.jobs=2;
    memory.pins=3;
    for (unsigned i=0;i<frame/16384;++i) {
        badPage=unsigned(memory.span.physical>>14)+i;
        assert(!skip(&vm,&handle));
    }
    badPage=0;
    m.mapped_spans=0;
    assert(!skip(&vm,&handle));
    m.mapped_spans=1;
    m.writeback=true;
    assert(!skip(&vm,&handle));
    m.writeback=false;
    assert(!skipFrame(c,m,&handle,1,true,false,wc,true,&vm));
    assert(c.read(WcRotation)==2 && c.read(WcAttr)==frame/16384);
    m.jobs=0;
    memory.pins=1;
    assert(skip(nullptr,&handle,false));
    assert(c.read(WcRetire)==1);
}
