"""lab 2 C181 (t155): a composed-runtime symlink whose relative target names a bundle the resource view merges (the cryptex
frameworks: System/Library/PrivateFrameworks/WebCore.framework -> ../../../System/Cryptexes/OS/...) is recreated in the view with
its own text, so it reaches the view's merged bundle (which carries the base layer's .lproj) instead of the composed copy.
Run: python3 -m unittest canon/stack/tools/tests/test_view_inroot_links.py"""
import importlib.util
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SRC = REPO / 'runtime/ui-runtime-inputs/resource_view.py'
if not SRC.is_file():   # a lab stack tree: the kit layout
    SRC = REPO / 'frostline/runtime/ui-runtime-inputs/resource_view.py'
spec = importlib.util.spec_from_file_location('resource_view_inroot_t', SRC)
RV = importlib.util.module_from_spec(spec)
spec.loader.exec_module(RV)

CRYPTEX = 'System/Cryptexes/OS/System/Library/PrivateFrameworks/WebCore.framework'
MERGE = {CRYPTEX, 'System/Cryptexes/OS/System/Library/PrivateFrameworks', 'System/Cryptexes/OS/System/Library',
         'System/Cryptexes/OS/System', 'System/Cryptexes/OS', 'System/Cryptexes', 'System'}
LINK = '../../../System/Cryptexes/OS/System/Library/PrivateFrameworks/WebCore.framework'


class InRootLinks(unittest.TestCase):
    def test_cryptex_framework_link_is_recreated(self):
        self.assertEqual(RV._inroot_link('System/Library/PrivateFrameworks', LINK, MERGE), LINK)

    def test_target_not_merged_keeps_the_composed_link(self):
        self.assertIsNone(RV._inroot_link('System/Library/PrivateFrameworks', LINK, MERGE - {CRYPTEX}))

    def test_absolute_or_escaping_targets_are_never_recreated(self):
        self.assertIsNone(RV._inroot_link('System/Library/PrivateFrameworks', '/' + CRYPTEX, MERGE))
        self.assertIsNone(RV._inroot_link('System', '../../' + CRYPTEX, MERGE | {'../' + CRYPTEX}))
        self.assertIsNone(RV._inroot_link('', '..', MERGE))
        self.assertIsNone(RV._inroot_link('System', '', MERGE))

    def test_root_level_link(self):
        self.assertEqual(RV._inroot_link('', 'System', MERGE), 'System')

    def test_switch_defaults_on(self):
        self.assertTrue(RV.INROOT_LINKS_ON)


if __name__ == '__main__':
    unittest.main()
