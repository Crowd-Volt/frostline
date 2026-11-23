"""lab 3 v163: `frostline exec` takes the launch's mldr and environment only from the runner's copy in the app run's
host-owned control folder (R/control/<run name>/launch.json), never from RUN/result.json, which the device can write; the
bootstrap donor named by a device PID receipt counts only below the session's runner."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-execrec-'))
import frostline_core as F  # noqa: E402
import frostline_exec as E  # noqa: E402

NAME = '20261120T150000Z-abcd'


class ExecLaunchRecord(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Path(tmp.name)
        self.app_run = self.r / 'demoapp-launch/r' / NAME
        self.app_run.mkdir(parents=True)
        self.ctl = self.r / 'control' / NAME
        self.ctl.mkdir(parents=True, mode=0o700)
        self.mldr = self.r / 'kit/bin/mldr'
        self.mldr.parent.mkdir(parents=True)
        self.mldr.write_text('#!/bin/sh\n')
        self.mldr.chmod(0o755)
        p = mock.patch.object(F, 'R', self.r)
        p.start()
        self.addCleanup(p.stop)
        self.s = {'app_run': str(self.app_run), 'prefix': str(self.r / 'p')}

    def test_the_device_written_result_does_not_choose(self):
        evil = self.app_run / 'bin/mldr'
        evil.parent.mkdir()
        evil.write_text('#!/bin/sh\n')
        evil.chmod(0o755)
        (self.app_run / 'result.json').write_text(json.dumps({'launch': {'argv': [str(evil)], 'env': {'LD_PRELOAD': '/x.so'}}}))
        with self.assertRaises(E.ExecError):   # no host-owned record yet: refused, the result is not a fallback
            E.launch_record(self.s, F)
        (self.ctl / 'launch.json').write_text(json.dumps({'argv': [str(self.mldr), 'app'], 'env': {'HOME': '/h'}}))
        env, mldr = E.launch_record(self.s, F)
        self.assertEqual((env, mldr), ({'HOME': '/h'}, str(self.mldr)))

    def test_a_linked_record_is_refused(self):
        (self.app_run / 'launch.json').write_text(json.dumps({'argv': [str(self.mldr)], 'env': {}}))
        (self.ctl / 'launch.json').symlink_to(self.app_run / 'launch.json')
        with self.assertRaises(E.ExecError):
            E.launch_record(self.s, F)

    def test_donor_outside_the_session_is_refused(self):
        # both look like DisplayHost (argv0 .../bin/DisplayHost, the same executable); only the one below the runner counts
        look = 'exec -a /p/bin/DisplayHost sleep 30'
        decoy = subprocess.Popen(['bash', '-c', look], start_new_session=True)
        self.addCleanup(lambda: (os.killpg(decoy.pid, signal.SIGKILL), decoy.wait()))
        runner = subprocess.Popen(['bash', '-c', 'bash -c %r & echo $!; wait' % look], stdout=subprocess.PIPE, text=True,
                                  start_new_session=True)
        self.addCleanup(lambda: (os.killpg(runner.pid, signal.SIGKILL), runner.wait()))
        inside = int(runner.stdout.readline())
        frames = self.r / 'p/frames'
        frames.mkdir(parents=True)
        for _ in range(100):   # until both have exec'd
            try:
                if all(open('/proc/%d/cmdline' % p, 'rb').read().startswith(b'/p/bin/DisplayHost') for p in (decoy.pid, inside)):
                    break
            except OSError:
                pass
            __import__('time').sleep(0.02)
        sleep = os.path.realpath('/proc/%d/exe' % decoy.pid)
        s = dict(self.s, runsh_pid=runner.pid)
        (frames / 'provider-stage-pid.txt').write_text('%d\n' % decoy.pid)
        self.assertIsNone(E.donor_pid(s, sleep))
        self.assertIsNone(E.donor_pid(self.s, sleep))   # no runner PID in the session: no donor
        (frames / 'provider-stage-pid.txt').write_text('%d\n' % inside)
        self.assertEqual(E.donor_pid(s, sleep), inside)


if __name__ == '__main__':
    unittest.main()
