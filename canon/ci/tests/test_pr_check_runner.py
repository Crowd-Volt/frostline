"""`pr_check.py --runner HOST` runs the same check on another box (2026-11-22, check-speed). What must hold: the check that runs there is
this worktree exactly as it is (an uncommitted edit and an untracked file included, an ignored file not), its output comes back line by
line and its exit status is this run's, and a runner that cannot be reached means the check runs here and says so.
A fake `ssh` on PATH runs the remote command on this box with HOME set to a folder of the test, so `~/fl.git` is a bare repository there."""
import fcntl
import importlib.util
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SRC = Path(os.environ.get('FL_PR_CHECK_SRC') or Path(__file__).resolve().parents[1] / 'pr_check.py')
_spec = importlib.util.spec_from_file_location('pr_check_forwarded', SRC)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
# What a check forwards to a runner comes from its caller's environment (merge-captain sets FROSTLINE_PR_CHECK_WORKERS, the canary
# FROSTLINE_PORT_RANGE, a release line FROSTLINE_KIT_RELEASE): the tests here clear all of it and name what they forward.
FORWARDED = _mod.RUNNER_FORWARD_ENV

FAKE_SSH = r'''#!/bin/sh
# ssh [-o X]... HOST COMMAND: runs COMMAND here with the runner's HOME; FL_FAKE_SSH_DOWN=1 is a host that cannot be reached
while [ "$1" = "-o" ]; do shift 2; done
[ "${FL_FAKE_SSH_DOWN:-}" = 1 ] && { echo "ssh: connect to host $1 port 22: No route to host" >&2; exit 255; }
case "$1" in
    second-host) FL_RUNNER_HOME=$FL_SECOND_RUNNER_HOME ;;
    lost-host) exit 255 ;;
esac
shift
echo "$*" >> "$FL_FAKE_SSH_LOG"
cd "$FL_RUNNER_HOME" && HOME="$FL_RUNNER_HOME" exec sh -c "$*"
'''

# logger(1) on PATH for the runner: the queue record goes to this test's file, never to the box's journal (a check that ran these tests
# on a pool runner put 1,949 fake records among its 116 real ones, 12-11)
FAKE_LOGGER = '''#!/bin/sh
echo "$*" >> "$FL_RUNNER_HOME/journal"
'''

PASSING = '''
import os, unittest
class T(unittest.TestCase):
    def test_sees_the_worktree_as_it_is(self):
        self.assertEqual(os.environ.get('FROSTLINE_PR_CHECK_ON_RUNNER'), '1')
        self.assertNotIn('FROSTLINE_PR_CHECK_RUNNER_SLOTS', os.environ)
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, 'value.txt')) as f:
            self.assertEqual(f.read().strip(), 'uncommitted')
        self.assertTrue(os.path.exists(os.path.join(here, 'untracked.txt')))
        self.assertFalse(os.path.exists(os.path.join(here, 'ignored.txt')))
'''

FAILING = '''
import unittest
class T(unittest.TestCase):
    def test_fails(self):
        self.fail('planted')
'''


def setUpModule():
    # an operator's own wake hook must never run from these tests, in this process or in the ones they start
    patcher = patch.dict(os.environ, {'FROSTLINE_PR_CHECK_RUNNER_WAKE': ''})
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


