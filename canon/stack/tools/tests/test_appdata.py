"""canon4.25 goal 1: app data saved at the end of a launch (tools/appdata.py) and restored over the next launch's seed
(the runner's app_data_restore, loaded from the provider's run.py source or the generated stack/runner/run.py)."""
from _scratch import scratch_dir
import ast
import contextlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import appdata  # noqa: E402
from _names import RUNNER_PY


def _runner_restore():
    cands = [HERE.parents[1] / 'runner/run.py', HERE.parents[3] / RUNNER_PY,
             HERE.parents[2] / 'frostline' / RUNNER_PY]
    src = next(p for p in cands if p.is_file() and 'def app_data_restore' in p.read_text())
    tree = ast.parse(src.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'app_data_restore')
    ns = {'os': os, 'json': json, 'shutil': shutil, 'time': time, 'Path': Path}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(src), 'exec'), ns)
    return ns['app_data_restore']


def _runner_geo_caches():
    """The runner's geo_caches (with DEVICE_CACHES and device_cache_merge), from the same run.py source."""
    cands = [HERE.parents[1] / 'runner/run.py', HERE.parents[3] / RUNNER_PY,
             HERE.parents[2] / 'frostline' / RUNNER_PY]
    src = next((p for p in cands if p.is_file() and 'def geo_caches' in p.read_text()), None)
    if src is None:
        return None
    tree = ast.parse(src.read_text())
    names = {'geo_caches', 'device_cache_merge', 'device_cache_held_copy'}
    body = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in names)
            or (isinstance(n, ast.Assign) and any(getattr(t, 'id', '') == 'DEVICE_CACHES' for t in n.targets))]
    ns = {'os': os, 'shutil': shutil, 'time': time, 'Path': Path, 'contextlib': contextlib, 'sqlite3': sqlite3}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(src), 'exec'), ns)
    return ns['geo_caches']


