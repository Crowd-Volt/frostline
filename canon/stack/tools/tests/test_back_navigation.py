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
        return state['t'] if isinstance(state['t'], dict) else {'nodes': state['t']}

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

    def test_a_part_that_was_not_read_is_no_other_screen(self) -> None:
        ran_out = {'ax_budget_hit': True}
        slow = {'ax_skipped': 1, 'ax_slow': ['Shop.Map']}
        about, general = [BACK, TITLE_ABOUT] + ROWS, [TITLE_GENERAL] + ROWS
        for name, before, after in (
            ('the second look ended sooner', {'nodes': about, **ran_out}, {'nodes': about[:2], **ran_out}),
            ('the second look ended before the title', {'nodes': about, **ran_out}, {'nodes': about[:1], **ran_out}),
            ('the first look ended sooner', {'nodes': about[:1], **ran_out}, {'nodes': about}),
            ('without its slow part', {'nodes': about}, {'nodes': about[2:], **slow}),
        ):
            with self.subTest(name), self.assertRaises(F.Fail) as e:
                run_back([before] + [after] * 400, [FRAME_A] * 400)
            self.assertEqual(e.exception.kind, 'timeout')
            self.assertIn('cannot say whether the app went back: part of the app was not read', e.exception.message)
            self.assertIsNone(e.exception.extra['navigated'])
        for name, before, after in (
            ('one title went and another came', {'nodes': about, **ran_out}, {'nodes': general, **ran_out}),
            ('a new title, all read before', {'nodes': about}, {'nodes': general, **slow}),
            ('the back control went, all read now', {'nodes': about, **slow}, {'nodes': general}),
        ):
            with self.subTest(name):
                self.assertTrue(run_back([before, after], [FRAME_A] * 400)['navigated'])

    def test_pages_with_nothing_to_read_are_not_judged(self) -> None:
        """An app whose pages have no text went back, and the answer said that its title and labels were the same. A screen that is empty because
        it was cut is not blank: what was not read comes first."""
        clock = {'label': '9:41', 'vis': True, 'c': [73, 32], 'f': [50, 22, 46, 21]}
        battery = {'label': 'Battery, 85%', 'vis': True, 'c': [350, 32], 'f': [330, 22, 40, 21]}
        blank, cut = [clock, battery, {'vis': True, 'c': [201, 437], 'f': [0, 0, 402, 874], 'cls': 'UIView'}], {'ax_budget_hit': True}
        empty, unread, general = 'it had no title, label or list to read', 'part of the app was not read', [TITLE_GENERAL] + ROWS
        moved = [FRAME_A] * 2 + [FRAME_B] * 400   # still while `back` waits for quiet and counts, changed after its swipe
        with mock.patch.object(F, 'plan_swipe', lambda *a, **k: b''), mock.patch.object(F, 'scene_orientation', lambda s: 1), \
                mock.patch.object(F, 'BACK_QUIET_S', 0.0):
            for name, before, after, says in (
                ('whole', {'nodes': blank}, {'nodes': blank}, empty),
                ('the first look was cut', {'nodes': blank, **cut}, {'nodes': blank}, unread),
                ('the last look was cut', {'nodes': blank}, {'nodes': blank, **cut}, unread),
                ('both were cut', {'nodes': blank, **cut}, {'nodes': blank, **cut}, unread),
            ):
                with self.subTest(name), self.assertRaises(F.Fail) as e:
                    run_back([before] * 2 + [after] * 400, moved)
                self.assertEqual(e.exception.kind, 'timeout')
                self.assertIn('cannot say whether the app went back: ', e.exception.message)
                self.assertIn(says, e.exception.message)
                self.assertIsNone(e.exception.extra['navigated'])
                self.assertEqual('truncated' in e.exception.extra, says is unread)
            with self.assertRaises(F.Fail) as e:   # nothing moved: there is nothing to go back to
                run_back([blank] * 400, [FRAME_A] * 400)
            self.assertEqual(e.exception.kind, 'not-navigated')
            self.assertFalse(e.exception.extra['navigated'])
            self.assertTrue(run_back([blank] * 2 + [general] * 400, moved)['navigated'])

    def test_two_looks_that_lack_different_parts_prove_nothing(self) -> None:
        about, general = [BACK, TITLE_ABOUT] + ROWS, [TITLE_GENERAL] + ROWS
        one, other = {'ax_skipped': 1, 'ax_slow': ['Shop.Map']}, {'ax_skipped': 1, 'ax_slow': ['Shop.List']}
        self.assertEqual(F.nav_proven({'nodes': about, **one}, {'nodes': general, **one}), 'navigation')
        for lacks in (other, {'ax_skipped': 1}, {'ax_budget_hit': True}, {'hosted_unread': 'part of the app was not read: x'}, {'truncated': True}):
            self.assertIsNone(F.nav_proven({'nodes': about, **one}, {'nodes': general, **lacks}), lacks)
        unnamed = {'ax_skipped': 1}   # two parts without a name may be two different ones
        self.assertIsNone(F.nav_proven({'nodes': about, **unnamed}, {'nodes': general, **unnamed}))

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


