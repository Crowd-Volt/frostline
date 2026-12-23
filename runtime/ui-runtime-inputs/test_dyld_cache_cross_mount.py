"""xct-dyld-cache: a carry whose donor is another mount copies the cache instead of refusing it. Synthetic files only.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest test_dyld_cache_cross_mount (from runtime/ui-runtime-inputs).

On a tenancy-store box every published generation is its own read-only bind inside the launch namespace, so dyld_cache's hard
links from it to the account's state fail with EXDEV (MEASURED lab 3 and lab 5, sealed 4.38.32). The XCUITest view gets a new
generation key after any re-derive, update or overlay, nothing else builds it, and its launches ran without the shared cache.
Here a donor "on another mount" is one whose files os.link refuses with EXDEV, as the kernel does across mounts.
"""
import errno
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import dyld_cache as cache
import test_dyld_cache_trie as trie
import verdicts


def across(*donors, code=errno.EXDEV):
    """os.link refuses a source inside any of donors with EXDEV (another mount); every other link is made"""
    real = os.link
    roots = [str(d) + '/' for d in donors]

    def link(src, dst, *a, **k):
        if any(str(src).startswith(r) for r in roots):
            raise OSError(code, os.strerror(code), str(src))
        return real(src, dst, *a, **k)
    return mock.patch.object(os, 'link', link)


