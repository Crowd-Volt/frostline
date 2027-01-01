"""Actual preboot refusals clean up after themselves."""
import contextlib
import os
import plistlib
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

READY = types.SimpleNamespace(returncode=0, stdout='', stderr='')


class KitCheck:
    ended = False

    def __init__(self, returncode: int = 0, stdout: str = '') -> None:
        self.answer = types.SimpleNamespace(args=['python3', '-B', 'kit_verify.py'], returncode=returncode, stdout=stdout, stderr='')

    def result(self, _deadline: float) -> types.SimpleNamespace:
        return self.answer

    def end(self) -> None:
        self.ended = True


class UpRefusal(unittest.TestCase):
    def setUp(self) -> None:
        self.kit = KitCheck()


    def test_refused_up_aborts_the_first_touch_tracer_it_started(self):
        # active density r2: a busy refusal after readahead_start (r1: `up --device b1` on a running b1) must not leave the
        # tracer polling to its 240 s deadline (the off switch expired in 4.37.17)
        for switch in ('1',):
            with self.subTest(switch=switch), tempfile.TemporaryDirectory() as td:
                stop = Path(td) / '.trace-1.stop'
                args = F.parser().parse_args(['up', 'Inert'])
                busy = F.Fail('busy', 'b1 is already running')
                with patch.object(F.H, 'resolve_app', return_value='/tmp/Inert.app'), \
                        patch.object(F.H, 'launch_settings', return_value={}), \
                        patch.object(F, 'DEVICE', None), patch.object(F, '_ls_prep_wait', return_value=None), \
                        patch.object(F, 'readahead_start', return_value=str(stop)), \
                        patch.object(F, 'read_session', side_effect=busy):
                    with self.assertRaises(F.Fail) as caught:
                        up_effects.execute(args, F.CommandHost(vars(F)))
                self.assertIs(caught.exception, busy)
                self.assertTrue(Path(str(stop) + '.abort').exists())
                self.assertFalse(stop.exists())


    def test_original_refusals_and_evidence(self):
        for case in ('stage', 'live-stage', 'missing-app', 'time-scale', 'capacity'):
            for evidence in (False,):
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
                    values = dict(STATE=root, RUNS=root / 'runs', AGENT_ROOT=root, R=root,
                        RECIPE=recipe, CANON=root, LAUNCH_LOCK=root / 'launch.lock',
                        DEVICE=None, SOLO=True, GATED=False, _DEV_ARG=None)
                    for key, value in values.items():
                        stack.enter_context(patch.object(F, key, value))
                    stop_path = str(root / '.trace-1-aa.stop')
                    for name, result in (('_ls_prep_wait', None), ('readahead_start', stop_path),
                            ('read_session', None), ('live_sessions', []), ('preflight', 60),
                            ('capacity_check', None), ('_launch_secrets', (None, None))):
                        stack.enter_context(patch.object(F, name, return_value=result))
                    stack.enter_context(patch.object(F.H, 'launch_settings', return_value={}))
                    stack.enter_context(patch.object(F, '_run_up_preparation', return_value=READY))
                    stack.enter_context(patch.object(F, '_UpPreparation', return_value=KitCheck()))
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
                      LAUNCH_LOCK=root / 'launch.lock', DEVICE=None, SOLO=True, GATED=False, _DEV_ARG=None)
        for key, value in values.items():
            stack.enter_context(patch.object(F, key, value))
        stop_path = str(root / '.trace-1-bb.stop')
        rc = dict(bundle_id='test.inert', executable='Inert', app_name='Inert.app', version=None, embedded_js_bundle=False, entries=[])
        for name, result in (('_ls_prep_wait', None), ('readahead_start', stop_path), ('read_session', None), ('live_sessions', []),
                             ('preflight', 60), ('capacity_check', None), ('_launch_secrets', (None, None)),
                             ('stage_app', (root / 'staged', 'digest', rc)), ('metal_refused', None), ('prune_staged', []), ('_bg_processes', []),
                             ('_bg_freeze', None), ('_bg_release_if_due', None), ('_bg_retune', None),
                             ('_cache_launch_warning', None), ('allocate_cpus', (None, {'mode': 'none'}))):
            stack.enter_context(patch.object(F, name, return_value=result))
        stack.enter_context(patch.object(F.H, 'launch_settings', return_value={}))
        stack.enter_context(patch.object(F, '_run_up_preparation', return_value=READY))
        stack.enter_context(patch.object(F, '_UpPreparation', return_value=self.kit))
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

    def test_a_kit_that_changed_starts_nothing(self) -> None:
        # the check runs beside the staging: its answer comes before the start's record, and before what else went wrong there
        for stages in (True, False):
            self.kit = KitCheck(returncode=1, stdout='kit verify: differs: stack/tools/frostline.py')
            with self.subTest(stages=stages), tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
                args, _stop, popen, write = self._spawn_harness(stack, Path(td), 'ok')
                if not stages:
                    stack.enter_context(patch.object(F, 'stage_app', side_effect=F.Fail('usage', 'no such app')))
                with self.assertRaises(F.Fail) as caught:
                    up_effects.execute(args, F.CommandHost(vars(F)))
                self.assertEqual(caught.exception.kind, 'verify')
                self.assertIn('frostline.py', str(caught.exception))
                write.assert_not_called()
                popen.assert_not_called()
                self.assertTrue(self.kit.ended)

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
            self.assertFalse(Path(stop_path + '.abort').exists())   # the core's stop (hostfacts traceAbort) owns it now

    def test_only_a_phone_shares_the_machines_lock(self) -> None:
        """a start without a device holds it alone until its down: the kit's own quiet starts neither wait for it nor hold it up"""
        for device, shares in (('d1', 1), (F.BG_DEVICE, 0), (F.LS_DEVICE, 0)):
            with self.subTest(device=device), tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
                args, _stop, popen, _write = self._spawn_harness(stack, Path(td), 'ok')
                popen.return_value = types.SimpleNamespace(pid=4242, poll=lambda: None)
                stack.enter_context(patch.object(F, 'DEVICE', device))
                stack.enter_context(patch.object(F, 'HOST_LOCK', Path(td) / 'host.lock'))
                asked = stack.enter_context(patch.object(up_effects, 'share_the_box', return_value=0.0))
                up_effects.execute(args, F.CommandHost(vars(F)))
                popen.assert_called()
                self.assertEqual(asked.call_count, shares)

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


if __name__ == '__main__':
    unittest.main()
