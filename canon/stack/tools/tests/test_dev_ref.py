"""R11: `frostline dev --ref <sha | branch | pull request number> --app NAME --backend URL`: a pull request number is the head
through the repository's own refs/pull/N/head, a second ref on the same device is a switch that keeps what prepare installed and
leaves the running services alone until the new commit is named, --backend reaches the app the way the project file declares,
and a switch with the app up reloads the same native app through the project's shipped adapter. Fixtures: real local Git repositories, real
supervised services, a fake device (test_dev.FakeBox)."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import frostline_devsource as DS
import test_dev
from _scratch import scratch_dir
from test_dev import DV, FCL, Base, FakeBox, P, S

IDENT = ['-c', 'user.name=Test', '-c', 'user.email=test@example.invalid']


def sh(*args, **kw):
    return subprocess.run(list(args), check=True, capture_output=True, text=True, **kw).stdout.strip()


def commit(repo, files, message='test: fixture'):
    for name, text in files.items():
        path = Path(repo) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    sh('git', '-C', str(repo), 'add', '-A')
    sh('git', '-C', str(repo), *IDENT, 'commit', '-qm', message)
    return sh('git', '-C', str(repo), 'rev-parse', 'HEAD')


PROJECT = """app: MyApp
reload:
  kind: fake
  config: {service: metro, ready: Ready}
backend_env: API_URL
backend_arg: --api-url
services:
  metro:
    run: sh -c "echo $API_URL > api.txt; echo metro up; sleep 61"
    ready: log:metro up
    port: auto
    ttl: 120
prepare:
  - run: [sh, -c, mkdir -p node_modules && cp package.json node_modules/installed.json]
    inputs: [package.json]
    outputs: [node_modules/installed.json]
  - run: [sh, -c, cp App.js built.js]
    inputs: [App.js]
    outputs: [built.js]
"""


class DeviceBox(FakeBox):
    """test_dev.FakeBox plus the project's shipped adapter (frostline_dev.run_adapter): its up and reload requests"""
    def __init__(self):
        super().__init__()
        self.apps['MyApp'] = 'com.x.app'
        self.requests = []

    def __call__(self, args, *, input_data: bytes | None = None):
        if args[0] == 'up':
            self.launch_input = input_data
            self.calls.append(list(args))
            self.session = {'app': {'bundle_id': 'com.x.app', 'display': 'MyApp'}, 'remaining_s': 900, 'session': 's1'}
            return 0, {'ok': True, 'state': 'ready'}
        return super().__call__(args)

    def adapter(self, config: dict, device: str | None, request: dict) -> dict:
        self.requests.append(dict(request, kind=config['kind'], config=config.get('config')))
        self.calls.append(['adapter', request['action']])
        if request['action'] == 'up':
            self.session = {'app': {'bundle_id': 'com.x.app', 'display': 'MyApp'}, 'remaining_s': 900, 'session': 's1'}
            return {'ok': True, 'state': 'ready'}
        return {'ok': True, 'bundle_ok_s': 1.4, 'ready_s': 2.0}


