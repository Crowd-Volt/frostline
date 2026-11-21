"""R15: what the client adds around a down that keeps the dev source checkout, and the `status` line about a kept checkout.
The service answer is a stub; the keep rows come from frostline_devsource (unit-covered in test_devsource_keep).
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_dev_keep_client"""
import io
import json
import os
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir
import test_dev
from test_dev import FCL
import frostline_devsource as DS   # noqa: F401 - patched where the client imports it

KEPT = [{'stage': 'a' * 20, 'kept': True, 'commit': 'abc123def45678', 'size_bytes': 4096}]
EVICTED = [{'stage': 'b' * 20, 'kept': False, 'evicted': True}]


class DownKeep(unittest.TestCase):
    def setUp(self):
        d = Path(scratch_dir(prefix='fl-keep-cli-')).resolve()
        env = mock.patch.dict(os.environ, {'HOME': str(d / 'home'), 'XDG_STATE_HOME': str(d / 'state')})
        env.start()
        self.addCleanup(env.stop)

    def down(self, argv=('down',), remove_rows=(), json_out=True):
        service = json.dumps({'ok': True, 'state': 'ended'}).encode() + b'\n'
        fake = mock.Mock(return_value=subprocess.CompletedProcess([], 0, stdout=service, stderr=b''))
        out = io.StringIO()
        with mock.patch.object(FCL, 'subprocess', mock.Mock(run=fake)), \
                mock.patch.object(FCL, 'dev_source_device', return_value='loopa'), \
                mock.patch('frostline_svc.names', return_value=[]), \
                mock.patch('frostline_devsource.remove', return_value=list(remove_rows)) as removed:
            with redirect_stdout(out):
                rc = FCL.run_down_with_jobs(list(argv), list(argv), json_out, False)
        return rc, out.getvalue(), fake, removed

    def test_a_down_that_kept_reports_the_checkout_and_purge_is_not_passed_through(self):
        rc, text, fake, removed = self.down(argv=('down', '--purge'), remove_rows=KEPT, json_out=False)
        self.assertEqual((rc, removed.call_args.kwargs.get('purge')), (0, True))
        self.assertNotIn('--purge', fake.call_args.args[0], 'the service does not know the flag')
        self.assertIn('kept the dev source checkout (abc123def456, 4096 bytes) for the next dev; down --purge removes it', text)

    def test_the_json_answer_names_what_was_kept_and_evicted(self):
        rc, text, _, _ = self.down(remove_rows=KEPT + EVICTED)
        answer = json.loads(text.rstrip('\n').split('\n')[-1])
        self.assertEqual(answer['dev_source_kept'], KEPT)
        self.assertEqual(answer['dev_source_evicted'], ['b' * 20])

    def test_a_down_that_removed_says_nothing_new(self):
        rc, text, _, removed = self.down(remove_rows=[{'stage': 'c' * 20, 'kept': False}])
        self.assertEqual(rc, 0)
        self.assertNotIn('kept the dev source', text)
        self.assertEqual(removed.call_args.kwargs.get('purge'), False)

    def test_a_failed_service_down_removes_nothing(self):
        service = json.dumps({'ok': False, 'error': 'busy'}).encode() + b'\n'
        fake = mock.Mock(return_value=subprocess.CompletedProcess([], 1, stdout=service, stderr=b''))
        with mock.patch.object(FCL, 'subprocess', mock.Mock(run=fake)), \
                mock.patch.object(FCL, 'dev_source_device', return_value='loopa'), \
                mock.patch('frostline_svc.names', return_value=[]), \
                mock.patch('frostline_devsource.remove') as removed:
            with redirect_stdout(io.StringIO()) as out:
                rc = FCL.run_down_with_jobs(['down', '--purge'], ['down', '--purge'], True, False)
        self.assertIs(json.loads(out.getvalue())['dev_source_purged'], False)
        self.assertEqual(rc, 1)
        removed.assert_not_called()

    def test_the_status_line_says_a_kept_checkout_and_how_it_goes(self):
        base = {'path': '/s/w', 'commit': 'abc123def45678', 'size_bytes': 4096}
        plain = FCL.dev_source_line(dict(base))
        self.assertIn('Dev source  /s/w (abc123def45678, 4096 bytes)', plain)
        self.assertNotIn('kept', plain)
        import time
        when = time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(1763000000))
        marked = FCL.dev_source_line(dict(base, kept={'at': 1763000000, 'lockfiles': None}))
        self.assertIn('kept %s, frostline down --purge removes it' % when, marked)

    def test_purge_when_only_cache_remains_succeeds_in_human_and_json_modes(self):
        removed_rows = [{'stage': 'a' * 20, 'kept': False}]
        for exit_code in (1, 3):
            # Human mode: service reports no-session and non-zero exit; client still purges and exits 0.
            human_stub = mock.Mock(return_value=subprocess.CompletedProcess(
                [], exit_code, stdout=b'', stderr=b'x no frostline session (no-session)\n'))
            out_h = io.StringIO()
            with mock.patch.object(FCL, 'subprocess', mock.Mock(run=human_stub)), \
                    mock.patch.object(FCL, 'dev_source_device', return_value='loopa'), \
                    mock.patch('frostline_svc.names', return_value=[]), \
                    mock.patch('frostline_devsource.remove', return_value=list(removed_rows)) as removed_h:
                with redirect_stdout(out_h):
                    rc_h = FCL.run_down_with_jobs(['down', '--purge'], ['down', '--purge'], False, False)
            self.assertEqual((rc_h, removed_h.call_args.kwargs.get('purge')), (0, True))
            self.assertIn('purged 1 kept dev source checkout', out_h.getvalue())
            # JSON mode: service reports no-session; client purges and exits 0 with ok: True.
            json_stub = mock.Mock(return_value=subprocess.CompletedProcess(
                [], exit_code, stdout=json.dumps({'ok': False, 'error': 'no-session'}).encode() + b'\n', stderr=b''))
            out_j = io.StringIO()
            with mock.patch.object(FCL, 'subprocess', mock.Mock(run=json_stub)), \
                    mock.patch.object(FCL, 'dev_source_device', return_value='loopa'), \
                    mock.patch('frostline_svc.names', return_value=[]), \
                    mock.patch('frostline_devsource.remove', return_value=list(removed_rows)) as removed_j:
                with redirect_stdout(out_j):
                    rc_j = FCL.run_down_with_jobs(['down', '--purge'], ['down', '--purge'], True, False)
            payload = json.loads(out_j.getvalue())
            self.assertEqual((rc_j, removed_j.call_args.kwargs.get('purge')), (0, True))
            self.assertTrue(payload['ok'])
            self.assertTrue(payload['dev_source_purged'])
            self.assertEqual(payload['dev_source_removed'], ['a' * 20])

    def test_synchronized_concurrent_down_and_dev_client_overlap(self):
        import threading
        repo = Path(os.environ['HOME']).parent / 'repo'
        repo.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
        (repo / 'source').write_text('v1\n')
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        'commit', '-qm', 'test: init'], check=True)
        commit = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
        with mock.patch.object(DS, 'KEEP_MIN_FREE_BYTES', 0):
            with DS.lock():
                DS.checkout('loopa', str(repo), 'main', 8 << 20, lambda _: None)
            stage = DS.checkout_at('loopa')
            down_in_service = threading.Event()
            dev_inside = threading.Event()
            release_dev = threading.Event()
            jobs_seen = {'old': {'state': 'running', 'session': 'loopa', 'created': 1.0, 'token': 't1', 'name': 'old'}}
            stopped = []

            def fake_service_down(*args, **kwargs):
                down_in_service.set()
                dev_inside.wait(timeout=5)
                return subprocess.CompletedProcess([], 0, stdout=json.dumps({'ok': True, 'state': 'ended'}).encode() + b'\n', stderr=b'')

            def fake_dev_run(sm, cli, **kwargs):
                jobs_seen['new'] = {'state': 'running', 'session': 'loopa', 'created': 2.0, 'token': 't2',
                                    'name': 'new', 'cwd': str(stage / 'worktree')}
                dev_inside.set()
                release_dev.wait(timeout=5)
                return 0, {'ok': True, 'stages': [], 'running': {'device': {'up': True, 'session': 's2'}}}

            def run_down():
                try:
                    with redirect_stdout(io.StringIO()):
                        FCL.run_down_with_jobs(['down', '--purge'], ['down', '--purge'], True, False)
                finally:
                    release_dev.set()

            with mock.patch.object(FCL, 'subprocess', mock.Mock(run=fake_service_down)), \
                    mock.patch.object(FCL, 'dev_source_device', return_value='loopa'), \
                    mock.patch.object(FCL, 'DEVICE_ARG', 'loopa'), \
                    mock.patch('frostline_svc.names', side_effect=lambda: list(jobs_seen)), \
                    mock.patch('frostline_svc.current', side_effect=lambda n: jobs_seen.get(n)), \
                    mock.patch('frostline_svc.stop', side_effect=lambda n, why: stopped.append((n, why)) or jobs_seen[n]), \
                    mock.patch('frostline_svc.start'), \
                    mock.patch('frostline_dev.dev', side_effect=fake_dev_run):
                t = threading.Thread(target=run_down)
                t.start()
                self.assertTrue(down_in_service.wait(timeout=5))
                rc, _ = FCL.dev_from_source({'repo': str(repo), 'ref': 'main', 'trust_source': commit,
                                             'dry_run': False, 'build': False, 'no_recipe': True}, lambda _: None, False)
                t.join(timeout=5)
            self.assertEqual(rc, 0)
            self.assertEqual([n for n, _ in stopped], ['old'], 'only the job from before down is stopped; new dev job survives')
            self.assertTrue((stage / 'worktree').is_dir(), 'older down --purge must not delete active dev tree')
            self.assertEqual(DS.read(stage / 'receipt.json').get('session'), 's2')

    def test_purge_skipping_leased_stage_reports_and_exits_nonzero(self):
        leased_rows = [{'stage': 'a' * 20, 'kept': False, 'skipped_leased': True}]
        for service_rc, service_out, json_out in (
                (0, json.dumps({'ok': True, 'state': 'ended'}).encode() + b'\n', True),
                (0, b'ended\n', False),
                (3, json.dumps({'ok': False, 'error': 'no-session'}).encode() + b'\n', True),
                (3, b'', False)):
            with self.subTest(service_rc=service_rc, json_out=json_out):
                fake = mock.Mock(return_value=subprocess.CompletedProcess(
                    [], service_rc, stdout=service_out, stderr=b'no-session\n' if service_rc else b''))
                out = io.StringIO()
                with mock.patch.object(FCL, 'subprocess', mock.Mock(run=fake)), \
                        mock.patch.object(FCL, 'dev_source_device', return_value='loopa'), \
                        mock.patch('frostline_svc.names', return_value=[]), \
                        mock.patch('frostline_devsource.remove', return_value=list(leased_rows)):
                    with redirect_stdout(out):
                        rc = FCL.run_down_with_jobs(['down', '--purge'], ['down', '--purge'], json_out, False)
                self.assertNotEqual(rc, 0, 'purge that skipped a leased stage must never exit 0')
                text = out.getvalue()
                if json_out:
                    payload = json.loads(text.rstrip('\n').split('\n')[-1])
                    self.assertIs(payload['ok'], False)
                    self.assertIs(payload['dev_source_purged'], False)
                    self.assertEqual(payload['dev_source_in_use'], ['a' * 20])
                else:
                    self.assertIn('was not purged because another dev command is using it', text)
                    self.assertNotIn('purged 1 kept', text)


if __name__ == '__main__':
    unittest.main()
