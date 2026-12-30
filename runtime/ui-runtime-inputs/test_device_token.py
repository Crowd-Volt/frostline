"""coldstart: persisted identities name the file system, not the device number (verdicts.device_token). Synthetic files only.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s runtime/ui-runtime-inputs -p 'test_device_token.py'.

A VM with several disks enumerates them in another order on some boots, so st_dev of the same file system changes across a reboot
(MEASURED lab-board1: the OS disk was sda1 on 4 of 8 boots and sdb1 on the others). A verdict, a view identity or a custody
record that stored st_dev was refused on every such boot. These tests change st_dev under an unchanged tree and check that what
the file system's identity names still holds, and that another file system or another tree still does not.
"""
import importlib.util
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

HERE = Path(__file__).parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verdicts = load('device_token_verdicts', 'verdicts.py')
view_cache = load('device_token_view_cache', 'view_cache.py')


class renumbered:
    """a context in which os.stat, os.lstat and os.scandir entries report every st_dev + offset (same inode, size and times): the
    disks were enumerated in another order"""
    def __init__(self, offset):
        self.offset = offset

    def shift(self, st):
        fields = list(st[:10])
        fields[2] += self.offset
        return os.stat_result(fields + [st.st_atime, st.st_mtime, st.st_ctime, st.st_atime_ns, st.st_mtime_ns, st.st_ctime_ns])

    def __enter__(self):
        real_stat, real_lstat, real_scandir, shift = os.stat, os.lstat, os.scandir, self.shift

        class Entry:
            def __init__(self, entry):
                self._e, self.name, self.path = entry, entry.name, entry.path

            def stat(self, *, follow_symlinks=True):
                return shift(self._e.stat(follow_symlinks=follow_symlinks))

            def __getattr__(self, name):
                return getattr(self._e, name)

        class Scan:
            def __init__(self, path):
                self._it = real_scandir(path)

            def __enter__(self):
                self._it.__enter__()
                return self

            def __exit__(self, *exc):
                return self._it.__exit__(*exc)

            def __iter__(self):
                return (Entry(e) for e in self._it)

            def close(self):
                self._it.close()
        self.patches = [mock.patch.object(os, 'stat', lambda p, *a, **k: shift(real_stat(p, *a, **k))),
                        mock.patch.object(os, 'lstat', lambda p, *a, **k: shift(real_lstat(p, *a, **k))),
                        mock.patch.object(os, 'scandir', Scan)]
        for patch in self.patches:
            patch.start()
        return self

    def __exit__(self, *exc):
        for patch in reversed(self.patches):
            patch.stop()


