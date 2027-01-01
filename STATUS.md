# Gaokun3 hardware status · macOS 27.3.1 (`26C91`)

Huawei MateBook E Go · SC8280XP · Adreno 690 · WCN6855 · 2560×1600 dual DSI.

On the `main` branch, the default build (`make image-all` / `make build` / [`.github/workflows/build-tablet-image.yml`](.github/workflows/build-tablet-image.yml)) enables all verified subsystems below using [board/gaokun3/daily.flags](board/gaokun3/daily.flags). Note: all hardware subsystems below are tablet-verified on the archived `archive/rework` branch (`macOS 27.3 / 26C62`); `main` (`macOS 27.3.1 / 26C91`) has since replaced it and has been cold-boot verified on tablet hardware (126.63 GiB grown APFS, 8 cores, 120 Hz, audio/mic, H.264/HEVC/VP9 hardware decode). See [REPRODUCE.md](REPRODUCE.md) for cloud build, Linux flashing, and local build steps.

| Subsystem | Status on `dev` (`26C91`) | Notes and remaining limits |
| --- | --- | --- |
| Boot & EL2 | `UniXNU.efi` + `DarwinBoot.efi` + `Gaokun3SlBounce.efi` (with dual-boot EL1 bypass, PR #28). | Requires legacy `tcblaunch.exe`. Keep an independent Ubuntu rescue path. |
| CPU & Power | 8 cores (`kern.sched=edge`), EPSS 6-gear LUT dynamic DVFS with 120 Hz frame-deadline wake, CPU-GPU thermal yield & LMh anti-windup (PR #58, #62), daemon E-core pinning (`sched-daemon-ecore=1`, PR #60), RSC CPU idle & GMU 4-tier BW voting (PR #156, #160), CPU/MMU LLCC slices (`gk-llcc=1`, PR #174), ARM64 Inner Shareable normal memory & batched pmap cache writeback (PR #171, #172), desktop XNU resource sizing + `SCHED_AUTO_JOIN` (PR #178), 16 KiB CPU / 4 KiB GPU pages. | Full S3 suspend/resume is not yet implemented; lid/clamshell display standby + backlight fade works (PR #59). |
| NVMe & APFS | Single 5-volume shared APFS container (`System`, `Data`, `AppOS`, `SystemOS`, `Preboot`), arbitrary integer GiB (`22..1354`), built-in Portable GPT matching, NVMe APST (`gk-nvme-apst=1`, PR #149), and preserved `com.apple.rootless` / `SF_RESTRICTED` service metadata in the APFS Data seed (PR #179). | The 64 GiB base expands to fit the selected gap by default. Install matching EFI and APFS files together. Upgrading from the older four-volume layout requires a backup and full install. |
| Adreno 690 GPU | NativeMetal **M9** (`gkh=8`: GMEM binning + private UBWC4, 512 MiB buffer limit PR #165, Mesa IR3 blur-spill scheduling PR #169, small-buffer view reuse PR #173), A6XX Gen4 hardware LRZ early-Z & fast-clear (PR #56), per-process GPU page tables & alias isolation (PR #53), per-process CP ring backpressure (PR #54), full DCVS ladder with video-decode UI-redraw immunity (PR #61, #161), FastSync cleanup (PR #164). | Built by default in `make plugin` and CI (`ubuntu-24.04-arm` + iDroid). Some workloads still fall back to SYSMEM. |
| Panel & Rotation | 120 Hz timing applied after touch and backlight initialization, 60/120 Hz synchronized switching with warm upshift (PR #167, #168), 32-bit UBWC4 scanout, DPU8 dual-VIG hardware rotation (`ubwc=1 drot=1 uerr=0`), and native flat menu bar (`artwork-device-subtype=1600`, no notch/black block, default on `26C91`). | Night Shift and accessibility color adjustments use DSPP PCC. Opt-in DMA3 HW cursor (`gk-hw-cursor=1`, PR #162) and Auto-DRR (`gk-drr=1`, PR #170) remain default-off. |
| Touch & Controls | HX83121A over GENI SPI6 (idle scan & frequency-hop), power/volume buttons, dual-DSI backlight, EC battery/charging reporting, lid standby. | Enabled by default via `daily.flags`. |
| Keyboard Cover | Huawei magnetic keyboard and multitouch trackpad with live GPU clocks (`gaokun-cover=1 gk-live-cover=1`). | Login accessibility on-screen keyboard (`gaokun-osk=1`) remains available via boot-arg when booting without the cover. |
| Wi-Fi | WCN6855 `ath11k`, system Wi-Fi menu, auto-join, PHY mode, BPF tap, pre-ready power handover (PR #57), connected-scan suppression (`gk-wifi-cscan=1`, PR #177), DHCP/SSH on internal and USB-C boot. | Firmware files (`firmware/wcn6855/`) exported automatically by `tools/esp_export.py`. STA BMPS (`gk-wifi-ps=1`, PR #150) is opt-in default-off. |
| USB-C Data & Boot | C0 10 Gbps SuperSpeed enabled by default in internal `gk3=1` profile (PR #38); C1 stays on firmware USB 2.0 path. External USB-C trial boot supported on both ports. | Pass `gk-ssmask=0` to revert C0 to USB 2.0. External boot uses `tools/build_efi.py --usb` + `gaokun-usb-store=2`. |
| Video Decode & Encode | Daily and CI builds register Iris VideoToolbox for H.264, HEVC Main/Main10 and VP9 Profile 0/2 decoding and H.264/HEVC Main 8-bit encoding. The Data image contains `qcvss8280.mbn`. | Check [frame and driver counters](board/gaokun3/VIDEO.md). Applications can still select software codecs. |
| Speakers & Mic | Built-in stereo 48 kHz WSA8835 speakers (`AdspTrial.efi` + `GaokunAudio.driver`) and 48 kHz mono WCD9380 DMIC1 microphone (`GaokunMic.driver`) built by default (`firmware/qcadsp8280.mbn` bundled) and pre-installed into `Shared.raw` (`Data`). | Headset jack and mic array processing remain untested. |
| System Keychain | Development candidate only. See [limitations](board/gaokun3/SYSTEM_KEYCHAIN.md). | Apple Account sign-in is unresolved on 26C91. |
| Chrome and Edge | The initial admin skips the failing passkey agent. | System passkey prompts are unavailable. Existing users can [apply or undo the setting](REPRODUCE.md#浏览器兼容设置). |
| Bluetooth | Work in progress upstream (PR #43 draft). | Not enabled in daily builds yet. |

## Cloud CI Verification (`ubuntu-24.04-arm` + iDroid Xcode 27.3)

The image build uses Linux ARM64 and iDroid for compilation. A macOS runner assembles the APFS volumes. Check the full image workflow result before downloading a build.

- `Host checks` (`host.yml`): full Python unit suite + all ASan/UBSan C/C++ host suites (`make check`)
- `efi-linux`: `UniXNU.efi`, `DarwinBoot.efi`, `Gaokun3SlBounce.efi`, `AdspTrial.efi`
- `audio-hal-idroid`: signed `arm64e` `GaokunAudio.driver` and `GaokunMic.driver`
- `darwin-userspace-idroid`: `libAth11kCore.a`, `unixnu-wpa_supplicant`, `unixnu-absentd`, M9 `NativeAdrenoMetal.bundle` (with Mesa IR3 + smallbuf patches), and all 5 bit-exact kernel rotation IR3 shaders
- `kernel-idroid`: full `26C91` XNU (with built-in Iris VT) compile, link, prelink, ABI/PAC/symbol/trustcache verification, and boot package assembly
