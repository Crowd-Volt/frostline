"""lab 5 r5: wait loops read the ui-tree only when the display presented since the last read (TreeWait).
Numbers behind it (a lab box, sealed 4.37.2): a read of a busy app's home (833 views) takes 36-43 ms of the app's main thread;
the idle screen presents 0.2 frames a second."""
import argparse
import importlib.util
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_STATE', _state.name)
spec = importlib.util.spec_from_file_location('fl_tw', HERE / 'frostline_core.py')
fl = importlib.util.module_from_spec(spec)
sys.argv = ['frostline']
spec.loader.exec_module(fl)


class Sim:
    """a fake device: a clock, a present count, and a tree that changes when told to"""

    def __init__(self, run_ms=40.0):
        self.t, self.count, self.reads, self.run_ms = 100.0, 7, 0, run_ms
        self.label = 'Home'
        self.presents_per_s = 0.0
        self.appear_at = None

    def clock(self):
        return self.t

    def sleep(self, d):
        before = self.t
        self.t += d
        self.count += int(self.t * self.presents_per_s) - int(before * self.presents_per_s)
        if self.appear_at is not None and before < self.appear_at <= self.t:
            self.label, self.count = 'Done', self.count + 1   # a view appears: the display presents it

    def tree(self):
        self.reads += 1
        return {'status': 'ok', 'run_ms': self.run_ms, 'nodes': [{'i': 0, 'label': self.label, 'vis': True, 'c': [10, 10], 'f': [0, 0, 20, 20]}]}

    def wait(self, period=0.25):
        return fl.TreeWait({}, period, read=self.tree, count=lambda: self.count, clock=self.clock, sleep=self.sleep)

    def run(self, tw, seconds):
        end = self.t + seconds
        while self.t < end:
            tw.read()
            tw.pause()


