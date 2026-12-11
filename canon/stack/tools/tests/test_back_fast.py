"""flow-speed r2: `back` watches the screen and reads the tree as soon as the screen changed (not tree + 0.2 s sleeps), and ends
on BACK_QUIET_S without a change once the tree shows the navigation. Success still needs the tree's navigation evidence.
active-density r7: the screen signal is the activity record (prepared CA updates that damaged the screen), never pixels."""
import argparse
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-back-fast-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
from _activity import record  # noqa: E402
from test_back_navigation import BACK, ROWS, TITLE_ABOUT, TITLE_GENERAL  # noqa: E402

ABOUT = [BACK, TITLE_ABOUT] + ROWS
GENERAL = [dict(BACK, label='Settings'), TITLE_GENERAL] + ROWS[1:]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def time(self):
        return self.t

    def sleep(self, d):
        self.t += d


def run(frames_at, tree_at):
    """frames_at(dt) -> frame index, tree_at(dt) -> nodes: what the device shows dt seconds after the tap"""
    c = Clock()
    t_tap = []

    def get_tree(s):
        dt = c.t - t_tap[0] if t_tap else -1
        c.t += 0.25   # a tree read costs about 0.25 s on device (MEASURED r1)
        return {'nodes': tree_at(dt) if t_tap else ABOUT}

    screen = {'index': 0, 'count': 1}

    def screen_activity(s):
        c.t += 0.003
        index = frames_at(c.t - t_tap[0]) if t_tap else 0
        if index is None:
            return None
        if index != screen['index']:   # a new screen state: one more prepared CA update over the content
            screen.update(index=index, count=screen['count'] + 1)
        return record(screen['count'], 0, (0, 0, 402, 874))

    def send_plan(s, p):
        t_tap.append(c.t)
        return 1, {'status': 'done'}
    with mock.patch.object(F, 'live_session', lambda: {'id': 't'}), mock.patch.object(F, 'get_tree', get_tree), \
            mock.patch.object(F, 'screen_activity', screen_activity), mock.patch.object(F, 'send_plan', send_plan), \
            mock.patch.object(F, 'frame_bytes', side_effect=AssertionError('back read pixels')), \
            mock.patch.object(F, 'plan_tap', lambda x, y: b''), mock.patch.object(F, 'fixture', lambda: None), \
            mock.patch.object(F.time, 'time', c.time), mock.patch.object(F.time, 'sleep', c.sleep), \
            mock.patch.object(F, 'hit_annotate', lambda s, nodes, cands: None):
        return F.cmd_back(argparse.Namespace())


def pop(dt):   # highlight at +0.03, animation +0.05..+0.40 (a new frame every 16 ms), then the destination
    return 0 if dt < 0.03 else 1 if dt < 0.05 else 100 + int(dt / 0.016) if dt < 0.40 else 2


class Fast(unittest.TestCase):
    def test_a_step_that_changes_nothing_fails_after_two_windows(self) -> None:
        # team box 12-08: the flow's back waited 3 s, nudged, then 15 s more; now one more window, as `key back` (Go)
        with self.assertRaises(F.Fail) as e:
            run(lambda dt: 0, lambda dt: ABOUT)
        self.assertEqual(e.exception.kind, 'timeout')
        self.assertLess(e.exception.extra['back_s'], 2 * F.BACK_FIRST_S + 1.0)

    def test_pop_is_faster_and_still_navigated(self):
        tree = lambda dt: GENERAL if dt >= 0.2 else ABOUT
        new = run(pop, tree)   # the old 0.2 s loop (FROSTLINE_BACK_FAST=0) expired in 4.37.17
        self.assertTrue(new['navigated'])
        self.assertGreaterEqual(new['settled_s'], 0.40 + F.BACK_QUIET_S)   # never before the animation ended + quiet

    def test_ends_only_after_the_animation_and_quiet(self):
        slow = lambda dt: 0 if dt < 0.05 else 100 + int(dt / 0.016) if dt < 1.2 else 2
        r = run(slow, lambda dt: GENERAL if dt >= 0.1 else ABOUT)
        self.assertGreaterEqual(r['settled_s'], 1.2 + F.BACK_QUIET_S)

    def test_tree_change_without_a_screen_change_is_found(self):
        r = run(lambda dt: 0, lambda dt: GENERAL if dt >= 0.2 else ABOUT)
        self.assertTrue(r['navigated'])
        self.assertLess(r['back_s'], 1.2)

    def test_mid_transition_pause_does_not_end_settle(self):
        def repaint(dt):
            return 0 if dt < 0.52 else 1 if dt < 0.65 else 2 if dt < 0.95 else 3

        result = run(repaint, lambda dt: GENERAL if dt >= 0.2 else ABOUT)
        self.assertGreaterEqual(result['settled_s'], 1.35)

    def test_missing_records_do_not_count_as_quiet(self):
        result = run(lambda dt: None if 0.4 <= dt < 1.1 else 0, lambda dt: GENERAL)
        self.assertGreaterEqual(result['settled_s'], 1.5)

    def test_late_tree_change_is_checked_before_nudging(self):
        result = run(lambda dt: 0, lambda dt: GENERAL if dt >= 2.65 else ABOUT)
        self.assertTrue(result['navigated'])
        self.assertNotIn('+nudge', result['how'])

    def test_late_tree_change_is_checked_after_nudging(self):
        tree = lambda dt: GENERAL if dt >= 5.8 else ABOUT  # late in the window after the nudge
        result = run(lambda dt: 0, tree)
        self.assertTrue(result['navigated'])
        self.assertIn('+nudge', result['how'])
        self.assertEqual(result['navigation_inputs'], 1)

    def test_screen_change_alone_still_fails(self):
        with self.assertRaises(F.Fail) as e:
            with mock.patch.object(F, 'BACK_FIRST_S', 0.5):
                run(lambda dt: 0 if dt < 0.05 else 200, lambda dt: ABOUT)
        self.assertEqual(e.exception.kind, 'not-navigated')


if __name__ == '__main__':
    unittest.main()
