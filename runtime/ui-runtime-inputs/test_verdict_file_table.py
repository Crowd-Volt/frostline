#!/usr/bin/env python3
"""The file verdicts are an indexed table (launch CPU): a launch reads only the rows it asks for."""
import hashlib
import importlib.util
import os
from pathlib import Path
import stat
import tempfile
import time
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('verdicts_table', Path(__file__).resolve().parent / 'verdicts.py')
V = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(V)


class FileTable(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dir = self.root / 'verdicts'
        self.dir.mkdir(mode=0o700)
        os.chmod(self.dir, 0o700)
        # a file just written is "racy", and the temporary directory's file system need not be in LOCAL_FS; these tests are
        # about the table, not those two rules
        for patcher in (patch.object(V, 'RACY_S', -1.0), patch.object(V.Store, '_local', lambda self, dev: True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def store(self, **kw):
        return V.Store(self.dir, [], **kw)

    def file(self, name, data=b'one'):
        path = self.root / name
        path.write_bytes(data)
        return path

    def record(self, path):
        s = self.store()
        digest = s.sha(path)
        s.flush()
        return digest

    def test_a_recorded_file_is_named_without_reading_it(self):
        path = self.file('a')
        digest = self.record(path)
        s = self.store()
        self.assertEqual(s.sha(path), digest)
        self.assertEqual((s.hits, s.misses), (1, 0))

    def test_this_process_sees_its_own_unflushed_row(self):
        path = self.file('a')
        s = self.store()
        s.sha(path)
        s.sha(path)
        self.assertEqual((s.hits, s.misses), (1, 1))

    def test_a_changed_file_is_hashed_again(self):
        path = self.file('a')
        self.record(path)
        time.sleep(0.02)
        path.write_bytes(b'two')
        s = self.store()
        self.assertEqual(s.sha(path), hashlib.sha256(b'two').hexdigest())
        self.assertEqual((s.hits, s.misses), (0, 1))

    def test_two_writers_keep_each_others_rows(self):
        a, b = self.file('a'), self.file('b', b'bee')
        first, second = self.store(), self.store()
        first.sha(a)
        second.sha(b)
        first.flush()
        second.flush()
        s = self.store()
        s.sha(a)
        s.sha(b)
        self.assertEqual((s.hits, s.misses), (2, 0))

    def test_the_table_is_0600_under_any_umask(self):
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        self.record(self.file('a'))
        self.assertEqual(stat.S_IMODE(os.stat(self.dir / V.CONTENT_DB).st_mode), 0o600)

    def test_a_table_others_can_write_is_not_read(self):
        path = self.file('a')
        self.record(path)
        os.chmod(self.dir / V.CONTENT_DB, 0o666)
        s = self.store()
        s.sha(path)
        self.assertEqual((s.hits, s.misses), (0, 1))
        self.assertIn('group/other write', s.summary()['content_error'])

    def test_a_symlinked_table_is_not_followed(self):
        outside = self.root / 'outside'
        outside.write_bytes(b'')
        os.symlink(outside, self.dir / V.CONTENT_DB)
        path = self.file('a')
        s = self.store()
        self.assertEqual(s.sha(path), hashlib.sha256(b'one').hexdigest())
        s.flush()
        self.assertEqual(outside.read_bytes(), b'')

    def test_a_file_that_is_not_a_database_is_replaced(self):
        (self.dir / V.CONTENT_DB).write_bytes(b'not a database' * 512)
        os.chmod(self.dir / V.CONTENT_DB, 0o600)
        path = self.file('a')
        broken = self.store()
        self.assertEqual(broken.sha(path), hashlib.sha256(b'one').hexdigest())
        broken.flush()
        self.record(path)
        s = self.store()
        s.sha(path)
        self.assertEqual(s.hits, 1)

    def test_read_only_creates_and_writes_nothing(self):
        path = self.file('a')
        s = self.store(read_only=True)
        s.sha(path)
        s.flush()
        self.assertEqual(list(self.dir.iterdir()), [])
        self.record(path)
        before = (self.dir / V.CONTENT_DB).read_bytes()
        other = self.file('b', b'bee')
        s = self.store(read_only=True)
        s.sha(path)
        s.sha(other)
        s.flush()
        self.assertEqual(s.hits, 1)
        self.assertEqual((self.dir / V.CONTENT_DB).read_bytes(), before)

    def test_a_store_disabled_after_construction_hashes_every_file(self):
        path = self.file('a')
        self.record(path)
        s = self.store()
        s.enabled = False   # run.py: a verdict store inside a launch namespace
        s.sha(path)
        self.assertEqual((s.hits, s.misses, s.recorded), (0, 1, 0))

    def test_prune_drops_expired_and_unused_rows_only(self):
        a, b, c = self.file('a'), self.file('b', b'bee'), self.file('c', b'sea')
        s = self.store()
        for path in (a, b, c):
            s.sha(path)
        s.flush()
        now = time.time()
        db = s._files._db
        ino = {p: os.stat(p).st_ino for p in (a, b, c)}
        with db:
            db.execute('UPDATE file SET recorded = ? WHERE ino = ?', (now - V.MAX_AGE_S - 1, ino[a]))
            db.execute('UPDATE file SET used = ? WHERE ino = ?', (now - V.UNUSED_S - 1, ino[b]))
            db.execute('DELETE FROM meta')
        t = self.store()
        t.sha(self.file('d', b'dee'))
        t.flush()
        self.assertEqual(t.summary()['pruned'], 2)
        left = {r[0] for r in t._files._db.execute('SELECT ino FROM file')}
        self.assertEqual(left, {ino[c], os.stat(self.root / 'd').st_ino})

    def test_a_use_is_logged_so_a_used_row_survives(self):
        path = self.file('a')
        self.record(path)
        old = time.time() - 2 * V.USE_LOG_S
        db = self.store()._files._connect()
        with db:
            db.execute('UPDATE file SET recorded = ?, used = ?', (old, old))
        t = self.store()
        t.sha(path)
        t.flush()
        row = t._files._db.execute('SELECT used FROM file WHERE ino = ?', (os.stat(path).st_ino,)).fetchone()
        self.assertGreater(row[0], old + V.USE_LOG_S)



class BusyIsTransient(unittest.TestCase):
    """a reader holding a lock (REVIEW-1669 note 1) costs a launch at most BUSY_S and does not turn the table off"""

    def test_a_held_read_lock_is_a_quick_miss_and_the_next_write_lands(self):
        import sqlite3, tempfile, time as _t
        with tempfile.TemporaryDirectory() as d:
            table = V.FileVerdicts(d, read_only=False)
            self.assertTrue(table.write({(1, 2): (3, 4, 5, 'ab' * 32, _t.time())}, {}))
            holder = sqlite3.connect('file:%s?mode=ro' % table.path, uri=True)
            holder.execute('BEGIN')
            holder.execute('SELECT * FROM file').fetchall()   # a shared lock, as a guest could hold
            started = _t.monotonic()
            self.assertFalse(table.write({(1, 3): (3, 4, 5, 'cd' * 32, _t.time())}, {}))
            self.assertLess(_t.monotonic() - started, V.BUSY_S + 1.0)
            self.assertIsNone(table.error)
            holder.rollback()
            holder.close()
            self.assertTrue(table.write({(1, 3): (3, 4, 5, 'cd' * 32, _t.time())}, {}))
            self.assertIsNotNone(table.get((1, 3)))

if __name__ == '__main__':
    unittest.main()
