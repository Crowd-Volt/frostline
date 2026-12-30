"""The engine of the live edits: what is refused, what is kept, and what counts."""
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from live_support import Pretend, engine, flb, tools

door, module = flb.ours('live.door'), flb.ours('live.module')


class TheBuild(Pretend):
    def test_a_modules_arguments_without_what_only_a_whole_build_needs(self):
        spaced = self.project / 'with space.swift'
        spaced.write_text('type Row')
        self.assertEqual(self.base(self.line('App', self.a, spaced)), dict(modules=1, live=1, unknown=[]))
        m = self.engine.modules['App']
        self.assertEqual(m.args, ['-module-name', 'App', '-Onone', '-Xfrontend', '-enable-implicit-dynamic', '-target', 'arm64-apple-ios17.0-simulator', '-sdk', '/sdk'])
        self.assertEqual((m.cwd, m.objects, m.files, m.sdk, m.minimum, m.types), (str(self.folder), '/o/App', [str(self.a), str(spaced)], '/sdk', '17.0', 'Row'))

    def test_a_module_that_this_build_did_not_compile_is_still_known(self):
        self.base(self.line('App', self.a), self.line('Kit', self.b))
        self.engine = self.new()
        self.assertEqual(self.base(self.line('App', self.a))['modules'], 2)
        self.b.unlink()
        self.engine = self.new()
        self.assertEqual(self.base()['modules'], 1, 'its target is gone')

    def test_a_file_that_has_the_text_that_it_had(self):
        self.base(self.line('App', self.a, self.b))
        m, text = self.engine.modules['App'], self.a.read_text()
        self.assertEqual(self.engine.holds([str(self.a), str(self.b), '/no/such.swift']), [str(self.a), str(self.b)])
        self.a.write_text(text + '// more')
        self.assertEqual(self.engine.holds([str(self.a)]), [])
        m.read(str(self.a))
        self.assertEqual(self.engine.holds([str(self.a)]), [str(self.a)], 'the last edit had it')
        self.a.write_text(text)
        self.assertEqual(self.engine.holds([str(self.a)]), [], 'back to the text of the build is an edit')
        m.unknown = {str(self.b)}
        self.assertEqual(self.engine.holds([str(self.b)]), [], 'nobody knows which text the app has')
        self.b.unlink()
        m.unknown = set()
        self.assertEqual(self.engine.holds([str(self.b)]), [])

    def test_a_log_whose_target_is_gone(self):
        self.base(self.line('App', self.a), self.line('Kit', self.b))
        (self.root / 'Kit.SwiftFileList').unlink()
        self.engine = self.new()
        self.assertEqual(list(self.engine.note(self.root / 'live.log')), ['SwiftDriver App normal'])

    def test_no_log_is_missed(self):
        log, old = self.root / 'live.log', self.root / 'dd/A.o'
        old.parent.mkdir()
        old.write_text('')
        log.write_text(self.line('App', self.a))
        self.engine.begins(log, self.root / 'dd')
        self.assertFalse(old.exists(), 'an earlier log is gone, so its modules are compiled again')
        old.parent.mkdir()
        old.write_text('')
        log.write_text(self.line('Kit', self.b))
        self.new().begins(log, self.root / 'dd')
        self.assertTrue(old.exists())
        self.assertEqual(self.base(self.line('App', self.a))['modules'], 2, 'the build of Kit had failed, or its app was never started')

    def test_only_the_projects_own_modules(self):
        other = self.root / 'other.swift'
        other.write_text('')
        fetched = self.project / '.build/x.swift'
        fetched.parent.mkdir()
        fetched.write_text('')
        self.assertEqual(self.base(self.line('Other', other), self.line('Fetched', fetched), self.line('App', self.a))['modules'], 1)

    def test_a_module_whose_functions_stand_in_their_callers_too(self):
        """An optimised build copies a small function to where it is called. The patch would replace the function, and the copies stay the old code."""
        for more in ('-O', '-Osize'):
            self.assertEqual(self.base(self.line('App', self.a, more=more))['live'], 0)
            self.a.write_text('one ' + more)
            self.assertIn('was not built for live edits', self.engine.edit([self.a])['reason'])

    def test_what_the_build_wrote_is_nobodys_edit(self):
        """The accessors of an asset catalog are Swift of the build's own, in its own folder. A build writes them again, and that was a save."""
        made = self.project / 'cache/dd/Build/Intermediates.noindex/App.build/DerivedSources/Symbols.swift'
        made.parent.mkdir(parents=True)
        made.write_text('made')
        objects = made.parent.parent / 'Objects-normal/arm64'
        self.base(self.line('App', self.a, made).replace('/o/App/map.json', str(objects / 'App-OutputFileMap.json')))
        self.assertEqual(self.engine.modules['App'].objects, str(objects))
        self.assertEqual([f for f in self.engine.files() if f.endswith('.swift')], [str(self.a)])

    def test_the_apps_own_copy_of_a_package_and_not_the_extensions(self):
        for order in (0, 1):
            lines = [self.line('Kit', self.a, more='-application-extension', rule='x'), self.line('Kit', self.a, rule='y')]
            self.base(*lines[:: -1 if order else 1])
            self.assertNotIn('-application-extension', self.engine.modules['Kit'].args)

    def test_a_file_that_the_widget_compiles_too_is_the_apps(self):
        self.base(self.line('Widget', self.a, more='-application-extension'), self.line('App', self.a))
        self.assertEqual(list(self.engine.modules), ['App', 'Widget'])
        self.a.write_text('three')
        self.assertEqual(self.engine.edit([self.a])['verdict'], 'patch')
        self.assertIsNotNone(self.engine.modules['App'].command)
        self.assertIsNone(self.engine.modules['Widget'].command)
        m = self.engine.modules['Widget']
        m.compile('x', 'FLBPatchW')
        self.assertNotIn('-application-extension', m.command, 'the patch runs in the app')

    def test_a_patch_is_compiled_against_the_app_that_runs(self):
        """The next real build writes other modules in their place while this app goes on."""
        made = self.root / 'o/App/App.swiftmodule'
        made.parent.mkdir(parents=True)
        made.write_text('of the app that runs')
        self.base(self.line('App', self.a, self.b).replace('/o/App/', str(made.parent) + '/'))
        made.write_text('of the next one')
        self.a.write_text('three')
        self.assertEqual(self.engine.edit([self.a])['verdict'], 'patch')
        command = self.engine.modules['App'].command
        folders = [command[i + 1] for i, w in enumerate(command) if w == '-I']
        self.assertEqual(next((Path(f) / made.name).read_text() for f in folders if (Path(f) / made.name).exists()), 'of the app that runs')

    def test_a_type_with_its_modules_name_hides_it(self):
        self.a.write_text('type App\ntype Row')
        self.begin()
        self.assertEqual(self.engine.modules['App'].types, '')

    def test_a_type_of_a_library_with_the_modules_name_hides_it_too(self):
        """The app Tally with a Kotlin class Tally: every edit was refused, because `Tally.TallyView` meant something inside of the class."""
        for name, verdict, types in (('App', 'patch', ''), ('Apple', 'refused', 'Row')):
            with self.subTest(name):
                self.a.write_text('type Row')
                self.begin()
                self.a.write_text('type Row\nhidden_by_%s ' % name)
                self.assertEqual(self.engine.edit([self.a])['verdict'], verdict)
                self.assertEqual(self.engine.modules['App'].types, types)


