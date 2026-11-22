#!/usr/bin/env python3
"""The pull-request check: lint, then the CLI unit tests. Minutes, not hours; needs no Apple file, no kit and no device.

Run it before you push, from anywhere in the repo:

    python3 canon/ci/pr_check.py            # lint + every suite
    python3 canon/ci/pr_check.py --lint     # lint only
    python3 canon/ci/pr_check.py --tests    # tests only
    python3 canon/ci/pr_check.py --suite canon/stack/tools   # one suite

`.github/workflows/pr-check.yml` runs exactly this when it is started by hand (no GitHub-hosted run per pull request
since 2026-11-19; this local run is the check of record). Exit 0 = pass, 1 = a check failed,
2 = the check could not run (a tool is missing, or no slot came free; the message says which and what to do).

Three things it does so that a busy box does not decide the result (2026-11-19):
- One slot of five. A run that executes tests first takes one of five machine-wide slots (flock files under
  /tmp/frostline-pr-check-slots) and prints its place in the queue while it waits. The kernel frees a slot when its
  holder dies, however it dies. Do not wait by hand for a quiet box: start the check, it queues.
- Its own temporary folder. Every suite gets a private TMPDIR inside one folder per run. That folder is removed when the
  run ends: pass, fail, Ctrl-C, SIGTERM, a suite's timeout. A run killed with SIGKILL cannot clean up; the next run
  removes its folder. What a suite left behind is listed before removal with the test that made it, and fails the run.
- Reruns are named. A test that fails is run once more, alone, after its suite. If it passes then, the run can still
  pass, and the test's name is printed at the end as RERUN-PASSED: a test that needs a second try is a bug to report.

A memory budget (2026-11-21). On a box with a systemd user manager the tests run in a transient user scope
(`frostline-pr-check-PID.scope`) with MemoryMax (RAM and tmpfs pages together, no swap) and the whole scope killed at once
on an out-of-memory (OOMPolicy=kill); the run folder (the scratch; on dev-box TMPDIR=/dev/shm, which is RAM) has its own
cap, watched every 2 s. The process you started stays outside the scope: it prints the limits first, stops the scope when
the scratch passes its cap, removes the run folder however the check ended, and says which budget was exceeded:
`PR-CHECK FAIL budget: ...`. Nothing outside the scope is touched. On 2026-11-20 checks and worktrees under /dev/shm took
dev-box to 26 GB of 40 and the out-of-memory killer took other tenants' processes. Without a reachable user manager a
check whose scratch is RAM does not start (exit 2); on disk it runs without a budget and says so.
FROSTLINE_PR_CHECK_BUDGET=off runs without a budget (a box of your own, or the measurement); never on a shared box.

`--wait` is the form for a lane that has nothing else to do while it runs (and for `run_in_background`): it queues, runs, keeps the
whole output in a log file and prints at most 15 lines: PASS or FAIL with the time, the failing tests, the RERUN-PASSED names and the log
path. Same exit status. Nothing needs polling: start it once, read it once (lane trace audit 1120, pattern 7).

One test file without the whole check: `pr_check.py --suite DIR --only test_name` (same private TMPDIR, no slot, and
its last line says it is not the check of record). Use it instead of `python3 -m unittest`, which leaves its temporary
folders in /tmp when it is interrupted.

What it runs
- Lint: ruff on the Python the CLI, the runners, the scoreboard and the lane tools are made of, with the rules that only
  flag real defects (a file that does not parse, an undefined name, a comparison that is always wrong). Style is not checked.
- Tests: every `tests/test_*.py` in the suites below. A file that defines a `TestCase` runs under unittest; a file that
  does not is a script test and passes when it exits 0.

Add a suite: put its folder in canon/ci/suites.json (`public` if it ships, else `private`). Add a lint root: the same file.
"""
import argparse
import fcntl
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

# The suites and lint roots are in canon/ci/suites.json, in a `public` section (ships in the open-source tree) and a `private`
# one (lab tooling). The private tree runs both; an export carries a copy with only `public`. Paths are relative to the repo root.
SUITES_FILE = REPO / 'canon/ci/suites.json'


def load_suites(path=SUITES_FILE):
    """-> (suites, lint_roots): public first, then private. A file that is unreadable or lacks a public section is an error."""
    try:
        d = json.loads(Path(path).read_text())
        pub = d['public']
        out = ([*pub['suites'], *d.get('private', {}).get('suites', [])],
               [*pub['lint_roots'], *d.get('private', {}).get('lint_roots', [])])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise SystemExit('PR-CHECK CANNOT RUN: %s is unreadable or has no public section (%s: %s)' % (path, type(e).__name__, e))
    return out


# Folders that hold a `tests/` folder of test_*.py files, and the roots ruff reads.
SUITES, LINT_ROOTS = load_suites()

# E9 = does not parse, F63 = comparison that is always wrong, F7 = statement in a place it cannot be,
# F82 = undefined name. Nothing about style.
LINT_RULES = 'E9,F63,F7,F82'
RUFF_VERSION = '0.17.5'

# Host tools and Python modules the tests call (the same ones the installer puts on a Frostline box). Missing one makes
# tests error for a reason that is not the pull request's.
HOST_TOOLS = {'zstd': 'sudo apt-get install -y zstd'}
HOST_MODULES = {'PIL': 'sudo apt-get install -y python3-pil', 'numpy': 'sudo apt-get install -y python3-numpy'}

SUITE_TIMEOUT = 900

