"""Actual preboot refusals must survive cleanup of a claimed run."""
from _scratch import scratch_dir
import contextlib
import os
from pathlib import Path
import plistlib
import socket
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ['FROSTLINE_HOME'] = str(Path(__file__).resolve().parents[2])
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='up-refusal-'))
sys.argv = ['frostline']
import frostline as F


class UpRefusal(unittest.TestCase):
    def test_metro_flag_uses_the_stored_route_unless_url_is_explicit(self):
        url = '127.0.0.1:8097'
        digest = 'ab' * 32
        for flags, expected_url, expected_digest in (
            ([], url, digest),
            (['--metro'], url, digest),
            (['--metro', '--metro-url', '127.0.0.1:8099'], '127.0.0.1:8099', None),
            (['--metro', '--metro-bundle-sha256', 'cd' * 32], url, 'cd' * 32),
        ):
            with self.subTest(flags=flags):
                args = F.parser().parse_args(['up', 'Inert', *flags])
                done = F.Fail('usage', 'stop before launch')
                with patch.object(F.H, 'resolve_app', return_value='/tmp/Inert.app'), \
                        patch.object(F.H, 'launch_settings', return_value={'metro_url': url, 'metro_bundle_sha256': digest}), \
                        patch.object(F, 'DEVICE', None), patch.object(F, '_ls_prep_wait', side_effect=done):
                    with self.assertRaises(F.Fail) as caught:
                        F.cmd_up(args)
                self.assertIs(caught.exception, done)
                self.assertEqual(args.metro_url, expected_url)
                self.assertEqual(args.metro_bundle_sha256, expected_digest)

    def test_original_refusals_and_evidence(self):
        for case in ('stage', 'live-stage', 'missing-app', 'time-scale', 'capacity'):
            for evidence in (False, True):
                with self.subTest(case=case, evidence=evidence), tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
                    root = Path(td)
                    app = root / 'Inert.app'
                    app.mkdir()
                    (app / 'Info.plist').write_bytes(plistlib.dumps({
                        'CFBundleIdentifier': 'test.inert', 'CFBundleExecutable': 'Absent'}))
                    recipe = root / 'recipe.json'
                    recipe.write_text('{}')
                    args = F.parser().parse_args(['up', '--app', str(app), '--name', 'refused'])
                    args.time_scale = 1001 if case == 'time-scale' else 1
                    args.dev = case == 'live-stage'
                    if case == 'missing-app':
                        args.app = str(root / 'Missing.app')
                    if case == 'capacity':
                        args.app = None
                        args.cpus = 'auto'
                    def claim(path, caller):
                        if evidence:
                            (path / 'owner.json').write_text('{"owner":"test"}')
                            (path / 'recovery.txt').write_text('keep')
                    values = dict(STATE=root, RUNS=root / 'runs', AGENT_ROOT=root, R=root,
                        RECIPE=recipe, CANON=root, LAUNCH_LOCK=root / 'launch.lock',
                        DEVICE=None, SOLO=True, GATED=False, MULTI=True, _DEV_ARG=None,
                        CALLER='test', USERS=types.SimpleNamespace(claim=claim, is_admin=lambda c: True))
                    for key, value in values.items():
                        stack.enter_context(patch.object(F, key, value))
                    for name, result in (('_ls_prep_wait', None), ('readahead_start', None),
                            ('read_session', None), ('live_sessions', []), ('preflight', 60),
                            ('capacity_check', None), ('_launch_secrets', (None, None))):
                        stack.enter_context(patch.object(F, name, return_value=result))
                    stack.enter_context(patch.object(F.H, 'launch_settings', return_value={}))
                    stack.enter_context(patch.object(F, '_run_up_preparation', return_value=types.SimpleNamespace(returncode=0, stdout='', stderr='')))
                    write = stack.enter_context(patch.object(F, 'write_session'))
                    launch = stack.enter_context(patch.object(F.subprocess, 'Popen'))
                    expected = F.Fail('full', 'capacity refused', retained='detail')
                    stack.enter_context(patch.object(F, 'allocate_cpus', side_effect=expected))
                    live_error = F.Fail('usage', 'live staging refused', retained='detail')
                    stack.enter_context(patch.object(F, 'stage_live', side_effect=live_error))
                    real_open, fds = os.open, []
                    def opened(*a, **kw):
                        fd = real_open(*a, **kw)
                        fds.append(fd)
                        return fd
                    stack.enter_context(patch.object(F.os, 'open', side_effect=opened))
                    try:
                        with self.assertRaises(F.Fail) as caught:
                            F.cmd_up(args)
                        error = caught.exception
                        if case == 'stage':
                            self.assertIn('executable is missing', error.message)
                            self.assertEqual(error.extra['executable'], 'Absent')
                        elif case == 'live-stage':
                            self.assertIs(error, live_error)
                        elif case == 'capacity':
                            self.assertIs(error, expected)
                        else:
                            self.assertIn('no app at' if case == 'missing-app' else '--time-scale', error.message)
                        run = root / 'runs' / 'refused'
                        self.assertEqual(run.exists(), evidence)
                        if evidence:
                            self.assertEqual((run / 'owner.json').read_text(), '{"owner":"test"}')
                            self.assertEqual((run / 'recovery.txt').read_text(), 'keep')
                        write.assert_not_called()
                        launch.assert_not_called()
                    finally:
                        for fd in fds:
                            with contextlib.suppress(OSError):
                                os.close(fd)

    def test_refused_metro_ends_the_launch_before_the_dev_launcher_can_draw(self):
        with socket.socket() as upstream, tempfile.TemporaryDirectory() as td:
            upstream.bind(('127.0.0.1', 0))
            addr = '127.0.0.1:%d' % upstream.getsockname()[1]
            app = dict(dir='/app', receipt_sha256='x', app_name='App.app', executable='App', metro=True, metro_url=addr)
            state = dict(id='metro', run=td, recipe_sha256='x', variant='stock', app_seconds=60, app=app)
            with patch.object(F, 'STATE', Path(td)), patch.object(F, 'read_session', return_value=state), \
                    patch.object(F, 'supervisor_merge') as update, patch.object(F.subprocess, 'Popen') as launch:
                self.assertEqual(F.cmd_supervise('metro'), 4)
            launch.assert_not_called()
            row = update.call_args.args[-1]
            self.assertEqual(row['state'], 'failed')
            self.assertIn(f'Metro upstream {addr} refused the connection', row['reason'])
            upstream.listen()
            self.assertFalse(F.metro_upstream_refused(addr))

    def test_metro_timeout_is_not_a_connection_refusal(self):
        with patch('socket.create_connection', side_effect=TimeoutError):
            self.assertFalse(F.metro_upstream_refused('127.0.0.1:8081'))

if __name__ == '__main__':
    unittest.main()
