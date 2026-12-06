"""S5 (eval run 1): whatever `look` prints as a label must be a selector tap_label / wait_for accept.
`look` prints a secure field as '<secure field>' (never its text); match() must accept that label and select secure nodes only.
Run: python3 -m unittest canon/stack/tools/tests/test_secure_label_selector.py"""
import os
import sys
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-secure-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_look as LK  # noqa: E402

NODES = [{'i': 0, 'label': 'Username', 'c': [100, 500], 'f': [20, 480, 300, 40], 'vis': True},
         {'i': 1, 'label': 'hunter2', 'c': [100, 600], 'f': [20, 580, 300, 40], 'vis': True, 'secure': True},
         {'i': 2, 'label': 'Other', 'c': [100, 700], 'f': [20, 680, 300, 40], 'vis': True, 'isSecure': True}]


class SecureLabel(unittest.TestCase):
    def test_what_look_prints_is_a_selector(self):
        printed = [r['label'] for r in LK.screen_nodes(NODES, w=402, h=874)['labels']]
        self.assertIn('<secure field>', printed)   # what frostline_look prints for a secure field
        for label in printed:
            self.assertTrue(F.match(NODES, label, False), label)

    def test_selects_secure_nodes_only(self):
        self.assertEqual([n['i'] for n in F.match(NODES, '<secure field>', False)], [1, 2])
        self.assertEqual([n['i'] for n in F.match(NODES, ' <Secure Field> ', False)], [1, 2])
        self.assertEqual(F.match([NODES[0]], '<secure field>', False), [])

    def test_plain_label_unchanged(self):
        self.assertEqual([n['i'] for n in F.match(NODES, 'username', False)], [0])


if __name__ == '__main__':
    unittest.main()
