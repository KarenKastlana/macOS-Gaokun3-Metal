# Tools

The commands below are the user-facing entry points. Internal helpers live under `_lib/`.

| Command | `Makefile` shortcut | Purpose |
| :--- | :--- | :--- |
| `python3 tools/fetch.py` | `make fetch` | Clone/checkout pinned public upstream repositories from `pins/sources.lock.toml` into `.build/{upstream,src}/`. Pass `--dry-run` to inspect pins. |
| `python3 tools/build_plugin.py` | `make plugin` | Build the signed `arm64e` NativeMetal A690 GPU plugin (defaults to the active M8b WindowServer configuration) and publish the latest bundle to `.build/nm_a690_plugin/`. |
| `python3 tools/build_kernel.py` | `make kernel` | Build the `ath11k` Wi-Fi core (auto-runs `make ath11k-fetch` if needed), XNU kernel (`26C62`, NativeMetal A690 enabled by default), ADT, trustcache, and validated boot package. Supports `--skip-wifi` and `--package-only`. |
| `python3 tools/deploy.py` | `make deploy` / `make logs` | Run `preflight`, `update`, `verify`, `logs`, or `mac-update` against the tablet's `p5` ESP over SSH (author-specific partition/hash checks). |
| `python3 tools/esp_export.py` | — | Assemble a generic bootable ESP directory (`EFI/`, `unixnu.toml`, Visor loader entry, `tcblaunch.exe`, optional `GK3LOG.BIN`, `SHA256SUMS`) from built artifacts; never touches a device. Recommended for third-party tablets. |
| `python3 tools/make_shared_apfs.py` | — | Build a sealed 4-volume macOS 27.3 (`26C62`) `Shared.raw` APFS image, `layout.json`, and manifest on macOS without `sudo` (validates `fsck_apfs`, `apfs_checkseal`, and `shared_apfs.inventory()` before publication, with rollback on a failed file replacement). |
| `python3 tools/nvme_esp_tool.py` | — | Build or check a 1 GiB `MAC27EFI` FAT32 image with its 4 MiB log. Check file chains for each menu slot and its requested GPU and Wi-Fi files. `verify-nvme` also checks the GPT and APFS layout read-only. Check file contents separately with `SHA256SUMS`. |

Prerequisite helpers: `make mesa` builds the pinned Mesa compiler archives; `make local-nm-rotate` regenerates the A690 rotation/UBWC4 shader artifacts consumed by `make kernel`. See `REPRODUCE.md` for the full ordered build.

To build the open-source `Gaokun3SlBounce.efi` driver separately, run `make slbounce` (or `make -C efi/slbounce`).
