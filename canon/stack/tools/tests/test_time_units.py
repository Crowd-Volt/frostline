"""lab 5 r5: durations are app time, accept app:/wall: units, limits apply in app time, results echo both.
MEASURED before the change (a lab box, sealed 4.37.2, --time-scale 8): swipe 1000 = 8.1 s on the host, wait-for --timeout 2 =
16.6 s, record --seconds 2 = 16.2 s: app time already, but nothing said so, and lab 3 lost a take converting by hand."""
import argparse
import importlib.util
import os
import sys
import time
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_STATE', _state.name)
spec = importlib.util.spec_from_file_location('fl_units', HERE / 'frostline.py')
fl = importlib.util.module_from_spec(spec)
sys.argv = ['frostline']
spec.loader.exec_module(fl)


class Parse(unittest.TestCase):
    def setUp(self):
        fl.DUR_ECHO.clear()

    def test_spellings(self):
        for v, unit, want in ((800, 'ms', (800.0, 'app')), ('800', 'ms', (800.0, 'app')), ('800ms', 's', (800.0, 'app')),
                              ('1.5s', 'ms', (1500.0, 'app')), (2, 's', (2000.0, 'app')), ('app:4s', 'ms', (4000.0, 'app')),
                              ('wall:64s', 'ms', (64000.0, 'wall')), (' wall : 250 ms ', 's', (250.0, 'wall')), (0.5, 's', (500.0, 'app'))):
            self.assertEqual(fl.parse_dur(v, 'x', unit), want, v)

    def test_bad_spelling_is_a_usage_error_that_names_the_units(self):
        for v in ('fast', '4m', 'wall:', '-3', 'host:4s'):
            with self.assertRaises(fl.Fail) as e:
                fl.parse_dur(v, 'swipe duration')
            self.assertEqual(e.exception.kind, 'usage')
            self.assertIn('wall:64s', e.exception.message)
            with self.assertRaises(argparse.ArgumentTypeError):
                fl.dur_syntax(v)
        self.assertEqual(fl.dur_syntax('wall:64s'), 'wall:64s')
        self.assertEqual((fl.dur_ms('300'), fl.dur_syntax('5'), fl.dur_ms('1.5s')), (300, 5.0, '1.5s'))   # numbers stay numbers

    def test_wall_is_divided_by_the_scale_and_app_is_not(self):
        self.assertEqual(fl.dur('wall:64s', 'swipe duration', 'ms', n=16), 4000.0)
        self.assertEqual(fl.dur('4s', 'swipe duration', 'ms', n=16), 4000.0)
        self.assertEqual(fl.dur('app:4s', 'swipe duration', 'ms', n=16), 4000.0)
        self.assertEqual(fl.dur('wall:32', '--timeout', 's', n=16), 2.0)
        self.assertEqual(fl.dur(10, '--timeout', 's', n=1), 10.0)

    def test_limits_apply_in_app_time_and_the_error_gives_both(self):
        # lab 3 ft3: a 4 s app swipe at scale 16 is 64 s on the host; 64 s given as wall time is inside the 60 s limit
        self.assertEqual(fl.dur('wall:64s', 'swipe duration', 'ms', 16, fl.SWIPE_MAX_MS, n=16), 4000.0)
        with self.assertRaises(fl.Fail) as e:
            fl.dur(64000, 'swipe duration', 'ms', 16, fl.SWIPE_MAX_MS, n=16)   # 64 s of APP time is over the limit
        m = e.exception.message
        self.assertIn('app time', m)
        self.assertIn('64 s of app time = 1024 s on the host at time scale 16', m)
        self.assertEqual(e.exception.extra['app_ms'], 64000.0)
        self.assertEqual(e.exception.extra['wall_ms'], 1024000.0)
        self.assertIn('help time', e.exception.extra['next'])
        with self.assertRaises(fl.Fail):
            fl.dur('wall:100ms', 'swipe duration', 'ms', 16, fl.SWIPE_MAX_MS, n=16)   # 6.25 ms of app time: under 16 ms

    def test_every_resolved_duration_is_echoed_in_app_and_host_time(self):
        fl.dur('wall:64s', 'swipe duration', 'ms', n=16)
        fl.dur(10, '--timeout', 's', n=16)
        self.assertEqual(fl.DUR_ECHO['swipe_duration'], {'app_ms': 4000.0, 'wall_ms': 64000.0, 'given': 'wall:64s'})
        self.assertEqual(fl.DUR_ECHO['timeout'], {'app_ms': 10000.0, 'wall_ms': 160000.0, 'given': '10'})

    def test_parse_ms_keeps_its_old_answers(self):
        with mock.patch.object(fl, 'session_time_scale', return_value=1):
            self.assertEqual([fl.parse_ms(v) for v in ('800ms', '1.5s', '800', 20)], [800, 1500, 800, 20])
        with mock.patch.object(fl, 'session_time_scale', return_value=8):
            self.assertEqual(fl.parse_ms('wall:8s', '--ms'), 1000)


