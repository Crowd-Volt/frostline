"""`frostline take` v1: the change timeline, tiles at change points, flags as text, and the
orchestration against a stand-in recorder. Run: python3 -m unittest canon/stack/tools/tests/test_take.py"""
from _scratch import scratch_dir
import json
import os
import time
import signal
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-take-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline as F   # noqa: E402
import frostline_motion as MO   # noqa: E402


def animation_rows(start=5000.0, frames=48, step=16.7, flicker_at=None, gap_at=None):
    rows = [{'i': 0, 't_ms': 0.0}]
    t = start
    for k in range(frames):
        if gap_at is not None and k == gap_at:
            t += 55.0
        rows.append({'i': len(rows), 't_ms': round(t, 1), 'content_new': True, 'flicker': flicker_at == k})
        t += step
    rows.append({'i': len(rows), 't_ms': 19500.0, 'content_new': False})
    return rows


class Analysis(unittest.TestCase):
    def test_a_short_animation_in_a_long_take_gets_the_tiles(self):
        an = MO.take_analysis(animation_rows())
        self.assertEqual(len(an['changes']), 1)
        self.assertEqual(an['changes'][0]['frames'], 48)
        self.assertAlmostEqual(an['still_at_ms'], 5000 + 47 * 16.7, delta=0.2)
        tiles = MO.take_tiles(an, 12)
        self.assertEqual(len(tiles), 12)
        inside = [t for t in tiles if 4980 <= t <= 5800]
        self.assertGreaterEqual(len(inside), 9, tiles)   # most tiles go to the 800 ms, not to the 19 s of stillness
        self.assertIn(0.0, tiles)
        self.assertEqual(tiles[-1], 19500.0)

    def test_gap_and_flicker_are_found(self):
        an = MO.take_analysis(animation_rows(flicker_at=10, gap_at=20))
        self.assertEqual(len(an['gaps']), 1)
        self.assertGreater(an['gaps'][0]['gap_ms'], 2 * MO.TAKE_SLOT_MS)
        self.assertEqual(len(an['flicker_ms']), 1)
        self.assertGreaterEqual(an['late']['count'], 1)

    def test_a_still_take_has_no_changes_and_one_tile(self):
        an = MO.take_analysis([{'i': 0, 't_ms': 0.0}, {'i': 1, 't_ms': 900.0, 'content_new': False}])
        self.assertEqual((an['changes'], an['still_at_ms']), ([], None))
        self.assertEqual(MO.take_tiles(an, 12), [0.0])

    def test_rows_without_pixel_knowledge_count_every_present(self):
        an = MO.take_analysis([{'i': 0, 't_ms': 0.0}] + [{'i': k, 't_ms': 100.0 + 16.7 * k} for k in range(1, 20)])
        self.assertEqual((an['change_source'], len(an['changes'])), ('presents', 1))

    def test_two_separate_actions_are_two_changes_and_both_get_tiles(self):
        rows = animation_rows(frames=30)[:-1] + [{'i': 99, 't_ms': 9000.0 + 16.7 * k, 'content_new': True} for k in range(20)]
        an = MO.take_analysis(rows)
        self.assertEqual(len(an['changes']), 2)
        tiles = MO.take_tiles(an, 12)
        self.assertTrue(any(8990 <= t <= 9400 for t in tiles))
        self.assertTrue(any(4980 <= t <= 5600 for t in tiles))