class GeoDeviceCacheTest(unittest.TestCase):
    """geod's caches and trustd's database are kept per device: a cleared app's, or a test's, first map launch is warm."""
    def setUp(self) -> None:
        self.d = Path(tempfile.mkdtemp())
        self.geo = _runner_geo_caches()
        if self.geo is None:
            self.skipTest('run.py without geo_caches (older runner source)')

    def tearDown(self) -> None:
        shutil.rmtree(self.d)

    @staticmethod
    def put(path: Path, data: bytes, age: float = 100) -> Path:
        """a file written `age` seconds ago (a file written in the last 2 s is left for the next call)"""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        t = time.time() - age
        os.utime(path, (t, t))
        return path

    def wal_db(self, path: Path, value: int, age: float = 100) -> sqlite3.Connection:
        """a WAL-mode database whose newest row is still in its log, with a connection open as geod keeps one"""
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        db.execute('pragma journal_mode=wal')
        db.execute('create table if not exists t (k integer)')
        db.execute('insert into t values (?)', (value,))
        db.commit()
        for p in (path, Path(str(path) + '-wal')):
            t = time.time() - age
            os.utime(p, (t, t))
        return db

    def test_refresh_seed_and_newer(self) -> None:
        dev = self.d / 'appdata/default/.frostline-geo'
        ua, ub = self.d / 'pa/Users/runner', self.d / 'pb/Users/runner'
        ua.mkdir(parents=True)
        ub.mkdir(parents=True)
        self.assertEqual(set(self.geo(ub, dev).values()), {'none'})   # nothing anywhere yet
        g = ua / 'Library/Caches/GeoServices'
        self.put(g / 'ActiveTileGroup.pbd', b'tg1')
        self.put(g / 'Resources/style.styl', b'st')
        self.put(g / 'Resources/.timezones.tbz.new-12', b'half')   # an in-flight download of geod's: not kept
        self.put(ua / 'private/var/protected/trustd/valid.txt', b'v')
        self.put(ua / 'private/var/protected/trustd/private/TrustStore.sqlite3', b'roots')   # the user trust store is not a cache
        r = self.geo(ua, dev, seed=False)   # the end of a launch (or its 15 s tick): the home's files go to the device
        self.assertEqual((r['GeoServices'], r['geod'], r['trustd']), (2, 'none', 1))
        self.assertFalse((dev / 'trustd/private').exists())
        self.assertEqual((dev / 'GeoServices/ActiveTileGroup.pbd').read_bytes(), b'tg1')
        self.assertEqual(self.geo(ua, dev, seed=False)['GeoServices'], 0)   # nothing newer: nothing copied
        self.assertFalse((ub / 'Library/Caches/GeoServices').exists())      # a refresh never copies into a home
        r = self.geo(ub, dev)   # a home without them (a cleared or new app, a test) gets the device's copy
        self.assertEqual((r['GeoServices'], r['trustd']), (2, 1))
        self.assertEqual((ub / 'Library/Caches/GeoServices/Resources/style.styl').read_bytes(), b'st')
        self.assertEqual(self.geo(ub, dev, seed=False)['GeoServices'], 0)   # a seeded copy is not copied back
        self.put(ub / 'Library/Caches/GeoServices/ActiveTileGroup.pbd', b'tg2', age=10)   # geod wrote a newer tile group
        self.assertEqual(self.geo(ub, dev, seed=False)['GeoServices'], 1)
        self.assertEqual((dev / 'GeoServices/ActiveTileGroup.pbd').read_bytes(), b'tg2')
        self.put(ub / 'Library/Caches/GeoServices/ActiveTileGroup.pbd', b'torn', age=0)   # still being written: next time
        self.assertEqual(self.geo(ub, dev, seed=False)['GeoServices'], 0)
        self.assertEqual((dev / 'GeoServices/ActiveTileGroup.pbd').read_bytes(), b'tg2')
        self.assertEqual(sorted(p.name for p in (dev / 'GeoServices').iterdir()), ['ActiveTileGroup.pbd', 'Resources'])  # no temp left

    def test_sqlite_goes_through_the_backup_api(self) -> None:
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        vault = u / 'Library/Caches/com.apple.geod/Vault/MapTiles'
        db = self.wal_db(vault / 'MapTiles.sqlitedb', 7)
        self.put(vault / 'orphan.db-journal', b'a journal is never kept')
        self.put(vault / 'x.sqlite', b'not a database at all')   # SQLite by its header, not its name: this one is a plain file
        self.assertTrue((vault / 'MapTiles.sqlitedb-wal').exists())
        self.assertEqual(self.geo(u, dev, seed=False)['geod'], 2)
        db.close()
        kept = dev / 'geod/Vault/MapTiles'
        self.assertEqual(sorted(p.name for p in kept.iterdir()), ['MapTiles.sqlitedb', 'x.sqlite'])   # no -wal, -shm or -journal
        with sqlite3.connect(kept / 'MapTiles.sqlitedb') as copy:
            self.assertEqual(copy.execute('select k from t').fetchall(), [(7,)])

    def test_a_database_the_guest_holds_exclusively_is_copied_with_its_log_and_never_stops_the_runner(self) -> None:
        # 4.38.12 to 4.38.14: geod held its database, backup() retried for ever inside the runner's loop, and 15 s into a launch
        # nothing was answered any more (relaunch timed out, the runner never parked, its time limit never came). After that
        # was bounded the file was skipped for as long as geod ran, which is every save: no launch ever kept the map caches.
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        vault = u / 'Library/Caches/com.apple.geod/Vault'
        self.wal_db(vault / 'wal.db', 1).close()
        wal = sqlite3.connect(vault / 'wal.db', isolation_level=None)
        wal.execute('pragma locking_mode=exclusive')
        wal.execute('pragma wal_autocheckpoint=0')
        wal.execute('insert into t values (2)')   # only in the log
        rollback = sqlite3.connect(vault / 'rollback.db', isolation_level=None)
        rollback.execute('create table t (k integer)')
        rollback.execute('begin exclusive')   # no log to take with it: left for next time
        for p in vault.iterdir():
            os.utime(p, (time.time() - 100, time.time() - 100))
        self.put(vault / 'plain.pbd', b'still copied')
        os.mkfifo(vault / 'fifo')   # an open() of it would wait for a writer
        got: list = []
        call = threading.Thread(target=lambda: got.append(self.geo(u, dev, seed=False)['geod']), daemon=True)
        call.start()
        call.join(30)
        self.assertFalse(call.is_alive(), 'the copy waited for the guest')
        self.assertEqual(got, [2])
        self.assertEqual(sorted(os.listdir(dev / 'geod/Vault')), ['plain.pbd', 'wal.db'])   # no log or half copy left
        with contextlib.closing(sqlite3.connect(dev / 'geod/Vault/wal.db')) as copy:
            self.assertEqual(copy.execute('select k from t order by k').fetchall(), [(1,), (2,)])
        wal.close()
        rollback.rollback()
        rollback.close()
        os.utime(vault / 'rollback.db', (time.time() - 100, time.time() - 100))
        self.assertGreaterEqual(self.geo(u, dev, seed=False)['geod'], 1)   # once let go
        self.assertIn('rollback.db', os.listdir(dev / 'geod/Vault'))

    def test_a_held_database_that_changes_while_it_is_copied_is_left_for_next_time(self) -> None:
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        vault = u / 'Library/Caches/com.apple.geod/Vault'
        self.wal_db(vault / 'wal.db', 1).close()
        wal = sqlite3.connect(vault / 'wal.db', isolation_level=None)
        wal.execute('pragma locking_mode=exclusive')
        wal.execute('insert into t values (2)')
        for p in vault.iterdir():
            os.utime(p, (time.time() - 100, time.time() - 100))
        real = shutil.copyfile

        def written_meanwhile(src: str | Path, out: str | Path) -> None:
            real(src, out)
            if str(src).endswith('-wal'):
                os.utime(src, (time.time() - 99, time.time() - 99))
        with mock.patch.object(shutil, 'copyfile', written_meanwhile):
            self.assertEqual(self.geo(u, dev, seed=False)['geod'], 0)
        self.assertEqual(os.listdir(dev / 'geod/Vault'), [])
        wal.close()

    def test_seeding_replaces_an_older_database_and_its_log_but_not_a_newer_one(self) -> None:
        dev = self.d / 'dev'
        u1 = self.d / 'p1/Users/runner'
        first = u1 / 'Library/Caches/com.apple.geod/Vault/MapTiles/MapTiles.sqlitedb'
        self.wal_db(first, 7).close()   # closing checkpoints the log into the file: it is as new as that
        os.utime(first, (time.time() - 50, time.time() - 50))
        self.assertEqual(self.geo(u1, dev, seed=False)['geod'], 1)
        u2 = self.d / 'p2/Users/runner'   # a home holding an older database with a log of its own
        old = u2 / 'Library/Caches/com.apple.geod/Vault/MapTiles'
        self.put(old / 'MapTiles.sqlitedb', b'old', age=500)
        self.put(old / 'MapTiles.sqlitedb-wal', b'stale log', age=500)
        self.assertEqual(self.geo(u2, dev)['geod'], 1)
        self.assertEqual(sorted(p.name for p in old.iterdir()), ['MapTiles.sqlitedb'])   # the stale log would corrupt the new file
        with sqlite3.connect(old / 'MapTiles.sqlitedb') as seeded:
            self.assertEqual(seeded.execute('select k from t').fetchall(), [(7,)])
        self.assertEqual(self.geo(u2, dev, seed=False)['geod'], 0)   # the seeded copy is not copied back
        u3 = self.d / 'p3/Users/runner'   # newer commits sit only in this home's log: the home wins
        live = self.wal_db(u3 / 'Library/Caches/com.apple.geod/Vault/MapTiles/MapTiles.sqlitedb', 9, age=5)
        self.assertEqual(self.geo(u3, dev)['geod'], 0)
        live.close()

    def test_one_bad_file_does_not_stop_the_rest(self) -> None:
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        g = u / 'Library/Caches/GeoServices'
        self.put(g / 'a.pbd', b'a')
        bad = self.put(g / 'b.pbd', b'b')
        self.put(g / 'c.pbd', b'c')
        os.chmod(bad, 0)   # unreadable (the test runs as a user; root reads anything: then all three copy)
        r = self.geo(u, dev, seed=False)
        self.assertIn(r['GeoServices'], (2, 3))
        self.assertTrue((dev / 'GeoServices/a.pbd').exists() and (dev / 'GeoServices/c.pbd').exists())
        self.assertEqual([p.name for p in (dev / 'GeoServices').iterdir() if p.name.startswith('.')], [])   # no temp left


class AppDataTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.restore = _runner_restore()

    def tearDown(self):
        shutil.rmtree(self.d)

    def seed(self, prefix):
        users = prefix / 'Users/runner'
        for rel in ('Library/Preferences', 'Documents', 'tmp'):
            (users / rel).mkdir(parents=True)
        (users / 'Library/Preferences/com.apple.keyboard.preferences.plist').write_text('seed-kb')
        return users, {'Library/Preferences/com.apple.keyboard.preferences.plist'}

    def test_round_trip_and_rules(self):
        store = self.d / 'appdata/default/org.example.app'
        p1 = self.d / 'p1'
        users, seeded = self.seed(p1)
        r = self.restore(users, store, seeded, str(p1))
        self.assertEqual(r['restore'], 'none saved')
        (users / 'Library/Preferences/org.example.app.plist').write_text('defaults')
        (users / 'Documents/note.txt').write_text('hello')
        (users / 'tmp/scratch').write_text('gone')
        (users / 'Library/Preferences/com.apple.keyboard.preferences.plist').write_text('app-changed-kb')
        os.symlink('Documents/note.txt', users / 'link')
        s = appdata.save(p1, store)
        self.assertTrue(s['saved'], s)
        self.assertFalse((store / 'home/tmp/scratch').exists())
        self.assertTrue((store / 'home/tmp').is_dir())
        p2 = self.d / 'p2'
        users2, seeded2 = self.seed(p2)
        r = self.restore(users2, store, seeded2, str(p2))
        self.assertEqual(r['restore'], 'restored')
        self.assertEqual((users2 / 'Documents/note.txt').read_text(), 'hello')
        self.assertEqual((users2 / 'Library/Preferences/org.example.app.plist').read_text(), 'defaults')
        self.assertEqual((users2 / 'Library/Preferences/com.apple.keyboard.preferences.plist').read_text(), 'seed-kb')
        self.assertEqual(os.readlink(users2 / 'link'), 'Documents/note.txt')
        self.assertEqual(r['seed_kept'], 1)
        # a second save replaces the tree atomically
        (users2 / 'Documents/note.txt').unlink()
        self.assertTrue(appdata.save(p2, store)['saved'])
        self.assertFalse((store / 'home/Documents/note.txt').exists())
        self.assertFalse((store / 'home.old').exists() or (store / 'home.new').exists())

    def test_no_status_no_save_and_skipped_keeps_store(self):
        store = self.d / 's'
        p = self.d / 'p'
        users, _ = self.seed(p)
        self.assertFalse(appdata.save(p, store)['saved'])
        (store / 'home/Documents').mkdir(parents=True)
        (store / 'home/Documents/keep').write_text('x')
        (p / '.frostline-appdata.json').write_text(json.dumps({'restore': 'skipped', 'why': 'test'}))
        self.assertFalse(appdata.save(p, store)['saved'])
        self.assertEqual((store / 'home/Documents/keep').read_text(), 'x')



