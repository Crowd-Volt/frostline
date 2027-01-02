"""lab 4 t127: what a Maestro flow may count as visible under a presented sheet (on by default; FROSTLINE_FLOW_AX_TREE=0 turns it off), on trees
captured from DemoApp's sale sheet (no device)."""
import os
import sys
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-axtree-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402


def node(i, p, cls, f, label=None, hit=None, button=False, vis=True):
    n = {'i': i, 'p': p, 'cls': cls, 'f': list(f), 'c': [f[0] + f[2] / 2, f[1] + f[3] / 2], 'vis': vis}
    if label:
        n['label'] = label
    if hit is not None:
        n['hit'] = hit
    if button:
        n['button'] = True
    return n


SCREEN = (0, 0, 402, 874)
ROW = (16, 278, 370, 82)
TITLE = (101, 287, 199, 24)
SHEET_TITLE = (131, 171, 352, 30)


def full_tree(dimmed=True, page_hit=False):
    """a window with the page's container, then (when presented) a sheet's UITransitionView with a UIDimmingView"""
    nodes = [node(0, -1, 'UIWindow', SCREEN), node(1, 0, 'UITransitionView', SCREEN, hit=page_hit),
             node(2, 1, 'RCTViewComponentView', ROW, 'Night Session', hit=page_hit, button=True),
             node(3, 2, 'RCTParagraphComponentView', TITLE, 'Night Session', hit=page_hit)]
    if dimmed is not None:
        nodes += [node(4, 0, 'UITransitionView', SCREEN, hit=True)]
        if dimmed:
            nodes += [node(5, 4, 'UIDimmingView', SCREEN, hit=False)]
        nodes += [node(6, 4, 'UIDropShadowView', (0, 62, 402, 812), hit=True),
                  node(7, 6, 'RCTViewComponentView', (16, 134, 370, 125), 'View Night Session', hit=True, button=True),
                  node(8, 7, 'RCTParagraphComponentView', SHEET_TITLE, 'Night Session', hit=True)]
    return nodes


def default_tree():
    """the default read: named nodes only, its own numbering, p = nearest named ancestor"""
    return [node(0, -1, 'RCTViewComponentView', ROW, 'Night Session', button=True),
            node(1, 0, 'RCTParagraphComponentView', TITLE, 'Night Session'),
            node(2, -1, 'RCTViewComponentView', (16, 134, 370, 125), 'View Night Session', button=True),
            node(3, 2, 'RCTParagraphComponentView', SHEET_TITLE, 'Night Session')]


class ModalCover(unittest.TestCase):
    def test_a_dimmed_sheet_covers_the_page_it_blocks(self):
        covered = F._covered_ids(full_tree())
        self.assertEqual(covered, {2, 3})   # the row and its title, by node: not the sheet's own nodes
        self.assertTrue({7, 8}.isdisjoint(covered))

    def test_an_undimmed_presentation_covers_nothing(self):
        self.assertEqual(F._covered_ids(full_tree(dimmed=False)), set())

    def test_a_page_that_stays_hittable_is_not_covered(self):
        self.assertEqual(F._covered_ids(full_tree(page_hit=True)), set())

    def test_no_presentation_covers_nothing(self):
        self.assertEqual(F._covered_ids(full_tree(dimmed=None)), set())


def annotate_sheet(s, ns, cands):
    """the observer's hitnodes on the default tree: the sheet's own nodes are hittable, the page's are not"""
    for c in cands:
        c['hit'] = c['i'] in (2, 3)


def snapshot(nodes):
    return lambda s, all_nodes=False, extra='', forget=False: {'nodes': nodes}


