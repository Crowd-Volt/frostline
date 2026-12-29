"""flb dev of a React Native or Expo app: a saved script goes to Metro, what the native build reads is built, and what tools write themselves is nobody's save. Metro, the app and
the phone are stand-ins."""
import contextlib
import io
import json
import time
import types
import unittest
from argparse import Namespace
from unittest import mock

from js_support import Packager
from on_time import Timed
from support import Case, load

flb = load('flb')
dev, inspector, metro, refresh, words = flb.ours('commands.dev'), *(flb.ours('live.' + name) for name in ('inspector', 'metro', 'refresh', 'words'))


class Ear:
    """refresh.Refresh, as flb dev uses it"""
    def __init__(self, port, look, tell, folders, identifier):
        self.port, self.tell, self.token, self.number, self.bundle_id = port, tell, None, 0, identifier
        self.files, self.takes, self.closed, self.starts = [], True, False, 0

    def before(self):
        self.token = None

    def started(self):
        self.starts += 1
        self.token = object()

    def saved(self, files, at):
        self.files.append(files)
        return self.takes

    def close(self):
        self.closed = True


class Stage(Timed, Case):
    def setUp(self):
        super().setUp()
        self.root = self.dir / 'app'
        self.file('app/package.json', json.dumps(dict(dependencies={'react-native': '1'})))
        self.screen, self.app = self.file('app/App.tsx'), self.dir / 'App.app'
        self.file('App.app/App', 'one')
        self.shown, self.builds, self.mistakes, self.metros = [], [], [], []

        def own(folder, above, expo, env, log, fresh=False):
            made = types.SimpleNamespace(port=8090 + len(self.metros), took=1.0, log=log, since=time.time(), alive=True, fresh=fresh, trouble=lambda: 'it fell over')
            made.runs, made.end = (lambda: made.alive), (lambda: setattr(made, 'alive', False))
            self.metros.append(made)
            return made
        for one in (mock.patch.object(flb, 'cache', lambda: self.dir / 'cache'), mock.patch.object(flb, 'build', lambda options, kind=None, *, project: (self.builds.append(1), self.app, 1.0)),
                    mock.patch.object(flb, 'show_with_metro', lambda app, name, device, port, anew=False: self.shown.append(port)), mock.patch.object(refresh, 'Refresh', Ear), mock.patch.object(metro, 'Metro', own),
                    mock.patch.object(metro, 'running', lambda folders, ports=None: None), mock.patch.object(inspector, 'first_bundle', lambda *_: self.mistakes.pop(0) if self.mistakes else []),
                    mock.patch.object(dev.JavaScript, 'folders', lambda self: [self.project.root, self.project.root])):
            one.start()
            self.addCleanup(one.stop)

    def loop(self, port=None):
        loop = dev.JavaScript(Namespace(path=str(self.root), config='Debug', target=None, device='flb', json=False, metro=port, jobs=1, ios=None))
        self.addCleanup(loop.mine.close)
        loop.seen = loop.watched.look()
        self.said = self.hear(lambda: loop.first(time.time()))
        loop.seen = loop.watched.look()
        self.builds.clear()
        self.shown.clear()
        return loop

    @staticmethod
    def hear(call):
        with contextlib.redirect_stderr(io.StringIO()) as said:
            call()
        return said.getvalue()

    def save(self, loop, *files, text='two'):
        for file in files:
            self.file('app/' + file, text + str(time.time()))
        return self.hear(loop.turn)


