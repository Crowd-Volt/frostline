"""lab 4: `frostline client --script` installs the laptop client in one command (no repo checkout), checked by sha256."""
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock
from runpy import run_path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_laptop as L   # noqa: E402


def script():
    buf = io.StringIO()
    with redirect_stdout(buf):
        L.run(['--script'], release='test')
    return buf.getvalue()


class LaptopClient(unittest.TestCase):
    def test_client_found_in_repo_layout(self):
        self.assertEqual(L.client_path().name, 'frostline')

    def test_script_installs_the_same_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, HOME=d, FROSTLINE_BIN=d + '/bin')
            r = subprocess.run(['sh', '-s'], input=script(), text=True, capture_output=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(Path(d, 'bin/frostline').read_bytes(), L.client_path().read_bytes())
            self.assertTrue(os.access(Path(d, 'bin/frostline'), os.X_OK))
            self.assertIn('frostline mcp install --client claude --device ', r.stdout)

    def test_installer_stops_when_context_setup_fails(self):
        with tempfile.TemporaryDirectory() as d:
            ssh = Path(d, 'ssh')
            ssh.write_text('#!/bin/sh\nexit 255\n')
            ssh.chmod(0o755)
            env = dict(os.environ, PATH=d + os.pathsep + os.environ['PATH'],
                       FROSTLINE_REMOTE_HOME=d + '/cfg', FROSTLINE_BIN=d + '/bin')
            run = subprocess.run(['sh', '-s', 'ssh://dogfood@box'], input=script(), text=True,
                                 capture_output=True, env=env)
            self.assertEqual(run.returncode, 125)
            self.assertIn('"error": "unreachable"', run.stdout)
            self.assertNotIn('next:  frostline up', run.stdout)
            self.assertNotIn('MCP:', run.stdout)

    def test_registers_the_laptop_transport_and_installs_the_skill(self):
        client = run_path(str(L.client_path()))
        transport = mock.Mock()
        skill = b'---\nname: frostline\n---\n'
        transport.run.return_value = subprocess.CompletedProcess([], 0, stdout=skill)
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': directory}):
            with mock.patch('shutil.which', return_value='/test/claude'), mock.patch('subprocess.run') as register:
                register.return_value = subprocess.CompletedProcess([], 0)
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(client['verb'](transport, {'name': 'box'}, [
                        'mcp', 'install', '--client', 'claude', '--device', 'my-slot',
                    ]), 0)
            transport.run.assert_called_once_with(['skill', '--print'], capture=True, timeout=30)
            command = register.call_args.args[0]
            self.assertEqual(command[:7], ['/test/claude', 'mcp', 'add', '--scope', 'user', 'frostline', '--env'])
            self.assertEqual(command[7], 'FROSTLINE_REMOTE_HOME=' + str(client['HOME'].resolve()))
            self.assertEqual(command[8:], ['--', str(L.client_path()), '--context', 'box', 'mcp', '--device', 'my-slot'])
            self.assertEqual(Path(directory, 'skills/frostline/SKILL.md').read_bytes(), skill)

    def test_mcp_honors_the_explicit_device(self):
        client = run_path(str(L.client_path()))
        transport = mock.Mock()
        proxy = mock.Mock(return_value=0)
        with mock.patch.dict(client['verb'].__globals__, {'mcp_proxy': proxy}):
            self.assertEqual(client['verb'](transport, {'name': 'box', 'team': True, 'user': 'alice'},
                                            ['mcp', '--device', 'my-slot']), 0)
        proxy.assert_called_once_with(transport, {'name': 'box', 'team': True, 'user': 'alice'}, ['--device', 'my-slot'])

    def test_tampered_script_installs_nothing(self):
        s = script()
        i = s.index('FROSTLINE_CLIENT_B64\n') + len('FROSTLINE_CLIENT_B64\n')
        bad = s[:i] + ('A' if s[i] != 'A' else 'B') + s[i + 1:]
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run(['sh', '-s'], input=bad, text=True, capture_output=True, env=dict(os.environ, HOME=d, FROSTLINE_BIN=d + '/bin'))
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(Path(d, 'bin/frostline').exists())

    def test_json_names_the_one_command(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            L.run([])
        self.assertIn('frostline client --script | sh -s ssh://', buf.getvalue())


if __name__ == '__main__':
    unittest.main()
