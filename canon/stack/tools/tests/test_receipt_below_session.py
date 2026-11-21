"""lab 3 v163: the CLI reads the app's metrics only for a PID the kernel places below the session's runner (runsh_pid);
frames/client-pid.txt is device-written."""

import os
from pathlib import Path
import signal
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_runs as FRU  # noqa: E402


class BelowSession(unittest.TestCase):
    def test_kernel_chain_decides(self):
        runner = subprocess.Popen(['sh', '-c', 'sh -c \'sleep 30 & echo $!; wait\' & wait'], stdout=subprocess.PIPE, text=True,
                                  start_new_session=True)
        self.addCleanup(lambda: (os.killpg(runner.pid, signal.SIGKILL), runner.wait()))
        app = int(runner.stdout.readline())
        decoy = subprocess.Popen(['sleep', '30'])
        self.addCleanup(lambda: (decoy.kill(), decoy.wait()))
        s = {'runsh_pid': runner.pid}
        self.assertTrue(FRU.below_session(s, app))
        self.assertFalse(FRU.below_session(s, decoy.pid))
        self.assertFalse(FRU.below_session(s, os.getpid()))
        self.assertFalse(FRU.below_session(s, 99999999))
        self.assertTrue(FRU.below_session({}, decoy.pid))   # a record without the runner's PID keeps the old reading

    def test_installed_launch_unit_decides_by_cgroup(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'run').mkdir()
            own = Path('/proc/self/cgroup').read_text().splitlines()[-1].rsplit('/', 1)[-1]
            unit = own[:-len('.service')] if own.endswith('.service') else 'not-this-' + own
            (Path(d) / 'run/launch.stdout').write_text('{"controller": "/x", "unit": "%s", "installed": true}\n' % unit)
            s = {'run': d, 'runsh_pid': 1}
            self.assertEqual(FRU.launch_unit(s), unit)
            self.assertEqual(FRU.below_session(s, os.getpid()), own.endswith('.service'))
            (Path(d) / 'run/launch.stdout').write_text('{"controller": "/x", "unit": "ios-linux-app-h85-I-elsewhere"}\n')
            self.assertFalse(FRU.below_session(s, os.getpid()))   # a process outside the unit's cgroup


if __name__ == '__main__':
    unittest.main()
