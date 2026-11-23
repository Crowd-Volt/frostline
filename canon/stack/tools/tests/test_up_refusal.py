"""Actual preboot refusals must survive cleanup of a claimed run."""
import contextlib
import os
import plistlib
import socket
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ['FROSTLINE_HOME'] = str(Path(__file__).resolve().parents[2])
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='up-refusal-'))
sys.argv = ['frostline']
import frostline_core as F
from frostline_commands import up_effects  # noqa: E402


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
                        up_effects.execute(args, F.CommandHost(vars(F)))
                self.assertIs(caught.exception, done)
                self.assertEqual(args.metro_url, expected_url)
                self.assertEqual(args.metro_bundle_sha256, expected_digest)

    def test_refused_up_aborts_the_first_touch_tracer_it_started(self):
        # active density r2: a busy refusal after readahead_start (r1: `up --device b1` on a running b1) must not leave the
        # tracer polling to its 240 s deadline; FROSTLINE_TRACE_ABORT_ON_REFUSAL=0 keeps the 4.37.11 behaviour
        for switch in ('1', '0'):
            with self.subTest(switch=switch), tempfile.TemporaryDirectory() as td, \
                    patch.dict(os.environ, {'FROSTLINE_TRACE_ABORT_ON_REFUSAL': switch}):
                stop = Path(td) / '.trace-1.stop'
                args = F.parser().parse_args(['up', 'Inert'])
                busy = F.Fail('busy', 'b1 is already running')
                with patch.object(F.H, 'resolve_app', return_value='/tmp/Inert.app'), \
                        patch.object(F.H, 'launch_settings', return_value={}), \
                        patch.object(F, 'DEVICE', None), patch.object(F, '_ls_prep_wait', return_value=None), \
                        patch.object(F, '_require_metro_forward', return_value=None), \
                        patch.object(F, 'readahead_start', return_value=str(stop)), \
                        patch.object(F, 'read_session', side_effect=busy):
                    with self.assertRaises(F.Fail) as caught:
                        up_effects.execute(args, F.CommandHost(vars(F)))
                self.assertIs(caught.exception, busy)
                self.assertEqual(Path(str(stop) + '.abort').exists(), switch == '1')
                self.assertFalse(stop.exists())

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
                        CALLER='test', USERS=types.SimpleNamespace(claim=claim, is_admin=lambda c: True, user_uid=lambda c: None))
                    for key, value in values.items():
                        stack.enter_context(patch.object(F, key, value))
                    stop_path = str(root / '.trace-1-aa.stop')
                    for name, result in (('_ls_prep_wait', None), ('readahead_start', stop_path),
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
                            up_effects.execute(args, F.CommandHost(vars(F)))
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
                        # active density r2 review (#1180): every one of these refusals comes after the tracer started
                        self.assertTrue(Path(stop_path + '.abort').exists())
                    finally:
                        for fd in fds:
                            with contextlib.suppress(OSError):
                                os.close(fd)

    def _spawn_harness(self, stack, root, fault):
        """cmd_up with staging done and the session written: it fails at `fault` ('log' = opening supervisor.log, 'spawn' =
        starting the supervisor) or hands off ('ok'). Returns (args, stop_path, popen, write_session)."""
        app = root / 'Inert.app'
        app.mkdir()
        (app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'test.inert', 'CFBundleExecutable': 'Inert'}))
        recipe = root / 'recipe.json'
        recipe.write_text('{}')
        args = F.parser().parse_args(['up', '--app', str(app), '--name', 'spawn', '--no-wait'])
        values = dict(STATE=root, RUNS=root / 'runs', AGENT_ROOT=root, R=root, RECIPE=recipe, CANON=root,
                      LAUNCH_LOCK=root / 'launch.lock', DEVICE=None, SOLO=True, GATED=False, MULTI=False, _DEV_ARG=None,
                      CALLER='test', USERS=types.SimpleNamespace(claim=lambda path, caller: None, is_admin=lambda c: True, user_uid=lambda c: None))
        for key, value in values.items():
            stack.enter_context(patch.object(F, key, value))
        stop_path = str(root / '.trace-1-bb.stop')
        rc = dict(bundle_id='test.inert', executable='Inert', app_name='Inert.app', version=None, embedded_js_bundle=False)
        for name, result in (('_ls_prep_wait', None), ('readahead_start', stop_path), ('read_session', None), ('live_sessions', []),
                             ('preflight', 60), ('capacity_check', None), ('_launch_secrets', (None, None)),
                             ('stage_app', (root / 'staged', 'digest', rc)), ('prune_staged', []), ('_bg_processes', []),
                             ('_bg_freeze', None), ('_bg_release_if_due', None), ('_bg_retune', None),
                             ('_cache_launch_warning', None), ('allocate_cpus', (None, {'mode': 'none'}))):
            stack.enter_context(patch.object(F, name, return_value=result))
        stack.enter_context(patch.object(F.H, 'launch_settings', return_value={}))
        stack.enter_context(patch.object(F, '_run_up_preparation', return_value=types.SimpleNamespace(returncode=0, stdout='', stderr='')))
        write = stack.enter_context(patch.object(F, 'write_session'))
        popen = stack.enter_context(patch.object(F.subprocess, 'Popen',
                                                 side_effect=OSError('no supervisor') if fault == 'spawn' else None))
        if fault == 'log':
            real_open = open
            def opener(path, *a, **kw):
                if str(path).endswith('supervisor.log'):
                    raise OSError('cannot open the supervisor log')
                return real_open(path, *a, **kw)
            stack.enter_context(patch.object(up_effects, 'open', opener, create=True))
        return args, stop_path, popen, write

    def test_failures_after_staging_and_at_the_supervisor_spawn_still_abort_the_tracer(self):
        # review of #1180: cmd_up used to forget the tracer once the session dict held the path, long before the supervisor
        # existed; a failure while opening supervisor.log or spawning it (the session already written) left it to run its 240 s
        for fault in ('log', 'spawn'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
                args, stop_path, popen, write = self._spawn_harness(stack, Path(td), fault)
                with self.assertRaises(Exception):
                    up_effects.execute(args, F.CommandHost(vars(F)))
                write.assert_called()   # the booting session had been written
                self.assertTrue(Path(stop_path + '.abort').exists(), fault)

    def test_a_successful_handoff_leaves_the_abort_to_the_supervisor(self):
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            args, stop_path, popen, write = self._spawn_harness(stack, Path(td), 'ok')
            popen.return_value = types.SimpleNamespace(pid=4242, poll=lambda: None)
            up_effects.execute(args, F.CommandHost(vars(F)))
            popen.assert_called()
            self.assertFalse(Path(stop_path + '.abort').exists())   # the supervisor's end (_trace_abort) owns it now

    def test_each_trace_has_its_own_stop_path(self):
        # review of #1180: the path used only the launch pid, so a later invocation in the same process (or after pid reuse)
        # cleared the pending abort of the older tracer or shared its marker
        with tempfile.TemporaryDirectory() as td:
            ra = Path(td)
            started = []
            with patch.object(F, 'readahead_dir', return_value=ra), patch.object(F, 'INSTALLED', True), \
                    patch.object(F.subprocess, 'Popen', side_effect=lambda argv, **kw: started.append(argv) or None), \
                    patch.dict(os.environ, {'FROSTLINE_READAHEAD_TRACE': '1'}):
                first = F.readahead_start(types.SimpleNamespace(app=None, variant=None))
                Path(first + '.abort').touch()   # the first invocation was refused: its tracer is told to quit
                second = F.readahead_start(types.SimpleNamespace(app=None, variant=None))
            self.assertNotEqual(first, second)
            self.assertTrue(Path(first + '.abort').exists())    # the second start did not clear it
            self.assertFalse(Path(second + '.abort').exists())
            self.assertEqual([a[a.index('trace') + 2] for a in started], [first, second])

    def test_old_stop_pairs_are_swept_and_live_ones_kept(self):
        with tempfile.TemporaryDirectory() as td:
            ra = Path(td)
            old, fresh, other = ra / '.trace-1-aa.stop.abort', ra / '.trace-2-bb.stop', ra / 'keep.marshal'
            for f in (old, fresh, other):
                f.touch()
            os.utime(old, (1, 1))
            os.utime(other, (1, 1))
            F._trace_stop_sweep(ra)
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())
            self.assertTrue(other.exists())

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
