// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "../gpu/native/GaokunPresentProof.h"
#include <cassert>
#include <cstdio>
#include <initializer_list>

int main() {
    using gkproof::ScanFence;
    // The last complete surface fits. One page farther would reach
    // another client in the shared VM or the rotation guard in CB0.
    for(bool isolated : {false,true}) {
        const auto end=gkproof::windowEnd(isolated);
        constexpr auto frame=gkproof::bytes;
        assert(end==(isolated ? 0x80000000ULL : 0x60000000ULL));
        assert(gkproof::frameAddress(gkproof::frameBase,frame,end));
        assert(gkproof::frameAddress(end-frame,frame,end));
        assert(!gkproof::frameAddress(end-frame+4096,frame,end));
        assert(!gkproof::frameAddress(gkproof::frameBase-4096,frame,end));
        assert(!gkproof::frameAddress(end-frame-1,frame,end));
        assert(!gkproof::frameAddress(end,frame,end));
        assert(!gkproof::frameAddress(UINT64_MAX-4095,frame,end));
        assert(!gkproof::frameAddress(gkproof::frameBase,UINT64_MAX,end));
        assert(!gkproof::frameAddress(gkproof::frameBase,0,end));
        assert(gkproof::frameAddress(0x70000000,frame,end)==isolated);
    }
    assert(gkproof::exact(gkproof::rgbaHalf,2560,1600,20480,0x70000000,gkproof::bytes));
    assert(!gkproof::exact(gkproof::rgbaHalf,2560,1600,20480,0x80000000,gkproof::bytes));
    ScanFence scan;
    uint64_t time=100;
    auto now=[&] {return time;};
    auto noSleep=[](unsigned) {assert(false);return false;};
    auto complete=[](uint32_t &seen) {seen=43;return true;};
    // A second client, then the switch back to the compositor VM. The
    // rotation must be numbered after both, even on an immediate hit.
    uint32_t producer=41;
    assert(scan.follow(producer,43,now,complete,noSleep));
    assert(producer==43 && !scan.active());

    // A wake may indicate a partial completion or no progress at all.
    uint32_t dma=43;
    unsigned waits=0;
    auto poll=[&](uint32_t &seen) {seen=dma;return true;};
    auto pause=[&](unsigned left) {
        assert(scan.active()==45 && left==ScanFence::budgetUs-100*waits);
        time+=100;
        if(waits++)++dma;
        return true;
    };
    assert(scan.follow(producer,45,now,poll,pause));
    assert(waits==3 && producer==45 && !scan.active());

    // A late submit, shutdown, lost wait channel or timeout must release
    // submitters without changing the captured producer.
    auto expired=[&](unsigned left) {
        assert(scan.active()==46 && left==ScanFence::budgetUs);
        time+=left;
        assert(!scan.remaining(time));
        return true;
    };
    assert(!scan.follow(producer,46,now,poll,expired));
    assert(producer==45 && !scan.active());
    assert(!scan.follow(producer,46,now,poll,[](unsigned) {return false;}));
    assert(producer==45 && !scan.active());
    bool healthy=true;
    auto valid=[&](uint32_t &seen) {seen=dma;return healthy;};
    assert(!scan.follow(producer,46,now,valid,[&](unsigned) {healthy=false;return true;}));
    assert(producer==45 && !scan.active());
    for(uint32_t invalid : {44u,47u}) {
        dma=invalid;
        assert(!scan.follow(producer,46,now,poll,noSleep));
        assert(producer==45 && !scan.active());
    }
    for(uint32_t tail : {0u,44u,45u,UINT32_MAX})
        assert(!scan.follow(producer,tail,now,poll,noSleep));
    dma=46;
    assert(scan.follow(producer,46,now,poll,noSleep));
    assert(producer==46 && !scan.active());
    std::puts("PASS UBWC scan fence");
}
