"""canon4.25 goal 1: app data saved at the end of a launch (tools/appdata.py) and restored over the next launch's seed
(the runner's app_data_restore, loaded from the provider's run.py source or the generated stack/runner/run.py)."""
import ast
import contextlib
import errno
import hashlib
import json
import os
import plistlib
import re
import secrets
import shutil
import sqlite3
import stat
import struct
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import appdata  # noqa: E402
from _names import RUNNER_PY
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


def _runner_restore():
    cands = [HERE.parents[1] / 'runner/run.py', HERE.parents[3] / RUNNER_PY,
             HERE.parents[2] / 'frostline' / RUNNER_PY]
    src = next(p for p in cands if p.is_file() and 'def app_data_restore' in p.read_text())
    tree = ast.parse(src.read_text())
    names = {'app_data_restore', 'home_rel', '_GDIR', 'guest_root', 'guest_dir', 'guest_parent', '_guest_temp', 'guest_write', 'guest_mkdir',
             'guest_symlink', 'guest_lstat', 'guest_readlink', '_guest_copy_meta', 'HomeFolders', 'is_link_at', 'ICON_GROUP', 'OLD_SCENE', 'old_scene',
             'forget_voice_load', 'SEED_PLIST_MAX', 'guest_read'}   # SEC-H2: the restore writes by descriptor below the guest write root
    body = [n for n in tree.body if getattr(n, 'name', None) in names or any(getattr(t, 'id', None) in names for t in getattr(n, 'targets', ()))]
    ns = {'os': os, 'json': json, 'shutil': shutil, 'time': time, 'Path': Path, 'contextlib': contextlib,
          'contextmanager': contextlib.contextmanager, 'errno': errno, 'secrets': secrets, 'stat': stat, 'hashlib': hashlib, 'plistlib': plistlib, 're': re}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(src), 'exec'), ns)
    return ns['app_data_restore']


def _runner_geo_caches():
    """The runner's geo_caches (with DEVICE_CACHES and device_cache_merge), from the same run.py source."""
    cands = [HERE.parents[1] / 'runner/run.py', HERE.parents[3] / RUNNER_PY,
             HERE.parents[2] / 'frostline' / RUNNER_PY]
    src = next((p for p in cands if p.is_file() and 'def geo_caches' in p.read_text()), None)
    if src is None:
        return None
    tree = ast.parse(src.read_text())
    names = {'geo_caches', 'device_cache_merge', '_guest_cache_dir', '_stat_at', '_same_entry', '_copy_fd', '_write_all', '_sig', '_cost',
             '_cache_use', 'guest_dir', 'guest_root', '_guest_cache_refused'}   # SEC-H2: the prefix is opened from its guest write root
    body = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in names)
            or (isinstance(n, ast.Assign) and any(getattr(t, 'id', '').startswith(('DEVICE_CACHE', '_GDIR')) for t in n.targets))]
    ns = {'os': os, 'shutil': shutil, 'time': time, 'Path': Path, 'contextlib': contextlib, 'sqlite3': sqlite3,
          'stat': stat, 'secrets': secrets, 'errno': errno}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(src), 'exec'), ns)
    return ns['geo_caches']