class JavaScript(Stage):
    def test_a_script_needs_no_build(self):
        loop = self.loop()
        self.assertIn("this project's Metro runs on port 8090 (1.0 s); it ends with flb", self.said)
        self.save(loop, 'App.tsx')
        self.assertEqual((loop.refresh.files, self.builds), ([[str(self.screen)]], []))

    def test_what_expo_writes_when_it_starts_is_not_told_as_a_save(self):
        """It writes expo-env.d.ts each time, and flb said that this file was on the phone."""
        loop = self.loop()
        self.save(loop, 'expo-env.d.ts')
        self.assertEqual((loop.refresh.files, self.builds), ([], []))
        self.save(loop, 'App.tsx', 'expo-env.d.ts')
        self.assertEqual(loop.refresh.files, [[str(self.screen)]])

    def test_a_save_that_nobody_follows_any_more_goes_the_slow_way(self):
        """flb's own thread fell over in the moment of this save. It was handed to nobody, and never told."""
        loop = self.loop()
        loop.refresh.takes, loop.refresh.token = False, object()
        self.assertIn('the app is started again', self.save(loop, 'App.tsx'))
        loop.refresh.token = None
        self.save(loop, 'App.tsx')
        self.assertEqual(len(self.builds), 2)

    def test_what_the_native_build_reads_is_built(self):
        loop = self.loop()
        self.file('App.app/App', 'another')
        said = self.save(loop, 'ios/App/AppDelegate.swift', 'App.tsx')
        self.assertIn('ios/App/AppDelegate.swift is native: Metro cannot bring that, so the app is built again'.replace('ios/App/', ''), said)
        self.assertEqual((len(self.builds), self.shown), (1, [8090]))
        self.assertRegex(said, r'on the phone after \d+\.\d s: the finished app')

    def test_a_build_that_gives_the_same_app_leaves_the_page_and_its_state(self):
        loop = self.loop()
        said = self.save(loop, 'package.json')
        self.assertIn('the build gave the same app: it stays as it is', said)
        self.assertNotIn('the finished app', said)
        self.assertEqual((len(self.builds), self.shown), (1, []))

    def test_a_build_that_failed_is_owed_with_the_next_script(self):
        loop = self.loop()
        with mock.patch.object(flb, 'build', mock.Mock(side_effect=flb.Fail('error: x'))):
            self.assertIn('error: x', self.save(loop, 'ios/App/AppDelegate.swift'))
        self.assertIn('the last build failed, so it is tried again', self.save(loop, 'App.tsx'))
        self.assertEqual(len(self.builds), 1)

    def test_a_picture_that_metro_did_not_take_is_built(self):
        """A picture can be the bundle's or the native project's. Metro is asked first, and nobody saves it a second time."""
        loop = self.loop()
        self.assertEqual((self.save(loop, 'icons/a.png'), self.builds), ('', []))
        self.hear(lambda: loop.hears(dict(state='same', id=1, files=[str(self.root / 'icons/a.png'), str(self.root / 'tsconfig.json'), str(self.screen)])))
        self.assertIn('a.png is native', self.hear(loop.turn))
        self.assertEqual(len(self.builds), 1)
        self.hear(loop.turn)
        self.assertEqual(len(self.builds), 1)

    def test_what_metro_reads_only_when_it_starts(self):
        """A changed babel.config.js: Metro goes on with the old one and keeps what it made with it."""
        loop = self.loop()
        self.assertIn('babel.config.js is read when Metro starts, so Metro and the app start again', self.save(loop, 'babel.config.js'))
        self.assertEqual(([one.alive for one in self.metros], self.metros[1].fresh, self.shown), ([False, True], True, [8091]))
        loop.metro = None
        self.assertIn("this Metro is not flb's: start it anew with --reset-cache", self.save(loop, 'metro.config.js'))

    def test_the_app_starts_when_its_script_compiles(self):
        wrong = [dict(file='/w/App.tsx', line=3, column=1, message='Unexpected token')]
        self.mistakes = [wrong, wrong, []]
        with mock.patch.object(dev.time, 'sleep'):
            self.loop()
        self.assertEqual(self.said.count('does not compile. The app starts when this is mended\n  /w/App.tsx:3:1: error: Unexpected token'), 1)
        self.assertIn('that is mended; the app starts', self.said)

    def test_a_start_that_goes_wrong_in_a_way_nobody_thought_of(self):
        with mock.patch.object(Ear, 'started', mock.Mock(side_effect=ZeroDivisionError('x'))):
            loop = self.loop()
        self.assertIn('ZeroDivisionError: x', loop.blind)
        self.assertIn('flb cannot follow this app', self.said)
        self.save(loop, 'App.tsx')
        self.assertEqual((loop.refresh.files, self.builds), ([], []), 'Metro brings it all the same')

    def test_flbs_own_metro_ends_with_it_and_is_followed_by_another(self):
        loop = self.loop()
        self.metros[0].alive = False
        self.hear(lambda: loop.hears(dict(state='off', id=1, reason='closed')))
        loop.refresh.takes = False
        self.save(loop, 'App.tsx')
        self.assertEqual((len(self.metros), self.shown), (2, [8091]))
        self.assertIn('has ended with flb', self.hear(loop.close))
        self.assertFalse(self.metros[1].alive)


