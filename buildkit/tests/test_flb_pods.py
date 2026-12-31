"""The command flb with a project that has a Podfile, and with React Native and Expo. CocoaPods, compilers, npx and phone are stand-ins."""
import contextlib
import json
import os
import shutil
import socket
import sys
import threading
from pathlib import Path

from support import ROOT, Case, load, unittest
from test_flb import Command, flb

# a compiler whose program is a macro plugin that says one thing to every question
COMPILES = """
out = sys.argv[sys.argv.index('-o') + 1]
with open(out, 'w') as made: made.write('#!/bin/sh\\ncat > /dev/null; echo %s')
import os; os.chmod(out, 0o755)"""


class Pods(Command):
    """The order of the steps, with stand-ins for pod, node and bkit"""
    MADE = """
import os
os.makedirs('Pods/Pods.xcodeproj', exist_ok=True); os.makedirs('App.xcworkspace', exist_ok=True)
open('Pods/Pods.xcodeproj/project.pbxproj', 'w').write('')
open('App.xcworkspace/contents.xcworkspacedata', 'w').write('<FileRef location="group:Pods/Pods.xcodeproj">')
open('Podfile.lock', 'w').write('PODS: 1'); open('Pods/Manifest.lock', 'w').write('PODS: 1')"""
    BUILT = """
import os
work = sys.argv[4]; app = work + '/dd/Build/Products/Debug-iphonesimulator/App.app'
os.makedirs(app, exist_ok=True); open(app + '/Info.plist', 'w').write('x'); open(work + '/product.json', 'w').write('{"name": "App.app"}')"""

    def setUp(self):
        super().setUp()
        self.file('kit/RELEASE', '999.0.0')                      # never older than a Frostline on the machine that runs the tests
        self.pod, self.bkit = self.stand_in(self.dir / 'kit/bin/pod', self.MADE), self.stand_in(self.dir / 'kit/bin/bkit', self.BUILT)
        (self.dir / 'kit/swb').symlink_to(ROOT / 'swb')
        for part in {part for parts in flb.PARTS.values() for part in parts}:
            self.file('kit/' + part)

    def build(self, *words, code=0, **env):
        """(how often `pod install` ran so far, what flb said)"""
        done = self.flb('build', *words, '--target', 'App', code=code, **env)
        return len(self.said(self.pod)), done.stderr

    def test_what_an_install_writes_again_with_the_same_content_keeps_its_time(self):
        self.stand_in(self.pod, self.MADE + """
os.makedirs('build/generated/ios/rnthing', exist_ok=True)
open('build/generated/ios/rnthing/Props.h', 'w').write('same')
open('build/generated/ios/Modules.mm', 'w').write(open('Podfile').read())
sys.exit('stop' in open('Podfile').read())""")
        self.file('App/Podfile', 'one')
        made = [self.dir / 'App/build/generated/ios' / name for name in ('rnthing/Props.h', 'Modules.mm')]
        for podfile, code in ('one', 0), ('two', 0), ('stop', 1):
            self.file('App/Podfile', podfile)
            for one in made:
                if one.exists():
                    os.utime(one, (1000, 1000))
            self.build('App', code=code)
            self.assertEqual([one.stat().st_mtime == 1000 for one in made], [podfile != 'one', False], podfile)

    def test_pods_are_installed_when_something_changed(self):
        self.file('App/Podfile', 'platform :ios')
        self.assertEqual(self.build('App')[0], 1)
        self.assertEqual(self.said(self.bkit)[-1][:3], ['swb', str(self.dir / 'App/App.xcworkspace'), 'App'])
        self.assertEqual(len(self.said(self.bkit)[-1]), 5, 'no setting that is for JavaScript')
        self.assertEqual(self.build('App')[0], 1)
        self.file('App/Podfile', 'platform :ios, 16')
        self.assertEqual(self.build('App')[0], 2)
        self.file('App/Podfile.lock', 'PODS: 2')                # as after `git pull`
        self.assertEqual(self.build('App')[0], 3)
        (self.dir / 'App/Pods/Manifest.lock').unlink()
        self.assertEqual(self.build('App')[0], 4)
        self.file('App/Pods/Manifest.lock', 'PODS: of another branch')
        self.assertEqual(self.build('App')[0], 5)
        self.file('kit/cocoapods.built-from', 'another CocoaPods')
        self.assertEqual(self.build('App')[0], 6)

    def test_a_kit_that_lacks_a_part(self):
        self.file('App/ios/Podfile')
        env = self.javascript('{"dependencies": {"react-native": "1"}}')
        for part in flb.PARTS['javascript']:
            (self.dir / 'kit' / part).rename(self.dir / 'away')
            self.assertRegex(self.build('App', code=1, **env)[1], r'has no %s\. .*setup\.sh again' % part)
            (self.dir / 'away').rename(self.dir / 'kit' / part)
        self.assertEqual((self.said(self.pod), self.said(self.bkit)), ([], []))
        self.build('App', **env)

    def test_a_macro_plugin_for_a_mac(self):
        self.file('App/Podfile')
        self.stand_in(self.pod, self.MADE + """
os.makedirs('Pods/Target Support Files/One', exist_ok=True)
open('Pods/Target Support Files/One/One.debug.xcconfig', 'w').write('OTHER_SWIFT_FLAGS = -load-plugin-executable "/mac/Plugin#Plugin"')""")
        self.assertIn('/mac/Plugin', self.build('App')[1])

    def macros(self, app, **target):
        """The project APP with an npm package that has its macros for a Mac alone. The package lies below a folder named .build here, and its files count all the same."""
        self.file(app + '/Podfile')
        self.file(app + '/.build/npm/package.json', '{}')
        self.file(app + '/.build/npm/apple/Package.swift', '.macro(name: "Plugin")')
        self.file(app + '/.build/npm/apple/Package.resolved', '{}')
        self.file(app + '/.build/npm/apple/Sources/Plugin/a.swift')
        self.file('kit/swift.built-from', 'swift 1')
        for name in ('libSwiftSyntax.so', 'libSwiftOdd.so', 'libOther.so', 'SwiftSyntax.swiftmodule/x'):
            self.file('kit/swift/usr/lib/swift/host/' + name)
        self.stand_in(self.pod, self.MADE + """
os.makedirs('Pods/Target Support Files/One', exist_ok=True)
open('Pods/Target Support Files/One/One.debug.xcconfig', 'w').write('OTHER_SWIFT_FLAGS = -load-plugin-executable "%s#Plugin"' % os.path.abspath('.build/npm/apple/Plugin-tool'))""")
        described = {'targets': [{'name': 'Plugin', 'type': 'macro', 'dependencies': [{'product': ['SwiftSyntaxMacros', 'swift-syntax', None, None]}, {'byName': ['SwiftCompilerPlugin', None]}],
                                  'settings': [], **target}]}
        self.swift = self.stand_in(self.dir / 'kit/swift/usr/bin/swift', """
import os
if 'dump-package' in sys.argv: print(%r); sys.exit()
made = sys.argv[sys.argv.index('--scratch-path') + 1] + '/release'; os.makedirs(made); open(made + '/Plugin-tool', 'w').write('of SwiftPM')""" % json.dumps(described))
        self.swiftc = self.stand_in(self.dir / 'kit/swift/usr/bin/swiftc', COMPILES % 'getCapabilityResult')

    def plugin(self, app):
        return Path((self.dir / app / 'Pods/Target Support Files/One/One.debug.xcconfig').read_text().split('"')[1].partition('#')[0])

    def test_macros_that_are_built_from_their_source(self):
        self.macros('App')
        for times, app, change in ((1, 'App', ''), (1, 'App', ''), (1, 'Two', ''), (2, 'App', 'another version')):
            if app == 'Two':
                self.macros('Two')
            self.file(app + '/Podfile', '# %s %s' % (times, change or len(self.said(self.pod))))           # so that the pods are installed again
            self.file(app + '/.build/npm/apple/Sources/Plugin/a.swift', change)
            said = self.build(app)[1]
            self.assertEqual(len(self.said(self.swiftc)), 2 * times)
            self.assertNotIn('minutes', said)
        self.assertNotIn('build', [words[0] for words in self.said(self.swift)])
        words = self.said(self.swiftc)[-1]
        self.assertTrue([word for word in words if word.endswith('Sources/Plugin/a.swift')])
        self.assertEqual([word for word in words if word.startswith(('-l', '-D'))], ['-DSWIFT_PACKAGE', '-lSwiftSyntax'])
        self.assertTrue(str(self.plugin('App')).startswith(str(self.dir / 'cache/macros/')))
        self.assertIn('getCapabilityResult', self.plugin('App').read_text())
        host = str(self.dir / 'kit/swift/usr/lib/swift/host')
        self.assertEqual(words[words.index('-rpath') + 2], host, 'it looks for its libraries there')
        self.assertEqual(words[words.index('-swift-version') + 1], '5')
        old = self.plugin('App')
        self.file('kit/swift.built-from', 'swift 2')                                         # as after an update of the kit: it needs that compiler's libraries
        self.build('App')
        self.assertEqual(len(self.said(self.swiftc)), 6)
        self.assertNotEqual(self.plugin('App'), old)

    def test_what_a_plugin_is_made_from(self):
        ways, folder = load('swb/pods/macros.py'), self.file('package/Package.swift').parent
        for name in ('one', 'two'):
            self.file(name + '/swift.built-from', 'swift 1')
            self.file(name + '/swift/x')
        keys = [ways.key(self.dir / 'one', folder), ways.key(self.dir / 'two', folder)]     # two kits with the same compiler: the plugin has the place of one
        for name in ('LISTENS', '__file__'):
            with unittest.mock.patch.object(ways, name, self.file('changed', name)):
                keys.append(ways.key(self.dir / 'one', folder))
        self.assertEqual(len(set(keys)), 4)
        self.assertEqual(ways.key(self.dir / 'one', folder), keys[0])

    def test_macros_that_need_more_than_the_compiler_has(self):
        for number, (target, compiler) in enumerate((({'settings': [{'tool': 'swift'}]}, None), ({'dependencies': [{'product': ['Parsing', 'other', None, None]}]}, None), ({'type': 'regular'}, None),
                                                     ({'name': 'Other'}, None), ({'dependencies': [{'target': ['Helpers', None]}]}, None), ({}, 'sys.exit(1)'), ({}, COMPILES % 'another answer'))):
            with self.subTest(target=target, compiler=compiler):
                self.macros('App', **target)
                self.file('App/Podfile', '# %d' % number)
                self.file('App/.build/npm/apple/Sources/Plugin/a.swift', str(number))
                if compiler:
                    self.stand_in(self.swiftc, compiler)
                self.assertIn('(minutes)', self.build('App')[1])
                self.assertEqual(self.plugin('App').read_text(), 'of SwiftPM')
                self.assertIn('--only-use-versions-from-resolved-file', self.said(self.swift)[-1])
        self.assertEqual(len(self.said(self.swiftc)), 1 + 2)

    def test_an_install_that_fails(self):
        self.file('App/Podfile')
        self.stand_in(self.pod, "print('[!] Unable to find a specification for `Nope`'); sys.exit(1)")
        said = self.build('App', code=1)[1]
        self.assertIn('Unable to find a specification for `Nope`', said)
        self.assertIn('pods.log', said)
        self.assertEqual(self.said(self.bkit), [])
        self.stand_in(self.pod, "print('Specs satisfying the `Cards (~> 5.0)` dependency were found, but they required a higher minimum deployment target.'); sys.exit(1)")
        self.assertRegex(self.build('App', code=1)[1], r'the build failed.*\nCards needs a newer iOS')
        self.stand_in(self.pod)
        self.assertIn('`pod install` made no workspace', self.build('App', code=1)[1])
        self.stand_in(self.pod, self.MADE + """
import shutil; shutil.copytree('App.xcworkspace', 'Two.xcworkspace')""")
        self.assertIn('has several workspaces with pods: App.xcworkspace, Two.xcworkspace', self.build('App', code=1)[1])

    def javascript(self, package, node='print(%r)', npx=''):
        self.file('App/package.json', package)
        place = str(self.dir / 'node_modules/react-native/package.json')
        self.stand_in(self.dir / 'tools/node', node % place if '%' in node else node)
        self.npx = self.stand_in(self.dir / 'tools/npx', npx)
        return {'PATH': '%s:%s' % (self.dir / 'tools', os.environ['PATH'])}

    def test_kotlin_is_not_asked_for_a_clean(self):
        self.file('App/Podfile')
        with unittest.mock.patch.object(flb.ours('kotlin.phases'), 'ready', return_value={}) as ready, unittest.mock.patch.object(flb.Project, 'pods'), unittest.mock.patch.dict(os.environ, FLB_CACHE=str(self.dir / 'cache')):
            for words, asked in (('--only', 'clean'), 0), (('--only', 'packages'), 1), ((), 2):
                one = flb.Project(self.dir / 'App', flb.the_words().parse_args(['build', str(self.dir / 'App')]))
                one.words = words
                one.build()
                self.assertEqual(ready.call_count, asked, words)
                one.held.close()

    def test_what_to_do_next_after_the_pods_is_said_once(self):
        """`pod install` has an advice of its own (pods/refused.py), so that for a build is not asked as well"""
        self.file('App/App.xcodeproj/project.pbxproj')
        self.file('App/Podfile')
        self.stand_in(self.pod, 'print("  tools/gen.sh: line 3: jq: command not found"); sys.exit(1)')
        self.assertEqual(self.build('App', code=1)[1].count('calls jq'), 1)

    def test_what_to_do_next_stands_below_a_build_that_stopped(self):
        self.file('App/App.xcodeproj/project.pbxproj')
        self.stand_in(self.bkit, 'print("  tools/gen.sh: line 3: jq: command not found"); sys.exit(1)')
        said = self.build('App', code=1)[1]
        self.assertRegex(said, r'flb: the build failed\. All it said: \S+/build\.log\nA script of the build \(gen\.sh\) calls jq, which is not on the PATH of this machine\. Install it, then build again\n$')
        self.file('App/Podfile')
        self.stand_in(self.pod, self.MADE + """
print("[!] CocoaPods did not set the base configuration of your project because your project already has a custom config set. In order for CocoaPods integration to work at all, please either set the base configurations of the target `App` to `Target Support Files/Pods-App/Pods-App.debug.xcconfig` or include the `Target Support Files/Pods-App/Pods-App.debug.xcconfig` in your build configuration (`Config/Debug.xcconfig`).")""")
        self.stand_in(self.bkit, 'print("diff: /Podfile.lock: No such file or directory"); print("error: The sandbox is not in sync with the Podfile.lock. Run \'pod install\'"); sys.exit(1)')
        self.assertIn('Write this line at the top of that file, then build again: #include? "Pods/Target Support Files/Pods-App/Pods-App.debug.xcconfig"', self.build('App', code=1)[1])

    def test_react_native(self):
        env = self.javascript('{"dependencies": {"react-native": "1"}}')
        self.assertIn('has no folder ios', self.build('App', code=1, **env)[1])
        self.file('App/ios/Podfile')
        self.assertEqual(self.build('App', **env)[0], 1)
        self.assertEqual(self.said(self.bkit)[-1][1], str(self.dir / 'App/ios/App.xcworkspace'))
        self.assertRegex('\n'.join(self.said(self.bkit)[-1][-2:]), r'^NODE_OPTIONS=--require ".*/expo-scan.js"\nHERMES_CLI_PATH=/.*/swb/pods/hermesc$')
        self.assertEqual(self.build('App', **env)[0], 1)
        self.file('App/modules/mine/ios/Mine.swift', 'a')
        self.assertEqual(self.build('App', **env)[0], 2)
        self.file('App/modules/mine/ios/Mine.swift', 'b')       # the compiler sees that by itself
        self.assertEqual(self.build('App', **env)[0], 2)
        self.assertEqual(self.said(self.npx), [])

    def test_a_new_package(self):
        """The packages lie a folder above. Pods are installed for what is native, and for a package of JavaScript only when something else changed with it."""
        env = self.javascript('{"dependencies": {"react-native": "1"}}')
        self.file('App/ios/Podfile')
        self.build('App', **env)

        def install(name, *files):
            self.file('package-lock.json', 'with ' + name)
            for file in ('package.json', *files):
                self.file('node_modules/%s/%s' % (name, file), '{"version": "1"}')
            made, said = self.build('App', **env)
            return made, 'nothing in it is for the pods' in said
        self.assertEqual(install('words'), (1, True))
        self.assertEqual(self.build('App', **env)[1].count('nothing in it is for the pods'), 0, 'it is said once')
        self.assertEqual(install('camera', 'camera.podspec'), (2, False))
        self.file('App/ios/Podfile', 'another')
        self.assertEqual(install('colours'), (3, False))
        next((self.dir / 'cache').glob('App-*/npm.json')).unlink()
        self.assertEqual(install('letters'), (4, False), 'nobody knows what was there')

    def test_the_projects_own_patches(self):
        env = self.javascript('{"dependencies": {"react-native": "1"}}')
        self.file('App/ios/Podfile')
        self.file('patches/words+1.patch', '--- a/node_modules/words/x\n+++ b/node_modules/words/x\n@@ -1 +1 @@\n-one\n+two\n')
        for text, warned in ('one\n', True), ('two\n', False):
            self.file('node_modules/words/x', text)
            self.assertEqual('warning: patches/words+1.patch is not in the package' in self.build('App', **env)[1], warned)

    def test_javascript_inside_the_app(self):
        """Every configuration that has no Debug in its name. The program that compiles it runs through qemu, and its absence is said before a long build."""
        npm, qemu = flb.ours('pods.npm'), str(self.stand_in(self.dir / 'qemu/qemu-x86_64-static').parent)
        with unittest.mock.patch('platform.machine', return_value='aarch64'):
            for config, given, lacks in (('Release', {}, True), ('Release', {'PATH': qemu}, False), ('StagingDebug', {}, False), ('Debug', {'FORCE_BUNDLING': '1'}, True), ('Beta', {'HERMES_CLI_PATH': '/mine'}, False),
                                         ('Beta', {'USE_HERMES': 'false'}, False)):
                with self.subTest(config, **given), unittest.mock.patch.dict(os.environ, {'PATH': '/nowhere', **given}, clear=True):
                    self.assertEqual('sudo apt install qemu-user-static' in (npm.ready(config) or ''), lacks)
                    self.assertIn('HERMES_CLI_PATH=' + given.get('HERMES_CLI_PATH', str(Path(npm.__file__).with_name('hermesc'))), npm.settings())

    def test_the_compiler_for_the_javascript(self):
        """It is the one of the app's own npm packages, and of the version of the pod"""
        native, pods = self.dir / 'node_modules/react-native', self.dir / 'Pods'
        self.stand_in(self.dir / 'tools/node', 'print(%r)' % str(self.dir / 'node_modules/hermes-compiler/package.json'))
        qemu = self.stand_in(self.dir / 'tools/qemu-x86_64-static')
        self.stand_in(self.dir / 'tools/uname', 'print("aarch64")')
        env = {'PATH': '%s:%s' % (self.dir / 'tools', os.environ['PATH']), 'REACT_NATIVE_PATH': str(native), 'PODS_ROOT': str(pods)}

        def compiles(code=0):
            return self.run_tool(ROOT / 'swb/pods/hermesc', '-O', 'a b', code=code, env=env).stderr
        self.assertIn('have no hermesc for Linux', compiles(1))
        self.file('node_modules/react-native/package.json', '{\n  "name": "react-native",\n  "version": "0.81.4"\n}')
        self.file('node_modules/hermes-compiler/package.json', '{\n  "version": "0.14.0"\n}')
        for package, version in (('react-native/sdks', '0.81.4'), ('hermes-compiler', '0.14.0')):       # 0.81 has the second without a program
            program = self.stand_in(self.dir / 'node_modules' / package / 'hermesc/linux64-bin/hermesc')
            self.file('Pods/Local Podspecs/hermes-engine.podspec.json', '{\n  "version": "%s"\n}' % version)
            compiles()
            self.assertEqual(self.said(qemu)[-1], [str(program), '-O', 'a b'])
        program.chmod(0o644)                                    # some package managers lose the mode: a copy of it is started
        self.stand_in(self.dir / 'tools/qemu-x86_64-static', 'import os; print(os.access(sys.argv[1], os.X_OK), file=sys.stderr)')
        self.assertEqual(compiles(), 'True\n')
        self.assertFalse(os.access(program, os.X_OK), 'the package stays as it is')
        self.file('Pods/Local Podspecs/hermes-engine.podspec.json', '{\n  "version": "0.15.0"\n}')
        self.assertIn('the pod hermes-engine is 0.15.0 and the compiler is 0.14.0', compiles(1))

    def test_a_statement_that_this_compiler_does_not_take(self):
        env = self.javascript('{"dependencies": {"react-native": "1"}}')
        self.file('App/ios/Podfile')
        with unittest.mock.patch.object(sys, 'path', [str(ROOT / 'swb'), *sys.path]):
            import pods.repairs
        one = next(one for one in pods.repairs.REPAIRS if one.pod == 'fmt')
        file, version = self.dir / 'App/ios/Pods/fmt' / one.file, '#define FMT_VERSION 110002\n'
        for changed in (1, 0, 1):                               # the third time it is there again, as after `npm ci`
            if changed:
                self.file(file, version + one.old)
            self.assertEqual(self.build('App', **env)[1].count('was written in another way'), changed)
            self.assertEqual(file.read_text(), version + one.new)
        self.assertEqual(len(self.said(self.pod)), 1)

    def test_a_project_below_a_folder_named_build(self):
        env = self.javascript('{"dependencies": {"react-native": "1"}}')
        (self.dir / 'build').mkdir()
        (self.dir / 'App').rename(self.dir / 'build/App')
        self.file('build/App/ios/Podfile')
        self.assertEqual(self.build('build/App', **env)[0], 1)
        self.file('build/App/modules/mine/ios/Mine.swift')
        self.assertEqual(self.build('build/App', **env)[0], 2)

    def test_a_project_that_shows_which_values_it_needs(self):
        env = self.javascript('{"dependencies": {"react-native": "1"}}')
        self.file('App/ios/Podfile')
        self.assertNotIn('.env', self.build('App', **env)[1])
        self.file('App/.env.example')
        self.assertIn('the project has a .env.example and no .env, ', self.build('App', **env)[1])
        self.file('App/.env.local')
        self.assertNotIn('.env', self.build('App', **env)[1])

    def test_packages_that_are_not_installed(self):
        self.file('App/ios/Podfile')
        env = self.javascript('{"dependencies": {"react-native": "1"}}', node='sys.exit(1)')
        self.assertIn('run `npm install` there first', self.build('App', code=1, **env)[1])
        self.assertEqual(self.said(self.pod), [])

    def test_no_node(self):
        env = self.javascript('{"dependencies": {"react-native": "1"}}')
        self.file('App/ios/Podfile')
        (self.dir / 'tools/node').unlink()
        for name in ('env', 'python3'):
            (self.dir / 'tools' / name).symlink_to(shutil.which(name))
        self.assertIn('Node is not on PATH', self.build('App', code=1, PATH=env['PATH'].partition(':')[0])[1])

    def test_expo_makes_the_folder_ios_once(self):
        env = self.javascript('{"dependencies": {"expo": "1", "react-native": "1"}}', npx="import os; os.makedirs('ios'); open('ios/Podfile', 'w').write(os.environ['EXPO_NO_TELEMETRY'])")
        self.build('App', **env)
        self.build('App', **env)
        self.assertEqual(self.said(self.npx), [['expo', 'prebuild', '--platform', 'ios', '--no-install']])
        self.assertEqual((self.dir / 'App/ios/Podfile').read_text(), '1', 'it sends no numbers')

    def test_expo_makes_no_folder_ios(self):
        for says, wanted in (('nothing to do', r'npx expo prebuild made no folder ios\. All it said: \S+/prebuild\.log\s*$'), ('This command requires Expo CLI.', r'(?s)made no folder ios\. .*older than SDK 46 .* expo-cli ')):
            with self.subTest(says):
                self.assertRegex(self.build('App', code=1, **self.javascript('{"dependencies": {"expo": "1", "react-native": "1"}}', npx='print(%r)' % says))[1], wanted)