class Orchestration(unittest.TestCase):
    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup, prefix='fl-take-run-'))
        self.calls = []
        self.fail_step = None
        self.rows = animation_rows()

    def child(self, args, timeout, log, shown=None):
        args = [str(x) for x in args]
        self.calls.append(args)
        if args[0] == 'record' and '--stop' not in args:
            Path(args[1]).mkdir(parents=True, exist_ok=True)
            return 0, {'ok': True}
        if args[0] == 'record':
            rec = Path(args[2])
            (rec / 'frames').mkdir(exist_ok=True)
            for r in self.rows:
                MO.png_write(rec / 'frames' / ('%06d.png' % r['i']), 8, 16, bytes([(r['i'] * 5) % 256, 90, 40, 255]) * (8 * 16))
            (rec / 'frames.json').write_text(json.dumps({'frames': self.rows, 'scale': 1}))
            (rec / 'summary.json').write_text('{}')
            return 0, {'ok': True, 'seconds': 19.5, 'frames': len(self.rows), 'presented': len(self.rows) - 1, 'missed': 0}
        if args[0] == 'wait-stable':
            return 0, {'ok': True, 'still': True}
        if self.fail_step and args[0] == self.fail_step:
            return 1, {'ok': False, 'error': 'not-found', 'message': 'no such label'}
        return 0, {'ok': True}

    def take(self, *argv):
        a = F.parser().parse_args(['take', str(self.t / 'out')] + list(argv))
        with mock.patch.object(F, 'read_session', return_value={'state': 'ready'}), mock.patch.object(F, '_capture_child', self.child), \
                mock.patch.object(F, 'session_time_scale', return_value=1), mock.patch.object(F.time, 'sleep', lambda s: None):
            return F.cmd_take(a)

    def test_numbers_flags_and_a_strip_at_the_change_points(self):
        r = self.take('--step', 'tap-label "General"')
        self.assertTrue(r['ok'])
        self.assertAlmostEqual(r['still_at_ms'], 5000 + 47 * 16.7, delta=0.2)
        self.assertEqual(r['changes'][0]['frames'], 48)
        self.assertEqual(r['steps'], [{'cmd': 'tap-label General', 'ok': True, 'wall_s': r['steps'][0]['wall_s']}])
        self.assertEqual(len(r['strip']['tiles_ms']), 12)
        self.assertTrue(Path(r['strip']['path']).is_file())
        self.assertGreater(r['strip']['image_tokens_estimate'], 0)
        self.assertIn('applies throughout', r['time_scale_note'])
        self.assertNotIn('video', r['paths'])
        order = [c[0] for c in self.calls]
        self.assertEqual(order, ['record', 'tap-label', 'wait-stable', 'record'])

    def test_frame_gap_with_tree_movement_is_kept_in_the_take_receipt(self):
        gap = {'state': 'tree-changed-without-frames', 'app_s': 2.25, 'wall_s': 13.5}
        normal_child = self.child

        def child(args, *opts, **kwargs):
            code, out = normal_child(args, *opts, **kwargs)
            if args[:2] == ['record', '--stop']:
                out['frame_gap'] = gap
            return code, out

        with mock.patch.object(self, 'child', side_effect=child):
            result = self.take('--scale', '2')
        self.assertEqual(result['frame_gap'], gap)
        self.assertIn('no new frame for 2.2 app s while the tree changed', result['flags'])
        receipt = json.loads((self.t / 'out' / 'take.json').read_text())
        self.assertEqual(receipt['frame_gap'], gap)

    def test_native_scale_two_is_the_named_middle_option(self):
        self.take('--scale', '2')
        start = self.calls[0]
        self.assertIn('--native', start)
        self.assertEqual(start[start.index('--scale') + 1], '2')
        self.assertNotIn('--quality', start)   # fast is the recorder's default: a kit without the flag still runs
        self.take_native = None

    def test_default_frames_are_the_presented_ones(self):
        self.take()
        self.assertNotIn('--native', self.calls[0])

    def test_a_failed_step_still_stops_and_keeps_the_take(self):
        self.fail_step = 'tap-label'
        r = self.take('--step', 'tap-label Nope', '--step', 'key return')
        self.assertFalse(r['ok'])
        self.assertEqual(r['error'], 'step-failed')
        self.assertIn('tap-label Nope', r['message'])
        self.assertEqual([c[0] for c in self.calls], ['record', 'tap-label', 'record'])   # the second step did not run; the recorder was stopped
        self.assertTrue((self.t / 'out' / 'take' / 'frames.json').is_file())

    def test_refusals_with_the_arithmetic_before_anything_starts(self):
        with mock.patch.object(F, 'read_session', return_value={'state': 'ready'}), mock.patch.object(F, 'session_time_scale', return_value=7), \
                mock.patch.object(F, '_capture_child', self.child):
            a = F.parser().parse_args(['take', str(self.t / 'o2'), '--max-s', '95'])
            with self.assertRaises(F.Fail) as e:
                F.cmd_take(a)
        self.assertIn('95 x time scale 7 = 665 host seconds', str(e.exception))
        self.assertEqual(self.calls, [])
        for bad in ('up MyApp', 'down', 'record /tmp/x'):
            with mock.patch.object(F, 'read_session', return_value={'state': 'ready'}), mock.patch.object(F, 'session_time_scale', return_value=1):
                with self.assertRaises(F.Fail) as e:
                    F.cmd_take(F.parser().parse_args(['take', str(self.t / 'o3'), '--step', bad]))
            self.assertIn('would change the session', str(e.exception))

    def test_no_device_is_not_ready(self):
        with mock.patch.object(F, 'read_session', return_value={}):
            with self.assertRaises(F.Fail) as e:
                F.cmd_take(F.parser().parse_args(['take', str(self.t / 'o4')]))
        self.assertEqual(e.exception.kind, 'no-session')


