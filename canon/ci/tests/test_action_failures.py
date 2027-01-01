"""The failed tests as the action tells them: a line with the reason in the summary, and an error on the failure's line in the pull request."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'canon/ci/action'))
import failures  # noqa: E402

CASE = '<testcase classname="{0}" name="{1}"><failure message="x">{2}</failure></testcase>'
CART = '''import XCTest

final class CartTests: XCTestCase {
    func testTotal() {
        XCTAssertEqual(total, 2)
    }

    func testTaps() {
    }
}
'''
SUMS = 'import Testing\n\n@Suite struct Sums {\n    @Test func adds(n: Int) {\n        #expect(n == 2)\n    }\n}\n'


class Failures(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / 'checkout'
        self.put('App/Tests/CartTests.swift', CART)
        self.put('Packages/Sums/Tests/Sums.swift', SUMS)

    def put(self, name, text):
        file = self.repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        return file

    def junit(self, *cases):
        file = self.root / 'junit.xml'
        file.write_text('<testsuites><testsuite name="a">%s</testsuite></testsuites>' % ''.join(cases))
        return file

    def said(self, *cases, **env):
        """the annotations for CASES, out of the program itself"""
        done = subprocess.run([sys.executable, '-I', str(ROOT / 'canon/ci/action/failures.py'), 'annotations', str(self.junit(*cases))], text=True, capture_output=True,
                              env={'PATH': os.environ['PATH'], 'GITHUB_WORKSPACE': str(self.repo), 'GITHUB_REPOSITORY': 'team/Shop', **env})
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        return done.stdout.splitlines()

    def test_the_build_machines_path_is_cut_to_the_repositorys(self):
        for path in ('/Users/runner/work/Shop/Shop/App/Tests/CartTests.swift', '/src/a b/App/Tests/CartTests.swift', 'App/Tests/CartTests.swift'):
            with self.subTest(path=path):
                self.assertEqual(self.said(CASE.format('ShopTests.CartTests', 'testTotal', path + ':5: XCTAssertEqual failed: (&quot;3&quot;) is not equal to (&quot;2&quot;)')),
                                 ['::error file=App/Tests/CartTests.swift,line=5,title=ShopTests.CartTests/testTotal::XCTAssertEqual failed: ("3") is not equal to ("2")'])

    def test_a_flaky_test_is_a_warning_and_is_called_flaky(self):
        flaky = CASE.replace('failure', 'flakyFailure').format('ShopTests.CartTests', 'testTaps', 'App/Tests/CartTests.swift:9: once')
        red = CASE.format('ShopTests.CartTests', 'testTotal', 'App/Tests/CartTests.swift:5: no')
        self.assertEqual(self.said(flaky, red), [
            '::error file=App/Tests/CartTests.swift,line=5,title=ShopTests.CartTests/testTotal::no',
            '::warning file=App/Tests/CartTests.swift,line=9,title=ShopTests.CartTests/testTaps::flaky, it passed when it ran again: once'])
        notes = subprocess.run([sys.executable, '-I', str(ROOT / 'canon/ci/action/failures.py'), 'notes', 'XCTest', str(self.junit(flaky, red))], text=True, capture_output=True,
                               env={'PATH': os.environ['PATH'], 'GITHUB_WORKSPACE': str(self.repo)}).stdout.splitlines()
        self.assertEqual(len(notes), 2)
        self.assertIn('testTotal failed: no', notes[0])
        self.assertIn('testTaps is flaky, it passed when it ran again: once', notes[1])

    def test_swift_testing_says_the_files_name_alone(self):
        one = CASE.format('SwiftTesting', 'adds(n:)', 'Sums.swift:5:9: Expectation failed: (n → 1) == 2')
        self.assertEqual(self.said(one), ['::error file=Packages/Sums/Tests/Sums.swift,line=5,col=9,title=SwiftTesting/adds(n%3A)::Expectation failed: (n → 1) == 2'])
        self.put('Other/Sums.swift', SUMS)   # two files of that name: no line rather than a wrong one
        self.assertEqual(self.said(one), ['::error title=SwiftTesting/adds(n%3A)::Sums.swift:5: Expectation failed: (n → 1) == 2'])

    def test_a_swift_test_with_its_full_name_is_found_by_its_suite(self):
        begin = '%0A(this is where the test begins: the line that failed is not known)'
        self.put('Packages/Sums/Tests/Other.swift', 'import Testing\n\n@Suite struct Other {\n    @Suite struct Inner {\n        @Test func adds() {}\n    }\n}\n')
        self.put('Packages/Sums/Tests/Alone.swift', 'import Testing\n\n@Test func alone() {}\n')
        for group, name, place in (('Shop.Sums', 'adds(n:)', 'Sums.swift,line=4'), ('Shop.Other/Inner', 'adds()', 'Other.swift,line=5'), ('Shop', 'alone()', 'Alone.swift,line=3')):
            with self.subTest(name=name):
                crashed = '<testcase classname="%s" name="%s"><error message="crashed">it hung</error></testcase>' % (group, name)
                self.assertEqual(self.said(crashed), ['::error file=Packages/Sums/Tests/%s,title=%s/%s::it hung%s' % (place, group, name.replace(':', '%3A'), begin)])
        self.assertEqual(self.said('<testcase classname="Shop" name="(outside every test)"><error message="late">late</error></testcase>'),
                         ['::error title=Shop/(outside every test)::late'])

    def test_a_failure_without_a_line_stands_where_its_test_begins(self):
        begin = '%0A(this is where the test begins: the line that failed is not known)'
        for case, text in ((CASE.format('ShopUITests.CartTests', 'testTaps', '&lt;unknown&gt;:0: Failed to tap "Buy" Button: No matches found'), 'Failed to tap "Buy" Button: No matches found'),
                           ('<testcase classname="ShopUITests.CartTests" name="testTaps"><error message="crashed">started in a, no result line</error></testcase>', 'started in a, no result line')):
            with self.subTest(text=text):
                self.assertEqual(self.said(case), ['::error file=App/Tests/CartTests.swift,line=8,title=ShopUITests.CartTests/testTaps::' + text + begin])
        self.assertEqual(self.said(CASE.format('CartTests', 'testElsewhere', '&lt;unknown&gt;:0: gone')), ['::error title=CartTests/testElsewhere::gone'])

    def test_no_file_that_is_not_the_repositorys(self):
        (self.root / 'secret.swift').write_text('x')
        (self.repo / 'link.swift').symlink_to(self.root / 'secret.swift')
        for path in ('/Users/a/Library/Developer/Xcode/DerivedData/Shop/SourcePackages/checkouts/kit/App/Tests/CartTests.swift', '../secret.swift', '/a/link.swift', '/elsewhere/Gone.swift'):
            with self.subTest(path=path):
                self.assertEqual(self.said(CASE.format('A', 'testB', path + ':1: no')), ['::error title=A/testB::%s:1: no' % path.rpartition('/')[2]])

    def test_a_job_without_a_checkout_knows_the_path_of_a_hosted_build(self):
        self.repo = self.root / 'empty'
        self.repo.mkdir()
        one = CASE.format('A', 'testB', '/Users/runner/work/Shop/Shop/App/Tests/CartTests.swift:5: no')
        self.assertEqual(self.said(one), ['::error file=App/Tests/CartTests.swift,line=5,title=A/testB::no'])
        self.assertEqual(self.said(one, GITHUB_REPOSITORY='team/Other'), ['::error title=A/testB::CartTests.swift:5: no'])

    def test_what_a_test_says_is_no_command(self):
        one = '<testcase classname="A" name="t&#10;::set-env name=X::y,file=z"><failure message="100%&#13;&#10;::stop-commands::now"/></testcase>'
        said = self.said(one)
        self.assertEqual(said, ['::error title=A/t%0A%3A%3Aset-env name=X%3A%3Ay%2Cfile=z::100%25%0D%0A::stop-commands::now'])

    def test_every_test_is_named_before_a_second_failure_of_one(self):
        many = [CASE.format('A', 'test%d' % n, 'Gone.swift:%d: first\nGone.swift:%d: second\nGone.swift:%d: first' % (n, n + 1, n)) for n in range(1, 9)]
        said = self.said(*many)
        self.assertEqual([line.partition('title=')[2].split('::')[0] for line in said[:10]], ['A/test%d' % n for n in (*range(1, 9), 1, 2)])
        self.assertEqual(said[10:], ['GitHub shows 10 errors of one step: 6 more stand in the JUnit files'])

    def test_a_file_that_cannot_be_read_says_nothing(self):
        for text in ('', '<a', '<!DOCTYPE a [<!ENTITY b "c">]><testsuite><testcase name="x"><failure message="&b;"/></testcase></testsuite>'):
            file = self.root / 'bad.xml'
            file.write_text(text)
            self.assertEqual(failures.failed(file), [])
        self.assertEqual(failures.failed(self.root / 'none.xml'), [])

    def test_the_notes_name_the_reason_and_the_place(self):
        file = self.junit('<testcase classname="A" name="fine"/>', CASE.format('CartTests', 'testTotal', '/x/App/Tests/CartTests.swift:5: a | b\n/x/App/Tests/CartTests.swift:6: c'),
                          '<testcase classname="login.yaml" name="login shows home"><failure message="step 3 tapOn: no element &lt;b&gt;">device a</failure></testcase>')
        self.assertEqual(list(failures.notes('XCTest', failures.failed(file), failures.Checkout(str(self.repo), 'team/Shop'))),
                         ['- XCTest: CartTests\\/testTotal failed: a \\| b (App\\/Tests\\/CartTests\\.swift\\:5), and 1 more', '- XCTest: login shows home failed: step 3 tapOn\\: no element \\<b\\>'])
        file = self.junit(*(CASE.format('A', 'test%d' % n, 'x') for n in range(12)))
        self.assertEqual(list(failures.notes('F', failures.failed(file), failures.Checkout(None, None)))[10:], ['- F: and 2 more: the JUnit file has them all'])


if __name__ == '__main__':
    unittest.main()
