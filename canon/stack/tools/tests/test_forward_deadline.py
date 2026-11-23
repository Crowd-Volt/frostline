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

    def test_forward_never_admits_a_replacement_session(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            sessions = iter(({'id': 'first', 'unit': 'device'}, {'id': 'second', 'unit': 'replacement'}))
            agent = F.Agent({'id': 'test', 'port': 443}, lambda: next(sessions),
                            directory, directory, 'device', io.BytesIO(), io.BytesIO())
            with mock.patch.object(F, 'unit_cgroup', return_value='/fixture'), \
                    mock.patch.object(F, 'cgroup_id', return_value=7):
                agent.refresh_session()
                self.assertEqual((agent.session or {}).get('id'), 'first')
                agent.refresh_session()
            self.assertTrue(agent.stop.is_set())
            self.assertEqual(agent.why, 'session-changed')
            self.assertEqual(agent.admit(None), ('no-device', None))

    def test_armed_forward_expires_even_if_client_is_active(self) -> None:
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(F.time, 'monotonic') as clock:
            clock.return_value = 1
            agent = F.Agent({'id': 'test', 'port': 443}, lambda: None,
                            directory, directory, 'device', io.BytesIO(), io.BytesIO())
            clock.return_value = 122
            agent.refresh_session()
            self.assertTrue(agent.stop.is_set())
            self.assertEqual(agent.why, 'arm-timeout')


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
