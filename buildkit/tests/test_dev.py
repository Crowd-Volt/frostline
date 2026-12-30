"""flb dev: a save is built and shown, the finished app waits for somebody who uses the live one and takes its place where nobody does, and nothing older than the last save is
called the last one. The build, the phone and the engine of the live edits are stand-ins here; the engine has its own tests (test_live_*.py)."""
import contextlib
import io
import json
import os
import pty
import re
import time
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import Case, load

flb = load('flb')
dev, edits, words = flb.ours('commands.dev'), flb.ours('live.edits'), flb.ours('live.words')
SCREEN = dict(looks=[[['Log', 40, 100, 30, 20]]] * 4, places=None, moves=[])
OTHER = dict(SCREEN, looks=[[['Log', 40, 120, 30, 20]]] * 4, other=[])


class Live:
    """edits.Live, as flb dev uses it"""
    def __init__(self, tools, state, tell):
        self.app, self.number, self.kept, self.used, self.carries = object(), 3, True, True, True
        self.lacking = []
        self.noted, self.began, self.compared, self.log, self.asked = [], [], [], [], None
        self.engine = SimpleNamespace(note=self.noted.append, begins=lambda log, products: self.began.append((log, products)))
        self.door = SimpleNamespace(places=lambda: None)
        self.tell = tell

    def on(self, app, sdk):
        self.app = None
        return Path('/live') / app.name if self.carries else app

    def started(self, log, folders, began):
        self.log.append('live')
        self.folders, self.since, self.app = folders, began, object()

    def keeps(self, files):
        self.asked = set(files)
        return self.kept

    def touched(self):
        return self.used

    def rest(self, files):
        pass

    def missing(self):
        return self.lacking

    def compare(self, before, after, why=None, missing=()):
        self.compared.append((before, after, why))
        self.lacked = missing

    def close(self):
        self.log.append('closed')


class Dev(Case):
    def setUp(self):
        super().setUp()
        self.root, self.app = self.dir / 'App', self.dir / 'made/App.app'
        self.a = self.file('App/A.swift', 'import SwiftUI')
        self.app.mkdir(parents=True)
        self.started, self.looks, self.build = [], [], lambda: None
        patches = (mock.patch.object(flb, 'cache', lambda: self.dir / 'cache'), mock.patch.object(edits, 'Live', Live), mock.patch.object(dev.tools, 'Tools', lambda *_: SimpleNamespace(ahead=lambda sdk: None)),
                   mock.patch.object(flb, 'build', lambda options, kind=None, *, project: (project, self.build() or self.app, 1.0)), mock.patch.object(flb, 'show', lambda app, name, device: self.started.append(app)))
        for one in patches:
            one.start()
            self.addCleanup(one.stop)

    def options(self, path=None, **more):
        return Namespace(**dict(dict(path=str(path or self.root), config='Debug', target=None, device='flb', json=False, flutter=None, entry=None, jobs=1, ios=None, no_live=False, metro=None), **more))

    def loop(self, live=True, **more):
        loop = dev.Swift(self.options(**more), live)
        self.addCleanup(loop.mine.close)
        loop.screen.shown = lambda before=None: self.looks.pop(0)
        loop.show(loop.built(), time.time())
        loop.seen = loop.watched.look()
        self.started.clear()
        if loop.live:
            loop.live.log.clear()
        return loop

    def save(self, file, text):
        file.write_text(text)
        os.utime(file, (time.time() - 5, time.time() - 5 - len(text) / 1000))

    def turn(self, loop):
        """What flb says in one turn of the loop"""
        with contextlib.redirect_stderr(io.StringIO()) as said:
            loop.turn()
        return said.getvalue()


