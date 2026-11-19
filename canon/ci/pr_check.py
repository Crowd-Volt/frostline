#!/usr/bin/env python3
"""The pull-request check: lint, then the CLI unit tests. Minutes, not hours; needs no Apple file, no kit and no device.

Run it before you push, from anywhere in the repo:

    python3 canon/ci/pr_check.py            # lint + every suite
    python3 canon/ci/pr_check.py --lint     # lint only
    python3 canon/ci/pr_check.py --tests    # tests only
    python3 canon/ci/pr_check.py --suite canon/stack/tools   # one suite

`.github/workflows/pr-check.yml` runs exactly this when it is started by hand (no GitHub-hosted run per pull request
since 2026-11-19; this local run is the check of record). Several copies may run on one box at the same
time (each lane its own; there is no queue). Exit 0 = pass, 1 = a check failed,
2 = the check could not run (a tool is missing; the message says which and how to get it).

What it runs
- Lint: ruff on the Python the CLI, the runners, the scoreboard and the lane tools are made of, with the rules that only
  flag real defects (a file that does not parse, an undefined name, a comparison that is always wrong). Style is not checked.
- Tests: every `tests/test_*.py` in the suites below. A file that defines a `TestCase` runs under unittest; a file that
  does not is a script test and passes when it exits 0.

Add a suite: put its folder in SUITES. Add a lint root: put it in LINT_ROOTS.
"""
import argparse
import importlib.util
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

# Folders that hold a `tests/` folder of test_*.py files. Paths are relative to the repo root.
SUITES = [
    'canon/stack/tools',
    'canon/stack/scoreboard/tools',
    'canon/stack/runner',
    'canon/ci',
    'canon/valtools/common',
    'canon/valtools/lab4-parity/board-v2',
]

LINT_ROOTS = [
    'canon/stack',
    'canon/valtools/common',
    'canon/valtools/lab4-parity/board-v2',
    'canon/ci',
    'runtime/demoapp-launch',
]

# E9 = does not parse, F63 = comparison that is always wrong, F7 = statement in a place it cannot be,
# F82 = undefined name. Nothing about style.
LINT_RULES = 'E9,F63,F7,F82'
RUFF_VERSION = '0.17.5'

# Host tools and Python modules the tests call (the same ones the installer puts on a Frostline box). Missing one makes
# tests error for a reason that is not the pull request's.
HOST_TOOLS = {'zstd': 'sudo apt-get install -y zstd'}
HOST_MODULES = {'PIL': 'sudo apt-get install -y python3-pil', 'numpy': 'sudo apt-get install -y python3-numpy'}

SUITE_TIMEOUT = 900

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


def test_process(argv, *, base, env, timeout, legacy=False):
    scope = (tempfile.TemporaryDirectory(prefix='scoreboard-fixtures-', dir=env['TMPDIR'])
             if legacy else nullcontext(env['TMPDIR']))
    with scope as scratch:
        return subprocess.run(argv, cwd=base, env=dict(env, TMPDIR=scratch), timeout=timeout,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')


def run_suite(suite, env):
    """Returns (failed: bool, line: str)."""
    base = REPO / suite
    tests_dir = base / 'tests'
    if not tests_dir.is_dir():
        return True, f'PR-CHECK tests FAIL suite={suite}: no tests folder at {tests_dir}'
    units, scripts = split_tests(tests_dir)
    env = dict(env)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['PYTHONPATH'] = str(tests_dir) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    t0 = time.time()
    bad = []
    ran = 0
    groups = [(units, False)]
    if suite == SCOREBOARD_SUITE:
        groups = [([name for name in units if name not in LEGACY_SCOREBOARD_UNITS], False),
                  ([name for name in units if name in LEGACY_SCOREBOARD_UNITS], True)]
    for units, legacy in groups:
        if not units:
            continue
        # Same shape as `python3 -m unittest discover -s tests` run in the suite folder, without the script tests.
        try:
            r = test_process([sys.executable, '-m', 'unittest'] + units, base=base, env=env,
                             timeout=SUITE_TIMEOUT, legacy=legacy)
            out, rc = r.stdout, r.returncode
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b'').decode(errors='replace') if isinstance(e.stdout, bytes) else (e.stdout or '')
            rc = 124
        m = re.search(r'^Ran (\d+) tests? in', out, re.M)
        count = int(m.group(1)) if m else 0
        ran += count
        if rc != 0:
            heads = re.findall(r'^(?:ERROR|FAIL): .*$', out, re.M)
            say(out[-12000:])
            if rc == 124:
                bad.append(f'unittest timed out after {SUITE_TIMEOUT}s')
            else:
                bad.append(f'unittest {len(heads)} failed or errored')
            for h in heads[:40]:
                say('  ' + h)
        elif count == 0:
            bad.append('unittest ran 0 tests')
    for f in scripts:
        try:
            r = test_process([sys.executable, str(f)], base=base, env=env, timeout=300,
                             legacy=suite == SCOREBOARD_SUITE and f.stem in LEGACY_SCOREBOARD_SCRIPTS)
            out, rc = r.stdout, r.returncode
        except subprocess.TimeoutExpired:
            out, rc = '', 124
        if rc != 0:
            say(out[-6000:])
            bad.append(f'script {f.name} exit {rc}')
    dt = time.time() - t0
    what = f'suite={suite} unittest={ran} scripts={len(scripts)} {dt:.0f}s'
    if bad:
        return True, (f'PR-CHECK tests FAIL {what}: ' + '; '.join(bad)
                      + f' (same run locally: python3 canon/ci/pr_check.py --suite {suite})')
    return False, f'PR-CHECK tests PASS {what}'