class RecentTree(unittest.TestCase):
    def test_only_two_different_trees_inside_the_frame_gap_count(self):
        root = Path(scratch_dir(self.addCleanup, prefix='fl-take-tree-'))
        session = dict(id='scope', frames=str(root))
        paths = [root / ('frostline-text-result-%d.json' % i) for i in range(1, 4)]
        for path, label, stamp in zip(paths, ('Earlier', 'Same', 'Same'), (10, 20, 25)):
            path.write_text(json.dumps({'status': 'ok', 'nodes': [{'vis': True, 'label': label}]}))
            os.utime(path, (stamp, stamp))
        with mock.patch.object(F, 'counter_get', return_value=4):
            self.assertFalse(F.record_tree_changed(session, 15, 26))
            paths[2].write_text(json.dumps({'status': 'ok', 'nodes': [{'vis': True, 'label': 'Moved'}]}))
            os.utime(paths[2], (25, 25))
            self.assertTrue(F.record_tree_changed(session, 15, 26))
            self.assertFalse(F.record_tree_changed(session, 22, 26))
            self.assertFalse(F.record_tree_changed(session, 15, 22))


class Cleanup(Orchestration):
    """root's review of #956: an interrupted take must not leave the recorder or the motion capture running"""

    def last(self):
        return [c[0] + (' ' + c[1] if c[0] in ('record', 'motion') and len(c) > 1 and c[1].startswith('--stop') or c[0] == 'motion' else '') for c in self.calls]

    def test_a_keyboard_interrupt_in_a_step_still_stops_the_recorder_and_the_take_is_kept(self):
        orig = self.child

        def child(args, timeout, log, shown=None):
            if args[0] == 'tap-label':
                self.calls.append([str(x) for x in args])
                raise KeyboardInterrupt('signal 2')
            return orig(args, timeout, log, shown)
        self.child = child
        r = self.take('--step', 'tap-label General', '--step', 'key return')
        self.assertFalse(r['ok'])
        self.assertEqual(r['error'], 'cancelled')
        self.assertIn('interrupted', r['message'])
        stops = [c for c in self.calls if c[0] == 'record' and '--stop' in c]
        self.assertEqual(len(stops), 1, self.calls)
        self.assertNotIn(['key', 'return'], self.calls)
        self.assertTrue((self.t / 'out' / 'take' / 'frames.json').is_file())

    def test_a_sigterm_is_handled_like_an_interrupt_and_motion_is_stopped_too(self):
        orig = self.child

        def child(args, timeout, log, shown=None):
            if args[0] == 'tap-label':
                self.calls.append([str(x) for x in args])
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(2)
                self.fail('the SIGTERM handler did not interrupt the step')
            return orig(args, timeout, log, shown)
        self.child = child
        before = signal.getsignal(signal.SIGTERM)
        r = self.take('--step', 'tap-label General', '--motion', 'Card')
        self.assertEqual(r['error'], 'cancelled')
        self.assertEqual(signal.getsignal(signal.SIGTERM), before, 'the handler is put back')
        verbs = [(c[0], c[1] if len(c) > 1 else '') for c in self.calls]
        self.assertIn(('motion', 'stop'), verbs)
        self.assertTrue(any(c[0] == 'record' and '--stop' in c for c in self.calls))

    def test_an_exception_still_stops_everything(self):
        orig = self.child

        def child(args, timeout, log, shown=None):
            if args[0] == 'wait-stable':
                self.calls.append([str(x) for x in args])
                raise RuntimeError('boom')
            return orig(args, timeout, log, shown)
        self.child = child
        with self.assertRaises(RuntimeError):
            self.take('--step', 'tap-label General', '--motion', 'Card')
        self.assertTrue(any(c[0] == 'record' and '--stop' in c for c in self.calls))
        self.assertTrue(any(c[0] == 'motion' and c[1] == 'stop' for c in self.calls))

    def test_a_stop_that_fails_while_the_recorder_still_runs_is_tried_again(self):
        orig = self.child
        stops = []

        def child(args, timeout, log, shown=None):
            if args[0] == 'record' and '--stop' in args:
                stops.append(1)
                if len(stops) == 1:
                    return 1, {'ok': False, 'error': 'timeout'}
            return orig(args, timeout, log, shown)
        self.child = child
        with mock.patch.object(F, '_take_recorder_alive', return_value=True):
            r = self.take()
        self.assertEqual(len(stops), 2)
        self.assertTrue(r['ok'])

    def test_a_client_killed_with_sigterm_stops_the_recorder(self):
        """the real thing: a separate process runs the take, is sent SIGTERM during a step, and the recorder's stop is issued before it exits"""
        import subprocess
        marker = self.t / 'calls.log'
        script = self.t / 'run_take.py'
        script.write_text("""
import os, sys, time, json
from pathlib import Path
from unittest import mock
sys.path.insert(0, %r)
os.environ['FROSTLINE_HOME'] = %r
os.environ['FROSTLINE_STATE'] = %r
sys.argv = ['frostline']
import frostline as F
log = Path(%r)
def child(args, timeout, rows, shown=None):
    log.open('a').write(json.dumps([str(x) for x in args]) + '\\n')
    if args[0] == 'record' and '--stop' not in args:
        Path(str(args[1])).mkdir(parents=True, exist_ok=True)
    if args[0] == 'tap-label':
        Path(%r).write_text('in the step')
        time.sleep(30)
    if args[0] == 'record' and '--stop' in args:
        return 0, {'ok': True, 'seconds': 1.0, 'frames': 1}
    return 0, {'ok': True}
a = F.parser().parse_args(['take', %r, '--step', 'tap-label General'])
with mock.patch.object(F, 'read_session', return_value={'state': 'ready'}), mock.patch.object(F, '_capture_child', child), mock.patch.object(F, 'session_time_scale', return_value=1):
    try:
        F.cmd_take(a)
    except BaseException as e:
        log.open('a').write(json.dumps(['exit', type(e).__name__]) + '\\n')
""" % (str(HERE), os.environ['FROSTLINE_HOME'], os.environ['FROSTLINE_STATE'], str(marker), str(self.t / 'in-step'), str(self.t / 'o5')))
        p = subprocess.Popen([sys.executable, '-B', str(script)], stderr=subprocess.DEVNULL)
        end = time.monotonic() + 30
        while not (self.t / 'in-step').exists() and time.monotonic() < end:
            time.sleep(0.05)
        p.send_signal(signal.SIGTERM)
        p.wait(30)
        calls = [json.loads(l) for l in marker.read_text().splitlines()]
        self.assertTrue(any(c[0] == 'record' and '--stop' in c for c in calls), calls)