class FinishedAndLive(Dev):
    def test_somebody_used_the_live_app_so_the_finished_one_waits_for_enter(self):
        loop = self.loop()
        self.save(self.a, 'one')
        self.assertIn('waits, because somebody used the live one', self.turn(loop))
        self.assertEqual((self.started, loop.finished[0], loop.live.asked, loop.owed), ([], self.app, {str(self.a)}, set()))
        self.assertEqual(loop.live.noted, [loop.project.work / 'live.log'], 'how it was compiled is kept, for the next patch')
        with mock.patch.object(dev, 'entered', lambda: False):
            self.turn(loop)
        self.assertEqual(self.started, [])
        with mock.patch.object(dev, 'entered', lambda: True):
            self.turn(loop)
        self.assertEqual((self.started, loop.finished), ([Path('/live/App.app')], None))
        self.assertIn('somebody used the app', loop.live.compared[-1][2])

    def test_nobody_used_it_so_the_finished_one_takes_its_place_and_is_compared(self):
        loop = self.loop()
        loop.live.used, self.looks = False, [SCREEN, OTHER, OTHER, OTHER]
        self.save(self.a, 'one')
        before = time.time()
        with mock.patch.object(dev.time, 'sleep'):
            self.turn(loop)
        self.assertEqual((self.started, loop.live.log, loop.finished), ([Path('/live/App.app')], ['live'], None))
        self.assertEqual(loop.live.compared, [(SCREEN, OTHER, None)])
        self.assertGreater(loop.live.since, before - 1, 'the sources of the build, not of the start')
        self.assertEqual(loop.phone, 'finished')

    def test_what_the_live_app_lacked_is_asked_before_it_goes(self):
        loop = self.loop()
        loop.live.used, loop.live.lacking, self.looks = False, ['A.body'], [SCREEN] * 2
        with mock.patch.object(flb, 'show', lambda *_: setattr(loop.live, 'lacking', [])), mock.patch.object(dev.time, 'sleep'):
            loop.finished = self.app, 1
            loop.finish()
        self.assertEqual(loop.live.lacked, ['A.body'])

    def test_what_is_no_news_is_not_said_after_every_save(self):
        loop, said = self.loop(), []
        with mock.patch.object(dev, 'say', said.append):
            for on in (1, 1, 2):                                # the app starts again after each build
                loop.hears(dict(state='on', id=1, modules=on, of=2))
            for _ in range(2):
                loop.hears(dict(state='off', id=1, reason='no room'))
            loop.hears(dict(state='on', id=1, modules=2, of=2))
        self.assertEqual([re.sub(r':.*', '', one) for one in said], ['live edits are on (1 of 2 modules)', 'live edits are on (2 of 2 modules)', 'no live edits', 'no live edits', 'live edits are on (2 of 2 modules)'])
        loop.live.used, self.looks = False, [SCREEN] * 4
        self.save(self.a, 'one')
        self.assertNotIn('is built', self.turn(loop), 'what comes next is that it has taken the place')

    def test_what_comes_a_moment_later_is_waited_for(self):
        """Rows that load, a picture that fades in: only what stays another one is called one. With a newer save in it the finished app is not compared any more."""
        loop = self.loop()
        loop.live.used = False
        for later, paused, wanted in (([SCREEN], [0], (SCREEN, None)), ([OTHER, SCREEN], [0, 1], (SCREEN, None)), ([OTHER] * 3, [0, 1, 2], (OTHER, None)), ([None, None, SCREEN], [0, 1, 2], (SCREEN, None)),
                                      ([None] * 3, [0, 1, 2], (None, 'the screen could not be read'))):
            loop.live.app, self.looks, waits, loop.finished = object(), [SCREEN, *later], [], (self.app, 1)
            with mock.patch.object(dev.time, 'sleep', waits.append):
                loop.finish()
            self.assertEqual((self.looks, waits, loop.live.compared[-1][1:]), ([], paused, wanted))
        loop.live.app, loop.finished = object(), (self.app, 1)
        self.looks = [SCREEN, OTHER]

        def shown(before=None):
            loop.live.number += bool(before)
            return self.looks.pop(0)
        loop.screen.shown = shown
        loop.finish()
        self.assertEqual(loop.live.compared[-1][2], 'a newer save went in meanwhile')

    def test_a_newer_save_makes_the_finished_one_an_old_one(self):
        loop = self.loop()
        loop.live.used = False
        self.build = lambda: (setattr(loop.live, 'number', 4), self.a.write_text('two'))
        self.save(self.a, 'one')
        self.assertIn('a newer save is built next', self.turn(loop))
        self.assertEqual((loop.finished, self.started), (None, []))

    def test_what_a_script_of_the_scheme_writes_in_each_build_is_in_that_build(self):
        """The script runs before anything is compiled. Its file starts no build after the build, and the finished app is not older for it."""
        stamp, builds = self.file('App/Stamp.swift', 'let n = 0'), []
        loop = self.loop()
        loop.live.used = False
        ended = self.file(loop.project.work / 'xcode-live/actions/ended')

        def build(later=None):
            builds.append(1)
            time.sleep(0.02)
            stamp.write_text('let n = %d' % len(builds))        # something new each time
            loop.live.number += 1                               # it went into the live app too
            time.sleep(0.02)
            ended.touch()
            if later:
                time.sleep(0.02)
                later.write_text('later %d' % len(builds))
        self.build = build
        self.looks = [SCREEN] * 40
        self.save(self.a, 'one')
        said = self.turn(loop)
        self.assertNotIn('a newer save', said)
        self.assertEqual(self.started[-1:], [Path('/live/App.app')], 'the finished one took its place')
        self.assertEqual(loop.live.since, ended.stat().st_mtime, 'the live edits know what the script wrote')
        for _ in range(3):
            self.turn(loop)
        self.assertEqual(len(builds), 2, 'the first time a person may have saved it, so one more build')
        self.save(self.a, 'two')
        for _ in range(3):
            self.turn(loop)
        self.assertEqual(len(builds), 3)
        self.build = lambda: build(stamp if len(builds) == 3 else None)
        self.save(self.a, 'three')
        self.assertIn('a newer save is built next', self.turn(loop))
        for _ in range(3):
            self.turn(loop)
        self.assertGreater(len(builds), 4, 'saved after the script: the build may not have it')

    def test_what_the_live_app_does_not_have_is_started(self):
        loop = self.loop()
        loop.live.kept = False
        self.save(self.a, 'one')
        self.assertRegex(self.turn(loop), r'on the phone after \d+\.\d s: the finished app')
        self.assertEqual((self.started, loop.live.compared, loop.live.log), ([Path('/live/App.app')], [], ['live']))

    def test_an_app_that_cannot_carry_the_helper_is_started_as_it_is_and_nobody_waits_for_its_answer(self):
        loop = self.loop()
        loop.live.carries = loop.live.kept = False
        self.save(self.a, 'one')
        self.turn(loop)
        self.assertEqual((self.started, loop.live.log), ([self.app], []))

    def test_after_the_next_save_an_app_that_waits_is_an_old_one(self):
        """The finished app waited, the next save went live and its build failed. Then Enter, or the end of the live app, would have started the app from before that save."""
        loop = self.loop()
        self.save(self.a, 'one')
        self.turn(loop)
        self.assertTrue(loop.finished)

        def fails():
            raise dev.Fail('error: in another file')
        self.build = fails
        self.save(self.a, 'three')
        self.assertIn('error: in another file', self.turn(loop))
        self.assertIsNone(loop.finished)
        with mock.patch.object(dev, 'entered', lambda: True):
            self.turn(loop)
        self.assertEqual(self.started, [])

    def test_when_the_live_app_has_ended_the_one_that_waits_is_started(self):
        loop = self.loop()
        self.save(self.a, 'one')
        self.turn(loop)
        loop.live.app = None
        self.turn(loop)
        self.assertEqual((self.started, loop.live.compared), ([Path('/live/App.app')], []))

    def test_no_live_edits_when_nobody_wants_them(self):
        loop = self.loop(live=False)
        self.assertIsNone(loop.live)
        self.assertIs(type(loop.project), flb.Project, 'the folder and the settings of flb run')
        self.save(self.a, 'one')
        self.turn(loop)
        self.assertEqual(self.started, [self.app])

    def test_what_cannot_begin_stops_no_dev(self):
        with mock.patch.object(edits, 'Live', mock.Mock(side_effect=OSError(28, 'No space left on device'))), contextlib.redirect_stderr(io.StringIO()) as said:
            loop = dev.Swift(self.options())
        self.addCleanup(loop.mine.close)
        self.assertIsNone(loop.live)
        self.assertIn('no live edits: [Errno 28] No space left on device. The next save is built', said.getvalue())

    def test_a_second_one_for_the_same_project_is_refused(self):
        self.loop()
        with self.assertRaisesRegex(dev.Fail, 'another flb dev of this project is running'):
            dev.Swift(self.options())


