"""Session control state, protocol admission and ordinary CLI refusals."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from test_view import V


class ControlLeaseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.session = {'id': 'control-test', 'state': 'ready', 't_up': 900., 'frames': folder.name, 'context': 37}
        self.session_file = self.path / 'session.json'
        self.session_file.write_text(json.dumps(self.session))
        self.now = 1000.
        self.lease = V.ControlLease(self.path, self.session, 'd2', lambda: self.now)
        self.a, self.b = 'a' * 32, 'b' * 32

    def test_take_reload_renew_idle_and_give(self):
        self.assertEqual(self.lease.status()['holder'], 'agent')
        taken = self.lease.change('take', self.a, 'Owner')
        self.assertTrue(taken['yours'])
        self.assertEqual(taken['idleExpiresAt'] - taken['since'], 60)
        other_reader = V.ControlLease(self.path, self.session, 'd2', lambda: self.now)
        self.assertTrue(other_reader.status(self.a)['yours'])
        self.assertFalse(other_reader.status(self.b)['yours'])
        self.assertNotIn('generation', other_reader.status(self.a))
        with self.assertRaisesRegex(V.ControlRefused, 'Another viewer'):
            other_reader.change('take', self.b, 'Other')
        with self.assertRaisesRegex(V.ControlRefused, 'no longer has control'):
            other_reader.change('give', self.b)
        self.now += 48
        gen = other_reader.viewer_generation(self.a)
        with other_reader.input(gen):
            pass
        self.assertEqual(other_reader.status()['lastInput'], self.now)
        self.now += 55
        renewed = other_reader.change('renew', self.a)
        self.assertEqual(renewed['lastInput'], self.now - 55)
        self.now += 59
        with self.assertRaises(V.ControlRefused) as e:
            self.lease.check()
        self.assertEqual(e.exception.result, {
            'ok': False, 'error': 'human-has-control', 'holder': 'Owner', 'since': '1970-01-01T00:16:40Z',
            'idle_remaining_s': 1, 'next': 'frostline --device d2 control take',
            'message': 'Owner has control since 1970-01-01T00:16:40Z. Idle hand-back in 1 s. '
                       'To take it back, run frostline --device d2 control take.',
        })
        self.now += 1
        self.assertEqual(self.lease.status()['reason'], 'idle')
        self.lease.check()
        with self.assertRaises(V.ControlRefused):
            self.lease.check(gen)
        self.lease.change('take', self.b, 'Other')
        self.assertEqual(self.lease.change('give', self.b)['reason'], 'given')

    def test_agent_give_requires_a_current_watcher(self):
        with self.assertRaisesRegex(V.ControlRefused, 'Nobody'):
            self.lease.change('give')
        self.lease.presence(self.a, 'Owner', 'first')
        self.lease.presence(self.a, 'Owner', 'second')
        self.lease.presence(self.a, None, 'first', connected=False)
        self.assertEqual(self.lease.change('give')['reason'], 'offered')
        self.assertTrue(self.lease.status(self.a)['yours'])
        self.lease.presence(self.a, None, 'second', connected=False)
        self.now += 60
        self.assertEqual(self.lease.status()['reason'], 'idle')
        with self.assertRaisesRegex(V.ControlRefused, 'Nobody'):
            self.lease.change('give')

    def test_take_releases_touch_and_keys_before_next_admission(self):
        f = V.F()
        gen = self.lease.viewer_generation(self.a, implicit_name='Legacy')
        writer = V.PlanWriter(self.path, self.session)
        self.addCleanup(writer.close)
        writer.lease, writer.generation = self.lease, gen
        n = writer.write([f.step(f.STEP_DOWN, 17, 42), *V.key_plan(225, True)])
        override = self.lease.change('take')
        self.assertEqual(override['reason'], 'override')
        with self.assertRaises(V.ControlRefused):
            writer.write([f.step(f.STEP_MOVE, 18, 42)])
        cleanup = (self.path / ('frostline-input-plan-%d.bin' % (n + 1))).read_bytes()[16:]
        self.assertEqual(cleanup, f.step(f.STEP_UP, 17, 42) + V.key_plan(225, False)[0])
        with self.lease.input():
            pass

    def test_xctest_sessions_remain_agent_driven(self):
        test_session = dict(self.session, xct='test-config.json')
        self.session_file.write_text(json.dumps(test_session))
        lease = V.ControlLease(self.path, test_session)
        self.assertFalse(lease.status(self.a, allowed=True)['canTake'])
        with self.assertRaisesRegex(V.ControlRefused, 'XCTest is driving'):
            lease.change('take', self.a, 'Owner')
        with self.assertRaisesRegex(V.ControlRefused, 'XCTest is driving'):
            lease.change('give')
        with self.assertRaisesRegex(V.ControlRefused, 'XCTest is driving'):
            lease.viewer_generation(self.a, implicit_name='Legacy')

    def test_stale_session_cannot_replace_new_lease(self):
        self.lease.change('take', self.a, 'Owner')
        replacement = dict(self.session, id='replacement')
        self.session_file.write_text(json.dumps(replacement))
        new = V.ControlLease(self.path, replacement, 'd2', lambda: self.now)
        self.assertEqual(new.status()['holder'], 'agent')
        with self.assertRaisesRegex(V.ControlRefused, 'session ended or changed'):
            self.lease.change('give', self.a)
        new.change('take', self.b, 'Other')
        self.assertFalse(new.status(self.a)['yours'])

    def test_all_agent_action_entry_points_refuse_before_touching_device(self):
        f = V.F()
        V.ControlLease(self.path, self.session).change('take', self.a, 'Owner')
        commands = [
            ['tap', '1', '2', '--expect-change'], ['tap', '--text', 'Save'], ['double-tap', '1', '2'],
            ['tap-label', 'Save', '--wait', '10'], ['type', 'hello'], ['type', '--secret'], ['key', 'return'],
            ['swipe', '1', '2', '30', '40', '100'], ['back'], ['hold', '1', '2'],
            ['pinch', '1', '2', '1.2', '100'], ['multitouch', 'plan.json'],
            ['rotate', 'portrait'], ['appearance', 'dark'], ['posture', 'half'], ['open-url', 'toy://detail'], ['relaunch'], ['restart-app'], ['test', 'Products'],
        ]
        self.assertEqual({cmd[0] for cmd in commands}, f.INPUT_COMMANDS)
        with mock.patch.multiple(f, STATE=self.path, SESSION=self.session_file, DEVICE='d2', MULTI=False,
                                 read_session=lambda: self.session, GFLAGS={'json': True}, HUMAN=False), \
                mock.patch.dict(os.environ, {V.CONTROL_ENV: ''}), mock.patch.object(f.G, 'detach_stdin'), \
                mock.patch.object(f, 'emit') as emit:
            for argv in commands:
                with self.subTest(argv=argv), mock.patch.object(f, 'ARGV', argv):
                    with self.assertRaises(SystemExit) as exit:
                        f.main()
                    self.assertEqual(exit.exception.code, 19)
                    result = emit.call_args.args[0]
                    self.assertEqual(result['error'], 'human-has-control')
                    self.assertEqual(result['next'], 'frostline --device d2 control take')
        self.assertFalse(list(self.path.glob('frostline-input-plan-*.bin')))

    def test_flow_refuses_optional_actions_without_waiting_for_target(self):
        f = V.F()
        V.ControlLease(self.path, self.session).change('take', self.a, 'Owner')
        env = f.MAE.Env({})
        runner = f._FlowRun(lambda cmd: self.path, env)
        step = {'cmd': 'tapOn', 'n': 1, 'arg': {'text': 'Missing', 'optional': True}}
        with mock.patch.multiple(f, STATE=self.path, read_session=lambda: self.session), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(f.Fail) as fail:
            runner.step(step, env, '')
        self.assertEqual(fail.exception.kind, 'human-has-control')
        self.assertEqual(fail.exception.extra['step'], '1')
        self.assertTrue(runner.state['control_refused'])
