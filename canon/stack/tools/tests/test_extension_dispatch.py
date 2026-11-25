"""Installed extension discovery and its caller and route boundaries."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import FunctionType, SimpleNamespace
import unittest
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_client_main as C  # noqa: E402
import frostline_cliux as CU  # noqa: E402
import frostline_ext as EXT  # noqa: E402
import frostline_serve as SERVE  # noqa: E402


class ExtensionDispatch(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cwd = self.root / 'cwd'
        self.bin = self.root / 'bin'
        self.prefix = self.root / 'kit'
        for path in (self.cwd, self.bin, self.prefix):
            path.mkdir()
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.cwd)

    def executable(self, directory, filename='frostline-custom', source='exit 37\n'):
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / filename
        path.write_text('#!/bin/sh\n' + source)
        path.chmod(0o755)
        if filename.startswith('frostline-') and directory != self.prefix / 'libexec/frostline':
            self.manifest(path)
        return path

    def resolve(self, path=None, name='custom', restricted=False):
        return EXT.resolve(name, self.prefix, str(self.bin) if path is None else path, restricted=restricted)

    def protected_stat(self, fd: int, path: Path | None = None) -> SimpleNamespace:
        st = os.fstat(fd)
        mode = st.st_mode & ~0o022 if path in (self.root, *self.root.parents) else st.st_mode
        return SimpleNamespace(st_uid=0, st_gid=st.st_gid, st_mode=mode)

    def manifest(self, binary: Path, **data: object) -> Path:
        path = binary.with_name(binary.name.removeprefix('frostline-') + '.ext.json')
        path.write_text(json.dumps({'public': True, **data}))
        path.chmod(0o644)
        return path

    def test_name_grammar(self):
        for name in ('a', 'a9-z', 'a' * 32):
            with self.subTest(name=name):
                path = self.executable(self.bin, 'frostline-' + name)
                self.assertEqual(self.resolve(name=name), path)
        for name in ('', '.', '..', 'a.b', 'a b', 'a\n', 'A', '-abc', '9abc', 'a' * 33, 'x/y'):
            with self.subTest(name=name):
                # Plant regular files for the invalid names, including a slash-separated path.
                path = self.bin / ('frostline-' + name)
                self.executable(path.parent, path.name)
                self.assertIsNone(EXT.command([name]))
                self.assertIsNone(self.resolve(name=name))

    def test_no_cwd_relative_or_project_path(self):
        self.executable(self.cwd)
        self.executable(self.cwd / 'relative')
        project = self.root / '.frostline' / 'bin'
        self.executable(project)
        alias = self.root / 'linked-cwd'
        alias.symlink_to(self.cwd)
        project_alias = self.root / 'linked-project'
        project_alias.symlink_to(project)
        search = ('', '.', 'relative', str(self.cwd), str(alias), str(project), str(project_alias))
        for entry in search:
            with self.subTest(entry=entry):
                self.assertIsNone(self.resolve(path=entry))
        good = self.executable(self.bin)
        self.assertEqual(self.resolve(path=os.pathsep.join((*search, str(self.bin)))), good)

    def test_path_requires_regular_executable(self):
        denied = self.bin / 'frostline-custom'
        denied.mkdir()
        self.assertIsNone(self.resolve())
        denied.rmdir()
        os.mkfifo(denied)
        self.assertIsNone(self.resolve())
        denied.unlink()
        denied.symlink_to(self.executable(self.cwd))
        self.assertIsNone(self.resolve())
        denied.unlink()
        self.executable(self.bin)
        for mode in (0o644, 0o4755, 0o2755):
            denied.chmod(mode)
            self.assertIsNone(self.resolve())

    def test_caller_symlinks_check_resolved_target(self):
        target = self.executable(self.root / 'packages', 'custom')
        link = self.bin / 'frostline-custom'
        link.symlink_to('../packages/custom')
        self.manifest(link)
        self.assertEqual(self.resolve(), target)
        for mode in (0o4755, 0o2755):
            with self.subTest(mode=mode):
                target.chmod(mode)
                self.assertIsNone(self.resolve())
        target.chmod(0o755)
        with mock.patch.object(os, 'getxattr', return_value=b'capability', create=True):
            self.assertIsNone(self.resolve())
        for directory in (self.cwd / 'nested', self.root / '.frostline' / 'bin'):
            with self.subTest(directory=directory):
                link.unlink()
                link.symlink_to(self.executable(directory))
                self.assertIsNone(self.resolve())

    def test_public_wrapper_precedence_and_fallback(self):
        installed = self.executable(self.bin, 'frostline')
        invoked = self.executable(self.root / 'other-bin', 'frostline')
        project = self.executable(self.root / '.frostline' / 'bin', 'frostline')
        link = self.root / 'unsafe-bin' / 'frostline'
        link.parent.mkdir()
        link.symlink_to(self.executable(self.cwd / 'nested', 'frostline'))
        search = os.pathsep.join(map(str, (link.parent, project.parent, self.bin)))
        with mock.patch.object(sys, 'argv', [str(invoked)]):
            self.assertEqual(EXT._public_wrapper(search), str(invoked))
        with mock.patch.object(sys, 'argv', [str(link)]):
            self.assertEqual(EXT._public_wrapper(search), str(installed))
            self.assertEqual(EXT._public_wrapper(str(link.parent)), '/usr/local/bin/frostline')

    def test_shipped_precedence_and_permissions(self):
        local = self.executable(self.bin)
        self.assertEqual(self.resolve(), local)
        shipped = self.executable(self.prefix / 'libexec' / 'frostline')
        self.manifest(shipped)
        for parent in (self.prefix, shipped.parent.parent, shipped.parent):
            parent.chmod(0o755)
        with mock.patch.object(EXT, '_fstat', self.protected_stat):
            self.assertEqual(self.resolve(), shipped)
            self.assertEqual(self.resolve(restricted=True), shipped)
            shipped.chmod(0o775)
            self.assertIsNone(self.resolve(restricted=True))
            self.assertIsNone(self.resolve())
            shipped.chmod(0o755)
            for parent in (self.prefix, shipped.parent.parent, shipped.parent):
                with self.subTest(parent=parent):
                    parent.chmod(0o775)
                    self.assertIsNone(self.resolve())
                    parent.chmod(0o755)
            shipped.unlink()
            shipped.symlink_to(local)
            self.assertIsNone(self.resolve())

    def test_member_without_a_shipped_extension_never_resolves_path(self):
        self.executable(self.bin)
        with mock.patch.object(EXT, '_open_pinned_file', return_value=None) as shipped:
            self.assertIsNone(self.resolve(restricted=True))
            shipped.assert_called_once_with(self.prefix / 'libexec/frostline/frostline-custom', shipped=True)

    def test_metadata_surfaces_shell_commands_and_moved_flags(self) -> None:
        from frostline_code_mode import search
        from frostline_commands.host import Host
        from frostline_commands.host_reads import doctor
        from frostline_human import help_lines
        from frostline_mcp import call_tool

        shipped = self.executable(self.prefix / 'libexec/frostline')
        shipped.parent.chmod(0o755)
        shipped.parent.parent.chmod(0o755)
        self.prefix.chmod(0o755)
        self.manifest(shipped, description='Launch with a local packager\x1b\x07',
            example='frostline custom up MyApp --port 8081\x00',
            replaces={
                'up --old-flag': 'frostline custom up APP --port PORT',
                'old-verb': 'frostline custom up APP',
            })
        for name in ('reload-rn', 'matrix', 'list', *EXT.SHIPPED_WORKFLOWS):
            self.executable(shipped.parent, 'frostline-' + name)
        self.manifest(shipped.parent / 'frostline-compare')
        self.manifest(shipped.parent / 'frostline-list')
        self.manifest(shipped.parent / 'frostline-orphan')
        broken = self.executable(shipped.parent, 'frostline-aaa-invalid')
        self.manifest(broken, description=3, replaces=[])
        ui = SimpleNamespace(c=lambda _style, line: line)
        with mock.patch.object(EXT, 'extension_dir', return_value=shipped.parent), \
                mock.patch.object(EXT, '_fstat', self.protected_stat):
            help_rows = help_lines(ui)
            self.assertIn('Installed extensions', help_rows)
            workflows = help_rows[help_rows.index('Workflows') + 1:help_rows.index('Agents and CI')]
            for name in EXT.SHIPPED_WORKFLOWS:
                matches = [line for line in help_rows if line.startswith(f'  {name} ')]
                self.assertEqual(len(matches), 1, name)
                self.assertIn(matches[0], workflows)
            lines = '\n'.join(help_rows)
            self.assertIn('Launch with a local packager', lines)
            self.assertNotIn('\x1b', lines)
            self.assertEqual([row['name'] for row in CU.help_json(argparse.ArgumentParser())['extensions']], ['custom'])
            usage = CU.usage_extra(None, ['up', 'MyApp', '--old-flag=8081'],
                                   'unrecognized arguments: --old-flag=8081')
            self.assertEqual(usage['next'], 'frostline custom up APP --port PORT')
            self.assertEqual(EXT.replacement(['old-verb', 'MyApp']), ('old-verb', 'frostline custom up APP'))
            self.assertIsNone(EXT.replacement(['up', 'MyApp', '--', '--old-flag']))
            query = {'query': 'local packager'}
            self.assertEqual(search(query)['items'], [])
            reply = call_tool('search', query, None, None)
            self.assertFalse(reply['isError'])
            self.assertEqual(json.loads(reply['content'][0]['text'])['items'], [])
            host = Host({
                'read_session': lambda: None, 'CFG': object(), 'visible_session': lambda _: None,
                '_doctor_shared_cache': lambda: {'check_status': 'fail', 'note': 'cache failed', 'next': 'retry cache'},
                'native_raw_orphans': lambda: {'count': 0}, 'HUMAN': False,
            })
            with mock.patch('frostline_hostcheck.run', return_value={'ok': True, 'status': 'ok', 'checks': []}):
                result = doctor(argparse.Namespace(run=None, host=True), host)
            checks = result['checks']
            assert isinstance(checks, list)
            self.assertIn('aaa-invalid.ext.json', checks[0]['saw'])
            self.assertEqual(checks[1]['name'], 'shared cache')
            self.assertFalse(result['ok'])

    def test_box_requires_public_manifest_and_keeps_builtin_workflows(self) -> None:
        root = self.prefix / 'libexec/frostline'
        for name in ('custom', 'reload-rn', 'matrix', 'compare', 'list'):
            self.executable(root, 'frostline-' + name)
        for directory in (self.prefix, root.parent, root):
            directory.chmod(0o755)
        manifest = self.manifest(root / 'frostline-custom')
        self.manifest(root / 'frostline-matrix', public=False)
        self.manifest(root / 'frostline-list')
        with mock.patch.object(EXT, '_fstat', self.protected_stat):
            for restricted in (True, False):
                self.assertEqual(self.resolve(restricted=restricted), root / 'frostline-custom')
                for name in ('reload-rn', 'matrix', 'compare', 'list'):
                    self.assertIsNone(self.resolve(name=name, restricted=restricted), name)
            adapter = EXT.resolve_shipped_adapter('rn', self.prefix)
            assert adapter is not None
            self.assertEqual(adapter[0], root / 'frostline-reload-rn')
            os.close(adapter[1])
            found = EXT.resolve_open('compare', self.prefix, '', restricted=True, shipped_only=True)
            self.assertIsNotNone(found)
            os.close(found[1])
            manifest.chmod(0o664)
            self.assertIsNone(self.resolve(restricted=True))
            manifest.chmod(0o644)
            manifest.write_text('{}')
            self.assertIsNone(self.resolve(restricted=True))
            manifest.write_text('{"public":true}')

        def untrusted_manifest(fd: int, path: Path | None = None) -> SimpleNamespace:
            info = self.protected_stat(fd, path)
            if path == manifest:
                info.st_uid = 1001
            return info

        with mock.patch.object(EXT, '_fstat', untrusted_manifest):
            self.assertIsNone(self.resolve(restricted=True))

    def test_manifest_rejects_duplicate_public_and_oversized_metadata(self) -> None:
        binary = self.executable(self.prefix / 'libexec/frostline')
        for directory in (self.prefix, binary.parent.parent, binary.parent):
            directory.chmod(0o755)
        manifest = self.manifest(binary)
        duplicate = b'{"public":false,"public":true}'
        exact_limit = b'{"public":true}' + b' ' * (EXT.MAX_MANIFEST_BYTES - len(b'{"public":true}'))
        with mock.patch.object(EXT, '_fstat', self.protected_stat):
            manifest.write_bytes(exact_limit)
            self.assertEqual(self.resolve(), binary)
            for data, message in ((duplicate, 'duplicate public'), (exact_limit + b' ' * 100, 'bytes')):
                with self.subTest(message=message):
                    manifest.write_bytes(data)
                    self.assertIsNone(self.resolve())
                    issues: list[str] = []
                    self.assertEqual(list(EXT.shipped_extensions(self.prefix, issues=issues)), [])
                    self.assertIn(message, issues[0])
            with mock.patch.object(EXT, 'parse_manifest', wraps=EXT.parse_manifest) as parse:
                self.assertIsNone(self.resolve())
                self.assertEqual(len(parse.call_args.args[1]), EXT.MAX_MANIFEST_BYTES + 1)

    def test_owner_path_extension_also_requires_public_manifest(self) -> None:
        binary = self.executable(self.bin)
        manifest = self.manifest(binary, public=False)
        self.assertIsNone(self.resolve())
        manifest.unlink()
        self.assertIsNone(self.resolve())
        manifest = self.manifest(binary)
        self.assertEqual(self.resolve(), binary)
        manifest.chmod(0o664)
        self.assertIsNone(self.resolve())

    def test_shipped_resolver_refuses_linked_directory(self) -> None:
        extension = self.executable(self.root / 'elsewhere')
        link = self.prefix / 'linked'
        link.symlink_to(extension.parent)
        for directory in (self.prefix, extension.parent):
            directory.chmod(0o755)
        with mock.patch.object(EXT, '_fstat', self.protected_stat):
            self.assertIsNone(EXT._open_pinned_file(link / extension.name, shipped=True))

    def test_shipped_resolver_checks_root_ownership_and_mode(self) -> None:
        extension = self.executable(self.prefix)
        self.prefix.chmod(0o755)

        def unsafe_root(fd: int, path: Path | None = None) -> SimpleNamespace:
            st = self.protected_stat(fd, path)
            if path == Path('/'):
                st.st_mode |= 0o020
            return st

        with mock.patch.object(EXT, '_fstat', unsafe_root):
            self.assertIsNone(EXT._open_pinned_file(extension, shipped=True))

    def test_reserved_verbs_and_help_do_not_resolve_extensions(self):
        with mock.patch.object(EXT, 'resolve_open') as resolve_open:
            for verb in EXT.PARSER_VERBS | EXT.LAPTOP_VERBS | CU.EXTRA_VERBS.keys() | CU.ALIASES.keys() | {'serve'}:
                with self.subTest(verb=verb):
                    C.dispatch_extension(['--json', verb, '--help'], None, None)
            for flag in ('-h', '--help', '--help-all', '--version', '--', '--unknown-flag'):
                C.dispatch_extension([flag, 'custom'], None, None)
            resolve_open.assert_not_called()

    def test_reserved_parser_verbs_match_core(self):
        script = """
