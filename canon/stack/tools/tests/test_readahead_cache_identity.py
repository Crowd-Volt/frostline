"""lab 4 L4-0140: order-record freshness follows the shared cache the launch mapped (readahead.freshness / cache_identity).
Run: python3 -m unittest canon/stack/tools/tests/test_readahead_cache_identity.py"""
import fcntl
import importlib.util
import json
import marshal
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location('readahead', Path(__file__).resolve().parents[1] / 'readahead.py')
ra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ra)
K1, K0 = '1' * 64, '0' * 64


def entry(path, n=1 << 20):
    st = os.stat(path)
    return (0, str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, [(0, n)])


class CacheIdentity(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        t = Path(self.t.name)
        self.root = t / 'dyld'
        for k in (K1, K0):
            (self.root / k).mkdir(parents=True)
            (self.root / k / ra.CACHE_BASE).write_bytes(b'c' * 4096)
            (self.root / k / (ra.CACHE_BASE + '.01')).write_bytes(b'd' * 4096)
        self.app = t / 'App'
        self.app.write_bytes(b'a' * 4096)

    def tearDown(self):
        self.t.cleanup()

    def rec(self, *paths, app_n=1 << 20):
        p = Path(self.t.name) / 'r.order.marshal'
        p.write_bytes(marshal.dumps({'version': 2, 'order': [entry(x) for x in paths] + [entry(self.app, app_n)]}))
        return str(p)

    def test_working_set_merges_overlapping_ranges_and_inode_aliases(self) -> None:
        record = Path(self.t.name) / 'ranges.order.marshal'
        rows = [
            (0, '/app/new', 1, 2, 8192, 3, [(0, 4096)]),
            (1, '/app/a', 1, 2, 8192, 3, [(0, 4096), (2048, 6144)]),
            (2, '/runtime/b', 1, 3, 16384, 4, [(0, 4096)]),
        ]
        record.write_bytes(marshal.dumps({'version': 2, 'order': rows}))
        report = ra.working_set(record, limit=1)
        self.assertEqual(report['files'], 2)
        self.assertEqual(report['recorded_bytes'], 12288)
        self.assertEqual(report['largest'], [
            {'path': '/app/a', 'recorded_bytes': 8192, 'file_bytes': 8192}
        ])

    def boot_fixture(self) -> tuple[Path, Path, Path, Path, Path]:
        state = Path(self.t.name)
        directory = state / 'protected/readahead'
        directory.mkdir(parents=True)
        dyld = directory.parent / 'dyld'
        self.root.rename(dyld)
        record = directory / ('o' + 'a' * 31 + '.order.marshal')
        # lab 6: the generation is the active kit's entry in the admission index (dyld/kit-generations.json)
        self.kit = state / 'kit'
        self.kit.mkdir()
        (self.kit / 'KIT-MANIFEST.sha256').write_text('kit manifest\n')
        (state / 'machine.json').write_text(json.dumps({'runtime_base': {'receipt_sha256': 'e' * 64}}))
        generation = dyld / ra.KITS_FILE
        self.admit(generation, K1)
        lock = state / 'LAUNCH.lock'
        lock.touch()
        main = dyld / K1 / ra.CACHE_BASE
        return state, record, generation, lock, main

    def admit(self, index: Path, key: str) -> None:
        import hashlib
        kit_id = 'manifest:' + hashlib.sha256((self.kit / 'KIT-MANIFEST.sha256').read_bytes()).hexdigest()
        index.write_text(json.dumps({kit_id: {'key': key, 'at': 1}, 'manifest:' + 'f' * 64: {'key': K0, 'at': 2}}))

    def boot(self, state: Path) -> dict:
        return ra.boot_replay(state, self.kit)

    def write_boot_record(self, record: Path, *rows: object, **extras: object) -> None:
        record.write_bytes(marshal.dumps({'version': 2, 'order': list(rows), **extras}))

    def test_boot_replay_requires_current_generation_and_yields_to_launch(self) -> None:
        state, record, generation, lock, main = self.boot_fixture()
        self.write_boot_record(record, entry(main, 4096))
        self.admit(generation, K0)
        self.assertEqual(self.boot(state)['launch'], {'skipped': 'no current order record'})
        self.admit(generation, K1)
        with lock.open('r') as launch:
            fcntl.flock(launch, fcntl.LOCK_SH)
            self.assertEqual(self.boot(state), {'skipped': 'foreground launch'})
        self.assertEqual(self.boot(state)['read_bytes'], 4096)
        self.assertEqual(ra.boot_replay(state), {'skipped': 'no admitted shared cache'})   # no kit, no admission index entry
        main.unlink()
        self.assertEqual(self.boot(state), {'skipped': 'no admitted shared cache'})

    def test_boot_drops_outside_paths_symlinks_and_special_files(self) -> None:
        state, record, _, _, main = self.boot_fixture()
        root = state / 'derived'
        root.mkdir()
        outside = state / 'outside'
        outside.mkdir()
        (outside / 'file').write_bytes(b'x' * 4096)
        (root / 'leaf').symlink_to(outside / 'file')
        (root / 'parent').symlink_to('../outside', target_is_directory=True)
        os.mkfifo(root / 'pipe')
        pipe = entry(root / 'pipe', 0)
        self.write_boot_record(record, entry(main, 4096), entry(outside / 'file', 4096),
                               entry(root / 'leaf', 4096), entry(root / 'parent/file', 4096),
                               pipe, dirs=[(str(outside), 0)])
        self.assertEqual(self.boot(state)['read_bytes'], 4096)
        anchor = os.open('/', os.O_PATH)
        try:
            with self.assertRaises(ValueError):
                ra._boot_file(anchor, root / 'pipe')
            mode = (outside / 'file').stat().st_mode
            with mock.patch.object(ra.os, 'fstat', return_value=mock.Mock(st_mode=mode, st_uid=os.getuid() + 1)):
                with self.assertRaises(ValueError):
                    ra._boot_file(anchor, outside / 'file')
        finally:
            os.close(anchor)

    def test_boot_rechecks_lock_between_chunks(self) -> None:
        state, record, _, lock, main = self.boot_fixture()
        self.write_boot_record(record, entry(main, 4096))
        pread = os.pread
        with lock.open('r') as launch:
            def read(fd: int, size: int, offset: int) -> bytes:
                fcntl.flock(launch, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return pread(fd, size, offset)

            with mock.patch.multiple(ra, QD=1, CHUNK=1024), mock.patch.object(ra.os, 'pread', side_effect=read):
                self.assertEqual(self.boot(state)['read_bytes'], 1024)

    def test_boot_rechecks_deadline_after_file_open(self) -> None:
        state, record, _, _, main = self.boot_fixture()
        self.write_boot_record(record, entry(main, 4096))
        original = ra._boot_file
        opened = 0
        clock = 0

        def open_file(anchor: int, path: Path) -> int:
            nonlocal opened, clock
            if path == main:
                opened += 1
                if opened == 2:
                    clock = ra.DEADLINE + 1
            return original(anchor, path)

        with mock.patch.object(ra.time, 'monotonic', side_effect=lambda: clock), mock.patch.object(
                ra, '_boot_file', side_effect=open_file), mock.patch.object(ra, 'QD', 1):
            self.assertEqual(self.boot(state)['read_bytes'], 0)

    def test_boot_cli_deadline_terminates_blocked_worker(self) -> None:
        code = """
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location('ra', sys.argv[1])
ra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ra)
ra.DEADLINE = .1
ra.HARD_GRACE = .1
ra.boot_replay = lambda *args: time.sleep(1)
sys.argv = [sys.argv[1], 'boot-replay', '/state', '/kit']
ra.main()
"""
        result = subprocess.run([sys.executable, '-B', '-c', code, str(Path(__file__).resolve().parents[1] / 'readahead.py')], capture_output=True, timeout=3)
        self.assertEqual(result.returncode, -signal.SIGALRM)

    def test_boot_cli_reports_a_replay_that_stops_at_the_soft_deadline(self) -> None:
        # REVIEW-1415: the hard alarm must not beat the soft deadline; a replay that runs to DEADLINE still prints its line
        code = """
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location('ra', sys.argv[1])
ra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ra)
ra.DEADLINE = .2
ra.HARD_GRACE = 2
def replay(*args):
    end = time.monotonic() + ra.DEADLINE
    while time.monotonic() < end:
        time.sleep(.01)
    return {'stopped': 'deadline'}
ra.boot_replay = replay
sys.argv = [sys.argv[1], 'boot-replay', '/state', '/kit']
ra.main()
"""
        result = subprocess.run([sys.executable, '-B', '-c', code, str(Path(__file__).resolve().parents[1] / 'readahead.py')], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'stopped': 'deadline'})

    def test_boot_budget_includes_metadata_and_ranges(self) -> None:
        state, record, _, _, main = self.boot_fixture()
        self.write_boot_record(record, entry(main, 4096))
        with mock.patch.multiple(ra, QD=1, CHUNK=1024):
            charged = int(str(self.boot(state)['charged_bytes']))
            with mock.patch.object(ra, 'BUDGET', charged - 1):
                result = self.boot(state)
                self.assertEqual(result['read_bytes'], 3072)
                self.assertGreater(result['charged_bytes'], result['read_bytes'])

    def test_the_prefetch_unit_is_a_user_unit_that_follows_extraction(self) -> None:
        script = (Path(__file__).resolve().parents[2] / 'kit' / 'install.sh').read_text()
        start = script.index('Description=Frostline: prefetch recorded runtime pages')
        unit = script[start:].split('"', 1)[0]
        for setting in ('IOSchedulingClass=idle', 'CPUQuota=100%', 'RuntimeMaxSec=90', 'NoNewPrivileges=yes', 'WantedBy=default.target'):
            self.assertIn(setting, unit)
        self.assertIn('readahead.py boot-replay %h/.local/state/frostline', unit)
        # lab 6: the boot generation comes from the admission index, which exists before any foreground launch noted one
        self.assertIn('ConditionPathExists=%h/.local/state/frostline/protected/dyld/kit-generations.json', unit)
        self.assertLess(script.index('doit "Active kit: $PREFIX -> $KITS/$KIT_ID"'), start)
        upgrade = script.split('doit "Hold the Frostline core for the switch"', 1)[1]
        legacy = upgrade.index('if [ "$LEGACY" = 1 ]; then')
        stop = upgrade.index('user_ctl stop frostline-readahead.service')
        clear = upgrade.index('rm -f -- "$RUN_STATE/protected/readahead/.gen-last.json"')
        self.assertLess(stop, clear)
        self.assertLess(clear, legacy)  # Versioned upgrades and rollbacks clear it too.

    def test_rollback_goes_through_the_installer_that_stops_replay_first(self) -> None:
        source = (Path(__file__).resolve().parents[1] / 'frostline_update.py').read_text()
        rollback = source.split('def installed_update(', 1)[1].split('if not a.src:', 1)[0]
        self.assertIn("'install/install.sh'", rollback)
        self.assertNotIn('--no-block', rollback)

    def test_same_cache_is_current(self):
        r = self.rec(self.root / K1 / ra.CACHE_BASE, self.root / K1 / (ra.CACHE_BASE + '.01'))
        self.assertIsNone(ra.freshness(r, str(self.root), K1)['stale'])

    def test_other_generation_is_stale(self):
        r = self.rec(self.root / K0 / ra.CACHE_BASE)
        self.assertEqual(ra.freshness(r, str(self.root), K1)['stale'], 'generation')

    def test_uncached_launch_with_old_cache_record_is_stale(self):
        # lab 3 v48: the launch ran without a cache, the old generation's files intact: "current" before L4-0140
        r = self.rec(self.root / K0 / ra.CACHE_BASE, self.root / K0 / (ra.CACHE_BASE + '.01'))
        self.assertIsNone(ra.freshness(r, str(self.root), None)['stale'])   # unknown cache state: as before
        f = ra.freshness(r, str(self.root), 'none')
        self.assertEqual(f['stale'], 'cache')
        self.assertIn('without a shared cache', f['cache'])

    def test_uncached_launch_small_cache_share_is_current(self):
        r = self.rec(self.root / K0 / ra.CACHE_BASE, app_n=20 << 20)   # 1 MB of cache next to 20 MB of app: under 10 %
        self.assertIsNone(ra.freshness(r, str(self.root), 'none')['stale'])

    def test_rebuilt_cache_under_the_same_key_is_stale(self):
        r = self.rec(self.root / K1 / ra.CACHE_BASE, self.root / K1 / (ra.CACHE_BASE + '.01'))
        main = self.root / K1 / ra.CACHE_BASE
        tmp = main.with_name('x')
        tmp.write_bytes(b'e' * 4096)
        os.replace(tmp, main)   # a new file at the same path: another inode
        self.assertEqual(ra.freshness(r, str(self.root), K1)['stale'], 'cache')

    def test_record_without_cache_on_cached_launch_is_stale(self):
        r = self.rec()
        self.assertEqual(ra.freshness(r, str(self.root), K1)['stale'], 'cache')

    def by_its_other_name(self, *names: str) -> str:
        """a record as a person's own start writes it: the state folder has two names in a launch's namespace (a bind mount there, a
        link here), and the recorder writes the one the check does not ask for"""
        account = Path(self.t.name) / 'account'
        account.symlink_to(self.t.name)
        return self.rec(*(account / 'dyld' / name for name in names))

    def test_a_record_by_the_folders_other_name_is_current(self) -> None:
        # lab 4 12-23: it was "names no shared cache" at every check, so every second start recorded again: 37 CPU s, and nothing read ahead
        f = ra.freshness(self.by_its_other_name(K1 + '/' + ra.CACHE_BASE, K1 + '/' + ra.CACHE_BASE + '.01'), str(self.root), K1)
        self.assertEqual((f['stale'], f['cache']), (None, None))
        self.assertEqual(f['generations'], {K1[:12]: 2 << 20})

    def test_another_generation_by_the_folders_other_name_is_stale(self) -> None:
        f = ra.freshness(self.by_its_other_name(K0 + '/' + ra.CACHE_BASE), str(self.root), K1)
        self.assertEqual(f['stale'], 'generation')
        self.assertIn(f'names another shared cache file ({K0[:12]})', f['cache'])
        self.assertEqual(ra.freshness(str(Path(self.t.name) / 'r.order.marshal'), str(self.root), 'none')['stale'], 'cache')

    def test_a_rebuilt_cache_by_the_folders_other_name_is_stale(self) -> None:
        r = self.by_its_other_name(K1 + '/' + ra.CACHE_BASE, K1 + '/' + ra.CACHE_BASE + '.01')
        main = self.root / K1 / ra.CACHE_BASE
        main.with_name('x').write_bytes(b'e' * 4096)
        os.replace(main.with_name('x'), main)
        self.assertEqual(ra.freshness(r, str(self.root), K1)['stale'], 'cache')

    def test_a_cache_of_another_account_is_not_this_one(self) -> None:
        other = Path(self.t.name) / 'other/dyld' / K1
        other.mkdir(parents=True)
        (other / ra.CACHE_BASE).write_bytes(b'c' * 4096)
        r = self.rec(other / ra.CACHE_BASE)
        self.assertIn('names no shared cache', ra.freshness(r, str(self.root), K1)['cache'])
        account = Path(self.t.name) / 'account'
        account.symlink_to(self.t.name)
        both = self.rec(other / ra.CACHE_BASE, account / 'dyld' / K1 / ra.CACHE_BASE)   # each folder is asked for itself
        self.assertEqual(ra.freshness(both, str(self.root), K1)['generations'], {K1[:12]: 1 << 20})
        r = self.rec(other / ra.CACHE_BASE)
        (other / ra.CACHE_BASE).unlink()   # and a folder that is gone is nobody's
        other.rmdir()
        other.parent.rmdir()
        self.assertIn('names no shared cache', ra.freshness(r, str(self.root), K1)['cache'])

    def test_a_cache_that_has_moved_since_is_stale(self) -> None:
        # The installer moves an account's cache into the machine's store, and from then on the account sees it at its own folder's place only
        # by one of the two names. The file is the same, so the record was "current", and no replay could open the file by the name it had.
        r = self.by_its_other_name(K1 + '/' + ra.CACHE_BASE, K1 + '/' + ra.CACHE_BASE + '.01')
        record = marshal.loads(Path(r).read_bytes())
        self.assertIsNone(ra.freshness(r, str(self.root), K1)['stale'])
        gone = str(Path(record['order'][0][1]).with_name('moved'))
        record['order'][0] = (0, gone + '/' + ra.CACHE_BASE, *record['order'][0][2:])
        with mock.patch.object(ra, '_inside', side_effect=lambda path, root, known: K1 + '/' + os.path.basename(path) if K1 in path else None):
            Path(r).write_bytes(marshal.dumps(record))
            f = ra.freshness(r, str(self.root), K1)
            self.assertEqual((f['stale'], f['cache']), ('cache', f'the record names the shared cache by a path that is gone; the launch mapped {K1[:12]}'))
            self.assertEqual(ra.freshness(r, str(self.root), None)['cache'], None)   # nothing is known of what the launch mapped

    def test_what_lies_below_the_cache_folder(self) -> None:
        root, known = str(self.root), {}
        self.assertEqual(ra._inside(f'{root}/{K1}/{ra.CACHE_BASE}', root, known), f'{K1}/{ra.CACHE_BASE}')
        self.assertEqual(known, {})   # its own name needs no look at the disk
        for outside in (root, root + 'x/' + K1, f'/{K1}/{ra.CACHE_BASE}', str(self.app)):
            self.assertIsNone(ra._inside(outside, root, known), outside)
        account = Path(self.t.name) / 'account'
        account.symlink_to(self.t.name)
        (self.root / K1 / 'dyld').mkdir()   # a folder of the same name inside: the outer one is the cache folder
        self.assertEqual(ra._inside(f'{account}/dyld/{K1}/dyld/x', root, known), f'{K1}/dyld/x')
        self.assertEqual(known, {f'{account}/dyld/': True})
        below = Path(self.t.name) / 'x/dyld/dyld'   # and a home below folders of that name
        below.mkdir(parents=True)
        (below / 'home').symlink_to(self.t.name)
        self.assertEqual(ra._inside(f'{below}/home/dyld/{K1}/x', root, known), f'{K1}/x')
        self.assertIsNone(ra._inside(f'{below}/{K1}/x', root, known))
        (below.parent.parent / 'dyld/state').mkdir()
        (below.parent.parent / 'dyld/state/dyld').mkdir()
        (below.parent.parent / 'dyld/state/dyld/dyld').symlink_to(self.root)   # two in a row share a slash
        self.assertEqual(ra._inside(f'{below.parent}/state/dyld/dyld/{K1}/x', root, known), f'{K1}/x')

    def compared(self, names: 'dict[str, list[tuple[int, int]]]', record: str) -> 'dict[str, object]':
        with mock.patch.object(ra, 'launch_processes', return_value=[]), mock.patch.object(ra, 'present', return_value=names):
            return ra.compare(record, self.t.name + '/launch')

    def test_a_variant_is_compared_by_the_files_not_by_their_names(self) -> None:
        main = self.root / K1 / ra.CACHE_BASE
        account = Path(self.t.name) / 'account'
        account.symlink_to(self.t.name)
        r = self.rec(account / 'dyld' / K1 / ra.CACHE_BASE, app_n=8192)
        whole = {str(main): [(0, 1 << 20)], str(self.app): [(0, 8192)]}
        got = self.compared(whole, r)
        self.assertEqual((got['miss_bytes'], got['unmapped_bytes'], got['files']), (0, 0, 2))
        # pages of one file seen under both of its names are one file's
        half = {str(main): [(0, 1 << 19)], str(account / 'dyld' / K1 / ra.CACHE_BASE): [(1 << 19, 1 << 20)], str(self.app): [(0, 8192)]}
        self.assertEqual(self.compared(half, r), {**got, 'ms': mock.ANY})
        # another file is another file: its pages are missed, and those the launch does not map are read for nothing
        other = self.compared({str(main.with_name(ra.CACHE_BASE + '.01')): [(0, 4096)], str(self.app): [(0, 8192)], '/gone/file': [(0, 4096)],
                               self.t.name + '/launch/own': [(0, 4096)]}, r)
        self.assertEqual((other['miss_bytes'], other['unmapped_bytes'], other['files']), (8192, 1 << 20, 3))

    def test_a_replay_leaves_another_generation_out_by_either_name(self) -> None:
        for names in ([self.root / K0 / ra.CACHE_BASE, self.root / K1 / ra.CACHE_BASE], None):
            if names is None:
                self.by_its_other_name(K0 + '/' + ra.CACHE_BASE, K1 + '/' + ra.CACHE_BASE)
            else:
                self.rec(*names)
            with mock.patch.object(ra, '_warm_sample', return_value=None):
                got = ra.replay_order(self.t.name, 'r', 'r', str(self.root / K1))
            self.assertEqual((got['mode'], got['other_generation_bytes'], got['skipped_files']), ('order', 1 << 20, 0))

    def test_provisional_record_is_stale(self):
        r = self.rec(self.root / K1 / ra.CACHE_BASE, self.root / K1 / (ra.CACHE_BASE + '.01'))
        d = marshal.loads(Path(r).read_bytes())
        d['provisional'] = {'why': 'host load', 'at': 0}
        Path(r).write_bytes(marshal.dumps(d))
        self.assertEqual(ra.freshness(r, str(self.root), K1)['stale'], 'provisional')

    def test_identity_helper(self):
        self.assertEqual(ra.cache_identity(str(self.root), 'none'), 'none')
        self.assertIsNone(ra.cache_identity(str(self.root), None))
        self.assertIsNone(ra.cache_identity(str(self.root), 'f' * 64))
        self.assertEqual(ra.cache_identity(str(self.root), K1)[0], str(self.root / K1 / ra.CACHE_BASE))


if __name__ == '__main__':
    unittest.main()
