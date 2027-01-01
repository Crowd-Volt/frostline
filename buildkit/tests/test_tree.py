"""What this folder may hold. Apple's files and anything compiled stay out of it, and whatever comes from others is named in NOTICE."""
import os
import re
import subprocess
import sys
from pathlib import Path

from support import ROOT, unittest

COMPILED = (b'\xcf\xfa\xed\xfe', b'\xce\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\xbe\xba\xfe\xca', b'\x7fELF', b'!<arch>\n', b'NIBArchive', b'BOMStore', b'bplist00', b'xar!', b'pbzx', b'CPCH')
OF_AN_SDK = ('.swiftinterface', '.apinotes', '.tbd', '.swiftmodule', '.modulemap', '.dylib', '.a', '.o', '.car', '.nib', '.pcm', '.xip', '.mobileprovision', '.p12', '.cer')
TEXT = ('', '.md', '.py', '.sh', '.c', '.h', '.m', '.rs', '.swift', '.env', '.toml', '.lock', '.txt', '.json', '.plist', '.pbxproj', '.xcproj', '.xcconfig', '.patch', '.resolved', '.yml', '.storyboard', '.xib',
        '.strings', '.xcstrings', '.entitlements', '.xcscheme', '.gitignore')


def files():
    """The files of this folder as git has them; every file on the disk where there is no git"""
    done = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '-z'], capture_output=True, text=True)
    names = [name for name in done.stdout.split('\0') if name] if done.returncode == 0 else []
    return [ROOT / name for name in names] or [one for one in ROOT.rglob('*') if one.is_file() and '__pycache__' not in one.parts]


