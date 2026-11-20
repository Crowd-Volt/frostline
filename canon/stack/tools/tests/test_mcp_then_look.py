import json
import unittest
from unittest.mock import patch

import test_mcp_lean

mcp = test_mcp_lean.mcp


def reply(**fields):
    return 0, json.dumps(dict(ok=True, **fields)), ''


class ThenLook(unittest.TestCase):
    def invoke(self, name, args, replies):
        with patch.object(mcp, 'cli', side_effect=replies) as cli:
            result = mcp.call_tool(name, args)
        text = result['content'][-1]['text']
        if not result.get('isError'):
            self.assertLessEqual(len(text.encode('utf-8')), 128)
        record = json.loads(text)
        commands = [c.args[0] for c in cli.call_args_list]
        return record, commands, result.get('isError', False)

    def test_action_that_already_settled_reads_only_the_final_labels(self):
        labels = [{'label': 'General'}]
        record, commands, failed = self.invoke('tap', {'x': 10, 'y': 20, 'device': 'd2', 'then': 'look'},
                                               [reply(settled=True, effect={'screen_changed': True}), reply(labels=labels)])
        self.assertFalse(failed)
        self.assertEqual(record, {'ok': True, 'labels': labels, 'settled': True,
                                  'next': {'tool': 'look', 'arguments': {'device': 'd2'}}})
        self.assertEqual(commands, [['--device', 'd2', 'tap', 10, 20], ['--device', 'd2', 'look']])

    def test_stale_screen_receipt_survives_lean_and_followup(self):
        effect = {
            'screen_changed': False, 'tree_changed': True, 'screen_may_be_stale': True,
            'note': 'Screen may be stale.',
            'check': "frostline logs --run s --native --grep 'frostline-host-request throttled'",
        }
        action = reply(settled=True, effect=effect)
        self.assertEqual(mcp.lean('swipe', json.loads(action[1]))['effect'], effect)
        with patch.object(mcp, 'cli', side_effect=[action, reply(labels=[])]):
            response = mcp.call_tool('swipe', {'x1': 10, 'y1': 200, 'x2': 10, 'y2': 100, 'then': 'look'})
        self.assertEqual(json.loads(response['content'][-1]['text'])['effect'], effect)

    def test_wait_for_waits_for_stability_before_look(self):
        record, commands, failed = self.invoke('wait_for', {'label': 'General', 'then': 'look'},
                                               [reply(), reply(still=False), reply(labels=[])])
        self.assertFalse(failed)
        self.assertFalse(record['settled'])
        self.assertEqual([cmd[0] for cmd in commands], ['wait-for', 'wait-stable', 'look'])

    def test_failed_action_stops_the_chain_and_preserves_error(self):
        record, commands, failed = self.invoke('wait_for', {'label': 'General', 'then': 'look'},
                                               [(5, '{"ok":false,"error":"timeout"}', '')])
        self.assertTrue(failed)
        self.assertEqual(record['error'], 'timeout')
        self.assertEqual(len(commands), 1)

    def test_invalid_then_or_no_wait_conflict_refuses_before_acting(self):
        for args in ({'then': 'other'}, {'then': 'look', 'no_wait': True}):
            record, commands, failed = self.invoke('tap', dict(args, x=10, y=20), [])
            self.assertTrue(failed)
            self.assertEqual(record['error'], 'usage')
            self.assertEqual(commands, [])

    def test_failed_look_says_the_action_already_ran(self):
        record, commands, failed = self.invoke('tap', {'x': 10, 'y': 20, 'then': 'look'},
                                               [reply(settled=True), (5, '{"ok":false,"error":"gone"}', '')])
        self.assertTrue(failed)
        self.assertEqual(record['failed_at'], 'look')
        self.assertTrue(record['action_completed'])
        self.assertEqual(len(commands), 2)
