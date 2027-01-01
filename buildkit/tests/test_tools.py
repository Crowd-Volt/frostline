"""The tools that scripts and swift-build call under the names they have on a Mac (swb/bin)."""
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import unittest
import zipfile
from pathlib import Path

import support

BIN = support.ROOT / 'swb/bin'


class PlistBuddy(support.Case):
    def setUp(self):
        super().setUp()
        self.path = self.dir / 'Info.plist'

    def call(self, *commands, code=0, options=()):
        return self.run_tool(BIN / 'PlistBuddy', *options, *(part for one in commands for part in ('-c', one)), self.path, code=code).stdout

    def test_a_version_script_and_the_binary_form(self):
        self.path.write_bytes(plistlib.dumps({'CFBundleVersion': '41'}, fmt=plistlib.FMT_BINARY))
        self.assertEqual(self.call('Print CFBundleVersion'), '41\n')
        self.call('Set :CFBundleVersion 42')
        self.assertTrue(self.path.read_bytes().startswith(b'bplist'))
        self.assertEqual(plistlib.loads(self.path.read_bytes())['CFBundleVersion'], '42')

    def test_a_list_and_a_command_that_fails_saves_nothing(self):
        self.call('Add :items array', 'Add :items: dict', 'Add :items:0:name string hello world')
        self.assertEqual(plistlib.loads(self.path.read_bytes()), {'items': [{'name': 'hello world'}]})
        before = self.path.read_bytes()
        self.call('Set :items:0:name changed', 'UnsupportedOperation', code=1)
        self.assertEqual(self.path.read_bytes(), before)

    def test_delete_and_print_as_xml(self):
        self.path.write_bytes(plistlib.dumps({'remove': 1, 'keep': True, 'payload': b'bytes'}))
        self.call('Delete :remove')
        self.assertEqual(plistlib.loads(self.call('Print', options=['-x']).encode()), {'keep': True, 'payload': b'bytes'})
        self.call('Set :payload arbitrary text')
        self.assertEqual(plistlib.loads(self.path.read_bytes())['payload'], b'arbitrary text')

    def test_the_answers_of_a_mac(self):
        """plist-buddy/answers.txt: what the program of a Mac said to each command, its exit code and what was in the file after it"""
        files = support.ROOT / 'tests/plist-buddy'
        answers = [block.partition('\n') for block in (files / 'answers.txt').read_text().split('### ')[1:]]
        self.assertGreater(len(answers), 200)
        for line, _, want in answers:
            way, commands = line[1:].split('] ', 1) if line.startswith('[') else ('app.plist', line)
            path, commands = self.dir / {'xml': 'app.plist', 'input': 'app.plist', 'new': 'new.plist'}.get(way, way), commands.split(' | ')
            (self.dir / 'new.plist').unlink(missing_ok=True)
            for one in files.iterdir(): shutil.copy(one, self.dir)
            before = path.read_bytes() if path.exists() else b''
            done = subprocess.run([BIN / 'PlistBuddy', *(['-x'] if way == 'xml' else []), *([] if way == 'input' else [part for one in commands for part in ('-c', one)]), path.name],
                                  cwd=self.dir, input=''.join(one + '\n' for one in commands) if way == 'input' else '', capture_output=True, text=True)
            got, after = f'{done.stdout}{done.stderr}exit {done.returncode}\n', path.read_bytes() if path.exists() else b''
            if after != before: got += 'after %r\n' % plistlib.loads(after)
            with self.subTest(line=line): self.assertEqual(got, want)

    def test_the_file_looks_as_on_a_mac(self):
        """Keys in order, numbers with 17 digits"""
        self.path.write_bytes(plistlib.dumps({'b': 0.1, 'a': 1.5, 'c': 1e20, 'd': 0.0, 'e': 1e-7}, sort_keys=False))
        self.call('Delete :c')
        self.assertEqual(re.findall(r'<(?:key|real)>(.*?)<', self.path.read_text()), ['a', '1.5', 'b', '0.10000000000000001', 'd', '0.0', 'e', '9.9999999999999995e-08'])

    def test_a_date(self):
        for text in ('2026-01-31T12:00:00Z', 'Sat Jan 31 12:00:00 UTC 2026', '2026-01-31 13:00:00 +0100'):
            self.call(f'Add :{text[:3]} date {text}')
            self.assertEqual(self.call(f'Print :{text[:3]}'), 'Sat Jan 31 12:00:00 UTC 2026\n')
            self.path.unlink()
        self.call('Add :when date tomorrow', code=1)


