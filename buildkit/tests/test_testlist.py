"""swb/testlist.py: the tests of a bundle by its symbols, and which of them a person's words mean"""
import sys

from support import ROOT, Case, unittest

sys.path.insert(0, str(ROOT / 'swb'))
import testlist                     # noqa: E402
from testlist import Test           # noqa: E402

HASH = '3A066FFB54AF50653FAEEC725D43FF06'
# what the compiler's demangler says of the names that @Test makes, by the name that the stand-in for llvm-nm gives
MADE = {
    '_a1': 'static Unit.Outer.Inner.($s4Unit5OuterV5InnerV3two4TestfMp_17Z6743fMu_ in _%s)@Sendable (Swift.Int) async throws -> ()' % HASH,
    '_a2': 'static Unit.Outer.($s4Unit5OuterV6labels4TestfMp_16Z76c6fMu_ in _%s)@Sendable (first: [Swift.String : Swift.Int], _: (Swift.Int) -> (), last: Swift.Int) async throws -> ()' % HASH,
    '_a3': 'Unit.($s4Unit4free4TestfMp_17Z112efMu_ in _%s)@Sendable () async throws -> ()' % HASH,
    '_a4': 'static Unit.Outer.($s4Unit5OuterV6hidden33_XLL4TestfMp_16Z7017fMu_ in _%s)@Sendable () async throws -> ()' % HASH,
    '_a5': 'Unit.Outer.($s4Unit5OuterV4only4TestfMp_33testContentRecordee4dfMu_ in _%s).unsafeMutableAddressor : (kind: Swift.UInt32)' % HASH,
    '_a6': 'async function pointer to static Unit.Outer.($s4Unit5OuterV6labels4TestfMp_16Z76c6fMu_ in _%s)@Sendable (first: Swift.Int) async throws -> ()' % HASH,
    '_a7': '($s4Unit5Outer5SuitefMp_17testContentRecordfMu_ in _%s).unsafeMutableAddressor : (kind: Swift.UInt32)' % HASH}
NAMES = {
    '$s4Unit5OuterV5InnerV3two4TestfMp_': 'peer macro @Test expansion #1 of two in Unit.Outer.Inner',
    '$s4Unit5OuterV6labels4TestfMp_': 'peer macro @Test expansion #1 of labels in Unit.Outer',
    '$s4Unit4free4TestfMp_': 'peer macro @Test expansion #1 of free in Unit',
    '$s4Unit5OuterV6hidden33_XLL4TestfMp_': 'peer macro @Test expansion #1 of (hidden in _%s) in Unit.(Outer in _%s)' % (HASH, HASH),
    '$s4Unit5OuterV4only4TestfMp_': 'peer macro @Test expansion #1 of only in Unit.Outer',
    '$s4Unit5Outer5SuitefMp_': 'peer macro @Suite expansion #1 of Outer in Unit'}


class Symbols(Case):
    def found(self, *more, made=MADE):
        """swift_tests() with stand-ins for the two programs of the compiler"""
        table = {**{name + 'fMp_': text for name, text in made.items()}, **NAMES}
        self.stand_in(self.dir / 'llvm-nm', 'print("\\n".join(%r))' % [*(name + 'fMp_' for name in made), '_main', *more])
        self.stand_in(self.dir / 'swift-demangle', 'table = %r\nfor line in sys.stdin.read().split("\\n"):\n    print(table.get(line, line))' % table)
        testlist.SWIFT, before = self.dir, testlist.SWIFT
        self.addCleanup(setattr, testlist, 'SWIFT', before)
        return testlist.swift_tests('Unit.xctest/Unit', 'Unit')

    def test_the_functions_with_their_labels(self):
        tests, own = self.found()
        self.assertEqual([str(one) for one in tests], ['Unit/free()', 'Unit/Outer/hidden()', 'Unit/Outer/labels(first:_:last:)', 'Unit/Outer/only()', 'Unit/Outer/Inner/two(_:)'])
        self.assertEqual([one.identifier for one in tests], ['Unit.free()', 'Unit.Outer/hidden()', 'Unit.Outer/labels(first:_:last:)', 'Unit.Outer/only()', 'Unit.Outer/Inner/two(_:)'])
        self.assertFalse(own)

    def test_a_class_that_chooses_itself(self):
        for name in ('+[Base defaultTestSuite]', '+[Base testInvocations]'):
            with self.subTest(name):
                self.assertTrue(self.found(name)[1])
        self.assertFalse(self.found('-[Base testDefault]')[1])

    def test_a_bundle_without_any(self):
        self.assertEqual(self.found(made={}), ([], False))

    def test_the_modules_of_classes(self):
        self.found('_OBJC_CLASS_$__TtC9ModelTest12AccountTests', '_OBJC_CLASS_$_OldTests', '_OBJC_METACLASS_$__TtC3Not4This')
        self.assertEqual(testlist.modules('x'), {'AccountTests': 'ModelTest'})

    def test_labels(self):
        for text, expected in (('', ''), ('Swift.Int', '_:'), ('a: Swift.Int, _: Swift.String', 'a:_:'), ('`in`: () -> Swift.Int, b: Swift.Dictionary<Swift.String, Swift.Int>', '`in`:b:')):
            with self.subTest(text):
                self.assertEqual(testlist.labels(text), expected)