import argparse, json
import frostline_core
p = frostline_core.parser()
print(json.dumps(sorted({name for a in p._actions if isinstance(a, argparse._SubParsersAction) for name in a.choices})))
"""
        result = subprocess.run([sys.executable, '-B', '-c', script], cwd=TOOLS, capture_output=True, text=True,
                                env={'FROSTLINE_HOME': str(self.prefix), 'FROSTLINE_STATE': str(self.root / 'state')}, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({name for name in json.loads(result.stdout) if EXT.NAME.fullmatch(name)}, EXT.PARSER_VERBS)

    def test_privileged_and_restricted_callers(self):
        self.executable(self.bin)
        caller_uid = os.getuid() or 2000
        with mock.patch.object(C, 'HOME', str(self.prefix)), mock.patch.object(C, 'team_member', return_value=False) as member, \
                mock.patch.object(C, 'not_service_user', return_value=True) as local, \
                mock.patch.object(C.os, 'getuid', return_value=caller_uid) as uid, \
                mock.patch.object(C.os, 'geteuid', return_value=caller_uid) as euid, \
                mock.patch.object(EXT, 'exec_extension') as run, \
                mock.patch.dict(os.environ, {'PATH': str(self.bin)}, clear=True):
            C.dispatch_extension(['custom'], None, None)
            run.assert_called_once()
            run.reset_mock()
            for key in ('SSH_ORIGINAL_COMMAND', 'FROSTLINE_SERVE_CHILD', 'FROSTLINE_JOURNAL_VIA', 'FROSTLINE_GATED'):
                with self.subTest(key=key), mock.patch.dict(os.environ, {key: ''}):
                    C.dispatch_extension(['custom'], None, None)
            member.return_value = True
            C.dispatch_extension(['custom'], None, None)
            member.return_value = False
            local.return_value = False
            C.dispatch_extension(['custom'], None, None)
            local.return_value = True
            euid.return_value = 0
            C.dispatch_extension(['custom'], None, None)
            uid.return_value = 0
            C.dispatch_extension(['custom'], None, None)
            run.assert_not_called()

    def test_restricted_origins_never_grant_extension_or_forward_execution(self) -> None:
        for marker in ('SSH_ORIGINAL_COMMAND', 'FROSTLINE_SERVE_CHILD', 'FROSTLINE_RUN_ID',
                       'FROSTLINE_MCP_RUN_AUTH', 'FROSTLINE_JOURNAL_VIA', 'FROSTLINE_GATED'):
            with self.subTest(marker=marker), mock.patch.dict(os.environ, {marker: ''}, clear=True), \
                    mock.patch.object(C, 'not_service_user', return_value=True), \
                    mock.patch.object(C, 'team_member', return_value=False), \
                    mock.patch.object(os, 'getuid', return_value=2000), \
                    mock.patch.object(os, 'geteuid', return_value=2000), \
                    mock.patch.object(EXT, 'resolve_open', return_value=None) as resolve, \
                    mock.patch.object(C, 'read_default_device', return_value=None), \
                    mock.patch.object(C, '_out_fail', return_value=2), \
                    mock.patch.object(C, 'handover', side_effect=AssertionError('handover')), \
                    mock.patch.object(os, 'execv', side_effect=AssertionError('execv')):
                C.dispatch_extension(['custom'], None, None)
                resolve.assert_not_called()
                for operation in ('add', 'allow', 'disallow', 'rm', 'agent'):
                    with mock.patch.object(sys, 'argv', ['frostline', 'forward', operation]):
                        with self.assertRaises(SystemExit) as denied:
                            C.main()
                        self.assertEqual(denied.exception.code, 2)

    def test_restricted_environment_uses_only_the_installed_wrapper_and_system_path(self) -> None:
        extension = self.executable(self.bin)
        wrapper = self.executable(self.bin, 'frostline')
        env = {'PATH': str(self.bin), 'FROSTLINE_WRAPPER': str(wrapper),
               'LD_PRELOAD': 'fixture', 'PYTHONPATH': 'fixture', 'ENV': 'fixture', 'BASH_ENV': 'fixture'}
        fd = os.open(extension, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(EXT, '_open_pinned_file', return_value=os.dup(fd)) as open_wrapper, \
                mock.patch.object(EXT, '_executable_fd', return_value=True), \
                mock.patch.object(os, 'execve') as execute:
            EXT.exec_extension(extension, [], device=None, session=None, json_out=False, fd=fd, restricted=True)
        open_wrapper.assert_called_once_with(Path('/usr/local/bin/frostline'), shipped=True)
        self.assertEqual(execute.call_args.args[2], {
            'FROSTLINE_BIN': '/usr/local/bin/frostline', 'PATH': '/usr/bin:/bin',
        })

    def test_up_refuses_url_credentials_before_handover(self) -> None:
        for value in ('https://user:fixture@localhost:8081/root', 'demo://localhost/start?fixture=example'):
            with self.subTest(value=value), mock.patch.object(sys, 'argv', ['frostline', 'up', 'App', '--app-arg=' + value]), \
                    mock.patch.object(C, 'read_default_device', return_value=None), \
                    mock.patch.object(C, '_out_fail', return_value=2) as failure, \
                    mock.patch.object(C, 'handover', side_effect=AssertionError('handover')):
                with self.assertRaises(SystemExit) as denied:
                    C.main()
                self.assertEqual(denied.exception.code, 2)
                self.assertNotIn(value, str(failure.call_args))

    def test_shipped_resolution_uses_loaded_kit(self) -> None:
        with mock.patch.object(C, 'HOME', str(self.prefix)), \
                mock.patch.object(C, 'team_member', return_value=False), \
                mock.patch.object(C, 'not_service_user', return_value=True), \
                mock.patch.object(os, 'getuid', return_value=2000), \
                mock.patch.object(os, 'geteuid', return_value=2000), \
                mock.patch.dict(os.environ, {'PATH': str(self.bin)}, clear=True), \
                mock.patch.object(EXT, 'resolve_open', return_value=None) as resolve:
            C.dispatch_extension(['custom'], None, None)
        self.assertEqual(Path(resolve.call_args.args[1]), TOOLS.parents[1])

    def test_entrypoint_preserves_uid_stdio_status_and_argument_tail(self):
        if os.getuid() == 0:
            self.skipTest('run the installed client as a non-root test user')
        path = self.bin / 'frostline-custom'
        path.write_text(f'#!{sys.executable}\n' + r"""