class Remote(unittest.TestCase):
    """a repository with a main branch, pull request 7 (a change to a JavaScript file) and pull request 8 (a change to the project file)"""
    def setUp(self):
        self.d = Path(scratch_dir(prefix='fl-devref-')).resolve()
        self.remote = self.d / 'remote'
        self.remote.mkdir()
        sh('git', 'init', '-q', '-b', 'main', str(self.remote))
        self.base = commit(self.remote, {'.frostline/project.yaml': PROJECT, 'App.js': 'one', 'packages/banner/banner.txt': 'banner', 'package.json': '{}'})
        sh('git', '-C', str(self.remote), 'checkout', '-q', '-b', 'pr7')
        self.pr7 = commit(self.remote, {'App.js': 'two'})
        sh('git', '-C', str(self.remote), 'update-ref', 'refs/pull/7/head', self.pr7)
        sh('git', '-C', str(self.remote), 'checkout', '-q', 'main')
        sh('git', '-C', str(self.remote), 'checkout', '-q', '-b', 'pr8')
        self.pr8 = commit(self.remote, {'App.js': 'three'})
        sh('git', '-C', str(self.remote), 'update-ref', 'refs/pull/8/head', self.pr8)
        sh('git', '-C', str(self.remote), 'checkout', '-q', 'main')
        sh('git', '-C', str(self.remote), 'checkout', '-q', '-b', 'pr9')
        self.pr9 = commit(self.remote, {'package.json': '{"dependencies": {"x": "1"}}'})
        sh('git', '-C', str(self.remote), 'update-ref', 'refs/pull/9/head', self.pr9)
        sh('git', '-C', str(self.remote), 'checkout', '-q', 'main')
        self.state = self.d / 'sources'
        floor = patch.object(DS, 'KEEP_MIN_FREE_BYTES', 0)
        floor.start()
        self.addCleanup(floor.stop)
        self.box = DeviceBox()
        patches = [patch.object(DS, 'source_root', return_value=self.state), patch.object(FCL, 'dev_source_device', return_value='d1'),
                   patch.object(DV, 'run_adapter', self.box.adapter), patch.object(DV, 'adapter_available', return_value=True),
                   patch.dict(os.environ, {'HOME': str(self.d / 'home'), 'XDG_STATE_HOME': str(self.d / 'state')})]
        (self.d / 'home').mkdir()
        for each in patches:
            each.start()
            self.addCleanup(each.stop)
        self.previous = os.umask(0o022)
        self.addCleanup(os.umask, self.previous)
        self.addCleanup(self.stop_all)
        self.cwd = os.getcwd()
        self.addCleanup(os.chdir, self.cwd)

    def stop_all(self):
        for n in S.names():
            try:
                S.stop(n)
            except Exception:   # noqa: BLE001
                pass

    def dev(self, **more):
        options = dict(build=False, no_recipe=True, dry_run=False, recipe=None, minutes=None, build_timeout=1800, launch=[],
                       repo=str(self.remote), ref='main', trust_source=None)
        options.update(more)
        with patch.object(FCL, '_self_cli', self.box), patch.object(FCL, 'live_device_names', lambda: {'d1'}, create=True):
            return FCL.dev_from_source(options, lambda line: None, False)

    @property
    def worktree(self):
        return DS.checkout_at('d1') / 'worktree'


class RefForms(unittest.TestCase):
    def test_a_pull_request_number_is_the_head_ref_and_a_branch_is_itself(self):
        for word in ('7', '#7', 'pull/7', 'pull/7/head', 'refs/pull/7/head'):
            self.assertEqual(DS.resolve_ref(word), ('refs/pull/7/head', 7), word)
        self.assertEqual(DS.resolve_ref('main'), ('main', None))
        self.assertEqual(DS.resolve_ref('feature/x-1.2'), ('feature/x-1.2', None))
        full = '0123456789abcdef0123456789abcdef01234567'
        self.assertEqual(DS.resolve_ref(full), (full, None))
        self.assertEqual(DS.resolve_ref('1234567'), ('1234567', None))   # seven digits is a commit id, not a pull request
        for bad in ('', '-x', '../x', 'a b', 'a' * 201):
            with self.subTest(bad=bad), self.assertRaises(DS.SourceError):
                DS.resolve_ref(bad)

    def test_the_default_repository_is_this_folders_origin_a_credential_in_it_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            sh('git', 'init', '-q', folder)
            self.assertEqual(DS.default_repo(folder), str(Path(folder).resolve()))
            for origin, expected in (('git@example.com:org/app.git', 'ssh://git@example.com/org/app.git'),
                                     ('https://example.com/org/app.git', 'https://example.com/org/app.git')):
                sh('git', '-C', folder, 'config', 'remote.origin.url', origin)
                self.assertEqual(DS.default_repo(folder), expected)
            sh('git', '-C', folder, 'config', 'remote.origin.url', 'https://token@example.com/org/app.git')
            with self.assertRaises(DS.SourceError) as caught:
                DS.default_repo(folder)
            self.assertNotIn('token', str(caught.exception))
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(DS.SourceError):
            DS.default_repo(folder)


