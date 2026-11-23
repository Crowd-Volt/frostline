"""tooling lane, DOGFOOD-2 on sealed 4.37.5:
N6 a flow says it left its device up and the busy error names `frostline down`; N7 --deadline is the command's wall limit;
N10 report packs the caller's last run, not one of the kit's own launches; run-1 21 a slow launch says where it is.
Run: python3 -m unittest canon/stack/tools/tests/test_dogfood2_tooling.py"""
import inspect
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-df2-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_guard as G  # noqa: E402
import frostline_runs as FRU  # noqa: E402


class FlowLeavesItsDeviceUp(unittest.TestCase):
    def test_the_busy_errors_of_a_flow_name_down(self):
        src = (HERE / 'frostline_core.py').read_text()
        body = src[src.index('def flow_selection('):src.index('def _cmd_flow_loaded(')]
        self.assertEqual(body.count("raise Fail('unsupported', 'YAML cannot"), 2)
        self.assertEqual(body.count("next='frostline down "), 2)   # not the kind's default (frostline update)
        for variant, clock in (('screenscale.3', None), (None, '10:05')):
            with self.subTest(variant=variant, clock=clock), self.assertRaises(F.Fail) as exc:
                F.flow_launch_options({'variant': 'sbtime.09.41'}, variant, clock)
            self.assertIn('frostline down', exc.exception.extra['next'])

    def test_left_up(self):
        s = {'id': 'x', 'state': 'ready', 'bound_end': time.time() + 500, 'app': {'display': 'CounterGood'}}
        with mock.patch.object(F, 'read_session', lambda: s), mock.patch.object(F, 'supervisor_alive', lambda s: True):
            o = F.flow_left_up()
        self.assertTrue(o['left_up'])
        self.assertEqual(o['app'], 'CounterGood')
        self.assertIn('frostline down', o['note'])
        for gone in (None, {}, dict(s, state='ended')):
            with mock.patch.object(F, 'read_session', lambda g=gone: g), mock.patch.object(F, 'supervisor_alive', lambda s: True):
                self.assertIsNone(F.flow_left_up())
        with mock.patch.object(F, 'read_session', lambda: s), mock.patch.object(F, 'supervisor_alive', lambda s: False):
            self.assertIsNone(F.flow_left_up())


class Deadline(unittest.TestCase):
    def setUp(self):
        self.p = F.parser()

    def test_deadline_and_timeout_are_one_option_where_timeout_was_the_hard_limit(self):
        a = self.p.parse_args(['tap-label', 'Add one', '--deadline', '3'])
        b = self.p.parse_args(['tap-label', 'Add one', '--timeout', '3'])
        self.assertEqual((a.hard_timeout, b.hard_timeout), (3.0, 3.0))
        self.assertEqual(G.limit_s(a), 3.0)

    def test_a_verb_with_a_condition_timeout_keeps_it_and_gets_deadline(self):
        a = self.p.parse_args(['wait-for', 'Welcome', '--timeout', '20', '--deadline', '90'])
        self.assertEqual(a.deadline, 90.0)
        self.assertEqual(G.limit_s(a), 90.0)
        self.assertIsNone(G.limit_s(self.p.parse_args(['wait-for', 'Welcome', '--timeout', '20'])))   # as before: no limit of its own
        self.assertIsNone(G.limit_s(self.p.parse_args(['wait', '--for', 'ready', '--timeout', '900'])))

    def test_a_short_deadline_beside_an_expectation_says_which_option_bounds_the_check(self):
        a = self.p.parse_args(['tap-label', 'Add one', '--wait', '5', '--expect-visible', 'Count: 1', '--timeout', '3'])
        e = G.Expired('tap-label', 3.0, True, G.waits_of(a))
        self.assertIn('--expect-timeout', e.next())
        self.assertIn('--wait 5', e.next())
        self.assertIn('--deadline', e.next())
        self.assertNotIn('--expect-timeout', G.Expired('status', 3.0, True, G.waits_of(self.p.parse_args(['status']))).next())

    def test_every_public_verb_has_a_deadline(self):
        import frostline_cliux as CU
        sub = CU._sub(self.p)
        for name in CU.public_verbs(self.p):
            self.assertTrue(any('--deadline' in x.option_strings for x in sub.choices[name]._actions), name)


class ReportPacksTheCallersRun(unittest.TestCase):
    def test_last_is_never_one_of_the_kits_own_launches(self):
        with tempfile.TemporaryDirectory() as d:
            runs = Path(d)
            for i, n in enumerate(('agent-20261118T042745-x-amelia', 'prewarm-20261118T012251-089f53')):
                (runs / n).mkdir()
                os.utime(runs / n, (1000 + i, 1000 + i))
            stale = {'run': str(runs / 'prewarm-20261118T012251-089f53')}   # the shared session file after a kit launch
            got, how = FRU.resolve('last', runs, stale)
            self.assertEqual(got.name, 'agent-20261118T042745-x-amelia')
            got, _ = FRU.resolve('last', runs, {'run': str(runs / 'agent-20261118T042745-x-amelia')})
            self.assertEqual(got.name, 'agent-20261118T042745-x-amelia')

    def test_report_without_run_asks_for_the_callers_last(self):
        body = inspect.getsource(F.cmd_report)
        self.assertIn("_, run, _, _ = _run_arg(a.run or 'last')", body)   # the run is resolved and authorized first
        self.assertLess(body.index("_run_arg(a.run or 'last')"), body.index('FR.run(a, run_dir=run)'))


class ASlowLaunchSaysWhereItIs(unittest.TestCase):
    def test_silent_at_first_then_a_line_every_ten_seconds(self):
        run = Path(scratch_dir(self.addCleanup))
        s = {'t_up': F.T_START}
        err = io.StringIO()
        self.assertEqual(F.up_progress_line(s, run, 0.0, now=F.T_START + 5, stream=err), 0.0)
        self.assertEqual(err.getvalue(), '')
        last = F.up_progress_line(s, run, 0.0, now=F.T_START + 16, stream=err)
        self.assertEqual(last, F.T_START + 16)
        self.assertRegex(err.getvalue(), r'^frostline up: [a-z ]+, 16 s so far \(longer than a usual launch')
        self.assertEqual(F.up_progress_line(s, run, last, now=F.T_START + 20, stream=err), last)   # not yet
        F.up_progress_line(s, run, last, now=F.T_START + 27, stream=err)
        self.assertEqual(len(err.getvalue().splitlines()), 2)
        self.assertNotIn('longer than', err.getvalue().splitlines()[1])   # the reason is said once

    def test_status_has_progress_while_a_launch_is_on_its_way(self):
        o = F.up_progress({'t_up': time.time() - 40}, Path(scratch_dir(self.addCleanup)))
        self.assertEqual(sorted(o), ['elapsed_s', 'note', 'phase'])
        self.assertGreaterEqual(o['elapsed_s'], 40)
        self.assertNotIn('note', F.up_progress({'t_up': time.time() - 3}, Path(scratch_dir(self.addCleanup))))
        body = (HERE / 'frostline_commands/status.py').read_text()
        self.assertIn('out["progress"] = host.up_progress(s, Path(s["run"]))', body)


if __name__ == '__main__':
    unittest.main()
