#!/bin/bash
# build.sh OUT_DIR: Told.app (SwiftUI, or UIKit with a scene delegate: -style scene) for the iOS Simulator (arm64). SDK: a licensed iPhoneSimulator.sdk;
# SWIFTC, LD: a Swift compiler and an ld64 that signs ad hoc. Nothing of the SDK enters the app.
set -eu
SDK=${SDK:?set SDK to a licensed iPhoneSimulator.sdk}; SWIFTC=${SWIFTC:?set SWIFTC to a swiftc}; LD=${LD:-arm64-apple-darwin-ld}; HERE=$(cd "$(dirname "$0")" && pwd)
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
a=$1/Told.app; rm -rf "$a"; mkdir -p "$a"
usr=$(dirname "$(dirname "$(readlink -f "$SWIFTC")")"); mkdir "$t/res"   # a Swift for Linux has its own headers in there, which are not the SDK's
ln -s "$usr/lib/swift/host" "$t/res/host"; ln -s "$(ls -d "$usr"/lib/clang/* | tail -1)" "$t/res/clang"
"$SWIFTC" -resource-dir "$t/res" -module-cache-path "$t/modules" -target arm64-apple-ios26.0-simulator -sdk "$SDK" -swift-version 5 -parse-as-library -wmo -Onone \
  -module-name Told -c -o "$t/told.o" "$HERE/Told.swift"
f=(); for x in Contacts CoreLocation Foundation SwiftUI UIKit UserNotifications; do f+=(-framework "$x"); done
"$LD" -execute -arch arm64 -platform_version ios-simulator 26.0 26.5 -syslibroot "$SDK" -adhoc_codesign -ObjC -o "$a/Told" "$t/told.o" -L"$SDK/usr/lib/swift" -rpath /usr/lib/swift \
  -lSystem -lobjc -lswiftCore "${f[@]}"
python3 -I - "$a/Info.plist" <<'PY'
import plistlib, sys
plistlib.dump({'CFBundleIdentifier': 'dev.frostline.told', 'CFBundleExecutable': 'Told', 'CFBundleName': 'Told', 'CFBundlePackageType': 'APPL', 'CFBundleVersion': '1',
               'CFBundleShortVersionString': '1.0', 'MinimumOSVersion': '26.0', 'UIDeviceFamily': [1, 2], 'LSRequiresIPhoneOS': True, 'CFBundleSupportedPlatforms': ['iPhoneSimulator'],
               'DTPlatformName': 'iphonesimulator', 'UILaunchScreen': {}, 'UIApplicationSceneManifest': {'UIApplicationSupportsMultipleScenes': False},
               'NSLocationWhenInUseUsageDescription': 'The probe asks for it.', 'NSContactsUsageDescription': 'The probe asks for it.',
               'UISupportedInterfaceOrientations': ['UIInterfaceOrientationPortrait']}, open(sys.argv[1], 'wb'), fmt=plistlib.FMT_BINARY)
PY
echo "$a"
