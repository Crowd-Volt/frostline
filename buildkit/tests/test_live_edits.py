"""One save after the other, with an engine that only answers: what is said of each, what goes with the next one, and whether the live app may stay when a build has finished."""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from on_time import Timed
from support import load

flb = load('flb')
edits, carry, door = (flb.ours('live.' + name) for name in ('edits', 'carry', 'door'))


class Engine:
    """The engine's answers, in the order of ANSWERS; ASKED holds the files of each question."""

    def __init__(self, files):
        self.names = [str(f) for f in files]
        self.answers = []
        self.asked = []
        self.live = 1
        self.no = None
        self.began = None
        self.late = []
        self.same = False

    def holds(self, files):
        return list(files) if self.same else []

    def base(self, log, root, began=None):
        self.began = began
        return dict(modules=2, live=self.live, unknown=self.late)

    def files(self):
        return self.names

    def try_redraw(self, door):
        return self.no

    def warm(self):
        pass

    def stop(self):
        pass

    def show(self, files, door, save=0):
        self.asked.append([Path(f).name for f in files])
        said = self.answers.pop(0) if self.answers else {}
        if 'wait' in said:
            said['wait'].wait(5)
        return dict(dict(verdict='shown', changed=['M.f'], waiting=[]), **{k: v for k, v in said.items() if k != 'wait'})


