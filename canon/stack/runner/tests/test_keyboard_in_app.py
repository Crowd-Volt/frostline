"""iOS 27 shows the on-screen keyboard, and the words over its keys, by another app of Apple's, and sends typed keys by a new way. No phone here
has these, so the runner asks the flag library to leave them off, on a runtime that has those flags and on no other. The function is run.py's
own, taken from its source; the flag lists are made up here."""

import ast
import plistlib
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).resolve().parents[4] / 'runtime/app-runner/run.py'
SOURCE = RUN.read_text()
TREE = ast.parse(SOURCE)


def keyboard_in_app():
    names = ('KEYBOARD_FLAGS', 'keyboard_in_app')
    body = [n for n in TREE.body if getattr(n, 'name', None) in names
            or isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', None) in names]
    ns = {'Path': Path, 'plistlib': plistlib}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(RUN), 'exec'), ns)
    return ns['keyboard_in_app']


class KeyboardInAppTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / 'System/Library/FeatureFlags/Domain/UIKit.plist'
        self.file.parent.mkdir(parents=True)

    def flags(self, *names: str, domain: str = 'UIKit') -> None:
        listed = {n: {'Enabled': True} for n in names}
        self.file.with_name(domain + '.plist').write_bytes(plistlib.dumps(listed, fmt=plistlib.FMT_BINARY))

    def test_a_runtime_with_the_scene_leaves_the_keyboard_in_the_app(self) -> None:
        self.flags('something_else', 'keyboard_frontboard_scenes', 'kbarbiter_in_inputui')
        before = self.file.read_bytes()
        self.assertEqual(keyboard_in_app()(self.root), 'UIKit/keyboard_frontboard_scenes:UIKit/kbarbiter_in_inputui')
        self.assertEqual(self.file.read_bytes(), before)

    def test_the_flags_of_the_other_lists_are_named_too(self) -> None:
        self.flags('keyboard_frontboard_scenes', 'kbarbiter_in_inputui')
        self.flags('DeferringGraph', 'another', domain='KeyboardArbiter')
        self.flags('inputui_candidate_generation_flow', domain='TextInputUI')
        self.assertEqual(
            keyboard_in_app()(self.root),
            'UIKit/keyboard_frontboard_scenes:UIKit/kbarbiter_in_inputui:KeyboardArbiter/DeferringGraph'
            ':TextInputUI/inputui_candidate_generation_flow',
        )
        self.file.unlink()   # a list that is not there keeps none of the others back
        self.assertEqual(keyboard_in_app()(self.root), 'KeyboardArbiter/DeferringGraph:TextInputUI/inputui_candidate_generation_flow')

    def test_only_a_flag_that_the_runtime_has_is_named(self) -> None:
        self.flags('keyboard_frontboard_scenes')
        self.assertEqual(keyboard_in_app()(self.root), 'UIKit/keyboard_frontboard_scenes')

    def test_a_runtime_without_them_gets_no_word(self) -> None:
        self.flags('something_else')
        self.assertIsNone(keyboard_in_app()(self.root, 'SwiftUI/one'))
        self.file.write_bytes(b'not a property list')
        self.assertIsNone(keyboard_in_app()(self.root))
        self.file.write_bytes(plistlib.dumps(['keyboard_frontboard_scenes'], fmt=plistlib.FMT_BINARY))   # a list, not a dictionary: no flag of ours
        self.assertIsNone(keyboard_in_app()(self.root))
        self.file.unlink()
        self.assertIsNone(keyboard_in_app()(self.root))

    def test_a_value_that_is_set_stays(self) -> None:
        self.flags('keyboard_frontboard_scenes')
        self.assertEqual(keyboard_in_app()(self.root, 'SwiftUI/one'), 'SwiftUI/one:UIKit/keyboard_frontboard_scenes')

    def test_the_word_is_in_the_environment_of_every_process_of_the_phone(self) -> None:
        call = SOURCE.index("keyboard = keyboard_in_app(runtime['runtime_root']")
        self.assertIn("env['FEATUREFLAGS_DISABLED'] = record['keyboard_in_app'] = keyboard", SOURCE[call:call + 300])


if __name__ == '__main__':
    unittest.main()
