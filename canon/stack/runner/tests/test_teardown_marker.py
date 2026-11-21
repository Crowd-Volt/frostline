"""lab 3 v163: run.sh writes the teardown marker, and passes the final-save marker's folder, only in the app run's host-owned
control folder R/control/<run name>/; the runner and appdata.py no longer read markers from the prefix, which the device
can write."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
RUN_SH = (ROOT / 'canon/stack/runner/run.sh').read_text()
NAME = '20261120T150000Z-abcd'


def control_dir_fn():
    m = re.search(r'^control_dir\(\)\{\n.*?^\}\n', RUN_SH, re.S | re.M)
    return m.group(0)


class TeardownMarker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Path(tmp.name)
        self.run = self.r / 'runs/x/run'
        self.run.mkdir(parents=True)
        self.ctl = self.r / 'demoapp-launch/.local/controller-runs/c1'
        self.ctl.mkdir(parents=True)
        (self.run / 'launch.stdout').write_text(json.dumps({'controller': str(self.ctl), 'unit': 'u'}) + '\n')
        self.app = self.r / 'demoapp-launch/r' / NAME
        self.app.mkdir(parents=True)
        (self.ctl / 'app.stdout').write_text('%s\n' % self.app)

    def lookup(self):
        p = subprocess.run(['bash', '-c', control_dir_fn() + 'control_dir'], capture_output=True, text=True,
                           env=dict(os.environ, RUN=str(self.run), R=str(self.r)))
        return p.stdout.strip() if p.returncode == 0 else None

    def test_found_only_when_the_runner_made_it(self):
        self.assertIsNone(self.lookup())
        (self.r / 'control' / NAME).mkdir(parents=True, mode=0o700)
        self.assertEqual(self.lookup(), str(self.r / 'control' / NAME))

    def test_a_link_or_an_odd_name_is_refused(self):
        (self.r / 'control').mkdir(mode=0o700)
        (self.r / 'control' / NAME).symlink_to(self.app)
        self.assertIsNone(self.lookup())
        (self.ctl / 'app.stdout').write_text('%s\n' % (self.r / 'tmp'))
        self.assertIsNone(self.lookup())

    def test_no_marker_is_read_or_written_in_the_prefix(self):
        self.assertNotIn('$PREFIX/.frostline-teardown', RUN_SH)
        self.assertIn('--control "$SAVE_CTL"', RUN_SH)
        for rel in ('runtime/demoapp-launch/run.py', 'canon/stack/tools/appdata.py'):
            src = (ROOT / rel).read_text()
            self.assertNotIn("/ '.frostline-teardown'", src, rel)
            self.assertNotIn("/ '.frostline-appdata-final'", src, rel)


if __name__ == '__main__':
    unittest.main()
