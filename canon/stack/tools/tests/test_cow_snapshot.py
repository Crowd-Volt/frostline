"""App-data snapshot security, consistency and clone-mode coverage."""

import concurrent.futures
import errno
import json
import multiprocessing
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from test_app_data_fork import BUNDLE, F, appdata, seed
import frostline_cow as cow
import frostline_gc as GC

# The check of record runs under the labs' umask (002). These tests never force one: a test that needs a mask sets its own.


def _xattrs_work(directory):
    probe = tempfile.NamedTemporaryFile(dir=directory)
    try:
        os.setxattr(probe.name, 'user.probe', b'1')
        return True
    except OSError:
        return False
    finally:
        probe.close()


def _unsupported(*args):
    raise OSError(errno.EOPNOTSUPP, 'unsupported')


class CloneTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.source = self.root / 'source'
        self.target = self.root / 'target'
        seed(self.source)
        self.login = Path('home/Documents/login.json')

    def test_ficlone_each_file_and_preserves_metadata(self):
        source = self.source / self.login
        os.utime(source, ns=(1234567890000000000, 1234567890123456789))
        info = source.stat()

        def ioctl(dst, request, src):
            self.assertEqual(request, 0x40049409)
            self.assertNotEqual(os.fstat(src).st_ino, os.fstat(dst).st_ino)
            os.write(dst, os.pread(src, os.fstat(src).st_size, 0))

        with mock.patch.object(cow.fcntl, 'ioctl', side_effect=ioctl) as clone:
            result = appdata.fork(self.source, self.target)
        self.assertEqual((result['clone_mode'], clone.call_count, result['files']), ('reflink', 3, 4))
        self.assertGreater(result['ms'], 0)
        restored = (self.target / self.login).stat()
        self.assertEqual((restored.st_mode, restored.st_atime_ns, restored.st_mtime_ns),
                         (info.st_mode, info.st_atime_ns, info.st_mtime_ns))

    def test_copy_file_range_then_buffered_continues_at_partial_offsets(self):
        def copy(src, dst, count):
            return os.write(dst, os.read(src, count))

        with (mock.patch.object(cow.fcntl, 'ioctl', side_effect=_unsupported),
              mock.patch.object(cow.os, 'copy_file_range', side_effect=copy)):
            self.assertEqual(appdata.fork(self.source, self.target)['clone_mode'], 'copy_file_range')

        def partial_copy(src, dst, count):
            if os.lseek(src, 0, os.SEEK_CUR):
                return _unsupported()
            return copy(src, dst, min(count, 3))

        other = self.root / 'other'
        with (mock.patch.object(cow.fcntl, 'ioctl', side_effect=_unsupported),
              mock.patch.object(cow.os, 'copy_file_range', side_effect=partial_copy)):
            self.assertEqual(appdata.fork(self.source, other)['clone_mode'], 'copy')
        self.assertEqual((other / self.login).read_bytes(), (self.source / self.login).read_bytes())

    def test_refuses_absolute_parent_and_chained_escape(self):
        home = self.source / 'home'
        for path, value in [('escape', '/etc/passwd'), ('escape', '../outside'), ('Documents/escape', '../dirlink/../outside')]:
            with self.subTest(path=path, value=value):
                (home / 'dirlink').symlink_to('.')
                link = home / path
                link.symlink_to(value)
                with self.assertRaisesRegex(appdata.ForkError, 'symlink'):
                    appdata.fork(self.source, self.target)
                self.assertFalse(self.target.exists())
                link.unlink()
                (home / 'dirlink').unlink()

    def test_runtime_var_link_is_omitted_and_cannot_be_used_by_snapshot_links(self):
        home = self.source / 'home'
        (home / 'var').symlink_to('../../shared-resources/var')
        appdata.fork(self.source, self.target)
        self.assertFalse((self.target / 'home/var').is_symlink())
        (home / 'alias').symlink_to('var/cache')
        with self.assertRaisesRegex(appdata.ForkError, 'launch-local var'):
            appdata.fork(self.source, self.root / 'other')

    def test_refuses_fifo_and_source_root_symlink(self):
        fifo = self.source / 'home/fifo'
        os.mkfifo(fifo)
        with self.assertRaisesRegex(appdata.ForkError, 'special file'):
            appdata.fork(self.source, self.target)
        fifo.unlink()
        home = self.source / 'home'
        home.rename(self.root / 'outside')
        home.symlink_to(self.root / 'outside', target_is_directory=True)
        with self.assertRaises(appdata.ForkError):
            appdata.fork(self.source, self.target)
        self.assertFalse(self.target.exists())

    def test_failed_clone_keeps_old_state_and_cleans_the_stage(self):
        self.target.mkdir()
        complete = cow._transfer
        calls = 0

        def fail_after_first(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError(errno.EIO, 'injected error')
            return complete(*args)

        with mock.patch.object(cow, '_transfer', side_effect=fail_after_first):
            with self.assertRaisesRegex(appdata.ForkError, 'injected error'):
                appdata.fork(self.source, self.target)
        self.assertEqual(list(self.target.iterdir()), [])
        self.assertFalse(self.target.with_name('.target.fork-new').exists())
        self.assertEqual(calls, 2)
        appdata.fork(self.source, self.target)
        with self.assertRaises(appdata.ForkError):
            appdata.fork(self.source, self.target)
        self.assertEqual((self.target / self.login).read_bytes(), (self.source / self.login).read_bytes())

    # ---- extended attributes (review finding 1)

    @unittest.skipUnless(_xattrs_work(tempfile.gettempdir()), 'the scratch filesystem keeps no user xattrs')
    def test_user_xattrs_are_copied_on_files_directories_and_the_root(self):
        home = self.source / 'home'
        names = {'user.com.apple.containermanager.uuid': b'8A1F', 'user.com.apple.TextEncoding': b'utf-8;134217984',
                 'user.com.apple.metadata:com_apple_backup_excludeItem': b'com.apple.backupd\0'}
        targets = [home, home / 'Documents', home / self.login.relative_to('home')]
        for target in targets:
            for name, value in names.items():
                os.setxattr(target, name, value)
        result = appdata.fork(self.source, self.target)
        for target in targets:
            clone = self.target / 'home' / target.relative_to(home)
            self.assertEqual({n: os.getxattr(clone, n) for n in os.listxattr(clone)}, names, clone)
        self.assertEqual((result['xattrs'], result['xattrs_dropped']), (9, 0))
        self.assertFalse(any(os.listxattr(self.target / 'home/Library')))   # nothing invented on the others

    def test_only_user_xattrs_travel_and_the_rest_is_counted(self):
        real = os.listxattr
        sets = []

        def listing(target, *args, **kwargs):
            names = real(target, *args, **kwargs)
            if isinstance(target, int) and stat.S_ISREG(os.fstat(target).st_mode):
                return names + ['security.capability', 'system.posix_acl_access', 'trusted.overlay.x', 'user.keep']
            return names

        with (mock.patch.object(cow.os, 'listxattr', side_effect=listing),
              mock.patch.object(cow.os, 'getxattr', side_effect=lambda *a, **k: b'v'),
              mock.patch.object(cow.os, 'setxattr', side_effect=lambda *a, **k: sets.append(a[1]))):
            result = appdata.fork(self.source, self.target)
        self.assertEqual(set(sets), {'user.keep'})
        self.assertEqual((result['xattrs'], result['xattrs_skipped'], result['xattrs_dropped']), (3, 9, 0))

    def test_a_destination_that_refuses_user_xattrs_is_counted_never_silent_or_fatal(self):
        def refuse(*args, **kwargs):
            raise OSError(errno.ENOTSUP, 'no user xattrs here')

        with (mock.patch.object(cow.os, 'listxattr', side_effect=lambda *a, **k: ['user.a']),
              mock.patch.object(cow.os, 'getxattr', side_effect=lambda *a, **k: b'v'),
              mock.patch.object(cow.os, 'setxattr', side_effect=refuse)):
            result = appdata.fork(self.source, self.target)
        self.assertEqual((result['xattrs'], result['xattrs_dropped'] > 0), (0, True))
        self.assertTrue((self.target / self.login).is_file())
        with (mock.patch.object(cow.os, 'listxattr', side_effect=lambda *a, **k: ['user.a']),
              mock.patch.object(cow.os, 'getxattr', side_effect=lambda *a, **k: b'v'),
              mock.patch.object(cow.os, 'setxattr', side_effect=OSError(errno.EIO, 'disk'))):
            with self.assertRaisesRegex(appdata.ForkError, 'disk'):
                appdata.fork(self.source, self.root / 'other')
        self.assertFalse((self.root / 'other').exists())

    @unittest.skipUnless(_xattrs_work(tempfile.gettempdir()), 'the scratch filesystem keeps no user xattrs')
    def test_xattrs_land_on_a_read_only_source_file_and_directory(self):
        file = self.source / self.login
        folder = self.source / 'home/Documents'
        os.setxattr(file, 'user.k', b'1')
        os.setxattr(folder, 'user.k', b'2')
        os.chmod(file, 0o444)
        os.chmod(folder, 0o555)
        self.addCleanup(os.chmod, folder, 0o755)
        appdata.fork(self.source, self.target)
        self.addCleanup(os.chmod, self.target / 'home/Documents', 0o755)
        self.assertEqual(os.getxattr(self.target / self.login, 'user.k'), b'1')
        self.assertEqual(os.getxattr(self.target / 'home/Documents', 'user.k'), b'2')
        self.assertEqual(stat.S_IMODE((self.target / self.login).stat().st_mode), 0o444)

    # ---- the O_PATH swap guard, privilege bits and the caller's umask (review: test gaps)

    def _swap_entry_before_open(self, name, make):
        real = cow._clone_file

        def swapped(parent, entry, dst, counts, limit):
            if entry == name:   # scandir saw a regular file; by now another process replaced it
                os.unlink(entry, dir_fd=parent)
                make(parent, entry)
            return real(parent, entry, dst, counts, limit)

        return mock.patch.object(cow, '_clone_file', side_effect=swapped)

    def test_a_file_swapped_for_a_fifo_between_scan_and_open_is_refused_without_opening_it(self):
        def make_fifo(parent, entry):
            os.mkfifo(entry, dir_fd=parent)
            # a writer held open, so that a guard that failed would be seen as an I/O open here instead of hanging the check
            self.addCleanup(os.close, os.open(entry, os.O_RDWR | os.O_NONBLOCK, dir_fd=parent))

        with self._swap_entry_before_open('login.json', make_fifo):
            real = cow._transfer

            def transfer(src, dst, size):
                if stat.S_ISFIFO(os.fstat(src).st_mode):
                    raise AssertionError('opened a swapped entry for I/O')
                return real(src, dst, size)

            with mock.patch.object(cow, '_transfer', side_effect=transfer):
                with self.assertRaisesRegex(appdata.ForkError, 'changed type: login.json'):
                    appdata.fork(self.source, self.target)   # a blocking open of the FIFO would hang here
        self.assertFalse(self.target.exists())
        self.assertFalse(self.target.with_name('.target.fork-new').exists())

    def test_a_file_swapped_for_a_symlink_to_a_secret_is_never_followed(self):
        secret = self.root / 'secret.txt'
        secret.write_text('outside the saved data')
        with self._swap_entry_before_open('login.json', lambda parent, entry: os.symlink(secret, entry, dir_fd=parent)):
            with self.assertRaisesRegex(appdata.ForkError, 'changed type: login.json'):
                appdata.fork(self.source, self.target)
        self.assertFalse(self.target.exists())

    def test_setuid_setgid_are_stripped_and_sticky_and_ordinary_bits_stay(self):
        script = self.source / 'home/Documents/tool'
        script.write_text('#!/bin/sh\n')
        os.chmod(script, 0o6755)
        shared = self.source / 'home/Documents/shared'
        shared.mkdir()
        os.chmod(shared, 0o3777)
        appdata.fork(self.source, self.target)
        self.assertEqual(stat.S_IMODE((self.target / 'home/Documents/tool').stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE((self.target / 'home/Documents/shared').stat().st_mode), 0o1777)

    def test_modes_do_not_depend_on_the_callers_umask_and_never_widen(self):
        private = self.source / 'home/Documents/private.db'
        private.write_bytes(b'p')
        os.chmod(private, 0o600)
        for mask in (0o002, 0o022, 0o077, 0o000):
            with self.subTest(umask=oct(mask)):
                old = os.umask(mask)
                try:
                    target = self.root / ('fork%03o' % mask)
                    appdata.fork(self.source, target)
                finally:
                    os.umask(old)
                for rel in ('home/Documents/private.db', 'home/Documents/login.json', 'home/Documents', 'home'):
                    self.assertEqual(stat.S_IMODE((target / rel).stat().st_mode), stat.S_IMODE((self.source / rel).stat().st_mode), rel)

    def test_a_cloned_file_is_private_until_its_own_mode_is_applied(self):
        seen = []
        real = cow._transfer

        def watch(src, dst, size):
            seen.append(stat.S_IMODE(os.fstat(dst).st_mode))
            return real(src, dst, size)

        old = os.umask(0o000)
        try:
            with mock.patch.object(cow, '_transfer', side_effect=watch):
                appdata.fork(self.source, self.target)
        finally:
            os.umask(old)
        self.assertTrue(seen)
        self.assertEqual(set(seen), {0o600})

    # ---- symlink policy (review finding 2), shaped like the 139 real homes scanned on the main lab and lab 3

    def test_real_home_link_shapes_are_cloned_verbatim(self):
        home = self.source / 'home'
        group = home / 'Library/Group Containers/group.com.example.shared'
        group.mkdir(parents=True)
        (group / 'state.db').write_bytes(b'db')
        (home / 'Containers/Shared/AppGroup').mkdir(parents=True)
        uuid = home / 'Containers/Shared/AppGroup/BB30FF26-3E52-596D-A640-B51B20DD538E'
        uuid.symlink_to('../../../Library/Group Containers/group.com.example.shared')   # 25 of 30 real group links
        fileprovider = home / 'Library/Group Containers/group.com.apple.FileProvider.LocalStorage'
        fileprovider.symlink_to('../../Containers/Shared/AppGroup/BB30FF26-3E52-596D-A640-B51B20DD538E')   # 78 homes
        (home / 'var').symlink_to('../../shared-resources/var')   # 117 homes: omitted, the runner makes it
        base = '/Volumes/SystemRoot/run/ios-linux-lab-1000/fl420/state/frostline-apps/vs-code-b911f0d2c553/expanded/CodeUI.app/ClangLib/usr'
        (home / 'Library/usr').symlink_to(base + '/share')   # VS Code: 3 of the 5 absolute links in 139 homes
        (home / 'Library/usr-include').symlink_to(base + '/include')
        result = appdata.fork(self.source, self.target)
        self.assertEqual(os.readlink(self.target / 'home/Library/usr'), base + '/share')
        self.assertEqual(os.readlink(self.target / 'home' / uuid.relative_to(home)), '../../../Library/Group Containers/group.com.example.shared')
        self.assertFalse((self.target / 'home/var').exists() or (self.target / 'home/var').is_symlink())
        self.assertEqual((self.target / 'home' / uuid.relative_to(home) / 'state.db').read_bytes(), b'db')
        self.assertGreaterEqual(result['files'], 7)

    def test_absolute_links_stay_refused_unless_they_name_the_guests_host_root(self):
        home = self.source / 'home'
        for value in ('/etc/passwd', '/home/user/.ssh', '/proc/self/root', '/Volumes', '/Volumes/SystemRoot', '/Volumes/SystemRoot/',
                      '/Volumes/SystemRootEvil/x', '/Volumes/SystemRoot/../etc/passwd', '/Volumes/SystemRoot/a/../../b', '//etc/passwd'):
            with self.subTest(value=value):
                (home / 'escape').symlink_to(value)
                with self.assertRaisesRegex(appdata.ForkError, 'unsafe symlink|escapes'):
                    appdata.fork(self.source, self.target)
                self.assertFalse(self.target.exists())
                (home / 'escape').unlink()

    def test_a_relative_link_through_a_guest_host_link_is_one_hop_to_nowhere_on_the_host(self):
        home = self.source / 'home'
        (home / 'host').symlink_to('/Volumes/SystemRoot/etc')
        (home / 'viaHost').symlink_to('host/passwd')   # resolves in the guest's host root: still no host path is followed here
        appdata.fork(self.source, self.target)
        self.assertEqual(os.readlink(self.target / 'home/viaHost'), 'host/passwd')

    def test_a_relative_link_that_climbs_out_through_a_real_looking_chain_is_still_refused(self):
        home = self.source / 'home'
        (home / 'Documents/up').symlink_to('..')
        (home / 'Documents/up2').symlink_to('up/..')   # up -> home, up/.. -> above home
        with self.assertRaisesRegex(appdata.ForkError, 'escapes'):
            appdata.fork(self.source, self.target)

    # ---- lower-severity items of the review

    def test_a_tree_nested_beyond_the_bound_is_a_clean_refusal_not_a_recursion_error(self):
        deep = self.source / 'home'
        for _ in range(cow.MAX_DEPTH + 5):
            deep = deep / 'd'
        deep.mkdir(parents=True)
        with self.assertRaisesRegex(appdata.ForkError, 'nests deeper'):
            appdata.fork(self.source, self.target)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.target.with_name('.target.fork-new').exists())

    def test_an_empty_home_does_not_claim_a_reflink(self):
        shutil.rmtree(self.source / 'home')
        (self.source / 'home').mkdir()
        self.assertEqual(appdata.fork(self.source, self.target)['clone_mode'], 'empty')

    def test_a_stray_file_in_an_unsaved_target_is_not_saved_data_but_a_saved_home_is(self):
        self.target.mkdir()
        (self.target / 'meta.json').write_text('{}')
        appdata.fork(self.source, self.target)   # the leftover is moved aside, never merged into the clone
        self.assertEqual((self.target / self.login).read_bytes(), (self.source / self.login).read_bytes())
        self.assertFalse(self.target.with_name('.target.fork-old').exists())
        with self.assertRaisesRegex(appdata.ForkError, 'already has saved data'):
            appdata.fork(self.source, self.target)

    def test_replace_swaps_atomically_and_a_failed_replace_keeps_the_old_data(self):
        appdata.fork(self.source, self.target, snapshot_bundle=BUNDLE)
        (self.source / self.login).write_text('{"token": "newer"}')
        with mock.patch.object(cow, '_transfer', side_effect=OSError(errno.EIO, 'injected')):
            with self.assertRaisesRegex(appdata.ForkError, 'injected'):
                appdata.fork(self.source, self.target, snapshot_bundle=BUNDLE, replace=True)
        self.assertEqual((self.target / self.login).read_text(), '{"token": "t-123"}')
        real_rename = os.rename

        def rename(src, dst, *args, **kwargs):
            if str(src).endswith('.target.fork-new'):   # the swap itself fails after the old data was moved aside
                raise OSError(errno.EIO, 'injected at the swap')
            return real_rename(src, dst, *args, **kwargs)

        with mock.patch.object(appdata.os, 'rename', side_effect=rename):
            with self.assertRaisesRegex(appdata.ForkError, 'injected at the swap'):
                appdata.fork(self.source, self.target, snapshot_bundle=BUNDLE, replace=True)
        self.assertEqual((self.target / self.login).read_text(), '{"token": "t-123"}')
        self.assertTrue((self.target / 'meta.json').is_file())
        appdata.fork(self.source, self.target, snapshot_bundle=BUNDLE, replace=True)
        self.assertEqual((self.target / self.login).read_text(), '{"token": "newer"}')
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.name.startswith('.') and not p.name.endswith('.lock')), [])

    def test_ten_readers_can_clone_one_snapshot_and_writes_are_isolated(self):
        snapshot = self.root / 'snapshot'
        appdata.fork(self.source, snapshot, snapshot_bundle=BUNDLE)
        targets = [self.root / ('fork%d' % i) for i in range(10)]
        expected = (snapshot / self.login).read_bytes()
        clone_tree = cow.clone_tree
        cloning = threading.Barrier(len(targets))

        def run_clone(*args):
            cloning.wait(timeout=10)
            return clone_tree(*args)

        with (mock.patch.object(cow, 'clone_tree', side_effect=run_clone),
              concurrent.futures.ThreadPoolExecutor(max_workers=len(targets)) as pool):
            receipts = list(pool.map(lambda target: appdata.fork(snapshot, target), targets))
        self.assertEqual(len(receipts), len(targets))
        (targets[0] / self.login).write_bytes(b'fork-only')
        for target in [snapshot, self.source, *targets[1:]]:
            self.assertEqual((target / self.login).read_bytes(), expected)


