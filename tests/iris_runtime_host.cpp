// SPDX-License-Identifier: GPL-2.0-only
// Exercise the real worker, ring, shutdown and lease accounting. Only
// XNU/IOKit, the device MMIO and the SMMU itself are simulated.
#include <atomic>
#include <cassert>
#include <cstdio>
#include "GaokunIrisRuntime.cpp"
#include "gaokun_vt_evidence.h"

task_t kernel_task=nullptr;
static unsigned attaches=0;
extern "C" {
volatile uint32_t iris_media_stats[14]={};
volatile uint32_t vt_host_frames_out=0, vt_host_errors=0;
volatile uint32_t vt_host_frames_dropped=0, vt_host_frames_skipped=0, vt_host_error_stage=0, vt_host_dbuf_cancelled=0;
volatile int32_t vt_host_error_value=0;
volatile uint32_t vt_paravirt_stage=0, vt_paravirt_opens=0, vt_paravirt_messages=0;
int vt_paravirt_attach() { ++attaches; vt_paravirt_stage=2; return 0; }
void observeIrisSleep() {}
}

namespace {
using namespace gaokun::video;
alignas(4096) uint8_t bytes[0x400000];
BootReport report{};
gen1::iris_core chip{};
std::atomic<bool> irq{false};
unsigned mapped=0, unmaps=0, reclaimed=0;
bool failMap=false, failUnmap=false;
uint32_t fakeRead(void *,uint32_t) {return 0;}
void fakeWrite(void *,uint32_t reg,uint32_t value) {assert(value==1 && reg==0xa001c);}
void delay(void *,unsigned) {}
bool wait(unsigned ms) {
    assert(ms<=100);
    IOSleep(2);
    return irq.exchange(false);
}
void inject(unsigned count,bool edge) {
    auto *t=reinterpret_cast<qcom_iris_queue_table *>(bytes);
    auto &h=t->q_hdr[QcomIrisMsgQ];
    auto *base=reinterpret_cast<uint32_t *>(bytes+sizeof(*t)+QCOM_IRIS_IFACEQ_QUEUE_SIZE*QcomIrisMsgQ);
    for (unsigned i=0;i<count;++i) {
        auto *data=base+h.write_idx;
        assert(h.write_idx+4<h.q_size);
        data[0]=16;data[1]=HFI_MSG_SYS_SESSION_END;data[2]=0x12345;data[3]=0;
        h.write_idx+=4;
    }
    irq.store(edge);
}
template<class F> void until(F done) {
    const uint64_t end=deadline(4000);
    while (!done()) {
        assert(mach_absolute_time()<end);
        IOLockUnlock(owner.lock);
        IOSleep(5);
        IOLockLock(owner.lock);
    }
}
}
namespace gaokun::video::runtime {
int cycle() {
    qcom_iris_vpu_io io{nullptr,fakeRead,fakeWrite,delay};
    memset(bytes,0,sizeof(bytes));
    chip.io=&io;chip.report=&report;chip.q={bytes,0x25800000};
    chip.waitIrq=wait;
    qcom_iris_queues_init(&chip.q,nullptr);
    const int result=pump(chip);
    assert(reclaim());
    ++reclaimed;
    return result;
}
int map(IOMemoryDescriptor *m,uint64_t first,uint64_t end,uint32_t *iova) {
    assert(m->prepared==1 && first<end && end<=m->getLength());
    if (failMap) return -ENOMEM;
    *iova=0x25c00000+mapped++*65536;
    return 0;
}
int unmap(uint32_t iova,uint64_t length) {
    assert(iova>=0x25c00000 && length && !(length%4096));
    if (failUnmap) return -EIO;
    ++unmaps;
    return 0;
}
}