class SomebodyElsesMetro(Stage):
    """The person started it, and it ends in the middle."""
    def test_it_is_used_and_left(self):
        with mock.patch.object(metro, 'running', lambda folders, ports=None: 8083):
            loop = self.loop()
        self.assertEqual((loop.port, self.metros), (8083, []))
        self.assertEqual(self.hear(loop.close), '')

    def test_flb_starts_its_own_when_it_has_ended_and_keeps_one_that_runs(self):
        packager = Packager(self.root)
        self.addCleanup(packager.s.close)
        loop = self.loop(packager.port)
        self.assertEqual((loop.port, self.metros), (packager.port, []))
        self.file('App.app/App', 'two')
        self.save(loop, 'ios/a.swift')
        self.assertEqual((loop.port, self.metros), (packager.port, []))
        packager.root = self.root / 'other'                     # the port is that of another project now
        self.file('App.app/App', 'three')
        with mock.patch.object(metro, 'running', lambda folders, ports=None: 8083):
            self.assertIn("this project's Metro on port %d has ended" % packager.port, self.save(loop, 'ios/a.swift'))
        self.assertEqual((loop.port, loop.refresh.port, self.metros), (8083, 8083, []), 'the person has started it again elsewhere')

    def test_a_named_metro_that_does_not_run_is_told_before_the_build(self):
        port = metro.free_port()
        with self.assertRaisesRegex(flb.Fail, 'Metro does not answer on 127.0.0.1:%d' % port):
            self.loop(port)
        self.assertEqual(self.builds, [])

    def test_a_port_that_is_another_projects(self):
        packager = Packager(self.root / 'other')
        self.addCleanup(packager.s.close)
        with self.assertRaisesRegex(flb.Fail, 'the Metro on port %d serves another project' % packager.port):
            self.loop(packager.port)


class WhoseFile(unittest.TestCase):
    def test_native_or_metros(self):
        for file, native in (('ios/App/AppDelegate.swift', True), ('ios/Podfile', True), ('ios/Pods/x.m', False), ('ios/build/x.o', False), ('App.tsx', False), ('src/words.json', True), ('app.json', True),
                             ('app.config.ts', True), ('plugins/x.js', True), ('.env.local', True), ('modules/clock/ios/Clock.swift', True), ('a/Clock.kt', False), ('package-lock.json', True), ('yarn.lock', True),
                             ('patches/x.patch', True), ('a.icon/x', True), ('babel.config.js', False), ('named/by/the/project.js', True)):
            self.assertEqual(metro.native('/w', '/w/' + file, {'/w/named/by/the/project.js'}), native, file)
        for file, asked in (('babel.config.js', True), ('.babelrc', True), ('metro.config.cjs', True), ('my-babel.config.js', False), ('babel.ts', False)):
            self.assertEqual(bool(metro.CONFIGS.fullmatch(file)), asked, file)


class Sentences(unittest.TestCase):
    """`on the phone` is only said for what was seen there."""
    def says(self, **what):
        return words.javascript(dict(dict(id=1, seconds=0.3, changed=['src/App.tsx'], files=['/w/src/App.tsx'], anew=[], again=[], on_page=True, new_picture=True), **what))

    def test_shown(self):
        self.assertEqual(self.says(state='shown'), 'on the phone after 0.3 s: App.tsx. The app kept its state')
        self.assertIn('0.3 s: the page. The JavaScript began again', self.says(state='shown', changed=[], restarted='the app was reloaded'))
        self.assertIn('LOST ITS STATE: why', self.says(state='later', restarted='why'))
        self.assertIn('State that began again: Counter', self.says(state='shown', anew=['Counter']))
        self.assertIn('the same picture as before', self.says(state='shown', new_picture=False))
        self.assertIn('could not look at the screen', self.says(state='shown', new_picture=None))
        self.assertIn('The app has started with it', self.says(state='shown', restarted='the app was started after this save'))
        said = self.says(state='shown', again=['Home'])
        self.assertIn('Home on the page anew, because its hooks changed', said)
        self.assertNotIn('The app kept its state', said)

    def test_what_to_do_next(self):
        self.assertEqual(self.says(state='refused', reason='it hangs', next='frostline rn reload'), 'the app did not take the save: it hangs. Next: frostline rn reload')
        self.assertEqual(self.says(state='off', reason='flb itself ran into an error (x)', next='save once more'),
                         'flb itself ran into an error (x), so nobody can say whether App.tsx is on the phone. Next: save once more')
        self.assertEqual(self.says(state='off', reason='flb itself ran into an error (x)', next='save once more', files=None), 'flb itself ran into an error (x). Next: save once more')
        self.assertIn('The next save starts it again', self.says(state='off', reason='the app has ended'))
        self.assertEqual(self.says(state='error', when='compile', errors=[dict(file='/w/App.tsx', line=3, column=None, message='Unexpected token')]),
                         "does not compile. The phone shows React Native's own error page until it is mended (0.3 s after the save)\n  /w/App.tsx:3: error: Unexpected token")

    def test_what_nobody_saw_is_not_on_the_phone(self):
        for what in (dict(state='sent', anew=None, on_page=None), dict(state='same')):
            said = self.says(**what)
            self.assertNotIn('on the phone', said)
            self.assertNotIn('kept its state', said.replace('shows an error or lost its state', ''))
            self.assertIn('App.tsx', said)


if __name__ == '__main__':
    unittest.main()
