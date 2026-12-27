# External USB-C Trial Boot (`gaokun-usb-store=1`)

This guide covers booting macOS on HUAWEI MateBook E Go (`gaokun3`) from an external USB-C flash drive or SSD without repartitioning the internal NVMe drive.

## Safety Model

- **Opt-in only**: USB external root storage is disabled by default. It activates only when `gaokun-usb-store=1` is present in `unixnu.toml` boot-args **and** internal NVMe probing terminates early with no matching `"macOS"` partition (`no-shared-store`, `absent`, `link`, or `class`) before internal storage handoff.
- **No silent fallback on internal corruption**: If an internal `"macOS"` partition exists but fails layout, GPT, or `NXSB` checks (`layout-mismatch`, `wrong-shared-store`, `bad-nxsb`, `overlap`), the kernel refuses to fall back silently.
- **Port ownership & coexistence**: `usb0-c0` and `usb1-c1` are coordinated via an atomic CAS ownership table (`GaokunUsb.h` / `GaokunNvme.cpp` / `GaokunCover.cpp`). The USB-C port serving `/Shared.raw` stays owned by `GaokunUsbStore`; the unused external USB-C port remains free for `GaokunCover::publishExternalUsbC()` under native `AppleUSBXHCI`.
- **DMA & SMMU isolation**:
  - `GaokunUsbStore` allocates an idle `APPS_SMMU` bank strictly from `CB102..119` (explicitly reserving `CB100` for Cover/USB-C and `CB101` for Iris video, plus firmware banks `CB120..127`).
  - Stage-1 translation uses a 3-level 4 KiB page table (`T0SZ=28`) mapping **only** the 256 KiB DMA arena with `UXN|PXN|ISH|RW`.
  - On failed probe or teardown, DMA buffers and page tables are freed only after xHCI halt/reset (`HCH=1`, `HCRST=0`, `CNR=0`) and SMMU `S2CR`/`SCTLR`/`TLBSTATUS` restoration are confirmed; otherwise the buffers remain pinned and the port is permanently quarantined.

- **Flush & integrity semantics**:
  - `doSynchronizeCache()` issues SCSI `SYNCHRONIZE CACHE(10)` and validates command/transport status plus `REQUEST SENSE`. Only confirmed `GOOD` completion (or verified `ILLEGAL REQUEST` on devices without a write cache, plus a single retry on `UNIT ATTENTION`) returns `kIOReturnSuccess`; transport failures, phase errors, timeouts, or medium/hardware errors propagate `kIOReturnIOError`.
  - ExFAT `/Shared.raw` discovery validates the complete directory entry-set checksum, rejects cyclic/overlapping/out-of-range cluster chains, and presents a dual-CRC virtual GPT verified by `GaokunNvme::probeGptQueue()` (exact `storeGuid`, `storeId`, `kSharedImageSectors`, and `NXSB` checks) before publishing the block device.

## USB Drive Layout

Partition an external USB-C flash drive or SSD (64 GB or larger) as GPT with two partitions:

1. **Partition 1 (`MAC27EFI`, FAT32 ESP, >= 512 MiB)**:
   Exported with `tools/esp_export.py` plus `WIFI_FW/*`, `tcblaunch.exe`, and `gaokun-usb-store=1` added alongside the standard `gaokun-nvme=9 gaokun-nvme-rw=1` boot-args in `unixnu.toml`.
2. **Partition 2 (`GK3DATA`, ExFAT)**:
   Contains `/Shared.raw` in the root directory, matching the exact `.build/26C62/layout.json` (`bytes`, `store_guid`, `container`, and volume UUIDs) compiled into the kernel package on Partition 1.

## Booting

1. Power on the tablet and hold `F12` (or `Volume Up`) to open the Huawei UEFI boot menu.
2. Select the external USB drive (`EFI/BOOT/BOOTAA64.EFI`).
3. Internal NVMe partitions (Windows, Linux, Huawei OEM recovery) are never written during USB trial boot.
4. To return to the existing OS, power off and unplug the USB drive.