class OurOwnTools(Pretend):
    def test_each_is_made_once_and_for_each_kit_and_sdk(self):
        (self.kit / 'VERSION').write_text('one')
        sdk, link = self.root / 'sdk', self.root / 'link'
        sdk.mkdir()
        link.symlink_to(sdk)
        made = []
        made_by = tools.Tools(self.kit, self.root / 'cache')

        def make(to):
            made.append(to)
            to.write_text('x')

        a = made_by.made('t', [__file__, sdk], make)
        self.assertEqual((made_by.made('t', [__file__, link], make), len(made)), (a, 1))
        self.assertNotEqual(made_by.made('t', [__file__, self.root], make), a)
        (self.kit / 'VERSION').write_text('two')
        self.assertNotEqual(made_by.made('t', [__file__, sdk], make), a, 'another kit')

    def test_what_fails_ahead_is_told_when_it_is_needed(self):
        nowhere = tools.Tools(self.root / 'nowhere', self.root / 'cache')
        nowhere.ahead('/sdk')
        with self.assertRaises(OSError):
            nowhere.livediff()


class Edits(Pretend):
    def edit(self, text, file=None):
        (file or self.a).write_text(text)
        return self.engine.edit([file or self.a])

    def test_one_patch_with_everything_in_it(self):
        self.begin()
        r = self.edit('three')
        self.assertEqual((r['verdict'], r['changed']), ('patch', ['M.f']))
        image = Path(r['image']).read_text()
        self.assertIn('FLBPatch1_0:three marked', image)
        self.assertIn('FLBRedraw1:', image)
        self.assertEqual([p['id'] for p in r['parts']], [0, 1])
        self.assertEqual([p['id'] for p in self.edit('four')['parts']], [2, 3], 'a number is given once')

    def test_each_app_counts_its_marks_from_the_beginning(self):
        self.begin()
        self.a.write_text('three')
        first = [part['id'] for part in self.engine.edit([self.a])['parts']]
        self.a.write_text('four')
        self.assertGreater(min(part['id'] for part in self.engine.edit([self.a])['parts']), max(first), 'one app never gets a number twice')
        self.begin()
        self.a.write_text('five')
        self.assertEqual([part['id'] for part in self.engine.edit([self.a])['parts']], first)

    def test_marks_that_do_not_compile_are_left_out_and_nothing_is_known_then(self):
        self.begin()
        r = self.edit('shy')
        self.assertEqual(r['verdict'], 'patch')
        self.assertNotIn('shy marked', Path(r['image']).read_text())
        self.assertEqual([p['id'] for p in r['parts']], [-1, -1])

    def test_the_persons_own_mistake_is_told_with_its_real_place(self):
        self.begin()
        self.assertEqual(self.edit('bad'), dict(verdict='error', errors=[dict(file='/p/A.swift', line=3, column=5, message='no such thing')]))

    def test_half_a_file_is_a_mistake_and_not_only_what_no_edit_can_show(self):
        """The comparer reads a file with a bracket too few as another program and leaves it to the build, which says so many seconds later."""
        self.begin()
        self.a.write_text('one cannot half')
        r = self.engine.edit([self.a])
        self.assertEqual((r['verdict'], r['errors']), ('error', [dict(file=str(self.a), line=4, column=9, message="expected ')' in expression list")]))
        self.a.write_text('one cannot')
        self.assertEqual(self.engine.edit([self.a]), dict(verdict='refused', reason='it cannot'))
        self.a.write_text('one cannot')
        self.b.write_text('half')
        r = self.engine.edit([self.a, self.b])
        self.assertEqual((r['verdict'], [e['file'] for e in r['errors']]), ('error', [str(self.b)]), 'the other file of the same save')

    def test_no_file_of_ours_is_the_place_of_a_mistake(self):
        """For a misspelt colour flb named one of its patch files, line 15, as the place. Whoever reads that cannot open it, and the file is gone after the next
        save."""
        self.begin()
        r = self.edit('ours')
        self.assertEqual((r['verdict'], r.get('errors'), self.engine.pending), ('refused', None, []))
        self.assertIn('need not be a mistake in what you wrote (no such type)', r['reason'])
        self.assertNotIn(str(self.root), r['reason'])
        with mock.patch.object(module.Module, 'compile', lambda *a, **k: dict(errors=[dict(message='a crash')])):
            self.assertEqual(self.edit('three')['verdict'], 'refused', 'without a place nobody knows whose mistake it is')
        found = [dict(file=str(self.root / 'state/patches/FLBPatch3_0p.swift'), line=1, column=1, message='x'), dict(file=str(self.a), line=1, column=1, message='y')]
        with mock.patch.object(module.Module, 'compile', lambda *a, **k: dict(errors=found)):
            self.assertEqual([e for e in self.edit('four')['errors'] if e != found[1]], [])

    def test_where_the_compiler_cannot_say_what_is_wrong(self):
        """It names the line where the body begins, and asks for a bug report. The new lines are what helps."""
        lines = ['one', 'body', 'title', 'colour', 'end', 'more']
        self.a.write_text('\n'.join(lines))
        self.begin()
        vague = 'failed to produce diagnostic for expression; please submit a bug report'

        def wrong(*now, line=2):
            self.a.write_text('\n'.join(now))
            with mock.patch.object(module.Module, 'compile', lambda *a, **k: dict(errors=[dict(file=str(self.a), line=line, column=23, message=vague)])):
                return self.engine.edit([self.a])['errors'][0]

        e = wrong('one', 'body', 'title', '   .back(oragne)', 'end', 'more')
        self.assertEqual((e['file'], e['line'], e['column']), (str(self.a), 4, 4))
        self.assertIn('begins on line 2 (its words: failed to produce', e['message'])
        self.assertTrue(e['message'].endswith('New since it last compiled: line 4: .back(oragne)'), e)
        e = wrong('ONE', 'body', 'new', 'title', 'red', 'blue', 'end', 'more')
        self.assertEqual(e['line'], 3, 'line 1 lies before that code')
        self.assertIn('line 3: new; lines 5 to 6', e['message'])
        self.a.write_text('\n'.join(['one', 'body', 'title', 'good', 'end', 'more']))
        self.engine.show([self.a], mock.Mock(load=lambda *a, **k: dict(load_ms=1)))
        self.assertTrue(
            wrong('one', 'body', 'title', 'good', 'end', 'worse')['message'].endswith('compiled: line 6: worse'),
            'what went into the app since the build is not new any more',
        )
        self.assertEqual(wrong('one', 'body', 'title', 'good', 'end')['line'], 2, 'the last line went: there is none in its place')
        self.assertIn('; 1 more places', wrong(*('%s\nx%d' % (l, i) for i, l in enumerate(['one', 'body', 'title', 'good', 'end', 'more'])), line=1)['message'])

    def test_a_page_that_cannot_be_drawn_anew_is_not_called_a_mistake(self):
        """The stand-in is other code than the person's: that it does not compile says nothing about what they wrote."""
        self.begin()
        self.assertEqual(self.edit('page')['inside'], ['Page'], 'whoever looks at it hears that the views in it are new ones')
        r = self.edit('bad page')
        self.assertEqual((r['verdict'], r.get('errors')), ('refused', None))
        self.assertIn('Page cannot be drawn anew in the running app (no such thing)', r['reason'])
        self.assertEqual(self.engine.pending, [])

    def test_a_member_is_reached_by_a_dot_or_where_its_type_is_named(self):
        self.begin()
        m = self.engine.modules['App']
        f = str(self.b)
        m.now[f] = 'nothing', {'nothing'}
        for text, found in (
            ('let size = 1; f(size)', False),
            ('row.size', True),
            ('row?.size', True),
            ('rows[0] .size', True),
            ('f().size', True),
            ('\\.size', True),
            ('self.size', False),
            ('x.self.size', True),
            ('Page(size: 1)', True),
            ('Page<Int>(a: f(1), size: 1)', True),
            ('let page: Page = .init(size: 1)', True),
            ('row(.init(a: 1), size)', False),
            ('Page(a: 1); f(size)', False),
            ('extension Page { var a: Int { size } }', True),
            ('extension App.Page { var a: Int { size } }', True),
            ('extension Pages { var a: Int { size } }', False),
            ('sizes.resize', False),
        ):
            with self.subTest(text):
                m.base[f] = text
                m.words[f] = set(engine.re.findall(r'\w+', text))
                self.assertEqual((m.names(f, 'Page.size'), m.names(f, 'Page.size', now=True)), (found, False))
        m.base[f], m.words[f] = '', set()
        self.b.write_text('row.size')
        m.read(f)
        self.assertEqual((m.names(f, 'Page.size'), m.names(f, 'Page.size', now=True)), (False, True), 'as it is now')
        self.b.write_text('size')
        m.read(f)
        self.assertTrue(m.names(f, 'size', now=True), 'a name of the file scope is meant by the word alone')

    def test_what_is_refused_says_why(self):
        self.begin()
        new = self.project / 'New.swift'
        new.write_text('')
        for files, why in (([new], 'New.swift is new'), ([self.a, new], 'New.swift is new')):
            self.assertRegex(self.engine.edit(files)['reason'], why)
        self.assertEqual(self.edit('cannot'), dict(verdict='refused', reason='it cannot'))
        self.assertRegex(self.edit('nolink')['reason'], 'does not link')
        self.assertEqual(self.engine.pending, [])
        self.a.unlink()
        self.assertRegex(self.engine.edit([self.a])['reason'], 'A.swift is gone')
        self.folder.rmdir()
        self.begin()
        self.assertRegex(self.edit('x', self.b)['reason'], 'the patch cannot be made: .*work dir', 'flb builds then, and does not end')
        self.base(self.line('App', self.b).replace('-Xfrontend -enable-implicit-dynamic', ''))
        self.assertRegex(self.edit('x', self.b)['reason'], 'App was not built for live edits')

    def test_a_file_of_the_apps_tests_stops_nothing(self):
        # a view and its test in one save
        self.begin()
        test = self.project / 'NewTests.swift'
        for head in ('import XCTest\n', 'import SwiftUI\n@testable import App\n@_spi(A) import Testing\n'):
            test.write_text(head + 'let x = 1')
            self.assertEqual(self.engine.edit([test]), dict(verdict='same'))
            self.a.write_text('new')
            self.assertEqual(self.engine.edit([test, self.a])['verdict'], 'patch')
        test.write_text('#if os(macOS)\nimport XCTest\n#endif\n')
        self.assertRegex(self.engine.edit([test])['reason'], 'NewTests.swift is new', 'it is a file of the app, for all that it says')
        test.write_text('// import XCTest\n')
        self.assertRegex(self.engine.edit([test, self.a])['reason'], 'NewTests.swift is new')
        test.unlink()
        self.assertRegex(self.engine.edit([test])['reason'], 'NewTests.swift is new')

    def test_a_name_that_came_and_that_another_file_has(self):
        self.b.write_text('helper')
        self.begin()
        self.assertRegex(self.edit('new_helper')['reason'], 'helper is new, and B.swift names it', 'the app has B with what the word meant before')
        self.b.write_text('two')
        self.assertRegex(
            self.engine.edit([self.a, self.b])['reason'],
            'helper is new, and B.swift names it',
            'also when it does so no more: its unchanged lines are not compiled again',
        )

    def test_what_belongs_together_is_one_module(self):
        """A new view in one file and its first use in another, in one save. The compiler sees each file alone, and said that there is no such
        name."""
        c = self.project / 'C.swift'
        c.write_text('three')
        self.base(self.line('App', self.a, self.b, c))
        self.a.write_text('new_helper')
        self.b.write_text('uses helper')
        c.write_text('alone')
        for order in ((self.a, self.b, c), (c, self.b, self.a)):
            self.assertEqual(sorted(self.patch(*order)), [['alone'], ['new_helper', 'uses helper']])
        self.engine.took(True)
        self.assertEqual(self.patch(self.a)[0], ['new_helper', 'uses helper'], 'there is one helper in the app, and who uses it goes along with a later save too')
        self.b.write_text('uses helper more')
        self.assertEqual(self.patch(self.b)[0], ['new_helper', 'uses helper more'])
        self.engine.took(True)
        self.b.write_text('on its own')
        self.assertEqual(self.patch(self.b), [['on its own']])

    def test_what_went_may_be_named_by_nobody_now(self):
        self.a.write_text('one new_helper')
        self.b.write_text('helper')
        self.begin()
        self.a.write_text('one')
        self.assertRegex(self.engine.edit([self.a])['reason'], 'helper is gone, and B.swift names it')
        self.b.write_text('two')
        self.assertEqual(self.patch(self.a, self.b), [['one'], ['two']], 'both sides of a new name, in one save')
        self.engine.took(True)
        self.b.write_text('helper again')
        self.assertRegex(
            self.engine.edit([self.b])['reason'],
            'helper is gone, and B.swift names it',
            'the module of the app still has it, so the patch would compile and the build would not',
        )

    def test_what_changed_of_a_page_is_named_by_nobody_then_or_now(self):
        self.b.write_text('two size')
        self.begin()
        self.assertRegex(self.edit('own_size')['reason'], 'size changed, and B.swift names it')
        self.a.write_text('one')
        self.b.write_text('two')
        self.begin()
        self.a.write_text('own_size')
        self.assertEqual(self.patch(self.a), [['own_size']])
        self.engine.took(True)
        self.b.write_text('two size')
        self.assertRegex(self.engine.edit([self.b])['reason'], 'size changed, and B.swift names it')

    def test_another_module_has_only_what_is_public(self):
        def begin():
            self.a.write_text('one')
            self.b.write_text('two')
            self.base(self.line('App', self.a), self.line('Kit', self.b))

        begin()
        self.b.write_text('helper')
        self.a.write_text('new_helper')
        self.assertEqual(self.patch(self.a, self.b), [['new_helper'], ['helper']], 'the same word, and it cannot mean it')
        begin()
        self.b.write_text('helper')
        self.a.write_text('pub_helper')
        self.assertEqual(self.patch(self.a, self.b), [['pub_helper'], ['import FLBPatch2_0\nhelper']])
        self.engine.took(True)
        self.a.write_text('pub_helper shy')
        self.assertEqual(
            self.patch(self.a), [['pub_helper shy'], ['import FLBPatch3_0p\nhelper']], 'who uses it goes along, and has the one without marks where they do not compile'
        )
        self.b.write_text('helper bad')
        r = self.engine.edit([self.b])
        self.assertEqual(r['verdict'], 'refused')
        self.assertIn('what is new in one module and used in another does not go into the running app (no such thing)', r['reason'])

    def test_only_what_the_app_loaded_counts_as_replaced(self):
        self.begin()
        self.edit('three')
        self.engine.took(False)
        self.assertIn('touched: ', Path(self.edit('four')['image']).read_text())
        self.engine.took(True)
        self.assertIn('touched:M.f ', Path(self.edit('five')['image']).read_text())
        self.assertEqual(self.edit('one')['verdict'], 'same')
        self.engine.took(True)
        self.begin()
        self.assertIn('touched: ', Path(self.edit('six')['image']).read_text(), 'a new app has nothing of it')

    def test_what_was_saved_while_the_app_was_being_built(self):
        """The compiler may have read it before the save or after it."""
        log, other = self.root / 'live.log', self.root / 'A.swift.bak'
        log.write_text(self.line('App', self.a, self.b))
        other.write_text('before')
        os.utime(other, (100, 100))
        time.sleep(0.02)
        began = time.time()
        time.sleep(0.02)
        self.assertEqual(self.engine.base(log, self.project, began)['unknown'], [])
        self.a.write_text('one')
        self.assertEqual(self.engine.base(log, self.project, began), dict(modules=1, live=1, unknown=[str(self.a)]))
        os.replace(other, self.a)
        self.assertLess(self.a.stat().st_mtime, began)
        self.assertEqual(self.engine.base(log, self.project, began)['unknown'], [str(self.a)], 'moved here with the time it had')
        self.assertEqual(self.edit('three'), dict(verdict='refused', reason='A.swift was saved while the app was being built'))
        self.assertEqual(self.edit('three', self.b)['verdict'], 'patch')

    def test_all_files_or_none(self):
        self.begin()
        self.a.write_text('three')
        self.b.write_text('cannot')
        self.assertEqual(self.engine.edit([self.a, self.b])['verdict'], 'refused')
        self.assertEqual(self.engine.pending, [])
        self.b.write_text('four')
        r = self.engine.edit([self.a, self.b])
        self.assertEqual(r['changed'], ['M.f', 'M.f'])
        self.assertEqual(len({p['id'] for p in r['parts']}), 4)


