#!/bin/bash
# build.sh OUT_DIR: ServiceProbe.app for the iOS Simulator (arm64). SDK: a licensed iPhoneSimulator.sdk; CC, LD: clang and an ld64 that signs ad hoc
# (the kit's toolchain has both). Nothing of the SDK enters the app.
set -eu
SDK=${SDK:?set SDK to a licensed iPhoneSimulator.sdk}; CC=${CC:-clang-19}; LD=${LD:-arm64-apple-darwin-ld}; HERE=$(cd "$(dirname "$0")" && pwd); A=$1/ServiceProbe.app; ID=dev.frostline.serviceprobe
rm -rf "$A"; mkdir -p "$A"; t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
"$CC" -target arm64-apple-ios18.4-simulator -isysroot "$SDK" -fobjc-arc -O1 -c -o "$t/p.o" "$HERE/ServiceProbe.m"
python3 - "$A/Info.plist" "$t/rights.plist" "$ID" <<'P'
import plistlib, sys
info, rights, name = sys.argv[1:]
say = 'the probe asks what an ordinary app asks'
plistlib.dump({'CFBundleIdentifier': name, 'CFBundleExecutable': 'ServiceProbe', 'CFBundleName': 'ServiceProbe', 'CFBundleDisplayName': 'Service probe', 'CFBundlePackageType': 'APPL', 'CFBundleVersion': '1',
               'CFBundleShortVersionString': '1.0', 'MinimumOSVersion': '18.4', 'UIDeviceFamily': [1], 'LSRequiresIPhoneOS': True, 'CFBundleSupportedPlatforms': ['iPhoneSimulator'],
               'DTPlatformName': 'iphonesimulator', 'UILaunchScreen': {}, 'UIBackgroundModes': ['voip'], 'NSCalendarsFullAccessUsageDescription': say,
               'NSRemindersFullAccessUsageDescription': say, 'NSHealthShareUsageDescription': say, 'NSHealthUpdateUsageDescription': say,
               'NSVideoSubscriberAccountUsageDescription': say, 'NSMicrophoneUsageDescription': say}, open(info, 'wb'), fmt=plistlib.FMT_BINARY)
plistlib.dump({'application-identifier': name, 'com.apple.developer.healthkit': True, 'com.apple.developer.applesignin': ['Default'],
               'com.apple.developer.game-center': True, 'keychain-access-groups': [name]}, open(rights, 'wb'))
P
f=(); for x in Accounts AuthenticationServices CallKit CoreFoundation CoreGraphics CryptoTokenKit DeviceCheck EventKit Foundation GameKit HealthKit ScreenTime Security ShazamKit StoreKit UIKit VideoSubscriberAccount; do f+=(-framework $x); done
"$LD" -execute -arch arm64 -platform_version ios-simulator 18.4 26.5 -syslibroot "$SDK" -adhoc_codesign -sectcreate __TEXT __entitlements "$t/rights.plist" -o "$t/$ID" "$t/p.o" -lSystem -lobjc "${f[@]}"
mv "$t/$ID" "$A/ServiceProbe"   # the linker signs with the name of its output, and CallKit finds the app by its signature: it is the bundle id
echo "$A"
