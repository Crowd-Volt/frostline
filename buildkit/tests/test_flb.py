"""The command flb: which project a folder is, what it says of a build, and how it treats the phone. Compilers and phone are stand-ins."""
import contextlib
import importlib
import io
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from argparse import Namespace
from pathlib import Path

from support import ROOT, Case, load, unittest

flb = load('flb')


class Command(Case):
    def flb(self, *words, code=0, **env):
        return self.run_tool(sys.executable, ROOT / 'flb', *words, code=code, cwd=self.dir, env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.dir / 'kit'), **env})


class WhichProject(Case):
    def test_kinds(self):
        self.file('a/App.xcodeproj/project.pbxproj')
        self.file('a/x.swift')
        self.file('b/Package.swift')
        self.file('c/Views/x.swift')
        self.assertEqual(flb.kind_of(self.dir / 'a'), ('xcodeproj', self.dir / 'a/App.xcodeproj'))
        self.assertEqual(flb.kind_of(self.dir / 'a/App.xcodeproj'), ('xcodeproj', self.dir / 'a/App.xcodeproj'))
        self.assertEqual(flb.kind_of(self.dir / 'b/Package.swift'), ('package', self.dir / 'b'))
        self.assertEqual(flb.kind_of(self.dir / 'c'), ('swift', self.dir / 'c'))

    def test_workspaces_and_pods(self):
        self.file('a/App.xcodeproj/project.pbxproj')
        self.file('a/App.xcworkspace/contents.xcworkspacedata')
        self.assertEqual(flb.kind_of(self.dir / 'a'), ('workspace', self.dir / 'a/App.xcworkspace'))
        self.assertEqual(flb.kind_of(self.dir / 'a/App.xcworkspace'), ('workspace', self.dir / 'a/App.xcworkspace'))
        self.assertEqual(flb.kind_of(self.dir / 'a/App.xcodeproj'), ('xcodeproj', self.dir / 'a/App.xcodeproj'))
        self.file('a/Podfile')                                  # the project alone would not find its pods
        for path in ('a', 'a/App.xcworkspace', 'a/App.xcodeproj'):
            self.assertEqual(flb.kind_of(self.dir / path), ('pods', self.dir / 'a'))

    def test_react_native_and_expo(self):
        for name, asked in (('bare', '{"dependencies": {"react-native": "1"}}'), ('expo', '{"dependencies": {"expo": "1", "react-native": "1"}}')):
            self.file(name + '/package.json', asked)
            self.file(name + '/ios/Podfile')
            self.file(name + '/ios/App.xcworkspace/a')
            for path in (name, name + '/ios', name + '/ios/App.xcworkspace'):
                with self.subTest(path):
                    self.assertEqual(flb.kind_of(self.dir / path), ('javascript', self.dir / name))
        for text in ('{"dependencies": {"left-pad": "1"}}', '{"dependencies": []}', '[]', '{'):      # any project can have one, for its tools
            self.file('other/package.json', text)
            self.file('other/App.xcodeproj/project.pbxproj')
            self.assertEqual(flb.kind_of(self.dir / 'other'), ('xcodeproj', self.dir / 'other/App.xcodeproj'))

    def test_what_is_not_built_is_said(self):
        for files, why in ((['One.xcodeproj/a', 'Two.xcodeproj/a'], 'several projects.*One.xcodeproj, Two.xcodeproj'), (['a.txt'], 'no Xcode project')):
            with self.subTest(why):
                folder = self.dir / str(len(why))
                for one in files:
                    self.file(folder / one)
                with self.assertRaisesRegex(flb.Fail, why):
                    flb.kind_of(folder)

    def test_a_folder_above_the_project(self):
        self.file('repo/Tools/a.swift')
        self.file('repo/apps/ios/App.xcodeproj/project.pbxproj')
        self.file('repo/node_modules/x/Other.xcodeproj/project.pbxproj')
        with self.assertRaisesRegex(flb.Fail, 'holds no Xcode project itself.*: apps/ios/App.xcodeproj$'):
            flb.kind_of(self.dir / 'repo')
        package = self.file('repo/Package.swift')
        with self.assertRaisesRegex(flb.Fail, 'is a Swift package .*: apps/ios/App.xcodeproj$'):
            flb.kind_of(self.dir / 'repo')
        self.assertEqual(flb.kind_of(package), ('package', self.dir / 'repo'))

    def test_a_project_that_another_program_makes(self):
        for name, said in (('project.yml', 'xcodegen generate` first. XcodeGen runs on Linux too: buildkit/README.md '), ('Project.swift', 'tuist generate` first$')):
            empty = self.file('empty-%s/App.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved' % name, '{}').parents[3]
            self.assertEqual(flb.kind_of(empty.parent), ('xcodeproj', empty))
            self.file('empty-%s/%s' % (name, name), 'name: App')
            for path in (empty, empty.parent):
                with self.assertRaisesRegex(flb.Fail, 'App.xcodeproj holds no project, and %s beside it says how it is made; make it with `%s' % (name, said)):
                    flb.kind_of(path)
            self.file('empty-%s/Real.xcodeproj/project.pbxproj' % name)
            self.assertEqual(flb.kind_of(empty.parent), ('xcodeproj', empty.with_name('Real.xcodeproj')))
            self.file('%s/%s' % (said[:5], name))
            with self.assertRaisesRegex(flb.Fail, said):
                flb.kind_of(self.dir / said[:5])
        for number, (own, common, others, spec) in enumerate((('platform: tvOS', '', ['project-ios.yml'], ' --spec project-ios.yml'), ('platform: tvOS', '', ['a.yml', 'b.yml'], ''),
                                                              ('platform: [tvOS, iOS]', '', ['project-ios.yml'], ''), ('platform: tvOS', 'platform: iOS', ['project-ios.yml'], ''),
                                                              ('sources: [App]', '', ['project-ios.yml'], ''), ('platform: tvOS', '', [], ''))):
            with self.subTest(own=own, common=common, others=others):
                folder = self.file('spec-%d/project.yml' % number, 'include: common.yml\ntargets:\n  App:\n    type: application\n    %s\n' % own).parent
                self.file(folder / 'common.yml', 'targetTemplates:\n  Base:\n    %s\n' % common)
                for one in others:
                    self.file(folder / one, 'include: common.yml\ntargets:\n  App:\n    type: application\n    platform: iOS\n')
                with self.assertRaisesRegex(flb.Fail, 'make it with `xcodegen generate%s` first' % spec):
                    flb.kind_of(folder)
        self.file('xcode/project.yml', 'include: [made.yml]\n')
        with self.assertRaisesRegex(flb.Fail, r'Before that: made\.yml is not in the project\. '):
            flb.kind_of(self.dir / 'xcode')

    def test_submodules_that_are_not_there(self):
        self.file('repo/.git', 'gitdir: elsewhere')
        self.file('repo/.gitmodules', '[submodule "a"]\n\tpath = libs/a\n\turl = x\n[submodule "b"]\n\tpath = libs/b\n')
        self.file('repo/libs/a/file')
        (self.dir / 'repo/libs/b').mkdir()
        for folder in 'repo', 'repo/libs':
            said = io.StringIO()
            with contextlib.redirect_stderr(said):
                flb.submodules(self.dir / folder)
            self.assertIn('not checked out: libs/b. ', said.getvalue())


