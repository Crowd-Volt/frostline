#!/usr/bin/env python3
"""lab 2 C155: `frostline test --list` (frostline_test.list_tests) without a device or a real bundle.

  python3 canon/stack/tools/tests/test_frostline_test_list.py     (exit 0 = pass, < 1 s)

1. Swift class names in ObjC metadata (_TtC<module><class>) list as the class name XCTest identifiers use;
2. OnlyTestIdentifiers / SkipTestIdentifiers select by Class or Class/method, unmatched Only entries are reported;
3. a FormatVersion 1 .xctestrun with a flattened __TESTHOST__/PlugIns bundle path resolves;
4. a file that is not a 64-bit Mach-O is refused (ValueError), never a traceback from struct.
Measured on lab 2 (t56) against real products: Wikipedia's WikipediaUITests lists 84 tests in 6 classes (the source has 84
`func test` in the same 6 files), the Xcode-built and the Linux-built counter fixtures list FixtureUITests/testTapIncrements."""
from _scratch import scratch_dir
import os, plistlib, sys, tempfile, types
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch
sys.modules.setdefault('frostline_config', types.SimpleNamespace(resolve=lambda export=True: types.SimpleNamespace(apps=Path(tempfile.gettempdir()))))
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
with (
    patch.object(ft, '_MachO', return_value=types.SimpleNamespace(sects={})),
    patch.object(ft, '_bundle_tests', return_value={'A': ['testOne', 'testSkip'], 'B': ['testOne', 'testTwo'], 'C': ['testThree']}),
):
    r = ft.list_tests(root / 'r.xctestrun')
    alone = ft.list_tests(root / 'r.xctestrun', None, ['C', 'B/testOne'])   # --only: in place of the file's own choice
    module = ft.list_tests(root / 'r.xctestrun', None, ['M.C', 'M.B/testOne'])   # as a result names it
    for named in (['Gone'], ['C', 'B/testGone'], ['M.B/testGone']):   # one wrong name among right ones is told too, not left out
        try:
            ft.list_tests(root / 'r.xctestrun', None, named)
            raise SystemExit('a test that is not there was accepted')
        except ft.TestProductError as error:
            assert named[-1] in str(error), error
assert module['selected'] == alone['selected'] and module['only_identifiers_unmatched'] == [], module
assert alone['selected'] == ['B/testOne', 'C/testThree'] and alone['only_identifiers_unmatched'] == [], alone
assert r['count'] == 5 and r['classes'] == {'A': 2, 'B': 2, 'C': 1}, r
assert r['selected'] == ['A/testOne', 'B/testTwo'], r['selected']
assert r['only_identifiers_unmatched'] == ['Gone/testX'], r
assert r['ui'] is True and r['bundle'].endswith('S.xctest'), r
def twins(_mo: object, kinds: ft.ClassKinds) -> dict[str, list[str]]:
    kinds.same_name.add('A')
    return {'A': ['testBoth', 'testBoth', 'testOne']}


with patch.object(ft, '_MachO', return_value=types.SimpleNamespace(sects={})), patch.object(ft, '_bundle_tests', side_effect=twins):
    r = ft.list_tests(root / 'r.xctestrun')
    for named in ('A', 'A/testBoth', 'Other.A/testBoth'):
        try:
            ft.list_tests(root / 'r.xctestrun', None, [named])
            raise SystemExit('one of two classes of one name was taken for the other')
        except ft.TestProductError as error:
            assert 'two classes' in str(error), error
assert r['selected'] == ['A/testBoth', 'A/testBoth', 'A/testOne'] and r['same_name_classes'] == ['A'] and r['count'] == 3, r

nested = '_TtCO1S5Outer10InnerTests'   # a private or nested Swift class runs and reports under this very name: a test of it that is missing is missed
with (
    patch.object(ft, '_MachO', return_value=types.SimpleNamespace(sects={})),
    patch.object(ft, '_bundle_tests', return_value={'A': ['testOne'], nested: ['testInside']}),
):
    r = ft.list_tests(root / 'r.xctestrun', None, ['A', nested])
assert r['selected'] == ['A/testOne', nested + '/testInside'] and r['own_suites'] == [], r
print('ok: listing names, selection and bundle resolution')