class Runner(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.repo = self.root / 'repo'
        (self.repo / 'canon/ci').mkdir(parents=True)
        (self.repo / 'canon/ci/pr_check.py').write_text(SRC.read_text())
        (self.repo / 'canon/ci/suites.json').write_text('{"public": {"suites": [], "lint_roots": []}}')
        tests = self.repo / 's/tests'
        tests.mkdir(parents=True)
        (tests / 'test_here.py').write_text(PASSING)
        (tests / 'value.txt').write_text('committed\n')
        (self.repo / '.gitignore').write_text('ignored.txt\n')
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        (self.bin / 'ssh').write_text(FAKE_SSH)
        (self.bin / 'ssh').chmod(0o755)
        (self.bin / 'logger').write_text(FAKE_LOGGER)
        (self.bin / 'logger').chmod(0o755)
        self.runner_home = self.root / 'runner'
        self.runner_home.mkdir()
        self.ssh_log = self.root / 'ssh.log'
        self.git('init', '-q', '-b', 'main', str(self.repo), cwd=self.root)
        self.git('add', '-A')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', 'base')
        self.git('init', '-q', '--bare', str(self.runner_home / 'fl.git'), cwd=self.root)
        (tests / 'value.txt').write_text('uncommitted\n')            # the check must see these as they are now
        (tests / 'untracked.txt').write_text('new\n')
        (tests / 'ignored.txt').write_text('never shipped\n')
        self.env = dict(os.environ, PATH=f'{self.bin}{os.pathsep}{os.environ["PATH"]}', FL_RUNNER_HOME=str(self.runner_home),
                        FL_FAKE_SSH_LOG=str(self.ssh_log), FROSTLINE_PR_CHECK_BUDGET='off',
                        FROSTLINE_PR_CHECK_SLOT_DIR=str(self.root / 'slots'), FROSTLINE_PR_CHECK_SHORT_PARENT=str(self.root),
                        FROSTLINE_PR_CHECK_DURATIONS_CACHE=str(self.root / 'cache.json'),
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        for k in ('FROSTLINE_PR_CHECK_SLOT_HELD', 'FROSTLINE_PR_CHECK_BUDGET_HELD', 'FROSTLINE_PR_CHECK_RUN_DIR', 'FROSTLINE_PR_CHECK_RUNNER',
                  'FROSTLINE_PR_CHECK_ON_RUNNER', 'FROSTLINE_PR_CHECK_SPLIT_S', 'FROSTLINE_PR_CHECK_REQUIRE_RUNNER', *FORWARDED):
            self.env.pop(k, None)

    def git(self, *args, cwd=None):
        subprocess.run(['git'] + list(args), cwd=cwd or self.repo, check=True, capture_output=True,
                       env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1'))

    def status(self):
        return subprocess.run(['git', 'status', '--porcelain'], cwd=self.repo, capture_output=True, text=True, env=self.env).stdout

    def check(self, *args, **env):
        r = subprocess.run([sys.executable, '-B', str(self.repo / 'canon/ci/pr_check.py')] + list(args), cwd=self.repo,
                           env=dict(self.env, **env), capture_output=True, text=True, timeout=180)
        return r.returncode, r.stdout + r.stderr

    def test_the_check_runs_on_the_runner_with_the_worktree_as_it_is(self):
        before = self.status()
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK runner \S+: commit [0-9a-f]{40} \(this worktree, as it was when the check started\) in \S+/wt/w1')
        self.assertIn('PR-CHECK tests PASS suite=s unittest=1 scripts=0', out)
        self.assertTrue(self.ssh_log.exists(), 'the check did not go through ssh')
        self.assertEqual(self.status(), before, 'the snapshot must not touch this worktree or its index')
        self.assertEqual(len(before.splitlines()), 2, before)          # the edit and the untracked file; the ignored file is not listed
        refs = subprocess.run(['git', '--git-dir', str(self.runner_home / 'fl.git'), 'for-each-ref', 'refs/check'], capture_output=True, text=True).stdout
        self.assertEqual(refs, '', 'the runner removes the pushed ref once it is checked out')
        self.assertRegex((self.runner_home / 'journal').read_text(), r'^-t frostline-pr-check -- job=\S+ worktree=w1 wait_ms=\d+\n$')

    def builder_origin(self):
        """an origin whose main and build/main are one commit past what this clone last fetched -> (the stale commit, origin's)"""
        origin = self.root / 'origin.git'
        self.git('init', '-q', '--bare', str(origin), cwd=self.root)
        self.git('remote', 'add', 'origin', str(origin))
        stale = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'builder moved on')
        fresh = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
        self.git('push', '-q', str(origin), f'{fresh}:refs/heads/build/main', f'{fresh}:refs/heads/main')
        self.git('update-ref', 'refs/remotes/origin/build/main', stale)   # what this clone fetched long ago
        self.git('update-ref', 'refs/remotes/origin/main', stale)
        return stale, fresh

    def runner_builder(self, ref='refs/remotes/origin/build/main'):
        return subprocess.run(['git', '--git-dir', str(self.runner_home / 'fl.git'), 'rev-parse', '-q', '--verify',
                               ref], capture_output=True, text=True).stdout.strip()

    def test_the_runner_gets_origins_build_main_not_this_clones_stale_copy(self):
        # 12-07: a clone that had not fetched build/main since 11-23 sent its old copy, and the rename gate on the runner failed
        # every branch with "41 uses of removed names"
        stale, fresh = self.builder_origin()
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.runner_builder(), fresh, 'the runner got the stale build/main')
        self.assertNotEqual(stale, fresh)

    def test_an_origin_that_cannot_be_fetched_sends_this_clones_copy_and_says_so(self):
        stale, _ = self.builder_origin()
        self.git('remote', 'set-url', 'origin', str(self.root / 'gone.git'))
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertIn("could not fetch origin main and build/main", out)
        self.assertEqual(self.runner_builder(), stale)

    def test_the_check_is_measured_against_origins_main_not_this_clones_stale_copy(self):
        # 12-15 a88ff369e: a post-merge check sent with a main fetched long before counted main's own raises as its own
        # ("new fix raises add 530 lines"); the clone fetches main as it does build/main, and that is the main it pins
        stale, fresh = self.builder_origin()
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.runner_builder('refs/remotes/origin/main'), fresh)
        self.assertIn(f'FROSTLINE_PR_CHECK_MAIN={fresh} bash -c', self.ssh_log.read_text())
        self.assertNotEqual(stale, fresh)

    def test_a_stale_main_never_moves_the_runners_back_and_the_check_still_runs(self):
        # every client pushes its main to the one shared runner repository: one that could not fetch sends an old one
        stale, fresh = self.builder_origin()
        self.git('remote', 'set-url', 'origin', str(self.root / 'gone.git'))
        self.git('push', '-q', str(self.runner_home / 'fl.git'), f'{fresh}:refs/remotes/origin/main')   # another client's
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertIn('PR-CHECK tests PASS suite=s', out)
        self.assertEqual(self.runner_builder('refs/remotes/origin/main'), fresh)

    def test_the_runner_gets_the_sealed_main_from_a_release_branch_that_is_not_on_main(self):
        # 12-10: alpha-4.38.34.1 is sealed on a commit of github's release/alpha-4.38.34.1 branch, not on main. The rename gate
        # reads the sealed user checks there, so the clone fetches release/* with build/main and sends the runner that commit.
        self.builder_origin()
        origin = self.root / 'origin.git'
        self.git('checkout', '-q', '-b', 'patch')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'sealed patch')
        sealed = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
        self.git('push', '-q', str(origin), f'{sealed}:refs/heads/release/alpha-4.38.34.1')
        # git 2.56 (the hosted runner's) also writes refs/remotes/origin/release/... for a push to a path that is origin's url;
        # this clone never fetched that branch, so it must not hold that ref (2.43 never wrote it)
        self.git('update-ref', '-d', 'refs/remotes/origin/release/alpha-4.38.34.1')
        self.git('checkout', '-q', 'main')
        self.git('branch', '-D', 'patch')
        self.git('reflog', 'expire', '--expire=now', '--all')
        self.git('gc', '-q', '--prune=now')
        have = lambda git_dir: subprocess.run(['git', '--git-dir', str(git_dir), 'cat-file', '-e', sealed + '^{commit}'],
                                              capture_output=True).returncode == 0
        self.assertFalse(have(self.repo / '.git'), 'the clone must not have the sealed commit before the check fetches it')
        sealed_file = self.repo / 'canon/valtools/release-driver/canary/SEALED.json'
        sealed_file.parent.mkdir(parents=True)
        sealed_file.write_text(json.dumps({'release': '4.38.34.1', 'main': sealed, 'kit': 'k' * 12}))
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertTrue(have(self.runner_home / 'fl.git'), 'the runner did not get the sealed main')
        ref = subprocess.run(['git', '--git-dir', str(self.runner_home / 'fl.git'), 'rev-parse', '-q', '--verify',
                              'refs/remotes/origin/sealed-main'], capture_output=True, text=True).stdout.strip()
        self.assertEqual(ref, sealed)

    def test_the_runner_cleans_before_each_check(self) -> None:
        (self.repo / 'canon/ci/pool_janitor.py').write_text(
            'import sys\nprint("PR-CHECK janitor: stand-in", *sys.argv[1:], flush=True)\n')
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertLess(out.index('PR-CHECK janitor: stand-in'), out.index('PR-CHECK tests PASS suite=s'), out)
        # the janitor learns which slot is the check's own: it trims the shared Go cache only while every other one is idle; and
        # that it runs on a runner, whose repository it may repack (12-17)
        self.assertRegex(out, r'PR-CHECK janitor: stand-in --runner --runner-repo \S+/fl\.git --slot-dir \S+/wt --slots \d+ --own-slot 1\n')

    def worktree_lock(self, slot, age):
        """An index.lock in the runner's worktree wSLOT as a git killed in it would leave, AGE seconds old."""
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')      # makes w1 (and the others it needs)
        self.assertEqual(rc, 0, out)
        r = subprocess.run(['git', '-C', str(self.runner_home / 'wt' / f'w{slot}'), 'rev-parse', '--path-format=absolute',
                            '--git-path', 'index.lock'], capture_output=True, text=True, check=True, env=self.env)
        lock = Path(r.stdout.strip())
        lock.touch()
        os.utime(lock, (time.time() - age, time.time() - age))
        return lock

    def test_a_stale_index_lock_in_a_free_worktree_is_removed_and_the_check_runs(self) -> None:
        # 12-14 check-runner2 w1: a git killed with an ended check's scope left index.lock; the next three checks got exit 97
        lock = self.worktree_lock(1, 120)
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'worktree w1: removed a stale index\.lock \(12\d s old, nothing running in it\)')
        self.assertFalse(lock.exists())
        self.assertIn('worktree=w1 removed a stale index.lock', (self.runner_home / 'journal').read_text())

    def test_a_young_index_lock_sets_the_worktree_aside_and_the_check_takes_another(self) -> None:
        wt = self.runner_home / 'wt'
        wt.mkdir()
        (wt / 'count').write_text('2\n')
        (wt / 'admit').write_text('2\n')
        lock = self.worktree_lock(1, 5)
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'worktree w1 set aside for 600 s: its index\.lock is \d s old and 0 processes run in it; taking another')
        self.assertRegex(out, r'commit \w+ \(this worktree, as it was when the check started\) in \S+/wt/w2 ')
        self.assertTrue(lock.exists())          # a lock that may still be a live git's is never removed
        self.assertTrue((wt / 'bad1').exists())

    def test_verb_catalog_input_runs_go_gate(self) -> None:
        spec = importlib.util.spec_from_file_location('pr_check_go_catalog', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        go = self.repo / 'canon/go'
        go.mkdir(parents=True)
        with (patch.object(mod, 'REPO', self.repo),
              patch.object(mod, 'changed_paths', return_value=['canon/stack/tools/verbs.json']),
              patch.object(mod, 'cpu_count', return_value=8), patch.object(mod, 'active_checks', return_value=1),
              patch.object(mod.subprocess, 'run', return_value=SimpleNamespace(returncode=1)) as run):
            self.assertEqual(mod.go_check({}, do_lint=True, do_tests=True), 1)
            run.assert_called_once_with([sys.executable, str(go / 'tools/check.py'), 'all'], env={
                'FROSTLINE_GO_PINS': '0', 'FROSTLINE_GORU_TESTS': '0', 'FROSTLINE_GO_LINT_MODULES': '', 'FROSTLINE_GO_RACE_DIRS': '',
                'FROSTLINE_GO_RACE_WHY': 'canon/stack/tools/verbs.json is an input of the whole Go gate', 'FROSTLINE_GO_TEST_P': '4',
                **mod.GATE_LANES})

    def test_code_mode_input_runs_go_gate(self) -> None:
        spec = importlib.util.spec_from_file_location('pr_check_go_code_mode', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        go = self.repo / 'canon/go'
        go.mkdir(parents=True)
        for changed, goru in (('canon/stack/tools/verbs.json', '0'), ('canon/stack/tools/fl.js', '0'),
                              ('canon/stack/tools/prelude.js', '1')):   # the prelude is also an input of the jail's suite
            with (patch.object(mod, 'REPO', self.repo),
                  patch.object(mod, 'changed_paths', return_value=[changed]),
                  patch.object(mod, 'cpu_count', return_value=8), patch.object(mod, 'active_checks', return_value=1),
                  patch.object(mod.subprocess, 'run', return_value=SimpleNamespace(returncode=1)) as run):
                self.assertEqual(mod.go_check({}, do_lint=True, do_tests=True), 1, changed)
                run.assert_called_once_with([sys.executable, str(go / 'tools/check.py'), 'all'],
                                            env={'FROSTLINE_GO_PINS': '0', 'FROSTLINE_GORU_TESTS': goru,
                                                 'FROSTLINE_GO_LINT_MODULES': 'stack/tools/goru-worker' if goru == '1' else '',
                                                 'FROSTLINE_GO_RACE_DIRS': '',
                                                 'FROSTLINE_GO_RACE_WHY': f'{changed} is an input of the whole Go gate',
                                                 'FROSTLINE_GO_TEST_P': '4', **mod.GATE_LANES})

    def test_clean_worktree_runs_the_exact_commit(self):
        self.git('add', '-A')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'checked head')
        head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.repo, text=True).strip()
        self.assertEqual(self.status(), '')
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertIn(f': commit {head} ', out)

    def test_full_check_on_dev_box_defaults_to_remote_unless_local_is_explicit(self):
        spec = importlib.util.spec_from_file_location('pr_check_default_runner', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # the box's own free disk is not this test's: under the 15 GB floor the --local run stopped at CANNOT RUN (lab-check2 at
        # 14.9 GB free, 12-17), and nor are its tools: the empty environment has no PATH to find them on
        with (patch.dict(os.environ, {}, clear=True),
              patch.object(mod, 'box_lacks', return_value=''),
              patch.object(mod.os, 'uname', return_value=SimpleNamespace(nodename='dev-box')),
              patch.object(mod, 'short_of_disk', return_value=None),
              patch.object(mod, 'fast_check', return_value=0),
              patch.object(mod, 'run_on_runner', return_value=2) as remote,
              patch.object(mod, 'budgeted', return_value=0) as local):
            self.assertEqual(mod.main([]), 2)
            remote.assert_called_once_with('check-pool', [], {}, allow_local=False)
            local.assert_not_called()
            remote.reset_mock()
            os.environ[mod.RUNNER_ENV] = 'other-runner'
            self.assertEqual(mod.main(['--local']), 0)
            remote.assert_not_called()
            local.assert_called_once()

        # this module's REPO is the real clone: its origin is not fetched from a test
        with patch.object(mod, 'snapshot_commit', return_value=None), patch.object(mod, 'say') as say, \
                patch.object(mod, 'refresh_sent_refs') as refresh:
            self.assertEqual(mod.run_on_runner('check-runner', [], allow_local=False), 2)
            refresh.assert_called_once_with()
            say.assert_called_once()
            self.assertIn('use --local', say.call_args.args[0])

    def test_pool_runs_on_first_reachable_runner_with_a_free_worktree(self):
        # The fake host's three worktrees stay locked, so a check sent there waits for ever. It is sent there when the second host's
        # load probe is left out: a loaded check runner took past the probe's 20 s (the test then hung to its 180 s timeout, 12-08).
        # Which host is reachable and free is what this test is about, not how fast the box runs the probe: it gets all the time.
        source = self.repo / 'canon/ci/pr_check.py'
        text = source.read_text()
        self.assertIn('RUNNER_PROBE_S = 20 ', text)
        source.write_text(text.replace('RUNNER_PROBE_S = 20 ', 'RUNNER_PROBE_S = 900 '))
        second = self.root / 'second'
        (second / 'wt').mkdir(parents=True)
        (second / 'wt/count').write_text('6\n')
        self.git('init', '-q', '--bare', str(second / 'fl.git'), cwd=self.root)
        (self.runner_home / 'wt').mkdir()
        (self.runner_home / 'wt/count').write_text('3\n')
        for number in range(1, 4):
            lock = (self.runner_home / f'wt/lock{number}').open('w')
            self.addCleanup(lock.close)
            fcntl.flock(lock, fcntl.LOCK_EX)
        rc, out = self.check('--runner', 'lost-host,fake-host,second-host', '--suite', 's',
                             FL_SECOND_RUNNER_HOME=str(second))
        self.assertEqual(rc, 0, out)
        self.assertIn(f'in {second}/wt/w1', out)
        self.assertRegex(out, r'PR-CHECK slot [456] of 6 taken')
        self.assertFalse((self.runner_home / 'wt/w1').exists())

    def test_pool_chooses_the_first_free_worktree_or_the_shortest_queue(self):
        spec = importlib.util.spec_from_file_location('pr_check_pool', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.runner_hosts('check-pool'), ['check-runner', 'check-runner2'])
        self.assertEqual(mod.runner_hosts('check-runner, check-runner2,check-runner'), ['check-runner', 'check-runner2'])
        with self.assertRaises(ValueError):
            mod.runner_hosts('check-runner,-F')
        hosts = ['a', 'b', 'c']
        loads = {'a': mod.RunnerLoad((1, 2, 1), 8, 1.0, 3), 'b': mod.RunnerLoad((1, 0, 1, 0), 16, 1.0, 4), 'c': None}
        with patch.object(mod, 'runner_load', side_effect=loads.__getitem__):
            self.assertEqual(mod.select_runner(hosts)[:2], ('b', 2))       # 3 of 4 against 5 of 3; its first free worktree
            loads['b'] = mod.RunnerLoad((2, 3, 2, 2), 16, 1.0, 4)
            self.assertEqual(mod.select_runner(hosts)[:2], ('a', 1))       # both full: the shorter queue for its size, then the worktree
            self.assertIsNone(mod.select_runner(['c']))

    def test_pool_counts_the_checks_each_runner_already_runs_for_its_size(self) -> None:
        spec = importlib.util.spec_from_file_location('pr_check_pool_load', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        L = mod.RunnerLoad
        for loads, want in (
            # 12-11: a burst of 5 went to the 16-CPU runner, a free worktree each, while it already ran checks; the 8-CPU one had room
            # and a burst's load1 lags the checks it just started: the big runner already runs 3 of its 4 at load 12, the small none at 7
            ({'small': L((0, 0), 8, 7.0, 2), 'big': L((1, 1, 1, 0, 0, 0), 16, 12.0, 4)}, ('small', 1)),
            ({'small': L((1, 0), 8, 6.0, 2), 'big': L((1, 1, 0, 0), 16, 10.0, 4)}, ('big', 3)),
            # both free: the one with less load per CPU, whatever the order
            ({'small': L((0, 0), 8, 6.0, 2), 'big': L((0, 0, 0, 0), 16, 4.0, 4)}, ('big', 1)),
            # load no check explains (a lane's loop at 36 on 8 CPUs) counts as checks: the busier runner is still emptier
            ({'small': L((0, 0), 8, 36.0, 2), 'big': L((1, 1, 1, 0), 16, 16.0, 4)}, ('big', 4)),
            # a client of an older branch running in worktree 6 of a runner that takes 4 counts too
            ({'small': L((1, 0), 8, 4.0, 2), 'big': L((1, 1, 1, 0, 1, 1), 16, 14.0, 4)}, ('small', 2)),
            # the admission queue: checks waiting there count, over the checks the runner runs at once (12-13: the train's check
            # waited 2731 s behind lane checks)
            ({'small': L((1, 0), 8, 4.0, 2, 0, 1), 'big': L((1, 1, 0, 0), 16, 4.0, 4, 3, 2)}, ('small', 2)),
            ({'small': L((1, 0), 8, 4.0, 2, 2, 1), 'big': L((1, 1, 0, 0), 16, 4.0, 4, 1, 2)}, ('big', 3)),
        ):
            with patch.object(mod, 'runner_load', side_effect=loads.__getitem__):
                self.assertEqual(mod.select_runner(['small', 'big'])[:2], want, loads)

    def test_the_probe_says_each_worktrees_queue_and_the_runners_cpus_load_and_size(self) -> None:
        spec = importlib.util.spec_from_file_location('pr_check_probe_load', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for out, want in (('0 1 2\n8 3.5 2\n', mod.RunnerLoad((0, 1, 2), 8, 3.5, 2)), ('0 1\n8 3.5 2\n', mod.RunnerLoad((0, 1), 8, 3.5, 2)),
                          ('0 1 2\n', None), ('0\n8 3.5 2\n', None), ('0 1\n8 3.5 0\n', None), ('0 1 2\n8 x 2\n', None),
                          ('0 1\n0 3.5 2\n', None), ('', None),
                          ('0 1\n8 3.5 2\n3 1\n', mod.RunnerLoad((0, 1), 8, 3.5, 2, 3, 1)), ('0 1\n8 3.5 2\n0 3\n', None),
                          ('0 1\n8 3.5 2\n-1 1\n', None)):
            with patch.object(mod.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=out)):
                self.assertEqual(mod.runner_load('h'), want, out)

    def test_a_runner_takes_one_check_per_check_cpus_unless_its_count_says(self) -> None:
        spec = importlib.util.spec_from_file_location('pr_check_probe_size', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        home = self.root / 'probe'
        (home / 'wt/queue').mkdir(parents=True)
        waiting = []
        (home / 'wt/queue/2-1-gone').touch()                     # a ticket nothing holds is not a waiting check

        def probe():
            r = subprocess.run([sys.executable, '-c', mod.RUNNER_LOAD, str(mod.CHECK_CPUS), str(mod.ADMIT_CPUS)],
                               env=dict(os.environ, HOME=str(home)), capture_output=True, text=True, timeout=30, check=True)
            queued, admit = map(int, r.stdout.splitlines()[2].split())
            self.assertEqual(admit, min(max(1, int(r.stdout.splitlines()[1].split()[0]) // mod.ADMIT_CPUS), int(r.stdout.splitlines()[1].split()[2])))
            self.assertEqual(queued, len(waiting))
            depths, (cpus, _, slots) = r.stdout.splitlines()[0].split(), r.stdout.splitlines()[1].split()
            return len(depths), int(cpus), int(slots)
        width, cpus, slots = probe()
        self.assertEqual(slots, max(1, cpus // mod.CHECK_CPUS))
        waiting.append(open(home / 'wt/queue/0-2-train', 'w'))
        self.addCleanup(waiting[0].close)
        fcntl.flock(waiting[0], fcntl.LOCK_EX)
        probe()
        self.assertEqual(width, slots)
        (home / 'wt/lock6').touch()             # an older client's worktree 6: reported, not taken
        self.assertEqual(probe()[0], max(6, slots))
        self.assertEqual(probe()[2], slots)
        (home / 'wt/count').write_text('3\n')
        self.assertEqual(probe()[2], 3)
        (home / 'wt/count').write_text('17\n')
        with self.assertRaises(subprocess.CalledProcessError):
            probe()
        script = mod.runner_script()
        self.assertIn(f'len(os.sched_getaffinity(0)) // {mod.CHECK_CPUS}', script)
        self.assertIn('--slots "$n"', script)

    def test_a_pool_with_no_reachable_members_fails_closed(self):
        rc, out = self.check('--runner', 'fake-host,second-host', '--suite', 's',
                             FL_FAKE_SSH_DOWN='1', FROSTLINE_PR_CHECK_REQUIRE_RUNNER='1')
        self.assertEqual(rc, 2, out)
        self.assertIn('has no reachable pool members', out)
        self.assertNotIn('PR-CHECK tests', out)

    def test_the_environment_variable_names_the_runner_too(self):
        rc, out = self.check('--suite', 's', FROSTLINE_PR_CHECK_RUNNER='fake-host')
        self.assertEqual(rc, 0, out)
        self.assertIn('PR-CHECK runner ', out)

    def test_the_quality_base_travels_with_the_check(self):
        (self.repo / 's/tests/test_here.py').write_text('''
import os, unittest
class T(unittest.TestCase):
    def test_base(self):
        self.assertEqual(os.environ.get('FROSTLINE_CLI_QUALITY_BASE'), 'abc123')
        self.assertEqual(os.environ.get('FROSTLINE_KIT_RELEASE'), '4.37.17')
''')
        rc, out = self.check('--runner', 'fake-host', '--suite', 's', FROSTLINE_CLI_QUALITY_BASE='abc123', FROSTLINE_KIT_RELEASE='4.37.17')
        self.assertEqual(rc, 0, out)
        self.assertIn('FROSTLINE_CLI_QUALITY_BASE=abc123 FROSTLINE_KIT_RELEASE=4.37.17 bash -c', self.ssh_log.read_text())

    def test_the_main_this_clone_sent_travels_with_the_check_and_no_test_sees_it(self):
        # 12-14 #2944: the runner's origin/main is every client's to force-push; the check is measured against the one its own
        # client pushed, named by sha, and the tests it runs never see that name
        sent = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
        self.git('update-ref', 'refs/remotes/origin/main', sent)
        (self.repo / 's/tests/test_here.py').write_text('''
import os, unittest
class T(unittest.TestCase):
    def test_pin_is_not_a_tests(self):
        self.assertNotIn('FROSTLINE_PR_CHECK_MAIN', os.environ)
''')
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertIn(f'FROSTLINE_PR_CHECK_MAIN={sent} bash -c', self.ssh_log.read_text())
        self.assertEqual(self.mod_env({'FROSTLINE_PR_CHECK_MAIN': sent}), [f'FROSTLINE_PR_CHECK_MAIN={sent}'])

    def mod_env(self, environ):
        spec = importlib.util.spec_from_file_location('pr_check_env', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.runner_env(environ)

    def test_a_quieter_check_asks_the_runner_for_fewer_test_processes(self):
        # A caller that fixes its test processes: the runner must hear it, or its own share (CPUs over the checks running) decides.
        (self.repo / 's/tests/test_here.py').write_text('''
import os, unittest
class T(unittest.TestCase):
    def test_workers(self):
        # the check on the runner runs with it; its tests do not inherit it (a fixture check sizes itself)
        self.assertIsNone(os.environ.get('FROSTLINE_PR_CHECK_WORKERS'))
''')
        rc, out = self.check('--runner', 'fake-host', '--suite', 's', FROSTLINE_PR_CHECK_WORKERS='2')
        self.assertEqual(rc, 0, out)
        self.assertIn('FROSTLINE_PR_CHECK_WORKERS=2 bash -c', self.ssh_log.read_text())

    def test_only_a_revision_is_forwarded(self):
        spec = importlib.util.spec_from_file_location('pr_check_src_probe2', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.runner_env({'FROSTLINE_CLI_QUALITY_BASE': '6fe0be4fc'}), ['FROSTLINE_CLI_QUALITY_BASE=6fe0be4fc'])
        # the canary's check asks for the PORT ratchet over a range of merges (port_loc FROSTLINE_PORT_RANGE): the runner must hear it too
        self.assertEqual(mod.runner_env({'FROSTLINE_PORT_RANGE': '1'}), ['FROSTLINE_PORT_RANGE=1'])
        self.assertEqual(mod.runner_env({'FROSTLINE_PR_CHECK_WORKERS': '2'}), ['FROSTLINE_PR_CHECK_WORKERS=2'])
        self.assertEqual(mod.runner_env({'FROSTLINE_PR_CHECK_WORKERS': '2 && id'}), [])
        self.assertEqual(mod.runner_env({'FROSTLINE_CLI_QUALITY_BASE': 'x; rm -rf ~'}), [])
        self.assertEqual(mod.runner_env({}), [])

    def test_the_wake_hook_gets_the_pool_before_a_runner_is_chosen(self):
        called = self.root / 'woken'
        hook = self.root / 'wake'
        hook.write_text(f'#!/bin/sh\necho "$@" >> {called}\n[ -e {self.ssh_log} ] || echo before-ssh >> {called}\nexit 3\n')
        hook.chmod(0o755)
        rc, out = self.check('--runner', 'fake-host,second-host', '--suite', 's', FROSTLINE_PR_CHECK_RUNNER_WAKE=str(hook),
                             FL_SECOND_RUNNER_HOME=str(self.runner_home))
        self.assertEqual(rc, 0, out)
        self.assertIn(': 3; the check goes on', out)
        self.assertEqual(called.read_text().splitlines(), ['fake-host second-host', 'before-ssh'])

    def test_a_failure_on_the_runner_is_this_runs_failure(self):
        (self.repo / 's/tests/test_bad.py').write_text(FAILING)
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 1, out)
        self.assertIn('unittest 1 failed twice', out)

    def test_wait_keeps_the_log_here_and_prints_the_summary(self):
        log = self.root / 'check.log'
        rc, out = self.check('--runner', 'fake-host', '--suite', 's', '--wait', '--log', str(log))
        self.assertEqual(rc, 0, out)
        self.assertLessEqual(len(out.strip().splitlines()), 15, out)
        self.assertIn('PR-CHECK runner ', log.read_text())

    def test_a_file_the_check_writes_there_is_copied_back(self):
        prof = self.root / 'out' / 'profile.json'
        prof.parent.mkdir()
        rc, out = self.check('--runner', 'fake-host', '--suite', 's', '--profile', str(prof))
        self.assertEqual(rc, 0, out)
        self.assertIn('jobs', json.loads(prof.read_text()), out)
        self.assertIn(f'profile copied to {prof}', out)

    def test_an_unreachable_runner_means_the_check_runs_here(self):
        (self.repo / 's/tests/test_here.py').write_text('''
import os, unittest
class T(unittest.TestCase):
    def test_runs_locally(self):
        self.assertIsNone(os.environ.get('FROSTLINE_PR_CHECK_ON_RUNNER'))
        self.assertIsNone(os.environ.get('FROSTLINE_PR_CHECK_RUNNER'))
''')
        log = self.root / 'fallback.log'
        rc, out = self.check('--suite', 's', '--wait', '--log', str(log),
                             FROSTLINE_PR_CHECK_RUNNER='fake-host', FL_FAKE_SSH_DOWN='1')
        self.assertIn('PR-CHECK runner fake-host unreachable', out)
        self.assertIn('running here', out)
        self.assertEqual(rc, 0, log.read_text())

    def test_busy_runner_sends_heartbeats_until_a_worktree_is_free(self):
        source = self.repo / 'canon/ci/pr_check.py'
        source.write_text(source.read_text().replace('RUNNER_SILENCE_S = 100', 'RUNNER_SILENCE_S = 2')
                          .replace('sleep 20 & timer=', 'sleep .1 & timer='))
        worktrees = self.runner_home / 'wt'
        worktrees.mkdir()
        (worktrees / 'count').write_text('3\n')
        env = dict(self.env, FROSTLINE_PR_CHECK_REQUIRE_RUNNER='1')
        locks = [(worktrees / f'lock{i}').open('w') for i in range(1, 4)]
        for lock in locks:
            fcntl.flock(lock, fcntl.LOCK_EX)
        cmd = [sys.executable, str(source), '--runner', 'fake-host', '--suite', 's']
        try:
            # After one silence timeout has elapsed, a healthy admission is still queued.
            with subprocess.Popen(cmd, cwd=self.repo, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True) as client:
                try:
                    self.assertTrue(select.select([client.stdout], [], [], 30)[0], 'runner did not report queue admission')
                    self.assertIn('queued: place 1 of 1 (lane)', client.stdout.readline())
                    with self.assertRaises(subprocess.TimeoutExpired):
                        client.wait(timeout=2.3)
                    for lock in locks:
                        lock.close()
                    output, _ = client.communicate(timeout=45)
                    self.assertEqual(client.returncode, 0, output)
                finally:
                    if client.poll() is None:
                        client.kill()
        finally:
            for lock in locks:
                lock.close()

    def test_a_silent_runner_is_lost_even_if_its_pipe_is_open(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('pr_check_runner_watchdog', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        read, write = os.pipe()
        try:
            with os.fdopen(read, 'rb') as stream:
                os.write(write, b'PR-CHECK runner heartbeat\n')
                lines = mod.runner_lines(stream, silence=0.1)
                self.assertEqual(next(lines), 'PR-CHECK runner heartbeat\n')
                with self.assertRaisesRegex(TimeoutError, 'no runner heartbeat'):
                    next(lines)
        finally:
            os.close(write)

    def test_a_release_check_does_not_queue_locally_after_losing_the_runner(self):
        rc, out = self.check('--runner', 'fake-host', '--suite', 's', FL_FAKE_SSH_DOWN='1',
                             FROSTLINE_PR_CHECK_REQUIRE_RUNNER='1')
        self.assertEqual(rc, 2, out)
        self.assertIn('PR-CHECK CANNOT RUN: runner fake-host unreachable', out)
        self.assertNotIn('; running here', out)
        self.assertNotIn('PR-CHECK tests', out)

    def test_a_worktree_is_reused_and_left_clean_for_the_next_check(self):
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        (self.repo / 's/tests/untracked.txt').unlink()
        (self.repo / 's/tests/test_gone.py').write_text(PASSING.replace("self.assertTrue(os.path.exists(os.path.join(here, 'untracked.txt')))",
                                                                        "self.assertFalse(os.path.exists(os.path.join(here, 'untracked.txt')))"))
        (self.repo / 's/tests/test_here.py').unlink()
        rc, out = self.check('--runner', 'fake-host', '--suite', 's')
        self.assertEqual(rc, 0, out)
        self.assertIn('unittest=1 ', out)



class VerdictScope(unittest.TestCase):
    """The verdict always names its scope, and a check of a commit on main that is not a release check says it is no post-merge
    full (2026-12-14: post-merge checks of main ran at scope=light, or as the Go gate alone, and were reported as fulls)."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location('pr_check_scope_words', SRC)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('FROSTLINE_KIT_RELEASE', None)

    def words(self, scope, full, on_main):
        with patch.object(self.mod, 'on_main', return_value=on_main):
            return self.mod.scope_words(scope, full)

    def test_a_branch_check_names_its_scope_and_nothing_else(self):
        self.assertEqual(self.words(None, True, False), ('full', ' scope=full'))
        self.assertEqual(self.words('light', True, False), ('light', ' scope=light'))
        self.assertEqual(self.words(None, False, False), ('partial', ' scope=partial'))

    def test_a_commit_on_main_without_a_release_is_no_post_merge_full(self):
        for scope, full in ((None, True), ('light', True), ('go', True), (None, False)):
            word, words = self.words(scope, full, True)
            self.assertTrue(words.endswith(self.mod.NOT_POST_MERGE), words)
            self.assertIn('NOT a post-merge full', words)

    def test_a_release_check_of_main_is_the_post_merge_full(self):
        os.environ['FROSTLINE_KIT_RELEASE'] = '1'
        self.assertEqual(self.words(None, True, True), ('release', ' scope=release'))
        # a release env on a partial run (--lint, --suite) is still not a whole check
        self.assertTrue(self.words(None, False, True)[1].endswith(self.mod.NOT_POST_MERGE))

    def test_a_stale_main_pin_never_makes_the_base_older(self):
        # 12-15 a88ff369e: measured against a main pinned long before, the merge base was that old main and main's raises
        # since then counted as the change's. The newest merge base wins, and a commit on main is measured against its parent.
        with tempfile.TemporaryDirectory() as d:
            def git(*a):
                return subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', *a], check=True,
                                      capture_output=True, text=True).stdout.strip()
            git('init', '-q', '-b', 'main')
            old, landed, merged = [(git('commit', '-q', '--allow-empty', '-m', m), git('rev-parse', 'HEAD'))[1] for m in 'abc']
            git('update-ref', 'refs/remotes/origin/main', merged)
            with patch.object(self.mod, 'REPO', Path(d)), patch.object(self.mod, 'MAIN_PIN', old):
                self.assertEqual(self.mod.merge_base(), landed)
                self.assertEqual(self.mod.pinned({})[self.mod.MAIN_PIN_ENV], landed)
                self.assertTrue(self.mod.on_main())
                git('checkout', '-q', '-b', 'topic', landed)
                git('commit', '-q', '--allow-empty', '-m', 'd')
                self.assertEqual(self.mod.merge_base(), landed)   # a branch: its fork point, whichever main came later
                self.assertFalse(self.mod.on_main())

    def test_on_main_reads_whether_head_is_on_main(self):
        with tempfile.TemporaryDirectory() as d:
            def git(*a):
                subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', *a], check=True, capture_output=True)
            git('init', '-q', '-b', 'main')
            git('commit', '-q', '--allow-empty', '-m', 'a')
            git('checkout', '-q', '-b', 'topic')
            git('commit', '-q', '--allow-empty', '-m', 'b')
            with patch.object(self.mod, 'REPO', Path(d)), patch.object(self.mod, 'MAIN_PIN', None):
                self.assertFalse(self.mod.on_main())
                git('checkout', '-q', 'main')
                self.assertTrue(self.mod.on_main())


class VerdictLedger(unittest.TestCase):
    """On a runner each whole check appends its verdict and the tests that passed only when rerun (record_verdict)."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location('pr_check_ledger', SRC)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name) / 'wt' / 'verdicts.jsonl'

    def test_each_check_appends_one_line_and_the_last_ones_are_kept(self):
        with patch.object(self.mod, 'VERDICTS_KEEP', 3), patch.object(self.mod, 'say'):
            for i in range(5):
                self.mod.record_verdict(self.path, 'FAIL' if i == 4 else 'PASS', 100.4 + i, 'light' if i else None,
                                        [('canon/stack/tools', 'test_x.T.test_y')] if i == 4 else [])
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual([r['seconds'] for r in rows], [102, 103, 104])
        self.assertEqual(rows[-1]['verdict'], 'FAIL')
        self.assertEqual(rows[-1]['rerun_passed'], ['canon/stack/tools: test_x.T.test_y'])
        self.assertEqual({r['scope'] for r in rows}, {'light'})

    def test_the_ledger_names_the_commit_checked(self):
        with patch.object(self.mod, 'say'):
            self.mod.record_verdict(self.path, 'PASS', 1, 'release', [], 'ab' * 20)
        row = json.loads(self.path.read_text())
        self.assertEqual((row['scope'], row['commit']), ('release', 'ab' * 20))

    def test_a_ledger_that_cannot_be_written_never_fails_the_check(self):
        self.path.parent.parent.mkdir(parents=True, exist_ok=True)
        self.path.parent.write_text('not a folder')
        said = []
        with patch.object(self.mod, 'say', side_effect=said.append):
            self.mod.record_verdict(self.path, 'PASS', 1, None, [])
        self.assertEqual(len(said), 1)
        self.assertIn('PR-CHECK verdict ledger not written', said[0])


class DiskFloors(unittest.TestCase):
    """Where the tests write needs 15 GB (the product's own 10 GiB floor refuses work under it); the home folder and the checkout,
    on a disk of their own, need only BUILD_SPARE + CHECK_DISK: the runner's queue keeps room for the checks beside it. No test
    here reads the box's disk."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location('pr_check_floors', SRC)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)

    def short(self, free, paths, build):
        """FREE: {path: (device, free GB)}"""
        def statvfs(path):
            return SimpleNamespace(f_bavail=int(free[path][1] * (1 << 30)) // 4096, f_frsize=4096)

        def stat(path):
            return SimpleNamespace(st_dev=free[path][0])
        env = {k: v for k, v in os.environ.items() if k != 'FROSTLINE_PR_CHECK_DISK_FLOOR'}
        with patch.dict(os.environ, env, clear=True), patch.object(self.mod.os, 'statvfs', statvfs), \
                patch.object(self.mod.os, 'stat', stat):
            return self.mod.short_of_disk(paths, build=build)

    def test_a_runner_with_tmp_on_its_own_disk_runs_at_14_9_gb_on_root(self):
        free = {'/tmp': (2, 240), '/home/u': (1, 14.9), '/home/u/wt/w1': (1, 14.9)}
        self.assertIsNone(self.short(free, ['/tmp'], ['/home/u', '/home/u/wt/w1']))
        floor = self.mod.BUILD_SPARE + self.mod.CHECK_DISK
        under = floor / (1 << 30) - 0.5
        free['/home/u'] = free['/home/u/wt/w1'] = (1, under)
        self.assertEqual(self.short(free, ['/tmp'], ['/home/u', '/home/u/wt/w1']),
                         (int(under * (1 << 30)) // 4096 * 4096, '/home/u', floor))

    def test_one_disk_for_tests_and_builds_keeps_the_15_gb_floor(self):
        free = {'/tmp': (1, 14.9), '/home/u': (1, 14.9)}
        self.assertEqual(self.short(free, ['/tmp'], ['/home/u'])[1:], ('/tmp', self.mod.DISK_FLOOR))
        free = {'/tmp': (2, 14.9), '/home/u': (1, 100)}
        self.assertEqual(self.short(free, ['/tmp'], ['/home/u'])[1:], ('/tmp', self.mod.DISK_FLOOR))

    def test_the_build_floor_is_below_the_test_floor(self):
        self.assertLess(self.mod.BUILD_SPARE + self.mod.CHECK_DISK, self.mod.DISK_FLOOR)


class Queue(unittest.TestCase):
    """The runner's admission queue (RUNNER_QUEUE, RUNNER_SCRIPT): at most ADMIT checks at once, the train's check first, then a
    post-merge check, then lane checks, each class in arrival order; a check that went away leaves no place behind."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location('pr_check_queue', SRC)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.wt = Path(t.name) / 'wt'
        (self.wt / 'queue').mkdir(parents=True)
        self.held = []
        self.addCleanup(lambda: [f.close() for f in self.held])

    def hold(self, path):
        f = open(path, 'w')
        fcntl.flock(f, fcntl.LOCK_EX)
        self.held.append(f)
        return f

    def ticket(self, prio, at, name, live=True):
        path = self.wt / 'queue' / f'{prio}-{at}-{name}'
        if live:
            self.hold(path)
        else:
            path.touch()
        return path

    def turn(self, ticket, admit=1, count=4, disk=()):
        r = subprocess.run([sys.executable, '-c', self.mod.RUNNER_QUEUE, str(ticket), str(admit), str(count), *map(str, disk)],
                           capture_output=True, text=True, timeout=30, check=True)
        return r.stdout.strip()

    def test_a_check_waits_for_disk_room_beside_running_checks_instead_of_being_refused(self):
        # lab-check2, 12-17: 14.9 GB free with two checks running, the check refused at the flat 15 GB floor. Now it waits while
        # the slots' disk lacks a reservation for itself and each running check beyond the spare, and goes when one ends. The
        # numbers are taken from what this disk has free now, so the test reads no fixed amount of it.
        st = os.statvfs(self.wt)
        room = st.f_bavail * st.f_frsize
        first = self.ticket(2, 100, 'a')
        self.hold(self.wt / 'lock1')
        reserve = room // 2 + (1 << 30)            # two checks' (the running one's and this one's) are more than there is
        self.assertRegex(self.turn(first, admit=2, disk=(0, reserve)),
                         r'^waiting for disk: [0-9.]+ GB free, [0-9.]+ GB needed beside the 1 running \([0-9.]+ GB each')
        self.assertEqual(self.turn(first, admit=2, disk=(0, room // 4)), 'GO 2')   # room for both
        self.held[-1].close()                       # the running check ends: with none running it goes, and its own floor decides
        self.assertEqual(self.turn(first, admit=2, disk=(room * 4, reserve)), 'GO 1')
        self.assertEqual(self.turn(first, admit=2), 'GO 1')             # an older runner script passes no disk numbers

    def test_a_second_check_admitted_in_the_same_pass_counts_the_first_ones_reservation(self):
        st = os.statvfs(self.wt)
        room = st.f_bavail * st.f_frsize
        self.hold(self.wt / 'lock1')
        self.ticket(2, 100, 'a')
        second = self.ticket(2, 200, 'b')
        self.assertEqual(self.turn(second, admit=3, disk=(0, room // 4)), 'GO 3')
        self.assertRegex(self.turn(second, admit=3, disk=(0, room // 3 + (1 << 30))), r'^waiting for disk:')

    def test_the_runner_script_passes_the_reservation_and_a_callers_floor_replaces_it(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIn(f'"$n" {self.mod.BUILD_SPARE} {self.mod.CHECK_DISK} 8>&-', self.mod.runner_script())
        with patch.dict(os.environ, {'FROSTLINE_PR_CHECK_DISK_FLOOR': '0'}):
            self.assertIn('"$n" 0 0 8>&-', self.mod.runner_script())

    def test_a_ticket_being_made_is_never_taken_for_one_that_went_away(self):
        # 12-14: a waiter's pass removed `PRIO-NS-ID.new` in the moment before its maker locked it; the maker's rename then failed
        # and the check died with exit 97. Only an exact PRIO-NS-ID name is a ticket; the runner script makes it as new-...
        making = [self.wt / 'queue' / name for name in ('new-2-300-20261214T011340-3812601-a085b70606b3',
                                                        '2-300-20261214T011340-3812601-a085b70606b3.new')]
        for path in making:
            path.touch()
        lane = self.ticket(2, 100, '20261214T005350-3733106-0fdad443ff34')
        self.assertEqual(self.turn(lane), 'GO 1')
        self.assertTrue(all(p.exists() for p in making), [p.name for p in making if not p.exists()])
        self.assertIn('new-$prio-$queued_at-$id', self.mod.RUNNER_SCRIPT)
        self.assertNotIn('"$ticket.new"', self.mod.RUNNER_SCRIPT)

    def test_the_admit_file_is_read_on_every_pass_and_held_to_the_worktrees(self):
        self.hold(self.wt / 'lock1')
        self.hold(self.wt / 'lock2')
        first = self.ticket(2, 100, 'a')
        self.assertRegex(self.turn(first, admit=2), r'^place 1 of 1 \(lane\), 2 of 2 running')
        (self.wt / 'admit').write_text('3\n')            # raised while the check waits: its next pass takes it
        self.assertEqual(self.turn(first, admit=2), 'GO 3')
        (self.wt / 'admit').write_text('9\n')            # never more than the worktrees
        self.hold(self.wt / 'lock3')
        self.assertEqual(self.turn(first, admit=2, count=4), 'GO 4')
        self.hold(self.wt / 'lock4')
        self.assertRegex(self.turn(first, admit=2, count=4), r'4 of 4 running')
        (self.wt / 'admit').write_text('x\n')            # unreadable: the number the check started with
        self.assertRegex(self.turn(first, admit=2, count=4), r'4 of 2 running')

    def test_a_check_whose_ticket_is_gone_is_told_so(self):
        gone = self.wt / 'queue' / '2-100-x'
        r = subprocess.run([sys.executable, '-c', self.mod.RUNNER_QUEUE, str(gone), '1', '4'], capture_output=True, text=True,
                           timeout=30)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (3, '', ''))

    def test_the_trains_check_has_a_place_past_admit_and_the_others_count_it_as_running(self):
        self.hold(self.wt / 'lock1')
        train = self.ticket(0, 400, 'train')
        lane = self.ticket(2, 100, 'lane')
        self.assertRegex(self.turn(lane, admit=1), r'^place 2 of 2 \(lane\), 1 of 1 running')
        self.assertEqual(self.turn(train, admit=1), 'GO 2')          # a lane's check runs: the train's does not wait for it
        train.unlink()
        self.held[1].close()
        self.hold(self.wt / 'lock2')                                 # the train's check runs in w2
        self.held[0].close()                                         # the lane's check in w1 ends
        self.assertEqual(self.turn(lane, admit=2), 'GO 1')           # one lane's check beside the train's, ADMIT in all
        self.hold(self.wt / 'lock1')
        later = self.ticket(2, 200, 'later')
        self.assertRegex(self.turn(later, admit=2), r'2 of 2 running')

    def test_the_trains_check_goes_first_then_a_post_merge_check_then_lanes_in_arrival_order(self):
        lane1 = self.ticket(2, 100, 'lane-a')
        lane2 = self.ticket(2, 200, 'lane-b')
        post = self.ticket(1, 300, 'post')
        train = self.ticket(0, 400, 'train')
        self.assertEqual(self.turn(train), 'GO 1')
        self.assertRegex(self.turn(post), r'^place 2 of 4 \(post-merge\), 0 of 1 running, ETA ~\d+ min$')
        self.assertTrue(self.turn(lane1).startswith('place 3 of 4 (lane)'))
        self.assertTrue(self.turn(lane2).startswith('place 4 of 4 (lane)'))

    def test_no_more_than_admit_checks_run_however_many_worktrees_are_free(self):
        self.hold(self.wt / 'lock1')
        first, second = self.ticket(2, 1, 'a'), self.ticket(2, 2, 'b')
        self.assertEqual(self.turn(first, admit=2), 'GO 2')
        self.assertTrue(self.turn(second, admit=2).startswith('place 2 of 2 (lane), 1 of 2 running'))
        self.hold(self.wt / 'lock2')
        self.assertTrue(self.turn(first, admit=2).startswith('place 1 of 2 (lane), 2 of 2 running'))
        # an older client's worktree past the count is a running check too
        self.hold(self.wt / 'lock6')
        self.assertIn('3 of 3 running', self.turn(first, admit=3))

    def test_a_ticket_nothing_holds_is_a_check_that_went_away_and_is_removed(self):
        gone = self.ticket(0, 1, 'gone', live=False)
        mine = self.ticket(2, 2, 'mine')
        self.assertEqual(self.turn(mine), 'GO 1')
        self.assertFalse(gone.exists())

    def test_the_eta_counts_what_the_running_checks_have_left_and_the_checks_ahead(self):
        (self.wt / 'history').write_text('1 600 2\n1 600 2\n1 600 2\n')
        self.hold(self.wt / 'lock1')
        (self.wt / 'started1').write_text('%d\n' % (time.time() - 240))
        ahead, mine = self.ticket(2, 1, 'ahead'), self.ticket(2, 2, 'mine')
        self.assertTrue(self.turn(ahead).endswith('ETA ~6 min'), self.turn(ahead))     # 600 - 240 s left
        self.assertTrue(self.turn(mine).endswith('ETA ~16 min'), self.turn(mine))      # and one whole check ahead

    def test_a_worktree_set_aside_is_skipped_until_its_time_is_up(self):
        mine = self.ticket(2, 1, 'a')
        (self.wt / 'bad1').write_text('0\n')
        self.assertEqual(self.turn(mine, admit=2), 'GO 2')
        os.utime(self.wt / 'bad1', (time.time() - 601, time.time() - 601))
        self.assertEqual(self.turn(mine, admit=2), 'GO 1')

    def test_the_priority_follows_what_the_check_is(self):
        self.assertEqual(self.mod.check_priority({'FROSTLINE_KIT_RELEASE': 'alpha-4.38.38'}), self.mod.PRIORITY_TRAIN)
        self.assertEqual(self.mod.check_priority({'FROSTLINE_KIT_RELEASE': '1'}), self.mod.PRIORITY_POST_MERGE)
        self.assertEqual(self.mod.check_priority({}), self.mod.PRIORITY_LANE)
        self.assertLess(self.mod.PRIORITY_TRAIN, self.mod.PRIORITY_POST_MERGE)
        self.assertLess(self.mod.PRIORITY_POST_MERGE, self.mod.PRIORITY_LANE)


class QueueThroughTheRunner(unittest.TestCase):
    """The queue end to end: clients through the fake ssh, the runner script, a real pr_check. A client is killed alone, as a
    client that dies on its own box: the runner side sees its ssh's stdin close."""
    git = Runner.git

    def start(self, **env):
        return subprocess.Popen([sys.executable, '-B', str(self.repo / 'canon/ci/pr_check.py'), '--runner', 'fake-host', '--suite', 's'],
                                cwd=self.repo, env=dict(self.env, FROSTLINE_PR_CHECK_REQUIRE_RUNNER='1', **env),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)

    def queued(self, client):
        self.assertTrue(select.select([client.stdout], [], [], 60)[0], 'the runner said nothing')
        line = client.stdout.readline()
        self.assertIn(': queued: ', line)
        return line

    def setUp(self):
        Runner.setUp(self)
        self.wt = self.runner_home / 'wt'
        self.wt.mkdir()
        (self.wt / 'count').write_text('2\n')
        (self.wt / 'admit').write_text('1\n')
        self.busy = open(self.wt / 'lock1', 'w')       # one check already runs: the next ones wait
        fcntl.flock(self.busy, fcntl.LOCK_EX)
        self.addCleanup(self.busy.close)
        self.clients = []

        def end():
            for c in self.clients:
                if c.poll() is None:
                    c.kill()
                    c.wait()
                c.stdout.close()
            deadline = time.time() + 30                 # the runner side of a killed client ends on its own (stdin closed)
            while (self.wt / 'queue').exists() and any((self.wt / 'queue').iterdir()) and time.time() < deadline:
                time.sleep(0.2)
        self.addCleanup(end)

    def tickets(self):
        return sorted(p.name.split('-')[0] for p in (self.wt / 'queue').iterdir())

    def test_a_train_check_that_arrives_later_runs_at_once_and_a_lane_check_that_waited_runs_after_it(self):
        lane = self.start()
        self.clients.append(lane)
        self.assertIn('place 1 of 1 (lane)', self.queued(lane))
        train = self.start(FROSTLINE_KIT_RELEASE='alpha-4.38.38')
        self.clients.append(train)
        out, _ = train.communicate(timeout=120)          # its kept place: it runs beside the check that was running
        self.assertEqual(train.returncode, 0, out)
        self.assertIn('PR-CHECK tests PASS suite=s', out)
        self.assertNotIn(': queued: ', out)
        self.assertIsNone(lane.poll(), 'the lane check must wait for the running one')
        self.busy.close()                                # the running check ends
        out, _ = lane.communicate(timeout=120)
        self.assertEqual(lane.returncode, 0, out)
        self.assertEqual(self.tickets(), [])
        self.assertEqual(len((self.wt / 'history').read_text().splitlines()), 2)

    def test_a_waiting_client_that_dies_leaves_no_place_in_the_queue(self):
        client = self.start()
        self.clients.append(client)
        self.queued(client)
        self.assertEqual(self.tickets(), ['2'])
        os.kill(client.pid, signal.SIGKILL)              # the client dies without a word: its ssh's stdin closes
        client.wait()
        deadline = time.time() + 30
        while self.tickets() and time.time() < deadline:
            time.sleep(0.2)
        self.assertEqual(self.tickets(), [], 'the runner kept the dead client\'s place')
        later = self.start()
        self.clients.append(later)
        self.assertIn('place 1 of 1 (lane)', self.queued(later))
        self.busy.close()
        out, _ = later.communicate(timeout=120)
        self.assertEqual(later.returncode, 0, out)

    def test_a_waiting_check_whose_ticket_is_removed_takes_its_place_again_and_runs(self):
        lane = self.start()
        self.clients.append(lane)
        self.queued(lane)
        (ticket,) = (self.wt / 'queue').iterdir()
        later = self.start()
        self.clients.append(later)
        self.assertIn('place 2 of 2 (lane)', self.queued(later))
        ticket.unlink()                                  # as an older waiter's pass did to a ticket it misread
        deadline = time.time() + 30
        while not ticket.exists() and time.time() < deadline:
            time.sleep(0.2)
        self.assertTrue(ticket.exists(), 'the waiting check did not take its place again')
        self.busy.close()
        out, _ = lane.communicate(timeout=120)
        self.assertEqual(lane.returncode, 0, out)        # it kept its place: first in, first out
        self.assertIsNone(later.poll())
        out, _ = later.communicate(timeout=120)
        self.assertEqual(later.returncode, 0, out)

    def test_a_worktree_that_cannot_be_set_up_is_refused_by_its_step(self):
        self.busy.close()
        for i in (1, 2):
            (self.wt / f'w{i}').mkdir()                  # a folder, not a worktree of the runner's repository: checkout fails
        client = self.start()
        self.clients.append(client)
        out, _ = client.communicate(timeout=120)
        self.assertNotEqual(client.returncode, 0, out)
        self.assertIn('refused: worktree w1: git checkout failed', out)

    def test_a_running_check_whose_client_dies_frees_its_worktree(self):
        self.busy.close()
        slow = self.repo / 's/tests/test_slow.py'
        slow.write_text('import time, unittest\nclass T(unittest.TestCase):\n    def test_slow(self):\n        time.sleep(60)\n')
        first = self.start()
        self.clients.append(first)
        deadline = time.time() + 60
        while time.time() < deadline and 'commit ' not in (line := first.stdout.readline()):
            pass
        self.assertIn('commit ', line)
        slow.unlink()
        second = self.start()
        self.clients.append(second)
        self.assertIn('1 of 1 running', self.queued(second))
        os.kill(first.pid, signal.SIGKILL)
        first.wait()
        out, _ = second.communicate(timeout=120)
        self.assertEqual(second.returncode, 0, out)
        self.assertIn('PR-CHECK tests PASS suite=s', out)

if __name__ == '__main__':
    unittest.main()
