"""Founder's agent (11-19): a 95 s take at 3x, time scale 6, --max-mb 40000: the host duration cap, the frames' size and the session's
remaining time were found out one failure at a time. `record` now refuses up front with the arithmetic and says what fits, and
--fps / --every keep at most one presented frame per interval of APP time.
Run: python3 -m unittest canon/stack/tools/tests/test_record_fit.py"""
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Never
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-rfit-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_record as REC  # noqa: E402
from test_record import FakeCompositor  # noqa: E402
from test_record_live import FakeDisplayHost, H, W, shot  # noqa: E402


def args(*argv):
    a = F.parser().parse_args(['record', '/tmp/x'] + list(argv))
    a.seconds = F.dur(a.seconds if a.seconds is not None else 10, '--seconds', 's')
    if a.max_mb is None:   # dj-field B9: cmd_record sizes it first (REC.size_take); these cases keep the old fixed default
        a.max_mb = REC.DEFAULT_MAX_MB
    return a


def frames_dir(scale=3, w=402, h=874):
    d = Path(scratch_dir(prefix='fl-rfit-f-'))   # removed at exit
    (d / 'display.present').write_bytes(struct.pack('<IIQQQddIIII', REC.MAGIC, 1, 0, 1, 1, 0.0, 0.0, w * scale, h * scale, scale, 0) + b'\0' * 64)
    return d