class Defaults(support.Case):
    def setUp(self):
        super().setUp()
        self.path = self.dir / 'Info.plist'

    def call(self, *words, code=0):
        return self.run_tool(BIN / 'defaults', *words, code=code)

    def test_both_forms_keep_what_they_were(self):
        for form in (plistlib.FMT_XML, plistlib.FMT_BINARY):
            self.path.write_bytes(plistlib.dumps({'Unrelated': {'kept': [True, 3]}}, fmt=form))
            self.path.chmod(0o640)
            for key, value in (('LastCommit', 'a1b2c3'), ('Tags', ''), ('Branch', 'feature/path')):
                self.call('write', self.path.with_suffix(''), key, value)
                self.assertEqual(self.call('read', self.path, key).stdout, value + '\n')
            self.assertEqual(plistlib.loads(self.path.read_bytes())['Unrelated'], {'kept': [True, 3]})
            self.assertEqual(self.path.read_bytes().startswith(b'bplist'), form == plistlib.FMT_BINARY)
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)

    def test_types_and_deletion(self):
        for key, flag, value, expected in (('number', '-int', '7', 7), ('enabled', '-bool', 'yes', True), ('ratio', '-float', '1.5', 1.5), ('literal:key', '-string', '-text', '-text')):
            self.call('write', self.path, key, flag, value)
            self.assertEqual(plistlib.loads(self.path.read_bytes())[key], expected)
        self.call('delete', self.path, 'number')
        self.assertNotIn('number', plistlib.loads(self.path.read_bytes()))

    def test_what_it_does_not_know_leaves_the_file_alone(self):
        self.path.write_bytes(plistlib.dumps({'kept': 'value'}))
        before = self.path.read_bytes()
        for words in (('write', self.path, 'key', '-array', 'a', 'b'), ('write', self.path, 'key', '-bool', 'maybe'), ('write', self.path, 'key', '-float', 'nan'), ('delete', self.path),
                      ('write', 'com.example.app', 'key', 'value'), ('-g', 'write', 'key', 'value'), ('read', self.path, 'missing')):
            with self.subTest(words=words):
                self.assertNotEqual(self.call(*words, code=None).returncode, 0)
                self.assertEqual(self.path.read_bytes(), before)
        self.call('read', self.path, code=1)
        self.assertEqual([one.name for one in self.dir.iterdir()], ['Info.plist'])


class Ditto(support.Case):
    def call(self, *words, code=0):
        return self.run_tool(BIN / 'ditto', *words, code=code).stderr

    def test_a_link_as_the_source_is_followed_and_links_in_a_folder_stay(self):
        self.file('Files/Kit.modulemap', 'module Kit {}\n')
        (self.dir / 'Public').mkdir()
        (self.dir / 'Public/Kit.modulemap').symlink_to('../Files/Kit.modulemap')
        out = self.dir / 'Products/Kit/Kit.modulemap'
        self.call(self.dir / 'Public/Kit.modulemap', out)
        self.assertFalse(out.is_symlink())
        out.write_text('more')                                                              # a script writes into its copy
        self.assertEqual((self.dir / 'Files/Kit.modulemap').read_text(), 'module Kit {}\n')
        self.call(self.dir / 'Public', self.dir / 'Copy')
        self.assertEqual(os.readlink(self.dir / 'Copy/Kit.modulemap'), '../Files/Kit.modulemap')

    def test_a_link_where_the_copy_goes_is_replaced(self):
        self.file('target', 'keep')
        self.file('source', 'new')
        (self.dir / 'out').symlink_to('target')
        self.call(self.dir / 'source', self.dir / 'out')
        self.assertEqual(((self.dir / 'target').read_text(), (self.dir / 'out').read_text(), (self.dir / 'out').is_symlink()), ('keep', 'new', False))

    def test_a_link_to_nothing_is_an_error(self):
        (self.dir / 'gone').symlink_to('nowhere')
        self.assertIn('gone', self.call(self.dir / 'gone', self.dir / 'x', code=1))

    def test_an_archive_and_back(self):
        self.file('Folder/a/b.txt', 'b')
        self.call('-c', '-k', '--keepParent', self.dir / 'Folder', self.dir / 'x.zip')
        self.call('-x', '-k', self.dir / 'x.zip', self.dir / 'back')
        self.assertEqual((self.dir / 'back/Folder/a/b.txt').read_text(), 'b')

    def test_a_program_in_an_archive_may_be_run(self):
        beside = self.file('beside', 'b')
        beside.chmod(0o600)
        with zipfile.ZipFile(self.dir / 'x.zip', 'w') as packed:
            for name in ('bin/tool', str(beside)):
                one = zipfile.ZipInfo(name)
                one.external_attr = 0o755 << 16
                packed.writestr(one, '#!')
        self.call('-x', '-k', self.dir / 'x.zip', self.dir / 'back')
        self.assertEqual(stat.S_IMODE((self.dir / 'back/bin/tool').stat().st_mode), 0o755)
        self.assertEqual((stat.S_IMODE(beside.stat().st_mode), beside.read_text()), (0o600, 'b'), 'only what was unpacked')


