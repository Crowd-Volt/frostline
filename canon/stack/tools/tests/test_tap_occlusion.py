"""canon4.24 (wave 4): tap-label skips matches the keyboard covers. Nodes shaped like the default ui-tree on the main lab
(Ice Cubes with the keyboard up: _UIRemoteKeyboardPlaceholderView [0, 566, 402, 308], keys as UIAccessibilityElementKBKey)."""
import importlib.util
import os
import sys
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))   # alone, as in a suite: frostline needs a kit to import
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='tap-occlusion-'))
spec = importlib.util.spec_from_file_location('fl', HERE / 'frostline_core.py')
fl = importlib.util.module_from_spec(spec)
sys.argv = ['frostline']
spec.loader.exec_module(fl)


def node(i, cls, f, label=None, button=False):
    return {'i': i, 'p': -1, 'd': 0, 'cls': cls, 'f': f, 'c': [f[0] + f[2] / 2, f[1] + f[3] / 2], 'vis': True,
            'label': label, 'button': button}


class Occlusion(unittest.TestCase):
    def tree(self):
        return [node(0, 'UIButton', [100, 620, 200, 28], 'Login', True),
                node(1, 'UIButton', [100, 400, 200, 28], 'Login', True),
                node(2, '_UIRemoteKeyboardPlaceholderView', [0, 566, 402, 308]),
                node(3, 'UIAccessibilityElementKBKey', [5, 590, 39, 54], 'q')]

    def test_keyboard_covers_lower_login(self):
        n = self.tree(); occ = fl.occluders(n, (402, 874))
        self.assertEqual(fl._covered(n, n[0], occ), 'keyboard')
        self.assertIsNone(fl._covered(n, n[1], occ))

    def test_keys_are_not_covered(self):
        n = self.tree(); occ = fl.occluders(n, (402, 874))
        self.assertIsNone(fl._covered(n, n[3], occ))

    def test_no_keyboard_no_occluders(self):
        n = self.tree()[:2]
        self.assertEqual(fl.occluders(n, (402, 874)), [])


class FlowUncovered(unittest.TestCase):
    """lab 5 r8: flow tapOn / longPressOn / doubleTapOn wait for the keyboard to leave their element, else fail (never a key press)."""
    def setUp(self):
        self.keep = (fl.TreeWait, fl.session_time_scale, fl.FLOW_UNCOVER_S)
        fl.session_time_scale = lambda s: 1
        fl.FLOW_UNCOVER_S = 0.05

    def tearDown(self):
        fl.TreeWait, fl.session_time_scale, fl.FLOW_UNCOVER_S = self.keep

    def trees(self, seq):
        class TW:
            def __init__(self, s, period): self.k = 0
            def read(self): self.k += 1; return {'nodes': seq[min(self.k - 1, len(seq) - 1)]}
            def last(self): return {'nodes': seq[-1]}
            def pause(self): pass
        fl.TreeWait = TW

    def up(self):
        return [node(0, 'RCTViewComponentView', [16, 606, 370, 64], 'Fly to Factory Town', True),
                node(2, '_UIRemoteKeyboardPlaceholderView', [0, 566, 402, 308]), node(3, 'UIAccessibilityElementKBKey', [180, 620, 39, 54], 'g')]

    def test_clear_element_is_untouched(self):
        n = self.up()[:1]
        self.assertEqual(fl.flow_uncovered(None, {'text': 'Fly to Factory Town'}, n[0], n, {}), (n[0], n, None))

    def test_waits_until_the_keyboard_leaves(self):
        up = self.up(); gone = up[:1]
        self.trees([up, up, gone])
        nd, nodes, waited = fl.flow_uncovered(None, {'text': 'Fly to Factory Town'}, up[0], up, {})
        self.assertIs(nodes, gone); self.assertIs(nd, gone[0]); self.assertIsNotNone(waited)

    def test_still_covered_fails_and_says_what_to_do(self):
        up = self.up(); self.trees([up])
        with self.assertRaises(fl.StepFailed) as e:
            fl.flow_uncovered(None, {'text': 'Fly to Factory Town'}, up[0], up, {})
        self.assertIn('under the keyboard', str(e.exception)); self.assertIn('allowOccluded', str(e.exception))

    def test_allow_occluded_presses_anyway(self):
        up = self.up()
        self.assertEqual(fl.flow_uncovered(None, {'text': 'Fly to Factory Town', 'allowOccluded': True}, up[0], up, {})[2], None)

    def test_keys_are_accepted_by_the_checker(self):
        for c in ('tapOn', 'longPressOn', 'doubleTapOn'):
            self.assertIn('allowOccluded', fl.COMMAND_KEYS[c])


if __name__ == '__main__':
    unittest.main()