import json, os, sys
print(json.dumps([os.getuid(), os.geteuid(), dict(os.environ), sys.argv[1:], sys.stdin.read()]))
sys.stderr.write('extension stderr\n')
sys.exit(37)
""")
        path.chmod(0o755)
        self.manifest(path)
        wrapper = self.executable(self.bin, 'frostline')
        env = {
            'HOME': str(self.root), 'USER': 'extension-test-user',
            'PATH': str(self.bin), 'FROSTLINE_HOME': str(self.prefix), 'FROSTLINE_STATE': '/private/state',
            'FROSTLINE_SERVICE_USER': 'extension-test-service', 'FROSTLINE_NO_PYCACHE': '1',
            'FROSTLINE_DEVICE': 'env-dev', 'FROSTLINE_SESSION': 'session-7', 'FROSTLINE_JSON': 'spoofed',
            'FROSTLINE_BIN': '/private/bin', 'FROSTLINE_TOKEN': 'fixture-token',
            'FROSTLINE_AUTH_TOKEN': 'fixture-auth', 'FROSTLINE_OTHER_INTERNAL': 'fixture-internal',
        }
        # Use the real entrypoint and execve. Isolate only the account database check so the
        # test also works for a developer running it on a shared Frostline installation.
        script = ("import runpy, sys, frostline_client_main as c; c.team_member = lambda: False; "
                  "c.handover = lambda *a, **kw: sys.exit(99); runpy.run_path('frostline_client.py', run_name='__main__')")
        tail = ['--json', '--device', 'plugin-device', '--help', '--', 'arg with spaces']
        for flags, device, json_flag in ((['--json', '--device', 'explicit'], 'explicit', '1'), ([], 'env-dev', None)):
            with self.subTest(flags=flags):
                result = subprocess.run([sys.executable, '-B', '-c', script, *flags, 'custom', *tail],
                                        cwd=TOOLS, env=env, input='input bytes', capture_output=True, text=True, timeout=15)
                self.assertEqual((result.returncode, result.stderr), (37, 'extension stderr\n'))
                uid, euid, child_env, args, stdin = json.loads(result.stdout)
                self.assertEqual((uid, euid, args, stdin), (os.getuid(), os.geteuid(), tail, 'input bytes'))
                expected = {
                    'PATH': env['PATH'], 'HOME': env['HOME'], 'USER': env['USER'], 'FROSTLINE_BIN': str(wrapper),
                    'FROSTLINE_DEVICE': device, 'FROSTLINE_SESSION': 'session-7',
                }
                if json_flag:
                    expected['FROSTLINE_JSON'] = json_flag
                # Python can synthesize LC_CTYPE during locale initialization.
                child_env.pop('LC_CTYPE', None)
                self.assertEqual(child_env, expected)

    def test_serve_admin_marks_the_cli_child(self):
        cli = self.executable(self.bin, 'frostline', 'printf "%s" "$FROSTLINE_SERVE_CHILD"')
        rec = {'hash': 'fixture-admin', 'scopes': ['admin']}
        args = SERVE.checked_argv(rec, ['custom'])
        with mock.patch.object(SERVE, 'RES', {}), mock.patch.dict(os.environ, {'PATH': str(self.bin)}, clear=True):
            for command in (cli.name, str(cli)):
                with self.subTest(command=command):
                    self.assertEqual(SERVE.run_cli(rec, [command, *args], None, 3, self.cwd), (0, b'1', b''))

    def test_resolve_and_exec_pin_same_file_object_and_recheck_before_exec(self):
        if os.getuid() == 0:
            self.skipTest('run the installed client as a non-root test user')
        ext = self.executable(self.bin, 'frostline-custom', 'printf "ORIGINAL:%s" "$1"\nexit 0\n')
        swapped = self.executable(self.root / 'other', 'swapped', 'printf "SWAPPED:%s" "$1"\nexit 0\n')
        resolve_open = getattr(EXT, 'resolve_open', None)
        self.assertIsNotNone(resolve_open, 'EXT.resolve_open must pin the resolved executable descriptor')

        # 1. Replace the resolved path with a symlink BEFORE exec_extension runs:
        #    exec_extension must execute the pinned original file object, never the swapped symlink.
        script = f"""
