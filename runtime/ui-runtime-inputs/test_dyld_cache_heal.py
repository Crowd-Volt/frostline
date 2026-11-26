"""lab 3 v81 (review 4.35 F5): dyld_cache._read_only_or_healed re-materializes a cache file whose only problem is a write bit,
so a write descriptor opened while it was writable cannot change the bytes the digest check passed."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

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


if __name__ == '__main__':
    unittest.main()