class CrossMountCarry(unittest.TestCase):
    def setUp(self):
        trie.RelocateTest.setUp(self)   # a generation, its view and a receipt made for another device
        token = mock.patch.object(cache, '_token', lambda dev: 'fs-uuid-1')
        token.start()
        self.addCleanup(token.stop)
        self.admit()   # relocates once: the donor now matches this file system

    def admit(self, gen=None, **kw):
        return cache.admit(self.root, gen or self.gen, cache._file_sha256, verdicts.protected, [], self.view, **kw)

    def carry(self, gen):
        return cache.carry(self.root, gen, cache._file_sha256, lambda *_: None, [], self.view)

    def files(self, directory):
        return {p.relative_to(directory): p.stat().st_ino for p in directory.rglob('*') if p.is_file()}

    def test_a_published_donor_is_copied_and_the_copy_admits(self):
        new = dict(self.gen, view='xct-view')
        with across(self.directory):
            result = self.carry(new)
        self.assertEqual(result['state'], 'carried')
        self.assertTrue(result['copied'])
        target = self.root / cache.key(new)
        admitted = self.admit(new, read_only=True)
        self.assertEqual(admitted['matched'], len(cache.HOST) + 1)   # the image and every host-support copy, rebound
        donor = self.files(self.directory)
        mine = self.files(target)
        self.assertEqual(set(mine) - {Path('receipt.json')}, set(donor) - {Path('receipt.json')})
        self.assertFalse(set(mine.values()) & set(donor.values()))   # no inode shared with the other mount
        receipt = json.loads((target / 'receipt.json').read_text())
        self.assertTrue(receipt['carried']['copied'])
        self.assertEqual(sorted(receipt['carried']['rebound']), sorted('/' + rel for rel in cache.HOST_REL))
        trie.check_signature(self, target / cache.BASE)
        self.assertEqual((target / (cache.BASE + '.01')).read_bytes(), self.sub.read_bytes())
        self.assertEqual([p.name for p in self.root.iterdir() if '.carry-' in p.name], [])

    def test_a_donor_the_hard_link_protection_refuses_is_copied_too(self):
        new = dict(self.gen, view='xct-view')
        with across(self.directory, code=errno.EPERM):
            self.assertTrue(self.carry(new)['copied'])
        self.assertEqual(self.admit(new, read_only=True)['matched'], len(cache.HOST) + 1)

    def test_a_donor_on_the_same_mount_is_still_linked(self):
        new = dict(self.gen, view='other-view')
        result = self.carry(new)
        self.assertEqual(result['state'], 'carried')
        self.assertFalse(result['copied'])
        target = self.root / cache.key(new)
        self.assertEqual((target / (cache.BASE + '.01')).stat().st_ino, self.sub.stat().st_ino)
        self.assertEqual((target / 'host' / cache.HOST[0]).stat().st_ino, (self.directory / 'host' / cache.HOST[0]).stat().st_ino)
        self.assertEqual(self.admit(new, read_only=True)['matched'], len(cache.HOST) + 1)

    def test_no_room_for_the_copy_refuses_the_carry_and_leaves_nothing(self):
        new = dict(self.gen, view='xct-view')
        with across(self.directory), mock.patch.dict(os.environ, {cache.store_carry.FLOOR_ENV: '1e9'}):
            with self.assertRaisesRegex(ValueError, 'no room for the shared cache'):
                self.carry(new)
        self.assertFalse((self.root / cache.key(new)).exists())
        self.assertEqual([p.name for p in self.root.iterdir() if '.carry-' in p.name], [])

    def test_a_relocation_from_a_published_donor_is_copied(self):
        new = dict(self.gen, view='xct-view', base_receipt='resealed')   # another base seal: the relocation path
        with across(self.directory):
            result = self.carry(new)
        self.assertEqual(result['state'], 'relocated')
        self.assertTrue(result['copied'])
        target = self.root / cache.key(new)
        self.assertEqual(self.admit(new, read_only=True)['matched'], len(cache.HOST) + 1)
        self.assertFalse(set(self.files(target).values()) & set(self.files(self.directory).values()))

    def test_an_xct_admission_through_admit_keeps_the_plain_key(self):
        kit = self.root / 'kit'
        kit.mkdir()
        (kit / 'KIT-MANIFEST.sha256').write_text('m\n')
        new = dict(self.gen, view='xct-view')
        with mock.patch.object(cache, '_this_kit', lambda: kit):
            self.admit(view='app')
            with across(self.directory):
                self.carry(new)
            self.admit(new, view='xct')
        entry = json.loads((self.root / cache.KITS_FILE).read_text())[cache.kit_id(kit)]
        self.assertEqual(entry['key'], self.directory.name)
        self.assertEqual(entry['keys'], [cache.key(new), self.directory.name])

    def test_no_room_refuses_a_relocation_from_a_published_donor(self):
        new = dict(self.gen, view='xct-view', base_receipt='resealed')
        with across(self.directory), mock.patch.dict(os.environ, {cache.store_carry.FLOOR_ENV: '1e9'}):
            with self.assertRaisesRegex(ValueError, 'no room for the shared cache'):
                self.carry(new)
        self.assertFalse((self.root / cache.key(new)).exists())

    def test_a_disk_that_fills_up_during_the_copy_publishes_nothing(self):
        # two accounts that start to copy at the same moment both saw room for one
        for new in (dict(self.gen, view='xct-view'), dict(self.gen, view='xct-view', base_receipt='resealed')):
            asked = []

            def room(folder, need, asked=asked):
                asked.append(need)
                if need == 0:
                    raise ValueError(cache.store_carry.NO_ROOM)
            with across(self.directory), mock.patch.object(cache.store_carry, 'leaves_room', room):
                with self.assertRaisesRegex(ValueError, 'no room for the shared cache'):
                    self.carry(new)
            self.assertGreater(asked[0], 0)
            self.assertEqual(asked[1:], [0])
            self.assertFalse((self.root / cache.key(new)).exists())
            self.assertEqual([p.name for p in self.root.iterdir() if '.carry-' in p.name or '.relocate-' in p.name], [])

    def test_a_published_generation_is_never_relocated_in_place(self):
        receipt = json.loads(self.receipt.read_text())
        with across(self.directory), self.assertRaisesRegex(ValueError, 'relocated in place'):
            cache._relocate(self.directory, receipt, self.view, cache._file_sha256, lambda *_: None, [])
        self.assertEqual(self.admit(read_only=True)['matched'], len(cache.HOST) + 1)   # the donor is unchanged


if __name__ == '__main__':
    unittest.main()