class DeviceTokenTests(unittest.TestCase):
    def setUp(self):
        verdicts._TOKENS.clear()
        self.addCleanup(verdicts._TOKENS.clear)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def table(self, dev, kind='ext4', point=None):
        return {(os.major(dev), os.minor(dev)): (point or self.dir, kind)}

    def token(self, dev, kind='ext4', fsid=0xabc, stat_dev=None):
        verdicts._TOKENS.clear()
        with mock.patch.object(verdicts, '_mount_points', return_value=self.table(dev, kind)), \
                mock.patch.object(verdicts.os, 'stat', return_value=types.SimpleNamespace(st_dev=dev if stat_dev is None else stat_dev)), \
                mock.patch.object(verdicts.os, 'statvfs', return_value=types.SimpleNamespace(f_fsid=fsid)):
            return verdicts.device_token(dev)

    def test_same_file_system_keeps_its_token_when_the_device_number_changes(self):
        sda1, sdb1 = os.makedev(8, 1), os.makedev(8, 17)
        self.assertEqual(self.token(sda1), self.token(sdb1))
        self.assertEqual(self.token(sda1), 'ext4:abc')

    def test_another_file_system_has_another_token(self):
        self.assertNotEqual(self.token(os.makedev(8, 1), fsid=0xabc), self.token(os.makedev(8, 1), fsid=0xabd))

    def test_file_systems_without_a_uuid_derived_id_keep_the_raw_device_number(self):
        for kind in ('xfs', 'tmpfs', 'overlay'):
            dev = os.makedev(8, 17)
            self.assertEqual(self.token(dev, kind=kind), dev, kind)

    def test_zfs_is_named_by_the_id_of_its_dataset(self):
        """its device number is a new one at each mount, so also at each restart"""
        self.assertEqual(self.token(os.makedev(0, 51), 'zfs', 2748), 'zfs:abc')
        self.assertEqual(self.token(os.makedev(0, 51), 'zfs'), self.token(os.makedev(0, 54), 'zfs'))
        self.assertNotEqual(self.token(os.makedev(0, 51), 'zfs', 1), self.token(os.makedev(0, 51), 'zfs', 2))

    def test_a_zero_fsid_keeps_the_raw_device_number(self):
        dev = os.makedev(8, 17)
        self.assertEqual(self.token(dev, fsid=0), dev)

    def test_a_mount_point_covered_by_another_mount_keeps_the_raw_device_number(self):
        dev = os.makedev(8, 17)
        self.assertEqual(self.token(dev, stat_dev=os.makedev(8, 33)), dev)

    def test_an_unlisted_device_keeps_the_raw_device_number(self):
        dev = os.makedev(8, 17)
        verdicts._TOKENS.clear()
        with mock.patch.object(verdicts, '_mount_points', return_value={}):
            self.assertEqual(verdicts.device_token(dev), dev)

    def test_the_token_is_resolved_again_after_the_ttl(self):
        dev = os.makedev(8, 1)
        verdicts._TOKENS.clear()
        clock = [100.0]
        with mock.patch.object(verdicts.time, 'monotonic', lambda: clock[0]), \
                mock.patch.object(verdicts, '_mount_points', return_value=self.table(dev)), \
                mock.patch.object(verdicts.os, 'stat', return_value=types.SimpleNamespace(st_dev=dev)):
            with mock.patch.object(verdicts.os, 'statvfs', return_value=types.SimpleNamespace(f_fsid=1)):
                first = verdicts.device_token(dev)
            with mock.patch.object(verdicts.os, 'statvfs', return_value=types.SimpleNamespace(f_fsid=2)):
                self.assertEqual(verdicts.device_token(dev), first)   # cached
                clock[0] += verdicts.TOKEN_TTL_S + 1
                self.assertNotEqual(verdicts.device_token(dev), first)   # another file system under the same number

    def test_mount_points_unescape_octal_names(self):
        line = '36 35 8:17 / /mnt/with\\040space rw,relatime shared:1 - ext4 /dev/sdb1 rw\n'
        with mock.patch('builtins.open', mock.mock_open(read_data=line)):
            self.assertEqual(verdicts._mount_points()[(8, 17)], ('/mnt/with space', 'ext4'))

    def test_the_real_root_resolves_to_a_token(self):
        st = os.stat('/')
        self.assertIn(type(verdicts.device_token(st.st_dev)), (int, str))
        self.assertEqual(verdicts.device_token(st.st_dev), verdicts.device_token(st.st_dev))


