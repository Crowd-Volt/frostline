#!/usr/bin/env python3
"""The pull-request check: lint, then the CLI unit tests. Minutes, not hours; needs no Apple file, no kit and no device.

Run it before you push, from anywhere in the repo:

    python3 canon/ci/pr_check.py            # lint + every suite
    python3 canon/ci/pr_check.py --lint     # lint only
    python3 canon/ci/pr_check.py --tests    # tests only
    python3 canon/ci/pr_check.py --suite canon/stack/tools   # one suite
    python3 canon/ci/pr_check.py --part go-race-2   # one part of the whole check, as GitHub runs it (--parts lists them)

`.github/workflows/pr-check.yml` runs the same check for every pull request, cut into PARTS on machines of their own; which parts there
are and what each runs is decided here alone. Exit 0 = pass, 1 = a check failed,
2 = the check could not run (a tool is missing, or no slot came free; the message says which and what to do).

Three things it does so that a busy box does not decide the result (2026-11-19):
- One slot of five. A run that executes tests first takes one of five machine-wide slots (flock files under
  /tmp/frostline-pr-check-slots) and prints its place in the queue while it waits. The kernel frees a slot when its
  holder dies, however it dies. Do not wait by hand for a quiet box: start the check, it queues.
- Its own temporary folder. Every test process gets a private, SHORT TMPDIR (/tmp/fpc-XXXXXXXX/wN, about 22 bytes, whatever TMPDIR the run
  was started with: a test that binds a unix socket under it must stay under AF_UNIX's 107 bytes; the folder counts in the scratch cap). That folder is removed when the
  run ends: pass, fail, Ctrl-C, SIGTERM, a suite's timeout. A run killed with SIGKILL cannot clean up; the next run
  removes its folder. What a suite left behind is listed before removal with the test that made it, and fails the run.
- Reruns are named. A test that fails is run once more, alone, after its suite. If it passes then, the run can still
  pass, and the test's name is printed at the end as RERUN-PASSED: a test that needs a second try is a bug to report.

Several test processes at once (2026-11-21). A suite's test files are cut into jobs, one file each (FROSTLINE_PR_CHECK_JOB_FILES
files at most), and a few jobs run at the same time, biggest first, the small suites beside the big one. Each job is its own process
with its own TMPDIR inside the run's folder, so a test that leaves something behind is still named, and a file cannot leak
state into another (the process-wide first import, os.environ, a module global). How many at once: the box's CPUs shared out
among the checks holding a slot right now (8 CPUs: 8 alone, 4 with two checks, 2 with three), at most MAX_WORKERS, read again every
2 s as checks come and go. Tests that wait (a sleep, a socket, a child) use no CPU, so beyond that share a check may start one more process
at a time, up to twice the share (never over 16), while the box's CPU is not busy: more than 25% of its CPU time idle and tasks waiting for a CPU
less than 10% of the time (/proc/stat and /proc/pressure/cpu, read every second; other lanes' load counts). Memory bounds it too (2026-12-17,
#3274): a job starts only while the running jobs' recorded peaks and what the check's cgroup holds now leave room for its own (see
MEM_GUESS); `PR-CHECK memory` names the jobs that held the most, and a check over 80% of its MemoryMax warns. FROSTLINE_PR_CHECK_WORKERS=N fixes
the number (no extras) and the Go race run's -p and -parallel, also on a --runner check; =1 runs the files one after another. `--profile [FILE]` lists the 30 slowest tests with wall and CPU seconds. canon/ci/test_durations.json
(`--record-durations` after a full passing run) says how long each file took, so the long ones start first; a file without a
record is sized by its bytes. Files in SERIAL_UNITS run alone, after everything else (none today). The suite lines keep their format;
their seconds are now the span from the suite's first job starting to its last ending, and suites overlap. The count of tests is the
sum over the jobs (it was 2,971 + 6 scripts for canon/stack/tools before; test_read_route_roles.py, which ends in
`unittest.main()` and takes its TestCase from another file, now counts as a unittest file: 2,986 + 5).

Disk (2026-12-04). A check does not start under 15 GB free where its tests write (TMPDIR, /tmp) or under BUILD_SPARE +
CHECK_DISK (6 GB) on the home folder and the checkout, the higher floor on a filesystem that holds both (CANNOT RUN, exit 2,
nothing tested), and one whose failing tests were all refused for disk space on a box that fell under that is CANNOT RUN too.
A pool runner's queue holds a check back while that disk lacks CHECK_DISK for it and for each check running, beyond BUILD_SPARE:
it waits for room instead of being refused (2026-12-17). A pool runner runs canon/ci/pool_janitor.py --runner before each
check: the user's temporary entries older than a day that nothing holds, the Go build caches' entries unused for 12 hours and
each cache over its cap (never its fuzz corpus), the Go gate's unused tools, Frostline checkouts in ~ untouched for a week, and
git gc of ~/fl.git past 50 packs. While another slot of the runner runs a check, the caches keep every entry that check may
use (pool_janitor.py; 2026-12-11).

A memory budget (2026-11-21). On a box with a systemd user manager the tests run in a transient user scope
(`frostline-pr-check-PID.scope`) with MemoryMax (RAM and tmpfs pages together, no swap) and the whole scope killed at once
on an out-of-memory (OOMPolicy=kill); the run folder (the scratch; on the shared dev box TMPDIR=/dev/shm, which is RAM) has its own
cap, watched every 2 s. The process you started stays outside the scope: it prints the limits first, stops the scope when
the scratch passes its cap, removes the run folder however the check ended, and says which budget was exceeded:
`PR-CHECK FAIL budget: ...`. Nothing outside the scope is touched. The scope is the check's whole process tree, and none of
it outlives the check (2026-12-04): what is still in the scope when the check has ended is killed and named; a check whose
supervisor is killed from outside kills its own scope; and a check started by `--wait` ends when that process is killed. On 2026-11-20 checks and worktrees under /dev/shm took
the shared dev box to 26 GB of 40 and the out-of-memory killer took other tenants' processes. Without a reachable user manager a
check whose scratch is RAM does not start (exit 2); on disk it runs without a budget and says so.
FROSTLINE_PR_CHECK_BUDGET=off runs without a budget (a box of your own, or the measurement); never on a shared box.

The Go gate (2026-11-26). It runs for a change to the Go tree, a worker built from it or the Code Mode inputs, and for every
release (FROSTLINE_KIT_RELEASE); a change to labctl or abtool alone (GO_LINT_ONLY) runs only the lint of the Go modules beside
canon/go (`check.py modules`). The lint lane lints each of those four modules only when its own files or the shared lint config
changed, goru-worker only when the jail's suite runs, and all four on a release (go_lint_modules); nilaway follows each one's
lint, scoped to the module path its go.mod declares. go-pins.sh, inside it,
builds the pinned binaries twice when an input of one changed, for a release and when git cannot say what changed. canon/go/tools/check.py runs lint, pins and tests in lanes at once when the
memory it can reach holds them; pr_check always has it run them one after the other. A full check that runs the gate asks
for 5500M and runs the gate and the suites in turn; on a runner with 14 GB free it asks for 7 GB (2 GB of scratch) and runs
them side by side when each running check has 8 CPUs; a check without the gate keeps the budget below (measurements:
canon/valtools/release-driver/budget/OVERLAP.md).

`--wait` is the form for a lane that has nothing else to do while it runs (and for `run_in_background`): it queues, runs, keeps the
whole output in a log file and prints at most 15 lines: PASS or FAIL with the time, the failing tests, the RERUN-PASSED names and the log
path. Same exit status. Nothing needs polling: start it once, read it once (lane trace audit 1120, pattern 7).

One test file without the whole check: `pr_check.py --suite DIR --only test_name` (same private TMPDIR, no slot, and
its last line says it is not the check of record). Use it instead of `python3 -m unittest`, which leaves its temporary
folders in /tmp when it is interrupted.

Nothing is skipped quietly (2026-12-03). Go, node, and for the review suite headless Chrome and the
pinned CanvasKit come with the check (canon/ci/test_tools.py: pinned, in the Go gate's cache), so no test lacks them;
without one the check exits 2. So do the msl suite's shader tools
(the LLVM pass plugin and irtime on a host Indium build with this tree's patches), built from this tree on the
runner's LLVM 19 into the same cache when the run includes runtime/indium-metal/msl. Every test that skips is counted
with its reason, and in a pull request's check (--part) and on a check runner a reason that canon/ci/expected_skips.json does not
list fails the check. Every folder of the tree that holds tests is a suite here or is named with what runs it (canon/ci/suites.json).

What it runs
- Lint: ruff correctness rules across all lint roots. The CLI tree also runs locked Ruff lint and format checks and ty
  against a checked-in baseline.
- Tests: every `tests/test_*.py` in the suites below. A file that defines a `TestCase` runs under unittest; a file that
  does not is a script test and passes when it exits 0.

Add a suite: put its folder in canon/ci/suites.json (`public` if it ships, else `private`). Add a lint root: the same file.
"""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import errno
import faulthandler
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from itertools import chain
from pathlib import Path
from typing import NamedTuple

REPO = Path(__file__).resolve().parents[2]

# The suites and lint roots are in canon/ci/suites.json, in a `public` section (ships in the open-source tree) and a `private`
# one (lab tooling). The private tree runs both; an export carries a copy with only `public`. Paths are relative to the repo root.
SUITES_FILE = REPO / 'canon/ci/suites.json'
_TI = []
WARNINGS = []   # a full check's warnings (merge_warnings), repeated after its verdict


def ti():
    """canon/ci/test_impact.py, loaded the first time --affected or --record-impact needs it (a copy of this file alone still runs)."""
    if not _TI:
        spec = importlib.util.spec_from_file_location('frostline_test_impact', Path(__file__).resolve().parent / 'test_impact.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _TI.append(mod)
    return _TI[0]


IMPACT_DIR = Path(os.environ.get('FROSTLINE_PR_CHECK_IMPACT_DIR')
                  or Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'frostline-pr-check/impact')
TRACE = {'dir': None, 'git_dirs': []}         # --record-impact: where the raw traces go (outside the scratch cap), parsed after each job


# An overlay checkout (a public worktree with the private ops repository's files laid into it at the same paths; canon/valtools/fl_wt)
# has no `private` section in suites.json: the ops repository carries it as canon/ci/suites.ops.json, a file with only that section.
OPS_SUITES_FILE = REPO / 'canon/ci/suites.ops.json'


def suite_sections(path=SUITES_FILE, ops_path=None):
    """-> {'public': ..., 'private': ...} of PATH, the private section from OPS_PATH (default: OPS_SUITES_FILE next to PATH) when that
    file exists. A private section in both is an error: the suites would run twice or one list would be stale."""
    path = Path(path)
    ops_path = Path(ops_path) if ops_path else path.parent / OPS_SUITES_FILE.name
    d = json.loads(path.read_text())
    if ops_path.is_file():
        ops = json.loads(ops_path.read_text())
        if 'private' in d or set(ops) - {'private', '_doc'}:
            raise SystemExit('PR-CHECK CANNOT RUN: %s and %s both name suites: the private section is in one of them only'
                             % (path, ops_path))
        if 'private' in ops:
            d = dict(d, private=ops['private'])
    return d


def load_suites(path=SUITES_FILE):
    """-> (suites, lint_roots): public first, then private. A file that is unreadable or lacks a public section is an error."""
    try:
        d = suite_sections(path)
        pub = d['public']
        out = ([*pub['suites'], *d.get('private', {}).get('suites', [])],
               [*pub['lint_roots'], *d.get('private', {}).get('lint_roots', [])])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise SystemExit('PR-CHECK CANNOT RUN: %s is unreadable or has no public section (%s: %s)' % (path, type(e).__name__, e))
    return out


def load_flat_suites(path=SUITES_FILE):
    """-> the suites whose test_*.py files lie in the suite folder itself, next to the code (each is also in its section's suites)"""
    d = suite_sections(path)
    out = []
    for section in (d['public'], d.get('private', {})):
        for s in section.get('flat', []):
            if s not in section.get('suites', []):
                raise SystemExit('PR-CHECK CANNOT RUN: %s lists %s as flat but not among that section\'s suites' % (path, s))
            out.append(s)
    return frozenset(out)


# Folders that hold a `tests/` folder of test_*.py files (a flat suite holds them itself), and the roots ruff reads.
SUITES, LINT_ROOTS = load_suites()
# The public tree on its own (an export, or a public clone without its ops side) has no private section: its tests that read
# private files, history or suites skip with a reason that starts PUBLIC_TREE_SKIP, listed in canon/ci/expected_skips.json
PUBLIC_ONLY = 'private' not in suite_sections()
PUBLIC_TREE_SKIP = 'the public tree holds no private part'
FLAT_SUITES = load_flat_suites()


def suite_tests_dir(suite):
    """where a suite's test_*.py files are. Named, never guessed: a suite with no tests/ folder that is not listed as flat is an error."""
    return REPO / suite if suite in FLAT_SUITES else REPO / suite / 'tests'

# E9 = does not parse, F63 = comparison that is always wrong, F7 = statement in a place it cannot be,
# F82 = undefined name. Nothing about style.
LINT_RULES = 'E9,F63,F7,F82'
RUFF_VERSION = '0.17.5'

# Host tools and Python modules the tests call (the same ones the installer puts on a Frostline box). Missing one makes
# tests error for a reason that is not the pull request's.
HOST_TOOLS = {'zstd': 'zstd'}   # a command: its apt package
EXPECTED_SKIPS = REPO / 'canon/ci/expected_skips.json'
HOST_MODULES = {'PIL': 'python3-pil', 'numpy': 'python3-numpy'}   # a Python module: its apt package
GET_UV = 'https://docs.astral.sh/uv/getting-started/installation/'

SUITE_TIMEOUT = 900

# A box short of disk makes the product refuse work (`space`: serve's 10 GiB floor, the core's archive ledger). A test that met
# such a refusal says nothing about the change: under this much free disk where the tests write (TMPDIR, SHORT_PARENT), a run
# whose failing tests were all refused that way is CANNOT RUN, not FAIL (check-runner2 with 9.9 GB free, 12-03).
DISK_FLOOR = 15 << 30
# The home folder and the checkout hold no test's files where /tmp is a disk of its own (the pool's runners, whose /tmp, ~/wt and
# Go build cache are bound to a 251 GB scratch disk): there a check writes the Go gate's pins cache, golangci-lint's cache and the
# gate's tools. MEASURED on lab-check2 12-17, five checks 16:38-16:55Z: +71 MiB in all; a goru worker and msl tools built from
# scratch: +62 MiB at peak; the most a runner's pins cache grew in an hour of checks, 1.05 GiB (lab-check). CHECK_DISK is what
# one check may write there, with room to spare. The runner's queue (RUNNER_QUEUE) holds a check back until that disk has
# BUILD_SPARE beyond CHECK_DISK for it and for each check already running, so a check waits there for room instead of being
# refused; the check itself then needs BUILD_SPARE + CHECK_DISK. A filesystem that holds both needs the higher floor (dev-box:
# 15 GB). The flat 15 GB on the runners' 61 GB root refused checks at 14.9 GB free with 239 GB free where the tests write
# (lab-check2, 12-17; the pins cache had grown to ~14 GB unbounded, pool_janitor.py now caps it).
CHECK_DISK = 2 << 30
BUILD_SPARE = 4 << 30
SPACE_REFUSAL = re.compile(r"refused \(space\)|[\"']error[\"']: ?[\"']space[\"']|below its free-space floor|the box is short of disk")
SHORT_OF_DISK = []   # the CANNOT RUN sentence of this run, when its failing tests were refused for disk space


def disk_floor():
    given = os.environ.get('FROSTLINE_PR_CHECK_DISK_FLOOR')
    return size_arg(given) if given else DISK_FLOOR


def build_floor():
    given = os.environ.get('FROSTLINE_PR_CHECK_DISK_FLOOR')
    return size_arg(given) if given else BUILD_SPARE + CHECK_DISK


def short_of_disk(paths, build=()):
    """-> (free bytes, path, floor) of the fullest filesystem under its floor, else None: the tests write in PATHS (disk_floor()),
    the Go caches and the checkout in BUILD (build_floor()); a filesystem of both needs the higher floor."""
    found = {}
    for path, floor in [(p, disk_floor()) for p in paths] + [(p, build_floor()) for p in build]:
        try:
            st, dev = os.statvfs(path), os.stat(path).st_dev
        except OSError:
            continue
        free, first, higher = found.get(dev, (st.f_bavail * st.f_frsize, str(path), 0))
        found[dev] = (free, first, max(higher, floor))
    return min((f for f in found.values() if f[0] < f[2]), default=None)


def refused_for_space(out):
    """True when OUT is a unittest run whose every failed test shows a refusal for disk space."""
    failed = [block for block in re.split(r'^={20,}$', out, flags=re.M) if re.match(r'\s*(ERROR|FAIL): ', block)]
    return bool(failed) and all(SPACE_REFUSAL.search(block) for block in failed)

# The machine-wide slots (see the docstring). The folder is fixed, not under TMPDIR: every lane on the box must meet in it.
# (2026-11-21: a check is no longer one core: it runs worker_allowance() test processes, the CPUs divided among the slots held, so
# the slots now bound how many checks start at once, and the CPUs bound how many test processes run.)
# Three since 2026-11-20 (were two). MEASURED on the 8-core release box with both slots busy and seven more runs queued: a
# check is mostly serial, about 0.7 of one core (131 s of reaped CPU plus its running suite's 126 s in about 400 s) and
# about 0.7 GB; the queue, not the box, was the cost (20 to 40 minutes per check). The wall-clock tests that fail on a loaded
# box failed at load 40 to 60 from other work, which a third run (under one core) does not make.
# Five since 2026-11-22 (were three): on 2026-11-21 the queue was 17 waiting, about 85 minutes, with the box (10 CPUs, 48 GB) at load 5 to 16. A check
# is MemoryMax 2 GB, so five hold at most 10 GB. Clients of older branches still use slots 0 to 2 only (OLD_SLOTS): a new client takes the extra
# slots 3 and 4 first, so the old ones can still get theirs, and the two kinds together are never more than five.
# On a pool runner the slots are at least its worktrees (RUNNER_SCRIPT exports their number), so no check that holds one waits here.
_RUNNER_SLOTS = os.environ.get('FROSTLINE_PR_CHECK_RUNNER_SLOTS') or ''
SLOTS = max(5, min(16, int(_RUNNER_SLOTS))) if _RUNNER_SLOTS.isdigit() else 5
OLD_SLOTS = 3
SLOT_DIR = Path(os.environ.get('FROSTLINE_PR_CHECK_SLOT_DIR') or '/tmp/frostline-pr-check-slots')   # the variable is for this file's tests
SLOT_WAIT = 3600
RUN_PREFIX = 'frostline-pr-check-'
# Every test process gets a SHORT temporary folder, whatever TMPDIR the run was started with: <SHORT_PARENT>/fpc-XXXXXXXX/wN (about 22 bytes).
# MEASURED 2026-11-22: under lane_run and a deep scratch parent the run folder alone was 80 to 100 bytes, and a test that binds a unix
# socket under its TMPDIR failed with `AF_UNIX path too long` (limit 107): test_forward_review9, test_agent_device_endpoint and others.
# The short folder is part of the run: counted in the scratch cap, listed for leftovers, removed at the end (and by the next run if this
# one is killed with SIGKILL).
SHORT_PREFIX = 'fpc-'
SHORT_PARENT = os.environ.get('FROSTLINE_PR_CHECK_SHORT_PARENT') or '/tmp'   # the variable is for this file's tests

# These legacy fixtures sit outside the tools-only lane. Scope their scratch
# to the test subprocess until the scoreboard owns the fixture cleanup.
SCOREBOARD_SUITE = 'canon/stack/scoreboard/tools'
LEGACY_SCOREBOARD_UNITS = {'test_audio_peak', 'test_flow_and_scrub_installed', 'test_parity_board', 'test_secret_audit'}
LEGACY_SCOREBOARD_SCRIPTS = {'test_drawn'}


def say(msg):
    print(msg, flush=True)


_short = {'dir': None, 'made': False, 'n': 0}
_short_lock = threading.Lock()


def make_short_dir():
    """A new short run folder (fpc-XXXXXXXX) under SHORT_PARENT, with the pid of its owner (so a run killed with SIGKILL is swept)."""
    Path(SHORT_PARENT).mkdir(parents=True, exist_ok=True)
    d = tempfile.mkdtemp(prefix=SHORT_PREFIX, dir=SHORT_PARENT)
    (Path(d) / 'owner.pid').write_text('%d\n' % os.getpid())
    return d


def short_tmp(label='w'):
    """A new empty folder for one test process, with a path of about 22 bytes. The run's short folder is the supervisor's
    (FROSTLINE_PR_CHECK_SHORT_DIR, removed by it) or, without a supervisor, this process's own (main() removes it)."""
    with _short_lock:
        if _short['dir'] is None:
            given = os.environ.get('FROSTLINE_PR_CHECK_SHORT_DIR')
            if given and os.path.isdir(given):
                _short['dir'] = given
            else:
                _short['dir'], _short['made'] = make_short_dir(), True
        _short['n'] += 1
        d = Path(_short['dir']) / ('%s%d' % (label, _short['n']))
    d.mkdir()
    return d


def host_lacks():
    """[(what, its apt package)]: the HOST_TOOLS and HOST_MODULES this machine does not have"""
    return ([(t, package) for t, package in HOST_TOOLS.items() if not shutil.which(t)]
            + [(f'python module {m}', package) for m, package in HOST_MODULES.items() if importlib.util.find_spec(m) is None])


def apt_line(missing):
    packages = sorted({p for _what, names in missing for p in names.split()})
    return (', '.join(what for what, _names in missing) + f' (get them: sudo apt-get install -y --no-install-recommends {" ".join(packages)})'
            + ('; mesa-vulkan-drivers adds Vulkan drivers to this machine' if 'mesa-vulkan-drivers' in packages else ''))


def box_lacks(suites, *, lint, go):
    """One line with everything that a check of SUITES, the lint half (LINT) and the Go gate (GO) need of this machine and do not find,
    '' when nothing is missing. Asked before anything is fetched: a clean Ubuntu was refused four times in a row, each time for the next
    missing thing (MEASURED 2026-12-23)."""
    missing = [] if not go or shutil.which('cc') else [('cc', 'build-essential')]   # the race detector links with it
    if suites:
        missing += host_lacks()
        tools = test_tools()
        if tools and not os.environ.get(tools.PROVIDED):
            missing += tools.wanting(suites)
    said = [apt_line(missing)] if missing else []
    if lint and (ruff_cmd() is None or ((REPO / 'canon/ci/cli_quality.py').is_file() and not shutil.which('uv'))):
        said.append(f'uv (get it: {GET_UV})')
    return '; '.join(said)


def ruff_cmd():
    if shutil.which('ruff'):
        return ['ruff']
    if shutil.which('uvx'):
        return ['uvx', f'ruff@{RUFF_VERSION}']
    return None


# export_changed_scan.py's exit for "no finding, but a part did not run", and what the verdict line adds for it
EXPORT_SCAN_PARTIAL = 3
VERDICT_NOTES = []


def lint(env):
    cmd = ruff_cmd()
    if cmd is None:
        say(f'PR-CHECK lint CANNOT RUN: ruff is missing. Get it with `pipx install ruff=={RUFF_VERSION}` '
            f'(or install uv, then this script calls `uvx ruff@{RUFF_VERSION}`).')
        return 2
    roots = [r for r in LINT_ROOTS if (REPO / r).exists()]
    t0 = time.time()
    r = subprocess.run(cmd + ['check', '--isolated', '--select', LINT_RULES, '--no-cache', '--output-format', 'concise'] + roots,
                       cwd=REPO, env=env)
    dt = time.time() - t0
    if r.returncode == 0:
        say(f'PR-CHECK lint PASS rules={LINT_RULES} roots={len(roots)} {dt:.0f}s')
        proof_tool = REPO / 'canon/proofs/frostline-proof'
        if proof_tool.is_file():
            rc = subprocess.run([sys.executable, str(proof_tool), 'lint'], cwd=REPO, env=env).returncode
            if rc:
                return rc
        ratchet = REPO / 'canon/ci/port_loc.py'
        if ratchet.is_file():
            rc = subprocess.run([sys.executable, str(ratchet), '--check'], cwd=REPO, env=pinned(env)).returncode
            if rc:
                return rc
            # R2..R6 of DESIGN-simplify 5b in report mode: one line per ledger, never a failure yet. Measured 2026-12-07: 4-17 s
            # with a warm Go build cache, 12-33 s with an empty one (gocx is built by `go run`), on a loaded 10-CPU box
            if not run_in_group([sys.executable, str(ratchet), '--ledgers'], 120, cwd=REPO, env=env):
                say('PR-CHECK ledgers (report mode): no report in 120 s')
        renames = REPO / 'canon/ci/rename_gate.py'
        if renames.is_file():
            rc = subprocess.run([sys.executable, '-B', str(renames)], cwd=REPO, env=env).returncode
            if rc:
                return rc
        # the page's committed build is the build of its source (SEC-3259 F1; the rename gate reads the page through its
        # source): rebuilt with the pinned node when a change touches it, CANNOT RUN where node cannot be had, never skipped
        canvas = REPO / 'canon/ci/canvas_build_gate.py'
        if canvas.is_file():
            rc = subprocess.run([sys.executable, '-B', str(canvas)], cwd=REPO, env=env).returncode
            if rc:
                return rc
        # the public export's own secret scan over the changed files (ESCAPES 12-13: a seventh reviewed key header in a test
        # file passed every check and stopped the release export); 1-3 s
        exported = REPO / 'canon/ci/export_changed_scan.py'
        if exported.is_file():
            rc = subprocess.run([sys.executable, '-B', str(exported)], cwd=REPO, env=env).returncode
            if rc == EXPORT_SCAN_PARTIAL:   # no finding, but a part did not run: said in the verdict line, never a plain PASS
                VERDICT_NOTES.append('export scan PARTIAL: see its EXPORT SCAN PARTIAL line')
            elif rc:
                return rc
        quality = REPO / 'canon/ci/cli_quality.py'
        if quality.is_file():
            if not shutil.which('uv'):
                say('PR-CHECK lint CANNOT RUN: install uv for the locked CLI quality tools.')
                return 2
            return subprocess.run([sys.executable, str(quality)], cwd=REPO, env=pinned(env)).returncode
        return 0
    say(f'PR-CHECK lint FAIL rules={LINT_RULES} {dt:.0f}s: fix the lines above '
        f'(same command locally: python3 canon/ci/pr_check.py --lint)')
    return 1


def split_tests(tests_dir):
    """(unittest modules, script files). A script test defines no TestCase and runs its checks when executed. A file that ends in
    `unittest.main()` is a unittest module whoever its TestCase comes from (test_read_route_roles.py takes its Base from another file;
    until 2026-11-21 it ran as a 150 s script, with no per-test rerun or leftover record)."""
    units, scripts = [], []
    for f in sorted(tests_dir.glob('test_*.py')):
        text = f.read_text(errors='replace')
        if re.search(r'\bTestCase\b|\bunittest\.main\(', text):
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


def test_process(argv, *, base, env, timeout, legacy=False, stopped=None, on_start=None):
    """Run one test process in its own session; on a timeout or any way out of this function its whole group is killed. STOPPED, when
    given, says whether the pool that runs it has stopped: a process started after the pool stopped is ended here at once, as
    kill_live (which the pool calls once it has stopped) may not have seen it in LIVE. ON_START(popen) is called once it runs (the
    pool's memory meter reads its process tree)."""
    scratch = tempfile.mkdtemp(prefix='scoreboard-fixtures-', dir=env['TMPDIR']) if legacy else env['TMPDIR']
    env = dict(env)
    trace = env.pop('_FPC_TRACE', None)
    test_argv = list(argv)
    if trace:                                  # --record-impact: this process and every child under strace (canon/ci/test_impact.py)
        argv = ti().STRACE + ['-o', trace] + list(argv)
    p = subprocess.Popen(argv, cwd=scratch, env=dict(env, TMPDIR=scratch, TEMP=scratch, TMP=scratch), start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
    with LIVE_LOCK:
        LIVE.add(p)
    if on_start:
        on_start(p)
    if stopped and stopped():  # after the add: either kill_live saw it in LIVE or the pool had already stopped, which this sees
        kill_group(p)
    if trace:
        threading.Thread(target=end_strace_with_tracee, args=(p, trace, test_argv), daemon=True).start()
    try:
        out, _ = p.communicate(timeout=timeout)
        return subprocess.CompletedProcess(argv, p.returncode, out)
    except subprocess.TimeoutExpired:
        kill_group(p)
        out, _ = p.communicate()
        raise subprocess.TimeoutExpired(argv, timeout, output=out)
    finally:
        kill_group(p)      # a test's own children do not outlive the suite (and cannot keep writing into the folder)
        with LIVE_LOCK:
            LIVE.discard(p)
        if legacy:
            force_rmtree(scratch)


def end_strace_with_tracee(p, trace, test_argv):
    """strace -f waits for every process it follows; one a test left behind (reparented, out of the group's reach until this job ends)
    kept a recorded job waiting for its timeout (`nft monitor` from test_forward_guard_r23, 2026-11-22). When the test's own process
    (strace's child) has ended, the rest of the job's group is ended, as it is at the end of every job."""
    child = None
    want = '\0'.join(test_argv) + '\0'
    t_end = time.time() + 60
    while child is None and p.poll() is None and time.time() < t_end:
        # strace's child running the test's own command line (strace forks short-lived probe children of its own first)
        try:
            for k in Path(f'/proc/{p.pid}/task/{p.pid}/children').read_text().split():
                try:
                    if Path(f'/proc/{k}/cmdline').read_text() == want:
                        child = int(k)
                        break
                except OSError:
                    pass
        except OSError:
            pass
        if child is None:
            time.sleep(0.05)
    if child is None:
        return
    while p.poll() is None:
        try:
            if Path(f'/proc/{child}/stat').read_text().rsplit(')', 1)[1].split()[0] in ('Z', 'X'):
                break
        except (OSError, IndexError):
            break
        time.sleep(0.2)
    time.sleep(0.5)
    if p.poll() is not None:
        return
    # what the test left behind in the job's group ends now (it would at the job's end anyway); strace then exits on its own, with its
    # output complete. One that left the group is out of reach: then strace is killed and the job does not count as recorded.
    for d in Path('/proc').iterdir():
        if d.name.isdigit() and int(d.name) != p.pid:
            try:
                if int((d / 'stat').read_text().rsplit(')', 1)[1].split()[2]) == p.pid:
                    os.kill(int(d.name), signal.SIGKILL)
            except (OSError, IndexError, ValueError):
                pass
    # strace may still follow a process that left the group (a daemon a test started with setsid: untraced it just outlives the job).
    # SIGINT makes strace detach from everything and write what it has; SIGKILL only if that does not end it (the trace may be cut then).
    for sig, how in ((None, None), (signal.SIGINT, 'detached'), (signal.SIGKILL, 'killed')):
        if sig is not None:
            try:
                p.send_signal(sig)
            except ProcessLookupError:
                return
            Path(trace + '.ended').write_text(how)
        try:
            p.wait(5)
            return
        except subprocess.TimeoutExpired:
            pass


def kill_group(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run_in_group(argv, timeout, **kwargs):
    """Run ARGV in a session of its own; after TIMEOUT seconds (or on Ctrl-C) kill its whole group, not only ARGV: a process pool's
    workers outlive a killed parent and hold its stdout open. True when it ended in time."""
    p = subprocess.Popen(argv, start_new_session=True, **kwargs)
    try:
        p.wait(timeout)
        return True
    except subprocess.TimeoutExpired:
        return False
    finally:
        if p.returncode is None:     # the leader is alive, so the group id is still ours
            kill_group(p)
            p.wait()


# A job that is about to time out first prints every thread's stack, so a hang names its test and line: the kill leaves no
# traceback, and the check's second run overwrote the only log of a 900 s one (ui-runtime-inputs, release canary 2026-11-27).
STACKS_BEFORE_S = 15
DUMP_AFTER = 'FROSTLINE_PR_CHECK_DUMP_AFTER_S'


LIVE = set()          # the test processes running now: the workers' threads end with this process, their children must not
LIVE_LOCK = threading.Lock()


def kill_live():
    with LIVE_LOCK:
        procs = list(LIVE)
    for p in procs:
        kill_group(p)


SIDE = set()          # processes started beside the suites (the lab-free canary): outlives the pool, so kill_live() must not reap it
SIDE_LOCK = threading.Lock()


def kill_side():
    # the teardown and signal paths' reaper for SIDE: the normal path awaits each with finish_* and leaves this nothing to do
    with SIDE_LOCK:
        procs = list(SIDE)
        SIDE.clear()
    for p in procs:
        kill_group(p)
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            pass


# ---- the unit runner: `python -m unittest NAMES` plus two records (who failed, who left what in TMPDIR) -----------------

def set_base_path():
    """The test process's sys.path[0]: the suite folder. The process is started with `python -P` (2026-11-22), so this file's folder
    (canon/ci) is never on its path: a test did not import from it, but Python listed it for every import, and the dependency map
    (canon/ci/test_impact.py) then had every test depend on what files canon/ci holds."""
    base = os.environ.get('FROSTLINE_PR_CHECK_BASE') or os.getcwd()
    if getattr(sys.flags, 'safe_path', False):
        sys.path.insert(0, base)
    else:
        sys.path[0] = base


def run_units(result_path, names):
    """Runs in the test process (this file started with --_units). Same loader, runner and output as `python -m unittest`."""
    set_base_path()                      # as `python -m unittest` in the suite folder, and never this file's folder
    # As `python -m unittest`: without this file's own handlers. A test's forked child inherits a Python handler, and a SIGTERM that
    # lands while the child is still in Python's after-fork hooks is then swallowed. multiprocessing.Pool.terminate() holds the task
    # queue's lock, sends SIGTERM and joins, so that child waits for the lock for ever (ui-runtime-inputs, 900 s, 2026-11-28).
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_DFL)
    dump_after = os.environ.pop(DUMP_AFTER, None)   # popped: not for a test's own children
    if dump_after:
        faulthandler.dump_traceback_later(float(dump_after))
    failfast = ['--failfast'] if os.environ.pop('FROSTLINE_PR_CHECK_FAST_TEST', None) else []
    sys.argv = ['python -m unittest'] + failfast + list(names)
    tmp = os.environ.get('TMPDIR') or tempfile.gettempdir()
    made = {}
    seconds = {}                         # module -> seconds from the end of the module's previous test (its set-up counts)
    cpu = {}                             # module -> CPU seconds over the same spans (this process and the children it waited for)
    classes = {}                         # module.Class -> the same, by class (how a split file's parts are balanced next time)
    parts = {}                           # module -> {'total': tests in the whole module, 'ran': [ids of this part]} for a `module@i/k` name
    per_test = {}                        # test id -> [wall seconds, CPU seconds (this process and the children it waited for)]
    clock = [None]
    cpu_clock = [None]

    def ls():
        try:
            return set(os.listdir(tmp))
        except OSError:
            return set()

    class Tracking(unittest.TextTestResult):
        def startTest(self, test):
            self._fl_before = ls()
            self._fl_t0 = (time.monotonic(), sum(os.times()[:4]))
            if clock[0] is None:
                clock[0] = time.monotonic()
                cpu_clock[0] = self._fl_t0[1]
            super().startTest(test)

        def stopTest(self, test):
            for n in ls() - getattr(self, '_fl_before', set()):
                made.setdefault(n, test.id())
            now = time.monotonic()
            t0 = getattr(self, '_fl_t0', None)
            if t0 and now - t0[0] >= PROFILE_MIN_S:
                per_test[test.id()] = [round(now - t0[0], 2), round(sum(os.times()[:4]) - t0[1], 2)]
            mod = type(test).__module__
            seconds[mod] = seconds.get(mod, 0.0) + now - (clock[0] or now)
            spent = sum(os.times()[:4])
            cpu[mod] = cpu.get(mod, 0.0) + spent - (spent if cpu_clock[0] is None else cpu_clock[0])
            cpu_clock[0] = spent
            key = f'{mod}.{type(test).__name__}'
            classes[key] = round(classes.get(key, 0.0) + now - (clock[0] or now), 3)
            clock[0] = now
            super().stopTest(test)

    class Runner(unittest.TextTestRunner):
        resultclass = Tracking

    estimates = {}
    try:
        estimates = json.loads(Path(os.environ['FROSTLINE_PR_CHECK_PARTS']).read_text())
    except (KeyError, OSError, ValueError):
        pass

    class PartLoader(unittest.TestLoader):
        """`module@i/k`: part i of k of what `python -m unittest module` loads (see SPLIT_S)."""
        def loadTestsFromName(self, name, module=None):
            m = re.fullmatch(r'(.+)@(\d+)/(\d+)', name)
            if not m:
                return super().loadTestsFromName(name, module)
            mod, i, k = m.group(1), int(m.group(2)), int(m.group(3))
            whole = super().loadTestsFromName(mod, module)
            cls_est, test_est = estimates.get('classes') or {}, estimates.get('tests') or {}

            def ckey(t):
                return f'{type(t).__module__}.{type(t).__name__}'
            known = [cls_est[c] for c in {ckey(t) for t in iter_tests(whole)} if cls_est.get(c, 0) > 0]
            default = (sum(known) / len(known)) if known else 1.0
            groups = []                                      # (seconds, first test id, suite or test)
            for g in whole:
                tests_ = list(iter_tests(g))
                if not tests_:
                    continue
                cs = sorted({ckey(t) for t in tests_})
                secs = sum(cls_est.get(c, default) for c in cs)
                if secs > SPLIT_S and len(cs) == 1 and len(tests_) > 1 and splittable(type(tests_[0])):
                    # a long class with no class fixture: its tests are dealt one by one (a recorded test keeps its seconds, the
                    # rest share what is left of the class's)
                    rec_ = {t.id(): test_est[t.id()] for t in tests_ if t.id() in test_est}
                    rest = max(secs - sum(rec_.values()), 0.0) / max(len(tests_) - len(rec_), 1)
                    groups += [(rec_.get(t.id(), rest), t.id(), t) for t in tests_]
                else:
                    groups.append((secs, tests_[0].id(), g))
            load = [0.0] * k
            mine = []
            for secs, _first, g in sorted(groups, key=lambda x: (-x[0], x[1])):
                j = min(range(k), key=lambda x: (load[x], x))
                load[j] += secs
                if j == i:
                    mine.append(g)
            ran = [t.id() for g in mine for t in iter_tests(g)]
            parts[mod] = {'total': whole.countTestCases(), 'ran': ran}
            return self.suiteClass(mine)

    def splittable(cls):
        """A class whose tests may run in different processes: no setUpClass/tearDownClass of its own (or of a base outside unittest),
        and not marked `pr_check_keep_together = True`."""
        if getattr(cls, 'pr_check_keep_together', False):
            return False
        return not any(('setUpClass' in vars(c) or 'tearDownClass' in vars(c)) for c in cls.__mro__
                       if c is not object and not c.__module__.startswith('unittest'))

    def iter_tests(suite):
        if isinstance(suite, unittest.TestSuite):
            for t in suite:
                yield from iter_tests(t)
        else:
            yield suite

    prog = unittest.main(module=None, argv=sys.argv, testRunner=Runner, testLoader=PartLoader(), exit=False)
    faulthandler.cancel_dump_traceback_later()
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
                                             'skipped': [[test.id(), ' '.join(str(why).split())[:300]] for test, why in res.skipped],
                                             'seconds': seconds, 'cpu': cpu, 'tests': per_test, 'classes': classes, 'parts': parts,
                                             'made': {n: t for n, t in made.items() if os.path.lexists(os.path.join(tmp, n))}}))
    return 0 if res.wasSuccessful() else 1


