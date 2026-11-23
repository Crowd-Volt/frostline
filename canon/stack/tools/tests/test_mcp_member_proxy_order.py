"""root's review of #955: on the installed member route `up`, `add`, `push_file` and `report` ran in the proxy's input thread, so a `status` behind one was
not even forwarded. They run on a worker of their own now; order is kept (a read waits for `up`, overtakes `add`; an action waits for every member call
before it). Run: python3 -m unittest canon/stack/tools/tests/test_mcp_member_proxy_order.py"""
from _scratch import scratch_dir
import io
import json
import os
import sys
import threading
import time
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-proxy-'))
sys.argv = ['frostline_mcp']
import frostline_mcp_member as MM   # noqa: E402

# a stand-in for the service-user server: answers each tools/call after DELAY[name] seconds, on its own thread, and logs when it began
SERVER = r'''
import json, sys, threading, time, os
DELAY = {"wait_for": 0.5}
lock = threading.Lock()
def answer(req, t0):
    time.sleep(DELAY.get(req["params"]["name"], 0.0))
    with lock:
        print(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"content": [{"type": "text", "text": json.dumps({"ok": True, "tool": req["params"]["name"], "began": t0, "arguments": req["params"].get("arguments")})}]}}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if req.get("method") == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"protocolVersion": "2025-03-26", "instructions": "base text"}}), flush=True)
    if req.get("method") == "tools/call":
        threading.Thread(target=answer, args=(req, time.time()), daemon=True).start()
'''


class Out:
    def __init__(self):
        self.lines, self.lock = [], threading.Lock()

    def write(self, data):
        with self.lock:
            self.lines.append((time.monotonic(), json.loads(data)))

    def flush(self):
        pass


def call(i, name, **args):
    return {'jsonrpc': '2.0', 'id': i, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}}


class MemberProxy(unittest.TestCase):
    def drive(self, plan, slow, default_device=None, device=None, session=None, on_input_end=None):
        """plan: [(delay_before_send, request)]; slow: {member tool: seconds the member's own work takes}. Returns ({id: answered_at}, t0)"""
        r, w = os.pipe()
        stdin = os.fdopen(r, 'rb')
        out = Out()
        began = {}

        def invoke(argv):
            tool = {'add': 'add', 'up': 'up', 'push-file': 'push_file', 'report': 'report'}.get(argv[0], argv[0])
            began[tool] = time.monotonic()
            time.sleep(slow.get(tool, 0.0))
            return types.SimpleNamespace(stdout=json.dumps({'ok': True, 'tool': tool}).encode(), returncode=0)

        t0 = time.monotonic()
        runner = threading.Thread(target=lambda: MM.run([sys.executable, '-c', SERVER], dict(os.environ), invoke, stdin, out, device=device, default_device=default_device, session=session,
                                                           on_input_end=on_input_end), daemon=True)
        runner.start()
        for delay, req in plan:
            time.sleep(delay)
            os.write(w, (json.dumps(req) + '\n').encode())
        deadline = time.monotonic() + 15
        while len({m['id'] for _, m in out.lines if 'id' in m}) < len(plan) and time.monotonic() < deadline:
            time.sleep(0.02)
        os.close(w)
        runner.join(10)
        self.replies = {m['id']: m for _, m in out.lines if 'id' in m}
        return {m['id']: t - t0 for t, m in out.lines if 'id' in m}, began, t0

    def test_a_status_behind_a_member_add_is_answered_while_it_runs(self):
        at, _, _ = self.drive([(0, call(1, 'add', source='/x')), (0.1, call(2, 'status'))], {'add': 0.8})
        self.assertLess(at[2], 0.6, at)
        self.assertGreater(at[1], 0.7, at)

    def test_status_carries_the_callers_default_device_without_waiting_for_member_work(self):
        at, _, _ = self.drive([(0, call(1, 'add', source='/x')), (0.1, call(2, 'status')), (0.1, call(3, 'look'))], {'add': 0.8},
                              default_device=lambda: 'mine')
        self.assertLess(at[2], 0.6, at)
        record = json.loads(self.replies[2]['result']['content'][0]['text'])
        self.assertEqual(record['default_device'], 'mine')
        self.assertNotIn('default_device', json.loads(self.replies[3]['result']['content'][0]['text']))

    def test_calls_without_a_device_go_to_the_sessions_device_and_an_explicit_device_wins(self):
        self.drive([(0, call(1, 'look')), (0, call(2, 'look', device='bob-2')), (0.05, call(3, 'status'))], {},
                   device=lambda: 'a-s1', session=lambda: {'id': 's1', 'device': 'a-s1'})
        sent = lambda i: json.loads(self.replies[i]['result']['content'][0]['text'])['arguments']
        self.assertEqual(sent(1)['device'], 'a-s1')
        self.assertEqual(sent(2)['device'], 'bob-2')
        self.assertEqual(sent(3)['device'], 'a-s1')

    def test_the_agent_is_told_its_session_when_it_connects_and_status_names_it(self):
        self.drive([(0, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}}), (0.05, call(2, 'status'))], {},
                   device=lambda: 'a-s1', default_device=lambda: 'a-s1', session=lambda: {'id': 's1', 'device': 'a-s1'})
        text = self.replies[1]['result']['instructions']
        self.assertTrue(text.startswith('base text'))
        self.assertIn('agent session s1', text)
        self.assertIn('device a-s1', text)
        self.assertIn('frostline mcp --session s1', text)
        status = json.loads(self.replies[2]['result']['content'][0]['text'])
        self.assertEqual((status['agent_session'], status['default_device']), ('s1', 'a-s1'))

    def test_the_connection_says_when_it_left_once_its_input_ended(self):
        """REVIEW-1286 F1: the agent session's keeper ends only what began before this moment, so it comes after the input ended
        and every call was handed on, once"""
        left = []
        at, began, t0 = self.drive([(0, call(1, 'up', app='X'))], {'up': 0.3}, on_input_end=lambda: left.append(time.monotonic()))
        self.assertEqual(len(left), 1)
        self.assertGreaterEqual(left[0] - t0, at[1])

    def test_a_status_behind_a_member_up_waits_for_it(self):
        at, _, _ = self.drive([(0, call(1, 'up', app='X')), (0.1, call(2, 'status'))], {'up': 0.6})
        self.assertGreaterEqual(at[2], at[1] - 0.05, 'a read after a launch shows the screen after it')

    def test_an_action_behind_a_member_call_waits_for_it(self):
        at, began, t0 = self.drive([(0, call(1, 'add', source='/x')), (0.05, call(2, 'tap_label', label='Go')), (0.05, call(3, 'look'))], {'add': 0.6})
        self.assertGreaterEqual(at[2], 0.55, at)   # the tap was held until add finished
        self.assertGreaterEqual(at[3], at[2] - 0.05, 'and a look behind the held tap waits for it')

    def test_input_is_read_while_a_member_call_runs(self):
        at, _, _ = self.drive([(0, call(1, 'report', out='/tmp/x')), (0.05, call(2, 'help')), (0.05, call(3, 'status'))], {'report': 0.8})
        self.assertLess(max(at[2], at[3]), 0.6, at)


if __name__ == '__main__':
    unittest.main()
