"""lab 2 t135 (DOGFOOD-2 N2): a text command the observer never answers says which side stopped and names `relaunch`."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ttn-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


class TextTimeoutNext(unittest.TestCase):
    def run_cmd(self, taken):
        fr = Path(scratch_dir(prefix='fl-ttn-fr-'))
        counter = {'text': 5}
        real_rename = os.rename

        def fake_rename(src, dst):
            real_rename(src, dst)
            if taken:   # the observer picks it up and never answers
                real_rename(dst, str(dst)[:-len('.txt')] + '.taken')
        with mock.patch.object(F, 'frames', return_value=fr), \
                mock.patch.object(F, 'STATE', fr), \
                mock.patch.object(F, 'counter_get', side_effect=lambda s, k: counter[k]), \
                mock.patch.object(F, 'counter_set', side_effect=lambda s, k, v: counter.__setitem__(k, v)), \
                mock.patch.object(F, 'app_pid', return_value=1234), \
                mock.patch.object(F, 'stall_request'), \
                mock.patch.object(F.os, 'rename', side_effect=fake_rename):
            with self.assertRaises(F.Fail) as cm:
                F.text_cmd({}, 'tree', timeout=0.05)
        return cm.exception

    def test_taken_says_stuck_and_relaunch(self):
        e = self.run_cmd(True)
        self.assertEqual(e.kind, 'timeout')
        self.assertIn('text command 5 (tree)', e.message)
        # soak 11-25: a claimed command that the app never started says its main thread has not started the read
        self.assertIn("main thread has not started the read", e.message)
        self.assertEqual(e.extra['read_state'], 'queued')
        self.assertTrue(e.extra['taken'])
        self.assertIn('frostline relaunch', e.extra['next'])

    def test_not_taken_says_observer_and_relaunch(self):
        e = self.run_cmd(False)
        self.assertIn('not running', e.message)
        self.assertFalse(e.extra['taken'])
        self.assertIn('frostline relaunch', e.extra['next'])


if __name__ == '__main__':
    unittest.main()