def list_units(names):
    """Runs in a process of its own (this file started with --_inventory): the ids `python -m unittest NAMES` would run, one per line."""
    set_base_path()

    def ids(suite):
        for t in suite:
            if isinstance(t, unittest.TestSuite):
                yield from ids(t)
            else:
                yield t.id()
    for i in ids(unittest.TestLoader().loadTestsFromNames(names)):
        print(i)
    return 0


def inventory(suites, only=None):
    """{suite: {'unittest': {file: [test ids]}, 'scripts': [files]}} by the same split and the same loader as the run. ONLY: as tests()."""
    out = {}
    for suite in suites:
        tests_dir = suite_tests_dir(suite)
        units, scripts = split_tests(tests_dir)
        chosen = only.get(suite) if isinstance(only, dict) else only
        if chosen:
            units, scripts = [u for u in units if u in chosen], [f for f in scripts if f.stem in chosen]
        got = {}
        for u in units:
            env = dict(os.environ, PYTHONPATH=str(tests_dir) + os.pathsep + os.environ.get('PYTHONPATH', ''), PYTHONDONTWRITEBYTECODE='1',
                       FROSTLINE_PR_CHECK_BASE=str(REPO / suite))
            r = subprocess.run([sys.executable, '-P', str(Path(__file__).resolve()), '--_inventory', u], env=env, cwd=tempfile.gettempdir(),
                               capture_output=True, text=True, timeout=SUITE_TIMEOUT)
            got[u] = sorted(l for l in r.stdout.splitlines() if l.strip())
        out[suite] = {'unittest': got, 'scripts': [f.name for f in scripts]}
    return out


def units_process(names, *, base, env, result, legacy=False, stopped=None, on_start=None):
    """-> (output, exit code, record or None). The record is missing when the process timed out or died."""
    result.unlink(missing_ok=True)
    limit = SUITE_TIMEOUT * (3 if env.get('_FPC_TRACE') else 1)   # strace slows a job down
    env = dict(env, **{DUMP_AFTER: str(max(limit - STACKS_BEFORE_S, limit / 2))})
    try:
        r = test_process([sys.executable, '-P', str(Path(__file__).resolve()), '--_units', str(result)] + names, base=base, env=env,
                         timeout=limit, legacy=legacy, stopped=stopped, on_start=on_start)
        out, rc = r.stdout, r.returncode
    except subprocess.TimeoutExpired as e:
        out, rc = e.output or '', 124
    try:
        rec = json.loads(result.read_text())
    except (OSError, ValueError):
        rec = None
    return out, rc, rec


# ---- the work list: a suite's test files cut into jobs, run by a few worker processes at a time ---------------------------
# MEASURED 2026-11-21 (the shared dev box, 8 CPUs, other lanes running): canon/stack/tools alone took 853 s in one test process; the
# other ten suites 83 s together; a check used about one core. Its 295 files now run as a few dozen jobs of a few files each,
# several at a time, the small suites beside the big one. Each job is its own process with its own TMPDIR, so what a test
# leaves behind is still named with the test that made it.

DURATIONS_FILE = REPO / 'canon/ci/test_durations.json'   # {"suites": {suite: {file: seconds}}}, written by --record-durations
# The times must come from one machine, or from parts whose machines' speeds are taken out: GitHub's arm64 machines are not equally fast. MEASURED
# 2027-01-02: the same files took 1.2 times the CPU seconds of our own machine in two parts of a run and 0.8 times in the other two.
MAX_WORKERS = int(os.environ.get('FROSTLINE_PR_CHECK_MAX_WORKERS') or 8)   # test processes at once, one check, an empty box
WORKERS_PER_CPU = float(os.environ.get('FROSTLINE_PR_CHECK_WORKERS_PER_CPU') or 1.0)   # test processes per CPU, shared out among the checks
EXTRA_FACTOR = float(os.environ.get('FROSTLINE_PR_CHECK_EXTRA_FACTOR') or 2.0)   # beyond its share a check may run up to this many times it...
EXTRA_IDLE = float(os.environ.get('FROSTLINE_PR_CHECK_EXTRA_IDLE') or 0.25)      # ...one more process at a time, while this share of the box's CPU time was idle
EXTRA_STALL = float(os.environ.get('FROSTLINE_PR_CHECK_EXTRA_STALL') or 0.10)    # ...and tasks waited for a CPU for less than this share of the time
HARD_WORKERS = 16               # and never more than this many test processes
# A job counts against the share by the CPU its files used per second of their wall time in the last runs (Job.share), not as a whole
# CPU: MEASURED 2026-12-13 (11-22 durations run, 8-CPU runner) 2825 s of test wall used 1240 CPU s, and files using under a quarter of a
# CPU (sleeps, sockets, waits on children) held 880 s of it, each in a whole worker's place while the box's CPUs went to others. A job
# with no CPU record counts as a whole CPU (as before); a share below SHARE_MIN counts as SHARE_MIN; the processes stay at most
# extra_allowance(fair), the bound the idle-box extras already had.
SHARE_MIN = float(os.environ.get('FROSTLINE_PR_CHECK_SHARE_MIN') or 0.25)
BYTES_PER_SECOND = 40000        # a file with no recorded duration is sized by its bytes over this (or the rate of those that have one)
SCRIPT_GUESS_S = 5
JOB_PARTS = 24                  # a job is about 1/24 of all the work, or one file when that file is longer
JOB_MIN_S = 6
JOB_FILES = int(os.environ.get('FROSTLINE_PR_CHECK_JOB_FILES') or 1)   # test files in one process at most; 1 = each file alone
# A file longer than SPLIT_S is cut into parts that run as jobs of their own (2026-11-22, check-speed): on an idle 8-CPU box one 165 s
# file (test_release_driver_parallel) was the whole critical path of a 205 s check. A part is `module@i/k`: the test process loads the
# module as unittest would (load_tests included), deals its top-level groups (one per TestCase class) to k parts by their recorded seconds,
# and runs part i. Every part reports the module's test count, so a check where the parts did not run every test of the file fails.
SPLIT_S = float(os.environ.get('FROSTLINE_PR_CHECK_SPLIT_S') or 30)
MAX_PARTS = 8
DURATIONS_CACHE = Path(os.environ.get('FROSTLINE_PR_CHECK_DURATIONS_CACHE')
                       or Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'frostline-pr-check/durations.json')
# Test files that must not share the box with other tests (they read the machine's process list, or hold a fixed port): they run
# alone, after everything else. suite -> file names. Add a file here only with the run that showed it failing beside others.
SERIAL_UNITS = {}
# Memory (2026-12-17, #3274). The check's whole tree shares one MemoryMax (the budget below), and the CPU share alone let a full check
# run up to 16 test processes beside each other whatever they held. MEASURED on check-runner2 (16 CPUs): one full check without the Go gate
# peaked at 2.9 and 3.0 GB of its 3.0 GB and was killed once at it (#3271). test_scene_tap_qc alone held 0.9 GB (its reader 640 MB, its
# ASan driver 290 MB), runtime/indium-metal/msl's clang -E 930 MB, beside a dozen 30-100 MB test processes. So the pool also admits a job
# by memory: run_pool's MemMeter samples each running job's process tree (anon + tmpfs pages: what the kernel cannot reclaim) every
# MEM_SAMPLE_S, a file's peak is kept with its seconds (key 'mem', in MB), and a job starts only while
#   the running jobs' recorded peaks plus its own stay within TEST_MEM_SHARE of the check's MemoryMax, and
#   what the check's cgroup holds now (anon + tmpfs + dirty pages, its Go gate and canary included) plus its own stays within
#   LIVE_MEM_SHARE of it.
# One job always may run. A job that does not fit lets the smaller ones after it start for at most MEM_HOL_S; then nothing else starts
# before it. Without a MemoryMax (no budget, FROSTLINE_PR_CHECK_BUDGET=0) nothing is admitted by memory, unless
# FROSTLINE_PR_CHECK_TEST_MEM gives the test jobs' share as a size.
MEM_SAMPLE_S = 1.0
MEM_GUESS = 120 << 20           # a file with no record (MEASURED 12-17 on check-runner2, 663 files: median 31 MB, 90th percentile 91 MB)
TEST_MEM_SHARE = float(os.environ.get('FROSTLINE_PR_CHECK_TEST_MEM_SHARE') or 0.65)
LIVE_MEM_SHARE = float(os.environ.get('FROSTLINE_PR_CHECK_LIVE_MEM_SHARE') or 0.65)
MEM_HOL_S = 20
PROFILE_MIN_S = 0.5             # a test at least this long is kept, with its CPU seconds, in the job's record (--profile lists the slowest)

_say_lock = threading.Lock()


def _read_durations(path, key='suites'):
    try:
        got = json.loads(Path(path).read_text())[key]
        return {s: {k: float(v) for k, v in d.items()} for s, d in got.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def load_durations(path=None, key='suites'):
    """{suite: {file: seconds}} (key='classes': {suite: {module.Class: seconds}}) from the durations file, overlaid by this box's cache of
    the last runs (DURATIONS_CACHE: a file that is new since the durations file was written still starts first); {} when neither can be read
    (the file sizes are used then)."""
    got = _read_durations(path or DURATIONS_FILE, key)
    if path is None:
        for s, d in _read_durations(DURATIONS_CACHE, key).items():
            got.setdefault(s, {}).update(d)
    return got


def run_seconds(runs):
    """({suite: {file: seconds}}, {suite: {module.Class: seconds}}, {suite: {test id: seconds}}) measured in this run (a test only when
    it took PROFILE_MIN_S or more): the parts of a split file are added up."""
    files, classes, tests_ = {}, {}, {}
    for sr in runs:
        d, c, t = {}, {}, {}
        for job in sr.jobs:
            if not job.res:
                continue
            if job.kind == 'units':
                rec = job.res.get('rec') or {}
                for k, v in (rec.get('seconds') or {}).items():
                    d[k] = round(d.get(k, 0.0) + v, 2)
                for k, v in (rec.get('classes') or {}).items():
                    c[k] = round(c.get(k, 0.0) + v, 2)
                for k, (wall, _cpu) in (rec.get('tests') or {}).items():
                    t[k] = wall
            else:
                d['script ' + job.script.name] = round(job.res['seconds'], 2)
        if d:
            files[sr.suite] = d
        if c:
            classes[sr.suite] = c
        if t:
            tests_[sr.suite] = t
    return files, classes, tests_


def run_cpu(runs):
    """{suite: {file: CPU seconds}} measured in this run (the test process and the children it waited for), the parts of a split
    file added up. How much of its wall time a file spends on a CPU is what run_pool admits it by (Job.share)."""
    got = {}
    for sr in runs:
        d = {}
        for job in sr.jobs:
            if job.res and job.kind == 'units':
                for k, v in ((job.res.get('rec') or {}).get('cpu') or {}).items():
                    d[k] = round(d.get(k, 0.0) + v, 2)
        if d:
            got[sr.suite] = d
    return got


def run_mem(runs):
    """{suite: {file: MB}} the most each file's process tree held at once in this run (MemMeter): a split file under its own name (the
    largest of its parts) and each part as `module@i/k`, a script as 'script NAME' (as its seconds are kept). What run_pool admits a job
    by next time (Job.mem)."""
    got = {}
    for sr in runs:
        d = {}
        for job in sr.jobs:
            if not job.mem_peak:
                continue
            mb = round(job.mem_peak / 2**20)
            for k in ({x for n in job.names for x in (n, n.split('@')[0])} if job.kind == 'units' else {'script ' + job.script.name}):
                d[k] = max(d.get(k, 0), mb)
        if d:
            got[sr.suite] = d
    return got


def update_duration_cache(runs, path=None):
    """Keep what this run measured in the box's cache (pass or fail: a slow file is slow either way), so the next run sizes its jobs by
    today's code, not by the durations file of the last --record-durations. Best effort: a check never fails on its cache."""
    path = Path(path or DURATIONS_CACHE)
    files, classes, tests_ = run_seconds(runs)
    if not files:
        return
    try:
        old = json.loads(path.read_text())
    except (OSError, ValueError):
        old = {}
    try:
        for key, new in (('suites', files), ('classes', classes), ('tests', tests_), ('cpu', run_cpu(runs)), ('mem', run_mem(runs))):
            got = old.get(key) if isinstance(old.get(key), dict) else {}
            for s, d in new.items():
                got.setdefault(s, {}).update(d)
            old[key] = got
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f'.{path.name}.{os.getpid()}')
        tmp.write_text(json.dumps(old, indent=0, sort_keys=True) + '\n')
        os.replace(tmp, path)
    except OSError:
        pass


def cpu_count():
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def active_checks():
    """How many of the machine's slots are held right now (checks running tests, this one among them if it holds a slot).
    A shared lock is tried and let go at once: it fails exactly when a check holds the slot's exclusive lock. Read-only: a slot file that
    does not exist is not held, and is not created here (a file made by a probe would carry the caller's umask, and a check of another
    account that cannot write it would fail opening it)."""
    n = 0
    for i in range(SLOTS):
        try:
            fd = os.open(SLOT_DIR / f'slot-{i}', os.O_RDONLY)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            n += 1
        finally:
            os.close(fd)
    return n


def fixed_workers(environ=None):
    fixed = (os.environ if environ is None else environ).get('FROSTLINE_PR_CHECK_WORKERS')
    return int(fixed) if fixed and fixed.isdigit() and int(fixed) > 0 else None


