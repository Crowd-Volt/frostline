"""coldstart: dyld_cache stores the file system (verdicts.device_token), not st_dev, in what outlives a boot. Synthetic files only.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest test_dyld_cache_device_token (from runtime/ui-runtime-inputs).

A boot that enumerates the disks in another order renumbers st_dev (MEASURED lab-board1: sda1/sdb1 on half the boots). A
receipt or admission verdict that named it was refused (a read-only admission raised MovedCache, a read-write one relocated the
cache and re-verified every image) although no inode had moved. The cache bytes hold only inode and mtime, never a device; the
device compared inside one call (dyld_sim's own test) stays the live number.
"""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import patch

import dyld_cache as cache
import test_dyld_cache_trie as trie
import verdicts


def renumbered(offset):
    """every os.stat / os.lstat reports st_dev + offset: the disks were enumerated in another order"""
    real_stat, real_lstat = os.stat, os.lstat

    def shift(st):
        fields = list(st[:10])
        fields[2] += offset
        return os.stat_result(fields + [st.st_atime, st.st_mtime, st.st_ctime, st.st_atime_ns, st.st_mtime_ns, st.st_ctime_ns])
    return mock.patch.multiple(os, stat=lambda p, *a, **k: shift(real_stat(p, *a, **k)), lstat=lambda p, *a, **k: shift(real_lstat(p, *a, **k)))


class Helpers(unittest.TestCase):
    def test_a_stored_device_is_the_live_one_by_token_or_by_the_raw_number_of_an_older_receipt(self):
        with mock.patch.object(cache, '_token', lambda dev: 'fs-uuid-1'):
            self.assertTrue(cache._device_is('fs-uuid-1', 2065))
            self.assertTrue(cache._device_is(2065, 2065))   # a receipt made before: the raw number still matches itself
            self.assertFalse(cache._device_is(2049, 2065))   # ... and not another device
            self.assertFalse(cache._device_is('fs-uuid-2', 2065))
            self.assertEqual(cache._persist((2065, 7, 100, 5, 6)), ['fs-uuid-1', 7, 100, 5, 6])

    def test_the_helpers_use_verdicts_device_token(self):
        st = os.stat('/')
        self.assertEqual(cache._token(st.st_dev), verdicts.device_token(st.st_dev))