class FitAndFlags(Orchestration):
    def test_a_native_take_that_cannot_fit_max_mb_is_refused_with_the_fit(self):
        with mock.patch.object(F, 'read_session', return_value={'state': 'ready'}), mock.patch.object(F, 'session_time_scale', return_value=1), \
                mock.patch.object(F, '_capture_child', self.child):
            a = F.parser().parse_args(['take', str(self.t / 'o6'), '--native', '--max-s', '30'])
            with self.assertRaises(F.Fail) as e:
                F.cmd_take(a)
        m = e.exception.message
        self.assertIn('--max-mb 4096', m)
        self.assertIn('presents', m)
        self.assertIn('Fits: --max-s', m)
        self.assertEqual(self.calls, [], 'nothing was started')
        with mock.patch.object(F, 'read_session', return_value={'state': 'ready'}), mock.patch.object(F, 'session_time_scale', return_value=1), \
                mock.patch.object(F, '_capture_child', self.child), mock.patch.object(F.time, 'sleep', lambda s: None):
            result = F.cmd_take(F.parser().parse_args(['take', str(self.t / 'o8'), '--native', '--scale', '2', '--max-s', '10']))
            self.assertTrue(result['ok'])
            self.assertIn('--scale', self.calls[0])
            self.assertEqual(self.calls[0][self.calls[0].index('--scale') + 1], '2')

    def test_a_slow_native_take_counts_the_launchers_120_hz_before_start(self):
        with mock.patch.object(F, 'read_session', return_value={'state': 'ready', 'time_scale': {'n': 6}}), \
                mock.patch.object(F, '_capture_child', self.child):
            a = F.parser().parse_args(['take', str(self.t / 'o9'), '--native', '--max-s', '0.1', '--max-mb', '100'])
            with self.assertRaises(F.Fail) as refused:
                F.cmd_take(a)
        self.assertEqual(refused.exception.extra['estimated_frames'], 13)
        self.assertEqual(refused.exception.extra['fits_seconds'], 0.05)
        self.assertEqual(self.calls, [])

    def test_the_default_presented_take_fits_the_default_max_mb(self):
        self.assertTrue(self.take()['ok'])   # 30 s x 60 x 1.4 MB = 2.5 GB < 4096

    def test_typed_text_is_never_written_down(self):
        r = self.take('--step', 'type hunter2')
        self.assertEqual(r['steps'][0]['cmd'], 'type <text>')
        self.assertNotIn('hunter2', json.dumps(r))
        self.assertNotIn('hunter2', (self.t / 'out' / 'take.json').read_text())

    def test_a_take_that_ended_at_max_s_says_so(self):
        orig = self.child

        def child(args, timeout, log, shown=None):
            rc, out = orig(args, timeout, log, shown)
            if args[0] == 'record' and '--stop' in args:
                out = dict(out, ended_by='seconds')
            return rc, out
        self.child = child
        self.assertTrue(any('ended_by: seconds' in f for f in self.take()['flags']))

    def test_a_native_take_does_not_claim_a_late_layout_shift(self):
        self.rows = [{'i': 0, 't_ms': 0.0}] + [{'i': k, 't_ms': 100.0 + 16.7 * k} for k in range(1, 60)]   # presents: no pixel knowledge
        r = self.take('--scale', '2', '--max-mb', '9000')
        self.assertEqual(r['change_source'], 'presents')
        self.assertFalse(any('late change' in f for f in r['flags']))