class Commands(unittest.TestCase):
    """the commands on a fake session at time scale 16: plans carry app time, the host waits N times longer"""

    def setUp(self):
        fl.DUR_ECHO.clear()
        self.sent = []
        patches = [mock.patch.object(fl, 'live_session', return_value={'time_scale': {'n': 16}, 'state': 'ready'}),
                   mock.patch.object(fl, 'session_time_scale', return_value=16),
                   mock.patch.object(fl, 'scene_orientation', return_value=1),
                   mock.patch.object(fl, 'send_plan', side_effect=lambda s, plan, timeout=10.0, **k: (self.sent.append((plan, timeout)) or (1, {'status': 'done'})))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def swipe(self, ms, duration=None):
        return fl.cmd_swipe(argparse.Namespace(x1=200.0, y1=600.0, x2=200.0, y2=300.0, ms=ms, duration=duration, ease=None))

    def test_swipe_wall_64s_is_a_4s_app_swipe_and_the_host_waits_for_all_of_it(self):
        r = self.swipe('wall:64s')
        self.assertTrue(r['ok'])
        self.assertEqual(r['duration_ms'], 4000)
        plan, timeout = self.sent[0]
        self.assertGreaterEqual(timeout, 64.0)          # was 10 + 4 s: the swipe timed out on the host
        self.assertEqual(fl.DUR_ECHO['swipe_duration']['wall_ms'], 64000.0)

    def test_swipe_plain_number_is_app_ms_as_before(self):
        self.assertEqual(self.swipe(300)['duration_ms'], 300)
        self.assertEqual(self.swipe(300, duration='1.5s')['duration_ms'], 1500)

    def test_swipe_over_the_limit_names_app_time(self):
        with self.assertRaises(fl.Fail) as e:
            self.swipe(64000)
        self.assertIn('60 s of app time', e.exception.message)
        self.assertEqual(self.sent, [])

    def test_wait_for_timeout_is_app_seconds_and_accepts_wall(self):
        clock = [1000.0]   # present_count: with PR #681 the loop goes through TreeWait; without it, get_tree
        class FakeTime:   # frostline's own `time` name only: patching the time module's functions let any other thread's sleep move this clock
            time = staticmethod(lambda: clock[0])
            sleep = staticmethod(lambda d: clock.__setitem__(0, clock[0] + d))
            def __getattr__(self, name):
                return getattr(time, name)
        with mock.patch.object(fl, 'get_tree', return_value={'nodes': []}), mock.patch.object(fl, 'time', FakeTime()), \
                mock.patch.object(fl, 'present_count', return_value=None, create=True):
            for given, wall_s in (('2', 32.0), ('wall:32s', 32.0), ('app:500ms', 8.0)):
                clock[0] = 1000.0
                with self.assertRaises(fl.Fail) as e:
                    fl.cmd_wait_for(argparse.Namespace(label='zz', contains=False, gone=False, timeout=given))
                self.assertEqual(e.exception.kind, 'timeout')
                self.assertAlmostEqual(clock[0] - 1000.0, wall_s, delta=1.1, msg=given)


class Help(unittest.TestCase):
    def test_help_time_says_app_time_and_both_spellings(self):
        for word in ('APP time', 'wall:64s', 'app:4s', 'time-scale', 'Host time'):
            self.assertIn(word, fl.TIME_HELP)

    def test_mcp_duration_fields_take_unit_strings(self):
        spec2 = importlib.util.spec_from_file_location('fl_mcp_units', HERE / 'frostline_mcp.py')
        mcp = importlib.util.module_from_spec(spec2)
        sys.path.insert(0, str(HERE))
        spec2.loader.exec_module(mcp)
        d = mcp.tdur('duration')
        self.assertEqual(d['type'], ['number', 'string'])
        self.assertIn('wall:64s', d['description'])
        self.assertEqual(mcp.argv_for('swipe', dict(x1=1, y1=2, x2=3, y2=4, ms='wall:64s'))[-1], 'wall:64s')
        self.assertEqual(mcp.argv_for('swipe', dict(x1=1, y1=2, x2=3, y2=4, ms='300'))[-1], 300)
        for bad in ('--help', 'wall:--x', '4m', True):
            with self.assertRaises(ValueError):
                mcp.argv_for('swipe', dict(x1=1, y1=2, x2=3, y2=4, ms=bad))


if __name__ == '__main__':
    unittest.main()