# The machine-wide slots (see the docstring). The folder is fixed, not under TMPDIR: every lane on the box must meet in it.
# Three since 2026-11-20 (were two). MEASURED on the 8-core release box with both slots busy and seven more runs queued: a
# check is mostly serial, about 0.7 of one core (131 s of reaped CPU plus its running suite's 126 s in about 400 s) and
# about 0.7 GB; the queue, not the box, was the cost (20 to 40 minutes per check). The wall-clock tests that fail on a loaded
# box failed at load 40 to 60 from other work, which a third run (under one core) does not make.
# Five since 2026-11-22 (were three): on 2026-11-21 the queue was 17 waiting, about 85 minutes, with the box (10 CPUs, 48 GB) at load 5 to 16. A check
# is MemoryMax 2 GB, so five hold at most 10 GB. Clients of older branches still use slots 0 to 2 only (OLD_SLOTS): a new client takes the extra
# slots 3 and 4 first, so the old ones can still get theirs, and the two kinds together are never more than five.
SLOTS = 5
OLD_SLOTS = 3
SLOT_DIR = Path(os.environ.get('FROSTLINE_PR_CHECK_SLOT_DIR') or '/tmp/frostline-pr-check-slots')   # the variable is for this file's tests
SLOT_WAIT = 3600
RUN_PREFIX = 'frostline-pr-check-'

# These legacy fixtures sit outside the tools-only lane. Scope their scratch
# to the test subprocess until the scoreboard owns the fixture cleanup.
SCOREBOARD_SUITE = 'canon/stack/scoreboard/tools'
LEGACY_SCOREBOARD_UNITS = {'test_audio_peak', 'test_flow_and_scrub_installed', 'test_parity_board', 'test_secret_audit'}
LEGACY_SCOREBOARD_SCRIPTS = {'test_drawn'}


def say(msg):
    print(msg, flush=True)


def ruff_cmd():
    if shutil.which('ruff'):
        return ['ruff']
    if shutil.which('uvx'):
        return ['uvx', f'ruff@{RUFF_VERSION}']
    return None


def lint(env):
    cmd = ruff_cmd()
    if cmd is None:
        say(f'PR-CHECK lint CANNOT RUN: ruff is missing. Get it with `pipx install ruff=={RUFF_VERSION}` '
            f'(or install uv, then this script calls `uvx ruff@{RUFF_VERSION}`).')
        return 2
    roots = [r for r in LINT_ROOTS if (REPO / r).exists()]
    t0 = time.time()
    r = subprocess.run(cmd + ['check', '--select', LINT_RULES, '--no-cache', '--output-format', 'concise'] + roots,
                       cwd=REPO, env=env)
    dt = time.time() - t0
    if r.returncode == 0:
        say(f'PR-CHECK lint PASS rules={LINT_RULES} roots={len(roots)} {dt:.0f}s')
        return 0
    say(f'PR-CHECK lint FAIL rules={LINT_RULES} {dt:.0f}s: fix the lines above '
        f'(same command locally: python3 canon/ci/pr_check.py --lint)')
    return 1


def split_tests(tests_dir):
    """(unittest modules, script files). A script test defines no TestCase and runs its checks when executed."""
    units, scripts = [], []
    for f in sorted(tests_dir.glob('test_*.py')):
        text = f.read_text(errors='replace')
        if re.search(r'\bTestCase\b', text):
            units.append(f.stem)
        else:
            scripts.append(f)
    return units, scripts


def force_rmtree(path):
    """Remove a folder whatever the tests did to its permissions. Never follows a link out of it."""
    def retry(fn, p, _exc):
        try:
            os.chmod(os.path.dirname(p), 0o700)
            os.chmod(p, 0o700)
            fn(p)
        except OSError:
            pass
    if os.path.islink(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path, onerror=retry)


