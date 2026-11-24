"""lab 5 r9 (DOGFOOD-2 run-1 item 12; lab 4: 67 fixed waits left on screens that never settle): wait-stable on a screen
that keeps moving. --or-after answers ok with still: false and what moves, --region / --ignore choose what is watched,
--allow-moving sets how much may keep moving, and the timeout failure says what kept moving."""
import argparse
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _scratch import scratch_dir

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-wsm-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402
import frostline_human as H  # noqa: E402
import frostline_ui as U  # noqa: E402

NT = F.TILE_COLS * F.TILE_ROWS
TOP = set(range(0, 36))      # the upper half: a map, a game scene


def menu(t):
    """the upper half animates forever (a different frame every sample), the lower half is still"""
    f = [0] * NT
    for i in TOP:
        f[i] = int(t * 1000) + i
    return f


def looping(t):
    """four frames that come back every 0.4 s, over the upper half"""
    f = [0] * NT
    phase = int(round(t * 10)) % 4
    for i in TOP:
        f[i] = phase + 1
    return f


def feed(frames, limit=6.0, step=0.05, **kw):
    w = F.ScreenWatch(None, 0.25, **kw)
    t = 0.0
    while t < limit:
        r = w.feed(t, frames(t))
        if r:
            return r, t, w
        t += step
    return None, t, w


from frostline_commands import conditions  # noqa: E402


