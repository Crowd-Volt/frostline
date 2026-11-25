"""lab 4 L4-0140: order-record freshness follows the shared cache the launch mapped (readahead.freshness / cache_identity).
Run: python3 -m unittest canon/stack/tools/tests/test_readahead_cache_identity.py"""
import fcntl
import importlib.util
import json
import marshal
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_install_versioned_kits import switch_py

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

    def test_installer_draft_passes_visudo_and_prefetch_follows_extraction(self) -> None:
        script = (Path(__file__).resolve().parents[2] / 'kit' / 'install.sh').read_text()
        start = script.index('READAHEAD_UNIT="[Unit]')
        unit = script[start:].split('"', 2)[1]
        for setting in ('After=frostline-image.service', 'IOSchedulingClass=idle', 'CPUQuota=100%', 'RuntimeMaxSec=90'):
            self.assertIn(setting, unit)
        self.assertIn('readahead.py boot-replay', unit)
        # lab 6: the boot generation comes from the admission index, which exists before any foreground launch noted one
        self.assertIn('ConditionPathExists=$STATE/protected/dyld/kit-generations.json', unit)
        self.assertLess(script.index('doit "Active kit: $PREFIX -> $KITS/$KIT_ID"'), start)
        upgrade = script.split('doit "Hold the Frostline core for the switch"', 1)[1]
        legacy = upgrade.index('if [ "$LEGACY" = 1 ]; then')
        stop = upgrade.index('systemctl stop frostline-readahead.service')
        clear = upgrade.index('rm -f -- "$STATE/protected/readahead/.gen-last.json"')
        self.assertLess(stop, clear)
        self.assertLess(clear, legacy)  # Versioned upgrades and rollbacks clear it too.
        draft = script.split('# SUDOERS_DRAFT_BEGIN')[1].split('# SUDOERS_DRAFT_END')[0]
        path = Path(self.t.name) / 'sudoers'
        env = dict(os.environ, SVC_USER='frostline', PREFIX='/opt/frostline', SUDOERS_TMP=str(path), ADMIN='root', ADMIN_RULE='1', KIT_SWITCH_PY=switch_py())
        visudo = shutil.which('visudo')
        if visudo is None:
            self.skipTest('visudo is unavailable')
        for team in ('0', '1'):
            with self.subTest(team=team):
                result = subprocess.run(['bash', '-eu', '-c', 'kit_roots=(/opt/frostline-kits/k1)\n' + draft], env=dict(env, TEAM=team), capture_output=True, check=True)
                self.assertEqual(result.stdout, b'')
                path.chmod(0o440)
                subprocess.run([visudo, '-c', '-f', str(path)], capture_output=True, check=True)
                path.chmod(0o600)

    def test_rollback_stops_replay_before_swapping_kits(self) -> None:
        source = (Path(__file__).resolve().parents[1] / 'frostline_update.py').read_text()
        rollback = source.split('def installed_update(', 1)[1].split('if not a.src:', 1)[0]
        self.assertLess(rollback.index('systemctl stop frostline-readahead.service;'),
                        rollback.index('mv "{h}"'))
        self.assertLess(rollback.index('rm -f -- {marker}'), rollback.index('mv "{h}"'))
        self.assertIn("action = 'enable' if replay.is_file()", rollback)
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
