"""The code that a live edit makes compiles: a patch with its marks, what belongs together, the redraw in every language mode, the helper. Needs a whole kit."""
import json
import os
import shlex
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from support import ROOT, load

flb = load('flb')
module, tools = flb.ours('live.module'), flb.ours('live.tools')
# The names Apple's protocols ask for, as asked.py lists them; only those that the code below uses.
ASKED = 'body\ndescription\nconfiguration\nhash\nobjc numberOfSections\nobjc store\nobjc description\n'
KIT = Path(os.environ.get('BKIT_PREFIX') or Path.home() / 'buildkit-tc')
PAGES = r"""import SwiftUI
#if canImport(MapKit)
import MapKit
#endif
@MainActor final class Model: ObservableObject { @Published var n = 1 }
@Observable @MainActor final class Shop { var open = true }
private enum Tone { case calm, loud
    var words: String { self == .calm ? "calm" : "loud" } }
@MainActor
struct Page<Row: View>: View {
    enum Mode { case a, b }
    @Environment(\.dismiss) private var dismiss
    @Environment(Shop.self) private var shop
    @State private var on = false
    @State private var mode: Mode = .a
    @State private var seen = [1].first
    @State private var kept = Shop()
    @FocusState private var field: Bool
    @StateObject private var model = Model()
    @ObservedObject var given: Model
    @Bindable var bound: Shop
    @Binding var name: String
    let title: String
    let row: (Int) -> Row
    private let size = 4
    @State private var count = 0
    private var tone = Tone.calm
    init(title: String, name: Binding<String>, given: Model, bound: Shop, @ViewBuilder row: @escaping (Int) -> Row) { self.title = title; _name = name;
    self.given = given; self.bound = bound; self.row = row }
    var body: some View {
        Form {
            TextField("Name", text: $name).focused($field)
            Toggle("On", isOn: $on)
            Button("More") { add(1); field = false }
            Section("Rows") { rows }
            if mode == .a { Text(tone.words) } else { row(seen ?? 0) }
        }.sheet(isPresented: $on) { Text(note(count)) }
    }
    private var rows: some View { ForEach(0..<size, id: \.self) { row($0) } }
    private func note(_ n: Int) -> String { "\(title) \(n) \(model.n) \(shop.open)" }
    private func add(_ n: Int) { count += n; mode = .b; dismiss() }
}
struct Framed: ViewModifier {
    @State private var wide = false
    let color: Color
    func body(content: Content) -> some View { content.padding(wide ? 20 : 4).background(color).onTapGesture { wide.toggle() } }
}
"""
# One edit of PAGES each, that only a stand-in can show.
STANDS = (
    (
        'a new state, used',
        '    @State private var count = 0\n',
        '    @State private var count = 0\n    @State private var word = "W"\n',
        'Section("Rows")',
        'Section(word)',
    ),
    ('another first value', 'count = 0', 'count = 7'),
    ('another type of a state', 'count = 0', 'count = 0.5', '(_ n: Int) { count', '(_ n: Double) { count', 'note(_ n: Int)', 'note(_ n: Double)'),
    ('a default argument more', 'note(_ n: Int)', 'note(_ n: Int, mark: String = "m")', '"\\(title) ', '"\\(mark) \\(title) '),
    ('another value of a constant', 'size = 4', 'size = 6'),
    ('another type inside the page', 'case a, b }', 'case a, b, c }'),
    (
        'a stored value more in a modifier',
        '    let color: Color\n',
        '    let color: Color\n    private let edge = 3.0\n',
        'padding(wide ? 20 : 4)',
        'padding(wide ? 20 : edge)',
    ),
    ('an observer', 'private var tone = Tone.calm', 'private var tone = Tone.calm { didSet { print("t") } }'),
    ('a state gone', '    @State private var seen = [1].first\n', '', 'row(seen ?? 0)', 'row(0)'),
)

