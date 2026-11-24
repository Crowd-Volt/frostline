"""lab 5 r6 (plan part D): frostline capture's own arithmetic: the time scale picked from a measured frame cost, the
cost taken from a rehearsal take, and per-step timings on the app clock."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-capture-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402


class Capture(unittest.TestCase):
    def test_scale_is_the_smallest_that_leaves_headroom(self):
        # a 60 Hz slot is 16.7 ms x N; a frame may use 70 % of it
        self.assertEqual(F.capture_pick_scale(5.0), 1)
        self.assertEqual(F.capture_pick_scale(12.0), 2)
        self.assertEqual(F.capture_pick_scale(65.2), 8)     # MEASURED on a lab box, a map app at 3x
        self.assertEqual(F.capture_pick_scale(188.0), 32)   # MEASURED on a lab box, Wikipedia at 3x, time scale 1
        self.assertIsNone(F.capture_pick_scale(400.0))

    def test_cost_is_the_p90_of_render_plus_write(self):
        rows = [{'render_ms': 10.0, 'write_ms': 1.0}] * 9 + [{'render_ms': 100.0, 'write_ms': 5.0}] + [{'t_ms': 0.0}]
        self.assertEqual(F.capture_cost(rows), 105.0)
        self.assertIsNone(F.capture_cost([{'t_ms': 0.0, 'before_start': True}]))

    def test_step_timings_are_on_the_app_clock(self):
        steps = F._capture_steps({'steps': [{'step': 'swipe', 'ok': 'passed', 'ms': 15082}]}, 8)
        self.assertEqual(steps, [{'step': 'swipe', 'ok': 'passed', 'wall_ms': 15082, 'app_ms': 1885.2}])

    def test_pace_counts_late_motion_intervals_and_ignores_pauses(self):
        # 60 presents 16.7 ms apart, a 2 s pause, 60 more: every motion interval on time, the pause is not a slow frame
        t, rows = 0.0, [{'t_ms': 0.0, 'before_start': True}]
        for k in range(120):
            t += 2000.0 if k == 60 else 1000.0 / 60
            rows.append({'t_ms': round(t, 3)})
        p = F.capture_pace(rows, 60)
        self.assertEqual((p['intervals'], p['late'], p['too_low']), (118, 0, False))
        # MEASURED shape of the r6 take at time scale 8: the app drew about every 21 ms with one in four frames at 33 ms
        rows = [{'t_ms': round(sum(33.3 if i % 4 == 0 else 16.7 for i in range(k)), 3)} for k in range(200)]
        p = F.capture_pace(rows, 60)
        self.assertTrue(p['too_low'])
        self.assertAlmostEqual(p['late_share'], 0.25, places=2)
        self.assertEqual(F.capture_pace(rows[:10], 60)['too_low'], False)   # too few intervals to say
        self.assertEqual(F.capture_pace([], 60)['intervals'], 0)

    def test_next_scale(self):
        self.assertEqual([F.capture_next_scale(n) for n in (1, 8, 12, 32)], [2, 16, 16, None])

    def test_take_seconds_fit_the_recorder_at_the_scale(self):
        # lab 5 r8: 120 app s at scale 16 is 1920 host s; the recorder takes 1200
        self.assertEqual(F.capture_take_seconds(120, 16), 75.0)
        self.assertEqual(F.capture_take_seconds(120, 1), 120)
        self.assertEqual(F.capture_take_seconds(20, 16), 20)

    def test_a_take_cut_by_max_mb_is_a_failure_with_the_next_value(self):
        # lab 5 r8: 650 frames, 9.7 s of a 16 s flow, reported ok
        m = F.capture_cut_short({'ended_by': 'max_mb', 'frames': 650, 'footage_s': 9.674}, 8192, 18.75)
        self.assertIn('--max-mb 8192 after 650 frames (9.7 s)', m)
        self.assertIn('--max-mb 20480', m)
        self.assertIsNone(F.capture_cut_short({'ended_by': 'stop', 'frames': 316}, 8192, 18.75))
        self.assertIsNone(F.capture_cut_short({}, 8192, 18.75))

    def test_check_becomes_one_expect(self):
        self.assertEqual(F.capture_check_args(['visible:Fly to Factory Town', 'pixel:0,300,402,300=ff3b30~40@1'], 20),
                         ['expect', '--step', 'capture-check', '--visible', 'Fly to Factory Town',
                          '--pixel', '0,300,402,300=ff3b30~40@1', '--timeout', 20])
        for bad in ('label:Done', 'visible:', 'pixel:1,2=zz0000'):
            with self.assertRaises(F.Fail) as e:
                F.capture_check_args([bad])
            self.assertEqual(e.exception.kind, 'usage')


class Pixel(unittest.TestCase):
    def frame(self, paint=()):
        raw = bytearray(b'\x10\x10\x10\xff' * (F.SCREEN_W * F.SCREEN_H))
        for x, y, w, h, rgb in paint:
            for yy in range(y, y + h):
                raw[yy * F.ROW + x * 4: yy * F.ROW + (x + w) * 4] = bytes(rgb + (255,)) * w
        return bytes(raw)

    def test_point_and_region(self):
        raw = self.frame([(100, 400, 40, 20, (250, 60, 50))])
        self.assertTrue(F.pixel_look(raw, F.pixel_spec('110,410=ff3b30'))[0])
        ok, seen = F.pixel_look(raw, F.pixel_spec('10,10=ff3b30'))
        self.assertEqual((ok, seen), (False, 'the pixel is #101010'))
        self.assertTrue(F.pixel_look(raw, F.pixel_spec('10,10!=ff3b30'))[0])
        # 800 red pixels in a 402x200 region = 1 %: "is there any red on the map" passes at @0.5, fails at the default 50 %
        self.assertTrue(F.pixel_look(raw, F.pixel_spec('0,300,402,200=ff3b30@0.5'))[0])
        self.assertFalse(F.pixel_look(raw, F.pixel_spec('0,300,402,200=ff3b30'))[0])
        self.assertFalse(F.pixel_look(raw, F.pixel_spec('0,300,402,200=ff3b30~2@0.5'))[0])   # tolerance 2: 250,60,50 is not ff3b30
        self.assertFalse(F.pixel_look(None, F.pixel_spec('1,1=000000'))[0])

    def test_bad_conditions_are_usage_errors(self):
        for bad in ('1,2', '1,2=fff', '500,2=ffffff', '1,2,0,5=ffffff', 'x,y=ffffff'):
            with self.assertRaises(F.Fail) as e:
                F.pixel_spec(bad)
            self.assertEqual(e.exception.kind, 'usage')

    def test_region_is_clipped_to_the_screen(self):
        s = F.pixel_spec('400,870,50,50=101010')
        self.assertEqual((s['w'], s['h']), (2, 4))
        self.assertTrue(F.pixel_look(self.frame(), s)[0])


class FlowStrict(unittest.TestCase):
    """flow --strict: an input step that leaves the screen as it was fails at its own row"""
    def run_step(self, strict, frames, cmd='tapOn', arg=None, focused=False):
        from unittest import mock
        seq = iter(frames)
        result = {'tap': [1, 2], **({'_already_focused': True} if focused else {})}
        with mock.patch.object(F, '_flow_step', return_value=result), mock.patch.object(F, 'live_session', return_value={}), \
                mock.patch.object(F, 'frame_bytes', side_effect=lambda s: next(seq)):
            return F.flow_step(None, {'cmd': cmd, 'arg': arg if arg is not None else {'point': '1,2'}}, None, {'strict': strict})

    def test_unchanged_focused_input_has_a_receipt(self):
        raw = bytes(F.FB_BYTES)
        result = self.run_step(True, [raw, raw], focused=True)
        self.assertEqual(result['effect'], {
            'screen_changed': False, 'already_focused': True, 'note': F.FOCUSED_TAP_NOTE,
        })

    def test_focus_requires_the_unique_native_field(self):
        from unittest import mock
        node = {'cls': 'UITextField', 'field': True, 'f': [1, 2, 3, 4], 'i': 1}
        focus = {'status': 'ok', 'still_first_responder': True, 'responder': 'UITextField'}
        with mock.patch.object(F, 'text_cmd', return_value=focus), mock.patch.object(F, 'get_tree') as tree:
            tree.return_value = {'nodes': [node]}
            self.assertTrue(F.flow_field_already_focused({}, node))
            other = dict(node, f=[1, 12, 3, 4], i=2)
            tree.return_value = {'nodes': [node, other]}
            self.assertFalse(F.flow_field_already_focused({}, node))
            editor = {'cls': 'UIFieldEditor', 'vis': True, 'p': 1}
            tree.return_value['nodes'].append(editor)
            self.assertTrue(F.flow_field_already_focused({}, node))
            self.assertFalse(F.flow_field_already_focused({}, other))
            self.assertFalse(F.flow_field_already_focused({}, dict(node, hit=False)))

    def test_unchanged_screen_fails_only_with_strict(self):
        a = bytes(F.FB_BYTES)
        b = bytearray(a); b[200 * F.ROW: 400 * F.ROW] = b'\xff' * (200 * F.ROW)
        self.assertEqual(self.run_step(False, []), {'tap': [1, 2]})
        self.assertEqual(self.run_step(True, [a, bytes(b)])['effect'], {'screen_changed': True})
        with self.assertRaises(F.StepFailed) as e:
            self.run_step(True, [a, a])
        self.assertIn('no effect', str(e.exception))
        self.assertEqual(self.run_step(True, [a, a], arg={'point': '1,2', 'optional': True}), {'tap': [1, 2]})   # optional: exempt
        self.assertEqual(self.run_step(True, [a, a], cmd='assertVisible', arg={'text': 'x'}), {'tap': [1, 2]})   # not an input step


if __name__ == '__main__':
    unittest.main()


class RealTimeDefault(unittest.TestCase):
    """r27 (DJ project, root's plan item 3): a take is in real time unless a time scale is asked for, because a slowed clock breaks what an
    app times (undo windows, debounces)"""
    def args(self, *more):
        return F.parser().parse_args(['capture', '/tmp/x-out', '--app', 'A', '--flow', 'f.yaml', *more])

    def test_the_default_is_real_time_without_a_rehearsal(self):
        a = self.args()
        self.assertEqual(a.time_scale, '1')
        self.assertFalse(F.capture_rehearses(a))
        self.assertGreater(F.capture_max_missed(a), 1000)   # reported, not failed

    def test_a_slowed_clock_is_opt_in_and_keeps_its_rehearsal_and_its_strictness(self):
        for more in (['--time-scale', 'auto'], ['--time-scale', '8']):
            a = self.args(*more)
            self.assertTrue(F.capture_rehearses(a), more)
            self.assertEqual(F.capture_max_missed(a), 0, more)
        self.assertFalse(F.capture_rehearses(self.args('--time-scale', '8', '--no-rehearse')))
        self.assertEqual(F.capture_max_missed(self.args('--time-scale', '8', '--max-missed', '3')), 3)

    def test_rehearse_can_be_asked_for_at_real_time(self):
        self.assertTrue(F.capture_rehearses(self.args('--rehearse')))