class FlowVisible(unittest.TestCase):
    sel = {'text': 'Night.*Session'}

    def run_check(self, on, full=None, sel=None, nodes=None, annotate=annotate_sheet):
        nodes = nodes if nodes is not None else default_tree()
        with mock.patch.dict(os.environ, {'FROSTLINE_FLOW_AX_TREE': '1' if on else '0'}), \
                mock.patch.object(F, 'hit_annotate', annotate), \
                mock.patch.object(F, 'get_tree', snapshot(full or full_tree())):
            return F.flow_visible_hits({}, nodes, sel or self.sel)[0]

    def test_turned_off_keeps_every_match(self):
        self.assertEqual(sorted(h['i'] for h in self.run_check(False)), [0, 1, 3])

    def test_on_drops_the_covered_row_and_the_text_grouped_into_a_labelled_button(self):
        # the sheet's title repeats the row's text but is grouped into the sheet's labelled button; the row sits under the sheet
        self.assertEqual(self.run_check(True), [])

    def test_without_a_sheet_the_row_stays_visible(self):
        self.assertEqual(sorted(h['i'] for h in self.run_check(True, full=full_tree(dimmed=None))), [0, 1, 3])

    def test_a_failed_extra_read_keeps_the_answer(self):
        def boom(*a, **k):
            raise RuntimeError('observer gone')
        nodes = default_tree()
        with mock.patch.dict(os.environ, {'FROSTLINE_FLOW_AX_TREE': '1'}), \
                mock.patch.object(F, 'hit_annotate', lambda s, ns, cands: [c.update(hit=False) for c in cands]), \
                mock.patch.object(F, 'get_tree', boom):
            got, back = F.flow_visible_hits({}, nodes, self.sel)
        self.assertTrue(got)
        self.assertIs(back, nodes)

    def test_an_independent_child_of_a_labelled_container_stays_visible(self) -> None:
        # a sheet over a page: in the sheet, a card button labelled "Order 17" holds its title and a separate "Delete" label that its label
        # does not contain. Apple lists the card and its separate children; only text folded INTO the label is grouped away.
        card = (16, 100, 370, 80)
        title, delete = (24, 108, 100, 20), (300, 140, 60, 20)
        tree = [node(0, -1, 'UIWindow', SCREEN), node(1, 0, 'UITransitionView', SCREEN, hit=False),
                node(2, 1, 'RCTParagraphComponentView', title, 'Order 17', hit=False),
                node(3, 1, 'RCTParagraphComponentView', delete, 'Delete', hit=False),
                node(4, 0, 'UITransitionView', SCREEN, hit=True), node(5, 4, 'UIDimmingView', SCREEN, hit=False),
                node(6, 4, 'RCTViewComponentView', card, 'Order 17', hit=True, button=True),
                node(7, 6, 'RCTParagraphComponentView', title, 'Order 17', hit=True),
                node(8, 6, 'RCTParagraphComponentView', delete, 'Delete', hit=True)]

        def check(text: str) -> list[int]:
            nodes = [dict(n) for n in tree]
            for n in nodes:
                n.pop('hit', None)
            seen = self.run_check(True, full=tree, sel={'text': text}, nodes=nodes,
                                  annotate=lambda s, ns, cands: [c.update(hit=c['i'] >= 6) for c in cands])
            return [h['i'] for h in seen]
        self.assertEqual(check('Delete'), [8])
        self.assertEqual(check('Order 17'), [6])   # the title folds into the card
        tree[8].update(button=True)   # a button or a field inside the card is its own element
        self.assertEqual(check('Delete'), [8])

    def test_a_covered_candidate_past_the_first_sixteen_is_removed_and_an_index_sees_what_is_visible(self):
        # 18 labelled page rows the sheet covers, then the sheet's own row. The old check looked at the first 16 only.
        rows = [node(2 + k, 1, 'RCTViewComponentView', (16, 10 + 30 * k, 370, 24), 'Item %d' % k, hit=False, button=True) for k in range(18)]
        sheet_row = node(50, 40, 'RCTViewComponentView', (16, 600, 370, 24), 'Item 99', hit=True, button=True)
        full = [node(0, -1, 'UIWindow', SCREEN), node(1, 0, 'UITransitionView', SCREEN, hit=False), *rows,
                node(40, 0, 'UITransitionView', SCREEN, hit=True), node(41, 40, 'UIDimmingView', SCREEN, hit=False), sheet_row]
        default = [dict(r) for r in rows] + [dict(sheet_row)]
        for n in default:
            n.pop('hit', None)
        calls = []

        def annotate(s, ns, cands):
            calls.append(len(cands))
            for c in cands:
                c['hit'] = c['i'] != 50
        sel = {'text': 'Item.*', 'index': 0}
        got = self.run_check(True, full=full, sel=sel, nodes=default, annotate=annotate)
        self.assertEqual([h['i'] for h in got], [50])   # index 0 is the row that is visible, not the first of the covered ones
        self.assertEqual(sum(calls), 19)   # every candidate was checked

    def test_two_elements_at_one_place_and_name_are_told_apart_by_node_not_by_frame(self):
        # during a sheet transition a page element X (covered) and a second element Y (in the sheet's layer, still settling) sit at one
        # frame with one name, and both read "not hittable" for a moment. Only X is covered.
        frame = (16, 300, 370, 40)
        full = [node(0, -1, 'UIWindow', SCREEN), node(1, 0, 'UITransitionView', SCREEN, hit=False),
                node(2, 1, 'RCTParagraphComponentView', frame, 'Night Session', hit=False),
                node(3, 0, 'UITransitionView', SCREEN, hit=True), node(4, 3, 'UIDimmingView', SCREEN, hit=False),
                node(5, 3, 'RCTParagraphComponentView', frame, 'Night Session', hit=False)]
        default = [node(0, -1, 'RCTParagraphComponentView', frame, 'Night Session'), node(1, -1, 'RCTParagraphComponentView', frame, 'Night Session')]

        def annotate(s, ns, cands):
            for c in cands:
                c['hit'] = False
        got = self.run_check(True, full=full, sel={'text': 'Night Session'}, nodes=default, annotate=annotate)
        self.assertEqual([h['i'] for h in got], [5])