# And of the usual kind, which replace a body.
USUAL = (
    ('a text', 'Button("More")', 'Button("Less")'),
    ('the action of a button', 'add(1); field', 'add(2); field'),
    ('a branch', 'Text(tone.words) }', 'Text(tone.words); Text("a") }'),
    ('a function', '"\\(title) ', '"\\(title)! '),
    ('a type that is no page', '"calm" : "loud"', '"calm" : "Loud"'),
    ('a modifier', 'wide ? 20 : 4', 'wide ? 20 : 5'),
    ('a thing of a module that is imported under #if', 'Text(tone.words) }', 'Text(tone.words); Map() }'),
    (
        'a new constant and a new import',
        'import SwiftUI\n',
        'import SwiftUI\nimport Combine\n',
        'private enum Tone {',
        'private let far = Just(4).output\nprivate enum Tone {',
        'wide ? 20 : 4',
        'wide ? 20 : CGFloat(far)',
    ),
)
# A new file beside it, and an edit of PAGES that uses it.
NEW = '''import SwiftUI
/// A row.
public struct NewRow: View {
    let text: String
    @State private var on = false
    @ObservedObject var model: Model
    public var body: some View { Text(text + (on ? "" : unit)).framed().onTapGesture { on.toggle() } }
}
extension NewRow: Equatable { nonisolated public static func == (a: NewRow, b: NewRow) -> Bool { a.text == b.text } }
extension NewRow { @MainActor static var sample: NewRow { NewRow(text: "s", model: Model()) } }
protocol Titled { var titled: String { get } }
enum Kind: String, CaseIterable, Titled { case first, second; var titled: String { rawValue.capitalized } }
extension View { func framed() -> some View { modifier(Framed(color: .red)).padding(edge) } }
extension Page { var kinds: Int { Kind.allCases.count } }
private let unit = "!"
let edge = 4.0
#Preview { NewRow.sample }
'''
USES = (
    'if mode == .a { Text(tone.words) }',
    'if mode == .a { NewRow(text: tone.words, model: model).padding(edge); ForEach(Kind.allCases, id: \\.self) { Text($0.titled) }; Text("\\(kinds)") }',
)
MODES = ('-swift-version 5', '-swift-version 6', '-swift-version 6 -default-isolation MainActor')