class WhatIsBuilt(Dev):
    def test_a_save_during_a_build_starts_the_next_one(self):
        loop = self.loop(live=False)
        texts = []

        def build():
            texts.append(self.a.read_text())
            if len(texts) == 1:
                self.a.write_text('saved meanwhile')
        self.build = build
        self.save(self.a, 'one')
        self.turn(loop)
        self.turn(loop)
        self.turn(loop)
        self.assertEqual(texts, ['one', 'saved meanwhile'])

    def test_what_the_first_pod_install_wrote_starts_no_second_build(self):
        lock, pods = self.file('App/Podfile.lock', 'old'), self.dir / 'App/Pods/Pods.xcodeproj/project.pbxproj'
        loop = dev.Swift(self.options(), True)
        self.addCleanup(loop.mine.close)

        def build():
            lock.write_text('of this pod install')
            self.file(pods, 'made')
            time.sleep(0.05)                                    # the clock of the files goes in steps
            with mock.patch.object(flb.Project, 'xcode', lambda project, path: self.a.write_text('saved while the engine worked')):
                loop.project.xcode('App.xcworkspace')
        self.build, began, loop.seen = build, time.time(), loop.watched.look()
        loop.reads = lambda: ((), [str(pods)])                  # Pods is watched only for what the build took from there
        loop.first(began)
        self.assertEqual(list(dev.watch.changes(loop.seen, loop.watched.look())), [str(self.a)])
        loop.seen = {}
        loop.project.begins()
        self.assertEqual(loop.seen, {}, 'a later save is told to the live edits first')

    def test_what_did_not_build_is_built_with_the_next_save_too(self):
        loop, owed = self.loop(), []

        def fails():
            owed.append(set(loop.owed))
            raise dev.Fail('error')
        b, self.build = self.file('App/B.swift', 'b'), fails
        self.save(self.a, 'one')
        self.turn(loop)
        self.build = lambda: owed.append(set(loop.owed))
        self.save(b, 'two')
        self.turn(loop)
        self.assertEqual(owed, [{str(self.a), str(b)}] * 2 if str(b) in owed[0] else [{str(self.a)}, {str(self.a), str(b)}])
        self.assertEqual(loop.live.asked, {str(self.a), str(b)}, 'the live app may stay only when it has both')

    def test_an_error_about_half_a_file_is_told_as_that(self):
        loop = self.loop(live=False)

        def build():
            self.a.write_text('the whole text')
            raise dev.Fail('error: a brace too few')
        self.build = build
        self.save(self.a, 'one')
        self.assertIn('A.swift was saved while flb built, so an error above can be about a file that was only written in part', self.turn(loop))

    def test_what_is_on_the_phone_is_said_when_a_build_or_a_start_fails(self):
        def fails(*_, **more):
            raise dev.Fail('no')
        for live, does, wanted in ((False, dict(build=fails), 'the phone still shows the app from before this save'), (True, dict(build=fails), 'the phone shows the app with the edits that went into it while it ran'),
                                   (False, dict(show=fails), 'what is on the phone may be an older one')):
            loop = self.loop(live=live)
            with contextlib.redirect_stderr(io.StringIO()):
                loop.hears(dict(state='shown', seconds=1, changed=['A.body'], waiting=[])) if live else None
            self.save(self.a, 'x' * len(wanted))
            with mock.patch.multiple(flb, **does):
                self.assertIn(wanted, self.turn(loop))
            loop.mine.close()

    def test_a_moved_file_with_its_old_time_is_a_save(self):
        loop, built = self.loop(live=False), []
        other = self.file('old/A.swift', 'older')
        os.utime(other, (1000, 1000))
        self.build = lambda: built.append(self.a.read_text())
        os.replace(other, self.a)
        self.turn(loop)
        self.assertEqual(built, ['older'])

    def test_a_file_that_is_gone_and_one_that_comes(self):
        loop, built = self.loop(live=False), []
        self.build = lambda: built.append(sorted(one.name for one in self.root.iterdir()))
        b = self.file('App/B.swift', 'b')
        self.turn(loop)
        b.unlink()
        self.turn(loop)
        self.turn(loop)
        self.assertEqual(built, [['A.swift', 'B.swift'], ['A.swift']])

    def test_a_script_that_writes_the_same_file_in_every_build_does_not_build_for_ever(self):
        loop, built = self.loop(live=False), []
        made = self.root / 'Strings.swift'

        def build():
            made.write_text('let strings = 1')
            built.append(1)
        self.build = build
        self.save(self.a, 'one')
        for _ in range(8):
            self.turn(loop)
        self.assertLessEqual(len(built), 4)
        n = len(built)
        self.save(self.a, 'three')
        for _ in range(4):
            self.turn(loop)
        self.assertEqual(len(built), n + 1, 'and from then on one build for one save')
        made.write_text('by hand')
        self.turn(loop)
        self.assertEqual(len(built), n + 2, 'what a person writes there is a save')

    def test_a_file_that_goes_back_while_flb_builds_is_built_again(self):
        """The compiler may have read the text in between. The file ends with the content that it had, so its content alone would not tell."""
        loop, read = self.loop(live=False), []
        self.save(self.a, 'one')
        self.turn(loop)

        def build():
            self.a.write_text('in between')
            read.append(self.a.read_text())
            self.a.write_text('three')
            self.build = lambda: read.append(self.a.read_text())
        self.build = build
        self.save(self.a, 'three')
        self.turn(loop)
        self.turn(loop)
        self.assertEqual(read, ['in between', 'three'])


