#!/usr/bin/env python3
"""store_trust: root's files and the shared store's are told apart by the launcher's read-only mounts, never by an owner id that
reads 65534 inside the account's user namespace. Outside a launcher namespace nothing changes."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('store_trust_t', Path(__file__).resolve().parent / 'store_trust.py')
T = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(T)


class St:
    def __init__(self, uid=65534, mode=stat.S_IFREG | 0o444):
        self.st_uid, self.st_mode = uid, mode


class Outside(unittest.TestCase):
    def setUp(self):
        T._cache.clear()
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.record = Path(self.t.name) / 'userns.json'
        patcher = patch.object(T, 'RECORD', str(self.record))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_no_record_means_no_namespace_and_the_old_rule(self):
        self.assertFalse(T.active())
        self.assertFalse(T.shared('/usr/lib'))
        self.assertTrue(T.root_owned(St(0), '/usr/lib'))
        self.assertFalse(T.root_owned(St(65534), '/usr/lib'))
        self.assertTrue(T.mine_or_shared(St(os.getuid()), '/x'))
        self.assertFalse(T.mine_or_shared(St(65534), '/x'))

    def test_a_record_of_another_account_or_version_is_not_one(self):
        for doc in ({'version': 1, 'uid': os.getuid() + 1, 'trusted': ['/']}, {'version': 2, 'uid': os.getuid(), 'trusted': ['/']}, []):
            T._cache.clear()
            self.record.write_text(json.dumps(doc))
            self.assertFalse(T.active())
        T._cache.clear()
        self.record.write_text('not json')
        self.assertFalse(T.active())


class Inside(unittest.TestCase):
    MOUNTS = [('/', ['rw']), ('/opt/kit', ['ro', 'nosuid']), ('/var/lib/frostline', ['rw']), ('/var/lib/frostline/derived', ['ro']),
              ('/var/lib/frostline/cache/runtimes', ['rw']), ('/etc/frostline', ['ro'])]

    def setUp(self):
        T._cache.clear()
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        record = Path(t.name) / 'userns.json'
        record.write_text(json.dumps({'version': 1, 'uid': os.getuid(),
                                      'trusted': ['/opt/kit', '/var/lib/frostline/derived', '/var/lib/frostline/cache/runtimes', '/etc/frostline']}))
        for p in (patch.object(T, 'RECORD', str(record)),
                  patch.object(T, '_mounts', lambda: sorted(self.MOUNTS, key=lambda m: -len(m[0]))),
                  patch.object(T.os.path, 'realpath', lambda p: p)):
            p.start()
            self.addCleanup(p.stop)

    def test_files_of_the_kit_and_store_are_root_s(self):
        self.assertTrue(T.active())
        self.assertTrue(T.root_owned(St(65534), '/opt/kit/stack/tools/x.py'))
        self.assertTrue(T.root_owned(St(65534), '/var/lib/frostline/derived/icu/receipt.json'))
        self.assertTrue(T.root_owned(St(os.getuid()), '/etc/frostline/run'))   # the holder's own tmpfs, read-only

    def test_everything_else_with_the_overflow_owner_is_not(self):
        for path in ('/home/other/file', '/opt/other/file', '/var/lib/frostline/apps/x', '/usr/bin/sudo', '/tmp/x'):
            self.assertFalse(T.root_owned(St(65534), path), path)
            self.assertFalse(T.mine_or_shared(St(65534), path), path)

    def test_a_trusted_name_on_a_writable_mount_is_not_trusted(self):
        # runtimes is recorded but the mount there is rw now (someone remounted it): the check reads the mount, not the record
        self.assertFalse(T.shared('/var/lib/frostline/cache/runtimes/ios/RuntimeRoot'))

    def test_the_account_s_own_files_stay_its_own(self):
        self.assertTrue(T.mine_or_shared(St(os.getuid()), '/var/lib/frostline/verdicts/x'))
        self.assertFalse(T.root_owned(St(os.getuid()), '/var/lib/frostline/verdicts/x'))

    def test_protected_dir_needs_no_group_or_other_write(self):
        self.assertTrue(T.protected_dir(St(65534, stat.S_IFDIR | 0o755), '/var/lib/frostline/derived'))
        self.assertFalse(T.protected_dir(St(65534, stat.S_IFDIR | 0o775), '/var/lib/frostline/derived'))
        self.assertFalse(T.protected_dir(St(65534, stat.S_IFDIR | 0o755), '/var/lib/frostline/apps'))


if __name__ == '__main__':
    unittest.main()
