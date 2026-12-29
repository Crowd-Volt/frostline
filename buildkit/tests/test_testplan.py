"""swb/testplan.py: what the Test action of a scheme and a test plan say, and which scheme is taken when nobody names one"""
import json
import sys

from support import ROOT, Case, unittest

sys.path.insert(0, str(ROOT / 'swb'))
import schemes                      # noqa: E402
import testplan                     # noqa: E402


def testable(name, inside='', words='', container='App.xcodeproj'):
    return ('<TestableReference %s><BuildableReference BlueprintIdentifier="%s-ID" BuildableName="%s.xctest" BlueprintName="%s" ReferencedContainer="container:%s"/>%s</TestableReference>'
            % (words, name, name, name, container, inside))


def named(kind, *names):
    return '<%s>%s</%s>' % (kind, ''.join('<Test Identifier="%s"/>' % one for one in names), kind)


class Plans(Case):
    def setUp(self):
        super().setUp()
        self.file('App.xcodeproj/project.pbxproj', '// !$*UTF8*$!\n{ objects = { P0 = { isa = PBXProject; targets = (); }; }; rootObject = P0; }\n')
        self.path = self.dir / 'App.xcodeproj'

    def scheme(self, name, *testables, action='buildConfiguration="Debug"', rest='', launch=''):
        self.file('App.xcodeproj/xcshareddata/xcschemes/%s.xcscheme' % name, '<Scheme><BuildAction/><TestAction %s><Testables>%s</Testables>%s</TestAction><LaunchAction buildConfiguration="Release">%s</LaunchAction></Scheme>'
                  % (action, ''.join(testables), rest, launch))
        return schemes.Scheme(name, self.path, schemes.files(self.path)[name])

    def plan(self, name, **said):
        self.file(name, json.dumps(dict({'configurations': [], 'defaultOptions': {}, 'testTargets': [], 'version': 1}, **said)))

    def target(self, name, container='App.xcodeproj', **more):
        return dict({'target': {'containerPath': 'container:' + container, 'identifier': name, 'name': name}}, **more)

    def test_the_test_action(self):
        wish = testplan.of_scheme(self.scheme('App', testable('AppTests', named('SkippedTests', 'Slow', 'Old/testOne()')), testable('UITests', words='skipped="YES"'),
                                              testable('KitTests', named('SelectedTests', 'Kit/testAdds'), 'useTestSelectionWhitelist="YES"', 'Packages/Kit'),
                                              testable('Nothing', words='useTestSelectionWhitelist="YES"'), action='buildConfiguration="Testing"'))
        self.assertEqual(wish.configuration, 'Testing')
        self.assertEqual(wish.targets, [('AppTests', self.path), ('KitTests', self.dir / 'Packages/Kit'), ('Nothing', self.path)])
        self.assertEqual((wish.off, wish.leave), ([('UITests', self.path)], {'AppTests': ['Slow', 'Old/testOne()']}))
        self.assertEqual(wish.only, {'KitTests': ['Kit/testAdds'], 'Nothing': []}, 'a target of which nothing is selected runs nothing')
        self.assertTrue(wish.knows('UITests') and wish.knows('AppTests') and not wish.knows('Other'))

    def test_variables_and_arguments(self):
        def said(where):
            return ('<EnvironmentVariables><EnvironmentVariable key="PLACE" value="%s"/><EnvironmentVariable key="OFF" value="1" isEnabled="NO"/></EnvironmentVariables>'
                    '<CommandLineArguments><CommandLineArgument argument="-from %s"/><CommandLineArgument argument="-off" isEnabled="NO"/></CommandLineArguments>') % (where, where)
        for words, expected in (('', 'launch'), ('shouldUseLaunchSchemeArgsEnv="YES"', 'launch'), ('shouldUseLaunchSchemeArgsEnv="NO"', 'test')):
            with self.subTest(words):
                wish = testplan.of_scheme(self.scheme('App', action=words, rest=said('test'), launch=said('launch')))
                self.assertEqual((wish.variables, wish.arguments), ({'PLACE': expected}, ['-from ' + expected]))

    def test_a_plan_goes_before_the_list_of_the_scheme(self):
        self.plan('Plans/First.xctestplan')
        self.plan('Plans/Second.xctestplan', testTargets=[self.target('AppTests', skippedTests=['A/testOne()']), self.target('Off', enabled=False), self.target('KitTests', 'Kit', selectedTests=['K'])],
                  defaultOptions={'environmentVariableEntries': [{'key': 'A', 'value': '1'}, {'key': 'B', 'value': '1', 'enabled': False}], 'commandLineArgumentEntries': [{'argument': '-one'}]},
                  configurations=[{'name': 'Off', 'enabled': False, 'options': {'environmentVariableEntries': [{'key': 'A', 'value': '3'}]}}, {'name': 'German', 'options': {'environmentVariableEntries': [{'key': 'A', 'value': '2'}], 'commandLineArgumentEntries': [{'argument': '-two', 'enabled': True}]}}, {'name': 'French'}])
        both = '<TestPlans><TestPlanReference reference="container:Plans/First.xctestplan"/><TestPlanReference reference="container:Plans/Second.xctestplan" default="YES"/></TestPlans>'
        scheme = self.scheme('App', testable('Old', named('SkippedTests', 'X')), rest=both)
        wish = testplan.of_scheme(scheme)
        self.assertEqual((wish.plan, wish.targets, wish.off), ('Second', [('AppTests', self.path), ('KitTests', self.dir / 'Kit')], [('Off', self.path)]))
        self.assertEqual((wish.leave, wish.only), ({'AppTests': ['A/testOne()']}, {'KitTests': ['K']}))
        self.assertEqual((wish.variables, wish.arguments), ({'A': '2'}, ['-one', '-two']), 'the values of the configuration win')
        self.assertIn('2 configurations', wish.notes[0])
        self.assertEqual(testplan.of_scheme(scheme, 'First').targets, [])
        with self.assertRaisesRegex(testplan.Unreadable, 'no test plan Third; it has First, Second'):
            testplan.of_scheme(scheme, 'Third')

    def test_both_forms_of_a_selection(self):
        self.assertEqual(testplan.names(['A', 'B/testOne()']), ['A', 'B/testOne()'])
        self.assertEqual(testplan.names({'suites': [{'name': 'A'}, {'name': 'B', 'testFunctions': ['one()', 'two(n:)']}, {'name': 'C', 'suites': [{'name': 'D', 'testFunctions': ['x()']}]}], 'testFunctions': ['free()'],
                                         'xctestClasses': [{'name': 'E', 'xctestMethods': ['testOne()']}]}), ['free()', 'A', 'B/one()', 'B/two(n:)', 'C/D/x()', 'E/testOne()'])
        for wrong in ({'tags': ['slow']}, 'A', [1], {'suites': [{'name': 'A', 'tags': []}]}):
            with self.subTest(wrong), self.assertRaises(ValueError):
                testplan.names(wrong)

    def test_a_plan_that_cannot_be_read(self):
        scheme = self.scheme('App', rest='<TestPlans><TestPlanReference reference="container:A.xctestplan" default="YES"/></TestPlans>')
        for content in (None, '{', '{"testTargets": [{}]}', '{"testTargets": [{"target": {"name": "T"}, "skippedTests": {"tags": []}}]}'):
            with self.subTest(content), self.assertRaisesRegex(testplan.Unreadable, 'A.xctestplan cannot be read'):
                if content:
                    self.file('A.xctestplan', content)
                testplan.of_scheme(scheme)

    def test_which_scheme(self):
        self.assertIsNone(testplan.choose(self.path, []))
        self.scheme('Empty')
        self.assertIsNone(testplan.choose(self.path, []), 'a scheme that tests nothing')
        self.scheme('One', testable('A'))
        self.assertEqual(testplan.choose(self.path, []).name, 'One')
        self.scheme('Two', testable('A'), testable('B'))
        chosen = testplan.choose(self.path, [])
        self.assertEqual((chosen.name, len(chosen.notes)), ('Two', 1), 'the one that tests most, and it is said')
        self.scheme('App', testable('A'))
        self.assertEqual(testplan.choose(self.path, []).name, 'App', 'the one with the name of the project')
        self.assertEqual(testplan.choose(self.path, ['B']).name, 'Two')
        self.assertIsNone(testplan.choose(self.path, ['C']))
        self.assertEqual(testplan.choose(self.path, [], scheme='One').name, 'One')
        with self.assertRaisesRegex(ValueError, 'does not contain a scheme named "Three"'):
            testplan.choose(self.path, [], scheme='Three')
        self.assertEqual(sorted(testplan.targets(self.path)), ['A', 'B'])

    def test_one_broken_scheme_among_others(self):
        gone = '<TestPlans><TestPlanReference reference="container:Gone.xctestplan"/></TestPlans>'
        self.scheme('Broken', testable('A'), rest=gone)
        with self.assertRaisesRegex(testplan.Unreadable, 'Gone.xctestplan cannot be read'):
            testplan.choose(self.path, [])
        self.scheme('One', testable('A'))
        chosen = testplan.choose(self.path, [])
        self.assertEqual((chosen.name, len(chosen.notes)), ('One', 1))
        self.assertIn('the scheme Broken is passed over', chosen.notes[0])
        self.assertEqual((testplan.choose(self.path, [], scheme='One').notes, testplan.targets(self.path)), ([], ['A']))
        self.scheme('App', testable('A'), rest=gone)
        with self.assertRaisesRegex(testplan.Unreadable, 'the scheme App has the name of the project and is of no use'):
            testplan.choose(self.path, [])
        self.assertEqual(testplan.choose(self.path, ['A']).name, 'One')

    def test_a_configuration_of_its_own_is_said(self):
        self.scheme('App', testable('UITests'))
        self.scheme('Suite', testable('UITests'), action='buildConfiguration="Suite"')
        wish = testplan.choose(self.path, ['UITests'])
        self.assertEqual(wish.configuration, 'Debug')
        self.assertIn('Suite', wish.notes[0])

    def test_a_plan_finds_its_scheme(self):
        self.plan('Night.xctestplan', testTargets=[self.target('A')])
        self.scheme('App', testable('A'))
        self.scheme('Other', rest='<TestPlans><TestPlanReference reference="container:Night.xctestplan"/></TestPlans>')
        self.assertEqual(testplan.choose(self.path, [], plan='Night').name, 'Other')
        with self.assertRaisesRegex(testplan.Unreadable, 'no scheme has the test plan Day'):
            testplan.choose(self.path, [], plan='Day')

    def test_settings_in_values(self):
        self.assertEqual(testplan.expanded('$(SRCROOT)/a ${SRCROOT} $(OTHER)', {'SRCROOT': '/x'}), '/x/a /x $(OTHER)')


if __name__ == '__main__':
    unittest.main()
