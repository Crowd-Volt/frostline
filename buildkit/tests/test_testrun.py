"""swb/testrun.py: the file that describes a run, and what comes out of Frostline's answer. Every sentence of a log here is one that a phone wrote."""
import contextlib
import io
import json
import os
import plistlib
import sys
from pathlib import Path
from xml.etree import ElementTree

from support import ROOT, Case, load, unittest

flb = load('flb')
sys.path.insert(0, str(ROOT / 'swb'))
import testlist                     # noqa: E402
import testrun                      # noqa: E402

FROSTLINE = '''
import os, plistlib
words, here = sys.argv[1:], os.path.dirname(os.path.abspath(__file__))
def option(name): return words[words.index(name) + 1] if name in words else None
answer = json.load(open(here + '/answer.json'))
if 'logs' in words:
    print(json.dumps({'ok': True, 'lines': answer.get('app' if '--service' in words else 'log', {}).get(option('--run'), [])}))
elif '--list' in words:
    print(json.dumps(answer['list']))
elif 'down' in words:
    print('{"ok": true}')
elif '--headless' in words:
    before = sum('--headless' in line for line in open(sys.argv[0] + '.said')) - 1
    if 'junit' in answer: open(option('--junit'), 'w').write(answer['junit'] if isinstance(answer['junit'], str) else answer['junit'][before])
    print('\\n'.join(answer['log']['headless']) + '\\n' + json.dumps(answer['said']), file=sys.stderr)
    sys.exit(answer.get('exit', 0))
else:
    print(json.dumps(answer['said']))
'''


