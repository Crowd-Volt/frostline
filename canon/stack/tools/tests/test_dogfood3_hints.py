"""DOGFOOD-3 (F10, F18, F19): a `next` hint is derived from the call's own arguments, never from what ran here before.
Run: python3 -m unittest canon/stack/tools/tests/test_dogfood3_hints.py"""
from _scratch import scratch_dir
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-d3-'))
sys.argv = ['frostline']
import frostline_errors as ERR   # noqa: E402


def cli(argv, state):
    env = dict({k: v for k, v in os.environ.items() if not k.startswith('FROSTLINE_')}, FROSTLINE_HOME=str(HERE.parent.parent),
               FROSTLINE_STATE=state, FROSTLINE_OUTPUT='json')
    p = subprocess.run([sys.executable, '-B', str(HERE / 'frostline.py')] + argv, env=env, capture_output=True, timeout=120, cwd='/')
    return p.returncode, json.loads(p.stdout.decode().strip().splitlines()[-1])


class UpNotFound(unittest.TestCase):
    def test_the_hint_comes_from_the_name_asked_for(self):
        names = ['Hello', 'NetNewsWire', 'T3Code', 'Ice Cubes']
        self.assertEqual(ERR.up_not_found_next('helo', names), 'frostline up Hello   (the added app with the closest name)')
        self.assertIn('frostline up "Ice Cubes"', ERR.up_not_found_next('icecubes', names))
        n = ERR.up_not_found_next('MyCounter', names)                 # F18: built by flb, was "frostline up Hello"
        self.assertNotIn('up Hello', n)
        self.assertIn('frostline apps', n)
        self.assertIn('flb run MyCounter', n)
        self.assertEqual(ERR.up_not_found_next('MyCounter', []), 'frostline add MyCounter.app   (no apps are added yet)')

    def test_the_command(self):
        with tempfile.TemporaryDirectory() as d:
            rc, o = cli(['up', 'MyCounter'], d)
            self.assertEqual((rc, o['error']), (7, 'not-found'))
            self.assertIn('MyCounter', o['next'])


class Flow(unittest.TestCase):
    def test_no_launch_step_and_nothing_running(self):
        n = ERR.flow_no_app_next('hello.yaml', 'Hello')
        self.assertIn('`- launchApp`', n)
        self.assertIn('frostline flow hello.yaml --app Hello', n)
        self.assertIn('launchApp', ERR.flow_no_app_next('f.yaml', None, 'dev.x.app'))
        self.assertIn('dev.x.app', ERR.flow_no_app_next('f.yaml', None, 'dev.x.app'))

    def test_the_flow_command_names_its_own_app_not_the_last_one(self):
        with tempfile.TemporaryDirectory() as d:
            agent = Path(d, 'frostline-agent')
            agent.mkdir()
            # the session an earlier `up Preferences` left behind (F10: the hint was `frostline up Preferences`)
            (agent / 'session.json').write_text(json.dumps({'id': 'old', 'state': 'ended', 'reason': 'down', 'run': d, 't_up': 1.0,
                                                            'app': {'display': 'Preferences', 'source': '/x/Preferences.app'}}))
            f = Path(d, 'hello.yaml')
            f.write_text('- tapOn: "Tapped 0×"\n')
            rc, o = cli(['flow', str(f)], d)
            self.assertEqual((rc, o['error']), (11, 'flow-failed'), o)
            self.assertIn('no app is running', o['message'])
            self.assertIn('launchApp', o['next'])
            self.assertIn('frostline flow %s' % f, o['next'])
            self.assertNotIn('up Preferences', o['next'])

    def test_an_unsupported_key_does_not_send_you_to_update(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, 'bad.yaml')
            f.write_text('- launchApp\n- assertVisible:\n    text: Hello\n    timeout: 5000\n')
            rc, o = cli(['flow', str(f)], d)
            self.assertEqual((rc, o['error']), (12, 'unsupported'), o)
            self.assertNotIn('frostline update', o['next'])           # F19: said on the newest kit
            self.assertIn('frostline flow --help', o['next'])
            self.assertIn('supported', o['message'])


