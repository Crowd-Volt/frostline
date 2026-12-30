"""A stored view after a restart that gave its disk another device number. Synthetic files only.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest test_view_device_key (from runtime/ui-runtime-inputs).

A view's identity names the file system. Where that is only a number, the check of a view from before the restart fails, 20 s into a start
that is up by then: `up` ended with "resource view generation differs from its build identity", and only the next one built the view.
"""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import verdicts
import view_cache as VC


class AnotherDeviceNumber(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name)
        self.state = self.top / 'state'
        self.state.mkdir()
        self.source = self.top / 'resource_view.py'
        self.source.write_text('# the kit')
        self.launches, self.name = 0, 51
        identity = verdicts.Store(self.top / 'verdicts', [], read_only=True).tree_identity
        self.identity = lambda root: (identity(root)[0] or 'local', 1)   # whatever the temporary folder is on
        for patch in (mock.patch.object(VC, '_device_token', lambda dev: self.name), mock.patch.object(VC.time, 'sleep', lambda s: None),
                      mock.patch.object(VC, '_mount', lambda view, target, channel=None: {'root': str(view), 'target': str(target)})):
            patch.start()
            self.addCleanup(patch.stop)

    def build(self, *, prefix, **_):
        top = Path(prefix) / 'runtime-resources'
        (top / 'usr').mkdir(parents=True)
        (top / 'usr/file').write_text('iOS')
        return {'view_root': str(top)}

    def key(self, *state):
        return VC.key(self.source, {}, '/r', 'tree', 'base', None, self.top / 'dn-00000000/p', *state)

    def launch(self, *state):
        """one start, as run.py makes it, up to the end of its check: (key, built or reused, why it was ended or None)"""
        self.launches += 1
        prefix = self.top / ('dn-%08x' % self.launches) / 'p'
        prefix.mkdir(parents=True)
        key, doc, aside = VC.passing(self.state, *self.key(*(state or (self.state,))))
        ended = []
        _, info = VC.install(SimpleNamespace(install=self.build), {}, prefix, self.state, key, doc, self.identity, revoke=ended.append, aside=aside)
        for thread in threading.enumerate():
            if thread.name == 'resource-view-check':
                thread.join(10)
        return key, info['state'], (ended or [None])[0]

    def test_the_first_start_after_it_builds_the_view_and_is_not_ended(self):
        first, state, ended = self.launch()
        self.assertEqual((state, ended), ('built', None))
        self.assertEqual(self.launch(), (first, 'reused', None))
        self.name = 52
        other, state, ended = self.launch()
        self.assertEqual((state, ended), ('built', None))   # before: reused, and ended by its own check
        self.assertNotEqual(other, first)
        self.assertEqual(self.launch(), (other, 'reused', None))
        self.name = 51   # sda and sdb change places again
        self.assertEqual(self.launch(), (first, 'reused', None))

    def test_without_the_number_in_the_key_the_check_ends_the_start(self):
        with mock.patch.object(VC, '_numbered', lambda state: {}):
            self.launch()
            self.name = 52
            self.assertIn('differs from its build identity', self.launch()[2])

    def test_a_changed_view_still_ends_the_start(self):
        for self.name in (51, 'zfs:abc', 'ext4:abc'):
            with self.subTest(self.name):
                key = self.launch()[0]
                os.utime(self.state / 'views' / key / 'runtime-resources/usr', ns=(1, 1))
                self.assertEqual(self.launch()[0], key)
                self.assertEqual([p.name[:9] for p in (self.state / 'views').iterdir() if key in p.name], ['.revoked-'])

    def test_a_disk_with_a_lasting_name_keeps_the_keys_it_had(self):
        for self.name in ('ext4:abc', 'btrfs:abc', 'f2fs:abc'):
            self.assertEqual(self.key(self.state), self.key())
            self.assertNotIn('device', self.key(self.state)[1])

    def test_a_view_that_zfs_has_from_before_its_lasting_name_is_not_taken(self):
        old = self.key()[0]
        self.launch(None)   # what the kit before made: no device in the key, the number in the identity
        self.assertTrue((self.state / 'views' / old).is_dir())
        self.name = 'zfs:abc'
        key, state, ended = self.launch()
        self.assertEqual((state, ended), ('built', None))
        self.assertNotEqual(key, old)
        self.assertEqual(self.launch(), (key, 'reused', None))
        self.assertEqual(json.loads((self.state / 'views' / key / 'donor.json').read_text())['key']['device'], self.name)

    def test_the_views_own_disk_counts_and_not_the_one_around_them(self):
        views = self.state / 'views'
        views.mkdir()
        real, seen = os.stat, []

        def look(path, **kw):
            seen.append(Path(path))
            return real(path, **kw)
        with mock.patch.object(VC.os, 'stat', look):
            VC._numbered(self.state)
        self.assertIn(views, seen)
        self.assertNotIn(self.state, seen)


if __name__ == '__main__':
    unittest.main()