class Sed(support.Case):
    def test_in_place_as_on_a_mac_and_as_on_linux(self):
        path = self.file('Strings.swift', 'let a: CVarArg\n')
        self.run_tool(BIN / 'sed', '-i', '', 's/CVarArg/any CVarArg/g', path)
        self.assertEqual(path.read_text(), 'let a: any CVarArg\n')
        self.run_tool(BIN / 'sed', '-i', 's/let/var/', path)
        self.assertEqual(path.read_text(), 'var a: any CVarArg\n')
        self.assertEqual([one.name for one in self.dir.iterdir()], ['Strings.swift'])
        self.run_tool(BIN / 'sed', '-E', '-i.bak', 's/(var)/[\\1]/', path)
        self.assertEqual((path.read_text(), (self.dir / 'Strings.swift.bak').read_text()), ('[var] a: any CVarArg\n', 'var a: any CVarArg\n'))
        self.assertEqual(self.run_tool(BIN / 'sed', '-n', 's/any/Z/p', path).stdout, '[var] a: Z CVarArg\n')


class Derq(support.Case):
    def test_the_bytes_of_every_type(self):
        source = self.file('in', plistlib.dumps({'b': True, 'a': 'x', 'n': 128, 'l': ['y'], 'd': {'k': False}}))
        self.run_tool(BIN / 'derq', 'query', '-f', 'xml', '-i', source, '-o', self.dir / 'out', '--raw')
        self.assertEqual((self.dir / 'out').read_bytes().hex(' '), '70 37 02 01 01 b0 32 30 06 0c 01 61 0c 01 78 30 06 0c 01 62 01 01 ff '
                         '30 0d 0c 01 64 b0 08 30 06 0c 01 6b 01 01 00 30 08 0c 01 6c 30 03 0c 01 79 30 07 0c 01 6e 02 02 00 80')

    def test_a_number_with_a_point_is_an_error(self):
        source = self.file('in', plistlib.dumps({'a': 1.5}))
        self.assertIn('float', self.run_tool(BIN / 'derq', 'query', '-f', 'xml', '-i', source, '-o', self.dir / 'out', '--raw', code=1).stderr)
        self.assertFalse((self.dir / 'out').exists())


class ForTheEngine(support.Case):
    def test_exutil_writes_an_empty_list_and_names_the_extension(self):
        values = self.file('Ext.swiftconstvalues', json.dumps([{'typeName': 'Ext.Ext', 'conformances': ['ExtensionFoundation.AppExtension']}]))
        out = self.dir / 'sub/Ext.plist'
        done = self.run_tool(BIN / 'exutil', 'generate-appextension-plist', '--module-name', 'Ext', '--output', out, values)
        self.assertEqual(plistlib.loads(out.read_bytes()), {})
        self.assertIn('Ext.Ext', done.stderr)
        self.run_tool(BIN / 'exutil', 'validate', code=1)

    def test_an_extension_has_to_fit_its_app(self):
        def check(code, **changes):
            inner = {'CFBundleExecutable': 'Share', 'CFBundleIdentifier': 'com.example.app.share', 'CFBundleVersion': '1', **changes}
            self.file('App.app/PlugIns/Share.appex/Info.plist', plistlib.dumps(inner))
            self.file('App.app/PlugIns/Share.appex/Share')
            app = self.file('App.app/Info.plist', plistlib.dumps({'CFBundleIdentifier': 'com.example.app', 'CFBundleVersion': '1'}))
            return self.run_tool(BIN / 'embeddedBinaryValidationUtility', self.dir / 'App.app/PlugIns/Share.appex', '-signing-cert', '-', '-info-plist-path', app, code=code).stderr
        self.assertEqual(check(0), '')
        self.assertIn('must begin with', check(1, CFBundleIdentifier='com.example.apple.share'))
        self.assertIn('is not there', check(1, CFBundleExecutable='Other'))
        self.assertIn('warning', check(0, CFBundleVersion='2'))

    def test_a_tool_that_is_not_there_yet_says_what_it_is_for(self):
        tools = self.kit() / 'swb/bin'
        for name, what in (('compileSceneKitShaders', 'SceneKit shader caches'), ('TextureConverter', 'compressed textures')):
            self.assertIn(what, self.run_tool(tools / name, '-c', 'x', code=69).stderr)


