#!/bin/bash
# frostline canon4.3: build one receipt-provisioned runtime-additions dylib from runtime/ui-runtime-inputs/guards/.
#   build_guard.sh SOURCE.m INSTALL_NAME OUT.dylib [EXTRA.S|EXTRA.c ...]   (canon/stack/kit/build_ours.py runs it; ours.lock.json
#   names each guard's sources)
# canon4.4: optional assembly sources (no ObjC flags; lab 3 addtls19.py) are linked after SOURCE.m's object.
# lab 3 0235: GUARD_FRAMEWORKS="Metal QuartzCore CoreGraphics" links extra frameworks (unset: the same link line as before).
# The same toolchain and flags as lab 3's make_init_guard.sh / addmap18.py (iOS simulator 15.1 target, -O2).
# Every tool is named, none has a default (canon/stack/kit/build_ours.py sets them from ours.lock.json's toolchain):
#   CLANG  Swift 6.3.3's clang   LD  cctools-port's ld64   SDK  your iPhoneSimulator SDK (Apple's; never in the tree)
set -euo pipefail
SRC="$1"; NAME="$2"; OUT="$3"; shift 3
for v in CLANG LD SDK; do [ -n "${!v:-}" ] || { echo "build_guard.sh: set $v (see the header)" >&2; exit 2; }; done
OBJ="${OUT%.dylib}.o"
"$CLANG" -target arm64-apple-ios15.1-simulator -isysroot "$SDK" \
  -fobjc-arc -fblocks -O2 -c "$SRC" -o "$OBJ"
EXTRA=()
for S in "$@"; do
  X="${OUT%.dylib}.$(basename "$S").o"
  "$CLANG" -target arm64-apple-ios15.1-simulator -isysroot "$SDK" -O2 -c "$S" -o "$X"
  EXTRA+=("$X")
done
SDKV=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["Version"])' "$SDK/SDKSettings.json")   # the header names the SDK that was used
"$LD" -dylib -arch arm64 -platform_version ios-simulator 15.1 "$SDKV" -syslibroot "$SDK" \
  -install_name "$NAME" -o "$OUT" "$OBJ" "${EXTRA[@]}" -framework Foundation $(for f in ${GUARD_FRAMEWORKS:-}; do printf -- "-framework %s " "$f"; done) -lobjc -lSystem
sha256sum "$OUT"
