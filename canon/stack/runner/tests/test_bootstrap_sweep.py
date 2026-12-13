"""#1023 review C: the verified DisplayHost copy (R/.display-bootstrap-*/) of a runner killed with SIGKILL is removed by the
next launch; a live runner's copy (its .lock held) and a folder still being made are kept."""

import ast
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


class OwnNamespace(unittest.TestCase):
    """each device keeps its own scratch: the runner makes its verified copy in its own launch namespace folder (R/dn-*, beside p
    and native) and sweeps only there, never at the state root shared by every device of the account"""

    def statements(self):
        main = next(n for n in ast.parse((ROOT / 'runtime/demoapp-launch/run.py').read_text()).body
                    if isinstance(n, ast.FunctionDef) and n.name == 'main')
        for node in ast.walk(main):
            body = getattr(node, 'body', None)
            if not isinstance(body, list):
                continue
            for i, stmt in enumerate(body):
                if isinstance(stmt, ast.Assign) and ast.unparse(stmt.targets[0]) == 'bootstrap_dir':
                    return compile(ast.Module(body=body[i - 2:i + 1], type_ignores=[]), '<bootstrap-dir>', 'exec')
        raise AssertionError('run.py makes no bootstrap_dir')

    def test_the_copy_is_made_and_swept_in_the_own_namespace(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            own = state / 'dn-0123abcd'
            own.mkdir(mode=0o700)
            for root in (state, own):   # a dead runner's copy (no lock, old) at each place
                dead = root / (GP.BOOTSTRAP_PREFIX + 'dead')
                dead.mkdir()
                os.utime(dead, (time.time() - 3600,) * 2)
            ns = {'dns_namespace': own, 'record': {}, 'guest_policy': GP, 'tempfile': tempfile,
                  'workspace': type('W', (), {'output_root': staticmethod(lambda: state)})}
            exec(self.statements(), ns)
            self.addCleanup(ns['bootstrap_dir'].cleanup)
            self.assertEqual(Path(ns['bootstrap_dir'].name).parent, own)
            self.assertEqual(ns['record']['display_bootstrap_swept'], [GP.BOOTSTRAP_PREFIX + 'dead'])
            self.assertFalse((own / (GP.BOOTSTRAP_PREFIX + 'dead')).exists())
            self.assertTrue((state / (GP.BOOTSTRAP_PREFIX + 'dead')).exists())   # not this device's: left alone
            with self.assertRaisesRegex(RuntimeError, 'launch namespace'):
                exec(self.statements(), dict(ns, dns_namespace=None))


if __name__ == '__main__':
    unittest.main()
