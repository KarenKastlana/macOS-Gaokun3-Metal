# Local accounts on macOS 27.3.1 (26C91)

The five-volume build uses a software key store so accounts created in System Settings can save their local password and sign in after a restart. The original administrator and a new standard user both retained SecureToken on the test tablet. This test covers local login. Apple Account sign-in remains unresolved.

## Security and updates

- The tablet has no Apple Secure Enclave. Software SecureToken does not provide hardware-backed protection. FileVault is unsupported. Do not use this image to store sensitive credentials.
- Keep the original device identity, Data and Preboot together. Other installations must generate their own identity. Never distribute a personalized EFI backup.
- Back up data before updating. Use a matching EFI package for an existing installation. An older kernel may be unable to read items created by the newer key store. An EFI rollback does not undo account changes.
- An account created without a usable password record on an older build may still need recovery. Keep a working administrator. Do not delete the account, reset its keychain or remove APFS records as part of an upgrade.

## Build and verification

`make kernel` selects the service when the layout includes Preboot. The existing
`python3 tools/build_kernel.py --system-keychain` command uses the same implementation and writes a separate `candidate-system-keychain` marker for testing. Pass that marker's digest to `tools/esp_export.py --package` when exporting a test candidate. The normal image workflow uses the daily marker.

The driver comes from [Piano's account service](https://github.com/lenzhang/UniXNU-xiaomipad8pro/tree/413466e9bf64c5d982bb1553d427788f4288d7a5/package/AppleKeyStoreState), which credits [OnePlus #294](https://github.com/yzddmr6/onepluspad-2pro-macos/pull/294) and UniXNU in its upstream notes. The build pins the source, binds the driver to the verified 26C91 provider and checks the resulting symbols. The EFI image check verifies the paired boot arguments, kernel and APFS storage declaration. See [Y700 #13](https://github.com/chenyuhao0628/legion-y700-gen4-macos/issues/13) for the relevant board configuration.

Run `python3 -B tests/test_system_keychain.py` for host checks. On a disposable installation, create a standard user from Users & Groups. Enter the password only in the system UI. Sign in, restart, then sign in directly as that user. Confirm the service is active and both users are registered. Never include passwords, key material or full user records in a test report.

```sh
ioreg -r -c AppleKeyStore -d 1 | head -1
sysadminctl -secureTokenStatus "$(id -un)"
diskutil apfs listUsers /System/Volumes/Data | head -1
```

The [Chromium compatibility setting](../../REPRODUCE.md#浏览器兼容设置) has a separate purpose. A working local login does not ensure that the passkey agent can launch.