@unittest.skipUnless((KIT / 'bin/bkit').is_file() and (KIT / 'sdk/default/SDK').exists(), 'BKIT_PREFIX names no kit')
class TheCode(unittest.TestCase):
    """The patches go through the compiler, against the module they are for, as the engine compiles them."""

    def swiftc(self, *words):
        done = subprocess.run([str(KIT / 'bin/bkit'), 'swiftc', *map(str, words)], capture_output=True, text=True)
        return [l for l in done.stderr.splitlines() if ' error: ' in l] or ([done.stderr[-1500:]] if done.returncode else [])

    def test_a_patch_compiles_with_its_marks(self):
        """The engine compiles a patch that is refused once more without the marks. That hid it when no mark compiled at all, in every module whose default is
        the main actor: each edit was compiled twice, and flb said of each part that it was not in the picture yet."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tool = tools.Tools(KIT, root / 'cache').livediff()
            a = root / 'Page.swift'
            b = root / 'now/Page.swift'
            patch = root / 'patch.swift'
            asked = root / 'asked'
            b.parent.mkdir()
            a.write_text(PAGES)
            asked.write_text(ASKED)
            for mode in MODES:
                self.assertEqual(
                    self.swiftc(
                        '-emit-module',
                        '-emit-module-path',
                        root / 'Demo.swiftmodule',
                        '-module-name',
                        'Demo',
                        '-parse-as-library',
                        *mode.split(),
                        '-Xfrontend',
                        '-enable-private-imports',
                        '-Xfrontend',
                        '-enable-implicit-dynamic',
                        a,
                    ),
                    [],
                )
                made = []
                for name, *steps in STANDS + USUAL:
                    for plain in ((), ('--plain',)):
                        with self.subTest(name, mode=mode, plain=bool(plain)):
                            after = PAGES
                            for old, new in zip(steps[::2], steps[1::2]):
                                self.assertEqual(after.count(old), 1, old)
                                after = after.replace(old, new)
                            b.write_text(after)
                            said = json.loads(
                                subprocess.run([tool, '--module', 'Demo', '--requirements', asked, *plain, a, b], capture_output=True, text=True, check=True).stdout
                            )
                            self.assertEqual(bool(said.get('standIns')), (name, *steps) in STANDS, said)
                            self.assertEqual('flbMark(' in said['patch'].split('@_silgen_name')[0], not plain)
                            patch = root / ('patch%d.swift' % len(made))
                            patch.write_text(said['patch'])
                            made.append((name, bool(plain), patch))
                words = ('-typecheck', '-module-name', 'Patch', '-parse-as-library', *mode.split(), '-I', root)
                with ThreadPoolExecutor(4) as several:
                    for (name, plain, patch), found in zip(made, several.map(lambda one: self.swiftc(*words, one[2]), made)):
                        with self.subTest(name, mode=mode, plain=plain):
                            self.assertEqual(found, [], patch.read_text())

    def test_a_mistake_has_its_place_in_the_persons_file(self):
        """The compiler finds some mistakes in the declaration, not in its body: that line of the patch had no place in the file, and flb named its own. Swift
        6.4 says no more of the misspelt colour in the file itself."""
        page = 'import SwiftUI\nstruct Page: View {\n    @State private var name = ""\n    @State private var on = false\n    @ViewBuilder\n    var body: some View {\n        NavigationStack {\n            Form {\n                TextField("a", text: $name).keyboardType(.URL)\n                if on { Section { Text("a") } } else { Text("b") }\n            }\n            .formStyle(.grouped)\n            .navigationTitle("t")\n            .background(Color.orange)\n            .toolbar { ToolbarItem { Button("x") { on = true } } }\n            .onAppear { on = true }\n        }\n    }\n    func size(\n        _ n: Int) -> Int { n }\n    func row() -> some View {\n        VStack { TextField("a", text: $name); if on { Text("c") } else { Text("d") } }.background(Color.mint).onAppear { on = true }\n    }\n}\n'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tool = tools.Tools(KIT, root / 'cache').livediff()
            a = root / 'Page.swift'
            b = root / 'now/Page.swift'
            patch = root / 'patch.swift'
            asked = root / 'asked'
            b.parent.mkdir()
            a.write_text(page)
            asked.write_text(ASKED)
            self.assertEqual(
                self.swiftc(
                    '-emit-module',
                    '-emit-module-path',
                    root / 'Demo.swiftmodule',
                    '-module-name',
                    'Demo',
                    '-parse-as-library',
                    '-Xfrontend',
                    '-enable-private-imports',
                    '-Xfrontend',
                    '-enable-implicit-dynamic',
                    a,
                ),
                [],
            )
            for line, old, new in (
                (6, 'Color.orange', 'Color.oragne'),
                (10, 'Text("b")', 'Txt("b")'),
                (13, 'Title("t")', 'Title("t").padding("8")'),
                (2, 'import SwiftUI\n', 'import SwiftUI\nimport Nowhere\n'),
                (20, '{ n }', '{ "n" }'),
                (22, 'Color.mint', 'Color.mnit'),
            ):
                for plain in ((), ('--plain',)):
                    with self.subTest(new, plain=plain):
                        after = page.replace(old, new) if 'Nowhere' not in new else page.replace(old, new).replace('"b"', '"c"')
                        b.write_text(after)
                        patch.write_text(
                            json.loads(
                                subprocess.run([tool, '--module', 'Demo', '--requirements', asked, *plain, a, b], capture_output=True, text=True, check=True).stdout
                            )['patch']
                        )
                        found = [l for l in self.swiftc('-typecheck', '-module-name', 'Patch', '-parse-as-library', '-I', root, patch) if l.startswith('/')]
                        self.assertTrue(found)
                        self.assertEqual([l for l in found if not l.startswith('%s:%d:' % (b, line))], [], patch.read_text())
                        if line == 22:
                            self.assertIn('line: 21)\n@_dynamicReplacement(for: row()) ', patch.read_text(), 'a mistake in the declaration of a function')

    def test_what_does_not_parse_has_its_place_too(self):
        """A bracket too few, a string that does not end: the place is the compiler's own, and nobody waits for a build to hear it."""
        text = 'import SwiftUI\n\nstruct Page: View {\n    var body: some View {\n        VStack {\n            Text("a")\n        }\n        .padding(4)\n    }\n}\n'
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder).resolve() / 'Page.swift'
            page.write_text(text)
            m = module.Module(tools.Tools(KIT, Path(folder) / 'cache'), dict(name='Demo', args=['-swift-version', '6', '-DDEBUG'], cwd=folder, objects=None, files=[str(page)]), Path(folder))
            for old, new, line, said in (
                ('Text("a")', 'Text("a"', 7, "expected ')' in expression list"),
                ('Text("a")', 'Text("a)', 6, 'unterminated string literal'),
                ('.padding(4)\n    }\n', '.padding(4)\n', 10, "expected '}' in struct"),
            ):
                self.assertEqual(text.count(old), 1)
                page.write_text(text.replace(old, new))
                found = m.parse(str(page))
                self.assertIn((str(page), line, said), [(e['file'], e['line'], e['message']) for e in found])
            page.write_text(text.replace('import SwiftUI', 'import Nowhere'))
            self.assertEqual(m.parse(str(page)), [], 'what a name means is not asked here')

    def test_the_engine_compiles_what_belongs_together(self):
        """Two files as one object, and what a file of one module has new for one of another module: with the compiler's own words, as the engine takes them
        from its driver."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            ours = tools.Tools(KIT, root / 'cache')
            (root / 'modules').mkdir()
            source, made = root / 'p.swift', root / 'p.o'
            source.write_text('')
            for mode in MODES:
                m = module.Module(ours, dict(name='Demo', args=[], cwd=str(root), objects=None, files=[]), root)
                said = subprocess.run(
                    [
                        str(KIT / 'bin/bkit'),
                        'swiftc',
                        '-###',
                        '-c',
                        '-parse-as-library',
                        '-module-name',
                        'FLBPatch',
                        *mode.split(),
                        '-I',
                        str(root / 'modules'),
                        str(source),
                        '-o',
                        str(made),
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                m.command, m.stands_for = shlex.split(said.stdout.strip().splitlines()[-1]), (str(source), str(made))
                shown = root / 'modules/FLBPatch1_0.swiftmodule'
                shown.unlink(missing_ok=True)
                with self.subTest(mode):
                    new = 'import SwiftUI\npublic struct NewRow: View { public init() {}; public var body: some View { Text(word) } }\n'
                    one = m.compile([new, 'let word = "w"\n'], 'FLBPatch1_0', shown=shown)
                    self.assertIn('object', one, one)
                    self.assertTrue(shown.is_file() and one['object'].stat().st_size > 1000)
                    two = m.compile('import FLBPatch1_0\nimport SwiftUI\nstruct Page: View { var body: some View { NewRow() } }\n', 'FLBPatch1_1')
                    self.assertIn('object', two, two)
                    self.assertIn(b'FLBPatch1_0', two['object'].read_bytes())
                    self.assertEqual(m.compile([new, 'let words = "w"\n'], 'FLBPatch1_2')['errors'][0]['line'], 2)

    def test_a_module_that_is_half_objective_c(self):
        """A pod as a framework, say: its Swift takes its own Objective-C in without an import. A patch and the redraw have another name, and under that there is no such half."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / 'modules').mkdir()
            (root / 'half').mkdir()
            (root / 'half/Weight.h').write_text('@import Foundation;\n@interface Weight : NSObject\n+ (nonnull NSString *)text;\n@end\n')
            (root / 'half/module.modulemap').write_text('module Stones { header "Weight.h" export * }\n')
            a, b, asked = root / 'Stone.swift', root / 'now/Stone.swift', root / 'asked'
            b.parent.mkdir()
            a.write_text('import SwiftUI\n\nstruct Stone: View {\n    var body: some View {\n        Text(Weight.text())\n    }\n}\n')
            b.write_text(a.read_text().replace('Weight.text()', 'Weight.text() + "!"'))
            asked.write_text(ASKED)
            half = ['-import-underlying-module', '-I', root / 'half', '-Xfrontend', '-enable-private-imports', '-Xfrontend', '-enable-implicit-dynamic']
            self.assertEqual(self.swiftc('-emit-module', '-emit-module-path', root / 'Stones.swiftmodule', '-module-name', 'Stones', '-parse-as-library', *half, a), [])
            given = subprocess.run(['bash', '-c', '. "$KIT/lib/flags.sh"; printf "%s\\0" "${SWIFT_COMPILE_FLAGS[@]}"'], env=dict(os.environ, KIT=str(KIT)), capture_output=True, text=True, check=True).stdout.split('\0')[:-1]
            ours = tools.Tools(KIT, root / 'cache')
            m = module.Module(ours, tools.module([*given, '-module-name', 'Stones', '-Onone', '-I', str(root), *map(str, half)], None), root)
            m.objects = root
            self.assertIn('object', m.compile((ROOT / 'swb/live/app/Redraw.swift').read_text(), 'FLBRedraw1'), 'the redraw')
            said = json.loads(subprocess.run([ours.livediff(), '--module', 'Stones', '--requirements', asked, a, b], capture_output=True, text=True, check=True).stdout)
            made = m.compile(said['patch'], 'FLBPatch1_0')
            self.assertIn('object', made, (made, said['patch']))

    def test_a_new_file_and_who_uses_it_compile_as_one_module(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tool = tools.Tools(KIT, root / 'cache').livediff()
            names = ('Page.swift', 'New.swift')
            asked = root / 'asked'
            asked.write_text(ASKED)
            (root / 'now').mkdir()
            for name, before, after in zip(names, (PAGES, ''), (PAGES.replace(*USES), NEW)):
                (root / name).write_text(before)
                (root / 'now' / name).write_text(after)
            self.assertNotEqual((root / 'now/Page.swift').read_text(), PAGES)
            for mode in MODES:
                self.assertEqual(
                    self.swiftc(
                        '-emit-module',
                        '-emit-module-path',
                        root / 'Demo.swiftmodule',
                        '-module-name',
                        'Demo',
                        '-parse-as-library',
                        *mode.split(),
                        '-Xfrontend',
                        '-enable-private-imports',
                        '-Xfrontend',
                        '-enable-implicit-dynamic',
                        root / 'Page.swift',
                    ),
                    [],
                )
                for plain in ((), ('--plain',)):
                    with self.subTest(mode, plain=bool(plain)):
                        page, new = (
                            json.loads(
                                subprocess.run(
                                    [tool, '--module', 'Demo', '--requirements', asked, *plain, root / n, root / 'now' / n], capture_output=True, text=True, check=True
                                ).stdout
                            )
                            for n in names
                        )
                        self.assertEqual(
                            (page['verdict'], new['verdict'], new['came'], new['shared'], page['came']),
                            ('replace', 'same', ['Kind', 'NewRow', 'Titled', 'edge', 'framed', 'kinds'], ['NewRow'], []),
                        )
                        for name, said in (('a.swift', page), ('b.swift', new)):
                            (root / name).write_text(said['patch'])
                        self.assertEqual(
                            self.swiftc('-typecheck', '-module-name', 'Patch', '-parse-as-library', *mode.split(), '-I', root, root / 'a.swift', root / 'b.swift'),
                            [],
                            new['patch'],
                        )
                        self.assertIn(
                            "NewRow",
                            ' '.join(self.swiftc('-typecheck', '-module-name', 'Patch', '-parse-as-library', *mode.split(), '-I', root, root / 'a.swift')),
                            'alone it does not know the name',
                        )


@unittest.skipUnless((KIT / 'bin/bkit').is_file() and (KIT / 'sdk/default/SDK').exists(), 'BKIT_PREFIX names no kit')
class TheRedraw(unittest.TestCase):
    def test_it_compiles_in_the_words_of_every_module(self):
        """It is compiled as a file of the module that somebody edits. In one that asks for Swift 6 without the main actor as its default, a plain `let` with a
        pointer is an error, and no edit there went live (found by the browser editor in four packages of Ice Cubes)."""
        source = tools.HERE / 'app/Redraw.swift'
        for words in (
            first + more
            for first in ('', '-parse-as-library ')
            for more in ('-swift-version 5', '-swift-version 5 -strict-concurrency=complete', '-swift-version 6', '-swift-version 6 -default-isolation MainActor')
        ):
            with self.subTest(words):
                r = subprocess.run([str(KIT / 'bin/bkit'), 'swiftc', '-typecheck', *words.split(), str(source)], capture_output=True, text=True)
                self.assertEqual((r.returncode, [l for l in r.stderr.splitlines() if ' error: ' in l]), (0, []), r.stderr[-1500:])


@unittest.skipUnless((KIT / 'bin/bkit').is_file() and (KIT / 'sdk/default/SDK').exists(), 'BKIT_PREFIX names no kit')
class TheHelper(unittest.TestCase):
    def test_it_compiles_and_links(self):
        """It is made on the person's machine, at the first `flb dev`: a fault in it would be found there."""
        with tempfile.TemporaryDirectory() as folder:
            self.assertGreater(tools.Tools(KIT, Path(folder)).library((KIT / 'sdk/default/SDK').resolve()).stat().st_size, 10000)


if __name__ == '__main__':
    unittest.main()