def refuses(call: Callable[[], object], errors: type[Exception]) -> None:
    try:
        call()
    except errors:
        return
    raise AssertionError('unsafe test product accepted')


xr = root / 'r.xctestrun'
payload = xr.read_bytes()
xr.write_bytes(payload + b' ' * ft.MAX_TEST_PLIST)
with patch.object(plistlib, 'loads', side_effect=AssertionError('oversized plist reached parser')):
    refuses(lambda: ft.list_tests(xr), ft.TestProductError)
xr.write_bytes(payload)
refuses(lambda: ft._resolve(root, '/etc/passwd'), ft.TestProductError)
refuses(lambda: ft._resolve(root, '__TESTROOT__/../outside'), ft.TestProductError)
refuses(lambda: ft._read_product(root, root / 'S.xctest/../r.xctestrun', ft.MAX_TEST_PLIST),
        ft.TestProductError)
leaf = root / 'S.xctest/S'
leaf.unlink()
leaf.symlink_to(xr)
refuses(lambda: ft.list_tests(xr), ft.TestProductError)
leaf.unlink()
os.mkfifo(leaf)
refuses(lambda: ft._read_product(root, leaf, ft.MAX_TEST_BINARY), ft.TestProductError)
leaf.unlink()
(root / 'alias.xctest').symlink_to(root / 'S.xctest', target_is_directory=True)
refuses(lambda: ft._read_product(root, root / 'alias.xctest/Info.plist', ft.MAX_TEST_PLIST),
        ft.TestProductError)
refuses(lambda: ft._resolve(root, 'alias.xctest'), ft.TestProductError)
refuses(lambda: ft._read_product(root / 'alias.xctest', root / 'alias.xctest/Info.plist', ft.MAX_TEST_PLIST),
        ft.TestProductError)
with leaf.open('wb') as oversized:
    oversized.truncate(ft.MAX_TEST_BINARY + 1)
with patch.object(ft, '_MachO', side_effect=AssertionError('oversized executable reached parser')):
    refuses(lambda: ft.list_tests(xr), ft.TestProductError)
leaf.write_bytes(b'fixture')
with patch.object(ft.os, 'fstat', return_value=types.SimpleNamespace(st_mode=0o100600, st_size=1)):
    refuses(lambda: ft._read_product(root, leaf, 1), ft.TestProductError)
info = root / 'S.xctest/Info.plist'
info.write_bytes(plistlib.dumps({'CFBundleExecutable': 'sub/S'}))
(leaf.parent / 'sub').mkdir()
(leaf.parent / 'sub/S').write_bytes(b'fixture')
with patch.object(ft, '_MachO', side_effect=AssertionError('non-leaf executable reached parser')):
    refuses(lambda: ft.list_tests(xr), ft.TestProductError)
info.write_bytes(plistlib.dumps({'CFBundleExecutable': 'S'}) + b' ' * ft.MAX_TEST_PLIST)
with (
    patch.object(ft, 'MAX_TEST_PLIST', len(payload)),
    patch.object(ft, '_MachO', side_effect=AssertionError('oversized Info.plist passed the metadata limit')),
):
    refuses(lambda: ft.list_tests(xr), ft.TestProductError)
outside = Path(scratch_dir()) / 'outside.app'
outside.mkdir()
(outside / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': 'outside',
                                                    'CFBundleIdentifier': 'test.fixture'}))
xr.write_bytes(plistlib.dumps({'S': dict(t, TestHostPath=str(outside))}))
with patch.object(ft, 'APPS_ROOT', Path(scratch_dir())):
    refuses(lambda: ft.prepare(xr), ft.TestProductError)


for malformed in (
    b'<?xml version="1.0"?><plist><broken',
    b'<?xml version="1.0"?><plist><string>\xff</string></plist>',
    b'<?xml version="1.0"?><plist><date>not-a-date</date></plist>',
):
    xr.write_bytes(malformed)
    refuses(lambda: ft.list_tests(xr), ft.TestProductError)

xr.write_bytes(plistlib.dumps({'S': t, 'T': dict(t, BlueprintName='T')}))
try:
    ft.list_tests(xr)
except ft.TestProductError as error:
    assert str(error) == 'choose one target with --target: S, T', str(error)
else:
    raise AssertionError('multiple targets accepted without selection')
