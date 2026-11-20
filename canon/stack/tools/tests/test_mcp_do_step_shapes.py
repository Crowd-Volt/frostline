"""Eval run 1, S3 (7 runs): `do` with {"tap_label": "Username"}, {"tap": {"x": 201, "y": 186}} or "tap-label X" was rejected with the Maestro
command list and no sign of the valid form. The shapes agents write are accepted; what is still wrong shows the valid form.
Run: python3 -m unittest canon/stack/tools/tests/test_mcp_do_step_shapes.py"""
from _scratch import scratch_dir
import importlib.util
import os
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location('frostline_mcp_do', HERE / 'frostline_mcp.py')
    mcp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp)
    return mcp


class Shapes(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(HERE.parent), 'FROSTLINE_STATE': scratch_dir(self.addCleanup, prefix='fl-do-')})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.mcp = load()

    def test_the_shapes_from_the_eval_runs_become_tool_steps(self):
        N = self.mcp.normalize_do_step
        self.assertEqual(N({'tap_label': 'Username'}), {'tool': 'tap_label', 'arguments': {'label': 'Username'}})
        self.assertEqual(N({'tap': {'x': 201, 'y': 186}}), {'tool': 'tap', 'arguments': {'x': 201, 'y': 186}})
        self.assertEqual(N({'tap-label': 'Sign in', 'expect': {'visible': ['Home']}}),
                         {'tool': 'tap_label', 'arguments': {'label': 'Sign in'}, 'expect': {'visible': ['Home']}})
        self.assertEqual(N({'type': 'hello'}), {'tool': 'type', 'arguments': {'text': 'hello'}})
        self.assertEqual(N({'wait_for': {'label': 'Done', 'timeout': 5}}), {'tool': 'wait_for', 'arguments': {'label': 'Done', 'timeout': 5}})
        self.assertEqual(N({'back': True}), {'tool': 'back', 'arguments': {}})
        self.assertEqual(N('tap-label "Tapped 0×"'), {'tool': 'tap_label', 'arguments': {'label': 'Tapped 0×'}})
        self.assertEqual(N('tap 200 400'), {'tool': 'tap', 'arguments': {'x': 200.0, 'y': 400.0}})
        self.assertEqual(N('back'), {'tool': 'back', 'arguments': {}})

    def test_what_is_not_a_tool_step_is_left_alone(self):
        N = self.mcp.normalize_do_step
        for step in ({'tool': 'tap_label', 'arguments': {'label': 'x'}}, {'tapOn': 'General'}, {'inputText': 'a'}, {'launchApp': {}},
                     {'tap_label': ['a']}, 'tapOn: General', 'launchApp', 5, {'tap_label': 'a', 'type': 'b'}):
            with self.subTest(step=step):
                self.assertEqual(N(step), step)

    def test_a_sequence_of_agent_shapes_runs_as_tool_steps_and_maestro_stays_maestro(self):
        steps = [{'tap_label': 'Username'}, {'type': 'ann'}, 'tap-label "Sign in"']
        self.assertFalse(self.mcp.uses_flow_steps(steps))
        self.assertTrue(all(s['tool'] for s in steps))   # normalized in place: run_steps sees the tool steps
        maestro = [{'tapOn': 'General'}, {'assertVisible': 'About'}]
        self.assertTrue(self.mcp.uses_flow_steps(maestro))
        self.assertEqual(maestro, [{'tapOn': 'General'}, {'assertVisible': 'About'}])

    def test_mixing_says_what_a_tool_step_is(self):
        with self.assertRaises(ValueError) as e:
            self.mcp.uses_flow_steps([{'tool': 'tap_label', 'arguments': {'label': 'a'}}, {'tapOn': 'b'}])
        self.assertIn('{"tool": "tap_label", "arguments": {"label": "General"}', str(e.exception))

    def test_an_unsupported_step_shows_the_valid_form(self):
        mcp = self.mcp
        reply = {'ok': False, 'error': 'unsupported', 'message': "inline-do step 1: Maestro command 'frob' is not supported (supported: tapOn)", 'steps_done': 0}
        with mock.patch.object(mcp, 'run_inline_flow', return_value=dict(reply)), mock.patch.object(mcp, 'cli', return_value=(0, '{}', '')):
            result = mcp.call_tool('do', {'steps': [{'frob': 'x'}]})
        import json
        r = json.loads(result['content'][-1]['text'].splitlines()[-1])
        self.assertEqual(r['valid_step']['tool'], 'tap_label')
        self.assertIn('A tool step is {"tool": "tap_label"', r['message'])
        self.assertIn('tap_label', r['message'])

    def test_the_schema_and_description_show_one_example(self):
        do = next(t for t in self.mcp.TOOLS if t[0] == 'do')
        self.assertIn('{"tool": "tap_label", "arguments": {"label": "General"}', do[1])
        self.assertIn('also accepted: {\\"tap_label\\"' .replace('\\"', '"'), do[2]['properties']['steps']['items']['description'])


if __name__ == '__main__':
    unittest.main()