class Saves(Timed):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.a, self.b = self.root / 'A.swift', self.root / 'B.swift'
        for f in (self.a, self.b):
            f.write_text('one')
            os.utime(f, (1, 1))
        self.said, self.news = [], threading.Condition()
        self.live = edits.Live(object(), self.root / 'state', self.tell, poll=0.005)
        self.addCleanup(self.live.close)
        self.live.engine = self.engine = Engine([self.a, self.b])
        self.live.door.wait = lambda seconds: True
        self.live.started('log', self.root, 5)
        self.assertEqual(self.said, [dict(state='on', id=0, modules=1, of=2)])
        self.said.clear()

    def tell(self, what):
        with self.news:
            self.said.append(what)
            self.news.notify_all()

    def wait(self, *states):
        with self.news:
            self.assertTrue(self.news.wait_for(lambda: [s['state'] for s in self.said][-len(states) :] == list(states), 20), self.said)
        return self.said[-1]

    def save(self, file, *words, **answer):
        with self.news:
            self.said.clear()
        self.engine.answers.append(answer)
        self.time = getattr(self, 'time', 10) + 1
        new = self.root / 'new'
        new.write_text('x%d' % self.time)
        os.utime(new, (self.time, self.time))
        os.replace(new, file)
        return self.wait('working', *words)

    def test_a_save_that_is_shown(self):
        said = self.save(self.a, 'shown')
        self.assertEqual(
            {k: said[k] for k in ('id', 'files', 'changed', 'waiting', 'unfinished')}, dict(id=1, files=[str(self.a)], changed=['M.f'], waiting=[], unfinished=True)
        )
        self.assertGreaterEqual(said['seconds'], 0)

    def test_a_file_that_is_written_again_as_it_was_is_no_save(self):
        """The script of a scheme does that in each build"""
        self.save(self.a, 'shown')
        self.engine.same = True
        heard, before = len(self.said), self.live.number
        os.utime(self.a, (5, 5))
        self.assertTrue(self.live.keeps([self.a], 2), 'the live app has all of it')
        os.utime(self.b, (5, 5))
        self.assertTrue(self.live.keeps([self.b], 2), 'one that was never saved too')
        self.assertEqual((len(self.said), self.live.number, len(self.engine.asked)), (heard, before, 1))
        self.engine.same = False
        self.assertEqual(self.save(self.a, 'refused', verdict='refused', reason='x')['id'], before + 1)
        self.engine.same = True
        os.utime(self.a, (9, 9))
        self.assertEqual(self.wait('working', 'shown')['id'], before + 2, 'after a word that was not good, the person hears again')

    def test_the_three_other_words(self):
        said = self.save(self.a, 'waiting', verdict='waiting', waiting=[dict(id=3)], anew=['P.n'], inside=['P'], compile_ms=4)
        self.assertEqual((said['waiting'], said['anew'], said['inside'], said['ms']), ([dict(id=3)], ['P.n'], ['P'], dict(compile=4)))
        self.assertEqual({k: self.save(self.a, 'refused', verdict='refused', reason='new state')[k] for k in ('reason',)}, dict(reason='new state'))
        self.assertEqual(self.save(self.a, 'error', verdict='error', errors=[dict(line=3)])['errors'], [dict(line=3)])

    def test_what_is_not_in_the_app_goes_with_the_next_save(self):
        self.save(self.a, 'refused', verdict='refused', reason='x')
        self.save(self.b, 'error', verdict='error', errors=[])
        self.save(self.b, 'shown')
        self.save(self.a, 'shown')
        self.assertEqual(self.engine.asked, [['A.swift'], ['A.swift', 'B.swift'], ['A.swift', 'B.swift'], ['A.swift']])

    def test_the_finished_app_may_wait_only_when_the_live_one_has_everything(self):
        self.assertFalse(self.live.keeps([self.a], 0.05), 'nothing was saved: the build was asked for by something else')
        self.save(self.a, 'shown')
        self.assertTrue(self.live.keeps([self.a], 1))
        self.assertFalse(self.live.keeps([self.a, self.root / 'Assets'], 0.05), 'only the build knows this file')
        self.save(self.a, 'waiting', verdict='waiting', waiting=[dict(id=1)])
        self.assertTrue(self.live.keeps([self.a], 1))
        self.save(self.b, 'refused', verdict='refused', reason='x')
        self.assertFalse(self.live.keeps([self.a], 1))

    def test_nobody_waits_for_a_file_that_only_the_build_knows(self):
        """A picture, a table of words: half a minute went by after each such save before the finished app was shown."""
        start = time.monotonic()
        self.assertFalse(self.live.keeps([self.root / 'Assets']))
        self.assertTrue(self.live.lacks([self.a, self.root / 'Assets']))
        self.assertFalse(self.live.lacks([self.a]))
        self.save(self.a, 'shown')
        self.assertFalse(self.live.keeps([self.a, self.root / 'Assets']))
        self.assertFalse(self.live.keeps([self.b]), 'the live app never heard of that save')
        self.assertLess(time.monotonic() - start, 5)

    def test_what_was_saved_while_the_app_was_being_built_is_a_save(self):
        """Nobody knows whether the app has it. It was in no save, so the next real build waited a minute for it, and nothing said that the picture may lack
        it."""
        self.live.off(None)
        self.engine.late = [str(self.a)]
        self.engine.answers.append(dict(verdict='refused', reason='A.swift was saved while the app was being built'))
        self.said.clear()
        self.live.started('log', self.root, 1)
        self.assertEqual(self.wait('on', 'working', 'refused')['files'], [str(self.a)])
        self.assertTrue(self.live.lacks())
        start = time.monotonic()
        self.live.rest([self.a])
        self.assertLess(time.monotonic() - start, 5)
        self.assertFalse(self.live.keeps([self.a]))

    def test_a_build_that_ends_before_the_engine_waits_for_it(self):
        go = threading.Event()
        self.engine.answers.append(dict(wait=go))
        self.a.write_text('new')
        self.wait('working')
        threading.Timer(0.05, go.set).start()
        self.assertTrue(self.live.keeps([self.a], 5))
        go = threading.Event()
        self.engine.answers.append(dict(wait=go, verdict='refused', reason='x'))
        self.b.write_text('new')
        self.wait('working')
        threading.Timer(0.05, go.set).start()
        self.assertFalse(self.live.keeps([self.b], 5))

    def test_the_real_build_waits_for_the_live_edit_and_for_a_pause(self):
        def rested(*files, quiet=0.3):
            start = time.monotonic()
            self.live.rest(files, quiet=quiet, seconds=3)
            return time.monotonic() - start

        def write(file):
            file.write_text(str(time.time()))

        go = threading.Event()
        self.engine.answers.append(dict(wait=go))
        write(self.a)
        threading.Timer(0.4, go.set).start()
        self.assertGreater(rested(self.a), 0.35)
        self.assertEqual(self.said[-1]['state'], 'shown')
        self.said.clear()
        write(self.a)
        self.wait('working', 'shown')
        threading.Timer(0.2, write, [self.b]).start()
        self.assertGreater(rested(self.a, quiet=0.7), 0.75, 'the second save starts the pause anew')
        self.assertLess(rested(self.a, self.root / 'Assets'), 0.1, 'only the build knows this file')
        self.engine.answers.append(dict(verdict='refused', reason='x'))
        write(self.a)
        self.wait('working', 'refused')
        self.assertLess(rested(self.a), 0.4, 'only the build shows it: no long wait')

    def test_a_new_file_that_flb_sees_first_is_waited_for(self):
        """flb took it for a file that only the build knows, and began. Then the live engine saw it, a save newer than the build: the finished app of that build
        was an old one, and no other came."""
        self.live.poll = 0.3
        time.sleep(0.02)
        new = self.root / 'New.swift'
        new.write_text('new')
        self.engine.names.append(str(new))
        self.live.rest([new], quiet=0.1, seconds=5)
        self.assertEqual((self.live.number, self.said[-1]['state']), (1, 'shown'))
        self.assertTrue(self.live.keeps([new], 1))

    def test_a_save_that_flb_sees_first_is_not_in_the_app_yet(self):
        self.save(self.a, 'shown')
        self.live.poll = 0.3
        time.sleep(0.02)
        self.engine.answers.append(dict(verdict='refused', reason='x'))
        self.a.write_text('new')
        self.assertFalse(self.live.keeps([self.a], 5), 'the word of the save before does not count for this one')

    def test_an_app_that_goes_while_flb_asks_does_not_stay(self):
        """What was shown last was right, and then the app ended or another one took its place: the word was about the app before."""
        self.save(self.a, 'shown')
        self.live._seen = lambda files: self.live.off(None) or True
        self.assertIs(self.live.good, True)
        self.assertFalse(self.live.keeps([self.a], 1))

    def test_an_answer_for_the_app_before_says_nothing_about_this_one(self):
        """The engine was still at work on a save when flb started another app: that this save is in the app was true of the last one."""
        go = threading.Event()
        self.engine.answers.append(dict(wait=go))
        self.a.write_text('new')
        self.wait('working')
        self.said.clear()
        self.live.off(None)
        before = dict(self.live.saves)
        go.set()
        time.sleep(0.1)
        self.assertEqual((self.said, self.live.good, self.live.saves), ([], None, before))
        self.assertFalse(self.live.keeps([self.a], 0.1))

    def test_nothing_waits_for_an_app_that_is_gone(self):
        def rested(*files):
            start = time.monotonic()
            self.live.rest(files, quiet=0.3, seconds=3)
            return time.monotonic() - start

        self.live.off(None)
        self.assertLess(rested(self.a), 0.1)

    def test_a_picture_that_was_known_to_lack_something_is_no_wrong_one(self):
        """The body of the app's own struct runs only when the app starts. flb said so at the save, and then in capital letters that its picture was wrong."""
        old = [[['From a pod', 0, 0, 9, 9]]] * 2
        new = [[['Out of a pod', 0, 0, 9, 9]]] * 2
        self.live.engine.waiting = lambda: [dict(part='ShelfApp.body', when='this block runs'), dict(part='Row.body', when='the button is pressed', acts=True)]
        self.assertEqual(self.live.missing(), ['ShelfApp.body'])
        self.live.compare(old, new, None, self.live.missing())
        self.assertEqual((self.said[-1]['state'], self.live.count['differs']), ('replaced', 0))
        self.assertRegex(self.said[-1]['why'], "ShelfApp.body had not run in the live one. Now it has: only the live app shows: 'From a pod'; only the finished app shows: 'Out of a pod'")
        self.live.compare(old, old, None, ['ShelfApp.body'])
        self.assertEqual(self.said[-1]['state'], 'confirmed')
        self.live.compare(old, new, None, [])
        self.assertEqual(self.said[-1]['state'], 'differs')

    def test_after_another_start_nothing_of_the_last_app_counts(self):
        self.save(self.a, 'refused', verdict='refused', reason='x')
        self.live.off(None)
        self.assertFalse(self.live.keeps([self.a]))
        self.live.started('log', self.root, 9)
        self.assertEqual(self.engine.began, 9)
        self.save(self.b, 'shown')
        self.assertEqual(self.engine.asked[-1], ['B.swift'])

    def test_a_save_in_the_moment_of_another_start_is_seen(self):
        """The thread that watched for the app before took it for its own, and nobody told of it."""
        self.live.off(None)
        self.live.poll = 0.1
        self.live.started('log', self.root, 9)
        time.sleep(0.02)
        self.live.off(None)
        self.live.poll = 0.25
        self.live.started('log', self.root, 9)
        self.said.clear()
        self.a.write_text('new')
        self.wait('working', 'shown')
        self.assertEqual(self.engine.asked, [['A.swift']])

    def test_a_save_while_the_engine_reads_the_files_is_seen(self):
        real = self.engine.try_redraw
        self.engine.try_redraw = lambda door: self.a.write_text('new') and real(door)
        self.live.off(None)
        self.live.started('log', self.root, 9)
        self.wait('working', 'shown')
        self.assertEqual(self.engine.asked, [['A.swift']])

    def test_the_second_file_of_one_save_goes_along(self):
        """An agent saves two files at once. The second one came while flb gave the first a moment to be written to its end: its new time was noted, and nobody
        told the engine. The live app lacked that file for good, and flb said that what one sees is right."""
        real, late = self.live._stamps, [self.b]

        def stamps():
            now = real()
            if now[str(self.a)] != 1_000_000_000 and late:
                late.pop().write_text('new')
            return now

        self.live._stamps = stamps
        self.a.write_text('new')
        self.assertEqual(self.wait('working', 'shown')['files'], [str(self.a), str(self.b)])
        self.assertEqual(self.engine.asked, [['A.swift', 'B.swift']])

    def test_nothing_is_said_of_a_save_while_a_newer_one_is_there(self):
        """Two files written one after the other, the second more than 30 ms later, for the disk was busy. flb said "What you see is right"
        of the first, a second before it had looked at the other one. A mistake that only the missing file makes was told too."""
        for word in ('shown', 'error', 'refused'):
            with self.news:
                self.said.clear()
            go = threading.Event()
            self.engine.asked.clear()
            self.engine.answers.append(dict(wait=go, verdict=word, errors=[], reason='x'))
            self.a.write_text('new ' + word)
            self.wait('working')
            self.b.write_text('new ' + word)
            self.live._shorter([])
            go.set()
            said = self.wait('working', 'working', 'shown')
            self.assertEqual((said['files'], self.engine.asked), ([str(self.a), str(self.b)], [['A.swift'], ['A.swift', 'B.swift']]))
            self.assertTrue(self.live.keeps([self.a, self.b], 1))

    def test_nobody_knows_what_the_app_runs(self):
        self.engine.answers.append(dict(verdict='lost', reason='the app is gone'))
        self.a.write_text('new')
        self.assertEqual(self.wait('working', 'off')['reason'], 'the app is gone')
        self.assertFalse(self.live.keeps([self.a]))
        self.b.write_text('new')
        time.sleep(0.05)
        self.assertEqual(self.said[-1]['state'], 'off', 'nobody listens any more')

    def test_why_an_app_takes_no_live_edits(self):
        for set_, why in (
            (lambda: setattr(self.engine, 'live', 0), 'no module'),
            (lambda: setattr(self.engine, 'no', 'this iOS has no X'), 'this iOS has no X'),
            (lambda: setattr(self.live.door, 'wait', lambda s: False), 'did not answer'),
        ):
            self.live.off(None)
            self.engine.live, self.engine.no = 1, None
            set_()
            self.live.started('log', self.root, 1)
            self.assertIn(why, self.wait('off')['reason'])
            self.assertFalse(self.live.keeps([self.a]))

    def test_an_app_that_cannot_carry_the_helper_starts_as_it_is(self):
        app = self.root / 'X.app'
        self.live.tools = type('T', (), dict(library=lambda _, sdk: self.a))()

        def cannot(*_):
            raise carry.CannotCarry('its program is not a thin 64-bit one')

        real, carry.copy = carry.copy, cannot
        self.addCleanup(setattr, carry, 'copy', real)
        self.assertEqual(self.live.on(app, 'sdk'), app)
        self.assertIn('X.app cannot take live edits: its program is not', self.wait('off')['reason'])

    def test_the_list_gets_shorter_by_itself(self):
        self.save(self.a, 'waiting', verdict='waiting', waiting=[dict(id=1), dict(id=2)])
        self.live._shorter([dict(id=2)])
        self.assertEqual(self.said[-1], dict(state='waiting', id=1, waiting=[dict(id=2)], unfinished=True))
        self.live._shorter([dict(id=2, acts=True)])
        self.assertEqual(self.said[-1]['state'], 'shown', 'the rest is a button')
        self.live._shorter([])
        self.assertEqual(self.said[-1]['state'], 'shown')
        self.live.off(None)
        n = len(self.said)
        self.live._shorter([])
        self.assertEqual(len(self.said), n)

    def test_who_cannot_tell_says_touched(self):
        self.live.door.load = lambda image: dict(touches=0)
        self.assertFalse(self.live.touched())
        self.live.door.load = lambda image: dict(touches=2)
        self.assertTrue(self.live.touched())

        def gone(image):
            raise door.Gone('x')

        self.live.door.load = gone
        self.assertTrue(self.live.touched())
        self.live.door.load = lambda image: {}
        self.assertTrue(self.live.touched())


if __name__ == '__main__':
    unittest.main()
