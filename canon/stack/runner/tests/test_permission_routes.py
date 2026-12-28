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

    def test_xctest_contacts_follows_the_app_under_test(self):
        contacts = 'NSContactsUsageDescription'
        microphone = 'NSMicrophoneUsageDescription'
        hosted = {'mode': 'hosted'}
        ui = {'mode': 'hosted', 'ui_target': {'app_name': 'Target.app'}}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            host = root / 'expanded' / 'Runner.app'
            target = root / 'target' / 'Target.app'
            for app in (host, target):
                app.mkdir(parents=True)
            (host / 'Info.plist').write_bytes(plistlib.dumps({contacts: 'Open Contacts'}))
            target_info = target / 'Info.plist'
            target_info.write_bytes(plistlib.dumps({microphone: 'Record audio'}))

            self.assertEqual(LAUNCH.app_tcc_prompt_need(root, set(), True, hosted), (contacts,))
            # the app under a UI test asks as the same app of an `up`: a refusal nobody saw is no answer of the user's
            self.assertEqual(LAUNCH.app_tcc_prompt_need(root, set(), True, ui), (microphone,))
            # an app that hosts a test bundle: nobody answers there, so only the stores that a daemon asks about
            (host / 'Info.plist').write_bytes(plistlib.dumps({contacts: 'Open Contacts', microphone: 'Record audio'}))
            self.assertEqual(LAUNCH.app_tcc_prompt_need(root, set(), True, hosted), (contacts,))

            target_info.write_bytes(plistlib.dumps({contacts: 'Choose a contact', microphone: 'Record audio'}))
            self.assertEqual(LAUNCH.app_tcc_prompt_need(root, set(), True, ui), (microphone, contacts))
            self.assertIsNone(LAUNCH.app_tcc_prompt_need(root, set(), False, ui))
            self.assertIsNone(LAUNCH.app_tcc_prompt_need(root, set(), True, {'mode': 'logic'}))
            for opt_out in ('notestparity', 'notccprompt', 'noservices', 'notccd'):
                with self.subTest(opt_out=opt_out):
                    self.assertIsNone(LAUNCH.app_tcc_prompt_need(root, {opt_out}, True, ui))
            target_info.unlink()
            self.assertIsNone(LAUNCH.app_tcc_prompt_need(root, set(), True, ui))


if __name__ == '__main__':
    unittest.main()