class Words(unittest.TestCase):
    tests = [Test('AppTests', 'TitleTests', 'testOne'), Test('AppTests', 'TitleTests', 'testTwo'), Test('AppTests', 'TitleSuite', 'one(of:)', True, 'App_Tests'),
             Test('AppTests', 'Outer.Inner', 'deep()', True, 'App_Tests'), Test('AppTests', '', 'free()', True, 'App_Tests'), Test('UITests', 'TitleTests', 'testOne'), Test('My-UI.Tests', 'Kit.Old', 'testOne')]

    def named(self, *words, **more):
        return [str(one) for one in testlist.chosen(self.tests, words, **more)[0]]

    def test_what_a_word_means(self):
        for word, expected in (
                ('UITests', ['UITests/TitleTests/testOne']),
                ('AppTests/TitleTests', ['AppTests/TitleTests/testOne', 'AppTests/TitleTests/testTwo']),
                ('AppTests/TitleTests/testTwo', ['AppTests/TitleTests/testTwo']),
                ('TitleTests/testTwo()', ['AppTests/TitleTests/testTwo']),
                ('testTwo', ['AppTests/TitleTests/testTwo']),
                ('one(of:)', ['AppTests/TitleSuite/one(of:)']),
                ('TitleSuite/one', ['AppTests/TitleSuite/one(of:)']),
                ('App_Tests.TitleSuite/one(of:)', ['AppTests/TitleSuite/one(of:)']),
                ('Outer', ['AppTests/Outer/Inner/deep()']),
                ('Outer/Inner/deep()', ['AppTests/Outer/Inner/deep()']),
                ('Outer.Inner/deep', ['AppTests/Outer/Inner/deep()']),
                ('free()', ['AppTests/free()']),
                ('My-UI.Tests/Kit.Old/testOne', ['My-UI.Tests/Kit.Old/testOne']),
                ('Kit.Old', ['My-UI.Tests/Kit.Old/testOne']),
                ('testOn', []), ('one(', []), ('TitleTests/one', []), ('AppTests/testOne', []), ('', []), ('/', [])):
            with self.subTest(word):
                self.assertEqual(self.named(word), expected)

    def test_only_and_leave(self):
        self.assertEqual(len(testlist.chosen(self.tests)[0]), len(self.tests), 'None is all')
        self.assertEqual(testlist.chosen(self.tests, [])[0], [], 'and an empty list is none')
        chosen, unknown, useless = testlist.chosen(self.tests, ['AppTests', 'Nowhere'], ['TitleTests', 'Never'])
        self.assertEqual(([str(one) for one in chosen], unknown, useless), (['AppTests/TitleSuite/one(of:)', 'AppTests/Outer/Inner/deep()', 'AppTests/free()'], ['Nowhere'], ['Never']))

    def test_near(self):
        self.assertEqual(testlist.near('TitleTest', self.tests)[0].split('/')[1], 'TitleTests')
        self.assertEqual(testlist.near('AppTests/TitleTests/testTow', self.tests, 1), ['AppTests/TitleTests/testTwo'])
        self.assertEqual(testlist.near('/', self.tests), [])


if __name__ == '__main__':
    unittest.main()