class WithMetro(Case):
    """A phone that runs an app whose JavaScript comes from Metro. `frostline` is a stand-in that keeps the state of one phone."""
    PHONE = """
import os
state = os.environ['STATE']; now = json.load(open(state)) if os.path.exists(state) else {}
words = sys.argv[3:-1]; answer = {'ok': True}
if words[0] == 'status': answer = now or {'state': 'absent'}
elif words[:2] == ['rn', 'up'] and now: answer = {'ok': False, 'message': 'the selected device is already up'}
elif words[:2] == ['rn', 'up']: now = {'state': 'ready', 'session': 's%d' % len(open(sys.argv[0] + '.said').readlines())}
elif words[:2] == ['rn', 'down']: now = {'state': 'standby', 'session': 'next'}
elif words[0] == 'down': now = {}
json.dump(now, open(state, 'w')); print(json.dumps(answer))"""

    def setUp(self):
        super().setUp()
        self.phone, self.app = self.stand_in(self.dir / 'frostline', self.PHONE), self.dir / 'Trail.app'
        self.file(self.app / 'Trail', 'one')
        patch = unittest.mock.patch.dict(os.environ, FROSTLINE=str(self.phone), STATE=str(self.dir / 'state'), FLB_CACHE=str(self.dir / 'cache'))
        patch.start()
        self.addCleanup(patch.stop)
        (self.dir / 'cache').mkdir()

    def calls(self):
        """What the phone was told since the last question, without questions about its state"""
        found = [one[2:-1] for one in self.said(self.phone) if one[2] != 'status']
        Path(str(self.phone) + '.said').write_text('')
        return found

    def test_the_phone_starts_once_for_a_native_build(self):
        self.assertEqual(flb.show_with_metro(self.app, 'trail-1', 'mine', 8081), 'started')
        self.assertEqual(self.calls(), [['app', 'add', str(self.app), '--name', 'trail-1', '--no-warm'], ['rn', 'up', 'trail-1', '--port', '8081']])
        os.utime(self.app / 'Trail', (1000, 1000))
        self.assertEqual(flb.show_with_metro(self.app, 'trail-1', 'mine', 8081), 'running already')
        self.assertEqual(self.calls(), [])
        self.file(self.app / 'Trail', 'another')
        self.assertEqual(flb.show_with_metro(self.app, 'trail-1', 'mine', 8081), 'started')
        self.assertEqual([one[:2] for one in self.calls()], [['rn', 'down'], ['app', 'add'], ['rn', 'up'], ['down'], ['rn', 'up']])
        self.assertEqual(flb.show_with_metro(self.app, 'trail-1', 'mine', 8082), 'started')
        self.assertEqual(self.calls()[-1][-1], '8082')

    def test_the_phone_of_somebody_else(self):
        self.file('state', '{"state": "ready", "session": "theirs"}')
        with self.assertRaisesRegex(flb.Fail, 'flb did not start it'):
            flb.show_with_metro(self.app, 'trail-1', 'mine', 8081)
        self.assertEqual(self.calls(), [])

    def test_without_metro(self):
        with socket.socket() as free:
            free.bind(('127.0.0.1', 0))
            port = free.getsockname()[1]
        with self.assertRaisesRegex(flb.Fail, 'Metro does not answer on 127.0.0.1:%d.*(?s:.*)npx expo start.*--port %d' % (port, port)):
            flb.metro(port)

    def answers(self, said):
        """The port of a program that says SAID to whoever comes"""
        there = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(there.close)

        def answer():
            with contextlib.suppress(OSError):
                while True:
                    one, _ = there.accept()
                    with one:
                        one.recv(1000)
                        one.sendall(said)
        threading.Thread(target=answer, daemon=True).start()
        return there.getsockname()[1]

    def test_metro_is_asked_without_a_proxy(self):
        port = self.answers(b'HTTP/1.0 200 OK\r\n\r\npackager-status:running')
        with unittest.mock.patch.dict(os.environ, http_proxy='http://127.0.0.1:9'), unittest.mock.patch.object(flb.urllib.request, '_opener', None):
            flb.metro(port)

    def test_another_program_on_the_port(self):
        for said in (b'220 mail\r\n', b'HTTP/1.0 200 OK\r\n\r\nhello'):
            with self.subTest(said), self.assertRaisesRegex(flb.Fail, 'Metro does not answer'):
                flb.metro(self.answers(said))


if __name__ == '__main__':
    unittest.main()
