"""Directional membership contract from Maestro Filters.kt at 2150c310.

Synthetic frames only; this does not qualify native AX or selection ordering.
"""
import unittest
from test_flow_maestro import F, M


def node(i, ident, frame, label=''):
    x, y, w, h = frame
    return dict(i=i, id=ident, label=label, f=frame, c=[x+w/2, y+h/2], vis=True)


class RelativeSelectors(unittest.TestCase):
    def test_strict_origins_allow_overlap_in_all_directions(self):
        anchor = node(1, 'anchor', [100, 100, 100, 100])
        frames = {'below': [110, 110, 30, 30], 'above': [110, 90, 30, 30],
                  'leftOf': [90, 110, 30, 30], 'rightOf': [110, 110, 30, 30]}
        reverse = {'below': [100, 0, 10, 10], 'above': [100, 250, 10, 10],
                   'leftOf': [250, 100, 10, 10], 'rightOf': [0, 100, 10, 10]}
        for relation, frame in frames.items():
            with self.subTest(relation=relation):
                self.assertTrue(M.related(node(2, 'target', frame), anchor, relation))
                self.assertFalse(M.related(node(2, 'target', reverse[relation]), anchor, relation))
                # Strict comparison rejects equal origins, even zero-sized anchors.
                self.assertFalse(M.related(anchor, anchor, relation))
                self.assertFalse(M.related(node(2, 'target', [100, 100, 10, 10]),
                                           node(3, 'anchor', [100, 100, 0, 0]), relation))

    def test_id_and_two_relations_use_shared_anchor_universe(self):
        target = node(1, 'row', [16, 426, 311, 44])
        viewport = node(2, 'viewport', [0, 237, 402, 233])
        composer = node(3, 'composer', [0, 490, 402, 50], 'Message')
        selector = {'id': 'row', 'below': {'id': 'viewport'}, 'above': {'text': 'Message'}}
        self.assertEqual(F.flow_matches([target, viewport, composer], selector), [target])
        # Every relation must have a qualifying anchor, not just one relation.
        composer['f'][1] = 400
        self.assertEqual(F.flow_matches([target, viewport, composer], selector), [])
        self.assertEqual(F.flow_matches([target, viewport], selector), [])

    def test_any_directional_anchor_independent_of_preference_order(self):
        target = node(1, 'target', [100, 100, 20, 20])
        frames = {'below': ([0, 0, 10, 10], [0, 200, 10, 10]),
                  'above': ([0, 200, 10, 10], [0, 0, 10, 10]),
                  'leftOf': ([200, 0, 10, 10], [0, 0, 10, 10]),
                  'rightOf': ([0, 0, 10, 10], [200, 0, 10, 10])}
        for relation, (good, bad) in frames.items():
            for good_i, bad_i in ((2, 3), (3, 2)):
                with self.subTest(relation=relation, good_i=good_i):
                    yes, no = node(good_i, 'anchor', good), node(bad_i, 'anchor', bad)
                    selector = {'id': 'target', relation: {'id': 'anchor'}}
                    for nodes in ([target, yes, no], [no, yes, target]):
                        self.assertEqual(F.flow_matches(nodes, selector), [target])
                    self.assertEqual(F.flow_matches([target, no], selector), [])
                    self.assertEqual(F.flow_matches([target], selector), [])

    def test_attachment_label_matches_without_the_attachment(self):
        # lab 4 t85: the iOS label carries no U+FFFC (flows written on iOS match
        # "heading[\u00a0 ]?"), so a trailing inline icon no longer blocks the match.
        pattern = r'Example heading[\u00a0 ]?'
        for suffix in ('', ' ', '\u00a0', '\ufffc', '\u00a0\ufffc'):
            self.assertTrue(F._name_matches(pattern, 'Example heading'+suffix))
        for suffix in ('suffix', '\ufffcsuffix'):
            self.assertFalse(F._name_matches(pattern, 'Example heading'+suffix))

    def test_indexed_anchor_does_not_expand_to_all_matches(self):
        target = node(1, 'target', [100, 100, 20, 20])
        above = node(2, 'anchor', [0, 0, 10, 10])
        below = node(3, 'anchor', [0, 200, 10, 10])
        nodes = [below, target, above]
        for index in (0, '0'):
            self.assertEqual(F.flow_matches(nodes, {'id': 'target', 'below': {'id': 'anchor', 'index': index}}), [target])
        for index in (1, '1', -1, 2):
            self.assertEqual(F.flow_matches(nodes, {'id': 'target', 'below': {'id': 'anchor', 'index': index}}), [])
        for index in (True, 0.5, 'bad'):
            with self.assertRaisesRegex(F.StepFailed, 'whole number'):
                F.flow_matches(nodes, {'id': 'target', 'below': {'id': 'anchor', 'index': index}})
        # Ties on y are resolved by x, not input order.
        right = node(4, 'anchor', [200, 0, 10, 10])
        nodes = [right, target, above]
        self.assertEqual(F.flow_matches(nodes, {'id': 'target', 'rightOf': {'id': 'anchor', 'index': 0}}), [target])
        self.assertEqual(F.flow_matches(nodes, {'id': 'target', 'rightOf': {'id': 'anchor', 'index': 1}}), [])

    def test_child_containment_unchanged(self):
        anchor = node(1, 'parent', [0, 100, 400, 40])
        self.assertTrue(M.related(node(2, 'child', [10, 105, 50, 20]), anchor, 'childOf'))
        self.assertFalse(M.related(node(2, 'child', [10, 135, 50, 20]), anchor, 'childOf'))
        self.assertFalse(M.related(anchor, anchor, 'childOf'))


if __name__ == '__main__': unittest.main()
