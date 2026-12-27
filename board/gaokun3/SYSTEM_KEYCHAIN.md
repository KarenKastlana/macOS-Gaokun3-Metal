# System Keychain development build

This opt-in D39 profile tests the Gaokun3 AppleKeyStore service on macOS
27.3 (26C62). It is independent of the Bluetooth transport and leaves
the daily kernel candidate and boot configuration alone.

## Build

Prepare a working stable build as described in [REPRODUCE.md](../../REPRODUCE.md).
Use a separate build workspace for this experiment. Run from the repository root.

```sh
python3 -B tests/test_system_keychain.py
python3 tools/build_kernel.py --system-keychain
```

The build fetches the revision in `[system_keychain]` from
`pins/sources.lock.toml` on demand. The default UniXNU submodule stays at
its original revision. The development package is validated by digest
before the build writes `.build/native/candidate-system-keychain`.
The package directory is `.build/native/packages/<digest>/`.
The normal `candidate` marker and deploy command still select the daily build.

[AppleKeyStoreState #4](https://github.com/UniXNU/AppleKeyStoreState/pull/4)
includes the macOS system Keychain handle distinction, the configuration
query and descriptor handling. The static arm64e link needs definitions
for three optional callbacks. Board hooks delegate policy decisions to
the driver's platform defaults and discard call details. The build checks
the object target, retains the late initializer and requires all three
symbols in the resulting kernel.

## Validation boundaries

Use a disposable development Data volume with synthetic test items only.
The software implementation lacks hardware-backed protection. A second
boot entry sharing the daily Data volume would still share its keychains.
Keep the original boot entry and daily Data volume out of this test.

The build leaves service activation to the development environment.
Packaging does not enable the service, install a boot entry, or change
an account. On an isolated system configured for the
[Sheng probe](https://github.com/UniXNU/UniXNU-sheng/blob/d2e65cc112bf0b4d3e9637c8610b33b0e306f77d/package/KeyStoreProbe.cpp),
verify registration with `ioreg -r -c AppleKeyStore -d 1`.
Record the presence of the service separately from Keychain write, read,
restart and cleanup results. Test Bluetooth pairing persistence separately
on a transport-enabled build. This profile makes no claim about password
changes, FileVault, or hardware-backed storage.
