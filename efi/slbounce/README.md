# Gaokun3SlBounce.efi

Open-source, standalone UEFI runtime driver (`BSD-3-Clause`) that transitions Qualcomm SC8280XP platforms (such as the Huawei MateBook E Go / `gaokun3`, including OEM BIOS 9.01) from EL1 to EL2 at `ExitBootServices()` via the Qualcomm Secure Launch SMC interface (`0xC3000001`) before `DarwinBoot.efi` launches XNU.

Based on the Secure Launch protocol documented and implemented in [TravMurav/slbounce](https://github.com/TravMurav/slbounce).

## Build

Requires LLVM (`clang` and `lld-link`, e.g. `brew install llvm` on macOS or `apt install clang lld` on Linux) — no EDK2 or `gnu-efi` tree needed:

```bash
make -C efi/slbounce
```

Output binary: `.build/efi/slbounce/Gaokun3SlBounce.efi` (AArch64 PE32+ EFI Runtime Driver with a 4 KiB-aligned, 8 KiB `.text.Sl` bounce window and resident 2 KiB-aligned `sl_el2_park_vectors` published in both `VBAR_EL2` and `TPIDR_EL2`).

## Runtime Requirement

Place a **legacy** `tcblaunch.exe` binary on the EFI System Partition (`\EFI\UniXNU\Drivers\tcblaunch.exe`, `\EFI\UniXNU\tcblaunch.exe`, or `\tcblaunch.exe`) — newer Windows 11 ARM64 versions may not work with the EL2 bounce. You can download the verified legacy binary from `https://github.com/gaokun3/packages/blob/main/platform/el2/tcblaunch.exe` (see `firmware/README.md`). Load `Gaokun3SlBounce.efi` before `DarwinBoot.efi` in `EFI/UniXNU/unixnu.toml`.

## Qualcomm QHEE / OEM BIOS Invariants

- Do not filter on `SystemTable->FirmwareVendor`: OEM BIOSes (such as Huawei BIOS 9.01) report OEM vendor strings instead of `"Qualcomm"`; `SL_CMD_IS_AVAILABLE` authoritatively probes QHEE.
- Unpack `tcblaunch.exe` PE headers and sections by `VirtualAddress` into a 2 MiB `EfiLoaderData` buffer; QHEE verifies the unpacked image, not raw file offsets.
- Embed `sl_el2_ctx_t` inline at `sl_tz_data_t + 0x68` (`tcblaunch.exe` passes `x0 = tz_data + 0x68` directly to `sl_el2_entry`).
- Never read or flush `tz_data` or `tcb_buf` after `SL_CMD_PREPARE`: QHEE removes both from HLOS Stage-2 page tables during `SL_CMD_PREPARE`, so any subsequent EL1 access or `dc civac` causes an immediate Stage-2 Data Abort.
