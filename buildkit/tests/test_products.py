"""build-for-testing and test-without-building: what is built, what the .xctestrun file says, and that a run needs nothing but the products. The compilers and the phone are the
stand-ins of test_command_test.py."""
import json
import plistlib
import re
import shutil
import sys
import types
from unittest import mock

from support import ROOT, unittest
from test_command_test import TESTS, Stands
from test_flb import flb  # noqa: F401  (products.py imports it)

LINE = ('-scheme', 'Checklist', '-sdk', 'iphonesimulator', '-derivedDataPath', 'out')
SCHEME = 'Checklist.xcodeproj/xcshareddata/xcschemes/Checklist.xcscheme'
MANDATORY = {'BlueprintName', 'TestBundlePath', 'TestHostPath', 'TestingEnvironmentVariables'}
# every key of xcodebuild.xctestrun(5) that is ours to write, and the four that Xcode writes and the page leaves out
KNOWN = MANDATORY | {'UITargetAppPath', 'EnvironmentVariables', 'CommandLineArguments', 'UITargetAppEnvironmentVariables', 'UITargetAppCommandLineArguments', 'SkipTestIdentifiers', 'OnlyTestIdentifiers',
                     'DependentProductPaths', 'ProductModuleName', 'SystemAttachmentLifetime', 'UserAttachmentLifetime', 'TestHostBundleIdentifier'} | {
                         'IsAppHostedTestBundle', 'IsUITestBundle', 'IsXCTRunnerHostedTestBundle'}


