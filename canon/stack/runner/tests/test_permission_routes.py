"""Host-side launch policy for Pasteboard and interactive Contacts access."""
import importlib.util
import plistlib
import tempfile
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location('permission_launcher', Path(__file__).resolve().parents[1] / 'launch.py')
LAUNCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LAUNCH)


class PermissionRoutes(unittest.TestCase):
    def test_pasteboard_follows_app_routes_with_a_runtime_base(self):
        cases = [
            (None, set(), True, True),
            ('hosted', set(), True, True),
            ('ui', set(), True, True),
            ('logic', set(), True, False),
            ('ui', {'notestparity'}, True, False),
            (None, set(), False, False),
            (None, {'noservices'}, True, False),
            (None, {'nopaste'}, True, False),
        ]
        for mode, tokens, base, expected in cases:
            with self.subTest(mode=mode, tokens=tokens, base=base):
                self.assertIs(LAUNCH.pasteboard_on_route(mode, tokens, base), expected)

    def test_contacts_selects_interactive_tcc_for_declaring_apps(self):
        key = 'NSContactsUsageDescription'
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            app = root / 'expanded/Fixture.app'
            app.mkdir(parents=True)
            info = app / 'Info.plist'
            info.write_bytes(plistlib.dumps({key: 'Choose contacts to share'}))
            self.assertEqual(LAUNCH.app_tcc_prompt_need(root, set(), True, None), (key,))
            for opt_out in ('notccprompt', 'notccd', 'noservices', 'noautoservices'):
                with self.subTest(opt_out=opt_out):
                    self.assertIsNone(LAUNCH.app_tcc_prompt_need(root, {opt_out}, True, None))
            info.write_bytes(plistlib.dumps({key: '  '}))
            self.assertIsNone(LAUNCH.app_tcc_prompt_need(root, set(), True, None))


if __name__ == '__main__':
    unittest.main()
