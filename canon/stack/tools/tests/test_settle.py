"""lab 5 r6 (audit rows 2 and 4, dogfood 1 item 12, root wishlist 11-17): input verbs wait for "changed, then still" and
report their effect; a spinner does not keep a wait from ending; a slow drag leaves the long-press slop at once."""
from _scratch import scratch_dir
import argparse
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-settle-'))
sys.argv = ['frostline']
import frostline as F   # noqa: E402

NT = F.TILE_COLS * F.TILE_ROWS


def tiles(**changed):
    t = [0] * NT
    for k, v in changed.items():
        t[int(k[1:])] = v
    return t


class Watch(unittest.TestCase):
    def run_watch(self, frames, quiet=0.25, base=None, loops=True, step=0.05, early_regions=False):
        """frames: a function of app time -> tiles; returns (result, time)"""
        w = F.ScreenWatch(base, quiet, loops, early_regions=early_regions)
        t = 0.0
        while t < 20:
            r = w.feed(t, frames(t))
            if r:
                return r, t, w
            t += step
        return None, t, w

    def test_change_then_still(self):
        r, t, w = self.run_watch(lambda t: tiles(t3=int(min(t, 0.4) * 100)), base=tiles())
        self.assertTrue(w.changed)
        self.assertIsNone(r['animating'])
        self.assertAlmostEqual(t, 0.4 + 0.25, delta=0.11)

    def test_nothing_changes_is_still_and_unchanged(self):
        r, t, w = self.run_watch(lambda t: tiles(), base=tiles())
        self.assertFalse(w.changed)
        self.assertAlmostEqual(t, 0.25, delta=0.06)

    def test_a_spinner_does_not_keep_the_screen_from_settling(self):
        # a transition until 0.5 s over half the screen, then two tiles spin forever
        def frames(t):
            f = tiles(t40=int(t * 100), t41=int(t * 100))
            if t < 0.5:
                for i in range(30):
                    f[i] = int(t * 100)
            else:
                for i in range(30):
                    f[i] = 50
            return f
        r, t, w = self.run_watch(frames, base=tiles())
        self.assertIsNotNone(r)
        self.assertEqual(len(r['animating']), 4)
        self.assertGreater(t, 1.4)   # the transition's end + the hold
        self.assertLess(t, 2.2)
        x, y, wd, ht = r['animating']
        self.assertEqual(ht, (F.SCREEN_H - F.STATUS_ROWS) // F.TILE_ROWS)   # tiles 40 and 41: one row, two columns

    def test_whole_frame_mode_never_settles_on_a_spinner(self):
        r, t, w = self.run_watch(lambda t: tiles(t40=int(t * 100)), loops=False)
        self.assertIsNone(r)

    def test_a_large_moving_area_is_not_a_loop(self):
        r, t, w = self.run_watch(lambda t: [int(t * 100)] * 30 + [0] * (NT - 30))
        self.assertIsNone(r)

    def test_wait_stable_reports_a_confined_loader_before_the_full_window(self):
        # Masked DJ: [0,740,402,134] kept changing while the rest of the UI was safe to read.
        moving = F.tiles_in([0, 740, 402, 134])
        frames = lambda t: [int(t * 100) if i in moving else 0 for i in range(NT)]
        r, t, _ = self.run_watch(frames, quiet=3, early_regions=True)
        self.assertTrue(r['still'])
        self.assertEqual(r['animating'], [0, 740, 402, 134])
        self.assertLess(t, 1.2)
        self.assertEqual(F.still_rectangles(r['animating'], None), [[0, 100, 402, 640]])

    def test_wait_stable_reports_a_wide_repeating_animation(self):
        # Masked DJ 21:04:45: feed shimmer filled 56.9% of the content even after the or_after budget.
        moving = F.tiles_in([0, 164, 402, 448])
        frames = lambda t: [int(t * 20) % 3 if i in moving else 0 for i in range(NT)]
        r, t, _ = self.run_watch(frames, quiet=3, early_regions=True)
        self.assertTrue(r['still'])
        self.assertGreater(r['moving']['pct'], 50)
        self.assertIsNotNone(r['loop_ms'])
        self.assertLess(t, 1.2)
        self.assertIsNone(self.run_watch(frames, quiet=3, loops=False, early_regions=True)[0])

    def test_slow_caret_loop_returns_before_a_long_stability_window(self):
        r, t, _ = self.run_watch(lambda t: tiles(t10=int(t / 0.5) % 2), quiet=6, early_regions=True)
        self.assertEqual(r['animating'], F._tiles_rect([10]))
        self.assertLess(t, 4)
        self.assertTrue(r['regional'])

    def test_regional_evidence_names_labels_and_last_action_target(self):
        rect = [0, 740, 402, 134]
        nodes = [{'i': 1, 'label': 'Checking prices', 'vis': True, 'c': [210, 760]}]
        with mock.patch.object(F, 'get_tree', return_value={'nodes': nodes}), \
                mock.patch.object(F, 'read_action_evidence', return_value={'target': [210, 760]}):
            report = F._moving_report({}, {'settled': True, 'animating': rect,
                                          'moving': {'tiles': sorted(F.tiles_in(rect)), 'pct': 16.7}})
        self.assertEqual(report['still_region'], [[0, 100, 402, 640]])
        self.assertEqual(report['moving_labels'], ['Checking prices'])
        self.assertTrue(report['covers_last_target'])

    def test_a_blinking_caret_is_still_between_blinks(self):
        r, t, w = self.run_watch(lambda t: tiles(t10=int(t / 0.5)), base=tiles())
        self.assertIsNotNone(r)
        self.assertLess(t, 0.4)


class Kick(unittest.TestCase):
    def test_fast_swipes_keep_their_curve(self):
        for ms, ease in ((300, None), (300, 'ease-in-out'), (900, None)):
            self.assertFalse(F.swipe_progress(500, ms, ease)[1], (ms, ease))

    def test_slow_and_eased_swipes_leave_the_slop_in_100_ms(self):
        for dist, ms, ease in ((350, 6000, None), (350, 56000, 'ease-in-out'), (350, 3000, 'ease-in-out'), (200, 30000, 'ease')):
            p, kicked = F.swipe_progress(dist, ms, ease)
            self.assertTrue(kicked, (dist, ms, ease))
            self.assertAlmostEqual(p(F.KICK_MS / ms) * dist, F.KICK_PT, places=6)
            self.assertAlmostEqual(p(1.0), 1.0, places=6)
            last = 0.0
            for i in range(1, 201):   # never backwards
                cur = p(i / 200.0)
                self.assertGreaterEqual(cur, last - 1e-9)
                last = cur
            raw, _ = F.swipe_progress(dist, ms, ease, kick=False)
            self.assertLess(raw(F.KICK_MS / ms) * dist, F.KICK_PT)   # what iOS read as a long press

    def test_no_kick_and_short_distance(self):
        self.assertFalse(F.swipe_progress(350, 6000, None, kick=False)[1])
        self.assertFalse(F.swipe_progress(20, 6000, None)[1])   # shorter than two slops: a nudge stays a nudge


class Effect(unittest.TestCase):
    NODES = [{'i': 1, 'vis': True, 'f': [0, 0, 402, 874], 'cls': 'UIView'},
             {'i': 2, 'vis': True, 'f': [20, 700, 100, 44], 'label': 'Sell', 'button': True, 'hit': True, 'cls': 'UIButton'},
             {'i': 3, 'vis': True, 'f': [200, 700, 100, 44], 'label': 'Buy', 'button': True, 'hit': False, 'cls': 'UIButton'}]

    def test_point_target(self):
        nd, covered = F._point_target(self.NODES, 60, 720)
        self.assertEqual((nd['label'], covered), ('Sell', False))
        nd, covered = F._point_target(self.NODES, 250, 720)
        self.assertEqual((nd['label'], covered), ('Buy', True))
        self.assertEqual(F._point_target(self.NODES, 300, 300), (None, None))

    def settle(self, cmd, out, watch, after_nodes=None, raw=None, **args):
        a = argparse.Namespace(cmd=cmd, no_wait=False, settle_timeout=None, strict=args.pop('strict', False), **args)
        trees = [{'nodes': self.NODES}, {'nodes': after_nodes if after_nodes is not None else self.NODES}]
        with mock.patch.object(F, 'live_session', return_value={'id': 's', 'run': '/runs/s'}), mock.patch.object(F, 'session_time_scale', return_value=1), \
                mock.patch.object(F, 'scene_orientation', return_value=1), mock.patch.object(F, 'get_tree', side_effect=trees), \
                mock.patch.object(F, 'frame_bytes', return_value=raw), mock.patch.object(F, 'watch_screen', return_value=watch):
            st = F.Settle.from_args(a)
            return st.finish(out)

    def test_tap_with_effect(self):
        w = {'settled': True, 'changed': True, 'changes': 9, 'app_ms': 640, 'wall_ms': 640, 'animating': None}
        out = self.settle('tap', {'ok': True, 'x': 60, 'y': 720}, w, after_nodes=self.NODES[:2], x=60, y=720, text=None)
        self.assertEqual(out['effect'], {'screen_changed': True, 'tree_changed': True, 'navigated': False, 'target_hittable': True, 'covered': False,
                                         'target': 'Sell'})
        self.assertEqual((out['settled'], out['settle_ms']), (True, 640))

    def test_tree_change_with_identical_pixels_warns_without_failing_strict(self):
        watch = {'settled': True, 'changed': False, 'changes': 0, 'app_ms': 700, 'wall_ms': 700, 'animating': None}
        result = self.settle('swipe', {'ok': True, 'injector': 'done'}, watch, after_nodes=self.NODES[:2],
                             raw=bytes(F.FB_BYTES), strict=True)
        self.assertEqual(result['injector'], 'done')
        effect = result['effect']
        self.assertFalse(effect['screen_changed'])
        self.assertTrue(effect['tree_changed'])
        self.assertTrue(effect['screen_may_be_stale'])
        self.assertEqual(effect['check'], "frostline logs --run s --native --grep 'frostline-host-request throttled'")
        self.assertIn(effect['note'], '\n'.join(F.H.render(F.UIO, 'swipe', result)))
        missing_pixels = self.settle('swipe', {'ok': True}, watch, after_nodes=self.NODES[:2])
        self.assertNotIn('screen_may_be_stale', missing_pixels['effect'])

    def test_tap_on_a_covered_button_says_so_and_strict_fails(self):
        w = {'settled': True, 'changed': False, 'changes': 0, 'app_ms': 700, 'wall_ms': 700, 'animating': None}
        out = self.settle('tap', {'ok': True, 'x': 250, 'y': 720}, w, x=250, y=720, text=None)
        self.assertEqual((out['effect']['covered'], out['effect']['target_hittable']), (True, False))
        self.assertIn('covers the target', out['effect']['note'])
        with self.assertRaises(F.Fail) as e:
            self.settle('tap', {'ok': True, 'x': 250, 'y': 720}, w, x=250, y=720, text=None, strict=True)
        self.assertEqual((e.exception.kind, F.EXIT['no-effect']), ('no-effect', 18))

    def test_swipe_with_no_change_names_the_long_press(self):
        w = {'settled': True, 'changed': False, 'changes': 0, 'app_ms': 700, 'wall_ms': 700, 'animating': None}
        out = self.settle('swipe', {'ok': True, 'from': [200, 600], 'to': [200, 300], 'kick': None}, w)
        self.assertIn('no movement recognised', out['effect']['note'])
        self.assertIn('long press', out['effect']['note'])

    def test_dj_tap_is_not_navigation_when_only_the_banner_moves(self):
        # Masked DJ seq 776: a true pixel change in the moving banner, while the same feed stays visible.
        banner = [335, 100, 67, 64]
        base = bytes(F.FB_BYTES)
        frame = bytearray(base)
        frame[100 * F.ROW + 4 * 336] = 255
        w = {'settled': True, 'changed': True, 'changes': 4, 'app_ms': 1010, 'wall_ms': 1010, 'animating': banner}
        with mock.patch.object(F, 'frame_bytes', side_effect=[base, bytes(frame)]), \
                mock.patch.object(F, 'session_time_scale', return_value=1):
            a = argparse.Namespace(cmd='tap-label', strict=False)
            with mock.patch.object(F, 'watch_screen', return_value=w), mock.patch.object(
                    F, 'get_tree', return_value={'nodes': self.NODES}), mock.patch.object(F, 'scene_orientation', return_value=1):
                out = F.Settle({}, a).arm().finish({'ok': True, 'tap': [352, 120]})
        self.assertFalse(out['effect']['screen_changed'])
        self.assertFalse(out['effect']['navigated'])
        self.assertTrue(out['effect']['target_animating'])

    def test_type_with_no_focused_field_sends_no_plan(self):
        # Masked DJ seq 545: the HID path sent hardware shortcuts from the home feed.
        a = argparse.Namespace(text='2 for ely oaks this friday', secret=False, via=None, verify=True)
        with mock.patch.object(F, 'live_session', return_value={}), mock.patch.object(
                F, 'text_cmd', return_value={'status': 'no-first-responder'}), mock.patch.object(F, 'send_plan') as inject:
            with self.assertRaisesRegex(F.Fail, 'no focused text input'):
                F.cmd_type(a)
            inject.assert_not_called()

    def test_no_wait_and_failed_actions_are_left_alone(self):
        a = argparse.Namespace(cmd='tap', no_wait=True, x=1, y=1, text=None)
        self.assertIsNone(F.Settle.from_args(a))
        w = {'settled': True, 'changed': True, 'changes': 1, 'app_ms': 1, 'wall_ms': 1, 'animating': None}
        self.assertEqual(self.settle('tap', {'ok': False, 'x': 1, 'y': 1}, w, x=1, y=1, text=None), {'ok': False, 'x': 1, 'y': 1})

    def test_tile_hashes_see_a_change_and_skip_the_status_bar(self):
        raw = bytearray(F.FB_BYTES)
        base = F.tile_hashes(bytes(raw))
        self.assertEqual(len(base), NT)
        raw[10 * F.ROW + 40] = 255   # the clock
        self.assertEqual(F.tile_hashes(bytes(raw)), base)
        raw[500 * F.ROW + 4 * 300] = 255
        cur = F.tile_hashes(bytes(raw))
        self.assertEqual(sum(a != b for a, b in zip(cur, base)), 1)


if __name__ == '__main__':
    unittest.main()
