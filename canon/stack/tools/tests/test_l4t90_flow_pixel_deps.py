"""lab 4 t90: a clean box without Pillow/numpy: doctor --host warns with the apt line, and `frostline flow` on a scoreboard
.json flow stops before launching with the same line (it used to fail every step's ready wait with "No module named 'PIL'")."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

STACK = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(STACK / 'tools'))
import frostline_hostcheck as HC   # noqa: E402

REAL_FIND = importlib.util.find_spec


def pixel_check(home, missing):
    cfg = types.SimpleNamespace(state=str(home / 'state'), cache=str(home / 'cache'), stack=str(home / 'stack'), installed=False)
    fake = lambda name, *a, **k: None if name in missing else REAL_FIND(name, *a, **k)
    with mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(home)}), mock.patch.object(importlib.util, 'find_spec', fake), \
            mock.patch.object(HC.subprocess, 'run', side_effect=OSError('no subprocess in this test')):
        try:
            checks = HC.run(cfg)['checks']
        except OSError:
            raise unittest.SkipTest('hostcheck needs a subprocess before the pixel check on this host')
    return next(c for c in checks if c['name'] == 'flow pixel checks')


class PixelDeps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / 'state').mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_doctor_warns_without_pillow(self):
        c = pixel_check(self.home, {'PIL'})
        self.assertEqual(c['status'], 'warn')
        self.assertIn('python3-pil', c['fix'])

    def test_doctor_ok_when_present(self):
        if REAL_FIND('PIL') is None or REAL_FIND('numpy') is None:
            raise unittest.SkipTest('this host has no Pillow/numpy')
        self.assertEqual(pixel_check(self.home, set())['status'], 'ok')

    def test_installer_installs_them(self):
        s = (STACK / 'kit/install.sh').read_text()
        pk = next(l for l in s.splitlines() if l.startswith('PKGS=('))
        late = next(l for l in s.splitlines() if l.startswith('LATE=('))
        for p in ('python3-pil', 'python3-numpy'):
            self.assertIn(p, pk)
            self.assertIn(p, late)   # in the background with binutils, not on the install's critical path

    def test_flow_stops_up_front_without_pillow(self):
        flow = next((STACK / 'scoreboard/flows').glob('*.json'))
        # -S drops site/dist-packages, so neither Pillow nor numpy imports (as on a clean Ubuntu box)
        p = subprocess.run([sys.executable, '-S', '-B', str(STACK / 'scoreboard/run.py'), '--flow', str(flow), '--live'],
                           capture_output=True, text=True, timeout=60, cwd=str(STACK / 'scoreboard'))
        o = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(p.returncode, 1)
        self.assertEqual(o['error'], 'missing-dependency')
        self.assertIn('python3-pil python3-numpy', o['next'])


if __name__ == '__main__':
    unittest.main()