def test_process(argv, *, base, env, timeout, legacy=False):
    """Run one test process in its own session; on a timeout or any way out of this function its whole group is killed."""
    scratch = tempfile.mkdtemp(prefix='scoreboard-fixtures-', dir=env['TMPDIR']) if legacy else env['TMPDIR']
    p = subprocess.Popen(argv, cwd=base, env=dict(env, TMPDIR=scratch, TEMP=scratch, TMP=scratch), start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
    try:
        out, _ = p.communicate(timeout=timeout)
        return subprocess.CompletedProcess(argv, p.returncode, out)
    except subprocess.TimeoutExpired:
        kill_group(p)
        out, _ = p.communicate()
        raise subprocess.TimeoutExpired(argv, timeout, output=out)
    finally:
        kill_group(p)      # a test's own children do not outlive the suite (and cannot keep writing into the folder)
        if legacy:
            force_rmtree(scratch)


def kill_group(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


# ---- the unit runner: `python -m unittest NAMES` plus two records (who failed, who left what in TMPDIR) -----------------

def run_units(result_path, names):
    """Runs in the test process (this file started with --_units). Same loader, runner and output as `python -m unittest`."""
    sys.path[0] = os.getcwd()            # as `python -m unittest` in the suite folder, and never this file's folder
    sys.argv = ['python -m unittest'] + list(names)
    tmp = os.environ.get('TMPDIR') or tempfile.gettempdir()
    made = {}

    def ls():
        try:
            return set(os.listdir(tmp))
        except OSError:
            return set()

    class Tracking(unittest.TextTestResult):
        def startTest(self, test):
            self._fl_before = ls()
            super().startTest(test)

        def stopTest(self, test):
            for n in ls() - getattr(self, '_fl_before', set()):
                made.setdefault(n, test.id())
            super().stopTest(test)

    class Runner(unittest.TextTestRunner):
        resultclass = Tracking

    prog = unittest.main(module=None, argv=sys.argv, testRunner=Runner, exit=False)
    res = prog.result
    failed, not_rerunnable = [], 0
    for test, _tb in res.failures + res.errors + [(t, None) for t in res.unexpectedSuccesses]:
        case = getattr(test, 'test_case', test)          # a failing subTest names its test
        if isinstance(case, unittest.TestCase) and type(case).__module__ != 'unittest.loader':
            if case.id() not in failed:
                failed.append(case.id())
        else:
            not_rerunnable += 1                          # setUpClass, setUpModule, a module that does not import
    Path(result_path).write_text(json.dumps({'ran': res.testsRun, 'failed': failed, 'not_rerunnable': not_rerunnable,
                                             'made': {n: t for n, t in made.items() if os.path.lexists(os.path.join(tmp, n))}}))
    return 0 if res.wasSuccessful() else 1


def units_process(names, *, base, env, result, legacy=False):
    """-> (output, exit code, record or None). The record is missing when the process timed out or died."""
    result.unlink(missing_ok=True)
    try:
        r = test_process([sys.executable, str(Path(__file__).resolve()), '--_units', str(result)] + names, base=base, env=env,
                         timeout=SUITE_TIMEOUT, legacy=legacy)
        out, rc = r.stdout, r.returncode
    except subprocess.TimeoutExpired as e:
        out, rc = e.output or '', 124
    try:
        rec = json.loads(result.read_text())
    except (OSError, ValueError):
        rec = None
    return out, rc, rec


def run_suite(suite, env, work, only=None):
    """Returns (failed: bool, line: str, rerun_passed: [names], leftovers: [(entry, test or None)])."""
    base = REPO / suite
    tests_dir = base / 'tests'
    if not tests_dir.is_dir():
        return True, f'PR-CHECK tests FAIL suite={suite}: no tests folder at {tests_dir}', [], []
    units, scripts = split_tests(tests_dir)
    if only:
        units = [u for u in units if u in only]
        scripts = [f for f in scripts if f.stem in only]
        if not units and not scripts:
            return True, f'PR-CHECK tests FAIL suite={suite}: --only names no test file in {tests_dir}', [], []
    work.mkdir(parents=True)
    tmp, retry_tmp = work / 'tmp', work / 'rerun-tmp'
    tmp.mkdir()
    retry_tmp.mkdir()
    env = dict(env, TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp))
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['PYTHONPATH'] = str(tests_dir) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    retry_env = dict(env, TMPDIR=str(retry_tmp), TEMP=str(retry_tmp), TMP=str(retry_tmp))
    t0 = time.time()
    bad, rerun_passed, made = [], [], {}
    ran = 0
    groups = [(units, False)]
    if suite == SCOREBOARD_SUITE:
        groups = [([name for name in units if name not in LEGACY_SCOREBOARD_UNITS], False),
                  ([name for name in units if name in LEGACY_SCOREBOARD_UNITS], True)]
    for n, (units, legacy) in enumerate(groups):
        if not units:
            continue
        # Same shape as `python3 -m unittest discover -s tests` run in the suite folder, without the script tests.
        out, rc, rec = units_process(units, base=base, env=env, result=work / f'units-{n}.json', legacy=legacy)
        m = re.search(r'^Ran (\d+) tests? in', out, re.M)
        count = int(m.group(1)) if m else 0
        ran += count
        made.update((rec or {}).get('made', {}))
        if rc != 0:
            heads = re.findall(r'^(?:ERROR|FAIL): .*$', out, re.M)
            say(out[-12000:])
            for h in heads[:40]:
                say('  ' + h)
            failed = (rec or {}).get('failed', [])
            if rc == 124:
                bad.append(f'unittest timed out after {SUITE_TIMEOUT}s')
            elif rec is None or rec.get('not_rerunnable') or not failed:
                bad.append(f'unittest {len(heads)} failed or errored')
            else:
                # Once more, these tests alone. A test that passes now is named at the end of the run; one that fails again fails.
                say(f'PR-CHECK rerun suite={suite}: {len(failed)} failed, running them once more, alone')
                out2, rc2, rec2 = units_process(failed, base=base, env=retry_env, result=work / f'rerun-{n}.json', legacy=legacy)
                again = (rec2 or {}).get('failed', failed) if rc2 != 0 else []
                if rc2 != 0:
                    say(out2[-8000:])
                    bad.append(f'unittest {len(again)} failed twice' + (' (and the rerun did not finish)' if rec2 is None else ''))
                rerun_passed += [t for t in failed if t not in again]
        elif count == 0:
            bad.append('unittest ran 0 tests')
    for f in scripts:
        legacy = suite == SCOREBOARD_SUITE and f.stem in LEGACY_SCOREBOARD_SCRIPTS
        before = set(os.listdir(tmp))
        rc, out = 0, ''
        for attempt, e in ((1, env), (2, retry_env)):
            try:
                r = test_process([sys.executable, str(f)], base=base, env=e, timeout=300, legacy=legacy)
                out, rc = r.stdout, r.returncode
            except subprocess.TimeoutExpired:
                out, rc = '', 124
            if rc == 0:
                if attempt == 2:
                    rerun_passed.append(f'script {f.name}')
                break
            say(out[-6000:])
        for name in set(os.listdir(tmp)) - before:
            made.setdefault(name, f'script {f.name}')
        if rc != 0:
            bad.append(f'script {f.name} exit {rc} twice')
    # What is still in the suite's TMPDIR. A test that failed its first try may have skipped its own clean-up: its entries are
    # listed with the rerun, not counted as a leak.
    excused = set(rerun_passed)
    leftovers = [(name, made.get(name)) for name in sorted(os.listdir(tmp)) if made.get(name) not in excused]
    dt = time.time() - t0
    what = f'suite={suite} unittest={ran} scripts={len(scripts)} {dt:.0f}s'
    if rerun_passed:
        what += f' rerun_passed={len(rerun_passed)}'
    if bad:
        return True, (f'PR-CHECK tests FAIL {what}: ' + '; '.join(bad)
                      + f' (same run locally: python3 canon/ci/pr_check.py --suite {suite})'), rerun_passed, leftovers
    return False, f'PR-CHECK tests PASS {what}', rerun_passed, leftovers


def tests(suites, env, run_dir, only=None):
    """-> (rc, rerun_passed: [(suite, name)], leftovers: [(suite, entry, test)])."""
    missing = [f'{t} (get it: {how})' for t, how in HOST_TOOLS.items() if not shutil.which(t)]
    missing += [f'python module {m} (get it: {how})' for m, how in HOST_MODULES.items()
                if importlib.util.find_spec(m) is None]
    if missing:
        say('PR-CHECK tests CANNOT RUN: missing on this box: ' + ', '.join(missing))
        return 2, [], []
    rc = 0
    reruns, left = [], []
    for n, s in enumerate(suites):
        failed, line, rerun_passed, leftovers = run_suite(s, env, Path(run_dir) / f'suite-{n}', only)
        say(line)
        reruns += [(s, t) for t in rerun_passed]
        left += [(s, name, test) for name, test in leftovers]
        if failed:
            rc = 1
    return rc, reruns, left


# ---- the machine-wide slots ------------------------------------------------------------------------------------------
# Until 2026-11-18 one copy ran per box (a lock); then none (tooling made the tests safe beside each other). On 2026-11-19
# twelve lanes ran up to eight copies on eight CPUs and the timing-sensitive tests failed for load alone, so there are two
# slots now. A test that reads the box's process list must still match something only its own run has.

def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def proc_started(pid):
    """Wall-clock second the process PID started, from /proc, or None when /proc cannot say."""
    try:
        with open('/proc/%d/stat' % pid) as f:
            ticks = int(f.read().rsplit(')', 1)[1].split()[19])
        with open('/proc/stat') as f:
            btime = next(int(l.split()[1]) for l in f if l.startswith('btime '))
        return btime + ticks / os.sysconf('SC_CLK_TCK')
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def ticket_alive(name):
    """A queue ticket is a waiter that is still there: its process lives AND started before the ticket was made (a pid the kernel has
    reused for another process since started after it: that ticket is a killed waiter's, and the process is not a check)."""
    pid = int(name.rsplit('-', 1)[1])
    if not alive(pid):
        return False
    started = proc_started(pid)
    return started is None or started <= int(name[:20]) / 1e9 + 5


class AlreadyQueued(Exception):
    """This worktree already has a check waiting in the queue (take_slot raises it; the message says which and what to do)."""


def queue_names(queue, remove=True):
    """The tickets of waiters that are still there, oldest first. A ticket of a dead waiter is removed (a SIGKILL leaves one)."""
    names = []
    for n in sorted(os.listdir(queue)):
        if not re.fullmatch(r'\d{20}-\d+', n):
            continue
        if ticket_alive(n):
            names.append(n)
        elif remove:
            try:
                os.unlink(queue / n)       # only its owner or the folder's owner can: the others are skipped just the same
            except OSError:
                pass
    return names


def ticket_repo(queue, name):
    try:
        return os.path.realpath((queue / name).read_text().split('\n')[0].strip())
    except OSError:
        return None


def ticket_knows_extra_slots(queue, name):
    try:
        return 'v2' in (queue / name).read_text().split('\n')[1:]
    except OSError:
        return False


def shared_dir(path):
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o1777)        # every account on the box queues here; only the creator can set the mode
    except OSError:
        pass


