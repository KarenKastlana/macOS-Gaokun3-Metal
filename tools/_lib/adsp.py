# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage pinned QcomSmem / QcomSmp2p / QcomGlink sources from UniXNU-sheng for Gaokun3 ADSP."""
from __future__ import annotations

from pathlib import Path
import subprocess as sp

from paths import kernel_src_pins
from stack import X

FILES = (
    "QcomSmem.h",
    "QcomSmem.c",
    "QcomSmp2p.h",
    "QcomSmp2p.c",
    "QcomGlink.h",
    "QcomGlink.c",
    "QcomScm.h",
)


def stage(out: Path) -> Path:
    """Extract byte-identical SMEM/SMP2P/GLINK transport files from pinned UniXNU-sheng."""
    dest = out / "adsp"
    dest.mkdir(parents=True, exist_ok=True)
    sheng = X / "src/UniXNU-sheng"
    rev = kernel_src_pins()["UniXNU/UniXNU-sheng"]
    for name in FILES:
        blob = sp.check_output(["git", "-C", str(sheng), "show", f"{rev}:package/{name}"])
        (dest / name).write_bytes(blob)
    from board_drivers import source
    for name in ("QcomGpr.c", "QcomGpr.h", "QcomAudioReach.c", "QcomAudioReach.h"):
        (dest / name).write_text(source("qcom/" + name))
    stage_wsa(dest)
    soundwire(dest, source("GaokunAudio.cpp"))
    return dest


def sources(out: Path) -> tuple[list[Path], list[str]]:
    """Build sheng transport and R35 AudioReach/GPR with one include directory."""
    dest = stage(out)
    return (
        [dest / "QcomSmem.c", dest / "QcomSmp2p.c", dest / "QcomGlink.c",
         dest / "QcomGpr.c", dest / "QcomAudioReach.c"],
        ["-I" + str(dest)],
    )


def stage_wsa(dest: Path) -> None:
    """Extract only R35's VA fsgen and WSA clock gates, without pins/amp/reset."""
    from board_drivers import source
    import re
    body = source("GaokunAudio.cpp")
    body = body[body.index("eng.va.upd32(0x0000u"):body.index("uint32_t comp1Ctl3")]
    steps = []
    for line in body.splitlines():
        m = re.search(r"eng\.(va|wsa)\.upd32\((0x[0-9A-Fa-f]+)u, (\d+)u, (\d+)u\);",line)
        if not m:
            continue
        macro, off, mask, value = m.groups()
        # wsa_swrm_clock toggles CLK_EN only. Never pulse the SWR reset
        # in a clock probe. VA FS_CNT is pulsed by the board adapter.
        if macro == "wsa" and (int(off, 0),int(mask)) == (8, 2):
            continue
        if macro == "va" and int(off, 0) == 4:
            if value == "3":
                continue
            if mask!="3" or value!="1":
                raise ValueError("review VA frame counter")
        steps.append((int(macro=="wsa"),int(off,0),int(mask),int(value)))
    if [(m,off) for m,off,_,_ in steps] != [(0,0),(0,4),(0,128),(1,136),(1,0),(1,4),(1,8)]:
        raise ValueError("review R35 fsgen/WSA sequence")
    (dest/"WsaClockSteps.inc").write_text("// SPDX-License-Identifier: BSD-2-Clause-Patent\n"+
        "".join("    {%d,0x%x,%d,%d},\n"%step for step in steps))