class PullRequests(Remote):
    def test_a_pull_request_number_fetches_its_head_and_trust_stays_bound_to_that_commit(self):
        with patch.object(DV, 'dev', return_value=(0, {'ok': True, 'running': {}})) as ran:
            rc, out = self.dev(ref='7')
            self.assertEqual((rc, out['error'], out['commit']), (2, 'untrusted-source', self.pr7))
            self.assertEqual((self.worktree / 'App.js').read_text(), 'two')
            rc, out = self.dev(ref='7', trust_source=self.base)   # the commit of main is not the head of pull request 7
            self.assertEqual((rc, out['error']), (2, 'untrusted-source'))
            self.assertIn(self.pr7, out['message'])
            self.assertEqual(ran.call_count, 0)
            rc, out = self.dev(ref='7', trust_source=self.pr7[:10])
            self.assertEqual(rc, 0)
            self.assertEqual(out['source_checkout']['pr'], 7)
            self.assertEqual(out['source_checkout']['commit'], self.pr7)

    def test_a_pull_request_that_does_not_exist_says_what_git_said(self):
        with patch.object(DV, 'dev'), self.assertRaises(DS.SourceError) as caught:
            self.dev(ref='99')
        self.assertIn('refs/pull/99/head', caught.exception.details['git'])
        self.assertFalse(DS.checkout_at('d1').exists())

    def test_the_ref_alone_uses_the_folders_own_repository(self):
        folder = self.d / 'mine'
        sh('git', 'init', '-q', str(folder))
        sh('git', '-C', str(folder), 'config', 'remote.origin.url', str(self.remote))   # a path, as a local origin is
        os.chdir(folder)
        with patch.object(DV, 'dev', return_value=(0, {'ok': True, 'running': {}})):
            options = dict(build=False, no_recipe=True, dry_run=False, recipe=None, minutes=None, build_timeout=1800, launch=[],
                           ref='7', trust_source=self.pr7)
            with patch.object(FCL, '_self_cli', self.box):
                rc, out = FCL.dev_from_source(options, lambda line: None, False)
        self.assertEqual((rc, out['source_checkout']['repository']), (0, str(self.remote.resolve())))


