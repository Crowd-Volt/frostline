"""perf(ax): the default tree reads the visible part of a long list; `tap-label LABEL --scroll N` finds a label further down by scrolling,
and `ui-tree --all` (MCP ui_tree all) is the explicit way to read every element.
Run: python3 -m unittest canon/stack/tools/tests/test_ax_scroll_find.py"""
from _scratch import scratch_dir
import argparse
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-axscroll-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline as F   # noqa: E402

_kit = tempfile.TemporaryDirectory()
(Path(_kit.name) / 'stack').mkdir()
(Path(_kit.name) / 'stack/KIT-FILES.json').write_text(json.dumps({'release': 'canon4.37'}))
_saved = {k: os.environ.get(k) for k in ('FROSTLINE_HOME', 'FROSTLINE_STATE')}
os.environ['FROSTLINE_HOME'] = _kit.name
os.environ['FROSTLINE_STATE'] = _kit.name
_spec = importlib.util.spec_from_file_location('frostline_mcp_axscroll', HERE / 'frostline_mcp.py')
mcp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mcp)
for _k, _v in _saved.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v


def node(label, y=300):
    return {'i': 0, 'label': label, 'vis': True, 'c': [201, y], 'f': [0, y - 20, 402, 40], 'cls': 'UILabel'}


def ns(**kw):
    base = dict(label='Needle', contains=False, wait=0, drawn=False, scroll=3, scroll_dir='down', index=None)
    base.update(kw)
    return argparse.Namespace(**base)


class Content:
    """a scroll view on the display: its visible frame, the content offset along one axis, the offset range, the display direction `d`
    the offset grows along, and the label each position shows. A swipe moves the content with the finger, so the offset changes by
    minus the finger's travel along d (what a real scroll view does, in whichever interface orientation)."""

    def __init__(self, labels, d=(0, 1), frame=(0, 100, 402, 700), page=300, start=0.0, lo=0.0, hi=1000.0, moves=True, scrollers=True):
        self.labels, self.d, self.frame, self.page = labels, d, list(frame), page
        self.pos, self.lo, self.hi, self.moves, self.has_scrollers = start, lo, hi, moves, scrollers
        self.swipes = []

    def tree(self):
        label = self.labels(self.pos)
        tree = {'nodes': [node(label)] if label else []}
        if self.has_scrollers:
            tree['scrollers'] = [{'cls': 'UITableView', 'f': self.frame, 'axes': [
                {'a': 'y', 'pos': self.pos, 'min': self.lo, 'max': self.hi, 'd': list(self.d)}]}]
        return tree

    def swipe(self, x0, y0, x1, y1, ms, ease=None, kick=True):
        self.swipes.append((x0, y0, x1, y1))
        travel = (x1 - x0) * self.d[0] + (y1 - y0) * self.d[1]
        if self.moves:
            self.pos = min(max(self.pos - travel, self.lo), self.hi)
        return []