int main(int argc, char **) {
    using namespace gaokun::video::runtime;
    using namespace gaokun::video;
    assert(!published() && !QcomIrisDeviceReady());
    if (argc>1) {
        assert(publish()==-ENXIO && !qualified());
        assert(!publishAtBoot() && published() && QcomIrisDeviceReady());
        assert(!qualified() && gaokun_iris_hevc_enabled());
        assert(publishAtBoot()==-EALREADY && publish()==-EALREADY && attaches==1);
        char text[512]{};
        GkVtStats stats{};
        assert(gaokun_vt_info_read(text,sizeof(text)) && gk_stats_parse(text,&stats));
        assert(stats.mask==7 && !stats.runs && gk_stats_idle(&stats));
        puts("PASS automatic VT registration independent of diagnostic bits");
        return 0;
    }
    for (unsigned n=7;n<13;++n) record(n,0,4);
    assert(publish()==-ENXIO && attaches==0);
    record(13,0,12);
    record(13,0,11);
    assert(publish()==-ENXIO);
    record(13,0,12);
    record(7,-225,0);
    assert(publish()==-ENXIO);
    record(13,0,12);
    record(14,0,12);
    assert(!gaokun_iris_hevc_enabled());
    record(15,0,12);
    assert(!publish() && published() && QcomIrisDeviceReady());
    assert(gaokun_iris_hevc_enabled() && attaches==1);
    assert(publish()==-EALREADY && attaches==1);
    char info[512]{};
    GkVtStats before{},after{};
    assert(!gk_stats_parse("GK3VT off, verified mask=7",&before));
    assert(gaokun_vt_info_read(info,sizeof(info)) && gk_stats_parse(info,&before) && gk_stats_idle(&before));
    after=before;
    after.in=after.out=after.pic=4;
    after.queued=12;after.created=after.closed=after.runs=1;
    after.rx=10;
    assert(!gk_stats_match(&before,&after,4,true)); // simulated, no client
    after.opens=1;after.messages=8;
    assert(gk_stats_match(&before,&after,4,true));
    ++after.dropped;assert(!gk_stats_match(&before,&after,4,true));--after.dropped;
    ++after.skipped;assert(!gk_stats_match(&before,&after,4,true));--after.skipped;
    ++after.hosterr;assert(!gk_stats_match(&before,&after,4,true));--after.hosterr;
    ++after.maps;assert(!gk_stats_match(&before,&after,4,true));--after.maps;
    after.state=3;assert(!gk_stats_match(&before,&after,4,true));
    auto *core=QcomIrisDeviceCore();
    auto *lock=QcomIrisDeviceLock();
    IOLockLock(lock);
    assert(!qcom_iris_core_get(core) && !qcom_iris_core_get(core));
    assert(owner.running && core->usage==2 && owner.cycles==1);
    // A single IRQ for more than a full batch, followed by a lost edge.
    inject(515,true);
    until([]{return owner.late==515 || owner.fault;});
    assert(!owner.fault && owner.replies==515);
    inject(1,false);
    until([]{return owner.late==516 || owner.fault;});
    assert(!owner.fault);
    auto *m=IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,0,32768,16384);
    QcomIrisBuffer a{},b{};
    assert(QcomIrisDeviceMap(m,32767,2,&a)==-EINVAL);
    failMap=true;
    assert(QcomIrisDeviceMap(m,0,4096,&a)==-ENOMEM && !m->prepared && m->refs==1);
    failMap=false;
    assert(!QcomIrisDeviceMap(m,4101,4096,&a) && a.offset==4096 && a.bytes==8192);
    assert(!QcomIrisDeviceAllocate(1024,&b) && b.bytes==PAGE_SIZE);
    assert(owner.maps==2 && owner.bytes==8192+PAGE_SIZE && m->prepared && m->refs==2);
    QcomIrisDeviceRelease(&a);
    QcomIrisDeviceRelease(&b);
    assert(!owner.maps && !owner.bytes && !m->prepared && m->refs==1 && !owner.fault);
    qcom_iris_core_put(core); qcom_iris_core_put(core);
    until([]{return !owner.running && !owner.winding;});
    assert(!owner.fault && reclaimed==1 && mapped==unmaps);
    assert(!qcom_iris_core_get(core) && owner.cycles==2);
    assert(!QcomIrisDeviceMap(m,0,8192,&a));
    assert(!QcomIrisDeviceAllocate(4096,&b));
    // Quarantine after an unmap failure. A racing close may drop the
    // caller's handles but must leave the actual descriptors pinned.
    failUnmap=true;
    QcomIrisDeviceRelease(&a);
    QcomIrisDeviceRelease(&b);
    assert(owner.maps==2 && owner.fault && !QcomIrisDeviceReady() && m->prepared && m->refs==2);
    assert(qcom_iris_core_get(core)==-ENODEV);
    failUnmap=false;
    qcom_iris_core_put(core);
    until([]{return !owner.running && !owner.winding;});
    assert(reclaimed==2 && !owner.maps && !owner.bytes && mapped==unmaps && !m->prepared && m->refs==1);
    m->release();
    IOLockUnlock(lock);
    char text[384]={};
    assert(gaokun_vt_info_read(text,sizeof(text))>0 && strstr(text,"maps=0 bytes=0") && strstr(text,"up=0"));
    puts("PASS VT publication, IRQ batching, lost edge, autosuspend, restart and DMA quarantine");
}
