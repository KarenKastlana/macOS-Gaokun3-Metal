# macos-gaokun3 (`dev` · macOS 27.3.1 / `26C91`)

Clean, batteries-included, reproducible port of **macOS 27.3.1 (`26C91`)** for the **Huawei MateBook E Go (`gaokun3`, Qualcomm SC8280XP / Adreno 690 / WCN6855)** built on top of [UniXNU](https://github.com/UniXNU/UniXNU) and [NativeMetal](https://github.com/UniXNU/NativeMetal).

See [hardware status](STATUS.md) for verified features and limits, and the [reproduction guide](REPRODUCE.md) for cloud Actions builds, Linux flashing, and local macOS builds.

## What Is Enabled by Default

Every verified hardware and UX improvement is built and enabled out of the box—no opt-in toggles or manual GPT `PARTUUID` entry required:

- **macOS 27.3.1 (`26C91`)** single shared 4-volume APFS container (`System`, `Data`, `AppOS`, `SystemOS`) with **Portable GPT** matching (`GK3_PORTABLE_GPT=1`, binds by exact `NXSB` container UUID + partition size + GPT CRC)
- **Adreno 690 M9 GPU** (`--ws-gmem --ws-capture-fix --sync-video-planes`), per-process GPU page tables + alias isolation, per-process CP ring backpressure, full DCVS ladder, and 120 Hz dual-VIG UBWC4 hardware rotation
- **Iris VPU2 VideoToolbox hardware decode** (`--iris-vt`: H.264 / HEVC Main / Main10)
- **Built-in stereo speakers & microphone** (`AdspTrial.efi` + `GaokunAudio.driver` + `GaokunMic.driver`)
- **8-core Edge scheduler** + EPSS dynamic 3-tier CPU/L3 DVFS governor + daemon E-core pinning + lid/clamshell display standby
- **WCN6855 `ath11k` Wi-Fi** (auto-join, PHY mode, BPF tap, pre-ready power handover)
- **HX83121A SPI6 touch**, **Huawei magnetic keyboard cover & trackpad**, **USB-C C0 10 Gbps SuperSpeed**, EC battery reporting, backlight, and hardware buttons

## Cloud Build (GitHub Actions) & Linux Flashing

The workflow [`.github/workflows/build-tablet-image.yml`](.github/workflows/build-tablet-image.yml) runs **all compilation on ARM64 Linux (`ubuntu-24.04-arm`) + iDroid Xcode 27.3** ([`owngoal-dev/xcodebuild-linux-action-arm64`](https://github.com/owngoal-dev/xcodebuild-linux-action-arm64))—zero Xcode compilation on macOS runners:

1. **Stage A (parallel)**:
   - `efi-linux` (`ubuntu-24.04-arm`): `UniXNU.efi`, `DarwinBoot.efi`, `Gaokun3SlBounce.efi`, `AdspTrial.efi`
   - `darwin-userspace-idroid` (`ubuntu-24.04-arm` + iDroid): `GaokunAudio.driver`, `GaokunMic.driver`, `libAth11kCore.a`, M9 `NativeAdrenoMetal.bundle`, and all 5 kernel rotation IR3 shaders
   - `apfs-macos` (`macos-15`, no compilation): fetches Apple 26C91 DMGs via HTTP range (`make images REMOTE=1`), assembles portable `Shared.raw` (`--portable`), and exports only the hash-only `System.vroot` / `GaokunImages.h` / `layout.json` policy
2. **Stage B (`kernel-idroid` on `ubuntu-24.04-arm` + iDroid)**:
   - Compiles the `26C91` XNU kernel (`--iris-vt`), validates all ABI/PAC/trustcache bindings, builds the 1 GiB FAT32 `MAC27EFI.img.zst` on Linux (`mtools`), and publishes `MAC27EFI.img.zst`, `gaokun3-esp.tar.zst`, `GaokunAudio.driver.tar.zst`, `GaokunMic.driver.tar.zst`, `flash-gaokun3.sh`, and `SHA256SUMS`.

> **Copyright & security**: `Shared.raw` (Apple macOS system volumes) is never uploaded as a public artifact. Choose `output_mode=efi-only` on public repos, `private-artifact` on a private fork, or `rclone-remote` to your own storage. Admin passwords are read only from repository secret `MACOS_ADMIN_PASSWORD` (or set `no_user=true`).

On the tablet booted into Ubuntu ARM64 (or any Linux host):

```bash
# Dry-run first to inspect target partitions (MAC27EFI + macOS)
sudo ./flash-gaokun3.sh --esp-dev /dev/nvme0n1p5 --macos-dev /dev/nvme0n1p6

# Flash MAC27EFI.img.zst and Shared.raw.zst with SHA-256 verification
sudo ./flash-gaokun3.sh --esp-dev /dev/nvme0n1p5 --macos-dev /dev/nvme0n1p6 --yes
```

## Local Build (macOS / Linux)

```bash
# 1. Fetch pinned public upstreams (Linux or macOS)
make fetch

# 2. Create a portable 64 GiB 26C91 Shared.raw + layout.json (macOS)
make images REMOTE=1
python3 tools/make_shared_apfs.py --from-cache --portable --gib 64

# 3. Build EFI set, Mesa, rotation shaders, M9 GPU plugin, Audio/Mic HALs, and 26C91 kernel
make efi
make adsp-efi ADSP_FW=/path/to/qcadsp8280.mbn
make audio-hal
make mic-hal
make mesa
make rotate
make plugin
make kernel

# 4. Export ready-to-flash ESP directory (and optional 1 GiB MAC27EFI.img)
flags="$(tr '\n' ' ' < board/gaokun3/daily.flags | xargs)"
python3 tools/esp_export.py \
  --efi-dir .build/efi/pair \
  --tcblaunch /path/to/legacy/tcblaunch.exe \
  --speaker-efi .build/efi/adsp/AdspTrial.efi \
  --microphone \
  --boot-args "$flags" \
  --output .build/esp-export
```

Run `make check` at any time (Linux or macOS) for all 133 offline Python unit tests and 23 ASan/UBSan C/C++ host suites. See [tools/README.md](tools/README.md) and [REPRODUCE.md](REPRODUCE.md) for full details.

## Repository Layout

- `board/` — SC8280XP board profile, DTS/DTB, A690/MSM tables, consolidated `armcpu`/`display` and XNU patches (`board/gaokun3/patches/`), `daily.flags`, and board drivers (`board/gaokun3/native/`, `display/`, `osk/`, `package/`, `storage/`)
- `efi/slbounce/` — Open-source `Gaokun3SlBounce.efi` (BSD-3-Clause) EL1-to-EL2 UEFI driver with dual-boot bypass
- `efi/adsp/` — Per-entry `AdspTrial.efi` ADSP loader for built-in stereo speakers and microphone
- `firmware/` — Pinned GPU, Wi-Fi, and Iris video firmware ([notes](firmware/README.md))
- `gpu/` — NativeMetal A690 M9 PM4/AIR compatibility layer, kernel GPU bring-up, and rotation/UBWC4 shaders
- `pins/` — Pinned public upstream commits (`sources.lock.toml`) and Apple `26C91` metadata (`apple.lock.toml`)
- `tools/` — Shared local + CI entrypoints ([overview](tools/README.md), [Shared.raw guide](tools/SHARED_APFS.md), [`flash-gaokun3.sh`](tools/flash-gaokun3.sh))
- `.github/workflows/` — `host.yml` (`ubuntu-24.04-arm` CI checks) and `build-tablet-image.yml` (2-stage cloud image pipeline)

## License

See [LICENSE](LICENSE), [NOTICE](NOTICE), and file-level SPDX identifiers. Review [firmware/README.md](firmware/README.md) before redistributing any firmware or system image.
