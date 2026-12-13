#!/usr/bin/env python3
"""lab 3 v46: frostline_test.watch()/aggregate() with Swift Testing output (synthetic logs, no device).

  python3 canon/stack/tools/tests/test_frostline_test_swift_testing.py     (exit 0 = pass, ~40 s)

1. a Swift Testing run that starts right after the XCTest suite line is waited for, not cut off (v45: results lost);
2. a finished Swift Testing run ends the iteration as `suite`;
3. a hung Swift test is stopped by the hang stop (v45: the iteration waited for the session bound) and counted as crashed,
   and the iteration is reported in swift_testing_incomplete;
4. a hung XCTest case is still stopped."""
from _scratch import run_folder_tmp, scratch_dir
import sys, tempfile, threading, time, types
from pathlib import Path
sys.modules.setdefault('frostline_config', types.SimpleNamespace(resolve=lambda export=True: types.SimpleNamespace(apps=Path(tempfile.gettempdir()))))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_test as ft   # noqa: E402
run_folder_tmp()   # the logs live in a device run folder, as the app run's do: they are opened beneath it

XC = ("Test Suite 'Selected tests' started at 2026-11-10 10:00:00.000.\n"
      "Test Case '-[A.B testOne]' started.\nTest Case '-[A.B testOne]' passed (0.010 seconds).\n"
      "Test Suite 'Selected tests' passed at 2026-11-10 10:00:01.000.\n")
ST_OK = ("◇ Test run started.\n◇ Test t1() started.\n✔ Test t1() passed after 0.001 seconds.\n"
         "✔ Test run with 1 test in 1 suite passed after 0.002 seconds.\n")
ST_HANG = "◇ Test run started.\n◇ Test t1() started.\n✔ Test t1() passed after 0.001 seconds.\n◇ Test t2() started.\n"
# a parameterized test: per-case lines and one result line "with N test cases" (counts once, as passed)
ST_PARAM = ("◇ Test run started.\n◇ Test p(x:) started.\n◇ Test case passing 1 argument x → 1 to p(x:) started.\n"
            "◇ Test case passing 1 argument x → 2 to p(x:) started.\n✔ Test p(x:) with 2 test cases passed after 0.004 seconds.\n"
            "✔ Test run with 1 test in 1 suite passed after 0.005 seconds.\n")


def run(chunks, test_hang=3, bound=20):
    d = Path(scratch_dir()); f = d / 'stderr.log'; f.write_text('')

    def feed():
        for delay, txt in chunks:
            time.sleep(delay)
            with open(f, 'a') as o:
                o.write(txt)
    threading.Thread(target=feed, daemon=True).start()
    t0 = time.time()
    r = ft.watch(d, lambda: True, time.time() + bound, test_hang, 240)
    return r, time.time() - t0, d


def main():
    fails = []
    r, s, _ = run([(0, XC), (2, ST_HANG)], test_hang=60, bound=14)
    if r != 'bound':
        fails.append('1: Swift Testing run after the suite line was cut off (%s)' % r)
    r, s, _ = run([(0, XC), (2, ST_OK)])
    if r != 'suite':
        fails.append('2: finished run stopped as %s' % r)
    # The stop comes ~12 s in (8 s suite grace + 3 s hang + a 2 s poll); a loaded box took 18 s (12-07), past the old 15 s limit
    # and 2 s short of the old 20 s bound. The bound is 60 s and the limit 40 s: a stop that waited for the bound (v45) still
    # answers 'bound', and a slow but prompt-enough stop passes.
    r, s, d = run([(0, XC), (1, ST_HANG)], bound=60)
    if r != 'test-hang' or s > 40:
        fails.append('3: hung Swift test stop=%s after %.0f s' % (r, s))
    summ = ft.aggregate([{'name': 'it0', 'app_run': str(d), 'stop': r}])
    if (summ['passed'], summ['crashed'], summ['swift_testing_incomplete']) != (2, 1, ['it0']):
        fails.append('3: aggregate %r' % ({k: summ[k] for k in ('passed', 'crashed', 'swift_testing_incomplete')},))
    r, s, d = run([(0, XC), (1, ST_PARAM)])
    summ = ft.aggregate([{'name': 'it0', 'app_run': str(d), 'stop': r}])
    if r != 'suite' or (summ['passed'], summ['crashed']) != (2, 0):
        fails.append('5: parameterized test stop=%s passed=%d crashed=%d' % (r, summ['passed'], summ['crashed']))
    r, s, _ = run([(0, "Test Case '-[A.B testTwo]' started.\n")])
    if r != 'test-hang':
        fails.append('4: hung XCTest case stop=%s' % r)
    print('\n'.join(fails) or 'PASS')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
