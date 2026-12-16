"""canon/ci/pr_check.py cuts a suite's test files into jobs and runs several test processes at once (2026-11-21).

What must stay the same as when a suite ran in one process: the per-suite count line, a failing test is rerun once alone and
named when it passes then, a test that fails twice fails the run, what a test leaves in its TMPDIR is named with the test, a file
that cannot be imported fails the run. What is new: one process and one TMPDIR per job, files named in SERIAL_UNITS never run
beside another test, and the number of processes follows the CPUs and the checks running.

The end-to-end tests run a COPY of pr_check.py in a made-up repository (as test_pr_check.py does); the others call its functions."""
import fcntl
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(os.environ.get('FL_PR_CHECK_SRC') or Path(__file__).resolve().parents[1] / 'pr_check.py')   # the variable is for checking these tests against an older pr_check.py
_spec = importlib.util.spec_from_file_location('pr_check_shard_under_test', SRC)
PC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(PC)

# each test records the pid of its process and when it ran: FL_MARKS is a folder shared by every job of the run
RECORDING = '''
import os, time, unittest
class T(unittest.TestCase):
    def test_a(self):
        d = os.environ['FL_MARKS']
        t0 = time.time()
        time.sleep(float(os.environ.get('FL_NAP', '0')))
        open(os.path.join(d, '%s-%d' % (__name__, os.getpid())), 'w').write('%f %f' % (t0, time.time()))
    def test_b(self):
        self.assertEqual(os.environ['TMPDIR'], os.environ['TMP'])
    def test_c(self):
        self.assertTrue(os.environ['TMPDIR'].startswith(os.environ['FL_RUN_ROOT']))
'''
BROKEN = '''
import unittest
class T(unittest.TestCase):
    def test_never(self):
        self.fail('always')
'''
LEAKY = '''
import tempfile, unittest
class T(unittest.TestCase):
    def test_leaves_a_folder(self):
        tempfile.mkdtemp(prefix='left-behind-')
'''
FLAKY = '''
import os, unittest
MARK = os.environ['FL_FLAKY_MARK']
class T(unittest.TestCase):
    def test_second_try(self):
        if not os.path.exists(MARK):
            open(MARK, 'w').close()
            self.fail('first try')
'''
# A file that sets its process's TMPDIR at import, as `_scratch.run_folder_tmp()` does, and fails once (so it is rerun too)
RUN_FOLDER = '''
import atexit, os, shutil, tempfile, unittest
def run_folder_tmp():
    top = os.path.join(tempfile.gettempdir(), 'launch')
    atexit.register(shutil.rmtree, top, True)
    tempfile.tempdir = os.environ['TMPDIR'] = os.path.join(top, 'r', 'tests')
    os.makedirs(os.environ['TMPDIR'], exist_ok=True)
run_folder_tmp()
class T(unittest.TestCase):
    def test_in_the_run_folder(self):
        self.assertIn(os.path.join('launch', 'r', 'tests'), os.environ['TMPDIR'])
        mark = os.environ['FL_FLAKY_MARK'] + '-folder'
        if not os.path.exists(mark):
            open(mark, 'w').close()
            self.fail('first try')
'''
# A file that must never see another file's run folder (#2944's rerun: its unix sockets went past sun_path's 107 bytes)
PLAIN_TMP = '''
import os, unittest
class T(unittest.TestCase):
    def test_own_tmpdir(self):
        self.assertNotIn(os.path.join('launch', 'r', 'tests'), os.environ['TMPDIR'])
        mark = os.environ['FL_FLAKY_MARK'] + '-plain'
        if not os.path.exists(mark):
            open(mark, 'w').close()
            self.fail('first try')
'''
NO_IMPORT = '''
import unittest
import a_module_that_does_not_exist
class T(unittest.TestCase):
    def test_x(self):
        pass
'''
BASE = '''
import unittest
class Base(unittest.TestCase):
    def test_from_the_base(self):
        self.assertTrue(True)
'''
MAIN_ONLY = '''
import unittest
from shared_base import Base
class Roles(Base):
    def test_own(self):
        self.assertTrue(True)
if __name__ == '__main__':
    unittest.main()
'''
SCRIPT = '''
print("a script test: passes when it exits 0")
'''

# ---- fixtures of the 2026-11-22 review (REVIEW-ci5.md, #1187) ----
RERUN_PROBE = '''
import os, time, unittest
M = os.environ['FL_MARKS']
class T(unittest.TestCase):
    def test_x(self):
        first = os.path.join(M, 'first-' + __name__)
        if not os.path.exists(first):
            open(first, 'w').close()
            self.fail('first try')
        t0 = time.time()
        time.sleep(float(os.environ.get('FL_RNAP', '1')))
        open(os.path.join(M, 'rerun-' + __name__), 'w').write('%f %f' % (t0, time.time()))
'''
RELATIVE_WRITER = '''
import time, unittest
class T(unittest.TestCase):
    def test_writes_by_a_relative_path(self):
        open('shared.txt', 'a').write(__name__)
        time.sleep(0.3)
'''
RETRY_LEAK = '''
import os, tempfile, unittest
class T(unittest.TestCase):
    def test_x(self):
        first = os.path.join(os.environ['FL_MARKS'], 'first-leak')
        if not os.path.exists(first):
            open(first, 'w').close()
            self.fail('first try')
        open(os.path.join(tempfile.gettempdir(), 'retry-leak.txt'), 'w').write('x')
'''
SCRIPT_RETRY_LEAK = '''
import os, sys, tempfile
first = os.path.join(os.environ['FL_MARKS'], 'script-first')
if not os.path.exists(first):
    open(first, 'w').close()
    sys.exit(1)
open(os.path.join(tempfile.gettempdir(), 'script-retry-leak.txt'), 'w').write('x')
'''
NO_TESTS = '''
import unittest
class T(unittest.TestCase):
    pass
'''
GUARD_IN_THE_MIDDLE = '''
import unittest
from shared_base import Base
class First(Base):
    def test_one(self):
        pass
if __name__ == '__main__':
    unittest.main()
class Second(Base):
    def test_two(self):
        pass
'''


LEAKY_SHORT = '''
import os, tempfile, unittest
class T(unittest.TestCase):
    def test_leaves_a_file(self):
        open(os.path.join(tempfile.gettempdir(), 'left-behind.txt'), 'w').write('x')
'''
BIG_SHORT = '''
import os, tempfile, time, unittest
class T(unittest.TestCase):
    def test_writes_much(self):
        for i in range(150):
            open(os.path.join(tempfile.gettempdir(), 'big%d' % i), 'wb').write(os.urandom(1 << 20))
            time.sleep(0.2)
'''


