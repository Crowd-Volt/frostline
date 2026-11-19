"""lab 4 L4-0189 (dogfood 4.34 #11): doctor ranks the app's own error lines and JS exceptions above runtime noise.
On the dogfood RN Skia bundle doctor's top five were notification_center/runningboard bootstrap misses and accessibility
dlopen failures; the 400+ "[skia] ** ERROR **" lines were not mentioned. Fixture: fixtures/doctor-dogfood-434 (README).
Run: python3 -m unittest canon/stack/tools/tests/test_doctor_app_errors.py"""
from _scratch import scratch_dir
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
FIX = Path(__file__).resolve().parent / 'fixtures/doctor-dogfood-434'


class DoctorAppErrors(unittest.TestCase):
    def doctor(self, layout='app'):
        t = Path(scratch_dir())
        run = t / 'run'
        shutil.copytree(FIX / 'app', run / layout)
        out = t / 'out'
        p = subprocess.run([sys.executable, '-B', str(TOOLS / 'frostline_doctor.py'), str(run), '-o', str(out)],
                           capture_output=True, text=True, timeout=120, env={'OS_ACTIVITY_MODE': 'disable', 'PATH': '/usr/bin:/bin'})
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        d = json.loads((out / 'doctor.json').read_text())
        return (d['runs'][0] if 'runs' in d else d)['findings']

    def check(self, fs):
        titles = [f['title'] for f in fs]
        top2 = titles[:3]   # the three app findings, before any runtime line
        self.assertTrue(any(x.startswith('App error [skia]: Failed to create render pipeline') for x in top2), titles[:6])
        self.assertTrue(any(x.startswith('JS js_error: TypeError') for x in top2), titles[:6])
        noise = [i for i, f in enumerate(fs) if f.get('known_noise')]
        self.assertEqual(len(noise), 4, titles)
        self.assertGreater(min(noise), max(i for i, f in enumerate(fs) if f['title'].startswith(('App error', 'JS js_error'))))
        skia = next(f for f in fs if 'Async pipeline' in f['title'])
        self.assertEqual(skia['count'], 2)
        self.assertEqual(skia['category'], 'app')

    def test_app_errors_rank_first(self):
        self.check(self.doctor('app'))

    def test_public_launch_dir_is_read_as_the_app_log(self):   # STATE/launch/r/... (the alias users see)
        self.check(self.doctor('launch'))


if __name__ == '__main__':
    unittest.main()
