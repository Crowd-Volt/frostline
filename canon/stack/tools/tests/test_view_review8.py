import io
import queue
import socket
import struct
import unittest
from unittest import mock
from tests.test_view import V
from tests.test_view_review7 import client_frame


class Admission(unittest.TestCase):
    def server(self, **kw):
        server = V.BoundedHTTPServer(('127.0.0.1', 0), V.make_handler(None), **kw)
        self.addCleanup(server.server_close)
        self.addCleanup(lambda: [server._release(request) for request in list(server.requests)])
        server.shutdown_request = mock.Mock()
        return server

    def test_loopback_browser_burst_has_no_shared_ip_cap(self):
        server = self.server(max_connections=16, max_pre_auth=8, per_client=1)
        requests = [mock.Mock() for _ in range(6)]
        with mock.patch.object(V.ThreadingHTTPServer, 'process_request') as dispatch:
            for n, request in enumerate(requests):
                server.process_request(request, ('127.0.0.1', n))
            self.assertEqual(dispatch.call_count, 6)
        server.shutdown_request.assert_not_called()
        for request in requests:
            request.recv.assert_not_called()  # headers may arrive after accept
            request.shutdown.assert_not_called()

    def test_full_pool_evicts_oldest_without_reading_new_headers(self):
        server = self.server(max_connections=8, max_pre_auth=2)
        first, second, delayed, next_request = [mock.Mock() for _ in range(4)]
        with mock.patch.object(V.ThreadingHTTPServer, 'process_request') as dispatch:
            server.process_request(first, ('127.0.0.2', 1))
            server.process_request(second, ('127.0.0.3', 2))
            server.process_request(delayed, ('127.0.0.1', 3))
            self.assertEqual(dispatch.call_count, 3)
            first.shutdown.assert_called_once_with(socket.SHUT_RDWR)
            self.assertFalse(server.authenticated(first))
            self.assertTrue(server.authenticated(delayed))
            server.process_request(next_request, ('127.0.0.4', 4))
        delayed.recv.assert_not_called()
        delayed.shutdown.assert_not_called()
        server.shutdown_request.assert_not_called()

    def test_pre_auth_os_errors_do_not_print_tracebacks(self):
        server = self.server()
        with mock.patch.object(V.ThreadingHTTPServer, 'handle_error') as traceback, mock.patch.object(V, 'log') as log:
            for _ in range(2):
                try:
                    raise TimeoutError('headers timed out')
                except TimeoutError:
                    server.handle_error(mock.Mock(), ('127.0.0.1', 1))
            traceback.assert_not_called()
            self.assertEqual(log.call_count, 1)


class PingBudget(unittest.TestCase):
    def test_client_ping_flood_sends_one_budget_close(self):
        view = mock.Mock(gen={})
        view.live.return_value = {'frames': '/decoy'}
        view.input_queue.return_value = queue.Queue()
        h = object.__new__(V.make_handler(view))
        h.headers = {'Sec-WebSocket-Key': 'key'}
        h.send_response = h.send_header = h.end_headers = mock.Mock()
        h.connection = mock.Mock()
        h.rfile = io.BytesIO(client_frame(b'', op=9) * 201)
        h.wfile = io.BytesIO()
        with mock.patch.object(V, 'orientation_at', return_value=1):
            h._input_open('d', {'touch': 'buffered'})
        data, frames = h.wfile.getvalue(), []
        while data:
            op, size = data[0] & 15, data[1] & 127
            offset = 2
            if size == 126:
                size, offset = struct.unpack('>H', data[2:4])[0], 4
            elif size == 127:
                size, offset = struct.unpack('>Q', data[2:10])[0], 10
            frames.append((op, data[offset:offset+size]))
            data = data[offset+size:]
        self.assertEqual(sum(op == 10 for op, payload in frames), 200)
        closes = [payload for op, payload in frames if op == 8]
        self.assertEqual(len(closes), 1)
        self.assertEqual(struct.unpack('>H', closes[0][:2])[0], 1008)

class InvalidCoordinates(unittest.TestCase):
    def test_invalid_json_coordinate_types_are_clean_errors(self):
        for value in (None, [], {}, True, '0.5', 10**400):
            for axis in ('x', 'y'):
                message = dict(type='begin', x=.5, y=.5)
                message[axis] = value
                with self.assertRaisesRegex(ValueError, 'touch coordinates'):
                    V.InputBudget().check(3, message)

    def test_null_coordinates_send_one_invalid_data_close(self):
        import json
        view = mock.Mock(gen={})
        view.live.return_value = {'frames': '/decoy'}
        view.input_queue.return_value = queue.Queue()
        for value in (None, [1], 10**400):
            h = object.__new__(V.make_handler(view))
            h.headers = {'Sec-WebSocket-Key': 'key'}
            h.send_response = h.send_header = h.end_headers = mock.Mock()
            h.connection = mock.Mock()
            payload = b'\x03' + json.dumps(dict(type='begin', x=value, y=.5)).encode()
            mask = b'abcd'
            length = (bytes([128 | len(payload)]) if len(payload) < 126 else b'\xfe' + struct.pack('>H', len(payload)))
            h.rfile = io.BytesIO(b'\x82' + length + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
            h.wfile = io.BytesIO()
            with mock.patch.object(V, 'orientation_at', return_value=1):
                h._input_open('d', {'touch': 'buffered'})
            data = h.wfile.getvalue()
            self.assertEqual(data.count(V.ws_frame(struct.pack('>H', 1007) + b'touch coordinates must be ' +
                                                 (b'finite numbers' if isinstance(value, int) else b'numeric'), 8)), 1)