def take_slot(wait_s, note=say):
    """-> (open file holding the lock, slot number, seconds waited), or None when no slot came free in wait_s. Raises AlreadyQueued when
    all slots are taken and an older check of this same worktree is already waiting (one waiting check per worktree).
    The lock is a flock: it ends with this process, whatever ends it. Arrival order is kept by tickets in queue/."""
    shared_dir(SLOT_DIR)
    queue = SLOT_DIR / 'queue'
    shared_dir(queue)
    ticket = queue / ('%020d-%d' % (time.time_ns(), os.getpid()))
    ticket.write_text(str(REPO) + '\nv2\n')    # v2: this client knows the extra slots; a ticket without the mark is an older client's
    mine = os.path.realpath(REPO)
    # the extra slots first: a client of an older branch only knows slots 0 to OLD_SLOTS-1, and must still find one free
    order = list(range(OLD_SLOTS, SLOTS)) + list(range(min(OLD_SLOTS, SLOTS)))
    t0, last = time.time(), None
    try:
        while True:
            names = queue_names(queue)
            pos = names.index(ticket.name) if ticket.name in names else 0
            # The extra slots are only for clients that know them: the older ones queued ahead cannot use them and must not hold them back.
            # So a check may take an extra slot when fewer than (extra slots) checks that know them are ahead of it, wherever it is in the
            # queue; slots 0 to OLD_SLOTS-1 only as before, from the first SLOTS places.
            ahead_v2 = sum(1 for n in names[:pos] if ticket_knows_extra_slots(queue, n))
            holders = []
            for i in order:
                f = open(SLOT_DIR / f'slot-{i}', 'a+')
                try:
                    os.chmod(f.fileno(), 0o666)
                except OSError:
                    pass
                try:
                    if (pos < SLOTS) if i < OLD_SLOTS else (ahead_v2 < SLOTS - OLD_SLOTS):
                        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        f.seek(0)
                        f.truncate()
                        f.write('%d %s\n' % (os.getpid(), REPO))
                        f.flush()
                        return f, i + 1, time.time() - t0
                except OSError:
                    pass
                f.seek(0)
                holders.append((f.read().split() or ['?'])[0])
                f.close()
            for n in names[:pos]:                 # no slot for me now: is an older check of this worktree already waiting?
                if ticket_repo(queue, n) == mine:
                    others = [x for x in names if x != ticket.name]
                    raise AlreadyQueued('another check of this worktree (%s) has been waiting in the queue since %s, pid %s, place %d of %d. '
                                        'One waiting check per worktree: wait for that one (its log), or stop it, then start this again'
                                        % (REPO, time.strftime('%H:%M:%SZ', time.gmtime(int(n[:20]) / 1e9)), n.rsplit('-', 1)[1], others.index(n) + 1, len(others)))
            waited = time.time() - t0
            if waited >= wait_s:
                return None
            state = (pos, len(names), tuple(holders))
            if state != last:
                note(f'PR-CHECK slot WAIT: place {pos + 1} of {len(names)} in the queue; all {SLOTS} slots are taken '
                     f'(pids {", ".join(sorted(set(holders) - {'?'})) or '?'}); waited {waited:.0f}s. It starts by itself: do not wait by hand')
                last = state
            time.sleep(2)
    finally:
        ticket.unlink(missing_ok=True)


