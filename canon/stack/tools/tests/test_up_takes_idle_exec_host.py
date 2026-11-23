"""lab 4 t96 (build note 11-17 "flb's build helper holds the member's Settings data"): `up` of an app whose saved data an idle
exec-host device of the caller's own holds ends that helper and goes on; a helper running a tool, another user's helper or a
plain session is refused with what to run. Fails before t96 (no take_over_exec_host / app_data_holder; the refusal said
"in use by another session" and "frostline down")."""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ['FROSTLINE_HOME'] = str(Path(__file__).resolve().parents[2])
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='exec-takeover-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402


class TakeOver(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.store = self.root / 'appdata/flbtest2/com.apple.Preferences'
        self.helper = self.root / 'devices/flb-u1005'
        (self.helper / 'exec-slots').mkdir(parents=True)
        (self.helper / 'exec-slots/0.lock').write_text('')
        (self.helper / 'session.json').write_text('{}')
        self.sess = {'id': 'helper', 'device': 'flb-u1005', 'exec_host': {'idle_s': 600, 'bound_s': 86400},
                     'app_data': {'store': str(self.store)}, 'ready_at': 1.0}
        self.downs = []
        self.patches = [patch.object(F, 'MULTI', True), patch.object(F, 'CALLER', 'flbtest2'),
                        patch.object(F, 'USERS', types.SimpleNamespace(read_owner=lambda d: self.owner, own_devices=lambda u: ['bob', 'bob-2'])),
                        patch.object(F, 'live_sessions', lambda: [(self.helper / 'session.json', self.sess)]),
                        patch.object(F, 'app_data_device', lambda: '@flbtest2'),
                        patch.object(F.subprocess, 'run', self.fake_run)]
        self.owner, self.down_ok = 'flbtest2', True
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.td.cleanup()

    def fake_run(self, argv, **kw):
        self.downs.append(argv)
        out = {'ok': True, 'down_s': 1.2} if self.down_ok else {'ok': False, 'message': 'stuck'}
        return subprocess.CompletedProcess(argv, 0 if self.down_ok else 1, json.dumps(out) + '\n', '')

    def test_idle_own_helper_is_ended_and_said(self):
        took = F.app_data_holder(self.store, 'new', 'com.apple.Preferences')
        self.assertTrue(took['ended'])
        self.assertEqual(took['device'], 'flb-u1005')
        self.assertEqual(len(self.downs), 1)
        argv = self.downs[0]
        self.assertEqual(argv[argv.index('--device'):][:4], ['--device', 'flb-u1005', 'down', '--json'])
        self.assertEqual(argv[argv.index('--session') + 1], 'helper')   # down-by-session: never whatever runs on that device by then

    def test_helper_running_a_tool_is_refused_naming_flb(self):
        fd = os.open(self.helper / 'exec-slots/0.lock', os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)   # a tool runs (frostline exec holds its slot)
        try:
            with self.assertRaises(F.Fail) as e:
                F.app_data_holder(self.store, 'new', 'com.apple.Preferences')
        finally:
            os.close(fd)
        self.assertIn("flb's build helper", str(e.exception))
        self.assertIn('running a build tool now', str(e.exception))
        self.assertEqual(self.downs, [])
        self.assertIn('flb end-own-exec-host', e.exception.extra['next'])

    def test_another_users_helper_is_not_ended(self):
        self.owner = 'someone-else'
        with self.assertRaises(F.Fail) as e:
            F.app_data_holder(self.store, 'new', 'com.apple.Preferences')
        self.assertIn("another user's", str(e.exception))
        self.assertEqual(self.downs, [])

    def test_a_failed_down_is_a_refusal_with_its_reason(self):
        self.down_ok = False
        with self.assertRaises(F.Fail) as e:
            F.app_data_holder(self.store, 'new', 'com.apple.Preferences')
        self.assertIn('could not be ended', str(e.exception))
        self.assertIn('stuck', str(e.exception))

    def test_a_plain_session_is_refused_with_its_device_in_next(self):
        self.sess.pop('exec_host')
        self.sess['device'] = 'flbtest2-3'
        with self.assertRaises(F.Fail) as e:
            F.app_data_holder(self.store, 'new', 'com.apple.Preferences')
        self.assertIn('in use by another session', str(e.exception))
        self.assertIn('frostline --device flbtest2-3 down', e.exception.extra['next'])
        self.assertEqual(self.downs, [])

    def test_saved_data_busy_names_holder_and_requires_exact_owned_session(self):
        import json
        import time

        self.sess.pop('exec_host')
        self.sess.update(t_up=time.time() - 100, run=str(self.root))
        (self.root / 'agent-calls.jsonl').write_text(json.dumps({
            't': time.time() - 20, 'result': {'cmd': 'type', 'via': 'text', 'ok': True}}) + '\n')
        with patch.object(F, 'stop_saved_data_holder', return_value=True) as stop:
            with self.assertRaises(F.Fail) as e:
                F.app_data_holder(self.store, 'new', 'com.apple.Preferences', 'stale-selection')
            self.assertEqual(e.exception.extra['holder']['owner'], 'flbtest2')
            self.assertEqual(e.exception.extra['holder']['device'], 'flb-u1005')
            self.assertAlmostEqual(e.exception.extra['holder']['age_s'], 100, delta=1)
            self.assertAlmostEqual(e.exception.extra['holder']['last_input_age_s'], 20, delta=1)
            self.assertIn('--take-over-data helper', e.exception.extra['next'])
            stop.assert_not_called()
            result = F.app_data_holder(self.store, 'new', 'com.apple.Preferences', 'helper')
            self.assertTrue(result['ended'])
            stop.assert_called_once()
            self.owner = 'different-owner'
            with self.assertRaises(F.Fail) as refused:
                F.app_data_holder(self.store, 'new', 'com.apple.Preferences', 'helper')
            self.assertNotIn('--take-over-data', refused.exception.extra['next'])
            self.assertEqual(stop.call_count, 1)

    def test_the_stop_file_is_named_for_the_selected_session(self):
        import json

        path = self.helper / 'session.json'
        info = {'session': 'helper', 'device': 'flb-u1005', 'owner': self.owner}
        path.write_text(json.dumps(dict(self.sess, id='replacement')))
        self.assertFalse(F.stop_saved_data_holder(path, info, self.store))
        self.assertFalse((self.helper / 'stop-helper').exists())
        (self.root / 'run').mkdir()
        (self.root / 'run/appdata-save.json').write_text('{"saved":true}')
        path.write_text(json.dumps(dict(self.sess, run=str(self.root))))
        with patch.object(F, 'supervisor_alive', side_effect=[True, False, False]):
            self.assertTrue(F.stop_saved_data_holder(path, info, self.store))
        self.assertTrue((self.helper / 'stop-helper').exists())
        self.assertFalse((self.helper / 'stop-replacement').exists())

    def test_other_stores_and_own_session_are_left_alone(self):
        self.assertIsNone(F.app_data_holder(self.root / 'other', 'new', 'x'))
        self.assertIsNone(F.app_data_holder(self.store, 'helper', 'x'))   # the session itself
        self.assertEqual(self.downs, [])


if __name__ == '__main__':
    unittest.main()