class SnapshotCommand(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        patches = {'APP_DATA': root / 'appdata', 'MULTI': True, 'CALLER': 'bob', 'DEVICE': 'bob',
                   'OWNER_FORCE': False, 'AGENT_ROOT': root / 'agent', 'LAUNCH_LOCK': root / 'launch.lock',
                   'live_sessions': lambda: [], '_resolve_caller_app': lambda a, name: None}
        for attr, value in patches.items():
            patch = mock.patch.object(F, attr, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.source = F.app_data_store(BUNDLE)
        seed(self.source)

    def snapshot(self, *args):
        return F.cmd_snapshot(F.parser().parse_args(['snapshot', *args]))

    def test_solo_restore_retries_a_transient_host_lock(self) -> None:
        with mock.patch.object(F, 'MULTI', False):
            source = F.app_data_store(BUNDLE)
            seed(source)
            self.snapshot('save', 'login', BUNDLE)
            source.rename(source.with_name('before-restore'))
            with F.LAUNCH_LOCK.open('a') as held:
                F.fcntl.flock(held, F.fcntl.LOCK_EX)
                with mock.patch.object(F.time, 'sleep', side_effect=lambda _: F.fcntl.flock(held, F.fcntl.LOCK_UN)) as wait:
                    restored = self.snapshot('restore', 'login')
        self.assertTrue(restored['ok'])
        wait.assert_called_once()

    def test_snapshot_commands_and_up_source_share_receipts(self):
        saved = self.snapshot('save', 'login', BUNDLE)
        self.assertEqual((saved['action'], saved['snapshot'], saved['bundle_id']), ('save', 'login', BUNDLE))
        args = F.parser().parse_args(['up', '--from', 'login'])
        self.assertEqual(args.from_device, 'login')
        with mock.patch.object(F.H, 'list_apps', return_value=[{'name': 'bob/Demo', 'bundle_id': BUNDLE, 'owner': 'bob'}]):
            self.assertEqual(F._snapshot_app_target(args.from_device), 'bob/Demo')
        with mock.patch.object(F, 'DEVICE', 'a-s1'):
            restored = self.snapshot('restore', 'login')
            self.assertEqual(restored['clone_mode'], saved['clone_mode'])
            self.assertEqual(restored['files'], saved['files'])
        with mock.patch.object(F, 'DEVICE', 'a-s2'):
            out = F.app_data_fork(args.from_device, F.app_data_store(BUNDLE), BUNDLE)
            self.assertEqual(out['snapshot'], 'login')
            with self.assertRaisesRegex(F.Fail, 'belongs to'):
                F.app_data_fork('login', F.app_data_store('com.other'), 'com.other')

    def test_snapshots_are_private_and_never_replaced(self):
        self.snapshot('save', 'login', BUNDLE)
        with self.assertRaisesRegex(F.Fail, 'already exists'):
            self.snapshot('save', 'login', BUNDLE)
        with mock.patch.object(F, 'CALLER', 'alice'):
            with self.assertRaisesRegex(F.Fail, 'no snapshot'):
                self.snapshot('restore', 'login')
        with self.assertRaisesRegex(F.Fail, 'snapshot names'):
            self.snapshot('restore', '../login')


    # ---- lifecycle (review finding 3)

    def _resave(self, text):
        (self.source / 'home/Documents/login.json').write_text(text)

    def test_list_shows_only_the_callers_snapshots_with_the_quota(self):
        self.assertEqual(self.snapshot('list')['snapshots'], [])
        self.snapshot('save', 'login', BUNDLE)
        self.snapshot('save', 'other-login', BUNDLE)
        listing = self.snapshot('list')
        self.assertEqual([(r['name'], r['bundle_id']) for r in listing['snapshots']], [('login', BUNDLE), ('other-login', BUNDLE)])
        self.assertEqual((listing['count'], listing['quota']['max_count'], listing['quota']['max_mib']), (2, 16, 8192))
        self.assertEqual(listing['bytes'], sum(r['bytes'] for r in listing['snapshots']))
        self.assertGreater(listing['snapshots'][0]['bytes'], 0)
        with mock.patch.object(F, 'CALLER', 'alice'):
            self.assertEqual(self.snapshot('list')['snapshots'], [])
            with self.assertRaisesRegex(F.Fail, 'no snapshot'):
                self.snapshot('rm', 'login')
        self.assertEqual(self.snapshot('list')['count'], 2)   # alice's rm touched nothing of bob's

    def test_rm_removes_one_snapshot_even_with_a_read_only_directory_and_frees_the_name(self):
        self.snapshot('save', 'login', BUNDLE)
        folder = F._snapshot_path('login') / 'home/Documents'
        os.chmod(folder, 0o555)
        out = self.snapshot('rm', 'login')
        self.assertEqual((out['removed'], out['count']), ('login', 0))
        self.assertFalse(F._snapshot_path('login').exists())
        self.assertEqual([p.name for p in F._snapshot_member_dir().iterdir() if not p.name.endswith('.lock')], [])
        with self.assertRaisesRegex(F.Fail, 'no snapshot'):
            self.snapshot('rm', 'login')
        self.snapshot('save', 'login', BUNDLE)   # the name is free again

    def test_save_refuses_to_overwrite_without_force_and_force_replaces_atomically(self):
        self.snapshot('save', 'login', BUNDLE)
        self._resave('{"token": "second"}')
        with self.assertRaises(F.Fail) as refused:
            self.snapshot('save', 'login', BUNDLE)
        self.assertIn('--force', refused.exception.extra['next'])
        self.assertEqual((F._snapshot_path('login') / 'home/Documents/login.json').read_text(), '{"token": "t-123"}')
        with mock.patch.object(cow, '_transfer', side_effect=OSError(errno.EIO, 'injected')):
            with self.assertRaisesRegex(F.Fail, 'injected'):
                self.snapshot('save', 'login', BUNDLE, '--force')
        self.assertEqual((F._snapshot_path('login') / 'home/Documents/login.json').read_text(), '{"token": "t-123"}')
        out = self.snapshot('save', 'login', BUNDLE, '--force')
        self.assertTrue(out['replaced'])
        self.assertEqual((F._snapshot_path('login') / 'home/Documents/login.json').read_text(), '{"token": "second"}')
        self.assertEqual(self.snapshot('list')['count'], 1)
        args = F.parser().parse_args(['snapshot', '--force', 'save', 'x', BUNDLE])   # the flag where the owner gate reads it too
        self.assertTrue(args.force)
        self.assertFalse(getattr(F.parser().parse_args(['snapshot', 'save', 'x', BUNDLE]), 'force', False))

    def test_the_count_quota_stops_the_next_save_and_a_replace_is_not_a_new_snapshot(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_SNAPSHOT_MAX_COUNT': '2'}):
            self.snapshot('save', 'a', BUNDLE)
            self.snapshot('save', 'b', BUNDLE)
            with self.assertRaises(F.Fail) as full:
                self.snapshot('save', 'c', BUNDLE)
            self.assertEqual(full.exception.kind, 'full')
            self.assertIn('snapshot rm', full.exception.extra['next'])
            self.snapshot('save', 'b', BUNDLE, '--force')   # replaces: still two
            self.assertEqual(self.snapshot('list')['count'], 2)
            self.snapshot('rm', 'a')
            self.snapshot('save', 'c', BUNDLE)
            self.assertEqual(self.snapshot('list')['quota']['used_count'], 2)
        with mock.patch.object(F, 'CALLER', 'alice'):   # the quota is the account's own
            self.assertEqual(self.snapshot('list')['count'], 0)

    def test_the_byte_quota_stops_a_save_part_way_and_leaves_nothing_behind(self):
        (self.source / 'home/Documents/big.bin').write_bytes(os.urandom(700 << 10))
        with mock.patch.dict(os.environ, {'FROSTLINE_SNAPSHOT_MAX_MIB': '1'}):
            self.snapshot('save', 'a', BUNDLE)
            with self.assertRaises(F.Fail) as full:
                self.snapshot('save', 'b', BUNDLE)
            self.assertEqual(full.exception.kind, 'full')
            self.assertIn('quota', full.exception.message)
            member = F._snapshot_member_dir()
            self.assertEqual([p.name for p in member.iterdir() if not p.name.endswith('.lock')], ['a'])
            self.assertEqual(self.snapshot('save', 'a', BUNDLE, '--force')['replaced'], True)   # its own bytes do not count against it
            self.snapshot('rm', 'a')
            self.assertEqual(self.snapshot('list')['bytes'], 0)

    def test_from_limit_zero_means_the_default_not_a_limit_of_zero_bytes(self):
        self.snapshot('save', 'login', BUNDLE)
        out = F._clone_app_data(F._snapshot_path('login'), self.root_of_target(), 0)
        self.assertGreater(out['files'], 0)

    def root_of_target(self):
        return F.APP_DATA / 'limit-zero' / BUNDLE

    # ---- gc knows the snapshot folder (review finding 3)

    def test_gc_lists_stale_snapshots_and_dead_stages_and_removes_only_what_it_may(self):
        self.snapshot('save', 'old-login', BUNDLE)
        self.snapshot('save', 'fresh', BUNDLE)
        member = F._snapshot_member_dir()
        meta = member / 'old-login/meta.json'
        record = json.loads(meta.read_text())
        record['forked_at'] = time.time() - 40 * 86400
        meta.write_text(json.dumps(record))
        dead = member / '.half.fork-new'
        (dead / 'home/ro').mkdir(parents=True)
        (dead / 'home/ro/f').write_text('x')
        os.chmod(dead / 'home/ro', 0o555)
        young = member / '.busy.fork-new'
        young.mkdir()
        old = time.time() - 3 * 3600
        os.utime(dead, (old, old))
        outsider = self.root_of_target().parent / 'elsewhere'
        outsider.mkdir(parents=True)
        (F.APP_DATA.parent / 'appdata-snapshots' / '@mallory').symlink_to(outsider, target_is_directory=True)
        root = F.APP_DATA.parent / 'appdata-snapshots'

        plan = GC.snapshots(root)
        self.assertEqual((plan['count'], plan['members']), (2, 1))
        self.assertEqual([(r['member'], r['name']) for r in plan['stale']], [('@bob', 'old-login')])
        self.assertEqual([r['path'] for r in plan['stages']], [str(dead)])
        self.assertTrue(dead.exists() and (member / 'old-login').exists())   # a plan removes nothing

        GC.snapshots(root, remove_stages=True)
        self.assertFalse(dead.exists())
        self.assertTrue(young.exists())
        self.assertTrue((member / 'old-login').exists())
        removed = GC.snapshots(root, remove_stale=True)
        self.assertEqual([r['removed'] for r in removed['stale']], [True])
        self.assertFalse((member / 'old-login').exists())
        self.assertTrue((member / 'fresh').exists())
        self.assertTrue(outsider.exists())

    def test_cmd_gc_dry_run_lists_stale_snapshots_and_yes_needs_the_snapshots_flag(self):
        self.snapshot('save', 'old-login', BUNDLE)
        member = F._snapshot_member_dir()   # this account's folder, whatever MULTI says below
        meta = member / 'old-login/meta.json'
        record = json.loads(meta.read_text())
        record['forked_at'] = time.time() - 40 * 86400
        meta.write_text(json.dumps(record))
        runs = F.APP_DATA.parent / 'runs'
        runs.mkdir(parents=True, exist_ok=True)
        with (mock.patch.object(F, 'RUNS', runs), mock.patch.object(F, 'R', F.APP_DATA.parent), mock.patch.object(F, 'MULTI', False),
              mock.patch.object(F, 'stored_sessions', lambda: {})):
            dry = F.cmd_gc(F.parser().parse_args(['gc', '--dry-run']))
            self.assertEqual([r['name'] for r in dry['snapshots']['stale']], ['old-login'])
            self.assertIn('--snapshots', dry['snapshots']['next'])
            F.cmd_gc(F.parser().parse_args(['gc', '--yes']))
            self.assertTrue((member / 'old-login').exists())   # a member's saved login needs the explicit flag
            F.cmd_gc(F.parser().parse_args(['gc', '--yes', '--snapshots']))
            self.assertFalse((member / 'old-login').exists())


def _batch(root, arm, run):
    source = root / 'snapshot'
    targets = [root / ('%s-%d-%02d' % (arm, run, i)) for i in range(10)]
    started = time.monotonic()
    with concurrent.futures.ProcessPoolExecutor(max_workers=10, mp_context=multiprocessing.get_context('fork')) as pool:
        receipts = list(pool.map(appdata.fork, [source] * len(targets), targets))
    elapsed = round((time.monotonic() - started) * 1000, 3)
    print(json.dumps({'arm': arm, 'run': run, 'forks': 10, 'wall_ms': elapsed,
                      'clone_modes': sorted({r['clone_mode'] for r in receipts}),
                      'bytes_per_fork': receipts[0]['bytes'], 'files_per_fork': receipts[0]['files'],
                      'per_fork_ms': [r['ms'] for r in receipts]}), flush=True)
    for target in targets:
        shutil.rmtree(target)


def benchmark(parent):
    # Data shape of a logged-in app home: file and tile caches, SQLite/WAL,
    # keychain, preferences, private documents, and an in-tree container link.
    os.umask(0o022)
    with tempfile.TemporaryDirectory(dir=parent) as path:
        root = Path(path)
        source = root / 'saved-device'
        seed(source, size=1 << 20)
        cache = source / 'home/Library/Caches/tiles'
        cache.mkdir(parents=True)
        for i in range(144):
            (cache / ('tile-%03d.data' % i)).write_bytes(os.urandom(160 << 10))
        for name, size in (('app.sqlite', 4 << 20), ('app.sqlite-wal', 1 << 20)):
            (source / 'home/Documents' / name).write_bytes(os.urandom(size))
        snapshot = appdata.fork(source, root / 'snapshot', snapshot_bundle=BUNDLE)
        print(json.dumps(dict(snapshot, arm='snapshot-save')), flush=True)
        for run in (1, 2):
            _batch(root, 'native', run)
            with (mock.patch.object(cow.fcntl, 'ioctl', _unsupported),
                  mock.patch.object(cow.os, 'copy_file_range', _unsupported)):
                _batch(root, 'buffered', run)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--benchmark']:
        benchmark(*sys.argv[2:])
    else:
        unittest.main()
