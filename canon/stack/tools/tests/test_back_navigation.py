"""lab 4 t95: `frostline back` succeeds on a NAVIGATION change in the UI tree, never on pixels alone. The founder (team box, through
the frostline MCP) had `back` report success after a pixel change while the app had not navigated: a false pass. Now a screen
whose pixels changed but whose back controls, nav-bar title and labels did not is the distinct error not-navigated (exit 15).
Run: python3 -m unittest canon/stack/tools/tests/test_back_navigation.py"""
import argparse
import os
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-back-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
from _activity import Sequence  # noqa: E402

BACK = {'label': 'Back', 'vis': True, 'button': True, 'c': [30, 75], 'f': [10, 60, 40, 30]}
TITLE_GENERAL = {'label': 'General', 'vis': True, 'statictext': True, 'c': [201, 75], 'f': [160, 64, 82, 22]}
TITLE_ABOUT = dict(TITLE_GENERAL, label='About')
ROWS = [{'label': x, 'vis': True, 'button': True, 'c': [201, 200 + 44 * i], 'f': [16, 178 + 44 * i, 370, 44]}
        for i, x in enumerate(('About', 'Fonts', 'Keyboard', 'Language & Region', 'Dictionary'))]
# r7: `back` reads the activity record (prepared CA updates that damaged the screen), never pixels. A new state = one update.
FRAME_A, FRAME_B = 'A', 'B'
WHOLE_BODY = (0, 0, 402, 874)


def run_back(trees, frames, hit: Callable[[object, list, list], None] = lambda s, nodes, cands: None,
             sent: list | None = None) -> dict:
    trees = list(trees)
    state = {'t': trees[0]}
    screen = Sequence(frames, box=WHOLE_BODY)

    def get_tree(s):
        if trees:
            state['t'] = trees.pop(0)
        return {'nodes': state['t']}

    with mock.patch.object(F, 'live_session', lambda: {'id': 't'}), mock.patch.object(F, 'get_tree', get_tree), \
            mock.patch.object(F, 'screen_activity', screen.read), \
            mock.patch.object(F, 'frame_bytes', side_effect=AssertionError('back read pixels')), \
            mock.patch.object(F, 'send_plan', lambda s, p: (sent.append(p) if sent is not None else None, (1, {'status': 'done'}))[1]), \
            mock.patch.object(F, 'plan_tap', lambda x, y: (x, y)), mock.patch.object(F, 'BACK_FIRST_S', 0.3), \
            mock.patch.object(F, 'hit_annotate', hit), \
            mock.patch.object(F, 'fixture', lambda: None), mock.patch.object(F.time, 'sleep', lambda x: None):
        return F.cmd_back(argparse.Namespace())


class Back(unittest.TestCase):
    def test_pixels_without_navigation_is_not_a_pass(self):
        screen = [BACK, TITLE_ABOUT] + ROWS
        with self.assertRaises(F.Fail) as e:
            run_back([screen] * 400, [FRAME_A] + [FRAME_B] * 400)   # the whole body repainted (a highlight, an animation)
        self.assertEqual(e.exception.kind, 'not-navigated')
        self.assertTrue(e.exception.extra['screen_changed'])
        self.assertFalse(e.exception.extra['navigated'])
        self.assertEqual(F.EXIT['not-navigated'], 15)
        self.assertIn('not-navigated', F.NEXT_BY_KIND)

    def test_a_pop_that_removes_the_back_control_passes(self):
        inner, root = [BACK, TITLE_ABOUT] + ROWS, [TITLE_GENERAL] + ROWS
        r = run_back([inner, inner, root], [FRAME_A] * 400)   # pixels need not change at all
        self.assertTrue(r['ok'] and r['navigated'])
        self.assertEqual(r['changed_by'], 'navigation')

    def test_a_title_change_with_the_same_back_control_passes(self):
        level3, level2 = [BACK, TITLE_ABOUT] + ROWS, [BACK, TITLE_GENERAL] + ROWS
        r = run_back([level3, level3, level2], [FRAME_A, FRAME_B])
        self.assertEqual(r['changed_by'], 'navigation')

    def test_nothing_to_go_back_to_is_not_navigated(self):
        """DOGFOOD-3 F5: an app's only screen (no back control): one edge swipe, nothing changes -> not-navigated, exit 15"""
        root = [TITLE_GENERAL] + ROWS
        with mock.patch.object(F, 'plan_swipe', lambda *a, **k: b''), mock.patch.object(F, 'scene_orientation', lambda s: 1):
            with self.assertRaises(F.Fail) as e:
                run_back([root] * 400, [FRAME_A] * 400)
        self.assertEqual(e.exception.kind, 'not-navigated')
        self.assertEqual(e.exception.extra['how'], 'edge-swipe')
        self.assertFalse(e.exception.extra['screen_changed'])
        self.assertFalse(e.exception.extra['navigated'])
        self.assertIn('nothing to go back to', e.exception.message)

    def test_status_clock_reformat_is_not_a_back_step(self):
        clock = {'label': '9:13', 'vis': True, 'c': [73, 32], 'f': [50, 22, 46, 21]}
        battery = {'label': 'Battery, 85%', 'vis': True, 'c': [350, 32], 'f': [330, 22, 40, 21]}   # a clock is the status bar's with one beside it
        hello = [dict(TITLE_GENERAL, label='Hello from Linux (SwiftUI)', c=[201, 330]),
                 dict(ROWS[0], label='Tapped 0×', c=[201, 390])]
        localized_clock = dict(clock, label='9:13\u202fPM')
        with mock.patch.object(F, 'plan_swipe', lambda *a, **k: b''), mock.patch.object(F, 'scene_orientation', lambda s: 1):
            with self.assertRaises(F.Fail) as result:
                run_back([[clock, battery] + hello, [localized_clock, battery] + hello], [FRAME_A])
        self.assertEqual(result.exception.kind, 'not-navigated')
        self.assertFalse(result.exception.extra['navigated'])

    def test_nothing_changed_is_a_timeout(self):
        screen = [BACK, TITLE_ABOUT] + ROWS
        with self.assertRaises(F.Fail) as e:
            run_back([screen] * 400, [FRAME_A] * 400)
        self.assertEqual(e.exception.kind, 'timeout')
        self.assertFalse(e.exception.extra['screen_changed'])
        self.assertIn("after one back step (a tap on 'Back', then one on the status bar); the back input had been sent",
                      e.exception.message)


