"""Forward startup and DNS read lifecycle regressions."""
import io
import socket
import tempfile
import unittest
from unittest import mock

import frostline_forward as F
import frostline_fwdnames as FN


class ForwardStartup(unittest.TestCase):
    def test_owner_is_checked_before_opening_a_listener(self):
        with tempfile.TemporaryDirectory() as directory:
            agent = F.Agent({'id': 'test', 'port': 443},
                            lambda: {'id': 'session', 'unit': 'device'},
                            directory, directory, 'device', io.BytesIO(), io.BytesIO(),
                            owner_ok=lambda: False)
            with mock.patch.object(agent, 'bind', return_value=('listen', 'unexpected bind', None)) as bind:
                self.assertEqual(agent.run(), 1)
            bind.assert_not_called()


class DNSReadDeadline(unittest.TestCase):
    def test_incomplete_frame_read_returns_on_deadline(self):
        client, server = socket.socketpair()
        with client, server:
            client.sendall(b'\x00')
            client.shutdown(socket.SHUT_WR)
            reader = FN.Reader(server)
            with mock.patch.object(FN.time, 'monotonic', return_value=5):
                with self.assertRaises(TimeoutError):
                    reader.take(FN.HDR.size, deadline=5)

    def test_idle_socket_can_start_a_fresh_frame(self):
        client, server = socket.socketpair()
        with client, server:
            client.sendall(b'1234')
            reader = FN.Reader(server)
            self.assertEqual(reader.take(4), b'1234')
