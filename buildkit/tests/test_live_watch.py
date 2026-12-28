"""Which files flb dev watches, and what of their changes is a person's save. A file that nobody watches is the oldest way to old code that looks new."""
import contextlib
import io
import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

from support import Case, load

flb = load('flb')
watch = flb.ours('live.watch')


class Places(Case):
    def project(self, **more):
        group = dict(type='group', children=[dict(type='file', path='App/A.swift'), dict(type='group', path='../Shared', children=[dict(type='file', path='B.swift'), dict(type='file', path='Icons.xcassets')]),
                                             dict(type='file', path='/abs/C.swift', sourceTree='<absolute>'), dict(type='file', path='UIKit.framework', sourceTree='SDKROOT'),
                                             dict(type='group', path='Deep', children=[dict(type='file', path='build/D.swift', sourceTree='SOURCE_ROOT')])])
        return dict(type='project', contents=dict(dict(path=str(self.dir / 'p/A.xcodeproj'), projectDirectory=str(self.dir / 'p'), groupTree=group), **more))

    def description(self, *objects):
        return self.file('project.pif.json', json.dumps(objects))

    def test_every_file_that_the_project_names_wherever_it_lies(self):
        settings = [dict(buildSettings=dict(INFOPLIST_FILE='$(SRCROOT)/../Shared/Info.plist', CODE_SIGN_ENTITLEMENTS='$(ANYTHING)/x', SDKROOT='iphoneos'))]
        packages, places = watch.named(self.description(dict(type='workspace', contents={}), self.project(targets=['T']), dict(type='target', signature='T', contents=dict(buildConfigurations=settings)),
                                                        dict(type='target', signature='other', contents=dict(buildConfigurations=[dict(buildSettings=dict(INFOPLIST_FILE='no'))])),
                                                        dict(type='project', contents=dict(path=str(self.dir / 'Kit/Package.swift'), projectIsPackage='true')),
                                                        dict(type='project', contents=dict(path=str(self.dir / 'work/umbrella/.build/checkouts/Far/Package.swift'), projectIsPackage='true'))))
        self.assertEqual(packages, {str(self.dir / 'Kit')}, 'a package that was fetched stays as it is')
        self.assertEqual({one.replace(str(self.dir), '') for one in places}, {'/p/A.xcodeproj', '/p/App/A.swift', '/Shared/B.swift', '/Shared/Icons.xcassets', '/abs/C.swift', '/p/build/D.swift', '/Shared/Info.plist'})

    def test_no_description_yet(self):
        self.assertEqual(watch.named(self.dir / 'none'), (set(), set()))

    def test_what_is_looked_at(self):
        for name in ('p/App/A.swift', 'p/build/D.swift', 'p/build/E.swift', 'p/.git/x', 'p/.env', 'p/.hidden', 'p/A.swift~', 'p/A.xcodeproj/project.pbxproj', 'p/A.xcodeproj/xcuserdata/me/x', 'Shared/B.swift',
                     'Shared/Icons.xcassets/i.png', 'Shared/other.txt', 'Kit/Package.swift', 'Kit/table.json', 'Kit/.build/x.o', 'cache/x'):
            self.file(name)
        watched = watch.Watched(self.dir / 'p', [self.dir / 'cache'])
        seen = lambda: {one.replace(str(self.dir) + '/', '') for one in watched.look()}
        own = {'p/App/A.swift', 'p/.env', 'p/A.xcodeproj/project.pbxproj'}
        self.assertEqual(seen(), own)
        self.assertTrue(watched.takes({str(self.dir / 'Kit')}, {str(self.dir / one) for one in ('p/A.xcodeproj', 'p/App/A.swift', 'p/build/D.swift', 'Shared/B.swift', 'Shared/Icons.xcassets', 'Shared/not-yet.swift', 'cache/x')}))
        self.assertEqual(seen(), own | {'p/build/D.swift', 'Shared/B.swift', 'Shared/Icons.xcassets/i.png', 'Kit/Package.swift', 'Kit/table.json'},
                         'a file in a folder that is left out counts when the project names it; what a manifest may read is in its package')
        self.assertFalse(watched.takes({str(self.dir / 'Kit')}, {str(self.dir / one) for one in ('p/A.xcodeproj', 'p/App/A.swift', 'p/build/D.swift', 'Shared/B.swift', 'Shared/Icons.xcassets', 'Shared/not-yet.swift', 'cache/x')}))
        self.file('Shared/not-yet.swift')
        self.assertIn('Shared/not-yet.swift', seen())
        self.assertIn(' and what the build takes from ../Kit, ../Shared/B.swift, ../Shared/Icons.xcassets, ../Shared/not-yet.swift and 1 more places', watched.words())

    def test_a_folder_around_the_project_is_looked_at_once(self):
        self.file('p/A.swift')
        self.file('B.swift')
        watched = watch.Watched(self.dir / 'p')
        watched.takes({str(self.dir), str(self.dir / 'p')}, ())
        self.assertEqual(watched.folders, {str(self.dir)})
        self.assertEqual(len(watched.look()), 2)

    def test_a_folder_with_too_many_files_is_said(self):
        self.file('p/A.swift')
        for number in range(4):
            self.file('big/%d' % number)
        watched = watch.Watched(self.dir / 'p')
        with mock.patch.object(watch, 'MOST', 3):
            watched.takes({str(self.dir / 'big')}, ())
        self.assertEqual(len(watched.look()), 1)
        self.assertIn(', but not ../big, which has more than', watched.words())

    def test_a_package_beside_a_package(self):
        self.file('w/workspace-state.json', json.dumps(dict(object=dict(dependencies=[dict(state=dict(name='fileSystem', path=str(self.dir / 'Kit'))), dict(state=dict(name='sourceControlCheckout'))]))))
        self.assertEqual((watch.beside(self.dir / 'w'), watch.beside(self.dir / 'none')), ({str(self.dir / 'Kit')}, set()))

    def test_the_words_of_flb_itself_are_no_edit(self):
        log = self.file('p/log.txt')
        with open(log, 'w') as out:
            done = subprocess.run([sys.executable, '-B', '-c', 'import sys; sys.path.insert(0, %r)\nfrom live import watch\nw = watch.Watched(%r)\nprint(len(w.look()), file=sys.stderr)' % (str(flb.SWB), str(log.parent))],
                                  stdout=out, stderr=subprocess.PIPE, text=True, check=True)
        self.assertEqual(done.stderr.strip(), '0')


