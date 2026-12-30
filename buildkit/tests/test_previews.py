"""swb/previews.py: a #Preview that the open Swift compiler cannot compile."""
import contextlib
import io
import json
import os
import unittest.mock
from pathlib import Path

from support import Case, load, unittest

HOLDER = '''#Preview {
    struct Holder: View {
        @State private var note = "a"
        var body: some View { Field(text: $note) }
    }
    return Holder()
}
'''


class Previews(Case):
    def setUp(self):
        super().setUp()
        self.module = load('swb/previews.py')

    def without(self, text):
        return self.module.without(text)

    def test_the_preview_goes_and_the_lines_stay(self):
        text = 'import SwiftUI\n' + HOLDER + 'let after = 1\n'
        self.assertEqual(self.without(text), 'import SwiftUI\n' + '\n' * 7 + 'let after = 1\n')
        for before in ('#Preview {', '#Preview("Two { words", traits: .fixedLayout(width: 1, height: 2)) {', '#Preview\n{'):
            with self.subTest(before):
                self.assertEqual(self.without(HOLDER.replace('#Preview {', before) + 'x').strip('\n'), 'x')
        self.assertEqual(self.without(HOLDER.replace('Holder()\n}', 'Holder()\n} timeline: {\n  Entry()\n} more: { 1 }') + 'x').strip('\n'), 'x')

    def test_only_a_preview_that_does_not_compile(self):
        for text in ('struct A: View { @State var a = 1; var body: some View { B(a: $a) } }\n#Preview { A() }\n',                      # the type stands outside
                     '#Preview { @Previewable @State var a = 1\n B(a: $a) }\n',                                                       # no type
                     HOLDER.replace('$note', 'note'), HOLDER.replace('@State private', '@Binding'), '#PreviewX' + HOLDER[8:],
                     '// ' + HOLDER.replace('\n', '\n// '), '/* /* */ ' + HOLDER + '*/', 'let a = """\n' + HOLDER + '"""\n', 'let a = #"\\(1) #Preview { struct A { @State var a = 1; let b = $a } }"#\n'):
            with self.subTest(text):
                self.assertIsNone(self.without(text))
        two = HOLDER + '#Preview("b") { Text("struct A @State $a") }\n'
        self.assertEqual(self.without(two), '\n' * 7 + '#Preview("b") { Text("struct A @State $a") }\n')

    def test_brackets_in_strings_and_comments(self):
        for inside in ('Text("}")', 'Text("\\(["}": 1]["}"]!) }")', 'Text(#"\\" }"#)', '// }\n', '/* } /* } */ } */', 'Text("""\n } " }\n""")', 'Text(#"""\n """ }\n"""#)', 'Text("\\\\")'):
            with self.subTest(inside):
                self.assertEqual(self.without(HOLDER.replace('return', inside + '\n return') + 'x').strip('\n'), 'x')

    def test_a_text_that_nobody_can_follow_stays(self):
        for text in (HOLDER[:-2], HOLDER + 'let a = "open\n', HOLDER + '/* open', HOLDER + '#Preview\n'):
            with self.subTest(text):
                self.assertIsNone(self.without(text))

    def overlay(self):
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            made = self.module.overlay([str(self.dir / 'src')], self.dir / 'work')
        self.said_there = said.getvalue()
        return made and {one['name']: one['external-contents'] for one in json.loads(made.read_text())['roots']}

    def test_the_overlay(self):
        self.file('src/plain.swift', 'let a = 1\n')
        self.assertIsNone(self.overlay())
        source, other = self.file('src/a/Page.swift', HOLDER + 'let a = 1\n'), self.file('src/b.swift', HOLDER)
        self.file('src/node_modules/c.swift', HOLDER)
        made = self.overlay()
        self.assertEqual(sorted(made), [str(source), str(other)])
        self.assertEqual(Path(made[str(source)]).read_text(), '\n' * 7 + 'let a = 1\n')
        self.assertEqual(source.read_text(), HOLDER + 'let a = 1\n')                 # the project's own stays
        self.assertIn('a #Preview in %s is left out' % source, self.said_there)
        kept = os.stat(made[str(source)]).st_mtime_ns
        self.assertEqual(self.overlay(), made)
        self.assertEqual((self.said_there, os.stat(made[str(source)]).st_mtime_ns), ('', kept))      # nothing is made twice
        source.write_text(HOLDER + 'let a = 22\n')                                   # an edit is in the next build
        self.assertEqual(Path(self.overlay()[str(source)]).read_text(), '\n' * 7 + 'let a = 22\n')
        source.write_text('let a = 3\n')
        self.assertEqual(list(self.overlay()), [str(other)])
        other.unlink()
        self.assertIsNone(self.overlay())
        self.assertEqual(sorted(one.name for one in (self.dir / 'work').glob('*.swift')), [])

    def test_a_build_that_was_stopped(self):
        """What it left half written never stops the next one"""
        source = self.file('src/a.swift', HOLDER + 'let a = 1\n')
        [copy] = self.overlay().values()
        whole = {name: (self.dir / 'work' / name).read_text() for name in ('known.json', 'overlay.yaml')}
        for text in ('', '{"a": [1', '[1]', '7', '{"a": 1}', '{"a": [1, 2]}', '{"a": [1, 2, 3]}', '{"a": [1, 2, "../x"]}', '\udcff'):
            with self.subTest(text):
                (self.dir / 'work/known.json').write_bytes(text.encode('utf-8', 'surrogateescape'))
                (self.dir / 'work/overlay.yaml').write_text(whole['overlay.yaml'][:40])
                Path(copy).write_text('half')
                self.file('work/7.swift', 'half')
                self.assertEqual(self.overlay(), {str(source): copy})
                self.assertEqual(Path(copy).read_text(), '\n' * 7 + 'let a = 1\n')
                self.assertEqual({one.name: one.read_text() for one in (self.dir / 'work').iterdir() if one != Path(copy)}, whole)
        before = self.overlay()
        self.file('src/b.swift', HOLDER)
        with unittest.mock.patch.object(self.module.os, 'replace', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.overlay()
        self.assertEqual((self.dir / 'work/known.json').read_text(), whole['known.json'], 'the old list stays until the new one is whole')
        self.assertEqual(self.overlay()[str(source)], before[str(source)])

    def test_a_live_edit_does_not_read_the_copy(self):
        tools = load('swb/live/tools.py')
        made = tools.module(['-module-name', 'App', '-vfsoverlay', '/work/overlay.yaml', '-O', '/src/a.swift'], None)
        self.assertEqual(made['args'], ['-module-name', 'App', '-O', '/src/a.swift'])


if __name__ == '__main__':
    unittest.main()
