"""The clone of saved app data (copy-on-write where the filesystem has it, a plain copy otherwise, a size cap, never an overwrite),
which `up --from SNAPSHOT` uses. Another device's data is copied by `fork` (Go core), never by `up --from` (DESIGN-multidev).
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_app_data_fork"""
import argparse
import ast
import errno
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import cast
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-adfork-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import appdata  # noqa: E402
import frostline_core as F  # noqa: E402
import frostline_mount  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

sys.argv = _argv

BUNDLE = 'com.example.app'
IOS27 = 'runtime.ios-27.2-24B8117-arm64'


def seed(store, size=2000):
    home = store / 'home'
    (home / 'Documents').mkdir(parents=True)
    (home / 'Library/Keychains').mkdir(parents=True)
    (home / 'Documents' / 'login.json').write_text('{"token": "t-123"}')
    (home / 'Documents' / 'big.bin').write_bytes(os.urandom(size))
    (home / 'Library/Keychains' / 'keychain-2.db').write_bytes(b'k' * 100)
    os.symlink('Documents/login.json', home / 'link')
    os.chmod(home / 'Documents' / 'login.json', 0o640)
    (store / 'meta.json').write_text(json.dumps({'saved': 1, 'bytes': size}))


def digest(root):
    h = hashlib.sha256()
    for folder, dirs, files in sorted(os.walk(root)):
        dirs.sort()
        for n in sorted(files):
            p = Path(folder) / n
            h.update(str(p.relative_to(root)).encode())
            h.update(os.readlink(p).encode() if p.is_symlink() else p.read_bytes())
            h.update(str(oct(p.lstat().st_mode)).encode())
    return h.hexdigest()


