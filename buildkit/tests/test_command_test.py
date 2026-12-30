"""`flb test` from the command line: what is built, what is asked of the phone, what it says and with which exit status. The compilers and the phone are stand-ins;
the project is the example with all kinds of tests."""
import json
import os
import plistlib
import re
import shutil
import sys
import types
from pathlib import Path

from support import ROOT, Case, load, unittest

# `bkit swb`: puts the products of the example's targets where the engine does; `bkit spm`: a package's tests in the shape of the Mac; `bkit clang`: an empty library
BKIT = '''
import os, plistlib
def put(path, data=b''):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, 'wb').write(data)
def bundle(path, name, identifier='dev.example.x'):
    put(path + '/Info.plist', plistlib.dumps({'CFBundleExecutable': name, 'CFBundleIdentifier': identifier}))
    put(path + '/' + name, name.encode())
words = sys.argv[1:]
if words[0] == 'swb':
    if os.path.exists(%(here)r + '/broken'):
        print('/x/App.swift:3:1: error: cannot find it')
        sys.exit(1)
    given = {one: words[at + 1] for at, one in enumerate(words) if one in ('--also', '--for', '--data')}
    path, first, work, config = [one for at, one in enumerate(words[1:], 1) if one not in given and one != '--scheme' and words[at - 1] not in given][:4]
    names, made = [first] + [words[at + 1] for at, one in enumerate(words) if one == '--also'], given.get('--data', work + '/dd') + '/Build/Products/' + config + '-iphonesimulator/'
    for name in names:
        if name == 'Checklist':
            bundle(made + 'Checklist.app', name)
    places = {'ChecklistTests': 'Checklist.app/PlugIns/', 'ChecklistUITests': 'ChecklistUITests-Runner.app/PlugIns/', 'RulesTests': ''}
    for name in names:
        if name in places:
            if name == 'ChecklistUITests':
                bundle(made + 'ChecklistUITests-Runner.app', 'ChecklistUITests-Runner')
            bundle(made + places[name] + name + '.xctest', name)
            os.makedirs(made + name + '.xctest/Frameworks', exist_ok=True)              # as the script of CocoaPods does
    put(made + 'Rules.framework/Rules', b'code')
    put(made + 'Rules.framework/Modules/Rules.swiftmodule/a.swiftmodule', b'only a compiler reads it')
    put(made + 'big.o', b'only a linker reads it')
elif words[0] == 'spm':
    made = words[words.index('--scratch-path') + 1] + '/arm64-apple-ios-simulator/debug/'
    put(made + 'KitPackageTests.xctest/Contents/MacOS/KitPackageTests', b'code')
    put(made + 'Kit_Kit.bundle/a.json', b'{}')
    put(made + 'libKit.dylib', b'code')
elif words[0] == 'clang':
    put(words[words.index('-o') + 1], b'library')
'''
FROSTLINE = '''
import os, plistlib
words, here = sys.argv[1:], os.path.dirname(os.path.abspath(__file__))
answers = json.load(open(here + '/answers.json'))
def option(name): return words[words.index(name) + 1]
if 'xctest' in words and '--list' not in words and answers.get('no phone'):
    print(json.dumps({'ok': False, 'message': answers['no phone'], 'next': 'do this'}))
elif 'xctest' in words:
    target = option('--target')
    one = plistlib.load(open(option('--xctestrun'), 'rb'))['TestConfigurations'][0]['TestTargets'][0]
    tests = answers[target]
    chosen = [name for name in tests if name in one.get('OnlyTestIdentifiers', tests)]
    folder = here + '/evidence/' + target
    os.makedirs(folder, exist_ok=True)
    found = [{'class': target + '.' + name.split('/')[0], 'name': name.split('/')[1], 'result': tests[name], 'seconds': 0.1, 'failures': answers.get('wrong', ['/src/A.swift:3: wrong']) if tests[name] == 'failed' else []} for name in chosen if tests[name]]
    if '--list' in words:
        print(json.dumps({'ok': True, 'tests': list(tests)}))
    elif '--headless' in words:
        lines = ''.join('<testcase classname="%s" name="%s" time="0.1">%s</testcase>' % (each['class'], each['name'], '<failure>/src/A.swift:3: wrong</failure>' if each['result'] == 'failed' else '') for each in found)
        open(option('--junit'), 'w').write('<testsuites>' + lines + '</testsuites>')
        print(json.dumps({'ok': True, 'finished': True}), file=sys.stderr)
    else:
        json.dump({'tests': found}, open(folder + '/summary.json', 'w'))
        print(json.dumps({'ok': True, 'finished': answers.get('finished', True), 'test_dir': folder, 'stops': ['timeout']}))
else:
    print(json.dumps(answers.get(words[2]) or {'ok': True}))
'''
TESTS = {'ChecklistTests': {'TitleTests/testA': 'passed', 'TitleTests/testB': 'passed'}, 'RulesTests': {'ShoppingListTests/testA': 'passed'}, 'ChecklistUITests': {'ShoppingTests/testA': 'passed'}}


