# Default operations never mount, update or reboot a device.
PYTHON ?= python3
PY = "$(PYTHON)" -B

.PHONY: help config check check-candidates check-apple check-cross check-images check-adsp check-iris
.PHONY: doctor rust fetch image-tools images shared shared-apfs layout ath11k-fetch image-all flash-pack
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
	@echo "  make kernel            Build ath11k, XNU 26C91 (Iris VT decode + encode), and boot package"
	@echo "  make package           Re-validate and package the current candidate kernel only"
	@echo "  make build             Incremental/full build against an existing .build/26C91/layout.json"
	@echo "  make image-all         From-scratch macOS build: fetch, EFI, audio, Shared.raw, Mesa, M9, kernel"
	@echo "  make flash-pack        Package a completed local image for Linux flashing (no device access)"
	@echo "  make clean             Remove selected intermediates (preserve caches and receipts)"

# Same build graph for a new image and for an existing APFS layout.
build image-all:
	@test "$@" = image-all || test -f .build/26C91/layout.json || { \
		echo "Missing .build/26C91/layout.json. Run 'make image-all' for a new image or 'make layout' to bind an existing one."; \
		exit 1; \
	}
	$(PY) tools/doctor.py $(if $(filter image-all,$@),--tools-only) --bootstrap-rust
	$(MAKE) check
	$(MAKE) fetch
	$(MAKE) efi
	$(MAKE) adsp-efi
	$(MAKE) audio
	$(if $(filter image-all,$@),$(MAKE) images REMOTE=1)
	$(if $(filter image-all,$@),$(MAKE) shared-apfs)
	$(if $(filter image-all,$@),$(PY) tools/doctor.py)
	$(MAKE) mesa
	$(MAKE) rotate
	$(MAKE) plugin
	$(MAKE) kernel

# Build in a new directory. Never overwrite a previous pack or write a device.
flash-pack:
	@set -eu; umask 077; \
	dest=.build/local-flash-pack; test ! -e "$$dest" && test ! -L "$$dest" || { echo "Move $$dest first."; exit 1; }; \
	stage=$$(mktemp -d .build/pack.XXXXXXXX); trap 'rm -rf "$$stage"' EXIT; \
	url=$$($(PY) tools/_lib/build_config.py --get TCBLAUNCH_URL); \
	sha=$$($(PY) tools/_lib/build_config.py --get TCBLAUNCH_SHA256); \
	curl -fLsS --retry 3 "$$url" -o "$$stage/tcblaunch.exe"; \
	printf '%s  %s\n' "$$sha" "$$stage/tcblaunch.exe" | shasum -a 256 -c -; \
	guid=$$($(PY) -c 'import json; print(json.load(open(".build/26C91/layout.json"))["esp_guid"])'); \
	$(PY) tools/esp_export.py --efi-dir .build/efi/pair --tcblaunch "$$stage/tcblaunch.exe" --esp-partuuid "$$guid" --output "$$stage/esp"; \
	$(PY) tools/_lib/esp_fat.py "$$stage/esp" "$$stage/MAC27EFI.img"; \
	out="$$stage/out"; mkdir "$$out"; \
	cp .build/26C91/layout.json .build/26C91/manifest.json tools/flash-gaokun3.sh tools/identity.py tools/grow_apfs.py "$$out/"; \
	chmod +x "$$out"/*.py "$$out"/flash-gaokun3.sh; \
	zstd -q -T0 -9 "$$stage/MAC27EFI.img" -o "$$out/MAC27EFI.img.zst"; \
	(cd "$$out" && shasum -a 256 * > SHA256SUMS); \
	zstd -q -T0 -3 .build/26C91/Shared.raw -o "$$out/Shared.raw.zst"; \
	(cd "$$out" && shasum -a 256 Shared.raw.zst > Shared.raw.zst.sha256); \
	mv "$$out" "$$dest"; echo "Local flash pack: $$dest"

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