class Products(Stands):
    def line(self, *words, code=0, cwd='checklist'):
        self.file('answers.json', json.dumps(self.tests))
        return self.run_tool(sys.executable, self.dir / 'kit/bin/flb', 'xcodebuild', *words, code=code, cwd=self.dir / cwd,
                             env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.dir / 'kit'), 'FROSTLINE': str(self.frostline)})

    def runs(self, *words, **more):
        """What the phone was asked about tests that fail, for the xcodebuild line WORDS, once for each bundle that ran"""
        before = len(self.said(self.frostline))
        self.line(*words, **more)
        ran = [one for one in self.said(self.frostline)[before:] if '--junit' in one]
        self.assertTrue(ran)
        return {one[one.index('--test-iterations') + 1] if '--retry-tests-on-failure' in one else None for one in ran}

    @property
    def folder(self):
        return self.dir / 'checklist/out/Build/Products'

    def made(self):
        return sorted(one.name for one in self.folder.glob('*.xctestrun'))

    def read(self, name='Checklist_iphonesimulator27.3-arm64.xctestrun'):
        return plistlib.loads((self.folder / name).read_bytes())

    def targets(self, *name):
        return {one['BlueprintName']: one for one in self.read(*name)['TestConfigurations'][0]['TestTargets']}

    def plans(self, **plans):
        """The scheme with test plans instead of a list"""
        for name, plan in plans.items():
            self.file('checklist/%s.xctestplan' % name, json.dumps(dict({'configurations': [{'name': 'Plain', 'options': {}}], 'version': 1}, **plan)))
        file = self.dir / 'checklist' / SCHEME
        file.write_text(re.sub(r'(?s)<Testables>.*</Testables>', '<TestPlans>%s</TestPlans>' % ''.join('<TestPlanReference reference="container:%s.xctestplan"%s/>' % (name, ' default="YES"' * (not at)) for at, name in enumerate(plans)),
                               file.read_text()))

    @staticmethod
    def target(name, **more):
        return dict({'target': {'containerPath': 'container:Checklist.xcodeproj', 'identifier': 'x', 'name': name}}, **more)

    # ------------------------------------------------------------ build
    def test_what_a_build_leaves(self):
        done = self.line('build-for-testing', *LINE)
        self.assertIn('** TEST BUILD SUCCEEDED **', done.stdout)
        self.assertIn('test products: %s/Checklist_iphonesimulator27.3-arm64.xctestrun' % self.folder, done.stderr)
        words = [one for one in self.said(self.bkit) if one[0] == 'swb'][0]
        self.assertEqual(words[1:4], ['--scheme', '--for', 'Testing'])
        self.assertEqual([words[at + 1] for at, one in enumerate(words) if one == '--also'], ['Checklist', 'ChecklistTests', 'RulesTests', 'ChecklistUITests'])
        said, targets = self.read(), self.targets()
        self.assertEqual((said['__xctestrun_metadata__'], said['ContainerInfo'], 'TestPlan' in said), ({'FormatVersion': 2}, {'ContainerName': 'Checklist', 'SchemeName': 'Checklist'}, False))
        self.assertEqual(sorted(targets), ['ChecklistTests', 'ChecklistUITests', 'RulesTests'])
        for one in targets.values():
            self.assertEqual((MANDATORY - set(one), set(one) - KNOWN), (set(), set()))
        self.assertNotIn(str(self.dir), (self.folder / self.made()[0]).read_text(), 'no path of the machine that built it')
        self.assertEqual(targets['ChecklistUITests']['DependentProductPaths'], ['__TESTROOT__/Debug-iphonesimulator/' + one for one in (
            'ChecklistUITests-Runner.app', 'ChecklistUITests-Runner.app/PlugIns/ChecklistUITests.xctest', 'Checklist.app')])
        self.assertEqual((targets['ChecklistUITests']['IsXCTRunnerHostedTestBundle'], 'IsAppHostedTestBundle' in targets['ChecklistUITests'], targets['ChecklistTests']['IsAppHostedTestBundle']), (True, False, True))
        self.assertNotIn('flbfailures', (self.folder / self.made()[0]).read_text(), 'a library of ours is not among the products')
        self.assertEqual(self.said(self.frostline), [], 'the machine that builds needs no Frostline')

    def test_a_build_that_fails_leaves_no_file_of_an_earlier_one(self):
        self.line('build-for-testing', *LINE)
        self.file('broken')
        done = self.line('build-for-testing', *LINE, code=65)
        self.assertEqual(done.stdout, '/x/App.swift:3:1: error: cannot find it\n\n** TEST BUILD FAILED **\n\n')
        self.assertEqual(self.made(), [])
        self.assertIn('run build-for-testing first', self.line('test-without-building', *LINE, code=70).stderr)

    def test_the_tests_that_the_line_names(self):
        self.line('build-for-testing', *LINE, '-only-testing:RulesTests', '-only-testing:ChecklistTests/TitleTests/testA()')
        self.assertEqual({name: one.get('OnlyTestIdentifiers') for name, one in self.targets().items()}, {'RulesTests': None, 'ChecklistTests': ['TitleTests/testA']})
        self.line('build-for-testing', *LINE, '-skip-testing:RulesTests', '-skip-testing:ChecklistTests/TitleTests')
        self.assertEqual({name: one.get('SkipTestIdentifiers') for name, one in self.targets().items()}, {'ChecklistTests': ['TitleTests'], 'ChecklistUITests': None})
        self.assertIn('ChecklistTests: `frostline test xctest` does not find a test by its name when its suite is inside of another suite: Outer/Inner/deep.',
                      self.line('build-for-testing', *LINE, '-skip-testing:ChecklistTests/Outer/Inner/deep()').stderr)
        self.assertIn('there is no test target Nope; there are: ChecklistTests', self.line('build-for-testing', *LINE, '-only-testing:Nope/A', code=65).stderr)
        self.assertIn('no test is chosen', self.line('build-for-testing', *LINE, *('-skip-testing:' + one for one in TESTS), code=70).stderr)

    def test_one_file_for_each_test_plan(self):
        self.plans(All={'testTargets': [self.target('ChecklistTests'), self.target('RulesTests', enabled=False)]},
                   Few={'defaultOptions': {'environmentVariableEntries': [{'key': 'HERE', 'value': 'yes'}], 'commandLineArgumentEntries': [{'argument': '-few'}]},
                        'testTargets': [self.target('RulesTests'), self.target('ChecklistTests', skippedTests=['TitleTests/testB()'])]})
        self.line('build-for-testing', *LINE)
        names = ['Checklist_%s_iphonesimulator27.3-arm64.xctestrun' % one for one in ('All', 'Few')]
        self.assertEqual(self.made(), names)
        self.assertEqual([self.read(one)['TestPlan'] for one in names], [{'Name': 'All', 'IsDefault': True}, {'Name': 'Few', 'IsDefault': False}])
        every, few = map(self.targets, names)
        self.assertEqual((sorted(every), sorted(few)), (['ChecklistTests'], ['ChecklistTests', 'RulesTests']), 'one that is off in a plan is not in its file')
        self.assertEqual((every['ChecklistTests']['EnvironmentVariables'], every['ChecklistTests'].get('SkipTestIdentifiers')), ({}, None))
        self.assertEqual((few['ChecklistTests']['EnvironmentVariables'], few['ChecklistTests']['CommandLineArguments'], few['ChecklistTests']['SkipTestIdentifiers']), ({'HERE': 'yes'}, ['-few'], ['TitleTests/testB']))
        self.assertIn('1 test of 2: 1 passed'.replace('1 test of 2: 1', '2 tests: 2'), self.line('test-without-building', *LINE).stdout, 'the default plan')
        self.assertIn('2 tests of 3: 2 passed', self.line('test-without-building', *LINE, '-testPlan', 'Few').stdout)
        again = ['-retry-tests-on-failure', '-test-iterations', '5']
        for action in ('test-without-building', 'test'):
            self.assertEqual((self.runs(action, *LINE), self.runs(action, *LINE, *again)), ({None}, {'5'}), action)
        self.assertEqual(self.runs('test-without-building', '-xctestrun', self.folder / names[1], '-retry-tests-on-failure'), {'3', None}, 'None: the target without an app, whose tests flb runs again by itself')
        self.line('build-for-testing', *LINE, '-testPlan', 'Few')
        self.assertEqual(self.made(), names, 'the file of the other plan stays as it is')
        self.assertIn('has no test plan No', self.line('build-for-testing', *LINE, '-testPlan', 'No', code=65).stderr)

    def test_configurations_of_a_plan(self):
        both = [{'name': one, 'options': {'environmentVariableEntries': [{'key': 'IN', 'value': one}]}} for one in ('First', 'Second')]
        self.plans(All={'configurations': both, 'testTargets': [self.target('ChecklistTests')]})
        name = 'Checklist_All_iphonesimulator27.3-arm64.xctestrun'
        for words, chosen, said in (((), 'First', True), (('-only-test-configuration', 'Second'), 'Second', False), (('-skip-test-configuration', 'First'), 'Second', False)):
            done = self.line('build-for-testing', *LINE, *words)
            one = self.read(name)['TestConfigurations'][0]
            self.assertEqual((one['Name'], one['TestTargets'][0]['EnvironmentVariables'], 'has 2 configurations' in done.stderr), (chosen, {'IN': chosen}, said))
        self.assertIn('has no configuration Third; it has First, Second', self.line('build-for-testing', *LINE, '-only-test-configuration', 'Third', code=65).stderr)

    # ------------------------------------------------------------ run
    def test_products_that_were_moved_run_without_the_project(self):
        self.line('build-for-testing', *LINE)
        shutil.move(self.folder, self.dir / 'elsewhere')
        shutil.rmtree(self.dir / 'checklist')
        built = len(self.said(self.bkit))
        file = self.dir / 'elsewhere/Checklist_iphonesimulator27.3-arm64.xctestrun'
        self.tests['RulesTests']['ShoppingListTests/testA'] = 'failed'
        done = self.line('test-without-building', '-xctestrun', file, code=65, cwd='.')
        self.assertEqual(self.ran(), ['RulesTests', 'ChecklistTests', 'ChecklistUITests'])
        self.assertIn('/src/A.swift:3: error: RulesTests/ShoppingListTests/testA: wrong', done.stdout)
        self.assertIn('4 tests: 3 passed, 1 failed', done.stdout)
        self.assertIn('** TEST EXECUTE FAILED **', done.stdout)
        self.assertEqual([one for one in self.said(self.bkit)[built:] if one[0] != 'clang'], [], 'nothing is built')
        self.assertIn('1 test of 4: 1 passed', self.line('test-without-building', '-xctestrun', file, '-only-testing:ChecklistTests/TitleTests/testB', cwd='.').stdout)
        self.assertIn('2 tests of 4: 2 passed', self.line('test-without-building', '-xctestrun', file, '-skip-testing:RulesTests', '-skip-testing:ChecklistTests/TitleTests/testB', cwd='.').stdout)
        self.assertIn('no test is called ChecklistTests/Nope', self.line('test-without-building', '-xctestrun', file, '-only-testing:ChecklistTests/Nope', code=70, cwd='.').stderr)

    def test_products_that_are_not_whole(self):
        self.line('build-for-testing', *LINE)
        file = self.folder / self.made()[0]
        shutil.rmtree(self.folder / 'Debug-iphonesimulator/RulesTests.xctest')
        self.assertIn('not complete: there is no', self.line('test-without-building', '-xctestrun', file, code=65).stderr)
        for data, says in ((b'no plist', 'cannot be read as an .xctestrun file'), (plistlib.dumps({'__xctestrun_metadata__': {'FormatVersion': 1}}), 'names no test target')):
            file.write_bytes(data)
            self.assertIn(says, self.line('test-without-building', '-xctestrun', file, code=65 if data == b'no plist' else 70).stderr)

    def test_a_file_that_leads_out_of_its_folder(self):
        self.line('build-for-testing', *LINE)
        file = self.folder / self.made()[0]
        file.write_bytes(file.read_bytes().replace(b'__TESTROOT__/Debug-iphonesimulator/RulesTests.xctest', b'__TESTROOT__/../../../RulesTests.xctest'))
        self.assertIn('lies outside of them', self.line('test-without-building', '-xctestrun', file, code=65).stderr)

    def test_the_first_version_of_the_file(self):
        """as Xcode writes it for a scheme without a test plan"""
        self.line('build-for-testing', *LINE)
        file = self.folder / self.made()[0]
        file.write_bytes(plistlib.dumps({'__xctestrun_metadata__': {'FormatVersion': 1}, **{name: {key: value for key, value in one.items() if key != 'BlueprintName'} for name, one in self.targets().items()}}))
        self.assertIn('4 tests: 4 passed', self.line('test-without-building', '-xctestrun', file).stdout)

    # ------------------------------------------------------------ results
    def results(self, folder, *more, code=0):
        return self.run_tool(self.dir / 'kit/swb/bin/xcrun', 'xcresulttool', 'get', 'test-results', 'tests', '--path', folder, *more, code=code)

    @staticmethod
    def cases(said):
        """{identifier: test case} of what the tool said, and the results of the suites and bundles above them"""
        found, above = {}, {}

        def walk(one):
            if one['nodeType'] == 'Test Case':
                found[one['nodeIdentifier']] = one
                return
            if one['nodeType'] != 'Failure Message':
                above[one['name']] = one['result']
            for each in one['children']:
                walk(each)
        walk(said['testNodes'][0])
        return found, above

    def test_the_results_that_a_run_leaves(self):
        self.tests['RulesTests']['ShoppingListTests/testA'] = 'failed'
        self.tests['ChecklistTests']['TitleTests/testB'] = 'skipped'
        done = self.line('test', *LINE, '-resultBundlePath', 'deep/r.xcresult', code=65)
        self.assertTrue(done.stdout.endswith('\nFailing tests:\n\tShoppingListTests.testA()\n\n** TEST FAILED **\n\n'), done.stdout[-300:])
        self.assertIn("the results: %s (Frostline's own form for xcresulttool, not Apple's: Xcode does not open it)" % (self.dir / 'checklist/deep/r.xcresult'), done.stderr)
        self.assertNotIn('no effect here', done.stderr)
        said = json.loads(self.results(self.dir / 'checklist/deep/r.xcresult').stdout)
        self.assertEqual(said['testNodes'][0]['nodeType'], 'Test Plan')
        self.assertEqual({one['name']: one['nodeType'] for one in said['testNodes'][0]['children']}, {'RulesTests': 'Unit test bundle', 'ChecklistTests': 'Unit test bundle', 'ChecklistUITests': 'UI test bundle'})
        found, above = self.cases(said)
        self.assertEqual({name: one['result'] for name, one in found.items()}, {'ShoppingListTests/testA()': 'Failed', 'TitleTests/testA()': 'Passed', 'TitleTests/testB()': 'Skipped', 'ShoppingTests/testA()': 'Passed'})
        self.assertEqual([(one['name'], one['sourceLocation']) for one in found['ShoppingListTests/testA()']['children']], [('A.swift:3: wrong', {'filePath': '/src/A.swift', 'lineNumber': 3})])
        self.assertEqual(found['TitleTests/testA()']['durationInSeconds'], 0.1)
        self.assertEqual((above['Tests'], above['RulesTests'], above['ChecklistTests'], above['ChecklistUITests']), ('Failed', 'Failed', 'Passed', 'Passed'))
        self.assertNotIn('Logs', [one.name for one in (self.dir / 'checklist/out').iterdir()], 'the line names one place, and that is the one')

    def test_results_are_never_written_over_others(self):
        for action in (['test'], ['test-without-building']):
            self.file('checklist/r.xcresult/mine', 'x')
            before = len(self.said(self.bkit))
            done = self.line(*action, *LINE, '-resultBundlePath', 'r.xcresult', code=64)
            self.assertIn("-resultBundlePath 'r.xcresult' is there already", done.stderr)
            self.assertEqual((len(self.said(self.bkit)), [one.name for one in (self.dir / 'checklist/r.xcresult').iterdir()]), (before, ['mine']), 'said before anything is built')

    def test_results_in_the_derived_data(self):
        done = self.line('test', *LINE)
        self.assertNotIn('Failing tests:', done.stdout)
        [folder] = (self.dir / 'checklist/out/Logs/Test').iterdir()
        self.assertRegex(folder.name, r'^Test-Checklist-\d{4}\.\d\d\.\d\d_\d\d-\d\d-\d\d-[+-]\d{4}\.xcresult$')
        self.assertEqual(len(self.cases(json.loads(self.results(folder).stdout))[0]), 4)
        done = self.line('test', '-scheme', 'Checklist', '-sdk', 'iphonesimulator')
        self.assertNotIn('the results:', done.stderr, 'the line names no folder, so nobody would find them')
        done = self.line('test', '-scheme', 'Checklist', '-sdk', 'iphonesimulator', '-resultBundlePath', self.file('a file') / 'r.xcresult', code=70)
        self.assertIn('the results could not be written: ', done.stderr)
        self.assertIn('** TEST FAILED **', done.stdout)
        self.line('build-for-testing', *LINE)
        file = self.folder / self.made()[0]
        self.line('test-without-building', '-xctestrun', file, '-resultBundlePath', self.dir / 'there.xcresult', cwd='.')
        self.assertEqual(len(self.cases(json.loads(self.results(self.dir / 'there.xcresult').stdout))[0]), 4)

    def test_a_run_that_proves_nothing(self):
        self.tests['no phone'] = 'there is no phone'
        done = self.line('test', *LINE, '-resultBundlePath', 'r.xcresult', code=70)
        self.assertNotIn('Failing tests:', done.stdout)
        self.assertFalse((self.dir / 'checklist/r.xcresult').exists(), 'no results where nothing ran')
        del self.tests['no phone']
        self.tests['ChecklistTests']['TitleTests/testB'] = None
        self.line('test', *LINE, '-resultBundlePath', 'r.xcresult', code=70)
        found, above = self.cases(json.loads(self.results(self.dir / 'checklist/r.xcresult').stdout))
        self.assertEqual((found['TitleTests/testB()']['result'], above['ChecklistTests'], above['Tests']), ('Failed', 'Failed', 'Failed'), 'a tool that counts failures must not take it for a pass')
        self.assertIn('there is no result of this test', found['TitleTests/testB()']['children'][0]['name'])

    def test_the_phone_of_the_line(self):
        line = ('-scheme', 'Checklist', '-destination', 'platform=iOS Simulator,name=iPhone 16,OS=27.2')
        self.assertIn('no effect here: name=iPhone 16,OS=27.2 of -destination (Frostline chooses the phone that the tests run on)', self.line('test', *line).stderr)
        self.assertNotIn('of -destination', self.line('build-for-testing', *line).stderr, 'a build is for all of them')

    def test_what_xcresulttool_does_not_do(self):
        tool, xcode = self.dir / 'kit/swb/bin/xcresulttool', self.file('x.xcresult/Info.plist').parent
        other = self.file('o.xcresult/frostline-results.json', '{"form": "frostline-results-9", "tests": {}}').parent
        broken = self.file('b.xcresult/frostline-results.json', '{').parent
        self.assertRegex(self.run_tool(tool, 'version').stdout, r'^xcresulttool version 23021 \(.*not Apple')
        for words, code, says in ((['get', 'test-results', 'summary', '--path', xcode], 64, 'is not done here'), (['get', '--legacy', '--path', xcode, '--format', 'json'], 64, 'is not done here'), ([], 64, 'is not done here'),
                                  (['get', 'test-results', 'tests'], 64, '--path'), (['get', 'test-results', 'tests', '--path', xcode, '--test-id', 'a'], 64, "'--test-id' is not known"),
                                  (['get', 'test-results', 'tests', '--path', self.dir / 'no'], 66, 'does not exist'), (['get', 'test-results', 'tests', '--path', xcode], 65, "a result bundle of Xcode's"),
                                  (['get', 'test-results', 'tests', '--path', self.dir], 65, 'has no results of Frostline'), (['get', 'test-results', 'tests', '--path', other], 65, 'frostline-results-9'),
                                  (['get', 'test-results', 'tests', '--path', broken], 65, 'cannot be read')):
            with self.subTest(words):
                done = self.run_tool(tool, *words, code=code)
                self.assertIn(says, done.stderr)
                self.assertEqual(done.stdout, '')

    def test_names_and_runs_in_the_results(self):
        with mock.patch.object(sys, 'path', [str(ROOT / 'swb'), *sys.path]):
            import results
            import testlist
            import testrun
        source = self.file('Old.m', '@implementation OldTests\n- (void)testOld {}\n- (void)helper {}\n@end\n@implementation Others\n- (void) testIt {}\n@end')
        bundle = types.SimpleNamespace(name='KitTests', kind='logic', package=False, sources=[source])

        def one(suite, name, state, swift=False, tries=(), failures=()):
            made = testrun.Result('x', state, 75.4, failures, test=testlist.Test('KitTests', suite, name, swift))
            made.tries = list(tries)
            return made
        wrong = ('/s/A.swift', '4', 'wrong\nand more')
        outcomes = [(bundle, [one('OldTests', 'testOld', 'passed'), one('NewTests', 'testOld', 'expected_failure'), one('Outer.Inner', 'deep(n:)', 'failed', True, failures=[wrong]), one('', 'alone()', 'crashed', True),
                              one('NewTests', 'testFlaky', 'flaky', tries=[('failed', 1.5, [wrong]), ('no-result', None, []), ('passed', 0.5, [])], failures=[wrong]),
                              testrun.Result('KitTests/"says a/b"', 'failed')], ['the run did not come to its end'])]
        said = results.tests(outcomes)
        found, above = self.cases(said)
        self.assertEqual({name: one['result'] for name, one in found.items()}, {'OldTests/testOld': 'Passed', 'NewTests/testOld()': 'Expected Failure', 'Outer/Inner/deep(n:)': 'Failed', 'alone()': 'Failed',
                                                                              'NewTests/testFlaky()': 'Passed', 'says a/b': 'Failed'})
        self.assertEqual((above['OldTests'], above['Inner'], above['Outer']), ('Passed', 'Failed', 'Failed'))
        runs = found['NewTests/testFlaky()']['children']
        self.assertEqual([(each['nodeType'], each['name'], each['result'], each.get('durationInSeconds')) for each in runs],
                         [('Repetition', 'First Run', 'Failed', 1.5), ('Repetition', 'Retry 1', 'Failed', None), ('Repetition', 'Retry 2', 'Passed', 0.5)])
        self.assertEqual(([each['name'] for each in runs[0]['children']], runs[2]['children']), (['A.swift:4: wrong\nand more'], []))
        self.assertIn('no result', runs[1]['children'][0]['name'])
        self.assertEqual(found['OldTests/testOld']['duration'], '1m 15s')
        self.assertEqual(said['testNodes'][0]['children'][0]['children'][-1], {'nodeType': 'Failure Message', 'name': 'the run did not come to its end', 'children': []})
        self.assertEqual(results.failing(outcomes), ['Outer/Inner/deep(n:)', 'alone()', 'says a/b'])
        short = results.tests([(bundle, [one('OldTests', 'testOld', 'passed')], ['the run did not come to its end'])])['testNodes'][0]
        self.assertEqual((short['result'], short['children'][0]['result'], short['children'][0]['children'][0]['result']), ('Failed', 'Failed', 'Passed'), 'all that ran passed, and nobody knows what is missing')

    # ------------------------------------------------------------ packages
    def test_names_in_the_bundle_of_a_package(self):
        with mock.patch.object(sys, 'path', [str(ROOT / 'swb'), *sys.path]):
            import products
            import testlist
        swift = [testlist.Test('Kit', 'More', 'two()', True, 'MoreTests'), testlist.Test('Kit', 'Outer.Inner', 'deep()', True, 'MoreTests'), testlist.Test('Kit', 'Other', 'one()', True, 'KitTests')]
        with mock.patch.object(testlist, 'swift_tests', lambda *_: (swift, False)), mock.patch.object(testlist, 'modules', lambda _: {'Old': 'KitTests'}):
            bundle = types.SimpleNamespace(name='Kit', program=None, package=True)
            self.assertEqual(products.identifiers(bundle, ['MoreTests']), ['MoreTests.More/two()', 'MoreTests.Outer/Inner/deep()'])
            self.assertEqual(products.identifiers(bundle, ['KitTests']), ['Old', 'KitTests.Old', 'KitTests.Other/one()'])
            self.assertEqual(products.identifiers(bundle, ['KitTests/Old/testA()', 'MoreTests/More/two()']), ['Old/testA', 'KitTests.Old/testA', 'MoreTests.More/two()'])

    def test_a_package(self):
        self.file('Kit/Package.swift', 'let package = Package(name: "Kit", targets: [.testTarget(name: "KitTests")])')
        self.file('Kit/Tests/KitTests/A.swift', 'import XCTest')
        self.stand_in(self.dir / 'kit/swift/usr/bin/swift', "print(json.dumps({'name': 'Kit', 'products': [{'name': 'KitLibrary'}], 'targets': [{'name': 'Kit', 'type': 'regular'}, {'name': 'KitTests', 'type': 'test'}]}))")
        self.tests = {'Kit': {'KitTests/testA': 'passed'}}
        line = ('-scheme', 'Kit-Package', '-sdk', 'iphonesimulator', '-derivedDataPath', 'out')
        self.line('build-for-testing', *line, cwd='Kit')
        folder = self.dir / 'Kit/out/Build/Products'
        self.assertEqual(sorted(str(one.relative_to(folder)) for one in folder.rglob('*') if one.is_file()), sorted(['Kit-Package_iphonesimulator27.3-arm64.xctestrun', *('Debug-iphonesimulator/KitPackageTests.xctest/' + one for one in (
            'Info.plist', 'KitPackageTests', 'Kit_Kit.bundle/a.json', 'Frameworks/libKit.dylib'))]), 'its resources and libraries lie in it')
        one = plistlib.loads((folder / 'Kit-Package_iphonesimulator27.3-arm64.xctestrun').read_bytes())['TestConfigurations'][0]['TestTargets'][0]
        self.assertTrue(one['TestingEnvironmentVariables']['DYLD_LIBRARY_PATH'].startswith('__TESTROOT__/Debug-iphonesimulator/KitPackageTests.xctest/Frameworks:'))
        words = [one for one in self.said(self.bkit) if one[0] == 'spm'][0]
        self.assertTrue([one for one in words if re.search(r'/resources-[0-9a-f]{16}\.o$', one)], 'what finds the resources is linked into the tests')
        shutil.move(folder, self.dir / 'elsewhere')
        self.assertIn('passed   Kit/KitTests/testA', self.line('test-without-building', '-xctestrun', self.dir / 'elsewhere/Kit-Package_iphonesimulator27.3-arm64.xctestrun', cwd='.').stdout)
        self.assertNotIn('--same-path', self.said(self.frostline)[-2], 'no folder of the machine that built it')
        self.assertIn('passed   Kit/KitTests/testA', self.line('test', *line, cwd='Kit').stdout)
        self.assertEqual(self.runs('test', *line, '-retry-tests-on-failure', cwd='Kit'), {None}, 'Frostline refuses these words without an app')
        self.tests['Kit']['KitTests/testA'] = 'failed'
        for words, times in ((), 1), (('-retry-tests-on-failure',), 3):
            before = len(self.said(self.frostline))
            self.line('test', *line, *words, code=65, cwd='Kit')
            self.assertEqual(len([one for one in self.said(self.frostline)[before:] if '--junit' in one]), times)
        self.assertIn('does not contain a scheme named "No"', self.line('build-for-testing', '-scheme', 'No', '-sdk', 'iphonesimulator', code=65, cwd='Kit').stderr)
        self.assertIn('there is no test target Nope; there are: KitTests', self.line('build-for-testing', *line, '-only-testing:Nope', code=65, cwd='Kit').stderr)


if __name__ == '__main__':
    unittest.main()
