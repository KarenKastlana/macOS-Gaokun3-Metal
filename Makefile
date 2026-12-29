# Default operations never mount, update or reboot a device.
PYTHON ?= python3
PY = "$(PYTHON)" -B

.PHONY: help config check check-candidates check-apple check-cross check-images check-adsp check-iris
.PHONY: doctor rust fetch image-tools images shared shared-apfs layout ath11k-fetch image-all
.PHONY: slbounce efi efi-pair adsp-efi audio audio-hal mic-hal mesa local-rotate local-nm-rotate rotate plugin kernel package build clean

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
	@echo "  make adsp-efi          Build AdspTrial.efi using firmware/qcadsp8280.mbn"
	@echo "  make audio             Build signed arm64e GaokunAudio.driver + GaokunMic.driver (macOS)"
	@echo "  make mesa              Build pinned Mesa compiler archives"
	@echo "  make rotate            Generate A690 rotation shaders and queue inputs"
	@echo "  make plugin            Build signed arm64e NativeAdrenoMetal M9 plugin"
	@echo "  make kernel            Build ath11k, XNU 26C91 (Iris VT built-in), and boot package"
	@echo "  make package           Re-validate and package the current candidate kernel only"
	@echo "  make build             Incremental/full build against an existing .build/26C91/layout.json"
	@echo "  make image-all         From-scratch macOS build: fetch, EFI, audio, Shared.raw, Mesa, M9, kernel"
	@echo "  make clean             Remove selected intermediates (preserve caches and receipts)"

build:
	@test -f .build/26C91/layout.json || { \
		echo "Error: missing .build/26C91/layout.json."; \
		echo "  From scratch: run 'make image-all' (or 'make images REMOTE=1 && make audio && make shared-apfs')."; \
		echo "  Existing SSD: run 'make layout' to bind an existing Shared.raw first."; \
		exit 1; \
	}
	$(PY) tools/doctor.py --bootstrap-rust
	$(MAKE) check
	$(MAKE) fetch
	$(MAKE) efi
	$(MAKE) adsp-efi
	$(MAKE) audio
	$(MAKE) mesa
	$(MAKE) rotate
	$(MAKE) plugin
	$(MAKE) kernel

image-all:
	$(PY) tools/doctor.py --tools-only --bootstrap-rust
	$(MAKE) check
	$(MAKE) fetch
	$(MAKE) efi
	$(MAKE) adsp-efi
	$(MAKE) audio
	$(MAKE) images REMOTE=1
	$(MAKE) shared-apfs
	$(PY) tools/doctor.py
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
	set -- --from-cache --gib "$$gib"; \
	if [ "$$no_user" = "true" ]; then \
		set -- "$$@" --no-user; \
	else \
		if [ -n "$${MACOS_ADMIN_PASSWORD:-}" ]; then \
			GK3_EFFECTIVE_PASSWORD="$$MACOS_ADMIN_PASSWORD"; \
		else \
			GK3_EFFECTIVE_PASSWORD="$$($(PY) tools/_lib/build_config.py --get IMAGE_DEFAULT_PASSWORD)"; \
		fi; \
		export GK3_EFFECTIVE_PASSWORD; \
		set -- "$$@" --user "$$user" --real-name "$$real" --password-env GK3_EFFECTIVE_PASSWORD; \
	fi; \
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

audio: audio-hal mic-hal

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
	$(PY) tools/build_plugin.py

kernel:
	$(PY) tools/build_kernel.py $(if $(filter 1,$(SKIP_WIFI)),--skip-wifi)

package:
	$(PY) tools/build_kernel.py --package-only

clean:
	PYTHONPATH=tools/_lib $(PY) -c 'from paths import clean_generated; clean_generated()'