class InTheApp(Pretend):
    def test_a_block_that_uses_new_code_is_the_same_only_while_that_code_is(self):
        """`.onAppear { load() }` ran, then the new function `load` was edited: the picture does not have that until the page appears again, and nothing said
        so."""

        def block(new, words=('load', 'page')):
            part = dict(block='b', words=list(words))
            engine._renew([part], new)
            self.assertNotIn('words', part)
            return part['block']

        load, near = dict(name='load', hash='1', words=['near']), dict(name='near', hash='2', words=['load', 'Text'])
        other = dict(name='other', hash='3', words=[])
        self.assertEqual(block([other]), 'b')
        self.assertEqual(block([load, other]), block([load, dict(other, hash='4')]), 'code that it does not use')
        self.assertNotEqual(block([load, near]), block([dict(load, hash='5'), near]))
        self.assertNotEqual(block([load, near]), block([load, dict(near, hash='5')]), 'what it uses uses more')
        self.begin()
        self.assertEqual([p['text'] for p in self.show('new_a uses:a', ran=[0, 1])['waiting']], [])
        self.assertEqual([p['text'] for p in self.show('new_a uses:a more', ran=[])['waiting']], ['uses:a'])

    def test_the_picture_is_right_when_only_a_button_does_something_new(self):
        words = ''.join(one.read_text() for one in sorted((Path(engine.__file__).parent / 'livediff').glob('*.swift')))
        for when in engine.ACTS:
            self.assertIn('"%s"' % when, words, 'the words of livediff')
        self.assertEqual([engine.right(list(map(dict, w))) for w in ([], [dict(acts=True)], [dict(acts=True), dict(acts=False)])], ['shown', 'shown', 'waiting'])

    """What show() makes of the app's answer. The rule: a picture is called shown only when it is."""

    def show(self, text='three', save=0, **said):
        class App:
            def load(_, image, marks):
                self.asked = marks
                if 'gone' in said:
                    raise door.Gone(said['gone'])
                return said

        self.a.write_text(text)
        return self.engine.show([self.a], App(), save)

    def touched(self):
        return bool(self.engine.modules['App'].touched)

    def test_shown_with_what_is_not_in_the_picture(self):
        self.begin()
        r = self.show(load_ms=1, draw_ms=2, frame_ms=3, ran=[1])
        self.assertEqual(
            (r['verdict'], r['waiting'], self.asked, r['load_ms']),
            ('waiting', [dict(id=0, part='M.f', file='A.swift', line=0, text='three', when='M.f is called', acts=False)], [0, 1], 1),
        )
        self.assertTrue(self.touched())
        self.assertEqual(self.show('four', load_ms=1, ran=[2, 3])['verdict'], 'shown')
        r = self.show('shy', load_ms=1)
        self.assertEqual((r['verdict'], len(r['waiting'])), ('waiting', 2), 'where nobody can tell, it is not called shown')

    def test_the_last_patch_of_a_file_counts_and_what_ran_before_has_run(self):
        self.begin()
        self.assertEqual([p['text'] for p in self.show('a b', ran=[0])['waiting']], ['b'])
        r = self.show('a c', ran=[1])
        self.assertEqual((self.asked, [p['text'] for p in r['waiting']]), ([0, 1, 2, 3], ['c']), 'a ran in the patch before')
        self.a, a = self.b, self.a
        r = self.show('d e', ran=[4])
        self.a = a
        self.assertEqual([p['text'] for p in r['waiting']], ['c', 'e'], 'the other file still waits')
        heard = []
        self.engine.changed = heard.append
        self.engine.heard([3])
        self.engine.heard([3, 99])
        self.assertEqual([[p['text'] for p in new] for new in heard], [['e']], 'said once')
        self.assertEqual([p['text'] for p in self.engine.waiting()], ['e'])
        self.engine.heard([5])
        self.assertEqual(heard[1:], [[]])
        self.a.write_text('one')
        self.b.write_text('two')
        self.begin()
        self.assertEqual(self.engine.waiting(), [], 'a new app waits for nothing')

    def test_what_waits_has_the_number_of_the_save_it_came_with(self):
        def ids(r):
            return [(p['text'], p['id']) for p in r['waiting']]

        self.begin()
        self.assertEqual(ids(self.show('a b', save=7, ran=[])), [('a', 7), ('b', 7)])
        self.assertEqual(ids(self.show('a c', save=8, ran=[])), [('a', 7), ('c', 8)], 'a is as it was')
        self.assertEqual(ids(self.show('d c', save=9, ran=[])), [('d', 9), ('c', 8)])

    def test_the_app_may_say_it_before_it_answers(self):
        self.begin()
        self.engine.heard([0, 1])
        self.assertEqual(self.show(ran=[])['verdict'], 'shown')

    def test_a_block_that_ran_just_before_the_next_patch_came(self):
        self.begin()
        self.show('a b', ran=[])
        self.assertEqual([p['text'] for p in self.show('a c', ran=[0])['waiting']], ['c'])

    def test_a_patch_the_app_did_not_load(self):
        self.begin()
        r = self.show(error='symbol not found')
        self.assertEqual((r['verdict'], self.touched()), ('refused', False))
        self.assertIn('symbol not found', r['reason'])

    def test_loaded_and_not_drawn_is_not_shown_and_still_counts(self):
        self.begin()
        r = self.show(load_ms=1, redraw='no graph')
        self.assertEqual((r['verdict'], self.touched()), ('refused', True))
        self.assertIn('no graph', r['reason'])

    def test_when_nobody_knows_what_the_app_runs(self):
        for said in (dict(gone='the app does not answer'), dict(error='not in 20 s', late=True), dict(load_ms=1, error='NSException')):
            self.a.write_text('one')
            self.begin()
            self.assertEqual(self.show(**said)['verdict'], 'lost', said)

    def test_no_patch_no_question(self):
        self.begin()
        self.asked = None
        for text, verdict in (('cannot', 'refused'), ('bad', 'error'), ('one', 'same')):
            self.assertEqual(self.show(text)['verdict'], verdict)
        self.assertIsNone(self.asked)


