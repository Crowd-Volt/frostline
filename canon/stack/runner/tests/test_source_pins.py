"""The sources that run.py pins by their sha256 are the ones in the tree: a changed one without its pin ends every launch, also the default runtime's."""
import ast
import hashlib
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime'
FOLDERS = {'HID_SOURCE_PINS': 'arm-hid-delivery', 'KEYBOARD_SOURCE_PINS': 'arm-keyboard-service'}


class SourcePins(unittest.TestCase):
    def test_each_pinned_source_is_the_one_in_the_tree(self) -> None:
        tree = ast.parse((RUNTIME / 'app-runner/run.py').read_text())
        pins = {t.id: ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) for t in n.targets
                if isinstance(t, ast.Name) and t.id.endswith('_SOURCE_PINS')}
        self.assertEqual(set(pins), set(FOLDERS))
        for table, folder in FOLDERS.items():
            self.assertGreaterEqual(len(pins[table]), 4)
            for name, pinned in pins[table].items():
                with self.subTest(name):
                    self.assertEqual(hashlib.sha256((RUNTIME / folder / name).read_bytes()).hexdigest(), pinned)


if __name__ == '__main__':
    unittest.main()