class Fork(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        self.src = self.root / '@bob' / BUNDLE
        self.dst = self.root / '@bob@a-s1' / BUNDLE
        seed(self.src)

    def test_the_copy_is_whole_identical_and_leaves_the_source_alone(self):
        before = digest(self.src / 'home')
        out = appdata.fork(self.src, self.dst)
        self.assertIn(out['method'], ('reflink', 'copy'))
        self.assertEqual((out['files'], out['bytes'] > 2000), (4, True))
        self.assertGreaterEqual(out['seconds'], 0)
        self.assertEqual(digest(self.dst / 'home'), before)
        self.assertEqual(digest(self.src / 'home'), before)
        self.assertTrue(os.path.islink(self.dst / 'home' / 'link'))
        self.assertEqual(json.loads((self.dst / 'meta.json').read_text())['forked_from'], '@bob')
        self.assertFalse((self.dst / 'home.new').exists())
        (self.dst / 'home' / 'Documents' / 'login.json').write_text('changed in the copy')   # a copy, not a link: the source does not move
        self.assertEqual(digest(self.src / 'home'), before)

    def test_it_never_overwrites_and_never_leaves_half_a_copy(self):
        appdata.fork(self.src, self.dst)
        with self.assertRaises(appdata.ForkError) as caught:
            appdata.fork(self.src, self.dst)
        self.assertEqual(caught.exception.kind, 'exists')
        other = self.root / '@bob@a-s2' / BUNDLE
        with self.assertRaises(appdata.ForkError) as caught:
            appdata.fork(self.src, other, limit=1000)
        self.assertEqual((caught.exception.kind, caught.exception.extra['limit']), ('too-big', 1000))
        self.assertFalse((other / 'home').exists() or (other / 'home.new').exists())
        with self.assertRaises(appdata.ForkError) as caught:
            appdata.fork(self.root / '@bob' / 'com.none', other)
        self.assertEqual(caught.exception.kind, 'not-found')

    def test_a_home_that_a_crash_left_as_home_old_is_the_source(self):
        os.rename(self.src / 'home', self.src / 'home.old')
        appdata.fork(self.src, self.dst)
        self.assertEqual(digest(self.dst / 'home'), digest(self.src / 'home.old'))

    def test_the_plain_copy_is_used_when_the_filesystem_cannot_share_blocks(self):
        unsupported = OSError(errno.EOPNOTSUPP, 'no reflink')
        with (mock.patch('frostline_cow.fcntl.ioctl', side_effect=unsupported),
              mock.patch('frostline_cow.os.copy_file_range', side_effect=unsupported)):
            out = appdata.fork(self.src, self.dst)
        self.assertEqual((out['method'], out['clone_mode']), ('copy', 'copy'))
        self.assertEqual(digest(self.dst / 'home'), digest(self.src / 'home'))

    def test_four_forks_of_one_login_at_once_and_two_in_opposite_directions_do_not_wait_for_each_other(self):
        results, errors = {}, []

        def go(name, src, dst):
            try:
                results[name] = appdata.fork(src, dst)
            except Exception as e:   # noqa: BLE001
                errors.append((name, e))
        threads = [threading.Thread(target=go, args=('d%d' % i, self.src, self.root / ('@bob@a-%d' % i) / BUNDLE)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual((errors, len(results)), ([], 4))
        for i in range(4):
            self.assertEqual(digest(self.root / ('@bob@a-%d' % i) / BUNDLE / 'home'), digest(self.src / 'home'))
        a, b = self.root / 'A' / BUNDLE, self.root / 'B' / BUNDLE
        seed(a)
        seed(b)
        answers = []

        def cross(src, dst):
            try:
                appdata.fork(src, dst)
            except appdata.ForkError as e:
                answers.append(e.kind)
        t1, t2 = threading.Thread(target=cross, args=(a, b)), threading.Thread(target=cross, args=(b, a))
        t1.start()
        t2.start()
        t1.join(30)
        t2.join(30)
        self.assertEqual((t1.is_alive(), t2.is_alive(), answers), (False, False, ['exists', 'exists']))   # both refused, neither waited for the other


    def test_the_two_stores_are_locked_in_one_order_whichever_way_the_copy_goes(self):
        order = []
        real = appdata.store_lock

        import contextlib

        @contextlib.contextmanager
        def seen(store, **kw):
            order.append(str(store))
            with real(store, **kw):
                yield
        a, b = self.root / 'A' / BUNDLE, self.root / 'B' / BUNDLE
        seed(a)
        with mock.patch.object(appdata, 'store_lock', seen):
            appdata.fork(a, b)
            forward = list(order)
            order.clear()
            shutil_rmtree = __import__('shutil').rmtree
            shutil_rmtree(b)
            seed(b)
            shutil_rmtree(a)
            appdata.fork(b, a)
        self.assertEqual(forward, order)
        self.assertEqual(forward, sorted(forward))


class Command(unittest.TestCase):
    """`up --from` takes a saved snapshot only: another device's data is copied by `fork` (DESIGN-multidev, one right way)"""
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        patches = [mock.patch.object(F, 'APP_DATA', self.root), mock.patch.object(F, '_DEV_ARG', 'a-s1'),
                   mock.patch.object(F, 'DEVICE', 'a-s1'),
                   mock.patch.object(F, 'AGENT_ROOT', self.root / 'agent'), mock.patch.object(F, 'live_sessions', lambda: self.live)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.live = []
        self.source = self.root / 'default' / BUNDLE
        seed(self.source)
        self.store = F.app_data_store(BUNDLE)

    def fork(self, source='default', limit=None):
        return F.app_data_fork(source, self.store, BUNDLE, limit)

    def test_another_device_is_never_a_source_and_the_refusal_names_fork(self):
        for source in ('default', 'a-s2'):
            with self.assertRaises(F.Fail) as caught:
                self.fork(source)
            self.assertEqual(caught.exception.kind, 'not-found')
            self.assertIn('fork', caught.exception.extra['hint'])
        self.assertFalse((self.store / 'home').exists())
        self.assertTrue((self.source / 'home').is_dir())   # the other device's data is untouched

    def test_a_device_keeps_its_own_name_as_its_data_key(self):
        self.assertEqual(F.app_data_device('d2'), 'd2')
        self.assertEqual(F.app_data_device(None), 'default')
        self.assertEqual(F.app_data_device(), 'a-s1')

    def home(self, variant: str | None, **options: object) -> Path:
        """where an `up` with VARIANT keeps the app's data, as the launch itself asks"""
        kept = up_effects.kept_home(argparse.Namespace(**options), F, {  # ty: ignore[invalid-argument-type]
            'app': {'bundle_id': BUNDLE}, 'variant': variant})
        return cast('Path', kept)   # None: it keeps nothing

    def test_what_a_later_ios_saves_never_touches_the_home_of_the_default_one(self) -> None:
        """An iOS brings the keychain up to itself, and an older one throws the whole of it away: `up APP --runtime 27.2` and `up APP` on
        one device each have a home, and neither start finds or replaces what the other saved."""
        mine, later = self.home('lean'), self.home('lean+' + IOS27)
        self.assertEqual((mine, later), (self.store, self.root / 'a-s1.ios-27.2' / BUNDLE))
        self.assertEqual((self.home(None), self.home(IOS27, ephemeral=True)), (mine, None))
        seed(mine)
        before = digest(mine)
        prefix = Path(tempfile.mkdtemp(prefix='dn-', dir=F.R))   # a phone's folder lies in the state
        (prefix / 'Users/runner/Library/Keychains').mkdir(parents=True)
        (prefix / 'Users/runner/Library/Keychains/keychain-2.db').write_bytes(b'27')
        (prefix / '.frostline-appdata.json').write_text('{"restore": "none saved"}')
        self.assertTrue(appdata.save(prefix, later)['saved'])
        self.assertEqual(digest(mine), before)
        self.assertEqual((later / 'home/Library/Keychains/keychain-2.db').read_bytes(), b'27')
        F.app_data_clear(later)   # up --clear-state --runtime 27.2
        self.assertEqual((digest(mine), later.exists()), (before, False))

    def test_every_part_that_looks_for_a_home_says_for_which_ios(self) -> None:
        """A place that leaves it out reads or erases what the app saved on the default iOS, and nobody hears of it."""
        asked, silent = 0, []
        for path in sorted(Path(F.__file__).parent.rglob('*.py')):
            text = path.read_text() if 'tests' not in path.parts else ''
            for call in ast.walk(ast.parse(text if 'app_data_' in text else '')):
                if not isinstance(call, ast.Call) or getattr(call.func, 'attr', getattr(call.func, 'id', '')) not in ('app_data_store', 'app_data_key'):
                    continue
                asked += 1
                if len(call.args) < 3 and 'variant' not in [k.arg for k in call.keywords]:
                    silent.append(ast.unparse(call))
        # the first only asks whether the name is one that can have a home; the second hands on what it was given itself
        self.assertEqual(sorted(silent), ['app_data_key(device or \'__current__\', variant)', 'app_data_store(bundle)'])
        self.assertGreaterEqual(asked, 8)

    def test_the_host_shows_a_phone_the_home_of_its_ios(self) -> None:
        self.assertIsNotNone(frostline_mount.appdata_entry(str(self.home(IOS27).relative_to(self.root))))

    def test_a_snapshot_goes_to_the_ios_that_saved_it_or_a_later_one(self) -> None:
        kept = mock.patch.object(F, '_snapshot_member_dir', lambda: self.root / 'snapshots')
        kept.start()
        self.addCleanup(kept.stop)

        def snapshot(name: str, key: str) -> None:
            path = F._snapshot_path(name)
            seed(path)
            (path / 'meta.json').write_text(json.dumps({'snapshot_bundle': BUNDLE, 'forked_from': key}))
        snapshot('old', 'default')
        snapshot('new', 'default.ios-27.2')
        later = self.home(IOS27)
        self.assertTrue(F.app_data_fork('old', later, BUNDLE)['files'])
        F.app_data_clear(later)
        self.assertTrue(F.app_data_fork('new', later, BUNDLE)['files'])
        with self.assertRaises(F.Fail) as caught:
            self.fork('new')
        self.assertEqual((caught.exception.kind, self.store.exists()), ('usage', False))
        self.assertIn('up com.example.app --from new --runtime 27.2', str(caught.exception.extra['next']))

    def test_the_options_exist_for_the_cli_and_for_mcp(self):
        args = F.parser().parse_args(['up', 'Hello', '--from', 'signed-in'])
        self.assertEqual(args.from_device, 'signed-in')
        with self.assertRaises(SystemExit):   # SURFACE-V2 census: the copy limit is not an option
            F.parser().parse_args(['up', 'Hello', '--from', 'a-s1', '--from-limit-mib', '64'])


if __name__ == '__main__':
    unittest.main()