class Switching(Remote):
    def test_a_second_ref_is_fetched_into_the_same_worktree_and_keeps_what_prepare_installed(self):
        with patch.object(DV, 'dev', return_value=(0, {'ok': True, 'running': {}})):
            self.dev(ref='7', trust_source=self.pr7)
            (self.worktree / 'node_modules').mkdir()
            (self.worktree / 'node_modules' / 'dep.js').write_text('installed')
            first = (self.worktree / '.git').stat().st_ino
            rc, out = self.dev(ref='8', trust_source=self.pr8, source_limit_mib=1)   # the installed folder is not counted by the cap
            self.assertEqual(rc, 0, out)
        self.assertEqual((self.worktree / 'App.js').read_text(), 'three')
        self.assertEqual((self.worktree / 'node_modules' / 'dep.js').read_text(), 'installed')
        self.assertEqual((self.worktree / '.git').stat().st_ino, first)
        shown = DS.visible('d1')
        self.assertEqual((shown['commit'], shown['pr'], shown['ref']), (self.pr8, 8, 'refs/pull/8/head'))
        self.assertEqual(next(s for s in out['stages'] if s['stage'] == 'fetch')['detail'], 'switched %s to %s' % (self.pr7[:12], self.pr8[:12]))

    def test_a_switch_to_a_commit_that_was_not_named_changes_nothing_and_keeps_the_services_files(self):
        with patch.object(DV, 'dev', return_value=(0, {'ok': True, 'running': {}})) as ran:
            self.dev(ref='7', trust_source=self.pr7)
            ran.reset_mock()
            for trust in (None, '', self.pr7[:8], self.base[:8]):
                for dry in (False, True):
                    with self.subTest(trust=trust, dry=dry):
                        rc, out = self.dev(ref='8', trust_source=trust, dry_run=dry)
                        self.assertEqual((rc, out['error'], out['commit'], out['previous_commit']), (2, 'untrusted-source', self.pr8, self.pr7))
                        self.assertIn('nothing was changed', out['message'])
                        self.assertEqual((self.worktree / 'App.js').read_text(), 'two')
                        self.assertEqual(DS.visible('d1')['commit'], self.pr7)
            self.assertEqual(ran.call_count, 0)
            # the commit is in the Git folder for a review, without having been checked out
            self.assertIn('three', sh('git', '-C', str(self.worktree), 'show', self.pr8 + ':App.js'))

    def test_another_repository_is_not_a_switch(self):
        other = self.d / 'other'
        other.mkdir()
        sh('git', 'init', '-q', '-b', 'main', str(other))
        commit(other, {'x': '1'})
        with patch.object(DV, 'dev', return_value=(0, {'ok': True, 'running': {}})):
            self.dev(ref='7', trust_source=self.pr7)
            with self.assertRaises(DS.SourceError) as caught:
                self.dev(repo=str(other), ref='main', trust_source='abcdef1')
        self.assertIn('another repository', str(caught.exception))
        self.assertEqual(DS.visible('d1')['commit'], self.pr7)

    def test_a_tracked_file_cannot_be_written_through_a_link_the_installers_left_in_the_worktree(self):
        outside = self.d / 'outside'
        outside.mkdir()
        with patch.object(DV, 'dev', return_value=(0, {'ok': True, 'running': {}})):
            self.dev(ref='7', trust_source=self.pr7)
            (self.worktree / 'linked').symlink_to(outside)   # an untracked link, as an installer makes
            sh('git', '-C', str(self.remote), 'checkout', '-q', 'pr8')
            hostile = commit(self.remote, {'linked/escape.txt': 'x'})
            sh('git', '-C', str(self.remote), 'update-ref', 'refs/pull/9/head', hostile)
            try:
                self.dev(ref='9', trust_source=hostile)
            except DS.SourceError:
                pass
        self.assertEqual(list(outside.iterdir()), [])

    def test_the_fetch_cap_still_applies_to_what_a_switch_adds(self):
        big = commit(self.remote, {'blob.bin': os.urandom(1_500_000).hex()[:1_500_000]})
        sh('git', '-C', str(self.remote), 'update-ref', 'refs/pull/10/head', big)
        with patch.object(DV, 'dev', return_value=(0, {'ok': True, 'running': {}})):
            self.dev(ref='7', trust_source=self.pr7)
            with self.assertRaises(DS.SourceError) as caught:
                self.dev(ref='10', trust_source=big, source_limit_mib=1)
        self.assertGreater(caught.exception.details['size_bytes'], 1 << 20)
        self.assertEqual((self.worktree / 'App.js').read_text(), 'two')

    def test_one_reaper_per_session_a_second_dev_in_the_session_does_not_start_another(self):
        live = {'ok': True, 'running': {'device': {'up': True, 'session': 's1', 'remaining_s': 600}}}
        with patch.object(DV, 'dev', return_value=(0, dict(live))), patch('frostline_svc.start') as start, \
                patch('frostline_svc.current', side_effect=[None, {'state': 'running'}]):
            self.dev(ref='7', trust_source=self.pr7)
            self.assertEqual(start.call_count, 1)
            self.dev(ref='8', trust_source=self.pr8)
            self.assertEqual(start.call_count, 1, 'the reaper of this session is still running')
        self.assertEqual(DS.visible('d1')['session'], 's1')


