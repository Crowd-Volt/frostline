"""#1023 review C: the verified DisplayHost copy (R/.display-bootstrap-*/) of a runner killed with SIGKILL is removed by the
next launch; a live runner's copy (its .lock held) and a folder still being made are kept."""

import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('guest_policy', ROOT / 'runtime/arm-cpu-query/guest_policy.py')
GP = importlib.util.module_from_spec(spec)
spec.loader.exec_module(GP)

HOLDER = r'''
import importlib.util, sys, tempfile, time
spec = importlib.util.spec_from_file_location('gp', sys.argv[1]); gp = importlib.util.module_from_spec(spec); spec.loader.exec_module(gp)
d = tempfile.TemporaryDirectory(prefix=gp.BOOTSTRAP_PREFIX, dir=sys.argv[2])
fd = gp.hold_bootstrap_dir(d.name)
open(d.name + '/DisplayHost', 'w').write('x')
print(d.name, flush=True)
time.sleep(60)
'''


class BootstrapSweep(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def runner(self):
        p = subprocess.Popen([sys.executable, '-c', HOLDER, str(ROOT / 'runtime/arm-cpu-query/guest_policy.py'), self.root],
                             stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait()))
        return p, p.stdout.readline().strip()

    def test_live_kept_killed_removed(self):
        live, live_dir = self.runner()
        dead, dead_dir = self.runner()
        dead.send_signal(signal.SIGKILL)
        dead.wait()
        self.assertTrue(os.path.isdir(dead_dir))   # SIGKILL: TemporaryDirectory never cleaned up
        gone = GP.sweep_bootstrap_dirs(self.root)
        self.assertEqual(gone, [os.path.basename(dead_dir)])
        self.assertFalse(os.path.exists(dead_dir))
        self.assertTrue(os.path.isfile(os.path.join(live_dir, 'DisplayHost')))

    def test_unlocked_young_kept_old_removed_links_ignored(self):
        young = Path(self.root) / (GP.BOOTSTRAP_PREFIX + 'young')
        young.mkdir()
        old = Path(self.root) / (GP.BOOTSTRAP_PREFIX + 'old')
        old.mkdir()
        os.utime(old, (time.time() - 3600,) * 2)
        target = Path(self.root) / 'keep'
        target.mkdir()
        (target / 'f').write_text('x')
        (Path(self.root) / (GP.BOOTSTRAP_PREFIX + 'link')).symlink_to(target)
        os.utime(Path(self.root) / (GP.BOOTSTRAP_PREFIX + 'link'), (time.time() - 3600,) * 2, follow_symlinks=False)
        self.assertEqual(GP.sweep_bootstrap_dirs(self.root), [old.name])
        self.assertTrue(young.is_dir())
        self.assertTrue((target / 'f').exists())


if __name__ == '__main__':
    unittest.main()
