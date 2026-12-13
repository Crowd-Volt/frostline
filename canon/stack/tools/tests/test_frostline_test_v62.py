#!/usr/bin/env python3
"""lab 3 v62: runner fixes from the build stream's round 3 (offline, no device).

  python3 canon/stack/tools/tests/test_frostline_test_v62.py     (exit 0 = pass)

1. a Swift Testing result glued to text written without a newline counts (RSCore/Images: false crashes);
2. a display name containing '"' counts and reaches the JUnit (RSCore: 1 test missing);
3. st_seen() sees started and reported Swift Testing tests (relaunch progress);
4. --same-path refuses a missing or unreadable directory (Wikipedia: silently dropped);
5. the compiled-path scan never maps Apple test frameworks or a platform directory."""
from _scratch import run_folder_tmp, scratch_dir
import os, sys, tempfile, types
from pathlib import Path
sys.modules.setdefault('frostline_config', types.SimpleNamespace(resolve=lambda export=True: types.SimpleNamespace(apps=Path(tempfile.gettempdir()))))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_test as ft   # noqa: E402
import frostline_exec as fx   # noqa: E402
run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

fails = []


def check(name, cond, detail=''):
    print('%s %s %s' % ('PASS' if cond else 'FAIL', name, detail))
    if not cond:
        fails.append(name)


def it(txt):
    d = Path(scratch_dir())
    (d / 'stderr.log').write_text(txt)
    return {'name': 'it0', 'app_run': str(d), 'stop': 'suite'}


GLUED = ("◇ Test run started.\n◇ Test jpeg() started.\n"
         "sysctlbyname for kern.hv_vmm_present failed with status -1✔ Test jpeg() passed after 0.140 seconds.\n"
         "◇ Test other() started.\nwarning without newline✘ Test other() recorded an issue at A.swift:3:1: Expectation failed\n"
         "✘ Test other() failed after 0.002 seconds with 1 issue.\n"
         "✔ Test run with 2 tests in 1 suite failed after 0.2 seconds with 1 issue.\n")
s = ft.aggregate([it(GLUED)])
check('glued-pass', s['passed'] == 1 and s['crashed'] == 0 and s['failed'] == 1, '%(passed)d passed %(failed)d failed %(crashed)d crashed' % s)
check('glued-issue', any(t.get('failures') for t in s['tests'] if t['name'] == 'other()'))

XC_GLUED = ("Test Suite 'Selected tests' started at 2026-11-12 10:00:00.000.\nTest Case '-[A.B t1]' started.\n"
            "noise without newlineTest Case '-[A.B t1]' passed (0.010 seconds).\n"
            "more noiseTest Suite 'Selected tests' passed at 2026-11-12 10:00:01.000.\n")
s = ft.aggregate([it(XC_GLUED)])
check('xctest-glued', s['passed'] == 1 and s['crashed'] == 0 and bool(ft.SUITE_DONE.search(ft.logs(it(XC_GLUED)['app_run']))))

QUOTED = ('◇ Test run started.\n◇ Test "Pinned HMAC-SHA1: key=Jefe, data="what do you want for nothing?"" started.\n'
          '✔ Test "Pinned HMAC-SHA1: key=Jefe, data="what do you want for nothing?"" passed after 0.001 seconds.\n'
          '◇ Test "plain name" started.\n✔ Test "plain name" passed after 0.001 seconds.\n'
          '◇ Test "a \\"x\\" b" started.\n'
          '✔ Test run with 3 tests in 1 suite passed after 0.003 seconds.\n')
s = ft.aggregate([it(QUOTED)])
names = [t['name'] for t in s['tests']]
check('quoted-name', '"Pinned HMAC-SHA1: key=Jefe, data="what do you want for nothing?""' in names and s['passed'] == 2, repr(names))
j = ft.junit(s, 'T')
import xml.etree.ElementTree as ET   # noqa: E402
jn = [c.get('name') for c in ET.fromstring(j).iter('testcase')]
check('quoted-junit', '"Pinned HMAC-SHA1: key=Jefe, data="what do you want for nothing?""' in jn and len(jn) == 3, repr(jn))
check('quoted-open', ft.st_open(ft.logs(it(QUOTED)['app_run'])) == ['"a \\"x\\" b"'])

check('st-seen', ft.st_seen(ft.logs(it(QUOTED)['app_run'])) == {'"Pinned HMAC-SHA1: key=Jefe, data="what do you want for nothing?""',
                                                                '"plain name"', '"a \\"x\\" b"'})
# a name with a non-ASCII word before " Test" is not split
NA = '◇ Test "日本 Test case" started.\n✔ Test "日本 Test case" passed after 0.001 seconds.\n'
check('no-split-in-name', ft.unglue(NA) == NA)

root = Path(scratch_dir())
(root / 'ok').mkdir()
specs = fx.same_path_specs(root, root, [], [str(root / 'ok') + '=/src/project'])
check('same-path-ok', '%s=/src/project' % (root / 'ok') in specs, repr(specs))
try:
    fx.same_path_specs(root, root, [], [str(root / 'missing')])
    check('same-path-missing', False)
except fx.ExecError as e:
    check('same-path-missing', 'no such directory' in str(e), str(e))
if os.geteuid() != 0:
    closed = root / 'closed'
    (closed / 'src').mkdir(parents=True)
    os.chmod(closed, 0o600)
    try:
        fx.same_path_specs(root, root, [], [str(closed / 'src')])
        check('same-path-unreadable', False)
    except fx.ExecError as e:
        check('same-path-unreadable', 'cannot read' in str(e) and str(closed) in str(e), str(e))
    finally:
        os.chmod(closed, 0o755)

for v, want in (('/var/tmp/t3-xcode272/Developer/Library/Frameworks/XCTest.framework', True),
                ('/home/u/devroot/Platforms/iPhoneSimulator.platform/Developer/Library/Frameworks/Testing.framework', True),
                ('/home/u/build/Debug-iphonesimulator/XCTestHelpers.framework', False),
                ('/home/u/build/Debug-iphonesimulator/Greeting_GreetingTests.bundle', False),
                ('/opt/Xcode.app/Contents/Developer/Platforms/x.bundle', True)):
    check('apple-test-path %s' % v.rsplit('/', 1)[-1], fx.apple_test_path(v) == want)

print('FAILED: %s' % ', '.join(fails) if fails else 'all passed')
sys.exit(1 if fails else 0)