class WarmPath(Remote):
    """the native app is up through the project's adapter; the next ref changes only JavaScript"""
    def project(self):
        return P.summary(self.worktree, home=self.d / 'home')

    def run_dev(self, **more):
        return self.dev(**dict(dict(app='MyApp', backend='https://api.test.example/v1'), **more))

    def test_the_first_call_starts_the_service_with_the_backend_and_the_adapter_launches_with_the_launch_argument(self) -> None:
        rc, out = self.run_dev(ref='7', trust_source=self.pr7)
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.worktree / 'api.txt').read_text().strip(), 'https://api.test.example/v1')
        self.assertNotIn('up', self.box.verbs())
        up = next(r for r in self.box.requests if r['action'] == 'up')
        self.assertEqual((up['kind'], up['config'], up['app']), ('fake', {'service': 'metro', 'ready': 'Ready'}, 'MyApp'))
        self.assertIn('--app-arg=--api-url', up['launch'])
        self.assertIn('--app-arg=https://api.test.example/v1', up['launch'])
        self.assertEqual(set(up['services']), {'metro'})
        self.assertEqual(out['backend'], {'url': 'https://api.test.example/v1', 'env': 'API_URL', 'arg': '--api-url'})
        self.assertEqual(set(out['timings']) >= {'fetch', 'project', 'service metro', 'app', 'total'}, True)

    def test_restricted_fallback_refuses_adapter_without_environment_markers(self) -> None:
        marker = 'FROSTLINE_SERVE_CHILD'
        argv = ['frostline', 'dev', '--repo', str(self.remote), '--ref', '7',
                '--trust-source', self.pr7, '--json']
        answer = io.StringIO()
        with patch.dict(os.environ, {marker: '1'}), patch.object(sys, 'argv', argv), \
                patch.object(FCL, 'dispatch_extension', side_effect=lambda *_: os.environ.pop(marker)), \
                patch.object(FCL, 'read_default_device', return_value=None), \
                patch.object(FCL, 'scope_device', return_value='d1'), \
                patch.object(FCL, '_self_cli', self.box), contextlib.redirect_stdout(answer), \
                self.assertRaises(SystemExit) as denied:
            FCL.main()
        out = json.loads(answer.getvalue())
        self.assertEqual((denied.exception.code, out['error']), (2, 'scope'))
        self.assertIn('serve', out['message'])
        self.assertIn('unrestricted caller', out['message'])
        self.assertEqual((S.names(), self.box.requests), ([], []))

    def test_an_adapter_launch_refuses_a_secret_launch_argument_before_anything_starts(self) -> None:
        rc, out = self.run_dev(ref='7', trust_source=self.pr7, backend='https://api.test.example/v1?token=secret')
        self.assertEqual((rc, out['stopped_at']), (2, 'backend'))
        self.assertNotIn('token=secret', repr(out))
        self.assertEqual((S.names(), self.box.requests), ([], []))

    def test_dry_run_says_how_the_backend_would_be_told_and_does_nothing(self):
        rc, out = self.run_dev(ref='7', trust_source=self.pr7, dry_run=True)
        self.assertEqual(rc, 0, out)
        line = next(p for p in out['would'] if p.startswith('backend '))
        self.assertIn('https://api.test.example/v1: the environment of the commands dev starts (API_URL) and a launch argument of the app (--api-url)', line)
        self.assertNotIn('token=secret', repr(out))
        self.assertEqual((S.names(), self.box.verbs().count('up')), ([], 0))

    def test_the_second_ref_reloads_the_same_app_from_the_same_metro_and_says_where_the_time_went(self):
        self.run_dev(ref='7', trust_source=self.pr7)
        self.box.calls.clear()
        rc, out = self.run_dev(ref='8', trust_source=self.pr8)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.box.calls[-1:] and [c for c in self.box.calls if c[0] == 'adapter'], [['adapter', 'reload']])
        reload = next(r for r in self.box.requests if r['action'] == 'reload')
        self.assertEqual((reload['config'], set(reload['services'])), ({'service': 'metro', 'ready': 'Ready'}, {'metro'}))
        verbs = self.box.verbs()
        self.assertNotIn('up', verbs)
        self.assertNotIn('add', verbs)
        stages = {s['stage']: s for s in out['stages']}
        self.assertTrue(stages['service metro']['skipped'])
        self.assertEqual(stages['reload']['route'], 'fake')
        self.assertEqual((self.worktree / 'App.js').read_text(), 'three')
        self.assertTrue(set(out['timings']) >= {'fetch', 'reload', 'total'})
        self.assertEqual(DS.visible('d1')['switched_from'], self.pr7)

    def test_a_service_is_kept_while_prepare_skips_and_restarted_on_its_port_when_prepare_replaced_its_files(self):
        self.run_dev(ref='7', trust_source=self.pr7)
        key = S.scope_key('metro', 'default')
        before = S.current(key)
        rc, out = self.run_dev(ref='8', trust_source=self.pr8)   # screen code only: the build step runs again, it writes no node_modules
        self.assertFalse({s['stage']: s for s in out['stages']}['prepare 2'].get('skipped', False))
        kept = S.current(key)
        self.assertEqual((kept['pid'], kept['port']), (before['pid'], before['port']))
        rc, out = self.run_dev(ref='9', trust_source=self.pr9)   # package.json is an input of prepare
        self.assertEqual(rc, 0, out)
        stages = {s['stage']: s for s in out['stages']}
        self.assertFalse(stages['prepare 1'].get('skipped', False))
        self.assertFalse(stages['service metro'].get('skipped', False))
        after = S.current(key)
        self.assertNotEqual(after['pid'], before['pid'])
        self.assertEqual(after['port'], before['port'])
        self.assertIn(['adapter', 'reload'], self.box.calls)

    def test_a_lockfile_that_changed_while_kept_runs_prepare_again(self):
        self.run_dev(ref='7', trust_source=self.pr7)
        (self.worktree / 'package-lock.json').write_text('{"lock": 1}')
        with patch('frostline_svc.names', return_value=[]):
            DS.remove('d1')   # `frostline down`: the checkout is kept
        self.assertTrue(DS.visible('d1')['kept'])
        (self.worktree / 'package-lock.json').write_text('{"lock": 2}')
        rc, out = self.run_dev(ref='7', trust_source=self.pr7)   # the same ref again: the kept checkout is claimed
        self.assertEqual(rc, 0, out)
        stages = {s['stage']: s for s in out['stages']}
        self.assertFalse(stages['prepare 1'].get('skipped', False), 'the lockfile changed under the kept checkout')
        self.assertIn('prepare runs again', next(s for s in out['stages'] if s['stage'] == 'fetch')['detail'])

    def test_the_same_ref_again_does_not_reload(self):
        self.run_dev(ref='7', trust_source=self.pr7)
        self.box.calls.clear()
        self.run_dev(ref='7', trust_source=self.pr7)
        self.assertNotIn(['adapter', 'reload'], self.box.calls)

    def test_a_different_backend_is_refused_where_the_running_part_cannot_change_it(self):
        self.run_dev(ref='7', trust_source=self.pr7)
        rc, out = self.run_dev(ref='8', trust_source=self.pr8, backend='https://other.test.example/v1')
        self.assertEqual((rc, out['stopped_at']), (2, 'backend'))   # the app's launch argument is fixed for the session
        self.assertIn('another backend', out['message'])

    def test_backend_without_a_declaration_is_refused_by_name_before_anything_starts(self):
        sh('git', '-C', str(self.remote), 'checkout', '-q', 'main')
        plain = commit(self.remote, {'.frostline/project.yaml': 'app: MyApp\n'}, 'test: no backend declared')
        rc, out = self.dev(ref=plain, backend='https://api.test.example/v1', trust_source=plain)
        self.assertEqual((rc, out['error'], out['stopped_at']), (2, 'usage', 'backend'))
        self.assertIn('backend_env or backend_arg', out['message'])
        self.assertEqual(S.names(), [])
        self.assertFalse({'up', 'add', 'recipe'} & set(self.box.verbs()))

    def test_app_names_the_added_app_instead_of_the_project_files(self):
        rc, out = self.dev(ref='7', trust_source=self.pr7, app='Other')
        self.assertEqual((rc, out['stopped_at']), (2, 'bundle'))
        self.assertIn('Other is not added', out['message'])


