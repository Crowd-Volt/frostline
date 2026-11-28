"""canon4.25 goal 1: app data saved at the end of a launch (tools/appdata.py) and restored over the next launch's seed
(the runner's app_data_restore, loaded from the provider's run.py source or the generated stack/runner/run.py)."""
from _scratch import scratch_dir
import ast
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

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


def _geo_module() -> ModuleType:
    """lab 2 t147/t154: demoapp-launch/geo_cache.py, the module the runner and the launch's down step share."""
    import importlib.util
    cands = [HERE.parents[3] / 'runtime/demoapp-launch/geo_cache.py',
             HERE.parents[2] / 'frostline/runtime/demoapp-launch/geo_cache.py']
    src = next((p for p in cands if p.is_file()), None)
    if src is None:
        raise unittest.SkipTest('no runtime/demoapp-launch/geo_cache.py beside this tools tree')
    spec = importlib.util.spec_from_file_location('geo_cache_under_test', src)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _runner_geo_cache() -> Callable[..., dict[str, Any]]:
    return _geo_module().geo_device_cache


def _sqlite_with(path: Path, value: str) -> None:
    import sqlite3
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    db = sqlite3.connect(path)
    db.execute('create table t(v)')
    db.execute('insert into t values (?)', (value,))
    db.commit()
    db.close()


def _sqlite_value(path: Path) -> str:
    import sqlite3
    return sqlite3.connect(path).execute('select v from t').fetchone()[0]


