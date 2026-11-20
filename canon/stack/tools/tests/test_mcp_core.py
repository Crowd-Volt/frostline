import json
import unittest
from unittest.mock import patch

import test_mcp_lean

mcp = test_mcp_lean.mcp


class Core(unittest.TestCase):
    def test_list_is_small_and_all_still_lists_old_tools(self):
        with patch.object(mcp, 'reply') as reply, patch.object(mcp, 'TOOLS_MODE', 'core'):
            mcp.handle({'method': 'tools/list', 'id': 1})
        listed = reply.call_args.args[1]['tools']
        expected = [
            'up', 'down', 'status', 'add', 'look', 'tap_label', 'tap', 'type', 'swipe', 'key', 'back',
            'wait_for', 'wait_stable', 'logs', 'do', 'run', 'help', 'cli',
        ]
        if any(name == 'control' for name, _, _ in mcp.TOOLS):
            expected.append('control')
        self.assertEqual([item['name'] for item in listed], expected)
        self.assertLess(len(mcp.dumps(reply.call_args.args[1]).encode()), 12_000,
                        'Compact tools/list result must be under 12,000 UTF-8 bytes')
        with patch.object(mcp, 'reply') as reply, patch.object(mcp, 'TOOLS_MODE', 'all'):
            mcp.handle({'method': 'tools/list', 'id': 1})
        self.assertIn('first_hour', {item['name'] for item in reply.call_args.args[1]['tools']})

    def test_core_recovery_names_an_advertised_tool_and_keeps_the_device(self):
        with patch.object(mcp, 'TOOLS_MODE', 'core'):
            record = {'ok': False, 'next': 'frostline doctor --last'}
            mcp.format_next(record, 'd2')
            self.assertEqual(record['next'], {'tool': 'cli', 'arguments': {'argv': ['doctor', '--last'], 'device': 'd2'}})
        with patch.object(mcp, 'TOOLS_MODE', 'all'):
            self.assertEqual(mcp.next_call('frostline doctor --last'), {'tool': 'doctor', 'arguments': {'last': True}})

    def test_follow_up_failure_has_a_core_recovery_call(self):
        failure = (3, '{"ok":false,"error":"not-ready","next":"frostline doctor --last"}', '')
        settled = (0, '{"ok":true,"settled":true}', '')
        for name, args, responses in (
                ('look', {}, [failure]),
                ('tap', {'x': 10, 'y': 20, 'then': 'look'}, [settled, failure]),
                ('do', {'steps': [{'tool': 'tap', 'arguments': {'x': 10, 'y': 20}}]}, [failure, settled])):
            with self.subTest(tool=name), patch.object(mcp, 'cli', side_effect=responses):
                result = mcp.call_tool(name, dict(args, device='d2'))
                text = json.loads(result['content'][-1]['text'])
                self.assertTrue(result['isError'])
                self.assertEqual(text['next'], {'tool': 'cli', 'arguments': {'argv': ['doctor', '--last'], 'device': 'd2'}})

    def test_help_routes_a_deferred_verb_through_cli(self):
        with patch.object(mcp, 'TOOLS_MODE', 'core'):
            help_text = json.dumps({'ok': True, 'verbs': [{'name': 'doctor'}, {'name': 'up'}]})
            result = json.loads(mcp.help_for_mcp({}, help_text))
        self.assertEqual(result['verbs'][0]['mcp'], {'tool': 'cli', 'arguments': ['argv', 'device']})
        self.assertNotIn('secrets_file', result['verbs'][1]['mcp']['arguments'])

    def test_old_tool_can_still_be_called(self):
        with patch.object(mcp, 'cli', return_value=(0, '{"ok":true,"apps":[]}', '')) as cli:
            result = mcp.call_tool('apps', {})
        self.assertFalse(result['isError'])
        cli.assert_called_once()

    def test_cli_never_takes_device_from_argv_or_dispatches_private_verbs(self):
        for argv in (['status', '--device=d3'], ['_evidence'], ['cli'], ['status', '--', '--device=d3']):
            with self.subTest(argv=argv), patch.object(mcp, 'cli') as cli:
                result = mcp.call_tool('cli', {'argv': argv})
                self.assertTrue(result['isError'])
                cli.assert_not_called()

    def test_cli_returns_compact_json_on_the_selected_device(self):
        with patch.object(mcp, 'cli', return_value=(0, '{ "cmd": "find", "ok": true }', '')) as cli:
            result = mcp.call_tool('cli', {'device': 'd2', 'argv': ['find', 'General']})
        self.assertFalse(result['isError'])
        self.assertEqual(json.loads(result['content'][0]['text']),
                         {'ok': True, 'next': {'tool': 'look', 'arguments': {'device': 'd2'}}})
        self.assertEqual(cli.call_args.args[0], ['--device', 'd2', 'find', 'General'])

    def test_scoped_http_checks_cli_arguments_and_uses_the_pinned_device(self):
        from types import SimpleNamespace
        import frostline_serve as serve

        session = SimpleNamespace(rec={'scopes': ['drive'], 'devices': ['d2'], 'name': 'test'}, token_hash='test')
        with patch.object(serve, 'area') as area:
            msg = {'params': {'name': 'cli', 'arguments': {'argv': ['find', 'General']}}}
            self.assertEqual(serve.mcp_check(session, msg), ('cli', 'd2', ['find', 'General']))
            self.assertEqual(msg['params']['arguments']['device'], 'd2')
            for args in ({'argv': ['add', 'MyApp.app']}, {'argv': ['status'], 'device': 'd3'}):
                with self.assertRaises(serve.Refused):
                    serve.mcp_check(session, {'params': {'name': 'cli', 'arguments': args}})