class Fit(unittest.TestCase):
    def auto_budget_preflight(self, free_mb: int, *argv: str) -> tuple[int, float]:
        a = F.parser().parse_args(['record', '/tmp/x', '--raw', *argv])
        session = {'frames': str(frames_dir(1))}

        class PreflightDone(Exception):
            pass

        with (mock.patch.object(REC, '_free_mb', return_value=free_mb),
              mock.patch.object(F, 'read_session', return_value=None),
              mock.patch.object(F, 'require_read', return_value=session),
              mock.patch.object(F, 'slowmo_check', side_effect=PreflightDone)):
            with self.assertRaises(PreflightDone):
                F.cmd_record(a, session=session)
        return a.max_mb, a.seconds

    def test_20_minute_take_fits_with_the_raw_frame_budget_and_disk_reserve(self) -> None:
        budget, duration = self.auto_budget_preflight(
            60_000, '--seconds', '1200', '--fps', '30', '--scale', '1',
        )
        self.assertEqual(duration, 1200)
        self.assertGreaterEqual(budget, math.ceil(1200 * 30 * 402 * 874 * 4 / 1e6))
        self.assertLessEqual(budget, 60_000 - REC.DISK_RESERVE_MB)
        with self.assertRaises(F.Fail) as refused:
            self.auto_budget_preflight(40_000, '--seconds', '1200', '--fps', '30', '--scale', '1')
        self.assertIn('this take cannot fit --max-mb', refused.exception.message)
        frames = frames_dir(1)
        recorder = REC.Recorder(frames, frames, duration)
        self.assertEqual(recorder.seconds, 1200)
        self.assertGreaterEqual(recorder.max_frames, 1200 * 60)

    def test_cli_refuses_an_over_cap_background_take_at_invocation(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            out = root / 'take'
            result = subprocess.run(
                [sys.executable, '-B', str(HERE / 'frostline.py'), '--json',
                 'record', str(out), '--background', '--seconds', 'wall:1201s'],
                env=dict(os.environ, FROSTLINE_STATE=str(root / 'state')),
                cwd=root, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            error = json.loads(result.stdout)
            self.assertEqual(error['error'], 'usage')
            self.assertIn('1200 host seconds', error['message'])
            self.assertFalse(out.exists())

    def test_auto_budget_uses_the_two_gb_reserve(self) -> None:
        budget, _ = self.auto_budget_preflight(3500, '--seconds', '10', '--fps', '30')
        self.assertGreater(budget, 420)
        self.assertLessEqual(budget, 3500 - 2048)

    def test_staged_background_output_is_kept_only_if_a_worker_may_own_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage = root / 'stage'
            stage.mkdir()
            output = stage / 'take'
            session = {'id': 'take-session', 'frames': str(frames_dir(1))}
            with (mock.patch.object(F.USERS, 'stage_roots', return_value=[stage]),
                  mock.patch.object(F.USERS, 'user_uid', return_value=os.getuid()),
                  mock.patch.object(F.USERS, 'is_admin', return_value=False),
                  mock.patch.multiple(F, MULTI=True, GATED=False, CALLER='member', AGENT_ROOT=root / 'agent', OUTS=None),
                  mock.patch.object(F, 'require_read', return_value=session),
                  mock.patch.object(REC, '_free_mb', return_value=REC.DEFAULT_MAX_MB * 4)):
                cases = ((True, None), (False, None), (False, OSError), (False, KeyboardInterrupt))
                for refuse, launch_error in cases:
                    with self.subTest(refuse=refuse, launch_error=launch_error):
                        argv = ['record', str(output), '--background', '--seconds', '1', '--max-mb', '1024']
                        if refuse:
                            argv += ['--min-frames', '0']
                        a = F.parser().parse_args(argv)
                        F._member_io(a)
                        scratch = Path(a.out)
                        self.assertNotEqual(scratch, output)

                        def launch(*_args: object, error: type[BaseException] | None = launch_error,
                                   work: Path = scratch, **_kwargs: object) -> mock.Mock:
                            if error:
                                raise error('fixture')
                            (work / 'live.json').write_text('{}')
                            return mock.Mock(pid=42, **{'poll.return_value': None})

                        with (mock.patch.object(sys, 'argv', ['frostline', *argv]),
                              mock.patch.object(F.subprocess, 'Popen', side_effect=launch) as spawn):
                            if refuse:
                                with self.assertRaisesRegex(F.Fail, '--min-frames'):
                                    F.cmd_record(a, session=session)
                                spawn.assert_not_called()
                            elif launch_error:
                                with self.assertRaises(launch_error):
                                    F.cmd_record(a, session=session)
                            else:
                                result = F.cmd_record(a, session=session)
                                self.assertTrue(result['ok'])
                                self.assertEqual(result['pid'], 42)
                        self.assertEqual(F._member_io_finish(), [])
                        self.assertFalse(output.exists())
                        self.assertEqual(scratch.exists(), not refuse and launch_error is not OSError)
                        if scratch.exists():
                            (scratch / 'recorder.json').unlink()
                            (scratch / 'live.json').unlink(missing_ok=True)
                            scratch.rmdir()

    def test_existing_take_is_refused_before_checking_free_space(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / 'existing-take'
            out.mkdir()
            owner = out / 'recorder.pid'
            owner.write_text('123')
            session = {'id': 'take-session', 'frames': str(frames_dir(1))}
            for budget in ([], ['--max-mb', '50000']):
                with self.subTest(budget=budget):
                    a = F.parser().parse_args(['record', str(out), '--seconds', '1', '--background', *budget])
                    with (mock.patch.object(F, 'require_read', return_value=session),
                          mock.patch.object(REC, '_free_mb', return_value=1024) as free,
                          mock.patch.object(F.subprocess, 'Popen') as spawn,
                          self.assertRaises(F.Fail) as refused):
                        F.cmd_record(a, session=session)
                    self.assertEqual(refused.exception.kind, 'ownership')
                    self.assertEqual(list(out.iterdir()), [owner])
                    self.assertEqual(owner.read_text(), '123')
                    free.assert_not_called()
                    spawn.assert_not_called()

    def test_native_raw_preflight_checks_peak_space_before_creating_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scratch = root / 'state' / 'tmp'
            scratch.mkdir(parents=True)
            session = {'id': 'take-session', 'frames': str(frames_dir(1))}
            real_stat = Path.stat

            class WorkerStarted(Exception):
                pass

            for layout, scratch_free in (('shared', 160_000), ('split', 130_000),
                                         ('small-scratch', 80_000), ('small-output', 130_000)):
                same_disk = layout == 'shared'
                output_free = 80_000 if layout == 'small-output' else 160_000
                for automatic in (True, False):
                    with self.subTest(layout=layout, automatic=automatic):
                        out = root / f'{layout}-{automatic}' / 'take'
                        argv = ['record', str(out), '--native', '--raw', '--scale', '1', '--fps', '30',
                                '--seconds', str(REC.MAX_SECONDS), '--background']
                        if not automatic:
                            argv.extend(['--max-mb', '110000'])
                        a = F.parser().parse_args(argv)

                        def stat(path: Path, *, follow_symlinks: bool = True,
                                 shared: bool = same_disk) -> os.stat_result | SimpleNamespace:
                            result = real_stat(path, follow_symlinks=follow_symlinks)
                            if path == scratch and not shared:
                                return SimpleNamespace(st_mode=result.st_mode, st_dev=result.st_dev + 1)
                            return result

                        def statvfs(path: str, scratch_mb: int = scratch_free,
                                    output_mb: int = output_free) -> SimpleNamespace:
                            free = scratch_mb if Path(path) == scratch else output_mb
                            return SimpleNamespace(f_bavail=free, f_frsize=1_000_000)

                        with (mock.patch.object(Path, 'stat', stat),
                              mock.patch.object(F, 'R', scratch.parent),
                              mock.patch.object(F, 'require_read', return_value=session),
                              mock.patch.object(F.os, 'statvfs', side_effect=statvfs),
                              mock.patch.object(F.subprocess, 'Popen', side_effect=WorkerStarted) as spawn):
                            if layout == 'split':
                                with self.assertRaises(WorkerStarted):
                                    F.cmd_record(a, session=session)
                                self.assertGreater(a.max_mb, 100_000)
                            else:
                                with self.assertRaises(F.Fail) as refused:
                                    F.cmd_record(a, session=session)
                                spawn.assert_not_called()
                                self.assertFalse(out.parent.exists())
                                if automatic:
                                    copies = 2 if same_disk else 1
                                    self.assertLessEqual(a.max_mb * copies + REC.DISK_RESERVE_MB,
                                                         min(output_free, scratch_free))
                                    self.assertIn('native take is estimated to exceed', refused.exception.message)
                                else:
                                    hint = ('frostline gc --dry-run' if layout == 'small-output'
                                            else 'raw frames of a killed native take')
                                    self.assertIn(hint, refused.exception.extra['next'])
                                    if same_disk:
                                        self.assertIn('2 × --max-mb + 2 GB', refused.exception.message)
                                    elif layout == 'small-scratch':
                                        self.assertIn(str(scratch), refused.exception.message)
                                    else:
                                        self.assertIn(str(out), refused.exception.message)

    def test_member_stage_budgets_the_copy_even_with_separate_service_scratch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out, stage = root / 'service-output', root / 'member-stage'
            stage.mkdir()
            a = F.parser().parse_args(['record', str(out), '--raw', '--seconds', '1200', '--fps', '30', '--scale', '1'])
            a.raw_out = str(stage)
            session = {'id': 'take-session', 'frames': str(frames_dir(1))}

            def statvfs(path: str) -> SimpleNamespace:
                return SimpleNamespace(f_bavail=80_000 if Path(path) == stage else 120_000, f_frsize=1_000_000)

            with (mock.patch.object(F, 'require_read', return_value=session),
                  mock.patch.object(F.os, 'statvfs', side_effect=statvfs),
                  mock.patch.object(F, 'slowmo_check', side_effect=AssertionError('preflight should already refuse')),
                  self.assertRaises(F.Fail) as refused):
                F.cmd_record(a, session=session)
            self.assertIn('this take cannot fit --max-mb', refused.exception.message)
            self.assertLessEqual(a.max_mb * 2 + REC.DISK_RESERVE_MB, 80_000)

    def test_auto_native_budget_uses_device_pacing_even_with_fps(self) -> None:
        budget, _ = self.auto_budget_preflight(100_000, '--native', '--seconds', '30', '--fps', '10')
        self.assertGreater(budget, 22_680)

    def test_default_native_duration_still_clamps_at_four_gb(self) -> None:
        budget, duration = self.auto_budget_preflight(100_000, '--native')
        self.assertLessEqual(budget, 4096)
        self.assertLess(duration, 6)

    def test_background_worker_inherits_the_default_native_budget(self) -> None:
        out = Path(scratch_dir(self.addCleanup)) / 'take'
        argv = ['frostline', 'record', str(out), '--native', '--raw', '--background']
        a = F.parser().parse_args(argv[1:])
        session = {'id': 'take-session', 'frames': str(frames_dir(1))}

        class WorkerStarted(Exception):
            pass

        with (mock.patch.object(REC, '_free_mb', return_value=100_000),
              mock.patch.object(F.os, 'statvfs', return_value=SimpleNamespace(f_bavail=100_000, f_frsize=1_000_000)),
              mock.patch.object(F, 'read_session', return_value=None),
              mock.patch.object(F, 'require_read', return_value=session),
              mock.patch.object(F.sys, 'argv', argv),
              mock.patch.object(F.subprocess, 'Popen', side_effect=WorkerStarted) as popen,
              self.assertRaises(WorkerStarted)):
            F.cmd_record(a, session=session)
        worker = popen.call_args.args[0]
        self.assertIn('--max-mb', worker)
        self.assertEqual(worker[worker.index('--max-mb') + 1], str(a.max_mb))

    def test_what_a_frame_costs(self):
        d = frames_dir(1)
        for argv, mb, sc in (([], 1.4, 1), (['--native'], 12.6, 3), (['--native', '--scale', '2'], 5.6, 2), (['--native', '--scale', '1'], 1.4, 1)):
            with self.subTest(argv=argv):
                got, scale = F.record_frame_mb({'variant': ''}, args(*argv), d)
                self.assertEqual((round(got, 1), scale), (mb, sc))
        self.assertEqual(F.record_frame_mb({'variant': 'screenscale.2'}, args('--native'), d)[1], 2)   # the session's own scale

    def test_the_host_cap_message_has_the_arithmetic_and_what_fits(self):
        a = args('--seconds', '95')
        with self.assertRaises(F.Fail) as c:
            F.record_fit(a, {}, 13, frames_dir(), None)
        m = c.exception.message
        self.assertIn('--seconds 95 x time scale 13 = 1235 host seconds', m)
        self.assertIn('over the 1200 s', m)
        self.assertIn('Fits: --seconds 92.3 at this scale', m)
        self.assertIn('time scale of at most 12 for 95 s', m)
        F.record_fit(args('--seconds', '95'), {}, 12, frames_dir(), None)   # 1140 host s fits

    def test_the_session_must_outlast_the_take(self):
        a = args('--seconds', '60')
        with self.assertRaises(F.Fail) as c:
            F.record_fit(a, {'bound_end': 1000.0 + 120}, 6, frames_dir(), None, now=1000.0)
        m = c.exception.message
        self.assertIn('60 x time scale 6 = 360 host seconds', m)
        self.assertIn('120 host seconds left (20 app s)', m)
        self.assertIn('Fits: --seconds 19.1 now', m)
        fit = F.record_fit(a, {'bound_end': 1000.0 + 400}, 6, frames_dir(), None, now=1000.0)
        self.assertEqual(fit['session_remaining_s'], 400.0)

    def test_a_capped_presented_take_that_cannot_fit_max_mb_is_refused_with_the_arithmetic(self):
        a = args('--seconds', '95', '--max-mb', '1000', '--fps', '15', '--scale', '3')
        with self.assertRaises(F.Fail) as c:
            F.record_fit(a, {'variant': ''}, 1, frames_dir(3), F.record_interval_ms(a))
        m = c.exception.message
        self.assertIn('95 app s at 15 frames/s = 1425 frames', m)
        self.assertIn('--fps ', m)

    def test_native_refusal_uses_raw_bytes_at_the_selected_scale_even_with_release(self):
        for scale, frame_bytes, fits in ((1, 1_405_392, 47.416), (2, 5_621_568, 11.833), (3, 12_648_528, 5.25)):
            with self.subTest(scale=scale):
                a = args('--native', '--scale', str(scale), '--seconds', '95', '--max-mb', '4000', '--fps', '15')
                for stream in (None, {'mode': 'fast', 'release': True}):
                    with self.assertRaises(F.Fail) as refused:
                        F.record_fit(a, {}, 1, frames_dir(1), F.record_interval_ms(a), stream=stream)
                    self.assertEqual(refused.exception.extra['frame_bytes'], frame_bytes)
                    self.assertEqual(refused.exception.extra['estimated_frames'], 5701)
                    self.assertEqual(refused.exception.extra['fits_seconds'], fits)
                    self.assertIn('Fits: --seconds %g' % fits, refused.exception.message)
                    self.assertNotIn('--fps', refused.exception.message.split('Fits:')[1])

    def test_native_fit_uses_the_configured_device_pacing(self):
        a = args('--native', '--scale', '3', '--seconds', '0.1', '--max-mb', '100', '--fps', '5')
        for variant, n, rate in (('', 1, 60), ('pace120', 1, 120), ('', 6, 120), ('pace60', 6, 60),
                                 ('pacediag', 6, 60), ('nopace', 6, 60)):
            with self.subTest(variant=variant, time_scale=n):
                session = {'variant': variant, 'time_scale': {'n': n}}
                if rate == 60:
                    fit = F.record_fit(a, session, n, frames_dir(1), None)
                else:
                    with self.assertRaises(F.Fail) as refused:
                        F.record_fit(a, session, n, frames_dir(1), None)
                    fit = refused.exception.extra
                    self.assertEqual(fit['fits_seconds'], 0.05)
                    self.assertIn('120 presents/s', refused.exception.message)
                self.assertEqual(fit['presents_per_app_s'], rate)
                self.assertEqual(fit['estimated_frames'], rate // 10 + 1)

    def test_largest_native_duration_rounds_down_and_can_be_used_directly(self):
        a = args('--native', '--seconds', '3', '--max-mb', '4096')
        fit = F.record_fit(a, {}, 1, frames_dir(1), None)
        self.assertEqual((fit['counted'], fit['estimated_frames']), ('presents', 181))
        a.seconds = fit['fits_seconds']
        self.assertLessEqual(F.record_fit(a, {}, 1, frames_dir(1), None)['estimated_mb'], 4096)
        a.seconds += 0.001
        with self.assertRaises(F.Fail):
            F.record_fit(a, {}, 1, frames_dir(1), None)

    def test_native_fit_accepts_the_exact_duration_it_prints(self):
        for n, exact in ((1, 4.15), (6, 2.075)):
            with self.subTest(time_scale=n):
                a = args('--native', '--scale', '1', '--seconds', '5', '--max-mb', '352')
                s = {'time_scale': {'n': n}}
                with self.assertRaises(F.Fail) as refused:
                    F.record_fit(a, s, n, frames_dir(1), None)
                self.assertEqual(refused.exception.extra['fits_seconds'], exact)
                a.seconds = exact
                self.assertEqual(F.record_fit(a, s, n, frames_dir(1), None)['estimated_frames'], 250)
                a.seconds += 0.001
                with self.assertRaises(F.Fail):
                    F.record_fit(a, s, n, frames_dir(1), None)

    def test_fps_and_every(self):
        self.assertAlmostEqual(F.record_interval_ms(args('--fps', '15')), 66.667, places=2)
        self.assertEqual(F.record_interval_ms(args('--every', '100')), 100.0)
        self.assertIsNone(F.record_interval_ms(args()))
        for bad in (['--fps', '15', '--every', '100'], ['--fps', '0'], ['--fps', '500'], ['--every', '0.5'], ['--fps', 'nan']):
            with self.subTest(bad=bad):
                with self.assertRaises(F.Fail):
                    F.record_interval_ms(args(*bad))

    def test_registered_native_record_keeps_the_host_for_the_first_frame(self) -> None:
        from frostline_commands.capture import RECORD, record
        from frostline_commands.host import Host

        class RecorderReached(Exception):
            pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'take'
            parsed = F.parser().parse_args([
                'record', str(path), '--native', '--seconds', '0.1', '--quiet',
            ])
            session = {'id': 'take-session', 'frames': str(frames_dir(1))}
            rgba = bytes((0, 0, 0, 255))

            def native_recorder(
                _frames: Path, raw_dir: Path, destination: Path, _seconds: float,
                *, first_frame: Callable[[], tuple[bytes, int, int, int | None]],
                **_options: object,
            ) -> Never:
                self.assertEqual(raw_dir.parent, root / 'tmp')
                self.assertEqual(destination, path)
                self.assertEqual(first_frame(), (rgba, 1, 1, 1))
                raise RecorderReached

            with (
                mock.patch.object(F, 'R', root),
                mock.patch.object(F, 'native_frame', return_value=(rgba, 1, 1, {'scale': 1})),
                mock.patch.object(os, 'statvfs', return_value=SimpleNamespace(f_bavail=2**24, f_frsize=4096)),
                mock.patch.object(REC, 'NativeRecorder', side_effect=native_recorder),
                self.assertRaises(RecorderReached),
            ):
                record(RECORD.bind(parsed), Host(vars(F)), session=session)

    def test_native_worker_commits_its_first_frame_timeout_for_both_qualities(self) -> None:
        for quality in ('full', 'fast'):
            with self.subTest(quality=quality), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                out = root / 'take'
                frames = root / 'frames'
                frames.mkdir()
                session = {'id': 'take-session', 'run': str(root / 'run'), 'frames': str(frames)}
                parsed = F.parser().parse_args(['record', str(out), '--native', '--quality', quality,
                                                '--seconds', '0.1', '--quiet'])
                reason = 'DisplayHost did not answer the native screenshot in 2 s'
                with (
                    mock.patch.dict(os.environ, {'FROSTLINE_RECORD_WORKER': '1'}),
                    mock.patch.object(F, 'R', root),
                    mock.patch.object(F, 'pixel_lease', return_value=nullcontext()),
                    mock.patch.object(F, 'require_read', return_value=session),
                    mock.patch.object(F, 'read_session_raw', return_value=session),
                    mock.patch.object(F.USERS, 'multi_user', return_value=True),
                    mock.patch.object(REC, '_free_mb', return_value=12000),
                    mock.patch.object(REC, 'spawn_watchdog'),
                    mock.patch.object(F, 'native_frame', side_effect=F.Fail('timeout', reason)) as render,
                    self.assertRaises(F.Fail) as worker,
                ):
                    F.cmd_record(parsed, session=session)
                render.assert_called_once_with(session, scale=0, timeout=2.0)
                self.assertEqual(worker.exception.kind, 'no-first-frame')
                self.assertTrue(REC._completed(out))
                stop = F.parser().parse_args(['record', '--stop', str(out)])
                with (mock.patch.object(REC, 'process_identity', side_effect=ProcessLookupError),
                      mock.patch.dict(F.NEXT_BY_KIND, {'no-first-frame': 'different fallback hint'})):
                    result = F.cmd_record(stop)
                self.assertEqual((result['ok'], result['error'], result['kept']), (False, 'no-first-frame', 0))
                self.assertIn(reason, result['message'])
                self.assertEqual(result['next'], worker.exception.extra['next'])

    def test_native_encoder_failure_retains_partial_frames_without_completing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out = root / 'take'
            frames = root / 'frames'
            frames.mkdir()
            session = {'id': 'take-session', 'run': str(root / 'run'), 'frames': str(frames)}
            parsed = F.parser().parse_args(['record', str(out), '--native', '--seconds', '0.1', '--quiet'])
            partial = out / 'frames/000001.png'
            reason = 'ffmpeg could not convert the native frames (rc 1)'

            def failed_encode() -> None:
                partial.parent.mkdir()
                partial.write_bytes(b'partial frame')
                raise REC.NativeUnsupported(reason)

            with (
                mock.patch.object(F, 'R', root),
                mock.patch.object(F, 'pixel_lease', return_value=nullcontext()),
                mock.patch.object(REC, '_free_mb', return_value=12000),
                mock.patch.object(REC.NativeRecorder, 'run', side_effect=failed_encode),
                self.assertRaises(F.Fail) as error,
            ):
                F.cmd_record(parsed, session=session)
            self.assertEqual(error.exception.kind, 'unsupported')
            self.assertEqual(error.exception.message, reason)
            self.assertEqual(partial.read_bytes(), b'partial frame')
            self.assertFalse((out / 'summary.json').exists())
            self.assertFalse(REC._completed(out))

    def test_foreground_missing_framebuffer_returns_a_completed_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out = root / 'take'
            frames = root / 'frames'
            frames.mkdir()
            session = {'id': 'take-session', 'run': str(root / 'run'), 'frames': str(frames)}
            parsed = F.parser().parse_args(['record', str(out), '--seconds', '0.1', '--quiet'])
            with (
                mock.patch.object(F, 'R', root),
                mock.patch.object(F, 'pixel_lease', return_value=nullcontext()),
                mock.patch.object(REC, '_free_mb', return_value=12000),
                self.assertRaises(F.Fail) as error,
            ):
                F.cmd_record(parsed, session=session)
            self.assertEqual(error.exception.kind, 'no-first-frame')
            self.assertIn('display.rgba is missing', error.exception.message)
            self.assertTrue(REC._completed(out))
            self.assertEqual(REC.ended(out)['failure']['kind'], 'no-first-frame')
            self.assertFalse((out / 'frames').exists())

    def test_raw_with_video_is_refused_before_the_take(self):
        a = args('--raw', '--video', '--seconds', '5')
        with self.assertRaises(F.Fail) as c:
            F.cmd_record(a, session={'id': 's', 'frames': str(frames_dir())})
        self.assertIn('drop --raw', c.exception.message)
        self.assertIn('12.6 MB', c.exception.message)


class Cap(unittest.TestCase):
    def test_the_composed_recorder_keeps_one_frame_per_interval_of_app_time(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            FakeCompositor(fr, 200, 0.01).start()
            summ = REC.Recorder(fr, out, 3.0, interval_ms=100).run()
            rows = json.loads((out / 'frames.json').read_text())['frames']
            self.assertGreater(summ['fps_cap']['dropped'], 20)
            self.assertEqual(summ['fps_cap']['every_ms'], 100.0)
            self.assertLess(summ['frames'], 40)
            ts = [r['present_ns'] for r in rows[1:]]
            self.assertTrue(all(b - a >= 99e6 for a, b in zip(ts, ts[1:])), [round((b - a) / 1e6) for a, b in zip(ts, ts[1:])])
            self.assertEqual(len(list((out / 'frames').glob('*.png'))), summ['frames'])

    def test_the_native_recorder_keeps_the_same_frames_in_the_raw_file(self):
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / 'frames', Path(d) / 'host', Path(d) / 'out'
            host.mkdir()
            out.mkdir()
            width = height = 2
            frame = width * height * 4
            start = 1_000_000_000
            (host / REC.NATIVE_RAW).write_bytes(b''.join(bytes([i]) * frame for i in range(24)))
            (host / REC.NATIVE_IDX).write_text('native-rec v1 w=2 h=2 scale=3\n' + ''.join(
                '%d %d 0.0 0.4 0.3 1\n' % (i + 8, start + i * 10_000_000) for i in range(24)))
            rec = REC.NativeRecorder(fr, host, out, 0.25, raw=True, interval_ms=100)
            rec.started_ns, rec.ended_ns = start, start + 250_000_000
            rec.first_note, rec.motion_wait_ms = 'fixture', None
            first = b'\x10\x20\x30\xff' * (width * height), width, height, 3
            rec._keep_first(first)
            summ = rec.convert(first, (7, start - 10_000_000))
            rows = json.loads((out / 'frames.json').read_text())['frames']
            self.assertEqual(summ['fps_cap']['dropped'], 21)
            self.assertEqual([row['count'] for row in rows], [7, 8, 18, 28])
            raw = (out / 'frames.raw').read_bytes()
            self.assertEqual(len(raw), frame * len(rows))
            self.assertEqual([raw[row['i'] * frame] for row in rows], [0x30, 0, 10, 20])

    def test_without_a_cap_nothing_changes(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            FakeCompositor(fr, 50, 0.01).start()
            summ = REC.Recorder(fr, out, 1.0).run()
            self.assertNotIn('fps_cap', summ)


if __name__ == '__main__':
    unittest.main()
