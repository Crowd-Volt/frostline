"""lab 5 r31: a forward whose channel drops is brought back, and the connections that were open on it end."""
import importlib.machinery
import importlib.util
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / 'frostline'
loader = importlib.machinery.SourceFileLoader('frostline_remote_fwd_rc', str(SRC))
spec = importlib.util.spec_from_loader('frostline_remote_fwd_rc', loader)
R = importlib.util.module_from_spec(spec)
loader.exec_module(R)


class Box:
    """the box end of one channel: what the laptop's `t.stream(...)` returns"""
    def __init__(self, stderr=b''):
        to_laptop_r, self.to_laptop = os.pipe()
        self.from_laptop, from_laptop_w = os.pipe()
        self.stdout = os.fdopen(to_laptop_r, 'rb', 0)
        self.stdin = os.fdopen(from_laptop_w, 'wb', 0)
        self.stderr = io.BytesIO(stderr)
        self.killed = False

    def send(self, typ, cid=0, payload=b''):
        os.write(self.to_laptop, R.F_HDR.pack(typ, cid, len(payload)) + payload)

    def drop(self):
        os.close(self.to_laptop)

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


class Transport:
    def __init__(self, boxes):
        self.boxes, self.opened = boxes, 0

    def stream(self, argv):
        self.opened += 1
        return self.boxes.pop(0)


class Reconnect(unittest.TestCase):
    def run_daemon(self, boxes, hold, transport=Transport):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        server = socket.socket()
        server.bind(('127.0.0.1', 0))
        server.listen(4)
        to = '127.0.0.1:%d' % server.getsockname()[1]
        states = []
        t = transport(boxes)
        result = {}
        with mock.patch.object(R, 'HOME', tmp), mock.patch.object(R, 'fwd_allowed', lambda: {to}), \
                mock.patch.object(R, 'FWD_RECONNECT_STEPS', (0.01,)), mock.patch('signal.signal'), \
                mock.patch.object(R, 'write_private', lambda path, text: states.append(json.loads(text)) if not str(path).endswith('.err') else None):
            th = threading.Thread(target=lambda: result.update(rc=R.fwd_daemon(t, {'name': 'box'}, 'me', {'id': '8081', 'port': 8081, 'to': to})))
            th.daemon = True
            th.start()
            hold(server, t)
            th.join(10)
            self.assertFalse(th.is_alive())
        server.close()
        return result.get('rc'), states, t

    def test_a_dropped_channel_is_replaced_and_its_connections_end(self):
        first, second = Box(), Box()
        hello = json.dumps({'address': '127.1.2.3', 'session': 's1'}).encode()

        def hold(server, t):
            first.send(R.F_HELLO, 0, hello)
            first.send(R.F_OPEN, 1, b'{"id": "8081"}')
            conn, _ = server.accept()
            conn.settimeout(5)
            first.drop()                                   # the transport dies with a connection open
            self.assertEqual(conn.recv(10), b'')           # the target sees it end
            second.send(R.F_HELLO, 0, json.dumps({'address': '127.1.2.3', 'session': 's1'}).encode())
            deadline = time.time() + 5
            while t.opened < 2 and time.time() < deadline:
                time.sleep(0.01)
            time.sleep(0.2)
            second.send(R.F_BYE, 0, b'{}')

        rc, states, t = self.run_daemon([first, second], hold)
        self.assertEqual((rc, t.opened), (0, 2))
        self.assertEqual(max(s['reconnects'] for s in states), 1)
        self.assertIsNone(states[-1]['last_error'])

    def test_local_forward_does_not_rearm_after_transport_loss(self):
        first, second = Box(), Box()

        class LocalBox(Transport, R.LocalTransport):
            pass

        def hold(server, transport):
            first.send(R.F_HELLO, payload=b'{"address": "127.1.2.3", "session": "s1"}')
            first.drop()
            second.send(R.F_HELLO, payload=b'{"address": "127.1.2.3", "session": "s1"}')
            second.send(R.F_BYE, payload=b'{}')
            second.drop()

        rc, _, transport = self.run_daemon([first, second], hold, LocalBox)
        self.assertEqual((rc, transport.opened), (0, 1))

    def test_remote_reconnect_keeps_the_original_session(self):
        first, second = Box(), Box()

        def hold(server, transport):
            first.send(R.F_HELLO, payload=b'{"address": "127.1.2.3", "session": "s1"}')
            first.drop()
            second.send(R.F_HELLO, payload=b'{"address": "127.1.2.3", "session": "s2"}')
            second.send(R.F_BYE, payload=b'{}')
            second.drop()

        rc, states, transport = self.run_daemon([first, second], hold)
        self.assertEqual((rc, transport.opened), (0, 2))
        self.assertEqual({state['session'] for state in states}, {'s1'})

    def test_no_answer_from_the_box_is_retried_and_a_refusal_ends_it(self):
        down, refused = Box(), Box(stderr=b'{"error": "no-session", "message": "no device is up"}\n')
        up = Box()

        def hold(server, t):
            up.send(R.F_HELLO, 0, b'{"address": "127.1.2.3"}')
            up.drop()                                      # up then lost
            down.drop()                                    # reconnect 1: no answer at all, no error text
            refused.drop()                                 # reconnect 2: the box says there is no device any more

        rc, states, t = self.run_daemon([up, down, refused], hold)
        self.assertEqual((rc, t.opened), (0, 3))
        self.assertTrue(any('reconnecting' in (x.get('last_error') or '') for x in states))   # it said so while it retried


if __name__ == '__main__':
    unittest.main()