MANY_CLASSES = '''
import os, unittest
def mark(t):
    open(os.path.join(os.environ['FL_MARKS'], '%s.%s-%d' % (type(t).__name__, t._testMethodName, os.getpid())), 'w').close()
def setUpModule():
    os.environ['FL_MODULE_SET_UP'] = '1'
class Base(unittest.TestCase):
    def test_base(self):
        mark(self)
''' + ''.join('''
class %s(unittest.TestCase):
    def test_1(self):
        assert os.environ.get('FL_MODULE_SET_UP') == '1'
        mark(self)
    def test_2(self):
        mark(self)
''' % c for c in 'ABCD')
TWO_LONG_CLASSES = '''
import os, unittest
def mark(t):
    open(os.path.join(os.environ['FL_MARKS'], '%s.%s-%d' % (type(t).__name__, t._testMethodName, os.getpid())), 'w').close()
class Loose(unittest.TestCase):
    def test_1(self): mark(self)
    def test_2(self): mark(self)
    def test_3(self): mark(self)
class Fixtured(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ready = True
    def test_1(self): mark(self)
    def test_2(self): mark(self)
    def test_3(self): mark(self)
class Together(unittest.TestCase):
    pr_check_keep_together = True
    def test_1(self): mark(self)
    def test_2(self): mark(self)
'''
LOAD_TESTS = '''
import unittest
class A(unittest.TestCase):
    def test_kept(self):
        pass
    def test_dropped(self):
        self.fail('load_tests leaves this out')
class B(unittest.TestCase):
    def test_kept(self):
        pass
def load_tests(loader, tests, pattern):
    return unittest.TestSuite([A('test_kept'), B('test_kept')])
'''
# a module whose classes depend on how many times it was imported: its parts cannot add up to one file
SHIFTY = '''
import os, unittest
n = len(os.listdir(os.environ['FL_MARKS']))
open(os.path.join(os.environ['FL_MARKS'], 'import-%d' % os.getpid()), 'w').close()
class A(unittest.TestCase):
    def test_a(self):
        pass
for i in range(n):
    globals()['Extra%d' % i] = type('Extra%d' % i, (unittest.TestCase,), {'test_x': lambda self: None})
'''