import os, sys
from pathlib import Path
sys.path.insert(0, {str(TOOLS)!r})
import frostline_ext as EXT
os.chdir({str(self.cwd)!r})
resolved = EXT.resolve_open('custom', {str(self.prefix)!r}, {str(self.bin)!r}, restricted=False)
assert resolved is not None
path, fd = resolved
Path({str(ext)!r}).unlink()
Path({str(ext)!r}).symlink_to({str(swapped)!r})
EXT.exec_extension(path, ['hello'], device=None, session=None, json_out=False, fd=fd)
"""
        result = subprocess.run([sys.executable, '-B', '-c', script],
                                env={'PATH': str(self.bin), 'HOME': str(self.root)},
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'ORIGINAL:hello')

        # 2. Direct exec_extension on a symlink path without fd refuses and never calls os.execve.
        with mock.patch.object(EXT.os, 'execve') as execve:
            with self.assertRaises(OSError):
                EXT.exec_extension(ext, [], device=None, session=None, json_out=False)
            execve.assert_not_called()

        # 3. Re-check set-ID and file capabilities on the pinned fd right before execve.
        ext.unlink()
        ext = self.executable(self.bin, 'frostline-custom', 'echo ok\n')
        path, fd = resolve_open('custom', self.prefix, str(self.bin), restricted=False)
        try:
            for mode in (0o4755, 0o2755):
                with self.subTest(mode=oct(mode)), mock.patch.object(EXT.os, 'execve') as execve:
                    ext.chmod(mode)
                    with self.assertRaises(PermissionError):
                        EXT.exec_extension(path, [], device=None, session=None, json_out=False, fd=fd)
                    execve.assert_not_called()
            ext.chmod(0o755)
            with mock.patch.object(EXT.os, 'getxattr', return_value=b'cap', create=True), \
                    mock.patch.object(EXT.os, 'execve') as execve:
                with self.assertRaises(OSError):
                    EXT.exec_extension(path, [], device=None, session=None, json_out=False, fd=fd)
                execve.assert_not_called()
        finally:
            os.close(fd)

    def test_installed_wrapper_paths_beat_competing_path_entry(self):
        if os.getuid() == 0:
            self.skipTest('run the installed client as a non-root test user')
        install_sh = (TOOLS.parent / 'kit' / 'install.sh').read_text()
        self.assertIn('FROSTLINE_WRAPPER=$WRAP', install_sh)

        # Build a test extension that prints FROSTLINE_BIN, PATH, and whether FROSTLINE_WRAPPER leaked.
        ext = self.bin / 'frostline-custom'
        ext.write_text(f'#!{sys.executable}\n'
                       'import json, os; print(json.dumps({"bin": os.environ.get("FROSTLINE_BIN"), '
                       '"path": os.environ.get("PATH"), "leaked": "FROSTLINE_WRAPPER" in os.environ}))\n')
        ext.chmod(0o755)
        self.manifest(ext)

        # Competing frostline earlier on PATH must NOT shadow the genuine installed wrapper.
        competing_dir = self.root / 'competing'
        self.executable(competing_dir, 'frostline', 'echo COMPETING\n')

        # Build a fake kit prefix whose frostline_client.py delegates to real frostline_client_main.
        fake_tools = self.prefix / 'stack' / 'tools'
        fake_tools.mkdir(parents=True, exist_ok=True)
        (fake_tools / 'frostline_client.py').write_text(
            f'import sys\nsys.path.insert(0, {str(TOOLS)!r})\n'
            'import frostline_client_main as c\n'
            'c.team_member = lambda: False\n'
            'c.handover = lambda *a, **kw: sys.exit(99)\n'
            'c.entry()\n'
        )
        # Extract the WRAPPER template body from install.sh so the test runs the real wrapper format.
        marker = 'WRAPPER="#!/bin/sh\n'
        start = install_sh.index(marker) + len('WRAPPER="')
        end = install_sh.index('\n"\n', start)
        template = install_sh[start:end].replace('\\"', '"').replace('\\$', '$')

        py_dir = str(Path(sys.executable).parent)
        for rel_wrap in ('usr/local/bin/frostline', 'usr/local/sbin/frostline'):
            with self.subTest(wrapper=rel_wrap):
                wrap_path = self.root / rel_wrap
                wrap_path.parent.mkdir(parents=True, exist_ok=True)
                rendered = (template
                            .replace('$WRAP_MARK', '# frostline-wrapper prefix=$PREFIX')
                            .replace('$PREFIX', str(self.prefix))
                            .replace('$STATE', str(self.root / 'state'))
                            .replace('$WRAP', str(wrap_path))
                            .replace('$SVC_USER', '__nonexistent_svc_user__'))
                wrap_path.write_text(rendered + '\n')
                wrap_path.chmod(0o755)
                # Put competing_dir first on PATH; omit usr/local/sbin from PATH entirely.
                path_entries = [str(competing_dir), str(self.bin), py_dir, '/usr/bin', '/bin']
                if rel_wrap.endswith('/bin/frostline'):
                    path_entries.insert(1, str(wrap_path.parent))
                env = {
                    'PATH': os.pathsep.join(path_entries),
                    'HOME': str(self.root),
                    'FROSTLINE_WRAPPER': str(competing_dir / 'frostline'),
                }
                result = subprocess.run([str(wrap_path), 'custom'], cwd=self.cwd, env=env,
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                payload = json.loads(result.stdout)
                self.assertEqual(payload['bin'], str(wrap_path))
                self.assertEqual(payload['path'], env['PATH'])
                self.assertFalse(payload['leaked'])

    def test_extension_can_reenter_public_wrapper_for_service_handoff(self):
        if os.getuid() == 0:
            self.skipTest('run the installed client as a non-root test user')
        self.executable(self.bin, source='exec "$FROSTLINE_BIN" up\n')
        # Observe the flag in the re-entered wrapper, where installed clients would invoke sudo.
        self.executable(self.bin, 'frostline', r"""
