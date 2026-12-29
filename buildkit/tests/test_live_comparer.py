"""Which edits may go into the running app. Each row changes the same small file; `refused` means that only a build shows it, `stand-in` that the whole page is drawn by a new
type (a row whose new text does not compile is one too: the compiler refuses it, see test_live_code.py).

Needs a kit, for its Swift compiler and SwiftSyntax. The comparer is built once and kept in the test's folder."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import load

flb = load('flb')
module, tools = flb.ours('live.module'), flb.ours('live.tools')
KIT = Path(os.environ.get('BKIT_PREFIX') or Path.home() / 'buildkit-tc')
# The names Apple's protocols ask for, as asked.py lists them; only those that the rows below use.
ASKED = 'body\ndescription\nconfiguration\nhash\nobjc numberOfSections\nobjc store\nobjc description\n'
BASE = '''import SwiftUI
struct Counter: View {
    @State private var count = 0
    private let title: String
    init(title: String) { self.title = title }
    private var label: String { "\\(title) \\(count)" }
    private func add(_ n: Int, twice: Bool = false) { count += twice ? 2 * n : n }
    @ViewBuilder func row<T: View>(_ v: T) -> some View { v.padding() }
    var body: some View { VStack { Text(label); Button("Add") { add(1) } } }
    lazy var slow: Int = { 4 }()
    var watched = 1 { didSet { print("one") } }
}
class Model: NSObject { func save() { print("a") }; override var description: String { "m" }; @objc dynamic func tap() { print("t") }; override init() { super.init(); print("i") } }
extension Array where Element == Int { func total() -> Int { reduce(0, +) } }
func plain() -> Int { 1 }
struct Late: View {
    @State private var on = false
    @State private var words = ["a", "b"]
    var body: some View {
        VStack {
            if on { Text("yes") } else { Text("no") }
            ForEach(words, id: \\.self) { word in Text(word) }
            Button("Go") { on.toggle() }
        }
        .onAppear { words.append("c") }
        .task { await fill() }
    }
    private func fill() async { words = ["x"] }
    private func pick(_ n: Int) -> Color {
        switch n {
        case 0: return .red
        default: return .blue
        }
    }
}
struct Close: ToolbarContent { var body: some ToolbarContent { ToolbarItem { Label("Close", systemImage: "xmark") } } }
func counted() -> some TabContent<Never> { Tab("a", systemImage: "b") { Text("t") }.badge(1) }
#Preview { Counter(title: "p") }
'''
EDITS = [
    ('body text', 'replace', 'Button("Add")', 'Button("More")'),
    ('helper', 'replace', '"\\(title) \\(count)"', '"now \\(title)"'),
    ('function', 'replace', 'count += twice ? 2 * n : n', 'count += n'),
    ('generic view function', 'replace', 'v.padding()', 'v.padding(4)'),
    ('global function', 'replace', '{ 1 }', '{ 2 }'),
    ('comment and blank line', 'same', 'struct Counter', '// words\n\nstruct Counter'),
    ('class method', 'replace', 'print("a")', 'print("b")'),
    ('new state', 'stand-in', '@State private var count = 0', '@State private var count = 0\n    @State private var more = 0'),
    ('initial value', 'stand-in', 'count = 0\n', 'count = 5\n'),
    ('init body', 'refused', 'self.title = title', 'self.title = title + "!"'),
    ('signature', 'stand-in', '_ n: Int, twice', '_ n: Int, thrice'),
    ('default argument', 'stand-in', 'twice: Bool = false', 'twice: Bool = true'),
    ('return type', 'refused', 'plain() -> Int { 1 }', 'plain() -> Double { 1 }'),
    ('new function nobody calls', 'same', 'func plain()', 'func other() {}\nfunc plain()'),
    (
        'new helper, used',
        'replace',
        '    private var label: String { "\\(title) \\(count)" }',
        '    private var label: String { fresh(count) }\n    private func fresh(_ n: Int) -> String { "\\(title): \\(n)" }',
    ),
    (
        'new computed view, used',
        'replace',
        'var body: some View { VStack { Text(label)',
        'private var headline: some View { Text("h").bold() }\n    var body: some View { VStack { headline; Text(label)',
    ),
    (
        'new view type, used',
        'replace',
        '    var body: some View { VStack { Text(label);',
        '    struct Badge: View { @State private var on = false; var body: some View { Text("b") } }\n    var body: some View { VStack { Badge(); Text(label);',
    ),
    (
        'new open helper: others must not name it',
        'replace',
        '    private var label: String { "\\(title) \\(count)" }',
        '    private var label: String { fresh(count) }\n    func fresh(_ n: Int) -> String { "\\(title): \\(n)" }',
    ),
    ('new extension, used', 'replace', 'func plain() -> Int { 1 }', 'func plain() -> Int { 2.doubled }\nextension Int { fileprivate var doubled: Int { self * 2 } }'),
    (
        'helper removed',
        'replace',
        '    private func add(_ n: Int, twice: Bool = false) { count += twice ? 2 * n : n }\n',
        '',
        'Button("Add") { add(1) }',
        'Button("Add") { count += 1 }',
    ),
    ('helper removed, still named', 'stand-in', '    private func add(_ n: Int, twice: Bool = false) { count += twice ? 2 * n : n }\n', ''),
    (
        'functions change places',
        'same',
        '    private var label: String { "\\(title) \\(count)" }\n    private func add(_ n: Int, twice: Bool = false) { count += twice ? 2 * n : n }',
        '    private func add(_ n: Int, twice: Bool = false) { count += twice ? 2 * n : n }\n    private var label: String { "\\(title) \\(count)" }',
    ),
    ('new overload', 'refused', 'func plain() -> Int { 1 }', 'func plain() -> Int { 1 }\nfunc plain(_ n: Int) -> Int { n }'),
    ('new name a protocol asks for, in a class', 'refused', 'func save() { print("a") };', 'func save() { print("a") }; var hash2: Int { 1 }; func store() {};'),
    ('new name a protocol asks for: a page has none that asks', 'stand-in', '    private var label', '    var description: String { "d" }\n    private var label'),
    (
        'new private name a protocol asks for',
        'replace',
        '    private var label: String { "\\(title) \\(count)" }',
        '    private var label: String { configuration }\n    private var configuration: String { "d" }',
    ),
    ('new operator', 'refused', 'func plain()', 'func ** (a: Int, b: Int) -> Int { a }\nfunc plain()'),
    ('new method in a class', 'replace', 'func save() { print("a") }', 'func save() { keepEverything() }; func keepEverything() { print("s") }'),
    ('new method, close to a name UIKit has', 'refused', 'func save() { print("a") }', 'func save() { store() }; func store() { print("s") }'),
    ('new method UIKit asks for', 'refused', 'func save() { print("a") }', 'func save() { print("a") }; func numberOfSections(in t: Any) -> Int { 1 }'),
    ('new override', 'refused', 'func save() { print("a") }', 'func save() { print("a") }; override var hash: Int { 1 }'),
    ('new conformance', 'refused', 'func plain()', 'extension Counter: Equatable { static func == (a: Self, b: Self) -> Bool { true } }\nfunc plain()'),
    ('new init', 'refused', '    private var label', '    init() { title = "x" }\n    private var label'),
    ('new constant of a page that nothing uses', 'same', '    private var label', '    static let shared = 1\n    private var label'),
    ('new intent', 'refused', 'func plain()', 'struct Open: AppIntent { }\nfunc plain()'),
    ('new type with a fixed Objective-C name', 'refused', 'func plain()', '@objc(Fixed) class Fixed: NSObject { }\nfunc plain()'),
    ('new state beside a helper', 'stand-in', '    private var label', '    @State private var more = 0\n    private func fresh() {}\n    private var label'),
    ('new member with a where clause around', 'refused', 'func total() -> Int', 'func other() -> Int { 1 }\n    func total() -> Int'),
    ('new import alone', 'same', 'import SwiftUI', 'import SwiftUI\nimport MapKit'),
    ('new import, used', 'replace', 'import SwiftUI', 'import SwiftUI\n#if canImport(MapKit)\nimport MapKit\n#endif', 'v.padding()', 'Map()'),
    ('new import that is handed on', 'refused', 'import SwiftUI', 'import SwiftUI\n@_exported import MapKit'),
    ('new constant of the file', 'replace', 'struct Counter: View {', 'private let far = 40.0\nstruct Counter: View {', 'v.padding()', 'v.padding(far)'),
    ('new constant of a class', 'replace', 'func save() { print("a") };', 'static let farAway = "b"; func save() { print(Self.farAway) };'),
    ('new variable of the file', 'refused', 'struct Counter: View {', 'var far = 40.0\nstruct Counter: View {'),
    ('new kept value of a class', 'refused', 'func save() { print("a") };', 'let word = "b"; func save() { print(word) };'),
    ('conformance', 'refused', 'struct Counter: View', 'struct Counter: View, Equatable'),
    ('lazy value', 'stand-in', '{ 4 }()', '{ 5 }()'),
    ('observer', 'stand-in', 'print("one")', 'print("two")'),
    ('override', 'refused', '"m"', '"n"'),
    ('objc', 'refused', 'print("t")', 'print("u")'),
    ('where clause', 'refused', 'reduce(0, +)', 'reduce(1, +)'),
    ('type in a body', 'stand-in', 'VStack { Text(label)', 'struct X { }; return VStack { Text(label)'),
    ('does not parse', 'refused', 'VStack { Text', 'VStack { { Text'),
    ('attribute', 'stand-in', '@ViewBuilder func', '@MainActor @ViewBuilder func'),
    ('a literal behind a hidden type', 'replace', 'Label("Close", systemImage: "xmark")', 'Label("Done", systemImage: "star")'),
    ('another shape behind a hidden type', 'refused', 'Label("Close", systemImage: "xmark")', 'Text("Close")'),
    ('another kind of literal behind a hidden type', 'refused', '.badge(1)', '.badge("1")'),
    ('preview only', 'same', 'title: "p"', 'title: "q"'),
    ('new preview', 'same', '#Preview {', '#Preview("two") { Text("2") }\n#Preview {'),
    ('preview and a helper', 'replace', 'title: "p"', 'title: "q"', '{ 1 }', '{ 2 }'),
]


@unittest.skipUnless((KIT / 'swift/usr/lib/swift/host').is_dir() and (KIT / 'bin/bkit').is_file(), 'BKIT_PREFIX names no kit')
class Edits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        cls.tool = tools.Tools(KIT, cls.root / 'cache').livediff()
        (cls.root / 'asked').write_text(ASKED)

    def compare(self, before, after, *more):
        a, b = self.root / 'a.swift', self.root / 'b.swift'
        a.write_text(before)
        b.write_text(after)
        done = subprocess.run([self.tool, '--module', 'Demo', '--requirements', self.root / 'asked', *more, a, b], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_each_kind_of_edit(self):
        for name, want, *steps in EDITS:
            with self.subTest(name):
                after = BASE
                for old, new in zip(steps[::2], steps[1::2]):
                    self.assertEqual(after.count(old), 1)
                    after = after.replace(old, new)
                said = self.compare(BASE, after)
                self.assertEqual('stand-in' if said.get('standIns') else {'relaunch': 'refused'}.get(said['verdict'], said['verdict']), want, said)
                if want == 'refused':
                    self.assertTrue(said.get('reason'), 'a refusal says why')
                if want in ('replace', 'stand-in'):
                    self.assertTrue(said['changed'] and said['members'] and said['patch'])

    def test_what_the_other_files_are_asked(self):
        """What came, what went, and which of it another module can name."""

        def told(before, after):
            said = self.compare(before, after)
            self.assertIn(said['verdict'], ('same', 'replace'), said)
            return tuple(said.get(k, []) for k in ('came', 'went', 'elsewhere', 'shared'))

        for old, new, want in (
            ('func plain() -> Int { 1 }', 'func plain() -> Int { 1 }\nfunc fresh() {}', ['fresh']),
            ('    var body: some View { VStack { Text(label)', '    func fresh() {}\n    var body: some View { VStack { Text(label)', ['Counter.fresh']),
            ('func plain()', 'private func fresh() {}\nfunc plain()', []),
            ('func save() {', 'func keepThem() {}; func save() {', ['keepThem']),
        ):
            self.assertEqual(told(BASE, BASE.replace(old, new)), (want, [], [], []))
            self.assertEqual(told(BASE.replace(old, new), BASE), ([], want, [], []))
        self.assertEqual(
            self.compare(
                BASE,
                BASE.replace(
                    '    var body: some View { VStack { Text(label)',
                    '    func fresh() {}; static func other() {}; struct Inner {}\n    var body: some View { VStack { Text(label)',
                ),
            )['statics'],
            ['Counter.Inner', 'Counter.other'],
        )
        for head, shared in (
            ('public func fresh() {}', ['fresh']),
            ('package func fresh() {}', ['fresh']),
            ('public extension Int { func fresh() {} }', ['fresh']),
            ('extension Int { func fresh() {} }', []),
            ('extension Int { public func fresh() {} }', ['fresh']),
        ):
            self.assertEqual(told(BASE, BASE + head), (['fresh'], [], [], shared), head)
        self.assertEqual(
            told(BASE, BASE + 'public struct Fresh { func inner() {} }\nextension Fresh: Hashable { }\nextension Fresh { public var hash: Int { 1 } }'),
            (['Fresh'], [], [], ['Fresh']),
            'who does not know the type does not know what it has',
        )
        self.assertEqual(self.compare(BASE, BASE + 'open class Fresh { }')['verdict'], 'relaunch')

    def test_new_code_is_known_by_its_words(self):
        """The engine asks whether a block that ran uses new code that is another now."""

        def new(code):
            return {
                n['name']: (n['hash'], n['words'])
                for n in self.compare(BASE, BASE.replace('Text(label)', 'Text(fresh(label))').replace('func plain()', code + '\nfunc plain()'))['new']
            }

        one = 'func fresh(_ s: String) -> String { near(s) }\nprivate func near(_ s: String) -> String { s }'
        a, b, moved = new(one), new(one.replace('{ s }', '{ s + s }')), new('// words\n' + one)
        self.assertEqual((a['fresh'], a), (b['fresh'], moved))
        self.assertNotEqual(a['near'][0], b['near'][0])
        self.assertEqual(a['fresh'][1], ['String', 'fresh', 'near', 's'])
        self.assertIn('fresh', self.parts('Text(label)', 'Text(fresh(label))')['parts'][0]['words'])
        page = BASE.replace('    private var label', '    @State private var more = 0\n    private func own() {}\n    private var label')
        self.assertEqual([n['name'] for n in self.compare(BASE, page)['new']], ['more', 'own'], 'a stand-in has new code too')

    def test_what_the_stand_in_has_from_the_old_page(self):
        """State that did not change is bound to the old page's, what changed starts with its own value, and everything given by the caller is taken over."""
        page = '''import SwiftUI
struct Page: View {
    enum Mode { case a, b }
    @Environment(\\.dismiss) private var dismiss
    @State private var on = false
    @State private var mode: Mode = .a
    @State private var seen = [1].first
    @FocusState private var field: Bool
    @StateObject private var model = Model()
    @Binding var name: String
    let title: String
    let size = 4
    @State private var count = 0
    var body: some View { Text(title) }
}
'''.replace('\\\\', '\\')
        said = self.compare(page, page.replace('count = 0', 'count = 7'))
        patch = said['patch']
        self.assertEqual((said['standIns'], said['anew'], said['changed']), (['Page'], ['Page.seen'], ['Page']))
        for line in (
            'fileprivate typealias Mode = Page.Mode',
            '@SwiftUI.Binding private var on: Bool',
            'self._on = old._on.projectedValue',
            '@SwiftUI.Binding private var mode: Mode',
            '@State private var seen = [1].first',
            '@SwiftUI.FocusState<Bool>.Binding private var field: Bool',
            '@SwiftUI.ObservedObject private var model: Model',
            'self._name = old._name',
            'self.title = old.title',
            'let size = 4',
            '@State private var count = 7',
            '@Environment(\\.dismiss) private var dismiss',
        ):
            self.assertIn(line, patch)
        self.assertNotIn('old._count', patch, 'a changed first value is shown, as after a new start')
        self.assertNotIn('self.size', patch)
        self.assertIn('@_dynamicReplacement(for: body) fileprivate var __live_body: some View { flbMark(', patch)

    def test_a_value_that_is_another_one_each_time_is_the_old_pages(self):
        """The old page makes a stand-in whenever it is drawn. Seen on a phone: `let made = Int.random(in: 100...999)` was another number after each tap."""
        page = 'import SwiftUI\nstruct Page: View {\n    let id = UUID()\n    private let made: Int = Int.random(in: 1...9)\n    private var store = Store()\n    let loose = Int.random(in: 1...9)\n    let size = 4, \n    let names = ["a", "b"]\n    let word = "w \\(1)"\n    @State private var count = 0\n    var body: some View { Text("") }\n}\n'.replace(
            'size = 4, ', 'size = -4'
        )
        said = self.compare(page, page.replace('count = 0', 'count = 7'))
        patch = said['patch']
        self.assertEqual((said['standIns'], said['anew']), (['Page'], ['Page.loose']))
        for line in ('let id: UUID', 'private let made: Int', 'private var store: Store', 'let word: String'):
            self.assertIn(line + '\n', patch)
        for name in ('id', 'made', 'store', 'word'):
            self.assertIn('self.%s = old.%s\n' % (name, name), patch)
        for line in ('let size = -4', 'let names = ["a", "b"]', 'let loose = Int.random(in: 1...9)'):
            self.assertIn(line, patch)
        for name in ('size', 'names', 'loose'):
            self.assertNotIn('self.%s = ' % name, patch)

    def test_what_its_init_sets_is_the_callers_and_an_attribute_stays(self):
        """`start` has a first value and its `init` gives it another one: with its own text alone the new page would begin with 3, whatever its caller gave."""
        page = 'import SwiftUI\nstruct Page: View {\n    private var start = 3\n    @MainActor let mark: Int = Int.random(in: 1...9)\n    @State private var count = 0\n    init(from: Int) { start = from }\n    var body: some View { Text("") }\n}\n'
        said = self.compare(page, page.replace('count = 0', 'count = 7'))
        self.assertIn('self.start = old.start\n', said['patch'])
        self.assertIn('@MainActor let mark: Int = Int.random(in: 1...9)\n', said['patch'])
        self.assertNotIn('self.mark = ', said['patch'])
        self.assertEqual(said['anew'], ['Page.mark'])

    def test_what_a_stand_in_cannot_do(self):
        page = 'import SwiftUI\nstruct Page: View {\n    let title: String\n    @State private var n = 0\n    INIT\n    var body: some View { Text(title) }\n}\nlet first = Page.kind\nextension Page { static var kind: Int { 1 } }\n'
        for why, init, old, new in (
            ('its callers would give it', '', 'let title: String', 'let title: String\n    let more: String'),
            ('its init changed', 'init() { title = "a" }', 'title = "a"', 'title = "b"'),
            ('an init sets what changed', 'init() { title = "a"; _n = State(initialValue: 3) }', 'n = 0', 'n = 1'),
            ('a value of all pages together', 'static var shared = 1', 'n = 0', 'n = 1'),
            ('something kept under #if', '#if DEBUG\n    var x = 1\n    #endif', 'n = 0', 'n = 1'),
            (
                'another function under #if',
                '#if DEBUG\n    var x: Int { 1 }\n    #endif\n    var m = 1',
                'Int { 1 }\n    #endif\n    var m = 1',
                'Int { 2 }\n    #endif\n    var m = 2',
            ),
            ('a type inside that goes on with the old page', 'var m = 1\n    struct Row { let page: Page; var x: Int { page.m } }', 'm = 1', 'm = 2'),
            ('a wrapper nobody knows', '@Odd var odd = 1', 'n = 0', 'n = 1'),
            ('it is more than a page', '', 'struct Page: View {', 'struct Page: View, Equatable {'),
        ):
            with self.subTest(why):
                before = page.replace('INIT', init)
                said = self.compare(before, before.replace(old, new))
                self.assertEqual(said['verdict'], 'relaunch', said)
        other = page.replace('INIT', 'var open = 1').replace('Page.kind', 'Page(title: "").open')
        said = self.compare(other, other.replace('var open = 1', 'var open = 2'))
        self.assertEqual(said['verdict'], 'relaunch')
        self.assertIn('names its `open`', said['reason'])
        for head, more, reached in (
            ('struct Page: View', '', ['Page.open']),
            ('private struct Page: View', '', []),
            ('fileprivate struct Page: View, Sendable', '', []),
            ('private struct Page: View', 'extension Page: Named { }', ['Page.open']),
        ):
            with self.subTest(head + more):
                own = page.split('let first')[0].replace('INIT', 'var open = 1').replace('struct Page: View', head) + more
                self.assertEqual(
                    self.compare(own, own.replace('var open = 1', 'var open = 2'))['elsewhere'],
                    reached,
                    'no other file reaches into a private type, but through a protocol',
                )
        for use, reached in (
            ('row.open', True),
            ('Page(title: "", open: 2)', True),
            ('let p: Page = .init(title: "", open: 2)', True),
            ('\\Page.open', True),
            ('let open = 1, b = open', False),
            ('f(open: 1)', False),
            ('Other { self.open }', False),
            ('typealias P = Page\nlet a = P(title: "", open: 1)', True),
            ('Page(title: "", make: { f(open) })', False),
            ('f(.open)', None),
            ('a ? .open : b', None),
            ('f(style: .open, b)', None),
            ('row?.open', True),
            ('row!.open', True),
            ('"a".open', True),
            ('f { 1 }.open', True),
            ('rows[0]\n    .open', True),
            ('row // a row.\n    .open', True),
            ('row /* a */ .open', True),
            ('struct Other {\n    // a row.\n    init(open: Int) { }\n}', False),
        ):
            # `.open` alone can only be the type's own
            for own_, changed, answer in (('var open = 1', 'var open = 2', bool(reached)), ('static let open = 1', 'static let open = 2', reached is not False)):
                with self.subTest(use, static='static' in own_):
                    own = page.split('let first')[0].replace('INIT', own_) + use + '\n'
                    self.assertEqual(
                        (self.compare(own, own.replace(own_, changed).replace('n = 0', 'n = 1'))['verdict'], module.reaches(use, 'Page', 'open', 'static' in own_)),
                        ('relaunch' if answer else 'replace', answer),
                        'the same rule within the file and for the others',
                    )
        kinds = page.split('let first')[0].replace('INIT', 'var open = 1; static let shut = 1; func calm() {}; static func loud() {}; enum Mode { case a }')
        said = self.compare(
            kinds,
            kinds.replace('open = 1', 'open = 2')
            .replace('shut = 1', 'shut = 2')
            .replace('calm() {}', 'calm(_ n: Int) {}')
            .replace('loud() {}', 'loud(_ n: Int) {}')
            .replace('case a', 'case b'),
        )
        self.assertEqual(
            (said['elsewhere'], said['statics']), (['Page.Mode', 'Page.calm', 'Page.loud', 'Page.open', 'Page.shut'], ['Page.Mode', 'Page.loud', 'Page.shut'])
        )
        under = page.replace('INIT', '#if DEBUG\n    var x: Int { 1 }\n    #endif')
        self.assertIn('#if DEBUG', self.compare(under, under.replace('n = 0', 'n = 1'))['patch'])
        alone = page.replace('INIT', 'var open = 1')
        self.assertEqual(self.compare(alone, alone.replace('var open = 1', 'var open = 2'))['elsewhere'], ['Page.open'], 'the other files must not reach it')

    def parts(self, *steps):
        after = BASE
        for old, new in zip(steps[::2], steps[1::2]):
            self.assertEqual(after.count(old), 1)
            after = after.replace(old, new)
        return self.compare(BASE, after, '--marks-from', '5')

    def test_each_changed_block_is_noted_and_says_when_it_runs(self):
        for when, *steps in (
            ('this page appears again', 'words.append("c")', 'words.append("d")'),
            ('this page appears again', 'await fill()', 'words.removeAll(); await fill()'),
            ('its condition holds', 'Text("yes")', 'Text("yes, on")'),
            ('such a row is drawn', 'Text(word)', 'Text(word).bold()'),
            ('the button is pressed', 'on.toggle()', 'on = true'),
            ('its condition holds', 'return .red', 'return .green'),
            ('Late.fill() is called', 'words = ["x"]', 'words = ["x", "y"]'),
            ('this view is drawn', '.task { await fill() }', '.task { await fill() }.padding()'),
            ('plain() is called', '{ 1 }', '{ 2 }'),
        ):
            with self.subTest(steps[1]):
                [part] = self.parts(*steps)['parts']
                self.assertEqual((part['when'], part['id'], part['file']), (when, 5, str(self.root / 'b.swift')))
                self.assertIn(steps[1].split(';')[0], part['text'], 'the line of the change')
                self.assertEqual(BASE.replace(*steps).splitlines()[part['line'] - 1].strip(), part['text'])
        self.assertEqual([p['id'] for p in self.parts('Text("no")', 'Text("not")', 'Text(word)', 'Text(word + "!")')['parts']], [5, 6], 'two places are two')

    def test_a_note_keeps_the_meaning_and_the_lines(self):
        for old, new, want in (
            ('{ 1 }', '{ 2 }', 'flbMark(5, 2)'),
            ('await fill()', 'await other()', 'await flbMark(5, other())'),
            ('on.toggle()', 'on = true', 'let _ = flbMark(5); on = true'),
            ('return .red', 'return .green', 'let _ = flbMark(5); return .green'),
            ('.task { await fill() }', '.task { await fill() }.padding()', 'flbMark(5, VStack {'),
        ):
            patch = self.parts(old, new)['patch']
            self.assertIn(want, patch)
            self.assertEqual(patch.count('flbMark(5'), 1)
            self.assertNotIn('flbMark', self.compare(BASE, BASE.replace(old, new), '--plain')['patch'])
        a, b = (self.compare(BASE, BASE.replace('Text(word)', 'Text(word).bold()'), *more)['patch'] for more in ((), ('--plain',)))
        self.assertEqual(len(a[: a.index('@_silgen')].splitlines()), len(b.splitlines()))

    def test_a_block_is_known_again(self):
        first, second = self.parts('Text(word)', 'Text(word).bold()')['parts'], self.parts('Text(word)', 'Text( word ).bold()', '{ 1 }', '{ 2 }')['parts']
        self.assertIn(first[0]['block'], [p['block'] for p in second])
        self.assertEqual(len({p['block'] for p in second}), 2)


if __name__ == '__main__':
    unittest.main()
