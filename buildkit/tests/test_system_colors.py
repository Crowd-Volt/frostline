"""assets/colors: the table of system colours, from what the app says to the patch for the catalog compiler"""
import json
import re

from support import ROOT, Case, load, unittest

colors = load('assets/colors/system_colors.py')
SAID = '''COLOR iOS 26.5
COLOR labelColor 0 kCGColorSpaceGenericGrayGamma2_2 0.0 1.0
COLOR labelColor 1 kCGColorSpaceGenericGrayGamma2_2 1.0 1.0
COLOR labelColor 2 kCGColorSpaceGenericGrayGamma2_2 0.0 1.0
COLOR labelColor 3 kCGColorSpaceGenericGrayGamma2_2 1.0 1.0
COLOR tintColor 0 kCGColorSpaceSRGB 0.0 0.5333333333333333 1.0 1.0
COLOR oldColor 0 pattern
COLOR goneColor none
'''


def table(text):
    """{name: its four looks} out of a patch, which is what `measured` gives"""
    return {name: {n: (int(space, 16), [float(one) for one in parts.split(', ')]) for n, (space, parts) in enumerate(re.findall(r'^\+        \((0x\w+), &\[(.*)\]\),$', looks, re.M))}
            for name, looks in re.findall(r'^\+    \("(\w+)", \[\n(.*?)^\+    \]\),$', text, re.M | re.S)}


class SystemColors(Case):
    def test_from_the_apps_words_to_the_patch(self):
        version, found = colors.measured(SAID)
        self.assertEqual((version, sorted(found), found['labelColor'][1]), ('26.5', ['labelColor'], (0x102, [1.0, 1.0])), 'the tint is the app\'s, and a picture is no colour')
        self.assertEqual(table(colors.patch(version, found)), found)
        self.assertEqual(colors.measured(json.dumps({'lines': SAID.splitlines()})), (version, found), 'a pipe gets JSON')

    def test_half_of_the_words_make_no_table(self):
        for said in (SAID.partition('COLOR labelColor 3')[0], SAID.partition('\n')[2], ''):
            with self.assertRaises(SystemExit):
                colors.measured(said)

    def test_the_patch_is_as_the_program_writes_it(self):
        text = colors.PATCH.read_text()
        self.assertEqual(colors.patch(re.search(r'on iOS ([\d.]+)\.', text)[1], table(text)), text)

    def test_every_colour_that_the_app_asks_for_is_in_it(self):
        """but for the pictures of an older iOS, which would be missing here"""
        asked = re.search(r'let names = """\n(.*?)"""', (ROOT / 'assets/colors/SystemColors.swift').read_text(), re.S)[1].split()
        self.assertEqual(sorted(set(asked) - colors.NOT_OF_THE_SYSTEM), sorted(table(colors.PATCH.read_text())))


if __name__ == '__main__':
    unittest.main()