class Shard(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.root = Path(self.t.name)
        self.repo = self.root / 'repo'
        (self.repo / 'canon/ci').mkdir(parents=True)
        self.tmp = self.root / 'tmp'
        self.tmp.mkdir()
        self.marks = self.root / 'marks'
        self.marks.mkdir()
        (self.repo / 'canon/ci/suites.json').write_text('{"public": {"suites": [], "lint_roots": []}}')
        self.short = self.root / 'short'       # the parent of the short test folders (/tmp on a real run)
        self.short.mkdir()
        self.env = dict(os.environ, TMPDIR=str(self.tmp), FROSTLINE_PR_CHECK_SHORT_PARENT=str(self.short), FROSTLINE_PR_CHECK_SLOT_DIR=str(self.root / 'slots'), FL_MARKS=str(self.marks),
                        FL_RUN_ROOT=str(self.short), FL_FLAKY_MARK=str(self.root / 'flaky'), FROSTLINE_PR_CHECK_BUDGET='off',
                        FROSTLINE_PR_CHECK_DURATIONS_CACHE=str(self.root / 'durations-cache.json'))
        for k in ('FROSTLINE_PR_CHECK_SLOT_HELD', 'FROSTLINE_PR_CHECK_BUDGET_HELD', 'FROSTLINE_PR_CHECK_RUN_DIR',
                  'FROSTLINE_PR_CHECK_WORKERS', 'FROSTLINE_PR_CHECK_MAX_WORKERS', 'FROSTLINE_PR_CHECK_WORKERS_PER_CPU',
                  'FROSTLINE_PR_CHECK_JOB_FILES', 'FROSTLINE_PR_CHECK_SPLIT_S',
                  'FROSTLINE_PR_CHECK_RUNNER', 'FROSTLINE_PR_CHECK_ON_RUNNER'):
            self.env.pop(k, None)
        self.copy_src(SRC.read_text())

    def copy_src(self, text):
        (self.repo / 'canon/ci/pr_check.py').write_text(text)

    def suite(self, name='s', **files):
        d = self.repo / name / 'tests'
        d.mkdir(parents=True, exist_ok=True)
        for f, text in files.items():
            (d / (f + '.py')).write_text(text)
        return name

    def run_check(self, *args, **env):
        r = subprocess.run([sys.executable, '-B', str(self.repo / 'canon/ci/pr_check.py')] + list(args), env=dict(self.env, **env),
                           capture_output=True, text=True, timeout=180)
        return r.returncode, r.stdout + r.stderr

    # ---- end to end

    def test_files_run_in_their_own_processes_and_the_count_is_the_sum(self):
        s = self.suite(**{'test_f%d' % i: RECORDING for i in range(6)})
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_WORKERS='3')
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK tests PASS suite=s unittest=18 scripts=0 \d+s')
        pids = {n.rsplit('-', 1)[1] for n in os.listdir(self.marks)}
        self.assertEqual(len(pids), 6, 'a process per file: %s' % os.listdir(self.marks))
        self.assertIn('PR-CHECK temp PASS: 0 leftover entries', out)
        self.assertEqual(os.listdir(self.tmp), [])

    def test_a_planted_failure_among_many_is_caught_after_its_one_rerun(self):
        files = {'test_f%d' % i: RECORDING for i in range(5)}
        s = self.suite(test_broken=BROKEN, **files)
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_WORKERS='4')
        self.assertEqual(rc, 1, out)
        self.assertIn('PR-CHECK rerun suite=s: 1 failed, running them once more, alone', out)
        self.assertIn('unittest 1 failed twice', out)
        self.assertRegex(out, r'PR-CHECK tests FAIL suite=s unittest=16 ')
        self.assertNotIn('RERUN-PASSED', out)
        self.assertRegex(out.strip().splitlines()[-1], r'^PR-CHECK FAIL \d+s')

    def test_a_planted_leftover_among_many_names_its_test(self):
        s = self.suite(test_leaky=LEAKY, **{'test_f%d' % i: RECORDING for i in range(4)})
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_WORKERS='4')
        self.assertEqual(rc, 1, out)
        self.assertIn('PR-CHECK temp FAIL: 1 entries', out)
        self.assertRegex(out, r's: test_leaky\.T\.test_leaves_a_folder: 1 \(left-behind-')
        self.assertEqual(os.listdir(self.tmp), [], 'the run folder is removed although the run failed')

    def test_a_test_that_passes_on_its_second_try_is_named(self):
        s = self.suite(test_flaky=FLAKY, **{'test_f%d' % i: RECORDING for i in range(3)})
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_WORKERS='4')
        self.assertEqual(rc, 0, out)
        self.assertIn('RERUN-PASSED s: test_flaky.T.test_second_try', out)
        self.assertRegex(out.strip().splitlines()[-1], r'^PR-CHECK PASS \d+s rerun_passed=1')

    def test_a_file_that_sets_the_run_folder_never_shares_a_process_with_another_first_run_or_rerun(self):
        s = self.suite(test_folder=RUN_FOLDER, test_plain=PLAIN_TMP)
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_WORKERS='2')
        self.assertEqual(rc, 0, out)
        self.assertIn('RERUN-PASSED s: test_folder.T.test_in_the_run_folder', out)
        self.assertIn('RERUN-PASSED s: test_plain.T.test_own_tmpdir', out)

    def test_a_file_that_cannot_be_imported_fails_the_run_and_is_not_rerun(self):
        s = self.suite(test_noimport=NO_IMPORT, test_ok=RECORDING)
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_WORKERS='2')
        self.assertEqual(rc, 1, out)
        self.assertIn('PR-CHECK job exit', out)
        self.assertIn('test_noimport', out)
        self.assertNotIn('PR-CHECK rerun', out)

    def test_serial_files_never_run_beside_another_test(self):
        s = self.suite(test_alone=RECORDING, **{'test_f%d' % i: RECORDING for i in range(4)})
        self.copy_src(SRC.read_text().replace('SERIAL_UNITS = {}', "SERIAL_UNITS = {'s': {'test_alone'}}", 1))
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_WORKERS='5', FL_NAP='1')
        self.assertEqual(rc, 0, out)
        spans = {}
        for n in os.listdir(self.marks):
            a, b = (self.marks / n).read_text().split()
            spans[n.rsplit('-', 1)[0]] = (float(a), float(b))
        self.assertEqual(len(spans), 5)
        a0, a1 = spans.pop('test_alone')
        for name, (b0, b1) in spans.items():
            self.assertTrue(b1 <= a0 or b0 >= a1, '%s overlaps the serial file: %s vs %s' % (name, (b0, b1), (a0, a1)))
        self.assertGreaterEqual(a0, max(b1 for _, b1 in spans.values()), 'the serial file runs after the others')

    def test_the_others_do_overlap_when_workers_allow(self):
        s = self.suite(**{'test_f%d' % i: RECORDING for i in range(4)})
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_WORKERS='4', FL_NAP='1.5')
        self.assertEqual(rc, 0, out)
        spans = sorted([float(x) for x in (self.marks / n).read_text().split()] for n in os.listdir(self.marks))
        self.assertEqual(len(spans), 4)
        self.assertLess(spans[1][0], spans[0][1], 'the second file started before the first ended')

    def test_one_worker_runs_files_one_after_another(self):
        s = self.suite(**{'test_f%d' % i: RECORDING for i in range(3)})
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_WORKERS='1', FL_NAP='0.3')
        self.assertEqual(rc, 0, out)
        spans = sorted(tuple(float(x) for x in (self.marks / n).read_text().split()) for n in os.listdir(self.marks))
        for a, b in zip(spans, spans[1:]):
            self.assertLessEqual(a[1], b[0])

    def test_a_file_ending_in_unittest_main_is_a_unit_whoever_its_testcase_is(self):
        s = self.suite(shared_base=BASE, test_roles=MAIN_ONLY, test_script=SCRIPT)
        rc, out = self.run_check('--suite', s)
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK tests PASS suite=s unittest=3 scripts=1 \d+s')   # Base's test, and Roles' own and inherited (Base is imported into the file); the print-only file is a script

    def test_a_split_file_runs_every_test_once_across_its_parts(self):
        s = self.suite(test_many=MANY_CLASSES)
        rc, out = self.run_check('--suite', s, '--profile', FROSTLINE_PR_CHECK_SPLIT_S='0.001', FROSTLINE_PR_CHECK_WORKERS='4')
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK tests PASS suite=s unittest=9 scripts=0 \d+s')
        self.assertIn('test_many@0/', out)
        ran = sorted(n.split('-')[0] for n in os.listdir(self.marks))
        self.assertEqual(ran, sorted(['%s.test_%d' % (c, i) for c in ('A', 'B', 'C', 'D') for i in (1, 2)] + ['Base.test_base']))
        pids = {n.rsplit('-', 1)[1] for n in os.listdir(self.marks)}
        self.assertGreater(len(pids), 1, 'the parts ran in processes of their own')
        cache = json.loads((self.root / 'durations-cache.json').read_text())
        self.assertIn('test_many.A', cache['classes']['s'])
        self.assertIn('test_many', cache['suites']['s'])
        self.assertGreaterEqual(cache['cpu']['s']['test_many'], 0.0)              # what the next run weighs its jobs by

    def test_a_long_class_without_class_fixtures_is_dealt_test_by_test(self):
        s = self.suite(test_two=TWO_LONG_CLASSES)
        (self.root / 'durations-cache.json').write_text(json.dumps({'suites': {s: {'test_two': 400.0}},
                                                                   'classes': {s: {'test_two.Loose': 200.0, 'test_two.Fixtured': 200.0}}}))
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_SPLIT_S='100', FROSTLINE_PR_CHECK_WORKERS='4')
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK tests PASS suite=s unittest=8 scripts=0 \d+s')
        by = {}
        for n in os.listdir(self.marks):
            cls, pid = n.split('.')[0], n.rsplit('-', 1)[1]
            by.setdefault(cls, set()).add(pid)
        self.assertGreater(len(by['Loose']), 1, 'the loose class was dealt across parts: %s' % by)
        self.assertEqual(len(by['Fixtured']), 1, 'a class with setUpClass stays in one process: %s' % by)
        self.assertEqual(len(by['Together']), 1, 'pr_check_keep_together keeps a class whole: %s' % by)

    def test_a_split_file_keeps_its_load_tests(self):
        s = self.suite(test_lt=LOAD_TESTS)
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_SPLIT_S='0.001')
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK tests PASS suite=s unittest=2 scripts=0 \d+s')

    def test_parts_that_do_not_add_up_to_the_file_fail_the_run(self):
        s = self.suite(test_shifty=SHIFTY)
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_SPLIT_S='0.001', FROSTLINE_PR_CHECK_WORKERS='1')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r'split file test_shifty: its \d+ parts ran \d+ distinct of')

    def test_a_failure_in_a_part_is_rerun_and_fails_twice(self):
        s = self.suite(test_many=MANY_CLASSES.replace("    def test_2(self):\n        mark(self)", "    def test_2(self):\n        mark(self)\n        assert type(self).__name__ != 'C'"))
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_SPLIT_S='0.001')
        self.assertEqual(rc, 1, out)
        self.assertIn('unittest 1 failed twice', out)
        self.assertIn('C.test_2', out)

    def test_record_durations_writes_a_file_the_next_run_reads(self):
        s = self.suite(test_a=RECORDING, test_b=RECORDING, test_script=SCRIPT)
        rec = self.root / 'durations.json'
        rc, out = self.run_check('--suite', s, '--record-durations', str(rec))
        self.assertEqual(rc, 0, out)
        got = json.loads(rec.read_text())['suites']['s']
        self.assertEqual(sorted(got), ['script test_script.py', 'test_a', 'test_b'])
        self.assertTrue(all(v >= 0 for v in got.values()))

    def test_each_file_records_the_cpu_it_used_beside_its_wall_time(self):
        burn = 'import time, unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        end = time.process_time() + 0.4\n' \
               '        while time.process_time() < end:\n            pass\n'
        nap = 'import time, unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        time.sleep(0.4)\n'
        s = self.suite(test_burn=burn, test_nap=nap)
        rec = self.root / 'durations.json'
        rc, out = self.run_check('--suite', s, '--record-durations', str(rec))
        self.assertEqual(rc, 0, out)
        got = json.loads(rec.read_text())
        self.assertGreaterEqual(got['cpu']['s']['test_burn'], 0.35, got)
        self.assertLess(got['cpu']['s']['test_nap'], 0.2, got)
        self.assertGreaterEqual(got['suites']['s']['test_nap'], 0.35, got)

    def test_sigterm_during_parallel_jobs_leaves_nothing_behind(self):
        s = self.suite(**{'test_f%d' % i: RECORDING for i in range(4)})
        p = subprocess.Popen([sys.executable, '-B', str(self.repo / 'canon/ci/pr_check.py'), '--suite', s],
                             env=dict(self.env, FROSTLINE_PR_CHECK_WORKERS='4', FL_NAP='30'), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(p.stdout.close)
        import time
        end = time.monotonic() + 30
        while time.monotonic() < end and not list(self.short.glob('fpc-*/w*')):
            time.sleep(0.05)
        time.sleep(1)
        p.terminate()
        rc = p.wait(timeout=30)
        self.assertEqual(rc, 128 + 15, '' if rc == 128 + 15 else p.stdout.read())   # the output only when it is needed
        self.assertEqual(os.listdir(self.tmp), [])
        self.assertEqual(os.listdir(self.short), [], 'the short folders are removed too')

    def test_a_sigterm_waits_for_every_worker_however_python_marks_threads(self) -> None:
        """The pool's clean-up waits for every worker's report. Python 3.12 marks a running thread ended when a SystemExit interrupts
        a join on it, so a clean-up that trusted join let that worker print while the interpreter shut down (exit -6, 2026-12-11).
        That worker reports a second late here: the pool must still wait for it."""
        import signal
        import threading
        import time
        started, killed, finished = threading.Semaphore(0), threading.Event(), []

        def run_job(job: object) -> None:
            started.release()
            killed.wait(30)

        def done(job: PC.Job) -> None:
            if not threading.current_thread().is_alive():   # the worker Python wrongly marked ended
                time.sleep(1)
            finished.append(job.n)

        class Run:
            suite, lock, t0 = 's', threading.Lock(), None
        jobs = [PC.Job(Run(), n, 'units', [f'test_f{n}']) for n in range(4)]

        def terminate(signum: int, _frame: object) -> None:
            raise SystemExit(128 + signum)
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, terminate))

        def fire() -> None:
            for _ in jobs:
                started.acquire(timeout=30)
            time.sleep(0.3)                                  # the pool is waiting for its workers
            os.kill(os.getpid(), signal.SIGTERM)
        threading.Thread(target=fire, daemon=True).start()
        with mock.patch.object(PC, 'run_job', run_job), mock.patch.object(PC, 'kill_live', killed.set), \
                mock.patch.object(PC, 'worker_allowance', lambda own_slot=True: 4), \
                mock.patch.object(PC, 'MAX_WORKERS', 4), mock.patch.object(PC, 'HARD_WORKERS', 4), self.assertRaises(SystemExit):
            PC.run_pool(jobs, False, done)
        self.assertEqual(sorted(finished), [0, 1, 2, 3])

    def test_a_job_taken_before_a_sigterm_but_started_after_it_does_not_outlive_the_check(self) -> None:
        """A worker that took a job just before the stop starts its process after kill_live looked at LIVE: that process is ended too.
        (2026-12-11: such a job ran on after the check, in its deleted folder.) Here job 3 is started only once kill_live has run."""
        import signal
        import threading
        import time
        real_popen, real_kill_live = PC.subprocess.Popen, PC.kill_live
        started, taken, killed, procs = threading.Semaphore(0), threading.Event(), threading.Event(), []

        def popen(argv: list, **kwargs: object) -> subprocess.Popen:
            if argv[-1] == 'job3':
                taken.set()
                killed.wait(30)
            p = real_popen(argv, **kwargs)
            procs.append(p)
            started.release()
            return p

        def kill_live() -> None:
            real_kill_live()
            killed.set()

        def run_job(job: PC.Job) -> None:
            PC.test_process([sys.executable, '-c', 'import time; time.sleep(30)', f'job{job.n}'], base=self.tmp,
                            env=dict(os.environ, TMPDIR=str(self.tmp)), timeout=60, stopped=job.stopped)

        def ended(p: subprocess.Popen) -> None:
            if p.poll() is None:
                PC.kill_group(p)
                p.wait()

        class Run:
            suite, lock, t0 = 's', threading.Lock(), None
        jobs = [PC.Job(Run(), n, 'units', [f'test_f{n}']) for n in range(4)]

        def terminate(signum: int, _frame: object) -> None:
            raise SystemExit(128 + signum)
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, terminate))
        self.addCleanup(lambda: [ended(p) for p in procs])   # a test that failed leaves nothing either

        def fire() -> None:
            for _ in range(3):
                started.acquire(timeout=30)
            taken.wait(30)
            time.sleep(0.2)
            os.kill(os.getpid(), signal.SIGTERM)
        threading.Thread(target=fire, daemon=True).start()
        with mock.patch.object(PC.subprocess, 'Popen', popen), mock.patch.object(PC, 'kill_live', kill_live), \
                mock.patch.object(PC, 'run_job', run_job), mock.patch.object(PC, 'worker_allowance', lambda own_slot=True: 4), \
                mock.patch.object(PC, 'MAX_WORKERS', 4), mock.patch.object(PC, 'HARD_WORKERS', 4), self.assertRaises(SystemExit):
            PC.run_pool(jobs, False, lambda job: None)
        started.acquire(timeout=30)                              # job 3's process, started after the stop
        end = time.monotonic() + 5
        while any(p.poll() is None for p in procs) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(len(procs), 4)
        self.assertEqual([p.poll() for p in procs], [-signal.SIGKILL] * 4)

    # ---- --changed

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.repo)] + list(args), check=True, capture_output=True,
                       env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@t'))

    def test_changed_runs_only_the_test_files_a_diff_can_reach(self):
        s = self.suite(test_lib='import lib, unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(lib.X, 1)\n',
                       test_via='import mid, unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(mid.Y, 1)\n',
                       test_other=BROKEN)
        (self.repo / s / 'lib.py').write_text('X = 1\n')
        (self.repo / s / 'mid.py').write_text('import lib\nY = lib.X\n')
        self.git('init', '-q', '-b', 'main')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'base')
        self.git('checkout', '-q', '-b', 'topic')
        (self.repo / s / 'lib.py').write_text('X = 1\n# changed\n')
        rc, out = self.run_check('--suite', s, '--changed')
        self.assertEqual(rc, 0, out)                      # test_other (always failing) is not reached from lib
        self.assertRegex(out, r'PR-CHECK changed: \d+ files differ from the merge base; 2 test files selected in 1 suites')
        self.assertRegex(out, r'PR-CHECK tests PASS suite=s unittest=2 ')
        self.assertIn('--changed: not the check of record', out.strip().splitlines()[-1])
        self.assertNotIn('PR-CHECK slot', out)
        self.assertEqual(self.run_check('--suite', s, '--changed', '--lint')[0], 2)

    def test_changed_with_a_change_no_test_names_runs_nothing(self):
        s = self.suite(test_other=BROKEN)
        self.git('init', '-q', '-b', 'main')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'base')
        (self.repo / 'README.md').write_text('docs only\n')
        rc, out = self.run_check('--suite', s, '--changed')
        self.assertEqual(rc, 0, out)
        self.assertIn('nothing to run; not the check of record', out)

    # ---- the short test folders (2026-11-22)

    SOCKET = (
        "import os, socket, tempfile, unittest\n"
        "class T(unittest.TestCase):\n"
        "    def test_binds_a_unix_socket_under_tmpdir(self):\n"
        "        d = tempfile.mkdtemp()\n"
        "        self.addCleanup(__import__('shutil').rmtree, d, True)\n"
        "        s = socket.socket(socket.AF_UNIX)\n"
        "        self.addCleanup(s.close)\n"
        "        s.bind(os.path.join(d, 'a-socket-with-a-fairly-long-name.sock'))\n"
        "        self.assertLess(len(os.environ['TMPDIR']), 40)\n")

    def test_a_unix_socket_test_passes_under_a_very_long_scratch_parent(self):
        long = self.root / ('a-deliberately-long-scratch-parent-' * 3) / ('and-another-level-' * 2)
        long.mkdir(parents=True)
        self.assertGreater(len(str(long)), 150)
        short = Path(tempfile.mkdtemp(prefix='fpt-', dir='/tmp'))     # a real short parent: this test's own folders are deep
        self.addCleanup(shutil.rmtree, short, True)
        s = self.suite(test_sock=self.SOCKET)
        rc, out = self.run_check('--suite', s, TMPDIR=str(long), FROSTLINE_PR_CHECK_WORKERS='1', FROSTLINE_PR_CHECK_SHORT_PARENT=str(short))
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK tests PASS suite=s unittest=1')
        self.assertEqual(os.listdir(long), [], 'the run folder is removed')
        self.assertEqual(os.listdir(short), [], 'and so is the short folder')

    def test_the_short_folder_is_listed_for_leftovers_and_removed(self):
        s = self.suite(test_leaky=LEAKY_SHORT)
        rc, out = self.run_check('--suite', s)
        self.assertEqual(rc, 1, out)
        self.assertIn('PR-CHECK temp FAIL: 1 entries left', out)
        self.assertIn('test_leaky.T.test_leaves_a_file', out)
        self.assertEqual(os.listdir(self.short), [])

    def test_a_short_folder_of_a_killed_run_is_removed_by_the_next_run(self):
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait()
        stale = self.short / 'fpc-stale001'
        (stale / 'w1').mkdir(parents=True)
        (stale / 'owner.pid').write_text('%d\n' % dead.pid)
        live = self.short / 'fpc-live0001'
        live.mkdir()
        (live / 'owner.pid').write_text('%d\n' % os.getpid())
        rc, out = self.run_check('--suite', self.suite('s', test_a=RECORDING))
        self.assertEqual(rc, 0, out)
        self.assertEqual(sorted(os.listdir(self.short)), ['fpc-live0001'])

    def test_the_short_folder_counts_in_the_scratch_cap(self):
        if PC.user_manager_env()[0] is None:
            self.skipTest('no systemd user manager: the budget cannot run here')
        s = self.suite(test_big=BIG_SHORT)
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_BUDGET='on', FROSTLINE_PR_CHECK_SCRATCH_MAX='20M')
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r'PR-CHECK FAIL budget: the scratch passed its cap')
        self.assertEqual(os.listdir(self.short), [])

    # ---- review of #1187 (REVIEW-ci5.md, 2026-11-22): each test fails on the head the review was made of

    def intervals(self, prefix):
        out = []
        for f in self.marks.glob(prefix + '*'):
            a, b = f.read_text().split()
            out.append((float(a), float(b)))
        return out

    def test_a_rerun_never_runs_beside_another_suites_tests(self):
        a = self.suite('a', test_p0=RERUN_PROBE)
        b = self.suite('b', test_r=RECORDING)
        rc, out = self.run_check('--suite', a, '--suite', b, FROSTLINE_PR_CHECK_WORKERS='2', FL_NAP='4', FL_RNAP='0.2')
        self.assertEqual(rc, 0, out)
        self.assertIn('rerun_passed=1', out)
        (rerun_start, _), = self.intervals('rerun-')
        ends = [t1 for _, t1 in self.intervals('test_r-')]
        self.assertTrue(ends, out)
        self.assertGreaterEqual(rerun_start, max(ends), 'the rerun started while the other suite was still running')

    def test_reruns_stay_within_the_worker_allowance(self):
        suites = [self.suite('s%d' % i, **{'test_p%d' % i: RERUN_PROBE}) for i in range(4)]
        args = [x for s in suites for x in ('--suite', s)]
        rc, out = self.run_check(*args, FROSTLINE_PR_CHECK_WORKERS='2', FL_RNAP='1.5')
        self.assertEqual(rc, 0, out)
        iv = self.intervals('rerun-')
        self.assertEqual(len(iv), 4)
        most = max(sum(1 for a, b in iv if a <= t < b) for t, _ in iv)
        self.assertLessEqual(most, 2, 'more rerun processes at once than the allowance: %s' % iv)

    def test_two_files_writing_the_same_relative_path_do_not_share_a_folder(self):
        s = self.suite(test_w1=RELATIVE_WRITER, test_w2=RELATIVE_WRITER)
        rc, out = self.run_check('--suite', s, FROSTLINE_PR_CHECK_WORKERS='2')
        self.assertEqual(rc, 1, out)
        self.assertIn('PR-CHECK temp FAIL: 2 entries', out)           # one in each job's own folder, each with the test that made it
        self.assertIn('test_w1.T.test_writes_by_a_relative_path', out)
        self.assertIn('test_w2.T.test_writes_by_a_relative_path', out)
        self.assertFalse((self.repo / s / 'shared.txt').exists(), 'written into the suite folder')

    def test_a_job_has_its_own_home(self):
        s = self.suite(test_home='import os, unittest\nclass T(unittest.TestCase):\n    def test_home(self):\n'
                                '        self.assertTrue(os.environ["HOME"].startswith(os.environ["FL_RUN_ROOT"]), os.environ["HOME"])\n'
                                '        self.assertNotEqual(os.environ["HOME"], os.environ["TMPDIR"])\n')
        rc, out = self.run_check('--suite', s)
        self.assertEqual(rc, 0, out)

    def test_a_retry_that_passes_but_leaves_a_file_is_a_leak(self):
        s = self.suite(test_leak=RETRY_LEAK)
        rc, out = self.run_check('--suite', s)
        self.assertEqual(rc, 1, out)
        self.assertIn('PR-CHECK temp FAIL', out)
        self.assertIn('retry-leak.txt', out)
        self.assertIn('RERUN-PASSED', out)

    def test_a_script_retry_that_passes_but_leaves_a_file_is_a_leak(self):
        s = self.suite(test_script_leak=SCRIPT_RETRY_LEAK)
        rc, out = self.run_check('--suite', s)
        self.assertEqual(rc, 1, out)
        self.assertIn('PR-CHECK temp FAIL', out)
        self.assertIn('script-retry-leak.txt', out)

    def test_a_job_that_ran_no_test_fails_even_when_the_suite_ran_others(self):
        s = self.suite(test_ok=RECORDING, test_empty=NO_TESTS)
        rc, out = self.run_check('--suite', s)
        self.assertEqual(rc, 1, out)
        self.assertIn('ran 0 tests: test_empty', out)

    def test_the_inventory_is_what_python_dash_m_unittest_runs(self):
        s = self.suite(test_roles=GUARD_IN_THE_MIDDLE, shared_base=BASE)
        rc, out = self.run_check('--suite', s, '--inventory')
        self.assertEqual(rc, 0, out)
        inv = json.loads(out[out.index('{'):])
        got = inv['suites'][s]['unittest']['test_roles']
        r = subprocess.run([sys.executable, '-B', '-m', 'unittest', '-v', 'test_roles'], cwd=self.repo / s / 'tests', capture_output=True, text=True,
                           env=dict(self.env, PYTHONPATH=str(self.repo / s / 'tests')))
        want = sorted(re.findall(r'\((\S+)\) \.\.\. ok', r.stderr))
        self.assertEqual(len(want), 5, r.stderr)
        self.assertEqual(got, want)
        self.assertEqual(inv['tests'], 5)
        rc, out = self.run_check('--suite', s)
        self.assertEqual(rc, 0, out)
        self.assertIn('unittest=5 scripts=0', out)

    def test_probing_the_slots_creates_nothing(self):
        d = self.root / 'probe'
        d.mkdir()
        (d / 'slot-0').write_text('')
        with mock.patch.object(PC, 'SLOT_DIR', d):
            self.assertEqual(PC.active_checks(), 0)
        self.assertEqual(os.listdir(d), ['slot-0'], 'the probe made slot files with its own umask')


