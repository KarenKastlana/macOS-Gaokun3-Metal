# macos-gaokun3 (`dev` · macOS 27.3.1 / `26C91`)

**English** · [简体中文](README.zh-CN.md)

Clean, batteries-included port of **macOS 27.3.1 (`26C91`)** for the **Huawei MateBook E Go (`gaokun3`, Qualcomm SC8280XP / Adreno 690 / WCN6855)**, built on top of [UniXNU](https://github.com/UniXNU/UniXNU) and [NativeMetal](https://github.com/UniXNU/NativeMetal).

See [STATUS.md](STATUS.md) for measured hardware status and remaining limits, and [REPRODUCE.md](REPRODUCE.md) for exact commands, recovery steps, and first-boot checks.

## What Works Out of the Box

Every verified hardware and user-experience improvement is built and enabled by default—no extra feature flags or manual GPT `PARTUUID` binding required:

- **macOS 27.3.1 (`26C91`)** in a single shared 4-volume APFS container (`System`, `Data`, `AppOS`, `SystemOS`) using **Portable GPT** matching (locates your `MAC27EFI` and `macOS` partitions safely by container UUID, exact size, and GPT CRCs)
- **Adreno 690 M9 GPU** (GMEM binning + private UBWC4), per-process GPU page tables with alias isolation, per-process CP ring backpressure, full DCVS frequency ladder, and 120 Hz DPU8 dual-VIG hardware rotation
- **Iris VPU2 VideoToolbox hardware decode** (H.264 / HEVC Main / Main10)
- **Built-in stereo speakers and microphone** (`AdspTrial.efi` with bundled `firmware/qcadsp8280.mbn`, plus `GaokunAudio.driver` and `GaokunMic.driver`)
- **8-core Edge scheduler**, EPSS dynamic 3-tier CPU/L3 DVFS governor, daemon E-core pinning, and lid/clamshell display standby
- **WCN6855 `ath11k` Wi-Fi** (auto-join, PHY mode, BPF tap), **HX83121A SPI6 touch**, **Huawei magnetic keyboard cover & trackpad**, **USB-C C0 10 Gbps SuperSpeed**, EC battery reporting, dual-DSI backlight, and hardware buttons

## How Reproduction Works (Overview)

You do not need a local Mac to compile the kernel, GPU plugin, Wi-Fi core, or EFI loaders. The repository supports both **cloud builds via GitHub Actions** and **local builds**, sharing the same configuration file ([`build.env`](build.env)) and build scripts (`tools/`).

### Path 1: Cloud Build with GitHub Actions + Linux Flashing (Recommended)

1. **Adjust defaults in [`build.env`](build.env) (optional)**: Fork the repository (use a **private** fork if you want GitHub Actions to attach `Shared.raw.zst` as an artifact; public repositories only publish the open-source EFI/driver bundle or upload `Shared.raw.zst` via `rclone`). In `build.env`, set your desired APFS container size (`IMAGE_SIZE_GIB`, default `64` GiB), initial macOS username, and output mode. The initial admin password defaults to `0000` and is automatically overridden if you set the `MACOS_ADMIN_PASSWORD` repository secret (or set `IMAGE_NO_USER=true` to run Setup Assistant on first boot).
2. **Trigger the workflow**: Pushing a change to `build.env` on `dev` starts the build automatically (even while `rework` remains the default branch). You can also trigger **Build ready-to-flash tablet image** via `workflow_dispatch` to temporarily override any `build.env` field—non-empty manual inputs take higher priority, while blank/`inherit` fields fall back to `build.env`.
3. **What the cloud pipeline builds**: All heavy compilation—EFI drivers, `AdspTrial.efi`, Audio/Mic HALs, `ath11k`, Mesa + NativeMetal M9 GPU bundle, all 5 kernel rotation shaders, the `26C91` XNU kernel, and the 1 GiB FAT32 `MAC27EFI.img.zst`—runs on **ARM64 Linux (`ubuntu-24.04-arm`) + iDroid Xcode 27.3**. A lightweight `macos-15` job only assembles the portable `Shared.raw` APFS container with zero compilation.
4. **Flash from Linux on the tablet**: Boot the MateBook E Go into Ubuntu ARM64, prepare a 1 GiB FAT32 `MAC27EFI` partition and an `Apple_APFS` `macOS` partition matching your chosen GiB size, verify `SHA256SUMS`, and run the bundled `flash-gaokun3.sh` (dry-run first, then pass `--yes` to write).
5. **First boot finish**: Once on the macOS desktop, unpack `GaokunAudio.driver` and `GaokunMic.driver` into `/Library/Audio/Plug-Ins/HAL/`, place `firmware/qcvss8280.mbn` at `/private/var/db/gaokun-video/qcvss8280.mbn`, and change the default `0000` login password if you kept it.

### Path 2: Local Build (macOS Host + Optional Linux Helper)

1. **Fetch & prepare inputs**: Pull the pinned upstream repositories and fetch the 26C91 Apple DMGs on demand via HTTP range (no need to download the full 24 GiB IPSW). If you want personal local defaults without modifying `build.env`, put them in a gitignored `build.local.env`.
2. **Assemble the portable APFS container**: Generate `Shared.raw` and its matching `layout.json` on macOS using your `build.env` settings—Portable GPT mode is enabled by default so you do not need to copy partition GUIDs from the tablet.
3. **Build boot, GPU, audio, and kernel**: Build the matched EFI trio and `AdspTrial.efi` (which automatically picks up `firmware/qcadsp8280.mbn`), the Audio/Mic CoreAudio HALs, Mesa + rotation shaders + M9 GPU plugin, and finally the `26C91` XNU kernel package.
4. **Export and flash**: Export the ESP directory (or pack a 1 GiB `MAC27EFI.img`) using the default `board/gaokun3/daily.flags`, then write `MAC27EFI.img` and `Shared.raw` from Linux.

For the exact commands, partition setup, USB-C external trial boot, and troubleshooting, see **[REPRODUCE.md](REPRODUCE.md)**.

## Repository Layout

- `build.env` — Declarative build defaults shared by local builds and GitHub Actions (overridden by `build.local.env`, shell env, or `workflow_dispatch`)
- `board/` — SC8280XP board profile, DTS/DTB, A690/MSM tables, consolidated `armcpu`/`display` and XNU patches, `daily.flags`, and board drivers
- `efi/slbounce/` & `efi/adsp/` — Open-source `Gaokun3SlBounce.efi` (EL1→EL2 bounce with dual-boot bypass) and `AdspTrial.efi` audio loader
- `firmware/` — Pinned GPU, Wi-Fi, Iris video, and ADSP (`qcadsp8280.mbn`) firmware ([notes](firmware/README.md))
- `gpu/` — NativeMetal A690 M9 PM4/AIR compatibility layer, kernel GPU bring-up, and rotation/UBWC4 shaders
- `pins/` — Pinned public upstream commits (`sources.lock.toml`) and Apple `26C91` metadata (`apple.lock.toml`)
- `tools/` — Shared local + CI entrypoints ([overview](tools/README.md), [Shared.raw guide](tools/SHARED_APFS.md), [`flash-gaokun3.sh`](tools/flash-gaokun3.sh))
- `.github/workflows/` — `host.yml` (ARM64 Linux unit + ASan/UBSan checks) and `build-tablet-image.yml` (2-stage cloud image pipeline)

## License

See [LICENSE](LICENSE), [NOTICE](NOTICE), and file-level SPDX identifiers. Review [firmware/README.md](firmware/README.md) before redistributing any firmware or system image.
