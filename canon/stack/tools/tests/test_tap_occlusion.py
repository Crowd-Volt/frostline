"""canon4.24 (wave 4): tap-label skips matches the keyboard covers. Nodes shaped like the default ui-tree on the main lab
(Ice Cubes with the keyboard up: _UIRemoteKeyboardPlaceholderView [0, 566, 402, 308], keys as UIAccessibilityElementKBKey)."""
import importlib.util
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('fl', HERE / 'frostline.py')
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
        n = self.tree(); occ = fl.occluders(n)
        self.assertEqual(fl._covered(n, n[0], occ), 'keyboard')
        self.assertIsNone(fl._covered(n, n[1], occ))

    def test_keys_are_not_covered(self):
        n = self.tree(); occ = fl.occluders(n)
        self.assertIsNone(fl._covered(n, n[3], occ))

    def test_no_keyboard_no_occluders(self):
        n = self.tree()[:2]
        self.assertEqual(fl.occluders(n), [])


if __name__ == '__main__':
    unittest.main()
