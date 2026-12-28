"""A save of JavaScript is over when the app has drawn it and the screen has shown it, never when Metro says that it is bundled."""
import os
import time
import types
import unittest
from unittest.mock import patch

from js_support import Follow, heard, inspector, refresh


class Saves(Follow):
    def test_shown_when_the_app_has_drawn_and_not_when_metro_is_done(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.wait('working')
        time.sleep(0.2)
        self.assertEqual([s['state'] for s in self.said], ['working'], 'Metro is done, the phone is not')
        self.metro.drawn(7)
        said = self.wait('working', 'shown')
        self.assertEqual((said['changed'], said['files'], said['anew'], said['on_page'], said['new_picture']), (['App.tsx'], [str(self.a)], [], True, True))
        self.assertLess(said['seconds'], 2)

    def test_the_app_can_be_faster_than_metros_word_to_flb(self):
        self.save(self.a)
        self.metro.drawn(7)
        time.sleep(0.1)
        self.assertEqual(self.said, [])
        self.metro.update(m7='App.tsx')
        self.wait('working', 'shown')

    def test_two_saves_of_one_file_need_the_second_one_drawn(self):
        """What the app says about the first save comes when the second one is on its way already: it proves nothing for that."""
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.wait('working')
        self.a.write_text('again')
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        time.sleep(0.05)
        self.metro.drawn(7)
        time.sleep(0.2)
        self.assertEqual([s['state'] for s in self.said], ['working'])
        self.metro.ran(7)
        time.sleep(0.1)
        self.metro.app(k='drawn', evals=1, roots=[])
        time.sleep(0.1)
        self.assertEqual([s['state'] for s in self.said], ['working'], 'the frame of the first save')
        self.metro.draw()
        self.wait('working', 'shown')

    def test_a_file_that_is_saved_again_while_flb_looks_at_the_screen(self):
        """The picture is of the text before."""

        def screen():
            if not looked:
                looked.append(1)
                self.a.write_text('newer')
            return time.time()

        looked = []
        self.screen = screen
        self.save(self.a)
        time.sleep(0.05)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        time.sleep(0.4)
        self.assertEqual(([s['state'] for s in self.said], looked), (['working'], [1]))
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        self.wait('working', 'shown')

    def test_a_save_while_the_app_begins_again_waits_for_its_own_update(self):
        self.metro.again()
        time.sleep(0.05)
        still = time.time() + 0.02
        self.screen = lambda: still
        time.sleep(0.1)
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.85)
        self.assertNotIn('shown', [s['state'] for s in self.said])
        self.metro.update(m7='App.tsx')
        said = self.wait('shown', seconds=3)
        self.assertIn('reloaded', said['restarted'])
        self.assertEqual((said['changed'], len(self.metro.brought)), (['App.tsx'], 1))

    def test_metro_at_work_on_such_a_save_is_waited_for(self):
        self.metro.again()
        time.sleep(0.05)
        still = time.time() + 0.02
        self.screen = lambda: still
        time.sleep(0.1)
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.03)
        self.metro.start()
        time.sleep(1.5)
        self.assertNotIn('shown', [s['state'] for s in self.said])
        self.metro.update(start=False, m7='App.tsx')
        self.assertEqual(self.wait('shown', seconds=3)['changed'], ['App.tsx'])

    def test_a_newer_file_that_metro_never_named_holds_nothing_up_for_long(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.wait('working')
        self.b.write_text('two')
        self.r.saved([self.b], os.stat(self.b).st_mtime)
        time.sleep(0.05)
        self.metro.drawn(7)
        self.wait('shown')

    def test_an_error_of_the_text_before_is_not_one_of_the_mend(self):
        self.metro.places = {4: dict(file=str(self.a), lineNumber=2, column=0)}
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.wait('working')
        self.a.write_text('mended')
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.ran(7)
        self.metro.thrown('Error', 'no', 4)
        self.metro.ran(7)
        self.metro.draw()
        self.wait('working', 'shown')
        time.sleep(0.5)
        self.assertEqual([s['state'] for s in self.said], ['working', 'shown'])

    def test_the_apps_word_overtakes_metros_on_the_way_to_flb(self):
        """It is one save, and the app has run it once."""
        at = self.save(self.a)
        self.r.saved([self.a], at)
        self.wait('working')
        self.metro.drawn(7)
        time.sleep(0.1)
        self.metro.update(m7='App.tsx')
        self.assertEqual(self.wait('working', 'shown')['changed'], ['App.tsx'])
        time.sleep(0.5)
        self.assertEqual([s['state'] for s in self.said], ['working', 'shown'])

    def test_what_metro_sent_to_flb_alone_is_brought_to_the_app_before_it_is_on_the_phone(self):
        """The app has fetched its bundle and does not listen yet: Metro sends the save to flb, and to nobody else. The page shows the older text, for good."""
        self.restart()
        self.metro.takes = False
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.05)
        self.metro.update(m7='App.tsx')
        time.sleep(1.3)
        self.assertEqual([s['state'] for s in self.said], ['working'])
        self.assertTrue(self.metro.brought)
        self.metro.drawn(7)
        said = self.wait('working', 'shown')
        self.assertEqual(said['changed'], ['App.tsx'])
        self.assertIn('reloaded', said['restarted'])

    def test_it_is_brought_once_and_a_later_save_goes_the_usual_way(self):
        self.restart()
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.05)
        self.metro.update(m7='App.tsx')
        said = self.wait('working', 'shown', seconds=3)
        self.assertEqual((said['changed'], self.metro.brought), (['App.tsx'], [[(7, 'http://h/App.tsx')]]))
        self.assertLess(said['seconds'], 1.2)
        time.sleep(3)
        self.save(self.b)
        time.sleep(0.03)
        self.metro.update(m8='words.ts')
        self.metro.drawn(8)
        self.assertNotIn('restarted', self.wait('working', 'shown'))
        self.assertEqual(len(self.metro.brought), 1)

    def test_what_the_app_took_before_the_file_had_run_is_on_its_first_page(self):
        """The app listens to Metro a moment before it comes to that file. It puts the newer text in the place of the older one, and React has nothing to
        refresh."""
        was = self.metro.evaluated
        begun = [True]
        self.metro.evaluated = lambda words: begun[0] if 'on[m.verboseName]' in words else was(words)
        self.restart()
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.05)
        self.metro.update(m7='App.tsx')
        time.sleep(0.02)
        self.metro.ran(7)
        said = self.wait('working', 'shown', seconds=3)
        self.assertEqual((said['changed'], said['on_page']), (['App.tsx'], True))
        self.assertIn('reloaded', said['restarted'])
        begun[0] = False
        self.restart()
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.05)
        self.metro.update(m7='App.tsx')
        time.sleep(0.02)
        self.metro.ran(7)
        self.assertIn('reloaded', self.wait('working', 'later', seconds=3)['restarted'])

    def test_what_the_app_took_at_its_own_place_and_flb_never_heard_of(self):
        self.restart(0.2)
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.25)
        self.metro.evals += 1
        self.metro.app(k='took', all=[['91', self.metro.evals, 'App.tsx']])
        self.metro.draw()
        said = self.wait('working', 'shown', seconds=3)
        self.assertEqual((said['changed'], self.reloads()), (['App.tsx'], 0))
        self.assertIn('reloaded', said['restarted'])
        self.assertLess(said['seconds'], 1.2)

    def test_a_question_between_two_javascripts_is_never_answered(self):
        """flb waited five seconds for that answer."""
        send, lost = self.metro.send, []

        def lossy(c, what):
            if 'id' in what and len(lost) < 1:
                lost.append(what)
                return
            send(c, what)

        self.restart(0.1)
        began = time.time()
        self.metro.send = lossy
        self.wait('shown', seconds=4)
        self.assertEqual(len(lost), 1)
        self.assertLess(time.time() - began, 2.5)

    def test_a_question_about_the_page_that_is_lost_is_asked_again_soon(self):
        """The app begins again twice in a row, and what flb asks between the two is never answered: it waited three seconds each time."""
        send = self.metro.send
        lost = []
        was = self.metro.evaluated
        page = [0]

        def evaluated(words):
            if 'getFiberRoots(id)' in words:
                page[0] += 1
            return was(words)

        def lossy(c, what):
            if 'id' in what and page[0] == 1 and not lost:
                lost.append(what)
                return
            send(c, what)

        self.metro.evaluated = evaluated
        self.restart(0.1)
        began = time.time()
        self.metro.send = lossy
        self.wait('shown', seconds=6)
        self.assertEqual(len(lost), 1)
        self.assertLess(time.time() - began, 2.6)

    def test_the_second_word_about_a_restart_keeps_what_came_since_the_first(self):
        self.restart(0.4)
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        time.sleep(0.03)
        self.metro.send(self.metro.debug, dict(method='Runtime.executionContextsCleared'))
        said = self.wait('working', 'shown', seconds=3)
        self.assertEqual((said['changed'], len(self.metro.brought)), (['App.tsx'], 1))

    def test_what_is_missing_is_handed_over_before_the_page_is_there(self):
        """Then the page begins with it, and nobody sees the older text first."""
        up, was = [False], self.metro.evaluated
        self.metro.evaluated = lambda words: up[0] if 'getFiberRoots(id)' in words else was(words)
        self.restart(0.1)
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        time.sleep(0.4)
        self.assertEqual((len(self.metro.brought), [s['state'] for s in self.said]), (1, ['working']))
        up[0] = True
        there = time.time()
        self.screen = lambda: there + 0.05
        self.assertEqual(self.wait('working', 'shown', seconds=2)['changed'], ['App.tsx'])
        self.assertEqual(len(self.metro.brought), 1)

    def test_what_metro_sends_a_moment_after_a_restart_is_brought_soon(self):
        """The page is there and told, and the app has still not come to its place at Metro."""
        self.restart()
        self.wait('shown', seconds=3)
        began = time.time()
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        said = self.wait('working', 'shown', seconds=3)
        self.assertLess(time.time() - began, 3, 'and not when flb asks again')
        self.assertNotIn('restarted', said)

    def test_a_page_that_moves_by_itself_is_not_waited_for_long(self):
        there = self.restart()
        self.screen = time.time
        self.wait('shown', seconds=4)
        self.assertTrue(1.9 < time.time() - there < 3.2, time.time() - there)

    def test_an_app_that_hangs_after_a_restart_ends_the_save(self):
        """The text that it began with never comes to an end (`while (true) {}`), so it answers nothing, and flb said nothing for good."""
        self.restart(0.1)
        time.sleep(0.15)
        was = self.metro.evaluated
        call = inspector.App.run

        def hangs(app, words, seconds=5):
            if 'bring(' in words or 'getFiberRoots(id)' in words:
                time.sleep(0.2)
                raise inspector.Gone('not answered')
            return call(app, words, seconds)

        with patch.object(inspector.App, 'run', hangs):
            self.save(self.a)
            time.sleep(0.03)
            self.metro.update(m7='App.tsx')
            self.assertIn('has not answered', self.wait('refused', seconds=25)['reason'])
        self.assertIsNotNone(self.r.token)
        self.metro.evaluated = was
        self.save(self.b)
        time.sleep(0.03)
        self.metro.update(m8='words.ts')
        self.wait('shown', seconds=5)
        self.assertEqual([n for n, _ in self.metro.brought[-1]], [7, 8], 'what it missed comes with the next save')

    def test_the_save_after_one_that_hung_is_followed_when_flb_sees_it_before_metro(self):
        """It takes over what the one before owes, and had no time of sending yet: flb's thread ended there with a TypeError, and nobody said a word for
        good."""
        self.restart(0.1)
        time.sleep(0.15)
        call = inspector.App.run

        def hangs(app, words, seconds=5):
            if 'bring(' in words or 'getFiberRoots(id)' in words:
                time.sleep(0.2)
                raise inspector.Gone('not answered')
            return call(app, words, seconds)

        with patch.object(inspector.App, 'run', hangs):
            self.save(self.a)
            time.sleep(0.03)
            self.metro.update(m7='App.tsx')
            self.wait('refused', seconds=25)
        had = len(self.metro.brought)
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.4)
        self.assertEqual(len(self.metro.brought), had, 'the text that hung does not go to the app alone')
        self.metro.update(m7='App.tsx')
        self.assertEqual(self.wait('shown', seconds=5)['changed'], ['App.tsx'])
        at = self.save(self.b)
        self.r.saved([self.b], at)
        time.sleep(0.03)
        self.metro.update(m8='words.ts')
        self.wait('shown', seconds=5)

    def test_an_app_that_hangs_in_the_text_it_begins_with(self):
        """`while (true) {}` in the bundle that the app has asked for itself. flb called that a page that is not there, or said nothing for a minute when the
        hook had not got in before it."""
        run = inspector.App.run

        def no_page(app, words, seconds=5):
            if words == '1' or 'getFiberRoots(id)' in words:
                time.sleep(0.05)
                raise inspector.Gone('not answered')
            return run(app, words, seconds)

        with patch.object(refresh.Refresh, 'HANGS_S', 1), patch.object(inspector.App, 'run', no_page):
            self.restart(0.1)
            self.assertIn('has not answered', self.wait('refused', seconds=5)['reason'])
        self.said.clear()

        def nothing(app, method, seconds=5, **params):
            time.sleep(0.05)
            raise inspector.Gone('not answered')

        with patch.object(refresh.Refresh, 'HANGS_S', 1), patch.object(inspector.App, 'call', nothing):
            self.metro.again()
            self.assertIn('has not answered', self.wait('refused', seconds=5)['reason'])
        self.assertIsNotNone(self.r.token)

    def test_an_app_that_needs_as_long_as_it_did_before_does_not_hang(self):
        """While it runs through its bundle it can answer nothing, so one that needs long looks like one that hangs. flb knows how long this app has needed."""
        for hooked in (False, True):
            with self.subTest(hooked=hooked), patch.object(refresh.Refresh, 'HANGS_S', 0.4):
                self.said.clear()
                self.r.needed = 0.9
                self.begins(1.2, hooked)
                self.wait('shown', seconds=5)
                self.assertNotIn('refused', [s['state'] for s in self.said])

    def test_an_app_that_is_known_to_need_long_is_not_started_again_meanwhile(self):
        """flb asked an app that had answered nothing for 30 s to begin once more: one that needs 40 s never got there."""
        was = self.metro.evaluated
        self.metro.evaluated = lambda words: True if 'typeof globalThis.__d' in words else was(words)
        for needed, asked in ((2, False), (0.1, True)):
            with self.subTest(needed=needed), patch.object(refresh.Refresh, 'HANGS_S', 0.2), patch.object(refresh.Refresh, 'ASK_AGAIN_S', 0.1):
                self.r.needed = needed
                self.said.clear()
                self.begins(1.5)
                self.wait('shown', seconds=6)
                self.assertEqual('Page.reload' in self.tried, asked)

    def test_one_that_hangs_from_the_start_is_not_told_as_an_app_without_a_page_too(self):
        self.r.unseen = time.time()
        with patch.object(refresh.Refresh, 'HANGS_S', 0.4):
            self.begins(60, hooked=True)
            self.wait('refused', seconds=5)
            self.r.unseen = time.time() - 20
            time.sleep(1)
            self.assertEqual(self.said[-1]['state'], 'refused')

    def test_how_long_the_app_has_needed(self):
        was = self.metro.evaluated
        self.metro.evaluated = lambda words: 31000 if '__BUNDLE_START_TIME__' in words else was(words)
        self.r.before()
        self.r.started()
        time.sleep(0.2)
        self.assertEqual((self.r.needed, self.r._long()), (31, 62))
        self.metro.evaluated = was
        self.assertEqual(self.r.app.runs_for(), 0, 'an app that does not say it')
        self.r.needed = 0
        self.assertEqual(self.r._long(), refresh.Refresh.HANGS_S)
        self.restart(0.8)
        self.wait('shown', seconds=5)
        self.assertTrue(0.7 < self.r.needed < 2, self.r.needed)

    def test_an_app_that_comes_after_it_was_told_as_hanging(self):
        """It has only needed longer than ever before. It was refused then, and flb said nothing more though the phone showed the save."""
        for hooked in (False, True):
            with self.subTest(hooked=hooked), patch.object(refresh.Refresh, 'HANGS_S', 0.4):
                self.r.needed = 0
                at = self.save(self.a)
                self.r.saved([self.a], at)
                time.sleep(0.03)
                self.metro.update(m7='App.tsx')
                time.sleep(0.05)
                self.begins(1.5, hooked)
                said = self.wait('refused', seconds=3)
                self.assertIn('its JavaScript began again', said['reason'])
                self.assertIn('frostline rn reload', said['next'])
                self.assertGreater(self.r.hung.number, 0)
                self.wait('refused', 'working', 'shown', seconds=7)
                self.assertGreater(self.said[-1]['id'], said['id'])
                self.assertIsNone(self.r.hung)
                time.sleep(0.6)

    def test_the_save_after_one_that_hung_as_it_began(self):
        """What came since the JavaScript began is owed, flb sees the next save before Metro does, and the app is there in that moment: no time of sending is
        there yet, and flb's thread ended with a TypeError."""
        with patch.object(refresh.Refresh, 'HANGS_S', 0.4), patch.object(refresh.Refresh, 'SILENT_S', 0.8):
            self.begins(1.2)
            time.sleep(0.1)
            self.save(self.a)
            self.metro.update(m7='App.tsx')
            self.wait('refused', seconds=3)
            self.assertTrue(self.r.owed)
            at = self.save(self.b)
            self.r.saved([self.b], at)
            said = self.wait('shown', seconds=6)
        self.assertEqual([n for n, _ in self.metro.brought[-1]], [7])
        self.assertIsNotNone(self.r.token)
        self.assertEqual(self.r.number, said['id'])

    def test_what_is_handed_over_has_a_time_of_beginning(self):
        """The save that takes over what is owed is told by what the app draws since it began."""
        save = heard.Save(5, {str(self.b): 1}, time.time())
        save.codes = [[7, 'k', 'code', 'u']]
        with patch.object(inspector.App, 'bring', return_value={'k': 1}):
            self.assertTrue(self.r._bring(save))
        self.assertTrue(save.began and save.sent)
        self.r._see(save, save.sent, [r for d in [(1, time.time(), [], False)] if save.began - 0.02 <= d[1] for r in d[2]])

    def test_an_app_that_hangs_with_a_save_of_the_first_seconds_ends_it(self):
        self.restart(0.1)
        self.wait('shown', seconds=3)
        call = inspector.App.run

        def hangs(app, words, seconds=5):
            if 'bring(' in words:
                time.sleep(0.2)
                raise inspector.Gone('not answered')
            return call(app, words, seconds)

        with patch.object(inspector.App, 'run', hangs):
            self.save(self.a)
            time.sleep(0.03)
            self.metro.update(m7='App.tsx')
            self.assertIn('has not answered', self.wait('working', 'refused', seconds=14)['reason'])

    def test_two_texts_of_one_file_in_that_time_and_the_newer_one_counts(self):
        self.restart()
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        time.sleep(0.05)
        self.save(self.a, self.b)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx', m8='words.ts')
        said = self.wait('shown', seconds=3)
        self.assertEqual((said['changed'], [n for n, _ in self.metro.brought[0]]), (['App.tsx', 'words.ts'], [7, 7, 8]))

    def test_a_save_that_another_request_took_comes_with_a_restart(self):
        """Metro gives a change to whoever asks first, also to a question for the place of an error, and says to the others only that it does not know their
        bundle any more. flb ended there, and the next save started the whole app again."""
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.1)
        self.metro.revision += 1
        self.metro.error(type='RevisionNotFoundError', message='x')
        self.reloaded()
        self.restart()
        said = self.wait('working', 'shown', seconds=3)
        self.assertEqual((said['changed'], said['files'], self.metro.brought, self.reloads()), (['App.tsx'], [str(self.a)], [], 1))
        self.assertIn('another request', said['restarted'])

    def test_such_a_save_is_named_however_long_the_restart_takes(self):
        """flb's new place at Metro was heard before the JavaScript began again, as on a phone. The mark was gone then, and flb said `the page` where it knew
        the file."""
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.1)
        self.metro.revision += 1
        self.metro.error(type='RevisionNotFoundError', message='x')
        self.reloaded()
        time.sleep(0.4)
        self.restart()
        self.assertEqual(self.wait('working', 'shown', seconds=3)['changed'], ['App.tsx'])

    def test_a_save_that_another_request_took_after_the_app_had_its_bundle(self):
        """Nobody says to flb whether the app's own request took it. So the app asks once more, and then it has it."""
        self.restart()
        at = self.save(self.a)
        self.r.saved([self.a], at)
        self.metro.revision += 1
        self.metro.error(type='RevisionNotFoundError', message='x')
        self.reloaded()
        self.assertEqual([s['state'] for s in self.said], ['working'])
        self.restart()
        said = self.wait('working', 'shown', seconds=3)
        self.assertEqual((said['changed'], self.reloads()), (['App.tsx'], 1))

    def test_a_mistake_that_is_saved_after_another_request_took_a_change(self):
        """flb's place was at a state of the bundle that is gone, so it heard nothing of the mistake: the app stood there without any JavaScript, and nobody
        said why."""
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.05)
        self.metro.evaluated = lambda words: False if words.startswith('!!') else None
        self.metro.revision += 1
        self.metro.error(type='RevisionNotFoundError', message='x')
        self.reloaded()
        self.metro.again()
        time.sleep(0.2)
        self.assertEqual(self.metro.places_taken, 2, 'the former place hears nothing more')
        self.save(self.a)
        time.sleep(0.03)
        self.metro.error(type='TransformError', filename='App.tsx', lineNumber=2, column=0, message='SyntaxError: x')
        self.assertEqual(self.wait('error', seconds=1)['errors'][0]['line'], 2)
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.reloaded(2)

    def test_the_same_is_said_only_when_the_bundle_has_not_gone_on(self):
        """Metro says that nothing is new when another request took the change a moment before."""
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.05)
        self.metro.revision += 1
        self.metro.start()
        F_sent = dict(type='update', body=dict(isInitialUpdate=False, revisionId='1', added=[], modified=[], deleted=[]))
        self.metro.send(self.metro.hot, F_sent)
        self.metro.send(self.metro.hot, dict(type='update-done'))
        self.reloaded()
        self.assertNotIn('same', [s['state'] for s in self.said])
        self.restart()
        self.assertEqual(self.wait('working', 'shown', seconds=3)['changed'], ['App.tsx'])

    def test_a_change_that_the_apps_own_request_took_costs_no_restart_later(self):
        """The app began with it, and that is told. Minutes later somebody saves a file that the app does not use: flb started the JavaScript again, and the
        state was gone."""
        self.restart()
        at = self.save(self.a)
        os.utime(self.a, (time.time() - 1, time.time() - 1))
        self.metro.revision += 1
        self.r.saved([self.a], at)
        self.wait('shown', seconds=4)
        n = self.reloads()
        time.sleep(0.7)
        at = self.save(self.b)
        self.r.saved([self.b], at)
        time.sleep(0.03)
        self.metro.update()
        said = self.wait('same', seconds=4)
        self.assertEqual((said['files'], self.reloads()), ([str(self.b)], n))

    def test_a_file_that_the_app_does_not_use_never_starts_it_again(self):
        """The mark of a change that went to another request can stand for long. A save of a file that is no part of the app cost the app its state then."""
        self.r.gap = True
        was, asked = self.metro.evaluated, []

        def evaluated(words):
            if 'names.indexOf' in words:
                asked.append(words)
                return False
            return was(words)

        self.metro.evaluated = evaluated
        at = self.save(self.b)
        self.r.saved([self.b], at)
        time.sleep(0.03)
        self.metro.update()
        said = self.wait('same', seconds=4)
        self.assertEqual((said['files'], self.reloads()), ([str(self.b)], 0))
        self.assertIn('"words.ts"', asked[0])

    def test_a_place_that_metro_has_put_back_is_left_at_once(self):
        """The next save of any file, also of one that the app does not use, got `RevisionNotFoundError` there, and flb started the JavaScript again: once in
        twenty, on the phone."""
        self.save(self.a)
        time.sleep(0.03)
        self.put_back()
        self.metro.drawn(7)
        self.wait('working', 'shown')
        time.sleep(0.2)
        self.assertEqual((self.metro.places_taken, self.r.gap), (2, False))
        time.sleep(0.5)
        self.assertEqual(self.metro.places_taken, 2)
        self.nobody_uses('words.ts')
        at = self.save(self.b)
        self.r.saved([self.b], at)
        time.sleep(0.03)
        self.metro.update()
        self.wait('same', seconds=4)
        self.assertEqual(self.reloads(), 0)
        time.sleep(0.6)
        self.metro.count = {}
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        said = self.wait('working', 'shown')
        self.assertEqual((self.reloads(), len(self.metro.brought)), (0, 1))
        self.assertLess(said['seconds'], 0.9, 'the app stood there, too, and React Native takes no other place: flb hands it the save, and at once')

    def test_an_app_that_is_put_back_as_it_begins_begins_again(self):
        """It comes to Metro 0.4 s after it began. Later it would say `Fast Refresh disconnected` on the phone, and now it has no state to lose."""
        self.restart(0.1)
        self.wait('shown', seconds=4)
        self.said.clear()
        self.save(self.a)
        time.sleep(0.03)
        self.put_back()
        self.reloaded(seconds=1)
        self.restart()
        said = self.wait('working', 'shown', seconds=4)
        self.assertEqual(said['changed'], ['App.tsx'])
        self.assertIn('lost the app', said['restarted'])
        self.assertEqual(self.reloads(), 1)

    def test_flb_comes_to_metro_when_it_is_not_at_work(self):
        """It would put the app back itself."""
        self.metro.start()
        time.sleep(0.05)
        self.r._listen_anew()
        time.sleep(0.3)
        self.assertEqual(self.metro.places_taken, 1)
        self.metro.send(self.metro.hot, dict(type='update-done'))
        time.sleep(0.2)
        self.assertEqual(self.metro.places_taken, 2)
        self.metro.start()
        time.sleep(0.05)
        self.r._listen_anew()
        time.sleep(1)
        self.assertEqual(self.metro.places_taken, 2)
        time.sleep(1.3)
        self.assertEqual(self.metro.places_taken, 3, 'it does not wait for good')

    def test_a_new_place_that_is_heard_before_the_word_to_the_former_one(self):
        """They come through two sockets. flb took it for a change that went to somebody else, and that mark stood until a save brought nothing new."""
        former = self.metro.hot
        self.metro.revision += 1
        self.r._listen_anew()
        time.sleep(0.1)
        self.assertTrue(self.r.gap)
        self.save(self.a)
        code = self.metro.code(7, 'App.tsx')
        self.metro.send(former, dict(type='update-start', body=dict(isInitialUpdate=False)))
        self.metro.send(
            former, dict(type='update', body=dict(isInitialUpdate=False, revisionId=str(self.metro.revision), added=[], deleted=[], modified=[dict(module=[7, code], sourceURL='http://h/App.tsx')]))
        )
        self.metro.drawn(7)
        self.wait('working', 'shown')
        self.assertFalse(self.r.gap)

    def test_a_change_that_went_to_somebody_else_stays_missing(self):
        """The former place says a second change only. What the first one was, nobody has said."""
        self.r._metro(dict(type='update', body=dict(isInitialUpdate=False, revisionId='1', added=[], modified=[], deleted=[])), time.time(), self.r.hot)
        former = self.r.hot
        self.r.leap = '5'
        self.r.gap = True
        with patch.object(self.r, '_listen_anew'), patch.object(self.r, '_judge'):
            self.r._metro(dict(type='error', body=dict(type='RevisionNotFoundError', message='x')), time.time(), former)
            self.r._metro(
                dict(type='update', body=dict(isInitialUpdate=False, revisionId='5', added=[], deleted=[], modified=[dict(module=[7, self.metro.code(7, 'App.tsx')], sourceURL='u')])),
                time.time(),
                former,
            )
        self.assertTrue(self.r.gap)

    def test_a_save_of_an_unused_file_at_a_place_that_is_gone(self):
        """Metro says only that this place is at a state that is gone, and mostly before flb has seen the file itself."""
        self.nobody_uses('words.ts')
        for first in (True, False):
            with self.subTest(metro_first=first):
                at = self.save(self.b)
                first or self.r.saved([self.b], at)
                time.sleep(0.03)
                self.metro.error(type='RevisionNotFoundError', message='x')
                time.sleep(0.15)
                first and self.r.saved([self.b], at)
                self.assertEqual(self.wait('same', seconds=4)['files'], [str(self.b)])
                self.assertEqual(self.reloads(), 0)
                time.sleep(0.6)

    def test_a_place_that_is_gone_and_a_save_that_nobody_has_seen(self):
        self.metro.error(type='RevisionNotFoundError', message='x')
        time.sleep(0.2)
        self.assertEqual(self.reloads(), 0)
        self.reloaded(seconds=1)

    def test_by_which_names_metro_knows_a_file(self):
        asked = []
        (self.root / 'packages').mkdir()
        (self.root / 'link').symlink_to(self.root / 'packages')
        r = refresh.Refresh(1, None, None, [self.root / 'app', self.root])
        r.app = types.SimpleNamespace(has=lambda names: asked.extend(names))
        r._used(types.SimpleNamespace(files={str(self.root / 'link' / 'a@2x.png'): 1}))
        self.assertEqual(asked, ['../link/a.png', '../packages/a.png', 'link/a.png', 'packages/a.png'])
        r.bundled = {'/x'}
        self.assertTrue(r._used(types.SimpleNamespace(files={'/x': 1})))
        self.assertEqual(len(asked), 4)

    def test_nobody_asks_for_the_place_of_an_error_that_ends_in_a_restart(self):
        asked = []
        was = inspector.ask
        with patch.object(inspector, 'ask', lambda port, path, *more: asked.append(path) or was(port, path, *more)):
            self.save(self.a)
            time.sleep(0.03)
            self.metro.update(m7='App.tsx')
            self.metro.ran(7)
            self.metro.thrown('Error', 'Rendered more hooks than during the previous render.', 4)
            self.reloaded(seconds=0.3)
        self.assertNotIn('/symbolicate', asked)


if __name__ == '__main__':
    unittest.main()