class TheProject(Dev):
    def test_the_settings_the_folder_and_the_log_are_its_own(self):
        """An app for live edits is compiled with other words. In one folder with the usual one each build would compile everything again, or take what the other left."""
        project = dev.Project(str(self.root), self.options())
        self.file('App/A.xcodeproj/project.pbxproj')
        asked = []

        def ran(command, log, env=None, **_):
            asked.append(([str(word) for word in command[1:]], log))
            place = Path(command[4])
            (place / 'dd/Build/Products/Debug-iphonesimulator/App.app').mkdir(parents=True)
            (place / 'product.json').write_text('{"name": "App.app"}')
        for kind, settings, place, log in ((dev.Project, ['ENABLE_PREVIEWS=YES', 'ENABLE_XOJIT_PREVIEWS=NO', 'ENABLE_DEBUG_DYLIB=NO'], 'xcode-live', 'live.log'), (flb.Project, [], 'xcode', 'build.log')):
            project = kind(str(self.root / 'A.xcodeproj'), self.options(target='App'))
            project.work.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(flb, 'run', ran):
                project.xcode()
            command, said = asked.pop()
            self.assertEqual((command[3], command[5:], said), (str(project.work / place), settings, project.work / log))

    def test_which_projects_have_live_edits(self):
        self.file('Package/Package.swift')
        self.file('Xcode/A.xcodeproj/project.pbxproj')
        self.file('Xcode/A.xcworkspace/contents.xcworkspacedata')
        for path, more, live in (('App', {}, True), ('Xcode', {}, True), ('Xcode/A.xcodeproj', {}, True), ('App', dict(no_live=True), False), ('Package', {}, False)):
            with self.subTest(path, **more), contextlib.redirect_stderr(io.StringIO()):
                options = self.options(self.dir / path, **more)
                loop = dev.loop_of(flb.kind_of(Path(options.path))[0], options)
                loop.mine.close()
                self.assertEqual(bool(loop.live), live)

    def test_a_flutter_app_has_flutters_own_tool(self):
        with mock.patch.object(flb, 'kind_of', lambda path: ('flutter', path)), mock.patch.object(flb, 'command_run', lambda options: ('run', options.hot)):
            self.assertEqual(dev.run(self.options()), ('run', True))

    def test_what_the_build_took_from_elsewhere_is_watched(self):
        loop = self.loop()
        shared = self.file('Shared/Row.swift', 'row')
        description = [dict(type='project', contents=dict(path=str(self.root / 'A.xcodeproj'), projectDirectory=str(self.root), groupTree=dict(type='group', children=[dict(type='file', path='../Shared/Row.swift')])))]
        self.file(loop.project.work / 'xcode-live/project.pif.json', json.dumps(description))
        loop.project.kind = 'xcodeproj'
        loop.live.kept = False
        self.save(self.a, 'one')
        self.assertIn('from now on watching %s and what the build takes from ../Shared/Row.swift' % self.root, self.turn(loop))
        self.assertIn(str(shared.parent), loop.live.folders, 'its modules are the project\'s own')
        self.started.clear()
        self.save(shared, 'another row')
        self.turn(loop)
        self.assertEqual(len(self.started), 1)

    def test_kotlin_code_beside_the_project_is_watched(self):
        phase = 'cd "$SRCROOT/.." && ./gradlew :shared:embedAndSignAppleFrameworkForXcode'
        self.file('App/A.xcodeproj/project.pbxproj', '''// !$*UTF8*$!
{ rootObject = P; objects = {
    P = {isa = PBXProject; targets = (T); };
    T = {isa = PBXNativeTarget; name = A; productType = "com.apple.product-type.application"; buildPhases = (S); dependencies = (); };
    S = {isa = PBXShellScriptBuildPhase; shellScript = "%s"; };
}; }''' % phase.replace('"', '\\"'))
        self.file('settings.gradle.kts', 'include(":shared")')
        kotlin, written = self.file('shared/src/commonMain/kotlin/Tally.kt', 'one'), self.file('shared/build/classes/Tally.klib', 'one')
        loop = self.loop()
        loop.project.kind = 'xcodeproj'
        loop.live.kept = False
        self.save(self.a, 'one')
        self.turn(loop)
        self.started.clear()
        self.save(written, 'what Gradle makes is nobody\'s edit')
        self.turn(loop)
        self.assertEqual(self.started, [])
        self.save(kotlin, 'another')
        self.turn(loop)
        self.assertEqual(len(self.started), 1)


