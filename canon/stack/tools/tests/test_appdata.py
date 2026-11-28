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


def _runner_geo_cache():
    """lab 2 t147: the runner's geo_device_cache (and its GEO_CACHE_REL), from the same run.py source."""
    cands = [HERE.parents[1] / 'runner/run.py', HERE.parents[3] / RUNNER_PY,
             HERE.parents[2] / 'frostline' / RUNNER_PY]
    src = next((p for p in cands if p.is_file() and 'def geo_device_cache' in p.read_text()), None)
    if src is None:
        return None
    tree = ast.parse(src.read_text())
    body = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name == 'geo_device_cache')
            or (isinstance(n, ast.Assign) and any(getattr(t, 'id', '') == 'GEO_CACHE_REL' for t in n.targets))]
    ns = {'os': os, 'shutil': shutil, 'time': time, 'Path': Path}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(src), 'exec'), ns)
    return ns['geo_device_cache']


class GeoDeviceCacheTest(unittest.TestCase):
    """lab 2 t147: geod's GeoServices cache is kept per device, so a cleared app's first map launch has the tile group."""
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.geo = _runner_geo_cache()
        if self.geo is None:
            self.skipTest('run.py without geo_device_cache (older runner source)')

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
