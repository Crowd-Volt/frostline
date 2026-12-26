"""lab 5 r6 (audit rows 2 and 4, dogfood 1 item 12, root wishlist 11-17): input verbs wait for "changed, then still" and
report their effect; a spinner does not keep a wait from ending; a slow drag leaves the long-press slop at once."""
import argparse
import math
import os
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from _scratch import scratch_dir

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-settle-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402
from _activity import CONTENT, Box, Timeline, record  # noqa: E402

NT = F.TILE_COLS * F.TILE_ROWS


def tiles(**changed):
    t = [0] * NT
    for k, v in changed.items():
        t[int(k[1:])] = v
    return t


class Watch(unittest.TestCase):
    def run_watch(self, frames, quiet=0.25, base=None, loops=True, step=0.05, early_regions=False, no_change: float = 0.0):
        """frames: a function of app time -> tiles; returns (result, time). An unchanged screen is an answer only after no_change"""
        w = F.ScreenWatch(base, quiet, loops, early_regions=early_regions, size=(402, 874))
        t = 0.0
        while t < 20:
            r = w.feed(t, frames(t))
            if r and (w.changed or t >= no_change):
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
        self.assertGreater(t, 0.4 + F.LOOP_HOLD_S)   # the transition's end + the hold
        self.assertLess(t, 1.2 + F.LOOP_HOLD_S)
        x, y, wd, ht = r['animating']
        self.assertEqual(ht, (F.SCREEN_H - F.STATUS_ROWS) // F.TILE_ROWS)   # tiles 40 and 41: one row, two columns

    def test_a_control_that_moves_once_is_a_change_and_not_a_loop(self) -> None:
        # the glass of a tab bar or a switch: up to 1.5 s in one tile, then still, at once or in an app that answers late
        for begins in (0.0, 0.6):
            r, t, w = self.run_watch(lambda t: tiles(t40=int(max(0.0, min(t - begins, 1.5)) * 100)), base=tiles(), no_change=0.7)  # noqa: B023 - called in this round only
            self.assertEqual((r['still'], r['animating'], w.changed), (True, None, True), begins)
            self.assertGreater(t, begins + 1.5)
            self.assertLess(t, begins + 2.0)

    def test_whole_frame_mode_never_settles_on_a_spinner(self):
        r, t, w = self.run_watch(lambda t: tiles(t40=int(t * 100)), loops=False)
        self.assertIsNone(r)

    def test_a_large_moving_area_is_not_a_loop(self):
        r, t, w = self.run_watch(lambda t: [int(t * 100)] * 30 + [0] * (NT - 30))
        self.assertIsNone(r)

    def test_wait_stable_reports_a_wide_repeating_animation(self):
        # Masked DJ 21:04:45: feed shimmer filled 56.9% of the content even after the or_after budget.
        moving = F.tiles_in([0, 164, 402, 448], size=(402, 874))
        frames = lambda t: [int(t * 20) % 3 if i in moving else 0 for i in range(NT)]
        r, t, _ = self.run_watch(frames, quiet=3, early_regions=True)
        self.assertTrue(r['still'])
        self.assertGreater(r['moving']['pct'], 50)
        self.assertIsNotNone(r['loop_ms'])
        self.assertLess(t, 0.2 + F.LOOP_HOLD_S)
        self.assertIsNone(self.run_watch(frames, quiet=3, loops=False, early_regions=True)[0])

    def test_slow_caret_loop_returns_before_a_long_stability_window(self):
        r, t, _ = self.run_watch(lambda t: tiles(t10=int(t / 0.5) % 2), quiet=6, early_regions=True)
        self.assertEqual(r['animating'], F._tiles_rect([10], size=(402, 874)))
        self.assertLess(t, 4)
        self.assertTrue(r['regional'])

    def test_a_blinking_caret_is_still_between_blinks(self):
        r, t, w = self.run_watch(lambda t: tiles(t10=int(t / 0.5)), base=tiles())
        self.assertIsNotNone(r)
        self.assertLess(t, 0.4)


class VerifiedSettle(unittest.TestCase):
    def test_upper_screen_is_sampled_outside_the_clock(self):
        raw = bytearray(F.SCREEN_H * F.ROW)
        clock = (50, 20, 98, 44)
        before = F.tile_hashes(raw, full_frame=True, clock_rect=clock)
        raw[31 * F.ROW + 70 * 4] = 7
        self.assertEqual(before, F.tile_hashes(raw, full_frame=True, clock_rect=clock))
        raw[73 * F.ROW + 80 * 4] = 7
        self.assertNotEqual(before, F.tile_hashes(raw, full_frame=True, clock_rect=clock))

    def test_changed_tree_restarts_the_quiet_wait_once(self):
        before = [{'vis': True, 'label': 'Before'}]
        after = [{'vis': True, 'label': 'After'}]
        last = [{'vis': True, 'label': 'Late'}]
        still = {'settled': True, 'changed': False, 'animating': None}
        for first_ms, post_wait, final, count, settled in (
                (650, after, last, 2, False), (700, after, after, 2, True),
                (900, after, last, 2, False), (650, before, last, 1, True)):
            with self.subTest(first_ms=first_ms, post_wait=post_wait, final=final):
                action = F.Settle({}, argparse.Namespace(cmd='tap', verify_settle=True))
                action.sig = F._tree_signature(before)
                with mock.patch.object(action, 'tree', side_effect=[(1, post_wait), (1, final)]) as tree, \
                        mock.patch.object(action, 'tiles', return_value=None), \
                        mock.patch.object(F, 'watch_screen', side_effect=[dict(still, app_ms=first_ms), dict(still)]) as watch:
                    report, observed = action.verified_wait()
                self.assertEqual(report['settled'], settled)
                self.assertEqual(observed[1], final if count == 2 else post_wait)
                self.assertEqual(watch.call_count, count)
                self.assertEqual(tree.call_count, count)
                if count == 2:
                    self.assertLess(watch.call_args_list[1].args[2], action.limit)
        # When the wait's own budget has less than SETTLE_QUIET_S left, no second wait runs and settled is False.
        clock = [0.0]

        def slow_watch(*args, **kwargs):
            clock[0] += 0.9
            return dict(still, app_ms=900)

        action = F.Settle({}, argparse.Namespace(cmd='tap', verify_settle=True, settle_timeout='1s'))
        action.sig = F._tree_signature(before)
        with mock.patch.object(F.time, 'monotonic', side_effect=lambda: clock[0]), \
                mock.patch.object(action, 'tree', return_value=(1, after)) as tree, \
                mock.patch.object(action, 'tiles', return_value=None), \
                mock.patch.object(F, 'watch_screen', side_effect=slow_watch) as watch:
            report, _ = action.verified_wait()
        self.assertFalse(report['settled'])
        self.assertEqual((watch.call_count, tree.call_count), (1, 1))

    # r7: watch_screen reads the activity record (prepared CA updates that damaged the screen), never pixels.
    def watch(self, at: Callable[[float], tuple[object, Box]], pending: Callable[[float], bool], limit: float,
              quiet: float = 0.25, **kw: object) -> dict[str, Any]:
        """at(t) -> (state, box): the screen at app time t (a new state is one update over box); pending(t) -> bool"""
        elapsed = [0.0]
        clock = SimpleNamespace(t=0.0)
        screen = Timeline(clock, lambda t: (*at(t)[:1], None, at(t)[1]))

        def advance(dt):
            elapsed[0] = clock.t = round(elapsed[0] + dt, 6)

        def read(s: object) -> dict[str, Any] | None:
            return screen.read()
        with mock.patch.object(F.time, 'monotonic', side_effect=lambda: elapsed[0]), \
                mock.patch.object(F.time, 'sleep', side_effect=advance), \
                mock.patch.object(F, 'screen_activity', side_effect=read), \
                mock.patch.object(F, 'session_time_scale', return_value=1), \
                mock.patch.object(F, 'frame_bytes', side_effect=AssertionError('the settle read pixels')), \
                mock.patch.object(F, 'animation_pending', side_effect=lambda s: pending(elapsed[0])):
            return cast(Callable[..., dict[str, Any]], F.watch_screen)({}, quiet, limit, verify=True, poll=0.05, **kw)

    def beside_a_stepping_page(self, missing: float | None) -> dict[str, Any]:
        """a spinner beside a page that steps every 0.8 s until 4 s; the picture at app time missing does not come"""
        now = [0.0]

        def page(t: float) -> list[int]:
            return [int(t * 20) if i == 40 else int(min(t, 4.0) / 0.8) if i < 30 else 0 for i in range(NT)]

        def advance(dt: float) -> None:
            now[0] = round(now[0] + max(dt, 0.01), 6)

        def read(s: object) -> list[int] | None:
            return None if missing is not None and 0 <= now[0] - missing < 0.05 else page(now[0])
        with mock.patch.object(F.time, 'monotonic', side_effect=lambda: now[0]), \
                mock.patch.object(F, 'session_time_scale', return_value=1), \
                mock.patch.object(F, 'settle_pixels_on', return_value=True), \
                mock.patch.object(F, 'tile_hashes', side_effect=lambda raw, **kw: raw), \
                mock.patch.object(F, '_answers_before', return_value=None), \
                mock.patch.object(F, '_answers_since', return_value={}), \
                mock.patch.object(F, 'animation_pending', return_value=False):
            return cast(Callable[..., dict[str, Any]], F.watch_screen)(
                {}, 0.25, 5.0, base=page(0.0), verify=True, read_frame=read, wait=advance)

    def test_a_missing_picture_starts_the_hold_again(self) -> None:
        for missing in (None, 2.5, 3.3):
            report = self.beside_a_stepping_page(missing)
            self.assertFalse(report['settled'], (missing, report['app_ms']))

    def test_pending_animation_defers_but_never_proves_quiet(self) -> None:
        report = self.watch(lambda t: ('still', CONTENT), lambda t: t < 0.35, 1.0)
        self.assertTrue(report['settled'])
        self.assertGreaterEqual(report['wall_ms'], 550)

    def test_continuous_animation_pending_still_settles_with_verify(self):
        # a repeating spinner keeps animation-pending=1 forever: it settles through the loop rule once the loop has kept
        # coming back for LOOP_PENDING_S, not at the limit
        spinner = (180, 400, 40, 40)
        report = self.watch(lambda t: (int(t * 20) % 2, spinner), lambda t: True, 4.0)
        self.assertTrue(report['settled'])
        self.assertEqual(report['animating'], list(spinner))
        self.assertFalse(report['changed'])
        self.assertLess(report['app_ms'], 3800)

    def test_non_repeating_pending_oneshot_transitions_do_not_settle_early(self):
        # 1. One-shot moving 0..800 ms, pausing (held keyframe), moving again 1.2..1.5 s, pending until 1500 ms.
        def pause(t: float) -> tuple[object, Box]:
            x = int(min(t, 0.8) * 100) if t < 1.2 else int(min(t, 1.5) * 100)
            return (x, (20 + x, 300, 60, 60))
        r1 = self.watch(pause, lambda t: t < 1.5, 2.5)
        self.assertTrue(r1['settled'])
        self.assertGreaterEqual(r1['app_ms'], 1700)

        # 2. Delayed one-shot (>1 s delay before moving at 1200..1400 ms): must NOT settle at 1000 ms.
        def delayed(t: float) -> tuple[object, Box]:
            return ('still', CONTENT) if t < 1.2 else (int(min(t, 1.4) * 100), (0, 300, 402, 200))
        r2 = self.watch(delayed, lambda t: t < 1.4, 2.5)
        self.assertTrue(r2['settled'])
        self.assertTrue(r2['changed'])
        self.assertGreaterEqual(r2['app_ms'], 1600)

        # 3. A one-shot in one small layer (the same damage box every update, 0..1500 ms): it looks like a spinner to the
        # damage signal, so it must not let animation-pending through before LOOP_PENDING_S.
        def small(t: float) -> tuple[object, Box]:
            return (int(min(t, 1.5) * 100), (180, 400, 40, 40))
        r3 = self.watch(small, lambda t: t < 1.5, 2.5)
        self.assertTrue(r3['settled'])
        self.assertGreaterEqual(r3['app_ms'], 1700)

        # And if the budget expires while it is still pending, it returns settled=False.
        r4 = self.watch(small, lambda t: True, 1.4)
        self.assertFalse(r4['settled'])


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
        act = record(1) if raw is not None else None   # r7: the activity record (raw: a record exists), never pixels
        with mock.patch.object(F, 'live_session', return_value={'id': 's', 'run': '/runs/s'}), mock.patch.object(F, 'session_time_scale', return_value=1), \
                mock.patch.object(F, 'scene_orientation', return_value=1), mock.patch.object(F, 'get_tree', side_effect=trees), \
                mock.patch.object(F, 'screen_activity', return_value=act), mock.patch.object(F, 'watch_screen', return_value=watch):
            st = F.Settle.from_args(a)
            return st.finish(out)

    def test_tap_with_effect(self):
        w = {'settled': True, 'changed': True, 'changes': 9, 'app_ms': 640, 'wall_ms': 640, 'animating': None}
        out = self.settle('tap', {'ok': True, 'x': 60, 'y': 720}, w, after_nodes=self.NODES[:2], x=60, y=720, text=None)
        self.assertEqual(out['effect'], {'screen_changed': True, 'tree_changed': True, 'navigated': False, 'target_hittable': True, 'covered': False,
                                         'target': 'Sell'})
        self.assertEqual((out['settled'], out['settle_ms']), (True, 640))

    def test_tree_change_without_a_screen_change_warns_without_failing_strict(self) -> None:
        watch = {'settled': True, 'changed': False, 'changes': 0, 'app_ms': 700, 'wall_ms': 700, 'animating': None}
        result = self.settle('swipe', {'ok': True, 'injector': 'done'}, watch, after_nodes=self.NODES[:2],
                             raw=True, strict=True)
        self.assertEqual(result['injector'], 'done')
        effect = result['effect']
        self.assertFalse(effect['screen_changed'])
        self.assertTrue(effect['tree_changed'])
        self.assertTrue(effect['screen_may_be_stale'])
        self.assertEqual(effect['check'], "frostline logs --run s --native --grep 'frostline-host-request throttled'")
        self.assertIn(effect['note'], '\n'.join(F.H.render(F.UIO, 'swipe', result)))
        no_record = self.settle('swipe', {'ok': True}, watch, after_nodes=self.NODES[:2])
        self.assertNotIn('screen_may_be_stale', no_record['effect'])

    def test_tap_on_a_covered_button_says_so_and_strict_fails(self):
        w = {'settled': True, 'changed': False, 'changes': 0, 'app_ms': 700, 'wall_ms': 700, 'animating': None}
        out = self.settle('tap', {'ok': True, 'x': 250, 'y': 720}, w, x=250, y=720, text=None)
        self.assertEqual((out['effect']['covered'], out['effect']['target_hittable']), (True, False))
        self.assertIn('covers the target', out['effect']['note'])
        with self.assertRaises(F.Fail) as e:
            self.settle('tap', {'ok': True, 'x': 250, 'y': 720}, w, x=250, y=720, text=None, strict=True)
        self.assertEqual((e.exception.kind, F.EXIT['no-effect']), ('no-effect', 18))

    def test_dj_tap_is_not_navigation_when_only_the_banner_moves(self):
        # Masked DJ seq 776: the banner keeps animating (its layer is damaged every update), while the same feed stays visible.
        # r7: the real watch over the activity record proves the banner a loop, takes its early rounds back from "changed",
        # and the tap on it reads as an animating target, not a screen change or a navigation.
        banner = (335, 100, 67, 64)
        elapsed = [0.0]

        def advance(dt: float) -> None:
            elapsed[0] = round(elapsed[0] + dt, 6)
        reads = {'n': 0}

        def read(s: object) -> dict[str, Any]:
            reads['n'] += 1
            return record(reads['n'], 0, banner)
        with mock.patch.object(F.time, 'monotonic', side_effect=lambda: elapsed[0]), \
                mock.patch.object(F.time, 'sleep', side_effect=advance), \
                mock.patch.object(F, 'screen_activity', side_effect=read), \
                mock.patch.dict(os.environ, {'FROSTLINE_SETTLE_PIXELS': '0'}), \
                mock.patch.object(F, 'frame_bytes', side_effect=AssertionError('the settle read pixels')), \
                mock.patch.object(F, 'session_time_scale', return_value=1):
            a = argparse.Namespace(cmd='tap-label', strict=False)
            with mock.patch.object(F, 'get_tree', return_value={'nodes': self.NODES}), \
                    mock.patch.object(F, 'scene_orientation', return_value=1):
                out = F.Settle({}, a).arm().finish({'ok': True, 'tap': [352, 120]})
        self.assertFalse(out['effect']['screen_changed'])
        self.assertFalse(out['effect']['navigated'])
        self.assertTrue(out['effect']['target_animating'])

    def test_verified_tap_rejudges_a_loop_using_full_frame_tiles(self) -> None:
        banner = [335, 100, 67, 64]
        watch_result = {'settled': True, 'changed': False, 'changes': 4,
                        'app_ms': 1000, 'wall_ms': 1000, 'animating': banner}

        clock_rect = (10, 0, 40, 20)

        def watch_screen(*args: object, **kwargs: object) -> dict:
            if 'no_change_s' in kwargs:
                return dict(watch_result)
            self.assertTrue(kwargs.get('full_frame'))
            self.assertTrue(kwargs.get('verify'))
            self.assertEqual(kwargs.get('clock_rect'), clock_rect)
            return dict(watch_result, settled=kwargs.get('loops', True))

        a = argparse.Namespace(cmd='tap-label', strict=False, verify_settle=True)
        with mock.patch.object(F, 'frame_bytes', return_value=bytes(F.FB_BYTES)), \
                mock.patch.object(F, 'get_tree', return_value={'nodes': self.NODES}), \
                mock.patch.object(F, 'scene_orientation', return_value=1), \
                mock.patch.object(F, 'settle_clock', return_value=clock_rect), \
                mock.patch.object(F, 'watch_screen', side_effect=watch_screen):
            fin = F.Settle({}, a).arm()
            result = fin.finish({'ok': True, 'tap': [352, 120], 'target_animating': True})
        self.assertIn('kept animating', result['effect']['unjudged'])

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


class ScrollBarEdge(unittest.TestCase):
    def test_only_the_right_eight_columns_are_left_out_of_a_settle(self) -> None:
        """a scroll bar that fades after a push does not hold the settle; full-frame (--verify-settle) still sees it"""
        still = bytes(402 * 874 * 4)

        def changed(x: int) -> bytes:
            raw = bytearray(still)
            for y in range(120, 720):
                raw[(y * 402 + x) * 4] = 24
            return bytes(raw)

        for x, seen in ((393, True), (394, False), (396, False), (401, False), (0, True)):
            with self.subTest(x=x):
                self.assertEqual(F.tile_hashes(changed(x), size=(402, 874)) != F.tile_hashes(still, size=(402, 874)), seen)
                self.assertNotEqual(F.tile_hashes(changed(x), full_frame=True, size=(402, 874)),
                                    F.tile_hashes(still, full_frame=True, size=(402, 874)))
        with mock.patch.dict(F.os.environ, {'FROSTLINE_SETTLE_SCROLLBAR': '1'}):
            self.assertNotEqual(F.tile_hashes(changed(397), size=(402, 874)), F.tile_hashes(still, size=(402, 874)))


if __name__ == '__main__':
    unittest.main()
