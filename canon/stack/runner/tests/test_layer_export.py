"""`record --layers` reads a moving layer as it is on the screen (runtime/app-runner/text_input.m, ms_walk).

UIKit moves the pages of a push, a pop and the zoom transition, and its menus, with presentation modifiers and no animation key; their model
values are the end from the first tick. An export that asks for keys alone reads those, and the movement looks like a jump: MEASURED on 26.5,
one push, 1 position of the list in the export and 22 on the screen. No Apple frameworks here, so this holds the rule in the source; that the
values are right is a device check (canon/valtools/layer_export_check.py, whose count is tested here). Run:
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_layer_export"""
import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'runtime/app-runner/text_input.m'
CHECK = ROOT / 'canon/valtools/layer_export_check.py'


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
        # what stands still takes its window's place from the walk: every window must set it first
        self.assertIn('CGPoint ro = a ? r.frame.origin : w->at;', walk)
        self.assertEqual(self.text.count('{ w.at = win.layer.frame.origin; ms_walk(win.layer, win.layer, 0, NO, 1.0f, 0, &w); }'), 1)
        self.assertEqual(len(re.findall(r'(?<!void )\bms_walk\(', self.text)), 2, 'the walk itself and one start')


@unittest.skipUnless(CHECK.is_file(), 'needs the device check')
class DeviceCheck(unittest.TestCase):
    def most(self, page: list[float]) -> tuple[int, str]:
        """the first line of the check's count for a page at these x places, beside a small layer that always moves"""
        spec = importlib.util.spec_from_file_location('layer_export_check', CHECK)
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        rows = [{'k': 'meta', 'screen': [402, 874]}, {'k': 'L', 'id': 1, 'p': 0, 'c': 'CALayer', 'v': 'UITableView', 'ai': 'list'},
                {'k': 'L', 'id': 2, 'p': 1, 'c': 'CALayer'}]
        rows += [{'k': 'F', 'n': n, 'ch': [[1, x, 0, 402, 874], [2, n, 0, 20, 20]]} for n, x in enumerate(page)]
        with tempfile.TemporaryDirectory() as folder:
            export = Path(folder) / 'motion.jsonl'
            export.write_text('\n'.join(map(json.dumps, rows)))
            found, ticks = check.places(export)
        self.assertEqual((ticks, len(found)), (len(page), 1), 'only the page counts')
        return found[0]

    def test_a_slide_has_more_than_two_places_and_a_jump_has_not(self) -> None:
        self.assertEqual(self.most([0, 0, -121, -121, -121]), (2, 'UITableView list'))
        self.assertEqual(self.most([0, -20, -60, -100, -121]), (5, 'UITableView list'))


if __name__ == '__main__':
    unittest.main()