class MidPush(unittest.TestCase):
    """density-6 (12-14, lab 8 under render load): `back` right after a tap that pushes a screen read the push mid-slide. The
    new screen's back control was off screen (an edge swipe went out; the push arriving read as navigation, a false pass) or
    under the screen it replaces (refused as covered). With no back control a touch reaches, back reads again once quiet."""

    def test_a_back_read_before_the_push_arrived_reads_it_again(self) -> None:
        root, pushed, sent = [TITLE_GENERAL] + ROWS, [dict(BACK), TITLE_ABOUT] + ROWS, []
        with mock.patch.object(F, 'plan_swipe', lambda *a, **k: 'swipe'), mock.patch.object(F, 'scene_orientation', lambda s: 1):
            out = run_back([root, pushed, root], [FRAME_A, FRAME_B], sent=sent)
        self.assertEqual(sent, [(30, 75)])
        self.assertNotEqual(out['how'], 'edge-swipe')

    def test_a_cover_seen_mid_slide_is_judged_again(self) -> None:
        asks, sent = [], []

        def sliding(s: object, nodes: list, cands: list) -> None:
            asks.append(1)
            for n in cands:
                n.update(hit=False, hit_by=9) if len(asks) == 1 else n.update(hit=True)
        pushed = [dict(BACK), TITLE_ABOUT, SHEET]
        out = run_back([pushed, [dict(BACK), TITLE_ABOUT] + ROWS, [TITLE_GENERAL] + ROWS], [FRAME_A, FRAME_B], hit=sliding, sent=sent)
        self.assertEqual((out['tap'], sent, len(asks)), ([30, 75], [(30, 75)], 2))


def push_pop(depth: int, scroll: float = 0, receipt: str = '') -> list:
    """ParityLab's push-pop screen at DEPTH (Wave2Nav.swift): a UINavigationController with large titles under the app's own
    Home/Reset header, so its bar and back control sit below the title zone. UIKit names the bar after its top item's title.
    Its labels are those of the failed step (4.38.37): only the titles, the table's id and the receipt differ between depths."""

    def node(
        label: str, x: float, y: float, w: float = 40, h: float = 20, **k: object
    ) -> dict:
        return {
            "label": label,
            "vis": True,
            "c": [x, y],
            "f": [x - w / 2, y - h / 2, w, h],
            **k,
        }

    rows = [
        node(
            "Push Deeper",
            201,
            270 - scroll,
            402,
            44,
            id="parity.push.deeper",
            button=True,
        )
    ] + [
        node(
            f"Filler row {i}",
            201,
            270 + 44 * i - scroll,
            402,
            44,
            id=f"parity.push.row.{i}",
            button=True,
        )
        for i in range(1, 11)
    ]
    return [
        node("9:41", 73, 32, cls="_UIStatusBarStringView"),
        node("", 308, 31, cls="_UIStatusBarWifiSignalView", id="3 of 3 Wi-Fi bars"),
        node("Home", 40, 84, id="parity.nav.home", button=True),
        node("Reset", 110, 84, id="parity.nav.reset", button=True),
        node("route=push-pop#3", 320, 84, id="parity.route.current"),
        node("", 201, 160, 402, 96, cls="UINavigationBar", id=f"Depth {depth}"),
        node(
            "Back",
            38,
            140,
            44,
            44,
            cls="UIAccessibilityBackButtonElement",
            id="BackButton",
            button=True,
        ),
        node(f"Depth {depth - 1}", 90, 140, cls="UILabel"),
        node("Root", 370, 140, id="parity.push.to_root", button=True),
        node(f"Depth {depth}", 100, 190, 180, 40, cls="UILabel"),
        node(
            "", 201, 494, 402, 560, cls="UITableView", id=f"parity.push.table.{depth}"
        ),
        *rows,
        node(
            receipt or f'{{"depth":{depth + 1},"pops":0,"pushes":2}}',
            201,
            820,
            390,
            40,
            id="parity.push.receipt",
        ),
    ]


class PushPop(unittest.TestCase):
    """4.38.37 lab: ParityLab push-pop at Depth 2, `back` popped to Depth 1 (receipt pops=1), and the step failed not-navigated:
    the bar sits below the title zone and the labels of two depths overlap ("Depth 1" is the back title, then the title)."""

    def test_a_pop_between_depths_is_navigation(self) -> None:
        after = push_pop(1, receipt='{"depth":2,"pops":1,"pushes":2}')
        self.assertEqual(F.nav_changed(push_pop(2), after), "navigation")
        r = run_back([push_pop(2), push_pop(2), after], [FRAME_A, FRAME_B])
        self.assertEqual((r["ok"], r["changed_by"]), (True, "navigation"))

    def test_the_bar_title_or_the_list_alone_is_navigation(self) -> None:
        for kind, rename in (
            ("UINavigationBar", "Depth 9"),
            ("UITableView", "parity.push.table.9"),
        ):
            after = [
                dict(n, id=rename) if n.get("cls") == kind else n for n in push_pop(2)
            ]
            self.assertEqual(F.nav_changed(push_pop(2), after), "navigation", kind)

    def test_a_back_that_did_nothing_or_only_scrolled_still_fails(self) -> None:
        carousel = {
            "vis": True,
            "id": "promo",
            "cls": "UICollectionView",
            "c": [201, 700],
            "f": [0, 650, 402, 100],
        }
        scrolled = push_pop(
            2, scroll=120, receipt='{"depth":3,"pops":0,"pushes":2,"scroll_y":120}'
        ) + [carousel]
        scrolled = [
            dict(n, id=None) if n.get("cls") == "UINavigationBar" else n
            for n in scrolled
        ]  # a bar that hid
        for after in (push_pop(2), scrolled):
            self.assertIsNone(F.nav_changed(push_pop(2), after))
            with self.assertRaises(F.Fail) as e:
                run_back([push_pop(2)] + [after] * 400, [FRAME_A] + [FRAME_B] * 400)
            self.assertEqual(e.exception.kind, "not-navigated")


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
