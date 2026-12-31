# macos-gaokun3 (`dev` · macOS 27.3.1 / `26C91`)

**English** · [简体中文](README.zh-CN.md)

Clean, batteries-included port of **macOS 27.3.1 (`26C91`)** for the **Huawei MateBook E Go (`gaokun3`, Qualcomm SC8280XP / Adreno 690 / WCN6855)**, built on top of [UniXNU](https://github.com/UniXNU/UniXNU) and [NativeMetal](https://github.com/UniXNU/NativeMetal).

See [STATUS.md](STATUS.md) for measured hardware status and remaining limits, and [REPRODUCE.md](REPRODUCE.md) for exact commands, recovery steps, and first-boot checks.

## Direct Download (Ready-to-Flash Images)

- **Full Ready-to-Flash Image Pack (OneDrive)**: **[gaokun3-macos](https://1drv.ms/f/c/ff4d884b3727a25f/IgAhRIXHimFdSImZo9s0NRxPAXo-RRgZsYwvMbfz1JMewUs?e=gWlAYa)** — contains `MAC27EFI.img.zst`, 2 GiB split `Shared.raw.zst.part-*`, `flash-gaokun3.sh`, `identity.py`, `grow_apfs.py`, `SHA256SUMS`, and `README-FLASH.txt` (no fork or Mac required; download all files in the latest `gaokun3-26C91-*` folder into one directory on Linux and flash with `flash-gaokun3.sh`).
- **Open-Source EFI + Drivers Pack (GitHub Actions)**: Download `gaokun3-26C91-esp-*` directly from the latest green run of **Build ready-to-flash tablet image** under [Actions](https://github.com/gaokun3/macos/actions/workflows/build-tablet-image.yml).

### Ready-to-Copy AI Assistant Prompt (Guided Flash or Build)

> If you use an AI CLI assistant (Claude Code / Codex / Gemini / Antigravity) on your Linux tablet or build machine, paste the prompt below—it enforces read-only preflight first and asks for explicit confirmation before touching GPT or disk blocks:

```text
Please follow REPRODUCE.md and tools/flash-gaokun3.sh in this repository to help me install or update macOS 27.3.1 (26C91) on my Huawei MateBook E Go (gaokun3):
1. First inspect my NVMe partition layout (lsblk -o NAME,SIZE,FSTYPE,PARTLABEL,MOUNTPOINT and sgdisk -p /dev/nvme0n1) without modifying anything, and confirm whether there is >= 65 GiB of unallocated free space anywhere on the disk (start, middle, or tail) or existing MAC27EFI/macOS partitions.
2. Verify all downloaded release files are in one folder and run flash-gaokun3.sh in default READ-ONLY PREFLIGHT mode (--auto-partition --disk /dev/nvme0n1 --dir <DIR> for first install, or --esp-dev <ESP> --esp-only --dir <DIR> for kernel update).
3. Show me the exact preflight plan (untouched Windows/Linux partitions, chosen free gap or target partitions, and identity plan) and WAIT for my explicit confirmation before re-running with --yes.
(If I instead want to customize build.env and reproduce a build via GitHub Actions or local macOS, guide me step-by-step through REPRODUCE.md.)
```

## What Works Out of the Box

Every verified hardware and user-experience improvement is built and enabled by default—no extra feature flags or manual GPT `PARTUUID` binding required:

- **macOS 27.3.1 (`26C91`)** in a single shared 4-volume APFS container (`System`, `Data`, `AppOS`, `SystemOS`) using **Portable GPT** matching (locates your `MAC27EFI` and `macOS` partitions safely by container UUID, exact size, and GPT CRCs), with preserved SIP/service metadata on `Data` and a `sudo`-ready admin account (`gaokun` / `0000` by default)
- **Adreno 690 M9 GPU** (GMEM binning + private UBWC4, 512 MiB buffer limit, Mesa IR3 register-pressure scheduling, small-buffer view reuse), per-process GPU page tables with alias isolation, per-process CP ring backpressure, full DCVS frequency ladder with video-decode calm mode, 120 Hz DPU8 dual-VIG hardware rotation, and **native flat menu bar** (no notch/black block)
- **Iris VPU2 VideoToolbox hardware decode** (H.264 / HEVC Main / Main10 / **VP9 Profile 0 & 2** enabled by default; opt-in H.264/HEVC Main hardware encode via `--iris-encode`)
- **Built-in stereo speakers and microphone** (`AdspTrial.efi` with bundled `firmware/qcadsp8280.mbn`, plus `GaokunAudio.driver` and `GaokunMic.driver`)
- **8-core Edge scheduler**, EPSS dynamic CPU/L3 DVFS governor, RSC CPU idle + GMU 4-tier bandwidth voting, CPU/MMU LLCC slices, Inner Shareable normal memory, desktop XNU resource sizing, daemon E-core pinning, NVMe APST, and lid/clamshell display standby
- **WCN6855 `ath11k` Wi-Fi** (auto-join, PHY mode, BPF tap, connected-scan suppression), **HX83121A SPI6 touch** (idle/freq-hop), **Huawei magnetic keyboard cover & trackpad**, **USB-C C0 10 Gbps SuperSpeed**, EC battery reporting, dual-DSI backlight, and hardware buttons

## How Reproduction Works (Overview)

You do not need a local Mac to compile the kernel, GPU plugin, Wi-Fi core, or EFI loaders. The repository supports both **cloud builds via GitHub Actions** and **local builds**, sharing the same configuration file ([`build.env`](build.env)) and build scripts (`tools/`).

### Path 1: Cloud Build with GitHub Actions + Linux Flashing (Recommended)

1. **Adjust defaults in [`build.env`](build.env) (optional)**: Fork the repository (use a **private** fork if you want GitHub Actions to attach `Shared.raw.zst` as an artifact; public repositories only publish the open-source EFI/driver bundle or upload `Shared.raw.zst` via `rclone`). In `build.env`, set your desired APFS container size (`IMAGE_SIZE_GIB`, default `64` GiB), initial macOS username, and output mode. The initial admin password defaults to `0000` and is automatically overridden if you set the `MACOS_ADMIN_PASSWORD` repository secret (or set `IMAGE_NO_USER=true` to run Setup Assistant on first boot).
2. **Trigger the workflow manually**: Run **Build ready-to-flash tablet image** via `workflow_dispatch` whenever you want to publish a new image (pushes never auto-trigger image builds). Non-empty manual inputs take higher priority, while blank/`inherit` fields fall back to `build.env`.
3. **What the cloud pipeline builds**: All heavy compilation—EFI drivers, `AdspTrial.efi`, Audio/Mic HALs, `ath11k`, Mesa + NativeMetal M9 GPU bundle, all 5 kernel rotation shaders, the `26C91` XNU kernel, and the 1 GiB FAT32 `MAC27EFI.img.zst`—runs on **ARM64 Linux (`ubuntu-24.04-arm`) + iDroid Xcode 27.3**. A lightweight `macos-15-intel` job assembles `Shared.raw` with zero compilation and **pre-installs `GaokunAudio.driver`, `GaokunMic.driver`, and `qcvss8280.mbn` directly onto the `Data` volume**.
4. **Flash from Linux on the tablet**: Boot the MateBook E Go into Linux ARM64 (Ubuntu or Fedora; install `gdisk zstd mtools parted`), ensure at least `1 GiB + IMAGE_SIZE_GIB` (default 65 GiB) of **unallocated free space** anywhere on the internal NVMe (start, middle, or tail—existing Windows/Linux partitions stay untouched), and run `sudo ./flash-gaokun3.sh --auto-partition --expand-tail --disk /dev/nvme0n1 --dir .` (read-only preview with automatic English/Chinese UI by locale; add `--yes` once the plan looks right—`--expand-tail` grows APFS in place to fill the chosen free gap up to 1354 GiB, or omit it and expand losslessly anytime later via `--grow-macos`). Manual pre-created partitions (`--esp-dev` / `--macos-dev`) and `--esp-only` upgrades are also supported. Not sure which flags to use? Run `sudo ./flash-gaokun3.sh` with no arguments (or `-i`) for the interactive wizard: it lists detected disks, partitions, free gaps and images, always runs the read-only preflight first, prints the equivalent CLI command, and only writes after you type `yes`.
5. **First boot**: Boot macOS directly—speakers, microphone, Iris video decode, M9 GPU, 120 Hz rotation, Wi-Fi, touch, and keyboard cover all work immediately with zero post-install driver copying. Change the default `0000` password if you kept it.

### Path 2: Local Build (macOS Host + Optional Linux Helper)

1. **Fetch & prepare inputs**: Pull the pinned upstream repositories and fetch the 26C91 Apple DMGs on demand via HTTP range (no need to download the full 24 GiB IPSW). If you want personal local defaults without modifying `build.env`, put them in a gitignored `build.local.env`.
2. **Build boot, audio, GPU, and kernel**: Build the matched EFI trio and `AdspTrial.efi` (using bundled `firmware/qcadsp8280.mbn`), the Audio/Mic CoreAudio HALs, Mesa + rotation shaders + M9 GPU plugin, and the `26C91` XNU kernel.
3. **Assemble `Shared.raw` with pre-installed drivers**: Generate `Shared.raw` and `layout.json` on macOS using your `build.env` settings—Portable GPT matching is always built in, and the builder automatically pre-installs `qcvss8280.mbn` and any locally built `GaokunAudio.driver` / `GaokunMic.driver` into the `Data` volume.
4. **Export and flash**: Export the ESP directory (automatically uses `daily.flags`, `AdspTrial.efi`, and microphone) or pack a 1 GiB `MAC27EFI.img`, then flash from Linux.

## What Is Added to EFI & macOS APFS

Everything beyond stock Apple macOS 27.3.1 (`26C91`) lives in two clean layers (see the full file tree and permissions in **[REPRODUCE.md](REPRODUCE.md#镜像附加内容总清单efi-与-apfs-文件树)**):

- **EFI partition (`MAC27EFI`, 1 GiB FAT32)**: UniXNU boot chain (`BOOTAA64.EFI`, `Gaokun3SlBounce.efi`, `DarwinBoot.efi`, `tcblaunch.exe`, `AdspTrial.efi`), XNU kernel + ADT + verified root + trustcache + `gpuaddon` (M9 `NativeAdrenoMetal.bundle` + `apfs_boot_util`), `WIFI_FW/` (WCN6855 firmware), Visor entry, `GK3LOG.BIN`, and per-device `EFI/UniXNU/IDENTITY.BIN` (Serial/MLB/ROM/ECID, auto-generated on first flash and inherited across updates).
- **APFS container (`Shared.raw`, 4 shared volumes)**: Stock Apple `System`, `SystemOS`, and `AppOS` remain sealed and unmodified; `Data` pre-installs `/Library/Audio/Plug-Ins/HAL/{GaokunAudio,GaokunMic}.driver` and `/private/var/db/gaokun-video/qcvss8280.mbn`, while the kernel mounts M9 GPU (`Desktop.gpuaddon`), Wi-Fi services (`unixnu-wpa_supplicant`, `unixnu-absentd`), and optional OSK automatically at boot.

For the exact commands, full file tree, partition setup, USB-C external trial boot, and troubleshooting, see **[REPRODUCE.md](REPRODUCE.md)**.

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
