"""canon4.34 r8: setup prewarms once per kit (not only once per core), and remembers which kits it prewarmed."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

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

    def test_a_first_start_that_failed_is_noted_beside_the_kits_that_started(self) -> None:
        """12-23: an update to a kit none of whose phones started ended with "Frostline is installed"; install.sh's self-test reads this"""
        self.kitfiles.write_text(json.dumps({'content_sha256': 'r7'}))
        for before in ({'core_sha256': 'c', 'kits': ['r5']}, {}):
            self.marker.write_text(json.dumps(before) if before else '{')
            FS.first_start_failed('its unit stopped')
            self.assertEqual(json.loads(self.marker.read_text()), {**before, 'failed': {'kit': 'r7', 'why': 'its unit stopped'}})


if __name__ == '__main__':
    unittest.main()