class Runs(Case):
    def setUp(self):
        super().setUp()
        self.frostline = self.stand_in(self.dir / 'frostline', FROSTLINE)
        os.environ['FROSTLINE'] = str(self.frostline)
        self.addCleanup(os.environ.pop, 'FROSTLINE')
        self.source = self.file('src/ShopTests.swift', 'import XCTest\n\nfinal class ShopTests: XCTestCase {\n    func testOne() {}\n    func testTwo() {}\n    override class func setUp() {}\n}\n'
                                'struct Suite {\n    @Test func one() {}\n}\n')

    def bundle(self, kind='hosted', tests=('testOne', 'testTwo'), swift=(), **more):
        products = self.dir / 'products/ShopTests/Debug-iphonesimulator'
        path = products / {'hosted': 'Shop.app/PlugIns/ShopTests.xctest', 'ui': 'ShopTests-Runner.app/PlugIns/ShopTests.xctest', 'logic': 'ShopTests.xctest'}[kind]
        self.file(path / 'Info.plist', plistlib.dumps({'CFBundleExecutable': 'ShopTests'}))
        if kind != 'logic':
            self.file(path.parents[1] / 'Info.plist', plistlib.dumps({'CFBundleIdentifier': 'dev.example.Host'}))
        one = testrun.Bundle('ShopTests', kind, path, products, products / 'Shop.app' if kind != 'logic' else None, [self.source], root=self.dir / 'src')
        one.tests = [testlist.Test('ShopTests', 'ShopTests', name) for name in tests] + [testlist.Test('ShopTests', suite, name, True, 'ShopTests') for suite, name in swift]
        for name, value in more.items():
            setattr(one, name, value)
        return one

    def phone(self):
        return testrun.Phone('p', 'flb-my_shop-', self.dir / 'products/ShopTests', self.dir / 'results', 30, runs=getattr(self, 'runs', 1))

    def ran(self, bundle, tests=(), log=(), app=(), answer=(), junit=None, pictures=()):
        """What Phone.run() makes of a run with these TESTS, [(name, result, more)], and this LOG"""
        folder = self.dir / 'evidence'
        found = [dict({'class': 'ShopTests.ShopTests', 'name': name, 'result': result, 'seconds': 0.5}, **more) for name, result, more in ((*one, {})[:3] for one in tests)]
        self.file('evidence/summary.json', json.dumps({'tests': found, 'iterations_detail': [{'name': 'start-1'}]}))
        for name in pictures:
            self.file('evidence/same-path/0/' + name, b'picture')
        said = dict({'ok': True, 'finished': True, 'test_dir': str(folder)}, **dict(answer))
        said = {name: value for name, value in said.items() if value is not None}
        self.file('answer.json', json.dumps({'said': said, 'log': {'start-1': list(log), 'headless': list(log)}, 'app': {'start-1': list(app)}, **({'junit': junit} if junit else {})}))
        return self.phone().run(bundle)

    def words(self):
        """The words of the last call of `frostline test`"""
        return [one for one in self.said(self.frostline) if 'test' in one][-1]

    # ------------------------------------------------------------ the file
    def target(self, bundle):
        phone = self.phone()
        phone.describe(bundle)
        said = plistlib.loads(phone.file.read_bytes())
        self.assertEqual(said['__xctestrun_metadata__'], {'FormatVersion': 2})
        return said['TestConfigurations'][0]['TestTargets'][0]

    def test_tests_inside_of_an_app(self):
        one = self.target(self.bundle(variables={'A': '1'}, arguments=['-x'], library=True))
        self.assertEqual((one['BlueprintName'], one['EnvironmentVariables'], one['CommandLineArguments'], one['IsAppHostedTestBundle']), ('ShopTests', {'A': '1'}, ['-x'], True))
        self.assertEqual((one['TestHostPath'], one['TestBundlePath'], one['TestHostBundleIdentifier']),
                         ('__TESTROOT__/Debug-iphonesimulator/Shop.app', '__TESTHOST__/PlugIns/ShopTests.xctest', 'dev.example.Host'))
        self.assertEqual(one['TestingEnvironmentVariables']['DYLD_INSERT_LIBRARIES'],
                         '__PLATFORMS__/iPhoneSimulator.platform/Developer/usr/lib/libXCTestBundleInject.dylib:__TESTHOST__/Frameworks/libflbfailures.dylib')
        self.assertNotIn('IsUITestBundle', one)
        self.assertNotIn('OnlyTestIdentifiers', one)

    def test_ui_tests(self):
        one = self.target(self.bundle('ui', library=True))
        self.assertEqual((one['IsUITestBundle'], one['TestHostPath'], one['UITargetAppPath']), (True, '__TESTROOT__/Debug-iphonesimulator/ShopTests-Runner.app', '__TESTROOT__/Debug-iphonesimulator/Shop.app'))
        self.assertEqual(one['TestingEnvironmentVariables']['DYLD_INSERT_LIBRARIES'], '__TESTHOST__/Frameworks/libflbfailures.dylib')
        self.assertEqual(one['TestingEnvironmentVariables']['FLB_PICTURES'], str(self.dir / 'results/ShopTests/pictures'))

    def test_tests_without_an_app(self):
        one = self.target(self.bundle('logic', library=True))
        self.assertEqual((one['TestBundlePath'], one.get('IsAppHostedTestBundle')), ('__TESTROOT__/Debug-iphonesimulator/ShopTests.xctest', None))
        self.assertEqual(one['TestingEnvironmentVariables']['DYLD_INSERT_LIBRARIES'], '__TESTROOT__/Debug-iphonesimulator/libflbfailures.dylib')

    def test_the_chosen_ones(self):
        bundle = self.bundle(swift=[('Suite', 'one()')])
        bundle.chosen = [bundle.tests[1], bundle.tests[2]]
        self.assertEqual(self.target(bundle)['OnlyTestIdentifiers'], ['ShopTests/testTwo', 'ShopTests.Suite/one()'])
        logic = self.bundle('logic', chosen=bundle.chosen)
        self.ran(logic, junit='<testsuites><testcase classname="ShopTests.ShopTests" name="testTwo" time="0.1"/></testsuites>')
        self.assertEqual([self.words()[at + 1] for at, word in enumerate(self.words()) if word == '--only'], ['ShopTests/testTwo', 'ShopTests.Suite/one()'])

    def test_the_kind_of_phone_that_was_asked_for(self):
        duo = ['--device-type', 'iphone-duo-closed', '--runtime', '27.2-duo']
        self.addCleanup(testrun.flb.KIND.clear)
        for kind in ('hosted', 'logic'):
            for asked in ([], duo):
                testrun.flb.KIND[:] = asked
                self.ran(self.bundle(kind), [('testOne', 'passed')], junit='<testsuites><testcase classname="ShopTests.ShopTests" name="testOne" time="0.1"/></testsuites>')
                self.assertEqual([self.words()[at:at + 2] for at, word in enumerate(self.words()) if word in ('--device-type', '--runtime')], [asked[:2], asked[2:]] if asked else [])

    # ------------------------------------------------------------ which tests there are
    def test_a_suite_inside_of_a_suite(self):
        """Frostline 4.12 (stack/xct/xctconfig2.m) reads only names with one / when tests run in an app"""
        one = self.bundle(tests=('testOne',), swift=[('Suite', 'one()'), ('Suite.Inner', 'deep()'), ('Suite.Inner', 'other()')])
        old, top, deep, other = one.tests
        for kind, chosen, said in (('hosted', [old, top], {'OnlyTestIdentifiers': ['ShopTests/testOne', 'ShopTests.Suite/one()']}), ('hosted', [old, deep, other], {'SkipTestIdentifiers': ['ShopTests.Suite/one()']}),
                                   ('hosted', [deep], {'SkipTestIdentifiers': ['ShopTests.ShopTests/testOne', 'ShopTests.Suite/one()']}), ('logic', [deep], {'OnlyTestIdentifiers': ['ShopTests.Suite/Inner/deep()']})):
            one.kind, one.chosen = kind, chosen
            self.assertEqual(testrun.selection(one), said)
        one = self.bundle(tests=('testOne',), swift=[('Suite', 'one()'), ('Suite.Inner', 'deep()'), ('Suite.Inner', 'other()')])
        one.chosen = [one.tests[2]]
        results, lacking = self.ran(one, [(name, 'passed', {'class': 'SwiftTesting'}) for name in ('deep()', 'other()')])
        self.assertEqual(([each.name for each in results], lacking), (['ShopTests/Suite/Inner/deep()'], []), 'the other ran too, and nobody asked for it')

    def test_the_names_come_from_the_bundle(self):
        self.file('answer.json', json.dumps({'list': {'ok': True, 'tests': ['ShopTests/testOne'], 'swift_testing': True}}))
        found = [testlist.Test('ShopTests', 'Suite', 'one()', True, 'Kit')]
        with unittest.mock.patch.object(testlist, 'swift_tests', return_value=(found, True)), unittest.mock.patch.object(testlist, 'modules', return_value={'ShopTests': 'ModelTests'}):
            bundle = self.bundle()
            self.phone().names(bundle)
            self.assertEqual(([str(one) for one in bundle.tests], bundle.own_choice), (['ShopTests/ShopTests/testOne', 'ShopTests/Suite/one()'], True))
            package = self.bundle(package=True)
            self.phone().names(package)
            self.assertEqual([str(one) for one in package.tests], ['ModelTests/ShopTests/testOne', 'Kit/Suite/one()'], 'a package has several targets in one bundle')
            found.clear()
            with self.assertRaisesRegex(flb.Fail, 'names are not in its symbols'):
                self.phone().names(bundle)
        self.file('answer.json', json.dumps({'list': {'ok': False, 'message': 'no such bundle'}}))
        with self.assertRaisesRegex(flb.Fail, 'no such bundle'):
            self.phone().names(self.bundle())

    # ------------------------------------------------------------ what came out
    def test_all_is_well(self):
        bundle = self.bundle(swift=[('Suite', 'one()'), ('Suite', 'many(of:)')])
        results, lacking = self.ran(bundle, [('testOne', 'passed'), ('testTwo', 'skipped'), ('one()', 'passed', {'class': 'SwiftTesting'}), ('"a name for people"', 'passed', {'class': 'SwiftTesting'})])
        self.assertEqual([(one.name, one.state, one.right) for one in results], [('ShopTests/ShopTests/testOne', 'passed', True), ('ShopTests/ShopTests/testTwo', 'skipped', True),
                                                                                ('ShopTests/Suite/one()', 'passed', True), ('ShopTests/"a name for people"', 'passed', True)])
        self.assertEqual(lacking, [])

    def test_a_test_without_a_result_is_missed(self):
        for swift, tests, missed in (((), [('testOne', 'passed')], 'ShopTests/ShopTests/testTwo'),
                                     ([('Suite', 'one()')], [('testOne', 'passed'), ('testTwo', 'passed')], 'ShopTests/Suite/one()'),
                                     ([('Suite', 'one()'), ('Suite', 'two()')], [('testOne', 'passed'), ('testTwo', 'passed'), ('"people"', 'passed', {'class': 'SwiftTesting'})], 'ShopTests/Suite/')):
            with self.subTest(missed):
                results, lacking = self.ran(self.bundle(swift=swift), tests)
                self.assertIn(missed, ' '.join(one.name for one in results if one.state == 'missing'))
                self.assertEqual(len(lacking), 1)
                self.assertIn('no result', lacking[0])

    def test_a_run_that_did_not_come_to_its_end(self):
        _, lacking = self.ran(self.bundle(), [('testOne', 'passed'), ('testTwo', 'passed')], answer={'ok': False, 'finished': False, 'stops': ['timeout']})
        self.assertEqual(lacking, ['the run did not come to its end (timeout)'])

    def test_a_class_that_chooses_its_tests_itself(self):
        results, lacking = self.ran(self.bundle(own_choice=True), [('testOne', 'passed', {'class': 'ShopTests.Other'})])
        self.assertEqual(([one.state for one in results], lacking), (['passed', 'skipped', 'skipped'], []))
        self.assertIn('left it out', results[1].failures[0][2])
        results, lacking = self.ran(self.bundle(own_choice=True), [('testOne', 'passed')])
        self.assertEqual(len(lacking), 1, 'it ran one of the class, so the other should have run too')

    def test_nothing_ran(self):
        for tests, log, answer, why in (((), (), {'ok': False, 'message': 'no phone', 'next': 'frostline up'}, 'nothing ran: no phone\nfrostline up'),
                                        ((), ('frostline test: XCTest needs the Xcode XCTest files: sudo bash install.sh --xctest-platform DIR',), {'ok': False, 'message': 'exit 125 and no answer'},
                                         'nothing ran: XCTest needs the Xcode XCTest files\nsudo bash install.sh --xctest-platform DIR'),
                                        ((), ('a line', "*** Terminating app due to uncaught exception 'X'", 'dyld[1]: Library not loaded: @rpath/Kit'), {'ok': False, 'message': 'exit'}, "nothing ran: exit\n*** Terminating app due to uncaught exception 'X'\ndyld")):
            with self.subTest(why), self.assertRaises(flb.Fail) as said:
                self.ran(self.bundle(), tests, log, answer=answer)
            self.assertIn(why, str(said.exception))

    def failed(self, *log, result='failed', kind='hosted', case=None, **more):
        case = case or {}
        log = ["Test Case '-[ShopTests.ShopTests testOne]' started.", *log]
        results, _ = self.ran(self.bundle(kind), [('testOne', result, case), ('testTwo', 'passed')], log, **more)
        return results[0]

    def test_where_it_failed(self):
        one = self.failed('/src/Shop.swift:7: error: -[ShopTests.ShopTests testOne] : XCTAssertEqual failed: ("1") is not equal to ("2")', '/src/Shop.swift:9: error: -[ShopTests.ShopTests testOne] : XCTAssertTrue failed',
                          "Test Case '-[ShopTests.ShopTests testOne]' failed (0.097 seconds).", "Test Case '-[ShopTests.ShopTests testTwo]' started.",
                          '/src/Shop.swift:20: error: -[ShopTests.ShopTests testTwo] : of another test')
        self.assertEqual(one.failures, [('/src/Shop.swift', '7', 'XCTAssertEqual failed: ("1") is not equal to ("2")'), ('/src/Shop.swift', '9', 'XCTAssertTrue failed')])
        one = self.failed('/src/Shop.swift:7: error: -[ShopTests.ShopTests testOne] : not equal:', 'the second line', 'frostline test: /x/xctest died of SIGTRAP')
        self.assertEqual(one.failures, [('/src/Shop.swift', '7', 'not equal:\nthe second line')])

    def test_a_failure_that_names_no_place(self):
        one = self.failed('<unknown>:0: error: -[ShopTests.ShopTests testOne] : failed: caught error: "Broken()"', "Test Case '-[ShopTests.ShopTests testOne]' failed (0.1 seconds).")
        self.assertEqual(one.failures, [(str(self.source), '4', 'failed: caught error: "Broken()"')], 'the line where the test begins')

    def test_the_line_of_a_call(self):
        tools = self.dir / 'kit'
        self.stand_in(tools / 'darwin-tools/dsymutil')
        self.stand_in(tools / 'swift/usr/bin/llvm-symbolizer', 'print("/other/XCTest.swift:3:1\\n\\n%s:0:0\\n\\n%s:5:9\\n\\n%s:4:1\\n")' % ((self.source,) * 3))
        with unittest.mock.patch.object(testrun, 'KIT', tools):
            one = self.failed('    t =     4.45s Tap "Add" Button', '    t =     5.25s     Find the "Add" Button', '    t =     7.36s Requesting snapshot of accessibility hierarchy for app with pid 5',
                              '<unknown>:0: error: -[ShopTests.ShopTests testOne] : Failed to tap "Add" Button: No matches found from input {(', "    Button, label: 'End'", ')}',
                              'flb: calls of -[ShopTests testOne]: 0x1f30 0x1a04', "Test Case '-[ShopTests.ShopTests testOne]' failed (8.1 seconds).", kind='ui', pictures=['ShopTests.testOne-1.png', 'ShopTests.testOne-1.txt'])
        self.assertEqual(one.failures, [(str(self.source), '5', 'Failed to tap "Add" Button: No matches found from input {(\n    Button, label: \'End\'\n)}')])
        self.assertEqual(self.said(tools / 'swift/usr/bin/llvm-symbolizer')[0][-2:], ['0x1f2f', '0x1a03'], 'the call, and not the instruction after it')
        self.assertEqual((one.step, one.picture), ('Tap "Add" Button', self.dir / 'results/ShopTests/pictures/ShopTests.testOne-1.png'))
        self.assertEqual(one.picture.read_bytes(), b'picture')
        self.assertIn('--same-path-rw', self.words())
        self.assertRegex(self.words()[self.words().index('--name') + 1], r'^flb-my-shop-ShopTests-\d+-\d+$', 'Frostline takes no _ in this name')

    def test_an_app_that_ended(self):
        main = self.file('src/App/Main.swift')
        self.file('src/Pods/Other/Main.swift')
        one = self.failed('/src/UI.swift:25: error: -[ShopTests.ShopTests testOne] : XCTAssertTrue failed', 'flb: the app is not running', kind='ui', app=['Shop/Main.swift:3: Fatal error: planted'])
        self.assertEqual(one.failures[0][2], 'XCTAssertTrue failed\nThe app had ended by then: %s:3: Fatal error: planted' % main)

    def test_a_program_that_ends_in_a_test(self):
        one = self.failed('ShopTests/ShopTests.swift:18: Fatal error: planted', "Test Suite 'Selected tests' started at 2026", 'ShopTests/ShopTests.swift:30: Fatal error: of the next start', result='crashed', case={'stop': 'exit'})
        self.assertEqual(one.failures, [(str(self.source), '18', 'Fatal error: planted')])
        one = self.failed("*** Terminating app due to uncaught exception 'NSRangeException', reason: 'x'", result='crashed', case={'stop': 'exit'})
        self.assertEqual(one.failures, [(str(self.source), '4', "*** Terminating app due to uncaught exception 'NSRangeException', reason: 'x'")])
        one = self.failed(result='crashed', case={'stop': 'test-hang'})
        self.assertIn('said nothing in the time that it had', one.failures[0][2])
        one = self.failed(result='crashed', case={'stop': 'exit'})
        self.assertIn('the program ended in this test', one.failures[0][2])

    def test_a_program_that_ends_in_code_of_others(self):
        one = self.failed('Swift/ContiguousArrayBuffer.swift:692: Fatal error: Index out of range', result='crashed')
        self.assertEqual(one.failures, [(str(self.source), '4', 'Fatal error: Index out of range (Swift/ContiguousArrayBuffer.swift:692)')], 'the test is what a person can open')
        self.file('src/a/Two.swift'), self.file('src/b/Two.swift')
        self.assertEqual([self.bundle().file(one) for one in ('Shop/Two.swift', 'b/Two.swift', 'Gone.swift')], [None, str(self.dir / 'src/b/Two.swift'), None])

    def test_the_tests_after_a_program_that_ended(self):
        def junit(**tests): return '<testsuites>%s</testsuites>' % ''.join('<testcase classname="ShopTests.SwiftTesting" name="%s()">%s</testcase>' % (name, inside) for name, inside in tests.items())
        bundle, no_answer = self.bundle('logic', tests=(), swift=[('Suite', name + '()') for name in 'abcd']), {'ok': False, 'finished': None, 'message': 'exit status 1'}
        results, lacking = self.ran(bundle, junit=[junit(a='', b='<error/>'), junit(c='<error/>'), junit(d='')], answer=no_answer)
        self.assertEqual({one.name[-3:]: one.state for one in results}, {'a()': 'passed', 'b()': 'crashed', 'c()': 'crashed', 'd()': 'passed'})
        self.assertEqual(len(lacking), 1, 'the last run says no reason for its exit status')
        self.assertEqual([[words[at + 1] for at, one in enumerate(words) if one == '--only'] for words in self.said(self.frostline)], [[], ['ShopTests.Suite/c()', 'ShopTests.Suite/d()'], ['ShopTests.Suite/d()']])

    def test_failed_tests_run_again_when_that_is_asked(self):
        asked = ['--retry-tests-on-failure', '--test-iterations', '4']
        passed = '<testsuites><testcase classname="ShopTests.ShopTests" name="testOne" time="0.1"/></testsuites>'
        for kind in ('hosted', 'logic'):
            for runs, words in ((1, []), (4, asked)):
                self.runs = runs
                self.ran(self.bundle(kind, tests=('testOne',)), [('testOne', 'passed')], junit=passed)
                words = words if kind == 'hosted' else []                           # `test xctest --headless` refuses them: nothing would run
                self.assertEqual([self.words()[at:at + 3] for at, one in enumerate(self.words()) if one == asked[0]], [words] if words else [])
                self.assertEqual('--test-iterations' in self.words(), bool(words))

    def test_failed_tests_without_an_app_run_again_one_by_one(self):
        def junit(**tests): return '<testsuites>%s</testsuites>' % ''.join('<testcase classname="ShopTests.ShopTests" name="%s" time="0.1">%s</testcase>' % one for one in tests.items())
        red, died = '<failure>ShopTests/ShopTests.swift:%d: planted</failure>', '<error/>'
        names, self.runs = ('testOne', 'testTwo', 'testThree'), 3
        whole = junit(testOne=red % 4, testTwo=red % 5, testThree='')
        answer = {'ok': False, 'finished': None, 'message': 'exit status 1'}
        results, lacking = self.ran(self.bundle('logic', tests=names), junit=[whole, junit(testOne=''), junit(testTwo=red % 6), junit(testTwo=died)], answer=answer)
        self.assertEqual([(one.name.rpartition('/')[2], one.state, [each[0] for each in one.tries]) for one in results],
                         [('testOne', 'flaky', ['failed', 'passed']), ('testTwo', 'failed', ['failed', 'failed', 'crashed']), ('testThree', 'passed', [])])
        self.assertEqual([one.failures[0][1:] for one in results[:2]], [('4', 'planted'), ('5', 'planted')], 'what the first run said stays')
        self.assertEqual(lacking, [])
        self.assertEqual([[words[at + 1] for at, one in enumerate(words) if one == '--only'] for words in self.said(self.frostline)], [[], ['ShopTests/testOne'], ['ShopTests/testTwo'], ['ShopTests/testTwo']])

    def test_a_run_without_an_answer_leaves_the_first_one(self):
        self.runs = 3
        first = '<testsuites><testcase classname="ShopTests.ShopTests" name="testOne" time="0.1"><failure>ShopTests/ShopTests.swift:4: planted</failure></testcase></testsuites>'
        phone, asked = self.phone(), []
        once = phone.once

        def one_answer(*words):
            asked.append(words)
            if len(asked) > 1:
                raise testrun.Unproved('nothing ran')
            return once(*words)
        phone.once = one_answer
        self.file('answer.json', json.dumps({'said': {'ok': False}, 'log': {'headless': []}, 'app': {}, 'junit': first}))
        results, _ = phone.run(self.bundle('logic', tests=('testOne',)))
        self.assertEqual(([(one.state, one.tries) for one in results], len(asked)), ([('failed', [])], 2))

    def test_a_test_that_passes_when_it_runs_again(self):
        """It is right, and what it said the first time stays: in an app from summary.json, without one from JUnit's file"""
        said = 'ShopTests/ShopTests.swift:4: XCTAssertTrue failed - planted'
        first = [(str(self.source), '4', 'XCTAssertTrue failed - planted')]
        log = ["Test Case '-[ShopTests.ShopTests testOne]' started.", "Test Case '-[ShopTests.ShopTests testOne]' passed (0.1 seconds)."]
        results, lacking = self.ran(self.bundle(tests=('testOne',)), [('testOne', 'flaky', {'failures': [said]})], log)
        self.assertEqual([(one.state, one.right, one.failures) for one in results], [('flaky', True, first)])
        self.assertEqual(lacking, [])
        tries = [{'result': 'failed', 'seconds': 0.5, 'failures': [said]}, {'result': 'no-result', 'seconds': None}, {'result': 'passed', 'seconds': 0.25}]
        results, _ = self.ran(self.bundle(tests=('testOne',)), [('testOne', 'flaky', {'failures': [said], 'tries': tries})], log)
        self.assertEqual(results[0].tries, [('failed', 0.5, first), ('no-result', None, []), ('passed', 0.25, [])])
        written = '<testsuites><testcase classname="ShopTests.ShopTests" name="testOne" time="0.1"><flakyFailure message="x">%s</flakyFailure><flakyFailure message="y">another</flakyFailure></testcase></testsuites>' % said
        bundle = self.bundle('logic', tests=('testOne',))
        results, lacking = self.ran(bundle, junit=written, log=log)
        self.assertEqual([(one.state, one.right, one.failures) for one in results], [('flaky', True, first)])
        self.assertEqual(results[0].tries, [('failed', None, first), ('failed', None, [('', '', 'another')]), ('passed', None, [])], 'each run that failed stands there')
        suite = ElementTree.fromstring(testrun.junit([(bundle, results, lacking)])).find('testsuite')
        self.assertEqual((suite.get('failures'), suite.get('errors'), suite.find('testcase/flakyFailure').text, suite.find('testcase/failure')), ('0', '0', '%s:4: XCTAssertTrue failed - planted' % self.source, None))

    def test_the_tests_after_a_program_that_ended_and_passed_later(self):
        """The test that ended the program is flaky then, and those behind it still have to run"""
        def junit(**tests): return '<testsuites>%s</testsuites>' % ''.join('<testcase classname="ShopTests.SwiftTesting" name="%s()">%s</testcase>' % (name, inside) for name, inside in tests.items())
        results, lacking = self.ran(self.bundle('logic', tests=(), swift=[('Suite', name + '()') for name in 'abc']), junit=[junit(a='', b='<flakyFailure>it ended</flakyFailure>'), junit(c='')])
        self.assertEqual(({one.name[-3:]: one.state for one in results}, lacking), ({'a()': 'passed', 'b()': 'flaky', 'c()': 'passed'}, []))

    def test_what_a_person_is_told_of_a_flaky_test(self):
        command, flaky = load('swb/commands/test.py'), testrun.Result('ShopTests/ShopTests/testOne', 'flaky', 0.5, [('/a/B.swift', '4', 'planted')])
        for results, code, last in (([flaky, testrun.Result('T/S/testTwo', 'passed')], 0, '2 tests: 1 passed, 1 flaky, in 1.0 s'), ([flaky], 0, '1 test: 0 passed, 1 flaky, in 1.0 s'),
                                    ([flaky, testrun.Result('T/S/testTwo', 'failed')], 1, '2 tests: 0 passed, 1 failed, 1 flaky, in 1.0 s')):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                command.tell_failures(self.bundle(), results, [], self.dir)
                self.assertEqual(command.tell([(self.bundle(), results, [])], 1.0, ''), code)
            self.assertEqual(out.getvalue().splitlines()[-1], last)
            self.assertIn('/a/B.swift:4: warning: ShopTests/ShopTests/testOne: failed at first and passed when it ran again: planted\n', out.getvalue())
            self.assertIn('flaky    ShopTests/ShopTests/testOne (0.500 s)\n', out.getvalue())

    def test_a_person_is_told_that_a_failed_test_ran_again(self):
        """Without it nobody can tell a test that fails each time from one that was not run again"""
        command, red = load('swb/commands/test.py'), testrun.Result('T/S/red', 'failed', 0.5, [('', '', 'planted')])
        for tries, line in ([], 'failed   T/S/red (0.500 s)'), ([('failed', 0.5, []), ('failed', 0.1, []), ('crashed', None, [])], 'failed   T/S/red (0.500 s), it ran 3 times and never passed'):
            red.tries = tries
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(command.tell([(self.bundle(), [red], [])], 1.0, ''), 1)
            self.assertIn(line, out.getvalue().splitlines())

    def test_a_class_that_ends_in_its_setup(self):
        said = {'ok': False, 'finished': True, 'skipped_classes': ['ShopTests.ShopTests']}
        results, lacking = self.ran(self.bundle(), [('testZ', 'passed', {'class': 'ShopTests.Other'})], ["Test Suite 'ShopTests' started at 2026", 'ShopTests/ShopTests.swift:6: Fatal error: planted'], answer=said)
        self.assertEqual([(one.name, one.state) for one in results], [('ShopTests/Other/testZ', 'passed'), ('ShopTests/ShopTests', 'crashed')])
        self.assertEqual((results[1].failures, lacking), ([(str(self.source), '6', 'Fatal error: planted')], []))
        results, _ = self.ran(self.bundle(), [('testZ', 'passed', {'class': 'ShopTests.Other'})], answer=said)
        self.assertEqual(results[1].failures[0][:2], (str(self.source), '3'))

    def test_swift_testing(self):
        one, lacking = self.ran(self.bundle(tests=(), swift=[('Suite', 'one()'), ('Other', 'one()')]),
                                [('one()', 'failed', {'class': 'SwiftTesting', 'failures': ['ShopTests.swift:9:5: Expectation failed: a == b']}), ('one() #2', 'passed', {'class': 'SwiftTesting'})])
        self.assertEqual(one[0].failures, [(str(self.source), '9', 'Expectation failed: a == b')], 'the phone says the name of the file alone')
        self.assertEqual([each.name for each in one], ['ShopTests/Other/one() or ShopTests/Suite/one()', 'ShopTests/Suite/one()'][:1] + [one[1].name])
        self.assertEqual(lacking, [])

    def test_swift_testing_with_full_names(self):
        """Frostline 0.6.1+ reports each Swift Testing test under Module.Suite with framework='swift-testing'"""
        bundle = self.bundle(tests=('testOld',), swift=[('Cart', 'adds()'), ('Basket', 'adds()'), ('Outer.Inner', 'deep()'), ('', 'alone()'), ('Later', 'wait()')])
        results, lacking = self.ran(bundle, [
            ('testOld', 'passed'),
            ('adds()', 'passed', {'class': 'ShopTests.Cart', 'framework': 'swift-testing'}),
            ('adds()', 'failed', {'class': 'ShopTests.Basket', 'framework': 'swift-testing', 'failures': ['ShopTests.swift:9:5: Expectation failed: 3 == 2']}),
            ('deep()', 'passed', {'class': 'ShopTests.Outer/Inner', 'framework': 'swift-testing'}),
            ('alone()', 'passed', {'class': 'ShopTests', 'framework': 'swift-testing'}),
            ('Later', 'skipped', {'class': 'ShopTests', 'framework': 'swift-testing'}),
        ])
        self.assertEqual(lacking, [])
        self.assertEqual([(one.name, one.state) for one in results], [
            ('ShopTests/ShopTests/testOld', 'passed'),
            ('ShopTests/Cart/adds()', 'passed'),
            ('ShopTests/Basket/adds()', 'failed'),
            ('ShopTests/Outer/Inner/deep()', 'passed'),
            ('ShopTests/alone()', 'passed'),
            ('ShopTests/Later', 'skipped'),
        ])
        self.assertEqual(results[2].failures, [(str(self.source), '9', 'Expectation failed: 3 == 2')])
        # JUnit fallback without summary.json (no 'framework' field), including logic bundle with no module prefix and free function as SwiftTesting
        junit = ('<testsuites>'
                 '<testcase classname="RefusalTests" name="anEmptyLine()"/>'
                 '<testcase classname="Outer/Inner" name="deep()"/>'
                 '<testcase classname="SwiftTesting" name="alone()"/>'
                 '</testsuites>')
        b2 = self.bundle('logic', tests=(), swift=[('RefusalTests', 'anEmptyLine()'), ('Outer.Inner', 'deep()'), ('', 'alone()')])
        res2, lack2 = self.ran(b2, junit=junit, answer={'finished': True})
        self.assertEqual(([(one.name, one.state) for one in res2], lack2), ([
            ('ShopTests/RefusalTests/anEmptyLine()', 'passed'),
            ('ShopTests/Outer/Inner/deep()', 'passed'),
            ('ShopTests/alone()', 'passed'),
        ], []))
        # Unchosen deep test with same function name as a chosen test: full names keep the chosen one and drop only the unchosen one
        b3 = self.bundle(tests=('testOld',), swift=[('Cart', 'same()'), ('Outer.Inner', 'same()'), ('Outer.Inner', 'other()')])
        b3.chosen = [b3.tests[1]]
        res3, lack3 = self.ran(b3, [
            ('same()', 'passed', {'class': 'ShopTests.Cart', 'framework': 'swift-testing'}),
            ('same()', 'passed', {'class': 'ShopTests.Outer/Inner', 'framework': 'swift-testing'}),
            ('other()', 'passed', {'class': 'ShopTests.Outer/Inner', 'framework': 'swift-testing'}),
        ])
        self.assertEqual(([one.name for one in res3], lack3), (['ShopTests/Cart/same()'], []))

    def test_the_values_that_swift_testing_saw(self):
        said = ['◇ Test two(number:) started.', '◇ Test one() started.', '✘ Test two(number:) recorded an issue with 1 argument number → 2 at ShopTests.swift:9:71: Expectation failed: number != 2',
                '↳ number != 2 → false', '↳   number → 2', '✘ Test one() recorded an issue at ShopTests.swift:10:6: Issue recorded', '↳ so it is', '✘ Test two(number:) with 3 test cases failed after 0.001 seconds with 1 issue.']
        bundle = self.bundle(tests=(), swift=[('Suite', 'one()'), ('Suite', 'two(number:)')])
        results, _ = self.ran(bundle, [('one()', 'failed', {'class': 'SwiftTesting', 'failures': ['ShopTests.swift:10:6: Issue recorded']}), ('two(number:)', 'failed', {'class': 'SwiftTesting'})], said)
        self.assertEqual([one.failures for one in results], [[(str(self.source), '10', 'Issue recorded\n  so it is')], [(str(self.source), '9', 'Expectation failed: number != 2 (with number → 2)\n  number → 2')]])

    def test_objective_c(self):
        source = self.file('src/Old.m', '#import <XCTest/XCTest.h>\n@interface Old : XCTestCase\n@end\n@implementation Old\n- (void)testThrows { [@[] objectAtIndex:3]; }\n@end\n')
        self.assertEqual((testrun.declared([source], 'Old', 'testThrows'), testrun.declared([source], 'Old')), ((str(source), '5'), (str(source), '4')))

    def test_without_an_app(self):
        junit = ('<testsuites><testsuite><testcase classname="ShopTests.ShopTests" name="testOne" time="0.250"><failure message="a">/src/A.swift:3: no\nmore\n/src/A.swift:4: no</failure></testcase>'
                 '<testcase classname="ShopTests.ShopTests" name="testTwo"><skipped/></testcase></testsuite></testsuites>')
        results, lacking = self.ran(self.bundle('logic'), junit=junit, answer={'finished': True})
        self.assertEqual([(one.state, one.seconds, one.failures) for one in results], [('failed', 0.25, [('/src/A.swift', '3', 'no\nmore'), ('/src/A.swift', '4', 'no')]), ('skipped', 0.0, [])])
        self.assertEqual(lacking, [])
        self.assertIn('--up=settings', self.words())
        self.assertNotIn('down', self.words(), 'the phone stays for the next one of this kind')
        self.assertEqual(self.target(self.bundle('logic', arguments=['-planned']))['CommandLineArguments'], [], 'the program that runs these stops at a word that it does not know')
        no_answer = {'ok': False, 'finished': None, 'message': 'test ended with exit 1 and no answer'}
        self.assertEqual(self.ran(self.bundle('logic'), junit=junit, answer=no_answer)[1], [], 'a test failed, and all have a result')
        self.assertEqual(len(self.ran(self.bundle('logic', tests=('testOne', 'testTwo', 'testLast')), junit=junit, answer=no_answer)[1]), 2)
        right = junit.replace('<failure message="a">/src/A.swift:3: no\nmore\n/src/A.swift:4: no</failure>', '')
        self.assertEqual(len(self.ran(self.bundle('logic'), junit=right, answer=no_answer)[1]), 1, 'nothing explains the exit status')

    def test_what_stands_behind_a_failure(self):
        at = "%s:4: error: -[ShopTests.ShopTests testOne] : no" % self.source
        results, _ = self.ran(self.bundle(), [('testOne', 'crashed'), ('testTwo', 'passed')], ["Test Case '-[ShopTests.ShopTests testOne]' started.", at, 'a second line', at, 'a second line',
                                                                                             'ShopTests/ShopTests.swift:6: Fatal error: planted', 'frostline test: xctest died of SIGTRAP'])
        self.assertEqual([(line, text) for _, line, text in results[0].failures], [('4', 'no\na second line'), ('6', 'Fatal error: planted')], 'each once, and nothing of the phone')

    def test_no_frostline(self):
        os.environ['FROSTLINE'] = str(self.dir / 'nobody')
        with self.assertRaisesRegex(flb.Fail, 'not installed'):
            self.phone().names(self.bundle())

    def test_a_value_that_xml_cannot_hold(self):
        text = testrun.junit([(self.bundle(), [testrun.Result('A/B/c', 'failed', 1.5, [('/a.swift', '3', '"\x1b[31mred\x00" is not "\N{SLICE OF PIZZA}\ud800"')])], [])])
        said = ElementTree.fromstring(text.encode()).find('.//failure').text
        self.assertEqual(said, '/a.swift:3: "\N{REPLACEMENT CHARACTER}[31mred\N{REPLACEMENT CHARACTER}" is not "\N{SLICE OF PIZZA}\N{REPLACEMENT CHARACTER}"')

    def test_junit(self):
        bundle = self.bundle()
        text = testrun.junit([(bundle, [testrun.Result('A/B/c', 'failed', 1.5, [('/a.swift', '3', 'x < y')]), testrun.Result('A/B/d', 'passed', 0.1), testrun.Result('A/B/e', 'missing'), testrun.Result('A/B/f', 'skipped')],
                               ['1 of its 4 tests have no result'])])
        for part in ('tests="4" failures="1" errors="1" skipped="1"', '<testcase classname="A.B" name="c" time="1.500">', '<failure message="/a.swift:3: x &lt; y">', '<error message="missing">', '<skipped />', 'have no result</system-err>'):
            self.assertIn(part, text)

    def test_a_folder_with_links(self):
        """Frostline takes no folder with a link that leads out of it"""
        folder, copies = self.dir / 'Tests', self.dir / 'shown'
        self.file('Tests/One.swift', 'one'), self.file('App/Two.swift', 'two'), self.file('App/More/Three.swift', 'three')
        (folder / 'Beside.swift').symlink_to('One.swift')
        self.assertEqual(testrun.seen(folder, copies), str(folder), 'a link inside of it is fine, and nothing is copied')
        self.assertFalse(copies.exists())
        for name, to in ('Two.swift', '../App/Two.swift'), ('App', '../App'), ('Up', '..'), ('Gone.swift', '../Gone.swift'), ('Whole.swift', str(folder / 'One.swift')):
            (folder / name).symlink_to(to)
        (self.dir / 'App/Back').symlink_to('../Tests')
        for _ in range(2):                                                         # the second time over the copy of the first
            copy, _, there = testrun.seen(folder, copies).partition('=')
        self.assertEqual(there, str(folder))
        self.assertEqual({str(one.relative_to(copy)): one.read_text() for one in Path(copy).rglob('*') if one.is_file()},
                         {'One.swift': 'one', 'Beside.swift': 'one', 'Two.swift': 'two', 'App/Two.swift': 'two', 'App/More/Three.swift': 'three', 'Whole.swift': 'one'})
        self.assertEqual([one.name for one in Path(copy).rglob('*') if one.is_symlink()], ['Beside.swift'])
        self.assertTrue((folder / 'Two.swift').is_symlink(), 'the project stays as it is')

    def test_files_that_read_themselves(self):
        a = self.file('t/A/One.swift', 'let here = #filePath\n')
        b = self.file('t/A/Deep/Two.swift', 'func f(file: StaticString = #file) {}\n')
        c = self.file('t/B/Three.swift', 'let id = #fileID\n')
        self.assertEqual(testrun.reads_its_source([a, b, c, self.dir / 'gone.swift']), [self.dir / 't/A'])


if __name__ == '__main__':
    unittest.main()
