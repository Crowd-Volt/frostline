"""lab 4 L4-0252 (4.36 integration review, #414): an MCP tool argument can never become a CLI option.

Before: `up` with app "--clear-state" was inserted as an option (it cleared the app's data instead of naming an app), and an
option value or typed text starting with "-" was parsed as a flag. Now names and paths that start with "-" are refused,
option values travel as one `--name=value` token, free text goes after `--`, and the device must be a device name. Every
argv below is parsed by the real CLI parser.
"""
from _scratch import scratch_dir
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ['FROSTLINE_HOME'] = str(TOOLS.parents[1])
os.environ['FROSTLINE_STATE'] = scratch_dir(prefix='lab-l4-0252-')
sys.argv = ['frostline']
import frostline_mcp as mcp   # noqa: E402
import frostline as F         # noqa: E402

PARSER = F.parser()


def parsed(argv):
    return vars(PARSER.parse_args([str(x) for x in argv]))


class ReviewCases(unittest.TestCase):
    def test_up_app_cannot_be_an_option(self):
        with mock.patch.object(mcp, 'cli') as cli:
            r = mcp.call_tool('up', {'app': '--clear-state'})
        self.assertTrue(r['isError'])
        self.assertIn('must not start with', r['content'][0]['text'])
        cli.assert_not_called()

    def test_names_and_paths_refused(self):
        for tool, args in (('add', {'source': '-x.zip'}), ('push_file', {'app': '--all', 'source': '/s'}),
                           ('test', {'target': '--headless'}), ('flow', {'file': '-f.yaml'}), ('key', {'name': '--down'}),
                           ('strip', {'recording': '--out'}), ('motion', {'action': '--plot'}), ('doctor', {'run': '-r'}),
                           ('record', {'dir': '--stop'}), ('rotate', {'orientation': '--help'})):
            with self.subTest(tool=tool), self.assertRaises(ValueError):
                mcp.argv_for(tool, args)

    def test_device_must_be_a_name(self):
        for bad in ('--json', '-q', 'd1 --solo', '', 3):
            with self.subTest(dev=bad), mock.patch.object(mcp, 'cli') as cli:
                r = mcp.call_tool('status', {'device': bad}) if bad != '' else {'isError': True}
                self.assertTrue(r['isError'])
                cli.assert_not_called()
        with mock.patch.object(mcp, 'cli', return_value=(0, '{}', '')) as cli:
            self.assertFalse(mcp.call_tool('status', {'device': 'auto'})['isError'])
            self.assertEqual(cli.call_args[0][0][:2], ['--device', 'auto'])


class ParsedByTheCli(unittest.TestCase):
    def test_dash_text_stays_text(self):
        cases = (('type', {'text': '-5', 'via': 'hid'}, {'text': '-5', 'via': 'hid'}),
                 ('tap_label', {'label': '--Draft', 'wait': 3}, {'label': '--Draft', 'wait': 3.0}),
                 ('find', {'label': '-a', 'contains': True}, {'label': '-a', 'contains': True}),
                 ('wait_for', {'label': '--help', 'timeout': 5}, {'label': '--help', 'timeout': 5.0}))
        for tool, args, want in cases:
            with self.subTest(tool=tool):
                got = parsed(mcp.argv_for(tool, args))
                self.assertEqual({k: got[k] for k in want}, want)

    def test_dash_option_values_stay_values(self):
        got = parsed(mcp.argv_for('up', {'app': 'settings', 'name': '--clear-state', 'location': '-33.8,151.2'}))
        self.assertEqual((got['target'], got['name'], got['location'], got['clear_state']),
                         ('settings', '--clear-state', '-33.8,151.2', False))
        got = parsed(mcp.argv_for('tap_text', {'text': '-1 item'}))
        self.assertEqual(got['text'], '-1 item')

    def test_xctest_same_path_reaches_the_cli(self):
        mappings = ['/var/tmp/test inputs', '/var/tmp/results=/test/results', '-folder=/test/fixtures']
        args = {'target': '/var/tmp/Products', 'same_path': mappings}
        self.assertEqual(parsed(mcp.argv_for('test', args))['same_path'], mappings)
        self.assertEqual(parsed(mcp.argv_for('test', {'target': args['target']}))['same_path'], [])
        schema = next(schema for name, _, schema in mcp.TOOLS if name == 'test')
        self.assertEqual(schema['properties']['same_path']['items'], {'type': 'string'})
        for invalid in ('/var/tmp', {}, [False], [''], None):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'same_path'):
                mcp.argv_for('test', dict(args, same_path=invalid))


class NumericReview(unittest.TestCase):
    def test_all_numeric_properties_refuse_options_and_bools(self):
        for tool, _, schema in mcp.TOOLS:
            for key, spec in schema['properties'].items():
                if spec.get('type') in ('number', 'integer') or (tool == 'hold' and key in ('ms', 'move_ms', 'after_ms')):
                    for bad in ('--hold=5000', '--help', True, None, {}, 'nan', 'inf'):
                        with self.subTest(tool=tool, key=key, bad=bad), self.assertRaises(ValueError):
                            mcp.argv_for(tool, {key: bad})

    def test_numeric_gestures_reach_real_parser(self):
        self.assertEqual(parsed(mcp.argv_for('tap', {'x': '12.5', 'y': 10}))['x'], 12.5)
        self.assertEqual(parsed(mcp.argv_for('swipe', dict(x1=1,y1=2,x2=3,y2=4,ms='300')))['ms'], 300)

    def test_device_scanner_stops_at_text_separator(self):
        from unittest.mock import patch
        with patch.object(sys, 'argv', ['frostline', 'type', '--', '--device=d3']), patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(F._device_from_argv())
            self.assertEqual(sys.argv, ['frostline', 'type', '--', '--device=d3'])


if __name__ == '__main__':
    unittest.main()
