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
            self.assertEqual(replies[i], {'ok': False, 'error': 'skipped',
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
