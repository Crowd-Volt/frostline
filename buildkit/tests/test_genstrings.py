"""swb/bin/extractLocStrings, which is genstrings too: the texts of a project's sources as tables."""
import os

import support
from support import unittest


class Genstrings(support.Case):
    def setUp(self):
        super().setUp()
        self.tools = self.kit()
        self.out = self.dir / 'en.lproj'
        self.out.mkdir()

    def call(self, files, *words, tool='genstrings', code=0):
        for name, text in files.items():
            self.file('src/' + name, text)
        done = self.run_tool(self.tools / 'swb/bin/xcrun', tool, *words, '-o', self.out, *(self.dir / 'src' / name for name in files), code=code)
        self.told = done.stderr
        return {one.stem: one.read_bytes().decode('utf-16') for one in sorted(self.out.iterdir())}

    def test_the_routines_of_both_languages(self):
        made = self.call({'a.m': '#define NSLocalizedString(key, comment) x\nx = NSLocalizedString(@"b", @"Second\\n");\n// NSLocalizedString(@"never", nil)\n'
                                 'y = NSLocalizedStringFromTable(@"in " @"two", @"Other", nil); z = NSLocalizedStringWithDefaultValue(@"k", nil, [NSBundle mainBundle], @"Say \\"hi\\"", @"C");\n',
                          'b.swift': 'let a = NSLocalizedString("a, (b)", comment: "")\nlet t = NSLocalizedString("t", tableName: "Other", bundle: Bundle.main, value: "T", comment: "In a table")\n'})
        self.assertEqual(made, {'Localizable': '/* No comment provided by engineer. */\n"a, (b)" = "a, (b)";\n\n/* Second\n */\n"b" = "b";\n\n/* C */\n"k" = "Say \\"hi\\"";\n\n',
                                'Other': '/* No comment provided by engineer. */\n"in two" = "in two";\n\n/* In a table */\n"t" = "T";\n\n'})
        self.assertEqual(self.told, '')
        self.assertEqual((self.out / 'Other.strings').read_bytes()[:2], b'\xff\xfe')

    def test_one_key_with_two_comments_and_places_in_a_format(self):
        made = self.call({'a.swift': 'NSLocalizedString("%@ of %d%%", comment: "one")\nNSLocalizedString("%@ of %d%%", comment: "two")\nNSLocalizedString("%@", comment: "one")\n'}, tool='extractLocStrings')
        self.assertEqual(made['Localizable'], '/* one */\n"%@" = "%@";\n\n/* one\n   two */\n"%@ of %d%%" = "%1$@ of %2$d%%";\n\n')

    def test_a_text_that_is_made_while_the_app_runs(self):
        self.assertEqual(self.call({'a.swift': 'let name = NSLocalizedString(key, comment: "")\nNSLocalizedString("a \\(b)", comment: "")\nNSLocalizedString("c", comment: "")\n'}),
                         {'Localizable': '/* No comment provided by engineer. */\n"c" = "c";\n\n'})
        self.assertRegex(self.told, r'a\.swift:1: warning: .*\n.*a\.swift:2: warning: ')

    def test_options(self):
        self.call({'a.m': 'L10n(@"one", @"x"); L10nFromTable(@"two", @"Skipped", nil); NSLocalizedString(@"three", nil);'}, '-s', 'L10n', '-skipTable', 'Skipped')
        table, old = self.out / 'Localizable.strings', self.dir / 'old'
        os.link(table, old)
        before = table.read_bytes()
        made = self.call({'b.m': 'NSLocalizedString(@"four", nil);'}, '-a')
        self.assertEqual(old.read_bytes(), before, 'the table is made beside and never lies there by half')
        self.assertEqual(made, {'Localizable': '/* No comment provided by engineer. */\n"four" = "four";\n\n/* x */\n"one" = "one";\n\n'})
        self.assertIn('-unheard', self.call({'b.m': ''}, '-unheard', code=1) and self.told)

    def test_the_texts_of_swiftui_when_asked(self):
        source = {'a.swift': 'Text("Hello", comment: "hi")\nText(name)\nText(verbatim: "x")\nString(5)\nString(localized: "Bye", table: "Other")\n'}
        self.assertEqual(self.call(source), {})
        made = self.call(source, '-SwiftUI', tool='extractLocStrings')
        self.assertEqual([sorted(made), '"Hello" = "Hello";' in made['Localizable'], '"Bye" = "Bye";' in made['Other']], [['Localizable', 'Other'], True, True])


if __name__ == '__main__':
    unittest.main()