class LocalTurn(unittest.TestCase):
    """A check's work on dev-box (--fast, a full check's pre-check, --lint) waits for a local turn in arrival order, sized from the
    CPUs and the load, instead of running into its own budget (12-15: load 110 on 16 CPUs, fast Ruff CANNOT RUN three times)."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)
        for patcher in (mock.patch.object(PC, 'SLOT_DIR', self.dir), mock.patch.object(os, 'cpu_count', return_value=4),
                        mock.patch.object(os, 'getloadavg', return_value=(0.0, 0.0, 0.0)),
                        mock.patch.dict(os.environ, {k: '' for k in PC.NESTED_ENVS})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_one_turn_for_each_four_cpus_and_fewer_as_the_load_passes_the_cpus(self):
        for cpus, load, turns in ((16, 0, 4), (16, 16, 4), (16, 32.5, 3), (16, 48, 2), (16, 110, 1), (2, 0, 1), (8, 200, 1)):
            self.assertEqual(PC.local_allowance(cpus, load), turns, (cpus, load))

    def test_a_check_waits_its_turn_behind_an_older_waiter_and_says_so(self):
        # the folders before the holder: it opens local/slot-0 at once, and a holder that ran before a later mkdir died on
        # FileNotFoundError and said nothing (12-16, a release check on check-runner2: readline() was '')
        (self.dir / 'local/queue').mkdir(parents=True)
        holder = subprocess.Popen([sys.executable, '-c', 'import fcntl, sys, time\n'
                                   'f = open(sys.argv[1], "a+"); fcntl.flock(f, fcntl.LOCK_EX); print("held", flush=True); time.sleep(300)',
                                   str(self.dir / 'local/slot-0')], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline(), 'held\n')
        older = self.dir / 'local/queue' / ('%020d-%d' % (time.time_ns() - 10**9, os.getpid()))
        older.write_text('elsewhere\n')
        said = []
        self.assertIsNone(PC.local_turn(wait_s=2, note=said.append))
        self.assertIn('PR-CHECK waiting for a local check slot (1 ahead): 1 at a time here (4 CPUs, load 0)', said[0])
        self.assertIn('no local check slot came free in 2 s', said[-1])
        self.assertEqual(os.listdir(self.dir / 'local/queue'), [older.name], 'its own ticket is gone')
        older.unlink()
        # however the holder ends, the kernel frees the turn: the waiter takes it and says how long it waited
        said.clear()
        threading.Timer(1.5, holder.kill).start()
        turn = PC.local_turn(wait_s=60, note=said.append)
        self.assertIsNotNone(turn)
        turn.close()
        self.assertIn('(0 ahead)', said[0])
        self.assertRegex(said[-1], r'PR-CHECK local check slot taken after \d+s')

    def test_a_free_turn_is_taken_at_once_without_a_word_and_a_nested_run_takes_none(self):
        said = []
        os.cpu_count.return_value = 8
        turns = [PC.local_turn(wait_s=0, note=said.append)]
        self.assertEqual(turns[0].name, str(self.dir / 'local/slot-0'))
        with mock.patch.object(os, 'getloadavg', return_value=(200.0, 0, 0)):
            self.assertIsNone(PC.local_turn(wait_s=0, note=said.append))   # 8 CPUs at load 200: one turn, and it is held
        turns.append(PC.local_turn(wait_s=0, note=said.append))         # load 0: two
        self.assertEqual(turns[1].name, str(self.dir / 'local/slot-1'))
        for k in PC.NESTED_ENVS:
            with mock.patch.dict(os.environ, {k: '1'}):
                nested = PC.local_turn(wait_s=0, note=said.append)
                self.assertEqual(nested.name, os.devnull)
                nested.close()
        for turn in turns:
            turn.close()
        self.assertEqual(len(said), 1, said)   # the one refusal at load 200, with no wait to say


class Planner(unittest.TestCase):
    def runs(self, durations, sizes=None):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        tests_dir = Path(t.name) / 'tests'
        tests_dir.mkdir()
        names = sorted(set(durations) | set(sizes or {}))
        for n in names:
            (tests_dir / (n + '.py')).write_text('x' * (sizes or {}).get(n, 10))
        sr = PC.SuiteRun('s', Path(t.name) / 'work', {}, tests_dir, Path(t.name))
        sr.units, sr.durations = names, dict(durations)
        return sr

    def test_every_file_is_in_exactly_one_job_and_the_biggest_is_alone(self):
        d = {'big': 100.0, **{'f%d' % i: 5.0 for i in range(30)}, **{'tiny%d' % i: 0.1 for i in range(20)}}
        sr = self.runs(d)
        with mock.patch.object(PC, 'JOB_FILES', 3), mock.patch.object(PC, 'SPLIT_S', 0):
            PC.plan_jobs([sr])
        files = [n for j in sr.jobs for n in j.names]
        self.assertEqual(sorted(files), sorted(d))
        self.assertEqual([j.names for j in sr.jobs if 'big' in j.names], [['big']])
        self.assertTrue(all(len(j.names) <= 3 for j in sr.jobs))

    def test_a_file_with_no_record_is_sized_by_its_bytes(self):
        sr = self.runs({'known': 10.0}, sizes={'known': 1000, 'unknown': 5000})
        with mock.patch.object(PC, 'JOB_FILES', 1), mock.patch.object(PC, 'SPLIT_S', 0):
            PC.plan_jobs([sr])
        est = {j.names[0]: j.est for j in sr.jobs}
        self.assertAlmostEqual(est['known'], 10.0)
        self.assertAlmostEqual(est['unknown'], 50.0)      # the rate of the files that have a record: 10 s per 1000 bytes

    def test_a_file_longer_than_split_s_is_cut_into_parts_that_each_run_alone(self):
        sr = self.runs({'big': 100.0, 'small': 5.0, 'other': 4.0})
        with mock.patch.object(PC, 'JOB_FILES', 8), mock.patch.object(PC, 'SPLIT_S', 30.0):
            PC.plan_jobs([sr])
        parts = [j.names for j in sr.jobs if any(n.startswith('big') for n in j.names)]
        self.assertEqual(parts, [['big@0/4'], ['big@1/4'], ['big@2/4'], ['big@3/4']])
        self.assertEqual(sorted(n for j in sr.jobs for n in j.names if not n.startswith('big')), ['other', 'small'])
        self.assertTrue(all(abs(j.est - 25.0) < 1e-9 for j in sr.jobs if j.names[0].startswith('big')))

    def test_parts_never_exceed_max_parts(self):
        sr = self.runs({'huge': 10000.0})
        with mock.patch.object(PC, 'SPLIT_S', 1.0):
            PC.plan_jobs([sr])
        self.assertEqual(len(sr.jobs), PC.MAX_PARTS)

    def test_the_durations_cache_is_read_over_the_durations_file(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        f, c = Path(t.name) / 'd.json', Path(t.name) / 'cache.json'
        f.write_text(json.dumps({'suites': {'s': {'a': 1.0, 'b': 2.0}}, 'classes': {'s': {'a.A': 1.0}}}))
        c.write_text(json.dumps({'suites': {'s': {'b': 9.0, 'new': 3.0}}, 'classes': {'s': {'a.A': 4.0}}}))
        with mock.patch.object(PC, 'DURATIONS_FILE', f), mock.patch.object(PC, 'DURATIONS_CACHE', c):
            self.assertEqual(PC.load_durations(), {'s': {'a': 1.0, 'b': 9.0, 'new': 3.0}})
            self.assertEqual(PC.load_durations(key='classes'), {'s': {'a.A': 4.0}})
            self.assertEqual(PC.load_durations(f), {'s': {'a': 1.0, 'b': 2.0}})     # an explicit file is read alone

    def test_serial_files_are_each_their_own_exclusive_job(self):
        sr = self.runs({'a': 1.0, 'b': 1.0, 'c': 1.0})
        with mock.patch.object(PC, 'SERIAL_UNITS', {'s': {'b'}}), mock.patch.object(PC, 'JOB_FILES', 8):
            PC.plan_jobs([sr])
        self.assertEqual([j.names for j in sr.jobs if j.exclusive], [['b']])
        self.assertEqual(sorted(n for j in sr.jobs if not j.exclusive for n in j.names), ['a', 'c'])

    def test_a_file_that_sets_the_run_folder_shares_a_job_only_with_others_that_do(self):
        sr = self.runs({'a': 1.0, 'b': 1.0, 'c': 1.0, 'd': 1.0})
        for n in ('b', 'd'):
            (sr.tests_dir / (n + '.py')).write_text('from _scratch import run_folder_tmp\nrun_folder_tmp()  # fixtures\n')
        (sr.tests_dir / 'c.py').write_text('def f():\n    run_folder_tmp()\n# run_folder_tmp()\n')   # not at module level
        with mock.patch.object(PC, 'JOB_FILES', 8), mock.patch.object(PC, 'SPLIT_S', 0):
            PC.plan_jobs([sr])
        self.assertEqual(sorted(j.names for j in sr.jobs), [['a', 'c'], ['b', 'd']])

    def test_durations_file_missing_or_broken_is_no_durations(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.assertEqual(PC.load_durations(Path(t.name) / 'none.json'), {})
        bad = Path(t.name) / 'bad.json'
        bad.write_text('{not json')
        self.assertEqual(PC.load_durations(bad), {})
        bad.write_text(json.dumps({'suites': {'s': {'a': 2}}}))
        self.assertEqual(PC.load_durations(bad), {'s': {'a': 2.0}})

    def test_the_cpus_are_shared_out_among_the_checks_running(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        held = []
        with mock.patch.multiple(PC, SLOT_DIR=Path(t.name), cpu_count=lambda: 8, MAX_WORKERS=8, WORKERS_PER_CPU=1.0), \
                mock.patch.dict(os.environ, {'FROSTLINE_PR_CHECK_WORKERS': ''}):
            self.assertEqual(PC.worker_allowance(), 8)
            for i in range(3):
                f = open(Path(t.name) / ('slot-%d' % i), 'a+')
                fcntl.flock(f, fcntl.LOCK_EX)
                held.append(f)
                self.assertEqual(PC.active_checks(), i + 1)
                self.assertEqual(PC.worker_allowance(), 8 // (i + 1))
            self.assertEqual(PC.worker_allowance(own_slot=False), 2)
            with mock.patch.multiple(PC, MAX_WORKERS=12, WORKERS_PER_CPU=1.5):
                self.assertEqual(PC.worker_allowance(), 4)
                self.assertEqual(PC.worker_allowance(own_slot=False), 3)
            held[0].close()
            self.assertEqual(PC.active_checks(), 2)
        for f in held:
            f.close()
        with mock.patch.dict(os.environ, {'FROSTLINE_PR_CHECK_WORKERS': '3'}):
            self.assertEqual(PC.worker_allowance(), 3)

    def test_the_box_cpu_meter_reads_the_idle_share_between_two_samples(self):
        reads = iter([(100, 50, 0), (200, 80, 5_000_000), (300, 80, 5_000_000)])
        m = PC.CpuMeter(window=0.0, read=lambda: next(reads))
        self.assertIsNone(m.idle)
        self.assertAlmostEqual(m.idle_share(), 0.30)     # 30 of 100 ticks idle
        self.assertGreater(m.stall, 1.0)                 # 5 s of waiting for a CPU in a window of a few microseconds
        self.assertAlmostEqual(m.idle_share(), 0.0)      # none of the next 100
        self.assertAlmostEqual(m.stall, 0.0)
        self.assertEqual(m.samples, 2)
        self.assertIsNone(PC.CpuMeter(window=0.0, read=lambda: None).idle_share())

    def test_a_job_counts_as_the_cpu_its_files_used_per_second_of_their_wall_time(self):
        sr = self.runs({'waits': 40.0, 'works': 10.0, 'half': 10.0, 'new': 5.0})
        sr.cpu = {'waits': 2.0, 'works': 12.0, 'half': 5.0}
        self.assertEqual(PC.cpu_share(sr, ['works']), 1.0)                       # more CPU than wall (children): one CPU
        self.assertEqual(PC.cpu_share(sr, ['waits']), PC.SHARE_MIN)               # a sleeper counts at least SHARE_MIN
        self.assertAlmostEqual(PC.cpu_share(sr, ['half']), 0.5)
        self.assertAlmostEqual(PC.cpu_share(sr, ['half@1/3']), 0.5)               # a part, by its whole file
        self.assertEqual(PC.cpu_share(sr, ['half', 'waits']), PC.SHARE_MIN)        # 7 CPU s over 50 s together
        self.assertEqual(PC.cpu_share(sr, ['new']), 1.0)                          # no CPU record: one CPU, as before
        self.assertEqual(PC.cpu_share(sr, ['half', 'new']), 1.0)
        with mock.patch.object(PC, 'SPLIT_S', 0):
            PC.plan_jobs([sr])
        self.assertEqual({tuple(j.names): j.share for j in sr.jobs},
                         {('waits',): PC.SHARE_MIN, ('works',): 1.0, ('half',): 0.5, ('new',): 1.0})

    def admitted(self, shares, fair, idle=None):
        """The most jobs of these shares run_pool ran at once with a fair share of FAIR processes and a box whose CPU meter reads IDLE."""
        import threading
        lock, now, most = threading.Lock(), [0], [0]
        go = threading.Event()

        def run_job(job):
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
            go.wait(0.6)
            with lock:
                now[0] -= 1

        class Run:
            suite, lock, t0 = 's', threading.Lock(), None
        jobs = []
        for n, share in enumerate(shares):
            job = PC.Job(Run(), n, 'units', [f'test_f{n}'], est=10.0 - n * 0.01)
            job.share = share
            jobs.append(job)
        with mock.patch.object(PC, 'run_job', run_job), mock.patch.object(PC, 'worker_allowance', lambda own_slot=True: fair), \
                mock.patch.object(PC.CpuMeter, 'idle_share', lambda self: idle), mock.patch.object(PC, 'fixed_workers', lambda environ=None: None):
            PC.run_pool(jobs, False, lambda job: None)
        return most[0]

    def test_jobs_that_mostly_wait_run_beyond_the_share_up_to_the_extra_bound_and_cpu_bound_jobs_do_not(self):
        self.assertEqual(self.admitted([1.0] * 8, fair=2), 2)                     # whole CPUs: the share, as before
        self.assertEqual(self.admitted([0.25] * 8, fair=2), PC.extra_allowance(2))   # 4 x 0.25 = 1 CPU, but never past the bound
        self.assertEqual(self.admitted([1.0, 1.0, 0.5, 0.5, 0.5], fair=3), 4)      # 1+1 by count, then 0.5 fits (2.5), the next would not
        self.assertEqual(self.admitted([0.25] * 4, fair=1), 2)                    # fair 1: up to 2 processes

    def test_a_check_may_run_beyond_its_share_only_up_to_the_extra_factor_and_the_hard_cap(self):
        with mock.patch.object(PC, 'EXTRA_FACTOR', 2.0), mock.patch.object(PC, 'HARD_WORKERS', 16):
            self.assertEqual(PC.extra_allowance(3), 6)
            self.assertEqual(PC.extra_allowance(8), 16)
            self.assertEqual(PC.extra_allowance(12), 16)
            self.assertEqual(PC.extra_allowance(1), 2)



if __name__ == '__main__':
    unittest.main()
