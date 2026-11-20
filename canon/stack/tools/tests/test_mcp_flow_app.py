"""DOGFOOD-4: a cold MCP flow lacked the CLI's app selector, so an inline YAML flow on an idle device failed in 0.3 s and the agent
had to learn `up` first (a 21.9 s detour). The MCP flow tool now takes `app` (and `live`) and hands them to the CLI's own selector."""
from _scratch import scratch_dir
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]


def load_mcp(case):
    patcher = mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(HERE.parent), 'FROSTLINE_STATE': scratch_dir(case.addCleanup, prefix='fl-fa-')})
    patcher.start()
    case.addCleanup(patcher.stop)
    spec = importlib.util.spec_from_file_location('frostline_mcp_flow_app', HERE / 'frostline_mcp.py')
    mcp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp)
    return mcp


class FlowApp(unittest.TestCase):
    def setUp(self):
        self.mcp = load_mcp(self)

    def argv(self, **a):
        return self.mcp.argv_for('flow', a)

    def test_the_schema_offers_app_and_live(self):
        tool = next(t for t in self.mcp.TOOLS if t[0] == 'flow')
        self.assertTrue({'app', 'live', 'yaml', 'file', 'dry_run'} <= set(tool[2]['properties']))
        self.assertFalse(tool[2]['additionalProperties'])
        self.assertIn('idle device', tool[2]['properties']['app']['description'])

    def test_app_reaches_the_cli_as_one_token(self):
        for app in ('settings', 'My App', '-odd', '/home/me/My.app'):
            with self.subTest(app=app):
                argv = self.argv(file='/home/me/login.yaml', app=app)
                self.assertEqual(argv[0], 'flow')
                self.assertIn('--app=' + app, argv)   # one token: a value starting with "-" stays this option's value
        self.assertIn('--live', self.argv(file='/home/me/x.json', live=True))
        self.assertNotIn('--live', self.argv(file='/home/me/x.json'))
        self.assertFalse(any(x.startswith('--app') for x in self.argv(file='/home/me/x.yaml')))   # unchanged without it

    def test_inline_yaml_with_an_app_is_one_call(self):
        argv = self.argv(yaml='appId: com.apple.Preferences\n---\n- launchApp\n', app='settings')
        self.assertIn('--app=settings', argv)
        self.assertTrue(argv[1].endswith('.yaml'))

    def test_a_bad_app_is_refused_before_any_cli_call(self):
        for app in ('', '   ', 5, ['x']):
            with self.subTest(app=app):
                with self.assertRaises(ValueError):
                    self.argv(file='/home/me/x.yaml', app=app)

    def test_the_cli_error_names_the_way_out(self):
        src = (HERE / 'frostline.py').read_text()
        i = src.index("raise Fail('usage', 'YAML cold launch requires --app NAME or PATH")
        self.assertIn("flow tool\\'s app argument", src[i:i + 500])


if __name__ == '__main__':
    unittest.main()