def tests(suites, env):
    missing = [f'{t} (get it: {how})' for t, how in HOST_TOOLS.items() if not shutil.which(t)]
    missing += [f'python module {m} (get it: {how})' for m, how in HOST_MODULES.items()
                if importlib.util.find_spec(m) is None]
    if missing:
        say('PR-CHECK tests CANNOT RUN: missing on this box: ' + ', '.join(missing))
        return 2
    rc = 0
    lines = []
    for s in suites:
        failed, line = run_suite(s, env)
        say(line)
        lines.append(line)
        if failed:
            rc = 1
    return rc


# There is no box lock any more (tooling lane, 2026-11-18). Until then one copy ran per box, because two copies failed each
# other: flwait's pattern test started a `sleep 0.917` in every run and the pattern resolved to both. The tests that could
# see another run, and the ones that failed on a loaded box, were found with 2 and 3 overlapping copies on a test VM and
# fixed; 5 passes of 2 and 5 passes of 3 overlapping copies then passed. A test that reads the box's process list must
# match something only its own run has (its pid in a name, its own temporary folder).


def main():
    ap = argparse.ArgumentParser(description='Pull-request check: lint and the CLI unit tests.')
    ap.add_argument('--lint', action='store_true', help='lint only')
    ap.add_argument('--tests', action='store_true', help='tests only')
    ap.add_argument('--suite', action='append', metavar='DIR',
                    help='run only this suite (a folder holding tests/, relative to the repo root); repeatable')
    ap.add_argument('--lock-wait', type=int, default=0, metavar='S',
                    help='accepted and ignored: copies no longer wait for each other (scripts written for the old box lock still run)')
    a = ap.parse_args()
    do_lint = a.lint or not (a.tests or a.suite)
    do_tests = a.tests or bool(a.suite) or not a.lint
    suites = a.suite or SUITES
    unknown = [s for s in suites if not (REPO / s / 'tests').is_dir()]
    if unknown:
        say('PR-CHECK CANNOT RUN: no tests folder in: ' + ', '.join(unknown) + '. Known suites: ' + ', '.join(SUITES))
        return 2
    rc = 0
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix='frostline-pr-check-') as scratch:
        env = dict(os.environ, TMPDIR=scratch, TEMP=scratch, TMP=scratch)
        if do_lint:
            rc = max(rc, lint(env))
        if do_tests:
            rc = max(rc, tests(suites, env))
        leftovers = sorted(path.name for path in Path(scratch).iterdir())
        if leftovers:
            say(f'PR-CHECK temp FAIL: {len(leftovers)} leftover entries: ' + ', '.join(leftovers[:20]))
            if rc == 0:
                rc = 1
        else:
            say('PR-CHECK temp PASS: 0 leftover entries')
    verdict = {0: 'PASS', 1: 'FAIL', 2: 'CANNOT RUN'}[rc]
    say(f'PR-CHECK {verdict} {time.time() - t0:.0f}s')
    return rc


def terminate(signum, _frame):
    raise SystemExit(128 + signum)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGHUP, terminate)
    sys.exit(main())
