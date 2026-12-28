#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Same ad-hoc build in a checkout, a minimal Darwin guest or the kernel packager.
set -eu
cd "$(dirname "$0")"
case "${1:-}" in
    --check)
        out=$(mktemp -d)
        trap 'rm -rf "$out"' EXIT
        ;;
    /*) out=$1 ;;
    *) echo "usage: sh build.sh --check | /absolute/scratch/directory" >&2; exit 2 ;;
esac

bin=$out/gaokun-osk
sdk=$(xcrun --sdk macosx --show-sdk-path)
xcrun --sdk macosx clang -target arm64e-apple-macos14.0 -isysroot "$sdk" \
    -fobjc-arc -fblocks -O2 -Wall -Wextra -Werror gaokun-osk.m \
    -framework CoreFoundation -framework Foundation -framework AppKit \
    -framework CoreGraphics -framework IOKit -o "$bin"
cat > "$out/agent.entitlements" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>com.apple.private.accessibility.visuals</key>
	<true/>
</dict>
</plist>
PLIST
codesign --force --sign - --identifier org.gaokun3.osk --entitlements "$out/agent.entitlements" --timestamp=none "$bin"
if [ "$1" = --check ]; then
    codesign -dvvv "$bin" 2>&1 | grep -F 'thin (arm64e)'
    codesign --verify --strict "$bin"
    xcrun dyld_info -validate_only "$bin"
    echo 'PASS arm64e OSK compile, link, ad-hoc signature and dyld validation'
fi