class Points(unittest.TestCase):
    F = None
    """F6 / F26: `swipe 600 2000 600 600 300` (numbers read off a 3x picture) answered ok:false with no error, message or next"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
        os.environ.setdefault('FROSTLINE_STATE', scratch_dir(cls.addClassCleanup, prefix='fl-d3-'))
        import frostline as F
        cls.F = F

    def refusal(self, *points, **kw):
        with self.assertRaises(self.F.Fail) as e:
            self.F.point_check(402, 874, *points, **kw)
        return e.exception

    def test_inside_is_fine(self):
        self.assertIsNone(self.F.point_check(402, 874, (0, 0), (401.5, 873)))

    def test_pixels_of_a_3x_picture_are_named_and_converted(self):
        f = self.refusal((600, 2000), (600, 600), verb='swipe')
        self.assertEqual(f.kind, 'usage')
        self.assertIn('outside the 402x874 screen (points, not pixels)', f.message)
        self.assertIn('200 667 200 200', f.message)
        self.assertTrue(f.extra['next'].startswith('frostline swipe 200 667 200 200'))
        self.assertTrue(self.refusal((1000, 100)).extra['next'].startswith('frostline tap 333 33'))

    def test_far_outside_points_at_the_tree(self):
        f = self.refusal((5000, 5000))
        self.assertIn('frostline ui-tree', f.extra['next'])
        self.assertEqual(f.extra['screen'], [402, 874])


class SlowMotionSummary(unittest.TestCase):
    def test_a_rate_that_was_not_measured_is_left_out(self):
        Points.setUpClass()
        F = Points.F
        self.assertEqual(F.slowmo_summary(8, 38, 31.2, 30.0, 0, '/t/strip.png'),
                         'time scale 8: 38 frames kept, composed 31.2 fps and 30.0 new fps in app time, 0 missed; strip /t/strip.png')
        line = F.slowmo_summary(8, 38, None, 30.0, 0)            # F28: a native take
        self.assertNotIn('None', line)
        self.assertEqual(line, 'time scale 8: 38 frames kept, 30.0 new fps in app time, 0 missed')
        self.assertEqual(F.slowmo_summary(8, 38, None, None, None), 'time scale 8: 38 frames kept')


class NativeLogNoise(unittest.TestCase):
    """F23: `logs --native --tail 40` ("the app's own output") was the runtime's lines. Samples from a 4.37.6 device."""
    RT = '/Volumes/SystemRoot/var/lib/frostline/cache/runtimes/ios-26.5-23F77-arm64/RuntimeRoot/System/Library/PrivateFrameworks'

    def test_runtime_lines_are_hidden_and_app_lines_are_not(self):
        Points.setUpClass()
        rx = Points.F.RUNTIME_LINE
        noise = ['Unimplemented syscall (494) mono_us=2165469108',
                 '{"source_write_guard": "Landlock", "abi": 8, "allowed_outputs": ["/var/lib/frostline/tmp"]}',
                 'objc[78755]: Class DKMessage is implemented in both %s/A.framework/A (0x1f2a0) and %s/B.framework/B (0x2f3b0). '
                 'One of the duplicates must be removed or renamed.' % (self.RT, self.RT),
                 'frostline-sk-metal-switch: SpriteKit has no Metal device: SKDefaults.enableMetal = NO (registration domain)',
                 'FLIndiumMetal: device created', '[FLIndiumMetal] drawable 1206x2622', ') fence=1 suppression=0',
                 'frostline-tick n=4', 'linux-display present 12', 'darling: something']
        app = ['2026-11-18 16:10:40.123 Hello[78755:1] tapped 3 times', 'Fatal error: Index out of range',
               'objc[78755]: Class MyModel is implemented in both /var/lib/frostline/frostline-apps/x/expanded/Hello.app/Hello (0x1) and '
               '%s/B.framework/B (0x2). One of the duplicates must be removed or renamed.' % self.RT,
               'Unimplemented feature in my app', 'frostline is great', '{"event": "login"}']
        self.assertEqual([l for l in noise if not rx.match(l)], [])
        self.assertEqual([l for l in app if rx.match(l)], [])


class McpInCallChecks(unittest.TestCase):
    """the MCP input tools take the CLI's in-call checks (expect_change, expect_navigated, ...)"""

    def test_they_reach_the_parser_as_the_cli_options(self):
        Points.setUpClass()
        import frostline_mcp as M
        P = Points.F.parser()
        for name, a, want in (
                ('tap_label', {'label': 'General', 'strict': True, 'expect_navigated': True, 'expect_visible': ['About', 'Name'],
                               'expect_timeout': 8, 'step': 'open-general'},
                 {'expect_navigated': True, 'expect_visible': ['About', 'Name'], 'expect_timeout': 8.0, 'step': 'open-general', 'strict': True}),
                ('type', {'text': '--expect-change', 'expect_change': True}, {'expect_change': True, 'text': '--expect-change'}),
                ('back', {'expect_navigated': True}, {'expect_navigated': True}),
                ('swipe', {'x1': 200, 'y1': 600, 'x2': 200, 'y2': 200, 'expect_change': True, 'expect_timeout': 'wall:8'}, {'expect_change': True}),
                ('tap', {'x': 10, 'y': 10, 'expect_gone': 'Loading', 'expect_contains': True}, {'expect_gone': ['Loading'], 'expect_contains': True}),
                ('pinch', {'x': 201, 'y': 437, 'scale': 1.5, 'expect_change': True}, {'expect_change': True})):
            ns = vars(P.parse_args([str(x) for x in M.argv_for(name, a)]))
            self.assertEqual({k: ns[k] for k in want}, want, name)
        for name, _d, schema in M.TOOLS:
            self.assertEqual(name in M.EXPECT_TOOLS, 'expect_change' in schema['properties'], name)
        self.assertNotIn('--expect-change', M.argv_for('tap', {'x': 1, 'y': 2}))


class FlowFailurePicture(unittest.TestCase):
    """F11: a member's failed flow named /var/lib/frostline/runs/.../failure.png, which the member cannot open"""

    def test_the_callers_copy_is_named(self):
        import frostline_client as C
        Points.setUpClass()
        name = '142420-flow-failure.png'
        self.assertTrue(Points.F.EVIDENCE_NAME.fullmatch(name))          # what `_evidence` agrees to serve
        path = '/var/lib/frostline/runs/agent-1/expect/' + name
        data = json.dumps({'ok': False, 'error': 'flow-failed', 'screenshot': path, 'next': 'look at %s; frostline find TEXT' % path}).encode()
        asked = []
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, 'mine.png')
            got = C.flow_failure_to_caller(data, lambda n: asked.append(n) or b'\x89PNG...', dest=out)
            o = json.loads(got)
            self.assertEqual(asked, [name])
            self.assertEqual(o['screenshot'], str(out))
            self.assertIn('look at %s;' % out, o['next'])
            self.assertEqual(out.read_bytes(), b'\x89PNG...')
            import contextlib
            import io
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(C.flow_failure_to_caller(data, lambda n: None, dest=out), data)   # not fetched: unchanged, and said
            self.assertIn('could not be copied', err.getvalue())
        self.assertEqual(C.flow_failure_to_caller(b'{"ok": true}', lambda n: 1 / 0), b'{"ok": true}')


if __name__ == '__main__':
    unittest.main()
