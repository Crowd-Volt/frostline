"""lab 4 t95: a foreground launch ends the background ORDER RECORDING, never the shared-cache build's own launch, also before
its generation has a staging directory; and a stopped build does not use up one of the key's two tries.
MEASURED before (3 fresh 4-vCPU VMs, 4.37.3 + verdict flush): the installer's build got 'stop requested' 4 s after the user's
first `frostline add`, every lazy retry was stopped the same way, and no shared cache existed 31 min after the install.
Run: python3 -m unittest canon/stack/tools/tests/test_bg_build_survives_add.py"""
import json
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
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-bgadd-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import session_store_fake as SSF  # noqa: E402


class StopOnUp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'devices' / F.BG_DEVICE).mkdir(parents=True)
        self.root = root
        self.calls = []
        self.p = [mock.patch.object(F, 'AGENT_ROOT', root), mock.patch.object(F, 'BG_RECORD', root / 'bgcache.json'),
                  mock.patch.object(F, 'INSTALLED', True), mock.patch.object(F, '_bg_generating', lambda: False),
                  mock.patch.object(F, 'supervisor_alive', lambda s: True),
                  mock.patch.object(F.subprocess, 'run', lambda *a, **k: self.calls.append(a[0]) or mock.Mock(returncode=0))]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def session(self, sid, state):
        SSF.put(self.root / 'devices' / F.BG_DEVICE, {'id': sid, 'state': 'ready'})
        (self.root / 'bgcache.json').write_text(json.dumps({'state': state}))

    def test_the_build_launch_is_not_stopped_before_its_generation(self):
        self.session('bgcache-20261117T153030', 'building')
        self.assertIsNone(F._bg_stop_recording())
        self.assertEqual(self.calls, [])

    def test_an_order_recording_is_still_stopped(self):
        self.session('prewarm-order-089f53ff-1794923480', 'done')
        r = F._bg_stop_recording()
        self.assertEqual(r['session'], 'prewarm-order-089f53ff-1794923480')
        self.assertTrue(any('down' in c for c in self.calls))

    def test_a_finished_build_session_left_live_is_stopped(self):
        self.session('bgcache-20261117T153030', 'done')   # the build is done; what still runs on its device is a recording
        self.assertIsNotNone(F._bg_stop_recording())


class TryCount(unittest.TestCase):
    def test_a_stopped_build_is_no_try(self):
        src = (HERE / 'frostline_core.py').read_text()
        self.assertIn("stopped = (up.get('message') or up.get('error')) == 'stop requested'", src)
        self.assertIn("if dc.get('key') and not stopped and not 0 < n <= CORE_LOST_RETRIES:", src)


if __name__ == '__main__':
    unittest.main()
