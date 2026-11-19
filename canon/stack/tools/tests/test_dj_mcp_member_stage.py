"""DJ trace audit 2026-11-18, section 4 rows 4, 10, 11.
Row 4:  MCP add {source: /var/tmp/member-dj/SampleApp.app, name: DJ, metro_url: 127.0.0.1:8097, no_warm} ->
        ok:false, error:permission, "input needs a member-produced snapshot; retry through the frostline command"
Row 11: MCP report {out: /var/tmp/member-dj, shots: 1} ->
        ok:false, error:permission, "on a shared box a member path must be inside your own stage (/var/tmp/frostline-stage-1001/)…"
Row 10: CLI add … --name DJ --no-warm --force (no --metro-url) -> ok, launch.metro_url "127.0.0.1:8097", and not a word.
An agent that holds only the MCP has no CLI: the member's side of `frostline mcp` stages those paths itself."""
import argparse
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import frostline_mcp_member as MM   # noqa: E402

os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))


class MemberCalls(unittest.TestCase):
    def test_member_calls_use_the_installed_cli_with_unstaged_paths(self):
        from subprocess import CompletedProcess

        for tool, args, argv in (
            ('add', {'source': '/my/DJ.app', 'name': 'DJ'}, ['add', '/my/DJ.app', '--name=DJ']),
            ('push_file', {'app': '/my/DJ.app', 'source': '/my/input.txt'}, ['push-file', '/my/DJ.app', '/my/input.txt']),
            ('report', {'out': '/my/reports'}, ['report', '--out=/my/reports']),
        ):
            with self.subTest(tool=tool):
                invoke = mock.Mock(return_value=CompletedProcess([], 0, b'{"ok":true}\n'))
                result = MM.member_call(tool, args, 'd2', invoke)
                self.assertTrue(result['ok'])
                self.assertEqual(invoke.call_args.args[0][:2], ['--device', 'd2'])
                self.assertEqual(invoke.call_args.args[0][2:2 + len(argv)], argv)

    def test_bare_app_directory_is_passed_as_a_local_file(self):
        from subprocess import CompletedProcess

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / 'Example.app').mkdir()
            old = Path.cwd()
            try:
                os.chdir(directory)
                invoke = mock.Mock(return_value=CompletedProcess([], 0, b'{"ok":true}\n'))
                self.assertTrue(MM.member_call('up', {'app': 'Example.app'}, None, invoke)['ok'])
                self.assertIn('--app=' + str(directory / 'Example.app'), invoke.call_args.args[0])
            finally:
                os.chdir(old)

    def test_publication_failure_and_quoted_paths_survive_json(self):
        from subprocess import CompletedProcess

        recovery = {'path': '/tmp/a"b\\c', 'target': '/tmp/d"e'}
        body = {'ok': False, 'error': 'publication', 'recovery': [recovery]}
        invoke = mock.Mock(return_value=CompletedProcess([], 125, json.dumps(body).encode()))
        request = {'id': 1, 'method': 'tools/call', 'params': {'name': 'report', 'arguments': {'out': '/tmp/d"e'}}}
        result = json.loads(MM.local_reply(request, invoke, None))['result']
        self.assertTrue(result['isError'])
        self.assertEqual(json.loads(result['content'][0]['text'])['recovery'], [recovery])

    def test_member_up_uses_the_same_default_presentation(self):
        from subprocess import CompletedProcess

        result = {'ok': True, 'state': 'ready', 'boot': {'first_frame': 9}}
        invoke = mock.Mock(return_value=CompletedProcess([], 0, json.dumps(result).encode()))
        compact = MM.member_call('up', {'app': 'Sample'}, None, invoke)
        full = MM.member_call('up', {'app': 'Sample', 'details': True}, None, invoke)
        self.assertEqual(compact['state'], 'ready')
        self.assertNotIn('boot', compact)
        self.assertEqual(full['boot'], result['boot'])

    def test_a_missing_member_result_names_the_tool_for_help(self):
        from subprocess import CompletedProcess

        invoke = mock.Mock(return_value=CompletedProcess([], 125, b''))
        result = MM.member_call('report', {}, None, invoke)
        self.assertEqual(result['error'], 'member-cli')
        self.assertEqual(result['next'], {'tool': 'help', 'arguments': {'verb': 'report'}})

    def test_tool_notification_never_runs_a_member_command(self):
        invoke = mock.Mock()
        self.assertEqual(MM.local_reply({'method': 'tools/call', 'params': {'name': 'add'}}, invoke, None), b'')
        invoke.assert_not_called()