class New(Command):
    def test_a_new_app(self):
        self.flb('new', 'Hello')
        self.assertIn('struct HelloApp: App', (self.dir / 'Hello/HelloApp.swift').read_text())
        self.assertEqual(plistlib.loads((self.dir / 'Hello/Info.plist').read_bytes())['CFBundleIdentifier'], 'dev.example.Hello')
        self.assertTrue((self.dir / 'Hello/Assets.xcassets/AppIcon.appiconset/icon.png').read_bytes().startswith(b'\x89PNG'))
        self.assertIn('there already', self.flb('new', 'Hello', code=1).stderr)

    def test_a_name_that_is_no_name(self):
        outside = self.dir.with_name(self.dir.name + '-x')
        for name in ('../' + outside.name, 'a b', '1a', 'a;b'):
            with self.subTest(name):
                self.assertIn('the name is a letter', self.flb('new', name, code=1).stderr)
        self.assertFalse(outside.exists())


class FilesOfCommands(Command):
    """A command can be a file in swb/commands: flb finds it there, and `import flb` gives it the flb that runs"""
    def test_a_file_makes_a_command(self):
        kit = self.kit()
        (kit / 'bin/bkit').touch()
        shutil.copy(ROOT / 'flb', kit / 'bin/flb')
        self.file('kit/swb/commands/shout.py', '''import flb
from listen import Fail

class Loud(flb.Project):
    def said(self):
        return self.kind.upper()

def shout(options):
    if options.device == 'nobody':
        raise Fail('nobody hears it')
    print(Loud(options.path, options).said(), options.jobs, flb.KIT, flb.__name__)
    return 5

def add(commands):
    flb.project_words(commands.add_parser('shout', help='say it loudly'), phone=True).set_defaults(call=shout)
''')
        self.file('App/a.swift')
        def call(*words, code): return self.run_tool(sys.executable, kit / 'bin/flb', *words, code=code, cwd=self.dir, env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(kit)})
        self.assertEqual(call('shout', 'App', '--jobs', 3, code=5).stdout, 'SWIFT 3 %s __main__\n' % kit)
        self.assertEqual(call('shout', 'App', '--device', 'nobody', code=1).stderr, 'flb: nobody hears it\n')
        self.assertRegex(call('--help', code=0).stdout, r'new +make a folder[^\n]*\n +shout +say it loudly')
        # the others are not read for it: with all of them each call of flb took twice as long to start
        self.file('kit/swb/commands/other.py', 'raise SystemExit("other was read")')
        self.assertEqual(call('shout', 'App', '--jobs', 3, code=5).stdout, 'SWIFT 3 %s __main__\n' % kit)
        self.assertIn('no kit', call('--version', code=0).stdout)
        for words in (('--help',), ('shuot',), ()):
            self.assertIn('other was read', call(*words, code=1).stderr, 'all of them have to be named')

    def test_who_reads_the_output_goes_away(self):
        """`flb test | head`: no lines of Python's behind what was asked for. Another broken pipe is a fault and stays one"""
        kit = self.kit()
        (kit / 'bin/bkit').touch()
        shutil.copy(ROOT / 'flb', kit / 'bin/flb')
        for name, words in (('many', 'for n in range(100000): print("line", n)'), ('few', 'print("one"); time.sleep(0.3); print("two")'), ('other', 'raise BrokenPipeError("the phone")')):
            self.file('kit/swb/commands/%s.py' % name, 'import time\ndef go(options):\n    %s\n    return 0\ndef add(commands): commands.add_parser("%s").set_defaults(call=go)\n' % (words, name))
        for name, status, says in (('many', 141, ''), ('few', 141, ''), ('other', 1, 'BrokenPipeError: the phone')):
            with self.subTest(name):
                one = subprocess.Popen([sys.executable, kit / 'bin/flb', name], env={**os.environ, 'BKIT_PREFIX': str(kit)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                one.stdout.close() if name == 'few' else one.stdout.readline() and one.stdout.close()
                said = one.stderr.read()
                one.stderr.close()
                self.assertEqual(one.wait(30), status, said)
                self.assertRegex(said, says + r'\n?\Z' if says else r'\A\Z')

    def test_a_command_has_the_name_of_its_file(self):
        """flb reads only the file that has the name of the command"""
        for file in sorted((ROOT / 'swb/commands').glob('*.py')):
            made = unittest.mock.Mock()
            importlib.import_module('commands.' + file.stem).add(made)
            self.assertEqual([call.args for call in made.add_parser.call_args_list], [(file.stem,)])

    def test_the_tests_and_the_commands_have_one_flb(self):
        self.assertIs(load('flb'), flb)
        self.assertIs(sys.modules['flb'], flb)


class Building(Command):
    def test_a_package_says_which_sdk_it_was_built_with(self):
        with unittest.mock.patch.object(flb, 'sdk_version', lambda: '27.3'):
            words = flb.versions({'MinimumOSVersion': '26.0'}, '--target-linker')
        self.assertEqual(words[::2], ['--target-linker'] * 4)
        self.assertEqual(words[1::2], ['-platform_version', 'ios-simulator', '26.0', '27.3'])

    def test_without_a_kit(self):
        self.file('App/a.swift')
        self.assertIn('run toolchain/setup.sh first', self.flb('build', 'App', code=1).stderr)

    def test_a_package_that_makes_two_programs(self):
        self.stand_in(self.dir / 'kit/bin/bkit')
        self.stand_in(self.dir / 'kit/swift/usr/bin/swift', 'print(json.dumps({"products": [{"name": "a", "type": {"executable": None}}, {"name": "b", "type": {"executable": None}}], "targets": []}))')
        self.file('App/Package.swift')
        self.assertIn('should make one program, it makes 2; name one with --target', self.flb('build', 'App', code=1).stderr)

    def project(self, files, **options):
        for name, text in files.items():
            self.file('App/' + name, text)
        one = flb.Project.__new__(flb.Project)
        one.root, one.kind, one.config, one.options, one.work = self.dir / 'App', 'swift', 'Debug', Namespace(**{'jobs': 1, 'ios': None, **options}), self.dir / 'work'
        return one

    def info(self, files):
        kit, flb.KIT = flb.KIT, self.kit()
        self.addCleanup(setattr, flb, 'KIT', kit)
        return self.project(files).info('App')

    def test_the_information_list(self):
        info = self.info({'App.swift': 'import SwiftUI\n@main\nstruct A: App {}\n', 'Info.plist': plistlib.dumps({'CFBundleIdentifier': 'my.app', 'MinimumOSVersion': '18.0'})})
        self.assertEqual((info['CFBundleIdentifier'], info['MinimumOSVersion'], info['CFBundleExecutable'], info['DTSDKName']), ('my.app', '18.0', 'App', 'iphonesimulator27.3'))
        self.assertIn('UIApplicationSceneManifest', info)

    def test_an_older_ios_than_the_list_says(self):
        kit, flb.KIT = flb.KIT, self.kit()
        self.addCleanup(setattr, flb, 'KIT', kit)
        for said, asked, made in (('27.0', '26.5', '26.5'), ('18.0', '26.5', '18.0'), ('27.0', None, '27.0')):
            one = self.project({'App.swift': '', 'Info.plist': plistlib.dumps({'MinimumOSVersion': said})}, ios=asked)
            self.assertEqual(one.info('App')['MinimumOSVersion'], made)

    def test_a_package_that_names_a_newer_ios(self):
        kit, flb.KIT = flb.KIT, self.kit()
        self.addCleanup(setattr, flb, 'KIT', kit)
        self.stand_in(flb.KIT / 'swift/usr/bin/swift', 'print(%r)' % json.dumps({'platforms': [{'platformName': 'ios', 'version': '27.0'}], 'products': [], 'targets': []}))
        one = self.project({'Package.swift': ''}, ios='26.5', target=None)
        one.kind, one.base = 'package', dict(os.environ)
        one.jobs = 1
        with self.assertRaisesRegex(flb.Fail, r'Write \.iOS\("26\.5"\) there'):
            one.package()

    def test_an_app_without_scenes_gets_none(self):
        self.assertNotIn('UIApplicationSceneManifest', self.info({'App.swift': 'import UIKit\n@main\nclass A: UIResponder, UIApplicationDelegate {}\n'}))

    def test_a_list_with_build_settings(self):
        with self.assertRaisesRegex(flb.Fail, r'write the values'):
            self.info({'App.swift': '', 'Info.plist': plistlib.dumps({'CFBundleName': '$(PRODUCT_NAME)'})})

    def test_resources_come_from_the_project(self):
        self.file('App/A.swift'), self.file('App/Shared/b.txt', 'b'), self.file('beside.txt', 'x')
        (self.dir / 'App/Resources').mkdir()
        (self.dir / 'App/Resources/b.txt').symlink_to('../Shared/b.txt')
        one = flb.Project(self.dir / 'App', Namespace(config='Debug', target=None, jobs=1, ios=None))
        self.assertEqual(one.environment()['FL_STORE'], str(flb.cache() / 'compiled'))
        one.work = self.dir / 'work'
        one.work.mkdir()
        app = one.bundle(self.file('program', 'x'), 'App', {})
        self.assertEqual(((app / 'b.txt').read_text(), (app / 'b.txt').is_symlink()), ('b', False))
        self.file('App/Art.xcassets/x.dataset/Contents.json', '{}')
        for link, target in (('App/Resources/c.txt', '../../beside.txt'), ('App/Shared/c.txt', '../../beside.txt'), ('App/Resources/all', '../..'), ('App/Shared/back', '..'), ('App/Art.xcassets/x.dataset/c', '../../../beside.txt')):
            (self.dir / 'App/Resources/shared').symlink_to('../Shared')
            (self.dir / link).symlink_to(target)
            with self.subTest(link), self.assertRaisesRegex(flb.Fail, 'a folder that it lies in' if link.endswith('back') else 'leads out of the project'):
                one.bundle(self.dir / 'program', 'App', {})
            (self.dir / link).unlink(), (self.dir / 'App/Resources/shared').unlink()

    def test_sources_and_the_information_list_come_from_the_project(self):
        self.file('beside.txt', 'x')
        one = self.project({'A.swift': '', 'Shared/b.txt': ''})
        for link, target in (('Info.plist', '../beside.txt'), ('B.swift', '../beside.txt'), ('Shared/C.swift', '../../beside.txt')):
            (self.dir / 'App' / link).symlink_to(target)
            with self.subTest(link), self.assertRaisesRegex(flb.Fail, '%s is a link that leads out of the project' % link):
                one.folder()
            (self.dir / 'App' / link).unlink()

    def test_which_files_count(self):
        one = self.project({'a.swift': '', 'Views/b.swift': '', 'Tests/c.swift': '', '.build/d.swift': ''})
        self.assertEqual([path.name for path in one.sources()], ['b.swift', 'a.swift'])


class WhatABuildSays(unittest.TestCase):
    def heard(self, *lines):
        one = flb.listen.Listener()
        return [said for said in (one.hear(line if isinstance(line, str) else json.dumps(line)) for line in lines) if said]

    def test_the_key_of_a_string_catalog_stays_with_what_is_said_of_it(self):
        place = {'path': '/a/Words.xcstrings', 'identifier': 'en:%lld left|==|substitutions.parts'}     # the engine takes it out of a warning, and leaves it in an error
        self.assertEqual(self.heard({'kind': 'warning', 'location': place, 'message': 'Never referenced'}, {'kind': 'error', 'location': {'path': '/a/Words.xcstrings'}, 'message': 'Bad (ko: a|==|device.other)'}),
                         [(False, '/a/Words.xcstrings: warning: Never referenced (en: %lld left, substitutions.parts)'), (True, '/a/Words.xcstrings: error: Bad (ko: a, device.other)')])

    def test_plain_lines(self):
        self.assertEqual(self.heard('Compiling a.swift\n', '/a.swift:3:1: error: cannot find x in scope\n', '/a.swift:4:1: warning: unused\n', 'error: build failed\n',
                                    "warning: '--build-system native' has been deprecated and will be removed\n",
                                    'warning: --multiroot-data-file is an *unsupported* option which can be removed at any time; do not rely on it\n',
                                    'ld64.lld: warning: /kit/sdk/iphonesimulator27.3/libclang_rt.iossim.a(os_version_check.o) has version 27.3.0, which is newer than target minimum of 18.0.0\n'),
                         [(True, '/a.swift:3:1: error: cannot find x in scope'), (False, '/a.swift:4:1: warning: unused')])

    def test_events(self):
        self.assertEqual(self.heard({'kind': 'taskStarted', 'id': 7, 'executionDescription': 'Copy Logo.png'}, {'kind': 'error', 'locationContext': {'taskID': 7}, 'message': "The file doesn't exist."}),
                         [(True, "error: Copy Logo.png: The file doesn't exist.")])
        self.assertEqual(self.heard({'kind': 'taskStarted', 'taskID': 7, 'executionDescription': 'Run script Say'}, {'kind': 'taskOutput', 'taskID': 7, 'data': 'no such tool\n'},
                                    {'kind': 'taskComplete', 'taskID': 7, 'result': 'failed'}), [(True, 'error: Run script Say failed:\n  no such tool')])

    def test_a_tool_that_is_not_there_yet_in_one_sentence(self):
        said = 'error: Metal shaders (.metal) cannot be built on Linux with this version of flb'
        self.assertEqual(self.heard({'kind': 'error', 'message': "The command `(cd / && env -i /kit/swb/bin/metal --version)` exited with status 69. The command's standard error was:\n\n%s\n" % said}), [(True, said)])
        # As the engine tells it of a file: first that the program left no diagnostics, which is nothing to know
        lost = 'Could not read serialized diagnostics file: Error Domain=NSCocoaErrorDomain Code=260 "The file doesn\u2019t exist."'
        self.assertEqual(self.heard({'kind': 'taskStarted', 'id': 43, 'executionDescription': 'Compile A.metal'}, {'kind': 'warning', 'location': {'path': '/m/A.dia'}, 'locationContext': {'taskID': 43}, 'message': lost},
                                    {'kind': 'taskOutput', 'taskID': 43, 'data': said + '\n'}, {'kind': 'taskComplete', 'id': 43, 'result': 'failed'}), [(True, said + ' (Compile A.metal)')])
        # a script's lines come as events too, without the word in front
        self.assertEqual(self.heard({'kind': 'taskStarted', 'id': 4, 'executionDescription': 'Run it'}, {'kind': 'error', 'locationContext': {'taskID': 4}, 'message': said[7:]},
                                    {'kind': 'taskOutput', 'taskID': 4, 'data': said + '\n'}, {'kind': 'taskComplete', 'id': 4, 'result': 'failed'}), [(True, said + ' (Run it)')])

    def test_what_to_do_when_a_tool_is_not_there_yet(self):
        for command, there in ((['sh', ROOT / 'swb/bin/not-yet'], True), (['sh', '-c', 'echo "a.m: error: no such thing"; exit 1'], False)):
            with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stderr(io.StringIO()), self.assertRaises(flb.Fail) as told:
                flb.run(command, folder + '/log')
            self.assertEqual(('on a Mac' in str(told.exception), 'All it said: ' + folder in str(told.exception)), (there, True), told.exception)

    def test_a_step_with_a_warning_says_why_it_failed(self):
        self.assertEqual(self.heard({'kind': 'taskStarted', 'taskID': 4, 'executionDescription': 'Compile A'}, {'kind': 'warning', 'message': 'no record', 'locationContext': {'taskID': 4}},
                                    {'kind': 'taskOutput', 'taskID': 4, 'data': 'not on Linux\n'}, {'kind': 'taskComplete', 'taskID': 4, 'result': 'failed'}),
                         [(False, 'warning: Compile A: no record'), (True, 'error: Compile A failed:\n  not on Linux')])

    def test_a_step_that_was_only_stopped(self):
        trace = 'Traceback (most recent call last):\n  File "/kit/swb/bin/derq", line 1, in <module>\nKeyboardInterrupt\n'
        for said, count in ((trace, 0), ('Fatal Python error: init_sys_streams: no way\n' + trace, 0), ('a.xib: error: no such colour\n' + trace, 1), ('Traceback\nValueError\n', 1)):
            self.assertEqual(len(self.heard({'kind': 'taskOutput', 'taskID': 7, 'data': said}, {'kind': 'taskComplete', 'taskID': 7, 'result': 'failed'})), count, said)

    def test_a_question_to_a_list_is_no_error(self):
        said = 'Info.plist: Could not extract value, error: No value at that key path or invalid key path: NSBonjourServices'
        start, event = {'kind': 'taskStarted', 'taskID': 7, 'executionDescription': 'Thin Binary'}, {'kind': 'error', 'locationContext': {'taskID': 7}, 'message': said}
        out = {'kind': 'taskOutput', 'taskID': 7, 'data': said + '\n'}
        self.assertEqual(self.heard(start, event, out, {'kind': 'taskComplete', 'taskID': 7, 'result': 'succeeded'}), [])
        told = self.heard(start, event, out, {'kind': 'taskComplete', 'taskID': 7, 'result': 'failed'})  # the step failed: all its words
        self.assertEqual([(bad, said in line) for bad, line in told], [(True, True)])

    def test_an_error_is_not_told_twice(self):
        self.assertEqual(self.heard({'kind': 'taskStarted', 'taskID': 7}, {'kind': 'taskOutput', 'taskID': 7, 'data': 'a.swift:1:1: error: bad\n'},
                                    {'kind': 'error', 'location': {'path': 'a.swift', 'line': 1, 'column': 1}, 'locationContext': {'taskID': 7}, 'message': 'bad'},
                                    {'kind': 'taskComplete', 'taskID': 7, 'result': 'failed'}), [(True, 'a.swift:1:1: error: bad')])
        # Swift's driver: the error belongs to a part of the step, and the step says it again with its whole command
        self.assertEqual(self.heard({'kind': 'taskStarted', 'id': 52, 'executionDescription': 'Emitting module for App'}, {'kind': 'taskStarted', 'id': 59, 'parentID': 52, 'executionDescription': 'Compile'},
                                    {'kind': 'error', 'location': {'path': 'a.swift', 'line': 1}, 'locationContext': {'taskID': 59}, 'message': 'bad'}, {'kind': 'taskComplete', 'id': 59, 'result': 'failed'},
                                    {'kind': 'taskOutput', 'taskID': 52, 'data': 'a.swift:1:1: error: bad\nFailed frontend command:\n/kit/swift-frontend -o x\n'},
                                    {'kind': 'taskComplete', 'id': 52, 'result': 'failed'}), [(True, 'a.swift:1: error: bad')])

    def failed(self, said, name='Run it'):
        """what is told of a step that said this and failed"""
        return [text for _, text in self.heard({'kind': 'taskStarted', 'id': 1, 'executionDescription': name}, *({'kind': 'taskOutput', 'taskID': 1, 'data': part} for part in (said[:9], said[9:])),
                                               {'kind': 'taskComplete', 'id': 1, 'result': 'failed'})]

    def test_only_what_a_person_needs_of_a_failed_step(self):
        command = 'Failed frontend command:\n/kit/clang -Wno-error=x -c %s\n' % ('a.m ' * 3000)
        self.assertEqual(self.failed('a.m: no such thing\n' + command), ['error: Run it failed:\n  a.m: no such thing'])
        trace = 'Fatal Python error: init_import_site: no\nTraceback (most recent call last):\n  File "x", line 1\nKeyboardInterrupt\n'
        self.assertEqual(self.failed(trace + command), [], 'the long command does not push the interruption out of sight')
        self.assertEqual(self.failed('\x1b[36m\x1b[1m[Codegen]\x1b[0m Done.\x1b[0m\ncp: no\n'), ['error: Run it failed:\n  [Codegen] Done.\n  cp: no'])
        java = 'Exception in thread "main" java.net.UnknownHostException: services.example.org\n' + ''.join('\tat java.base/sun.nio.ch.Socket.<init>(Socket.java:%d)\n' % n for n in range(40))
        self.assertEqual(self.failed(java), ['error: Run it failed:\n  Exception in thread "main" java.net.UnknownHostException: services.example.org'])
        self.assertEqual(self.failed('[!] No such pod\n' + ''.join("/kit/a.rb:%d:in `block (2 levels) in b'\n" % n for n in range(40))), ['error: Run it failed:\n  [!] No such pod'])
        gradle = '* What went wrong:\nCould not build it.\n> No route\n\n* Try:\n> Run with --scan\n\nBUILD FAILED in 5s\n'
        self.assertEqual(self.failed(gradle), ['error: Run it failed:\n  Could not build it.\n  > No route'])
        script = "* Where:\nBuild file '/p/build.gradle.kts' line: 8\n\n* What went wrong:\nScript compilation error:\n\n  Line 8: baseNam = 1\n          ^ Unresolved reference 'baseNam'.\n\n1 error\n\n* Try:\n> Run\n"
        wanted = ["error: Run it failed:\n  Build file '/p/build.gradle.kts' line: 8\n  Script compilation error:\n    Line 8: baseNam = 1\n            ^ Unresolved reference 'baseNam'.\n  1 error"]
        self.assertEqual(self.failed(script), wanted)
        guess = {'kind': 'error', 'message': 'Script compilation error:', 'locationContext': {'taskID': 9}}         # the engine's, of the one line with that word
        self.assertEqual(self.heard({'kind': 'taskStarted', 'id': 9, 'executionDescription': 'Run it'}, guess, {'kind': 'taskOutput', 'taskID': 9, 'data': script}, {'kind': 'taskComplete', 'id': 9, 'result': 'failed'}), [(True, wanted[0])])
        self.assertEqual(self.failed('no ' + 'x' * 5000), ['error: Run it failed:\n  no %s ...' % ('x' * 597)])
        dart = self.failed("lib/a.dart:1:8: Error: Error when reading 'lib/b.dart': No such file\n" + 'more\n' * 20)[0].splitlines()
        self.assertEqual(dart[1:4], ["  lib/a.dart:1:8: Error: Error when reading 'lib/b.dart': No such file", '  ...', '  more'])
        early = self.failed('x.y: error: no input\n' + 'more\n' * 20)[0].splitlines()
        self.assertEqual((early[1:4], len(early)), (['  x.y: error: no input', '  ...', '  more'], 18))
        many = self.failed('no\n', 'Compiling ' + ', '.join('File%d.swift' % n for n in range(300)))[0].splitlines()[0]
        self.assertTrue(many.endswith('.swift and others failed:') and len(many) < 200, many)

    def test_a_step_that_failed_without_a_word(self):
        records = ({'kind': 'taskStarted', 'id': 8, 'ruleInfo': 'ExecuteExternalTool /kit/ld.lld -version_details', 'executionDescription': 'Discovering version info'}, {'kind': 'taskComplete', 'id': 8, 'result': 'failed'},
                   {'kind': 'taskStarted', 'id': 9, 'executionDescription': 'Run it'}, {'kind': 'taskComplete', 'id': 9, 'result': 'failed'})
        self.assertEqual(self.heard(*records), [])
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stderr(io.StringIO()) as said, self.assertRaises(flb.Fail):
            flb.run([sys.executable, '-c', 'print("engine started\\n88"); print(%r); raise SystemExit(1)' % '\n'.join(map(json.dumps, records))], folder + '/log')
        self.assertEqual(said.getvalue().splitlines()[:2], ['engine started', 'error: Run it failed and did not say why'])


class Phone(Case):
    """The phone is a stand-in that keeps its state in a file."""
    DOES = '''
import os, re
state, words = %r, sys.argv[3:]
now = json.load(open(state)) if os.path.exists(state) else {'state': 'stopped'}
answer = {'ok': True}
if words[0] == 'status': answer = {**now, 'ok': True}
elif words[0] == 'up':
    if 'fails' in now: answer.update(ok=False, error=now['fails'], message='it did not start')
    now = {'state': 'ready', 'session': 's%%d' %% (now.get('n', 0) + 1), 'n': now.get('n', 0) + 1}; answer['session'] = now['session']; now['given'] = sys.stdin.read() if '--secrets' in words else None
elif words[0] == 'logs': answer['lines'] = [line for line in now.get('log', []) if re.search(words[words.index('--grep') + 1], line)]
elif words[0] == 'down': now = {'state': 'stopped', 'n': now.get('n', 0)}
elif words[0] == 'relaunch' and now.get('stuck'): answer = {'ok': False, 'message': 'it did not answer'}
json.dump(now, open(state, 'w'))
print('a line that is no answer')
print(json.dumps(answer))
'''

    def setUp(self):
        super().setUp()
        self.phone = self.stand_in(self.dir / 'bin/frostline', self.DOES % str(self.dir / 'state.json'))
        environment = unittest.mock.patch.dict('os.environ', {'FROSTLINE': str(self.phone), 'FLB_CACHE': str(self.dir)})
        environment.start()
        self.addCleanup(environment.stop)

    def did(self):
        return [words[2] for words in self.said(self.phone) if words[2] != 'app']

    def test_the_first_time_and_after_an_edit(self):
        self.assertEqual(flb.show('/a.app', 'a-1', 'flb'), 'started')
        self.assertEqual(flb.show('/a.app', 'a-1', 'flb'), 'updated')
        self.assertEqual(self.did(), ['status', 'up', 'status', 'relaunch'])
        self.assertEqual(self.said(self.phone)[1], ['--device', 'flb', 'app', 'add', '/a.app', '--name', 'a-1', '--no-warm', '--json'])
        self.assertEqual(self.said(self.phone)[2], ['--device', 'flb', 'up', 'a-1', '--dev', '--minutes', '60', '--json'])
        self.assertEqual(self.said(self.phone)[4:], [self.said(self.phone)[1], ['--device', 'flb', 'relaunch', '--app', 'a-1', '--until', 'ready', '--json']])

    def test_an_app_with_arguments_starts_anew(self):
        for _ in range(2):
            self.assertEqual(flb.show('/a.app', 'a-1', 'flb', ['--one=1', '--two']), 'started')
        self.assertEqual(self.did(), ['status', 'up', 'status', 'down', 'up'])
        self.assertEqual(self.said(self.phone)[2][-3:], ['--app-arg=--one=1', '--app-arg=--two', '--json'])

    def test_an_app_with_arguments_after_one_without(self):
        flb.show('/a.app', 'a-1', 'flb')
        self.assertEqual(flb.show('/a.app', 'a-1', 'flb', ['--one=1']), 'started')
        self.assertEqual(self.did(), ['status', 'up', 'status', 'down', 'up'])

    def test_the_app_after_one_with_arguments_starts_anew_too(self):
        """`frostline relaunch` gives an app the arguments of the start before"""
        flb.show('/a.app', 'a-1', 'flb', ['--one=1'])
        self.assertEqual([flb.show('/a.app', 'a-1', 'flb') for _ in range(2)], ['started', 'updated'])
        self.assertEqual(self.did(), ['status', 'up', 'status', 'down', 'up', 'status', 'relaunch'])
        self.assertFalse([word for word in self.said(self.phone)[6] if 'app-arg' in word])

    def test_the_variables_of_an_app(self):
        """They go the way of a key, so that no command shows a value"""
        flb.show('/a.app', 'a-1', 'flb', ['--one=1'], {'A': 'yes', 'B': 'no'})
        self.assertEqual(self.said(self.phone)[2][-6:], ['--app-arg=--one=1', '--secrets', '-', '--secret-env=A=A', '--secret-env=B=B', '--json'])
        self.assertEqual(json.loads(json.loads((self.dir / 'state.json').read_text())['given']), {'A': 'yes', 'B': 'no'})

    LISTENING = 'Runner[2:3] flutter: The Dart VM service is listening on http://127.0.0.1:8123/aB3_-x9=/'

    def test_the_address_of_a_dart_vm(self):
        log = ['Runner[2:3] GET http://127.0.0.1:8123/another=/', self.LISTENING, 'x listening on http://127.0.0.1:81230/other=/', 'Runner[2:3] flutter: Observatory listening on http://127.0.0.1:8124/old=/']
        self.file('state.json', json.dumps({'state': 'ready', 'log': log}))
        self.assertEqual([flb.said_address('flb', port) for port in (8123, 8124)], ['http://127.0.0.1:8123/aB3_-x9=/', 'http://127.0.0.1:8124/old=/'])
        with self.assertRaisesRegex(flb.Fail, 'did not say the address'):
            flb.said_address('flb', 8125, seconds=0)

    def test_the_phone_ends_with_the_tool_that_stays(self):
        def stops():
            raise KeyboardInterrupt

        def stay(does):
            tool = unittest.mock.Mock(stay=unittest.mock.Mock(side_effect=lambda address: does()), port=8123)
            try:
                return flb.stay(tool, 'flb')
            finally:
                tool.stay.assert_called_once_with('http://127.0.0.1:8123/aB3_-x9=/')
        for number in (signal.SIGTERM, signal.SIGHUP):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        for ends, want in ((lambda: 3, None), (stops, KeyboardInterrupt), (lambda: os.kill(os.getpid(), signal.SIGHUP), SystemExit), (lambda: os.kill(os.getpid(), signal.SIGTERM), SystemExit)):
            self.file('state.json', json.dumps({'state': 'ready', 'log': [self.LISTENING]}))
            with contextlib.redirect_stderr(io.StringIO()) as said:
                if want:
                    with self.assertRaises(want):
                        stay(ends)
                else:
                    self.assertEqual(stay(ends), 3)
            self.assertEqual(self.did()[-1], 'down')
            self.assertIn('the phone flb has ended', said.getvalue())
        for answer, want in (({'message': 'no answer'}, 'the phone flb did not end (no answer). End it: frostline --device flb down'), ({'error': 'no-session', 'message': 'none'}, 'the phone flb has ended')):
            self.stand_in(self.phone, 'print(json.dumps(%r))' % {'ok': False, 'lines': [self.LISTENING], **answer})
            with contextlib.redirect_stderr(io.StringIO()) as said:
                stay(lambda: 0)
            self.assertIn(want, said.getvalue())

    def test_the_phone_ends_when_the_app_says_no_address(self):
        self.file('state.json', json.dumps({'state': 'ready'}))
        with contextlib.redirect_stderr(io.StringIO()), unittest.mock.patch.object(flb.time, 'monotonic', side_effect=[0, 1000]), self.assertRaisesRegex(flb.Fail, 'did not say the address'):
            flb.stay(unittest.mock.Mock(port=8123), 'flb')
        self.assertEqual(self.did(), ['logs', 'down'])

    def test_the_phone_of_an_app_that_ended_at_its_start(self):
        self.file('state.json', json.dumps({'state': 'stopped', 'fails': 'launch-failed'}))
        with self.assertRaisesRegex(flb.Fail, 'it did not start'):
            flb.show('/a.app', 'a-1', 'flb')
        self.assertEqual(flb.show('/a.app', 'a-1', 'flb'), 'updated')      # the person has mended the app

    def test_a_phone_that_somebody_else_started_in_the_same_moment(self):
        self.file('state.json', json.dumps({'state': 'stopped', 'fails': 'device-busy'}))
        for said in ('it did not start', 'flb did not start it'):
            with self.assertRaisesRegex(flb.Fail, said):
                flb.show('/a.app', 'a-1', 'flb')

    def test_a_phone_of_somebody_else_is_left_alone(self):
        self.file('state.json', json.dumps({'state': 'ready', 'session': 'theirs'}))
        with self.assertRaisesRegex(flb.Fail, 'flb did not start it'):
            flb.show('/a.app', 'a-1', 'flb')
        self.assertEqual(self.did(), ['status'])

    def test_a_phone_that_does_not_take_the_app(self):
        flb.show('/a.app', 'a-1', 'flb')
        self.file('state.json', json.dumps({**json.loads((self.dir / 'state.json').read_text()), 'stuck': True}))
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(flb.show('/a.app', 'a-1', 'flb'), 'started')
        self.assertIn('it did not answer', said.getvalue())
        self.assertEqual(self.did()[2:], ['status', 'relaunch', 'down', 'up'])

    def test_two_projects_whose_apps_have_one_file_name(self):
        for one in ('one/App', 'two/.App'):                                 # an entry may not begin with a dot
            self.file(one + '.xcodeproj/x')
        with unittest.mock.patch.object(flb.Project, 'build', lambda project: Path('/%s/Runner.app' % project.root.parent.name)), unittest.mock.patch.object(flb, 'BKIT', Path(__file__)), \
             unittest.mock.patch.object(flb, 'readable'), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            for folder, target in (('one', None), ('two', None), ('one', 'Other App')):
                self.file('state.json', '{"state": "stopped"}')
                flb.command_run(Namespace(path=str(self.dir / folder), config='Debug', target=target, jobs=None, ios=None, hot=False, device='flb', metro=8081))
        added = [words[4:7] for words in self.said(self.phone) if words[2] == 'app']
        self.assertEqual([words[0] for words in added], ['/one/Runner.app', '/two/Runner.app', '/one/Runner.app'])
        self.assertEqual([words[2] for words in added if not re.fullmatch(r'[A-Za-z0-9][\w.-]*', words[2], re.ASCII)], [])
        self.assertEqual(len({words[2] for words in added}), 3)
        self.assertEqual([words[3] for words in self.said(self.phone) if words[2] == 'up'], [words[2] for words in added])

    def test_an_app_with_its_javascript_inside_asks_for_no_metro(self):
        self.file('App/package.json', '{"dependencies": {"react-native": "1"}}')
        self.file('App/ios/App.xcodeproj/x')
        with unittest.mock.patch.object(flb, 'build', lambda options: (flb.Project(options.path, options), Path('/App.app'), 1.0)), \
             unittest.mock.patch.object(flb, 'metro') as metro, unittest.mock.patch.object(flb, 'show_with_metro', return_value='started') as with_metro, \
             contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            for config, asked in (('Release', 0), ('Debug', 1)):
                self.file('state.json', '{"state": "stopped"}')
                flb.command_run(Namespace(path=str(self.dir / 'App'), config=config, target=None, jobs=None, ios=None, hot=False, device='flb', metro=8081))
                self.assertEqual((metro.call_count, with_metro.call_count), (asked, asked))
        self.assertEqual([words[4] for words in self.said(self.phone) if words[2] == 'app'], ['/App.app'])

    def test_a_run_ends_with_the_ways_to_look_at_the_app(self):
        self.file('App/x.swift')
        with unittest.mock.patch.object(flb, 'build', lambda options: (flb.Project(options.path, options), Path('/App.app'), 1.0)), unittest.mock.patch.object(flb, 'show', return_value='started'), \
             contextlib.redirect_stderr(io.StringIO()) as said, contextlib.redirect_stdout(io.StringIO()) as out:
            flb.command_run(Namespace(path=str(self.dir / 'App'), config='Debug', target=None, jobs=None, ios=None, device='demo', metro=8081, hot=False))
        self.assertIn('see and use it in a browser: frostline --device demo view\n', said.getvalue())
        self.assertEqual(out.getvalue(), '/App.app\n')

    def test_an_app_that_frostline_does_not_take(self):
        self.stand_in(self.phone, "print(json.dumps({'ok': sys.argv[3] != 'app', 'message': 'no room', 'next': 'make some'}))")
        with self.assertRaisesRegex(flb.Fail, 'frostline app add` failed: no room\nmake some'):
            flb.show('/a.app', 'a-1', 'flb')

    def test_an_app_that_ends_itself_says_why(self):
        why = "*** Terminating app due to uncaught exception 'Key', reason: 'the key is not set'"
        self.stand_in(self.phone, 'print(json.dumps({"ok": True, "state": "stopped"} if {"status", "app"} & set(sys.argv) else {"ok": True, "lines": [%r]} if "logs" in sys.argv else {"ok": False, "message": "app exited"}))' % why)
        with self.assertRaises(flb.Fail) as told:
            flb.show('/a.app', 'a', 'flb')
        self.assertEqual(str(told.exception), 'the phone did not start: app exited\nThe app said: ' + why)

    def test_no_frostline(self):
        with unittest.mock.patch.dict('os.environ', {'FROSTLINE': str(self.dir / 'nobody')}), self.assertRaisesRegex(flb.Fail, 'not installed'):
            flb.show('/a.app', 'a-1', 'flb')


class Where(Case):
    def test_a_home_that_is_closed(self):
        home, shared = self.dir / 'home', self.dir / 'tmp'
        home.mkdir()
        shared.mkdir()
        with unittest.mock.patch.dict('os.environ', {'HOME': str(home)}), unittest.mock.patch.object(flb, 'OPEN', shared):
            os.environ.pop('FLB_CACHE', None)
            with unittest.mock.patch.object(flb, 'enterable', return_value=True):
                self.assertEqual(flb.cache(), home / '.cache/flb')
            home.chmod(0o700)
            self.assertEqual(flb.cache().parent, shared)
            made = flb.cache()
            made.rmdir()
            made.symlink_to(home)
            with self.assertRaisesRegex(flb.Fail, 'belongs to somebody else'):
                flb.cache()

    def test_an_app_that_the_service_cannot_read(self):
        self.dir.chmod(0o700)
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertFalse(flb.readable(self.dir / 'a.app'))
        self.assertIn('is closed to other accounts', said.getvalue())



class OtherPeoplesWarnings(Case):
    def test_they_are_counted(self):
        lines = ['/p/App/ios/Pods/One/a.m:1:2: warning: one', '/p/App/node_modules/x/b.mm:3:4: warning: two', '/c/dd/Build/Products/Debug-iphonesimulator/XCFrameworkIntermediates/R/c.h:5:6: warning: three',
                 "warning: Run script build phase '[CP-User] [Hermes] Replace Hermes' will be run",
                 "warning: Run custom shell script '[Expo] Configure project': The @ExpoModule class 'CoreModule' is internal",
                 '/h/.pub-cache/hosted/pub.dev/x-1.0/ios/x.m:1:2: warning: five', '/c/dd/Build/Products/Release-iphonesimulator/main.jsbundle:9:1: warning: the variable "Blob" was not declared', '/c/dd/Build/Products/Debug-iphonesimulator/Expo/Expo.swiftmodule/arm64-apple-ios-simulator.swiftmodule:1:1: warning: a type moved', '/p/App/ios/App/d.m:7:8: warning: ours', '/p/App/ios/Pods/One/a.m:1:2: error: four',
                 "warning: Generate My App.app.dSYM for My App: (arm64)  could not find symbol '_f' in object file '/c/dd/My App.LinkFileList.merged.a(f.o)'",
                 'warning: Generate My App.app.dSYM for My App: (arm64)  skipping debug map object with duplicate name and timestamp: 1970-01-01 00:00:00.0 /c/dd/a(f.o)', 'warning: Generate My App.app.dSYM for My App: something else']
        command = self.stand_in(self.dir / 'tool', 'print(%r)' % '\n'.join(lines))
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            flb.run([command], self.dir / 'log')
        self.assertEqual(said.getvalue().splitlines(), [lines[8], lines[9], lines[12], 'flb: 8 warnings are about code of pods and packages: %s' % (self.dir / 'log'),
                                                         'flb: 2 warnings are about what a .dSYM leaves out: %s' % (self.dir / 'log')])
        self.assertEqual((self.dir / 'log').read_text().splitlines(), lines)


class WithoutAnError(Case):
    def test_the_last_words_and_no_trace(self):
        """as `pod install` ends when a Podfile stops with a message of its own"""
        text, said = '[!] An error in a hook.\n\nThe engine must exist\n\n' + ''.join("/kit/a.rb:%d:in `block (2 levels) in b'\n" % n for n in range(40)), io.StringIO()
        with contextlib.redirect_stderr(said), self.assertRaises(flb.Fail):
            flb.run([self.stand_in(self.dir / 'tool', 'print(%r); sys.exit(1)' % text)], self.dir / 'log')
        self.assertEqual(said.getvalue().split(), text.partition('/kit')[0].split())


class WithoutRust(Case):
    def test_the_way_to_get_it(self):
        for line, wanted in (('rustup not found in PATH.', True), ('sh: 3: cargo: not found', True), ('build.sh: line 7: cargo: command not found', True), ('error: cargo is late', False)):
            said = io.StringIO()
            with self.subTest(line), contextlib.redirect_stderr(said), self.assertRaises(flb.Fail):
                flb.run([self.stand_in(self.dir / 'tool', 'print(%r); sys.exit(1)' % line)], self.dir / 'log')
            self.assertEqual('rustup target add aarch64-apple-ios-sim' in said.getvalue(), wanted, line)


if __name__ == '__main__':
    unittest.main()
