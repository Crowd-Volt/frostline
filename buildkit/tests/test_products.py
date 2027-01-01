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
        self.assertEqual(self.runs('test-without-building', '-xctestrun', self.folder / names[1], '-retry-tests-on-failure'), {'3'})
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
        self.assertEqual(self.runs('test', *line, '-retry-tests-on-failure', cwd='Kit'), {'3'})
        self.assertIn('does not contain a scheme named "No"', self.line('build-for-testing', '-scheme', 'No', '-sdk', 'iphonesimulator', code=65, cwd='Kit').stderr)
        self.assertIn('there is no test target Nope; there are: KitTests', self.line('build-for-testing', *line, '-only-testing:Nope', code=65, cwd='Kit').stderr)


if __name__ == '__main__':
    unittest.main()
