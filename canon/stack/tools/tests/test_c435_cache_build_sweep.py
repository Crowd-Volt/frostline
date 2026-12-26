"""canon4.35: frostline_views.sweep_dead_cache_builds removes protected/dyld/<key>.staging-<pid> only when that pid is gone."""
from _scratch import scratch_dir
import fcntl
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
spec = importlib.util.spec_from_file_location('fl_views_c435', HERE / 'frostline_views.py')
V = importlib.util.module_from_spec(spec)
spec.loader.exec_module(V)


class Sweep(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_dead_builder_removed_live_kept_final_untouched(self):
        p = subprocess.Popen(['true']); p.wait()
        dead = self.d / ('k1.staging-%d' % p.pid)
        (dead / 'host').mkdir(parents=True)
        (dead / 'host' / 'f').write_bytes(b'x' * 4096)
        os.chmod(dead / 'host' / 'f', 0o444); os.chmod(dead / 'host', 0o500)
        live = self.d / ('k2.staging-%d' % os.getpid()); live.mkdir()
        final = self.d / 'k3'; final.mkdir()
        out = V.sweep_dead_cache_builds(self.d)
        self.assertFalse(dead.exists())
        self.assertTrue(live.exists())
        self.assertTrue(final.exists())
        self.assertEqual(len(out['removed']), 1)
        self.assertEqual(out['errors'], [])

    def test_dead_carry_removed_live_carry_kept(self):
        """canon4.35.1 (lab 3 v82 L3-0405): <key>.carry-<pid> as well"""
        p = subprocess.Popen(['true']); p.wait()
        dead = self.d / ('k1.carry-%d' % p.pid); (dead / 'host').mkdir(parents=True)
        live = self.d / ('k2.carry-%d' % os.getpid()); live.mkdir()
        other = self.d / ('k3.carried-%d' % p.pid); other.mkdir()   # not a working directory name
        out = V.sweep_dead_cache_builds(self.d)
        self.assertFalse(dead.exists())
        self.assertTrue(live.exists())
        self.assertTrue(other.exists())
        self.assertEqual(len(out['removed']), 1)

    def test_dead_relocation_and_interrupted_sweep_are_collected(self) -> None:
        child = subprocess.Popen(['true'])
        child.wait()
        for prefix in ('', '.gc-'):
            retired = self.d / f'{prefix}{"a" * 64}.relocate-{child.pid}'
            (retired / 'host').mkdir(parents=True)
            (retired / 'host' / 'kept').write_bytes(b'cache')
            (retired / 'host').chmod(0o555)
        report = V.sweep_dead_cache_builds(self.d)
        self.assertFalse(list(self.d.iterdir()))
        self.assertEqual(report['errors'], [])

    def test_a_folder_with_two_numbers_is_told_by_its_lock(self) -> None:
        """A walled device numbers its own processes: the first number says nothing outside it, alive or not"""
        gone = subprocess.Popen(['true'])
        gone.wait()
        works = self.d / f'k1.staging-{gone.pid}-77'
        works.mkdir()
        fd = os.open(works, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        left = self.d / f'k2.staging-{os.getpid()}-78'
        left.mkdir()
        out = V.sweep_dead_cache_builds(self.d)
        self.assertTrue(works.exists())
        self.assertFalse(left.exists())
        self.assertEqual((len(out['removed']), len(out['kept_live']), out['errors']), (1, 1, []))

    def test_dry_run_keeps(self):
        p = subprocess.Popen(['true']); p.wait()
        dead = self.d / ('k1.staging-%d' % p.pid); dead.mkdir()
        out = V.sweep_dead_cache_builds(self.d, dry_run=True)
        self.assertTrue(dead.exists())
        self.assertEqual(len(out['removed']), 1)


if __name__ == '__main__':
    unittest.main()
