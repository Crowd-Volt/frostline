#!/usr/bin/env python3
"""lab 3 v82 (L3-0405): dyld_cache.remove_dead_partials removes the working directories of builds and carries whose process
is gone, and only those. Run: python3 -m unittest test_dyld_cache_partials (from runtime/ui-runtime-inputs)."""
import os, subprocess, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dyld_cache

K = 'a' * 64


def dead_pid():
    p = subprocess.Popen([sys.executable, '-c', 'pass'])
    p.wait()
    return p.pid


class Partials(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, name, payload=b'x' * 1000):
        d = self.root / name
        (d / 'host').mkdir(parents=True, mode=0o700)
        f = d / 'host' / 'lib.dylib'
        f.write_bytes(payload)
        f.chmod(0o444)   # published files are read-only; removal must not need a chmod
        return d

    def test_dead_build_and_carry_removed(self):
        pid = dead_pid()
        a = self.make('%s.staging-%d' % (K, pid))
        b = self.make('%s.carry-%d' % (K, pid))
        removed = dyld_cache.remove_dead_partials(self.root)
        self.assertFalse(a.exists())
        self.assertFalse(b.exists())
        self.assertEqual(sorted(n for n, _ in removed), sorted([a.name, b.name]))
        self.assertTrue(all(size == 1000 for _, size in removed))

    def test_live_and_published_kept(self):
        live = self.make('%s.staging-%d' % (K, os.getpid()))
        published = self.make(K)
        other = self.make('notes.staging-%d' % dead_pid())   # not a generation key: never touched
        link_target = self.make('b' * 64)
        link = self.root / ('%s.staging-%d' % ('c' * 64, dead_pid()))
        link.symlink_to(link_target)
        self.assertEqual(dyld_cache.remove_dead_partials(self.root), [])
        for p in (live, published, other, link_target, link):
            self.assertTrue(p.exists() or p.is_symlink(), p)

    def test_missing_root(self):
        self.assertEqual(dyld_cache.remove_dead_partials(self.root / 'absent'), [])


if __name__ == '__main__':
    unittest.main()