class ScrollFind(unittest.TestCase):
    def run_find(self, content, **kw):
        def fake_find(s, a):
            tree = content.tree()
            hits = [n for n in tree['nodes'] if n['label'] == a.label]
            return hits, tree['nodes'], tree

        with mock.patch.object(F, 'find_nodes_tree', fake_find), mock.patch.object(F, 'plan_swipe', content.swipe), \
                mock.patch.object(F, 'send_plan', lambda s, plan, **k: None), mock.patch.object(F, 'time') as clock:
            clock.sleep = lambda s: None
            return F.scroll_find({}, ns(**kw), content.tree())

    def test_stops_at_the_page_that_shows_the_label(self):
        c = Content(lambda p: 'Needle' if p >= 1000 * 0.5 else 'Item %d' % p, page=300)
        hits, nodes, rep = self.run_find(c, scroll=10)
        self.assertEqual([n['label'] for n in hits], ['Needle'])
        self.assertEqual((rep['stopped'], rep['pages']), ('found', len(c.swipes)))

    def test_repeated_labels_on_different_pages_do_not_end_the_search(self):
        # review P2: two pages of different rows with the same label ("Same") ended the search; the offset moved, so it goes on
        c = Content(lambda p: 'Needle' if p >= 900 else 'Same', hi=1000.0)
        hits, nodes, rep = self.run_find(c, scroll=5)
        self.assertTrue(hits, rep)
        self.assertEqual(rep['stopped'], 'found')
        self.assertGreater(rep['pages'], 2)

    def test_the_end_of_the_content_stops_it_by_offset_progress(self):
        c = Content(lambda p: 'Same', hi=500.0)
        hits, nodes, rep = self.run_find(c, scroll=50)
        self.assertEqual(hits, [])
        self.assertEqual(rep['stopped'], 'end')
        self.assertEqual(rep['offset'], 500.0)
        self.assertLessEqual(rep['pages'], 3)

    def test_a_page_that_does_not_move_the_content_stops_it(self):
        c = Content(lambda p: 'Same', moves=False)
        hits, nodes, rep = self.run_find(c, scroll=8)
        self.assertEqual((hits, rep['stopped'], rep['pages']), ([], 'stuck', 1))

    def test_the_page_budget_is_the_users_and_bounded(self):
        c = Content(lambda p: 'Same', hi=1e9, page=300)
        hits, nodes, rep = self.run_find(c, scroll=3)
        self.assertEqual((rep['stopped'], rep['pages']), ('limit', 3))
        c = Content(lambda p: 'Same', hi=1e9)
        hits, nodes, rep = self.run_find(c, scroll=10 ** 6)
        self.assertEqual((rep['stopped'], rep['pages'], rep['requested']), ('limit', F.SCROLL_MAX_PAGES, 10 ** 6))

    def test_scroll_zero_never_swipes_and_negative_neither(self):
        for n in (0, -4):
            c = Content(lambda p: 'Same')
            hits, nodes, rep = self.run_find(c, scroll=n)
            self.assertEqual((hits, c.swipes, rep['pages']), ([], [], 0))

    def test_without_a_scroll_view_it_says_so_and_does_not_swipe(self):
        c = Content(lambda p: 'Same', scrollers=False)
        hits, nodes, rep = self.run_find(c, scroll=4)
        self.assertEqual((hits, c.swipes, rep['stopped']), ([], [], 'no-scroller'))

    def test_already_at_the_end_that_way_does_not_swipe(self):
        c = Content(lambda p: 'Same', start=1000.0, hi=1000.0)
        hits, nodes, rep = self.run_find(c, scroll=4)
        self.assertEqual((c.swipes, rep['stopped'], rep['offset']), ([], 'end', 1000.0))

    def test_every_display_direction_goes_the_way_the_offset_grows(self):
        # review P2: portrait, upside-down and both landscapes map the interface's vertical axis onto a different display axis, or reverse it
        for d in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            for direction, sign in (('down', 1), ('up', -1)):
                start = 0.0 if direction == 'down' else 1000.0
                c = Content(lambda p: 'Needle' if (p >= 600 if direction == 'down' else p <= 400) else 'Same', d=d, start=start,
                            frame=(0, 0, 402, 874) if d[1] else (0, 0, 402, 874), page=0)
                hits, nodes, rep = self.run_find(c, scroll=10, scroll_dir=direction)
                self.assertTrue(hits, (d, direction, rep))
                x0, y0, x1, y1 = c.swipes[0]
                moved = (x1 - x0) * d[0] + (y1 - y0) * d[1]      # the finger's travel along d
                self.assertLess(moved * sign, 0, (d, direction, c.swipes[0]))   # later content: against d; earlier: along it

    def test_the_drag_stays_inside_the_scroll_view_and_is_60_percent_of_it(self):
        c = Content(lambda p: 'Same', frame=(20, 300, 360, 200), hi=1e5)
        self.run_find(c, scroll=1)
        x0, y0, x1, y1 = c.swipes[0]
        for x, y in ((x0, y0), (x1, y1)):
            self.assertTrue(20 <= x <= 380 and 300 <= y <= 500, (x, y))
        self.assertAlmostEqual(abs(y1 - y0), 0.6 * 200, delta=1)

    def test_the_report_says_where_it_stopped(self):
        c = Content(lambda p: 'Same', hi=500.0)
        _, _, rep = self.run_find(c, scroll=50)
        for key in ('pages', 'stopped', 'offset', 'range', 'container', 'axis'):
            self.assertIn(key, rep)
        self.assertEqual(rep['range'], [0.0, 500.0])
        self.assertIn('stopped at the end of the content', F.scroll_note(rep))
        self.assertIn('offset 500', F.scroll_note(rep))


