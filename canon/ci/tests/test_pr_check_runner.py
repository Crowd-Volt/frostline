"""`pr_check.py --runner HOST` runs the same check on another box (2026-11-22, check-speed). What must hold: the check that runs there is
this worktree exactly as it is (an uncommitted edit and an untracked file included, an ignored file not), its output comes back line by
line and its exit status is this run's, and a runner that cannot be reached means the check runs here and says so.
A fake `ssh` on PATH runs the remote command on this box with HOME set to a folder of the test, so `~/fl.git` is a bare repository there."""
import fcntl
import importlib.util
import json
import os
import select
import subprocess
import sys
import tempfile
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

    def builder_origin(self):
        """an origin whose build/main is one commit past what this clone last fetched -> (the stale commit, origin's commit)"""
        origin = self.root / 'origin.git'
        self.git('init', '-q', '--bare', str(origin), cwd=self.root)
        self.git('remote', 'add', 'origin', str(origin))
        stale = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'builder moved on')
        fresh = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
        self.git('push', '-q', str(origin), f'{fresh}:refs/heads/build/main')
        self.git('update-ref', 'refs/remotes/origin/build/main', stale)   # what this clone fetched long ago
        return stale, fresh

    def runner_builder(self):
        return subprocess.run(['git', '--git-dir', str(self.runner_home / 'fl.git'), 'rev-parse', '-q', '--verify',
                               'refs/remotes/origin/build/main'], capture_output=True, text=True).stdout.strip()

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
        self.assertIn("could not fetch origin build/main", out)
        self.assertEqual(self.runner_builder(), stale)

    def test_the_runner_gets_the_sealed_main_from_a_release_branch_that_is_not_on_main(self):
        # 12-10: alpha-4.38.34.1 is sealed on a commit of github's release/alpha-4.38.34.1 branch, not on main. The rename gate
        # reads the sealed user checks there, so the clone fetches release/* with build/main and sends the runner that commit.
        self.builder_origin()
        origin = self.root / 'origin.git'
        self.git('checkout', '-q', '-b', 'patch')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'sealed patch')
        sealed = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
        self.git('push', '-q', str(origin), f'{sealed}:refs/heads/release/alpha-4.38.34.1')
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
        # the janitor learns which slot is the check's own: it trims the shared Go cache only while every other one is idle
        self.assertRegex(out, r'PR-CHECK janitor: stand-in --slot-dir \S+/wt --own-slot 1\n')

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
                'FROSTLINE_GO_PINS': '0', 'FROSTLINE_GORU_TESTS': '0', 'FROSTLINE_GO_LINT_MODULES': '', 'FROSTLINE_GO_TEST_P': '4',
                **mod.GATE_LANES})

    def test_code_mode_input_runs_go_gate(self) -> None:
        spec = importlib.util.spec_from_file_location('pr_check_go_code_mode', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        go = self.repo / 'canon/go'
        go.mkdir(parents=True)
        for changed, goru in (('canon/stack/tools/verbs.json', '0'), ('canon/stack/tools/fl.js', '0'),
                              ('canon/stack/tools/frostline_run.py', '1')):   # the broker is also an input of the jail's suite
            with (patch.object(mod, 'REPO', self.repo),
                  patch.object(mod, 'changed_paths', return_value=[changed]),
                  patch.object(mod, 'cpu_count', return_value=8), patch.object(mod, 'active_checks', return_value=1),
                  patch.object(mod.subprocess, 'run', return_value=SimpleNamespace(returncode=1)) as run):
                self.assertEqual(mod.go_check({}, do_lint=True, do_tests=True), 1, changed)
                run.assert_called_once_with([sys.executable, str(go / 'tools/check.py'), 'all'],
                                            env={'FROSTLINE_GO_PINS': '0', 'FROSTLINE_GORU_TESTS': goru,
                                                 'FROSTLINE_GO_LINT_MODULES': 'stack/tools/goru-worker' if goru == '1' else '',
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
        with (patch.dict(os.environ, {}, clear=True),
              patch.object(mod.os, 'uname', return_value=SimpleNamespace(nodename='dev-box')),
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
                patch.object(mod, 'refresh_builder_ref') as refresh:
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
        idle = {'cpus': 8, 'load': 1.0}
        loads = {'a': mod.RunnerLoad((3, 2, 3), **idle), 'b': mod.RunnerLoad((1, 2, 1, 3, 1, 3), **idle), 'c': None}
        with patch.object(mod, 'runner_load', side_effect=loads.__getitem__):
            self.assertEqual(mod.select_runner(hosts)[:2], ('b', 1))
            loads['a'] = mod.RunnerLoad((3, 0, 0), **idle)
            loads['b'] = mod.RunnerLoad((0, 0, 0), **idle)
            self.assertEqual(mod.select_runner(hosts)[:2], ('a', 2))
            self.assertIsNone(mod.select_runner(['c']))

    def test_pool_weighs_each_runners_load_per_cpu_with_its_queue(self) -> None:
        spec = importlib.util.spec_from_file_location('pr_check_pool_load', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        L = mod.RunnerLoad
        for loads, want in (
            # 12-10: check-runner at load 30-44 on 8 CPUs had the shortest queue; check-runner2 (16 CPUs) one busy slot: check-runner2
            ({'check-runner': L((0, 1, 1), 8, 40.0), 'check-runner2': L((1, 0, 0, 0, 0, 0), 16, 6.0)}, ('check-runner2', 2)),
            # both free: the one with less load per CPU, whatever the order
            ({'check-runner': L((0, 0, 0), 8, 6.0), 'check-runner2': L((0, 0, 0, 0, 0, 0), 16, 4.0)}, ('check-runner2', 1)),
            # a runner a little over its CPUs (load/CPU 1.5) still beats waiting behind a check elsewhere
            ({'check-runner': L((0, 1, 1), 8, 12.0), 'check-runner2': L((1, 1, 1, 1, 1, 1), 16, 2.0)}, ('check-runner', 1)),
            # but a queue of one beats a free worktree on a runner at load/CPU 4
            ({'check-runner': L((0, 1, 1), 8, 32.0), 'check-runner2': L((1, 1, 1, 1, 1, 1), 16, 8.0)}, ('check-runner2', 1)),
        ):
            with patch.object(mod, 'runner_load', side_effect=loads.__getitem__):
                self.assertEqual(mod.select_runner(['check-runner', 'check-runner2'])[:2], want, loads)

    def test_a_check_sent_to_a_runner_over_its_cpus_takes_half_the_workers(self) -> None:
        spec = importlib.util.spec_from_file_location('pr_check_pool_workers', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        L = mod.RunnerLoad
        self.assertEqual(mod.runner_workers(L((0, 0, 0), 8, 9.0), {}), {'FROSTLINE_PR_CHECK_WORKERS': '4'})
        self.assertEqual(mod.runner_workers(L((0, 0, 0), 2, 9.0), {}), {'FROSTLINE_PR_CHECK_WORKERS': '2'})
        self.assertEqual(mod.runner_workers(L((0, 0, 0), 8, 8.0), {}), {})
        self.assertEqual(mod.runner_workers(L((0, 0, 0), 0, 9.0), {}), {})
        self.assertEqual(mod.runner_workers(L((0, 0, 0), 8, 30.0), {'FROSTLINE_PR_CHECK_WORKERS': '6'}), {})

    def test_the_probe_says_each_worktrees_queue_and_the_runners_cpus_and_load(self) -> None:
        spec = importlib.util.spec_from_file_location('pr_check_probe_load', SRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for out, want in (('0 1 2\n8 3.5\n', mod.RunnerLoad((0, 1, 2), 8, 3.5)), ('0 1 2\n', mod.RunnerLoad((0, 1, 2), 0, 0.0)),
                          ('0 1\n8 3.5\n', None), ('0 1 2\n8 x\n', None), ('', None)):
            with patch.object(mod.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=out)):
                self.assertEqual(mod.runner_load('h'), want, out)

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

    def test_a_quieter_check_asks_the_runner_for_fewer_test_processes(self):
        # The post-merge full check shares a pool runner with 5 or 6 others (load ~22) and asks for fewer processes; the runner
        # must hear it, or its own share (CPUs over the slots) and go test's one-per-CPU decide.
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
                    self.assertIn('all 3 worktrees busy', client.stdout.readline())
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


if __name__ == '__main__':
    unittest.main()
