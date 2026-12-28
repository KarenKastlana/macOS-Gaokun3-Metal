# Gaokun3 hardware status · macOS 27.3.1 (`26C91`)

Huawei MateBook E Go · SC8280XP · Adreno 690 · WCN6855 · 2560×1600 dual DSI.

On the `dev` branch, the default build (`make image-all` / `make build` / [`.github/workflows/build-tablet-image.yml`](.github/workflows/build-tablet-image.yml)) enables all verified subsystems below using [board/gaokun3/daily.flags](board/gaokun3/daily.flags). Note: all hardware subsystems below are tablet-verified on `rework` (`macOS 27.3 / 26C62`); `dev` (`macOS 27.3.1 / 26C91`) has full host + iDroid compile/ABI/PAC/APFS verification and awaits final cold-boot sign-off on tablet hardware before replacing `rework`. See [REPRODUCE.md](REPRODUCE.md) for cloud build, Linux flashing, and local build steps.

| Subsystem | Status on `dev` (`26C91`) | Notes and remaining limits |
| --- | --- | --- |
| Boot & EL2 | `UniXNU.efi` + `DarwinBoot.efi` + `Gaokun3SlBounce.efi` (with dual-boot EL1 bypass, PR #28). | Requires legacy `tcblaunch.exe`. Keep an independent Ubuntu rescue path. |
| CPU & Power | 8 cores (`kern.sched=edge`), EPSS 6-gear LUT dynamic DVFS with 120 Hz frame-deadline wake, CPU-GPU thermal yield & LMh anti-windup (PR #58, #62), daemon E-core pinning enabled by default (`sched-daemon-ecore=1`, PR #60), 16 KiB CPU / 4 KiB GPU pages. | Full S3 suspend/resume is not yet implemented; lid/clamshell display standby + backlight fade works (PR #59). |
| NVMe & APFS | Single 4-volume shared APFS container (`System`, `Data`, `AppOS`, `SystemOS`), arbitrary integer GiB (`22..1354`), built-in Portable GPT matching. | Target `macOS` partition must match the image size and `Apple_APFS` type; no manual `PARTUUID` binding required. |
| Adreno 690 GPU | NativeMetal **M9** (`gkh=8`: GMEM binning + private UBWC4), A6XX Gen4 hardware LRZ early-Z & fast-clear (PR #56), per-process GPU page tables & alias isolation (PR #53), per-process CP ring backpressure (PR #54), full DCVS ladder (PR #61). | Built by default in `make plugin` and CI (`ubuntu-24.04-arm` + iDroid). Some workloads still fall back to SYSMEM. |
| Panel & Rotation | 60/120 Hz switching with 32-bit UBWC4 scanout and DPU8 dual-VIG hardware rotation (`ubwc=1 drot=1 uerr=0`). | A690 still converts composited half-float frames to UBWC4 before DPU scanout. |
| Touch & Controls | HX83121A over GENI SPI6, power/volume buttons, dual-DSI backlight, EC battery/charging reporting, lid standby. | Enabled by default via `daily.flags`. |
| Keyboard Cover | Huawei magnetic keyboard and multitouch trackpad with live GPU clocks (`gaokun-cover=1 gk-live-cover=1`). | Login accessibility on-screen keyboard (`gaokun-osk=1`) remains available via boot-arg when booting without the cover. |
| Wi-Fi | WCN6855 `ath11k`, system Wi-Fi menu, auto-join, PHY mode, BPF tap, pre-ready power handover (PR #57), DHCP/SSH on internal and USB-C boot. | Firmware files (`firmware/wcn6855/`) exported automatically by `tools/esp_export.py`. |
| USB-C Data & Boot | C0 10 Gbps SuperSpeed enabled by default in internal `gk3=1` profile (PR #38); C1 stays on firmware USB 2.0 path. External USB-C trial boot supported on both ports. | Pass `gk-ssmask=0` to revert C0 to USB 2.0. External boot uses `tools/build_efi.py --usb` + `gaokun-usb-store=2`. |
| Video Decode | Iris VPU2 VideoToolbox decode (H.264 / HEVC Main / Main10) always built into `make kernel` and CI; `qcvss8280.mbn` is pre-installed into `Shared.raw` (`Data`). | Hardware encoding is disabled. |
| Speakers & Mic | Built-in stereo 48 kHz WSA8835 speakers (`AdspTrial.efi` + `GaokunAudio.driver`) and 48 kHz mono WCD9380 DMIC1 microphone (`GaokunMic.driver`) built by default (`firmware/qcadsp8280.mbn` bundled) and pre-installed into `Shared.raw` (`Data`). | Headset jack and mic array processing remain untested. |
| System Keychain | Optional AKS development candidate (`--system-keychain`, PR #50). | Separate opt-in developer build; not enabled in daily image yet. |
| Bluetooth | Work in progress upstream (PR #43 draft). | Not enabled in daily builds yet. |

## Cloud CI Verification (`ubuntu-24.04-arm` + iDroid Xcode 27.3)

All compilation stages have been verified end-to-end on ARM64 Linux (`ubuntu-24.04-arm`) without macOS build runners:

- `Host checks` (`host.yml`): full Python unit suite + 23/23 ASan/UBSan C/C++ suites
- `efi-linux`: `UniXNU.efi`, `DarwinBoot.efi`, `Gaokun3SlBounce.efi`, `AdspTrial.efi`
- `darwin-userspace-idroid`: `GaokunAudio.driver`, `GaokunMic.driver`, `libAth11kCore.a`, `unixnu-wpa_supplicant`, `unixnu-absentd`, M9 `NativeAdrenoMetal.bundle`, and all 5 bit-exact kernel rotation IR3 shaders
- `kernel-idroid` (`52312576816`): full `26C91` XNU (with built-in Iris VT) compile, link, prelink, ABI/PAC/symbol/trustcache verification, and boot package assembly