class Watch(unittest.TestCase):
    def test_a_large_animation_never_settles_and_is_described(self):
        r, t, w = feed(menu)
        self.assertIsNone(r)
        m = w.moving()
        self.assertEqual(set(m['tiles']), TOP)
        self.assertEqual(m['pct'], 50.0)
        self.assertEqual(F._tiles_rect(m['tiles'])[:2], [0, F.STATUS_ROWS])
        self.assertIsNone(w.loop_ms())

    def test_ignoring_the_animation_settles(self):
        watch = set(range(NT)) - TOP
        r, t, w = feed(menu, watch=watch)
        self.assertEqual(r, {'still': True, 'animating': None})
        self.assertLess(t, 0.4)
        self.assertFalse(w.changed)   # nothing that is watched changed

    def test_watching_only_the_still_part_settles_and_the_moving_part_does_not(self):
        self.assertTrue(feed(menu, watch=set(range(40, 72)))[0])
        self.assertIsNone(feed(menu, watch=set(range(0, 12)))[0])

    def test_allow_moving_lets_a_larger_share_keep_moving(self):
        self.assertIsNone(feed(menu)[0])                       # 50 % > the default 12 %
        r, t, w = feed(menu, loop_share=0.6)
        self.assertTrue(r['still'])
        self.assertEqual(r['animating'][3], 6 * ((F.SCREEN_H - F.STATUS_ROWS) // F.TILE_ROWS))
        self.assertGreaterEqual(t, F.LOOP_HOLD_S - 0.06)

    def test_a_loop_reports_its_period(self):
        r, t, w = feed(looping, step=0.1)
        self.assertIsNone(r)
        self.assertEqual(w.loop_ms(), 400)

    def test_whole_frame_hold_restarts_after_status_bar_change_and_missing_frame(self):
        # r7: the activity record; --full-frame counts the status rows, and no record never counts toward the hold
        clock = [0.0]

        def activity(_session):
            if clock[0] < 0.2:
                return {'count': 1, 'ns': 0, 'box': (0, 0, 402, 874), 'served': 0, 'rasterized': 0}
            if clock[0] < 0.4:
                return {'count': 2, 'ns': 0, 'box': (300, 10, 60, 30), 'served': 0, 'rasterized': 0}   # the status bar
            if clock[0] < 0.55:
                return None
            return {'count': 2, 'ns': 0, 'box': (300, 10, 60, 30), 'served': 0, 'rasterized': 0}

        def sleep(seconds):
            clock[0] += seconds

        fake_time = SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)
        with mock.patch.object(F, 'time', fake_time), mock.patch.object(F, 'screen_activity', side_effect=activity), \
                mock.patch.object(F, 'session_time_scale', return_value=1), mock.patch.object(F, 'screen_size', return_value=(402, 874)), \
                mock.patch.object(F, 'frame_bytes', side_effect=AssertionError('wait-stable read pixels')):
            out = F.watch_screen({}, 0.5, 2, loops=False, full_frame=True)
        self.assertTrue(out['settled'])
        self.assertEqual(out['changes'], 1)
        self.assertGreaterEqual(out['wall_ms'], 1050)
        base = bytes(F.FB_BYTES)
        changed = bytes([1]) + base[1:]
        self.assertEqual(F.tile_hashes(base), F.tile_hashes(changed))
        self.assertNotEqual(F.tile_hashes(base, full_frame=True), F.tile_hashes(changed, full_frame=True))

    def test_tiles_in_a_rectangle(self):
        self.assertEqual(F.tiles_in([0, 0, F.SCREEN_W, F.SCREEN_H]), set(range(NT)))
        th = (F.SCREEN_H - F.STATUS_ROWS) // F.TILE_ROWS
        self.assertEqual(F.tiles_in([0, F.STATUS_ROWS, F.SCREEN_W, th]), set(range(F.TILE_COLS)))
        self.assertEqual(F.tiles_in([1, F.STATUS_ROWS + 1, 2, 2]), {0})
        self.assertEqual(F.tiles_in([0, 0, 402, 50]), set())   # the status bar is never watched


class Command(unittest.TestCase):
    def args(self, **kw):
        base = dict(ms=500, timeout=15, whole=False, or_after=None, region=None, ignore=None, allow_moving=None)
        return argparse.Namespace(**dict(base, **kw))

    def run_cmd(self, a, w, nodes=()):
        seen = {}

        def watch_screen(s, quiet, limit, **kw):
            seen.update(kw, quiet=quiet, limit=limit)
            return w
        with mock.patch.object(F, 'live_session', lambda *x, **k: {'id': 's'}), mock.patch.object(F, 'session_time_scale', lambda s=None: 1), \
                mock.patch.object(F, 'watch_screen', watch_screen), mock.patch.object(F, 'frame_bytes', lambda s: b'x'), \
                mock.patch.object(F, 'get_tree', lambda s: {'nodes': list(nodes)}), \
                mock.patch.object(F, 'compact', lambda nodes: list(nodes)):
            try:
                return F.cmd_wait_stable(a), seen
            except F.Fail as f:
                return f, seen

    MOVING = {'settled': False, 'changed': True, 'changes': 90, 'app_ms': 5000, 'wall_ms': 5000, 'animating': None,
              'moving': {'tiles': sorted(TOP), 'pct': 50.0}, 'loop_ms': 400}
    NODES = [{'label': 'scene', 'c': [201, 437], 'f': [0, 0, 402, 874]}, {'label': 'Play', 'c': [200, 300], 'f': [150, 280, 100, 40]},
             {'label': 'Play', 'c': [201, 301]}, {'label': 'Settings', 'c': [200, 800]}]

    def test_or_after_answers_ok_and_says_what_moves(self):
        out, seen = self.run_cmd(self.args(or_after=5), self.MOVING, self.NODES)
        self.assertEqual(seen['limit'], 5)
        self.assertEqual((out['ok'], out['still']), (True, False))
        self.assertEqual(out['moving_pct'], 50.0)
        self.assertEqual(out['animating'][:3], [0, F.STATUS_ROWS, F.SCREEN_W])
        self.assertEqual(out['moving_labels'], ['Play'])     # the label inside the moving rectangle, not the one below it
        self.assertEqual(out['loop_ms'], 400)
        self.assertIn('still animating after 5 s', out['note'])
        self.assertIn('"Play"', out['note'])
        line = H.render(U.UI(json_out=False), 'wait-stable', out)[0]
        self.assertIn('Still animating', line)

    def test_app_exit_during_observation_is_distinct_from_stability_timeout(self) -> None:
        with mock.patch.object(F, 'app_pid', side_effect=[123, None]):
            result, _ = self.run_cmd(self.args(or_after=5), self.MOVING)
        self.assertIsInstance(result, F.Fail)
        self.assertEqual(result.kind, 'gone')
        self.assertEqual(result.extra['why'], 'app-exited')

    def test_a_still_screen_says_still(self):
        w = {'settled': True, 'changed': True, 'changes': 3, 'app_ms': 800, 'wall_ms': 800, 'animating': None}
        out, _ = self.run_cmd(self.args(or_after=5), w)
        self.assertEqual((out['ok'], out['still'], out['waited_ms']), (True, True, 800))
        self.assertIn('Screen is still', H.render(U.UI(json_out=False), 'wait-stable', out)[0])

    def test_the_timeout_failure_names_what_kept_moving_and_two_ways_on(self):
        f, seen = self.run_cmd(self.args(), self.MOVING, self.NODES)
        self.assertEqual(seen['limit'], 15)
        self.assertEqual(f.kind, 'timeout')
        self.assertIn('50 % of the screen keeps moving', f.message)
        self.assertIn('a loop', f.message)
        self.assertEqual(f.extra['moving_labels'], ['Play'])
        self.assertIn('--or-after 5', f.extra['next'])
        self.assertIn('--ignore 0,%d,' % F.STATUS_ROWS, f.extra['next'])

    def test_region_ignore_and_share_reach_the_watch(self):
        w = {'settled': True, 'changed': False, 'changes': 0, 'app_ms': 500, 'wall_ms': 500, 'animating': None}
        _, seen = self.run_cmd(self.args(ignore=[[0, 100, 402, 380]], allow_moving=30), w)
        self.assertEqual(seen['watch'], set(range(NT)) - F.tiles_in([0, 100, 402, 380]))
        self.assertAlmostEqual(seen['loop_share'], 0.3)
        _, seen = self.run_cmd(self.args(region=[[0, 700, 402, 174]]), w)
        self.assertEqual(seen['watch'], F.tiles_in([0, 700, 402, 174]))
        f, _ = self.run_cmd(self.args(region=[[0, 100, 402, 400]]), self.MOVING)
        self.assertIn('of the watched area keeps moving', f.message)
        f, _ = self.run_cmd(self.args(region=[[0, 700, 402, 100]], ignore=[[0, 600, 402, 300]]), w)
        self.assertEqual(f.kind, 'usage')

    def test_the_parser_and_the_mcp_tool(self):
        self.assertEqual(conditions._rect_arg('0,100,402,300'), [0, 100, 402, 300])
        with self.assertRaises(argparse.ArgumentTypeError):
            conditions._rect_arg('0,100,402')


if __name__ == '__main__':
    unittest.main()
