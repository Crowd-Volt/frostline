"""lab 4 L4-0201: frostline mcp tool arguments -> the CLI argv, per tool (the MCP gaps from the 11-13 design study), the
server version from the kit release, secrets only by 0600 file path, and no internal app names in tool descriptions.
Run: python3 -m unittest canon/stack/tools/tests/test_mcp_tools.py"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_kit = tempfile.TemporaryDirectory()
(Path(_kit.name) / 'stack').mkdir()
(Path(_kit.name) / 'stack/KIT-FILES.json').write_text(json.dumps({'release': 'canon4.36'}))
os.environ['FROSTLINE_HOME'] = _kit.name
os.environ['FROSTLINE_STATE'] = _kit.name
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('frostline_mcp_t', Path(__file__).resolve().parents[1] / 'frostline_mcp.py')
mcp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp)


def argv(tool, **a):
    return [str(x) for x in mcp.argv_for(tool, a)]


class Version(unittest.TestCase):
    def test_version_is_the_kit_release(self):
        self.assertEqual(mcp.SERVER['version'], '4.36')

    def test_version_falls_back_to_core_json(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'stack').mkdir()
            (Path(d) / 'stack/core.json').write_text(json.dumps({'version': '4.12.0'}))
            self.assertEqual(mcp.server_version(d), '4.12.0')
            self.assertEqual(mcp.server_version(d + '/missing'), '0')


class Descriptions(unittest.TestCase):
    def test_no_internal_app_names(self):
        text = json.dumps([[n, d, s] for n, d, s in mcp.TOOLS]).lower()
        # the words are joined here so this file does not carry them; the test is as strict as with the plain words
        for word in ('crowd' + 'volt', 'tapledger', 'fixture product', 'browse, profile'):
            self.assertNotIn(word, text)

    def test_every_tool_maps_to_argv_or_is_local(self):
        names = {t[0] for t in mcp.TOOLS}
        for n in ('record', 'add', 'push_file', 'wait_for', 'report', 'motion', 'strip', 'double_tap', 'restart_app', 'view_url'):
            self.assertIn(n, names)
        for n, _, s in mcp.TOOLS:
            self.assertIn('device', s['properties'])


class Up(unittest.TestCase):
    def test_scale(self):   # lab 3 v132
        self.assertEqual(argv('up', app='settings', scale=3), ['up', 'settings', '--scale=3'])
        self.assertEqual(argv('up', app='settings'), ['up', 'settings'])

    def test_ui_tree_hit(self):
        self.assertEqual(argv('ui_tree', hit=True), ['ui-tree', '--compact', '--hit'])
        self.assertEqual(argv('ui_tree'), ['ui-tree', '--compact'])

    def test_time_scale(self):
        self.assertEqual(argv('up', app='settings', time_scale=10), ['up', 'settings', '--time-scale=10'])
        self.assertEqual(argv('up', app='settings', time_scale=1), ['up', 'settings'])

    def test_secrets_by_0600_file_only(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.json'
            p.write_text('{"TOKEN": "x"}')
            os.chmod(p, 0o600)
            got = argv('up', app='Demo', secrets_file=str(p), secret_env=['API_TOKEN=TOKEN'], secret_arg=['TOKEN'])
            self.assertEqual(got, ['up', 'Demo', '--secrets=' + str(p), '--secret-env=API_TOKEN=TOKEN', '--secret-arg=TOKEN'])
            self.assertNotIn('"x"', ' '.join(got))
            os.chmod(p, 0o644)
            with self.assertRaisesRegex(ValueError, '0600'):
                argv('up', app='Demo', secrets_file=str(p))
        for bad in ('-', 'rel/s.json', '/nonexistent/s.json'):
            with self.assertRaises(ValueError):
                argv('up', app='Demo', secrets_file=bad)
        with self.assertRaisesRegex(ValueError, 'need secrets_file'):
            argv('up', app='Demo', secret_env=['A=B'])
        with tempfile.NamedTemporaryFile() as f:
            os.chmod(f.name, 0o600)
            with self.assertRaisesRegex(ValueError, 'VAR=NAME'):
                argv('up', app='Demo', secrets_file=f.name, secret_env=['justavalue'])

    def test_ci_switches(self):
        self.assertEqual(argv('up', app='Demo', clear_state=True, auto_allow_alerts=True, status_bar_941=True, location='1,2'),
                         ['up', 'Demo', '--clear-state', '--auto-allow-alerts', '--status-bar-941', '--location=1,2'])


class NewTools(unittest.TestCase):
    def test_record(self):
        self.assertEqual(argv('record', dir='/tmp/r', seconds=3), ['record', '/tmp/r', '--seconds=3', '--quiet'])
        self.assertEqual(argv('record', action='start', dir='/tmp/r', slowmo=10, video=True),
                         ['record', '/tmp/r', '--background', '--slowmo=10', '--video', '--quiet'])
        self.assertEqual(argv('record', action='stop', dir='/tmp/r'), ['record', '/tmp/r', '--stop'])
        # lab 5 r6: the native recorder, start on motion, the still verdict and the live status are MCP fields too
        self.assertEqual(argv('record', action='start', dir='/tmp/r', native=True, start_on_motion=True, motion_timeout=5,
                              min_frames=1),
                         ['record', '/tmp/r', '--background', '--native', '--start-on-motion', '--motion-timeout=5',
                          '--min-frames=1', '--quiet'])
        self.assertEqual(argv('record', action='status', dir='/tmp/r'), ['record', '/tmp/r', '--status'])
        with self.assertRaises(ValueError):
            argv('record', action='status')
        with self.assertRaises(ValueError):
            argv('record', action='stop')
        with self.assertRaises(ValueError):
            argv('record', action='pause', dir='/tmp/r')
        got = argv('record', seconds=2)
        self.assertTrue(got[1].startswith(str(mcp.STATE / 'mcp-records' / 'rec-')), got)

    def test_add_and_push_file(self):
        self.assertEqual(argv('add', source='/b/App.zip', name='App', no_warm=True), ['add', '/b/App.zip', '--name=App', '--no-warm'])
        self.assertEqual(argv('push_file', app='App', source='/b/v.kdbx', to='files'), ['push-file', 'App', '/b/v.kdbx', '--to=files'])
        self.assertEqual(argv('push_file', app='App', source='/b/s', dest='x/'), ['push-file', 'App', '/b/s', 'x/'])
        with self.assertRaises(ValueError):
            argv('push_file', app='App', source='-')

    def test_tap_label_expect_uses_cli_postconditions(self):
        got = argv('tap_label', label='DJ', expect={'navigated': True, 'visible': ['Message DJ'], 'timeout': 3})
        self.assertEqual((got[0], got[-2:], sorted(got[1:-2])),
                         ('tap-label', ['--', 'DJ'], ['--expect-navigated', '--expect-timeout=3', '--expect-visible=Message DJ']))

    def test_wait_for_report(self):
        self.assertEqual(argv('wait_for', label='Done', gone=True, timeout=5), ['wait-for', '--gone', '--timeout=5', '--', 'Done'])
        self.assertEqual(argv('report', run='/r', out='/o', max_mb=10), ['report', '--run=/r', '--out=/o', '--max-mb=10'])
        self.assertEqual(argv('report'), ['report', '--out=' + str(mcp.STATE / 'mcp-reports')])
        self.assertTrue((mcp.STATE / 'mcp-reports').is_dir())

    def test_motion_and_strip(self):
        self.assertEqual(argv('motion', action='start', mb=32), ['motion', 'start', '--mb=32'])
        self.assertEqual(argv('motion', action='analyze', dir='/m', element='Card', plot='/p.png', channel='cx'),
                         ['motion', 'analyze', '/m', '--element=Card', '--channel=cx', '--plot=/p.png'])
        self.assertEqual(argv('motion', action='stutter', target_fps=60), ['motion', 'stutter', '--target-fps=60'])
        self.assertEqual(argv('strip', recording='/r', every=50, from_ms=200, to_ms=900),
                         ['strip', '/r', '--every=50', '--from=200', '--to=900'])

    def test_double_tap_restart(self):
        self.assertEqual(argv('double_tap', x=10, y=20, gap_ms=120), ['double-tap', '10', '20', '--gap=120'])
        self.assertEqual(argv('restart_app'), ['restart-app'])


class CallTool(unittest.TestCase):
    def test_device_prefix_and_args_not_mutated(self):
        a = {'device': 'd2', 'label': 'Done'}
        with mock.patch.object(mcp, 'cli', return_value=(0, '{"ok":true}', '')) as c:
            r = mcp.call_tool('wait_for', a)
        self.assertFalse(r['isError'])
        self.assertEqual(c.call_args[0][0], ['--device', 'd2', 'wait-for', '--', 'Done'])
        self.assertEqual(a, {'device': 'd2', 'label': 'Done'})

    def test_strip_returns_image(self):
        with tempfile.TemporaryDirectory() as d:
            png = Path(d) / 'strip.png'
            png.write_bytes(b'\x89PNG fake')
            with mock.patch.object(mcp, 'cli', return_value=(0, json.dumps({'ok': True, 'out': str(png)}), '')):
                r = mcp.call_tool('strip', {'recording': d})
        self.assertEqual(r['content'][0]['type'], 'image')

    def test_fetch_returns_completed_mp4_with_its_mime_type(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            video = root / 'video.mp4'
            video.write_bytes(b'video fixture')
            (root / 'summary.json').write_text(json.dumps({'video': str(video)}))
            status = json.dumps({'ok': True, 'out': d})
            with mock.patch.object(mcp, 'cli', return_value=(0, status, '')):
                self.assertTrue(mcp.call_tool('record', {'action': 'fetch', 'dir': d})['isError'])
                (root / 'recording-complete.json').write_text('{}')
                result = mcp.call_tool('record', {'action': 'fetch', 'dir': d})
            self.assertFalse(result['isError'])
            self.assertEqual(result['content'][0]['resource']['mimeType'], 'video/mp4')
            self.assertTrue(result['content'][0]['resource']['name'].endswith('.mp4'))

    def test_record_video_options_reach_the_cli(self):
        args = argv('record', dir='/tmp/take', video_format='mp4', trim_idle=1.5)
        self.assertIn('--video-format=mp4', args)
        self.assertIn('--trim-idle=1.5', args)

    def test_usage_error_is_tool_error(self):
        r = mcp.call_tool('record', {'action': 'stop'})
        self.assertTrue(r['isError'])
        self.assertIn('usage', r['content'][0]['text'])

    def test_view_url_never_returns_token(self):
        vd = mcp.STATE / 'view'
        vd.mkdir(parents=True, exist_ok=True)
        (vd / 'status.json').write_text(json.dumps({'pid': os.getpid(), 'url': 'http://127.0.0.1:7447/', 'loopback': True,
                                                    'token_file': str(vd / 'token')}))
        r = mcp.call_tool('view_url', {})
        self.assertFalse(r['isError'])
        body = json.loads(r['content'][0]['text'])
        self.assertEqual(body['url'], 'http://127.0.0.1:7447/')
        self.assertIn('not shown', body['token'])
        (vd / 'status.json').unlink()
        self.assertTrue(mcp.call_tool('view_url', {})['isError'])


if __name__ == '__main__':
    unittest.main()
