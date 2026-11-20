"""The founder's agent asked `up --minutes 240 --time-scale 6` and was surprised by a session of 40 app minutes: --minutes is HOST
(wall-clock) minutes whatever the time scale. MEASURED lab-clean2 11-19 (sealed 4.37.6.1): `up --minutes 2 --time-scale 6` ended 2:02
of host time after the launch, with remaining_s counting down in host seconds. The meaning stays (every other host budget is host
time), and is now said everywhere: `up` returns `lifetime` in both clocks, `status` returns remaining_s (host) and
remaining_app_s and help says which.
Run: python3 -m unittest canon/stack/tools/tests/test_session_lifetime.py"""
from _scratch import scratch_dir
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-life-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline as F   # noqa: E402
import frostline_human as H   # noqa: E402
import frostline_cliux as CU   # noqa: E402


def args(*argv):
    return F.parser().parse_args(['up', 'settings'] + list(argv))


class Minutes(unittest.TestCase):
    def test_minutes_are_host_minutes_at_any_scale(self):
        self.assertEqual(args().minutes, 23)
        self.assertEqual(args('--minutes', '240', '--time-scale', '6').minutes, 240)   # 240 host minutes = 40 app minutes: no division

    def test_there_is_one_way_to_say_the_limit(self):
        with self.assertRaises(SystemExit):
            F.parser().parse_args(['up', 'settings', '--app-minutes', '40'])   # a second way is a second way to get it wrong

    def test_help_says_which(self):
        for sub in F.parser()._subparsers._group_actions[0].choices['up']._actions:
            if '--minutes' in sub.option_strings:
                self.assertIn('HOST (wall-clock) minutes', sub.help)
                self.assertIn('--minutes 240 --time-scale 6 is 40 app minutes', sub.help)


class Lifetime(unittest.TestCase):
    def test_up_names_both_lengths_under_a_time_scale(self):
        life = F.session_lifetime(240, 6)
        self.assertEqual((life['host_minutes'], life['app_minutes'], life['time_scale']), (240, 40.0, 6))
        self.assertIn('--minutes A*6', life['note'])
        self.assertIn('1440 host minutes = 240 app minutes', life['note'])
        one = F.session_lifetime(23, 1)
        self.assertEqual((one['host_minutes'], one['app_minutes']), (23, 23.0))
        self.assertNotIn('note', one)

    def test_the_human_line_and_the_lean_mcp_record(self):
        import frostline_ui as U
        UI = lambda: U.UI(json_out=False)   # noqa: E731
        o = {'app': {'display': 'Settings'}, 'boot': {'first_ui': 5}, 'lifetime': F.session_lifetime(240, 6)}
        text = '\n'.join(H.r_up(UI(), o, None))
        self.assertIn('Lives       240 host min = 40 app min at --time-scale 6', text)
        self.assertNotIn('Lives', '\n'.join(H.r_up(UI(), dict(o, lifetime=F.session_lifetime(23, 1)), None)))

    def test_status_remaining_in_both_clocks(self):
        s = {'bound_end': 1000.0 + 600, 'time_scale': {'n': 6}, 'state': 'ready'}
        r = F.remaining_fields(s, now=1000.0)
        self.assertEqual((r['remaining_s'], r['remaining_app_s']), (600.0, 100.0))
        self.assertIn('host time', r['remaining_note'])
        self.assertEqual(F.remaining_fields({'bound_end': 1600.0, 'state': 'ready'}, now=1000.0), {'remaining_s': 600.0})
        self.assertEqual(F.remaining_fields({'state': 'ready', 'time_scale': {'n': 6}}), {'remaining_s': None})

    def test_mcp_up_says_host_minutes(self):
        import importlib.util
        from unittest import mock
        with mock.patch.dict(os.environ, {'FROSTLINE_STATE': scratch_dir(prefix='fl-life-m-')}):
            spec = importlib.util.spec_from_file_location('frostline_mcp_life', HERE / 'frostline_mcp.py')
            mcp = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mcp)
        argv = mcp.argv_for('up', {'app': 'settings', 'minutes': 240, 'time_scale': 6})
        self.assertIn('--minutes=240', argv)
        self.assertIn('--time-scale=6', argv)
        up = next(t for t in mcp.TOOLS if t[0] == 'up')
        self.assertIn('HOST', up[2]['properties']['minutes']['description'])
        self.assertNotIn('app_minutes', up[2]['properties'])
        lean = mcp.lean('up', {'ok': True, 'lifetime': {'time_scale': 1, 'host_minutes': 23}})
        self.assertNotIn('lifetime', lean)
        self.assertIn('lifetime', mcp.lean('up', {'ok': True, 'lifetime': {'time_scale': 6}}))


if __name__ == '__main__':
    unittest.main()