class AcrossRenumbering(unittest.TestCase):
    def setUp(self):
        trie.RelocateTest.setUp(self)   # a generation, its view and a receipt made for another device
        token = mock.patch.object(cache, '_token', lambda dev: 'fs-uuid-1')   # one file system, whatever its device number
        token.start()
        self.addCleanup(token.stop)
        self.verdicts = Path(tempfile.mkdtemp(dir=self.root))
        self.verdicts.chmod(0o700)

    def admit(self, **kw):
        return trie.RelocateTest.admit(self, **kw)

    def receipt_json(self):
        return json.loads(self.receipt.read_text())

    def test_the_receipt_a_relocation_writes_names_the_file_system(self):
        self.admit()
        self.assertEqual(self.receipt_json()['identities']['/usr/lib/image'][0], 'fs-uuid-1')

    def test_an_admission_survives_a_renumbered_device_without_relocating(self):
        self.admit()   # relocates once (the fixture's receipt is for another device) and rewrites the receipt
        inode = self.main.stat().st_ino
        with renumbered(16):
            admitted = self.admit(read_only=True)   # a read-only admission cannot relocate: before, this raised MovedCache
            self.assertEqual(admitted['matched'], len(cache.HOST) + 1)
            self.assertNotIn('ctime_only', admitted['timing'])   # the image identity matched whole: device, inode, size, mtime, ctime
            self.assertNotIn('relocation', self.admit())   # nor does a read-write one
        self.assertEqual(self.main.stat().st_ino, inode)

    def test_an_image_whose_ctime_alone_changed_is_still_accepted_after_a_renumbered_device(self):
        self.admit()
        os.chmod(self.image, 0o600)   # ctime only: another kit's view build hard-links the shared inode
        with renumbered(16):
            admitted = self.admit(read_only=True)
        self.assertEqual(admitted['timing']['ctime_only'], 1)

    def test_a_carry_after_a_renumbered_device_is_a_carry_not_a_relocation(self):
        self.admit()
        new = dict(self.gen, view='new-host-view')   # the same base seal: only the device differs
        with renumbered(16):
            result = cache.carry(self.root, new, cache._file_sha256, lambda *_: None, [], self.view)
            self.assertNotEqual(result['state'], 'relocated')   # the cached images are the same files: checked and carried
            admitted = cache.admit(self.root, new, cache._file_sha256, lambda *_: None, [], self.view, read_only=True)
        self.assertEqual(admitted['matched'], len(cache.HOST) + 1)
        carried = json.loads((self.root / cache.key(new) / 'receipt.json').read_text())
        self.assertEqual(carried['identities']['/usr/lib/image'][0], 'fs-uuid-1')   # and its receipt names the file system too
        self.assertEqual(carried['carried']['rebound'], [])   # no image was treated as another file

    def test_a_new_inode_of_the_same_size_on_a_renumbered_disk_requires_a_rebuild(self):
        """the file half of the stored identity: the file system's name alone never admits another file"""
        self.admit()
        before = os.stat(self.image)
        swapped = self.image.with_name('image.new')
        swapped.write_bytes(self.image.read_bytes())
        os.utime(swapped, ns=(before.st_atime_ns, before.st_mtime_ns))
        os.replace(swapped, self.image)
        after = os.stat(self.image)
        self.assertEqual((after.st_size, after.st_mtime_ns, after.st_dev), (before.st_size, before.st_mtime_ns, before.st_dev))
        self.assertNotEqual(after.st_ino, before.st_ino)
        # dyld_sim's own inode/mtime test would send this to relocation first; with it passing, the receipt's identity decides
        passes = mock.patch.object(cache, 'identity_problems', return_value=([], len(cache.HOST) + 1, 0))
        with renumbered(16), passes, self.assertRaisesRegex(cache.RebuildRequired, 'image file changed since generation: /usr/lib/image'):
            self.admit()

    def test_another_file_system_still_requires_relocation(self):
        self.admit()
        with renumbered(16), mock.patch.object(cache, '_token', lambda dev: 'fs-uuid-2'):
            with self.assertRaises(cache.MovedCache):
                self.admit(read_only=True)

    def test_the_raw_device_number_in_a_receipt_would_have_been_refused(self):
        """the behaviour before: a stored raw st_dev against a renumbered device"""
        with mock.patch.object(cache, '_token', lambda dev: dev):
            self.admit()
            with renumbered(16), self.assertRaises(cache.MovedCache):
                self.admit(read_only=True)

    def test_a_receipt_made_with_the_raw_device_number_still_admits_on_the_same_device(self):
        self.admit()
        receipt = self.receipt_json()
        live = os.stat(self.image).st_dev
        for ident in receipt['identities'].values():
            ident[0] = live   # what a receipt made before this change holds
        self.receipt.chmod(0o644)
        self.receipt.write_text(json.dumps(receipt))
        self.receipt.chmod(0o444)
        self.assertEqual(self.admit(read_only=True)['matched'], len(cache.HOST) + 1)

    def test_the_admission_verdict_survives_a_renumbered_device(self):
        binding = {'key': 'view-key', 'identity': 'view-identity'}
        self.admit()
        first = self.admit(view_binding=binding, verdict_dir=self.verdicts)   # a full admission, recorded
        self.assertNotIn('verdict', first)
        with renumbered(16):
            second = self.admit(view_binding=binding, verdict_dir=self.verdicts)
        self.assertEqual(second['verdict'], 'recorded admission of this view generation')

    def test_the_admission_verdict_is_refused_for_another_file_system(self):
        binding = {'key': 'view-key', 'identity': 'view-identity'}
        self.admit()
        self.admit(view_binding=binding, verdict_dir=self.verdicts)
        with mock.patch.object(cache, '_token', lambda dev: 'fs-uuid-2'):
            again = self.admit(view_binding=binding, verdict_dir=self.verdicts)
        self.assertNotIn('verdict', again)