class Stands(Case):
    """The example, a kit and a phone that are stand-ins"""
    def setUp(self):
        super().setUp()
        kit = self.kit()
        shutil.copy(ROOT / 'flb', kit / 'bin/flb')
        self.bkit, self.frostline = self.stand_in(kit / 'bin/bkit', BKIT % {'here': str(self.dir)}), self.stand_in(self.dir / 'frostline', FROSTLINE)
        for name in ('llvm-nm', 'llvm-ar'):
            self.stand_in(kit / 'swift/usr/bin' / name, 'if "rcs" in sys.argv: open(sys.argv[2], "w").close()')
        self.stand_in(kit / 'swift/usr/bin/swift-demangle')
        self.files(kit / 'sdk/iphonesimulator27.3/tests')
        shutil.copytree(ROOT / 'examples/checklist', self.dir / 'checklist')
        self.tests = json.loads(json.dumps(TESTS))

    def files(self, folder):
        """All that a build of tests reads, with nothing in it"""
        sys.path.insert(0, str(ROOT / 'swb'))
        import testfiles
        for one in {path for paths in testfiles.FILES.values() for path in paths}:
            if one.endswith('.swiftmodule'):
                self.file(folder / one / (testfiles.TRIPLE + '.swiftinterface'), b'//')
            elif one.endswith('.framework'):
                self.file(folder / one / 'a', b'x')
            else:
                self.file(folder / one, b'int a;' if one.endswith('.h') else testfiles.MACHO[0])

    def flb(self, *words, code=0, project='checklist'):
        self.file('answers.json', json.dumps(self.tests))
        return self.run_tool(sys.executable, self.dir / 'kit/bin/flb', 'test', project, *words, code=code, cwd=self.dir,
                             env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.dir / 'kit'), 'FROSTLINE': str(self.frostline)})

    def ran(self):
        """The bundles that were run, in this order"""
        return [words[words.index('--target') + 1] for words in self.said(self.frostline) if 'xctest' in words and '--list' not in words]


