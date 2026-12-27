# macos-gaokun3

Clean, reproducible port of **macOS 27.3 (`26C62`)** to the **Huawei MateBook E Go (`gaokun3`, Qualcomm SC8280XP / Adreno 690 / WCN6855)** built on top of [UniXNU](https://github.com/UniXNU/UniXNU) and [NativeMetal](https://github.com/UniXNU/NativeMetal).

See `STATUS.md` for current hardware bring-up status and `REPRODUCE.md` for the complete step-by-step reproduction guide (IPSW, shared APFS container, EFI assembly, boot-args, and recovery).

## Repository Layout

- `board/` — SC8280XP board profile, DTS/DTB, A690/MSM tables, kernel patches (`board/gaokun3/patches/`), and board extensions (`board/gaokun3/native/`, `display/`, `osk/`, `package/`, `storage/`)
- `efi/slbounce/` — Open-source `Gaokun3SlBounce.efi` (BSD-3-Clause) EL1-to-EL2 UEFI driver
- `firmware/` — Redistributable Qualcomm GPU & Wi-Fi firmware blobs + legacy `tcblaunch.exe` instructions
- `gpu/` — NativeMetal A690 PM4/AIR compatibility layer, kernel GPU bring-up, and display rotation shaders
- `licenses/` — Third-party upstream license texts
- `pins/` — Pinned public upstream commits (`sources.lock.toml`) and Apple OS metadata (`apple.lock.toml`)
- `tools/` — [Build and deployment commands](tools/README.md), including the [Shared.raw image builder](tools/SHARED_APFS.md)

## Quick Start

### 1. Prerequisites

- **macOS host** (Apple Silicon recommended, **full Xcode** with `xcode-select -p` pointing to `/Applications/Xcode.app/Contents/Developer` so `iig` and `migcom` are available, plus Homebrew `brew install llvm dtc` and the Rust toolchain for NativeMetal) for building the `arm64e` XNU kernel, GPU plugin, and shared APFS container.
- **Linux or macOS host** with `clang` + `lld-link` can build `Gaokun3SlBounce.efi` standalone.
- Download the official macOS 27.3 (`26C62`) IPSW (`pins/apple.lock.toml`) and set `UNIXNU_IPSW` (`26C62` and NativeMetal A690 are enabled by default).
- Download the **legacy** `tcblaunch.exe` from `https://github.com/gaokun3/packages/blob/main/platform/el2/tcblaunch.exe` (newer Windows 11 versions may not work) and place it on the tablet's EFI partition (see `firmware/README.md`).

### 2. Fetch Pinned Upstreams

```bash
make fetch
# or inspect pins without cloning:
python3 tools/fetch.py --dry-run
```

### 3. Build

Create the shared macOS image before the first kernel build. For a **64 GiB** image, use the command below. Change `64` to another whole number of GiB (minimum 22, default 36). For a raw internal partition, add `--store-guid "$STORE_GUID"` using the target macOS partition’s PARTUUID. See the [image guide](tools/SHARED_APFS.md).

```bash
python3 tools/make_shared_apfs.py --gib 64
```

```bash
make efi-pair   # optional matched Huawei loader set in .build/efi/pair
make plugin     # -> arm64e NativeMetal A690 GPU plugin
make kernel     # -> ath11k Wi-Fi core + XNU 26C62 kernel + validated p5 package
```

Existing working loaders can stay in place. For the optional BIOS 9.01 path, read the [pairing and recovery notes](efi/slbounce/README.md) first.

### 4. Deploy & Inspect Logs

For a [USB-C trial boot](docs/USB-TRIAL-BOOT.md), use the right port with the keyboard below the display. A 64 GiB image reached the desktop there. The left port stopped at disk readiness, and Wi-Fi did not turn on in the external system. Use `python3 tools/build_efi.py --usb` and `gaokun-usb-store=2` on the external EFI only. Keep the internal boot menu unchanged.

For a new layout, follow the ESP export instructions in [section 4 of the guide](REPRODUCE.md). The online commands below require the original verified partition layout.

```bash
make deploy IP=<tablet-ip>
make verify IP=<tablet-ip>
make logs   IP=<tablet-ip>
```

For advanced options (variants, `mac-update`, `--skip-wifi`, etc.), see `tools/README.md` or run `--help` on any script in `tools/`.

## License

Original code and patches in this repository are licensed under **BSD-2-Clause-Patent** (see `LICENSE`). `efi/slbounce/` is licensed under **BSD-3-Clause**. Proprietary hardware firmware in `firmware/` is not covered by `LICENSE`; see `NOTICE` and `firmware/README.md` for details.
