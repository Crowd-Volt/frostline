import json
import unittest
from unittest.mock import patch

import test_mcp_lean

mcp = test_mcp_lean.mcp


class Do(unittest.TestCase):
    def reply(self, **fields):
        return 0, json.dumps(dict(ok=True, **fields)), ''

    def test_runs_steps_in_order_with_an_expectation_and_final_labels(self):
        steps = [
            {'tool': 'tap_label', 'arguments': {'label': 'General'}, 'expect': {'visible': ['About']}},
            {'tool': 'wait_for', 'arguments': {'label': 'About'}},
        ]
        replies = [self.reply(settled=True), self.reply(), self.reply(), self.reply(still=True),
                   self.reply(labels=[{'label': 'About'}])]
        with patch.object(mcp, 'cli', side_effect=replies) as cli:
            result = mcp.call_tool('do', {'device': 'd2', 'steps': steps})
        self.assertEqual([c.args[0][:3] for c in cli.call_args_list],
                         [['--device', 'd2', verb] for verb in ('tap-label', 'expect', 'wait-for', 'wait-stable', 'look')])
        text = result['content'][0]['text']
        self.assertLessEqual(len(text.encode('utf-8')), 128)
        self.assertEqual(json.loads(text),
                         {'ok': True, 'steps_done': 2, 'labels': [{'label': 'About'}], 'settled': True,
                          'next': {'tool': 'look', 'arguments': {'device': 'd2'}}})

    def test_expectation_failure_stops_before_the_next_action(self):
        steps = [{'tool': 'back', 'expect': {'gone': ['About']}}, {'tool': 'back'}]
        failure = (16, '{"ok":false,"error":"expectation","message":"About remained"}', '')
        with patch.object(mcp, 'cli', side_effect=[self.reply(), failure, self.reply(labels=[{'label': 'About'}])]) as cli:
            result = mcp.call_tool('do', {'steps': steps})
        self.assertTrue(result['isError'])
        self.assertEqual([c.args[0][0] for c in cli.call_args_list], ['back', 'expect', 'look'])
        record = json.loads(result['content'][0]['text'])
        self.assertEqual(record['failed_step'], 1)
        self.assertEqual(record['steps_done'], 0)
        self.assertEqual(record['failed_at'], 'expect')
        self.assertEqual(record['message'], 'About remained')
        self.assertEqual(record['labels'], [{'label': 'About'}])

    def test_prevalidates_later_steps_before_any_input(self):
        steps = [{'tool': 'back'}, {'tool': 'tap', 'arguments': {'x': 10, 'device': 'another'}}]
        with patch.object(mcp, 'cli') as cli:
            result = mcp.call_tool('do', {'steps': steps})
        cli.assert_not_called()
        self.assertTrue(result['isError'])
        self.assertEqual(json.loads(result['content'][0]['text'])['error'], 'usage')

    def test_inline_maestro_steps_use_stdin_and_the_same_do_dispatch(self):
        steps = [{'tapOn': 'General'}, {'assertVisible': 'About'}]
        def cli(argv, **options):
            self.assertEqual(argv, ['--device', 'd2', 'do', '-'])
            self.assertEqual(json.loads(mcp.STDIN.pop()), {'steps': steps})
            return self.reply(steps_done=2, labels=[{'label': 'About'}])
        with patch.object(mcp, 'cli', side_effect=cli):
            result = mcp.call_tool('do', {'device': 'd2', 'steps': steps})
        self.assertEqual(json.loads(result['content'][0]['text'])['steps_done'], 2)

    def test_wait_stable_and_single_tool_options_work_inside_do(self):
        steps = [{'tool': 'tap', 'arguments': {'x': 10, 'y': 20, 'device': 'd2', 'then': 'look'}},
                 {'tool': 'wait_stable', 'arguments': {'or_after': 2}}]
        plan = mcp.step_plan(steps, 'd2')
        self.assertEqual(plan[0][0], ['tap', 10, 20])
        self.assertIn('--or-after=2', plan[1][0])

    def test_human_lease_refuses_do_without_an_extra_tree_call(self):
        refusal = {'ok': False, 'error': 'human-has-control', 'holder': 'Owner', 'since': '2026-11-19T00:00:00Z',
                   'idle_remaining_s': 42, 'next': 'frostline control take'}
        with patch.object(mcp, 'cli', return_value=(19, json.dumps(refusal), '')) as cli:
            result = mcp.call_tool('do', {'steps': [{'tool': 'back'}, {'tool': 'back'}]})
        cli.assert_called_once()
        record = json.loads(result['content'][0]['text'])
        self.assertTrue(result['isError'])
        expected = dict(refusal, failed_step=1, steps_done=0, failed_at='action')
        if any(name == 'control' for name, _, _ in mcp.TOOLS):
            expected['next'] = {'tool': 'control', 'arguments': {'action': 'take'}}
        elif hasattr(mcp, 'finish_tool_result'):
            expected['next_note'] = refusal['next']
            expected['next'] = {'tool': 'look', 'arguments': {}}
        self.assertEqual(record, expected)