class TraceRow10Metro(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
        cls._state = tempfile.TemporaryDirectory()
        os.environ.setdefault('FROSTLINE_STATE', cls._state.name)
        spec = importlib.util.spec_from_file_location('fl_djmetro', HERE / 'frostline.py')
        cls.fl = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, 'argv', ['frostline']):
            spec.loader.exec_module(cls.fl)

    def app(self, d, url='127.0.0.1:8097'):
        p = Path(d) / 'DJ.app'
        p.mkdir()
        if url:
            (Path(d) / 'DJ.launch.json').write_text(json.dumps({'metro_url': url, 'metro_bundle_sha256': None}))
        return {'name': 'DJ', 'path': str(p), **({'launch': {'metro_url': url, 'metro_bundle_sha256': None}} if url else {})}

    def test_a_re_add_without_metro_url_says_it_kept_the_stored_one(self):
        with tempfile.TemporaryDirectory() as d:
            info = self.app(d)
            self.fl._add_metro_note(argparse.Namespace(source='X.app', metro_url=None, metro_bundle_sha256=None, no_metro=False, force=True), info)
            self.assertEqual(info['launch']['metro_url'], '127.0.0.1:8097')   # kept, as before
            self.assertEqual(info['metro']['kept'], '127.0.0.1:8097')          # and now said (the trace: nothing)
            self.assertIn('--no-metro', info['metro']['note'])

    def test_no_metro_removes_it_and_a_new_url_or_no_stored_url_adds_no_note(self):
        with tempfile.TemporaryDirectory() as d:
            info = self.app(d)
            self.fl._add_metro_note(argparse.Namespace(source='X.app', metro_url=None, metro_bundle_sha256=None, no_metro=True), info)
            self.assertNotIn('launch', info)
            self.assertFalse((Path(d) / 'DJ.launch.json').exists())
            self.assertEqual(info['metro'], {'removed': '127.0.0.1:8097'})
        with tempfile.TemporaryDirectory() as d:
            info = self.app(d)
            self.fl._add_metro_note(argparse.Namespace(source='X.app', metro_url='127.0.0.1:8081', metro_bundle_sha256=None, no_metro=False), info)
            self.assertNotIn('metro', info)
        with tempfile.TemporaryDirectory() as d:
            info = self.app(d, url=None)
            self.fl._add_metro_note(argparse.Namespace(source='X.app', metro_url=None, metro_bundle_sha256=None, no_metro=False), info)
            self.assertNotIn('metro', info)

    def test_conflicting_settings_fail_before_reading_or_mutating_the_app(self):
        args = self.fl.parser().parse_args(['add', 'X.app', '--no-metro', '--metro-url', '127.0.0.1:8081'])
        with mock.patch.object(self.fl.H, 'added_unchanged') as check:
            with self.assertRaises(self.fl.Fail):
                self.fl.cmd_add(args)
        check.assert_not_called()

    def test_conflicting_settings_are_rejected_before_the_client_spools(self):
        import frostline_client as client
        from contextlib import redirect_stdout
        import io

        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / 'App.app'
            app.mkdir()
            for option in ('--metro-url', '--metro-u'):
                with self.subTest(option=option):
                    args = ['frostline', 'add', str(app), '--no-metro', option, '127.0.0.1:8081', '--json']
                    stdout = io.StringIO()
                    with mock.patch.object(sys, 'argv', args), mock.patch.object(self.fl.G, 'detach_stdin'), \
                            mock.patch.object(client, 'stage_root', return_value=Path(directory)), \
                            mock.patch.object(client, 'reserve_app_input'), \
                            mock.patch.object(client, 'write_app_source', side_effect=AssertionError('spooled conflicting add')), \
                            redirect_stdout(stdout):
                        with self.assertRaises(SystemExit) as result:
                            client.main()
                    self.assertEqual(result.exception.code, 2)
                    self.assertEqual(json.loads(stdout.getvalue())['error'], 'usage')

    def test_ambiguous_metro_option_returns_json_before_spooling(self):
        import frostline_client as client
        from contextlib import redirect_stdout
        import io

        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / 'App.app'
            app.mkdir()
            args = ['frostline', 'add', str(app), '--metro', '--json']
            stdout = io.StringIO()
            with mock.patch.object(sys, 'argv', args), mock.patch.object(self.fl.G, 'detach_stdin'), \
                    mock.patch.object(client, 'write_app_source', side_effect=AssertionError('spooled ambiguous add')), \
                    redirect_stdout(stdout):
                with self.assertRaises(SystemExit) as result:
                    client.main()
            self.assertEqual(result.exception.code, 2)
            error = json.loads(stdout.getvalue())
            self.assertEqual(error['error'], 'usage')
            self.assertIn('ambiguous option', error['message'])
            self.assertEqual(error['next'], 'frostline help add')

    def test_conflicting_settings_are_rejected_before_the_owner_gate(self):
        args = ['add', '-', '--no-metro', '--metro-url', '127.0.0.1:8081']
        with mock.patch.object(self.fl, 'ARGV', args), mock.patch.object(self.fl, 'MULTI', False), \
                mock.patch.object(self.fl.G, 'detach_stdin'), mock.patch.object(self.fl, 'emit') as emit, \
                mock.patch.object(self.fl, '_owner_gate') as owner:
            with self.assertRaises(SystemExit) as result:
                self.fl.main()
        self.assertEqual(result.exception.code, self.fl.EXIT['usage'])
        self.assertEqual(emit.call_args.args[0]['error'], 'usage')
        owner.assert_not_called()

    def test_the_option_reaches_the_cli_from_mcp_and_the_served_route(self):
        spec = importlib.util.spec_from_file_location('fl_djmetro_mcp', HERE / 'frostline_mcp.py')
        mcp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mcp)
        self.assertIn('--no-metro', mcp.argv_for('add', {'source': '/x/DJ.app', 'no_metro': True}))
        self.assertTrue(self.fl.parser().parse_args(['add', 'X.app', '--no-metro']).no_metro)
        self.assertIn("'--no-metro': 'F'", (HERE / 'frostline_serve.py').read_text())


if __name__ == '__main__':
    unittest.main()
