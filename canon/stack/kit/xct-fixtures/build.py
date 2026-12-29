#!/usr/bin/env python3
"""Build the test bundles that build.sh --record-prebuilt runs, on Linux: a small app and a logic, a hosted and a UI test.

  build.py --native-build N --out DIR      (or --clang CLANG --ld LD --sdk SDK in place of N)

N is the folder BUILDING.md names: the pinned clang, ld and your copy of the iPhoneSimulator SDK. A kit records its tool
steps once for each kind of launch, and a test run is three of them (variants.txt: xct.logic, xct.hosted, xct.ui). A kit
without them refuses `frostline test xctest`. What is recorded are Frostline's own steps, which read no file of the tested
app, so any app would do. This one is ours, and everybody can build it. Then:

  build.sh --record-prebuilt APP.app --record STORE --record-xct DIR:LogicTests --record-xct DIR:HostedTests \\
      --record-ui DIR:UITests

The same bundles are the `xctest` row of a release's checks (canon/ci/RELEASE.md): `frostline test xctest DIR --target ...`."""
import argparse
import json
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LANE = HERE.parents[3] / 'runtime/arm-hello/hello.lock.json'
MINIMUM = '15.1'
APP, APP_ID = 'Fixture', 'dev.frostline.fixture'
DEVELOPER = '__PLATFORMS__/iPhoneSimulator.platform/Developer/'
# what Xcode writes for a test inside an app: without the first line nothing loads XCTest into the app, and no test ever starts
IN_THE_APP = {'DYLD_INSERT_LIBRARIES': DEVELOPER + 'usr/lib/libXCTestBundleInject.dylib', 'DYLD_LIBRARY_PATH': DEVELOPER + 'usr/lib',
              'DYLD_FRAMEWORK_PATH': DEVELOPER + 'Library/Frameworks', 'XCInjectBundleInto': 'unused'}
# each test bundle: where it lies in the products, and what its row in the .xctestrun says beside its name and path
TESTS = {
    'LogicTests': ('LogicTests.xctest', {}),
    'HostedTests': (APP + '.app/PlugIns/HostedTests.xctest', {
        'IsAppHostedTestBundle': True, 'TestHostPath': '__TESTROOT__/%s.app' % APP, 'TestHostBundleIdentifier': APP_ID,
        'TestingEnvironmentVariables': IN_THE_APP}),
    'UITests': ('UITests.xctest', {
        'IsUITestBundle': True, 'IsXCTRunnerHostedTestBundle': True, 'TestHostPath': '__TESTROOT__/UITests-Runner.app',
        'TestHostBundleIdentifier': APP_ID + '.uitests.xctrunner', 'UITargetAppPath': '__TESTROOT__/%s.app' % APP,
        'UITargetAppBundleIdentifier': APP_ID}),
}


def info(name: str, identifier: str, kind: str, **more) -> dict:
    return {'CFBundleExecutable': name, 'CFBundleIdentifier': identifier, 'CFBundleName': name, 'CFBundlePackageType': kind,
            'CFBundleVersion': '1', 'CFBundleShortVersionString': '1.0', 'CFBundleSupportedPlatforms': ['iPhoneSimulator'],
            'MinimumOSVersion': MINIMUM, **more}


def write_plists(out: Path) -> None:
    """every folder of the products with its Info.plist, and the .xctestrun that names the three tests"""
    plists = {APP + '.app/Info.plist': info(APP, APP_ID, 'APPL', UIDeviceFamily=[1], LSRequiresIPhoneOS=True, UILaunchScreen={},
                                            UIApplicationSceneManifest={'UIApplicationSupportsMultipleScenes': False})}
    run = {}
    for name, (bundle, fields) in TESTS.items():
        plists[bundle + '/Info.plist'] = info(name, '%s.%s' % (APP_ID, name.lower()), 'BNDL')
        hosted = 'IsAppHostedTestBundle' in fields
        run[name] = {'BlueprintName': name, 'TestBundlePath': '__TESTHOST__/PlugIns/%s.xctest' % name if hosted
                     else '__TESTROOT__/' + bundle, **fields}
    plists['Fixture.xctestrun'] = run
    for rel, data in plists.items():
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(plistlib.dumps(data))


def build(clang: Path, ld: Path, sdk: Path, out: Path) -> None:
    if not (sdk / 'usr/lib/libSystem.tbd').is_file():
        raise SystemExit('build.py: %s is no iPhoneSimulator SDK (it has no usr/lib/libSystem.tbd)' % sdk)
    version = json.loads((sdk / 'SDKSettings.json').read_text())['Version']   # the headers name the SDK that was used
    out.mkdir(parents=True)
    write_plists(out)
    binaries = {'App': (out / (APP + '.app') / APP, ['-execute', '-framework', 'UIKit'])}
    for name, (bundle, _) in TESTS.items():
        kit = ['-framework', 'UIKit'] if name == 'HostedTests' else []
        binaries[name] = (out / bundle / name, ['-bundle', '-undefined', 'dynamic_lookup', *kit])
    for source, (binary, link) in binaries.items():
        obj = out / (source + '.o')
        subprocess.run([str(clang), '-target', 'arm64-apple-ios%s-simulator' % MINIMUM, '-isysroot', str(sdk),
                        '-iframework', str(sdk / 'System/Library/SubFrameworks'), '-fobjc-arc', '-O1', '-Wall', '-Werror', '-c', str(HERE / (source + '.m')), '-o', str(obj)], check=True)
        subprocess.run([str(ld), '-arch', 'arm64', '-platform_version', 'ios-simulator', MINIMUM, version, '-syslibroot', str(sdk),
                        *link, str(obj), '-framework', 'Foundation', '-lobjc', '-lSystem', '-o', str(binary)], check=True)
        obj.unlink()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('--native-build', type=Path)
    for tool in ('clang', 'ld', 'sdk'):
        ap.add_argument('--' + tool, type=Path)
    ap.add_argument('--out', type=Path, required=True)
    a = ap.parse_args(argv)
    lane = json.loads(LANE.read_text())['compiler']
    tools = {t: getattr(a, t) or (a.native_build / lane[t] if a.native_build else None) for t in ('clang', 'ld', 'sdk')}
    missing = [t for t, p in tools.items() if p is None or not p.exists()]
    if missing:
        ap.error('no %s: give --native-build, or --clang, --ld and --sdk' % ', '.join(missing))
    if a.out.exists():
        ap.error('%s exists: the products go into a new folder' % a.out)
    try:
        build(out=a.out, **tools)
    except subprocess.CalledProcessError as e:
        shutil.rmtree(a.out)
        print('build.py: %s failed (%d): nothing is left in %s' % (e.cmd[0], e.returncode, a.out), file=sys.stderr)
        return 1
    print(a.out, ' '.join('%s:%s' % (a.out, name) for name in TESTS))
    return 0


if __name__ == '__main__':
    sys.exit(main())
