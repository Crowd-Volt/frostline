"""R13 piece 3: `up --from DEVICE` starts a device with a copy of another stopped device's saved app data of the app being launched (one login
serves N agents). Copy-on-write where the filesystem has it, a plain copy otherwise, a size cap, never an overwrite, only the caller's own devices.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_app_data_fork"""
from _scratch import scratch_dir
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-adfork-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import appdata  # noqa: E402
import frostline as F  # noqa: E402
import frostline_users as U  # noqa: E402
sys.argv = _argv

BUNDLE = 'com.example.app'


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
        import subprocess
        real_run = subprocess.run
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd[2])
            if cmd[2] == '--reflink=always':
                return subprocess.CompletedProcess(cmd, 1, b'', b'failed to clone')
            return real_run(cmd, **kw)
        with mock.patch('subprocess.run', fake):
            out = appdata.fork(self.src, self.dst)
        self.assertEqual((out['method'], calls), ('copy', ['--reflink=always', '--reflink=never']))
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
        def seen(store):
            order.append(str(store))
            with real(store):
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
    """`up --from` as the service decides it: the caller's own devices only, a stopped source, an empty target"""
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        patches = [mock.patch.object(F, 'APP_DATA', self.root), mock.patch.object(F, 'MULTI', True), mock.patch.object(F, 'CALLER', 'bob'),
                   mock.patch.object(F, 'DEVICE', 'a-s1'), mock.patch.object(F, 'OWNER_FORCE', False),
                   mock.patch.object(F, 'AGENT_ROOT', self.root / 'agent'), mock.patch.object(F, 'live_sessions', lambda: self.live),
                   mock.patch.object(U, 'members', lambda: ['bob', 'alice']), mock.patch.object(U, 'is_admin', lambda u: False)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.live = []
        self.source = self.root / '@bob' / BUNDLE
        seed(self.source)
        self.store = F.app_data_store(BUNDLE)

    def fork(self, source='bob', limit=None):
        return F.app_data_fork(source, self.store, BUNDLE, limit)

    def test_a_session_device_starts_with_the_logged_in_data_of_the_default_device(self):
        self.assertEqual(self.store, self.root / '@bob@a-s1' / BUNDLE)
        out = self.fork()
        self.assertEqual((out['device'], out['bytes'] > 0), ('bob', True))
        self.assertEqual(digest(self.store / 'home'), digest(self.source / 'home'))
        other = self.root / '@bob@a-s2' / BUNDLE
        with mock.patch.object(F, 'DEVICE', 'a-s2'):
            F.app_data_fork('a-s1', other, BUNDLE)   # forks of forks work: every device of the account is a source
        self.assertEqual(digest(other / 'home'), digest(self.source / 'home'))

    def test_a_running_source_is_refused_with_the_command_that_stops_it(self):
        self.live = [(Path('x'), {'id': 's9', 'app_data': {'store': str(self.source)}})]
        with self.assertRaises(F.Fail) as caught:
            self.fork()
        self.assertEqual(caught.exception.kind, 'busy')
        self.assertIn('frostline --device bob down', caught.exception.extra['next'])
        self.assertFalse((self.store / 'home').exists())

    def test_only_the_callers_own_data_can_be_a_source(self):
        seed(self.root / '@alice' / BUNDLE)
        with self.assertRaises(F.Fail) as caught:
            self.fork('alice')   # the key carries the account: '@bob@alice' is bob's, and empty
        self.assertEqual(caught.exception.kind, 'not-found')
        self.assertFalse((self.store / 'home').exists())

    def test_the_target_is_never_overwritten_and_the_device_is_not_its_own_source(self):
        self.fork()
        with self.assertRaises(F.Fail) as caught:
            self.fork()
        self.assertEqual(caught.exception.kind, 'usage')
        self.assertIn('never overwrites', caught.exception.message)
        with self.assertRaises(F.Fail) as caught:
            self.fork('a-s1')
        self.assertIn('another device', caught.exception.message)
        for bad in ('auto', '../x', 'a b'):
            with self.assertRaises(F.Fail):
                self.fork(bad)

    def test_the_size_cap_refuses_before_anything_is_copied(self):
        with self.assertRaises(F.Fail) as caught:
            F.app_data_fork('bob', self.store, BUNDLE, 0.0001)   # 104 bytes
        self.assertEqual(caught.exception.kind, 'usage')
        self.assertIn('--from-limit-mib', caught.exception.extra['next'])
        self.assertFalse((self.store / 'home').exists())

    def test_the_key_of_another_device_is_the_callers_and_a_solo_box_keeps_its_device_names(self):
        self.assertEqual(F.app_data_device('bob'), '@bob')
        self.assertEqual(F.app_data_device('a-s2'), '@bob@a-s2')
        self.assertEqual(F.app_data_device(), '@bob@a-s1')
        with mock.patch.object(F, 'MULTI', False):
            self.assertEqual(F.app_data_device('d2'), 'd2')
            self.assertEqual(F.app_data_device(None), 'default')

    def test_the_options_exist_for_the_cli_and_for_mcp(self):
        args = F.parser().parse_args(['up', 'Hello', '--from', 'a-s1', '--from-limit-mib', '64'])
        self.assertEqual((args.from_device, args.from_limit_mib), ('a-s1', 64))
        import frostline_mcp as MCP
        self.assertEqual(MCP.argv_for('up', {'app': 'Hello', 'from': 'a-s1'}), ['up', 'Hello', '--from=a-s1'])


if __name__ == '__main__':
    unittest.main()