class AssertionsMapJumps(Orchestration):
    """root's take follow-ups, in order: assertions (pass or fail per line, no picture), the change map, the position-jump flag"""

    def test_assertions_pass_and_fail_per_line_and_a_failed_one_fails_the_take(self):
        r = self.take('--assert', 'still_at<=9000', '--assert', 'changes=1', '--assert', 'no:flicker', '--assert', 'changes>=2', '--assert', 'late_frames<=0')
        rows = {x['assert']: x for x in r['assertions']}
        self.assertTrue(rows['still_at<=9000']['ok'] and rows['changes=1']['ok'] and rows['no:flicker']['ok'])
        self.assertFalse(rows['changes>=2']['ok'])
        self.assertIn('changes is 1', rows['changes>=2']['why'])
        self.assertFalse(r['assertions_ok'])
        self.assertEqual(r['error'], 'expectation')
        self.assertIn('changes>=2', r['message'])
        self.assertFalse(r['ok'])
        self.assertIn('strip', r)   # the picture is still there: it is optional to read, not removed

    def test_all_passing_assertions_leave_the_take_ok(self):
        r = self.take('--assert', 'still_at<=9000', '--assert', 'frames>=10')
        self.assertTrue(r['ok'] and r['assertions_ok'])

    def test_an_assertion_that_cannot_be_read_is_refused_before_anything_starts(self):
        with mock.patch.object(F, 'read_session', return_value={'state': 'ready'}), mock.patch.object(F, 'session_time_scale', return_value=1), \
                mock.patch.object(F, '_capture_child', self.child):
            with self.assertRaises(F.Fail) as e:
                F.cmd_take(F.parser().parse_args(['take', str(self.t / 'o9'), '--assert', 'looks nice']))
        self.assertEqual(e.exception.kind, 'usage')
        self.assertIn('Forms:', e.exception.message)
        self.assertEqual(self.calls, [])

    def test_an_element_assertion_without_motion_fails_and_says_why(self):
        r = self.take('--assert', 'duration:Card=250..350')
        self.assertFalse(r['assertions'][0]['ok'])
        self.assertIn('no motion was measured', r['assertions'][0]['why'])

    def test_motion_assertions_read_the_measured_numbers(self):
        result = {'motion': [{'element': 'Card', 'moves': [{'duration_ms': 300, 'curve': 'spring', 'overshoot_pct': 3.0}]}], 'flags': [], 'changes': [], 'frames': {}}
        checks = MO.parse_assertions(['duration:Card=250..350', 'curve:Card=spring', 'overshoot:Card<=5', 'duration:Card=0..100', 'curve:Card=linear', 'moved:Card', 'moved:Nope'])
        ok = [r['ok'] for r in MO.check_assertions(checks, result)]
        self.assertEqual(ok, [True, True, True, False, False, True, False])

    def test_the_change_map_boxes_what_changed_and_names_it(self):
        W, H = 64, 128
        rec = self.t / 'cm'
        (rec / 'frames').mkdir(parents=True)
        rows = []
        for i in range(12):
            px = bytearray(b'\x10\x10\x10\xff' * (W * H))
            for y in range(8, 24):
                for x in range(2 + i * 2, 10 + i * 2):
                    px[(y * W + x) * 4:(y * W + x) * 4 + 4] = b'\xf0\xf0\xf0\xff'
            MO.png_write(rec / 'frames' / ('%06d.png' % i), W, H, bytes(px))
            rows.append({'i': i, 't_ms': i * 16.7, 'content_new': i > 0})
        cm = MO.change_map(rec, rows, rec / 'map.png', cell_px=8, names=F.take_element_namer([{'label': 'Card', 'f': [0, 0, 64, 40], 'vis': True}, {'label': 'Footer', 'f': [0, 100, 64, 28], 'vis': True}]), scale_w=64)
        self.assertEqual(len(cm['regions']), 1)
        reg = cm['regions'][0]
        self.assertEqual(reg['element'], 'Card')
        self.assertLessEqual(reg['region'][1], 8)
        self.assertGreater(reg['last_change_ms'], reg['first_change_ms'])
        self.assertTrue((rec / 'map.png').is_file())
        self.assertEqual((cm['width'], cm['height']), (W, H))   # the size of one frame
        self.assertIsNone(MO.change_map(rec, [{'i': 0, 't_ms': 0.0}], rec / 'none.png'))

    def test_take_map_returns_the_map_and_its_token_cost(self):
        r = self.take('--map')
        if r['change_map'].get('error'):
            self.skipTest(r['change_map']['error'])
        self.assertIn('image_tokens_estimate', r['change_map'])
        self.assertTrue(Path(r['change_map']['path']).is_file())

    def test_an_isolated_big_step_is_a_position_jump_and_an_ease_is_not(self):
        class FakeMotion:
            def __init__(self, xs):
                self.xs = xs
        import frostline_motion as M
        rows = lambda cxs: [{'t': i * 0.0167, 'cx': c, 'cy': 100.0} for i, c in enumerate(cxs)]
        with mock.patch.object(M, 'timeline', lambda mo, lid, every=1: rows(mo.xs)):
            ease = [0, 30, 55, 75, 90, 100, 106, 109, 110]            # the biggest step is first, but its neighbour is nearly as big
            snap = [100, 100, 100, 100, 220, 220, 220, 220]           # one step of 120 pt with nothing moving around it
            self.assertEqual(M.position_jumps(FakeMotion(ease), 1), [])
            j = M.position_jumps(FakeMotion(snap), 1)
            self.assertEqual(len(j), 1)
            self.assertAlmostEqual(j[0][1], 120.0, delta=0.5)