def soundwire(dest: Path, body: str):
    """Pinned R35 SWR0 transfer routines. Only the board's two WSA devices."""
    def block(a,b):
        i=body.index(a)
        return body[i:body.index(b,i)]
    registers=block("static constexpr uint32_t kSwrCompHwVer", "// 64-sample")
    master=block("struct SwrMaster {", "struct AudioEngine {")
    master=master[:master.rindex("};")+2]
    master=master.replace("struct SwrMaster {", "template<class MmioRegion> struct SwrMaster {")
    master=master.replace("(void)waitWrDone();","if (!waitWrDone()) return -60;")
    master=master.replace("IODelay(", "mmio.delay(").replace("IOSleep(15);", "mmio.delay(15000);")
    if "bool waitWrDone" not in master or "struct SwrPortDesc" not in body:
        raise ValueError("check updated SoundWire master")
    ports=block("  struct SwrPortDesc {", "  for (uint32_t i = 0; i < g_diag.numSlaves")
    (dest/"GaokunSwr.inc").write_text("// SPDX-License-Identifier: BSD-2-Clause-Patent\n"
        "// From Gaokun3-UniXNU R35, GaokunAudio.cpp.\n"+registers+master+"\n"+ports)
    # No GIC consumer here. The R35 master polls status/FIFOs; keep
    # external IRQs masked. Only accept the observed v1.6 register layout.
    setup=block("  static constexpr uint32_t kFrameCtrlVal = (1u << 3) | 7u; // 50 rows x 16 cols\n  eng.swr.", "  uint32_t firstAttachMs = 0;")
    if "kSwrCompCfg, 1u" not in setup or setup.count("kSwrIntMask")!=1:
        raise ValueError("review R35 SWR0 configuration")
    setup=setup.replace("eng.swr.mmio.", "m.").replace("kSwrIntMask, 0x1FFFFu","kSwrIntMask, 0u")
    (dest/"GaokunSwrStart.inc").write_text("// SPDX-License-Identifier: BSD-2-Clause-Patent\n"+setup)
    # R35 stereo RX0/RX1 setup for the WSA 2.1 layout. Keep both paths
    # muted while powering up and use the checked signed RX volume.
    rx=block("  uint32_t comp1Ctl3 = isV25Plus", "  setStage(StSwrInit);")
    rx=rx[:rx.index('  g_diag.wsaCfg0')]
    if rx.count("// PATH_CTL: unmute")!=1 or rx.count("RX_VOL_CTL:")!=1:
        raise ValueError("review WSA digital gain and mute")
    rx=rx.replace('eng.wsa.','wsa.').replace('isV25Plus ? 0x05ECu : ','').replace('isV25Plus ? 0x05FCu : ','')
    rx='\n'.join(x for x in rx.splitlines() if "// PATH_CTL: unmute" not in x)
    rx=rx.replace('0x00u); // RX_VOL_CTL: 0 dB unity digital gain','SpeakerLevel::rxValue);')
    if rx.count('SpeakerLevel::rxValue') != 1:
        raise ValueError("missing WSA gain cap")
    (dest/"GaokunWsaRx.inc").write_text("// SPDX-License-Identifier: BSD-2-Clause-Patent\n"+rx+'\n')


def output_service(out: Path) -> Path:
    """Reuse R35's service and playback reader, excluding capture and host clock writes."""
    from board_drivers import source
    dest = out/"adsp"
    abi = source("ShengAudioAbi.h")
    (dest/"ShengAudioAbi.h").write_text(abi.replace('"ShengAudio"','"GaokunAudio"'))
    svc = source("ShengAudioService.cpp")
    svc = svc[:svc.index('extern "C" vm_offset_t phystokv')] + '#include <sys/kauth.h>\n#include <kern/task.h>\n' + svc[svc.index('class ShengAudio :'):]
    svc = svc[:svc.index("        if (selector == ShengAudioSetHostClock")] + svc[svc.index("        if (selector > ShengAudioStopInput"):]
    svc = svc.replace("selector > ShengAudioStopInput","selector > ShengAudioStopOutput")
    svc = svc.replace("        sheng_audio_request(ShengAudioStopInput);\n","")
    svc = svc.replace('    task_t owner = nullptr;\n','').replace('        owner = task;\n','')
    svc = svc.replace('        if (!IOUserClient::initWithTask', '''        const auto uid = kauth_cred_getuid(kauth_cred_get());
        if (type || task != current_task() || (uid != 202 && uid != 0)) return false;
        if (!IOUserClient::initWithTask''')
    svc = svc.replace('class ShengAudio ', 'class GaokunAudio ').replace('ShengAudioUserClient','GaokunAudioUserClient')
    for before,after in [('Structors(ShengAudio','Structors(GaokunAudio'),('OSDynamicCast(ShengAudio,','OSDynamicCast(GaokunAudio,'),
                         ('ShengAudio *audio = OSTypeAlloc(ShengAudio);','GaokunAudio *audio = OSTypeAlloc(GaokunAudio);')]:
        svc=svc.replace(before,after)
    svc=svc.replace('        setProperty("NativeSandboxGrantProcess", "audiomxd,mediaserverd");\n','')
    svc='\n'.join(line for line in svc.splitlines() if "iOS's audio server" not in line)+'\n'
    if any(bad in svc for bad in ('setHostClock','phystokv','ShengAudioStopInput','pmap_find_pa','NativeSandboxGrantProcess')):
        raise ValueError("review the pinned R35 service")
    (dest/"ShengAudioService.cpp").write_text(svc)
    body=source("GaokunAudio.cpp")
    a=body.index("      uint32_t at =",body.index("} else if (g_outRing && !toneMode)"))
    b=body.index("      // Track late periods",a)
    if body[a:b].count("memcpy(")!=2 or body[a:b].count("memset(")!=2:
        raise ValueError("check R35 playback ring wrap")
    (dest/"R35Period.inc").write_text(body.splitlines()[0]+"\n"+body[a:b])
    a=body.index("static const int16_t kSine64")
    (dest/"R35Sine.inc").write_text(body.splitlines()[0]+"\n"+body[a:body.index('};',a)+2]+"\n")
    return dest/"ShengAudioService.cpp"