class TreeWaitRule(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(fl.os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        fl.os.environ.pop('FROSTLINE_TREE_WAIT', None)

    def test_still_screen_is_read_once_per_force_period_not_four_times_a_second(self):
        sim = Sim()
        tw = sim.wait()
        sim.run(tw, 10.0)
        self.assertLessEqual(sim.reads, 10.0 / fl.TREE_WAIT_FORCE_S + 2)
        self.assertGreaterEqual(sim.reads, 10.0 / fl.TREE_WAIT_FORCE_S - 1)   # a change that draws nothing is still seen
        self.assertGreater(tw.checks, 80)                                   # the count itself is checked every 0.1 s

    def test_a_presented_change_is_read_on_the_next_check(self):
        sim = Sim()
        tw = sim.wait()
        tw.read()
        sim.appear_at = sim.t + 0.93
        seen_at = None
        for _ in range(100):
            tw.pause()
            if tw.read()['nodes'][0]['label'] == 'Done':
                seen_at = sim.t
                break
        self.assertIsNotNone(seen_at)
        self.assertLessEqual(seen_at - sim.appear_at, fl.TREE_WAIT_CHECK_S + 1e-6)
        self.assertEqual(sim.reads, 2)

    def test_animating_screen_reads_stay_inside_the_main_thread_budget(self):
        sim = Sim(run_ms=40.0)
        sim.presents_per_s = 60.0
        sim.run(sim.wait(), 10.0)
        share = sim.reads * 0.040 / 10.0
        self.assertLessEqual(share, fl.TREE_WAIT_BUDGET * 1.2)
        self.assertGreaterEqual(sim.reads, 10)   # still at least one read a second

    def test_small_tree_keeps_the_old_rate_while_animating(self):
        sim = Sim(run_ms=8.0)
        sim.presents_per_s = 60.0
        sim.run(sim.wait(0.25), 10.0)
        self.assertGreaterEqual(sim.reads, 30)
        self.assertLessEqual(sim.reads, 41)

    def test_no_present_record_or_switch_off_reads_every_period(self):
        for off in ('record', 'switch'):
            sim = Sim()
            if off == 'switch':
                fl.os.environ['FROSTLINE_TREE_WAIT'] = '0'
                tw = sim.wait()
            else:
                fl.os.environ.pop('FROSTLINE_TREE_WAIT', None)
                tw = fl.TreeWait({}, 0.25, read=sim.tree, count=lambda: None, clock=sim.clock, sleep=sim.sleep)
            sim.run(tw, 10.0)
            self.assertEqual(sim.reads, 40, off)

    def test_last_reads_again_only_after_a_reused_tree(self):
        sim = Sim()
        tw = sim.wait()
        tw.read()
        tw.last()
        self.assertEqual(sim.reads, 1)
        sim.sleep(0.1)
        tw.read()
        self.assertFalse(tw.fresh)
        tw.last()
        self.assertEqual(sim.reads, 2)

    def test_count_is_taken_before_the_read(self):
        # a frame presented while the tree is being walked must cause another read
        sim = Sim()
        tw = sim.wait()

        def slow_tree():
            sim.count += 1
            return sim.tree()
        tw._read = slow_tree
        tw.read()
        sim.sleep(1.0)
        tw.read()
        self.assertEqual(sim.reads, 2)


class PresentCount(unittest.TestCase):
    """r7: present_count is the ACTIVITY count (display.present + 192: prepared CA updates that damaged the screen, drawn or
    not); render on demand draws no frame for an unobserved screen, so the present count would stand still"""

    def test_reads_the_count_and_refuses_torn_or_foreign_records(self):
        from _activity import present_bytes
        with tempfile.TemporaryDirectory() as d:
            s = {'frames': d}
            self.assertIsNone(fl.present_count(s))
            for data, want in ((present_bytes(count=41), 41), (present_bytes(count=41, seq=3), None),
                               (present_bytes(count=41, magic=1), None), (present_bytes(count=41, version=2), None),
                               (present_bytes(present_count=9, activity=False), None), (b'short', None)):
                (Path(d) / 'display.present').write_bytes(data)
                self.assertEqual(fl.present_count(s), want)


class WaitFor(unittest.TestCase):
    def test_wait_for_times_out_on_a_tree_read_at_the_deadline_and_reports_reads_and_checks(self):
        sim = Sim()
        real = fl.TreeWait

        def make(s, period=0.25):
            return real(s, period, read=sim.tree, count=lambda: sim.count, clock=sim.clock, sleep=sim.sleep)
        a = argparse.Namespace(label='Done', contains=False, gone=False, timeout=3.0)
        with mock.patch.object(fl, 'live_session', return_value={}), mock.patch.object(fl, 'session_time_scale', return_value=1), \
                mock.patch.object(fl, 'TreeWait', make), mock.patch.object(fl.time, 'monotonic', sim.clock):
            with self.assertRaises(fl.Fail) as e:
                fl.cmd_wait_for(a)
        self.assertEqual(e.exception.kind, 'timeout')
        self.assertLessEqual(sim.reads, 4)   # first, one forced, one at the deadline (12 before)
        self.assertGreater(e.exception.extra['checks'], 25)

    def test_stalled_observer_cannot_outlast_the_wait_budget(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            s = {'id': 'wait', 'frames': root}
            args = fl.parser().parse_args(['wait-for', 'Done', '--timeout', 'wall:0.04s'])
            with mock.patch.object(fl, 'live_session', return_value=s), \
                    mock.patch.object(fl, 'STATE', Path(root)), \
                    mock.patch.object(fl, 'app_pid', return_value=123), \
                    mock.patch.object(fl, 'stall_request'), \
                    mock.patch.object(fl, 'text_cmd_timeout', return_value=0.4):
                start = time.monotonic()
                with self.assertRaises(fl.Fail) as failure:
                    fl.cmd_wait_for(args)
            self.assertEqual(failure.exception.kind, 'timeout')
            self.assertLess(time.monotonic() - start, 0.3)
            self.assertEqual(failure.exception.extra['visible'], [])
            self.assertNotIn('phase', failure.exception.extra)

    def test_ui_tree_names_a_stalled_observer_phase(self) -> None:
        # The deadline is 0.04 s. In real time a box that took longer than that to reach the observer command (the lock, the
        # counter, the files) passed it first, and the failure was named for the phase it was in: 'app-observer', not
        # 'observer-pickup' (#1506 gate). The whole path runs on a fake clock that moves only when something sleeps: the
        # command is sent, nothing takes it, the wait runs out.
        sim = Sim()
        with tempfile.TemporaryDirectory() as root:
            s = {'id': 'tree', 'frames': root}
            with mock.patch.object(fl, 'live_session', return_value=s), \
                    mock.patch.object(fl, 'STATE', Path(root)), \
                    mock.patch.object(fl, 'app_pid', return_value=123), \
                    mock.patch.object(fl, 'text_cmd_timeout', return_value=0.04), \
                    mock.patch.object(fl, 'stall_request'), \
                    mock.patch.object(fl.time, 'monotonic', sim.clock), \
                    mock.patch.object(fl.time, 'sleep', sim.sleep):
                with self.assertRaises(fl.Fail) as failure:
                    fl.cmd_ui_tree(fl.parser().parse_args(['ui-tree']))
            self.assertEqual(failure.exception.kind, 'timeout')
            self.assertEqual(failure.exception.extra['phase'], 'observer-pickup')

    def test_wait_for_finds_a_label_that_appears(self):
        sim = Sim()
        sim.appear_at = sim.t + 1.3
        real = fl.TreeWait

        def make(s, period=0.25):
            return real(s, period, read=sim.tree, count=lambda: sim.count, clock=sim.clock, sleep=sim.sleep)
        a = argparse.Namespace(label='Done', contains=False, gone=False, timeout=5.0)
        with mock.patch.object(fl, 'live_session', return_value={}), mock.patch.object(fl, 'session_time_scale', return_value=1), \
                mock.patch.object(fl, 'TreeWait', make), mock.patch.object(fl.time, 'monotonic', sim.clock), \
                mock.patch.object(fl, 'scene_orientation', return_value=1):
            r = fl.cmd_wait_for(a)
        self.assertTrue(r['ok'])
        self.assertEqual(r['polls'], 2)
        self.assertLessEqual(sim.t - sim.appear_at, fl.TREE_WAIT_CHECK_S + 1e-6)


class TypedEcho(unittest.TestCase):
    def setUp(self):
        self.field = {'i': 1, 'field': True, 'vis': True, 'f': [20, 40, 200, 37], 'c': [120, 58],
                      'label': 'Search', 'text': 'mango', 'value': 'mango'}
        self.before = [dict(self.field, text='', value='')]
        salt = 'private salt'
        scope = fl.typed_echo_scope(self.before, [self.field], {}, 'mango', False)
        self.evidence = {'kind': 'type', 'typed_scope': scope, 'salt': salt, 'echo': [5, fl.evidence_digest('mango', salt)]}

    def test_scope_preserves_an_identical_value_elsewhere(self):
        other = dict(self.field, i=2, f=[20, 100, 200, 37], c=[120, 118])
        nested = {'i': 3, 'vis': True, 'label': 'mango', 'f': [22, 42, 80, 28], 'c': [62, 56]}
        self.assertTrue(fl.is_typed_echo(self.field, self.evidence, 'man', True))
        self.assertTrue(fl.is_typed_echo(nested, self.evidence, 'mango', False))
        self.assertFalse(fl.is_typed_echo(other, self.evidence, 'mango', False))
        self.assertFalse(fl.is_typed_echo(self.field, self.evidence, 'Search', False))

    def test_secret_scope_contains_no_value(self):
        before = [dict(self.field, secure=True, id='pw', label='Password', text='', value='')]
        after = [dict(self.field, secure=True, id='pw', label='Password', text='••••', value='••••')]
        salt = 'private salt'
        scope = fl.typed_echo_scope(before, after, {}, None, True, salt=salt)
        self.assertEqual(scope['f'], self.field['f'])
        self.assertIsNone(scope['pid'])
        self.assertTrue(scope['secure'])
        self.assertNotIn('••••', str(scope))
        self.assertNotIn('Password', str(scope))
        self.assertNotIn('pw', str(scope))
        # Own label, own id, and navigated secure field at same rect are NOT hidden; masked value IS hidden.
        ev = {'kind': 'type', 'typed_scope': scope, 'salt': salt}
        self.assertFalse(fl.is_typed_echo(after[0], ev, 'Password', False, nodes=after))
        self.assertFalse(fl.is_typed_echo(after[0], ev, 'pw', False, nodes=after))
        self.assertTrue(fl.is_typed_echo(after[0], ev, '••••', False, nodes=after))
        navigated = dict(self.field, secure=True, id='pw2', label='Confirm Password', text='••••', value='••••')
        self.assertFalse(fl.is_typed_echo(navigated, ev, 'Confirm Password', False, nodes=[navigated]))
        self.assertFalse(fl.is_typed_echo(navigated, ev, '••••', False, nodes=[navigated]))

    def test_cooccurring_unrelated_text_is_not_hidden(self):
        # Typing 'mango' into a field that updates to 'mango — 5 results' must not hide '5 results' --contains.
        updated = dict(self.field, text='mango — 5 results', value='mango — 5 results')
        self.assertFalse(fl.is_typed_echo(updated, self.evidence, '5 results', True, nodes=[updated]))
        self.assertTrue(fl.is_typed_echo(updated, self.evidence, 'mango', True, nodes=[updated]))
        # Typing 'a' must not hide 'Invalid' --contains on 'Invalid email'.
        salt = 'private salt'
        ev_a = {'kind': 'type', 'typed_scope': self.evidence['typed_scope'], 'salt': salt,
                'echo': [1, fl.evidence_digest('a', salt)]}
        invalid = dict(self.field, text='Invalid email', value='Invalid email')
        self.assertFalse(fl.is_typed_echo(invalid, ev_a, 'Invalid', True, nodes=[invalid]))

    def test_non_editable_replacement_at_same_rect_is_not_hidden(self):
        static_label = {'i': 9, 'cls': 'UILabel', 'vis': True, 'f': list(self.field['f']),
                        'c': list(self.field['c']), 'label': 'mango', 'text': 'mango'}
        self.assertFalse(fl.is_typed_echo(static_label, self.evidence, 'mango', False, nodes=[static_label]))
        self.assertFalse(fl.is_typed_echo(static_label, self.evidence, 'mango', False))

    def test_wait_override_and_timeout(self):
        sim = Sim()
        real = fl.TreeWait

        def make(s, period):
            return real(s, period, read=lambda: {'nodes': [self.field]}, count=lambda: 1, clock=sim.clock, sleep=sim.sleep)

        args = dict(label='mango', contains=False, gone=False, timeout=0.3)
        with mock.patch.object(fl, 'live_session', return_value={}), mock.patch.object(fl, 'session_time_scale', return_value=1), \
                mock.patch.object(fl, 'TreeWait', make), mock.patch.object(fl.time, 'monotonic', sim.clock), \
                mock.patch.object(fl, 'scene_orientation', return_value=1), \
                mock.patch.object(fl, 'read_action_evidence', return_value=self.evidence), \
                mock.patch.object(fl, 'wait_alerts', return_value=[]):
            with self.assertRaises(fl.Fail) as failure:
                fl.cmd_wait_for(argparse.Namespace(**args))
            self.assertTrue(failure.exception.extra['typed_echo_only'])
            self.assertIn('--include-typed', str(failure.exception))
            result = fl.cmd_wait_for(argparse.Namespace(**args, include_typed=True))
            self.assertEqual(result['node']['i'], self.field['i'])


if __name__ == '__main__':
    unittest.main()
