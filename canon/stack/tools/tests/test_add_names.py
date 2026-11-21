"""Name refusals stay ahead of source access on every add entry point."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
import frostline_client as Client
import frostline_mcp as MCP
import frostline_mcp_member as Member
import frostline_users as Users


class AddNames(unittest.TestCase):
    cases = (
        ({'device': 'd' * 17}, 'at most 16 characters (got 17)'),
        ({'device': 'auto'}, 'auto is for up'),
        ({'name': 'm' * 65 + '/App'}, 'at most 64 characters (got 65)'),
        ({'name': 'a' * 201}, 'at most 200 characters (got 201)'),
        ({'name': 'é' * 117}, 'at most 232 filename bytes (got 234)'),
    )

    def test_installed_client_and_service_refuse_before_looking_up_source(self):
        with tempfile.TemporaryDirectory() as state:
            env = dict(os.environ, FROSTLINE_STATE=state, FROSTLINE_OUTPUT='json', FROSTLINE_NO_PYCACHE='1')
            env.pop('FROSTLINE_DEVICE', None)
            for entry in ('frostline_client.py', 'frostline.py'):
                for args, message in self.cases:
                    with self.subTest(entry=entry, args=args):
                        argv = ['add', '/nonexistent/Fixture.app'] + ['--%s=%s' % item for item in args.items()]
                        result = subprocess.run([sys.executable, str(TOOLS / entry), *argv], env=env,
                                                capture_output=True, text=True, timeout=5)
                        self.assertEqual(result.returncode, 2, result.stderr)
                        self.assertIn(message, json.loads(result.stdout)['message'])

    def test_environment_device_refusal_precedes_staging(self):
        with patch.dict(os.environ, FROSTLINE_DEVICE='d' * 17), patch.object(Client, 'DEVICE_ARG', None), \
                patch.object(sys, 'argv', ['frostline', 'add', 'Fixture.app']), \
                patch.object(Client, 'stage_root') as stage, patch.object(Client, '_out_fail', return_value=2) as fail:
            with self.assertRaises(SystemExit) as stopped:
                Client.main()
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn('at most 16 characters (got 17)', fail.call_args.args[2])
        stage.assert_not_called()

    def test_mcp_add_refuses_before_dispatching(self):
        for args, message in self.cases:
            with self.subTest(args=args):
                request = dict(args, source='/nonexistent/Fixture.app')
                with patch.object(MCP, 'cli') as invoke:
                    reply = MCP.call_tool('add', request)
                    invoke.assert_not_called()
                self.assertTrue(reply['isError'])
                self.assertIn(message, json.loads(reply['content'][0]['text'])['message'])
                member_reply = Member.member_call('add', request, None, invoke)
                invoke.assert_not_called()
                self.assertIn(message, member_reply['message'])

    def test_supported_boundaries_and_spaces(self):
        self.assertIsNone(Users.device_name_error('d' * 16))
        self.assertTrue(Users.valid_app_name('m' * 64 + '/' + 'a' * 200))
        self.assertTrue(Users.valid_app_name('é' * 116))
        self.assertTrue(Users.valid_app_name('member/Ice Cubes'))
