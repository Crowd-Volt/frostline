"""lab 4 t88: `enabled: true` and a button's own text label (React Native exposes it as a separate element)."""
import unittest
from unittest.mock import patch
from test_flow_maestro import F

BUTTON = dict(i=115, label='Continue to delivery', f=[16, 708, 370, 56], c=[201, 736], vis=True, button=True)
LABEL = dict(i=116, label='Continue to delivery', f=[0, 726, 402, 21], c=[201, 736.5], vis=True, button=False)
OTHER = dict(i=7, label='Continue to delivery', f=[0, 100, 402, 21], c=[201, 110.5], vis=True, button=False)


def traits(disabled_ids):
    def fake(s, verb, arg, timeout=0):
        i = int(arg.split(':')[1].split()[0])
        return {'lines': [{'result': '(long) %d' % (256 if i in disabled_ids else 1)}]}
    return fake


DIAG = {'variant': 'diagverbs'}
SEL = {'text': 'Continue to delivery', 'enabled': True}


class LabelInsideButton(unittest.TestCase):
    def test_label_of_a_disabled_button_does_not_satisfy_enabled(self):
        with patch.object(F, 'text_cmd', side_effect=traits({115})):
            self.assertEqual(F._enabled_hits(DIAG, [LABEL], SEL, [BUTTON, LABEL]), [])

    def test_label_of_an_enabled_button_does(self):
        with patch.object(F, 'text_cmd', side_effect=traits(set())):
            self.assertEqual(F._enabled_hits(DIAG, [BUTTON, LABEL], SEL, [BUTTON, LABEL]), [BUTTON, LABEL])

    def test_label_outside_any_button_keeps_its_own_state(self):
        with patch.object(F, 'text_cmd', side_effect=traits({115})):
            self.assertEqual(F._enabled_hits(DIAG, [OTHER], SEL, [BUTTON, OTHER]), [OTHER])

    def test_without_enabled_nothing_is_asked(self) -> None:
        with patch.object(F, 'text_cmd', side_effect=AssertionError):
            self.assertEqual(F._enabled_hits(DIAG, [LABEL], {'text': 'Continue to delivery'}, [BUTTON, LABEL]), [LABEL])

    def test_enabled_false_takes_only_what_is_disabled(self) -> None:
        """An assertion that a button is disabled passed while it was enabled"""
        off, no = dict(BUTTON, disabled=True), dict(SEL, enabled=False)
        for button, hits in ((BUTTON, []), (off, [off, LABEL])):
            self.assertEqual(F._enabled_hits({'variant': ''}, [button, LABEL], no, [button, LABEL]), hits)
        self.assertEqual(F._enabled_hits({'variant': ''}, [OTHER], no, [off, OTHER]), [], 'outside of the button it has its own state')

    def test_smallest_containing_button_wins(self):
        outer = dict(i=50, label='sheet', f=[0, 400, 402, 474], c=[201, 637], vis=True, button=True)
        self.assertIs(F._container_button(LABEL, [outer, BUTTON, LABEL]), BUTTON)

    def test_hit_by_names_the_button(self):
        label = dict(LABEL, f=[0, 0, 10, 10], c=[5, 5], hit=True, hit_by=115)   # frames no longer contain it
        with patch.object(F, 'text_cmd', side_effect=traits({115})):
            self.assertEqual(F._enabled_hits(DIAG, [label], SEL, [BUTTON, label]), [])
        with patch.object(F, 'text_cmd', side_effect=traits(set())):
            self.assertEqual(F._enabled_hits(DIAG, [label], SEL, [BUTTON, label]), [label])

    def test_hit_by_wins_over_frame_containment(self):
        other_button = dict(BUTTON, i=200)
        label = dict(LABEL, hit=True, hit_by=200)
        self.assertIs(F._container_button(label, [BUTTON, other_button, label]), other_button)

    def test_covered_node_is_not_ready(self):
        covered = dict(BUTTON, hit=False, hit_by=87)
        with patch.object(F, 'text_cmd', side_effect=traits(set())):
            self.assertEqual(F._enabled_hits(DIAG, [covered], SEL, [covered]), [])
            self.assertEqual(F._enabled_hits(DIAG, [covered], {'text': 'Continue to delivery'}, [covered]), [covered])

    def test_without_diag_verbs_nothing_changes(self):
        self.assertEqual(F._enabled_hits({'variant': ''}, [LABEL], SEL, [BUTTON, LABEL]), [LABEL])

    def test_a_scroll_and_a_condition_ask_it_too(self) -> None:
        off = dict(BUTTON, disabled=True)
        for button, found in ((BUTTON, False), (off, True)):
            tree = {'nodes': [button, LABEL]}
            with patch.object(F, 'get_tree', return_value=tree), patch.object(F, 'hit_annotate'), patch.object(F, 'FLOW_WHEN_S', 0), patch.object(F, 'session_time_scale', return_value=1):
                self.assertEqual(bool(F.flow_pass({}, dict(SEL, enabled=False))[0]), found)
                self.assertEqual(F._flow_when({'variant': ''}, {'visible': dict(SEL, enabled=False)}, F.MAE.Env({}), {})[0], found)


if __name__ == '__main__':
    unittest.main()