class Tree(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = [one for one in files() if one.is_file()]
        cls.texts = {one: one.read_bytes() for one in cls.files if not one.is_symlink()}

    def names(self, wrong):
        return sorted(str(one.relative_to(ROOT)) for one in wrong)

    def test_nothing_compiled_and_nothing_out_of_an_sdk(self):
        self.assertGreater(len(self.files), 100)
        self.assertEqual(self.names(one for one, data in self.texts.items() if data.startswith(COMPILED) or one.name.endswith(OF_AN_SDK)), [])

    def test_every_file_is_text_or_a_picture(self):
        wrong = []
        for one, data in self.texts.items():
            try:
                wrong += [one] if '\0' in data.decode() else []
            except UnicodeDecodeError:
                wrong += [one] if not data.startswith(b'\x89PNG\r\n') or one.suffix != '.png' else []
        self.assertEqual(self.names(wrong), [])

    def test_a_file_with_apples_copyright_is_one_of_the_swift_project(self):
        """Files of the Swift project carry `Copyright (c) … Apple Inc. and the Swift project authors` and its licence. Any other line of Apple's is out of an SDK."""
        wrong = []
        for one, data in self.texts.items():
            for line in data.splitlines():
                if re.search(rb'(?i)copyright.*apple', line) and b'Swift project authors' not in line and one.name not in ('test_tree.py',):
                    wrong.append(one)
        self.assertEqual(self.names(set(wrong)), [])

    def test_no_links(self):
        """A link of git is a file on some machines. Second names of programs stand in swb/names.txt."""
        self.assertEqual(self.names(one for one in self.files if one.is_symlink()), [])

    def test_every_large_file_is_known(self):
        large = {'assets/patches/0001-new-readers-symbols-and-stickers.patch', 'assets/patches/0004-ios-catalogs.patch', 'assets/patches/0013-icon-variants.patch', 'macros/Sources/FoundationMacros/PredicateMacro.swift', 'fl-ibtool/Cargo.lock',
                 # two new parts of the compiler for storyboards and models, each a patch
                 'fl-ibtool/patches/0011-fl-ibtool-predicates-and-expressions-in-Core-Data-models.patch',
                 'fl-ibtool/patches/0012-fl-ibtool-the-words-of-older-pages.patch',
                 'fl-ibtool/patches/0038-fl-ibtool-size-classes.patch',      # writes the part for size classes anew, so it holds the old one and the new one
                 'fl-ibtool/patches/0040-fl-ibtool-first-frames-and-small-settings.patch',     # moves the part for the places of views into a file of its own
                 'fl-ibtool/patches/0042-fl-ibtool-mapping-models.patch',     # writes the compiler for mapping models anew, so it holds the old one and the new one
                 'fl-ibtool/tests/fixtures/Tiles.swiftconstvalues',   # what the Swift compiler says of 21 types of App Intents, as it writes it
                 'swb/flutter/releases.json',             # the sums of 133 engines of Flutter, 12 files each
                 'tests/tiles-values.json'}               # what 216 kernels of examples/tiles give on a Mac, 64 numbers each
        self.assertEqual(self.names(one for one, data in self.texts.items() if len(data) > 45_000 and str(one.relative_to(ROOT)) not in large
                                    and not {ROOT / 'fl-ibtool/tests/pages', ROOT / 'fl-ibtool/tests/models'} & set(one.parents)), [])     # pages and models full of rare settings, and what Xcode wrote for them

    def test_what_comes_from_others_is_in_the_notice(self):
        notice = (ROOT / 'NOTICE').read_text()
        for path in ('macros/Sources/FoundationMacros/PredicateMacro.swift', 'swb/patches/swift-build', 'swb/patches/swift-driver', 'assets/patches', 'fl-ibtool/patches', 'swb/compat/CompatibilityConcurrency.c',
                     'tests/test_flutter.py', 'Redistribution and use in source and binary forms'):
            self.assertIn(path, notice)
        for name in ('assets/UPSTREAM', 'fl-ibtool/UPSTREAM', 'toolchain/versions.env'):
            for commit in re.findall(r'^(?:UPSTREAM|SWB|SWB_DRIVER)_COMMIT=([0-9a-f]{40})$', (ROOT / name).read_text(), re.M):
                self.assertIn(commit, notice, '%s names another commit than NOTICE' % name)
        head = re.compile(rb'(?i)copyright (\(c\)|\d{4})|SPDX-License-Identifier|licensed under ')
        borrowed = [one for one, data in self.texts.items() if head.search(data) and one.name not in ('NOTICE', 'LICENSE.txt')]
        named = [path.rstrip(',') for path in notice.partition('\nFETCHED BY ')[0].split() if '/' in path and (ROOT / path.rstrip(',')).exists()]
        self.assertEqual([name for name in self.names(borrowed) if name != 'tests/test_tree.py' and not any((name + '/').startswith(path.rstrip('/') + '/') for path in named)], [])

    def test_the_notes_of_the_readme_lead_somewhere(self):
        for one in self.files:
            if one.suffix == '.md':
                for target, heading in re.findall(r'\]\(([^)#:]*)(?:#([^)]*))?\)', one.read_text()):
                    page = one.parent / target if target else one
                    self.assertTrue(page.exists(), '%s: %s' % (one.relative_to(ROOT), target))
                    if heading:         # GitHub makes a heading's name so: small letters, no marks, a line for a blank
                        there = [re.sub(r'[^\w -]', '', line.lstrip('#').strip().lower()).replace(' ', '-') for line in page.read_text().splitlines() if re.match(r'#+ ', line)]
                        self.assertIn(heading, there, '%s: %s' % (one.relative_to(ROOT), page.name))

    def test_no_path_of_one_persons_machine(self):
        wrong = [one for one, data in self.texts.items() if re.search(rb'/(?:home|Users)/(?!you\b|me\b|\$|<|%|\.\.\.)[a-z][a-z0-9_-]+/', data) and one.name != 'test_tree.py']
        self.assertEqual(self.names(wrong), [])

    def test_every_python_file_compiles_and_every_shell_script_parses(self):
        for one, data in self.texts.items():
            first = data.split(b'\n', 1)[0]
            if one.suffix == '.py' or first.startswith(b'#!') and b'python' in first:
                compile(data, str(one), 'exec')
            elif one.suffix == '.sh' or first.startswith(b'#!') and b'sh' in first:
                self.assertEqual(subprocess.run(['bash', '-n', str(one)], capture_output=True, text=True).stderr, '', one)

    def test_a_script_that_is_called_may_be_run(self):
        wrong = [one for one, data in self.texts.items() if data.startswith(b'#!') and not os.access(one, os.X_OK) and Path(one).suffix != '.py']
        self.assertEqual(self.names(wrong), [])


if __name__ == '__main__':
    sys.exit(unittest.main())
