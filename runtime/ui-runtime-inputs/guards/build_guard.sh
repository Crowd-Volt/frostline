#!/bin/bash
# frostline canon4.3: build one receipt-provisioned runtime-additions dylib from runtime/ui-runtime-inputs/guards/.
#   build_guard.sh SOURCE.m INSTALL_NAME OUT.dylib [EXTRA.S ...]
# canon4.4: optional assembly sources (no ObjC flags; lab 3 addtls19.py) are linked after SOURCE.m's object.
# lab 3 0235: GUARD_FRAMEWORKS="Metal QuartzCore CoreGraphics" links extra frameworks (unset: the same link line as before).
# The same toolchain and flags as lab 3's make_init_guard.sh / addmap18.py (iOS simulator 15.1 target, SDK 26.5, -O2).
set -euo pipefail
SRC="$1"; NAME="$2"; OUT="$3"; shift 3
T=${FROSTLINE_NATIVE_BUILD:?set it to the native-build tree (guard toolchain and simulator SDK)}
SDK=$T/.local/apple/sdk/iPhoneSimulator.sdk
OBJ="${OUT%.dylib}.o"
"$T/tools/swift-6.3.3-RELEASE-ubuntu24.04-aarch64/usr/bin/clang" -target arm64-apple-ios15.1-simulator -isysroot "$SDK" \
  -fobjc-arc -fblocks -O2 -c "$SRC" -o "$OBJ"
EXTRA=()
for S in "$@"; do
  X="${OUT%.dylib}.$(basename "$S").o"
  "$T/tools/swift-6.3.3-RELEASE-ubuntu24.04-aarch64/usr/bin/clang" -target arm64-apple-ios15.1-simulator -isysroot "$SDK" -O2 -c "$S" -o "$X"
  EXTRA+=("$X")
done
"$T/tools/cctools/bin/arm64-apple-darwin-ld" -dylib -arch arm64 -platform_version ios-simulator 15.1 26.5 -syslibroot "$SDK" \
  -install_name "$NAME" -o "$OUT" "$OBJ" "${EXTRA[@]}" -framework Foundation $(for f in ${GUARD_FRAMEWORKS:-}; do printf -- "-framework %s " "$f"; done) -lobjc -lSystem
sha256sum "$OUT"
