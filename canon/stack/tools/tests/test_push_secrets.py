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
import time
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


_REAL_READ_TEXT = Path.read_text


def _service_user_text(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
    """the core-I/O check's service account file, and every other file as it is (the registry's own records)"""
    return 'fixture-service' if str(path) == '/etc/frostline/user' else _REAL_READ_TEXT(path, encoding, errors)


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
                {'app': 'other/sub/Demo'}, {'app': '/caller/Demo.app'}, {'app': '~/Demo'}, {'dest': '.'},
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

    def test_core_launch_app_path_uses_the_installed_snapshot(self) -> None:
        caller = '/no-service-read/Demo.app'
        for verb, args in (
            ('up', argparse.Namespace(cmd='up', target=caller, app=None)),
            ('relaunch', argparse.Namespace(cmd='relaunch', app=caller)),
        ):
            with self.subTest(verb=verb):
                work = self.d / 'core-io' / ('archive-' + verb)
                work.mkdir(mode=0o700, parents=True)
                installed = self.d / 'apps' / 'alice' / 'Demo.app'
                with (
                    mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}),
                    mock.patch.object(fl, 'GATED', False),
                    mock.patch.object(fl, 'OUTS', None),
                    mock.patch.object(fl.USERS, 'user_uid', return_value=os.getuid()),
                    mock.patch.object(Path, 'read_text', return_value='fixture-service'),
                    mock.patch.object(fl.USERS, 'extract_app_archive') as extract,
                    mock.patch.object(fl, 'cmd_add', return_value={'path': str(installed)}) as add,
                ):
                    fl._member_io(args)
                tree = work / 'Demo.app'
                extract.assert_called_once_with(work / 'source.tar', tree, owner=os.getuid())
                install_args = add.call_args.args[0]
                self.assertEqual(install_args.source, str(tree))
                self.assertEqual(install_args._core_app_work, work)
                self.assertTrue(install_args.no_warm)
                self.assertEqual(args.app, str(installed))
                self.assertEqual(args._member_app_snapshot, str(installed))
                self.assertIsNone(getattr(args, 'target', None))

    def test_core_launch_member_upload_stays_in_its_registry_namespace(self) -> None:
        import plistlib
        from types import SimpleNamespace

        shared = self.d / 'apps' / 'Demo.app'
        shared.mkdir(parents=True)
        (shared / 'shared-marker').write_bytes(b'untouched')
        archive_source = self.d / 'member-build'
        archive_source.mkdir()
        (archive_source / 'Info.plist').write_bytes(plistlib.dumps({
            'CFBundleIdentifier': 'org.example.member', 'CFBundleExecutable': 'Demo',
        }))
        (archive_source / 'Demo').write_bytes(b'member executable')
        for verb in ('up', 'relaunch'):
            with self.subTest(verb=verb):
                work = self.d / 'core-io' / ('archive-' + verb)
                work.mkdir(mode=0o700, parents=True)
                with tarfile.open(work / 'source.tar', 'w') as archive:
                    for entry in archive_source.iterdir():
                        archive.add(entry, arcname=entry.name)
                (work / 'source.tar').chmod(0o600)
                args = argparse.Namespace(cmd=verb, app='/caller/Demo.app')
                with (
                    mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}),
                    mock.patch.object(fl, 'GATED', False),
                    mock.patch.object(fl, 'IN_RUN', False),
                    mock.patch.object(fl, 'MULTI', True),
                    mock.patch.object(fl, 'CALLER', 'alice'),
                    mock.patch.object(fl, 'OUTS', None),
                    mock.patch.object(fl, 'UIO', mock.Mock(live=False)),
                    mock.patch.object(fl, 'CFG', SimpleNamespace(state=self.d)),
                    mock.patch.object(fl.USERS, 'is_admin', return_value=False),
                    mock.patch.object(fl.USERS, 'user_uid', return_value=os.getuid()),
                    mock.patch.object(Path, 'read_text', _service_user_text),
                ):
                    fl._member_io(args)
                installed = self.d / 'apps' / 'alice' / 'Demo.app'
                self.assertEqual(args.app, str(installed))
                self.assertEqual((installed / 'Demo').read_bytes(), b'member executable')
                self.assertEqual(sorted(path.name for path in shared.iterdir()), ['shared-marker'])
                self.assertEqual((shared / 'shared-marker').read_bytes(), b'untouched')

    def _core_archive_launch(self, verb: str, executable: bytes, caller: str | None = None) -> argparse.Namespace:
        import plistlib
        from types import SimpleNamespace

        build = self.d / ('build-' + executable.decode())
        build.mkdir(exist_ok=True)
        (build / 'Info.plist').write_bytes(plistlib.dumps({
            'CFBundleIdentifier': 'org.example.demo', 'CFBundleExecutable': 'Demo',
        }))
        (build / 'Demo').write_bytes(executable)
        work = self.d / 'core-io' / f'archive-{verb}-{executable.decode()}'
        work.mkdir(mode=0o700, parents=True)
        with tarfile.open(work / 'source.tar', 'w') as archive:
            for entry in build.iterdir():
                archive.add(entry, arcname=entry.name)
        (work / 'source.tar').chmod(0o600)
        args = argparse.Namespace(cmd=verb, app='/caller/Demo.app')
        with (
            mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}),
            mock.patch.object(fl, 'GATED', False),
            mock.patch.object(fl, 'IN_RUN', False),
            mock.patch.object(fl, 'MULTI', caller is not None),
            mock.patch.object(fl, 'CALLER', caller),
            mock.patch.object(fl, 'OUTS', None),
            mock.patch.object(fl, 'UIO', mock.Mock(live=False)),
            mock.patch.object(fl, 'CFG', SimpleNamespace(state=self.d)),
            mock.patch.object(fl.USERS, 'is_admin', return_value=False),
            mock.patch.object(fl.USERS, 'user_uid', return_value=os.getuid()),
            mock.patch.object(Path, 'read_text', _service_user_text),
        ):
            fl._member_io(args)
        return args

    def test_core_launch_upload_never_replaces_an_added_app(self) -> None:
        # REVIEW-1562-1563-r2 N1: on a single-user box (or as root) the archive's stem names the shared registry entry
        added = self.d / 'apps' / 'Demo.app'
        added.mkdir(parents=True)
        (added / 'Demo').write_bytes(b'added on purpose')
        with self.assertRaises(fl.Fail) as refused:
            self._core_archive_launch('up', b'v1')
        self.assertEqual(refused.exception.kind, 'usage')
        self.assertIn('could not install the selected app: an app named Demo is already registered', refused.exception.message)
        self.assertIn('a launch did not install it', refused.exception.message)
        self.assertRegex(refused.exception.extra['next'], r'^frostline add \S*/Demo\.app ')   # emit maps the staging path back
        self.assertNotIn('--replace', refused.exception.extra['next'])
        self.assertEqual((added / 'Demo').read_bytes(), b'added on purpose')

    def test_core_launch_upload_never_replaces_a_members_added_app(self) -> None:
        # REVIEW-1578 r1 nit 1: the member namespace takes the same guard
        added = self.d / 'apps' / 'alice' / 'Demo.app'
        added.mkdir(parents=True)
        (added / 'Demo').write_bytes(b'alice added this')
        with self.assertRaises(fl.Fail) as refused:
            self._core_archive_launch('up', b'v1', caller='alice')
        self.assertIn('an app named alice/Demo is already registered', refused.exception.message)
        self.assertEqual((added / 'Demo').read_bytes(), b'alice added this')
        first = self._core_archive_launch('relaunch', b'v1', caller='bob')   # another member's own namespace is separate
        self.assertEqual(first.app, str(self.d / 'apps' / 'bob' / 'Demo.app'))

    def test_adding_the_uploaded_build_again_makes_it_an_added_app(self) -> None:
        # REVIEW-1578 r1 nit 3: `frostline add` of the same bytes claims the entry, so the next upload no longer replaces it
        import shutil
        from types import SimpleNamespace

        self._core_archive_launch('up', b'v1')
        installed = self.d / 'apps' / 'Demo.app'
        self.assertEqual(fl.H.added_via(SimpleNamespace(state=self.d), 'Demo'), 'upload')
        source = self.d / 'mine' / 'Demo.app'
        shutil.copytree(installed, source)
        with (
            mock.patch.object(fl, 'MULTI', False),
            mock.patch.object(fl, 'CALLER', None),
            mock.patch.object(fl, 'UIO', mock.Mock(live=False)),
            mock.patch.object(fl, 'CFG', SimpleNamespace(state=self.d)),
        ):
            again = fl.cmd_add(argparse.Namespace(source=str(source), name=None, no_warm=True))
        self.assertTrue(again.get('unchanged'), again)
        self.assertIsNone(fl.H.added_via(SimpleNamespace(state=self.d), 'Demo'))
        with self.assertRaises(fl.Fail):
            self._core_archive_launch('up', b'v2')
        self.assertEqual((installed / 'Demo').read_bytes(), b'v1')

    def test_core_launch_upload_replaces_its_own_earlier_upload(self) -> None:
        installed = self.d / 'apps' / 'Demo.app'
        first = self._core_archive_launch('up', b'v1')
        self.assertEqual(first.app, str(installed))
        self.assertEqual((installed / 'Demo').read_bytes(), b'v1')
        self._core_archive_launch('relaunch', b'v2')
        self.assertEqual((installed / 'Demo').read_bytes(), b'v2')

    def test_core_launch_install_failure_says_why(self) -> None:
        with self.assertRaises(fl.Fail) as refused:
            self._core_archive_launch('up', b'v1', caller='demo.dotted')
        self.assertEqual(refused.exception.kind, 'permission')
        self.assertEqual(refused.exception.message,
                         'could not install the selected app: app registry namespace account names cannot contain dots')

    def test_core_launch_refuses_a_parent_reference_before_extracting(self) -> None:
        # REVIEW-1562-1563-r2 N3: the caller's name never walks out of the private directory, even though only its last part is used
        for app in ('/caller/../Demo.app', '/caller/x/../../Demo.app'):
            with self.subTest(app=app):
                work = self.d / 'core-io' / 'archive-dots'
                work.mkdir(mode=0o700, parents=True, exist_ok=True)
                with (
                    mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}),
                    mock.patch.object(fl, 'GATED', False),
                    mock.patch.object(fl, 'IN_RUN', False),
                    mock.patch.object(fl, 'OUTS', None),
                    mock.patch.object(fl.USERS, 'user_uid', return_value=os.getuid()),
                    mock.patch.object(Path, 'read_text', return_value='fixture-service'),
                    mock.patch.object(fl.USERS, 'extract_app_archive') as extract,
                    mock.patch.object(fl, 'emit') as emit,
                    self.assertRaises(SystemExit),
                ):
                    fl._member_io(argparse.Namespace(cmd='relaunch', app=app))
                extract.assert_not_called()
                self.assertIn('invalid app input archive', emit.call_args.args[0]['message'])
                self.assertFalse((work / 'Demo.app').exists())

    def test_core_launch_archive_cannot_install_in_code_mode(self) -> None:
        work = self.d / 'core-io' / 'archive-launch'
        work.mkdir(mode=0o700, parents=True)
        with (
            mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}),
            mock.patch.object(fl, 'GATED', False),
            mock.patch.object(fl, 'IN_RUN', True),
            mock.patch.object(fl, 'OUTS', None),
            mock.patch.object(fl.USERS, 'user_uid', return_value=os.getuid()),
            mock.patch.object(Path, 'read_text', return_value='fixture-service'),
            mock.patch.object(fl.USERS, 'extract_app_archive') as extract,
            mock.patch.object(fl, 'emit') as emit,
            self.assertRaises(SystemExit),
        ):
            fl._member_io(argparse.Namespace(cmd='up', target='/caller/Demo.app'))
        extract.assert_not_called()
        self.assertIn('code mode launches require a registered app', emit.call_args.args[0]['message'])

    def test_core_launch_name_is_resolved_only_in_the_registry(self) -> None:
        from frostline_commands.specs import RELAUNCH, UP

        for verb in ('up', 'relaunch'):
            with (
                self.subTest(verb=verb),
                mock.patch.dict(os.environ, {'FROSTLINE_CORE_NONDUMPABLE': '1'}),
                mock.patch.object(fl, 'MULTI', False),
                mock.patch.object(fl.H, 'resolve_app', side_effect=AssertionError('service filesystem lookup')),
                mock.patch.object(fl.H, 'resolve_registry_app', return_value='/registry/Demo.app') as registry,
            ):
                args = argparse.Namespace(cmd=verb, app='alice/Demo.app')
                fl._member_io(args)
                name = args.target if verb == 'up' else args.app
                self.assertEqual(fl._member_inputs(args), [])
                bound = (UP if verb == 'up' else RELAUNCH).bind(args)
                self.assertEqual(fl._resolve_caller_app(bound, name), '/registry/Demo.app')
                registry.assert_called_once_with(fl.CFG, 'alice/Demo.app')
                if verb == 'relaunch':
                    registry.return_value = None
                    with self.assertRaises(fl.Fail):
                        fl._resolve_caller_app(bound, name)

    def bound_push(self, work: Path, app: str, source: str, dest: str | None = None) -> dict:
        args = self.ns(cmd='push-file', app=app, source=source, dest=dest)
        with (
            mock.patch.object(Path, 'read_text', return_value='fixture-service'),
            mock.patch.object(fl.USERS, 'user_uid', return_value=os.getuid()),
            mock.patch.object(fl, 'GATED', False),
            mock.patch.object(fl, 'OUTS', None),
            mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}),
            mock.patch.object(fl, 'emit'),
        ):
            fl._member_io(args)
            return fl.cmd_push_file(args)

    def test_local_app_uses_only_private_metadata(self) -> None:
        import plistlib

        work = self.d / 'core-io/archive-file'
        metadata = work / 'app'
        work.mkdir(parents=True, mode=0o700)
        metadata.mkdir(mode=0o700)
        (metadata / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'org.example.metadata'}))
        (work / 'source.bin').write_bytes(b'payload')
        with mock.patch.object(fl.H, 'resolve_registry_app', side_effect=AssertionError('registry')):
            result = self.bound_push(work, '/caller-only/Foo.app', '/caller-only/source')
        self.assertEqual(result['app'], 'Foo.app')
        self.assertEqual(result['bundle_id'], 'org.example.metadata')
        self.assertEqual(
            (self.d / 'appdata/default/org.example.metadata/home/Documents/source').read_bytes(),
            b'payload',
        )
        self.assertFalse((self.d / 'apps').exists())

    def test_local_app_refuses_unbound_or_unsafe_metadata(self) -> None:
        work = self.d / 'core-io/archive-unsafe'
        work.mkdir(parents=True, mode=0o700)
        (work / 'source.bin').write_bytes(b'payload')
        app = '/caller-only/Foo.app'
        with self.assertRaises(SystemExit):
            self.bound_push(work, app, '/caller-only/source')
        metadata = work / 'app'
        metadata.symlink_to(self.app)
        with self.assertRaises(SystemExit):
            self.bound_push(work, app, '/caller-only/source')
        metadata.unlink()
        metadata.mkdir(mode=0o700)
        plist = metadata / 'Info.plist'
        with mock.patch.object(fl, 'cmd_push_file', return_value={}):
            plist.symlink_to(self.app / 'Info.plist')
            with self.assertRaises(SystemExit):
                self.bound_push(work, app, '/caller-only/source')
            plist.unlink()
            os.link(self.app / 'Info.plist', plist)
            with self.assertRaises(SystemExit):
                self.bound_push(work, app, '/caller-only/source')
            plist.unlink()
            with plist.open('wb') as stream:
                stream.truncate(fl.H.APP_PLIST_BYTES + 1)
            with self.assertRaises(SystemExit):
                self.bound_push(work, app, '/caller-only/source')
        plist.write_bytes(b'<plist><dict><key>CFBundleIdentifier</key><string>')
        with self.assertRaisesRegex(fl.Fail, 'cannot read the bundle id'):
            self.bound_push(work, app, '/caller-only/source')
        with self.assertRaises(SystemExit):
            self.bound_push(work, 'Demo', '/caller-only/source')
        self.assertFalse((self.d / 'appdata').exists())

    def test_directory_push_replaces_saved_and_live_trees(self) -> None:
        work = self.d / 'core-io/archive-tree'
        work.mkdir(parents=True, mode=0o700)
        with tarfile.open(work / 'source.tar', 'w') as archive:
            info = tarfile.TarInfo('Tree/sub/data')
            info.size = 7
            archive.addfile(info, io.BytesIO(b'fixture'))
            info = tarfile.TarInfo('Tree/empty')
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
        store = self.d / 'appdata/default/org.example.demo'
        prefix = self.d / 'prefix'
        homes = (store / 'home', prefix / 'Users/runner')
        for home in homes:
            old = home / 'Documents/Tree/old'
            old.parent.mkdir(parents=True)
            old.write_text('old')
        session = {'prefix': str(prefix), 'state': 'ready', 'app_data': {'store': str(store)}}
        with (
            mock.patch.object(fl, 'read_session', return_value=session),
            mock.patch.object(fl, 'supervisor_alive', return_value=True),
        ):
            result = self.bound_push(work, 'Demo', '/caller-only/Tree')
        self.assertEqual(result['pushed'][0]['files'], 1)
        self.assertEqual(result['pushed'][0]['bytes'], 7)
        self.assertTrue(result['pushed'][0]['running'])
        for home in homes:
            tree = home / 'Documents/Tree'
            self.assertFalse((tree / 'old').exists())
            self.assertEqual((tree / 'sub/data').read_bytes(), b'fixture')
            self.assertTrue((tree / 'empty').is_dir())
            self.assertEqual(list(tree.parent.glob('.frostline-push-*')), [])

    def test_tree_preflight_refuses_symlink_and_preserves_old_tree_on_copy_failure(self) -> None:
        home = self.d / 'home'
        home.mkdir()
        old = home / 'output'
        outside = self.d / 'outside'
        outside.mkdir()
        old.symlink_to(outside)
        source = self.d / 'source-dir'
        source.mkdir()
        (source / 'fixture').write_text('new')
        with (
            mock.patch.object(fl, '_publish_new_push_file', side_effect=AssertionError('unsafe publication')),
            self.assertRaisesRegex(ValueError, 'destination must be a directory'),
        ):
            fl._copy_pushed_tree(source, self.d, home, Path('output'))
        self.assertTrue(old.is_symlink())
        self.assertEqual(list(outside.iterdir()), [])
        old.unlink()
        old.mkdir()
        (old / 'keep').write_text('original')
        with (
            mock.patch.object(fl, '_write_push_data', side_effect=OSError('fixture copy failure')),
            self.assertRaisesRegex(OSError, 'fixture copy failure'),
        ):
            fl._copy_pushed_tree(source, self.d, home, Path('output'))
        self.assertEqual((old / 'keep').read_text(), 'original')
        self.assertEqual(list(home.glob('.frostline-push-*')), [])

    def test_archive_rejects_unconfined_roots_links_and_bad_eof(self) -> None:
        for index, (entry, kind, suffix) in enumerate((
            ('wrong/file', tarfile.REGTYPE, b''),
            ('tree', tarfile.REGTYPE, b''),
            ('tree/../outside', tarfile.REGTYPE, b''),
            ('tree/link', tarfile.SYMTYPE, b''),
            ('tree/direct', tarfile.FIFOTYPE, b''),
            ('tree/file', tarfile.REGTYPE, b'nonzero'),
        )):
            with self.subTest(entry=entry):
                work = self.d / 'core-io' / f'archive-refused-{index}'
                work.mkdir(parents=True, mode=0o700)
                source = work / 'source.tar'
                with tarfile.open(source, 'w') as archive:
                    info = tarfile.TarInfo(entry)
                    info.type = kind
                    if kind == tarfile.SYMTYPE:
                        info.linkname = '../outside'
                    archive.addfile(info)
                    if entry == 'wrong/file':
                        root = tarfile.TarInfo('tree')
                        root.type = tarfile.DIRTYPE
                        archive.addfile(root)
                with source.open('ab') as stream:
                    stream.write(suffix)
                with self.assertRaises(SystemExit):
                    self.bound_push(work, 'Demo', '/caller-only/tree')
                self.assertFalse((self.d / 'appdata').exists())

    def test_tree_cleanup_refuses_to_fall_back_across_mounts(self) -> None:
        home = self.d / 'home'
        home.mkdir()
        old = home / 'old'
        old.mkdir()
        (old / 'keep').write_text('untouched')
        parent = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with (
                mock.patch.object(fl.USERS, '_openat2', return_value=None) as kernel,
                self.assertRaisesRegex(OSError, 'mount-confined open requires openat2'),
            ):
                fl._remove_push_tree(parent, 'old')
            self.assertTrue(kernel.call_args.kwargs['no_xdev'])
        finally:
            os.close(parent)
        self.assertEqual((old / 'keep').read_text(), 'untouched')

    def test_multi_source_preflight_leaves_both_homes_unchanged(self) -> None:
        work = self.d / 'core-io/archive-multisource'
        work.mkdir(parents=True, mode=0o700)
        with tarfile.open(work / 'source.tar', 'w') as archive:
            for name in ('good', 'bad'):
                archive.addfile(tarfile.TarInfo(name))
        store = self.d / 'appdata/default/org.example.demo'
        prefix = self.d / 'prefix'
        saved = store / 'home/Documents/out'
        running = prefix / 'Users/runner/Documents/out'
        for target in (saved, running):
            target.mkdir(parents=True)
        session = {'prefix': str(prefix), 'state': 'ready', 'app_data': {'store': str(store)}}
        for target in (saved, running):
            with self.subTest(target=target.name):
                (target / 'bad').mkdir()
                with (
                    mock.patch.object(fl, 'read_session', return_value=session),
                    mock.patch.object(fl, 'supervisor_alive', return_value=True),
                    self.assertRaises(fl.Fail),
                ):
                    self.bound_push(work, 'Demo', '-', dest='out/')
                self.assertFalse((saved / 'good').exists())
                self.assertFalse((running / 'good').exists())
                (target / 'bad').rmdir()
                # The private extraction directory belongs to a single call.
                import shutil

                shutil.rmtree(work / 'tree')

    def test_population_refuses_links_depth_and_entry_overflow(self) -> None:
        source = self.d / 'source'
        dest = self.d / 'dest'
        source.mkdir()
        dest.mkdir()
        outside = self.d / 'outside'
        outside.mkdir()
        (outside / 'sentinel').write_text('outside')
        (source / 'link').symlink_to(outside)
        fd = os.open(dest, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self.assertRaisesRegex(ValueError, 'nonregular'):
                fl._populate_push_tree(source, fd)
            self.assertFalse((dest / 'link').exists())
            (source / 'link').unlink()
            (source / 'file').touch()
            with mock.patch.object(fl.USERS, 'INPUT_TREE_CAP', 0), self.assertRaisesRegex(ValueError, 'entry limit'):
                fl._populate_push_tree(source, fd)
            with self.assertRaisesRegex(ValueError, 'depth limit'):
                fl._copy_push_entries(fd, fd, 33, [100])
        finally:
            os.close(fd)

    def test_reaps_abandoned_tree_and_owned_readonly_child(self) -> None:
        home = self.d / 'home'
        old = home / ('.frostline-push-' + 'a' * 32) / 'child'
        old.mkdir(parents=True)
        (old / 'file').touch()
        old.chmod(0o500)
        source = self.d / 'source'
        source.mkdir()
        fl._copy_pushed_tree(source, self.d, home, Path('new'), reap=True)
        self.assertTrue((home / 'new').is_dir())
        self.assertFalse(old.parent.exists())

    def test_destination_errors_exclude_internal_paths(self) -> None:
        import errno

        for path in ('/private/core-io/archive/source.tar', '/private/appdata/default/home', '/private/prefix'):
            msg = str(fl._push_destination_error(OSError(errno.EACCES, 'fixture', path)))
            self.assertIn(os.strerror(errno.EACCES), msg)
            self.assertNotIn(path, msg)

    def test_cleanup_guards_and_symlink_unlink(self) -> None:
        home = self.d / 'home'
        target = home / 'tree'
        target.mkdir(parents=True)
        outside = self.d / 'outside'
        outside.mkdir()
        (target / 'link').symlink_to(outside)
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self.assertRaisesRegex(ValueError, 'cleanup depth limit'):
                fl._remove_push_tree(fd, 'tree', 129)
            with mock.patch.object(fl.os.path, 'samestat', return_value=False), self.assertRaisesRegex(ValueError, 'changed during cleanup'):
                fl._remove_push_tree(fd, 'tree')
            self.assertTrue(target.is_dir())
            (target / 'link').symlink_to(outside)
            fl._remove_push_tree(fd, 'tree')
        finally:
            os.close(fd)
        self.assertFalse(target.exists())
        self.assertTrue(outside.is_dir())

    def test_staging_inode_must_match_before_publish(self) -> None:
        source = self.d / 'source'
        source.mkdir()
        home = self.d / 'home'
        home.mkdir()
        with mock.patch.object(fl.os.path, 'samestat', return_value=False), self.assertRaisesRegex(ValueError, 'staged push directory changed'):
            fl._copy_pushed_tree(source, self.d, home, Path('target'))
        self.assertFalse((home / 'target').exists())

    def test_binding_rejects_ambiguous_source_and_invalid_app_labels(self) -> None:
        work = self.d / 'core-io/archive-binding'
        work.mkdir(parents=True, mode=0o700)
        (work / 'source.bin').write_bytes(b'payload')
        plist = work / 'app/Info.plist'
        plist.parent.mkdir()
        plist.write_bytes(b'placeholder')
        with mock.patch.object(fl, 'cmd_push_file', return_value={}):
            for app in ('/caller/Foo', '/caller//Foo.app', '/caller/../Foo.app'):
                with self.subTest(app=app), self.assertRaises(SystemExit):
                    self.bound_push(work, app, '/caller/source')
            plist.unlink()
            plist.parent.rmdir()
            for app in ('owner/.hidden', 'owner/', 'owner/sub/Demo'):
                with self.subTest(app=app), self.assertRaises(SystemExit):
                    self.bound_push(work, app, '/caller/source')
            with self.assertRaises(SystemExit):
                self.bound_push(work, 'Demo', '-')
            with tarfile.open(work / 'source.tar', 'w') as archive:
                archive.addfile(tarfile.TarInfo('good'))
            with self.assertRaises(SystemExit):
                self.bound_push(work, 'Demo', '-')

    def test_binding_refuses_unowned_or_empty_plist(self) -> None:
        work = self.d / 'core-io/archive-owner'
        work.mkdir(parents=True, mode=0o700)
        (work / 'source.bin').write_bytes(b'payload')
        plist = work / 'app/Info.plist'
        plist.parent.mkdir()
        plist.touch()
        with mock.patch.object(fl, 'cmd_push_file', return_value={}):
            with self.assertRaises(SystemExit):
                self.bound_push(work, '/caller/Foo.app', '/caller/source')
            plist.write_bytes(b'fixture')
            original = Path.lstat
            for foreign in (plist, plist.parent):
                def inspect(path: Path, foreign: Path = foreign) -> os.stat_result:
                    result = list(original(path))
                    if path == foreign:
                        result[4] = os.getuid() + 1
                    return os.stat_result(result)

                with self.subTest(path=foreign.name), mock.patch.object(Path, 'lstat', inspect), self.assertRaises(SystemExit):
                    self.bound_push(work, '/caller/Foo.app', '/caller/source')

    def test_push_archive_64_mib_limit_precedes_extraction(self) -> None:
        archive_path = self.d / 'source.tar'
        with tarfile.open(archive_path, 'w') as archive:
            archive.addfile(tarfile.TarInfo('file'))
        with archive_path.open('r+b') as stream:
            stream.truncate((64 << 20) + 1)
        extracted = self.d / 'extract'
        extracted.mkdir()
        with self.assertRaisesRegex(ValueError, 'invalid input archive descriptor'):
            fl.USERS.extract_push_archive(archive_path, extracted, owner=os.getuid(), root_name=None)
        self.assertEqual(list(extracted.iterdir()), [])

    def test_stdin_archive_uses_named_roots_and_existing_dest_rule(self) -> None:
        for dest in ('combined', 'combined/'):
            work = self.d / 'core-io' / f'archive-stdin-{len(dest)}'
            work.mkdir(parents=True, mode=0o700)
            with tarfile.open(work / 'source.tar', 'w') as archive:
                for filename in ('two', 'one'):
                    info = tarfile.TarInfo(filename)
                    info.size = len(filename)
                    archive.addfile(info, io.BytesIO(filename.encode()))
            if dest == 'combined':
                with self.assertRaisesRegex(fl.Fail, 'several sources'):
                    self.bound_push(work, 'Demo', '-', dest=dest)
                continue
            result = self.bound_push(work, 'Demo', '-', dest=dest)
            self.assertEqual([row['name'] for row in result['pushed']], ['two', 'one'])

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
        with self.assertRaisesRegex(fl.Fail, 'Not a directory'):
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
        pending, kept = fl._launch_secrets(a, 'sid1')
        path = Path(pending)
        self.assertFalse(path.exists(), 'named before the supervisor starts')
        pending.publish()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        body = json.loads(path.read_text())
        self.assertEqual(body['args'], ['-ui-test-site-pass', 'hunter2-app-pass', '-x'])
        self.assertEqual(body['env'], {'LAB_PIN': '424242'})
        self.assertEqual(sorted(body['redact']), ['pin', 'wordpress.app_password'])
        self.assertNotIn('hunter2', json.dumps(kept))
        self.assertNotIn('424242', json.dumps(kept))
        self.assertEqual(kept['env'], ['LAB_PIN'])

    def test_a_staged_payload_leaves_nothing_when_dropped(self) -> None:
        # REVIEW-1561 P1: a launch killed or failed before its supervisor starts leaves no payload file behind
        a = self.parse(['--secrets', str(self.sec), '--secret-arg', 'pin'])
        pending, _ = fl._launch_secrets(a, 'sid5')
        self.assertEqual(list((self.d / 'secrets').iterdir()), [])
        pending.unlink()
        self.assertEqual(list((self.d / 'secrets').iterdir()), [])
        pending, _ = fl._launch_secrets(a, 'sid6')
        pending.publish()
        pending.unlink()   # the supervisor did not start: the named payload goes too
        self.assertEqual(list((self.d / 'secrets').iterdir()), [])

    def test_the_supervisor_starts_only_after_the_payload_is_named(self) -> None:
        from frostline_commands import up_effects

        a = self.parse(['--secrets', str(self.sec), '--secret-arg', 'pin'])
        pending, _ = fl._launch_secrets(a, 'sid8')
        run = self.d / 'run'
        run.mkdir()
        seen = {}

        class Started(Exception):
            pass

        def popen(argv: list[str], *, env: dict[str, str], **_kw: object) -> None:
            seen['named'] = Path(env['FROSTLINE_LAUNCH_SECRETS']).is_file()
            raise Started()

        host = mock.Mock(DEVICE='d1', BG_DEVICE='bg', LS_DEVICE='ls', entry_file=str(self.d / 'frostline.py'))
        host._publish_launch_secrets = fl._publish_launch_secrets
        host.APP_DATA = self.d
        host.app_data_device.return_value = 'd1'
        host._learned_all.return_value = {}
        host._bg_processes.return_value = []
        host._bg_freeze.return_value = None
        host._cache_launch_warning.return_value = None
        staged = mock.Mock(session={'id': 'sid8'}, sid='sid8', run=run, launch_secrets_file=pending)
        intent = mock.Mock(overlay_source=None, overlay_expected=None)
        reservation = mock.Mock(lock_fd=os.open(os.devnull, os.O_RDONLY), host_fd=None, bg_stopped=None)
        self.addCleanup(lambda: os.close(reservation.lock_fd))
        with mock.patch.object(up_effects.subprocess, 'Popen', popen), self.assertRaises(Started):
            up_effects.start_supervisor(argparse.Namespace(no_wait=True), host, intent, reservation, staged)
        self.assertTrue(seen['named'])
        pending.unlink()

    def test_every_up_and_down_sweeps_stale_payloads(self) -> None:
        secrets = self.d / 'secrets'
        secrets.mkdir()
        stale, fresh = secrets / 'old.json', secrets / 'new.json'
        for p in (stale, fresh):
            p.write_text('{}')
        os.utime(stale, (time.time() - 700, time.time() - 700))
        fl._sweep_launch_secrets()
        self.assertEqual(sorted(p.name for p in secrets.iterdir()), ['new.json'])

    def test_short_secret_arguments_are_recorded_by_name(self) -> None:
        # REVIEW-1561 P2: a value under 4 characters is not text-replaced, so the runner records the argument by position
        sec = self.d / 'short.json'
        sec.write_text(json.dumps({'pin': '42', 'long': 'hunter2-app'}))
        a = self.parse(['--secrets', str(sec), '--app-arg=-p', '--secret-arg', 'pin', '--app-arg=42', '--secret-arg', 'long'])
        pending, _ = fl._launch_secrets(a, 'sid7')
        pending.publish()
        body = json.loads(Path(pending).read_text())
        from test_runner_park_state import runner
        m = runner()
        parsed = m.parse_launch_secrets(body)
        self.assertEqual(m.recorded_launch_args(parsed), ['-p', '<secret:pin>', '42', '<secret:long>'])
        self.assertEqual(m.launch_secrets_summary(body, parsed)['names'], ['long', 'pin'])
        self.assertEqual(parsed['args'], ['-p', '42', '42', 'hunter2-app'])

    def test_result_json_holds_no_secret_value_at_any_length(self) -> None:
        # REVIEW-1579-r1 B1: launch.argv is a second copy of the app arguments; it is saved masked by position
        sec = self.d / 'short.json'
        sec.write_text(json.dumps({'pin': '42', 'long': 'hunter2-app'}))
        a = self.parse(['--secrets', str(sec), '--app-arg=-p', '--secret-arg', 'pin', '--secret-arg', 'long'])
        pending, _ = fl._launch_secrets(a, 'sid9')
        pending.publish()
        body = json.loads(Path(pending).read_text())
        from test_runner_park_state import runner
        m = runner()
        launch_secrets = m.parse_launch_secrets(body)
        app_arguments = ['-AppleTextDirection', 'NO']
        launch_secrets['app_offset'] = len(app_arguments)
        app_arguments += launch_secrets['args'] + ['-AppleLanguages', '(en)']
        for argv in (['mldr', 'App', *app_arguments],   # plain
                     ['python3', 'guard.py', '--', 'mldr', 'DisplayHost', 'mldr', 'App', 'sock', '/p', *app_arguments],   # guarded
                     # REVIEW-1579r2: a copy of the app arguments earlier in argv; the search from the end finds the app's own
                     ['gdb', '--args', *app_arguments, '--', 'mldr', 'App', *app_arguments]):
            with self.subTest(argv=argv[0]):
                run = self.d / ('run-' + argv[0])
                head = argv[:len(argv) - len(app_arguments)]
                run.mkdir()
                real = list(argv)
                record = {'launch': {'argv': argv, 'env': {}}, 'app_arguments_extra': m.recorded_launch_args(launch_secrets)}
                launch_secrets['argv_mask'] = m.secret_argv_mask(argv, app_arguments, launch_secrets)
                save = m.record_writer(record, argparse.Namespace(full_record=False), run, launch_secrets, lambda: '/p')[3]
                save()
                text = (run / 'result.json').read_text()
                self.assertNotIn('"42"', text)
                self.assertNotIn('hunter2', text)
                saved = json.loads(text)['launch']['argv']
                tail = ['-AppleTextDirection', 'NO', '-p', '<secret:pin>', '<secret:long>', '-AppleLanguages', '(en)']
                if argv[0] == 'gdb':   # the earlier copy is masked too
                    head = ['gdb', '--args', *tail, '--', 'mldr', 'App']
                self.assertEqual(saved, head + tail)
                self.assertEqual(record['launch']['argv'], real, 'the real argv stays in memory for the relaunch')

    def test_a_published_payload_is_young_whatever_staging_took(self) -> None:
        a = self.parse(['--secrets', str(self.sec), '--secret-arg', 'pin'])
        pending, _ = fl._launch_secrets(a, 'sid10')
        os.utime(pending.fd, (time.time() - 3600, time.time() - 3600))   # a launch that staged for an hour
        pending.publish()
        self.assertLess(time.time() - Path(pending).stat().st_mtime, 60)
        fl._sweep_launch_secrets()
        self.assertTrue(Path(pending).exists())
        pending.unlink()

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


class LaunchSecretPolicy(unittest.TestCase):
    def test_member_secret_argument_is_refused_before_reading_input(self) -> None:
        args = argparse.Namespace(app_arg=[fl._SecretRef("key")], secrets="-")
        with (
            mock.patch.object(fl, "MULTI", True),
            mock.patch.object(fl, "CALLER", "alice"),
            mock.patch.object(fl.USERS, "is_admin", return_value=False),
            mock.patch.object(sys, "stdin", mock.Mock(read=mock.Mock(side_effect=AssertionError("read stdin")))),
            self.assertRaisesRegex(fl.Fail, "use --secret-env"),
        ):
            fl._launch_secrets(args, "fixture")

    def test_legacy_launch_env_rejects_line_separators(self) -> None:
        args = argparse.Namespace(secret_env=["TOKEN=key"], secrets="-")
        for sep in ("\t", "\n", "\r"):
            with (
                self.subTest(sep=sep),
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"key": "a" + sep + "b"}))),
                self.assertRaisesRegex(fl.Fail, "cannot contain tabs or line breaks"),
            ):
                fl._launch_secrets(args, "fixture")