class GeoDeviceCacheTest(unittest.TestCase):
    """geod's caches and trustd's database are kept per app on each device (in its store): its next map launch is warm."""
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
        dev = self.d / 'appdata/default/com.example.app/geo-cache'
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
        r = self.geo(ub, dev)   # the app's next home without them gets its own saved copy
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
        self.assertEqual(sorted(p.name for p in kept.iterdir()), ['MapTiles.sqlitedb', 'MapTiles.sqlitedb-wal', 'x.sqlite'])   # db + log kept
        with sqlite3.connect(kept / 'MapTiles.sqlitedb') as copy:
            self.assertEqual(copy.execute('select k from t').fetchall(), [(7,)])

    def test_a_database_the_guest_holds_is_snapshotted_with_its_log_and_never_stops_the_runner(self) -> None:
        # 4.38.12 to 4.38.14: the merge ran SQLite's backup API on the LIVE db; geod held it, backup() retried for ever inside the
        # runner's loop, and 15 s into a launch nothing was answered any more (relaunch timed out, the runner never parked).
        # SEC-geocache: the merge now copies each db's bytes through descriptors and folds the copied WAL in its OWN copy, never
        # opening the live db -- so a held db's committed state is snapshotted and the runner never blocks on the guest.
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        vault = u / 'Library/Caches/com.apple.geod/Vault'
        self.wal_db(vault / 'wal.db', 1).close()
        held = sqlite3.connect(vault / 'wal.db', isolation_level=None)
        held.execute('pragma locking_mode=exclusive')
        held.execute('pragma wal_autocheckpoint=0')
        held.execute('insert into t values (2)')   # committed, still only in the log
        self.put(vault / 'plain.pbd', b'still copied')
        os.mkfifo(vault / 'fifo')   # a non-regular file is skipped, never opened (an open() of it would wait for a writer)
        for p in vault.iterdir():
            if p.is_file():
                os.utime(p, (time.time() - 100, time.time() - 100))
        got: list = []
        call = threading.Thread(target=lambda: got.append(self.geo(u, dev, seed=False)['geod']), daemon=True)
        call.start()
        call.join(30)
        self.assertFalse(call.is_alive(), 'the merge waited for the guest-held db')
        self.assertEqual(got, [2])   # wal.db and plain.pbd; the fifo is skipped
        self.assertEqual(sorted(os.listdir(dev / 'geod/Vault')), ['plain.pbd', 'wal.db', 'wal.db-wal'])   # db + its log kept (not folded)
        with contextlib.closing(sqlite3.connect(dev / 'geod/Vault/wal.db')) as copy:
            self.assertEqual(copy.execute('select k from t order by k').fetchall(), [(1,), (2,)])   # the log was folded in
        held.close()

    def test_a_database_that_changes_while_it_is_copied_is_left_for_next_time(self) -> None:
        # geod appends to the log while the merge copies it: the copy would be torn, so the snapshot is dropped and retried next time.
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        vault = u / 'Library/Caches/com.apple.geod/Vault'
        db = self.wal_db(vault / 'wal.db', 1)   # held open, as geod does: closed, SQLite folds and removes the log
        self.addCleanup(db.close)
        for p in vault.iterdir():
            os.utime(p, (time.time() - 100, time.time() - 100))
        self.assertTrue((vault / 'wal.db-wal').is_file())
        real_read = os.read

        def read_then_touch(fd: int, length: int) -> bytes:
            data = real_read(fd, length)
            os.utime(vault / 'wal.db-wal', (time.time() - 50, time.time() - 50))   # the source's log grew mid-copy
            return data
        with mock.patch.object(os, 'read', side_effect=read_then_touch):
            self.assertEqual(self.geo(u, dev, seed=False)['geod'], 0)
        self.assertEqual(os.listdir(dev / 'geod/Vault'), [])   # nothing half-copied is installed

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

    def test_a_guest_planted_link_in_the_home_never_reaches_a_host_file(self) -> None:
        # SEC-geocache (from cv-flake-01 #1): the whole app home is guest-writable. If a DEVICE_CACHES folder, or any component
        # of its path, is a symlink the guest planted, the end-of-launch merge (seed=False) must not follow it and copy host
        # files into the device cache; nor must the seed (seed=True) write through such a link. MEASURED on 4.38.27 before the
        # fix: GeoServices -> /etc/frostline copied the host directory's files into STATE and seeded them back to the guest.
        host = self.d / 'host-only'                      # a host tree the guest cannot reach through the device
        self.put(host / 'id_ed25519', b'PRIVATE-KEY')
        self.put(host / 'sub/creds', b'AWS-SECRET')
        dev = self.d / 'dev'

        def host_reached() -> list:
            return [p.name for p in (dev / 'GeoServices').rglob('*') if p.is_file()] if (dev / 'GeoServices').is_dir() else []

        # READ side (seed=False, home->device): a link anywhere in or below the cache folder must not pull a host file in.
        n = 0
        for plant in (('Library/Caches/GeoServices', host),            # the cache folder itself is a link
                      ('Library/Caches', host),                        # an intermediate component is a link
                      ('Library/Caches/GeoServices/sub', host),        # a sub-folder below the cache folder is a link
                      ('Library/Caches/GeoServices/id_ed25519', host / 'id_ed25519')):   # a file below it is a link
            n += 1
            u = self.d / f'pr{n}' / 'Users/runner'
            (u / Path(plant[0]).parent).mkdir(parents=True)
            os.symlink(plant[1], u / plant[0])
            self.geo(u, dev, seed=False)
            self.assertEqual(host_reached(), [], f'a host file reached the device cache through the link at {plant[0]}')
            shutil.rmtree(dev, ignore_errors=True)

        # WRITE side (seed=True, device->home): a link in or below the home cache folder must not be written through.
        sink = self.d / 'host-sink'
        sink.mkdir()
        n = 0
        for plant in ('Library/Caches/GeoServices',                    # the cache folder itself is a link to the sink
                      'Library/Caches/GeoServices/sub'):               # a sub-folder below it is a link to the sink
            n += 1
            shutil.rmtree(dev, ignore_errors=True)
            self.put(dev / 'GeoServices/ActiveTileGroup.pbd', b'tiles')
            self.put(dev / 'GeoServices/sub/MapTiles.pbd', b'more')
            u = self.d / f'pw{n}' / 'Users/runner'
            (u / Path(plant).parent).mkdir(parents=True)
            os.symlink(sink, u / plant)
            self.geo(u, dev, seed=True)
            self.assertEqual(list(sink.iterdir()), [], f'the seed wrote device bytes through the link at {plant}')

    def test_a_sqlite_database_round_trips_and_the_seed_never_opens_sqlite_in_the_home(self) -> None:
        # SEC-geocache second read: the seed must never hand SQLite a path inside the guest-writable home (a guest could race a
        # link over the temp and have SQLite create/write through it). The STATE copy is already a folded single file, so the seed
        # copies its bytes and opens no SQLite in the home.
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        db = self.wal_db(u / 'Library/Caches/com.apple.geod/Vault/MapTiles.sqlitedb', 7)   # kept open, so its mtime stays aged
        self.assertEqual(self.geo(u, dev, seed=False)['geod'], 1)   # folded into STATE
        db.close()
        kept = dev / 'geod/Vault'
        self.assertEqual(sorted(p.name for p in kept.iterdir()), ['MapTiles.sqlitedb', 'MapTiles.sqlitedb-wal'])   # db + log kept
        with contextlib.closing(sqlite3.connect(kept / 'MapTiles.sqlitedb')) as c:
            self.assertEqual(c.execute('select k from t').fetchall(), [(7,)])
        for p in kept.iterdir():   # opening the db above checkpointed it and bumped its mtime; re-age so the 2 s guard passes
            os.utime(p, (time.time() - 100, time.time() - 100))
        home = self.d / 'p2/Users/runner'
        home.mkdir(parents=True)
        connect = mock.Mock(side_effect=sqlite3.connect)
        with mock.patch.object(sqlite3, 'connect', connect):
            self.assertEqual(self.geo(home, dev, seed=True)['geod'], 1)
        self.assertEqual(connect.call_args_list, [], 'the seed opened SQLite (it would be a path in the guest home)')
        with contextlib.closing(sqlite3.connect(home / 'Library/Caches/com.apple.geod/Vault/MapTiles.sqlitedb')) as c:
            self.assertEqual(c.execute('select k from t').fetchall(), [(7,)])   # the seeded db is valid and complete

    def test_a_source_file_that_vanishes_during_the_copy_leaves_no_temp(self) -> None:
        # SEC-geocache second read: the change guard must treat a vanished source as "changed" (no AttributeError, no leftover temp).
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        big = self.put(u / 'Library/Caches/GeoServices/big.bin', b'x' * (4 << 20))
        real_read = os.read

        def read_then_unlink(fd: int, length: int) -> bytes:
            data = real_read(fd, length)
            with contextlib.suppress(FileNotFoundError):
                big.unlink()   # geod removed the file while it was being copied
            return data
        with mock.patch.object(os, 'read', read_then_unlink):
            self.assertEqual(self.geo(u, dev, seed=False)['GeoServices'], 0)   # nothing installed, no exception raised out
        left = [p.name for p in (dev / 'GeoServices').iterdir()] if (dev / 'GeoServices').is_dir() else []
        self.assertEqual(left, [], f'a temp was left behind: {left}')

    def test_a_destination_path_component_that_is_a_file_does_not_corrupt_descriptors(self) -> None:
        # SEC-geocache second read: when the dst already holds a plain file where the src now has a nested folder, the descent of
        # EACH file in that folder must fail cleanly without closing the caller's dst fd. The old code left its "owned" flag set on
        # a half-done descent, so the next file in the folder closed dst_fd and the key raised TypeError (and could close an fd
        # another runner thread had reused). This needs a two-level path (first component opens, second fails) with two files.
        dev = self.d / 'dev'
        u1 = self.d / 'p1/Users/runner'
        self.put(u1 / 'Library/Caches/GeoServices/sub/leaf', b'a file, not a folder')   # STATE keeps GeoServices/sub/leaf a file
        self.assertEqual(self.geo(u1, dev, seed=False)['GeoServices'], 1)
        self.assertTrue((dev / 'GeoServices/sub/leaf').is_file())
        u2 = self.d / 'p2/Users/runner'
        self.put(u2 / 'Library/Caches/GeoServices/sub/leaf/x.pbd', b'x')   # now 'leaf' is a folder with two files on the src
        self.put(u2 / 'Library/Caches/GeoServices/sub/leaf/y.pbd', b'y')
        self.put(u2 / 'Library/Caches/GeoServices/top.pbd', b'top')
        r = self.geo(u2, dev, seed=False)['GeoServices']
        self.assertIsInstance(r, int)   # not 'error TypeError': the descent failed cleanly and left dst_fd and the key intact
        self.assertEqual((dev / 'GeoServices/top.pbd').read_bytes(), b'top')   # the sibling at the top still copied

    def test_a_link_at_Users_above_the_home_is_not_followed(self) -> None:
        # SEC-geocache third read: the whole device prefix is guest-writable, not just the home, so a link at <prefix>/Users (above
        # Users/runner) must not be followed either -- else device A could read device B's caches and write into B's home.
        dev = self.d / 'dev'
        victim = self.d / 'deviceB' / 'Users'   # stands in for another device's prefix/Users
        self.put(victim / 'runner/Library/Caches/GeoServices/secret.pbd', b'DEVICE-B-PRIVATE')
        prefix = self.d / 'deviceA'
        prefix.mkdir()
        os.symlink(victim, prefix / 'Users')   # device A points its own Users at device B's
        users = prefix / 'Users/runner'
        got = self.geo(users, dev, seed=False)
        self.assertEqual(got['GeoServices'], 'none')
        self.assertEqual([r['key'] for r in got['refused']], ['GeoServices', 'geod', 'trustd'])   # named, not silent
        self.assertFalse((dev / 'GeoServices').exists(), 'device B\'s cache was read through the Users link')
        self.put(dev / 'GeoServices/tile.pbd', b'A-tile')
        self.assertEqual(self.geo(users, dev, seed=True)['GeoServices'], 'none')
        self.assertFalse((victim / 'runner/Library/Caches/GeoServices/tile.pbd').exists(), 'wrote into device B through the Users link')

    def test_a_fifo_source_or_wal_is_skipped_and_never_blocks_the_runner(self) -> None:
        # SEC-geocache third read: a guest FIFO as a cache file or as a -wal sidecar must never block the runner's copy loop (opens
        # use O_NONBLOCK and then require a regular file); the 4.38.12 hang must stay impossible.
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        g = u / 'Library/Caches/GeoServices'
        g.mkdir(parents=True)
        self.put(g / 'ok.pbd', b'copied')
        os.mkfifo(g / 'blocker.bin')   # a FIFO where a cache file would be
        self.put(g / 'db.sqlite', b'SQLite format 3\x00' + b'\x00' * 200)   # looks like a db; its -wal is a FIFO
        os.mkfifo(g / 'db.sqlite-wal')
        for p in (g / 'blocker.bin', g / 'db.sqlite-wal'):
            os.utime(p, (time.time() - 100, time.time() - 100), follow_symlinks=False)   # age so the 2 s freshness guard passes
        got: list = []
        call = threading.Thread(target=lambda: got.append(self.geo(u, dev, seed=False)['GeoServices']), daemon=True)
        call.start()
        call.join(30)
        self.assertFalse(call.is_alive(), 'a FIFO blocked the merge')
        self.assertTrue((dev / 'GeoServices/ok.pbd').exists())   # the real file still copied
        self.assertFalse((dev / 'GeoServices/blocker.bin').exists())
        self.assertTrue((dev / 'GeoServices/db.sqlite').exists())   # db copied as plain bytes; its FIFO -wal is skipped, never opened
        self.assertFalse((dev / 'GeoServices/db.sqlite-wal').exists())

    def test_a_huge_or_sparse_source_file_is_skipped_so_the_runner_is_not_stalled(self) -> None:
        # SEC-geocache fourth read: a guest can ftruncate a cache file to a huge (even sparse) size; copying it in the 15 s loop
        # would stall the runner (or fill STATE). Anything over the per-file cap is left out of the cache.
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        g = u / 'Library/Caches/GeoServices'
        g.mkdir(parents=True)
        self.put(g / 'ok.pbd', b'real')
        huge = g / 'huge.bin'
        with open(huge, 'wb') as f:
            f.truncate((1 << 30) + 1)   # 1 GiB + 1 byte, sparse (no data blocks)
        os.utime(huge, (time.time() - 100, time.time() - 100))
        self.assertEqual(self.geo(u, dev, seed=False)['GeoServices'], 1)   # only ok.pbd
        self.assertTrue((dev / 'GeoServices/ok.pbd').exists())
        self.assertFalse((dev / 'GeoServices/huge.bin').exists(), 'an over-cap file was copied')

    def test_setuid_and_setgid_bits_are_not_carried_through_the_cache(self) -> None:
        # SEC-geocache fourth read: the runner and guests are the same user; a setuid/setgid cache file must not survive the copy.
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        f = self.put(u / 'Library/Caches/GeoServices/tool', b'x')
        os.chmod(f, 0o6755)   # setuid + setgid + rwxr-xr-x
        self.assertEqual(self.geo(u, dev, seed=False)['GeoServices'], 1)
        self.assertEqual(stat.S_IMODE((dev / 'GeoServices/tool').stat().st_mode) & 0o7000, 0, 'setuid/setgid/sticky survived')

    def test_a_source_grown_after_it_is_opened_is_read_bounded_and_not_installed(self) -> None:
        # SEC-geocache fifth read: the size cap is checked before open, so a guest growing the file right after the open (a race,
        # or ftruncate) must not make the copy read without bound. _copy_fd reads at most the cap, then the change guard discards it.
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        g = u / 'Library/Caches/GeoServices'
        g.mkdir(parents=True)
        self.put(g / 't.bin', b'x' * 4096)
        self.geo.__globals__['DEVICE_CACHE_MAX_FILE'] = 1 << 20   # 1 MiB cap for the test
        self.addCleanup(self.geo.__globals__.__setitem__, 'DEVICE_CACHE_MAX_FILE', 1 << 30)
        total, grew, real_read = [0], [False], os.read

        def grow(fd: int, length: int) -> bytes:
            data = real_read(fd, length)
            total[0] += len(data)
            if not grew[0]:
                grew[0] = True
                with open(g / 't.bin', 'r+b') as fh:
                    fh.truncate(64 << 20)   # the guest grows the source to 64 MiB after the runner has opened it
            return data
        with mock.patch.object(os, 'read', grow):
            self.geo(u, dev, seed=False)
        self.assertLess(total[0], 4 << 20, 'the grown source was read without bound')   # ~1 MiB, not 64 MiB
        self.assertFalse((dev / 'GeoServices/t.bin').exists())   # the grown snapshot is discarded, not installed

    def test_the_walk_does_not_descend_past_the_depth_cap(self) -> None:
        # SEC-geocache sixth read: a guest cannot make a deep tree stall or crash (RecursionError) the walk; files past the cap wait.
        self.geo.__globals__['DEVICE_CACHE_MAX_DEPTH'] = 3
        self.addCleanup(self.geo.__globals__.__setitem__, 'DEVICE_CACHE_MAX_DEPTH', 24)
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        g = u / 'Library/Caches/GeoServices'
        self.put(g / 'shallow.pbd', b's')
        self.put(g / 'a/b/c/d/e/deep.pbd', b'd')   # well past the depth cap
        self.geo(u, dev, seed=False)
        self.assertTrue((dev / 'GeoServices/shallow.pbd').exists())
        self.assertFalse(any(p.name == 'deep.pbd' for p in (dev / 'GeoServices').rglob('*')), 'the walk descended past the depth cap')

    def test_a_log_rewritten_to_its_old_time_while_it_is_copied_is_left_for_next_time(self) -> None:
        # SEC-geocache follow-up: the -wal is held to its inode, size and change time, as the database is, not to its mtime alone.
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        vault = u / 'Library/Caches/com.apple.geod/Vault'
        db = self.wal_db(vault / 'wal.db', 1)   # held open, as geod does: the log stays
        self.addCleanup(db.close)
        old = time.time() - 100
        for p in vault.iterdir():
            os.utime(p, (old, old))
        log = vault / 'wal.db-wal'
        before = log.stat()
        real_read = os.read
        grown = []

        def read_then_grow(fd: int, length: int) -> bytes:
            data = real_read(fd, length)
            if not grown:
                grown.append(1)
                with open(log, 'ab') as f:
                    f.write(b'\0' * 4096)   # the log grew mid-copy ...
                os.utime(log, ns=(before.st_atime_ns, before.st_mtime_ns))   # ... and its mtime was put back
            return data
        with mock.patch.object(os, 'read', side_effect=read_then_grow):
            self.assertEqual(self.geo(u, dev, seed=False)['geod'], 0)
        self.assertEqual(os.listdir(dev / 'geod/Vault'), [])   # nothing torn is installed
        self.assertEqual(log.stat().st_mtime_ns, before.st_mtime_ns)

    def test_the_devices_own_cache_stops_growing_at_its_quota(self) -> None:
        # SEC-geocache follow-up: a guest writing many distinct cache names cannot grow STATE across calls. A file costs an
        # entry (4 KiB) and its blocks, a directory an entry: empty ones are not free (second read of #2222).
        self.geo.__globals__['DEVICE_CACHE_QUOTA'] = 4 * 4096 * 2 + 4096   # the key folder and four files of one block
        self.addCleanup(self.geo.__globals__.__setitem__, 'DEVICE_CACHE_QUOTA', 1 << 30)
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        g = u / 'Library/Caches/GeoServices'
        for i in range(6):
            self.put(g / f'f{i}.pbd', b'x' * 80)
        for _ in range(3):
            self.geo(u, dev, seed=False)
        kept = sorted(p for p in (dev / 'GeoServices').iterdir() if p.is_file())
        self.assertEqual(len(kept), 4)   # 4096 (the folder) + 4 x 8192 = the quota; a fifth file would pass it
        self.put(g / kept[0].name, b'y' * 80, age=10)   # a newer copy of a kept file grows nothing: it still syncs
        self.assertEqual(self.geo(u, dev, seed=False)['GeoServices'], 1)
        self.assertEqual(kept[0].read_bytes(), b'y' * 80)
        self.put(u / 'private/var/protected/trustd/valid.txt', b'')   # the quota is the whole device's, and an empty file costs
        self.assertEqual(self.geo(u, dev, seed=False)['trustd'], 0)
        self.assertEqual(list((dev / 'trustd').iterdir()), [])   # (its key folder is one of three fixed names)
        for i in range(50):
            self.put(g / f'd{i}' / 'e', b'', age=100)   # many empty folders and files
        self.geo(u, dev, seed=False)
        self.assertEqual(sum(1 for _ in (dev / 'GeoServices').rglob('*')), 4)
        (self.d / 'q/Users/runner').mkdir(parents=True)
        r = self.geo(self.d / 'q/Users/runner', dev)   # seeding a home is not held to it
        self.assertEqual(r['GeoServices'], 4)

    def test_a_folder_in_the_cache_under_a_files_name_is_left_alone(self) -> None:
        # Re-read of #2222: a -wal folder planted in STATE made the log's rename fail after the database was installed, uncharged.
        self.geo.__globals__['DEVICE_CACHE_QUOTA'] = 64 * 4096
        self.addCleanup(self.geo.__globals__.__setitem__, 'DEVICE_CACHE_QUOTA', 1 << 30)
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        g = u / 'Library/Caches/GeoServices'
        self.put(g / 'x.db-wal' / 'e', b'')
        self.geo(u, dev, seed=False)   # the folder goes into STATE
        self.assertTrue((dev / 'GeoServices/x.db-wal').is_dir())
        old = time.time() - 1000
        os.utime(dev / 'GeoServices/x.db-wal', (old, old))   # older than the guest's files: the merge reaches the rename
        shutil.rmtree(g / 'x.db-wal')
        self.put(g / 'x.db', b'd' * 100_000)
        self.put(g / 'x.db-wal', b'w' * 100)
        self.assertEqual(self.geo(u, dev, seed=False)['GeoServices'], 0)
        self.assertFalse((dev / 'GeoServices/x.db').exists())   # not installed past a folder it cannot replace

    def test_a_database_is_charged_even_when_its_log_does_not_go_in(self) -> None:
        # Second re-read of #2222: the charge follows the database's rename, not the log's. Two databases that fit only one at a time,
        # every log rename refused: one database goes in, and it is charged, so the other does not.
        self.geo.__globals__['DEVICE_CACHE_QUOTA'] = 40 * 4096
        self.addCleanup(self.geo.__globals__.__setitem__, 'DEVICE_CACHE_QUOTA', 1 << 30)
        dev = self.d / 'dev'
        g = self.d / 'p/Users/runner/Library/Caches/GeoServices'
        for n in ('x', 'y'):
            self.put(g / f'{n}.db', b'd' * 100_000)
            self.put(g / f'{n}.db-wal', b'w' * 100)
        real = os.rename

        def no_log(src: str, dst: str, **kw: int) -> None:
            if str(dst).endswith('-wal'):
                raise OSError(errno.EIO, 'log rename refused (test)')
            return real(src, dst, **kw)

        with mock.patch.object(os, 'rename', no_log):
            self.geo(self.d / 'p/Users/runner', dev, seed=False)
        self.assertEqual(len([p for p in (dev / 'GeoServices').iterdir() if p.name.endswith('.db')]), 1)

    def test_a_size_walk_the_deadline_cuts_counts_as_full(self) -> None:
        dev = self.d / 'dev'
        self.put(dev / 'GeoServices' / 'kept.pbd', b'k')
        self.assertEqual(self.geo.__globals__['_cache_use'](dev, time.monotonic() - 1), float('inf'))
        u = self.d / 'p/Users/runner'
        self.put(u / 'Library/Caches/GeoServices/f.pbd', b'x')
        clock = iter([0.0, 0.0] + [100.0] * 50)   # the deadline is set at 0 s; the walk starts after it has passed
        with mock.patch.object(time, 'monotonic', lambda: next(clock)):
            self.assertEqual(self.geo(u, dev, seed=False)['GeoServices'], 0)

    def test_a_call_stops_at_the_byte_budget_and_the_rest_syncs_next_call(self) -> None:
        # SEC-geocache sixth read: the whole call shares one byte budget, so a guest cannot keep the inline loop merging forever.
        self.geo.__globals__['DEVICE_CACHE_MAX_BYTES'] = 50   # smaller than one file, shared across the call
        self.addCleanup(self.geo.__globals__.__setitem__, 'DEVICE_CACHE_MAX_BYTES', 4 << 30)
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        g = u / 'Library/Caches/GeoServices'
        for i in range(3):
            self.put(g / f'f{i}.pbd', b'x' * 80)
        first = self.geo(u, dev, seed=False)['GeoServices']
        self.assertLess(first, 3, 'the call did not stop at the budget')   # one file, then the budget is spent
        for _ in range(4):
            self.geo(u, dev, seed=False)   # later calls finish the rest
        self.assertEqual(len([p for p in (dev / 'GeoServices').iterdir() if p.is_file()]), 3)

    def test_a_crafted_database_schema_cannot_stall_the_check(self) -> None:
        # SEC-geocache seventh read: `pragma quick_check` evaluates the guest's own schema (a VIRTUAL generated column, a CHECK)
        # once per row, and a quadratic expression makes a SINGLE SQLite opcode run for minutes, which no progress handler can
        # interrupt -- stalling the inline runner loop. The merge folds the WAL (page-level, no row code) and does NOT run
        # quick_check, so a crafted schema is handled in milliseconds.
        dev = self.d / 'dev'
        u = self.d / 'p/Users/runner'
        evil = u / 'Library/Caches/com.apple.geod/Vault/evil.db'
        evil.parent.mkdir(parents=True)
        db = sqlite3.connect(evil)
        # a VIRTUAL generated column is not computed on insert, but quick_check would compute this ~4 s quadratic instr() per row.
        db.execute("create table t(n int, v int generated always as "
                   "(instr(printf('%.*c', n, 'a'), printf('%.*c', n / 2, 'a') || 'b')) virtual not null)")
        db.execute('insert into t values (1000000)')
        db.commit()
        db.close()
        for p in evil.parent.iterdir():
            if p.is_file():
                os.utime(p, (time.time() - 100, time.time() - 100))
        begin = time.monotonic()
        self.geo(u, dev, seed=False)
        self.assertLess(time.monotonic() - begin, 2.0, 'a crafted schema stalled the merge (quick_check must not run)')


class AppDataTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.restore = _runner_restore()

    def tearDown(self):
        appdata.frostline_openat.remove_folder(self.d)   # with the folders a test closed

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

    def closed(self, home: Path) -> dict[str, int]:
        """what an app may leave in its home with rights taken away -> each one's mode"""
        for folder in ('Documents/no-writing', 'Documents/shut', 'Documents/shut/deeper'):
            (home / folder).mkdir()
            (home / folder / 'in.txt').write_text('in ' + folder)
        (home / 'Documents/no-reading.txt').write_text('kept')
        modes = {'Documents/shut/deeper': 0, 'Documents/shut': 0, 'Documents/no-writing': 0o555, 'Documents/no-reading.txt': 0o200}
        for name, mode in modes.items():
            (home / name).chmod(mode)
        return modes

    def test_what_an_app_closed_to_itself_stops_no_save(self) -> None:
        store, p = self.d / 'appdata/default/org.example.app', self.d / 'p'
        users, seeded = self.seed(p)
        self.restore(users, store, seeded, str(p))
        modes = self.closed(users)
        for n in range(4):   # the second one moves a copy aside, the third one has to remove it, the fourth one needs it gone
            (users / 'Documents/note.txt').write_text(str(n))
            self.assertTrue(appdata.save(p, store)['saved'])
            self.assertEqual((store / 'home/Documents/note.txt').read_text(), str(n))
            self.assertEqual(sorted(x.name for x in store.iterdir()), ['home', 'meta.json'])
        for name in ('Documents/shut', 'Documents/no-writing', 'Documents/no-reading.txt'):   # the running app sees no difference
            self.assertEqual(stat.S_IMODE((users / name).stat().st_mode), modes[name], name)
        p2 = self.d / 'p2'
        users2, seeded2 = self.seed(p2)
        self.assertEqual(self.restore(users2, store, seeded2, str(p2))['restore'], 'restored')
        self.assertEqual((users2 / 'Documents/shut/deeper/in.txt').read_text(), 'in Documents/shut/deeper')
        self.assertEqual((users2 / 'Documents/no-reading.txt').read_text(), 'kept')

    def test_a_store_that_an_earlier_save_left_with_closed_folders_is_saved_to_again(self) -> None:
        store, p = self.d / 's', self.d / 'p'
        users, _ = self.seed(p)
        (p / '.frostline-appdata.json').write_text('{"restore": "restored"}')
        (store / 'home').mkdir(parents=True)
        for left in ('home.old', 'home.new'):
            (store / left / 'Documents').mkdir(parents=True)
            self.closed(store / left)
        (users / 'Documents/note.txt').write_text('new')
        self.assertTrue(appdata.save(p, store)['saved'])
        self.assertEqual(sorted(x.name for x in store.iterdir()), ['home', 'meta.json'])
        self.assertEqual((store / 'home/Documents/note.txt').read_text(), 'new')

    def phone(self) -> tuple[Path, Path, Path]:
        """(prefix, Documents, store) of a phone whose data was restored"""
        p = self.d / 'p'
        users, _ = self.seed(p)
        (p / '.frostline-appdata.json').write_text('{"restore": "restored"}')
        return p, users / 'Documents', self.d / 's'

    def swapped(self, at: Path, put: Callable[[], None]) -> 'mock._patch[Callable[..., os.stat_result]]':
        """AT goes and PUT makes another thing of its name, right after the save has looked at it"""
        real, done = os.stat, []

        def stat_then(name: str, *, dir_fd: int | None = None, follow_symlinks: bool = True) -> os.stat_result:
            st = real(name, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
            if name == at.name and not done:
                done.append(at.unlink())
                put()
            return st
        return mock.patch.object(appdata.os, 'stat', stat_then)

    def test_a_closed_file_swapped_for_another_thing_changes_nothing_outside(self) -> None:
        p, documents, store = self.phone()
        other, shut = self.d / 'not-the-apps', documents / 'x'
        other.write_text('of the machine')
        other.chmod(0)
        for name, put in (('a link', lambda: shut.symlink_to(other)), ('a second name', lambda: os.link(other, shut)), ('a pipe', lambda: os.mkfifo(shut, 0))):
            with self.subTest(name=name):
                shut.write_text('x')
                shut.chmod(0)
                with self.swapped(shut, put):
                    out = appdata.save(p, store)
                self.assertEqual((out['saved'], out['refused']), (True, 1))
                self.assertEqual(stat.S_IMODE(other.stat().st_mode), 0)
                self.assertFalse(os.path.lexists(store / 'home/Documents/x'))
                shut.unlink()

    def test_what_it_may_not_open_is_left_out_named_and_stays_as_the_last_save_has_it(self) -> None:
        p, documents, store = self.phone()
        other, shut = self.d / 'not-the-apps', documents / 'x'
        shut.write_text('older')
        self.assertTrue(appdata.save(p, store)['saved'])
        shut.unlink()
        other.write_text('of the machine')
        other.chmod(0)
        os.link(other, shut)   # a file outside the home, under a second name in it
        os.mkfifo(documents / 'pipe', 0)
        (documents / 'note.txt').write_text('new')
        for _ in range(2):
            out = appdata.save(p, store)
            self.assertEqual((out['saved'], out['left_out'], out['left_out_count']), (True, [{'name': 'Documents/x', 'older': True}], 1))
            self.assertEqual((store / 'home/Documents/x').read_text(), 'older')
            self.assertEqual((store / 'home/Documents/note.txt').read_text(), 'new')
        self.assertEqual((stat.S_IMODE(other.stat().st_mode), other.stat().st_nlink), (0, 2))

    def test_a_folder_or_file_of_another_account_or_disk_is_left_out(self) -> None:
        _, documents, _ = self.phone()
        (documents / 'd').mkdir(mode=0)
        fd = os.open(documents, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        st = os.stat('d', dir_fd=fd)
        with appdata._open_to_read(fd, 'd', st, {'live': False, 'dev': st.st_dev}) as opened:
            self.assertEqual(os.listdir(opened), [])
        for name, disk, patch in (('account', 0, mock.patch.object(appdata.os, 'geteuid', return_value=os.geteuid() + 1)), ('disk', 1, contextlib.nullcontext()),
                                  ('right', 0, mock.patch.object(appdata.os, 'chmod', side_effect=PermissionError))):
            with self.subTest(name=name), patch, self.assertRaises(appdata._LeftOut):
                appdata._open_to_read(fd, 'd', st, {'live': False, 'dev': st.st_dev + disk}).__enter__()

    def test_a_save_beside_the_running_app_changes_no_mode_and_keeps_the_older_copy(self) -> None:
        p, documents, store = self.phone()
        control = self.d / 'ctl'
        control.mkdir()
        (documents / 'x').write_text('older')
        (documents / 'd').mkdir()
        (documents / 'd/in.txt').write_text('older')
        self.assertTrue(appdata.save(p, store, periodic=True, control=control)['saved'])
        (documents / 'x').write_text('newer')
        (documents / 'd/in.txt').write_text('newer')
        (documents / 'y').write_text('new')
        for name in ('x', 'd', 'y'):
            (documents / name).chmod(0)
        real, changed = os.chmod, []
        with mock.patch.object(appdata.os, 'chmod', lambda path, mode, **k: (changed.append(str(path)), real(path, mode, **k))):
            out = appdata.save(p, store, periodic=True, control=control)
        self.assertEqual([path for path in changed if not path.startswith(str(store))], [])
        self.assertEqual({row['name']: row['older'] for row in out['left_out']}, {'Documents/x': True, 'Documents/d': True, 'Documents/y': False})
        self.assertEqual(((store / 'home/Documents/x').read_text(), (store / 'home/Documents/d/in.txt').read_text()), ('older', 'older'))
        out = appdata.save(p, store, control=control)
        self.assertNotIn('left_out', out)
        self.assertEqual(((store / 'home/Documents/x').read_text(), (store / 'home/Documents/d/in.txt').read_text()), ('newer', 'newer'))
        self.assertEqual((store / 'home/Documents/y').read_text(), 'new')

    def test_the_older_copy_is_not_looked_for_through_a_link_that_the_app_made(self) -> None:
        p, documents, store = self.phone()
        outside, control = self.d / 'outside', self.d / 'ctl'
        outside.mkdir()
        control.mkdir()
        (outside / 'x').write_text('of the machine')
        (documents / 'sub').symlink_to(outside)
        self.assertTrue(appdata.save(p, store)['saved'])
        (documents / 'sub').unlink()
        (documents / 'sub').mkdir()
        (documents / 'sub/x').write_text('x')
        (documents / 'sub/x').chmod(0)
        out = appdata._save(p, store, periodic=True)
        self.assertEqual(out['left_out'], [{'name': 'Documents/sub/x', 'older': False}])
        self.assertFalse(os.path.lexists(store / 'home/Documents/sub/x'))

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



def _binary(objects: list[bytes]) -> bytes:
    """a binary property list by hand, of the encoded OBJECTS, the first one on top: plistlib does not write what a phone may"""
    out, offsets = b'bplist00', []
    for o in objects:
        offsets.append(len(out))
        out += o
    table = len(out)
    out += b''.join(struct.pack('>H', o) for o in offsets)
    return out + struct.pack('>6xBBQQQ', 2, 1, len(objects), 0, table)


def _text(s: str) -> bytes:
    return (bytes([0x50 | len(s)]) if len(s) < 15 else b'\x5f\x10' + bytes([len(s)])) + s.encode()


class SettingsOfTheRunningPhone(unittest.TestCase):
    """what `frostline device accessibility` changed ends with the phone, however it ends"""
    SIZE, MOTION, CONTRAST = 'UIPreferredContentSizeCategoryName', 'ReduceMotionEnabled', 'DarkenSystemColors'

    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))
        self.prefix, self.store, self.control = self.d / 'p', self.d / 's', self.d / 'ctl'
        self.prefs = self.prefix / 'Users/runner/Library/Preferences'
        self.prefs.mkdir(parents=True)
        self.control.mkdir()
        (self.prefix / '.frostline-appdata.json').write_text('{"restore": "restored"}')

    def device(self, domain: str, **prefs: object) -> Path:
        path = self.prefs / (domain + '.plist')
        path.write_bytes(plistlib.dumps({k.replace('__', '.'): v for k, v in prefs.items()}, fmt=plistlib.FMT_BINARY))
        return path

    def saved(self, domain: str) -> dict[str, object]:
        out = plistlib.loads((self.store / 'home/Library/Preferences' / (domain + '.plist')).read_bytes())
        assert isinstance(out, dict)
        return out

    def test_the_next_phone_has_the_settings_from_before(self) -> None:
        size = self.device('com.apple.UIKit', Other=3, UIPreferredContentSizeCategoryName='UICTContentSizeCategoryAccessibilityXL',
                           FrostlineBefore__UIPreferredContentSizeCategoryName='UICTContentSizeCategoryS')
        self.device('com.apple.Accessibility', ReduceMotionEnabled=False, DarkenSystemColors=True, KeyRepeatEnabled=False,
                    FrostlineBefore__ReduceMotionEnabled='1', FrostlineBefore__DarkenSystemColors='')
        size.chmod(0o640)
        for periodic in (True, False):   # a killed phone leaves its last periodic save, any other the one at its end
            with self.subTest(periodic=periodic):
                out = appdata.save(self.prefix, self.store, periodic=periodic, control=self.control)
                self.assertEqual((out['saved'], sorted(out['settings_undone'])), (True, sorted([self.SIZE, self.MOTION, self.CONTRAST])))
                self.assertEqual(self.saved('com.apple.UIKit'), {'Other': 3, self.SIZE: 'UICTContentSizeCategoryS'})
                self.assertEqual(self.saved('com.apple.Accessibility'), {self.MOTION: True, 'KeyRepeatEnabled': False})
                self.assertEqual(stat.S_IMODE((self.store / 'home/Library/Preferences/com.apple.UIKit.plist').stat().st_mode), 0o640)
        self.assertEqual(plistlib.loads(size.read_bytes())[self.SIZE], 'UICTContentSizeCategoryAccessibilityXL')   # the phone keeps it

    def test_a_setting_that_went_on_the_phone_comes_back_too(self) -> None:
        self.device('com.apple.Accessibility', FrostlineBefore__ReduceMotionEnabled='0')
        appdata.save(self.prefix, self.store)
        self.assertEqual(self.saved('com.apple.Accessibility'), {self.MOTION: False})

    def test_what_the_command_did_not_change_is_kept(self) -> None:
        path = self.prefs / 'com.apple.UIKit.plist'
        path.write_bytes(plistlib.dumps({self.SIZE: 'UICTContentSizeCategoryXL'}, fmt=plistlib.FMT_XML))   # not written again: its bytes stay
        out = appdata.save(self.prefix, self.store)
        self.assertNotIn('settings_undone', out)
        self.assertEqual((self.store / 'home/Library/Preferences/com.apple.UIKit.plist').read_bytes(), path.read_bytes())

    def test_a_file_that_is_no_property_list_and_a_link_do_not_stop_the_save(self) -> None:
        host = self.d / 'host.plist'
        marked = plistlib.dumps({'FrostlineBefore.' + self.SIZE: ''})
        host.write_bytes(marked)
        os.symlink(host, self.prefs / 'com.apple.UIKit.plist')
        (self.prefs / 'com.apple.Accessibility.plist').write_text('no property list')
        self.assertTrue(appdata.save(self.prefix, self.store)['saved'])
        self.assertEqual(host.read_bytes(), marked)
        self.assertEqual(os.readlink(self.store / 'home/Library/Preferences/com.apple.UIKit.plist'), str(host))
        self.assertEqual((self.store / 'home/Library/Preferences/com.apple.Accessibility.plist').read_text(), 'no property list')

    def odd(self, body: bytes) -> dict[str, object]:
        """a save of a phone whose com.apple.UIKit.plist is BODY: the rest of its home is saved, whatever the file is"""
        path = self.prefs / 'com.apple.UIKit.plist'
        path.write_bytes(body)
        (self.prefix / 'Users/runner/note.txt').write_text('hello')
        self.device('com.apple.Accessibility', FrostlineBefore__ReduceMotionEnabled='', ReduceMotionEnabled=True)
        out = appdata.save(self.prefix, self.store)
        self.assertTrue(out['saved'], out)
        self.assertEqual((self.store / 'home/note.txt').read_text(), 'hello')
        self.assertEqual(self.saved('com.apple.Accessibility'), {})   # the other file's settings are undone all the same
        return out

    def test_a_file_that_cannot_be_written_again_stays_and_the_save_says_so(self) -> None:
        for name, body in (('a number as a key', _binary([b'\xd2\x01\x02\x03\x04', b'\x10\x07', _text('FrostlineBefore.K'), _text('x'), _text('1')])),
                           ('a number too large', _binary([b'\xd2\x01\x02\x03\x04', _text('big'), _text('FrostlineBefore.K'),
                                                           b'\x14\x7f' + b'\xff' * 15, _text('1')]))):
            with self.subTest(name=name):
                self.assertIn('FrostlineBefore.K', plistlib.loads(body))
                out = self.odd(body)
                self.assertEqual((out['settings_undone'], out['settings_kept']), ([self.MOTION], ['com.apple.UIKit']))
                self.assertEqual((self.store / 'home/Library/Preferences/com.apple.UIKit.plist').read_bytes(), body)

    def test_no_room_for_the_file_costs_the_setting_only(self) -> None:
        self.device('com.apple.UIKit', FrostlineBefore__UIPreferredContentSizeCategoryName='', UIPreferredContentSizeCategoryName='XL')
        with mock.patch.object(appdata.frostline_openat, 'write_beneath', side_effect=OSError(errno.ENOSPC, 'no room')):
            out = appdata.save(self.prefix, self.store)
        self.assertEqual((out['saved'], out['settings_kept'], 'settings_undone' in out), (True, ['com.apple.UIKit'], False))
        self.assertEqual(self.saved('com.apple.UIKit'), {'FrostlineBefore.' + self.SIZE: '', self.SIZE: 'XL'})
        self.assertEqual(appdata.save(self.prefix, self.store)['settings_undone'], [self.SIZE])   # the next save does it

    def test_what_the_command_never_writes_is_no_mark(self) -> None:
        for name, prefs in (('a list', {'FrostlineBefore.K': ['a'], 'K': 1}), ('no name', {'FrostlineBefore.': '', '': 2, 'K': 1})):
            with self.subTest(name=name):
                body = plistlib.dumps(prefs)
                out = self.odd(body)
                self.assertNotIn('settings_kept', out)
                self.assertEqual((self.store / 'home/Library/Preferences/com.apple.UIKit.plist').read_bytes(), body)

    def test_a_property_list_of_another_kind_stays_as_it_is(self) -> None:
        kept = plistlib.dumps(['FrostlineBefore.' + self.SIZE])
        (self.prefs / 'com.apple.UIKit.plist').write_bytes(kept)
        self.assertTrue(appdata.save(self.prefix, self.store)['saved'])
        self.assertEqual((self.store / 'home/Library/Preferences/com.apple.UIKit.plist').read_bytes(), kept)

    def test_no_more_than_a_bounded_part_of_a_file_is_read(self) -> None:
        large = self.device('com.apple.Accessibility', FrostlineBefore__ReduceMotionEnabled='', ReduceMotionEnabled=True)
        with mock.patch.object(appdata, 'SETTING_MAX', 16):
            self.assertTrue(appdata.save(self.prefix, self.store)['saved'])
        self.assertEqual((self.store / 'home/Library/Preferences/com.apple.Accessibility.plist').read_bytes(), large.read_bytes())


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

            def flaky(dfd: int, name: str, dst: str, counts: dict, depth: int) -> None:
                if name == 'a.txt':
                    raise FileNotFoundError(name)
                return real(dfd, name, dst, counts, depth)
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

        def crash(dfd: int, name: str, dst: str, counts: dict, depth: int) -> None:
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
