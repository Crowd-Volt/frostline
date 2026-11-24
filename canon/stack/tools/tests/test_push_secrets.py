"""canon4.26 goal 2: `frostline push-file` (into an app's saved home and the running one) and `up --secrets` (fixture secrets
as launch environment / arguments: a 0600 file, names only in the session, values redacted from the runner's record).
Run: python3 -m unittest canon/stack/tools/tests/test_push_secrets.py"""
import argparse
import importlib.util
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _kit.name)
os.environ.setdefault('FROSTLINE_STATE', _kit.name)
spec = importlib.util.spec_from_file_location('frostline_cli_push', Path(__file__).resolve().parents[1] / 'frostline_core.py')
fl = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(fl)


class PushFile(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.app = self.d / 'Demo.app'
        self.app.mkdir()
        import plistlib
        (self.app / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'org.example.demo'}))
        self.p = [mock.patch.object(fl, 'APP_DATA', self.d / 'appdata'), mock.patch.object(fl, 'R', self.d),
                  mock.patch.object(fl.H, 'resolve_app', lambda cfg, name: self.app),
                  mock.patch.object(fl.H, 'resolve_registry_app', lambda cfg, name: self.app),
                  mock.patch.object(fl, 'read_session', lambda: None)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        import shutil
        shutil.rmtree(self.d)

    def ns(self, **kw):
        base = dict(app='Demo', source=None, dest=None, to='documents')
        base.update(kw)
        return argparse.Namespace(**base)

    def test_documents_default_and_saved_store(self):
        src = self.d / 'vault.kdbx'
        src.write_bytes(b'kdbx')
        out = fl.cmd_push_file(self.ns(source=str(src)))
        self.assertTrue(out['ok'])
        got = self.d / 'appdata/default/org.example.demo/home/Documents/vault.kdbx'
        self.assertEqual(got.read_bytes(), b'kdbx')
        self.assertEqual(out['pushed'][0]['path'], 'Documents/vault.kdbx')
        self.assertFalse(out['running'])

    def test_files_place_and_dest(self):
        src = self.d / 'game.nes'
        src.write_bytes(b'NES')
        out = fl.cmd_push_file(self.ns(source=str(src), dest='roms/', to='files'))
        rel = out['pushed'][0]['path']
        self.assertTrue(rel.endswith('File Provider Storage/roms/game.nes'), rel)
        self.assertTrue((self.d / 'appdata/default/org.example.demo/home' / rel).is_file())

    def test_refuses_escape(self):
        src = self.d / 'x'
        src.write_text('x')
        for bad in ('../x', '/etc/x', 'a/../../x'):
            with self.assertRaises(fl.Fail):
                fl.cmd_push_file(self.ns(source=str(src), dest=bad, to='home'))
        with self.assertRaises(fl.Fail):
            fl.cmd_push_file(self.ns(source=str(src), to='home'))   # home needs DEST

    def test_bound_push_uses_original_basename_without_opening_it(self) -> None:
        src = self.d / 'source.bin'
        src.write_bytes(b'payload')
        result = fl.cmd_push_file(self.ns(source=str(src), _core_push_name='Données é.txt'))
        self.assertEqual(result['pushed'][0]['name'], 'Données é.txt')
        home = self.d / 'appdata/default/org.example.demo/home'
        self.assertEqual((home / 'Documents/Données é.txt').read_bytes(), b'payload')

    def test_bound_push_rejects_linked_parent_without_writing_outside(self) -> None:
        src = self.d / 'source.bin'
        src.write_bytes(b'payload')
        outside = self.d / 'outside'
        outside.mkdir()
        home = self.d / 'appdata/default/org.example.demo/home'
        home.mkdir(parents=True)
        (home / 'Documents').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(fl.Fail):
            fl.cmd_push_file(self.ns(source=str(src), _core_push_name='file'))
        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue((home / 'Documents').is_symlink())

    def test_core_push_binds_only_private_source(self) -> None:
        work = self.d / 'core-io' / 'archive-push'
        work.mkdir(mode=0o700, parents=True)
        private = work / 'source.bin'
        private.write_bytes(b'private')
        private.chmod(0o600)
        owner = self.d / 'appdata/default'
        owner.mkdir(parents=True)
        owner.chmod(0o755)
        owner.parent.chmod(0o755)
        caller = self.d / 'caller-only.bin'
        with mock.patch.object(Path, 'read_text', return_value='fixture-service'), \
                mock.patch.object(fl.USERS, 'user_uid', return_value=os.getuid()), \
                mock.patch.object(fl, 'GATED', False), mock.patch.object(fl, 'OUTS', None):
            for invalid in (
                {'source': 'relative'}, {'source': '/'}, {'source': '/caller/../other'},
                {'app': 'other/Demo'}, {'app': '~/Demo'}, {'dest': '.'},
                {'dest': '../file'}, {'dest': 'a/./file'}, {'dest': '/file'}, {'dest': '/'.join(['x'] * 33)},
                {'to': 'home'},
            ):
                fields = {'cmd': 'push-file', 'source': str(caller)} | invalid
                with self.subTest(invalid=invalid), \
                        mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}), \
                        mock.patch.object(fl, 'emit'), self.assertRaises(SystemExit):
                    fl._member_io(self.ns(**fields))
            with mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}):
                args = self.ns(cmd='push-file', source=str(caller))
                fl._member_io(args)
                self.assertEqual(Path(args.source), private)
                self.assertEqual(args._core_push_name, caller.name)
                fl.cmd_push_file(args)
                self.assertFalse(caller.exists())
                self.assertEqual((self.d / 'appdata/default/org.example.demo/home/Documents' / caller.name).read_bytes(),
                                 b'private')
                for path in (self.d / 'appdata', self.d / 'appdata/default'):
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)

    def test_bound_push_uses_registry_only(self) -> None:
        src = self.d / 'source.bin'
        src.write_bytes(b'fixture')
        with mock.patch.object(fl.H, 'resolve_registry_app', return_value=None) as registry, \
                mock.patch.object(fl, '_resolve_caller_app', return_value=self.app) as fallback, \
                self.assertRaises(fl.Fail):
            fl.cmd_push_file(self.ns(source=str(src), _core_push_name='file'))
        registry.assert_called_once()
        fallback.assert_not_called()

    def test_push_member_cannot_use_unowned_outside_device(self) -> None:
        with mock.patch.object(fl.USERS, 'read_owner', return_value=None), \
                mock.patch.object(fl.USERS, 'reserved_by', return_value=[]), \
                mock.patch.object(fl.USERS, 'is_admin', return_value=False), \
                mock.patch.object(fl.USERS, 'may_start', return_value=False), \
                mock.patch.object(fl.USERS, 'own_devices', return_value=['alice', 'alice-2']):
            self.assertIsNotNone(fl.USERS.device_check('push-file', 'd15', self.d, 'alice', False, False))

    def test_bound_push_checks_quarantined_source_metadata(self) -> None:
        source = self.d / 'source.bin'
        source.write_bytes(b'data')
        home = self.d / 'home'
        home.mkdir()
        inode = source.stat().st_ino
        real_stat = os.fstat
        for field, bad in (('st_mode', stat.S_IFIFO), ('st_uid', os.getuid() + 1),
                           ('st_nlink', 2), ('st_size', (64 << 20) + 1)):
            def fstat(fd: int, field: str = field, bad: int = bad) -> os.stat_result | argparse.Namespace:
                info = real_stat(fd)
                if info.st_ino != inode:
                    return info
                values = {key: getattr(info, key) for key in ('st_mode', 'st_uid', 'st_nlink', 'st_size')}
                return argparse.Namespace(**(values | {field: bad}))
            with self.subTest(field=field), mock.patch.object(os, 'fstat', side_effect=fstat), \
                    self.assertRaisesRegex(ValueError, 'invalid quarantined push file'):
                fl._copy_pushed_file(source, self.d, home, Path('upload'))
            self.assertEqual(list(home.iterdir()), [])

    def test_core_new_file_publish_refuses_concurrent_target(self) -> None:
        staged = self.d / '.staged'
        target = self.d / 'target'
        staged.write_bytes(b'new')
        target.write_bytes(b'existing')
        parent = os.open(self.d, os.O_DIRECTORY)
        try:
            with self.assertRaises(FileExistsError):
                fl._publish_new_push_file(parent, staged.name, target.name)
        finally:
            os.close(parent)
        self.assertEqual(target.read_bytes(), b'existing')

    def test_core_temporary_file_is_opened_beneath_pinned_parent(self) -> None:
        source = self.d / 'source'
        source.write_bytes(b'fixture')
        home = self.d / 'home'
        home.mkdir()
        with mock.patch.object(fl.USERS, 'open_beneath', wraps=fl.USERS.open_beneath) as opened:
            fl._copy_pushed_file(source, self.d, home, Path('upload'))
        self.assertTrue(any(str(item.args[1]).startswith('.frostline-push-') for item in opened.call_args_list))

    def test_bound_push_resolves_only_trusted_anchor(self) -> None:
        link = self.d / 'alias'
        real = self.d / 'real'
        real.mkdir()
        link.symlink_to(real, target_is_directory=True)
        (real / 'home').mkdir()
        source = self.d / 'source.bin'
        source.write_bytes(b'data')
        fl._copy_pushed_file(source, link, link / 'home', Path('upload'))
        self.assertEqual((real / 'home/upload').read_bytes(), b'data')

    def test_bound_live_push_refuses_nonregular_destinations(self) -> None:
        source = self.d / 'source.bin'
        source.write_bytes(b'data')
        prefix = self.d / 'prefix'
        home = prefix / 'Users/runner'
        home.mkdir(parents=True)
        destination = home / 'Documents'
        destination.mkdir()
        outside = self.d / 'outside'
        outside.mkdir()
        (destination / 'link').symlink_to(outside)
        os.mkfifo(destination / 'fifo')
        (home / 'var').symlink_to(outside, target_is_directory=True)
        store = str(self.d / 'appdata/default/org.example.demo')
        session = {'state': 'ready', 'prefix': str(prefix), 'app_data': {'store': store}}
        with mock.patch.object(fl, 'read_session', return_value=session), \
                mock.patch.object(fl, 'supervisor_alive', return_value=True):
            for to, dest in (('documents', 'link'), ('documents', 'fifo'), ('home', 'var')):
                with self.subTest(dest=dest), self.assertRaises(fl.Fail):
                    fl.cmd_push_file(self.ns(source=str(source), _core_push_name='file', to=to, dest=dest))
            (destination / 'link').unlink()
            (destination / 'fifo').unlink()
            destination.rmdir()
            destination.symlink_to(outside, target_is_directory=True)
            with self.assertRaises(fl.Fail):
                fl.cmd_push_file(self.ns(source=str(source), _core_push_name='file'))
        self.assertTrue((home / 'var').is_symlink())
        self.assertTrue(destination.is_symlink())
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.d / 'appdata').exists())

    def test_bound_push_reaps_prior_saved_temp_and_avoids_unused_scratch(self) -> None:
        source = self.d / 'source.bin'
        source.write_bytes(b'data')
        home = self.d / 'appdata/default/org.example.demo/home/Documents'
        home.mkdir(parents=True)
        stale = home / ('.frostline-push-' + '2' * 32)
        unrelated = home / '.frostline-push-stays'
        stale.write_bytes(b'partial')
        unrelated.write_bytes(b'user data')
        fl.cmd_push_file(self.ns(source=str(source), _core_push_name='new'))
        self.assertFalse(stale.exists())
        self.assertFalse((self.d / 'tmp').exists())
        self.assertEqual(unrelated.read_bytes(), b'user data')
        self.assertEqual((home / 'new').read_bytes(), b'data')

    def test_bound_push_refuses_a_saved_lock_symlink(self) -> None:
        source = self.d / 'source.bin'
        source.write_bytes(b'data')
        owner = self.d / 'appdata/default'
        owner.mkdir(parents=True)
        outside = self.d / 'outside'
        outside.write_bytes(b'unchanged')
        (owner / '.org.example.demo.lock').symlink_to(outside)
        with self.assertRaises(fl.Fail):
            fl.cmd_push_file(self.ns(source=str(source), _core_push_name='file'))
        self.assertEqual(outside.read_bytes(), b'unchanged')
        self.assertFalse((owner / 'org.example.demo').exists())

    def test_bound_push_reports_a_non_directory_saved_home(self) -> None:
        source = self.d / 'source.bin'
        source.write_bytes(b'data')
        home = self.d / 'appdata/default/org.example.demo/home'
        home.parent.mkdir(parents=True)
        home.touch()
        with self.assertRaisesRegex(fl.Fail, 'saved app home must be a directory'):
            fl.cmd_push_file(self.ns(source=str(source), _core_push_name='file'))

    def test_tar_on_stdin_skips_links(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w') as t:
            data = b'GPX'
            ti = tarfile.TarInfo('walk.gpx')
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
            ln = tarfile.TarInfo('evil')
            ln.type = tarfile.SYMTYPE
            ln.linkname = '/etc/passwd'
            t.addfile(ln)
        buf.seek(0)
        with mock.patch.object(sys, 'stdin', mock.Mock(buffer=buf)):
            out = fl.cmd_push_file(self.ns(source='-'))
        self.assertEqual([r['name'] for r in out['pushed']], ['walk.gpx'])
        home = self.d / 'appdata/default/org.example.demo/home/Documents'
        self.assertEqual(sorted(x.name for x in home.iterdir()), ['walk.gpx'])

    def test_running_app_gets_it_too(self):
        prefix = self.d / 'prefix'
        (prefix / 'Users/runner').mkdir(parents=True)
        store = str(self.d / 'appdata/default/org.example.demo')
        sess = {'state': 'ready', 'app_data': {'store': store}, 'prefix': str(prefix)}
        src = self.d / 'a.txt'
        src.write_text('a')
        with mock.patch.object(fl, 'read_session', lambda: sess), mock.patch.object(fl, 'supervisor_alive', lambda s: True):
            out = fl.cmd_push_file(self.ns(source=str(src)))
        self.assertTrue(out['running'])
        self.assertEqual((prefix / 'Users/runner/Documents/a.txt').read_text(), 'a')


class Secrets(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.p = mock.patch.object(fl, 'SECRETS_DIR', self.d / 'secrets')
        self.p.start()
        self.sec = self.d / 'secrets.json'
        self.sec.write_text(json.dumps({'wordpress': {'app_password': 'hunter2-app-pass'}, 'pin': '424242'}))

    def tearDown(self):
        self.p.stop()
        import shutil
        shutil.rmtree(self.d)

    def parse(self, argv):
        ap = argparse.ArgumentParser()
        ap.add_argument('--app-arg', action=fl._OrderedArg, default=[])
        ap.add_argument('--secret-arg', action=fl._OrderedArg, dest='app_arg')
        ap.add_argument('--secret-env', action='append', default=[])
        ap.add_argument('--secrets')
        return ap.parse_args(argv)

    def test_ordered_args_env_and_file(self):
        a = self.parse(['--secrets', str(self.sec), '--app-arg=-ui-test-site-pass', '--secret-arg', 'wordpress.app_password',
                        '--secret-env', 'LAB_PIN=pin', '--app-arg=-x'])
        path, kept = fl._launch_secrets(a, 'sid1')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        body = json.loads(path.read_text())
        self.assertEqual(body['args'], ['-ui-test-site-pass', 'hunter2-app-pass', '-x'])
        self.assertEqual(body['env'], {'LAB_PIN': '424242'})
        self.assertEqual(sorted(body['redact']), ['pin', 'wordpress.app_password'])
        self.assertNotIn('hunter2', json.dumps(kept))
        self.assertNotIn('424242', json.dumps(kept))
        self.assertEqual(kept['env'], ['LAB_PIN'])

    def test_missing_name_does_not_print_values(self):
        a = self.parse(['--secrets', str(self.sec), '--secret-env', 'X=nope'])
        with self.assertRaises(fl.Fail) as cm:
            fl._launch_secrets(a, 'sid2')
        self.assertNotIn('hunter2', str(cm.exception.__dict__))

    def test_no_secrets_no_file(self):
        self.assertEqual(fl._launch_secrets(self.parse(['--app-arg', 'a']), 'sid3'), (None, None))
        with self.assertRaises(fl.Fail):
            fl._launch_secrets(self.parse(['--secret-arg', 'pin']), 'sid4')   # needs --secrets


if __name__ == '__main__':
    unittest.main()