def sweep_stale(parent):
    """Remove run folders of this account whose run is dead (it was killed with SIGKILL and could not clean up)."""
    removed = 0
    for d in Path(parent).glob(RUN_PREFIX + '*'):
        try:
            if d.is_symlink() or not d.is_dir() or d.stat().st_uid != os.getuid():
                continue
            pid = int((d / 'owner.pid').read_text().split()[0])
        except (OSError, ValueError, IndexError):
            continue
        if not alive(pid):
            force_rmtree(d)
            removed += 1
    return removed


WAIT_LINES = 15

# ---- the memory budget (see the docstring) ------------------------------------------------------------------------------
# MEASURED 2026-11-21 on dev-box, two full checks of main cfa52d50 under umask 002 with TMPDIR=/dev/shm, in an unlimited
# scope sampled every second (canon/valtools/release-driver/budget/measure_check.py): memory.peak 849 and 808 MB (of it page
# cache 123 MB; anon + shmem 741 and 688 MB), scratch 123 MB both times. MEM_MAX is 2.4 x the higher peak; with five slots (2026-11-22)
# Frostline's checks hold at most 10 GB of the box's 48 (6 of 40 with three). SCRATCH_MAX is 8 x the scratch (and counts inside MEM_MAX too).
MEM_MAX = '2G'
SCRATCH_MAX = '1G'
BUDGET_WATCH_S = 2


def size_arg(text):
    m = re.fullmatch(r'\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGT]?)i?B?\s*', str(text), re.I)
    if not m:
        raise ValueError('not a size: %r' % text)
    return int(float(m.group(1)) * 1024 ** ' KMGT'.index((m.group(2) or ' ').upper()))


def human(n):
    return '%.1f GB' % (n / 2**30) if n >= 2**30 else '%d MB' % round(n / 2**20)


def fs_type(path):
    """the file system type of the mount PATH is on ('tmpfs' = RAM)"""
    best, kind = '', '?'
    real = os.path.realpath(path)
    try:
        for line in open('/proc/self/mounts'):
            parts = line.split()
            mnt = parts[1].replace('\\040', ' ')
            if (real == mnt or real.startswith(mnt.rstrip('/') + '/')) and len(mnt) >= len(best):
                best, kind = mnt, parts[2]
    except OSError:
        pass
    return kind


def tree_bytes(path):
    """Scratch usage in bytes: max(st_size, st_blocks * 512) per entry, matching lane_run.py.
    On ZFS, repetitive bytes compress and st_blocks updates lazily on TXG sync; logical size therefore counts
    immediately, which also means sparse holes count toward SCRATCH_MAX (the same cap semantics as lane_run.py)."""
    total = 0
    for root, dirs, files in os.walk(path):
        for f in files + dirs:
            try:
                st = os.lstat(os.path.join(root, f))
                total += max(st.st_size, st.st_blocks * 512)
            except OSError:
                pass
    return total


