"""canon4.34 r8: setup prewarms once per kit (not only once per core), and remembers which kits it prewarmed."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_bgbuild as bgbuild  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_setup as FS  # noqa: E402


class PrewarmKits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        (t / 'home/stack').mkdir(parents=True)
        (t / 'state').mkdir()
        self.kitfiles = t / 'home/stack/KIT-FILES.json'
        self.marker = t / 'state/prewarm-core.json'
        self.env = {k: os.environ.get(k) for k in ('FROSTLINE_HOME', 'FROSTLINE_STATE', 'FROSTLINE_SETUP_PREWARM_PER_KIT')}
        os.environ['FROSTLINE_HOME'] = str(t / 'home')
        os.environ['FROSTLINE_STATE'] = str(t / 'state')
        os.environ.pop('FROSTLINE_SETUP_PREWARM_PER_KIT', None)

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_new_kit_is_not_prewarmed(self):
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        self.marker.write_text(json.dumps({'core_sha256': 'c', 'kits': ['r5']}))   # same core, another kit
        kit, done = FS._prewarm_kits()
        self.assertEqual((kit, done), ('r7', ['r5']))
        self.assertNotIn(kit, done)

    def test_old_marker_without_kits(self):
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        self.marker.write_text(json.dumps({'core_sha256': 'c'}))   # written by a kit before canon4.34 r8
        self.assertEqual(FS._prewarm_kits(), ('r7', []))

    def test_rollback_kit_already_prewarmed(self):
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r5'}))
        self.marker.write_text(json.dumps({'core_sha256': 'c', 'kits': ['r7', 'r5']}))
        kit, done = FS._prewarm_kits()
        self.assertIn(kit, done)

    def test_kill_switch_and_lab_tree(self):
        self.marker.write_text(json.dumps({'kits': []}))
        self.assertEqual(FS._prewarm_kits(), (None, []))          # no KIT-FILES.json (a lab tree): the core rule only
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        os.environ['FROSTLINE_SETUP_PREWARM_PER_KIT'] = '0'
        self.assertEqual(FS._prewarm_kits(), (None, []))

    asked: dict[str, Any] = {'state': 'building'}   # what becomes of the request for the shared cache

    def first_start(self, *answers: dict[str, Any] | None, load: float = 0.0, meanwhile: str = '') -> tuple[dict[str, Any], str]:
        """setup's first start with these ANSWERS from `frostline prewarm` (None: it printed none), all of them asked for, each after it wrote MEANWHILE on its
        error output -> (the marker after it, what the person reads)"""
        layer = Path(self.tmp.name, 'layer')
        app = layer / 'RuntimeRoot/Applications' / FS.PROBES[0]
        app.mkdir(parents=True, exist_ok=True)
        (app / 'Info.plist').touch()
        stage = mock.MagicMock()
        ui = SimpleNamespace(stage=lambda *_, **__: stage, detail=lambda *_: None, say=stage.__enter__.return_value.say)
        done = iter(answers)

        def prewarm(_argv: list[str], *, stderr: int, **_how: object) -> subprocess.CompletedProcess[str]:
            os.write(stderr, meanwhile.encode())
            return subprocess.CompletedProcess([], 0, json.dumps(answer) + '\n' if (answer := next(done)) else '')

        with (mock.patch.object(FS.subprocess, 'run', side_effect=prewarm) as run, mock.patch.object(FS, 'kick_shared_cache', return_value=self.asked) as self.kick,
              mock.patch.object(FS.os, 'getloadavg', return_value=(0.0, load, 0.0)), mock.patch.object(FS.os, 'cpu_count', return_value=8)):
            self.answer = FS.prewarm(SimpleNamespace(no_prewarm=False), ui, layer)
        self.assertEqual(run.call_count, len(answers))
        return json.loads(self.marker.read_text()), str(stage.__enter__.return_value.mock_calls)

    def test_only_a_start_that_ended_without_a_home_screen_is_the_kits(self) -> None:
        """MEASURED 12-23: "all 4 devices in use" and "no room for another device now" ended a good update with the way back"""
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        before = {'core_sha256': 'c', 'kits': ['r5']}
        for kind, noted in (('busy', False), ('full', False), ('disk', False), ('stopped', False), ('service_restarting', False),
                            ('launch-failed', True), ('internal', True), (None, True)):
            with self.subTest(kind):
                self.marker.write_text(json.dumps(before))
                after, said = self.first_start({'ok': False, 'apps': [{'ok': False, 'error': kind, 'message': 'why it was'}]})
                self.assertEqual(after, {**before, 'failed': {'kit': 'r7', 'why': 'iOS did not reach the home screen: why it was'}} if noted else before)
                self.assertIn('why it was', said)
                self.assertEqual(self.kick.call_count, not noted)   # no place for this start: the shared cache is asked for without it
        after, said = self.first_start({'ok': False, 'error': 'busy', 'message': 'A session is live'})
        self.assertIn('another session is running', said)
        self.assertEqual(self.kick.call_count, 1)
        self.first_start({'ok': True, 'apps': [{'ok': True}], 'shared_cache': {'state': 'building'}})
        self.assertEqual(self.kick.call_count, 0)   # a start that worked has asked for it itself

    def test_setup_says_what_became_of_the_shared_cache_without_a_first_start(self) -> None:
        """MEASURED 12-23: beside three phones `setup` ended with exit 0, had asked for no cache, and said nothing about it"""
        for self.asked, words in (({'state': 'queued'}, 'the shared cache is being built'), ({'state': 'admitted'}, 'the shared cache is there'),
                                  ({'state': 'unavailable', 'note': 'two file systems'}, 'the shared cache is NOT being built'),
                                  ({'state': 'unknown'}, 'it is not known whether the shared cache is being built'),
                                  ({'error': 'the core is gone'}, 'the shared cache is NOT being built')):
            for answer in ({'ok': False, 'error': 'busy', 'message': 'm'}, {'ok': False, 'apps': [{'ok': False, 'error': 'full', 'message': 'm' * 400}]}):
                with self.subTest(words, answer=answer):
                    self.marker.write_text('{}')
                    self.assertIn(words, self.first_start(answer)[1])

    def test_the_last_lines_say_what_a_missing_shared_cache_means_and_the_one_command(self) -> None:
        for quiet in (None, {'state': 'building'}, {'state': 'queued'}, {'state': 'admitted'}, {'skipped': 'shared cache off'}):
            self.assertEqual(FS.cache_lines(quiet), [])
        for asked, why, change in (
                ({'state': 'unavailable', 'note': 'no room', **bgbuild.make_room(10).said()}, 'no room',
                 ['  To change it: it lists the oldest run records that can go, and how to delete them; then wait until the cache is ready',
                  '    frostline gc --free-to 16', '    frostline wait --for cache-ready']),
                ({'state': 'unavailable', 'note': 'two', **bgbuild.ONE_FILE_SYSTEM.said()}, 'two',
                 ['  To change it: first put both on the same disk (https://github.com/crowd-volt/frostline/blob/main/docs/install.md#one-file-system)',
                  '    frostline wait --for cache-ready']),
                ({'state': 'unavailable', 'note': 'x', 'hint': 'ask the owner'}, 'x', ['  To change it: ask the owner']),
                ({'state': 'unknown', 'note': 'no answer in 60 s'}, 'no answer in 60 s', ['  To change it:', '    frostline wait --for cache-ready']),
                ({'error': 'the core is gone'}, 'the core is gone', ['  To change it:', '    frostline wait --for cache-ready'])):
            means, because, *rest = FS.cache_lines(asked)
            self.assertIn('Phones work here', means)
            self.assertIn('about four times the memory', means)
            self.assertEqual((because, rest), ('  Why: ' + why, change))   # the command alone on its line, whole
            self.assertEqual('is missing' in means, asked.get('state') != 'unknown')
            self.assertNotIn('  Next:', means + because + str(rest))   # install.sh hints_to_log would keep it from the person
            self.assertNotIn('--yes', str(rest))   # that deletes without a question

    def test_the_request_answers_what_it_heard(self) -> None:
        layer = Path(self.tmp.name, 'layer')
        app = layer / 'RuntimeRoot/Applications' / FS.PROBES[0]
        app.mkdir(parents=True)
        (app / 'Info.plist').touch()
        for answer, heard in (({'ok': True, 'shared_cache': {'state': 'building'}}, {'state': 'building'}), ({'ok': True, 'skipped': 'shared cache off'}, {'skipped': 'shared cache off'}),
                              ({'ok': False, 'message': 'the core is gone'}, {'error': 'the core is gone'}), ({}, {'error': 'no answer'})):
            with mock.patch.object(FS.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, json.dumps(answer) + '\n', '')):
                self.assertEqual(FS.kick_shared_cache(layer), heard)
        for failure, words in ((subprocess.TimeoutExpired('x', 60), 'did not answer within 60 s'), (OSError('x'), 'got no answer')):
            with mock.patch.object(FS.subprocess, 'run', side_effect=failure):
                heard = FS.kick_shared_cache(layer)
            self.assertEqual(heard['state'], 'unknown')
            self.assertIn(words + '; it is not known whether the build started', heard['note'])   # not a Python error

    def test_a_first_start_without_an_answer_is_told_in_its_own_words(self) -> None:
        self.marker.write_text('{}')
        self.assertIn('the disk is gone', self.first_start(None, meanwhile='Traceback: the disk is gone\n')[1])

    def test_a_persons_phone_that_was_first_checks_the_kit(self) -> None:
        """An `up` that waited for the update gets in before setup's own first start: the update ended without a word on the new kit"""
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        self.marker.write_text(json.dumps({'kits': ['r5'], 'failed': {'kit': 'r7', 'why': 'x'}}))
        waits = ERR.OWN_PHONE_FIRST % 'mine' + ', waiting for its first screen'
        after, said = self.first_start({'ok': False, 'apps': [{'ok': False, 'error': 'busy', 'message': 'm', 'proved_by': 'mine'}]},
                                       meanwhile='a warning of its own\n' + waits + '\n')
        self.assertIn(f"say('  {waits}')", said)   # while it waits: that can take minutes
        self.assertNotIn('a warning of its own', said)
        self.assertEqual((after['kits'], after.get('failed')), (['r7', 'r5'], None))
        self.assertIn('your own phone (mine) started first, and it shows its first screen', said)
        self.assertTrue(self.answer['up']['ok'])   # setup's last line says "first launch checked"

    def test_a_new_first_start_forgets_what_the_one_before_it_left(self) -> None:
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        failed = {'kit': 'r7', 'why': 'its unit stopped'}
        self.marker.write_text(json.dumps({'kits': ['r5'], 'failed': failed}))
        after, _said = self.first_start({'ok': False, 'apps': [{'ok': False, 'error': 'full', 'message': 'm'}]})
        self.assertEqual(after, {'kits': ['r5']})   # and r7 is not among those that worked, so the kit before stays
        self.marker.write_text(json.dumps({'kits': ['r5'], 'failed': failed}))
        after, said = self.first_start({'ok': True, 'apps': [{'ok': True}]})
        self.assertNotIn('second try', said)
        self.assertNotIn('once more', said)
        self.assertEqual(after['kits'], ['r7', 'r5'])
        self.assertNotIn('failed', after)

    def test_a_first_start_that_ran_out_of_time_is_tried_once_more(self) -> None:
        """root 12-23: a timeout says "we do not know", so one more start asks again, and only a second one is noted"""
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        self.marker.write_text(json.dumps({'kits': ['r5']}))
        for began, load, words in ((True, 31.0, 'iOS began and showed no home screen in 420 s, twice; the machine was busy (load 31.0 on 8 CPUs)'),
                                   (False, 0.6, 'iOS had not begun after 420 s, twice; the machine was calm (load 0.6 on 8 CPUs)')):
            slow = {'ok': False, 'apps': [{'ok': False, 'error': 'timeout', 'message': 'home not ready within 420 s', 'limit_s': 420.0, 'began': began}]}
            self.marker.write_text(json.dumps({'kits': ['r5']}))
            after, said = self.first_start(slow, {'ok': True, 'apps': [{'ok': True, 'first_frame_s': 9.0, 'waited_s': 14.0, 'seconds': 40.0}]}, load=load)
            self.assertEqual((after['kits'], after.get('failed')), (['r7', 'r5'], None))
            self.assertIn(f"say('  {words.replace(', twice', '')}. Starting it once more')", said)
            self.assertIn('first screen in 14 s, on the second try', said)
            self.marker.write_text(json.dumps({'kits': ['r5']}))
            after, said = self.first_start(slow, slow, load=load)
            self.assertEqual(after, {'kits': ['r5'], 'failed': {'kit': 'r7', 'why': words, 'slow': True}})
            self.assertIn(f'{words}. The last start: home not ready within 420 s', said)

    def test_a_second_try_that_finds_no_place_is_the_machines(self) -> None:
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        slow = {'ok': False, 'apps': [{'ok': False, 'error': 'timeout', 'message': 'm', 'limit_s': 420.0}]}
        for second, words in (({'ok': False, 'error': 'busy', 'message': 'A session is live'}, 'after 420 s; the machine was calm'),
                              ({'ok': False, 'apps': [{'ok': False, 'error': 'full', 'message': 'no room'}]}, 'not for the kit: no room')):
            self.marker.write_text(json.dumps({'kits': ['r5']}))
            after, said = self.first_start(slow, second)
            self.assertEqual(after, {'kits': ['r5']})
            self.assertIn(words, said)

    def test_a_first_start_that_failed_is_noted_beside_the_kits_that_started(self) -> None:
        """12-23: an update to a kit none of whose phones started ended with "Frostline is installed"; install.sh's self-test reads this"""
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        for before in ({'core_sha256': 'c', 'kits': ['r5']}, {}):
            self.marker.write_text(json.dumps(before) if before else '{')
            FS.first_start_failed('its unit stopped')
            self.assertEqual(json.loads(self.marker.read_text()), {**before, 'failed': {'kit': 'r7', 'why': 'its unit stopped'}})


if __name__ == '__main__':
    unittest.main()
