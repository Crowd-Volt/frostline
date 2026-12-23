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

    def first_start(self, answer: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """setup's first start with ANSWER from `frostline prewarm` -> (the marker after it, what the person reads)"""
        layer = Path(self.tmp.name, 'layer')
        app = layer / 'RuntimeRoot/Applications' / FS.PROBES[0]
        app.mkdir(parents=True, exist_ok=True)
        (app / 'Info.plist').touch()
        stage = mock.MagicMock()
        ui = SimpleNamespace(stage=lambda *_, **__: stage, detail=lambda *_: None)
        done = subprocess.CompletedProcess([], 0, json.dumps(answer) + '\n', '')
        with mock.patch.object(FS.subprocess, 'run', return_value=done):
            FS.prewarm(SimpleNamespace(no_prewarm=False), ui, layer)
        return json.loads(self.marker.read_text()), str(stage.__enter__.return_value.mock_calls)

    def test_only_a_start_that_ended_without_a_home_screen_is_the_kits(self) -> None:
        """MEASURED 12-23: "all 4 devices in use" and "no room for another device now" ended a good update with the way back"""
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        before = {'core_sha256': 'c', 'kits': ['r5']}
        for kind, noted in (('busy', False), ('full', False), ('disk', False), ('timeout', False),
                            ('launch-failed', True), ('internal', True), (None, True)):
            with self.subTest(kind):
                self.marker.write_text(json.dumps(before))
                after, said = self.first_start({'ok': False, 'apps': [{'ok': False, 'error': kind, 'message': 'why it was'}]})
                self.assertEqual(after, {**before, 'failed': {'kit': 'r7', 'why': 'why it was'}} if noted else before)
                self.assertIn('why it was', said)
        after, said = self.first_start({'ok': False, 'error': 'busy', 'message': 'A session is live'})
        self.assertIn('another session is running', said)

    def test_a_new_first_start_forgets_what_the_one_before_it_left(self) -> None:
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        failed = {'kit': 'r7', 'why': 'its unit stopped'}
        self.marker.write_text(json.dumps({'kits': ['r5'], 'failed': failed}))
        for _ in range(2):   # kept as the earlier one, so that the kit before is not removed, until a start works
            after, _said = self.first_start({'ok': False, 'apps': [{'ok': False, 'error': 'full', 'message': 'm'}]})
            self.assertEqual(after, {'kits': ['r5'], 'failed_before': failed})
        after, _said = self.first_start({'ok': True, 'apps': [{'ok': True}]})
        self.assertEqual(after['kits'], ['r7', 'r5'])
        self.assertFalse({'failed', 'failed_before'} & set(after))

    def test_a_first_start_that_failed_is_noted_beside_the_kits_that_started(self) -> None:
        """12-23: an update to a kit none of whose phones started ended with "Frostline is installed"; install.sh's self-test reads this"""
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        for before in ({'core_sha256': 'c', 'kits': ['r5']}, {}):
            self.marker.write_text(json.dumps(before) if before else '{')
            FS.first_start_failed('its unit stopped')
            self.assertEqual(json.loads(self.marker.read_text()), {**before, 'failed': {'kit': 'r7', 'why': 'its unit stopped'}})


if __name__ == '__main__':
    unittest.main()