def user_manager_env():
    """-> (env for systemd-run --user, None) or (None, why not). A lane's shell may lack the bus variables: set them when the
    user's runtime folder has the bus."""
    env = dict(os.environ)
    run = '/run/user/%d' % os.getuid()
    env.setdefault('XDG_RUNTIME_DIR', run)
    if 'DBUS_SESSION_BUS_ADDRESS' not in env and os.path.exists(run + '/bus'):
        env['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=%s/bus' % run
    tool = os.environ.get('FROSTLINE_PR_CHECK_SYSTEMD_RUN', 'systemd-run')   # the variable is for this file's tests
    if not shutil.which(tool):
        return None, '%s is not installed' % tool
    try:
        r = subprocess.run(['systemctl', '--user', 'is-system-running'], env=env, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, 'systemctl --user: %s' % e
    if r.stdout.strip() not in ('running', 'degraded'):
        return None, 'the systemd user manager is not reachable (%s)' % (r.stdout.strip() or r.stderr.strip())[:120]
    return env, None


def read_int(path):
    try:
        return int(Path(path).read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def scope_oom_logged(unit, started, env):
    """Check for a short-lived scope's OOM event after cgroup sampling has stopped."""
    cmd = ['journalctl', '--user', '-b', '--user-unit', unit, '--since', '@%.6f' % started,
           '--no-pager', '-q', '-n', '1', '-o', 'cat', 'MESSAGE_ID=fe6faa94e7774663a0da52717891d8ef']
    deadline = time.monotonic() + 1
    while True:
        try:
            result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if result.returncode or result.stdout.strip():
            return result.returncode == 0 and bool(result.stdout.strip())
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def budgeted(argv):
    """Run this script again with ARGV inside a memory-capped scope; watch it; clean up; say what happened. -> exit status,
    or None when there is no budget to run under and the check may run without one (it then runs in the caller)"""
    mem = size_arg(os.environ.get('FROSTLINE_PR_CHECK_MEM_MAX') or MEM_MAX)
    cap = size_arg(os.environ.get('FROSTLINE_PR_CHECK_SCRATCH_MAX') or SCRATCH_MAX)
    parent = tempfile.gettempdir()
    kind = fs_type(parent)
    child_env = dict(os.environ, FROSTLINE_PR_CHECK_BUDGET_HELD='1')
    off = os.environ.get('FROSTLINE_PR_CHECK_BUDGET', '').lower() == 'off'
    senv, why = (None, 'FROSTLINE_PR_CHECK_BUDGET=off') if off else user_manager_env()
    if senv is None:
        if kind == 'tmpfs' and not off:
            say(f'PR-CHECK CANNOT RUN: no memory budget here ({why}) and the scratch {parent} is RAM (tmpfs). Run it where '
                f'`systemctl --user` answers, or with TMPDIR on disk. Nothing was tested.')
            return 2
        say(f'PR-CHECK budget: NONE ({why}): this run can use all of the box\'s memory; scratch {parent} ({kind})')
        return None   # the check runs here, in this process, as before the budget
    sweep_stale(parent)
    run_dir = tempfile.mkdtemp(prefix=RUN_PREFIX, dir=parent)
    (Path(run_dir) / 'owner.pid').write_text('%d\n' % os.getpid())
    unit = 'frostline-pr-check-%d' % os.getpid()
    say(f'PR-CHECK budget: MemoryMax {human(mem)} (RAM and tmpfs pages together, no swap; the whole check is stopped at once '
        f'when it is reached), scratch at most {human(cap)} in {run_dir} ({kind}), scope {unit}.scope. Over either: '
        f'PR-CHECK FAIL budget, and nothing outside the scope is touched')
    child_env.update(senv, FROSTLINE_PR_CHECK_BUDGET_HELD='1', FROSTLINE_PR_CHECK_RUN_DIR=run_dir)
    cmd = [os.environ.get('FROSTLINE_PR_CHECK_SYSTEMD_RUN', 'systemd-run'), '--user', '--scope', '--quiet', '--unit', unit,
           '-p', 'MemoryMax=%d' % mem, '-p', 'MemorySwapMax=0', '-p', 'OOMPolicy=kill', '--',
           sys.executable, str(Path(__file__).resolve())] + list(argv)
    seen = {'peak': 0, 'scratch': 0, 'oom': 0, 'over': None, 'cg': None}
    stop = threading.Event()

    def kill_scope(sig='SIGKILL'):
        subprocess.run(['systemctl', '--user', 'kill', '--signal=' + sig, unit + '.scope'], env=senv, capture_output=True, timeout=30)

    def sample_cg(timeout=30):
        if seen['cg'] is None:
            try:
                r = subprocess.run(['systemctl', '--user', 'show', '-p', 'ControlGroup', '--value', unit + '.scope'], env=senv,
                                   capture_output=True, text=True, timeout=timeout)
                if r.stdout.strip():
                    seen['cg'] = '/sys/fs/cgroup' + r.stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                return
        if seen['cg']:
            seen['peak'] = max(seen['peak'], read_int(seen['cg'] + '/memory.peak') or 0)
            try:
                ev = dict(l.split() for l in Path(seen['cg'] + '/memory.events').read_text().splitlines())
                seen['oom'] = max(seen['oom'], int(ev.get('oom_kill', 0)), int(ev.get('oom_group_kill', 0)))
            except (OSError, ValueError):
                pass

    def watch():
        first = True
        while not stop.wait(0.05 if first else BUDGET_WATCH_S):
            first = False
            sample_cg()
            seen['scratch'] = max(seen['scratch'], tree_bytes(run_dir))
            if seen['scratch'] > cap and not seen['over']:
                seen['over'] = 'scratch'
                kill_scope()

    started = time.time()
    p = subprocess.Popen(cmd, env=child_env)
    th = threading.Thread(target=watch, daemon=True)
    th.start()
    res = ''
    try:
        rc = p.wait()
    except BaseException:   # SIGTERM / Ctrl-C reach here: the check gets SIGTERM and cleans up; a stuck scope is killed
        p.terminate()
        try:
            p.wait(30)
        except subprocess.TimeoutExpired:
            kill_scope()
            p.wait()
        raise
    finally:
        stop.set()
        th.join(10)
        try:
            # systemd transitions a killed/OOM'd scope asynchronously after p.wait() returns; reading Result while ActiveState
            # is still 'active'/'deactivating' saw Result=success on 9/10 fast OOMs. Bound every status/cgroup query to one
            # shared 3 s deadline so a slow/hung systemd call never masks the check result or skips scratch removal.
            deadline = time.monotonic() + 3.0
            rem = lambda: max(0.05, deadline - time.monotonic())
            sample_cg(timeout=rem())
            while time.monotonic() < deadline:
                try:
                    q = subprocess.run(['systemctl', '--user', 'show', '-p', 'Result', '-p', 'ActiveState', unit + '.scope'],
                                       env=senv, capture_output=True, text=True, timeout=rem())
                except (OSError, subprocess.TimeoutExpired):
                    break
                props = dict(l.split('=', 1) for l in q.stdout.splitlines() if '=' in l)
                res = props.get('Result', '').strip()
                active = props.get('ActiveState', '').strip()
                if active not in ('active', 'activating', 'deactivating') or time.monotonic() >= deadline:
                    break
                sample_cg(timeout=rem())
                time.sleep(min(0.05, rem()))
        finally:
            force_rmtree(run_dir)
            try:
                subprocess.run(['systemctl', '--user', 'reset-failed', unit + '.scope'], env=senv, capture_output=True, timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
    if seen['over'] == 'scratch':
        say(f'PR-CHECK FAIL budget: the scratch passed its cap ({human(seen["scratch"])} > {human(cap)} in {run_dir}); the whole '
            f'check was stopped and its folder removed. A test writes more than a check may: find it in the output above. '
            f'Raise SCRATCH_MAX in canon/ci/pr_check.py only with a measurement (canon/valtools/release-driver/budget/).')
        return 1
    # The scope may empty before systemd processes the OOM notification. The journal
    # can record the event even when the scope already reported Result=success.
    killed = rc in (-9, 137)
    if res == 'oom-kill' or seen['oom'] or (killed and scope_oom_logged(unit + '.scope', started, senv)):
        say(f'PR-CHECK FAIL budget: the check reached MemoryMax {human(mem)} (RAM and tmpfs pages together; last sampled peak '
            f'{human(seen["peak"])}) and the out-of-memory killer stopped the whole check, nothing else; '
            f'its folder is removed. Raise MEM_MAX in canon/ci/pr_check.py only with a measurement '
            f'(canon/valtools/release-driver/budget/).')
        return 1
    if killed:
        say('PR-CHECK FAIL: the check was killed with SIGKILL from outside (not by its budget: scope Result=%s, sampled peak %s); '
            'its folder is removed' % (res or '?', human(seen['peak'])))
        return 1
    say(f'PR-CHECK budget: peak memory {human(seen["peak"])} of {human(mem)}, peak scratch {human(seen["scratch"])} of {human(cap)} '
        f'(sampled every {BUDGET_WATCH_S} s)')
    return rc if rc >= 0 else 128 - rc


def summarize(log_text, rc, log_path, limit=WAIT_LINES):
    """the lines `--wait` prints: the verdict, then what failed, in at most `limit` lines"""
    lines = log_text.splitlines()
    final = next((l for l in reversed(lines) if re.match(r'PR-CHECK (PASS|FAIL|CANNOT RUN)\b', l)), None)
    out = [(final or 'PR-CHECK %s (no verdict line in the log)' % {0: 'PASS', 1: 'FAIL', 2: 'CANNOT RUN'}.get(rc, 'FAIL rc=%s' % rc))
           + '   log: ' + str(log_path)]
    extra = []
    for l in lines:
        m = re.match(r'PR-CHECK (tests|lint|temp) FAIL\b(.*)', l)
        if m:
            extra.append(('suite', l.replace('PR-CHECK ', '', 1)[:200]))
        elif re.match(r'PR-CHECK (CANNOT RUN|tests CANNOT RUN|lint CANNOT RUN)', l):
            extra.append(('suite', l.replace('PR-CHECK ', '', 1)[:200]))
    seen = []
    for l in lines:
        m = re.match(r'(FAIL|ERROR): (\S+) \((.+)\)\s*$', l)
        if m and (m.group(1), m.group(2), m.group(3)) not in seen:
            seen.append((m.group(1), m.group(2), m.group(3)))
    lint = [l[:200] for l in lines if re.match(r'\S+:\d+:\d+: [A-Z]+\d+ ', l)]
    reruns = [l.strip() for l in lines if l.strip().startswith('RERUN-PASSED ')]
    leaks = [l.strip() for l in lines if re.match(r'  \S+: \S+: \d+ \(', l)]
    rows = [e[1] for e in extra] + ['%s %s (%s)' % t for t in seen] + lint + leaks + reruns
    room = limit - len(out)
    if len(rows) > room:
        rows = rows[:room - 1] + ['(+%d more lines: see the log)' % (len(rows) - room + 1)]
    return out + rows


def wait_run(argv):
    """`--wait`: run this script again with the same arguments, its output into a log file, then print the summary. Same exit status."""
    drop, args, k = ('--wait', '--log'), [], 0
    log = None
    while k < len(argv):
        if argv[k] == '--log' and k + 1 < len(argv):
            log = argv[k + 1]
            k += 2
            continue
        if argv[k].startswith('--log='):
            log = argv[k][6:]
        elif argv[k] != '--wait':
            args.append(argv[k])
        k += 1
    if log is None:
        head = subprocess.run(['git', '-C', str(REPO), 'rev-parse', '--short', 'HEAD'], capture_output=True, text=True).stdout.strip() or 'nohead'
        log = os.path.join(tempfile.gettempdir(), 'pr-check-%s-%s.log' % (head, time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())))
    with open(log, 'w') as f:
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve())] + args, stdout=f, stderr=subprocess.STDOUT, cwd=os.getcwd())
        try:
            rc = child.wait()
        except BaseException:   # SIGTERM or Ctrl-C reaches here as SystemExit/KeyboardInterrupt: the child ends too, and cleans up
            child.terminate()
            try:
                child.wait(30)
            except subprocess.TimeoutExpired:
                child.kill()
            raise
    try:
        text = Path(log).read_text(errors='replace')
    except OSError:
        text = ''
    print('\n'.join(summarize(text, rc, log)))
    return rc