class FlbTest(Stands):
    def test_all_kinds(self):
        done = self.flb()
        self.assertEqual(self.ran(), ['RulesTests', 'ChecklistTests', 'ChecklistUITests'], 'the quick ones first')
        self.assertEqual(done.stdout.splitlines()[:4], ['passed   RulesTests/ShoppingListTests/testA (0.100 s)', 'passed   ChecklistTests/TitleTests/testA (0.100 s)',
                                                        'passed   ChecklistTests/TitleTests/testB (0.100 s)', 'passed   ChecklistUITests/ShoppingTests/testA (0.100 s)'])
        self.assertRegex(done.stdout.splitlines()[4], r'^4 tests: 4 passed, in [\d.]+ s$')
        built = [words for words in self.said(self.bkit) if words[0] == 'swb']
        self.assertEqual([one for one in built[0] if one.startswith(('Check', 'Rules'))], ['ChecklistTests', 'RulesTests', 'ChecklistUITests', 'Checklist'], 'one build for the app and all its tests')
        self.assertIn('Debug', built[0])

    def test_a_line_of_xcodebuild(self):
        """From a real command line: flb reads the words of the one command that it was called with, and this one needs those of `flb test` too"""
        self.file('answers.json', json.dumps(self.tests))
        done = self.run_tool(sys.executable, self.dir / 'kit/bin/flb', 'xcodebuild', 'test', '-scheme', 'Checklist', '-sdk', 'iphonesimulator', '-only-testing:RulesTests', cwd=self.dir / 'checklist',
                             env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.dir / 'kit'), 'FROSTLINE': str(self.frostline)})
        self.assertIn('1 test: 1 passed', done.stdout)
        self.assertIn('** TEST SUCCEEDED **', done.stdout)
        self.assertEqual(self.ran(), ['RulesTests'])

    def test_a_failure_stands_first(self):
        self.tests['ChecklistUITests']['ShoppingTests/testA'] = 'failed'
        self.tests['RulesTests']['ShoppingListTests/testA'] = 'failed'
        done = self.flb('--junit', self.dir / 'out.xml', code=1)
        self.assertEqual(done.stdout.splitlines()[:4], ['/src/A.swift:3: error: RulesTests/ShoppingListTests/testA: wrong', '/src/A.swift:3: error: ChecklistUITests/ShoppingTests/testA: wrong', '',
                                                        'failed   RulesTests/ShoppingListTests/testA (0.100 s)'])
        self.assertRegex(done.stdout, r'\n4 tests: 2 passed, 2 failed, in ')
        self.assertEqual((self.dir / 'out.xml').read_text().count('<failure'), 2)

    def test_a_file_for_the_results_that_cannot_be_written(self):
        done = self.flb('--junit', self.dir / 'nowhere/out.xml', code=1)
        self.assertIn('--junit: there is no folder %s' % (self.dir / 'nowhere'), done.stderr)
        self.assertEqual((done.stdout, self.said(self.bkit)), ('', []), 'said before anything is built')

    def test_a_loop_that_fails_often_and_a_value_that_is_a_document(self):
        self.tests['ChecklistTests']['TitleTests/testA'] = 'failed'
        self.tests['wrong'] = ['/src/A.swift:3: %s\n%s' % ('x' * 1000, 'line\n' * 20), *('/src/A.swift:%d: wrong' % line for line in range(4, 12))]
        done = self.flb('--junit', self.dir / 'out.xml', code=1)
        first, _, rest = done.stdout.partition('\n\n')
        self.assertEqual(first.splitlines()[0], '/src/A.swift:3: error: ChecklistTests/TitleTests/testA: %s ... (600 characters more)' % ('x' * 400))
        self.assertEqual(first.splitlines()[11:14], ['line', '  ... (9 lines more)', '/src/A.swift:4: error: ChecklistTests/TitleTests/testA: wrong'])
        self.assertEqual(first.count(': error: '), 5)
        self.assertRegex(first.splitlines()[-1], r'^  and 4 more in this test: /.*/tests/results/ChecklistTests$')
        self.assertTrue(rest.startswith('passed '))
        self.assertIn('/src/A.swift:11: wrong', (self.dir / 'out.xml').read_text(), 'the file has all of it')

    def test_code_that_does_not_compile(self):
        self.file('broken')
        done = self.flb(code=1)
        self.assertEqual((done.stderr.splitlines()[0], done.stdout, self.ran()), ('/x/App.swift:3:1: error: cannot find it', '', []))

    def test_only_and_skip(self):
        for words, bundles, count in ((['--only', 'RulesTests'], ['RulesTests'], '1 test: 1 passed'), (['--only', 'testB'], ['ChecklistTests'], '1 test of 4: 1 passed'),
                                      (['--only', 'TitleTests/testA', '--only', 'ShoppingTests'], ['ChecklistTests', 'ChecklistUITests'], '2 tests of 4: 2 passed'),
                                      (['--skip', 'TitleTests', '--skip', 'ChecklistUITests/ShoppingTests'], ['RulesTests'], '1 test of 4: 1 passed'),
                                      (['--target', 'ChecklistTests', '--skip', 'testA'], ['ChecklistTests'], '1 test of 2: 1 passed')):
            with self.subTest(words):
                self.frostline.with_name('frostline.said').unlink(missing_ok=True)
                self.assertIn('\n' + count, '\n' + self.flb(*words).stdout)
                self.assertEqual(self.ran(), bundles)

    def test_a_target_that_is_left_out_is_not_built(self):
        self.flb('--skip', 'ChecklistUITests')
        built = [words for words in self.said(self.bkit) if words[0] == 'swb'][0]
        self.assertEqual([one for one in built if one.startswith(('Check', 'Rules'))], ['ChecklistTests', 'RulesTests', 'Checklist'])

    def test_nothing_is_proved(self):
        def cut_off(): self.tests['finished'] = False
        def lost(): self.tests['ChecklistTests']['TitleTests/testB'] = None
        def no_phone(): self.tests['no phone'] = 'there is no phone'
        def no_tests(): self.tests = {name: {} for name in self.tests}
        for change, words, why in ((lambda: None, ['--only', 'testC'], 'no test is called testC'), (lambda: None, ['--only', 'TitleTest'], 'Near to it: ChecklistTests/TitleTests/testA'),
                                   (lambda: None, ['--skip', 'RulesTests', '--target', 'RulesTests'], 'no test is chosen'), (no_tests, [], 'there is no test in ChecklistTests'),
                                   (cut_off, [], 'ChecklistTests: the run did not come to its end (timeout)'), (lost, [], '1 of its 2 tests have no result: ChecklistTests/TitleTests/testB'),
                                   (no_phone, [], 'nothing ran: there is no phone\ndo this')):
            with self.subTest(why):
                self.tests = json.loads(json.dumps(TESTS))
                change()
                done = self.flb(*words, code=3)
                self.assertIn(why, done.stdout + done.stderr)

    def test_a_phone_that_runs_already(self):
        self.tests['status'] = {'ok': True, 'state': 'ready', 'session': 'another'}
        self.assertIn('the phone flb-test is running, and tests need one of their own. Take another name with --device, or end it: frostline --device flb-test down', self.flb(code=3).stderr)
        self.assertEqual((self.ran(), [words for words in self.said(self.frostline) if 'down' in words]), ([], []), 'it belongs to somebody')
        self.assertIn('RulesTests/ShoppingListTests/testA', self.flb('--list').stdout)

    def test_when_the_phone_ends(self):
        self.flb(code=0)
        words = [' '.join(one[2:4]) for one in self.said(self.frostline) if '--list' not in one]
        self.assertEqual(words, ['status --json', *['test xctest', 'down --json'] * 3])

    def test_a_phone_without_the_files(self):
        self.tests['no phone'] = "frostline test needs your Xcode's XCTest files on this machine (Xcode 26.6 or later, e.g. 27.2)"
        self.assertIn('sudo cp -r %s /var/tmp/xctest && ' % (self.dir / 'kit/sdk/iphonesimulator27.3/tests'), self.flb(code=3).stdout)

    def test_without_frostline(self):
        self.frostline.unlink()
        self.assertIn('Frostline is not installed here', self.flb(code=3).stderr)

    def test_a_kit_without_the_files(self):
        shutil.rmtree(self.dir / 'kit/sdk/iphonesimulator27.3/tests')
        done = self.flb(code=3)
        self.assertIn('toolchain/setup.sh --tests', done.stderr)
        self.assertIn('install.sh --yes --xctest-platform', done.stderr)
        self.files(self.dir / 'kit/sdk/iphonesimulator27.3/tests')
        (self.dir / 'kit/sdk/iphonesimulator27.3/tests/usr/lib/libXCTestBundleInject.dylib').write_bytes(b'')
        self.assertIn('not complete: usr/lib/libXCTestBundleInject.dylib (for tests inside of an app)', self.flb(code=3).stderr)

    def test_files_of_another_xcode(self):
        info = self.dir / 'kit/sdk/iphonesimulator27.3/tests/Library/Frameworks/XCTest.framework/Info.plist'
        for code, warned in (('2660', True), ('2731', False)):
            info.write_bytes(plistlib.dumps({'DTXcode': code}))
            self.assertEqual('those of Xcode 26.6, and the SDK is that of iOS 27.3' in self.flb('--list').stderr, warned)

    def test_the_list(self):
        self.assertEqual(self.flb('--list', '--only', 'TitleTests').stdout, 'ChecklistTests/TitleTests/testA\nChecklistTests/TitleTests/testB\n')
        self.assertEqual(self.ran(), [])

    def test_a_run_gets_only_what_it_needs(self):
        self.flb('--target', 'RulesTests')
        products = next((self.dir / 'cache').glob('*/tests/products/RulesTests'))
        self.assertEqual(sorted(str(one.relative_to(products)) for one in products.rglob('*') if one.is_file()),
                         ['Debug-iphonesimulator/Rules.framework/Rules', 'Debug-iphonesimulator/RulesTests.xctest/Info.plist', 'Debug-iphonesimulator/RulesTests.xctest/RulesTests',
                          'Debug-iphonesimulator/libflbfailures.dylib', 'flb.xctestrun'])

    def test_a_target_that_is_not_there(self):
        self.assertIn('there is no test target Nope; there are: ChecklistTests, RulesTests, ChecklistUITests', self.flb('--target', 'Nope', code=1).stderr)
        self.assertIn('does not contain a scheme named "Nope"', self.flb('--scheme', 'Nope', code=1).stderr)

    def test_what_the_scheme_says(self):
        file = self.dir / 'checklist/Checklist.xcodeproj/xcshareddata/xcschemes/Checklist.xcscheme'
        text = file.read_text().replace('<TestAction buildConfiguration="Debug" shouldUseLaunchSchemeArgsEnv="YES">', '<TestAction buildConfiguration="Release" shouldUseLaunchSchemeArgsEnv="NO"><EnvironmentVariables>'
                                        '<EnvironmentVariable key="HERE" value="$(SRCROOT)/data"/></EnvironmentVariables><CommandLineArguments><CommandLineArgument argument="-mode &quot;a b&quot;"/></CommandLineArguments>')
        text = text.replace('BlueprintName="ChecklistTests" ReferencedContainer="container:Checklist.xcodeproj"/>', 'BlueprintName="ChecklistTests" ReferencedContainer="container:Checklist.xcodeproj"/>'
                            '<SkippedTests><Test Identifier="TitleTests/testB()"/></SkippedTests>')
        file.write_text(text)
        self.assertIn('3 tests of 4: 3 passed', self.flb().stdout)
        run = plistlib.loads(next((self.dir / 'cache').glob('*/tests/products/ChecklistTests/flb.xctestrun')).read_bytes())['TestConfigurations'][0]['TestTargets'][0]
        self.assertEqual((run['EnvironmentVariables'], run['CommandLineArguments'], run['OnlyTestIdentifiers']), ({'HERE': str(self.dir / 'checklist/data')}, ['-mode', 'a b'], ['TitleTests/testA']))
        self.assertTrue(run['TestHostPath'].startswith('__TESTROOT__/Release-iphonesimulator/'))
        self.assertIn('1 test of 4: 1 passed', self.flb('--only', 'testB').stdout, 'a person may ask for one that the scheme leaves out')
        self.flb('--config', 'Debug')
        self.assertTrue([words for words in self.said(self.bkit) if words[0] == 'swb'][-1][-1] == 'Debug')

    def test_the_scripts_that_a_scheme_has_for_a_build(self):
        """They make files that the tests need, or the app"""
        folder = self.dir / 'checklist/Checklist.xcodeproj/xcshareddata/xcschemes'
        text = (folder / 'Checklist.xcscheme').read_text()
        own = text.replace('<BuildActionEntries>', '<PreActions><ExecutionAction ActionType="Xcode.IDEStandardExecutionActionsCore.ExecutionActionType.ShellScriptAction"><ActionContent title="Own" scriptText="true"/>'
                           '</ExecutionAction></PreActions><BuildActionEntries>', 1)
        def scripts(*words):
            said = self.flb(*words).stderr
            built = [one for one in self.said(self.bkit) if one[0] == 'swb'][-1]
            name = built[built.index('--scripts') + 1] if '--scripts' in built else None
            self.assertEqual('the scripts that the scheme %s has for a build run with this one' % name in said, bool(name))
            return name
        self.assertIsNone(scripts())
        (folder / 'Checklist.xcscheme').write_text(own)
        self.assertEqual((scripts(), scripts('--no-scripts'), scripts('--scheme', 'Checklist', '--no-scripts')), ('Checklist', None, None))
        self.assertIsNone(scripts('--scheme', 'Checklist'), 'a scheme that is named builds the tests itself, and its scripts run with that')
        self.assertEqual([one for one in self.said(self.bkit) if one[0] == 'swb'][-1][1:4], ['--scheme', '--for', 'Testing'])
        (folder / 'Checklist.xcscheme').write_text(text)
        (folder / 'Run it.xcscheme').write_text(re.sub('<Testables>.*</Testables>', '', own, flags=re.S))
        self.assertIsNone(scripts(), 'the scheme of the name of the app counts, and has none')
        os.rename(folder / 'Checklist.xcscheme', folder / 'Only tests.xcscheme')
        self.assertEqual((scripts(), scripts('--scheme', 'Only tests')), ('Run it', None), 'the app is built by that one, but not when somebody names another')

    # ------------------------------------------------------------ packages
    def test_a_package(self):
        self.file('Kit/Package.swift', 'let package = Package(name: "Kit", targets: [.testTarget(name: "KitTests")])')
        self.file('Kit/Tests/KitTests/A.swift', 'import XCTest')
        self.tests = {'Kit': {'KitTests/testA': 'passed'}}
        self.assertIn('passed   Kit/KitTests/testA', self.flb(project='Kit').stdout)
        words = [one for one in self.said(self.bkit) if one[0] == 'spm'][0]
        self.assertEqual((words[1], words[words.index('--package-path') + 1]), ('--build-tests', str(self.dir / 'Kit')))
        given = [words[at + 1] for at, one in enumerate(words) if one == '--target-linker']
        self.assertIn('-lXCTestSwiftSupport', given)
        self.assertTrue(given[-1].endswith('libflswiftcompat.a') and os.path.isfile(given[-1]))
        products = next((self.dir / 'cache').glob('*/package-tests/products/Kit/debug-iphonesimulator'))
        ran = [one for one in self.said(self.frostline) if '--headless' in one][0]
        copy, place = ran[ran.index('--same-path') + 1].split('=')
        self.assertEqual((os.listdir(copy), place), (['Kit_Kit.bundle'], str(products.parents[2] / 'build/arm64-apple-ios-simulator/debug')), 'Bundle.module names the place where SwiftPM made it')
        self.assertEqual(sorted(one.name for one in products.iterdir()), ['KitPackageTests.xctest', 'Kit_Kit.bundle', 'libKit.dylib'])
        self.assertEqual(sorted(one.name for one in (products / 'KitPackageTests.xctest').iterdir()), ['Info.plist', 'KitPackageTests'], 'flat, as iOS has it')
        self.file('Kit/Package.swift', 'let package = Package(name: "Kit", targets: [.target(name: "Kit")])')
        self.assertIn('the package Kit has no tests', self.flb(project='Kit', code=3).stderr, 'and not those that an earlier build left there')

    def test_the_packages_of_a_workspace(self):
        self.file('Kit/Package.swift', 'let package = Package(\n  name: "Kit", targets: [.testTarget(\n    name: "KitTests")])')
        self.file('Kit/Tests/KitTests/A.swift', 'import XCTest')
        self.file('All.xcworkspace/contents.xcworkspacedata', '<Workspace version="1.0"><FileRef location="group:checklist/Checklist.xcodeproj"/><FileRef location="group:Kit"/></Workspace>')
        self.file('All.xcworkspace/xcshareddata/swiftpm/Package.resolved', '{"pins": []}')
        self.tests['Kit'] = {'KitTests/testA': 'passed'}
        self.assertIn('passed   Kit/KitTests/testA', self.flb('--target', 'KitTests', project='All.xcworkspace').stdout)
        words = [one for one in self.said(self.bkit) if one[0] == 'spm'][0]
        made = Path(words[words.index('--multiroot-data-file') + 1])
        self.assertIn('location="absolute:%s"' % (self.dir / 'Kit'), (made / 'contents.xcworkspacedata').read_text())
        self.assertEqual((made / 'xcshareddata/swiftpm/Package.resolved').read_text(), '{"pins": []}', 'the versions that the project says')
        self.file(made.parent / 'build/arm64-apple-ios-simulator/debug/OtherPackageTests.xctest/Contents/MacOS/OtherPackageTests')      # from an earlier call that named two
        self.assertIn('1 test: 1 passed', self.flb('--only', 'KitTests/testA', project='All.xcworkspace').stdout)
        self.assertNotIn('Kit', self.flb(project='All.xcworkspace').stdout, 'the project has tests of its own')
        self.frostline.with_name('frostline.said').unlink()
        self.flb('--only', 'KitTests', '--only', 'RulesTests', project='All.xcworkspace')
        words = [' '.join(one[2:5]) for one in self.said(self.frostline) if '--list' not in one]
        self.assertEqual(words, ['status --json', *['test xctest --headless'] * 2, 'down --json'], 'one phone for all tests without an app')

    def test_react_native_without_metro(self):
        flb = load('flb')
        with unittest.mock.patch.object(sys, 'path', [str(ROOT / 'swb'), *sys.path]):
            command = load('swb/commands/test.py', 'buildkit_command_test')
        project = command.Tests.__new__(command.Tests)
        for config, bundle, listed, metro, warned in (('Debug', 'hosted', False, False, True), ('Debug', 'logic', False, False, False), ('Release', 'ui', False, False, False),
                                                      ('Debug', 'ui', False, True, False), ('Debug', 'ui', True, False, False)):
            project.config, project.options, bundles = config, types.SimpleNamespace(list=listed), [types.SimpleNamespace(kind=bundle)]
            with unittest.mock.patch.object(command, 'say') as say, unittest.mock.patch.object(flb.Project, 'javascript', lambda _: bundles), \
                    unittest.mock.patch.object(flb, 'metro', side_effect=None if metro else command.Fail('Metro does not answer')):
                self.assertEqual(project.javascript(), bundles)
            self.assertEqual([one.args[0] for one in say.mock_calls], ['warning: the app will have no JavaScript. Metro does not answer'] * warned)

    def test_a_folder_of_files_has_no_tests(self):
        self.file('Loose/a.swift')
        self.assertIn('only an Xcode project or a Swift package has tests', self.flb(project='Loose', code=1).stderr)


if __name__ == '__main__':
    unittest.main()
