#!/usr/bin/env python3
"""Xcode's own test files: XCTest, Swift Testing and what UI tests need. They are not part of an iOS SDK.

They lie beside it in Xcode, in Contents/Developer/Platforms/iPhoneSimulator.platform/Developer, in the folders Library and usr. The user brings them as the SDK
(toolchain/setup.sh); the kit has a link to that folder, KIT/sdk/iphonesimulatorX.Y/tests, and nothing of them is in this repository.

  testfiles.py FOLDER     print the folder that holds them, for FOLDER, an Xcode.app, an iPhoneSimulator.platform or its folder Developer; exit 1 with what is missing"""
import os
import plistlib
import sys
from pathlib import Path

NAME = 'tests'                          # of the link in the kit
MACHO = (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf')
TRIPLE = 'arm64-apple-ios-simulator'


def modules(framework, name):
    return 'Library/Frameworks/%s.framework/Modules/%s.swiftmodule' % (framework, name)


# what a build reads. A folder stands for a Swift module, with the interface of the simulator in it
FILES = {
    'XCTest': ('Library/Frameworks/XCTest.framework/XCTest', 'Library/Frameworks/XCTest.framework/Headers/XCTest.h', 'usr/lib/XCTest.swiftmodule', 'usr/lib/libXCTestSwiftSupport.dylib',
               'Library/PrivateFrameworks/XCTestCore.framework', 'Library/PrivateFrameworks/XCTestSupport.framework'),
    'Swift Testing': ('Library/Frameworks/Testing.framework/Testing', modules('Testing', 'Testing'), 'usr/lib/lib_TestingInterop.dylib'),
    'tests inside of an app': ('usr/lib/libXCTestBundleInject.dylib',),
    'UI tests': (modules('XCUIAutomation', 'XCUIAutomation'), 'Library/PrivateFrameworks/XCTAutomationSupport.framework', 'Library/Xcode/Agents/XCTRunner.app/XCTRunner')}
# With these the engine finds the files where Xcode's platform has them, and only for the test targets.
SETTINGS = {'NO_XCTEST': 'NO', 'TEST_FRAMEWORK_SEARCH_PATHS': '$(inherited) $(PLATFORM_DIR)/Developer/Library/Frameworks',
            'TEST_PRIVATE_FRAMEWORK_SEARCH_PATHS': '$(inherited) $(PLATFORM_DIR)/Developer/Library/PrivateFrameworks',
            'TEST_LIBRARY_SEARCH_PATHS': '$(inherited) $(PLATFORM_DIR)/Developer/usr/lib'}


def developer(path):
    """The folder with Library and usr for PATH, whichever of the folders above it was named, or None"""
    path = Path(os.path.realpath(path))
    for one in (path, path / 'Developer', path / 'Contents/Developer/Platforms/iPhoneSimulator.platform/Developer'):
        if (one / 'Library/Frameworks/XCTest.framework').is_dir():
            return one
    return None


def there(path):
    """Whether PATH is what its name says: a copy that broke off leaves empty files"""
    try:
        if path.suffix == '.swiftmodule':
            return any((path / (TRIPLE + ending)).stat().st_size for ending in ('.swiftinterface', '.swiftmodule') if (path / (TRIPLE + ending)).is_file())
        if path.is_dir():
            return any(path.iterdir())
        with open(path, 'rb') as file:
            head = file.read(4)
        return bool(head) if path.suffix == '.h' else head in MACHO
    except OSError:
        return False


def missing(folder):
    """{what needs it: [paths that are not there]} for the files of a build"""
    lacks = {use: [one for one in paths if not there(Path(folder) / one)] for use, paths in FILES.items()}
    return {use: paths for use, paths in lacks.items() if paths}


def of_kit(kit, sdk='default'):
    """The folder of the kit KIT for its SDK, or None"""
    link = Path(kit) / 'sdk' / sdk / NAME
    return Path(os.path.realpath(link)) if link.is_dir() else None


def version(folder):
    """Which Xcode the files are of, as XCTest itself says it: '27.3', or None"""
    try:
        code = str(plistlib.loads((Path(folder) / 'Library/Frameworks/XCTest.framework/Info.plist').read_bytes()).get('DTXcode') or '')
    except (OSError, ValueError, AttributeError):
        return None
    return '%d.%s' % (int(code[:-2]), code[-2]) + ('.' + code[-1] if code[-1] != '0' else '') if code.isdigit() and len(code) > 2 else None


def main(path):
    folder = developer(path)
    if not folder:
        return '%s holds no Library/Frameworks/XCTest.framework' % path
    lacks = missing(folder)
    if lacks:
        return 'the test files in %s are not complete. Missing: %s' % (folder, '; '.join('%s (for %s)' % (', '.join(paths), use) for use, paths in lacks.items()))
    print(folder)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]) if len(sys.argv) == 2 else __doc__)