class TwoFileSystems(unittest.TestCase):
    """issue #3: the runtime on a tmpfs, the launch views on the disk. /proc stands in for the other file system: a real st_dev."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.view, self.root = Path(tmp.name) / 'view', Path(tmp.name) / 'dyld'
        self.root.mkdir(mode=0o700)
        for rel in ('usr/lib/dyld_sim', *cache.FILE_SYSTEM_PROBES):
            p = self.view / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'image')

    def elsewhere(self, rel):
        (self.view / rel).unlink()
        (self.view / rel).symlink_to('/proc/version')

    def build(self):
        with patch.object(cache, '_input_tree', side_effect=AssertionError('the images were copied')):
            return cache.generate(self.root, {}, None, lambda *a: None, [], self.view, self.view, self.view, 'x', {}, self.root / 'log')

    def test_one_file_system_is_no_problem(self):
        self.assertIsNone(cache.file_systems_apart(self.view, self.root))
        (self.view / cache.FILE_SYSTEM_PROBES[0]).unlink()   # a runtime without one of the probes
        self.assertIsNone(cache.file_systems_apart(self.view, self.root))

    def test_an_image_on_another_one_refuses_the_build_before_it_starts(self):
        for rel in cache.FILE_SYSTEM_PROBES:
            with self.subTest(rel):
                self.setUp()
                self.elsewhere(rel)
                with self.assertRaisesRegex(ValueError, 'two file systems.*%s.*put both on one' % rel.rsplit('/', 1)[1].replace('.', '[.]')):
                    self.build()
                self.assertEqual(list(self.root.iterdir()), [])   # nothing staged

    def test_the_cache_folder_on_another_one_is_named(self):
        self.assertIn('/proc and the launch view', cache.file_systems_apart(self.view, '/proc'))

    def test_a_view_without_dyld_sim_is_not_judged(self):
        self.elsewhere(cache.FILE_SYSTEM_PROBES[0])
        (self.view / 'usr/lib/dyld_sim').unlink()
        self.assertIsNone(cache.file_systems_apart(self.view, self.root))


class BuildNamesTheFileSystem(unittest.TestCase):
    def setUp(self):
        trie.TrieAllocation.setUp(self)

    def test_the_receipt_of_a_new_generation_stores_the_file_system_not_the_device_number(self):
        trie.TrieAllocation.small(self)
        originals = {p.name: p.read_bytes() for p in (self.main, self.sub, self.map)}
        prefix = self.root / 'prefix'
        for rel in cache.HOST_REL:
            p = prefix / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'host fixture')
        sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
        gen = {'host': {n: sha(prefix / rel) for n, rel in zip(cache.HOST, cache.HOST_REL)}}

        def inputs(view, destination, *_):
            destination.mkdir()
            return {'/image': (777, 2, 3)}, [('/alias', '/image')], {'/image': (777, 2, 100, 4, 5)}

        def builder(cmd, *args):
            out = Path(cmd[cmd.index('-cache_dir') + 1].removeprefix(cache.SYSTEM_ROOT))
            for name, data in originals.items():
                (out / (cache.BASE + '.map' if name == 'cache.map' else name)).write_bytes(data)
            return 0, 0
        with patch.object(cache, '_token', lambda dev: 'fs-uuid-%d' % dev), patch.object(cache, '_input_tree', side_effect=inputs), \
                patch.object(cache, '_capped', side_effect=builder), patch.object(cache, 'link_host'), \
                patch.object(cache, '_rebind', return_value=0), patch.object(cache, '_identity', return_value=(777, 2, 3)), \
                patch.object(cache, 'image_table', return_value=[('/image', 3, 2)]), \
                patch.object(cache, 'identity_problems', return_value=([], 0, 0)):
            result = cache.generate(self.root / 'generations', gen, sha, lambda *a: None, [], prefix, self.root / 'view',
                                    self.root / 'tools', 'not-executed', {}, self.root / 'log')
        receipt = json.loads((Path(result['directory']) / 'receipt.json').read_text())
        self.assertEqual(receipt['identities'], {'/image': ['fs-uuid-777', 2, 100, 4, 5]})


if __name__ == '__main__':
    unittest.main()
