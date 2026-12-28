import importlib.util
from pathlib import Path
import plistlib
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location('permission_launcher', ROOT / 'stack/runner/launch.py')
LAUNCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LAUNCH)


class PermissionJobs(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = self.root / 'expanded/Fixture.app'
        self.app.mkdir(parents=True)

    def write_info(self, info):
        (self.app / 'Info.plist').write_bytes(plistlib.dumps(info))

    def need(self, tokens=(), base=True, xct=None):
        return LAUNCH.app_tcc_prompt_need(self.root, set(tokens), base, xct)

    def test_interactive_permission_declarations(self):
        stores = ('NSContactsUsageDescription', 'NSCalendarsUsageDescription', 'NSCalendarsFullAccessUsageDescription',
                  'NSCalendarsWriteOnlyAccessUsageDescription', 'NSRemindersUsageDescription', 'NSRemindersFullAccessUsageDescription')
        for key in ('NSMicrophoneUsageDescription', 'NSCameraUsageDescription', 'NSSpeechRecognitionUsageDescription', 'NSMotionUsageDescription', *stores,
                    'NSPhotoLibraryUsageDescription', 'NSPhotoLibraryAddUsageDescription', 'NSFocusStatusUsageDescription'):
            with self.subTest(key=key):
                self.write_info({key: 'Synthetic permission request'})
                self.assertEqual(self.need(), (key,))
                self.assertEqual(self.need(xct={'mode': 'hosted'}), (key,) if key in stores else None)
        self.write_info({'NSMicrophoneUsageDescription': 'Synthetic microphone',
                         'NSMotionUsageDescription': 'Synthetic motion'})
        self.assertEqual(self.need(), ('NSMicrophoneUsageDescription', 'NSMotionUsageDescription'))

    def test_explicit_policy_retains_precedence(self):
        self.write_info({'NSMicrophoneUsageDescription': 'Synthetic microphone'})
        for token in ('tccdjob', 'services', 'noservices', 'noautoservices', 'notccd', 'nol3v27', 'notccprompt'):
            with self.subTest(token=token):
                self.assertIsNone(self.need([token]))
        self.assertIsNone(self.need(base=False))
        self.assertIsNone(self.need(xct={'mode': 'logic'}))   # a logic bundle has no app under test to prompt for
        self.assertIsNone(LAUNCH.app_tcc_prompt_need(None, set(), True, None))

    def test_unrelated_and_empty_declarations_do_not_enable_jobs(self):
        for info in ({}, {'NSBluetoothAlwaysUsageDescription': 'Synthetic radio'},
                     {'NSMicrophoneUsageDescription': '   '}, {'NSMotionUsageDescription': True}):
            with self.subTest(info=info):
                self.write_info(info)
                self.assertIsNone(self.need())

    def test_missing_or_malformed_metadata_is_safe(self):
        self.assertIsNone(self.need())
        (self.app / 'Info.plist').write_bytes(b'not a plist')
        self.assertIsNone(self.need())
        self.write_info(['not a dictionary'])
        self.assertIsNone(self.need())

    def test_opt_out_is_an_accepted_variant(self):
        self.assertEqual(LAUNCH.check_variant('notccprompt+dszc'),
                         {'accepted': 'notccprompt+dszc', 'dropped': []})


if __name__ == '__main__':
    unittest.main()