class ForAProgram(Dev):
    def test_all_that_happens_as_lines_of_json(self):
        loop = self.loop(json=True)
        loop.live.kept = False
        self.save(self.a, 'one')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.turn(loop)
            with contextlib.redirect_stderr(io.StringIO()):
                loop.hears(dict(state='error', id=4, errors=[dict(file='/p/A.swift', line=3, column=5, message='no such thing')]))
        rows = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([(row['state'], row.get('save')) for row in rows], [('finished', 1), ('error', None)])
        self.assertTrue(all(abs(row['at'] - time.time()) < 60 for row in rows))


class Words(unittest.TestCase):
    waits = [dict(file='/p/A.swift', line=7, text='load()', when='this page appears again', acts=False)]
    press = [dict(file='/p/A.swift', line=line, text='go()', when='the button is pressed', acts=True) for line in (9, 12)]

    def test_what_is_right_and_what_is_not_there_yet(self):
        said = lambda **what: words.swift(what)
        self.assertEqual(said(state='shown', seconds=0.62, changed=['A.body'], waiting=[]), 'on the phone after 0.6 s: A.body. What you see is right')
        self.assertEqual(said(state='shown', seconds=0.7, changed=[], waiting=[]), 'on the phone after 0.7 s: nothing that runs differs from the last build. What you see is right')   # an edit that was taken back
        missing = '\n  not in the picture yet: A.swift:7 load(): it runs when this page appears again'
        self.assertEqual(said(state='waiting', seconds=0.62, changed=['A.body'], waiting=self.waits), 'on the phone after 0.6 s: A.body' + missing)
        self.assertEqual(said(state='waiting', waiting=self.waits), 'more of it has run' + missing)
        self.assertEqual(said(state='shown', waiting=[]), 'more of it has run. What you see is right')
        self.assertTrue(said(state='shown', seconds=1, changed=['A.body'], waiting=self.press[:1]).endswith('. What you see is right; one button does something new when you press it (A.swift:9)'))
        self.assertIn('; 2 buttons do something new when you press them (A.swift:9, A.swift:12)', said(state='shown', waiting=self.press))
        self.assertIn('; something new happens when it is tapped (A.swift:9)', said(state='shown', waiting=[dict(self.press[0], when='it is tapped')]))
        mixed = said(state='waiting', seconds=1, changed=['A.body'], waiting=self.waits + self.press[:1])
        self.assertNotIn('is right', mixed)
        self.assertEqual(mixed.count('\n  '), 2, 'what is missing comes first')
        self.assertIn('A.body (Page.seen with the first value again). What', said(state='shown', seconds=1, changed=['A.body'], anew=['Page.seen'], waiting=[]))
        self.assertIn('Page; the views inside Page begin again, with their own first values. What', said(state='shown', seconds=1, changed=['Page'], inside=['Page'], waiting=[]))

    def test_the_others(self):
        self.assertEqual(words.swift(dict(state='refused', reason='x is new state')), 'not without a build: x is new state. The build shows it')
        self.assertEqual(words.swift(dict(state='error', errors=[dict(file='/p/A.swift', line=3, column=5, message='no such thing'), dict(message='a crash')])),
                         'does not compile\n  /p/A.swift:3:5: error: no such thing\n  error: a crash')
        self.assertEqual(words.swift(dict(state='confirmed', but=['its page is scrolled further'])), 'the finished app has taken the place of the live one, and shows the same (its page is scrolled further)')
        self.assertIn("THE LIVE PICTURE WAS WRONG: the finished app shows something else: only the finished app shows: 'New'", words.swift(dict(state='differs', what=["only the finished app shows: 'New'"])))
        self.assertIsNone(words.swift(dict(state='working', files=['a'])))
        self.assertNotIn('\x1b', words.plain('\x1b[2J a file can be called this\x9b'))