class Orientation(unittest.TestCase):
    def test_ui_tree_scrollers_turn_with_the_interface(self):
        sc = [{'f': [0, 0, 402, 874], 'axes': [{'a': 'y', 'pos': 0, 'min': 0, 'max': 9, 'd': [0, 1]}]}]
        self.assertEqual(F.scrollers_to_interface(1, sc), sc)
        landscape_right = F.scrollers_to_interface(3, sc)[0]
        self.assertEqual(landscape_right['f'], [0, 0, 874, 402])
        self.assertEqual(landscape_right['axes'][0]['d'], [1.0, 0.0])      # display y is interface x in LandscapeRight
        self.assertEqual(F.scrollers_to_interface(2, sc)[0]['axes'][0]['d'], [0.0, -1.0])
        self.assertEqual(sc[0]['axes'][0]['d'], [0, 1])                      # the observer's read is not changed


class Surface(unittest.TestCase):
    def test_the_cli_takes_scroll_for_tap_label_and_find(self):
        for verb in ('tap-label', 'find'):
            a = F.parser().parse_args([verb, 'X', '--scroll', '5', '--scroll-dir', 'up'])
            self.assertEqual((a.scroll, a.scroll_dir), (5, 'up'))
            self.assertEqual(F.parser().parse_args([verb, 'X']).scroll, 0)

    def test_ui_tree_all_stays_and_says_it_is_slow(self):
        a = F.parser().parse_args(['ui-tree', '--all'])
        self.assertTrue(a.all)
        self.assertFalse(F.parser().parse_args(['ui-tree']).all)
        sub = [x for x in F.parser()._subparsers._group_actions[0].choices['ui-tree']._actions if '--all' in x.option_strings][0]
        self.assertIn('long list', sub.help)
        self.assertIn('4000', sub.help)   # review #1193: an unbanded read, still bounded

    def test_mcp_tap_label_scroll_reaches_the_cli(self):
        argv = [str(x) for x in mcp.argv_for('tap_label', {'label': 'Needle', 'scroll': 8})]
        self.assertIn('--scroll=8', argv)
        self.assertNotIn('--scroll', [str(x) for x in mcp.argv_for('tap_label', {'label': 'Needle'})])

    def test_mcp_find_and_tap_label_both_advertise_scroll_and_direction(self):
        for name in ('find', 'tap_label'):
            props = [t for t in mcp.TOOLS if t[0] == name][0][2]['properties']
            self.assertIn('scroll', props)
            self.assertEqual(props['scroll_dir']['enum'], ['down', 'up'])
            argv = [str(x) for x in mcp.argv_for(name, {'label': 'X', 'scroll': 4, 'scroll_dir': 'up'})]
            self.assertIn('--scroll=4', argv)
            self.assertIn('--scroll-dir=up', argv)
        self.assertEqual(F.parser().parse_args(['find', 'X', '--scroll', '3', '--scroll-dir', 'up']).scroll_dir, 'up')

    def test_mcp_ui_tree_all_is_the_full_read(self):
        argv = [str(x) for x in mcp.argv_for('ui_tree', {'all': True})]
        self.assertIn('--all', argv)
        tool = [t for t in mcp.TOOLS if t[0] == 'ui_tree'][0]
        self.assertIn('long list', tool[2]['properties']['all']['description'])
        label = [t for t in mcp.TOOLS if t[0] == 'tap_label'][0]
        self.assertIn('scroll', label[2]['properties'])


if __name__ == '__main__':
    unittest.main()
