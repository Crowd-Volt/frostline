"""lab 3 v81 (review 4.35 F5): dyld_cache._read_only_or_healed re-materializes a cache file whose only problem is a write bit,
so a write descriptor opened while it was writable cannot change the bytes the digest check passed."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dyld_cache  # noqa: E402


class HealTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.p = self.dir / 'dyld_sim_shared_cache_arm64.01'
        self.p.write_bytes(b'cache bytes' * 1000)
        os.chmod(self.p, 0o600)

    def test_heal_replaces_the_inode(self):
        before = self.p.stat().st_ino
        writer = os.open(self.p, os.O_RDWR)   # opened while the file was writable
        healed = []
        self.assertTrue(dyld_cache._read_only_or_healed(self.p, healed))
        self.assertEqual(healed, [self.p.name])
        st = self.p.stat()
        self.assertNotEqual(st.st_ino, before)
        self.assertEqual(st.st_mode & 0o777, 0o444)
        os.pwrite(writer, b'EVIL', 0)          # the old descriptor still writes, but only the old inode
        os.close(writer)
        self.assertEqual(self.p.read_bytes(), b'cache bytes' * 1000)
        self.assertEqual([x.name for x in self.dir.iterdir()], [self.p.name])   # no temporary left behind

    def test_hard_link_keeps_its_own_inode(self):
        other = self.dir / 'other'
        os.link(self.p, other)
        self.assertTrue(dyld_cache._read_only_or_healed(self.p, []))
        self.assertNotEqual(self.p.stat().st_ino, other.stat().st_ino)
        self.assertEqual(other.read_bytes(), self.p.read_bytes())

    def test_read_only_is_untouched(self):
        os.chmod(self.p, 0o444)
        ino = self.p.stat().st_ino
        healed = []
        self.assertTrue(dyld_cache._read_only_or_healed(self.p, healed))
        self.assertEqual((healed, self.p.stat().st_ino), ([], ino))

    def test_switch_off_refuses(self):
        os.environ[dyld_cache.HEAL_ENV] = '0'
        try:
            self.assertFalse(dyld_cache._read_only_or_healed(self.p, []))
        finally:
            del os.environ[dyld_cache.HEAL_ENV]

    def test_symlink_refused(self):
        link = self.dir / 'link'
        link.symlink_to(self.p)
        self.assertFalse(dyld_cache._read_only_or_healed(link, []))


class CappedTest(unittest.TestCase):
    """onboarding-3: the builder's BUILD_SECONDS is its running time. A device's up freezes the build's unit (root 12-16: for
    the device's life), and CLOCK_MONOTONIC runs on while it is frozen: the loop's gap past 1 s moves the deadline."""

    def run_capped(self, jump):
        real, n = time.monotonic, [0]

        def clock():   # the loop's clock jumps JUMP s once, as after a thaw
            n[0] += 1
            return real() + (jump if n[0] > 3 else 0)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / 'log'
        with mock.patch.object(dyld_cache.time, 'monotonic', clock):
            rc, _ = dyld_cache._capped([sys.executable, '-c', 'import time; time.sleep(0.6)'], dict(os.environ), out, 5)
        return rc

    def test_a_frozen_gap_is_not_the_builders_time(self):
        self.assertEqual(self.run_capped(600), 0)

    def test_the_cap_still_ends_a_builder_that_runs_too_long(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / 'log'
        rc, _ = dyld_cache._capped([sys.executable, '-c', 'import time; time.sleep(30)'], dict(os.environ), out, 0.5)
        self.assertEqual(rc, -15)


if __name__ == '__main__':
    unittest.main()