class PlainLaunch(Remote):
    """a project without a reload adapter: dev launches with `up`, and a backend URL with a query goes as a secret argument"""

    def setUp(self) -> None:
        keep = patch.object(sys.modules[__name__], 'PROJECT', PROJECT.replace('reload:\n  kind: fake\n  config: {service: metro, ready: Ready}\n', ''))
        keep.start()
        self.addCleanup(keep.stop)
        super().setUp()

    def test_the_first_call_starts_the_service_with_the_backend_and_the_app_with_the_launch_argument(self) -> None:
        rc, out = self.dev(ref='7', trust_source=self.pr7, app='MyApp', backend='https://api.test.example/v1?token=secret')
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.worktree / 'api.txt').read_text().strip(), 'https://api.test.example/v1?token=secret')
        up = next(c for c in self.box.calls if c[0] == 'up')
        self.assertIn('--app-arg=--api-url', up)
        self.assertIn('--secret-arg=frostline.backend', up)
        self.assertNotIn('token=secret', ' '.join(up))
        assert self.box.launch_input is not None
        self.assertEqual(json.loads(self.box.launch_input), {'frostline.backend': 'https://api.test.example/v1?token=secret'})
        self.assertNotIn('token=secret', repr(out))
        self.assertEqual(self.box.requests, [])


