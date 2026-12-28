# Default operations never mount, update or reboot a device.
PYTHON ?= python3
PY = "$(PYTHON)" -B

.PHONY: help config check check-candidates check-apple check-cross check-images check-adsp check-iris
.PHONY: doctor rust fetch image-tools images shared shared-apfs layout ath11k-fetch
.PHONY: slbounce efi efi-pair adsp-efi audio-hal mic-hal mesa local-rotate local-nm-rotate rotate plugin kernel package build clean

help:
	@echo "macos-gaokun3 (dev / macOS 27.3.1 26C91) — reproducible build targets"
	@echo "  make check             Offline Python unit tests and sanitized C/C++ host suites"
	@echo "  make check-apple       Build, sign and dyld-check arm64e OSK (macOS or iDroid)"
	@echo "  make check-cross       Cross-compile XNU asm, Adreno PM4 and M9 Rust on Linux"
	@echo "  make config            Show resolved build.env / build.local.env / env configuration"
	@echo "  make doctor            Preflight tools, firmware, and 26C91 inputs without downloads"
	@echo "  make fetch             Clone/checkout pinned upstreams into .build/{upstream,src}/"
	@echo "  make image-tools       Fetch IPSW and shared APFS helper pins only"
	@echo "  make images            Verify local 26C91 IPSW (REMOTE=1 for Apple HTTP range fetch)"
	@echo "  make shared-apfs       Build rootless 4-volume Shared.raw + layout.json (macOS)"
	@echo "  make shared            Assemble Shared.raw from Data.dbr + three DMGs (macOS)"
	@echo "  make layout            Bind an existing Shared.raw to target.json offline"
	@echo "  make check-images      Disposable macOS 4-volume APFS smoke test"
	@echo "  make slbounce          Compile standalone ARM64 Gaokun3SlBounce.efi (Linux/macOS)"
	@echo "  make efi               Build matched UniXNU + DarwinBoot + SlBounce EFI set (Linux/macOS)"
	@echo "  make adsp-efi          Build AdspTrial.efi using firmware/qcadsp8280.mbn (override with ADSP_FW=...)"
	@echo "  make audio-hal         Build signed arm64e GaokunAudio.driver CoreAudio HAL (macOS)"
	@echo "  make mic-hal           Build signed arm64e GaokunMic.driver CoreAudio HAL (macOS)"
	@echo "  make mesa              Build pinned Mesa compiler archives"
	@echo "  make rotate            Generate A690 rotation shaders and queue inputs"
	@echo "  make plugin            Build signed arm64e NativeAdrenoMetal M9 plugin"
	@echo "  make kernel            Build ath11k, XNU 26C91 (--iris-vt by default), and boot package"
	@echo "  make package           Re-validate and package the current candidate kernel only"
	@echo "  make build             End-to-end preflight, tests, fetch, EFI, Mesa, M9 and kernel"
	@echo "  make clean             Remove selected intermediates (preserve caches and receipts)"

build:
	$(PY) tools/doctor.py --bootstrap-rust
	$(MAKE) check
	$(MAKE) fetch
	$(MAKE) slbounce
	$(MAKE) mesa
	$(MAKE) rotate
	$(MAKE) plugin
	$(MAKE) kernel

config:
	$(PY) tools/_lib/build_config.py --json

doctor:
	$(PY) tools/doctor.py

rust:
	PYTHONPATH=tools/_lib $(PY) -c 'from toolchain import install_rust; install_rust()'

fetch:
	$(PY) tools/fetch.py

image-tools:
	$(PY) tools/fetch.py --images

images: image-tools
	$(PY) tools/_lib/prepare_images.py $(if $(filter 1,$(REMOTE)),--remote)

shared:
	$(PY) tools/storage.py assemble

shared-apfs:
	@set -e; \
	gib=$$($(PY) tools/_lib/build_config.py --get IMAGE_SIZE_GIB); \
	user=$$($(PY) tools/_lib/build_config.py --get IMAGE_USERNAME); \
	real=$$($(PY) tools/_lib/build_config.py --get IMAGE_REAL_NAME); \
	no_user=$$($(PY) tools/_lib/build_config.py --get IMAGE_NO_USER); \
	portable=$$($(PY) tools/_lib/build_config.py --get IMAGE_PORTABLE_GPT); \
	set -- --gib "$$gib"; \
	if [ "$$portable" = "true" ]; then set -- "$$@" --portable; fi; \
	if [ "$$no_user" = "true" ]; then set -- "$$@" --no-user; else set -- "$$@" --user "$$user" --real-name "$$real"; fi; \
	$(PY) tools/make_shared_apfs.py "$$@" $(SHARED_APFS_ARGS)

layout:
	$(PY) tools/storage.py bind

check:
	$(PY) tests/check_rework.py

check-candidates: check

check-apple:
	$(PY) tools/_lib/osk.py

check-cross:
	$(PY) tests/check_cross.py

check-images:
	$(PY) tests/apfs_smoke.py

check-adsp:
	$(PY) tests/check_adsp.py

check-iris:
	$(PY) tests/check_iris.py

ath11k-fetch:
	PYTHONPATH=tools/_lib $(PY) tools/_lib/wifi/ath11k.py --fetch

slbounce:
	$(MAKE) -C efi/slbounce

efi:
	$(PY) tools/build_efi.py

efi-pair: efi

adsp-efi:
	$(PY) tools/build_adsp_efi.py $(if $(ADSP_FW),--firmware "$(ADSP_FW)")

audio-hal:
	$(PY) tools/build_audio_hal.py

mic-hal:
	$(PY) tools/build_audio_hal.py --microphone

mesa:
	$(PY) tools/_lib/bootstrap_mesa.py

local-rotate:
	$(PY) tools/_lib/rotate_gpu.py

local-nm-rotate: local-rotate
	$(PY) tools/_lib/nm_air_a690.py --rotate --queue

rotate: local-nm-rotate

plugin:
	$(PY) tools/build_plugin.py --ws-gmem --ws-capture-fix --sync-video-planes

kernel:
	$(PY) tools/build_kernel.py --iris-vt $(if $(filter 1,$(SKIP_WIFI)),--skip-wifi)

package:
	$(PY) tools/build_kernel.py --package-only

clean:
	PYTHONPATH=tools/_lib $(PY) -c 'from paths import clean_generated; clean_generated()'
