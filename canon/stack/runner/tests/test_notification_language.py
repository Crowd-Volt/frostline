"""The notification question speaks the device's language: Apple's folders carry old names (zh_CN, pt_BR, en_GB), so they are picked, not spelled."""
import re
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[4] / 'runtime/arm-display/notification_settings.m'


class NotificationLanguage(unittest.TestCase):
    def test_foundation_picks_among_the_folders_that_are_there(self):
        text = SOURCE.read_text()
        pick = re.search(r'^static NSArray<NSString \*> \*ns_tables\(.*?^\}', text, re.M | re.S)
        self.assertIsNotNone(pick, 'the folder is still spelled from the language')
        self.assertIn('preferredLocalizationsFromArray:there forPreferences:@[lang]', pick.group(0))
        self.assertIn('contentsOfDirectoryAtPath:base', pick.group(0))
        look = re.search(r'^static NSString \*ns_uns_string\(.*?^\}', text, re.M | re.S).group(0)
        self.assertIn('in ns_tables(base, lang))', look)


if __name__ == '__main__':
    unittest.main()
