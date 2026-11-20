import json
import threading
import unittest
from unittest.mock import patch

from test_mcp_lean import mcp



def request(i, name, **args):
    return {'jsonrpc': '2.0', 'id': i, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}}


def result(**fields):
    return {'content': [{'type': 'text', 'text': json.dumps(dict(ok=True, **fields))}]}


def record(answer):
    return json.loads(answer['content'][0]['text'])


class Queue(unittest.TestCase):
    def test_five_pipelined_calls_stop_after_the_second_fails(self):
        entered = threading.Event()
        queued = threading.Event()
        drained = threading.Event()
        executed, replies = [], {}

        def execute(name, args):
            executed.append(name)
            if name == 'wait_for':
                entered.set()
                self.assertTrue(queued.wait(3))
                return mcp.error_result('timeout')
            return result()

        def reply(i, response=None, **kwargs):
            if i == 99:
                queued.set()
            else:
                replies[i] = record(response)
                if i == 4:
                    drained.set()

        def wire():
            yield json.dumps(request(1, 'tap', device='d2'))
            yield json.dumps(request(2, 'wait_for', device='d2'))
            self.assertTrue(entered.wait(3))
            yield json.dumps(request(3, 'type', device='d2'))
            yield json.dumps(request(4, 'look', device='d2'))
            yield json.dumps(request(5, 'tap_label', device='d2'))
            yield json.dumps({'jsonrpc': '2.0', 'id': 99, 'method': 'ping'})
            self.assertTrue(drained.wait(3))
            yield json.dumps(request(6, 'key', device='d2'))

        with patch.object(mcp, 'call_tool', side_effect=execute), patch.object(mcp, 'reply', side_effect=reply), \
                patch.object(mcp.sys, 'stdin', wire()):
            mcp.main()
        self.assertEqual(executed, ['tap', 'wait_for', 'look', 'key'])
        for i in (3, 5):
            self.assertEqual(replies[i], {'ok': False, 'error': 'skipped', 'message': 'the call did not run: an earlier call in its batch failed',
                                         'after': {'id': 2, 'tool': 'wait_for', 'reason': 'timeout'},
                                         'next': {'tool': 'look', 'arguments': {'device': 'd2'}}})

    def test_covers_no_effect_and_explicit_opt_out_without_crossing_devices(self):
        executed, replies = [], {}
        def execute(name, args):
            executed.append((name, args.get('device')))
            return result(effect={'screen_changed': False}) if name == 'tap' else result()

        calls = mcp.Calls(execute, lambda i, a: replies.update({i: record(a)}), default_device='d2')
        calls.admit([request(1, 'tap'), request(2, 'type', device='d2'), request(3, 'type', device='d3'),
                     request(4, 'key', force=True), request(5, 'wait_for', independent=True)])
        calls.close()
        self.assertEqual(executed, [('tap', None), ('type', 'd3'), ('key', None), ('wait_for', None)])
        self.assertEqual(replies[2]['after']['reason'], 'no-effect')

    def test_covered_and_unhittable_are_failures_even_when_call_returned_ok(self):
        for effect, reason in (({'covered': True}, 'covered'), ({'target_hittable': False}, 'not-hittable')):
            with self.subTest(effect=effect):
                replies = {}
                calls = mcp.Calls(lambda name, args: result(effect=effect), lambda i, a: replies.update({i: record(a)}))
                calls.admit([request(1, 'tap'), request(2, 'type')])
                calls.close()
                self.assertEqual(replies[2]['after']['reason'], reason)