# team box 12-08: a stack screen's "Go back" stays in the tree under a full-screen sheet; a tap there reaches the sheet.
SHEET = {'i': 9, 'label': 'checkout-sheet-surface', 'cls': 'RCTViewComponentView', 'vis': True, 'c': [201, 437], 'f': [0, 0, 402, 874]}


def under_sheet(*covered: str) -> Callable[[object, list, list], None]:
    def hit(s: object, nodes: list, cands: list) -> None:
        for n in cands:
            n.update(hit=False, hit_by=9) if n['label'] in covered else n.update(hit=True)
    return hit


class Covered(unittest.TestCase):
    """The flow's back step behaves as `key back` (Go): a covered back control is never tapped, and with every one covered
    nothing is sent."""

    def test_a_back_control_under_a_sheet_sends_nothing_and_names_the_sheet(self) -> None:
        sent = []
        with self.assertRaises(F.Fail) as e:
            run_back([[dict(BACK), TITLE_ABOUT, SHEET]], [FRAME_A], hit=under_sheet('Back'), sent=sent)
        self.assertEqual((e.exception.kind, sent), ('occluded', []))
        self.assertEqual(e.exception.message, "the back control 'Back' is covered by RCTViewComponentView "
                         "'checkout-sheet-surface', so a tap there would not reach it; nothing was sent")
        self.assertEqual(e.exception.extra['navigation_inputs'], 0)
        self.assertEqual(e.exception.extra['covered_by'][0]['label'], 'checkout-sheet-surface')

    def test_a_covered_back_control_gives_way_to_one_a_touch_reaches(self) -> None:
        sent, own = [], {'label': 'Go back', 'vis': True, 'button': True, 'c': [60, 500], 'f': [40, 490, 40, 20]}
        before = [dict(BACK), TITLE_ABOUT, SHEET, own]
        out = run_back([before, [TITLE_GENERAL] + ROWS], [FRAME_A, FRAME_B], hit=under_sheet('Back'), sent=sent)
        self.assertEqual((out['tap'], sent[0]), ([60, 500], (60, 500)))


class NavChanged(unittest.TestCase):
    def test_a_scroll_is_not_navigation(self):
        with mock.patch.object(F, 'fixture', lambda: None):
            before = [BACK, TITLE_ABOUT] + ROWS
            after = [BACK, TITLE_ABOUT] + [dict(r, c=[r['c'][0], r['c'][1] - 120], f=[16, r['f'][1] - 120, 370, 44]) for r in ROWS]
            self.assertIsNone(F.nav_changed(before, after))

    def test_new_labels_are_navigation(self):
        with mock.patch.object(F, 'fixture', lambda: None):
            other = [{'label': x, 'vis': True, 'c': [201, 300], 'f': [0, 290, 402, 20]} for x in ('Wi-Fi', 'Bluetooth', 'Cellular', 'Battery')]
            self.assertEqual(F.nav_changed(ROWS, other), 'labels')


if __name__ == '__main__':
    unittest.main()
