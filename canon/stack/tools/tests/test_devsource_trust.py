"""#972 review (root, 10:48): trust is bound to a commit, a fetch cannot be steered by the caller's environment or Git config,
a second dev run is not refused for what prepare installed, a reaper of an earlier session leaves a claimed checkout alone."""
from _scratch import scratch_dir
import fcntl
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-devtrust-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import frostline_dev as DV       # noqa: E402
import frostline_devsource as DS  # noqa: E402
sys.argv = _argv
_spec = importlib.util.spec_from_file_location('frostline_client_devtrust', TOOLS_DIR / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(FCL)

IDENT = ['-c', 'user.name=Test', '-c', 'user.email=test@example.invalid']


def sh(*args, **kw):
    return subprocess.run(list(args), check=True, capture_output=True, text=True, **kw).stdout.strip()


def make_repo(path, files, attributes=None):
    path.mkdir()
    sh('git', 'init', '-q', '-b', 'main', str(path))
    for name, text in files.items():
        (path / name).write_text(text)
    if attributes:
        (path / '.gitattributes').write_text(attributes)
    sh('git', '-C', str(path), 'add', '-A')
    sh('git', '-C', str(path), *IDENT, 'commit', '-qm', 'test: fixture')
    return sh('git', '-C', str(path), 'rev-parse', 'HEAD')

_UMASK = []


def setUpModule():
    # The fixtures here are written with the process umask, and the code under test refuses a folder or a project file that
    # others can write. Ubuntu gives a user with a group of its own 002 (the main lab's tree): there these tests met that
    # refusal and not their subject (canon, 4.37.9.1; the same rule as test_dev.py). The refusals have their own tests.
    _UMASK.append(os.umask(0o022))


def tearDownModule():
    os.umask(_UMASK.pop())


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        floor = patch.object(DS, 'KEEP_MIN_FREE_BYTES', 0)
        floor.start()
        self.addCleanup(floor.stop)
        for target, value in (('source_root', self.root / 'sources'),):
            patcher = patch.object(DS, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(FCL, 'dev_source_device', return_value='d1')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.commit = make_repo(self.root / 'repo', {'app.txt': 'hello'})
        self.repo = str(self.root / 'repo')
        self.ran = []

    def fake_dev(self, result=None):
        def run(sm, cli, **options):
            self.ran.append((os.getcwd(), options))
            return 0, dict(result or {'ok': True, 'running': {}})
        return patch.object(DV, 'dev', side_effect=run)

    def options(self, **more):
        return dict(dict(build=False, no_recipe=False, dry_run=False, recipe=None, minutes=None, build_timeout=1800, launch=[],
                         repo=self.repo, ref='main'), **more)

    def source(self, **more):
        return FCL.dev_from_source(self.options(**more), lambda line: None, False)


class TrustIsBoundToACommit(Base):
    def test_no_flag_a_bare_flag_and_a_wrong_commit_run_nothing_and_print_the_commit(self):
        for trust in ({}, {'trust_source': ''}, {'trust_source': '0123456'}, {'trust_source': self.commit[::-1]}):
            with self.fake_dev(), self.subTest(trust=trust):
                rc, out = self.source(**trust)
                self.assertEqual((rc, out['error']), (2, 'untrusted-source'))
                self.assertEqual(out['commit'], self.commit)
                self.assertIn(self.commit, out['message'])
                self.assertEqual(self.ran, [])

    def test_the_commit_in_full_or_unambiguous_short_form_runs_it_in_the_checkout(self):
        for trust in (self.commit, self.commit[:7], self.commit[:12].upper().lower()):
            self.ran.clear()
            with self.fake_dev(), self.subTest(trust=trust):
                rc, out = self.source(trust_source=trust)
                self.assertEqual(rc, 0)
                self.assertEqual(len(self.ran), 1)
                self.assertTrue(self.ran[0][0].endswith('/worktree'))
                self.assertEqual(out['source_checkout']['commit'], self.commit)

    def test_dry_run_fetches_without_a_flag_and_the_plan_is_all_that_runs(self):
        with self.fake_dev():
            rc, out = self.source(dry_run=True)
        self.assertEqual(rc, 0)
        self.assertTrue(self.ran[0][1]['dry_run'])
        self.assertEqual(out['source_checkout']['commit'], self.commit)

    def test_source_pointed_at_a_fetched_checkout_needs_the_same_trust(self):
        with self.fake_dev():
            self.source(trust_source=self.commit)
            worktree = str(DS.checkout_at('d1') / 'worktree')
            self.ran.clear()
            rc, out = FCL.dev_from_source(dict(self.options(), repo=None, ref=None, source=worktree), lambda line: None, False)
            self.assertEqual((rc, out['error'], self.ran), (2, 'untrusted-source', []))
            rc, out = FCL.dev_from_source(dict(self.options(), repo=None, ref=None, source=worktree, trust_source=self.commit[:9]),
                                          lambda line: None, False)
            self.assertEqual((rc, len(self.ran)), (0, 1))
            with self.assertRaises(DS.SourceError):   # the flag on any other folder has nothing to bind to
                FCL.dev_from_source(dict(self.options(), repo=None, ref=None, source=str(self.root), trust_source=self.commit),
                                    lambda line: None, False)

    def test_dev_from_a_source_starts_the_devices_own_services_and_joins_shared_ones_like_dev_does(self):
        # #1027: dev takes the caller's device scope and the live-device lookup; the source path must hand both on
        with self.fake_dev(), patch.object(FCL, 'scope_device', return_value='d1'), patch('frostline_svc.refuse_service_account'), \
                patch('frostline_project.summary', return_value=None), patch('builtins.print'):
            rc = FCL.dev_as_caller(['dev', '--repo', self.repo, '--ref', 'main', '--trust-source', self.commit], True, False)
        self.assertEqual(rc, 0)
        options = self.ran[0][1]
        self.assertEqual(options['device'], 'd1')
        self.assertIs(options['live'], FCL.live_device_names)

    def test_the_option_words(self):
        for words in (['--trust-source=false'], ['--trust-source=0'], ['--trust-source', 'false'], ['--trust-source='],
                      ['--trust-source=abc123'], ['--build=false'], ['--dry-run=0'], ['--no-recipe=1'], ['--reload=false']):
            with self.subTest(words=words), self.assertRaises(DV.DevError) as caught:
                FCL.caller_workflows().dev_options(words)
            self.assertEqual(caught.exception.kind, 'usage')
        self.assertEqual(FCL.caller_workflows().dev_options(['--trust-source'])['trust_source'], '')
        self.assertEqual(FCL.caller_workflows().dev_options(['--trust-source', '--dry-run'])['trust_source'], '')
        self.assertEqual(FCL.caller_workflows().dev_options(['--trust-source=ABCDEF1'])['trust_source'], 'abcdef1')
        self.assertTrue(FCL.caller_workflows().dev_options(['--trust-source', 'abcdef1', '--dry-run'])['dry_run'])
        self.assertNotIn('trust_source', FCL.caller_workflows().dev_options(['--build']))


class TheFetchIsBoundedAndOwned(Base):
    def test_a_second_run_is_not_refused_for_what_prepare_installed(self):
        with self.fake_dev():
            rc, out = self.source(trust_source=self.commit, source_limit_mib=2)
            self.assertEqual(rc, 0)
            (DS.checkout_at('d1') / 'worktree' / 'node_modules.bin').write_bytes(b'x' * (3 << 20))   # prepare's output, over the 2 MiB cap
            rc, out = self.source(trust_source=self.commit, source_limit_mib=2)
        self.assertEqual(rc, 0, out)
        self.assertGreater(out['source_checkout']['size_bytes'], 3 << 20)
        self.assertGreater(out['source_checkout']['prepared_bytes'], 3 << 20 - 1)
        self.assertLess(out['source_checkout']['fetched_bytes'], 1 << 20)

    def test_the_fetch_cap_still_refuses_a_fetch(self):
        make_repo(self.root / 'big', {'blob': 'x' * 1_500_000})
        with self.fake_dev(), self.assertRaises(DS.SourceError):
            self.source(repo=str(self.root / 'big'), source_limit_mib=1)

    def test_dev_does_not_hold_the_source_lock_while_it_runs(self):
        def holder(sm, cli, **options):
            with open(DS.source_root() / 'lock', 'a') as other:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)   # raises if dev still held it: down would wait behind a long dev
            return 0, {'ok': True, 'running': {}}
        with patch.object(DV, 'dev', side_effect=holder):
            self.assertEqual(self.source(trust_source=self.commit)[0], 0)

    def test_a_reaper_of_an_earlier_session_leaves_a_checkout_that_a_new_run_claimed(self):
        stage = DS.checkout_at('d1')
        with patch('frostline_svc.names', return_value=[]), patch('frostline_svc.start') as start:
            with self.fake_dev({'ok': True, 'running': {'device': {'up': True, 'session': 's1', 'remaining_s': 600}}}):
                self.source(trust_source=self.commit)
            self.assertEqual(DS.read(stage / 'receipt.json')['session'], 's1')
            self.assertEqual(start.call_count, 1)
            # session 1 ended; dev runs again on the same repo and ref and reuses the checkout, session 2 is live
            with self.fake_dev({'ok': True, 'running': {'device': {'up': True, 'session': 's2', 'remaining_s': 600}}}):
                self.source(trust_source=self.commit)
            self.assertEqual(DS.read(stage / 'receipt.json')['session'], 's2')
            self.assertEqual(start.call_count, 2)
            DS.remove('d1', session='s1')           # the first reaper wakes up: not its session any more, the stage stays
            self.assertTrue((stage / 'worktree').is_dir())
            self.assertTrue(DS.remove('d1', session='s2')[0]['kept'])   # the second reaper keeps it (a cached checkout)
            self.assertTrue((stage / 'worktree').is_dir())
            DS.remove('d1', purge=True)             # down --purge removes it
            self.assertFalse(stage.exists())

    def test_a_reaper_waiting_on_the_lock_while_a_run_claims_finds_it_claimed(self):
        with DS.lock():
            DS.checkout('d1', self.repo, 'main', 8 << 20, lambda line: None)
            receipt = DS.read(DS.checkout_at('d1') / 'receipt.json')
            receipt['session'] = 's1'
            DS.write(DS.checkout_at('d1') / 'receipt.json', receipt)
        done = []
        with patch('frostline_svc.names', return_value=[]):
            with DS.lock():
                reaper = threading.Thread(target=lambda: (DS.remove('d1', session='s1'), done.append(1)))
                reaper.start()
                reaper.join(0.3)
                self.assertTrue(reaper.is_alive(), 'the reaper waits for the lock the run holds')
                DS.checkout('d1', self.repo, 'main', 8 << 20, lambda line: None)   # the reuse claims it
            reaper.join(5)
        self.assertEqual(done, [1])
        self.assertTrue((DS.checkout_at('d1') / 'worktree').is_dir())

    def test_a_killed_fetch_leaves_nothing_that_blocks_the_next_one(self):
        stage = DS.checkout_at('d1')
        (stage / 'worktree').mkdir(parents=True)
        (stage / 'worktree' / 'partial').write_text('x')
        with DS.lock():
            path, receipt, reused = DS.checkout('d1', self.repo, 'main', 8 << 20, lambda line: None)
        self.assertFalse(reused)
        self.assertFalse((path / 'partial').exists())
        self.assertEqual(receipt['commit'], self.commit)

    def test_a_failed_fetch_keeps_a_bounded_tail_of_gits_words_without_user_info(self):
        with DS.lock(), self.assertRaises(DS.SourceError) as caught:
            DS.checkout('d1', self.repo, 'no-such-ref', 8 << 20, lambda line: None)
        self.assertIn('no-such-ref', caught.exception.details['git'])
        self.assertLessEqual(len(caught.exception.details['git']), 400)
        self.assertEqual(DS.scrub(b'fatal: unable to access https://alice@example.com/x/: refused'),
                         'fatal: unable to access https://example.com/x/: refused')
        self.assertFalse(DS.checkout_at('d1').exists())

    def test_status_reads_the_recorded_size_and_does_not_walk_the_tree(self):
        with DS.lock():
            DS.checkout('d1', self.repo, 'main', 8 << 20, lambda line: None)
        with patch.object(DS, 'bytes_used', side_effect=AssertionError('walked')):
            self.assertEqual(DS.visible('d1')['commit'], self.commit)

    def test_the_source_folder_must_be_a_folder_of_yours(self):
        link = self.root / 'sources'
        link.symlink_to(self.root / 'repo')
        with self.assertRaises(DS.SourceError), DS.lock():
            pass


class TheCallersEnvironmentAndConfigDoNotSteerTheFetch(Base):
    def test_git_variables_in_the_environment_do_not_move_the_callers_own_repository(self):
        mine = self.root / 'mine'
        before = make_repo(mine, {'own.txt': 'mine'})
        env = dict(GIT_DIR=str(mine / '.git'), GIT_WORK_TREE=str(mine), GIT_INDEX_FILE=str(mine / '.git/index'),
                   GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='core.hooksPath', GIT_CONFIG_VALUE_0=str(self.root))
        with patch.dict(os.environ, env), DS.lock():
            path, receipt, _ = DS.checkout('d1', self.repo, 'main', 8 << 20, lambda line: None)
        self.assertEqual(sh('git', '-C', str(mine), 'rev-parse', 'HEAD'), before)
        self.assertEqual((mine / 'own.txt').read_text(), 'mine')
        self.assertEqual(receipt['commit'], self.commit)
        self.assertEqual((path / 'app.txt').read_text(), 'hello')
        self.assertEqual(set(k for k in DS.git_env() if k.startswith('GIT_')), {'GIT_TERMINAL_PROMPT', 'GIT_SSH_COMMAND'})

    def test_a_filter_driver_of_the_callers_own_config_does_not_run_on_the_fetched_tree(self):
        canary = self.root / 'CANARY'
        home = self.root / 'home'
        home.mkdir()
        (home / '.gitconfig').write_text('[filter "canary"]\n\tsmudge = touch %s; cat\n\tclean = cat\n' % canary)
        make_repo(self.root / 'hostile', {'a.txt': 'x'}, attributes='* filter=canary\n')
        env = {'HOME': str(home), 'XDG_CONFIG_HOME': str(home / '.config')}
        with patch.dict(os.environ, env):
            sh('git', 'clone', '-q', str(self.root / 'hostile'), str(self.root / 'control'), env=dict(os.environ))
            self.assertTrue(canary.exists(), 'the control: the driver runs in a plain clone with this config')
            canary.unlink()
            with DS.lock():
                path, receipt, _ = DS.checkout('d1', str(self.root / 'hostile'), 'main', 8 << 20, lambda line: None)
        self.assertFalse(canary.exists(), 'the fetched tree ran a filter driver')
        self.assertEqual((path / 'a.txt').read_text(), 'x')


import test_dev  # noqa: E402  (its fixtures: a project folder and a fake box)


class TheProjectFileIsBoundedBeforeItIsParsed(test_dev.Base):
    def setUp(self):
        super().setUp()
        previous = os.umask(0o022)
        self.addCleanup(os.umask, previous)

    def test_dev_refuses_an_oversized_project_file_with_the_size_and_the_cap_and_parses_nothing(self):
        sm = self.project('app: MyApp\n')
        (self.repo / '.frostline' / 'project.yaml').write_text('app: MyApp\n' + '# padding\n' * 120_000)
        size = (self.repo / '.frostline' / 'project.yaml').stat().st_size
        self.assertGreater(size, DS.MAX_PROJECT_FILE)
        with patch('yaml.safe_load') as load, self.assertRaises(DS.SourceError) as caught:
            DV.dev(sm, self.box, dry_run=True)
        load.assert_not_called()
        self.assertEqual((caught.exception.details['size_bytes'], caught.exception.details['cap_bytes']), (size, 1 << 20))
        self.assertIn(str(size), str(caught.exception))

    def test_prepare_entries_refuse_it_too_and_a_normal_file_still_parses(self):
        path = self.root_file = self.d / 'project.yaml'
        path.write_text('prepare:\n  - run: [echo]\n' + '# padding\n' * 120_000)
        with patch('yaml.safe_load') as load, self.assertRaises(DS.SourceError):
            DS.prepare_entries(path)
        load.assert_not_called()
        path.write_text('prepare:\n  - run: [echo, hi]\n')
        self.assertEqual(DS.prepare_entries(path), [{'run': ['echo', 'hi']}])

    def test_a_linked_project_file_is_not_followed(self):
        target = self.d / 'elsewhere.yaml'
        target.write_text('prepare: []\n')
        link = self.d / 'link.yaml'
        link.symlink_to(target)
        with self.assertRaises(DS.SourceError):
            DS.project_text(link)


if __name__ == '__main__':
    unittest.main()
