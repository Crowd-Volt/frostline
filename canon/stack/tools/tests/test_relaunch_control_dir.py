"""lab 3 v163: the CLI writes relaunch requests only into the run's host-owned control folder R/control/<run name>/, and
refuses a folder that is a link, not private, or missing."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ctl-'))
import frostline_core as F  # noqa: E402

NAME = '20261120T150000Z-abcd'


class RelaunchControlDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Path(tmp.name)
        self.app_run = self.r / 'demoapp-launch/r' / NAME
        self.app_run.mkdir(parents=True)
        patch = mock.patch.object(F, 'R', self.r)
        patch.start()
        self.addCleanup(patch.stop)

    def test_write_goes_to_the_private_folder(self):
        (self.r / 'control' / NAME).mkdir(parents=True, mode=0o700)
        fd, ctl = F.control_dir(self.app_run)
        try:
            F.control_write(fd, 'frostline-relaunch-2.req', {'generation': 2})
        finally:
            os.close(fd)
        self.assertEqual(json.loads((ctl / 'frostline-relaunch-2.req').read_text()), {'generation': 2})
        self.assertEqual(list(self.app_run.iterdir()), [])
        self.assertEqual(sorted(p.name for p in ctl.iterdir()), ['frostline-relaunch-2.req'])

    def test_refusals(self):
        with self.assertRaises(F.Fail):   # missing (a runner from before this change)
            F.control_dir(self.app_run)
        (self.r / 'control').mkdir(mode=0o700)
        (self.r / 'control' / NAME).symlink_to(self.app_run)
        with self.assertRaises(F.Fail):   # a link into the device-writable run folder
            F.control_dir(self.app_run)
        (self.r / 'control' / NAME).unlink()
        (self.r / 'control' / NAME).mkdir(mode=0o755)
        os.chmod(self.r / 'control' / NAME, 0o755)
        with self.assertRaises(F.Fail):   # not private
            F.control_dir(self.app_run)
        with self.assertRaises(F.Fail):   # not a run name
            F.control_dir(self.r / 'demoapp-launch/r/../../control')

    def test_a_link_at_the_request_name_is_replaced_not_followed(self):
        ctl = self.r / 'control' / NAME
        ctl.mkdir(parents=True, mode=0o700)
        target = self.app_run / 'precious'
        target.write_text('keep')
        (ctl / '.frostline-relaunch-2.req.tmp').symlink_to(target)
        fd, _ = F.control_dir(self.app_run)
        try:
            F.control_write(fd, 'frostline-relaunch-2.req', {'generation': 2})
        finally:
            os.close(fd)
        self.assertEqual(target.read_text(), 'keep')


if __name__ == '__main__':
    unittest.main()