class Libtool(support.Case):
    def test_a_list_of_files_that_fills_its_pages(self):
        kit = self.kit()
        self.stand_in(kit / 'llvm23/bin/llvm-libtool-darwin', '''
import os
text = open(sys.argv[sys.argv.index('-filelist') + 1]).read()
print(json.dumps([len(text) % 4096 != 0, [os.path.normpath(one).replace('//', '/') for one in text.splitlines()], sys.argv[-1]])); sys.exit(7)
''')
        for start in ('/p/', 'p/'):
            for more in (0, 1):
                with self.subTest(start, more=more):
                    names = [start + 'a b.o', start + 'x' * (4096 + more - 2 * len(start) - 9) + '.o']
                    file = self.file('list', '\n'.join(names) + '\n')
                    self.assertEqual(file.stat().st_size % 4096, more)
                    done = self.run_tool(kit / 'swb/bin/libtool', '-static', '-filelist', file, '-o', 'my lib.a', code=7, env={'TMPDIR': str(self.dir)})
                    self.assertEqual(json.loads(done.stdout), [True, names, 'my lib.a'])
        self.assertEqual([one for one in os.listdir(self.dir) if one.startswith('tmp')], [], 'the list with one letter more stays behind')


class Publish(support.Case):
    def test_a_folder_replaces_the_old_one_whole(self):
        publish = support.load('swb/bin/publish.py')
        self.file('out/old.txt', 'old')
        self.file('new/fresh.txt', 'new').chmod(0o600)
        publish.publish(str(self.dir / 'new'), str(self.dir / 'out'))
        self.assertEqual([one.name for one in (self.dir / 'out').iterdir()], ['fresh.txt'])
        self.assertEqual((self.dir / 'out/fresh.txt').stat().st_mode & 0o444, 0o444)
        self.assertEqual(sorted(one.name for one in self.dir.iterdir()), ['new', 'out'])


class ShortcutPhrases(support.Case):
    def test_the_answer_is_an_empty_list(self):
        """Without one the engine warns in every build that it cannot read the answer."""
        done = self.run_tool(self.kit() / 'swb/bin/appshortcutstringsprocessor', '--source-file', self.file('AppShortcuts.xcstrings', '{"strings": {}}'))
        self.assertEqual((json.loads(done.stdout), done.stderr), ([], ''))


class Names(support.Case):
    def test_every_name_leads_somewhere_and_can_be_run(self):
        made_by_setup, kit = {'otool', 'dsymutil'}, self.kit()                  # toolchain/lib/layout.sh
        self.assertGreater(len(support.names()), 10)
        for folder in (kit / 'swb/bin', kit / 'swb/script-bin'):
            for one in folder.iterdir():
                self.assertTrue(one.exists(), one)
                self.assertNotIn(one.name, made_by_setup)
                if one.suffix != '.py' and one.is_file():
                    self.assertTrue(os.access(one, os.X_OK), one)

    def test_the_python_ones_read_nothing_from_the_projects_folder(self):
        for one in [*BIN.iterdir(), *(BIN.parent / 'script-bin').iterdir()]:
            first = one.read_text().split('\n', 1)[0]
            self.assertIn(first, ('#!/usr/bin/env -S python3 -I -B', '#!/usr/bin/env -S python3 -I -S -B', '#!/bin/sh', '#!/bin/bash') if one.suffix != '.py' else (first,), one)

    def test_a_script_shell_that_is_named_sh_is_bash(self):
        self.assertEqual(subprocess.run([str(BIN / 'mac-sh'), '-c', 'a=(1 2); echo ${#a[@]}'], capture_output=True, text=True).stdout, '2\n')


if __name__ == '__main__':
    unittest.main()
