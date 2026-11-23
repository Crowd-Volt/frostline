"""agent-loop lane, round 10: services and jobs belong to a device. Two agents of one account on two devices get two services; a project
service marked `shared: true` is started once per account and project, counted by the devices that use it, and stopped when the last of
them goes down. The supervisors and commands are real (`sleep`); the device table and the device verbs are fakes.
Run: python3 -m unittest canon/stack/tools/tests/test_svc_scope.py"""
from _scratch import scratch_dir
import importlib.util
import io
import json
import os
import sys
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-scope-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import frostline_dev as DV       # noqa: E402
import frostline_project as P    # noqa: E402
import frostline_svc as S        # noqa: E402
sys.argv = _argv
_cspec = importlib.util.spec_from_file_location('frostline_client_scope', TOOLS_DIR / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(_cspec)
_cspec.loader.exec_module(FCL)

METRO = {'run': 'sleep 6131', 'shared': True}
API = {'run': 'sleep 6132'}


def alive(job):
    # The supervisor publishes the terminal state after stopping the command, just before it exits itself.
    return S.alive(job.get('child'))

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
        self.d = Path(scratch_dir(prefix='fl-scope-p-')).resolve()
        env = mock.patch.dict(os.environ, {'HOME': str(self.d / 'home'), 'XDG_STATE_HOME': str(self.d / 'state')})
        env.start()
        self.addCleanup(env.stop)
        (self.d / 'home').mkdir()
        self.addCleanup(self.stop_all)
        self.root = str(self.d / 'repo')
        Path(self.root).mkdir()

    def stop_all(self):
        for n in S.names():
            try:
                S.stop(n)
            except Exception:   # noqa: BLE001
                pass

    def svc(self, device, *words, defs=None, live=None, root=None):
        return S.run('svc', list(words), device=device, live=live,
                     project={'services': defs if defs is not None else {'metro': METRO, 'api': API}, 'root': root or self.root})


class PrivateByDevice(Base):
    def test_two_devices_get_a_private_service_each_and_down_only_stops_your_own(self):
        a = self.svc('d1', 'up', 'api')['jobs'][0]
        b = self.svc('d2', 'up', 'api')['jobs'][0]
        self.assertNotEqual(a['pid'], b['pid'])
        self.assertEqual((a['scope'], a['device'], b['scope'], b['device']), ('device', 'd1', 'device', 'd2'))
        rows = self.svc('d1', 'status')['jobs']
        self.assertEqual(sorted((r['name'], r['device']) for r in rows), [('api', 'd1'), ('api', 'd2')])
        self.assertEqual(self.svc('d1', 'status', 'api')['jobs'][0]['device'], 'd1')   # a name means your own
        self.assertEqual(self.svc('d2', 'status', 'api')['jobs'][0]['device'], 'd2')
        out = self.svc('d1', 'down')
        self.assertEqual([x['device'] for x in out['stopped']], ['d1'])
        self.assertTrue(alive(S.current(S.scope_key('api', 'd2'))))
        end = time.monotonic() + 10   # `down` has signalled it; the supervisor's exit can take a moment on a busy box
        while alive(S.current(S.scope_key('api', 'd1'))) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(alive(S.current(S.scope_key('api', 'd1'))))
        self.assertEqual(len(self.svc('d2', 'down', '--every-device')['stopped']), 1)

    def test_the_same_name_on_one_device_still_runs_once_and_a_name_with_no_device_is_the_default_device(self):
        self.svc(None, 'up', 'api')
        with self.assertRaises(S.SvcError) as caught:
            self.svc('default', 'up', 'api')
        self.assertEqual(caught.exception.kind, 'running')
        self.assertEqual(self.svc('d9', 'up', 'api')['jobs'][0]['device'], 'd9')   # another device is not in its way

    def test_output_shows_the_scope(self):
        self.svc('d1', 'up', 'api')
        self.svc('d2', 'up', 'metro')
        text = '\n'.join(S.lines_of(self.svc('d1', 'status')))
        self.assertIn('device d1', text)
        self.assertIn('shared by d2', text)

    def test_a_job_from_before_the_scoping_is_still_found_by_name(self):
        legacy = S.jobs_root(create=True) / 'old'
        # a job folder with a plain name, as 4.37.8.4 made them: found, and counted as the default device's
        legacy.mkdir(mode=0o700)
        S.write_job('old', {'name': 'old', 'kind': 'svc', 'state': 'exited', 'exit_code': 0, 'ended': time.time(), 'created': time.time()})
        self.assertEqual(S.find_key('old', 'd1'), 'old')
        self.assertEqual(self.svc('d1', 'status', 'old')['jobs'][0]['name'], 'old')


class WhenASessionLeaves(Base):
    def test_every_service_and_job_of_the_device_stops_and_nothing_of_a_neighbour(self):
        for device in ('a-s1', 'a-s2'):
            self.svc(device, 'up', 'api')
        S.start('tied', ['sleep', '6133'], kind='job', device='a-s1', session='a-s1')
        S.start('plain', ['sleep', '6134'], kind='job', device='a-s1')
        self.svc('a-s1', 'up', 'metro')
        self.svc('a-s2', 'up', 'metro')   # shared by both
        stopped = S.stop_device('a-s1')
        self.assertEqual(sorted(x['name'] for x in stopped), ['api', 'plain', 'tied'])
        self.assertFalse(alive(S.current(S.scope_key('api', 'a-s1'))))
        self.assertTrue(alive(S.current(S.scope_key('api', 'a-s2'))))
        shared = [S.current(n) for n in S.names() if (S.current(n) or {}).get('scope') == 'shared'][0]
        self.assertTrue(alive(shared))                          # a-s2 still uses it
        self.assertEqual([u['device'] for u in S.read_users(shared['key'])], ['a-s2'])
        S.stop_device('a-s2')
        self.assertFalse(alive(S.current(shared['key'])))       # the last device out stops it
        self.assertEqual(S.stop_device('a-s2'), [])             # and it is idempotent

    def test_the_keepers_scope_is_not_a_device_so_a_device_going_down_never_stops_its_own_keeper(self):
        S.start('keep-abc', ['sleep', '6135'], kind='job', device='keeper')
        S.stop_device('a-abc')
        self.assertTrue(alive(S.current(S.scope_key('keep-abc', 'keeper'))))


class SharedService(Base):
    def test_two_devices_share_one_metro_started_once_and_counted(self):
        first = self.svc('d1', 'up', 'metro')['jobs'][0]
        second = self.svc('d2', 'up', 'metro')['jobs'][0]
        self.assertEqual(first['pid'], second['pid'])   # one process
        self.assertTrue(second.get('already_running'))
        self.assertEqual((second['scope'], second['devices']), ('shared', ['d1', 'd2']))
        self.assertEqual(len([j for j in self.svc('d1', 'status')['jobs'] if j['name'] == 'metro']), 1)
        self.svc('d2', 'up', 'metro')   # again: counted once
        self.assertEqual(self.svc('d1', 'status', 'metro')['jobs'][0]['devices'], ['d1', 'd2'])

    def test_two_devices_that_start_the_shared_service_at_the_same_moment_still_get_one(self):
        import threading
        out = {}

        def go(device):
            try:
                out[device] = self.svc(device, 'up', 'metro')['jobs'][0]
            except S.SvcError as e:   # pragma: no cover - the failure this test is for
                out[device] = e
        threads = [threading.Thread(target=go, args=(d,)) for d in ('d1', 'd2', 'd3')]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(sorted(out), ['d1', 'd2', 'd3'], out)
        self.assertTrue(all(isinstance(v, dict) for v in out.values()), out)
        self.assertEqual(len({v['pid'] for v in out.values()}), 1)
        self.assertEqual(sorted(S.read_users(S.scope_key('metro', None, self.root)), key=lambda r: r['device'])[0]['device'], 'd1')
        self.assertEqual(sorted(r['device'] for r in S.read_users(S.scope_key('metro', None, self.root))), ['d1', 'd2', 'd3'])

    def test_the_last_device_down_stops_the_shared_service_and_not_before(self):
        self.svc('d1', 'up', 'metro')
        self.svc('d2', 'up', 'metro')
        key = S.scope_key('metro', None, self.root)
        out = self.svc('d1', 'down', 'metro')
        self.assertEqual(out['stopped'], [])
        self.assertEqual([x['devices'] for x in out['still_used']], [['d2']])
        self.assertIn('keeps running: still used by d2', '\n'.join(S.lines_of(out)))
        self.assertTrue(alive(S.current(key)))
        out = self.svc('d2', 'down')   # no name: this device's own, and a let-go of the shared ones it uses
        self.assertEqual([x['name'] for x in out['stopped']], ['metro'])
        self.assertFalse(alive(S.current(key)))

    def test_frostline_down_of_a_device_lets_go_and_the_last_one_stops_it(self):
        self.svc('d1', 'up', 'metro')
        self.svc('d2', 'up', 'metro')
        key = S.scope_key('metro', None, self.root)
        self.assertEqual(S.stop_session('d1'), [])
        self.assertTrue(alive(S.current(key)))
        self.assertEqual([x['name'] for x in S.stop_session('d2')], ['metro'])
        self.assertFalse(alive(S.current(key)))

    def test_a_device_that_went_away_without_a_down_is_forgotten_and_a_fresh_one_is_not(self):
        key = S.scope_key('metro', None, self.root)
        self.svc('d1', 'up', 'metro')
        self.svc('d2', 'up', 'metro')
        rows = S.read_users(key)
        for row in rows:
            row['since'] = time.time() - 3600   # both joined long ago
        S.write_users(key, rows)
        self.svc('d3', 'up', 'metro', live={'d2', 'd3'})   # d1 is not up any more
        self.assertEqual([u['device'] for u in S.read_users(key)], ['d2', 'd3'])
        self.svc('d4', 'up', 'metro', live={'d4'})   # d2 and d3 are not in the table, but only d3 joined a moment ago
        self.assertEqual([u['device'] for u in S.read_users(key)], ['d3', 'd4'])
        got, stopped = S.release_shared(key, 'd3', live={'d4'})
        self.assertFalse(stopped)
        got, stopped = S.release_shared(key, 'd4', live={'d4'})
        self.assertTrue(stopped)

    def test_a_shared_service_is_one_per_project_and_a_stopped_one_starts_again(self):
        other = str(self.d / 'other')
        Path(other).mkdir()
        a = self.svc('d1', 'up', 'metro')['jobs'][0]
        b = self.svc('d1', 'up', 'metro', root=other)['jobs'][0]
        self.assertNotEqual(a['pid'], b['pid'])
        self.svc('d1', 'down', 'metro')
        again = self.svc('d1', 'up', 'metro')['jobs'][0]
        self.assertNotEqual(again['pid'], a['pid'])
        self.assertEqual(again['devices'], ['d1'])
        self.assertFalse(again.get('already_running'))

    def test_a_shared_service_needs_the_project_and_the_project_file_reads_the_flag(self):
        with self.assertRaises(S.SvcError):
            S.run('svc', ['up', 'metro'], device='d1', project={'services': {'metro': METRO}})
        project = self.d / 'p'
        (project / '.frostline').mkdir(parents=True)
        (project / '.frostline' / 'project.yaml').write_text(
            'services:\n  metro:\n    run: sleep 61\n    shared: true\n  api:\n    run: sleep 62\n  bad:\n    run: sleep 63\n    shared: maybe\n')
        services, problems = P.read_services(str(project))
        self.assertTrue(services['metro']['shared'])
        self.assertNotIn('shared', services['api'])
        self.assertTrue(any('shared is true or false' in p for p in problems))

    def test_dry_run_says_which_services_are_shared(self):
        out = self.svc('d1', 'up', '--all', '--dry-run')
        scopes = {w['name']: w['scope'] for w in out['would_start']}
        self.assertEqual(scopes, {'api': 'device', 'metro': 'shared'})
        self.assertIn('shared by the devices that use it', '\n'.join(S.lines_of(out)))


class DevAndClient(Base):
    PROJECT = ('app: MyApp\nbundle: build/MyApp.app\nservices:\n  api:\n    run: sleep 6141\n'
               '  metro:\n    run: sleep 6142\n    shared: true\n')

    def setUp(self):
        super().setUp()
        self.repo = Path(self.root)
        (self.repo / '.frostline').mkdir()
        (self.repo / 'build' / 'MyApp.app').mkdir(parents=True)
        (self.repo / 'build' / 'MyApp.app' / 'MyApp').write_text('binary')
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        (self.repo / '.frostline' / 'project.yaml').write_text(self.PROJECT)
        self.sessions = {}

    def cli(self, device):
        def call(args):
            if args[0] == 'apps':
                return 0, {'ok': True, 'apps': [{'name': 'MyApp', 'bundle_id': 'com.x'}]}
            if args[0] == 'status':
                s = self.sessions.get(device)
                return (0, dict(s, state='ready')) if s else (3, {'ok': False, 'error': 'no-session'})
            if args[0] == 'add':
                return 0, {'ok': True}
            if args[0] == 'up':
                self.sessions[device] = {'app': {'bundle_id': 'com.x', 'display': 'MyApp'}, 'remaining_s': 900, 'device': device}
                return 0, {'ok': True, 'state': 'ready'}
            raise AssertionError(args)
        return call

    def dev(self, device, **kw):
        sm = P.summary(self.repo, home=self.d / 'home')
        return DV.dev(sm, self.cli(device), device=device, no_recipe=True, **kw)

    def test_dev_on_two_devices_gets_a_private_api_each_and_one_shared_metro(self):
        rc1, out1 = self.dev('d1')
        rc2, out2 = self.dev('d2')
        self.assertEqual((rc1, rc2), (0, 0), (out1, out2))
        rows = [S.public(S.current(n)) for n in S.names()]
        self.assertEqual(sorted((r['name'], r['scope']) for r in rows), [('api', 'device'), ('api', 'device'), ('metro', 'shared')])
        metro = next(r for r in rows if r['name'] == 'metro')
        self.assertEqual(metro['devices'], ['d1', 'd2'])
        d2_service = next(s for s in out2['stages'] if s['stage'] == 'service metro')
        self.assertTrue(d2_service['skipped'])
        self.assertIn('shared: this device now uses it', d2_service['detail'])

    def test_project_status_looks_at_your_own_device_and_the_shared_service(self):
        self.dev('d1')
        sm = P.summary(self.repo, home=self.d / 'home')
        d1 = DV.project_status(sm, self.cli('d1'), device='d1')
        d2 = DV.project_status(sm, self.cli('d2'), device='d2')
        got = lambda out, name: next(c for c in out['checks'] if c['check'] == name)   # noqa: E731
        self.assertTrue(got(d1, 'service api')['ok'])
        self.assertFalse(got(d2, 'service api')['ok'])   # d1's api is not d2's
        self.assertTrue(got(d2, 'service metro')['ok'])   # the shared one is
        self.assertIn('shared', got(d2, 'service metro')['detail'])

    def test_the_client_scopes_by_device_and_down_releases_the_shared_service(self):
        with mock.patch.object(FCL, 'DEVICE_ARG', 'd7'):
            self.assertEqual(FCL.scope_device(), 'd7')
        with mock.patch.object(FCL, 'DEVICE_ARG', None), mock.patch('frostline_users.multi_user', return_value=False):
            self.assertEqual(FCL.scope_device(), 'default')
        with mock.patch.object(FCL, 'DEVICE_ARG', 'd1'), mock.patch('frostline_users.multi_user', return_value=False), \
                mock.patch.object(FCL.os, 'getcwd', return_value=self.root):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = FCL.svc_as_caller(['svc', 'up', 'api', '--', 'sleep', '6150'], True, False)
            self.assertEqual(rc, 0, out.getvalue())
            self.assertEqual(json.loads(out.getvalue())['jobs'][0]['device'], 'd1')
        self.assertEqual(S.names(), ['api@d1'])


if __name__ == '__main__':
    unittest.main()
