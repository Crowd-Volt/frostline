"""DOGFOOD-2 #14: the app-data busy error must not suggest the --device flag the caller already passed, and on a team box
(data per account and device) must point at another device of the member's own. Run: python3 -m unittest canon/stack/tools/tests/test_app_data_busy_next.py"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-adbusy-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


class BusyNext(unittest.TestCase):

    def test_solo_box_with_a_name_given(self):
        with mock.patch.object(F, '_DEV_ARG', 'd1'):
            said = F.app_data_busy_next('solo').said()
        self.assertEqual(said['next'], 'frostline device list')   # never the end of a session that may be somebody else's
        self.assertIn('other than d1', said['hint'])

    def test_solo_box_without_a_name(self):
        with mock.patch.object(F, '_DEV_ARG', None):
            said = F.app_data_busy_next('solo').said()
        self.assertIn('--device with a name', said['hint'])
        self.assertNotIn('other than', said['hint'])


if __name__ == '__main__':
    unittest.main()