class ReloadSettle(Remote):
    """r14 (r11 ruling a): the seconds kept between a reload's app-ready and the next reload are the adapter's own setting"""

    def setUp(self):
        keep = patch.object(sys.modules[__name__], 'PROJECT', PROJECT.replace('ready: Ready}', 'ready: Ready, settle_s: 5}'))
        keep.start()
        self.addCleanup(keep.stop)
        super().setUp()

    def run_dev(self, **more):
        return self.dev(**dict(dict(app='MyApp', backend='https://api.test.example/v1'), **more))

    def test_the_project_value_reaches_the_reload(self):
        self.run_dev(ref='7', trust_source=self.pr7)
        self.box.calls.clear()
        rc, out = self.run_dev(ref='8', trust_source=self.pr8)
        self.assertEqual(rc, 0, out)
        reload = next(r for r in self.box.requests if r['action'] == 'reload')
        self.assertEqual(reload['config']['settle_s'], 5)


class OptionsAndProject(unittest.TestCase):
    def test_the_option_words(self):
        opts = FCL.caller_workflows().dev_options(['--ref', '12', '--app', 'MyApp', '--backend', 'https://api.test.example'])
        self.assertEqual((opts['ref'], opts['app'], opts['backend']), ('12', 'MyApp', 'https://api.test.example'))
        for words in (['--backend', 'ftp://x'], ['--backend', 'https://u:p@x'], ['--backend', 'https://x y'], ['--backend', 'x'],
                      ['--backend'], ['--app', '../x'], ['--app']):
            with self.subTest(words=words), self.assertRaises(DV.DevError):
                FCL.caller_workflows().dev_options(words)

    def test_the_project_file_declares_how_the_backend_is_told(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / '.frostline').mkdir()
            path = Path(d) / '.frostline' / 'project.yaml'
            path.write_text('app: A\nbackend_env: EXPO_PUBLIC_API_URL\nbackend_arg: --api-url\n')
            os.chmod(path, 0o600)
            found, problems = P.read_project_file(d)
            self.assertEqual((found['backend_env'], found['backend_arg'], problems), ('EXPO_PUBLIC_API_URL', '--api-url', []))
            path.write_text('app: A\nbackend_env: lower\nbackend_arg: api url\n')
            found, problems = P.read_project_file(d)
            self.assertEqual(len(problems), 2)
            self.assertNotIn('backend_env', found)


if __name__ == '__main__':
    unittest.main()