class Enter(unittest.TestCase):
    def test_at_a_terminal_and_nowhere_else(self):
        ours, theirs = pty.openpty()
        self.addCleanup(os.close, ours)
        with os.fdopen(theirs) as terminal, mock.patch.object(dev.sys, 'stdin', terminal):
            self.assertFalse(dev.entered())
            os.write(ours, b'\n')
            self.assertTrue(dev.entered())
            self.assertFalse(dev.entered())
        with open('/dev/null') as nothing, mock.patch.object(dev.sys, 'stdin', nothing):
            self.assertFalse(dev.entered())
        with mock.patch.object(dev.sys, 'stdin', None):
            self.assertFalse(dev.entered())


class Warnings(Case):
    def test_each_is_said_in_one_build_only(self):
        def build(*lines, code=0):
            self.file('said', ''.join(one + '\n' for one in lines))
            with contextlib.redirect_stderr(io.StringIO()) as said, contextlib.suppress(flb.Fail):
                flb.listen.run(['sh', '-c', 'cat "$0"; exit %d' % code, self.dir / 'said'], self.dir / 'log')
            return said.getvalue().splitlines()

        old, twice, mistake = '/p/A.swift:3:5: warning: old', '/p/A.swift:9:5: warning: old', '/p/A.swift:4:1: error: no'
        with mock.patch.object(dev.listen, 'Listener', dev.Listener), mock.patch.object(dev.Listener, 'warnings', set()):
            self.assertEqual(build(old, twice), [old, twice])
            self.assertEqual(build('/p/A.swift:8:5: warning: old', '/p/B.swift:3:5: warning: old', 'warning: old'), ['/p/B.swift:3:5: warning: old', 'warning: old'])
            for _ in range(2):
                self.assertEqual(build(old, mistake, code=1)[0], mistake)
                self.assertIn('1 warning is about code of pods', build('/p/Pods/C.swift:3:5: warning: old')[0])

    def test_a_mistake_that_the_live_edit_told_is_not_told_twice(self):
        loop, error = dev.Swift.__new__(dev.Swift), dict(file='/p/A.swift', line=4, column=1, message='no such name')
        loop.options, loop.able = Namespace(json=False), None
        one, another = '/p/A.swift:4:1: error: no such name', '/p/A.swift:9:1: error: no such name'
        self.addCleanup(setattr, dev.Listener, 'mistakes', frozenset())
        with contextlib.redirect_stderr(io.StringIO()):
            loop.hears(dict(state='error', id=1, errors=[error, dict(error, line=5)]))
        hear = dev.Listener().hear
        self.assertEqual([hear(line) for line in (one, one.replace(':4:', ':5:'), another)], [(True, 'flb: the build says the same'), None, (True, another)])
        loop.hears(dict(state='working', id=2, files=['/p/A.swift']))
        self.assertEqual(dev.Listener().hear(one), (True, one), 'of a newer save, which the live edit has not told yet')

    def test_flb_dev_hears_builds_so(self):
        heard = []
        with mock.patch.object(dev.listen, 'Listener', None), mock.patch.object(dev, 'loop_of', lambda *_: SimpleNamespace(run=lambda: heard.append(dev.listen.Listener), close=lambda: None)), \
             mock.patch.object(dev.signal, 'signal'):
            dev.run(Namespace(path=str(self.file('A.swift').parent)))
        self.assertEqual(heard, [dev.Listener])


if __name__ == '__main__':
    unittest.main()
