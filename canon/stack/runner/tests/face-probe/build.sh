#!/bin/bash
# build.sh OUT_DIR: FaceProbe.app (UIKit) for the iOS Simulator (arm64), and FaceNotes.app (SwiftUI) when SWIFTC is set. SDK: a licensed
# iPhoneSimulator.sdk; CC, LD: clang and an ld64 that signs ad hoc (the kit's toolchain has both). Nothing of the SDK enters the apps.
set -eu
SDK=${SDK:?set SDK to a licensed iPhoneSimulator.sdk}; CC=${CC:-clang-19}; LD=${LD:-arm64-apple-darwin-ld}; HERE=$(cd "$(dirname "$0")" && pwd)
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
app() {   # NAME TITLE MINIMUM_IOS OBJECT LD_ARGS...
  local name=$1 title=$2 least=$3 object=$4 a=$OUT/$1.app id; id=dev.frostline.$(printf %s "$1" | tr '[:upper:]' '[:lower:]'); shift 4
  rm -rf "$a"; mkdir -p "$a"
  python3 -I - "$a/Info.plist" "$t/rights.plist" "$id" "$name" "$title" "$least" <<'PY'
import plistlib, sys
info, rights, ident, name, title, least = sys.argv[1:]
plistlib.dump({'CFBundleIdentifier': ident, 'CFBundleExecutable': name, 'CFBundleName': name, 'CFBundleDisplayName': title, 'CFBundlePackageType': 'APPL', 'CFBundleVersion': '1',
               'CFBundleShortVersionString': '1.0', 'MinimumOSVersion': least, 'UIDeviceFamily': [1, 2], 'LSRequiresIPhoneOS': True, 'CFBundleSupportedPlatforms': ['iPhoneSimulator'],
               'DTPlatformName': 'iphonesimulator', 'UILaunchScreen': {}, 'NSFaceIDUsageDescription': 'The probe opens its notes with your face.',
               'UISupportedInterfaceOrientations': ['UIInterfaceOrientationPortrait', 'UIInterfaceOrientationLandscapeLeft', 'UIInterfaceOrientationLandscapeRight']}, open(info, 'wb'), fmt=plistlib.FMT_BINARY)
plistlib.dump({'application-identifier': ident, 'keychain-access-groups': [ident]}, open(rights, 'wb'))
PY
  "$LD" -execute -arch arm64 -platform_version ios-simulator "$least" 26.5 -syslibroot "$SDK" -adhoc_codesign -sectcreate __TEXT __entitlements "$t/rights.plist" -o "$t/$id" "$object" -lSystem -lobjc "$@"
  mv "$t/$id" "$a/$name"; echo "$a"
}
OUT=$1; f=(); for x in CoreFoundation CoreGraphics Foundation LocalAuthentication Security UIKit; do f+=(-framework "$x"); done
"$CC" -target arm64-apple-ios17.0-simulator -isysroot "$SDK" -fobjc-arc -O1 -Wall -Wno-arc-performSelector-leaks -c -o "$t/p.o" "$HERE/FaceProbe.m"
app FaceProbe 'Face probe' 17.0 "$t/p.o" "${f[@]}"
[ -n "${SWIFTC:-}" ] || exit 0
usr=$(dirname "$(dirname "$(readlink -f "$SWIFTC")")"); mkdir "$t/res"   # a Swift for Linux has its own headers in there, which are not the SDK's
ln -s "$usr/lib/swift/host" "$t/res/host"; ln -s "$(ls -d "$usr"/lib/clang/* | tail -1)" "$t/res/clang"
"$SWIFTC" -resource-dir "$t/res" -module-cache-path "$t/modules" -target arm64-apple-ios26.0-simulator -sdk "$SDK" -parse-as-library -O -module-name FaceNotes -c -o "$t/n.o" "$HERE/FaceNotes.swift"
app FaceNotes 'Face notes' 26.0 "$t/n.o" -L"$SDK/usr/lib/swift" -rpath /usr/lib/swift -lswiftCore "${f[@]}" -framework SwiftUI
