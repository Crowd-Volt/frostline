#!/usr/bin/env python3
"""lab 2 C155: `frostline test --list` (frostline_test.list_tests / bundle_tests) without a device or a real bundle.

  python3 canon/stack/tools/tests/test_frostline_test_list.py     (exit 0 = pass, < 1 s)

1. Swift class names in ObjC metadata (_TtC<module><class>) list as the class name XCTest identifiers use;
2. OnlyTestIdentifiers / SkipTestIdentifiers select by Class or Class/method, unmatched Only entries are reported;
3. a FormatVersion 1 .xctestrun with a flattened __TESTHOST__/PlugIns bundle path resolves;
4. a file that is not a 64-bit Mach-O is refused (ValueError), never a traceback from struct.
Measured on lab 2 (t56) against real products: Wikipedia's WikipediaUITests lists 84 tests in 6 classes (the source has 84
`func test` in the same 6 files), the Xcode-built and the Linux-built counter fixtures list FixtureUITests/testTapIncrements."""
from _scratch import scratch_dir
import plistlib, sys, tempfile, types
from pathlib import Path
sys.modules.setdefault('frostline_config', types.SimpleNamespace(resolve=lambda: types.SimpleNamespace(apps=Path(tempfile.gettempdir()))))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_test as ft   # noqa: E402

assert ft._swift_class_name('_TtC16WikipediaUITests11HomeUITests') == 'HomeUITests'
assert ft._swift_class_name('Keys55') == 'Keys55'
assert ft._swift_class_name('_TtC3Foo') == '_TtC3Foo'   # malformed: unchanged

root = Path(scratch_dir())
(root / 'S.xctest').mkdir()
(root / 'S.xctest/Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'S'}))
(root / 'S.xctest/S').write_bytes(b'not a mach-o')
t = {'BlueprintName': 'S', 'IsAppHostedTestBundle': True, 'IsUITestBundle': True, 'TestHostPath': '__TESTROOT__/S-Runner.app',
     'TestBundlePath': '__TESTHOST__/PlugIns/S.xctest', 'OnlyTestIdentifiers': ['A', 'B/testTwo', 'Gone/testX'],
     'SkipTestIdentifiers': ['A/testSkip']}
(root / 'r.xctestrun').write_bytes(plistlib.dumps({'S': t}))
try:
    ft.list_tests(root / 'r.xctestrun')
    raise SystemExit('a non-Mach-O bundle was accepted')
except ValueError:
    pass
real = ft.bundle_tests
ft.bundle_tests = lambda exe: {'A': ['testOne', 'testSkip'], 'B': ['testOne', 'testTwo'], 'C': ['testThree']}
try:
    r = ft.list_tests(root / 'r.xctestrun')
finally:
    ft.bundle_tests = real
assert r['count'] == 5 and r['classes'] == {'A': 2, 'B': 2, 'C': 1}, r
assert r['selected'] == ['A/testOne', 'B/testTwo'], r['selected']
assert r['only_identifiers_unmatched'] == ['Gone/testX'], r
assert r['ui'] is True and r['bundle'].endswith('S.xctest'), r
print('ok: listing names, selection and bundle resolution')