class PeriodicSave(unittest.TestCase):
    """canon4.26: a periodic (live) save tolerates files that vanish mid-copy and says it was periodic"""
    def test_vanished_and_flag(self):
        d = Path(scratch_dir(self.addCleanup))
        try:
            prefix, store = d / 'p', d / 's'
            home = prefix / 'Users/runner'
            (home / 'Documents').mkdir(parents=True)
            (home / 'Documents/a.txt').write_text('a')
            (prefix / '.frostline-appdata.json').write_text('{"restore": "restored"}')
            real = appdata._entry

            def flaky(e, src, dst, counts):
                if e.name == 'a.txt':
                    raise FileNotFoundError(src)
                return real(e, src, dst, counts)
            appdata._entry = flaky
            try:
                (d / 'ctl').mkdir()
                out = appdata.save(str(prefix), str(store), periodic=True, control=str(d / 'ctl'))
            finally:
                appdata._entry = real
            self.assertTrue(out['saved'])
            self.assertTrue(out['periodic'])
            self.assertEqual(out.get('vanished'), 1)
            self.assertTrue((store / 'home/Documents').is_dir())
            self.assertTrue((d / '.s.lock').exists())   # canon4.36: beside the store, not in it
        finally:
            shutil.rmtree(d)


class StoreSafety(unittest.TestCase):
    """canon4.36 (lab 2 t104): a crash mid-save, a late periodic save, writers outside the save"""
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.prefix, self.store = self.d / 'p', self.d / 'appdata/default/org.example.app'
        (self.prefix / 'Users/runner/Documents').mkdir(parents=True)
        (self.prefix / '.frostline-appdata.json').write_text('{"restore": "restored"}')
        self.control = self.d / 'control/20261120T150000Z-abcd'   # lab 3 v163: the launch's host-owned control folder
        self.control.mkdir(parents=True, mode=0o700)

    def tearDown(self):
        shutil.rmtree(self.d)

    def note(self, text):
        (self.prefix / 'Users/runner/Documents/note.txt').write_text(text)

    def test_crash_between_renames_keeps_the_last_save(self):
        self.note('v1')
        self.assertTrue(appdata.save(self.prefix, self.store, periodic=True, control=self.control)['saved'])
        os.rename(self.store / 'home', self.store / 'home.old')   # the state a crash after the first rename leaves
        users = self.d / 'p2/Users/runner'
        users.mkdir(parents=True)
        r = _runner_restore()(users, self.store, set(), str(self.d / 'p2'))
        self.assertEqual(r['restore'], 'restored')
        self.assertEqual((users / 'Documents/note.txt').read_text(), 'v1')
        (self.prefix / 'Users/runner/Documents/note.txt').unlink()
        (self.prefix / 'Users/runner/Documents/other').write_text('x')
        real = appdata._entry

        def crash(e, src, dst, counts):
            raise RuntimeError('killed mid-copy')
        appdata._entry = crash
        try:
            with self.assertRaises(RuntimeError):
                appdata.save(self.prefix, self.store, periodic=True, control=self.control)
        finally:
            appdata._entry = real
        self.assertEqual((self.store / 'home/Documents/note.txt').read_text(), 'v1')   # healed, and the partial copy did not land
        self.assertTrue(appdata.save(self.prefix, self.store, control=self.control)['saved'])
        self.assertFalse((self.store / 'home.old').exists() or (self.store / 'home.new').exists())

    def test_periodic_after_final_or_teardown_does_nothing(self):
        self.note('final')
        self.assertTrue(appdata.save(self.prefix, self.store, control=self.control)['saved'])
        self.note('late')
        out = appdata.save(self.prefix, self.store, periodic=True, control=self.control)
        self.assertFalse(out['saved'])
        self.assertEqual((self.store / 'home/Documents/note.txt').read_text(), 'final')
        (self.control / 'appdata-final').unlink()
        (self.control / 'teardown').touch()
        self.assertFalse(appdata.save(self.prefix, self.store, periodic=True, control=self.control)['saved'])

    def test_markers_the_device_writes_in_its_prefix_change_nothing(self):
        # lab 3 v163: both old marker names written inside the device; periodic saves go on and keep advancing
        (self.prefix / '.frostline-teardown').touch()
        (self.prefix / '.frostline-appdata-final').touch()
        for text in ('one', 'two'):
            self.note(text)
            self.assertTrue(appdata.save(self.prefix, self.store, periodic=True, control=self.control)['saved'])
            self.assertEqual((self.store / 'home/Documents/note.txt').read_text(), text)
        # a crash now (no teardown save) still finds the last periodic save
        self.assertEqual((self.store / 'home/Documents/note.txt').read_text(), 'two')

    def test_a_periodic_save_without_the_control_folder_does_nothing(self):
        self.note('x')
        out = appdata.save(self.prefix, self.store, periodic=True)
        self.assertFalse(out['saved'])
        self.assertIn('no control folder', out['why'])
        self.assertTrue(appdata.save(self.prefix, self.store)['saved'])   # the teardown save still runs (no marker written)
        self.assertFalse((self.prefix / '.frostline-appdata-final').exists())

    def test_command_line_takes_the_control_folder(self):
        self.note('cli')
        self.assertEqual(appdata.main(['appdata.py', 'save', str(self.prefix), str(self.store), '--periodic']), 0)
        self.assertFalse((self.store / 'home').exists())
        self.assertEqual(appdata.main(['appdata.py', 'save', str(self.prefix), str(self.store), '--control', str(self.control)]), 0)
        self.assertTrue((self.control / 'appdata-final').exists())
        self.assertEqual(appdata.main(['appdata.py', 'save', str(self.prefix), str(self.store), '--control']), 2)

    def test_lock_is_beside_the_store_and_exclusive(self):
        import fcntl
        self.note('x')
        with appdata.store_lock(self.store):
            lk = open(self.store.parent / ('.%s.lock' % self.store.name))
            with self.assertRaises(BlockingIOError):
                fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lk.close()
        self.assertTrue(appdata.save(self.prefix, self.store, control=self.control)['saved'])
        self.assertFalse((self.store / '.save.lock').exists())

if __name__ == '__main__':
    unittest.main()