def worker_allowance(own_slot=True):
    """Test processes this check may run at once: the CPUs shared out among the checks running now (re-read as they come and go),
    at least 1, at most MAX_WORKERS. FROSTLINE_PR_CHECK_WORKERS=N fixes it."""
    if fixed_workers():
        return fixed_workers()
    n = max(1, active_checks() + (0 if own_slot else 1))
    share = max(1, min(MAX_WORKERS, int(cpu_count() * WORKERS_PER_CPU) // n))
    if GO_BESIDE.is_set():
        share = max(1, share - share // 4)   # the gate's compilers and tests take the rest; idle CPU still admits extras
    return share


class CpuMeter:
    """How busy the whole box's CPU is, over windows of at least `window` seconds: `idle` = the share of CPU time idle (or waiting for
    disk) from /proc/stat, `stall` = the share of wall time in which some task was runnable but had no CPU (pressure stall,
    /proc/pressure/cpu; None where the kernel has none). Other checks, other lanes and a test's own sleeps all show here: this is the
    box's CPU as it is, not as the slots say. `samples` counts the readings."""
    def __init__(self, window=1.0, read=None):
        self.window, self._read, self.samples, self.idle, self.stall = window, read or self._proc, 0, None, None
        self.last, self.at = self._read(), time.monotonic()

    @staticmethod
    def _proc():
        try:
            with open('/proc/stat') as f:
                v = [int(x) for x in f.readline().split()[1:9]]
            cpu = (sum(v), v[3] + v[4])
        except (OSError, ValueError, IndexError):
            return None
        try:
            with open('/proc/pressure/cpu') as f:
                psi = int(re.search(r'^some .*\btotal=(\d+)', f.read(), re.M).group(1))
        except (OSError, ValueError, AttributeError):
            psi = None
        return cpu[0], cpu[1], psi

    def idle_share(self):
        now = time.monotonic()
        if now - self.at >= self.window:
            cur = self._read()
            if cur and self.last and cur[0] > self.last[0]:
                self.idle = (cur[1] - self.last[1]) / (cur[0] - self.last[0])
                psi = cur[2] if len(cur) > 2 else None
                old = self.last[2] if len(self.last) > 2 else None
                self.stall = (psi - old) / 1e6 / (now - self.at) if psi is not None and old is not None else None
                self.samples += 1
            self.last, self.at = cur, now
        return self.idle


def extra_allowance(fair):
    """The most test processes a check may run while the box has idle CPU: EXTRA_FACTOR times its fair share (tests that wait for a
    sleep, a socket or a child use no CPU, so the share alone leaves cores idle), never more than HARD_WORKERS."""
    return max(fair, min(HARD_WORKERS, int(fair * EXTRA_FACTOR)))


class SuiteRun:
    """One suite's work: its jobs, their results, and what the finished suite is told with."""
    def __init__(self, suite, work, env, tests_dir, base):
        self.suite, self.work, self.base, self.tests_dir = suite, work, base, tests_dir
        self.env, self.jobs, self.scripts, self.units, self.durations = env, [], [], [], {}
        self.t0 = None
        self.left = 0
        self.rleft = 0
        self.bad, self.ran, self.retries = [], 0, []
        self.lock = threading.Lock()
        self.done = None             # (failed, line, rerun_passed, leftovers) when the suite has finished
        self.cpu = {}                # {file: CPU seconds} of the last runs (load_durations(key='cpu')): what plan_jobs weighs jobs by
        self.mem = {}                # {file: MB} the most a file's process tree held at once in the last runs (key='mem'): job_mem


class Job:
    def __init__(self, sr, n, kind, names=(), script=None, est=1.0, legacy=False, retry=False):
        self.sr, self.n, self.kind, self.names, self.script, self.est, self.legacy, self.retry = sr, n, kind, list(names), script, est, legacy, retry
        self.exclusive = kind == 'units' and not retry and any(x.split('@')[0] in SERIAL_UNITS.get(sr.suite, ()) for x in names)
        self.tmp = None                  # made when the job starts: a short folder (short_tmp), whatever the run folder is
        self.res = None
        self.stopped = None              # set by run_pool: whether its pool has stopped (test_process)
        self.share = 1.0                 # the CPUs it is counted as while it runs (plan_jobs: its files' recorded CPU per wall second)
        self.mem = MEM_GUESS             # the memory it is counted as while it runs (plan_jobs: its files' recorded peak, job_mem)
        self.pid = None                  # its test process (the leader of its process group) while it runs
        self.mem_peak = 0                # the most its process tree (group_rss) held at once (anon + tmpfs), sampled by run_pool's MemMeter

    def started(self, popen):
        self.pid = popen.pid


def prepare_suite(suite, env, work, only, durations):
    """-> (SuiteRun, None), or (None, the FAIL line) for a suite with nothing to run."""
    base = REPO / suite
    tests_dir = suite_tests_dir(suite)
    if not tests_dir.is_dir():
        return None, f'PR-CHECK tests FAIL suite={suite}: no tests folder at {tests_dir}'
    units, scripts = split_tests(tests_dir)
    if only:
        units = [u for u in units if u in only]
        scripts = [f for f in scripts if f.stem in only]
        if not units and not scripts:
            return None, f'PR-CHECK tests FAIL suite={suite}: --only names no test file in {tests_dir}'
    work.mkdir(parents=True)
    env = dict(env)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['PYTHONPATH'] = str(tests_dir) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    sr = SuiteRun(suite, work, env, tests_dir, base)
    sr.scripts, sr.units, sr.durations = scripts, units, durations.get(suite, {})
    return sr, None


# A test file that calls `_scratch.run_folder_tmp()` at module level sets TMPDIR (os.environ and tempfile) to a device run folder
# for its whole process, at import, before any test runs. Every other file in that process then made its temp files and sockets under
# that long path: #2944's rerun (12-14) put test_resident_worker_go's unix sockets past sun_path's 107 bytes ("bind: invalid
# argument"). Such files share a process only with each other, in a job and in a rerun.
RUN_FOLDER_RE = re.compile(r'^(?![\s#]).*\brun_folder_tmp\(\)', re.M)   # at module level: not indented, not a comment
_run_folder = {}


def sets_run_folder(sr, name):
    """Whether test file NAME (or a part of it, NAME@i/k) of suite run SR sets the process's TMPDIR at import (RUN_FOLDER_RE)."""
    path = sr.tests_dir / (name.split('@')[0] + '.py')
    if path not in _run_folder:
        try:
            _run_folder[path] = bool(RUN_FOLDER_RE.search(path.read_text(errors='replace')))
        except OSError:
            _run_folder[path] = False
    return _run_folder[path]


def plan_jobs(runs):
    """Cut every suite's files into jobs; fills sr.jobs. A job is a few files of one suite (the scoreboard's legacy files apart),
    sized by the recorded seconds, or by file size where none was recorded."""
    sized = []                                               # (suite run, file, seconds, legacy)
    known_s = known_b = 0
    for sr in runs:
        for u in sr.units:
            if u in sr.durations:
                known_s += sr.durations[u]
                known_b += (sr.tests_dir / f'{u}.py').stat().st_size
    rate = (known_s / known_b) if known_s > 0 and known_b > 0 else 1.0 / BYTES_PER_SECOND
    for sr in runs:
        for u in sr.units:
            secs = sr.durations.get(u)
            if secs is None:
                secs = (sr.tests_dir / f'{u}.py').stat().st_size * rate
            sized.append((sr, u, max(secs, 0.05), sr.suite == SCOREBOARD_SUITE and u in LEGACY_SCOREBOARD_UNITS))
    total = sum(s for _, _, s, _ in sized) + sum(SCRIPT_GUESS_S for sr in runs for _ in sr.scripts)
    cap = max(JOB_MIN_S, total / JOB_PARTS)
    for sr in runs:
        bins = []                                            # [seconds, [files], legacy, alone, sets the run folder]
        for _, name, secs, legacy in sorted((x for x in sized if x[0] is sr), key=lambda x: -x[2]):
            alone = name in SERIAL_UNITS.get(sr.suite, ())
            folder = sets_run_folder(sr, name)
            k = min(MAX_PARTS, int(-(-secs // SPLIT_S))) if SPLIT_S > 0 else 1
            if k > 1 and not legacy and not alone:
                for i in range(k):
                    bins.append([secs / k, [f'{name}@{i}/{k}'], legacy, True, folder])
                continue
            for b in bins:
                if b[2] == legacy and b[4] == folder and not b[3] and not alone and b[0] + secs <= cap and len(b[1]) < JOB_FILES:
                    b[0] += secs
                    b[1].append(name)
                    break
            else:
                bins.append([secs, [name], legacy, alone, folder])
        for secs, names, legacy, _alone, _folder in bins:
            job = Job(sr, len(sr.jobs), 'units', sorted(names), est=secs, legacy=legacy)
            job.share = cpu_share(sr, names)
            job.mem = job_mem(sr, names)
            sr.jobs.append(job)
        for f in sr.scripts:
            legacy = sr.suite == SCOREBOARD_SUITE and f.stem in LEGACY_SCOREBOARD_SCRIPTS
            job = Job(sr, len(sr.jobs), 'script', script=f, est=sr.durations.get('script ' + f.name, SCRIPT_GUESS_S), legacy=legacy)
            job.mem = job_mem(sr, ['script ' + f.name])
            sr.jobs.append(job)
        sr.left = len(sr.jobs)


def cpu_share(sr, names):
    """The CPUs a job of these files (or file parts) is counted as: their recorded CPU seconds over their recorded wall seconds, between
    SHARE_MIN and 1; 1 when any of them has no record of both."""
    wall = cpu = 0.0
    for name in {n.split('@')[0] for n in names}:
        w, c = sr.durations.get(name), sr.cpu.get(name)
        if not w or w <= 0 or c is None or c < 0:
            return 1.0
        wall, cpu = wall + w, cpu + c
    return min(1.0, max(SHARE_MIN, cpu / wall)) if wall > 0 else 1.0


def job_mem(sr, keys):
    """The memory a job of these files is counted as while it runs: the largest recorded peak of its files (a job of several files
    runs them one after another). A part of a split file (`module@i/k`) by its own record, else by its file's (the largest part's);
    MEM_GUESS for a file with no record."""
    def one(k):
        mb = sr.mem.get(k) or sr.mem.get(k.split('@')[0])
        return int(mb * 2**20) if mb else MEM_GUESS
    return max(one(k) for k in keys) if keys else MEM_GUESS


def job_env(job):
    """The environment of one job's process: its own short TMPDIR (also the working directory, so what a test writes by a relative path is
    seen by the leftover scan), and its own HOME and XDG folders (made by the test if it wants them; counted and removed with the run).
    The suite's folder (what `python -m unittest` would be run from) goes on sys.path through FROSTLINE_PR_CHECK_BASE."""
    sr = job.sr
    job.tmp = short_tmp('x' if job.retry else 'w')
    home = short_tmp('h')
    e = dict(sr.env, TMPDIR=str(job.tmp), TEMP=str(job.tmp), TMP=str(job.tmp), HOME=str(home), FROSTLINE_PR_CHECK_BASE=str(sr.base),
             XDG_CONFIG_HOME=str(home / '.config'), XDG_CACHE_HOME=str(home / '.cache'), XDG_DATA_HOME=str(home / '.local/share'),
             XDG_STATE_HOME=str(home / '.local/state'))
    if TRACE['dir'] and not job.retry:
        e['_FPC_TRACE'] = str(Path(TRACE['dir']) / f'{sr.work.name}-{job.n}.strace')
    return e


def run_job(job):
    """Run one job in its own process, TMPDIR and working directory; the result is kept on the job. A job is run once: what failed is
    run again later, as jobs of its own (analyze_first), under the same admission as the first attempts."""
    sr = job.sr
    e = job_env(job)
    t0 = time.time()
    if job.kind == 'units':
        out, rc, rec = units_process(job.names, base=sr.base, env=e, result=sr.work / f'{"r" if job.retry else "u"}{job.n}.json', legacy=job.legacy,
                                     stopped=job.stopped, on_start=job.started)
        job.res = {'out': out, 'rc': rc, 'rec': rec, 'seconds': time.time() - t0}
        ended = traced_end(e)
        if ended and rec is not None and not rec.get('failed') and not rec.get('not_rerunnable') and rec.get('ran', 0) > 0:
            job.res['rc'] = 0              # the test process finished and passed (its record is written at its end); strace was ended after it
        job.res['impact'] = None if ended == 'killed' else parse_job_trace(e)
        return
    try:
        r = test_process([sys.executable, str(job.script)], base=sr.base, env=e, timeout=300, legacy=job.legacy, stopped=job.stopped,
                         on_start=job.started)
        out, rc = r.stdout, r.returncode
    except subprocess.TimeoutExpired:
        out, rc = '', 124
    made = {name: f'script {job.script.name}' for name in os.listdir(job.tmp)}
    ended = traced_end(e)
    job.res = {'out': out, 'rc': rc, 'made': made, 'seconds': time.time() - t0, 'impact': None if ended else parse_job_trace(e)}


def traced_end(env):
    """How end_strace_with_tracee ended a traced job's strace after the test process had exited: None, 'detached' or 'killed'."""
    raw = env.get('_FPC_TRACE')
    if not raw:
        return None
    try:
        how = Path(raw + '.ended').read_text().strip()
        os.unlink(raw + '.ended')
        return how
    except OSError:
        return None


def parse_job_trace(env):
    """--record-impact: the job's raw trace -> {'touched', 'listed', 'git'} (repository paths), in a process of its own; the raw file is removed."""
    raw = env.get('_FPC_TRACE')
    if not raw:
        return None
    try:
        r = subprocess.run([sys.executable, '-I', str(Path(__file__).resolve().parent / 'test_impact.py'), 'parse', raw, str(REPO)]
                           + TRACE['git_dirs'], capture_output=True, text=True, timeout=600)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except (subprocess.TimeoutExpired, ValueError, OSError):
        return None
    finally:
        try:
            os.unlink(raw)
        except OSError:
            pass


def impact_results(runs):
    """{suite: {file stem: record}} from the first attempts of this run's jobs: a file whose job failed or was not traced is `always`."""
    out = {}
    for sr in runs:
        files = out.setdefault(sr.suite, {})
        for job in sr.jobs:
            if not job.res:
                continue
            stems = [x.split('@')[0] for x in job.names] if job.kind == 'units' else [job.script.stem]
            imp, rc = job.res.get('impact'), job.res.get('rc')
            for stem in stems:
                r = files.setdefault(stem, {'status': 'ok', 'why': '', 'touched': set(), 'listed': set(), 'git': False})
                if rc != 0:
                    r['status'], r['why'] = 'always', f'its job exited {rc} while recorded (a failed test may not have read everything)'
                if imp is None:
                    r['status'], r['why'] = 'always', 'its trace could not be read'
                    continue
                if len(stems) > 1:
                    r['status'], r['why'] = 'always', 'recorded in a job with other files'
                r['touched'] |= set(imp['touched'])
                r['listed'] |= set(imp['listed'])
                r['git'] = r['git'] or imp['git']
    return out


def analyze_first(sr):
    """All of a suite's first-attempt jobs have ended: what failed, and the jobs that run it once more (sr.retries, possibly none).
    Sets sr.bad (the failures that cannot be rerun) and sr.ran."""
    sr.bad, sr.ran, sr.retries = [], 0, []
    to_rerun = {}                            # (legacy, sets the run folder) -> failed test ids
    split_ran = {}                           # module -> what its parts ran: together, every test of the module once
    for job in sorted(sr.jobs, key=lambda j: j.n):
        if job.kind == 'units':
            out, rc, rec = job.res['out'], job.res['rc'], job.res['rec']
            m = re.search(r'^Ran (\d+) tests? in', out, re.M)
            n_ran = int(m.group(1)) if m else 0
            sr.ran += n_ran
            split = all('@' in x for x in job.names)
            for mod, part in ((rec or {}).get('parts') or {}).items():
                acc = split_ran.setdefault(mod, {'total': set(), 'ran': [], 'jobs': 0})
                acc['total'].add(part['total'])
                acc['ran'] += part['ran']
                acc['jobs'] += 1
            if rc == 0 and n_ran == 0 and not split:
                sr.bad.append('unittest job ran 0 tests: ' + ', '.join(job.names[:6]))
            if rc != 0:
                heads = re.findall(r'^(?:ERROR|FAIL): .*$', out, re.M)
                with _say_lock:
                    say(f'PR-CHECK job exit {rc}: {len(job.names)} files: ' + ', '.join(job.names[:12]) + (', ...' if len(job.names) > 12 else ''))
                    say(out[-12000:])
                    for h in heads[:40]:
                        say('  ' + h)
                failed = (rec or {}).get('failed', [])
                if rc == 124:
                    sr.bad.append(f'unittest timed out after {SUITE_TIMEOUT}s')
                elif rec is None or rec.get('not_rerunnable') or not failed:
                    sr.bad.append(f'unittest {len(heads)} failed or errored')
                else:
                    for t in failed:
                        to_rerun.setdefault((job.legacy, sets_run_folder(sr, t.split('.')[0])), []).append(t)
        elif job.res['rc'] != 0:
            with _say_lock:
                say(job.res['out'][-6000:])
            sr.retries.append(Job(sr, 1000 + job.n, 'script', script=job.script, est=job.est, legacy=job.legacy, retry=True))
            sr.retries[-1].mem = job.mem
    want = {}
    for job in sr.jobs:
        for x in job.names:
            m = re.fullmatch(r'(.+)@(\d+)/(\d+)', x)
            if m:
                want[m.group(1)] = int(m.group(3))
    for mod, k in sorted(want.items()):
        acc = split_ran.get(mod)
        if acc is None or acc['jobs'] != k:
            if not any('failed' in b or 'timed out' in b for b in sr.bad):
                sr.bad.append(f'split file {mod}: {0 if acc is None else acc["jobs"]} of its {k} parts reported')
            continue
        ids = acc['ran']
        if len(acc['total']) != 1 or len(ids) != len(set(ids)) or len(set(ids)) != next(iter(acc['total'])):
            sr.bad.append(f'split file {mod}: its {k} parts ran {len(set(ids))} distinct of {sorted(acc["total"])} tests'
                          f'{" (some twice)" if len(ids) != len(set(ids)) else ""}')
    for (legacy, folder), failed in sorted(to_rerun.items()):
        if failed:
            # Once more, these tests alone (one process for the suite's failures): a test that passes now is named at the end of the run
            with _say_lock:
                say(f'PR-CHECK rerun suite={sr.suite}: {len(failed)} failed, running them once more, alone')
            sr.retries.append(Job(sr, 2000 + 2 * int(legacy) + int(folder), 'units', names=failed, est=SCRIPT_GUESS_S, legacy=legacy,
                                  retry=True))
            sr.retries[-1].mem = job_mem(sr, sorted({t.split('.')[0] for t in failed}))
    return sr.retries


def finish_suite(sr):
    """The suite's reruns (if any) have ended: the verdict, the leftovers and the suite's line.
    -> (failed: bool, line: str, rerun_passed: [names], leftovers: [(entry, test or None)])"""
    suite = sr.suite
    bad, rerun_passed = list(sr.bad), []
    other = bool(bad)                                        # a failure that is not a refusal for disk space
    pairs = []                                               # (a job's TMPDIR, {entry: the test that made it}, whether a failed test may be excused)
    for job in sr.jobs:
        if job.tmp is not None:
            pairs.append((job.tmp, (job.res.get('rec') or {}).get('made', {}) if job.kind == 'units' else job.res['made'], True))
    first_failed_scripts = {j.script for j in sr.jobs if j.kind == 'script' and j.res['rc'] != 0}
    for job in sorted(sr.retries, key=lambda j: j.n):
        out2, rc2, rec2 = job.res.get('out'), job.res['rc'], job.res.get('rec')
        if job.kind == 'units':
            failed = job.names
            again = (rec2 or {}).get('failed', failed) if rc2 != 0 else []
            if rc2 != 0:
                with _say_lock:
                    say(out2[-8000:])
                other = other or rec2 is None or not refused_for_space(out2)
                bad.append(f'unittest {len(again)} failed twice' + (' (and the rerun did not finish)' if rec2 is None else ''))
            rerun_passed += [t for t in failed if t not in again]
            pairs.append((job.tmp, (rec2 or {}).get('made', {}), False))
        else:
            if rc2 == 0:
                rerun_passed.append(f'script {job.script.name}')
            else:
                with _say_lock:
                    say(out2[-6000:])
                other = True
                bad.append(f'script {job.script.name} exit {rc2} twice')
            pairs.append((job.tmp, job.res['made'], False))
    # What is still in each job's TMPDIR. A test that failed its first try may have skipped its own clean-up: its entries are listed with
    # the rerun, not counted as a leak. What a RERUN left behind is never excused: the retry passed, the folder must still be clean.
    excused = set(rerun_passed)
    leftovers = []
    for tmp, made, may_excuse in pairs:
        try:
            names = sorted(os.listdir(tmp))
        except OSError:
            names = []
        leftovers += [(name, made.get(name)) for name in names if not (may_excuse and made.get(name) in excused)]
    dt = time.time() - (sr.t0 or time.time())
    what = f'suite={suite} unittest={sr.ran} scripts={len(sr.scripts)} {dt:.0f}s'
    if rerun_passed:
        what += f' rerun_passed={len(rerun_passed)}'
    if any(j.kind == 'units' for j in sr.jobs) and sr.ran == 0 and not bad:
        bad.append('unittest ran 0 tests')
        other = True
    sr.space_only = bool(bad) and not other
    if bad:
        return True, (f'PR-CHECK tests FAIL {what}: ' + '; '.join(bad)
                      + f' (same run locally: python3 canon/ci/pr_check.py --suite {suite})'), rerun_passed, leftovers
    return False, f'PR-CHECK tests PASS {what}', rerun_passed, leftovers


def own_cgroup():
    """This process's cgroup folder (cgroup v2), or None."""
    try:
        rel = Path('/proc/self/cgroup').read_text().split('0::', 1)[1].splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    return CGROUP_ROOT + rel if rel.startswith('/') else None


def cgroup_limit(cg):
    """The cgroup's memory.max in bytes, None when it has none ('max') or it cannot be read."""
    try:
        v = Path(cg + '/memory.max').read_text().strip()
    except (OSError, TypeError):
        return None
    return int(v) if v.isdigit() else None


def cgroup_held(cg):
    """What the cgroup holds that the kernel cannot drop at once: anon + shmem (tmpfs) + dirty and writeback pages; None unreadable."""
    try:
        st = dict(l.split() for l in Path(cg + '/memory.stat').read_text().splitlines() if l.strip())
        return sum(int(st.get(k, 0)) for k in ('anon', 'shmem', 'file_dirty', 'file_writeback'))
    except (OSError, ValueError, TypeError):
        return None


CHECK_CGROUP = []   # the cgroup of this check's own budget scope, when this process is the check its supervisor started (main)


def test_mem_budget():
    """-> (the share of memory the running test jobs' records may add up to, the cap what the check's cgroup may hold now plus the
    next job, the cgroup) for run_pool; None where nothing bounds it. Only the check in its own budget scope reads a cgroup: a check a
    test starts with no budget of its own (or run_pool called from a test) shares the outer check's cgroup, which is not its to fill."""
    cg = CHECK_CGROUP[0] if CHECK_CGROUP else None
    limit = cgroup_limit(cg) if cg else None
    given = os.environ.get('FROSTLINE_PR_CHECK_TEST_MEM')
    if given:
        try:
            return size_arg(given), (limit * LIVE_MEM_SHARE if limit else None), cg
        except ValueError:
            pass
    if not limit:
        return None, None, cg
    return limit * TEST_MEM_SHARE, limit * LIVE_MEM_SHARE, cg


def group_rss(pgids):
    """{pgid: bytes} what each process group and every descendant of its processes hold now (RssAnon + RssShmem of each): a test's
    worker that starts a session of its own (flmslc's compile worker, a daemon) still counts for the job that started it. One pass
    over /proc."""
    got = dict.fromkeys(pgids, 0)
    if not got:
        return got
    kids, owner, todo = {}, {}, []
    for d in os.scandir('/proc'):
        if not d.name.isdigit():
            continue
        try:
            with open(f'/proc/{d.name}/stat', 'rb') as f:
                fields = f.read().rsplit(b')', 1)[1].split()
        except (OSError, IndexError):
            continue
        pid, ppid, pgrp = int(d.name), int(fields[1]), int(fields[2])
        kids.setdefault(ppid, []).append(pid)
        if pgrp in got:
            todo.append((pid, pgrp))
    while todo:
        pid, pgrp = todo.pop()
        if pid in owner:
            continue
        owner[pid] = pgrp
        todo += [(k, pgrp) for k in kids.get(pid, ())]
    for pid, pgrp in owner.items():
        try:
            with open(f'/proc/{pid}/status', 'rb') as f:
                for l in f:
                    if l.startswith((b'RssAnon:', b'RssShmem:')):
                        got[pgrp] += int(l.split()[1]) * 1024
        except (OSError, ValueError, IndexError):
            pass
    return got


class MemMeter:
    """Samples the running jobs' process trees (group_rss) every MEM_SAMPLE_S: each job's peak (Job.mem_peak), what the jobs held together at most
    and who held it then (top), and the check's cgroup (held). Started and stopped by run_pool."""
    def __init__(self, running, cv, state, cg):
        self.running, self.cv, self.state, self.cg = running, cv, state, cg
        self.top = (0, [])                  # (bytes, [(bytes, job)]) the most the test jobs held at once
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        try:
            self.sample()      # the cgroup's charge before the first job, so the live cap holds from the first admission
        except Exception:
            pass
        self.thread.start()
        return self

    def sample(self):
        with self.cv:
            jobs = [j for j in self.running if j.pid]
        rss = group_rss({j.pid for j in jobs})
        now = []
        for j in jobs:
            b = rss.get(j.pid, 0)
            j.mem_peak = max(j.mem_peak, b)
            now.append((b, j))
        total = sum(b for b, _ in now)
        if total > self.top[0]:
            self.top = (total, sorted(now, key=lambda x: -x[0])[:6])
        held = cgroup_held(self.cg) if self.cg else None
        with self.cv:
            self.state['held'] = held
            self.cv.notify_all()

    def _run(self):
        while not self.stop.wait(MEM_SAMPLE_S):
            try:
                self.sample()
            except Exception:   # a meter that cannot read never fails the check: admission falls back to the records
                pass

    def close(self):
        self.stop.set()
        self.thread.join(5)


MEM_TOP = []   # the MemMeter.top of each pool of this run, for mem_report
MEM_WAIT = [0.0]   # seconds a pool had CPU room for one more job and held it back for memory (fits), for mem_report


def mem_report(runs):
    """The line that names what held the check's memory: the test jobs' largest peaks, and the most they held at once."""
    peaks = sorted(((j.mem_peak, j) for sr in runs for j in sr.jobs + sr.retries if j.mem_peak), key=lambda x: -x[0])
    if not peaks:
        return None
    def name(j):
        return f'{j.sr.suite} {",".join(j.names) if j.kind == "units" else j.script.name}'[:90]
    top = max(MEM_TOP, key=lambda t: t[0], default=(0, []))
    at_once = ', '.join(f'{name(j)} {human(b)}' for b, j in top[1])
    return (f'PR-CHECK memory: the test jobs held at most {human(top[0])} at once ({at_once}); the largest jobs: '
            + ', '.join(f'{name(j)} {human(b)}' for b, j in peaks[:6])
            + f' (process trees, anon + tmpfs, sampled every {MEM_SAMPLE_S:g} s); memory held the next job back for {MEM_WAIT[0]:.0f} s')


def run_pool(jobs, own_slot, done, mem=(None, None, None)):
    """Run JOBS, biggest first, with as many processes at once as worker_allowance() says (and the extra ones the box's idle CPU allows)
    and their memory fits (MEM = test_mem_budget(): the jobs' share, the cgroup's cap, the cgroup; see MEM_GUESS);
    DONE(job) is called by the worker that ended the job. Files named in SERIAL_UNITS run alone, at the end."""
    pending = sorted(jobs, key=lambda j: (j.exclusive, -j.est))
    cv = threading.Condition()
    state = {'running': 0, 'load': 0.0, 'alone': False, 'stop': False, 'allow': 1, 'asked': -10.0, 'ended': 0,
             'mem': 0, 'held': None, 'blocked': None, 'mem_wait': None}
    running = set()
    mem_share, live_cap, cg = mem

    def stopped() -> bool:
        with cv:
            return state['stop']
    for job in pending:   # a job a worker took just before the stop is ended as soon as it starts (test_process)
        job.stopped = stopped

    def allowance():
        now = time.monotonic()
        if now - state['asked'] > 2:
            state['allow'], state['asked'] = worker_allowance(own_slot), now
        return state['allow']

    meter = CpuMeter()
    extra_at = [0]                  # meter.samples when the last extra process was admitted: the next waits for a fresh reading

    def fits(job):
        """Whether JOB's memory fits beside the running jobs (cv held): see MEM_GUESS."""
        if not state['running']:
            return True
        if mem_share is not None and state['mem'] + job.mem > mem_share:
            return False
        return live_cap is None or state['held'] is None or state['held'] + job.mem <= live_cap

    def pick():
        """The index in pending of the job that starts now, or None (cv held). CPU first (admit), then memory (fits): the first job
        that fits, unless the first has waited MEM_HOL_S for room, then only it."""
        if not admit():
            return None
        for i, job in enumerate(pending):
            if job.exclusive and state['running']:
                return None
            if fits(job):
                if i == 0:
                    state['blocked'] = None
                if state['mem_wait'] is not None:          # the CPUs had room and memory had not: how long, for mem_report
                    MEM_WAIT[0] += time.monotonic() - state['mem_wait']
                    state['mem_wait'] = None
                return i
            if i == 0:
                state['blocked'] = state['blocked'] or time.monotonic()
                if time.monotonic() - state['blocked'] > MEM_HOL_S:
                    break
        if state['mem_wait'] is None:
            state['mem_wait'] = time.monotonic()
        return None

    def admit():
        """True when the first pending job may start now as far as the CPUs go (cv held)."""
        if state['alone'] or not pending:
            return False
        r = state['running']
        if pending[0].exclusive and r:
            return False
        fair = allowance()
        if r < fair:
            return True
        if fixed_workers() or r >= extra_allowance(fair):
            return False
        if state['load'] + pending[0].share <= fair + 1e-9:   # the running jobs' CPU (Job.share) leaves room for this one's
            return True
        idle = meter.idle_share()      # or the box's CPU shows it has room: one more process for each fresh reading
        if idle is not None and idle > EXTRA_IDLE and (meter.stall is None or meter.stall < EXTRA_STALL) and meter.samples > extra_at[0]:
            extra_at[0] = meter.samples
            return True
        return False

    def worker(idx):
        while True:
            with cv:
                while True:
                    if state['stop'] or not pending:
                        return
                    i = pick()
                    if i is not None:
                        break
                    cv.wait(0.5)
                job = pending.pop(i)
                state['running'] += 1
                state['load'] += job.share
                state['mem'] += job.mem
                if state['held'] is not None:   # counted at once: the next sample sees what it really holds
                    state['held'] += job.mem
                state['alone'] = job.exclusive
                running.add(job)
            sr = job.sr
            with sr.lock:
                if sr.t0 is None:
                    sr.t0 = time.time()
            try:
                run_job(job)
            except BaseException as e:               # a bug here must fail the suite, not hang the check
                job.res = {'out': f'pr_check: job crashed: {type(e).__name__}: {e}', 'rc': 1, 'rec': None, 'seconds': 0, 'made': {}}
            with cv:
                state['running'] -= 1
                state['load'] -= job.share
                state['mem'] -= job.mem
                state['alone'] = False
                running.discard(job)
                job.pid = None
                cv.notify_all()
            done(job)

    def counted(idx: int) -> None:
        try:
            worker(idx)
        finally:
            with cv:
                state['ended'] += 1
                cv.notify_all()

    # The pool counts its ended workers itself, and never asks Thread.join or is_alive: a SIGTERM's SystemExit that interrupts
    # join(timeout) on a running worker makes Python 3.12 mark that worker ended (threading's bpo-45274 handler releases the worker's
    # own lock), so the clean-up below did not wait for it, and it printed its report while the interpreter shut down (2026-12-11:
    # exit -6, "_enter_buffered_busy", test_sigterm_during_parallel_jobs_leaves_nothing_behind on a loaded runner).
    threads = [threading.Thread(target=counted, args=(i,), daemon=True) for i in range(max(MAX_WORKERS, HARD_WORKERS))]
    mem_meter = MemMeter(running, cv, state, cg).start()
    for t in threads:
        t.start()
    try:
        with cv:
            while state['ended'] < len(threads):
                cv.wait(0.5)
    finally:                      # Ctrl-C, SIGTERM (a SystemExit here): nothing a test started outlives the check
        with cv:
            state['stop'] = True
            cv.notify_all()
        kill_live()     # after the stop: a process added to LIVE after kill_live looked sees the stop and is ended (test_process)
        # the workers end with their test processes; the interpreter must not exit while one still holds stdout's lock (Python aborts
        # with SIGABRT then: measured, a SIGTERM during a run came back as exit -6, not 143)
        end = time.monotonic() + 10
        with cv:
            while state['ended'] < len(threads) and (left := end - time.monotonic()) > 0:
                cv.wait(left)
        mem_meter.close()
        MEM_TOP.append(mem_meter.top)


def run_jobs(runs, own_slot=True):
    """Two passes through the same pool: every suite's first attempts; then, when ALL of them have ended (so a rerun never runs beside
    another suite's tests, and counts against the same allowance), what failed, once more. A suite is finished (its line said) by the
    worker that ended its last job: after the first pass when nothing failed, else after the rerun."""
    def finish(sr):
        try:
            sr.done = finish_suite(sr)
        except BaseException as e:
            sr.done = (True, f'PR-CHECK tests FAIL suite={sr.suite}: pr_check could not finish the suite ({type(e).__name__}: {e})', [], [])
        with _say_lock:
            say(sr.done[1])

    def first_done(job):
        sr = job.sr
        with sr.lock:
            sr.left -= 1
            last = sr.left == 0
        if last:
            try:
                analyze_first(sr)
            except BaseException as e:
                sr.bad, sr.ran, sr.retries = [f'pr_check could not read the results ({type(e).__name__}: {e})'], 0, []
            sr.rleft = len(sr.retries)
            if not sr.retries:
                finish(sr)

    mem = test_mem_budget()
    run_pool([j for sr in runs for j in sr.jobs], own_slot, first_done, mem)

    def retry_done(job):
        sr = job.sr
        with sr.lock:
            sr.rleft -= 1
            last = sr.rleft == 0
        if last:
            finish(sr)

    run_pool([j for sr in runs for j in sr.retries], own_slot, retry_done, mem)


def write_durations(runs, path):
    """The seconds each file took in this run, merged into the durations file (other suites' records are kept)."""
    got = {}
    try:
        got = json.loads(Path(path).read_text()).get('suites', {})
    except (OSError, ValueError, AttributeError):
        pass
    try:
        got_classes = json.loads(Path(path).read_text()).get('classes', {})
    except (OSError, ValueError, AttributeError):
        got_classes = {}
    try:
        got_cpu = json.loads(Path(path).read_text()).get('cpu', {})
    except (OSError, ValueError, AttributeError):
        got_cpu = {}
    try:
        got_mem = json.loads(Path(path).read_text()).get('mem', {})
    except (OSError, ValueError, AttributeError):
        got_mem = {}
    files, classes, _tests = run_seconds(runs)
    for suite, d in files.items():
        got[suite] = dict(sorted(d.items()))
    for suite, d in classes.items():
        got_classes[suite] = dict(sorted(d.items()))
    for suite, d in run_cpu(runs).items():
        got_cpu[suite] = dict(sorted(d.items()))
    for suite, d in run_mem(runs).items():
        got_mem[suite] = dict(sorted(d.items()))
    Path(path).write_text(json.dumps({'_doc': 'Seconds each test file (suites) and each TestCase class (classes) took in one full run of '
                                      'canon/ci/pr_check.py. pr_check.py cuts its jobs by these, and splits a long file into parts by its classes; '
                                      'a file without a record is sized by its bytes. The box\'s own cache of its last runs (DURATIONS_CACHE) is '
                                      'read over this file; cpu: the CPU seconds of each file in the same run; mem: the MB its process tree held at most (what the pool '
                                      'admits it by). Rewrite: python3 canon/ci/pr_check.py --record-durations FILE',
                                      'suites': got, 'classes': got_classes, 'cpu': got_cpu, 'mem': got_mem}, indent=1) + '\n')


def print_profile(runs, top=30, dump=None):
    """--profile: the slowest tests (wall seconds, CPU seconds, so what they wait on shows) and the slowest jobs of this run."""
    rows, jobs = [], []
    for sr in runs:
        for job in sr.jobs:
            if not job.res:
                continue
            jobs.append((job.res['seconds'], sr.suite, ', '.join(job.names) if job.kind == 'units' else 'script ' + job.script.name))
            for tid, (wall, cpu) in ((job.res.get('rec') or {}).get('tests') or {}).items():
                rows.append((wall, cpu, sr.suite, tid))
    rows.sort(reverse=True)
    say(f'PR-CHECK profile: the {min(top, len(rows))} slowest of {len(rows)} tests of {PROFILE_MIN_S:g} s or more (wall s, CPU s; '
        f'CPU well under wall = the test waits: a sleep, a poll, a socket or a child process)')
    for wall, cpu, suite, tid in rows[:top]:
        say(f'  {wall:7.2f} {cpu:7.2f}  {suite.split("/", 2)[-1]}: {tid}')
    jobs.sort(reverse=True)
    say(f'PR-CHECK profile: the {min(10, len(jobs))} longest jobs (process seconds, {len(jobs)} jobs)')
    for secs, suite, name in jobs[:10]:
        say(f'  {secs:7.1f}  {suite.split("/", 2)[-1]}: {name}')
    if dump:
        Path(dump).write_text(json.dumps({'tests': [{'wall': w, 'cpu': c, 'suite': s_, 'test': t} for w, c, s_, t in rows],
                                          'jobs': [{'seconds': round(a, 2), 'suite': b, 'files': c} for a, b, c in jobs]}, indent=1) + '\n')
        say(f'PR-CHECK profile written to {dump}')


TEST_TOOLS = 'canon/ci/test_tools.py'


def test_tools():
    """canon/ci/test_tools.py as a module, or None where this file stands alone (a fixture repository without the Go tree)."""
    path = REPO / TEST_TOOLS
    if not (path.is_file() and (REPO / 'canon/go/tools/check.py').is_file()):
        return None
    spec = importlib.util.spec_from_file_location('frostline_test_tools', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


USERNS_SETTING = 'kernel.apparmor_restrict_unprivileged_userns'   # Ubuntu 23.10 and later; other systems have no such file


def namespaces_blocked():
    try:
        return Path('/proc/sys', *USERNS_SETTING.split('.')).read_text().strip() == '1'
    except OSError:
        return False


def skip_report(skipped, enforce):
    """skipped: {(suite, test id): reason}. Says how many tests did not run and why; a reason that EXPECTED_SKIPS does not list
    is a tool the box lacks or a new skip nobody agreed to -> 1 in a part of the check and on a check runner (`enforce`), a warning elsewhere."""
    if not EXPECTED_SKIPS.is_file():
        return 0
    rows = json.loads(EXPECTED_SKIPS.read_text())['skips']
    listed = [row['reason'] for row in rows]
    counts, unlisted = {}, []
    for (suite, test), why in sorted(skipped.items()):
        known = next((reason for reason in listed if why.startswith(reason)), None)
        if known is None:
            unlisted.append(f'  {suite}: {test}: {why[:160]}')
        else:
            counts[known] = counts.get(known, 0) + 1
            allowed = next(row.get('max') for row in rows if row['reason'] == known)
            if allowed is not None and counts[known] > allowed:   # a new test behind an old reason: the list says how many
                unlisted.append(f'  {suite}: {test}: {why[:120]} (more than the {allowed} the list allows for this reason)')
    if counts:
        say(f'PR-CHECK skips: {sum(counts.values())} tests did not run, each for a reason listed in '
            f'{EXPECTED_SKIPS.relative_to(REPO)}: ' + '; '.join(f'{n} x {reason}' for reason, n in sorted(counts.items())))
    if not unlisted:
        return 0
    head = (f'{len(unlisted)} tests skipped for a reason {EXPECTED_SKIPS.relative_to(REPO)} does not list '
            f'(give the box the tool, or list the reason with why)')
    say(('PR-CHECK tests FAIL skips: ' if enforce else 'PR-CHECK WARNING ') + head)
    for line in unlisted[:60]:
        say(line)
    if len(unlisted) > 60:
        say(f'  ... and {len(unlisted) - 60} more')
    refused = sum('namespace' in why for why in skipped.values())
    if refused and namespaces_blocked():
        say(f'PR-CHECK {refused} of them need a user namespace, and Ubuntu gives none to ordinary programs here ({USERNS_SETTING} = 1). To run '
            f'them too: sudo sysctl -w {USERNS_SETTING}=0. That lowers a protection of this machine until its next restart, or until you set =1 again.')
    return int(enforce)


def tests(suites, env, run_dir, only=None, own_slot=True, record=None, profile=None, record_impact=None, enforce_skips=False):
    """-> (rc, rerun_passed: [(suite, name)], leftovers: [(suite, entry, test)]). only: test file stems for every suite, or
    {suite: stems or None (the whole suite)}."""
    missing = host_lacks()
    if missing:
        say('PR-CHECK tests CANNOT RUN: missing on this box: ' + apt_line(missing))
        return 2, [], []
    rc = 0
    reruns, left = [], []
    durations = load_durations()
    classes, per_test = load_durations(key='classes'), load_durations(key='tests')
    cpu = load_durations(key='cpu')
    mem = load_durations(key='mem')
    runs = []
    for n, s in enumerate(suites):
        sr, line = prepare_suite(s, env, Path(run_dir) / f's{n}', only.get(s) if isinstance(only, dict) else only, durations)
        if sr is None:
            say(line)
            rc = 1
        else:
            sr.cpu = cpu.get(s, {})
            sr.mem = mem.get(s, {})
            runs.append(sr)
            parts = sr.work / 'parts.json'                   # what every part of a split file deals by: one copy, so all parts agree
            parts.write_text(json.dumps({'classes': classes.get(s, {}), 'tests': per_test.get(s, {})}))
            sr.env['FROSTLINE_PR_CHECK_PARTS'] = str(parts)
    plan_jobs(runs)
    for sr in runs:
        if not sr.jobs:
            sr.done = finish_suite(sr)
            say(sr.done[1])
    run_jobs(runs, own_slot)
    line = mem_report(runs)
    if line:
        say(line)
    skipped = {(sr.suite, test): why for sr in runs for job in sr.jobs + sr.retries if job.kind == 'units'
               for test, why in (job.res.get('rec') or {}).get('skipped', [])}
    rc = max(rc, skip_report(skipped, enforce_skips or bool(os.environ.get('FROSTLINE_PR_CHECK_ON_RUNNER'))))
    SHORT_OF_DISK.clear()
    failing = [sr for sr in runs if sr.done[0]]
    short = short_of_disk([run_dir, SHORT_PARENT], build=[Path.home()]) if failing and not rc and all(sr.space_only for sr in failing) else None
    if short:
        SHORT_OF_DISK.append(f'PR-CHECK tests CANNOT RUN: every failing test was refused for disk space and only {human(short[0])} is '
                             f'free on {short[1]} (the check needs {human(short[2])}): those tests decided nothing about the change. '
                             f'Free space and run it again.')
    for sr in runs:
        failed, _line, rerun_passed, leftovers = sr.done
        reruns += [(sr.suite, t) for t in rerun_passed]
        left += [(sr.suite, name, test) for name, test in leftovers]
        if failed:
            rc = 1
    RAN[:] = sorted({f'{sr.suite}/{f}' for sr in runs for job in sr.jobs if job.res
                     for f in ([n.split('@')[0] for n in job.names] if job.kind == 'units' else [job.script.stem])})
    if not record_impact:
        update_duration_cache(runs)                          # (a traced run is slower than a real one: its seconds are not kept)
    if record_impact:
        imap = ti().merge_maps(ti().build_map(REPO, impact_results(runs)), record_impact)
        Path(record_impact).parent.mkdir(parents=True, exist_ok=True)
        Path(record_impact).write_text(json.dumps(imap) + '\n')
        n = sum(len(v) for v in imap['suites'].values())
        alw = sorted(f'{s.split("/")[-1]}:{k}' for s, v in imap['suites'].items() for k, r in v.items() if r['status'] != 'ok')
        say(f'PR-CHECK impact: recorded {n} test files ({len(alw)} always: {", ".join(alw[:20])}{" ..." if len(alw) > 20 else ""}) '
            f'of base {imap["base"][:12]} to {record_impact}')
    if profile:
        print_profile(runs, dump=profile if isinstance(profile, str) and profile != '-' else None)
    if record and not only and rc == 0:
        write_durations(runs, record)
        say(f'PR-CHECK durations written to {record}')
    return rc, reruns, left


# ---- the parts of a pull request's check -----------------------------------------------------------------------------------
# One machine took 27 minutes for all of it (MEASURED 2026-12-22, run 51080738285: lint 162 s, the Go gate 1004 s, the Python suites 383 s),
# so .github/workflows/pr-check.yml runs each part as a job of its own: `--part NAME`. Between them the parts run what `--lint` and
# `--tests` run, each step in exactly one part; tests/test_pr_check_parts.py holds them, and the workflow's jobs, to that.
RACE_PARTS = 5
PYTHON_PARTS = 4
# A suite whose tools take minutes to build (the Metal compiler's: canon/ci/test_tools.py msl) has a part of its own, so no other part builds them.
OWN_PART = {'msl': 'runtime/indium-metal/msl'}
SUITE_PARTS = ('python', *OWN_PART)   # the kinds of part that run suites
PARTS = {   # name -> (kind, this part's number, how many share the kind's work)
    'lint': ('lint', 1, 1),             # --lint, then the fast pre-check that --tests starts with (gofmt, and Ruff outside the lint roots)
    'go-rest': ('go-rest', 1, 1),       # vet, nilaway, the tests run without the race detector, every fuzz target
    'go-jail': ('go-jail', 1, 1),       # the jail's own suite, when one of its inputs changed (goru_input): with go-rest it took 270 s
    'go-pins': ('go-pins', 1, 1),       # canon/stack/kit/go-pins.sh
    **{f'go-race-{k}': ('go-race', k, RACE_PARTS) for k in range(1, RACE_PARTS + 1)},     # go test -race, dealt by package
    **{f'python-{k}': ('python', k, PYTHON_PARTS) for k in range(1, PYTHON_PARTS + 1)},   # the other suites, dealt by test file
    **{kind: (kind, 1, 1) for kind in OWN_PART},
}
RAN = []   # the test files the suites of this run ran (tests), as `suite/file`


def asked_part(argv):
    """The NAME of `--part NAME` in ARGV, or ''."""
    for i, word in enumerate(argv):
        if word.startswith('--part='):
            return word.partition('=')[2]
        if word == '--part':
            return ''.join(argv[i + 1:i + 2])
    return ''


def part_suites(kind, suites):
    """Those of SUITES that the parts of KIND share: the one an OWN_PART is for, or every other one."""
    return [s for s in suites if (s == OWN_PART[kind] if kind in OWN_PART else s not in OWN_PART.values())]


# CPU seconds a file costs its part beside its tests' own, which are all that test_durations.json has. MEASURED 2026-12-23, eight parts on GitHub:
# starting each file, and the tool that is built for one of them alone (test_tools.py `asked`: nilaway)
FILE_CPU_S = 0.1
TOOL_CPU_S = {('canon/ci', 'test_pr_check_go_gate'): 60.0}


def file_work(suite, path, seconds, cpu):
    """-> (its tests' seconds over the EXTRA_FACTOR tests that share a CPU while they wait, the CPU seconds) of a test file, by the records
    SECONDS and CPU of its suite. A file without a record counts by its size; one that is too short to have its CPU recorded, by its seconds."""
    script = 'script ' + path.name
    took = seconds.get(path.stem, seconds.get(script, path.stat().st_size / BYTES_PER_SECOND))
    return took / EXTRA_FACTOR, cpu.get(path.stem, cpu.get(script, min(took, 1.0))) + FILE_CPU_S + TOOL_CPU_S.get((suite, path.stem), 0.0)


def deal_files(suites, scoped, k, n):
    """-> ({suite: stems} of part K of N, every `suite/file` that all N parts have between them). SCOPED: what check_scope chose, or None for
    all. The largest file first, each to the part that has the least to do with it, by test_durations.json alone (never by this box's cache of
    its last runs: every part must deal the same hands). What a part has to do is its CPU seconds, or its tests' seconds where they are what it
    waits for (file_work). MEASURED 2026-12-23: a part took 51 s and a fifth of all its CPU seconds, within 6 s in eight of eight; dealt by
    the tests' seconds alone, one had 553 CPU seconds and another 329."""
    recorded, cpu = _read_durations(DURATIONS_FILE), _read_durations(DURATIONS_FILE, 'cpu')
    cost = {}
    for suite in suites:
        chosen = None if scoped is None else scoped.get(suite, [])   # (a suite the scope names with None runs whole)
        for f in sorted(suite_tests_dir(suite).glob('test_*.py')):
            if chosen is None or f.stem in chosen:
                cost[suite, f.stem] = file_work(suite, f, recorded.get(suite, {}), cpu.get(suite, {}))
    load, mine = [(0.0, 0.0)] * n, {}
    for (suite, stem), (places, cpus) in sorted(cost.items(), key=lambda x: (-max(x[1]), x[0])):
        hand = min(range(n), key=lambda i: max(load[i][0] + places, load[i][1] + cpus))
        load[hand] = (load[hand][0] + places, load[hand][1] + cpus)
        if hand == k - 1:
            mine.setdefault(suite, []).append(stem)
    return {suite: sorted(mine[suite]) for suite in suites if suite in mine}, sorted('/'.join(key) for key in cost)


def receipt(whole, ran):
    """What a part that shares its kind's work says it ran, for the job that adds the parts up (parts_verdict): how many pieces all of them
    have between them and a digest of their names, then the names this part ran."""
    return f'{len(whole)}:{hashlib.sha256(chr(10).join(sorted(whole)).encode()).hexdigest()[:16]} ' + ' '.join(sorted(ran))


def parts_verdict(needs):
    """-> what is wrong with NEEDS, GitHub's record of the part jobs ({job: {'result': ..., 'outputs': {'ran': receipt}}}); [] only when it
    names exactly PARTS, every result is `success`, and the parts that share a kind's work ran all of it, each piece once."""
    wrong = [f'{name}: this job waited for no such part, so nothing says it passed' for name in PARTS if name not in needs]
    wrong += [f'{name}: not a part canon/ci/pr_check.py knows' for name in needs if name not in PARTS]
    wrong += [f'{name}: {needs[name].get("result") or "no result"}' for name in PARTS if name in needs and needs[name].get('result') != 'success']
    if wrong:
        return wrong
    for kind in sorted({kind for kind, _k, n in PARTS.values() if n > 1}):
        heads, ran = set(), []
        for name in (name for name, part in PARTS.items() if part[0] == kind):
            head, *mine = ((needs[name].get('outputs') or {}).get('ran') or 'none').split()
            heads.add(head)
            ran += mine
        twice = sorted({piece for piece in ran if ran.count(piece) > 1})
        if len(heads) != 1:
            wrong.append(f'{kind}: its parts did not share out the same work ({", ".join(sorted(heads))}): run them all again')
        elif twice or receipt(ran, []).strip() not in heads:
            wrong.append(f'{kind}: its parts ran {len(set(ran))} of {next(iter(heads)).partition(":")[0]} pieces'
                         + (f', and more than one ran {", ".join(twice[:5])}' if twice else ''))
        else:
            say(f'PR-CHECK parts: {kind}: {len(ran)} pieces, each run once')
    return wrong


def say_verdict(text):
    """`--verdict`: the job main's protection requires. TEXT is GitHub's `toJSON(needs)`."""
    try:
        needs = json.loads(text)
        wrong = parts_verdict(needs)
        for name in needs:
            say(f'PR-CHECK part {name}: {needs[name].get("result")}')
    except (ValueError, AttributeError, TypeError) as e:
        wrong = [f'the record of the parts cannot be read ({type(e).__name__}: {e})']
    for line in wrong:
        say(f'PR-CHECK FAIL {line}')
    say('PR-CHECK ' + ('FAIL: not every part passed (run one yourself: python3 canon/ci/pr_check.py --local --part NAME)' if wrong else
                       f'PASS: all {len(PARTS)} parts'))
    return int(bool(wrong))


# ---- --changed: the test files a diff can affect (for iterating; never the check of record) -------------------------------

# The main a check was sent against: the sha the client's own origin/main named when it pushed (FROSTLINE_PR_CHECK_MAIN, read once by
# main() and kept from every test). A runner's repository is shared, and each client pushes its own origin/main there: one sent
# from a stale fetch moved it back under a check that had waited 45 min, and main's own commits were measured as the change's
# (2026-12-14, #2944: 113 changed paths where its first run had 11, and a PORT ratchet FAIL for raises it never made). A client now
# fetches main before it sends (refresh_sent_refs), the runner takes main only as a fast-forward, and merge_base takes the newest
# merge base of the ones they give: a stale main only makes it older (12-15, a88ff369e: "new fix raises add 530 lines").
MAIN_PIN_ENV = 'FROSTLINE_PR_CHECK_MAIN'
MAIN_PIN = None


def main_refs():
    return ([MAIN_PIN] if MAIN_PIN else []) + ['origin/main', 'main']


def again_env(env, **extra):
    """ENV for this script run again (the budget's scope, --wait's child): main() takes MAIN_PIN out of its own environment so
    no test reads it, and a re-run without it measured the change against the runner's own, older main: the supervisor sized
    the budget from the change (3G) and the child ran the whole Go gate in it (12-15, check2 OOM, 176 paths for 6)"""
    return dict(env, **({MAIN_PIN_ENV: MAIN_PIN} if MAIN_PIN else {}), **extra)


def pinned(env):
    """ENV for a ratchet that reads its own base (port_loc, cli_quality): merge_base(), the commit this change is measured
    against, so a ratchet never picks a base of its own from a ref that moved (a release line's FROSTLINE_CLI_QUALITY_BASE
    still comes first there)"""
    base = merge_base()
    return dict(env, **{MAIN_PIN_ENV: base}) if base else env


def merge_base(base=None):
    """HEAD's merge base with `base`, else the newest of its merge bases with the main this check was sent against (MAIN_PIN)
    and origin/main (main when neither has one); None when git cannot say. A commit already on main (the check-pool
    after a merge) is its own merge base, with nothing to diff: its first parent, the main it landed on, stands in, so the check
    covers what landed (the Go gate never ran after a merge: #2514 turned main red and only the canary saw it)."""
    def git(*args):
        r = subprocess.run(['git', '-C', str(REPO)] + list(args), capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else ''
    found = [mb for ref in ([base] if base else main_refs()[:-1]) if (mb := git('merge-base', 'HEAD', ref))]
    mb = found[0] if found else (None if base else git('merge-base', 'HEAD', 'main'))
    for later in found[1:]:
        if subprocess.run(['git', '-C', str(REPO), 'merge-base', '--is-ancestor', mb, later], capture_output=True).returncode == 0:
            mb = later
    if not mb:
        return None
    return (git('rev-parse', '--verify', '-q', 'HEAD^1') or mb) if not base and mb == git('rev-parse', 'HEAD') else mb


def on_main():
    """True when HEAD is a commit on the main this check was sent against (MAIN_PIN), origin/main or main: a post-merge
    check, which is one only as a release check (FROSTLINE_KIT_RELEASE=1: every suite and the whole Go gate). 2026-12-14: post-merge
    checks of main ran at scope=light, or as the Go gate alone, and were reported as fulls."""
    return any(subprocess.run(['git', '-C', str(REPO), 'merge-base', '--is-ancestor', 'HEAD', ref], capture_output=True).returncode == 0
               for ref in main_refs())


NOT_POST_MERGE = ' NOT a post-merge full: a commit on main checks as one only with FROSTLINE_KIT_RELEASE=1'


def scope_words(scope, full):
    """-> (the scope a verdict names, its words): release (a whole check with FROSTLINE_KIT_RELEASE), full, a named scope (light,
    go, ...) or partial (--lint, --suite: not a whole check); and NOT_POST_MERGE after it for a commit on main that is not a release check."""
    release = full and bool(os.environ.get('FROSTLINE_KIT_RELEASE'))
    word = 'release' if release else scope or ('full' if full else 'partial')
    return word, f' scope={word}' + ('' if release or not on_main() else NOT_POST_MERGE)


BUILD_ROUTE_ENV = 'FROSTLINE_PR_CHECK_BUILD_ROUTE'
BUILD_ROUTE_RUNNER_LINE = ('PR-CHECK FAIL build-route: no lab 3 build-stage receipt for this change\'s build-route files '
                           '(the box that sent this check said which, before it started)')


def build_route_refusal():
    """canon/ci/build_route.py's line for this change (a build-route change with no matching lab 3 receipt), or None. Read on the box
    that holds the pull request's clone, where origin can be read: a runner has no GitHub credentials."""
    module = REPO / 'canon/ci/build_route.py'
    if not module.is_file():
        return None
    spec = importlib.util.spec_from_file_location('frostline_build_route', module)
    route = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(route)
    return route.refusal(REPO, changed_paths(os.environ.get('FROSTLINE_CLI_QUALITY_BASE')))


def merge_warnings():
    """Warnings a full check ends with; they never change its verdict. Today one, from a module a public export leaves out:
    a change to verb routing, the installer or the release scripts whose pull request names no canary-lite PASS."""
    module = REPO / 'canon/valtools/release-driver/canary_lite_note.py'
    if not module.is_file():
        return []
    try:
        base, paths = merge_base(), changed_paths()
        if not base or not paths:
            return []
        spec = importlib.util.spec_from_file_location('frostline_canary_lite_note', module)
        note = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(note)
        return note.for_checkout(REPO, paths, base)
    except Exception as exc:   # a reminder that breaks says so; it does not take the check with it
        return [f'PR-CHECK WARNING canary-lite: the reminder itself failed: {exc!r}']


def new_core_warnings():
    """A release check (FROSTLINE_KIT_RELEASE) says when the core is not the last release's: the shared cache is made with the
    core's loader and host libraries, so after such an update every machine builds a new one. The last release is the newest
    v* tag below this commit."""
    if not os.environ.get('FROSTLINE_KIT_RELEASE'):
        return []

    def git(*args):
        return subprocess.run(['git', '-C', str(REPO), *args], capture_output=True, text=True, check=True).stdout

    try:
        tags = git('tag', '--merged', 'HEAD', '--no-contains', 'HEAD', '--list', 'v[0-9]*', '--sort=-v:refname').split()
        if not tags:
            return ['PR-CHECK WARNING core: no earlier release tag here, so the core was not compared with the last release']
        was = json.loads(git('show', f'{tags[0]}:canon/stack/core.json'))['core']['sha256']
        now = json.loads((REPO / 'canon/stack/core.json').read_text())['core']['sha256']
    except Exception as exc:   # as merge_warnings: a reminder that breaks says so
        return [f'PR-CHECK WARNING core: the core was not compared with the last release: {exc!r}']
    if was == now:
        return []
    return [f'PR-CHECK WARNING core: the core differs from {tags[0]} ({was[:10]}, now {now[:10]}). Unless its loader and host libraries '
            'are the same, every machine builds a new shared cache after this update: 4 to 6 minutes in which phones start '
            'slowly. The release notes must say so']


OPS_GIT_DIR_ENV = 'FROSTLINE_OPS_GIT_DIR'


def ops_git_dir():
    """The git directory of the ops worktree laid into this checkout (FROSTLINE_OPS_GIT_DIR, else this worktree's fl.opsGitDir, which
    canon/valtools/fl_wt sets), or None: a plain checkout, public or private."""
    d = os.environ.get(OPS_GIT_DIR_ENV)
    if not d:
        r = subprocess.run(['git', '-C', str(REPO), 'config', '--get', 'fl.opsGitDir'], capture_output=True, text=True)
        d = r.stdout.strip() if r.returncode == 0 else ''
    return Path(d) if d and Path(d).is_dir() else None


def ops_git(og, *args, env=None):
    r = subprocess.run(['git', '--git-dir', str(og), '--work-tree', str(REPO)] + list(args), capture_output=True, text=True,
                       env={k: v for k, v in (env or os.environ).items() if k not in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE')},
                       cwd=REPO)
    return r.stdout if r.returncode == 0 else None


def ops_merge_base(og):
    """The ops side's merge base with its origin/main (main when it has none), or None."""
    for ref in ('refs/remotes/origin/main', 'refs/heads/main'):
        mb = (ops_git(og, 'merge-base', 'HEAD', ref) or '').strip()
        if mb:
            return mb
    return None


def changed_paths(base=None):
    """Paths (relative to the repo) that differ from the merge base with origin/main (or main), plus untracked files. None when git
    cannot say."""
    def git(*args):
        r = subprocess.run(['git', '-C', str(REPO)] + list(args), capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None
    mb = merge_base(base)
    if not mb:
        return None
    diff, new = git('diff', '--name-only', '--no-renames', mb), git('ls-files', '--others', '--exclude-standard')
    if diff is None or new is None:
        return None
    og = ops_git_dir()
    if og:   # an overlay checkout: what the ops side changed since its own merge base counts too (its new files once `git ops add`ed)
        omb = ops_merge_base(og)
        odiff = ops_git(og, 'diff', '--name-only', '--no-renames', omb) if omb else None
        if odiff is None:
            return None
        diff += '\n' + odiff
    return sorted({p for p in (diff + '\n' + new).splitlines() if p})


# The Go Code Mode surface is generated from these and checked against the Python modules that still render it; the front
# also carries the agent skill.
GO_CODE_MODE_INPUTS = ('canon/stack/tools/verbs.json', 'canon/stack/tools/fl.js', 'canon/stack/tools/fl.d.ts',
                       'canon/stack/tools/prelude.js', 'canon/stack/tools/frostline_code_mode.py',
                       'canon/docs/agent/SKILL.md', 'canon/stack/tools/removed_verbs.json')
# Python a Go test runs as its oracle and no other input brings in: the redact floor (parity/redact_floor_test.go) runs scrub_bytes,
# so a change to its shapes is a change to what Go must hide (#2514 changed them and only the canary's full gate saw it).
GO_ORACLE_INPUTS = ('canon/stack/tools/frostline_scrub.py',)


# What a pinned binary is built from (canon/stack/kit/go-pins.sh and the four build.sh it runs).
GO_PIN_INPUTS = ('canon/go/', 'canon/stack/tools/resident-worker/', 'canon/stack/tools/goru-worker/')
GO_PIN_SCRIPT = 'canon/stack/kit/go-pins.sh'
# What the Code Mode jail's own Go suite (goru-worker/*_test.go, built by its build.sh) depends on besides the worker itself:
# the broker the worker talks to and the front that admits a run.
GORU_TOOLS = 'canon/stack/tools/'
GORU_BROKER = ('canon/go/codemode/run/', 'canon/go/cli/coderun/')
# the scripts of a flow run in the same worker; flow_script_linux_test.go runs their Python tests with it
GORU_FLOWS = ('canon/stack/tools/frostline_flow_script.py', 'canon/stack/tools/tests/flow_script_worker.py')


def goru_input(path):
    """True for a path that can change what the jail's Go suite proves: the worker, the prelude, the broker, the run front, a flow's scripts."""
    if path.startswith(GORU_BROKER) or path in GORU_FLOWS:
        return True
    return path.startswith(GORU_TOOLS + 'goru-worker/') or path == GORU_TOOLS + 'prelude.js'


GORU_WORKER = 'canon/stack/tools/goru-worker/'
RESIDENT_WORKER = 'canon/stack/tools/resident-worker/'


def load_go_lint_modules(path=SUITES_FILE):
    """check.py's LINT_MODULES as folders: suites.json's go_lint_modules, public section first, then private (check.py fails on a
    listed module that is missing)."""
    d = suite_sections(path)
    # a module beside canon/ (review/statediff) is listed as ../review/statediff: its folder is the normalised path
    return tuple(os.path.normpath(f'canon/{m}') + '/' for m in (*d['public'].get('go_lint_modules', ()),
                                                               *d.get('private', {}).get('go_lint_modules', ())))


# check.py's LINT_MODULES as folders, and what changes how every one of them is linted (the nilaway pin among it).
GO_LINT_MODULES = load_go_lint_modules()
# Go modules of their own that the gate only lints (the workers are GO_PIN_INPUTS). Their tests run in the Python suites
# (canon/ci/unrun_tests.json), so a change to them alone runs `check.py modules`.
GO_LINT_ONLY = tuple(m for m in GO_LINT_MODULES if m not in (RESIDENT_WORKER, GORU_WORKER))
# suites.json lists the modules (go_lint_modules), so a module it adds is linted in the same PR
GO_LINT_CONFIG = ('canon/go/.golangci.yml', 'canon/go/tools/check.py', 'canon/go/tools/go.mod', 'canon/go/tools/go.sum', 'canon/ci/suites.json',
                  'canon/ci/suites.ops.json')


def go_lint_modules(paths, goru):
    """FROSTLINE_GO_LINT_MODULES: the modules beside canon/go whose lint this diff needs, as check.py names them. All of them for a
    release or an unknown diff (paths None); goru-worker only when the jail's suite runs (goru), since linting it builds goru from
    the network; each other one when its own files or the shared lint config changed."""
    config = paths is None or any(path in GO_LINT_CONFIG for path in paths)
    return ' '.join(os.path.relpath(folder, 'canon') for folder in GO_LINT_MODULES
                    if (goru if folder == GORU_WORKER else config or any(path.startswith(folder) for path in paths)))


# A check of a change runs the race run on the packages it changed and every package that imports them, at any depth (check.py
# adds those), when every change under canon/go is ordinary Go source; else, and for a release and the post-merge check, on all of
# them. MEASURED 2026-12-13 over the last 60 commits that touched canon/go: they needed a mean 61% of the race run's package seconds
# (24 needed all), ~600 of its ~1550 CPU-s saved on a typical lane's Go change. A post-merge race red that the selection let through
# goes in inbox/canary/ESCAPES.md with the set it chose (root, 2026-12-14).
GO_RACE_DIRS = 'FROSTLINE_GO_RACE_DIRS'
GO_RACE_WHY = 'FROSTLINE_GO_RACE_WHY'
# What a //go:build line may name and leave the file in the race run's own build (linux/arm64, no tags): systems and architectures.
GO_BUILD_WORDS = frozenset('linux darwin windows freebsd openbsd netbsd android ios unix amd64 arm64 arm 386 riscv64 wasm js '
                           'wasip1 cgo'.split())


def go_race_dirs(paths, repo=None):
    """-> (FROSTLINE_GO_RACE_DIRS, why). DIRS: '' for every package, else the changed package folders under canon/go (`DIR`, or
    `DIR:tests` when only its _test.go files changed, which nothing imports), and `outside` when a file outside canon/go other
    than Markdown changed: Go tests read the kit's files and run its Python as their oracle, so check.py adds the packages whose
    tests reach outside canon/go or start python3. All of them when a change under canon/go is not plain Go source (testdata,
    embedded files, go.mod/go.sum, vendor/, the gate's own tools), a Go file is removed, has a //go:build tag beyond a system or
    an architecture, or is generated, a test helper package changed, or another input of the gate did."""
    if paths is None:
        return '', 'a release, the post-merge check, or a diff git cannot name'
    dirs, outside = {}, False
    for path in paths:
        if path.startswith('canon/go/'):
            rel = path.removeprefix('canon/go/')
            if not rel.endswith('.go') or rel.startswith(('vendor/', 'tools/')) or '/testdata/' in '/' + rel:
                return '', f'{path} is not Go source of a package'
            folder = rel.rsplit('/', 1)[0] if '/' in rel else '.'
            name = folder.rsplit('/', 1)[-1]
            if folder.startswith('test/') or name == 'fake' or (name.endswith('test') and name != 'archtest'):
                return '', f'{path} is in a test helper package'
            try:
                head = (Path(repo or REPO) / path).read_text(errors='replace')[:4096]
            except OSError:
                return '', f'{path} was removed'
            if re.search(r'^// Code generated .* DO NOT EDIT\.$', head, re.M):
                return '', f'{path} is generated'
            for tag in re.findall(r'^//go:build (.*)$', head, re.M):
                words = set(re.findall(r'[A-Za-z0-9_.]+', tag)) - GO_BUILD_WORDS
                if words:
                    return '', f'{path} builds only with tag {", ".join(sorted(words))}'
            dirs[folder] = dirs.get(folder, True) and rel.endswith('_test.go')
        elif (path.startswith(GO_PIN_INPUTS) or path in ('canon/ci/pr_check.py', GO_PIN_SCRIPT) + GO_CODE_MODE_INPUTS + GO_ORACLE_INPUTS
              or goru_input(path)):
            return '', f'{path} is an input of the whole Go gate'
        elif not path.endswith('.md'):
            outside = True
    if not dirs:
        return '', 'no Go package changed'
    words = [f'{d}:tests' if tests_only else d for d, tests_only in sorted(dirs.items())] + (['outside'] if outside else [])
    return ' '.join(words), 'changed+importers'


def go_plan(env, *, do_lint, do_tests, part=None):
    """(argv, env) for the Go gate, or None when this diff needs none (PART: of the Go parts of PARTS, that one's share of it alone). It always runs for a release
    (FROSTLINE_KIT_RELEASE) and when git cannot say what changed; go-pins, inside it, runs then too and whenever an input
    of a pinned binary changed. A diff that touches no Go but GO_LINT_ONLY lints those modules alone."""
    root = REPO / 'canon/go'
    release = bool(env.get('FROSTLINE_KIT_RELEASE'))
    paths = None if release else changed_paths(os.environ.get('FROSTLINE_CLI_QUALITY_BASE'))   # what fast_check and the scope compare
    if not root.is_dir():
        return None
    mode = 'all' if do_lint and do_tests else 'lint' if do_lint else 'tests'
    if paths is not None and not any(path.startswith(GO_PIN_INPUTS)
            or path in ('canon/ci/pr_check.py', GO_PIN_SCRIPT) + GO_CODE_MODE_INPUTS + GO_ORACLE_INPUTS or goru_input(path)
            for path in paths):
        if not (do_lint and any(path.startswith(GO_LINT_ONLY) or path in GO_LINT_CONFIG for path in paths)):
            return None
        mode = 'modules'
    share = {}
    if part:
        kind, k, n = PARTS[part]
        # (the lint part leaves nilaway over canon/go to go-rest: check.py `golangci`)
        mode = kind.removeprefix('go-') if kind != 'lint' else mode if mode == 'modules' else 'golangci'
        share = {'FROSTLINE_GO_RACE_SHARD': f'{k}/{n}'} if kind == 'go-race' else {}
    pins = paths is None or any(path.startswith(GO_PIN_INPUTS) or path == GO_PIN_SCRIPT for path in paths)
    goru = paths is None or any(goru_input(path) for path in paths)   # a release and an unknown diff run the jail's suite too
    return [sys.executable, str(root / 'tools/check.py'), mode], dict(
        env, FROSTLINE_GO_PINS='1' if pins else '0', FROSTLINE_GORU_TESTS='1' if goru else '0',
        FROSTLINE_GO_LINT_MODULES=go_lint_modules(paths, goru), **dict(zip((GO_RACE_DIRS, GO_RACE_WHY), go_race_dirs(paths))),
        **go_test_processes(env, bool(part) and PARTS[part][0] == 'go-race'), **share)


# How many packages, and tests in each, the Go gate's race run takes at once when nothing fixes it: the CPUs shared out among the checks
# holding a slot on this box, at least GO_TEST_P_MIN, at most half the CPUs (check.py's own default when run alone). go's default
# (-p and -parallel both = CPUs, all under -race) starved the gate's own timing tests whenever other checks shared the box.
# MEASURED 2026-12-10 on check-runner (8 CPUs), the race step alone beside 3 other checks whose gates ran at go's default (load 20-38):
# go's default 907 and 827 s, 3 to 5 timing tests failed and a package hit go test's 10 minute timeout each time; -p=4 802 and 1137 s,
# 1 to 3 failed; -p=2 1513 s with none, then 1770 s with 3. While the other gates run unbounded, no setting of one gate stops it: the
# box is what starves, so every check takes its share (4 checks on 8 CPUs: 2 each, about the CPUs in race processes, not 32).
GO_TEST_P_MIN = 2
# A race part (PARTS) has GitHub's machine of 4 CPUs to itself, where two at a time used half of them. MEASURED 2026-12-23, the longest
# of the five parts, three runs each: two at a time 275, 283 and 292 s, three 183, 214 and 231 s, four 187, 217 and 245 s.
RACE_PART_P = 3


def go_test_processes(env, race_part=False):
    """-> {'FROSTLINE_GO_TEST_P': N} for the Go gate's race run (check.py: -p=N, TESTS_AT_ONCE tests in all). FROSTLINE_GO_TEST_P=N or
    FROSTLINE_PR_CHECK_WORKERS=N fixes it; otherwise the CPUs over the checks holding a slot now, from GO_TEST_P_MIN to half the CPUs
    (at least RACE_PART_P for a race part with no other check beside it)."""
    asked = env.get('FROSTLINE_GO_TEST_P', '')
    if asked.isdigit() and int(asked) > 0:
        return {'FROSTLINE_GO_TEST_P': asked}
    cpus, checks = cpu_count(), max(1, active_checks())
    least = max(GO_TEST_P_MIN, min(cpus, RACE_PART_P)) if race_part and checks == 1 else GO_TEST_P_MIN
    n = fixed_workers(env) or max(least, min(cpus // 2, cpus // checks))
    return {'FROSTLINE_GO_TEST_P': str(n)}


CANARY_LAB_FREE = REPO / 'canon/ci/canary_lab_free.py'


def start_canary_lab_free(env, scratch):
    """The canary's lab-free stages (canary_lab_free.py: kind and inputs) on this tree, started beside the suites when a change can
    alter them (always on a release check): (process, log) or None. MEASURED 2026-12-13: 17 s, most of it the lab core's Go build."""
    if not CANARY_LAB_FREE.is_file():
        return None
    if not env.get('FROSTLINE_KIT_RELEASE'):
        sys.path.insert(0, str(CANARY_LAB_FREE.parent))
        try:
            import canary_lab_free
        finally:
            sys.path.pop(0)
        if not canary_lab_free.wanted(changed_paths(os.environ.get('FROSTLINE_CLI_QUALITY_BASE'))):
            return None
    log = Path(scratch) / 'canary-lab-free.log'
    out = log.open('w')
    try:
        gate = go_tools()   # inputs.sh builds the lab core with `go`: the Go gate's pinned toolchain (a runner has no other)
        path = str(gate.toolchain(gate.cache_dir(env))) + os.pathsep + env.get('PATH', '')
        # -u so its log is line-flushed as it goes: finish_canary_lab_free (or a teardown kill) reads a result, not an empty buffer
        p = subprocess.Popen([sys.executable, '-B', '-u', str(CANARY_LAB_FREE)], cwd=REPO, env=dict(env, TMPDIR=str(scratch), PATH=path),
                             stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    finally:
        out.close()
    # SIDE, not LIVE: the canary outlives the suites, so the pool's normal-finish kill_live() must leave it for finish_canary_lab_free
    with SIDE_LOCK:
        SIDE.add(p)
    return p, log


CANARY_LAB_FREE_WAIT_S = 900   # the lab-free stages are ~17 s; a deadline this long only bounds a wedged canary so finish never hangs


def finish_canary_lab_free(started):
    """Wait (with a deadline) for start_canary_lab_free's process and say its lines: 0, or 1 when a stage failed or did not finish."""
    if not started:
        return 0
    p, log = started
    timed_out = False
    try:
        try:
            rc = p.wait(CANARY_LAB_FREE_WAIT_S)
        except subprocess.TimeoutExpired:
            kill_group(p)
            rc = p.wait()
            timed_out = True
    except BaseException:    # a SIGTERM's SystemExit (or Ctrl-C) here must not leave the canary before SIDE.discard drops it
        kill_group(p)
        raise
    finally:
        with SIDE_LOCK:
            SIDE.discard(p)
    text = log.read_text(errors='replace').strip()
    for line in text.splitlines()[-12:]:
        say(line)
    if timed_out:
        say('PR-CHECK canary lab-free stages FAIL: no result after %d s (same command: python3 canon/ci/canary_lab_free.py)'
            % CANARY_LAB_FREE_WAIT_S)
        return 1
    if rc:
        say('PR-CHECK canary lab-free stages FAIL: the canary would stop at the stage above before any lab work '
            '(same command: python3 canon/ci/canary_lab_free.py)')
        return 1
    return 0


def go_verdict(returncode, started):
    say('PR-CHECK Go ' + ('PASS' if returncode == 0 else 'FAIL') + f' {time.monotonic() - started:.0f}s')
    return int(returncode != 0)


def go_check(env, *, do_lint, do_tests, part=None, ran=None):
    """The Go gate, or PART's share of it; RAN: the file its race run writes what it ran to (check.py RACE_RAN)."""
    plan = go_plan(env, do_lint=do_lint, do_tests=do_tests, part=part)
    if plan is None:
        if part and not do_lint:   # (the lint part has more to do than Go)
            say(f'PR-CHECK part {part}: nothing to do: no input of the Go gate changed')
        return 0
    started = time.monotonic()
    more = {'FROSTLINE_GO_RACE_RAN': str(ran)} if ran else {}
    return go_verdict(subprocess.run(plan[0], env=dict(plan[1], **GATE_LANES, **more)).returncode, started)


# ---- the Go gate beside the Python suites ----------------------------------------------------------------------------------
# MEASURED 2026-12-03 on arm64, memory the kernel cannot reclaim: nilaway 3.3 GiB, the go test -race binaries 3.2 GiB, golangci-lint
# 3.3 GiB, the Python suites about 1.5 GiB. With the gate's two lanes at once beside the suites a check peaked at 7.07 GiB and was
# killed under 7G with no verdict. So pr_check always runs the lanes one after the other (GATE_LANES), beside the suites or not.
# In turn, the race binaries alone reached 4.1 GiB on 16 CPUs, so a full check with the gate never asks for less than GATE_MEM_MAX.
# Figures: canon/valtools/release-driver/budget/OVERLAP.md.
GATE_LANES = {'FROSTLINE_GO_GATE_PARALLEL': '0'}
GATE_MEM_MAX = '5500M'
# A part that runs suites (PARTS) has a machine of its own, GitHub's with 16 GB. MEASURED 2026-12-23: under MEM_MAX, which five checks
# share a box by, memory held python-1's jobs back for 130, 184 and 189 s in three runs while CPUs were free.
PART_MEM_MAX = '6G'
# go-rest has such a machine too, and runs nilaway. MEASURED 2026-12-23: nilaway takes 5.3 GB (2.0 when GOMEMLIMIT was set for it in check.py),
# and go-rest held 5.0 GB that the kernel cannot reclaim under GATE_MEM_MAX.
REST_MEM_MAX = '8G'
OVERLAP_MEM_MAX = '7G'
OVERLAP_SCRATCH_MAX = '2G'               # the lanes' Go work folders live at once: 825 MB measured, too near SCRATCH_MAX
OVERLAP_NEEDS = int(6.0 * 2**30)         # headroom inside this check's own cgroup before it overlaps
OVERLAP_HOST_FREE = int(14 * 2**30)      # MemAvailable on the box before a check asks for the larger budget


def go_tools():
    """canon/go/tools/check.py as a module (its memory_headroom is the gate's own measure)."""
    spec = importlib.util.spec_from_file_location('frostline_go_check', REPO / 'canon/go/tools/check.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def budget_default(argv, env):
    """The MemoryMax this check asks for when FROSTLINE_PR_CHECK_MEM_MAX does not say: PART_MEM_MAX for a part that runs suites; else
    MEM_MAX without the Go gate; REST_MEM_MAX for go-rest; OVERLAP_MEM_MAX for a full check on a runner that has the memory free; GATE_MEM_MAX for any other full
    check with it."""
    if PARTS.get(asked_part(argv), ('',))[0] in SUITE_PARTS:
        return PART_MEM_MAX
    full = asked_part(argv).startswith('go') or not any(
        a.split('=', 1)[0] in ('--lint', '--tests', '--suite', '--only', '--changed', '--affected', '--record-impact', '--part') for a in argv)
    plan = go_plan(env, do_lint=True, do_tests=True) if full and (REPO / 'canon/go/tools/check.py').is_file() else None
    if plan is None or plan[0][-1] == 'modules':   # the side modules' lint peaks near 0.4 GiB, nilaway at 0.85 GiB (labctl, 12-08)
        return MEM_MAX
    if asked_part(argv) == 'go-rest':
        return REST_MEM_MAX
    if not env.get('FROSTLINE_PR_CHECK_ON_RUNNER'):
        return GATE_MEM_MAX
    try:
        free = int(re.search(r'^MemAvailable:\s+(\d+) kB', Path('/proc/meminfo').read_text(), re.M).group(1)) * 1024
    except (OSError, AttributeError):
        return GATE_MEM_MAX
    return OVERLAP_MEM_MAX if free >= OVERLAP_HOST_FREE else GATE_MEM_MAX


def scratch_default(mem_default):
    """The scratch cap that goes with budget_default's answer: a check with the Go gate gets the larger one, in turn with the
    suites too (go-pins alone passed 1 GB, 2026-12-03)."""
    return OVERLAP_SCRATCH_MAX if mem_default in (OVERLAP_MEM_MAX, GATE_MEM_MAX, REST_MEM_MAX) else SCRATCH_MAX


def overlap_room(headroom):
    """May the gate run beside the suites: enough memory left in this one's budget. Not the CPUs: MEASURED 2026-12-13 on check-runner2
    (16 CPUs, 3 checks), a gate that waited for the CPUs ran before the suites and the check took their sum (369 + 400 s, 518 + 460 s);
    the pool's share (worker_allowance, GO_BESIDE) already divides the CPUs among the checks and between the gate and the suites."""
    return headroom is not None and headroom >= OVERLAP_NEEDS


GO_BESIDE = threading.Event()   # set while a Go gate runs beside the suites: the pool then takes a smaller share of the CPUs


class GoBeside:
    """The Go gate in a process group of its own while the suites run. Its lines are printed through say(), so they never
    cut one of the check's own lines."""
    def __init__(self, argv, env):
        self.started = time.monotonic()
        self.p = subprocess.Popen(argv, env=dict(env, **GATE_LANES, PYTHONUNBUFFERED='1'),
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace',
                                  start_new_session=True)
        self.rc = None
        GO_BESIDE.set()
        self.thread = threading.Thread(target=self._pump, daemon=True)
        self.thread.start()

    def _pump(self):
        for line in self.p.stdout:
            with _say_lock:
                say(line.rstrip('\n'))
        rc = self.p.wait()
        GO_BESIDE.clear()
        with _say_lock:
            self.rc = go_verdict(rc, self.started)

    def wait(self):
        while self.thread.is_alive():
            self.thread.join(0.5)
        return 1 if self.rc is None else self.rc

    def stop(self):
        """Nothing the gate started outlives the check."""
        if self.p.poll() is None:
            kill_group(self.p)
        self.thread.join(10)
        GO_BESIDE.clear()


def affected_tests(changed, suites):
    """{suite: [test file stems]}: the test files that changed, and those that name (as a whole word) a changed file's stem or the stem
    of a non-test Python file that does, to a fixed point. A test file is named by its stem in --only, so an unreadable or unknown
    change selects nothing it cannot name: a change outside every suite's folders and no module's name selects no test."""
    stems = {Path(p).stem for p in changed}
    sources = {}                                      # stem -> text of the non-test Python files next to the suites' tests
    for s in suites:
        for f in (REPO / s).glob('*.py'):
            sources[f.stem] = f.read_text(errors='replace')
    grew = True
    while grew:
        grew = False
        for stem, text in sources.items():
            if stem not in stems and any(re.search(r'\b%s\b' % re.escape(c), text) for c in stems if c != stem):
                stems.add(stem)
                grew = True
    out = {}
    for s in suites:
        tests_dir = suite_tests_dir(s)
        picked = []
        for f in sorted(tests_dir.glob('test_*.py')):
            text = f.read_text(errors='replace')
            if f.stem in stems or any(re.search(r'\b%s\b' % re.escape(c), text) for c in stems if len(c) > 2):
                picked.append(f.stem)
        if picked:
            out[s] = picked
    return out



# ---- what a full check runs, by what the change touches (the lanes' gate table) --------------------------------------------
# A path that cannot change what a box runs: docs, tests, CI and release tooling, the lab tools. The same rule as labctl's
# notShipped (canon/valtools/labctl/branch.go), which keeps such a path out of a candidate kit.
ROOT_METADATA = ('.gitignore', 'THIRD-PARTY-NOTICES', 'COPYING', 'LICENSE', 'pyproject.toml', 'uv.lock')
LIGHT_TREES = ('canon/go/tools/', 'canon/go/test/', 'runtime/indium-metal/lab/', 'canon/valtools/', 'canon/proofs/', 'canon/ci/',
               'canon/docs/', '.github/', 'review/')   # review/: the product layer on top of the kit (review/README.md)
# What a test or module names when it builds or runs Go: the Go tree, the core and the workers built from it, the Go gate.
GO_REACH = re.compile(r'canon/go\b|frostline[-_]core|frostline[-_]resident|corecall|goru|\bgo (?:build|run|test|vet)\b|GOTOOLCHAIN|go_gate')


def light_path(path: str) -> bool:
    base = path.rsplit('/', 1)[-1]
    return (path in ROOT_METADATA or path.endswith('.md') or path == 'canon/go/vendor.sh' or path.startswith(LIGHT_TREES)
            or '/tests/' in path or '/testdata/' in path or base.startswith('test_') or base.endswith('_test.go'))


def suite_of(path: str, suites: list[str]) -> str | None:
    """The suite whose folder holds path (the deepest), or None."""
    inside = [s for s in suites if path.startswith(s + '/')]
    return max(inside, key=len) if inside else None


def go_suites(suites: list[str]) -> list[str]:
    """The suites whose test files or modules build or run Go, or name what does (GO_REACH)."""
    def reaches(s: str) -> bool:
        files = {*suite_tests_dir(s).glob('test_*.py'), *(REPO / s).glob('*.py')}
        return any(GO_REACH.search(f.read_text(errors='replace')) for f in files)
    return [s for s in suites if reaches(s)]


# The public docs' own check (canon/ci/docs_check.py: commands and flags the CLI has, published links, dated MEASURED figures). A
# change to any Markdown file, or to what the export publishes, runs it in the fast and the full check: by file name alone a doc
# names no test, and docs are exactly what it reads.
DOCS_CHECK = ('canon/ci', 'test_docs_check')
DOCS_CHECK_INPUTS = ('canon/ci/export/WHITELIST', 'canon/ci/docs_check.py', 'canon/stack/kit/alpha_doc_check.py')


# A test file in a folder that no suite names runs nowhere (2026-12-21 to 23: 99 files of runtime/, review/ and canon/stack/runtimes), and a
# change that only adds one touches no suite: this test file says so, for every change to a test.
FOLDERS_CHECK = ('canon/ci', 'test_suites_file')
TEST_FILE = re.compile(r'(?:^|/)(?:test_[^/]+\.py|[^/]+_test\.(?:py|go|sh|c|cpp)|[^/]+\.test\.[cm]?[jt]sx?)$')


def docs_check_due(paths) -> bool:
    return any(p.endswith('.md') or p in DOCS_CHECK_INPUTS for p in paths)


def check_scope(paths: list[str] | None, suites: list[str]) -> tuple[str, dict[str, list[str] | None] | None, str]:
    """-> (name, {suite: stems or None for the whole suite}, why), or ('full', None, why) when every suite runs.
    light: every path is light_path. The suites that hold a changed file other than a doc run whole, and in the others the test
    files that name a changed file: a Python module as affected_tests does, any other file by its file name. go: the rest is Go (GO_PIN_INPUTS), so the suites that reach Go run whole besides. The Go gate
    decides for itself (go_plan), and lint always runs."""
    if paths is None:
        return 'full', None, 'git cannot say what changed'
    heavy = [p for p in paths if not light_path(p)]
    go = [p for p in heavy if p.startswith(GO_PIN_INPUTS)]
    if len(go) < len(heavy):
        return 'full', None, f'{len(heavy) - len(go)} changed paths can change what a box runs (first: {sorted(set(heavy) - set(go))[0]})'
    picked = {s: None for p in paths if light_path(p) for s in [suite_of(p, suites)] if s and not p.endswith('.md')}
    if TEST_TOOLS in paths and (tools := test_tools()) is not None:   # a tool a suite is given may no longer come: run them
        picked.update({s: None for s in tools.TOOLED_SUITES if s in suites})
    if go:
        picked.update({s: None for s in go_suites(suites)})
    rest = [s for s in suites if s not in picked]
    for s, stems in affected_tests([p for p in paths if p.endswith('.py')], rest).items():
        picked[s] = stems
    # any other file by its whole file name, not its stem: README or branch would name half the tests, and through them the rest
    names = {p.rsplit('/', 1)[-1] for p in paths if not p.endswith('.py')}
    for s in rest if names else ():
        named = [f.stem for f in sorted(suite_tests_dir(s).glob('test_*.py')) if any(n in f.read_text(errors='replace') for n in names)]
        if named:
            picked[s] = sorted({*(picked.get(s) or []), *named})
    for (suite, name), due in ((DOCS_CHECK, docs_check_due(paths)), (FOLDERS_CHECK, any(map(TEST_FILE.search, paths)))):
        if due and suite in suites and picked.get(suite, []) is not None:
            picked[suite] = sorted({*(picked.get(suite) or []), name})
    why = (f'{len(go)} Go paths and {len(paths) - len(go)} docs, tests, CI or tool paths' if go else
           f'all {len(paths)} changed paths are docs, tests, CI or tools outside the kit')
    return ('go' if go else 'light'), picked, why


FAST_SECONDS = 15
FAST_WORKERS = 4
# golangci-lint over the packages the changed Go files belong to, after the fast tests and outside their FAST_SECONDS: the Go gate's
# lint is not in the fast check otherwise, and a tests-only Go change merges on it (#2687 put a global the linter refuses on main,
# 2026-12-11). MEASURED: 18 s for two packages with a warm cache on a loaded box.
FAST_GO_LINT_SECONDS = 300
# The files written from the command catalog, and what writes them (canon/docs/agent/ADDING-A-VERB.md). A help text changed in verbs.json
# alone passed the fast check and failed in the Go gate ten minutes later (MEASURED 2026-12-23). What it asks costs 0.2 s, and 1.3 s after
# the Go catalog was written again (4 CPUs, warm build cache).
CATALOG = 'canon/stack/tools/verbs.json'
CATALOG_FILES = (CATALOG, 'canon/stack/tools/core-dispatch.json', 'canon/stack/tools/fl.d.ts', 'canon/go/schema/catalog_gen.go',
                 'canon/go/schema/codemode_gen.go', 'docs/reference/cli.md', 'docs/reference/agent-api.md')
# -count=1: Go keeps a passed test's answer and does not see that a file outside canon/go changed since, so a forgotten page passed
CATALOG_PAGES = ['go', 'test', '-count=1', './codemode', './cli/frontdocs', '-run', 'TypesFile|CheckTypes|ReferenceFile']
CATALOG_FIX = ('python3 canon/stack/tools/generate_cli_reference.py && cd canon/go && go run ./cmd/schemagen && '
               "go test ./codemode ./cli/frontdocs -run 'TypesFile|CheckTypes|ReferenceFile' -update")
FAST_RATCHETS = {
    'canon/stack/tools': 'test_cli_entrypoint_ratchet',
    'canon/ci': 'test_compatibility_policy',
}


def fast_selection(changed, suites):
    """-> (the test files a change names directly: the ratchets, changed tests and test_<stem>* files, {changed stem: the test files
    that import it}). A test file that imports several changed stems is under each of them."""
    direct, imported = {}, {}
    for job, via in _fast_candidates(changed, suites):
        if via is None:
            direct[job] = None
        else:
            for stem in via:
                imported.setdefault(stem, []).append(job)
    return list(direct), imported


def _fast_candidates(changed, suites):
    """(suite, name), None for a direct pick or the changed stems it imports."""
    stems = {Path(path).stem for path in changed}
    mentioned = re.compile(r'\b(?:' + '|'.join(map(re.escape, sorted(stems))) + r')\b') if stems else None
    for suite in suites:
        tests_dir = suite_tests_dir(suite)
        ratchet = FAST_RATCHETS.get(suite)
        for path in sorted(tests_dir.glob('test_*.py')):
            name = path.stem
            source = path.read_bytes()
            text = source.decode(errors='replace')
            if not re.search(r'\bTestCase\b|\bunittest\.main\(', text):
                continue
            if (name == ratchet or path.relative_to(REPO).as_posix() in changed
                    or any(name.startswith('test_' + stem) for stem in stems)
                    or ((suite, name) == DOCS_CHECK and docs_check_due(changed))):
                yield (suite, name), None
            elif mentioned:
                if not mentioned.search(text):
                    continue
                try:
                    tree = ast.parse(source, filename=str(path))
                except SyntaxError:
                    continue  # changed files have already been compiled
                imports = set()
                for node in ast.walk(tree):
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        imports.update(alias.name.rsplit('.', 1)[-1] for alias in node.names)
                    if isinstance(node, ast.ImportFrom) and node.module:
                        imports.add(node.module.rsplit('.', 1)[-1])
                if stems & imports:
                    yield (suite, name), sorted(stems & imports)


def fast_scope(changed, suites, durations, room):
    """-> (the test files the fast check runs, {stem: (its importers left to the full check, their recorded seconds)}).
    The direct picks always run. Then the importers of each changed module, the cheapest module first, while the recorded seconds of
    all that runs fit room; the importers of every other module are named and left to the full check
    (frostline_core alone is imported by over 100 test files, about 375 s, and its fast check ran out of time on every change).
    A suite with a part of its own (OWN_PART) is left to that part: nothing here builds the tools its tests need."""
    def seconds(jobs):
        return sum(durations.get(suite, {}).get(name, 1) for suite, name in jobs)

    direct, imported = fast_selection(changed, [s for s in suites if s not in OWN_PART.values()])
    taken, left = list(direct), {}
    room -= seconds(taken)
    for stem, jobs in sorted(imported.items(), key=lambda item: (seconds(item[1]), item[0])):
        extra = [job for job in jobs if job not in taken]
        cost = seconds(extra)
        if cost > room:
            left[stem] = (extra, cost)
            continue
        taken += extra
        room -= cost
    return taken, left


def fast_left(left, changed):
    """What a partial fast check left to the full check. The importers of a changed CI or tool module (one
    light_path names) are listed by name: RULES row 1 lands such a change on the fast check plus focused tests, and these are them."""
    jobs = {job for extra, _ in left.values() for job in extra}
    seconds = sum(s for _, s in left.values())
    stems = ', '.join(f'{stem} {len(extra)} ({s:.0f} s)' for stem, (extra, s) in sorted(left.items()))
    line = f'left {len(jobs)} importers ({seconds:.0f} s) to the full check: {stems}'
    tools = {Path(p).stem for p in changed if light_path(p)}
    focused = sorted({f'{suite}/{name}' for stem, (extra, _) in left.items() if stem in tools for suite, name in extra})
    if focused:
        line += '; run these focused: ' + ' '.join(focused)
    return line


def gofmt_check(paths, deadline):
    """`gofmt -l` over the changed Go files, with the Go gate's pinned toolchain: a formatting slip fails in the fast pre-check,
    before any queue, instead of reaching main (one did through #2028). 1 names the files, 2 when gofmt cannot run."""
    try:
        tools = go_tools()
        gofmt = tools.toolchain(tools.cache_dir(os.environ)) / 'gofmt'
        result = subprocess.run([str(gofmt), '-l', '--', *paths], cwd=REPO, capture_output=True, text=True,
                                timeout=max(0.1, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        say(f'PR-CHECK CANNOT RUN: fast gofmt exceeded the {FAST_SECONDS}s budget')
        return 2
    except (OSError, ValueError, KeyError) as e:
        say(f"PR-CHECK CANNOT RUN: fast gofmt needs the Go gate's pinned toolchain: {e}")
        return 2
    unformatted = result.stdout.split()
    if result.returncode or unformatted:
        say('PR-CHECK FAIL fast gofmt: ' + (' '.join(unformatted) or result.stderr.strip()[:2000]))
        if unformatted:
            say('  fix: gofmt -w ' + ' '.join(unformatted))
        return 1
    return 0


def fast_go_lint(go_files):
    """canon/go/tools/check.py packages over the changed Go files: 0, 1 when the linter refuses one, 2 when it cannot run."""
    try:
        result = subprocess.run([sys.executable, str(REPO / 'canon/go/tools/check.py'), 'packages', *go_files], cwd=REPO,
                                capture_output=True, text=True, timeout=FAST_GO_LINT_SECONDS)
    except subprocess.TimeoutExpired:
        say(f'PR-CHECK CANNOT RUN: fast golangci-lint exceeded its {FAST_GO_LINT_SECONDS}s budget')
        return 2
    except OSError as e:
        say(f'PR-CHECK CANNOT RUN: fast golangci-lint: {e}')
        return 2
    if result.returncode:
        say('PR-CHECK FAIL fast golangci-lint')
        print(result.stdout + result.stderr, end='', flush=True)
        return 1
    return 0


def fast_catalog(paths):
    """Are the files written from the command catalog current? 0, 1 with the commands that write them, 2 when it cannot be asked."""
    if not {*CATALOG_FILES, *GO_CODE_MODE_INPUTS} & set(paths) or not (REPO / CATALOG).is_file():
        return 0
    try:
        tools = go_tools()
        env = tools.go_env(tools.toolchain(tools.cache_dir(os.environ)))
        for argv, cwd in (([sys.executable, '-B', 'generate_cli_reference.py', '--check'], 'canon/stack/tools'),
                          (['go', 'run', './cmd/schemagen', '-check'], 'canon/go'), (CATALOG_PAGES, 'canon/go')):
            asked = subprocess.run([shutil.which(argv[0], path=env['PATH']) or argv[0], *argv[1:]], cwd=REPO / cwd, env=env,
                                   capture_output=True, text=True, timeout=FAST_GO_LINT_SECONDS)
            if asked.returncode:
                lines = [line.strip() for line in (asked.stdout + asked.stderr).splitlines()]
                if old := [line for line in lines if re.search(r'is stale|\(\) differs from', line)]:
                    say(f'PR-CHECK FAIL fast catalog: a generated file is not current: {old[0]}')
                    say(f'  fix: {CATALOG_FIX}')
                elif broken := [line for line in lines if re.search(r'\.go:\d+:\d+: ', line)]:   # writing the files again would mend nothing
                    say(f'PR-CHECK FAIL fast catalog: canon/go does not build: {broken[0]}')
                else:
                    say(f'PR-CHECK FAIL fast catalog: in {cwd}, {" ".join(argv[1:])} ended with {asked.returncode}: '
                        + '\n'.join(lines).strip()[-400:])
                return 1
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        say(f'PR-CHECK CANNOT RUN: fast catalog check: {e}')
        return 2
    return 0


# What cli_quality.py measures, and what its answer hangs on. Only --fast asks it here: the lint part and a full check run it themselves
# (lint()). Two pull requests were red on GitHub for it alone on 2026-12-23, after a --fast that said PASS.
CLI_QUALITY = 'canon/ci/cli_quality.py'
CLI_QUALITY_FILES = (CLI_QUALITY, 'canon/ci/cli_quality_baseline.json', 'pyproject.toml', 'uv.lock')
FAST_QUALITY_SECONDS = 300
# A refusal names a file and a rule; what mends it or shows the lines.
CLI_QUALITY_NEXT = (('ruff:unformatted', 'fix', 'ruff format'), ('ruff:(?!unformatted)', 'see them', 'ruff check'),
                    ('ty:', 'see them', 'ty check --extra-search-path canon/stack/tools'))


def fast_cli_quality(paths):
    """cli_quality.py (Ruff's rules and format, and ty, against their baseline) when PATHS touch what it measures: 0, 1 when it refuses
    the change, 2 when it cannot run."""
    if not any(p in CLI_QUALITY_FILES or p.startswith('canon/stack/tools/') and p.endswith('.py') for p in paths):
        return 0
    if not shutil.which('uv'):
        say('PR-CHECK CANNOT RUN: fast CLI quality: install uv for the locked CLI quality tools.')
        return 2
    try:
        result = subprocess.run([sys.executable, str(REPO / CLI_QUALITY)], cwd=REPO, env=pinned(dict(os.environ)), capture_output=True,
                                text=True, timeout=FAST_QUALITY_SECONDS)
    except subprocess.TimeoutExpired:
        say(f'PR-CHECK CANNOT RUN: fast CLI quality exceeded its {FAST_QUALITY_SECONDS}s budget')
        return 2
    except OSError as e:
        say(f'PR-CHECK CANNOT RUN: fast CLI quality: {e}')
        return 2
    if result.returncode == 0:
        return 0
    refused = 'CLI quality FAIL' in result.stdout   # any other end is the tools': no network for uv, a crash
    say('PR-CHECK FAIL fast CLI quality' if refused else f'PR-CHECK CANNOT RUN: fast CLI quality exited {result.returncode}')
    print(result.stdout + result.stderr, end='', flush=True)
    for tool, what, command in CLI_QUALITY_NEXT if refused else ():
        if files := sorted(set(re.findall(rf'^\s*(\S+): {tool}', result.stdout, re.M))):
            say(f'  {what}: uv run --locked --python 3.12 {command} {" ".join(files)}')
    return 1 if refused else 2


def fast_check(suites, *, quality=False):
    """The short check of what changed. QUALITY: with the CLI quality baseline (--fast itself; the other callers run lint() too)."""
    start = time.monotonic()
    deadline = start + FAST_SECONDS
    paths = changed_paths(os.environ.get('FROSTLINE_CLI_QUALITY_BASE'))
    if paths is None:
        say('PR-CHECK CANNOT RUN: fast pre-check needs git and a merge base with origin/main or main')
        return 2
    changed = {p for p in paths if p.endswith('.py')}
    present = sorted(p for p in changed if (REPO / p).is_file())
    for path in present:
        try:
            compile((REPO / path).read_bytes(), path, 'exec')
        except (OSError, SyntaxError, ValueError) as e:
            say(f'PR-CHECK FAIL fast compile: {path}: {e}')
            return 1
    if present:
        cmd = ruff_cmd()
        if cmd is None:
            say(f'PR-CHECK CANNOT RUN: fast pre-check needs uv (get it: {GET_UV}) or ruff')
            return 2
        try:
            lint_result = subprocess.run(
                cmd + ['check', '--isolated', '--select', LINT_RULES, '--no-cache', '--output-format', 'concise', '--'] + present,
                cwd=REPO, timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            say(f'PR-CHECK CANNOT RUN: fast Ruff check exceeded the {FAST_SECONDS}s budget')
            return 2
        if lint_result.returncode:
            say('PR-CHECK FAIL fast Ruff')
            return 1
    go_files = sorted(p for p in paths if p.endswith('.go') and '/vendor/' not in '/' + p and (REPO / p).is_file())
    if go_files:
        rc = gofmt_check(go_files, deadline)
        if rc:
            return rc

    durations = load_durations()
    # the recorded seconds are the pool's, one module to a core: four at once on a busy box take longer, and a module can be slower
    # here than recorded (MEASURED on #2668's change: test_arbiter recorded 0.2 s, 8.4 s here; at half the room 1 of 15 did not finish)
    room = (deadline - time.monotonic()) * FAST_WORKERS / 3
    selected, left = fast_scope(changed, suites, durations, room)
    ratchets = [job for job in selected if job[1] == FAST_RATCHETS.get(job[0])]
    modules = [job for job in selected if job not in ratchets]
    def recorded(job):
        return durations.get(job[0], {}).get(job[1], 1)
    # what fits starts longest first, so the last to start is short; a change whose own tests do not fit runs the most it can
    fits = sum(map(recorded, selected)) <= room
    modules.sort(key=recorded, reverse=fits)

    def run(job):
        suite, name = job
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return job, None, ''
        # a test's leftover child may still write here as it goes: what it leaves is the janitor's, not a crash of the whole check
        # (2026-12-14: two checks died at this exit with OSError Directory not empty)
        with tempfile.TemporaryDirectory(prefix='fpf-', dir=SHORT_PARENT, ignore_cleanup_errors=True) as scratch:
            home_dir = Path(scratch) / 'home'
            home_dir.mkdir()
            home = str(home_dir)
            tests_dir = str(suite_tests_dir(suite))
            pythonpath = os.environ.get('PYTHONPATH')
            env = dict(os.environ, TMPDIR=scratch, HOME=home, PYTHONDONTWRITEBYTECODE='1',
                       XDG_CONFIG_HOME=home + '/.config', XDG_CACHE_HOME=home + '/.cache',
                       XDG_DATA_HOME=home + '/.local/share', XDG_STATE_HOME=home + '/.local/state',
                       FROSTLINE_PR_CHECK_BASE=str(REPO / suite), FROSTLINE_PR_CHECK_FAST_TEST='1',
                       FROSTLINE_PR_CHECK_DISK_FLOOR='0',   # as in the full check: a fixture check a test starts is not the box's to refuse
                       PYTHONPATH=tests_dir + (os.pathsep + pythonpath if pythonpath else ''))
            env.pop(RUNNER_ENV, None)
            argv = [sys.executable, '-P', str(Path(__file__).resolve()), '--_units',
                    str(Path(scratch) / 'result.json'), name]
            try:
                result = test_process(argv, base=REPO / suite, env=env, timeout=remaining,
                                      legacy=suite == 'canon/stack/scoreboard/tools')
            except subprocess.TimeoutExpired as e:
                return job, None, e.output or ''
            return job, result.returncode, result.stdout

    deferred = []
    completed = 0
    failed = False
    with ThreadPoolExecutor(max_workers=FAST_WORKERS) as pool:
        # Finish the ratchets before starting the wider set of tests.
        results = chain(list(pool.map(run, ratchets)), pool.map(run, modules))
        for (suite, name), rc, output in results:
            label = f'{suite}/{name}'
            if rc is None:
                deferred.append(label)
                continue
            completed += 1
            if rc:
                say(f'PR-CHECK tests FAIL fast: {label}')
                print(output, end='', flush=True)
                failed = True
    if deferred:
        say(f'PR-CHECK fast: time budget expired with {len(deferred)} modules left for the full check: '
            + ', '.join(deferred))
    catalog = fast_catalog(paths)
    go_lint = fast_go_lint(go_files) if go_files else 0
    if 2 in (catalog, go_lint):
        return 2
    typed = fast_cli_quality(paths) if quality else 0
    if typed == 2:
        return 2
    failed = failed or 1 in (catalog, go_lint, typed)
    verdict = 'FAIL' if failed else 'INCOMPLETE' if deferred else 'PASS'
    counts = (f'{time.monotonic() - start:.2f}s (Python files={len(present)}, unittest modules completed={completed}/{len(selected)}, '
              f'Go files linted={len(go_files)})')
    if verdict == 'PASS' and left:   # never a plain PASS: it did not run every test the change reaches
        say(f'PR-CHECK FAST PASS (partial): ran {completed}, {fast_left(left, changed)}; fast {counts}')
    else:
        say(f'PR-CHECK {verdict} fast {counts}')
        if left:
            say(f'PR-CHECK fast: {fast_left(left, changed)}')
    return 1 if failed else 124 if deferred else 0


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


# Local admission. MEASURED 2026-12-15 22:48Z on dev-box: load 107-115 on 16 CPUs (short python3 runs, golangci-lint at 3.3 GB),
# and one PR's fast pre-check ran past its 15 s Ruff budget (CANNOT RUN) three times. A check's work on this box (--fast, a full
# check's pre-check before it goes to a runner, --lint) waits here, in arrival order, for one of local_allowance() turns; its
# budgets start after. The turns are flocks: a killed check frees its own.
LOCAL_CPUS = 4
NESTED_ENVS = ('FROSTLINE_PR_CHECK_ON_RUNNER', 'FROSTLINE_PR_CHECK_BUDGET_HELD', 'FROSTLINE_PR_CHECK_SLOT_HELD')


def local_allowance(cpus, load):
    """Local checks at once: one for each LOCAL_CPUS CPUs, one fewer for each further CPUs' worth of load above the CPU count, at least one"""
    return max(1, cpus // LOCAL_CPUS - int(max(0.0, load - cpus) // cpus))


def local_turn(wait_s=SLOT_WAIT, note=say):
    """-> an open file to hold while this check works here (its flock is the turn), or None when none came free in WAIT_S (said).
    A run on a runner, inside a budget or inside a check's slot has had its turn: an empty one at once."""
    if any(os.environ.get(k) for k in NESTED_ENVS):
        return open(os.devnull)
    folder = SLOT_DIR / 'local'
    queue = folder / 'queue'
    for d in (SLOT_DIR, folder, queue):
        shared_dir(d)
    ticket = queue / ('%020d-%d' % (time.time_ns(), os.getpid()))
    ticket.write_text(str(REPO) + '\n')
    t0, last = time.monotonic(), None
    try:
        while True:
            names = queue_names(queue)
            ahead = names.index(ticket.name) if ticket.name in names else 0
            cpus, load = os.cpu_count() or 1, os.getloadavg()[0]
            allowed = local_allowance(cpus, load)
            for i in range(allowed if ahead < allowed else 0):
                f = open(folder / f'slot-{i}', 'a+')
                try:
                    os.chmod(f.fileno(), 0o666)
                except OSError:
                    pass
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    f.close()
                    continue
                if last:
                    note(f'PR-CHECK local check slot taken after {time.monotonic() - t0:.0f}s')
                return f
            waited = time.monotonic() - t0
            if waited >= wait_s:
                note(f'PR-CHECK CANNOT RUN: no local check slot came free in {wait_s:.0f} s. Run it again; it queues. Nothing was checked.')
                return None
            if (ahead, allowed) != last:
                note(f'PR-CHECK waiting for a local check slot ({ahead} ahead): {allowed} at a time here ({cpus} CPUs, load {load:.0f}); '
                     f'waited {waited:.0f}s. It starts by itself')
                last = (ahead, allowed)
            time.sleep(1)
    finally:
        ticket.unlink(missing_ok=True)


def sweep_stale(parent):
    """Remove run folders of this account whose run is dead (it was killed with SIGKILL and could not clean up)."""
    removed = 0
    for base, prefix in ((parent, RUN_PREFIX), (SHORT_PARENT, SHORT_PREFIX)):
        removed += _sweep(base, prefix)
    return removed


def _sweep(parent, prefix):
    removed = 0
    for d in Path(parent).glob(prefix + '*'):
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
# MEASURED 2026-11-21 on the shared dev box, two full checks of main cfa52d50 under umask 002 with TMPDIR=/dev/shm, in an unlimited
# scope sampled every second (canon/valtools/release-driver/budget/measure_check.py): memory.peak 849 and 808 MB (of it page
# cache 123 MB; anon + shmem 741 and 688 MB), scratch 123 MB both times. MEM_MAX is 2.4 x the higher peak; with five slots (2026-11-22)
# Frostline's checks hold at most 10 GB at 2G, 15 GB at 3G, of the box's 48 (6 of 40 with three). SCRATCH_MAX is 8 x the scratch (and counts inside MEM_MAX too).
# 2026-11-21, with up to 8 test processes at once (one process a file): memory.peak (page cache included) 1.7, 1.5, 1.2, 1.1, 1.1 and
# 1.2 GB in six checks alone, 0.78 GB each when three ran together (each then runs 2 processes); scratch 39 to 121 MB. MEM_MAX is
# 3G, 1.75 x the highest. With the extra processes (2026-11-22, disk scratch): memory.peak 1.0 to 1.4 GB in six checks alone (112 s), 0.7 GB each when
# three ran together; MEM_MAX stays 3G (2.1 x the highest). The processes of all checks together stay at the box's CPU count (worker_allowance), so five checks
# hold about what one holds alone, not five times as much.
MEM_MAX = '3G'
SCRATCH_MAX = '1G'
# A check that peaks over this share of its MemoryMax says so (PR-CHECK WARNING memory), so headroom does not creep away unseen: on
# 2026-12-17 full checks of main had reached 2.9 and 3.0 GB of 3.0 before one was killed (#3274). The PR-CHECK memory line above it
# names the test jobs that held the most.
MEM_WARN_SHARE = 0.8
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


# File systems whose st_blocks lag the bytes written (ZFS shows them at its next TXG sync, about 5 s after even a sync(2),
# MEASURED 2026-12-11; btrfs with compression likewise): there a file counts by its apparent size too, less its holes.
LAZY_BLOCKS_FS = ('zfs', 'btrfs')
# A file there is asked for its holes from this size on. The first answer about a file just written took ZFS 60 to 340 ms (MEASURED
# 2026-12-22, load 21), and 0.1 ms once it was on disk: too slow for every small file a test writes, and their holes are small.
HOLES_FROM = 64 << 20


def data_bytes(path, size):
    """What the file at PATH holds of its SIZE bytes, without its holes (SEEK_DATA, SEEK_HOLE): right from the moment it is
    written, on ZFS too, where st_blocks is not. SIZE where the file cannot say."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return size
    held = at = 0
    try:
        while at < size:
            start = os.lseek(fd, at, os.SEEK_DATA)
            at = os.lseek(fd, start, os.SEEK_HOLE)
            held += at - start
        return held
    except OSError as e:
        return held if e.errno == errno.ENXIO else size   # ENXIO: a hole up to the end
    finally:
        os.close(fd)


def tree_bytes(path, largest=None):
    """Scratch usage in bytes: the disk the entries take, st_blocks * 512 each. A sparse file's holes take none: a test that
    truncates a 3 GB file and writes a few blocks (canon/stack/tools/tests/test_floors.py) is no 3 GB of scratch, and counting
    its apparent size failed a check in a 1 GB slot (2026-12-11). On a LAZY_BLOCKS_FS file system, max(st_size, st_blocks * 512),
    so bytes written a moment ago count at once. Holes count there too, up to HOLES_FROM: a larger file is asked how much data it
    holds (a runner test's 1 TB file with nothing in it stopped every check on a ZFS box, 2026-12-22).
    largest: a [bytes, path] that is given the largest file seen, when it is larger than what it holds."""
    lazy = fs_type(path) in LAZY_BLOCKS_FS
    total = 0
    for root, dirs, files in os.walk(path):
        for f in files + dirs:
            try:
                full = os.path.join(root, f)
                st = os.lstat(full)
                size = st.st_blocks * 512
                if lazy and st.st_size > size:
                    size = max(size, data_bytes(full, st.st_size) if st.st_size >= HOLES_FROM and stat.S_ISREG(st.st_mode) else st.st_size)
                total += size
                if largest is not None and size > largest[0] and stat.S_ISREG(st.st_mode):
                    largest[:] = size, full
            except OSError:
                pass
    return total


SUPERVISOR_ENV = 'FROSTLINE_PR_CHECK_SUPERVISOR'   # the pid of the process that made this check's scope and watches it
WAITER_ENV = 'FROSTLINE_PR_CHECK_WAITER'           # the pid of the `--wait` process this check writes its log for


def when_process_ends(pid, then):
    """Call THEN from a thread once process PID has ended (at once if it already has). Held by a pidfd, so a reused pid is
    never waited for; where the kernel has none, nothing is watched."""
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return then()
    except (AttributeError, OSError):
        return

    def wait():
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        poller.poll()
        os.close(fd)
        then()

    threading.Thread(target=wait, daemon=True).start()


def scope_processes(cgroup):
    """-> [(pid, command line)] of the processes in the cgroup folder CGROUP"""
    found = []
    try:
        pids = Path(cgroup, 'cgroup.procs').read_text().split()
    except OSError:
        return found
    for pid in pids:
        try:
            words = Path('/proc', pid, 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace').strip()
        except OSError:
            continue
        found.append((int(pid), words))
    return found


CGROUP_ROOT = '/sys/fs/cgroup'
SCOPE_EMPTY_WAIT_S = 30     # how long the end waits for the check's last processes to finish exiting


def scope_empty(cgroup, wait):
    """Wait up to WAIT seconds until the cgroup folder CGROUP holds no process, an exiting one included, or is gone. cgroup.procs
    can list nothing while a killed process is still exiting and holding its memory; the kernel says `populated 0` in
    cgroup.events only once its tasks have left, and systemd removes the folder after that. -> whether it emptied (False also
    when cgroup.events cannot be read)"""
    deadline = time.monotonic() + wait
    while True:
        try:
            events = dict(line.split(None, 1) for line in Path(cgroup, 'cgroup.events').read_text().splitlines() if ' ' in line)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if events.get('populated', '').strip() == '0':
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def kill_cgroup(cgroup):
    """SIGKILL everything in the cgroup folder CGROUP, forks in flight included. -> whether the kernel took it"""
    try:
        Path(cgroup, 'cgroup.kill').write_text('1')
    except OSError:
        return False
    return True


def end_with_supervisor(pid):
    """The check inside the scope: when the supervisor PID dies first (killed from outside the scope, which leaves the scope
    running), nobody is left to stop the check or collect its verdict, so it kills its own scope, itself included. A cgroup
    that is not the one PID made is never killed: the check then only ends itself."""
    def end():
        try:
            lines = Path('/proc/self/cgroup').read_text().splitlines()
        except OSError:
            lines = []
        own = next((line[3:] for line in lines if line.startswith('0::')), '')
        if own.endswith('/%s.scope' % scope_unit(pid)) and kill_cgroup(CGROUP_ROOT + own):
            return
        os.kill(os.getpid(), signal.SIGTERM)

    when_process_ends(pid, end)


def scope_unit(pid):
    return 'frostline-pr-check-%d' % pid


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


OOM_JOURNAL_WAIT_S = 10     # how long a SIGKILLed scope with no other evidence waits for its journal event
OOM_JOURNAL_CALL_S = 5      # one journalctl call (a busy box or a big user journal answers slowly; one slow call is not "no event")


def scope_oom_logged(unit, started, env, wait=None):
    """Check for a short-lived scope's OOM event after cgroup sampling has stopped. Used only when the scope was SIGKILLed and
    nothing else says why, so waiting is cheap and a miss turns a budget stop into "killed from outside": a journalctl call that
    times out, or an event that systemd has not written yet, is tried again until WAIT seconds have passed."""
    cmd = ['journalctl', '--user', '-b', '--user-unit', unit, '--since', '@%.6f' % started,
           '--no-pager', '-q', '-n', '1', '-o', 'cat', 'MESSAGE_ID=fe6faa94e7774663a0da52717891d8ef']
    deadline = time.monotonic() + (OOM_JOURNAL_WAIT_S if wait is None else wait)
    while True:
        left = max(0.001, deadline - time.monotonic())      # the first call is always made, and no call or sleep outlasts the deadline
        try:
            result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=min(OOM_JOURNAL_CALL_S, left))
        except subprocess.TimeoutExpired:
            result = None
        except OSError:
            return False    # no journalctl: nothing to wait for
        if result is not None:
            if result.returncode:
                return False    # journalctl itself failed (no user journal): no event will come
            if result.stdout.strip():
                return True
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(0.1, left))


def budgeted(argv, *, fast_checked=False):
    """Run this script again with ARGV inside a memory-capped scope; watch it; clean up; say what happened. -> exit status,
    or None when there is no budget to run under and the check may run without one (it then runs in the caller)"""
    default = budget_default(argv, os.environ)
    mem = size_arg(os.environ.get('FROSTLINE_PR_CHECK_MEM_MAX') or default)
    cap = size_arg(os.environ.get('FROSTLINE_PR_CHECK_SCRATCH_MAX') or scratch_default(default))
    parent = tempfile.gettempdir()
    kind = fs_type(parent)
    child_env = again_env(os.environ, FROSTLINE_PR_CHECK_BUDGET_HELD='1')
    if fast_checked:
        child_env['FROSTLINE_PR_CHECK_FAST_DONE'] = '1'
    off = os.environ.get('FROSTLINE_PR_CHECK_BUDGET', '').lower() == 'off'
    senv, why = (None, 'FROSTLINE_PR_CHECK_BUDGET=off') if off else user_manager_env()
    if senv is None:
        if (kind == 'tmpfs' or fs_type(SHORT_PARENT) == 'tmpfs') and not off:
            say(f'PR-CHECK CANNOT RUN: no memory budget here ({why}) and the scratch {parent} (or {SHORT_PARENT}) is RAM (tmpfs). Run it where '
                f'`systemctl --user` answers, or with TMPDIR on disk. Nothing was tested.')
            return 2
        say(f'PR-CHECK budget: NONE ({why}): this run can use all of the box\'s memory; scratch {parent} ({kind})')
        return None   # the check runs here, in this process, as before the budget
    sweep_stale(parent)
    run_dir = tempfile.mkdtemp(prefix=RUN_PREFIX, dir=parent)
    (Path(run_dir) / 'owner.pid').write_text('%d\n' % os.getpid())
    short_dir = make_short_dir()
    unit = scope_unit(os.getpid())
    child_env[SUPERVISOR_ENV] = str(os.getpid())
    say(f'PR-CHECK budget: MemoryMax {human(mem)} (RAM and tmpfs pages together, no swap; the whole check is stopped at once '
        f'when it is reached), scratch at most {human(cap)} in {run_dir} ({kind}) and {short_dir} (test folders), scope {unit}.scope. Over either: '
        f'PR-CHECK FAIL budget, and nothing outside the scope is touched')
    child_env.update(senv, FROSTLINE_PR_CHECK_BUDGET_HELD='1', FROSTLINE_PR_CHECK_RUN_DIR=run_dir, FROSTLINE_PR_CHECK_SHORT_DIR=short_dir)
    cmd = [os.environ.get('FROSTLINE_PR_CHECK_SYSTEMD_RUN', 'systemd-run'), '--user', '--scope', '--quiet', '--unit', unit,
           '-p', 'MemoryMax=%d' % mem, '-p', 'MemorySwapMax=0', '-p', 'OOMPolicy=kill', '--',
           sys.executable, str(Path(__file__).resolve())] + list(argv)
    seen = {'peak': 0, 'held': 0, 'scratch': 0, 'largest': [0, 'no file'], 'oom': 0, 'over': None, 'cg': None, 'cpu': 0}
    stop = threading.Event()

    def kill_scope(sig='SIGKILL'):
        subprocess.run(['systemctl', '--user', 'kill', '--signal=' + sig, unit + '.scope'], env=senv, capture_output=True, timeout=30)

    def sample_cg(timeout=30):
        if seen['cg'] is None:
            try:
                r = subprocess.run(['systemctl', '--user', 'show', '-p', 'ControlGroup', '--value', unit + '.scope'], env=senv,
                                   capture_output=True, text=True, timeout=timeout)
                if r.stdout.strip():
                    seen['cg'] = CGROUP_ROOT + r.stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                return
        if seen['cg']:
            seen['peak'] = max(seen['peak'], read_int(seen['cg'] + '/memory.peak') or 0)
            seen['held'] = max(seen['held'], cgroup_held(seen['cg']) or 0)
            try:      # CPU the whole check used, in seconds (every test process and what it started)
                for l in Path(seen['cg'] + '/cpu.stat').read_text().splitlines():
                    if l.startswith('usage_usec '):
                        seen['cpu'] = max(seen['cpu'], int(l.split()[1]) / 1e6)
            except (OSError, ValueError):
                pass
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
            largest = [0, 'no file']   # of this sample: a file that took the scratch over the cap may be gone a moment later
            held = tree_bytes(run_dir, largest) + tree_bytes(short_dir, largest)
            if held > seen['scratch']:
                seen['scratch'], seen['largest'] = held, largest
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
            # The check has ended. What is still in its scope is a process a test left outside every process group (a daemon
            # started with setsid): it belongs to this check and ends with it.
            sample_cg(timeout=3)
            own = seen['cg'] and seen['cg'].endswith('/%s.scope' % unit)
            left = scope_processes(seen['cg']) if own else []
            if left:
                say('PR-CHECK cleanup: ending %d processes the check left running: %s' % (
                    len(left), '; '.join('%d %s' % (pid, words[-120:]) for pid, words in left[:5])))
                if not kill_cgroup(seen['cg']):
                    kill_scope()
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
            # This process ends only once the check's processes have finished exiting and given back their memory: a runner
            # gives its worktree to the next check, and --wait answers, when it ends. (The machine-wide slot is the inner check's
            # and is free once that process is gone.) systemd may already call the scope inactive, or the 3 s above may have run
            # out, while a killed 400 MB test is still exiting. One that the kill above missed (cgroup.procs listed
            # nothing: a child cgroup, or a process whose main thread already exited) is killed again here.
            if own and not scope_empty(seen['cg'], 0):
                kill_cgroup(seen['cg'])
                if not scope_empty(seen['cg'], SCOPE_EMPTY_WAIT_S):
                    say('PR-CHECK cleanup: the scope still held processes after the check ended (waited up to %d s): %s' % (
                        SCOPE_EMPTY_WAIT_S, '; '.join('%d %s' % (pid, words[-120:]) for pid, words in scope_processes(seen['cg'])[:5])
                        or 'none listed: exiting, or its cgroup.events could not be read'))
        finally:
            force_rmtree(run_dir)
            force_rmtree(short_dir)
            try:
                subprocess.run(['systemctl', '--user', 'reset-failed', unit + '.scope'], env=senv, capture_output=True, timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
    if seen['over'] == 'scratch':
        say(f'PR-CHECK FAIL budget: the scratch passed its cap ({human(seen["scratch"])} > {human(cap)} in {run_dir}); the whole '
            f'check was stopped and its folder removed. The largest file then: {seen["largest"][1]} ({human(seen["largest"][0])}); '
            f'a test\'s temporary folder carries its name. '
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
        f'(sampled every {BUDGET_WATCH_S} s), CPU {seen["cpu"]:.0f} s; of the memory at most {human(seen["held"])} anon, tmpfs and '
        f'dirty pages (the rest is page cache the kernel can reclaim)')
    line = memory_warning(seen['peak'], seen['held'], mem)
    if line:
        say(line)
    return rc if rc >= 0 else 128 - rc


def memory_warning(peak, held, mem):
    """The PR-CHECK WARNING a check prints when its memory peaked over MEM_WARN_SHARE of its MemoryMax MEM, else None. PEAK is
    memory.peak (page cache included), HELD what of it the kernel could not reclaim."""
    if not mem or peak <= mem * MEM_WARN_SHARE:
        return None
    return (f'PR-CHECK WARNING memory: the check peaked at {human(peak)}, {100 * peak / mem:.0f}% of its MemoryMax {human(mem)} '
            f'(warned over {100 * MEM_WARN_SHARE:.0f}%; {human(held)} of it anon, tmpfs and dirty pages): its headroom is going. The '
            f'PR-CHECK memory line names the test jobs that held the most; lower what runs at once (TEST_MEM_SHARE, the Go gate beside) '
            f'or make the largest job smaller before any MEM_MAX raise (#3274)')


def summarize(log_text, rc, log_path, limit=WAIT_LINES):
    """the lines `--wait` prints: the verdict, then what failed, in at most `limit` lines"""
    lines = log_text.splitlines()
    final = next((l for l in reversed(lines) if re.match(r'PR-CHECK (PASS|FAIL|CANNOT RUN)\b', l)), None)
    out = [(final or 'PR-CHECK %s (no verdict line in the log)' % {0: 'PASS', 1: 'FAIL', 2: 'CANNOT RUN'}.get(rc, 'FAIL rc=%s' % rc))
           + '   log: ' + str(log_path)]
    fallback = next((l for l in lines if l.startswith(RUNNER_MARK) and l.endswith('; running here')), None)
    if fallback:
        out.append(fallback)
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
    warnings = list(dict.fromkeys(l[:300] for l in lines if l.startswith('PR-CHECK WARNING ')))
    rows = warnings + [e[1] for e in extra] + ['%s %s (%s)' % t for t in seen] + lint + leaks + reruns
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
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve())] + args, stdout=f, stderr=subprocess.STDOUT, cwd=os.getcwd(),
                                 env=again_env(os.environ, **{WAITER_ENV: str(os.getpid())}))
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


# ---- --runner: the same check on a dedicated box (2026-11-22, check-speed) -----------------------------------------------------
# the shared dev box runs ~15 agent lanes on 10 CPUs: a full check there took 396 s (CPU 730 s) where an idle 8-CPU runner took 205 s (CPU 631 s)
# on the same commit, and the load-only failures (RERUN-PASSED) come from that contention. `--runner HOST` (or FROSTLINE_PR_CHECK_RUNNER=HOST)
# runs this same check there: the working tree as it is now (tracked and untracked files, not ignored ones) becomes one commit object
# (a copy of the index, `git add -A`, `git commit-tree`), is pushed over ssh to a bare repository on the runner (no GitHub credentials there),
# checked out in one of the runner's worktrees (one per CHECK_CPUS of its CPUs) and run with the same arguments. Its output is passed through line by line and its exit
# status is this run's. Full checks on dev-box default to check-pool and require --local to run on the box.
# Everyone sends checks through --runner check-pool (the default there): it picks the emptiest runner for its size. Naming one host skips
# that choice, so do it only to look at that host; and leave FROSTLINE_PR_CHECK_WORKERS unset, or the check takes no share of the runner.
# Other invocations fall back to the calling host when the runner cannot start the check.
# Runner set-up: a private note (a bare repo at ~/fl.git, python3, git, the HOST_TOOLS/HOST_MODULES below, a user manager).
# Its data disk at /srv/scratch (by UUID, nofail) takes /tmp, ~/wt and the Go caches as bind mounts: canon/ci/runner_scratch.py --apply
# (it holds the queue while it moves them; run it again on a rebuilt runner).
# The pinned gitleaks and trufflehog for the lint's changed-files export scan: python3 canon/ci/export_changed_scan.py --install-scanners
# (into ~/.cache/frostline-export-scanners/<pins>; a check fills it too, and on a runner a scan without them fails).

RUNNER_ENV = 'FROSTLINE_PR_CHECK_RUNNER'
RUNNER_REPO = '~/fl.git'
RUNNER_POOLS = {'check-pool': 'check-runner,check-runner2'}
RUNNER_MARK = 'PR-CHECK runner '
RUNNER_HEARTBEAT = RUNNER_MARK + 'heartbeat'
RUNNER_ADMITTED = RUNNER_MARK + 'admitted'
RUNNER_SILENCE_S = 100
RUNNER_PROBE_S = 20                  # a pool member whose load probe takes longer is left out of this choice
# A runner may be powered only while checks need it. The operator's wake hook, an executable outside the repository, gets the
# hosts as arguments before one is chosen and starts what is needed; whatever it does, the check goes on as it would without.
RUNNER_WAKE_ENV = 'FROSTLINE_PR_CHECK_RUNNER_WAKE'      # the hook's path; empty: none (default: ~/.config/frostline/runner-wake if there)
RUNNER_WAKE_S = 420
RUNNER_SSH = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
              '-o', 'ServerAliveInterval=20', '-o', 'ServerAliveCountMax=4']
# Variables that decide what a check compares against travel with it: a frozen release line sets FROSTLINE_CLI_QUALITY_BASE to its
# base so the CLI quality baseline and the entry-point ratchet compare with that, not with a main that moved on after the freeze.
# FROSTLINE_PR_CHECK_WORKERS=N fixes a check's test processes, in the suites and the Go race run, whatever the runner's other checks
# take; without it a check takes its share of the runner's CPUs among the checks running there (worker_allowance, go_test_processes).
# (FROSTLINE_GO_GATE_PARALLEL is not forwarded: pr_check already runs the gate's lanes one after the other, GATE_LANES.)
RUNNER_FORWARD_ENV = ('FROSTLINE_CLI_QUALITY_BASE', 'FROSTLINE_KIT_RELEASE', 'FROSTLINE_PORT_RANGE', 'FROSTLINE_PR_CHECK_WORKERS',
                      'FROSTLINE_PR_CHECK_BUILD_ROUTE', 'FROSTLINE_PR_CHECK_MAIN')


def runner_env(environ=None):
    """-> ['NAME=value', ...] for the RUNNER_FORWARD_ENV variables set here (a git revision: letters, digits and ._/@^~-)."""
    environ = os.environ if environ is None else environ
    return ['%s=%s' % (k, shlex.quote(environ[k])) for k in RUNNER_FORWARD_ENV
            if re.fullmatch(r'[A-Za-z0-9._/@^~-]{1,200}', environ.get(k) or '')]

RUNNER_MAX_SLOTS = 16   # worktrees one runner may have: a count file, or CPUs over CHECK_CPUS, asking for more is refused
# Linux exposes both holders and blocked flock requests, including requests from older clients.
# Key by device and inode so unrelated locks on the runner do not affect routing.
RUNNER_LOAD = r'''
import os
import re
import sys
from pathlib import Path

RUNNER_MAX_SLOTS = %(max)d
root = Path.home() / 'wt'
cpus = len(os.sched_getaffinity(0))
count_file = root / 'count'
count = int(count_file.read_text()) if count_file.exists() else max(1, cpus // int(sys.argv[1]))   # RUNNER_SCRIPT's rule
if not 1 <= count <= RUNNER_MAX_SLOTS:
    raise ValueError('invalid worktree count')
# a client of an older branch may still use a worktree past the count (they took 6 on a 16-CPU runner): its check counts too
locks = [int(m[1]) for m in (re.fullmatch(r'lock([0-9]{1,2})', p.name) for p in (root.glob('lock*') if root.is_dir() else ())) if m]
depths = {}
for line in Path('/proc/locks').read_text().splitlines():
    fields = line.split()
    if 'FLOCK' in fields:
        major, minor, inode = fields[-3].split(':')
        key = (int(major, 16), int(minor, 16), int(inode))
        depths[key] = depths.get(key, 0) + 1
loads = []
for i in range(1, max([count, *locks]) + 1):
    try:
        stat = (root / f'lock{i}').stat()
    except FileNotFoundError:
        loads.append(0)
    else:
        loads.append(depths.get((os.major(stat.st_dev), os.minor(stat.st_dev), stat.st_ino), 0))
print(*loads)
print(cpus, os.getloadavg()[0], count)
# the admission queue (RUNNER_QUEUE): live tickets, and how many checks run at once
import fcntl
queued = 0
for ticket in (root / 'queue').glob('[0-9]-*') if (root / 'queue').is_dir() else ():
    try:
        fd = os.open(ticket, os.O_RDONLY)
    except FileNotFoundError:
        continue
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        queued += 1
    finally:
        os.close(fd)
admit_file = root / 'admit'
admit = int(admit_file.read_text()) if admit_file.exists() else max(1, cpus // int(sys.argv[2]))
print(queued, min(max(1, admit), count))
''' % {'max': RUNNER_MAX_SLOTS}


def runner_hosts(value):
    hosts = [host.strip() for host in RUNNER_POOLS.get(value, value).split(',')]
    if any(not re.fullmatch(r'(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?(?:[A-Za-z0-9_][A-Za-z0-9_.-]*|\[[0-9a-fA-F:]+\])', host)
           for host in hosts):
        raise ValueError('expected an SSH host, a comma-separated host list, or a named runner pool')
    return list(dict.fromkeys(hosts))


class RunnerLoad(NamedTuple):
    depths: tuple    # checks holding or waiting for each worktree's lock, worktrees past `slots` included (an older client's)
    cpus: int
    load: float      # its 1-minute load average
    slots: int       # its worktrees, 1 to slots
    queued: int = 0  # checks waiting in its admission queue (RUNNER_QUEUE)
    admit: int = 0   # the checks it runs at once (ADMIT_CPUS); 0: an answer without the queue's line, `slots`

    @property
    def per_cpu(self) -> float:
        return self.load / self.cpus if self.cpus else 0.0


def runner_load(host):
    """-> RunnerLoad, or None when the runner cannot be asked."""
    remote = 'python3 -c ' + shlex.quote(RUNNER_LOAD) + f' {CHECK_CPUS} {ADMIT_CPUS}'
    try:
        result = subprocess.run([*RUNNER_SSH, host, remote], capture_output=True, text=True, timeout=RUNNER_PROBE_S)
        lines = result.stdout.splitlines() if result.returncode == 0 else []
        depths = tuple(map(int, lines[0].split()))
        cpus, load, slots = lines[1].split()
        cpus, load, slots = int(cpus), float(load), int(slots)
        queued, admit = map(int, lines[2].split()) if len(lines) > 2 else (0, 0)
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        return None
    if not 1 <= slots <= min(len(depths), RUNNER_MAX_SLOTS) or min(depths) < 0 or cpus < 1 or not load >= 0:
        return None
    if queued < 0 or not 0 <= admit <= slots:
        return None
    return RunnerLoad(depths, cpus, load, slots, queued, admit)


# A full check keeps about CHECK_CPUS CPUs busy while it runs, so a runner takes one check per CHECK_CPUS CPUs (RUNNER_SCRIPT, RUNNER_LOAD).
# MEASURED 2026-12-11 on a 16-CPU pool runner (then 6 worktrees), 117 checks from the journal's scopes: 57-74 CPU-minutes per full check,
# 8-13 min alone, a median 19-25 min with 3 to 6 at once (no more checks an hour: the box was CPU-bound); load1 averaged 15-18 with 3 or 4
# checks, 28 with 5 and 43 (64 at most) with 6, the load the Go gate's timing tests failed at. 8 CPUs: 2 checks; 16: 4.
CHECK_CPUS = 4


def runner_score(load: RunnerLoad) -> tuple[float, float]:
    """How full the runner would be with one more check: the checks holding or waiting for any of its worktrees or in its queue, this
    one, and its load over its CPUs as checks of CHECK_CPUS CPUs (work no check of its own explains yet, a lane's load loop or checks just
    started), over the checks it runs at once (ADMIT_CPUS). Lower is emptier; equal scores go to the runner with less load per CPU. (2026-12-11: a free worktree
    counted as empty however many checks the runner already ran, so a burst of 5 went to one runner.)"""
    over = max(0.0, load.load - load.cpus) / CHECK_CPUS
    return (sum(load.depths) + load.queued + 1 + over) / (load.admit or load.slots), load.per_cpu


def select_runner(hosts):
    """-> (host, worktree number, RunnerLoad): the emptiest runner by runner_score and its shortest worktree queue, or None when no
    runner answers."""
    with ThreadPoolExecutor(max_workers=min(8, len(hosts))) as pool:
        loads = list(pool.map(runner_load, hosts))
    candidates = [(runner_score(load), host, load) for host, load in zip(hosts, loads) if load]
    if not candidates:
        return None
    _, host, load = min(candidates, key=lambda candidate: candidate[0])
    return host, min(range(load.slots), key=lambda i: load.depths[i]) + 1, load


# How many full checks a runner runs at once: one per ADMIT_CPUS CPUs (a ~/wt/admit file sets another number, read again on every
# pass of the queue); the others wait in its queue (RUNNER_QUEUE). A full check uses 2900-3800 CPU-s. MEASURED on the 16-CPU pool
# runner: the same tree alone 588 s, 2 at once 741-815 s, 3 at once 715-897 s (12-13, a quiet box); but under the evening's real
# mix (12-14 02:35-04:00Z) 3 at once took 1509-1568 s each where 2 had taken 867-1022 s, no more checks an hour (7.0 against 7.6),
# and the race run hit go test's 10 minute timeout in five packages. With five or six at once every check crawled and the release
# train's check waited 2731 s behind lane checks (12-13). 16 CPUs: 2; 8 CPUs: 1 (its admit file says 2).
ADMIT_CPUS = 8
# Who goes first when several wait: the release train's check (FROSTLINE_KIT_RELEASE names a release), then a post-merge check
# (FROSTLINE_KIT_RELEASE=1), then every other check; in arrival order within each.
PRIORITY_TRAIN, PRIORITY_POST_MERGE, PRIORITY_LANE = 0, 1, 2
PRIORITY_NAMES = {PRIORITY_TRAIN: 'train', PRIORITY_POST_MERGE: 'post-merge', PRIORITY_LANE: 'lane'}


def check_priority(environ=None):
    release = (os.environ if environ is None else environ).get('FROSTLINE_KIT_RELEASE') or ''
    return PRIORITY_LANE if not release else PRIORITY_POST_MERGE if release == '1' else PRIORITY_TRAIN


# The runner's queue, read by each waiting check every 2 s (RUNNER_SCRIPT): QUEUE TICKET ADMIT WORKTREES [SPARE RESERVE] prints `GO N`
# when this check may take worktree N now, else where it stands. Disk: a check goes only while the disk of the slots has SPARE
# bytes free beyond RESERVE for itself, for each check running and for each ahead of it (what they may still write, CHECK_DISK);
# else it waits for one to end. With no check running it goes, and its own floor decides after the janitor ran (main()). A ticket is ~/wt/queue/PRIORITY-ARRIVAL_NS-ID, and its waiting check holds
# its flock: a ticket nothing holds is a check that went away, removed here. A worktree's lock held is a check running there (an
# older client's past ADMIT too). ETA: the median of the last 20 checks' times (~/wt/history), what the running ones have left, and
# the checks ahead, ADMIT at a time.
RUNNER_QUEUE = r"""
import fcntl, heapq, os, re, statistics, sys, time
from pathlib import Path
mine, admit, count = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
spare, reserve = (int(sys.argv[4]), int(sys.argv[5])) if len(sys.argv) > 5 else (0, 0)
root = mine.parent.parent
try:   # the operator's number, read on every pass so that a change reaches the checks already waiting
    admit = min(count, max(1, int((root / "admit").read_text().split()[0])))
except (OSError, ValueError, IndexError):
    pass


def held(path):
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


live = []
for ticket in mine.parent.iterdir():
    m = re.fullmatch(r"([0-9])-([0-9]{1,25})-([0-9A-Za-z_-]{1,80})", ticket.name)   # a ticket being made (new-...) is not one
    if not m:
        continue
    if ticket == mine or held(ticket):
        live.append((int(m[1]), int(m[2]), ticket))
    else:
        ticket.unlink(missing_ok=True)
live.sort()
pos = next((i for i, t in enumerate(live) if t[2] == mine), None)
if pos is None:
    sys.exit(3)   # this check's own ticket is gone: the runner script takes its place again
numbers = sorted({int(m[1]) for m in (re.fullmatch(r"lock([0-9]{1,2})", p.name) for p in root.glob("lock*")) if m} | set(range(1, count + 1)))
running = [i for i in numbers if held(root / f"lock{i}")]


def set_aside(i):   # the runner script's slot_ok found a lock it could not remove in this worktree (~/wt/badN): 600 s (BAD_SLOT_S)
    try:
        return time.time() - (root / f"bad{i}").stat().st_mtime < 600
    except OSError:
        return False


free = [i for i in range(1, count + 1) if i not in running and not set_aside(i)]


# The train's check (a release or canary line, priority 0) has one place past ADMIT kept for it: it never waits for a lane's check
# to end. The others count it among the running, so the runner settles at the train's check and ADMIT - 1 others (2026-12-14: main
# canary 2fcf1f9a5 went red at its check stage on check-runner2 at load 51 on 16 CPUs; the 06:00Z train's check, beside one lane's,
# passed in 697 s).
if live[pos][0] == 0:
    admit += 1
if pos < admit - len(running) and pos < len(free):
    st = os.statvfs(root)
    room, need = st.f_bavail * st.f_frsize, spare + reserve * (len(running) + pos + 1)
    if not running or room >= need:
        print("GO", free[pos])
        sys.exit()
    print("waiting for disk: %.1f GB free, %.1f GB needed beside the %d running (%.1f GB each and %.1f GB spare)" % (
        room / 2**30, need / 2**30, len(running), reserve / 2**30, spare / 2**30))
    sys.exit()
now = time.time()
try:
    took = [int(line.split()[1]) for line in (root / "history").read_text().splitlines()[-20:] if len(line.split()) >= 2]
except (OSError, ValueError):
    took = []
typical = statistics.median(took) if took else 600
left = []
for i in running:
    try:
        left.append(max(30.0, typical - (now - int((root / f"started{i}").read_text().split()[0]))))
    except (OSError, ValueError, IndexError):
        left.append(typical)
ends = sorted(left)[:admit] + [0.0] * max(0, admit - len(running))
heapq.heapify(ends)
for _ in range(pos):
    heapq.heappush(ends, heapq.heappop(ends) + typical)
names = {0: "train", 1: "post-merge", 2: "lane"}
print("place %d of %d (%s), %d of %d running, ETA ~%d min" % (pos + 1, len(live), names.get(live[pos][0], "?"), len(running), admit,
                                                             round(ends[0] / 60)))
"""


STALE_LOCK_S = 60    # a worktree's index.lock this old, with nothing running in the worktree, is a dead git's: the runner removes it
BAD_SLOT_S = 600     # a worktree whose lock could not be removed is skipped this long (RUNNER_QUEUE reads ~/wt/badN with this number)


RUNNER_SCRIPT = r'''
set -u; umask 002
exec 3<&0
id=$1; preferred=$2; prio=$3; shift 3
# every refusal says why: the client shows only this output and the exit status
refuse() { echo "PR-CHECK runner $(hostname): refused: $1"; exit 97; }
case "$prio" in [0-2]) ;; *) refuse "priority '$prio' is not 0, 1 or 2" ;; esac
cd ~ || refuse "no home directory"
# Keep a separate heartbeat, including while a busy runner is waiting for its worktree.
(
  trap 'kill "${timer:-}" 2>/dev/null; exit' TERM
  owner=$$
  while kill -0 "$owner" 2>/dev/null; do
    echo "PR-CHECK runner heartbeat"
    sleep 20 & timer=$!
    wait "$timer"
  done
) &
pulse=$!
trap 'kill "$pulse" 2>/dev/null; git -C %(repo)s update-ref -d "refs/check/$id"' EXIT
mkdir -p ~/wt
W=
# one check at a time per %(per)d CPUs (CHECK_CPUS); a ~/wt/count file sets another number
if [ -f ~/wt/count ]; then
  read -r n < ~/wt/count || refuse "~/wt/count could not be read"
else
  n=$(python3 -c 'import os; print(max(1, len(os.sched_getaffinity(0)) // %(per)d))') || refuse "python3 could not count the CPUs"
fi
case "$n" in [1-9]|1[0-6]) ;; *) refuse "worktree count '$n' is not 1 to 16" ;; esac
queued_at=$(date +%%s%%N)
# at most $admit checks at once (ADMIT_CPUS; a ~/wt/admit file sets another number); the others wait in ~/wt/queue (RUNNER_QUEUE),
# holding their ticket's lock and no CPU. A check whose client goes away while it waits (fd 3 at end of file) leaves the queue.
if [ -f ~/wt/admit ]; then
  read -r admit < ~/wt/admit || refuse "~/wt/admit could not be read (one number and a newline)"
else
  admit=$(python3 -c 'import os; print(max(1, len(os.sched_getaffinity(0)) // %(admit_cpus)d))') || refuse "python3 could not count the CPUs"
fi
case "$admit" in [1-9]|1[0-6]) ;; *) refuse "admit '$admit' is not 1 to 16" ;; esac
[ "$admit" -le "$n" ] || admit=$n
QUEUE=$(cat <<'PRCHECKQUEUE'
%(queue)s
PRCHECKQUEUE
)
mkdir -p ~/wt/queue
ticket=~/wt/queue/$prio-$queued_at-$id
# Made under a name the queue never reads, locked, then renamed: a waiter's pass removes every ticket nothing holds, and the old
# PRIO-NS-ID.new name was read as a ticket in the moment before its lock, so the rename failed and the check died with exit 97
# (2026-12-14, check-runner2 with 8 waiting). A ticket removed under a waiter is taken again with the same place.
take_ticket() {
  exec 8>~/wt/queue/new-$prio-$queued_at-$id && flock -n 8 && mv ~/wt/queue/new-$prio-$queued_at-$id "$ticket"
}
take_ticket || refuse "its queue ticket could not be made"
# A free worktree whose index.lock outlived its check is healed before use (check-runner2 w1, 2026-12-14 06:33:38: a check whose client
# went away was ended, a git in that worktree was killed with the check's scope, and its lock refused the next three checks with
# exit 97). The slot's own lock is held here, so no check runs in it: a lock older than %(stale)d s with no process inside the
# worktree is removed and logged. Otherwise the worktree is set aside (~/wt/badN, read by the queue) and the check takes another.
slot_ok() {
  [ -d ~/wt/w$1 ] || return 0
  lock=$(git -C ~/wt/w$1 rev-parse --path-format=absolute --git-path index.lock 2>/dev/null) || return 0
  [ -e "$lock" ] || return 0
  age=$(( $(date +%%s) - $(stat -c %%Y "$lock" 2>/dev/null || date +%%s) ))
  inside=$(python3 -c 'import os, sys
w = os.path.realpath(sys.argv[1])
n = 0
for p in os.listdir("/proc"):
    try:
        c = os.readlink("/proc/" + p + "/cwd") if p.isdigit() else ""
    except OSError:
        continue
    n += c == w or c.startswith(w + "/")
print(n)' ~/wt/w$1 8>&- 9>&-) || inside='an unknown number of'
  if [ "$inside" = 0 ] && [ "$age" -ge %(stale)d ] && rm -f "$lock"; then
    logger -t frostline-pr-check -- "worktree=w$1 removed a stale index.lock ($age s old, nothing running in the worktree)"
    echo "PR-CHECK runner $(hostname): worktree w$1: removed a stale index.lock ($age s old, nothing running in it)"
    return 0
  fi
  date +%%s > ~/wt/bad$1
  logger -t frostline-pr-check -- "worktree=w$1 set aside for %(aside)d s: index.lock $age s old, $inside processes in the worktree"
  echo "PR-CHECK runner $(hostname): worktree w$1 set aside for %(aside)d s: its index.lock is $age s old and $inside processes run in it; taking another"
  return 1
}
said=; failed=0
while :; do
  [ -e "$ticket" ] || take_ticket || { rm -f ~/wt/queue/new-$prio-$queued_at-$id; refuse "its queue ticket went away and could not be made again"; }
  if ! turn=$(python3 -c "$QUEUE" "$ticket" "$admit" "$n" %(spare)d %(reserve)d 8>&-); then
    failed=$((failed + 1))
    [ "$failed" -lt 5 ] || { rm -f "$ticket"; refuse "the queue could not be read 5 times running"; }
    echo "PR-CHECK runner $(hostname): queued: the queue could not be read ($failed of 5), trying again"
    sleep 2
    continue
  fi
  failed=0
  case "$turn" in
    "GO "[0-9]*)
      i=${turn#GO }
      exec 9>~/wt/lock$i
      if flock -n 9; then
        if slot_ok "$i"; then W=~/wt/w$i; break; fi
      fi
      exec 9>&- ;;
    *)
      [ "$turn" = "$said" ] || echo "PR-CHECK runner $(hostname): queued: $turn"
      said=$turn ;;
  esac
  # the client never writes: readable means it closed its end (it ended, or was stopped)
  if read -r -t 0 -u 3; then rm -f "$ticket"; exit 98; fi
  sleep 2
done
rm -f "$ticket"; exec 8>&-
echo "PR-CHECK runner admitted"
# When this slot's check started, before it builds anything: the janitor of another slot keeps every Go cache entry it may use.
date +%%s > ~/wt/started$i
wait_ms=$(( ($(date +%%s%%N) - queued_at) / 1000000 ))
queue_record="job=$id worktree=w$i wait_ms=$wait_ms"
logger -t frostline-pr-check -- "$queue_record"
# a worktree that cannot be set up says which step failed (git's own words are just above)
[ -d "$W" ] || git -C %(repo)s worktree add -q --detach "$W" "refs/check/$id" || refuse "worktree w$i: git worktree add failed"
cd "$W" || refuse "worktree w$i: cd failed"
git checkout -q -f --detach "refs/check/$id" || refuse "worktree w$i: git checkout failed"
git clean -q -ffdx || refuse "worktree w$i: git clean failed"
mkdir -p %(out)s || refuse "worktree w$i: mkdir %(out)s failed"
git -C %(repo)s update-ref -d "refs/check/$id"
echo "PR-CHECK runner $(hostname): commit $(git rev-parse HEAD) (this worktree, as it was when the check started) in $W"
# This user's temporary entries older than a day that nothing holds, and the Go build caches over their caps, go before each check;
# on a runner also the Go gate's unused tools, old checkouts in ~ and the runner repository's packs (pool_janitor.py --runner).
# The shared Go build cache loses nothing a running check in another slot may still open (see pool_janitor.py).
[ ! -f canon/ci/pool_janitor.py ] || python3 -B canon/ci/pool_janitor.py --runner --runner-repo %(repo)s --slot-dir ~/wt --slots "$n" --own-slot "$i" < /dev/null 3<&- 9>&- || echo "PR-CHECK janitor: failed; the check goes on"
# Keep sharing the runner by active check count. The higher allowance covers time spent waiting on child processes.
export FROSTLINE_PR_CHECK_WORKERS_PER_CPU=${FROSTLINE_PR_CHECK_WORKERS_PER_CPU:-1.5}
export FROSTLINE_PR_CHECK_RUNNER_SLOTS=$n
export FROSTLINE_PR_CHECK_MAX_WORKERS=${FROSTLINE_PR_CHECK_MAX_WORKERS:-12}
# Non-interactive Bash ignores SIGINT for asynchronous commands. Restore the default before Python starts.
FROSTLINE_PR_CHECK_ON_RUNNER=1 env --default-signal=INT python3 canon/ci/pr_check.py "$@" < /dev/null 9>&- &
pid=$!
# the caller closes stdin when it ends early: then the check is ended (fd 3: an & list without job control reads /dev/null)
{ cat <&3 > /dev/null 2>&1; kill -TERM $pid 2>/dev/null; } > /dev/null 2>&1 9>&- &
watch=$!
exec 3<&-
wait $pid; rc=$?
pkill -P $watch 2>/dev/null; kill $watch 2>/dev/null
# a whole check's time, for the queue's ETA: the last 200
if [ "$rc" -le 1 ]; then
  { tail -n 199 ~/wt/history 2>/dev/null || :; echo "$(date +%%s) $(( $(date +%%s) - $(cat ~/wt/started$i) )) $prio"; } > ~/wt/history.$$ &&
    mv ~/wt/history.$$ ~/wt/history
fi
exit $rc
'''


def runner_script():
    # a floor the caller sets (a test's FROSTLINE_PR_CHECK_DISK_FLOOR; 0 inside a check) is the spare, with nothing reserved
    given = os.environ.get('FROSTLINE_PR_CHECK_DISK_FLOOR')
    spare, reserve = (size_arg(given), 0) if given else (BUILD_SPARE, CHECK_DISK)
    return RUNNER_SCRIPT % {'per': CHECK_CPUS, 'repo': RUNNER_REPO, 'out': RUNNER_OUT, 'admit_cpus': ADMIT_CPUS,
                            'spare': spare, 'reserve': reserve,
                            'stale': STALE_LOCK_S, 'aside': BAD_SLOT_S,
                            'queue': RUNNER_QUEUE.strip('\n')}


def snapshot_commit():
    """Return HEAD for a clean tree, otherwise a snapshot of tracked and unignored files."""
    def git(*args, env=None):
        r = subprocess.run(['git', '-C', str(REPO)] + list(args), capture_output=True, text=True, env=env)
        return r.stdout.strip() if r.returncode == 0 else None
    index = git('rev-parse', '--git-path', 'index')
    head = git('rev-parse', 'HEAD')
    if not index or not head:
        return None
    index = Path(index) if os.path.isabs(index) else REPO / index
    with tempfile.TemporaryDirectory(prefix='fpc-snap-') as d:
        tmp_index = Path(d) / 'index'
        try:
            # copy2: the copy keeps the index's mtime, which git's racy-clean check compares files against. With a fresh mtime an edit of
            # the same size made in the second of the last index write looked clean and was left out (caught by test_test_impact).
            shutil.copy2(index, tmp_index)
        except OSError:
            pass                                  # a fresh index: git add hashes every file (slower, same tree)
        env = dict(os.environ, GIT_INDEX_FILE=str(tmp_index))
        if git('add', '-A', '.', env=env) is None:
            return None
        tree = git('write-tree', env=env)
    if not tree:
        return None
    if tree == git('rev-parse', f'{head}^{{tree}}'):
        return head
    who = dict(os.environ, GIT_AUTHOR_NAME='pr_check', GIT_AUTHOR_EMAIL='pr-check@localhost', GIT_COMMITTER_NAME='pr_check',
               GIT_COMMITTER_EMAIL='pr-check@localhost')        # a throwaway commit: it needs no identity of the box's user
    return git('commit-tree', tree, '-p', head, '-m', 'pr_check snapshot of the working tree', env=who)


RUNNER_OUT = '.pr-check-out'      # in the runner's worktree: the files --profile FILE / --record-durations write there, brought back here


def runner_outputs(args, a):
    """-> (args for the runner, {name: local path}): a file a flag writes is written in the runner's worktree and copied back here."""
    out, fetch, k = [], {}, 0
    files = {'--profile': a.profile, '--record-durations': a.record_durations, '--record-impact': a.record_impact or None}
    while k < len(args):
        x = args[k]
        flag = x.split('=', 1)[0]
        if flag in files and files[flag] not in (None, '-'):
            name = flag.strip('-')
            fetch[name] = str(Path(files[flag]).resolve()) if flag != '--record-durations' or files[flag] != str(DURATIONS_FILE) \
                else str(DURATIONS_FILE)
            out.append(f'{flag}={RUNNER_OUT}/{name}.json')
            if '=' not in x and k + 1 < len(args) and args[k + 1] == files[flag]:
                k += 1                                        # the value was its own argument
        else:
            out.append(x)
        k += 1
    return out, fetch


def _mkdirs(path):
    Path(path).mkdir(parents=True, exist_ok=True)
    return str(path)


def overlay_snapshot(og):
    """An overlay checkout sent to a runner -> (commit, base) or None. The runner gets one tree, as from a private clone: the public
    files of this worktree (as snapshot_commit takes them) and the files the ops side tracks, as they are on disk now. BASE is a commit
    whose tree is the public merge base's with the ops merge base's files laid in, parented on the public merge base; the commit's
    parent is BASE, and BASE goes to the runner as the main the check is measured against (FROSTLINE_PR_CHECK_MAIN), so its changed
    paths are this change's on both sides and not every ops file (each would look added, and every check would run as full).
    The ops objects must be readable here: fl-wt lists the ops clone's object folder in the public clone's alternates."""
    def git(*args, env=None, inp=None):
        r = subprocess.run(['git', '-C', str(REPO)] + list(args), capture_output=True, text=True, env=env, input=inp)
        return r.stdout.strip() if r.returncode == 0 else None
    mb, omb = merge_base(), ops_merge_base(og)
    head = snapshot_commit()
    ops_files = ops_git(og, 'ls-files', '-z')
    base_entries = ops_git(og, 'ls-tree', '-r', '-z', '--full-tree', omb) if omb else None
    if not (mb and omb and head and ops_files is not None and base_entries is not None):
        return None
    if base_entries and git('cat-file', '-e', base_entries.split('\0', 1)[0].split()[2]) is None:
        say(f'{RUNNER_MARK}the ops objects are not readable from this clone: run fl-wt check (it lists them in the alternates)')
        return None
    who = dict(os.environ, GIT_AUTHOR_NAME='pr_check', GIT_AUTHOR_EMAIL='pr-check@localhost', GIT_COMMITTER_NAME='pr_check',
               GIT_COMMITTER_EMAIL='pr-check@localhost')
    with tempfile.TemporaryDirectory(prefix='fpc-overlay-') as d:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(d) / 'base'))
        if git('read-tree', mb, env=env) is None:
            return None
        info = ''.join('%s %s\t%s\n' % (meta.split()[0], meta.split()[2], path)
                       for meta, path in (e.split('\t', 1) for e in base_entries.split('\0') if e))
        if git('update-index', '--add', '--index-info', env=env, inp=info) is None:
            return None
        base_tree = git('write-tree', env=env)
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(d) / 'head'))
        present = '\0'.join(f for f in ops_files.split('\0') if f and os.path.lexists(REPO / f))
        if git('read-tree', head, env=env) is None or (present and git('add', '-f', '--pathspec-from-file=-', '--pathspec-file-nul',
                                                                       env=env, inp=present) is None):
            return None
        tree = git('write-tree', env=env)
    if not base_tree or not tree:
        return None
    base = git('commit-tree', base_tree, '-p', mb, '-m', 'pr_check overlay base: public and ops merge bases', env=who)
    if not base:
        return None
    if tree == base_tree:
        return base, base
    sha = git('commit-tree', tree, '-p', base, '-m', 'pr_check snapshot of an overlay checkout', env=who)
    return (sha, base) if sha else None


def affected_selection(suites):
    """--affected -> ({suite: [stems]}, reasons), or (None, reasons) when every suite runs. Says what it chose and why."""
    snap = snapshot_commit()
    maps = ti().load_maps(IMPACT_DIR)
    best = None
    for f, m in maps:
        if subprocess.run(['git', '-C', str(REPO), 'cat-file', '-e', m['base'] + '^{commit}'], capture_output=True).returncode != 0:
            continue
        ch = ti().changes(REPO, m['base'], snap) if snap else None
        if ch is not None and (best is None or len(ch) < len(best[2])):
            best = (f, m, ch)
    if best is None:
        say(f'PR-CHECK affected: no dependency map in {IMPACT_DIR} whose base commit is here (record one: pr_check.py --record-impact); '
            f'every suite runs')
        return None, []
    f, m, ch = best
    test_files = {}
    for s in suites:
        units, scripts = split_tests(suite_tests_dir(s))
        test_files[s] = sorted(set(units) | {x.stem for x in scripts})
    sel, why = ti().select(m, ch, suites, test_files, ti().base_dirs(REPO, m['base']))
    n = sum(len(v) for v in (sel or {}).values())
    total = sum(len(v) for v in test_files.values())
    say(f'PR-CHECK affected: {len(ch)} paths differ from {m["base"][:12]} (map {f.name}, recorded {m.get("recorded")} on {m.get("host")}); '
        + ('every suite runs: ' + '; '.join(why) if sel is None else f'{n} of {total} test files selected'))
    for line in why[:12]:
        say('  ' + line)
    if len(why) > 12:
        say(f'  ... and {len(why) - 12} more')
    return sel, why


def runner_lines(stream, silence=RUNNER_SILENCE_S):
    pending = b''
    fd = stream.fileno()
    while True:
        if not select.select([fd], [], [], silence)[0]:
            raise TimeoutError('no runner heartbeat for %s s' % silence)
        chunk = os.read(fd, 65536)
        if not chunk:
            if pending:
                yield pending.decode(errors='replace')
            return
        *lines, pending = (pending + chunk).split(b'\n')
        for line in lines:
            yield line.decode(errors='replace') + '\n'


def wake_runners(hosts):
    hook = os.environ.get(RUNNER_WAKE_ENV)
    if hook is None:
        default = Path.home() / '.config/frostline/runner-wake'
        hook = str(default) if default.is_file() else ''
    if not hook:
        return
    try:
        rc = subprocess.run([hook, *hosts], stdin=subprocess.DEVNULL, timeout=RUNNER_WAKE_S).returncode
    except (OSError, subprocess.TimeoutExpired) as e:
        rc = type(e).__name__
    if rc != 0:
        say(f'{RUNNER_MARK}wake hook {hook}: {rc}; the check goes on')


MAIN_REF = 'refs/remotes/origin/main'
BUILDER_REF = 'refs/remotes/origin/build/main'   # canon/ci/rename_allow.json `builder`: the rename gate reads buildkit/ there
SEALED_FILE = 'canon/valtools/release-driver/canary/SEALED.json'
# the rename gate reads the sealed release's user checks at SEALED.json's main; a patch release (4.38.34.1) is sealed on a
# commit of github's release/alpha-<label> branch, which is not on main, so the runner is sent that commit here
SEALED_REF = 'refs/remotes/origin/sealed-main'
BUILDER_FETCH_S = 60


def refresh_sent_refs():
    """Fetch origin's main and build/main (into BUILDER_REF), which the runner is sent with the check. The check is measured
    against that main (MAIN_PIN), so one fetched long ago counted main's own commits as the change's (12-15, a88ff369e). The
    runner's rename gate reads the builder there, so a clone that had not fetched build/main since 11-23 failed every branch
    ("RENAME gate FAIL: 41 uses of removed names", 12-07). A clone with no origin keeps its refs; a fetch that fails keeps them
    too and says so."""
    if subprocess.run(['git', '-C', str(REPO), 'remote', 'get-url', 'origin'], capture_output=True).returncode:
        return
    # never a prompt: git asks for credentials (and ssh for a passphrase) on the terminal, not on stdin
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
    own_ssh = subprocess.run(['git', '-C', str(REPO), 'config', '--get', 'core.sshCommand'], capture_output=True, text=True).stdout.strip()
    if not (env.get('GIT_SSH_COMMAND') or env.get('GIT_SSH') or own_ssh):   # a clone's own ssh (a key, a proxy) is kept
        env['GIT_SSH_COMMAND'] = 'ssh -o BatchMode=yes'
    try:
        p = subprocess.Popen(['git', '-C', str(REPO), 'fetch', '-q', '--no-tags', '--no-write-fetch-head', '--no-auto-maintenance',
                              'origin', f'+refs/heads/main:{MAIN_REF}', f'+refs/heads/build/main:{BUILDER_REF}',
                              '+refs/heads/release/*:refs/remotes/origin/release/*'], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    except OSError as e:
        p, why = None, type(e).__name__
    if p:
        try:
            _, err = p.communicate(timeout=BUILDER_FETCH_S)
            why = (err.strip().splitlines() or [f'exit {p.returncode}'])[-1][:160] if p.returncode else None
        except subprocess.TimeoutExpired:
            p.terminate()   # SIGTERM first: git removes a ref lock it holds; a SIGKILL would leave it for every later fetch
            try:
                p.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                try:
                    p.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    pass   # a child of git that still holds the pipe: not this check's to wait for
            why = f'no answer in {BUILDER_FETCH_S} s'
    if why:
        say(f'{RUNNER_MARK}could not fetch origin main and build/main ({why}); the check is measured against this clone\'s main '
            'and the rename gate reads its build/main')


def sealed_main(rev):
    """The commit SEALED.json at REV names as the sealed main, when this clone has it (None otherwise)."""
    shown = subprocess.run(['git', '-C', str(REPO), 'show', f'{rev}:{SEALED_FILE}'], capture_output=True, text=True)
    try:
        commit = json.loads(shown.stdout)['main'] if shown.returncode == 0 else None
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(commit, str) or not re.fullmatch('[0-9a-f]{40}', commit):
        return None
    have = subprocess.run(['git', '-C', str(REPO), 'cat-file', '-e', f'{commit}^{{commit}}'], capture_output=True)
    return commit if have.returncode == 0 else None


def run_on_runner(host, args, fetch=None, *, allow_local=True):
    """Return the runner's exit status, or None when the caller may fall back locally."""
    refresh_sent_refs()
    hosts = runner_hosts(host)
    wake_runners(hosts)
    if len(hosts) == 1:
        return run_on_selected_runner(hosts[0], args, fetch, allow_local=allow_local)

    # Concurrent callers on this box should see the previous dispatch's worktree lock.
    state = Path.home() / '.local/state/frostline'
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'pr-check-dispatch.lock').open('a') as dispatch:
        fcntl.flock(dispatch, fcntl.LOCK_EX)
        selection = select_runner(hosts)
        if selection is None:
            return runner_unavailable(host, 'has no reachable pool members', allow_local)
        selected, preferred, load = selection
        say(f'{RUNNER_MARK}pool chose {selected} worktree {preferred}: {sum(1 for d in load.depths if d)} of its {load.slots} worktrees'
            f' busy, load {load.load:.1f} on {load.cpus} CPUs')
        return run_on_selected_runner(selected, args, fetch, allow_local=allow_local, preferred=preferred, dispatch=dispatch)


def runner_unavailable(host, reason, allow_local):
    if allow_local and not os.environ.get('FROSTLINE_PR_CHECK_REQUIRE_RUNNER'):
        say(f'{RUNNER_MARK}{host} {reason}; running here')
        return None
    say(f'PR-CHECK CANNOT RUN: runner {host} {reason}; use --local to run the full check here')
    return 2


def run_on_selected_runner(host, args, fetch, *, allow_local, preferred=0, dispatch=None):
    def unavailable(reason):
        return runner_unavailable(host, reason, allow_local)

    og = ops_git_dir()
    overlay = overlay_snapshot(og) if og else None
    sha = overlay[0] if overlay else (None if og else snapshot_commit())
    if not sha:
        return unavailable('could not snapshot this worktree' + (' and its ops files' if og else ''))
    ref = 'refs/check/%s-%d-%s' % (time.strftime('%Y%m%dT%H%M%S', time.gmtime()), os.getpid(), sha[:12])
    url = f'ssh://{host}/{RUNNER_REPO}'
    refspecs = [f'{sha}:{ref}']
    # main: --changed / --affected need the merge base there, and only as a fast-forward: a client with a stale main must not
    # move it back under the other clients' checks (12-15). build/main: the rename gate reads the builder from it
    for tracked in (MAIN_REF, BUILDER_REF):
        if subprocess.run(['git', '-C', str(REPO), 'rev-parse', '-q', '--verify', tracked], capture_output=True).returncode == 0:
            refspecs.append(f'{"" if tracked == MAIN_REF else "+"}{tracked}:{tracked}')
    sealed = sealed_main(sha)
    if sealed:
        refspecs.append(f'+{sealed}:{SEALED_REF}')
    t0 = time.time()
    try:
        push = subprocess.run(['git', '-C', str(REPO), 'push', '-q', '--porcelain', '--no-verify', url] + refspecs,
                              capture_output=True, text=True, timeout=105,
                              env=dict(os.environ, GIT_SSH_COMMAND=shlex.join(RUNNER_SSH)))
    except subprocess.TimeoutExpired:
        return unavailable('git push timed out after 105 s')
    refused = [line.split('\t') for line in push.stdout.splitlines() if line.startswith('!')]
    if push.returncode != 0 and not (refused and all(r[1:2] == [f'{MAIN_REF}:{MAIN_REF}'] for r in refused)):   # main moved on there
        detail = (push.stderr.strip().splitlines() or [f'exit {push.returncode}'])[-1][:160]
        return unavailable(f'unreachable (git push: {detail})')
    script = runner_script()
    prio = check_priority()
    main_sha = subprocess.run(['git', '-C', str(REPO), 'rev-parse', '-q', '--verify', f'{MAIN_REF}^{{commit}}'],
                              capture_output=True, text=True).stdout.strip()   # pushed above: the main this check is measured against
    if overlay:   # measured against the public and ops merge bases together (overlay_snapshot)
        main_sha = overlay[1]
    sent = dict(os.environ, **({MAIN_PIN_ENV: main_sha} if re.fullmatch(r'[0-9a-f]{40}', main_sha) else {}))
    remote = ' '.join(runner_env(sent) + ['bash -c']) + ' ' + shlex.quote(script) + ' pr-check-runner ' + ' '.join(
        shlex.quote(x) for x in [ref.split('/', 2)[2], str(preferred), str(prio)] + list(args))
    p = subprocess.Popen([*RUNNER_SSH, host, remote],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    started = False
    where = None
    try:
        for line in runner_lines(p.stdout):
            mark = line.rstrip()
            if mark == RUNNER_HEARTBEAT:
                continue
            if dispatch is not None and (mark == RUNNER_ADMITTED or (mark.startswith(RUNNER_MARK) and ': queued: ' in mark)):
                fcntl.flock(dispatch, fcntl.LOCK_UN)
                dispatch = None
            if mark == RUNNER_ADMITTED:
                continue
            if not started and line.startswith(RUNNER_MARK) and ': commit ' in line:
                started = True
                where = line.rstrip().rsplit(' in ', 1)[-1]
                line = line.rstrip('\n') + f' (pushed in {time.time() - t0:.0f}s)\n'
            sys.stdout.write(line)
            sys.stdout.flush()
        rc = p.wait()
    except TimeoutError as e:
        say(f'{RUNNER_MARK}{host}: {e}; nothing from it counts. Run it again.')
        p.terminate()
        return 2
    finally:
        if p.poll() is None:              # this run is ending early (SIGTERM, Ctrl-C): closing stdin ends the check on the runner
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
    if not started:
        return unavailable(f'did not start the check (ssh exit {rc})')
    if rc == 255:
        say(f'{RUNNER_MARK}{host}: the connection was lost during the check; nothing from it counts. Run it again.')
        return 2
    for name, local in (fetch or {}).items():      # what the check wrote there (a file a failed run did not write is not there)
        r = subprocess.run([*RUNNER_SSH, host, f'cat {shlex.quote(where)}/{RUNNER_OUT}/{name}.json'], capture_output=True)
        if r.returncode == 0 and r.stdout:
            Path(local).write_bytes(r.stdout)
            say(f'{RUNNER_MARK}{host}: {name} copied to {local}')
    return rc if rc in (0, 1, 2) else 2


def main(argv=None):
    global MAIN_PIN
    pin = os.environ.pop(MAIN_PIN_ENV, '')   # never a test's: only this process and the ratchets it names (pinned) read it
    MAIN_PIN = pin if re.fullmatch(r'[0-9a-f]{40}', pin) else None
    ap = argparse.ArgumentParser(description='Pull-request check: lint and the CLI unit tests.')
    ap.add_argument('--fast', action='store_true',
                    help='compile and lint changed Python, gofmt changed Go, check the CLI quality baseline when a CLI file changed, '
                         'run matching unittest modules and ratchets without a slot; '
                         'returns 124 if selected modules need the full check')
    ap.add_argument('--lint', action='store_true', help='lint only')
    ap.add_argument('--tests', action='store_true', help='tests only')
    ap.add_argument('--suite', action='append', metavar='DIR',
                    help='run only this suite (a folder holding tests/, relative to the repo root); repeatable')
    ap.add_argument('--only', action='append', metavar='TEST_FILE',
                    help='with --suite: only this test file (test_name, no .py); repeatable. Takes no slot and is not the check of record')
    ap.add_argument('--part', choices=PARTS, metavar='NAME',
                    help='run one part of the whole check, as one job of pr-check.yml does; --parts lists them')
    ap.add_argument('--parts', action='store_true', help='list the parts of the whole check')
    ap.add_argument('--receipt', metavar='FILE', help='with --part: add a line `ran=...` to FILE, what this part ran (for --verdict)')
    ap.add_argument('--verdict', metavar='JSON',
                    help="the workflow's last job: pass only when JSON, GitHub's record of the part jobs, says that every part passed and none is missing")
    ap.add_argument('--lock-wait', type=int, default=0, metavar='S',
                    help=f'how long to wait for one of the {SLOTS} slots (default {SLOT_WAIT} s)')
    ap.add_argument('--wait', action='store_true',
                    help=f'queue and run with the output in a log file, then print at most {WAIT_LINES} lines: PASS or FAIL, the failing tests, the log path')
    ap.add_argument('--log', metavar='FILE', help='with --wait: the log file (default: $TMPDIR/pr-check-HEAD-TIME.log)')
    ap.add_argument('--changed', action='store_true',
                    help='tests only, and only the test files the diff from origin/main can affect (they name a changed file, or one that '
                         'does). For iterating: takes no slot, is not the check of record, and a change it cannot connect to a test is not tested')
    ap.add_argument('--record-durations', nargs='?', const=str(DURATIONS_FILE), metavar='FILE',
                    help='after a passing run of every suite: write the seconds each test file took (default canon/ci/test_durations.json); '
                         'the next runs cut their jobs by it')
    ap.add_argument('--profile', nargs='?', const='-', metavar='FILE',
                    help='after the tests: print the 30 slowest tests (wall and CPU seconds) and the 10 longest jobs; with FILE, write all of them there as JSON')
    ap.add_argument('--inventory', nargs='?', const='-', metavar='FILE',
                    help='list every test id each suite would run (the loader the check itself uses, one process per file), as JSON on stdout or in FILE; runs nothing')
    ap.add_argument('--_inventory', nargs='+', metavar='X', help=argparse.SUPPRESS)   # NAMES...: print their test ids
    ap.add_argument('--_units', nargs='+', metavar='X', help=argparse.SUPPRESS)   # RESULT.json NAMES...: the test process
    ap.add_argument('--affected', action='store_true',
                    help='lint, and only the test files whose recorded trace touched a path that differs from the dependency map\'s base '
                         '(canon/ci/test_impact.py); every suite when no map fits. For iterating: takes no slot, not the check of record')
    ap.add_argument('--record-impact', nargs='?', const='', metavar='FILE',
                    help=f'run under strace and write the dependency map --affected reads (default {IMPACT_DIR}/BASE.json); needs strace')
    routing = ap.add_mutually_exclusive_group()
    routing.add_argument('--runner', metavar='HOSTS',
                         help=f'run this working tree on an SSH host, a comma-separated list, or check-pool (also ${RUNNER_ENV}; full checks on dev-box default to check-pool)')
    routing.add_argument('--local', action='store_true',
                         help='run on this host, overriding the default runner and its environment setting')
    a = ap.parse_args(argv)
    if a.parts:
        print('\n'.join(PARTS))
        return 0
    if a.verdict is not None:
        return say_verdict(a.verdict)
    kind, share, shares = PARTS[a.part] if a.part else ('', 1, 1)
    if a.part and (a.lint or a.tests or a.suite or a.only or a.changed or a.affected or a.fast or a.record_durations or a.record_impact is not None):
        ap.error('--part is one part of the whole check: it goes with none of --lint, --tests, --suite, --only, --changed, --affected, --fast, '
                 '--record-durations and --record-impact')
    a.lint = a.lint or kind == 'lint'
    # Both are read once: a check that a test of this check starts has its own supervisor and waiter, or none.
    supervisor, waiter = os.environ.pop(SUPERVISOR_ENV, None), os.environ.pop(WAITER_ENV, None)
    if supervisor:
        end_with_supervisor(int(supervisor))
        own = own_cgroup()
        if own and own.endswith('/%s.scope' % scope_unit(int(supervisor))):
            CHECK_CGROUP[:] = [own]
    if waiter:
        when_process_ends(int(waiter), lambda: os.kill(os.getpid(), signal.SIGTERM))
    if a.wait:
        return wait_run(sys.argv[1:] if argv is None else list(argv))
    if a.fast:
        turn = local_turn()
        if turn is None:
            return 2
        with turn:
            return fast_check(SUITES, quality=True)
    full = not (a.lint or a.suite or a.only or a.changed or a.affected or a._units or a._inventory
                or a.inventory is not None)
    if full and not (os.environ.get('FROSTLINE_PR_CHECK_ON_RUNNER') or os.environ.get('FROSTLINE_PR_CHECK_BUDGET_HELD')):
        # computed where the pull request can be read (a runner has no GitHub credentials), said again after the verdict
        WARNINGS[:] = merge_warnings() + new_core_warnings()
        for line in WARNINGS:
            say(line)
    fast_done = os.environ.pop('FROSTLINE_PR_CHECK_FAST_DONE', None)
    # the box's build-route refusal (build_route.py), forwarded to its runner as a word and to no test: the verdict folds it in
    build_route = BUILD_ROUTE_RUNNER_LINE if os.environ.pop(BUILD_ROUTE_ENV, None) == 'refused' else None
    if full and not (os.environ.get('FROSTLINE_PR_CHECK_ON_RUNNER') or os.environ.get('FROSTLINE_PR_CHECK_BUDGET_HELD')
                     or os.environ.get('FROSTLINE_KIT_RELEASE')):
        build_route = build_route_refusal()
        if build_route:
            say(build_route)
            WARNINGS.append(build_route)          # said again after the verdict
    devbox_full = full and os.uname().nodename.split('.', 1)[0] == 'dev-box'
    runner = None if a.local else (a.runner or os.environ.get(RUNNER_ENV) or ('check-pool' if devbox_full else None))
    if full and not (a.part or fast_done or runner or any(map(os.environ.get, ('FROSTLINE_PR_CHECK_ON_RUNNER', 'FROSTLINE_PR_CHECK_BUDGET_HELD')))):
        # the same scope as below, so that a change to a doc is not refused for want of Chrome
        reach, chosen, _why = check_scope(changed_paths(os.environ.get('FROSTLINE_CLI_QUALITY_BASE')), SUITES)
        lacks = box_lacks(SUITES if chosen is None else list(chosen), lint=not a.tests, go=reach != 'light')
        if lacks:
            say(f'PR-CHECK CANNOT RUN: this machine lacks {lacks}. Nothing was tested.')
            return 2
    if full and not (a.part or fast_done or os.environ.get('FROSTLINE_PR_CHECK_ON_RUNNER')):   # the lint part runs it for the others
        turn = local_turn()
        if turn is None:
            return 2
        with turn:   # only the pre-check: a check sent to a runner waits in the runner's queue without it
            rc = fast_check(SUITES)
        if rc not in (0, 124):
            return rc
    if runner and not os.environ.get('FROSTLINE_PR_CHECK_ON_RUNNER') and not (a._units or a._inventory or a.inventory is not None):
        raw = sys.argv[1:] if argv is None else list(argv)
        args, k = [], 0
        while k < len(raw):
            if raw[k] == '--runner':
                k += 2
                continue
            if not raw[k].startswith('--runner='):
                args.append(raw[k])
            k += 1
        args, fetch = runner_outputs(args, a)
        try:
            runner_hosts(runner)
        except ValueError as exc:
            ap.error(str(exc))
        if build_route:
            os.environ[BUILD_ROUTE_ENV] = 'refused'
        try:
            rc = run_on_runner(runner, args, fetch, allow_local=not devbox_full)
        finally:
            os.environ.pop(BUILD_ROUTE_ENV, None)
        if rc is not None:
            return rc
    if a._units:
        return run_units(a._units[0], a._units[1:])
    if a._inventory:
        return list_units(a._inventory)
    if a.only and not a.suite:
        say('PR-CHECK CANNOT RUN: --only needs --suite DIR')
        return 2
    do_lint = a.lint or not (a.tests or a.suite or a.part)
    do_tests = a.tests or bool(a.suite) or not a.lint
    suites = a.suite or SUITES
    unknown = [s for s in suites if not suite_tests_dir(s).is_dir()]
    if unknown:
        say('PR-CHECK CANNOT RUN: no tests folder in: ' + ', '.join(unknown) + '. Known suites: ' + ', '.join(SUITES))
        return 2
    only = [re.sub(r'\.py$', '', os.path.basename(o)) for o in a.only or []]
    if a.inventory is not None:
        if kind in SUITE_PARTS:
            mine, _whole = deal_files(part_suites(kind, suites), None, share, shares)
            suites, only = list(mine), mine
        inv = inventory(suites, only)
        text = json.dumps({'suites': inv, 'tests': sum(len(v) for d in inv.values() for v in d['unittest'].values()),
                           'scripts': sum(len(d['scripts']) for d in inv.values())}, indent=1)
        if a.inventory == '-':
            print(text)
        else:
            Path(a.inventory).write_text(text + '\n')
        return 0
    picked = None
    if a.affected:
        if a.only or a.lint or a.changed or a.record_impact is not None:
            say('PR-CHECK CANNOT RUN: --affected does not go with --only, --lint, --changed or --record-impact')
            return 2
        sel, why = affected_selection(suites)
        if sel is not None:
            picked = sel
            suites = [s for s in suites if s in sel]
            only = sorted({n for names in sel.values() for n in names})
            if not suites:
                if do_lint:
                    rc = lint(dict(os.environ))
                    if rc:
                        return rc
                say('PR-CHECK PASS 0s (--affected: no test file can be affected; not the check of record)')
                return 0
    if a.record_impact is not None:
        if not ti().strace_available():
            say('PR-CHECK CANNOT RUN: --record-impact needs strace (sudo apt-get install -y strace)')
            return 2
    if a.changed:
        if a.only or a.lint:
            say('PR-CHECK CANNOT RUN: --changed does not go with --only or --lint')
            return 2
        paths = changed_paths()
        if paths is None:
            say('PR-CHECK CANNOT RUN: --changed needs git and a merge base with origin/main or main')
            return 2
        picked = affected_tests(paths, suites)
        suites = [s for s in suites if s in picked]
        only = sorted({n for names in picked.values() for n in names})
        do_lint, do_tests = False, True
        say('PR-CHECK changed: %d files differ from the merge base; %d test files selected in %d suites%s' % (
            len(paths), len(only), len(suites), ' (' + ', '.join('%s %d' % (s, len(picked[s])) for s in suites) + ')' if suites else ''))
        if not suites:
            say('PR-CHECK PASS 0s (--changed: nothing to run; not the check of record)')
            return 0
    if (a.part or not full) and not os.environ.get('FROSTLINE_PR_CHECK_BUDGET_HELD'):   # a whole check asked above, before its pre-check
        lacks = box_lacks(part_suites(kind, suites) if kind in SUITE_PARTS else suites if do_tests and not kind else (),
                          lint=do_lint, go=kind.startswith('go'))
        if lacks:
            say(f'PR-CHECK CANNOT RUN: this machine lacks {lacks}. Nothing was tested.')
            return 2
    if do_tests and not os.environ.get('FROSTLINE_PR_CHECK_BUDGET_HELD'):
        short = short_of_disk([tempfile.gettempdir(), SHORT_PARENT], build=[Path.home(), REPO])
        if short:
            say(f'PR-CHECK CANNOT RUN: only {human(short[0])} is free on {short[1]} and a check needs {human(short[2])} free to start. '
                f'Nothing was tested. Free space (python3 canon/ci/pool_janitor.py cleans this user\'s old temporary entries and the Go build '
                f'cache; frostline gc the kit\'s own records) and run it again.')
            return 2
        brc = budgeted(sys.argv[1:] if argv is None else list(argv), fast_checked=full)
        if brc is not None:
            return brc
    scope, scoped = None, None
    if full and do_tests and kind in ('', *SUITE_PARTS) and a.record_durations is None and a.record_impact is None and not os.environ.get('FROSTLINE_KIT_RELEASE'):
        name, sel, why = check_scope(changed_paths(os.environ.get('FROSTLINE_CLI_QUALITY_BASE')), suites)   # fast_check's base
        if sel is None:
            say(f'PR-CHECK scope full: {why}')
        else:
            scope, scoped = name, sel
            suites = [s for s in suites if s in sel]
            whole = [s for s in suites if sel[s] is None]
            named = {s: sel[s] for s in suites if sel[s] is not None}
            say(f'PR-CHECK scope {scope}: {why}; whole suites: {", ".join(whole) or "none"}; by name: '
                + (', '.join(f'{s} {len(v)}' for s, v in named.items()) or 'none'))
    whole, ran = [], []                           # what the parts that share this one's work have between them, and what this one ran of it
    if kind in SUITE_PARTS:
        scoped, whole = deal_files(part_suites(kind, suites), scoped, share, shares)
        suites = list(scoped)
        say(f'PR-CHECK part {a.part}: {sum(map(len, scoped.values()))} of {len(whole)} test files'
            + ('' if suites else ': nothing to do, the other parts have them all' if whole else ': nothing to do: this change needs no Python test'))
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
    turn = local_turn() if do_lint and not do_tests else None   # held until this process ends
    if do_lint and not do_tests and turn is None:
        return 2
    t0 = time.time()
    parent = tempfile.gettempdir()
    stale = sweep_stale(parent)
    if stale:
        say(f'PR-CHECK temp: removed {stale} folders of earlier runs that were killed before they could clean up')
    given = os.environ.get('FROSTLINE_PR_CHECK_RUN_DIR')   # made by the budget's supervisor, which removes it after the scope
    scratch = given if given and os.path.isdir(given) else tempfile.mkdtemp(prefix=RUN_PREFIX, dir=parent)
    reruns, left = [], []
    go = None
    try:
        if not given:
            (Path(scratch) / 'owner.pid').write_text('%d\n' % os.getpid())
        lint_tmp = Path(scratch) / 'lint'
        lint_tmp.mkdir()
        env = dict(os.environ, TMPDIR=str(lint_tmp), TEMP=str(lint_tmp), TMP=str(lint_tmp), FROSTLINE_PR_CHECK_SLOT_HELD='1')
        env.pop('FROSTLINE_PR_CHECK_SHORT_DIR', None)
        env.pop('FROSTLINE_PR_CHECK_RUNNER_SLOTS', None)  # fixture checks have their own slot directory and default capacity
        env.pop('FROSTLINE_PR_CHECK_RUN_DIR', None)   # this run's folder: a nested check a test starts makes its own (inside this budget)
        env.pop(RUNNER_ENV, None)                    # a local fallback must also keep nested fixture checks local
        env.pop('FROSTLINE_PR_CHECK_REQUIRE_RUNNER', None)
        env['FROSTLINE_PR_CHECK_DISK_FLOOR'] = '0'   # this run passed the floor: a fixture check a test starts is not the box's to refuse
        test_env = env
        tools = test_tools() if do_tests and kind in ('', *SUITE_PARTS) else None   # (the Go gate brings its own)
        if tools:
            try:
                test_env = tools.provide(env, suites, scoped or only or None)   # before the Go gate: a check that cannot run says so at once
            except tools.Missing as e:
                say(f'PR-CHECK CANNOT RUN: {e}. Nothing was tested.')
                return 2
            except tools.Broken as e:   # this tree's sources, not the box: a product failure the canary bisects
                say(f'PR-CHECK FAIL: a test tool built from this tree: {e}. Nothing else was tested.')
                return 1
        # this check's own worker count (the caller's, or the pool's for a loaded runner) is not its tests': a fixture check one starts
        # sizes itself, and the runner tests read exactly what a check forwards
        test_env = {k: v for k, v in test_env.items() if k != 'FROSTLINE_PR_CHECK_WORKERS'}
        beside = lab_free = None
        if kind.startswith('go'):
            raced = Path(scratch) / 'raced.json'
            rc = max(rc, go_check(env, do_lint=False, do_tests=True, part=a.part, ran=raced if kind == 'go-race' else None))
            if raced.is_file():
                got = json.loads(raced.read_text())
                whole, ran = got['all'], got['ran']
        elif (do_lint or do_tests) and kind not in SUITE_PARTS and not (a.suite or a.only or a.changed or a.affected):
            plan = go_plan(env, do_lint=do_lint, do_tests=do_tests) if do_lint and do_tests and a.record_impact is None else None
            if plan and overlap_room(go_tools().memory_headroom()):
                say('PR-CHECK Go gate runs beside the suites')
                beside = go = GoBeside(*plan)
            else:
                rc = max(rc, go_check(env, do_lint=do_lint, do_tests=do_tests, part=kind and a.part))
        if do_lint:
            rc = max(rc, lint(env))
        if kind == 'lint':
            fast = fast_check(SUITES)
            rc = max(rc, 0 if fast == 124 else fast)   # 124: it ran out of its 15 s, and the Python parts run those modules
        if do_tests and kind in ('', 'python') and share == 1 and not (a.suite or a.only or a.changed or a.affected):
            lab_free = start_canary_lab_free(env, scratch)
        if do_tests and not kind.startswith('go'):
            if a.record_impact is not None:
                target = a.record_impact or str(IMPACT_DIR / f'{ti().base_commit(REPO)[0]}.json')
                TRACE['dir'] = tempfile.mkdtemp(prefix='fpc-trace-', dir=os.path.dirname(os.path.abspath(target)) if a.record_impact
                                                else _mkdirs(IMPACT_DIR))
                TRACE['git_dirs'] = ti().git_dirs(REPO)
            try:
                trc, reruns, left = tests(suites, test_env, scratch, scoped or only, own_slot=bool(slot) or bool(os.environ.get('FROSTLINE_PR_CHECK_SLOT_HELD')),
                                          record=a.record_durations, profile=a.profile,
                                          record_impact=target if a.record_impact is not None else None, enforce_skips=bool(a.part))
            finally:
                if TRACE['dir']:
                    force_rmtree(TRACE['dir'])
            ran = RAN
            gates = max(rc, beside.wait() if beside else 0)     # before the leftover verdict and the scratch's removal: the gate writes there
            gates = max(gates, finish_canary_lab_free(lab_free))
            if SHORT_OF_DISK and not gates:   # nothing else of this run failed: the refused tests make it no verdict
                say(SHORT_OF_DISK[0])
                trc = 2
            rc = max(gates, trc)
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
        if go:
            go.stop()
        kill_side()                # the lab-free canary when a SystemExit (Ctrl-C/SIGTERM/SIGHUP) skipped finish_canary_lab_free
        force_rmtree(scratch)      # every way out: pass, fail, Ctrl-C, SIGTERM or SIGHUP (raised as SystemExit below)
        if _short['made'] and _short['dir']:
            force_rmtree(_short['dir'])
        if slot:
            slot[0].close()
    if reruns:
        say(f'PR-CHECK RERUN-PASSED: {len(reruns)} tests failed, then passed when run again alone. Each is a bug to report '
            f'to the lane that owns the test (a test must not depend on how busy the box is):')
        for suite, name in reruns:
            say(f'  RERUN-PASSED {suite}: {name}')
        warn_second_tries(reruns)
    if build_route:   # the whole check ran, so the change gets its results; it does not pass without its lab 3 receipt
        say(build_route)
        rc = max(rc, 1)
    verdict = {0: 'PASS', 1: 'FAIL', 2: 'CANNOT RUN'}[rc]
    tail = f' rerun_passed={len(reruns)}' if reruns else ''
    if not only:
        scope, words = scope_words(scope, full and not kind.startswith('go'))
        tail += words + (f' part={a.part} (one of {len(PARTS)})' if a.part else '')
    if only:
        tail += ' (--affected: ' if a.affected else ' (--changed: ' if picked is not None else ' (--only: '
        tail += 'not the check of record)'
    if VERDICT_NOTES:
        tail += ''.join(f' ({n})' for n in VERDICT_NOTES)
    say(f'PR-CHECK {verdict} {time.time() - t0:.0f}s{tail}' + (f' (+{t0 - t_all:.0f}s in the queue)' if t0 - t_all >= 1 else ''))
    if a.receipt and shares > 1:
        with open(a.receipt, 'a') as f:
            f.write(f'ran={receipt(whole, ran)}\n')
    if os.environ.get('FROSTLINE_PR_CHECK_ON_RUNNER') == '1' and not only and not a.part:
        head = subprocess.run(['git', '-C', str(REPO), 'rev-parse', '-q', '--verify', 'HEAD'], capture_output=True, text=True).stdout.strip()
        record_verdict(Path.home() / 'wt' / 'verdicts.jsonl', verdict, time.time() - t0, scope, reruns, head or None)
    return rc


# What the pool's checks cost it beyond their own time: on a runner each whole check appends one line, so the operator can count
# the checks that failed or reran a test the box's load failed (2026-12-14: the admission number was chosen by checks an hour,
# and a load-failed check is one more check). The last VERDICTS_KEEP lines are kept.
VERDICTS_KEEP = 2000


def record_verdict(path, verdict, seconds, scope, reruns, commit=None):
    """Append {t, verdict, seconds, scope, commit, rerun_passed: [suite: test]} to PATH; never fails the check. The commit lets a
    post-merge check of main be found again with its scope (release, full, light, ...)."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({'t': int(time.time()), 'verdict': verdict, 'seconds': round(seconds), 'scope': scope or 'full',
                           'commit': commit, 'rerun_passed': [f'{suite}: {name}' for suite, name in reruns]}, sort_keys=True)
        with open(path, 'a+') as ledger:
            fcntl.flock(ledger, fcntl.LOCK_EX)
            ledger.seek(0)
            lines = ledger.read().splitlines()[-(VERDICTS_KEEP - 1):] + [line]
            ledger.seek(0)
            ledger.truncate()
            ledger.write('\n'.join(lines) + '\n')
    except (OSError, ValueError) as e:
        say(f'PR-CHECK verdict ledger not written: {e}')


SECOND_TRIES_SAID = 9   # GitHub keeps ten warnings of a step and drops the rest: the tenth says how many more


def warn_second_tries(reruns):
    """On GitHub, a warning on the pull request for each test that passed only at its second try. Its part stays green, and the
    log alone said so: 94 such passes in 400 runs went by unread, one of them a fault of the product (MEASURED 2026-12-23). At most
    SECOND_TRIES_SAID, then one line with how many more. Never a reason for red."""
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        return
    for suite, name in reruns[:SECOND_TRIES_SAID]:
        script = name.removeprefix('script ')
        path = suite_tests_dir(suite) / (script if script != name else name.partition('.')[0] + '.py')
        try:
            lines = path.read_text(errors='replace').splitlines()
        except OSError:
            lines = []
        test = re.compile(rf'\s*(?:async )?def {re.escape(name.rpartition(".")[2])}\(')
        line = next((n for n, text in enumerate(lines, 1) if test.match(text)), 1)
        say(f'::warning file={path.relative_to(REPO)},line={line},title=Passed only at the second try::{name} failed, then passed when run '
            'again alone. The check stays green, but the test has a fault, or the code under it.')
    if len(reruns) > SECOND_TRIES_SAID:
        say(f'::warning title=Passed only at the second try::and {len(reruns) - SECOND_TRIES_SAID} more: look for RERUN-PASSED in the log')


def terminate(signum, _frame):
    raise SystemExit(128 + signum)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGHUP, terminate)
    rc = main()
    for line in WARNINGS:
        say(line)
    sys.exit(rc)