class Saves(Case):
    def test_what_changed(self):
        a = self.file('A', 'one')
        watched = watch.Watched(self.dir)
        before = watched.look()
        stamp = a.stat().st_mtime_ns
        a.write_text('longer')
        os.utime(a, ns=(stamp, stamp))
        self.assertEqual(watch.changes(before, watched.look()), [str(a)], 'the same time, and another size')
        before = watched.look()
        a.write_text('LONGER')
        os.utime(a, ns=(stamp + 1000, stamp + 1000))
        self.assertEqual(watch.changes(before, watched.look()), [str(a)], 'twice in one second, and as long as before')
        before = watched.look()
        b = self.file('B')
        a.unlink()
        self.assertEqual(sorted(watch.changes(before, watched.look())), [str(a), str(b)])

    def test_what_was_saved_beside_the_project_before_anybody_looked_there(self):
        """The first build says that it took a file from elsewhere. It was saved while that build ran, and flb called the older one the new state."""
        self.file('p/A')
        old, new, moved = (self.file('Kit/' + name, name) for name in ('old', 'new', 'moved'))
        for one in (old, moved):
            os.utime(one, (1000, 1000))
        time.sleep(0.05)
        began = time.time()
        time.sleep(0.05)
        new.write_text('saved')
        os.replace(self.file('other', 'x'), moved)
        os.utime(moved, (1000, 1000))
        watched = watch.Watched(self.dir / 'p')
        seen = watched.look()
        watched.takes({str(self.dir / 'Kit')}, ())
        now = watched.look()
        self.assertEqual(sorted(watch.changes(watch.late(seen, now, began), now)), [str(moved), str(new)])

    def test_what_nobody_builds_from_any_more_is_no_change(self):
        self.file('p/A')
        self.file('Kit/B')
        watched = watch.Watched(self.dir / 'p')
        watched.takes({str(self.dir / 'Kit')}, ())
        seen = watched.look()
        watched.takes((), ())
        now = watched.look()
        self.assertEqual(watch.changes(watch.late(seen, now, time.time()), now), [])
        (self.dir / 'p/A').unlink()
        now = watched.look()
        self.assertEqual(watch.changes(watch.late(seen, now, time.time()), now), [str(self.dir / 'p/A')], 'and one that is gone from the project is one')


