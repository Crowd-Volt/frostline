#!/usr/bin/env python3
"""lab 3 v64 (L3-0355): Swift Testing tests with the same function name in two suites stay two test cases.

  python3 canon/stack/tools/tests/test_frostline_test_v64.py     (exit 0 = pass)

1. two `✔ Test daringFireball() passed` lines in one run -> two cases (`daringFireball()`, `daringFireball() #2`), 3 passed;
2. a relaunch whose log repeats the same lines adds nothing;
3. JUnit has one <testcase> per run."""
from _scratch import run_folder_tmp, scratch_dir
import sys, tempfile, types
from pathlib import Path
sys.modules.setdefault('frostline_config', types.SimpleNamespace(resolve=lambda export=True: types.SimpleNamespace(apps=Path(tempfile.gettempdir()))))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_test as ft   # noqa: E402
run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

LOG = ("◇ Test run started.\n◇ Test daringFireball() started.\n✔ Test daringFireball() passed after 0.001 seconds.\n"
       "◇ Test daringFireball() started.\n✔ Test daringFireball() passed after 0.002 seconds.\n"
       "◇ Test other() started.\n✔ Test other() passed after 0.001 seconds.\n"
       "✔ Test run with 3 tests in 2 suites passed after 0.005 seconds.\n")


def it(name, txt):
    d = Path(scratch_dir()); (d / 'stderr.log').write_text(txt)
    return {'name': name, 'app_run': str(d), 'stop': 'suite'}


s = ft.aggregate([it('1', LOG)])
names = sorted(t['name'] for t in s['tests'])
assert names == ['daringFireball()', 'daringFireball() #2', 'other()'], names
assert s['passed'] == 3, s
s2 = ft.aggregate([it('1', LOG), it('2', LOG)])
assert s2['passed'] == 3 and len(s2['tests']) == 3, s2
x = ft.junit(s, 'T')
assert x.count('<testcase ') == 3 and 'daringFireball() #2' in x, x
print('ok: 3 cases, relaunch adds none, JUnit 3 testcases')
