"""`record --layers` reads a moving layer as it is on the screen (runtime/app-runner/text_input.m, ms_walk).

UIKit moves the pages of a push, a pop and the zoom transition, and its menus, with presentation modifiers and no animation key; their model
values are the end from the first tick. An export that asks for keys alone reads those, and the movement looks like a jump: MEASURED on 26.5,
one push, 1 position of the list in the export and 22 on the screen. No Apple frameworks here, so this holds the rule in the source; that the
values are right is a device check. Run:
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_layer_export"""
import re
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[4] / 'runtime/app-runner/text_input.m'


def body(text: str, head: str) -> str:
    start = text.index(head)
    return text[start:text.index('\n}\n', start)]


@unittest.skipUnless(SOURCE.is_file(), 'needs the runtime sources')
class LayerExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = SOURCE.read_text()

    def test_keys_and_modifiers_both_count_as_moving(self) -> None:
        rule = body(self.text, 'static BOOL ms_moves(CALayer *l) {')
        self.assertRegex(rule, r'animationKeys\.count > 0 \|\| \(asks && l\.presentationModifiers\.count > 0\)')
        # the method is private: a runtime without it falls back to the keys and does not crash
        self.assertIn('instancesRespondToSelector:@selector(presentationModifiers)', rule)

    def test_the_walk_uses_the_rule_and_hands_it_down(self) -> None:
        walk = body(self.text, 'static void ms_walk(CALayer *l, CALayer *root, uint32_t parent, BOOL anim,')
        self.assertIn('BOOL a = anim || ms_moves(l);', walk)
        self.assertIn('CALayer *p = a ? (l.presentationLayer ?: l) : l;', walk)
        self.assertIsNotNone(re.search(r'ms_walk\(s, root, i, a, ', walk), 'a layer under a moving one moves too')
        self.assertNotIn('animationKeys', walk)


if __name__ == '__main__':
    unittest.main()