class GeoDeviceCacheTest(unittest.TestCase):
    """lab 2 t147: geod's GeoServices cache is kept per device, so a cleared app's first map launch has the tile group."""
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.geo = _runner_geo_cache()

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_refresh_seed_current_none(self):
        dev = self.d / 'appdata/default'
        a, b = dev / 'org.example.maps', dev / 'org.example.other'
        ua, ub = self.d / 'pa/Users/runner', self.d / 'pb/Users/runner'
        ua.mkdir(parents=True)
        ub.mkdir(parents=True)
        geo = self.geo
        self.geo = lambda users, store, **kw: geo(users, store.parent / '.frostline-geo', **kw)   # the device's cache directory
        self.assertEqual(self.geo(ub, b)['action'], 'none')   # nothing anywhere yet
        g = ua / 'Library/Caches/GeoServices'
        (g / 'Resources').mkdir(parents=True)
        (g / 'ActiveTileGroup.pbd').write_bytes(b'tg1')
        (g / 'Resources/style.styl').write_bytes(b'st')
        self.assertEqual(self.geo(ua, a)['action'], 'refreshed')
        self.assertEqual((dev / '.frostline-geo/GeoServices/ActiveTileGroup.pbd').read_bytes(), b'tg1')
        self.assertEqual(self.geo(ua, a)['action'], 'current')
        self.assertEqual(self.geo(ub, b, seed=False)['action'], 'none')   # end of a launch: refresh only, never a copy in
        self.assertFalse((ub / 'Library/Caches/GeoServices').exists())
        r = self.geo(ub, b)   # a home without a tile group (a cleared or new app) gets the device's copy
        self.assertEqual(r['action'], 'seeded')
        self.assertEqual((ub / 'Library/Caches/GeoServices/Resources/style.styl').read_bytes(), b'st')
        t = time.time() + 60   # geod wrote a newer tile group in b's home: the device copy follows it
        (ub / 'Library/Caches/GeoServices/ActiveTileGroup.pbd').write_bytes(b'tg2')
        os.utime(ub / 'Library/Caches/GeoServices/ActiveTileGroup.pbd', (t, t))
        self.assertEqual(self.geo(ub, b)['action'], 'refreshed')
        self.assertEqual((dev / '.frostline-geo/GeoServices/ActiveTileGroup.pbd').read_bytes(), b'tg2')
        self.assertEqual(sorted(p.name for p in (dev / '.frostline-geo').iterdir()), ['GeoServices'])   # no .new/.old left

    def test_map_tiles_travel_and_fill(self) -> None:
        """lab 2 t154 (lab 3's two #806 follow-ups): com.apple.geod/MapTiles travels with GeoServices, and a launch's end
        fills the store -- so the next app's cleared home is seeded with the tiles the first one fetched."""
        dev = self.d / 'appdata/default'
        u, u2 = self.d / 'p1/Users/runner', self.d / 'p2/Users/runner'
        u.mkdir(parents=True)
        u2.mkdir(parents=True)
        store = dev / '.frostline-geo'
        geo = self.geo
        g = u / 'Library/Caches/GeoServices'
        (g / 'Resources').mkdir(parents=True)
        (g / 'ActiveTileGroup.pbd').write_bytes(b'tg1')
        t = u / 'Library/Caches/com.apple.geod'
        (t / 'MapTiles/ExternalData').mkdir(parents=True)
        (t / 'MapTiles/ExternalData/t1').write_bytes(b'blob')
        _sqlite_with(t / 'Vault/MapTiles/MapTiles.sqlitedb', 'db')
        r = geo(u, store)
        self.assertEqual(r['trees'], {'GeoServices': 'refreshed', 'com.apple.geod': 'refreshed'})
        self.assertEqual(r['action'], 'refreshed')
        self.assertEqual(_sqlite_value(store / 'com.apple.geod/Vault/MapTiles/MapTiles.sqlitedb'), 'db')
        self.assertEqual(geo(u, store)['action'], 'current')
        r = geo(u2, store)   # a cleared (or never run) app's home gets both trees
        self.assertEqual(r['trees'], {'GeoServices': 'seeded', 'com.apple.geod': 'seeded'})
        self.assertEqual((u2 / 'Library/Caches/com.apple.geod/MapTiles/ExternalData/t1').read_bytes(), b'blob')
        tt = time.time() + 60   # a newer tile file in the home: the store follows it, by newest mtime (no key file here)
        _sqlite_with(u / 'Library/Caches/com.apple.geod/Vault/MapTiles/MapTiles.sqlitedb', 'db2')
        os.utime(u / 'Library/Caches/com.apple.geod/Vault/MapTiles/MapTiles.sqlitedb', (tt, tt))
        self.assertEqual(geo(u, store)['trees']['com.apple.geod'], 'refreshed')
        self.assertEqual(_sqlite_value(store / 'com.apple.geod/Vault/MapTiles/MapTiles.sqlitedb'), 'db2')
        self.assertEqual(sorted(p.name for p in store.iterdir()), ['GeoServices', 'com.apple.geod'])   # no .new/.old left
        self.assertEqual(geo(u2, store, seed=False)['action'], 'current')   # an end-of-launch save never copies into a home


    def test_sqlite_is_copied_through_the_backup_api_and_sidecars_are_left_out(self) -> None:
        """lab 2 t154 review: geod writes MapTiles.sqlitedb while the store refreshes; a plain copy of the db without its WAL
        (or with a half-written one) seeds the next app with a torn database."""
        import sqlite3
        u = self.d / 'p/Users/runner'
        db = u / 'Library/Caches/com.apple.geod/Vault/MapTiles/MapTiles.sqlitedb'
        db.parent.mkdir(parents=True)
        live = sqlite3.connect(db)
        live.execute('pragma journal_mode=wal')
        live.execute('create table tiles(k integer primary key, v blob)')
        live.execute('insert into tiles values (1, x\'01\')')
        live.commit()
        live.execute('pragma wal_autocheckpoint=0')
        live.execute('insert into tiles values (2, x\'02\')')   # only in the WAL
        live.commit()
        self.assertTrue(Path(str(db) + '-wal').is_file() and Path(str(db) + '-wal').stat().st_size > 0)
        (db.parent / 'Other.sqlitedb-journal').write_bytes(b'stale')
        store = self.d / 'store'
        try:
            r = self.geo(u, store)
        finally:
            live.close()
        self.assertEqual(r['trees']['com.apple.geod'], 'refreshed', r)
        copy = store / 'com.apple.geod/Vault/MapTiles/MapTiles.sqlitedb'
        self.assertEqual(sorted(p.name for p in copy.parent.iterdir()), ['MapTiles.sqlitedb'])
        rows = sqlite3.connect(copy).execute('select k from tiles order by k').fetchall()
        self.assertEqual(rows, [(1,), (2,)], 'the WAL-only row must be in the snapshot')

    def test_a_database_the_backup_cannot_read_is_left_out_not_copied_raw(self) -> None:
        u = self.d / 'p/Users/runner'
        t = u / 'Library/Caches/com.apple.geod/Vault/MapTiles'
        t.mkdir(parents=True)
        (t / 'broken.sqlitedb').write_bytes(b'this is not a database' * 100)
        (t / 'blob').write_bytes(b'tile')
        store = self.d / 'store'
        r = self.geo(u, store)
        self.assertEqual(r['trees']['com.apple.geod'], 'refreshed')
        self.assertEqual([x['file'] for x in r['skipped_sqlite']['com.apple.geod']], ['Vault/MapTiles/broken.sqlitedb'])
        self.assertEqual(sorted(p.name for p in (store / 'com.apple.geod/Vault/MapTiles').iterdir()), ['blob'])

    def test_a_tree_over_the_caps_is_not_copied(self) -> None:
        mod = _geo_module()
        u = self.d / 'p/Users/runner'
        t = u / 'Library/Caches/com.apple.geod/MapTiles'
        t.mkdir(parents=True)
        for i in range(4):
            (t / f't{i}').write_bytes(b'x' * 100)
        store = self.d / 'store'
        with mock.patch.object(mod, 'GEO_TREE_BYTES_CAP', 300):
            r = mod.geo_device_cache(u, store)
        self.assertEqual(r['trees']['com.apple.geod'], 'too-big')
        self.assertEqual(r['too_big']['com.apple.geod']['bytes'], 400)
        self.assertFalse((store / 'com.apple.geod').exists())
        with mock.patch.object(mod, 'GEO_TREE_FILE_CAP', 3):
            r = mod.geo_device_cache(u, store)
        self.assertEqual(r['trees']['com.apple.geod'], 'too-big')
        self.assertTrue(r['too_big']['com.apple.geod']['over_file_cap'])
        self.assertEqual(mod.geo_device_cache(u, store)['trees']['com.apple.geod'], 'refreshed')   # under the caps again

    def test_the_down_step_saves_both_trees_and_never_seeds_a_home(self) -> None:
        """run.sh's down step runs `geo_cache.py save PREFIX CACHE_DIR` after the launch's processes stopped."""
        import subprocess
        mod = _geo_module()
        geo_py = str(mod.__file__)
        prefix, store = self.d / 'prefix', self.d / 'store'
        g = prefix / 'Users/runner/Library/Caches/GeoServices'
        g.mkdir(parents=True)
        (g / 'ActiveTileGroup.pbd').write_bytes(b'tg')
        t = prefix / 'Users/runner/Library/Caches/com.apple.geod/MapTiles'
        t.mkdir(parents=True)
        (t / 'blob').write_bytes(b'tile')
        r = subprocess.run([sys.executable, '-B', geo_py, 'save', str(prefix), str(store)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)['trees'], {'GeoServices': 'refreshed', 'com.apple.geod': 'refreshed'})
        self.assertEqual((store / 'com.apple.geod/MapTiles/blob').read_bytes(), b'tile')
        # a home with nothing: nothing is copied into it
        empty = self.d / 'empty'
        (empty / 'Users/runner').mkdir(parents=True)
        r = subprocess.run([sys.executable, '-B', geo_py, 'save', str(empty), str(store)], capture_output=True, text=True)
        self.assertEqual(json.loads(r.stdout)['action'], 'none')
        self.assertEqual(list((empty / 'Users/runner').iterdir()), [])
        # no application home: not an error
        r = subprocess.run([sys.executable, '-B', geo_py, 'save', str(self.d / 'nope'), str(store)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)['action'], 'none')

    def test_run_sh_saves_the_geo_trees_in_its_down_step_before_the_prefix_goes(self) -> None:
        sh = (HERE.parents[1] / 'runner/run.sh')
        if not sh.is_file():
            self.skipTest('no run.sh beside this tools tree')
        text = sh.read_text()
        step = text.index('demoapp-launch/geo_cache.py" save "$PREFIX"')
        self.assertLess(text.index('cleanup_launch_storage(){'), step)
        self.assertLess(step, text.index('if [ "$PREFIX_TMPFS" = 1 ]; then do_umount "$PREFIX"; fi'))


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
