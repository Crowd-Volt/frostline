"""Saves around a JavaScript that begins again, an app that hangs, and a Metro that has given a change to somebody else."""
import os
import socket
import threading
import time
import unittest
from unittest.mock import patch

from js_support import Follow, inspector, refresh


class Saves(Follow):
    def test_flb_takes_a_new_place_at_metro_and_hears_what_comes_there(self):
        self.restart()
        self.metro.revision += 1
        self.wait('shown', seconds=3)
        self.assertEqual(self.metro.places_taken, 2)
        time.sleep(0.6)
        self.save(self.b)
        time.sleep(0.03)
        self.metro.update(m8='words.ts')
        self.metro.drawn(8)
        self.wait('working', 'shown')
        self.assertIsNotNone(self.r.token)

    def test_a_file_that_metro_says_nothing_of_is_not_on_the_phone(self):
        with patch.object(refresh.Refresh, 'SILENT_S', 0.5):
            self.restart()
            at = self.save(self.b)
            self.r.saved([self.b], at)
            self.wait('same', seconds=4)
            shown = next(s for s in self.said if s['state'] == 'shown')
            self.assertEqual((shown['changed'], shown['files']), ([], []))
            self.assertEqual(self.said[-1]['files'], [str(self.b)])

    def test_a_file_of_the_app_that_metro_says_nothing_of_brings_one_more_restart(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        self.wait('working', 'shown')
        self.restart()
        at = self.save(self.a)
        self.r.saved([self.a], at)
        self.reloaded()
        self.assertNotIn('shown', [s['state'] for s in self.said])
        self.metro.revision += 1
        self.restart()
        said = self.wait('shown', seconds=4)
        self.assertEqual((said['changed'], self.reloads()), (['App.tsx'], 1))

    def test_one_that_is_taken_each_time_is_not_on_the_phone(self):
        self.restart(0.05)
        there, was = [0], self.metro.evaluated

        def evaluated(words):
            if words == '!!globalThis.__flbHook':
                return False
            # Saved after each request for the bundle, and taken by somebody else
            if words == inspector.HOOK.read_text():
                self.metro.revision += 1
                self.a.write_text('%s' % time.time())
                there[0] = time.time()
            return was(words)

        self.metro.evaluated = evaluated
        self.screen = lambda: there[0] + 0.03
        at = self.save(self.a)
        self.r.saved([self.a], at)
        for n in (1, 2, 3):
            self.reloaded(n)
            self.metro.again()
        self.assertIn('App.tsx was saved while', self.wait('refused', seconds=4)['reason'])
        self.assertNotIn('shown', [s['state'] for s in self.said])

    def test_an_app_that_does_not_hear_metro_is_brought_the_save(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        said = self.wait('working', 'shown', seconds=3)
        self.assertEqual(len(self.metro.brought), 1)
        self.assertGreater(said['seconds'], 1)

    def test_a_mistake_that_is_saved_while_it_begins_again(self):
        """The bundle does not compile, so no JavaScript begins. The mend is one more restart, and nobody waits for the first one."""
        self.metro.evaluated = lambda words: False if words.startswith('!!') else None
        self.metro.again()
        time.sleep(0.05)
        self.save(self.a)
        time.sleep(0.03)
        self.metro.error(type='TransformError', filename='App.tsx', lineNumber=2, column=0, message='SyntaxError: x')
        self.wait('error', seconds=1)
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.reloaded()
        there = time.time()
        self.screen = lambda: there + 0.05
        self.metro.evaluated = lambda words: True if 'getFiberRoots(id)' in words else 'on'
        said = self.wait('shown', seconds=4)
        self.assertEqual(said['changed'], ['App.tsx'])
        self.assertIn('did not compile', said['restarted'])

    def test_a_mistake_that_stands_when_it_begins_again(self):
        """It was told before the restart, so nothing about it comes after that: flb waited for a JavaScript that never began. The mend can also be the text
        from before the mistake, which is nothing new to Metro."""
        for mend in (dict(m7='App.tsx'), {}):
            at = self.save(self.a)
            self.r.saved([self.a], at)
            self.wait('working')
            self.metro.error(type='TransformError', filename='App.tsx', lineNumber=2, column=0, message='SyntaxError: %s' % len(mend))
            self.wait('working', 'error', seconds=1)
            was, n = self.metro.evaluated, self.reloads()
            self.metro.evaluated = lambda words: False if words.startswith('!!') else None
            self.metro.again()
            time.sleep(0.3)
            self.assertEqual(self.reloads(), n)
            at = self.save(self.a)
            self.r.saved([self.a], at)
            time.sleep(0.03)
            self.metro.update(**mend)
            self.reloaded(n + 1, seconds=1)
            self.metro.evaluated = was
            there = time.time()
            self.screen = lambda: there + 0.05
            self.assertIn('did not compile', self.wait('shown', seconds=4)['restarted'])
            time.sleep(0.6)

    def test_an_app_that_could_not_fetch_its_bundle_asks_again(self):
        """Seen once on a phone in some 130 restarts: the page said that it could not connect to Metro, and stayed so."""
        was = self.metro.evaluated
        self.metro.evaluated = lambda words: False if words.startswith('!!') else None
        with patch.object(refresh.Refresh, 'ASK_AGAIN_S', 0.3):
            self.r.patience = 0.3
            self.metro.again()
            time.sleep(0.2)
            self.assertEqual(self.reloads(), 0)
            self.reloaded(1, seconds=1)
            time.sleep(0.3)
            self.assertEqual(self.reloads(), 1, 'it has time to come')
            self.reloaded(2, seconds=2)
        self.metro.evaluated = was
        there = time.time()
        self.screen = lambda: there + 0.05
        self.wait('shown', seconds=3)
        self.assertEqual(self.reloads(), 2)

    def test_an_app_whose_bundle_takes_long_to_run_is_not_started_again(self):
        """A large app needs more than six seconds for its JavaScript and answers nothing meanwhile. Asked to fetch again it began from the start each time."""
        time.sleep(0.3)
        was, there = self.metro.evaluated, time.time() + 5
        hooked = []

        def evaluated(words):
            if words == '!!globalThis.__flbHook':
                return bool(hooked)
            time.sleep(max(there - time.time(), 0))
            if words == inspector.HOOK.read_text():
                hooked.append(1)
            return True if words.startswith('typeof globalThis.__d') else was(words)

        self.metro.evaluated = evaluated
        self.screen = lambda: min(time.time(), there + 0.05)
        with patch.object(refresh.Refresh, 'ASK_AGAIN_S', 1.5):
            self.metro.again()
            self.wait('shown', seconds=10)
        self.assertEqual(self.reloads(), 0)

    def test_one_mistake_is_told_once_and_again_when_it_is_saved_again(self):
        mistake = lambda: self.metro.error(type='TransformError', filename='App.tsx', lineNumber=2, column=0, message='SyntaxError: x')
        self.save(self.a)
        time.sleep(0.03)
        mistake()
        mistake()
        self.wait('working', 'error')
        time.sleep(0.2)
        self.assertEqual([s['state'] for s in self.said], ['working', 'error'])
        self.save(self.a)
        time.sleep(0.03)
        mistake()
        self.wait('working', 'error', seconds=1)

    def test_what_metro_tells_twice_is_one_update(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.revision -= 1
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        self.wait('working', 'shown', seconds=0.9)
        self.assertEqual(self.metro.brought, [])

    def test_a_thrown_value_that_is_no_error_is_named_at_the_first_line_of_the_project(self):
        """React Native makes an error of it, whose trace begins in its own files. The components above it are a trace, too."""
        self.metro.places = {
            4: dict(file='/x/node_modules/react-native/Libraries/Core/ExceptionsManager.js', lineNumber=31, column=2),
            5: dict(file='/x/node_modules/react/index.js', lineNumber=3, column=2),
            6: dict(file=str(self.a), lineNumber=9, column=4),
        }

        def throw(more, **also):
            self.save(self.a)
            time.sleep(0.03)
            self.metro.update(m7='App.tsx')
            self.metro.ran(7)
            self.metro.app(**dict(dict(k='thrown', evals=self.metro.evals, name='Error', message='only a word' + more, stack='Error: only a word\n    at x (http://h/a.bundle:4:9)'), **also))
            self.metro.draw(empty=True)
            return self.wait('working', 'error')['errors'][0]

        above = '\n    at View (http://h/a.bundle:5:9)\n    at App (http://h/a.bundle:6:9)'
        for said in (throw('\n\nThis error is located at:' + above), throw('', components=above)):
            self.assertEqual(said, dict(file=str(self.a), line=9, column=5, message='Error: only a word'))
        said = throw('')
        self.assertEqual((said['file'], said['line']), (None, None))
        self.assertIn('No line of this project is in its trace, which begins in node_modules/react-native/Libraries/Core/ExceptionsManager.js:31', said['message'])

    def test_a_part_of_the_app_that_was_loaded_later(self):
        """Metro sends its updates to the app alone, and to flb that nothing has changed."""
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.03)
        self.metro.update()
        self.metro.evals += 1
        self.metro.app(k='took', all=[['91', self.metro.evals, 'late/Page.tsx']])
        self.metro.draw()
        self.assertEqual(self.wait('working', 'shown')['changed'], ['late/Page.tsx'])

    def test_a_mistake_there(self):
        at = self.save(self.a)
        self.r.saved([self.a], at)
        time.sleep(0.03)
        self.metro.update()
        self.metro.app(k='uncompiled', evals=0, name='Error', message='TransformError SyntaxError: %s: Unexpected token (4:2)\n\n> 4 |' % self.a, stack='')
        self.assertEqual(self.wait('working', 'error')['errors'], [dict(file=str(self.a), line=4, column=3, message='Unexpected token')])

    def test_the_screen_has_to_show_a_new_picture(self):
        began = time.time()
        self.screen = lambda: began - 1 if time.time() < began + 0.35 else time.time()
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        said = self.wait('working', 'shown')
        self.assertGreater(time.time() - began, 0.34)
        self.assertTrue(said['new_picture'])

    def test_an_update_that_the_app_has_not_run_whole_is_not_shown(self):
        self.save(self.a, self.b)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx', m8='words.ts')
        self.metro.drawn(7)
        time.sleep(0.2)
        self.assertNotIn('shown', [s['state'] for s in self.said])
        self.metro.drawn(8)
        self.assertEqual(self.wait('shown')['changed'], ['App.tsx', 'words.ts'])

    def test_a_file_that_was_saved_again_while_metro_read_it_waits_for_the_next_update(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.wait('working')
        self.a.write_text('newer')
        self.metro.drawn(7)
        time.sleep(0.2)
        self.assertEqual([s['state'] for s in self.said], ['working'])
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        self.wait('shown')

    def test_flbs_own_look_at_the_files_that_comes_later_is_the_same_save(self):
        at = self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        self.wait('working', 'shown')
        self.r.saved([self.a], at)
        time.sleep(0.1)
        self.assertEqual(len(self.said), 2, self.said)

    def test_what_metro_does_not_have_is_not_in_the_app(self):
        note = self.root / 'notes.md'
        at = self.save(note)
        self.r.saved([note], at)
        self.wait('working')
        time.sleep(0.03)
        self.metro.update()
        self.assertEqual(self.wait('working', 'same')['files'], [str(note)])

    def test_state_that_begins_again_and_a_page_that_does_not_use_it(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7, anew=['Counter', 'Counter'])
        self.assertEqual(self.wait('shown')['anew'], ['Counter'])
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7, mounted=False)
        self.assertFalse(self.wait('shown')['on_page'])

    def test_a_mistake_of_writing_has_file_and_line(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.error(type='TransformError', filename='App.tsx', lineNumber=23, column=6, message='SyntaxError: %s: Expected corresponding JSX closing tag for <Text>. (23:6)\n\n> 23 | x' % self.a)
        said = self.wait('working', 'error')
        self.assertEqual((said['when'], said['errors']), ('compile', [dict(file=str(self.a), line=23, column=7, message='Expected corresponding JSX closing tag for <Text>.')]))

    def test_a_file_that_is_not_there(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.error(
            type='UnableToResolveError',
            originModulePath=str(self.a),
            errors=[dict(filename=str(self.a), lineNumber=0)],
            message='Unable to resolve module ./night from %s: \n\nNone of these files exist:\n  4 |\n\x1b[31m\x1b[1m>\x1b[22m\x1b[39m 5 | import' % self.a,
        )
        self.assertEqual(self.wait('error')['errors'], [dict(file=str(self.a), line=5, column=None, message='Unable to resolve module ./night')])

    def test_a_name_that_is_not_there_is_named_where_it_stands_and_the_mend_waits_for_the_error_page_to_go(self):
        self.metro.places = {3: dict(file=str(self.root / 'node_modules/react/index.js'), lineNumber=1, column=1), 4: dict(file=str(self.a), lineNumber=18, column=35)}
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.ran(7)
        self.metro.thrown('ReferenceError', "Property 'greting' doesn't exist\n\nThis error is located at: x", 4)
        self.metro.draw()
        said = self.wait('working', 'error')
        self.assertEqual((said['when'], said['errors']), ('run', [dict(file=str(self.a), line=18, column=36, message="ReferenceError: Property 'greting' doesn't exist")]))
        began = time.time()
        self.screen = lambda: min(time.time(), began + 0.5)
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        self.wait('working', 'shown')
        self.assertGreater(time.time(), began + 0.6)

    def test_a_page_that_react_took_down_is_not_shown(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7, empty=True)
        said = self.wait('working', 'error')
        self.assertEqual(said['when'], 'run')
        self.assertIn('React took it down', said['errors'][0]['message'])

    def test_an_error_without_a_save(self):
        self.metro.places = {4: dict(file=str(self.a), lineNumber=2, column=0)}
        self.metro.thrown('Error', 'no', 4)
        said = self.wait('error')
        self.assertEqual((said['when'], said['errors'][0]['line'], 'seconds' in said), ('run', 2, False))

    def test_other_hooks_are_no_mistake_and_the_app_begins_again(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.ran(7)
        self.metro.thrown('Error', 'Rendered more hooks than during the previous render.', 4)
        self.metro.draw()
        with self.metro.there:
            self.assertTrue(self.metro.there.wait_for(lambda: any(s.get('method') == 'Page.reload' for s in self.metro.asked), 3))
        self.metro.again()
        time.sleep(0.05)
        still = time.time()
        self.screen = lambda: still + 0.1
        said = self.wait('working', 'shown')
        self.assertLess(said['seconds'], 1)
        self.assertIn('other hooks', said['restarted'])
        self.assertNotIn('error', [s['state'] for s in self.said])

    def test_a_page_that_was_drawn_before_flb_saw_it_up_is_told_soon(self):
        """No other picture comes after it. A picture from before the restart is the old page's, and is waited out."""
        since = [0]
        self.screen = lambda: self.r.open.full[1] + since[0]

        def again():
            with self.news:
                self.said.clear()
            at = time.time()
            self.metro.again()
            return at

        self.metro.evaluated = lambda words: False if words == '!!globalThis.__flbHook' else (time.sleep(0.05), True)[1] if 'getFiberRoots(id)' in words else 'on'
        at = again()
        self.wait('shown', seconds=3)
        self.assertGreater(time.time() - at, 0.5)
        self.assertLess(time.time() - at, 1.5)
        since[0] = -3
        at = again()
        self.wait('shown', seconds=8)
        self.assertGreater(time.time() - at, 4.5)

    def test_the_second_word_about_one_restart_changes_nothing(self):
        """React Native says executionContextDestroyed and then executionContextsCleared for one restart. What the app says between the two counts, and flb goes
        on hearing it."""
        hooked, asked = [], []

        def evaluated(words):
            if words == inspector.HOOK.read_text():
                asked.append(1)
                hooked.append(1)
                return 'on'
            return bool(hooked) if words == '!!globalThis.__flbHook' else 'http://h/index.bundle' if 'SourceCode' in words else True

        self.metro.evaluated = evaluated
        self.metro.send(self.metro.debug, dict(method='Runtime.executionContextDestroyed'))
        self.wait('shown', seconds=8)
        self.assertIn('reloaded', self.said[-1]['restarted'])
        self.assertEqual(len(asked), 1)
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.ran(7)
        time.sleep(0.05)
        self.metro.again()
        time.sleep(0.05)
        self.metro.draw()
        self.wait('working', 'shown')
        self.assertEqual(self.said[-1]['restarted'] if 'restarted' in self.said[-1] else None, None)
        self.assertEqual(len(asked), 1)

    def test_a_page_that_goes_down_again_after_it_was_drawn_is_not_shown(self):
        """The page is in an error, and another file is saved. React puts the page there once more, says so, and takes it down 0.3 s later."""
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7, empty=True)
        why = self.wait('working', 'error')['errors']
        there, was = [True], self.metro.evaluated
        self.metro.evaluated = lambda words: there[0] if 'getFiberRoots(id)' in words else was(words)
        still = time.time() + 0.1
        self.screen = lambda: still
        self.save(self.b)
        time.sleep(0.03)
        self.metro.update(m8='words.ts')
        self.metro.drawn(8)
        time.sleep(0.3)
        self.assertEqual([s['state'] for s in self.said], ['working'])
        there[0] = False
        said = self.wait('working', 'error')
        self.assertEqual((said['errors'], said['when']), (why, 'run'))
        there[0] = True
        still = time.time() + 0.1
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        self.wait('working', 'shown')
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7, empty=True)
        self.wait('working', 'error')
        self.metro.evaluated = lambda words: None if 'getFiberRoots(id)' in words else was(words)
        # No answer is no word against it
        self.save(self.b)
        time.sleep(0.03)
        self.metro.update(m8='words.ts')
        self.metro.drawn(8)
        self.wait('working', 'shown')

    def test_a_restart_that_ends_in_an_error_is_not_shown(self):
        self.metro.places = {4: dict(file=str(self.a), lineNumber=9, column=0)}
        hooked = []

        def evaluated(words):
            if words == inspector.HOOK.read_text():
                hooked.append(1)
                return 'on'
            return bool(hooked) if words == '!!globalThis.__flbHook' else False if 'getFiberRoots(id)' in words else 'x'

        self.metro.evaluated = evaluated
        self.metro.send(self.metro.debug, dict(method='Runtime.executionContextDestroyed'))
        self.metro.printed('Error: no', 4)
        said = self.wait('error')
        self.assertEqual((said['errors'][0]['line'], said['errors'][0]['message']), (9, 'Error: no'))
        self.assertNotIn('shown', [s['state'] for s in self.said])

    def test_a_component_with_other_hooks_comes_in_before_it_is_shown(self):
        """React puts it on the page anew: an animation at its start still covers the new text."""
        began = time.time()
        self.screen = lambda: min(time.time(), began + 0.6)
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7, again=['Home'])
        said = self.wait('working', 'shown')
        self.assertGreater(time.time(), began + 0.7)
        self.assertEqual(said['again'], ['Home'])

    def test_a_save_between_metros_look_and_its_word_waits_for_the_next_update(self):
        """Metro has begun, the file is saved once more, then the update comes: nobody knows which of the two texts it holds."""
        self.save(self.a)
        time.sleep(0.05)
        self.metro.start()
        time.sleep(0.03)
        self.a.write_text('newer')
        self.metro.update(m7='App.tsx', start=False)
        self.metro.drawn(7)
        time.sleep(0.3)
        self.assertEqual([s['state'] for s in self.said], ['working'])
        # Nothing new in it: Metro had read the newer one
        time.sleep(0.02)
        self.metro.update()
        self.wait('working', 'shown')

    def test_a_second_file_that_takes_metro_long_is_waited_for(self):
        """Metro has said that it is at work again, and that takes more than two seconds: a large file, or a busy machine."""
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.wait('working')
        self.b.write_text('two')
        self.r.saved([self.b], os.stat(self.b).st_mtime)
        time.sleep(0.03)
        self.metro.start()
        self.metro.drawn(7)
        time.sleep(2.4)
        self.assertNotIn('shown', [s['state'] for s in self.said])
        self.metro.update(m8='words.ts', start=False)
        self.metro.drawn(8)
        self.assertEqual(self.wait('shown')['changed'], ['App.tsx', 'words.ts'])

    def test_a_file_whose_time_lies_in_the_future(self):
        """A copy from another machine: it is no save that Metro has still to read."""
        self.save(self.a)
        os.utime(self.a, (time.time() + 3600,) * 2)
        self.r.saved([self.a], time.time() + 3600)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        time.sleep(0.1)
        self.metro.drawn(7)
        said = self.wait('working', 'shown', seconds=1.5)
        self.assertGreaterEqual(said['seconds'], 0)
        self.said.clear()
        still = time.time() + 0.1
        self.screen = lambda: still
        os.utime(self.a, (time.time() + 7200,) * 2)
        self.metro.again()
        self.r.saved([self.a], time.time() + 7200)
        self.assertIn('reloaded', self.wait('shown')['restarted'])

    def test_a_save_while_metro_is_long_at_work_on_an_older_one_is_not_the_same(self):
        """Metro ends that work with nothing new, and only then looks at the file."""
        self.metro.start()
        time.sleep(0.05)
        with patch.object(refresh.Refresh, 'SILENT_S', 1.5):
            at = self.save(self.a)
            self.r.saved([self.a], at)
            time.sleep(1.8)
            self.assertEqual([s['state'] for s in self.said], ['working'])
            self.metro.update(start=False)
            time.sleep(0.2)
            self.assertEqual([s['state'] for s in self.said], ['working'])
            self.metro.update(m7='App.tsx')
            time.sleep(0.1)
            self.metro.drawn(7)
            self.wait('working', 'shown')
            # It says nothing at all: the app does not use the file
            at = self.save(self.b)
            self.r.saved([self.b], at)
            self.wait('working', 'same')

    def test_a_newer_text_that_metro_never_sends_is_not_shown(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.wait('working')
        self.a.write_text('newer')
        self.metro.drawn(7)
        time.sleep(2.3)
        self.assertEqual([s['state'] for s in self.said], ['working'])
        said = self.wait('working', 'refused', seconds=10)
        self.assertIn('App.tsx was saved again', said['reason'])

    def test_the_same_content_is_told_when_metro_was_faster_than_flbs_own_look(self):
        at = self.save(self.a)
        time.sleep(0.05)
        self.metro.update()
        time.sleep(0.05)
        self.assertEqual(self.said, [])
        began = time.time()
        self.r.saved([self.a], at)
        self.wait('working', 'same', seconds=3)
        self.assertLess(time.time() - began, 1)

    def test_a_picture_that_is_the_same_or_that_nobody_could_look_at(self):
        began = time.time()
        self.screen = lambda: began - 9
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        self.assertIs(self.wait('working', 'shown')['new_picture'], False)
        self.screen = lambda: None
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        self.assertIsNone(self.wait('working', 'shown')['new_picture'])

    def test_metros_own_restart_of_the_app_is_told(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.app(k='full', reason='Fast Refresh - No root boundary <App.tsx> <index.js>')
        self.metro.again()
        time.sleep(0.05)
        still = time.time()
        self.screen = lambda: still + 0.1
        self.assertIn('No root boundary', self.wait('working', 'shown')['restarted'])

    def test_a_file_whose_page_was_not_opened_yet(self):
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.ran(7)
        self.assertEqual(self.wait('working', 'later')['changed'], ['App.tsx'])

    def test_flb_closes_while_the_app_is_asked(self):
        """A native file is saved, or somebody presses Ctrl-C, while the app has not answered yet: the thread ended with a trace of flb's own on the person's
        screen."""
        self.restart(0.1)
        time.sleep(0.15)
        broken = []
        call = inspector.App.run

        def slow(app, words, seconds=5):
            if 'bring(' in words:
                asked.set()
                time.sleep(0.3)
                raise inspector.Gone('closed')
            return call(app, words, seconds)

        asked = threading.Event()
        with patch.object(inspector.App, 'run', slow), patch.object(threading, 'excepthook', lambda x: broken.append(x.exc_value)):
            self.save(self.a)
            time.sleep(0.03)
            self.metro.update(m7='App.tsx')
            self.assertTrue(asked.wait(4))
            self.r.close()
            time.sleep(0.6)
        self.assertEqual(broken, [])

    def test_whatever_goes_wrong_in_flbs_own_thread_is_said(self):
        """Nobody can think of everything. The thread ended there, flb looked as if it ran on, and no save got a word any more."""

        def judge(r):
            if r.open:
                raise ZeroDivisionError('nobody thought of this')
            return was(r)

        broken, was = [], refresh.Refresh._judge
        at = self.save(self.a)
        with patch.object(refresh.Refresh, '_judge', judge), patch.object(threading, 'excepthook', lambda x: broken.append(x.exc_value)):
            self.assertTrue(self.r.saved([self.a], at))
            said = self.wait('off')
            time.sleep(0.05)
        self.assertRegex(said['reason'], r'^flb itself ran into an error while it followed the app \(ZeroDivisionError: nobody thought of this, refresh.py line \d+\)$')
        self.assertIn('save once more', said['next'])
        self.assertEqual((said['files'], broken, self.r.token), ([str(self.a)], [], None))
        self.assertFalse(self.r.saved([self.a], at), 'the save after that goes the slow way')
        self.follows_again()

    def test_whatever_goes_wrong_while_flb_hears_the_app_or_metro_is_said(self):
        """Two more threads only hear. Without them every question waits for nothing, and every save for good."""
        send, was = self.metro.send, inspector.Socket.receive

        def broken(s):
            what = was(s)
            if (what or {}).get('type') == 'update-start':
                raise RecursionError('too deep')
            return what

        # The first one ends the look that was going on
        for name, does in (
            ('the app', lambda: send(self.metro.debug, dict(method='Runtime.bindingCalled', params=[1]))),
            ('the hook', lambda: send(self.metro.debug, dict(method='Runtime.bindingCalled', params=dict(name='__flb', payload='[1]')))),
            ('Metro', lambda: send(self.metro.hot, dict(type='update', body=[1]))),
            ('the ear', lambda: (self.metro.start(), time.sleep(0.05), self.metro.start())),
        ):
            with self.subTest(name), patch.object(inspector.Socket, 'receive', broken if name == 'the ear' else was):
                does()
                said = self.wait('off')
                self.assertIn('flb itself ran into an error', said['reason'])
                self.assertIsNone(self.r.token)
            self.follows_again()

    def test_a_place_at_metro_that_cannot_be_taken_is_said(self):
        with patch.object(refresh.Refresh, '_place', side_effect=KeyError('x')):
            self.r._listen_anew()
            self.assertIn("KeyError: 'x'", self.wait('off')['reason'])
        with socket.create_server(('127.0.0.1', 0)) as s:
            port = s.getsockname()[1]
        with self.assertRaises(inspector.Gone):
            inspector.Socket(port, '/hot')

    def test_a_terminal_that_is_gone_ends_the_following_too(self):
        broken = []

        def gone(what):
            raise BrokenPipeError()

        with patch.object(self.r, '_tell', gone), patch.object(threading, 'excepthook', lambda x: broken.append(x.exc_value)):
            at = self.save(self.a)
            self.r.saved([self.a], at)
            time.sleep(0.2)
        self.assertEqual((broken, self.r.token, self.r.saved([self.a], at)), ([], None, False))

    def test_a_thread_that_stands_still_is_noticed_at_the_next_save(self):
        still = threading.Event()
        self.addCleanup(still.set)
        self.screen = lambda: still.wait(20) and time.time()
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        self.metro.drawn(7)
        time.sleep(0.5)
        at = self.save(self.b)
        self.assertTrue(self.r.saved([self.b], at))
        self.assertEqual(self.said, [])
        with patch.object(inspector, 'STILL_S', 0.3):
            self.assertFalse(self.r.saved([self.b], at))
        said = self.wait('off')
        self.assertIn('stood still', said['reason'])
        self.assertEqual(said['files'], [str(self.a), str(self.b)])
        still.set()
        self.screen = time.time
        self.follows_again()

    def test_a_thread_that_is_at_work_does_not_stand_still(self):
        with patch.object(inspector, 'STILL_S', 0.3):
            time.sleep(0.6)
            at = self.save(self.a)
            self.assertTrue(self.r.saved([self.a], at))
            time.sleep(0.03)
            self.metro.update(m7='App.tsx')
            self.metro.drawn(7)
            self.wait('working', 'shown')

    def test_an_app_that_has_ended_takes_nothing(self):
        self.metro.debug.shutdown(socket.SHUT_RDWR)
        said = self.wait('off')
        self.assertIn('app has ended', said['reason'])
        self.assertIsNone(self.r.token)

    def test_another_debugger_leaves_metro_and_the_screen(self):
        c = self.metro.debug
        data = (1000).to_bytes(2, 'big') + b'[NEW_DEBUGGER_OPENED] New debugger opened'
        c.sendall(b'\x88' + bytes([len(data)]) + data)
        time.sleep(0.05)
        self.save(self.a)
        time.sleep(0.03)
        self.metro.update(m7='App.tsx')
        said = self.wait('working', 'sent')
        self.assertEqual((said['anew'], said['on_page']), (None, None))

    def test_what_was_saved_while_the_app_was_being_built_is_in_it(self):
        self.r.saved([self.a], self.r.since - 1)
        said = self.wait('shown')
        self.assertEqual((said['changed'], said['seconds'], said['id']), (['App.tsx'], 1.0, 1))
        self.assertIn('started after', said['restarted'])
        self.r.saved([self.a], self.r.since - 1)
        time.sleep(0.1)
        self.assertEqual(len(self.said), 1)

    def test_a_phone_that_starts_again_has_its_old_name(self):
        self.r.before()
        self.assertEqual(self.r.known, {'new'})
        self.r.started()
        self.wait('on')

    def test_a_mistake_that_was_there_before_the_app(self):
        self.metro.error(type='TransformError', filename='App.tsx', lineNumber=2, column=0, message='SyntaxError: x')
        self.wait('error')
        self.assertEqual(self.said[-1]['errors'][0]['file'], str(self.a))

    def test_metro_that_does_not_know_the_app_any_more(self):
        self.metro.error(type='GraphNotFoundError', message='x')
        self.assertIn('begun anew', self.wait('off')['reason'])


if __name__ == '__main__':
    unittest.main()
