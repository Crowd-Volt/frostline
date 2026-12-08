#!/usr/bin/env python3
"""lab 3 v82 (L3-0405): dyld_cache.remove_dead_partials removes the working directories of builds and carries whose process
is gone, and only those. Run: python3 -m unittest test_dyld_cache_partials (from runtime/ui-runtime-inputs)."""
import os, subprocess, sys, tempfile, unittest
from unittest import mock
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

    def test_live_build_hidden_from_proc_kept(self):
        # D314: a device tree has its own procfs, mounted hidepid=invisible, so another device's live builder (same account,
        # same pid namespace) has no /proc entry there. MEASURED lab 6: an `up` beside a running cache build removed its
        # <key>.staging-<pid> and the build failed (FileNotFoundError). Liveness must not depend on what /proc shows.
        live = self.make('%s.staging-%d' % (K, os.getpid()))
        hidden = '/proc/%d' % os.getpid()
        real = os.path.exists
        with mock.patch.object(dyld_cache.os.path, 'exists', lambda q: False if str(q) == hidden else real(q)):
            self.assertEqual(dyld_cache.remove_dead_partials(self.root), [])
        self.assertTrue(live.exists())

    def test_live_build_in_another_domain_kept(self):
        # On a device the sibling tree's builder is in another Landlock domain with signal scoping: kill(pid, 0) answers EPERM
        # (the pid exists; the signal is refused). That is alive.
        live = self.make('%s.staging-%d' % (K, os.getpid()))
        hidden = '/proc/%d' % os.getpid()
        real = os.path.exists

        def scoped(pid, sig):
            raise PermissionError(1, 'Operation not permitted')
        with mock.patch.object(dyld_cache.os.path, 'exists', lambda q: False if str(q) == hidden else real(q)), \
                mock.patch.object(dyld_cache.os, 'kill', scoped):
            self.assertEqual(dyld_cache.remove_dead_partials(self.root), [])
        self.assertTrue(live.exists())

    def test_impossible_pid_is_dead(self):
        a = self.make('%s.staging-%d' % (K, 10 ** 30))
        b = self.make('%s.carry-0' % K)
        self.assertEqual(sorted(n for n, _ in dyld_cache.remove_dead_partials(self.root)), sorted([a.name, b.name]))

    def test_missing_root(self):
        self.assertEqual(dyld_cache.remove_dead_partials(self.root / 'absent'), [])


if __name__ == '__main__':
    unittest.main()
