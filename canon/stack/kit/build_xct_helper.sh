#!/bin/bash
# build_xct_helper.sh STACK: build stack/xct/libFrostlineXCTConfig2.dylib from stack/xct/xctconfig2.m and check it against
# stack/xct/helper.json (source sha256 first, then the built dylib's).
#
# swift-6.3.3 clang -O1 for arm64 iOS simulator 15.1, cctools ld64 against the simulator SDK ours.lock.json names. The relative source
# name is part of the output, so the source is compiled as ./xctconfig2.m.
#
#   FROSTLINE_NATIVE_BUILD  the native-build folder: tools/swift-6.3.3-RELEASE-ubuntu24.04-aarch64 (public, pinned in
#                           runtime/arm-bootstrap/inputs.lock.json), tools/build-cctools/ld64/src/ld/ld (cctools-port, built from
#                           source) and .local/apple/sdk/iPhoneSimulator.sdk
#   XCT_CLANG, XCT_LD, XCT_SDK  override one of the three
#
# The SDK is Apple's. It is never in the tree, a kit or a release asset: the builder gets it from Apple with their own Apple ID
# (Xcode, or the SDK download Apple offers). The dylib built here contains Frostline code only.
set -euo pipefail
STACK=$(cd "${1:?usage: build_xct_helper.sh STACK}" && pwd)
NB=${FROSTLINE_NATIVE_BUILD:-}
CL=${XCT_CLANG:-$NB/tools/swift-6.3.3-RELEASE-ubuntu24.04-aarch64/usr/bin/clang}
LD=${XCT_LD:-$NB/tools/build-cctools/ld64/src/ld/ld}
SDK=${XCT_SDK:-$NB/.local/apple/sdk/iPhoneSimulator.sdk}
for t in "$CL" "$LD"; do [ -x "$t" ] || { echo "build_xct_helper: no tool at $t (set FROSTLINE_NATIVE_BUILD or XCT_CLANG/XCT_LD)" >&2; exit 2; }; done
[ -d "$SDK" ] || { echo "build_xct_helper: no simulator SDK at $SDK (Apple's; see the header)" >&2; exit 2; }
pin() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$STACK/xct/helper.json" "$1"; }
SRC=$STACK/xct/$(pin source); OUT=$STACK/xct/$(pin dylib)
[ "$(sha256sum < "$SRC" | cut -c1-64)" = "$(pin source_sha256)" ] || { echo "build_xct_helper: $SRC is not the pinned source" >&2; exit 3; }
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
cp "$SRC" "$W/xctconfig2.m"
cd "$W"
"$CL" -target arm64-apple-ios15.1-simulator -isysroot "$SDK" -fobjc-arc -fblocks -O1 -Wall -Wno-unused-function -c xctconfig2.m -o x.o
SDKV=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["Version"])' "$SDK/SDKSettings.json")   # the header names the SDK that was used
"$LD" -dylib -install_name /usr/lib/libFrostlineXCTConfig.dylib -arch arm64 -platform_version ios-simulator 15.1 "$SDKV" -syslibroot "$SDK" \
  -undefined error -twolevel_namespace x.o -o x.dylib -lSystem -lobjc -framework Foundation -framework CoreFoundation 2>&1 \
  | { grep -v "static initializer" || true; }
got=$(sha256sum < x.dylib | cut -c1-64)
[ "$got" = "$(pin sha256)" ] || { echo "build_xct_helper: built $got, the pin is $(pin sha256); $OUT left as it was" >&2; exit 4; }
install -m 0644 x.dylib "$OUT"
echo "built $OUT $got"