class ByItself(Case):
    def check(self, guard, file, times, fresh=lambda: None):
        for _ in range(times):
            fresh()
            guard.ended = time.time()
            guard.check([str(file)], time.time())

    def test_a_log_that_another_program_writes(self):
        log = self.file('dev.log')
        writer = subprocess.Popen([sys.executable, '-c', 'import sys, time; f = open(%r, "a"); print("ready", flush=True); time.sleep(60)' % str(log)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(writer.wait)
        self.addCleanup(writer.kill)
        self.addCleanup(writer.stdout.close)
        self.assertEqual(writer.stdout.readline(), 'ready\n')
        guard = watch.ByItself()
        self.check(guard, log, 3)
        with self.assertRaisesRegex(flb.Fail, r'flb dev has ended: \S+/dev.log alone would now start build number 4 in a row.*\(python3\S* \(process %d\) writes to it\)' % writer.pid):
            self.check(guard, log, 1)

    def test_a_file_that_nobody_has_open(self):
        file, guard = self.file('made'), watch.ByItself()
        with mock.patch.object(guard, 'QUIET', 0.01), mock.patch.object(watch, 'writers', lambda path: []):
            self.check(guard, file, 9)
            with self.assertRaisesRegex(flb.Fail, 'build number 10 in a row, and it only changes while flb works. Keep it outside'):
                self.check(guard, file, 1)

    def test_a_person_who_saves_again_and_again_is_not_stopped(self):
        file, other, guard = self.file('A.swift'), self.file('B.swift'), watch.ByItself()
        clock = iter(range(1, 9999))
        with mock.patch.object(watch.time, 'sleep', lambda seconds: os.utime(file, (clock.__next__(), 1000 + clock.__next__()))), mock.patch.object(watch, 'writers', lambda path: []):
            self.check(guard, file, 40)
            for _ in range(20):
                self.check(guard, file, 3)
                guard.check([str(file), str(other)], time.time())
        for _ in range(20):
            guard.ended = time.time() - 60
            guard.check([str(file)], time.time())

    def test_who_writes(self):
        log = self.file('x.log')
        self.assertEqual(watch.writers(str(log)), [])
        with open(log), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(watch.writers(str(log)), [], 'to read is not to write')


class WhatIsShown(Case):
    """live/screen.py: first the live app, whose picture is kept; then the finished one, each look at it beside that picture"""
    rows = [dict(label='9:41', frame=[10, 20, 30, 10]), dict(label='Log', frame=[1.2, 99.6, 3, 4])]

    def screen(self, **answers):
        self.asked = []
        region = lambda *box, pct=50.0: dict(zip('xywh', box), pct=pct)
        found = answers.get('found', [region(16, 64, 32, 32), region(100, 100, 16, 16, pct=4.0), region(0, 200, 402, 300, pct=0.0)])

        def ask(*given):
            self.asked.append(given)
            return dict(ok=True, compare=dict(regions=found)) if '--compare' in given else dict(ok=answers.get('ok', True), labels=answers.get('labels', self.rows))
        return flb.ours('live.screen').Screen(ask, lambda: dict(scrolled=[], caret=[5, 5, 2, 9]), self.dir / 'live.png')

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(watch.time, 'sleep')
        patch.start()
        self.addCleanup(patch.stop)

    def test_what_is_looked_at(self):
        screen = self.screen()
        before = screen.shown()
        self.assertEqual(before['looks'], [[['Log', 1, 100, 3, 4]]] * 4, 'without the status bar, which has a clock')
        self.assertEqual(before['moves'], [[16, 64, 32, 32], [0, 200, 402, 300]] * 4, 'ten points are the edge of a letter')
        self.assertEqual((self.asked[0], len(self.asked)), (('look', '--now', '--out', self.dir / 'live.png'), 9))
        self.assertEqual({given[1] for given in self.asked}, {'--now'}, 'no look waits: the other kind draws a glass button in another brightness for a moment')
        self.asked.clear()
        after = screen.shown(before)
        self.assertEqual((after['other'], len(self.asked)), ([[16, 64, 32, 32], [0, 200, 402, 300]], 8))
        self.assertEqual(self.asked[1][3:10], (self.dir / 'live.png', '--tolerance', 8, '--mask', 'status-bar', '--mask', '16,64,32,32'), 'what moved in the live app may differ')
        self.assertIn('5,5,2,9', self.asked[1], 'and the caret')

    def test_what_cannot_be_read(self):
        self.assertIsNone(self.screen(ok=False).shown())
        self.assertIsNone(self.screen(labels=self.rows[:1]).shown())
        self.assertIsNone(self.screen(found=None).differs())


if __name__ == '__main__':
    unittest.main()
