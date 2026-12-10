"""flow-speed r1/r2: waitForAnimationToEnd counts quiet that already passed since the previous step's settled tap in the same app
generation (never from before that tap, never across any other step); the tap settle itself is the Go core's windows
(density-5 R3)."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('FROSTLINE_HOME', str(Path(__file__).resolve().parents[2]))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fast-settle-test-'))
import frostline_core as F  # noqa: E402
from _activity import Timeline  # noqa: E402


class Clock:
    def __init__(self, t=100.0):
        self.t = t

    def monotonic(self):
        return self.t

    def time(self):
        return 1000 + self.t

    def sleep(self, seconds):
        self.t = round(self.t + seconds, 8)


A, B = 'A', 'B'   # two screen states: a new state is one prepared CA update (r7: the activity record, never pixels)


class Settle(unittest.TestCase):
    def settle(self, frames, **kw):
        """frames(t) -> (state, change_s): what the display shows at clock time t and when it last changed"""
        clock, ev = Clock(), {}
        ok = F.flow_settle({}, kw.pop('ms', 500), kw.pop('timeout', 3.0), evidence=ev, clock=clock,
                           read=Timeline(clock, frames).read, **kw)
        return ok, round(clock.t - 100.0, 3), ev

    def setUp(self):
        p = patch.object(F, 'session_time_scale', return_value=1)
        p.start()
        self.addCleanup(p.stop)

    def test_quiet_seeded_from_last_present_after_the_input(self):
        # last input ended at 99.2, the screen last changed at 99.4: a 1 s wait needs only until 100.4
        ok, t, ev = self.settle(lambda t: (A, 99.4), ms=1000, quiet_floor=99.2)
        self.assertTrue(ok)
        self.assertLess(t, 0.5)
        self.assertGreater(ev['quiet_seeded_s'], 0.5)

    def test_seed_never_before_the_input(self):
        # the screen changed long ago, but input ended at 99.9: quiet counts from 99.9 only
        ok, t, _ = self.settle(lambda t: (A, 50.0), ms=1000, quiet_floor=99.9)
        self.assertTrue(ok)
        self.assertGreaterEqual(t, 0.85)
        self.assertLess(t, 0.95)

    def test_change_after_seed_resets(self):
        ok, t, _ = self.settle(lambda t: (A, 99.5) if t < 100.3 else (B, 100.3), ms=1000, quiet_floor=98.0)
        self.assertTrue(ok)
        self.assertGreaterEqual(t, 1.3)

    def test_initial_capture_gap_discards_the_quiet_floor(self):
        # no record at the first check (missing, torn past its retries, foreign): the floor is dropped, quiet starts fresh
        clock, evidence = Clock(), {}

        def at(t):
            if t == 100:
                return (None, None)
            return (A, 99.0) if t < 100.2 else (B, 100.2)

        with patch.object(F, 'session_time_scale', return_value=1):
            self.assertTrue(F.flow_settle({}, 1000, evidence=evidence, clock=clock, read=Timeline(clock, at).read,
                                          quiet_floor=98.9))
        self.assertGreaterEqual(clock.t, 101.2)
        self.assertNotIn('quiet_seeded_s', evidence)

    def test_no_floor_no_seed(self):
        ok, t, _ = self.settle(lambda t: (A, 50.0), ms=1000)
        self.assertTrue(ok)
        self.assertGreaterEqual(t, 1.0)


class Floor(unittest.TestCase):
    """review of #1199 P1: the waitForAnimationToEnd floor is the previous step's settled HID tap in this app generation only"""
    def wait(self, state, gen=('f', '1')):
        got = {}

        def settle(s, ms, timeout, **kw):
            got.update(kw)
            return True
        with patch.object(F, 'flow_settle', settle), patch.object(F, '_ui_generation', lambda s: gen), \
                patch.object(F, 'session_time_scale', lambda s: 1):
            F._flow_step({}, {'cmd': 'waitForAnimationToEnd', 'arg': {}}, None, dict(state, session={'frames': 'f'}))
            state.pop('_settle_floor', None)
        return got.get('quiet_floor')

    def test_tap_capture_gap_cannot_seed_the_next_wait(self):
        def run():
            clock = Clock()
            state = {'session': {'frames': 'f'}}

            def at(t):
                if t < 100.6:
                    return (None, None)
                return (A, 99.0) if t < 101.35 else (B, 101.35)

            settle = F.flow_settle
            screen = Timeline(clock, at)

            def sample_settle(s, *args, **kwargs):
                return settle(s, *args, clock=clock, read=screen.read, **kwargs)

            with patch.object(F, 'flow_settle', sample_settle), patch.object(F, 'time', clock), \
                    patch.object(F, '_ui_generation', return_value=('f', '1')), \
                    patch.object(F, 'session_time_scale', return_value=1), \
                    patch.object(F, 'send_plan'):
                F._flow_step({}, {'cmd': 'tapOn', 'arg': {'point': '10,20'}}, None, state)
                self.assertGreaterEqual(clock.t, 100.6 + F.FLOW_TAP_QUIET_MS / 1000)   # missing records are never quiet
                tapped = clock.t
                wait = F._flow_step({}, {'cmd': 'waitForAnimationToEnd', 'arg': {}}, None, state)
            self.assertTrue(wait['settled'])
            return tapped, clock.t

        # the gap does not seed: the wait takes as long as a fresh sample (seeded from the tap, it would end at once)
        tapped, waited = run()
        self.assertGreaterEqual(waited, tapped + F.FLOW_ANIMATION_QUIET_MS / 1000)

    def test_no_previous_tap_samples_fresh(self):
        self.assertIsNone(self.wait({}))

    def test_previous_settled_tap_in_this_generation_seeds(self):
        self.assertEqual(self.wait({'_settle_floor': (('f', '1'), 99.5)}), 99.5)

    def test_another_generation_samples_fresh(self):
        self.assertIsNone(self.wait({'_settle_floor': (('f', '1'), 99.5)}, gen=('f', '2')))
        self.assertIsNone(self.wait({'_settle_floor': (None, 99.5)}, gen=None))

    def test_runner_commands_break_tap_wait_adjacency(self):
        env = F.MAE.Env()
        for cmd, arg in (('assertTrue', True), ('runFlow', {'when': {'true': False}})):
            with self.subTest(cmd=cmd):
                runner = F._FlowRun(lambda cmd: None, env)
                runner.state['_settle_floor'] = (('f', '1'), 99.5)
                runner.step({'n': 1, 'cmd': cmd, 'arg': arg}, env, '')
                self.assertIsNone(self.wait(runner.state))

    def test_any_other_step_clears_the_floor(self):
        # observer inputText (no HID plan) between the tap and the wait: the wait must sample fresh
        state = {'_settle_floor': (('f', '1'), 99.5), 'launch_failed': True}
        with self.assertRaises(F.StepFailed):
            F._flow_step({}, {'cmd': 'inputText', 'arg': 'x'}, None, state)
        self.assertNotIn('_settle_floor', state)
        state.pop('launch_failed')
        self.assertIsNone(self.wait(state))


if __name__ == '__main__':
    unittest.main()