class VerdictsAcrossRenumberingTests(unittest.TestCase):
    def setUp(self):
        verdicts._TOKENS.clear()
        self.addCleanup(verdicts._TOKENS.clear)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store_dir = root / 'verdicts'
        self.store_dir.mkdir(mode=0o700)
        self.tree = root / 'tree'
        (self.tree / 'sub').mkdir(parents=True)
        (self.tree / 'sub' / 'f').write_bytes(b'payload')
        racy = mock.patch.object(verdicts, 'RACY_S', -1.0)
        racy.start()
        self.addCleanup(racy.stop)
        # the verdict store accepts file systems by type; the temp dir may be on another one
        self.local = mock.patch.object(verdicts.Store, '_local', lambda self, dev: True)
        self.local.start()
        self.addCleanup(self.local.stop)
        # a stable file system identity whatever the device number: what an ext4 UUID gives
        self.token_of = lambda dev: 'fs-uuid-1'
        patch = mock.patch.object(verdicts, 'device_token', lambda dev: self.token_of(dev))
        patch.start()
        self.addCleanup(patch.stop)

    def store(self):
        return verdicts.Store(self.store_dir, [])

    def test_a_file_verdict_survives_a_renumbered_device(self):
        f = self.tree / 'sub' / 'f'
        a = self.store()
        self.assertTrue(a.enabled, a.reason)
        digest = a.sha(f)
        a.flush()
        self.assertEqual((a.misses, a.recorded), (1, 1))
        with renumbered(16):
            b = self.store()
            self.assertEqual(b.sha(f), digest)
            self.assertEqual((b.hits, b.misses), (1, 0))

    def test_a_file_verdict_does_not_cross_to_another_file_system(self):
        f = self.tree / 'sub' / 'f'
        a = self.store()
        a.sha(f)
        a.flush()
        self.token_of = lambda dev: 'fs-uuid-2'
        b = self.store()
        b.sha(f)
        self.assertEqual((b.hits, b.misses), (0, 1))

    def test_a_changed_file_still_misses_after_renumbering(self):
        f = self.tree / 'sub' / 'f'
        a = self.store()
        a.sha(f)
        a.flush()
        f.write_bytes(b'payload!')
        with renumbered(16):
            b = self.store()
            b.sha(f)
            self.assertEqual((b.hits, b.misses), (0, 1))

    def test_a_tree_verdict_survives_a_renumbered_device(self):
        a = self.store()
        payload, before = a.tree_lookup('runtime-before', ['binding'], self.tree)
        self.assertIsNone(payload)
        self.assertTrue(a.tree_record('runtime-before', ['binding'], self.tree, before, b'verified'))
        a.flush()
        with renumbered(16):
            b = self.store()
            payload, after = b.tree_lookup('runtime-before', ['binding'], self.tree)
        self.assertEqual(payload, b'verified')
        self.assertEqual(after, before)

    def test_a_changed_tree_still_misses_after_renumbering(self):
        a = self.store()
        _, before = a.tree_lookup('runtime-before', ['binding'], self.tree)
        a.tree_record('runtime-before', ['binding'], self.tree, before, b'verified')
        a.flush()
        (self.tree / 'sub' / 'added').write_bytes(b'x')
        with renumbered(16):
            payload, _ = self.store().tree_lookup('runtime-before', ['binding'], self.tree)
        self.assertIsNone(payload)

    def test_the_raw_device_number_identity_would_have_missed(self):
        """the behaviour before: with st_dev in the identity the same tree after a renumbering is a miss"""
        f = self.tree / 'sub' / 'f'
        self.token_of = lambda dev: dev
        a = self.store()
        a.sha(f)
        a.flush()
        with renumbered(16):
            b = self.store()
            b.sha(f)
            self.assertEqual((b.hits, b.misses), (0, 1))


class ViewIdentityAcrossRenumberingTests(unittest.TestCase):
    def test_a_stored_view_identity_survives_a_renumbered_device_and_not_a_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = Path(tmp) / 'runtime-resources'
            (view / 'd').mkdir(parents=True)
            (view / 'd' / 'f').write_bytes(b'x')
            (view / 'link').symlink_to('d/f')
            base = lambda root: ('base', 3)
            stable = lambda dev: 'fs-uuid-1'
            with mock.patch.object(view_cache, '_device_token', stable):
                identity = view_cache._link_tolerant(base)
                before = identity(view)
                with renumbered(16):
                    self.assertEqual(identity(view), before)
                (view / 'd' / 'f').write_bytes(b'xy')
                self.assertNotEqual(identity(view), before)


if __name__ == '__main__':
    unittest.main()