def main(argv=None):
    ap = argparse.ArgumentParser(description='Pull-request check: lint and the CLI unit tests.')
    ap.add_argument('--lint', action='store_true', help='lint only')
    ap.add_argument('--tests', action='store_true', help='tests only')
    ap.add_argument('--suite', action='append', metavar='DIR',
                    help='run only this suite (a folder holding tests/, relative to the repo root); repeatable')
    ap.add_argument('--only', action='append', metavar='TEST_FILE',
                    help='with --suite: only this test file (test_name, no .py); repeatable. Takes no slot and is not the check of record')
    ap.add_argument('--lock-wait', type=int, default=0, metavar='S',
                    help=f'how long to wait for one of the {SLOTS} slots (default {SLOT_WAIT} s)')
    ap.add_argument('--wait', action='store_true',
                    help=f'queue and run with the output in a log file, then print at most {WAIT_LINES} lines: PASS or FAIL, the failing tests, the log path')
    ap.add_argument('--log', metavar='FILE', help='with --wait: the log file (default: $TMPDIR/pr-check-HEAD-TIME.log)')
    ap.add_argument('--_units', nargs='+', metavar='X', help=argparse.SUPPRESS)   # RESULT.json NAMES...: the test process
    a = ap.parse_args(argv)
    if a.wait:
        return wait_run(sys.argv[1:] if argv is None else list(argv))
    if a._units:
        return run_units(a._units[0], a._units[1:])
    if a.only and not a.suite:
        say('PR-CHECK CANNOT RUN: --only needs --suite DIR')
        return 2
    do_lint = a.lint or not (a.tests or a.suite)
    do_tests = a.tests or bool(a.suite) or not a.lint
    suites = a.suite or SUITES
    unknown = [s for s in suites if not (REPO / s / 'tests').is_dir()]
    if unknown:
        say('PR-CHECK CANNOT RUN: no tests folder in: ' + ', '.join(unknown) + '. Known suites: ' + ', '.join(SUITES))
        return 2
    only = [re.sub(r'\.py$', '', os.path.basename(o)) for o in a.only or []]
    if do_tests and not os.environ.get('FROSTLINE_PR_CHECK_BUDGET_HELD'):
        brc = budgeted(sys.argv[1:] if argv is None else list(argv))
        if brc is not None:
            return brc
    rc = 0
    t_all = time.time()
    slot = None
    if do_tests and not only:
        if os.environ.get('FROSTLINE_PR_CHECK_SLOT_HELD'):
            say('PR-CHECK slot: held by the run that started this one')
        else:
            try:
                slot = take_slot(a.lock_wait or SLOT_WAIT)
            except AlreadyQueued as e:
                say(f'PR-CHECK CANNOT RUN: {e}. Nothing was tested.')
                return 2
            if slot is None:
                say(f'PR-CHECK CANNOT RUN: no slot came free in {a.lock_wait or SLOT_WAIT} s ({SLOTS} runs at a time on this box). '
                    f'Run it again; it queues. Nothing was tested.')
                return 2
            say(f'PR-CHECK slot {slot[1]} of {SLOTS} taken after {slot[2]:.0f}s in the queue')
    t0 = time.time()
    parent = tempfile.gettempdir()
    stale = sweep_stale(parent)
    if stale:
        say(f'PR-CHECK temp: removed {stale} folders of earlier runs that were killed before they could clean up')
    given = os.environ.get('FROSTLINE_PR_CHECK_RUN_DIR')   # made by the budget's supervisor, which removes it after the scope
    scratch = given if given and os.path.isdir(given) else tempfile.mkdtemp(prefix=RUN_PREFIX, dir=parent)
    reruns, left = [], []
    try:
        if not given:
            (Path(scratch) / 'owner.pid').write_text('%d\n' % os.getpid())
        lint_tmp = Path(scratch) / 'lint'
        lint_tmp.mkdir()
        env = dict(os.environ, TMPDIR=str(lint_tmp), TEMP=str(lint_tmp), TMP=str(lint_tmp), FROSTLINE_PR_CHECK_SLOT_HELD='1')
        env.pop('FROSTLINE_PR_CHECK_RUN_DIR', None)   # this run's folder: a nested check a test starts makes its own (inside this budget)
        if do_lint:
            rc = max(rc, lint(env))
        if do_tests:
            trc, reruns, left = tests(suites, env, scratch, only)
            rc = max(rc, trc)
            if left:
                say(f'PR-CHECK temp FAIL: {len(left)} entries left in the suites\' temporary folders (they are removed now; '
                    f'the test must remove its own):')
                by = {}
                for suite, name, test in left:
                    by.setdefault((suite, test or 'not seen during a test (made at import, in setUpClass, or by a child that outlived its test)'), []).append(name)
                for (suite, test), names in sorted(by.items()):
                    say(f'  {suite}: {test}: {len(names)} ({", ".join(names[:4])}{", ..." if len(names) > 4 else ""})')
                rc = max(rc, 1)
            else:
                say('PR-CHECK temp PASS: 0 leftover entries')
    finally:
        force_rmtree(scratch)      # every way out: pass, fail, Ctrl-C, SIGTERM or SIGHUP (raised as SystemExit below)
        if slot:
            slot[0].close()
    if reruns:
        say(f'PR-CHECK RERUN-PASSED: {len(reruns)} tests failed, then passed when run again alone. Each is a bug to report '
            f'to the lane that owns the test (a test must not depend on how busy the box is):')
        for suite, name in reruns:
            say(f'  RERUN-PASSED {suite}: {name}')
    verdict = {0: 'PASS', 1: 'FAIL', 2: 'CANNOT RUN'}[rc]
    tail = f' rerun_passed={len(reruns)}' if reruns else ''
    if only:
        tail += ' (--only: not the check of record)'
    say(f'PR-CHECK {verdict} {time.time() - t0:.0f}s{tail}' + (f' (+{t0 - t_all:.0f}s in the queue)' if t0 - t_all >= 1 else ''))
    return rc


def terminate(signum, _frame):
    raise SystemExit(128 + signum)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGHUP, terminate)
    sys.exit(main())
