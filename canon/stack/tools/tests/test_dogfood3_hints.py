"""DOGFOOD-3 (F10, F18, F19): a `next` hint is derived from the call's own arguments, never from what ran here before.
Run: python3 -m unittest canon/stack/tools/tests/test_dogfood3_hints.py"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-d3-'))
sys.argv = ['frostline']
import frostline_errors as ERR  # noqa: E402


def cli(argv, state, step: bool = False, request: dict | None = None):
    env = dict({k: v for k, v in os.environ.items() if not k.startswith('FROSTLINE_')}, FROSTLINE_HOME=str(HERE.parent.parent),
               FROSTLINE_STATE=state, FROSTLINE_OUTPUT='json', FL_FAKE_SESSIONS=str(Path(state) / 'fake-sessions.json'),
               PYTHONPATH=str(Path(__file__).resolve().parent / 'fake_core'), **({'FROSTLINE_CORE_STEP': '1'} if step else {}))   # step: as the core starts its own
    p = subprocess.run([sys.executable, '-B', str(HERE / 'frostline.py')] + argv, env=env, capture_output=True, timeout=120, cwd='/',
                       input=json.dumps(request).encode() if request else b'')
    return p.returncode, json.loads(p.stdout.decode().strip().splitlines()[-1])


class UpNotFound(unittest.TestCase):
    def test_the_hint_comes_from_the_name_asked_for(self):
        names = ['Hello', 'NetNewsWire', 'T3Code', 'Ice Cubes']
        self.assertEqual(ERR.up_not_found_next('helo', names).said(), {'next': 'frostline up Hello', 'hint': 'the added app with the closest name'})
        self.assertEqual(ERR.up_not_found_next('icecubes', names).said()['next'], "frostline up 'Ice Cubes'")
        self.assertEqual(ERR.up_not_found_next('$(id)', ['$(id)x']).said()['next'], "frostline up '$(id)x'")   # quoted as shlex.quote does
        n = ERR.up_not_found_next('MyCounter', names).said()          # F18: built by flb, was "frostline up Hello"
        self.assertEqual(n['next'], 'frostline app list')
        self.assertIn('none is called MyCounter', n['hint'])
        self.assertIn('flb run starts it', n['hint'])
        n = ERR.up_not_found_next('MyCounter', []).said()
        self.assertEqual(n['next'], 'frostline app add --help')
        self.assertIn('no apps are added yet', n['hint'])

    def test_the_command(self):
        with tempfile.TemporaryDirectory() as d:
            rc, o = cli(['_runtime', 'up'], d, step=True, request={'v': 1, 'method': 'boot.launch', 'spec': {'words': ['--', 'MyCounter']}})   # the launch of the core's `up`
            self.assertEqual((rc, o['error']), (7, 'not-found'))
            self.assertIn('MyCounter', o['message'])
            self.assertEqual(o['next'], 'frostline app add --help')


class Flow(unittest.TestCase):
    def test_no_launch_step_and_nothing_running(self):
        n = ERR.flow_no_app_next('hello.yaml', 'Hello').said()
        self.assertIn('`- launchApp`', n['hint'])
        self.assertEqual(n['next'], 'frostline test flow hello.yaml --app Hello')
        n = ERR.flow_no_app_next('f.yaml', None, 'dev.x.app').said()
        self.assertIn('launchApp', n['hint'])
        self.assertIn('dev.x.app', n['hint'])

    def test_the_hint_names_the_flows_own_app_not_the_last_one(self):
        n = ERR.flow_no_app_next('/home/u/hello.yaml', 'Hello').said()
        self.assertEqual(n['next'], 'frostline test flow /home/u/hello.yaml --app Hello')
        self.assertNotIn('Preferences', n['hint'])

    def test_an_unsupported_key_does_not_send_you_to_update(self):
        self.assertEqual(ERR.FLOW_UNSUPPORTED_NEXT.said()['next'], 'frostline test flow --help')   # F19: was `frostline update`, on the newest kit


class Points(unittest.TestCase):
    F = None
    """F6 / F26: `swipe 600 2000 600 600 300` (numbers read off a 3x picture) answered ok:false with no error, message or next"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
        os.environ.setdefault('FROSTLINE_STATE', scratch_dir(cls.addClassCleanup, prefix='fl-d3-'))
        import frostline_core as F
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

    def test_pixels_of_an_ipads_picture_are_divided_by_its_own_two(self) -> None:
        import frostline_core as F
        for size, point, want in (((820, 1180), (1400, 2000), '700 1000'), ((1180, 820), (2000, 1400), '1000 700')):
            with self.assertRaises(F.Fail) as e:
                F.point_check(*size, point)
            self.assertIn('pixels of a 2x picture; in points they are ' + want, str(e.exception))
            self.assertEqual((e.exception.extra['next'], e.exception.extra['hint']), (f'frostline tap {want}', 'the pixels divided by 2; look gives points'))
        with self.assertRaises(F.Fail) as e:   # three times the points: no picture of this device
            F.point_check(820, 1180, (2300, 3400))
        self.assertNotIn('picture', str(e.exception))

    def test_far_outside_points_at_the_tree(self):
        f = self.refusal((5000, 5000))
        self.assertIn('frostline look', f.extra['next'])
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


class McpInCallChecks(unittest.TestCase):
    """the MCP input tools take the CLI's in-call checks (expect_change, expect_navigated, ...)"""




if __name__ == '__main__':
    unittest.main()