while read -r key value; do
    if [ "$key" = NoNewPrivs: ]; then
        printf '%s %s\n' "$1" "$value"
        exit 0
    fi
done </proc/self/status
exit 1
""")
        script = ("import runpy, sys, frostline_client_main as c; c.team_member = lambda: False; "
                  "c.handover = lambda *a, **kw: sys.exit(99); runpy.run_path('frostline_client.py', run_name='__main__')")
        env = {
            'HOME': str(self.root), 'USER': 'extension-test-user',
            'PATH': str(self.bin), 'FROSTLINE_HOME': str(self.prefix), 'FROSTLINE_STATE': str(self.root / 'state'),
            'FROSTLINE_SERVICE_USER': 'extension-test-service',
        }
        result = subprocess.run([sys.executable, '-B', '-c', script, 'custom'],
                                cwd=TOOLS, env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'up 0')

    def test_explicit_frostline_wrapper_accepted_when_cwd_is_wrapper_directory(self):
        if os.getuid() == 0:
            self.skipTest('run the installed client as a non-root test user')
        wrap_dir = self.root / 'installed-bin'
        wrap = self.executable(wrap_dir, 'frostline', 'exit 0\n')
        rival_dir = self.root / 'rival-bin'
        rival = self.executable(rival_dir, 'frostline', 'exit 0\n')

        # Launching from the wrapper's own directory must keep explicit FROSTLINE_WRAPPER
        # instead of falling back to a competing PATH entry.
        os.chdir(wrap_dir)
        self.assertEqual(EXT._public_wrapper(str(rival_dir), str(wrap)), str(wrap))

        # PATH discovery without an explicit wrapper still excludes cwd.
        with mock.patch.object(sys, 'argv', ['python3']):
            self.assertEqual(EXT._public_wrapper(os.pathsep.join((str(wrap_dir), str(rival_dir)))), str(rival))

        # Ownership and write-permission validation still applies to explicit FROSTLINE_WRAPPER.
        real_fstat = os.fstat
        with mock.patch.object(EXT, '_fstat', side_effect=lambda fd, p=None: SimpleNamespace(
                st_uid=65534, st_gid=65534, st_mode=real_fstat(fd).st_mode)):
            self.assertEqual(EXT._public_wrapper(str(rival_dir), str(wrap)), str(rival))

        # Root-owned 0755 wrapper is accepted even when cwd is its directory.
        def root_owned(fd, path=None):
            st = real_fstat(fd)
            return SimpleNamespace(st_uid=0, st_gid=0, st_mode=st.st_mode & ~0o022)
        with mock.patch.object(EXT, '_fstat', root_owned):
            self.assertEqual(EXT._public_wrapper(str(rival_dir), str(wrap)), str(wrap))

        # Root-owned group-writable wrapper is rejected.
        def root_group_writable(fd, path=None):
            st = real_fstat(fd)
            return SimpleNamespace(st_uid=0, st_gid=0, st_mode=(st.st_mode & ~0o002) | 0o020)
        with mock.patch.object(EXT, '_fstat', root_group_writable):
            self.assertEqual(EXT._public_wrapper(str(rival_dir), str(wrap)), str(rival))

        # World-writable wrapper is rejected.
        wrap.chmod(0o777)
        try:
            self.assertEqual(EXT._public_wrapper(str(rival_dir), str(wrap)), str(rival))
        finally:
            wrap.chmod(0o755)

        # Wrapper inside .frostline/ (or symlink pointing there) is rejected.
        proj_wrap = self.executable(self.root / '.frostline' / 'bin', 'frostline', 'exit 0\n')
        self.assertEqual(EXT._public_wrapper(str(rival_dir), str(proj_wrap)), str(rival))
        link_wrap = self.root / 'link-dir' / 'frostline'
        link_wrap.parent.mkdir(parents=True, exist_ok=True)
        link_wrap.symlink_to(proj_wrap)
        self.assertEqual(EXT._public_wrapper(str(rival_dir), str(link_wrap)), str(rival))

    def test_mutation_checks(self):
        source = Path(EXT.__file__).read_text()
        mutations = (
            ('if not NAME.fullmatch(name):\n        return None\n    workflow',
             'if False:\n        return None\n    workflow', self.test_name_grammar),
            ('if found := _caller_open(candidate, cwd):', 'if found := (candidate, os.open(candidate, os.O_RDONLY)):', self.test_caller_symlinks_check_resolved_target),
            ('if restricted or shipped_only:', 'if shipped_only:', self.test_member_without_a_shipped_extension_never_resolves_path),
        )
        for old, new, check in mutations:
            with self.subTest(check=check.__name__):
                self.assertEqual(source.count(old), 1)
                mutant = {}
                exec(compile(source.replace(old, new), '<mutation>', 'exec'), mutant)
                # The individual tests use subTest, which records failures instead of raising
                # inside a running unittest. Turn it into a no-op context for the mutant run.
                resolve_open = FunctionType(mutant['resolve_open'].__code__, EXT.__dict__)
                resolve_open.__kwdefaults__ = mutant['resolve_open'].__kwdefaults__
                with mock.patch.object(self, 'subTest', side_effect=lambda **_: mock.MagicMock()), \
                        mock.patch.object(EXT, 'resolve_open', resolve_open), self.assertRaises(AssertionError):
                    check()