class ReadsNeverQueue(unittest.TestCase):
    """eval run 1 audit: `status` waited 35 to 68 s behind a long call. Reads have their own worker; an action never waits for one."""

    def test_status_and_look_are_answered_while_an_action_runs(self):
        release, started, answered = threading.Event(), threading.Event(), {}

        def execute(name, args):
            if name == 'wait_for':
                started.set()
                self.assertTrue(release.wait(10))
            return result(tool=name)

        def reply(i, response=None, **kwargs):
            answered[i] = record(response)
            if i == 3:
                release.set()   # the reads came back first: only now does the long call finish

        calls = mcp.Calls(execute, reply)
        self.addCleanup(release.set)
        self.addCleanup(calls.close)
        calls.admit([request(1, 'wait_for', label='x', timeout=60)])
        self.assertTrue(started.wait(3))
        calls.admit([request(2, 'status'), request(3, 'cli', argv=['status'])])
        calls.admit([request(4, 'tap', x=1, y=2)])
        calls.close()
        self.assertEqual(sorted(answered), [1, 2, 3, 4])
        self.assertEqual({i: a['tool'] for i, a in answered.items() if 'tool' in a}, {1: 'wait_for', 2: 'status', 3: 'cli', 4: 'tap'})

    def test_a_read_that_fails_does_not_skip_the_queued_actions(self):
        calls_done = []
        def execute(name, args):
            calls_done.append(name)
            return mcp.error_result('gone') if name == 'look' else result()
        replies = {}
        calls = mcp.Calls(execute, lambda i, a: replies.update({i: record(a)}))
        calls.admit([request(1, 'look'), request(2, 'tap', x=1, y=2), request(3, 'back')])
        calls.close()
        self.assertEqual(sorted(calls_done), ['back', 'look', 'tap'])
        self.assertTrue(replies[2]['ok'] and replies[3]['ok'])

    def test_stdin_bytes_belong_to_their_thread(self):
        mcp.STDIN[:] = [b'secret']
        seen = []
        t = threading.Thread(target=lambda: seen.append(bool(mcp.STDIN)))
        t.start()
        t.join()
        self.assertEqual((seen, bool(mcp.STDIN), mcp.STDIN.pop()), ([False], True, b'secret'))


class ReadsKeepTheOrder(unittest.TestCase):
    """root's review of #955: a read that FOLLOWS an input or launch action in the order sent waits for it; it overtakes only waits and records"""

    def run_batch(self, calls, slow):
        """calls: [(id, tool, args)]; slow: {tool: seconds}. Returns {id: (started, ended)} on one clock"""
        import time
        lock, times, done = threading.Lock(), {}, threading.Event()

        def execute(name, args):
            t0 = time.monotonic()
            time.sleep(slow.get(name, 0))
            with lock:
                times[args.get('_id')] = (t0, time.monotonic())
            return result(tool=name)

        c = mcp.Calls(execute, lambda i, a: None)
        c.admit([request(i, tool, _id=i, **args) for i, tool, args in calls])
        c.close()
        return times

    def test_tap_then_look_shows_the_screen_after_the_tap(self):
        times = self.run_batch([(1, 'tap', {}), (2, 'look', {})], {'tap': 0.3})
        self.assertGreaterEqual(times[2][0], times[1][1], 'look started before the tap ended: the agent would read the screen from before its own tap')

    def test_up_then_status_waits_but_a_wait_for_before_it_does_not(self):
        times = self.run_batch([(1, 'up', {}), (2, 'status', {}), (3, 'wait_for', {}), (4, 'status', {})], {'up': 0.2, 'wait_for': 0.5})
        self.assertGreaterEqual(times[2][0], times[1][1])
        self.assertLess(times[4][0], times[3][1], 'a status behind a wait is answered while it waits')

    def test_a_read_after_an_input_that_failed_is_still_answered(self):
        replies = {}
        c = mcp.Calls(lambda n, a: mcp.error_result('timeout') if n == 'tap_label' else result(), lambda i, a: replies.update({i: record(a)}))
        c.admit([request(1, 'tap_label', label='x'), request(2, 'type', text='y'), request(3, 'look')])
        c.close()
        self.assertEqual(replies[2]['error'], 'skipped')
        self.assertTrue(replies[3]['ok'])

    def test_only_cheap_read_only_calls_run_beside_an_action(self):
        for tool, args in (('doctor', {'bisect': True}), ('doctor', {}), ('stats', {'seconds': 5}), ('find', {'label': 'x', 'wait': 5}),
                           ('look', {'native': True}), ('screenshot', {'native': True}), ('ocr', {}), ('status', {'details': True}),
                           ('record', {'action': 'start'}), ('record', {'action': 'stop'}), ('cli', {'argv': ['record', '--stop', 'DIR']}),
                           ('cli', {'argv': ['doctor', '--bisect']}), ('cli', {'argv': ['look', '--native']}), ('cli', {'argv': ['stats']})):
            self.assertFalse(mcp.is_read(tool, args), (tool, args))
        for tool, args in (('status', {}), ('look', {'image': True}), ('logs', {'tail': 5}), ('help', {}), ('ps', {}), ('cli', {'argv': ['status']}),
                           ('cli', {'argv': ['look']}), ('record', {'action': 'status'}), ('cli', {'argv': ['record', '--status', 'DIR']})):
            self.assertTrue(mcp.is_read(tool, args), (tool, args))

    def test_a_slow_stats_does_not_hold_status_behind_it(self):
        times = self.run_batch([(1, 'stats', {}), (2, 'status', {})], {'stats': 0.4})
        self.assertLess(times[2][0], times[1][1])
