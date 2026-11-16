import io
import socket
import struct
import threading
import unittest
from unittest import mock
from tests.test_view import V


def client_frame(payload, op=8):
    mask = b'abcd'
    return bytes([128 | op, 128 | len(payload)]) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


class Protocol(unittest.TestCase):
    def test_timeout_returns_clean_going_away_close(self):
        op, payload = V.ws_read(mock.Mock(read=mock.Mock(side_effect=TimeoutError())))
        self.assertEqual((op, struct.unpack('>H', payload[:2])[0]), (8, 1001))

    def test_protocol_errors_and_invalid_client_close(self):
        cases = [b'\x82\x00', client_frame(b'x'), client_frame(struct.pack('>H', 1005)),
                 client_frame(struct.pack('>H', 1000) + b'\xff')]
        for frame in cases:
            op, payload = V.ws_read(io.BytesIO(frame))
            self.assertEqual((op, struct.unpack('>H', payload[:2])[0]), (8, 1002))

    def test_only_one_close_even_after_plan_exhaustion(self):
        out = io.BytesIO()
        sender = V.WSSender(out)
        self.addCleanup(sender.stop)
        payload = struct.pack('>H', 1008) + b'pending plan limit'
        sender.send(payload, 8)
        sender.send(struct.pack('>H', 1000), 8)
        sender.send(b'late ack')
        self.assertEqual(out.getvalue(), V.ws_frame(payload, 8))

    def test_idle_connection_gets_server_pings(self):
        sent = threading.Event()
        out = mock.Mock(write=lambda data: sent.set() if data == V.ws_frame(b'', 9) else None)
        sender = V.WSSender(out, ping_interval=.01)
        try:
            self.assertTrue(sent.wait(1))
        finally:
            sender.stop()

    def test_upgraded_input_has_long_timeout(self):
        view = mock.Mock()
        view.live.return_value = None
        h = object.__new__(V.make_handler(view))
        h.headers = {'Sec-WebSocket-Key': 'key'}
        h.send_response = h.send_header = h.end_headers = mock.Mock()
        h.connection = mock.Mock()
        h.wfile = io.BytesIO()
        h._input_open('d', {})
        h.connection.settimeout.assert_called_once_with(90)


class Admission(unittest.TestCase):
    def server(self):
        handler = V.make_handler(None)
        handler.auth_token = 'decoy-token'
        server = V.BoundedHTTPServer(('127.0.0.1', 0), handler, max_connections=4,
                                     max_pre_auth=1, per_client=1, pre_auth_timeout=10)
        self.addCleanup(server.server_close)
        return server

    def test_new_requests_evict_oldest_unfinished_headers(self):
        server = self.server()
        slow = mock.Mock(recv=mock.Mock(side_effect=BlockingIOError()))
        other_slow = mock.Mock(recv=mock.Mock(return_value=b'GET / HTTP/1.1\r\n'))
        auth = mock.Mock(recv=mock.Mock(return_value=b'GET /v1/host HTTP/1.1\r\nAuthorization: Bearer decoy-token\r\n\r\n'))
        server.shutdown_request = mock.Mock()
        with mock.patch.object(V.ThreadingHTTPServer, 'process_request') as dispatch:
            server.process_request(slow, ('peer', 1))
            server.process_request(other_slow, ('peer', 2))
            server.process_request(auth, ('peer', 3))
            self.assertEqual(dispatch.call_count, 3)
            slow.shutdown.assert_called_once_with(socket.SHUT_RDWR)
            other_slow.shutdown.assert_called_once_with(socket.SHUT_RDWR)
            server.shutdown_request.assert_not_called()
        server._release(slow)
        server._release(other_slow)
        server._release(auth)

    def test_total_pre_auth_deadline_expires_despite_progress(self):
        server = self.server()
        request = mock.Mock()
        with mock.patch.object(V.ThreadingHTTPServer, 'process_request'):
            server.process_request(request, ('peer', 1))
        server._expire(request)
        request.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        self.assertFalse(server.authenticated(request))
        server._release(request)

    def test_authentication_cancels_total_header_deadline(self):
        server = self.server()
        request = mock.Mock()
        with mock.patch.object(V.ThreadingHTTPServer, 'process_request'):
            server.process_request(request, ('peer', 1))
        self.assertTrue(server.authenticated(request))
        server._expire(request)
        request.shutdown.assert_not_called()
        self.assertTrue(server.pre_auth.acquire(blocking=False))
        server._release(request)

class Coordinates(unittest.TestCase):
    def test_nonfinite_touch_coordinates_rejected(self):
        for value in (float('nan'), float('inf'), -float('inf')):
            for axis in ('x', 'y'):
                msg = dict(type='begin', x=.5, y=.5)
                msg[axis] = value
                with self.assertRaisesRegex(ValueError, 'finite'):
                    V.InputBudget().check(3, msg)

    def test_finite_coordinates_clamped_to_screen(self):
        msg = dict(type='begin', x=-100, y=100)
        V.InputBudget().check(3, msg)
        self.assertEqual((msg['x'], msg['y']), (0, 1))