class BeforeTheFirst(Pretend):
    def setUp(self):
        super().setUp()
        hands = mock.patch.object(engine.Engine, 'HANDS', 1)
        hands.start()
        self.addCleanup(hands.stop)

    def test_several_at_a_time(self):
        engine.Engine.HANDS = 3
        many = [self.project / ('M%d.swift' % i) for i in range(6)]
        said = []
        for f in many:
            f.write_text('')
        self.base(*[self.line('M%d' % i, f) for i, f in enumerate(many)])
        self.engine.warm(said.append)
        self.assertEqual(sorted(s['warmed'] for s in said), ['M%d' % i for i in range(6)])
        self.engine.warm(said.append)
        self.assertEqual(len(said), 6, 'each of them is noted')

    def test_each_module_once(self):
        self.base(self.line('App', self.a, self.b), self.line('Kit', self.b))
        said = []
        self.engine.warm(said.append)
        self.assertEqual([s['warmed'] for s in said], ['App', 'Kit'])
        self.engine = self.new()
        self.base()
        self.engine.warm(said.append)
        self.assertEqual(len(said), 2, 'the compiler keeps it')
        self.base(self.line('Kit', self.b, more='-DNEW'))
        self.engine.warm(said.append)
        self.assertEqual([s['warmed'] for s in said[2:]], ['Kit'], 'with other arguments it is another one')

    def test_a_cache_that_was_emptied_is_filled_again(self):
        """The note outlived the compiler's cache, so nothing was got ready, and the first edit took 9 s."""
        cache = self.root / 'ModuleCache'
        line = self.line('App', self.a, more='-module-cache-path %s' % cache)
        said = []
        for want in (1, 1):
            self.base(line)
            cache.mkdir(exist_ok=True)
            self.engine.warm(said.append)
            self.assertEqual(len(said), want)
        shutil.rmtree(cache)
        self.engine = self.new()
        self.base(line)
        cache.mkdir()
        self.engine.warm(said.append)
        self.assertEqual(len(said), 2)

    def test_the_module_somebody_wrote_in_comes_first(self):
        now = os.stat(self.a).st_mtime
        os.utime(self.a, (now - 9999, now - 9999))
        os.utime(self.b, (now, now))
        said = []
        self.base(self.line('App', self.a, self.a, self.a), self.line('Kit', self.b))
        self.engine.warm(said.append)
        self.assertEqual([s['warmed'] for s in said], ['Kit', 'App'])

    def test_a_new_build_ends_it(self):
        self.base(self.line('App', self.a, self.b), self.line('Kit', self.b))
        said = []

        def say(what):
            said.append(what)
            self.engine.warming = None

        self.engine.warm(say)
        self.assertEqual(len(said), 1)


class Ahead(unittest.TestCase):
    def test_what_is_there_is_given_while_another_thing_is_made(self):
        """The first start of an app needs the library, which is made in a second. The names of Apple's protocols take half a minute: the library was asked for
        and waited for them."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        kit = Path(folder.name) / 'kit'
        kit.mkdir()
        ours = tools.Tools(kit, Path(folder.name) / 'cache')
        go, began, made = threading.Event(), threading.Event(), []

        def slow(to):
            began.set()
            go.wait(20)
            to.write_text('names')
            made.append(1)

        many = [threading.Thread(target=ours.made, args=('requirements', [], slow)) for _ in range(3)]
        for one in many:
            one.start()
        self.assertTrue(began.wait(5))
        got = []
        other = threading.Thread(target=lambda: got.append(ours.made('FLBLive.dylib', [], lambda to: to.write_text('library'))))
        other.start()
        other.join(5)
        self.assertEqual([p.read_text() for p in got], ['library'], 'it waited for the other thing')
        go.set()
        for one in many:
            one.join(5)
        self.assertEqual(made, [1], 'the same thing was made more than once')


if __name__ == '__main__':
    unittest.main()