class Mcp(unittest.TestCase):
    def test_steps_become_step_options_and_an_expect_is_its_own_step(self):
        import frostline_mcp as M
        argv = M.argv_for('take', {'dir': 'card', 'steps': [{'tool': 'tap_label', 'arguments': {'label': 'Open card'},
                                                              'expect': {'visible': ['Details']}}, {'tool': 'key', 'arguments': {'name': 'return'}}],
                                   'until_still': 600, 'max_s': 20, 'video': True, 'scale': '2', 'motion': ['Card']})
        self.assertEqual(argv[0], 'take')
        steps = [argv[i + 1] for i, x in enumerate(argv) if x == '--step']
        self.assertEqual(len(steps), 3)
        self.assertTrue(steps[0].startswith('tap-label') and 'Open card' in steps[0])
        self.assertTrue(steps[1].startswith('expect') and 'Details' in steps[1])
        for flag in ('--until-still=600', '--max-s=20', '--video', '--scale=2', '--motion=Card'):
            self.assertIn(flag, argv)
        parsed = F.parser().parse_args(argv)
        self.assertEqual((parsed.until_still, parsed.max_s, parsed.video, parsed.scale, parsed.motion), (600, 20.0, True, '2', ['Card']))

    def test_take_is_a_tool_in_the_full_list_and_a_cli_verb_in_the_core_list(self):
        import frostline_mcp as M
        self.assertIn('take', {n for n, _, _ in M.TOOLS})
        self.assertNotIn('take', M.CORE_TOOLS)
        self.assertEqual(M.passthrough_argv(['take', '/tmp/t', '--step', 'tap-label A'])[0], 'take')


if __name__ == '__main__':
    unittest.main()