class NoModal(unittest.TestCase):
    """REVIEW-1658: without a dimmed modal the default changes nothing, also for text that a labelled button's label repeats."""
    CARD = (16, 100, 370, 120)

    def tree(self) -> list[dict]:
        # the Earnings card of lab 4 t127's captured screen: one composite button label over its separate texts
        return [node(0, -1, 'RCTViewComponentView', self.CARD, 'Earnings, Total earnings $89.00', button=True),
                node(1, 0, 'RCTParagraphComponentView', (24, 110, 120, 20), 'Total earnings'),
                node(2, 0, 'RCTParagraphComponentView', (24, 140, 80, 30), '$89.00')]

    def check(self, text: str, hit: bool, full: Callable[..., dict]) -> list[int]:
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(F, 'hit_annotate', lambda s, ns, cands: [c.update(hit=hit) for c in cands]), \
                mock.patch.object(F, 'get_tree', full):
            return [h['i'] for h in F.flow_visible_hits({}, self.tree(), {'text': text})[0]]

    def test_hittable_text_inside_a_labelled_button_stays_visible_without_an_extra_read(self) -> None:
        def unwanted(*a: object, **k: object) -> dict:
            raise AssertionError('no full tree read when every match is hittable')
        for text, i in (('Total earnings', 1), ('\\$89\\.00', 2)):
            self.assertEqual(self.check(text, True, unwanted), [i], text)

    def test_a_not_hittable_match_without_a_modal_stays_visible(self) -> None:
        window = node(10, -1, 'UIWindow', SCREEN)
        full = [window] + [dict(n, hit=False, p=10 if n['p'] < 0 else n['p']) for n in self.tree()]
        for text, i in (('Total earnings', 1), ('\\$89\\.00', 2)):
            self.assertEqual(self.check(text, False, snapshot(full)), [i], text)


class Default(unittest.TestCase):
    def test_on_unless_turned_off(self) -> None:
        for env, on in (({}, True), ({'FROSTLINE_FLOW_AX_TREE': '1'}, True), ({'FROSTLINE_FLOW_AX_TREE': '0'}, False)):
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertIs(F.flow_ax_tree_on(), on, env)


if __name__ == '__main__':
    unittest.main()
