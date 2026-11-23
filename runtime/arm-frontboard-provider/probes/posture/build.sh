#!/bin/bash
# lab 3 v189: build FLPostureProbe.app and stage it as a frostline generic app input. Args: SRC_DIR OUT_DIR
# (licensed local SDK as lab 3 v75's buildapp75.sh; nothing from it enters the output)
set -eu
SDK=${SDK:?set SDK to a licensed iPhoneSimulator.sdk}; SRC=$1; OUT=$2
A=$OUT/build/FLPostureProbe.app; rm -rf $OUT/build; mkdir -p $A
clang-19 -target arm64-apple-ios15.0-simulator -isysroot $SDK -iframework $SDK/System/Library/SubFrameworks -fobjc-arc -O1 -c $SRC/FLPostureProbe.m -o $OUT/build/flp.o
ld64.lld-19 -arch arm64 -platform_version ios-simulator 15.0 26.5 -syslibroot $SDK $OUT/build/flp.o -framework UIKit -framework Foundation -lobjc -lSystem -o $A/FLPostureProbe
rm $OUT/build/flp.o
python3 -B - $A $OUT <<'PY'
import plistlib, sys, json, hashlib, os, shutil
from pathlib import Path
a, out = Path(sys.argv[1]), Path(sys.argv[2])
d = dict(CFBundleExecutable='FLPostureProbe', CFBundleIdentifier='dev.frostline.lab3.postureprobe', CFBundlePackageType='APPL', CFBundleName='FLPostureProbe',
         CFBundleVersion='1', CFBundleShortVersionString='1.0', MinimumOSVersion='15.0', UIDeviceFamily=[1], LSRequiresIPhoneOS=True,
         CFBundleSupportedPlatforms=['iPhoneSimulator'], UILaunchScreen={},
         UIApplicationSceneManifest={'UIApplicationSupportsMultipleScenes': False})
(a / 'Info.plist').write_bytes(plistlib.dumps(d))
inp = out / 'input'; shutil.rmtree(inp, ignore_errors=True); (inp / 'expanded').mkdir(parents=True)
shutil.copytree(a, inp / 'expanded' / a.name)
ents = []
for p in sorted((inp / 'expanded' / a.name).iterdir()):
    b = p.read_bytes(); ents.append({'bytes': len(b), 'kind': 'file', 'mode': p.stat().st_mode & 0o777, 'path': p.name, 'sha256': hashlib.sha256(b).hexdigest()})
r = {'app': str(a), 'app_name': a.name, 'bundle_id': d['CFBundleIdentifier'], 'embedded_js_bundle': False, 'entries': ents,
     'executable': 'FLPostureProbe', 'kind': 'frostline-generic-simulator-app-input', 'minimum_os': '15.0',
     'note': 'lab 3 v189 posture probe (scene regions)', 'platforms': ['iPhoneSimulator'], 'version': '1.0'}
(inp / 'receipt.json').write_text(json.dumps(r, indent=1, sort_keys=True))
print(hashlib.sha256((inp / 'receipt.json').read_bytes()).hexdigest())
PY
