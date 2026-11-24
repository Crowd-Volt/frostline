"""Exercise the host control transport and its legacy adapter on inert fixtures."""
import argparse
import contextlib
import hashlib
import json
import os
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_ctrl_sock as CTRL  # noqa: E402
from _activity import present_bytes  # noqa: E402
from frostline_commands.specs import TAP as TAP_SPEC  # noqa: E402


class ControlSocket(unittest.TestCase):
    def setUp(self):
        umask = os.umask(0o002)
        self.addCleanup(os.umask, umask)
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())) / ('device-' + 'd' * 120)
        self.state.mkdir(mode=0o700)
        self.session = 'fixture-session'
        self.directory = self.state / 'control-socket'
        self.name = hashlib.sha256(self.session.encode()).hexdigest()[:24] + '.sock'

    def server(self, dispatch=None, **options):
        return CTRL.Server(self.state, self.session, dispatch or self.dispatch, **options)

    @staticmethod
    def dispatch(method, params, deadline=None, cancelled=None):
        return {'status': 'ok', 'method': method, 'params': params}

    def client(self, **options):
        return CTRL.Client(self.state, self.session, options.pop('pid', os.getpid()), **options)

    @contextlib.contextmanager
    def raw(self):
        with CTRL.directory_fd(self.directory) as fd, socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(2)
            conn.connect(str(CTRL.fd_path(fd) / self.name))
            yield conn

    def ping(self):
        with self.client() as peer:
            return peer.call('ping')

    def assert_refused(self, conn):
        try:
            self.assertEqual(conn.recv(1), b'')
        except ConnectionResetError:
            pass

    def test_persistent_roundtrips_and_short_address(self):
        self.assertGreater(len(os.fsencode(self.directory / self.name)), 108)
        with self.server(), self.client() as peer:
            self.assertEqual(self.directory.stat().st_mode & 0o7777, 0o700)
            self.assertEqual((self.directory / self.name).stat().st_mode & 0o7777, 0o600)
            self.assertEqual(peer.call('ping'), {'session': self.session})
            self.assertEqual(peer.call('look', all_nodes=False, hit=True),
                             {'status': 'ok', 'method': 'look', 'params': {'all_nodes': False, 'hit': True}})
        self.assertFalse((self.directory / self.name).exists())
        with self.assertRaises(CTRL.Unavailable), self.client():
            self.fail('connected to a closed socket')

    def test_server_refuses_peer_uid_mismatch(self):
        with self.server(peer_uid=os.geteuid() + 1), self.raw() as conn:
            self.assert_refused(conn)

    def test_client_refuses_peer_pid_mismatch(self):
        with self.server(), self.assertRaises(PermissionError), self.client(pid=os.getpid() + 1):
            self.fail('connected to an unverified server')

    def test_server_refuses_same_uid_no_new_privs_child(self):
        child = """import ctypes, os, socket, struct, sys
fd = os.open(sys.argv[1], os.O_PATH | os.O_DIRECTORY)
assert ctypes.CDLL(None).prctl(38, 1, 0, 0, 0) == 0
with socket.socket(socket.AF_UNIX) as sock:
    sock.settimeout(2)
    sock.connect('/proc/self/fd/%d/%s' % (fd, sys.argv[2]))
    ping = b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{}}'
    try:
        sock.sendall(struct.pack('!I', len(ping)) + ping)
        assert sock.recv(1) == b''
    except (BrokenPipeError, ConnectionResetError):
        pass
"""
        with self.server():
            subprocess.run([sys.executable, '-B', '-c', child, str(self.directory), self.name],
                           timeout=4, check=True, capture_output=True)
            self.assertEqual(self.ping(), {'session': self.session})

    def test_oversized_header_rejected_before_reading_body(self):
        with self.server(), self.raw() as conn:
            conn.sendall(struct.pack('!I', CTRL.MAX_REQUEST + 1))
            self.assert_refused(conn)
            self.assertEqual(self.ping(), {'session': self.session})

    def test_client_rejects_oversized_reply_before_reading_body(self):
        with mock.patch.object(CTRL.Server, '_reply', return_value=struct.pack('!I', CTRL.MAX_RESPONSE + 1)):
            with self.server(), self.client() as peer, self.assertRaisesRegex(CTRL.ProtocolError, 'size limit'):
                peer.call('ping', timeout=1)

    def test_wire_rejects_duplicate_fields_and_invalid_parameters(self):
        bad = [
            b'{"jsonrpc":"2.0","id":1,"id":2,"method":"ping","params":{}}',
            b'{"jsonrpc":"2.0","id":true,"method":"ping","params":{}}',
            b'{"jsonrpc":"2.0","id":1,"method":"tap","params":{"x":1e3000,"y":3,"hold_ms":10}}',
            b'{"jsonrpc":"2.0","id":1,"method":"tree","params":{"all_nodes":false,"hit":false,"path":"/"}}',
            b'{"jsonrpc":"2.0","id":1,"method":"tap","params":{"x":false,"y":3,"hold_ms":10}}',
            b'{"jsonrpc":"2.0","id":1,"method":"exec","params":{}}',
            b'\xff',
        ]
        dispatch = mock.Mock()
        with self.server(dispatch):
            for payload in bad:
                with self.subTest(payload=payload), self.raw() as conn:
                    conn.sendall(struct.pack('!I', len(payload)) + payload)
                    self.assert_refused(conn)
            dispatch.assert_not_called()

    def test_client_rejects_mismatched_response_id(self):
        response = CTRL._encode({'jsonrpc': '2.0', 'id': 2, 'result': {'session': self.session}}, CTRL.MAX_RESPONSE)
        with mock.patch.object(CTRL.Server, '_reply', return_value=response):
            with self.server(), self.client() as peer, self.assertRaisesRegex(CTRL.ProtocolError, 'ID'):
                peer.call('ping')

    def test_startup_preserves_symlink_and_foreign_socket(self):
        self.directory.mkdir(mode=0o700)
        node = self.directory / self.name
        target = self.state / 'protected'
        target.write_text('keep')
        node.symlink_to(target)
        with self.assertRaises(OSError), self.server():
            self.fail('server replaced a symlink')
        with self.assertRaises(PermissionError), self.client():
            self.fail('client followed a symlink')
        self.assertTrue(node.is_symlink())
        self.assertEqual(target.read_text(), 'keep')
        node.unlink()
        with CTRL.directory_fd(self.directory) as fd, socket.socket(socket.AF_UNIX) as foreign:
            foreign.bind(str(CTRL.fd_path(fd) / self.name))
            old = node.lstat()
            with self.assertRaises(OSError), self.server():
                self.fail('server replaced a foreign socket')
            self.assertTrue(os.path.samestat(old, node.lstat()))

    def test_teardown_preserves_foreign_replacement(self):
        with socket.socket(socket.AF_UNIX) as foreign, CTRL.directory_fd(self.state) as state_fd:
            with self.server():
                node = self.directory / self.name
                node.unlink()
                foreign.bind(str(CTRL.fd_path(state_fd) / 'control-socket' / self.name))
                replacement = node.lstat()
            self.assertTrue(os.path.samestat(replacement, node.lstat()))

    def test_rejects_symlink_directory(self):
        target = self.state / 'other'
        target.mkdir(mode=0o700)
        self.directory.symlink_to(target, target_is_directory=True)
        with self.assertRaises(OSError), self.server():
            self.fail('server followed a symlink directory')
        self.assertEqual(list(target.iterdir()), [])

    def test_concurrent_clients_can_wait_for_one_present(self):
        with self.server() as server, ThreadPoolExecutor(max_workers=5) as pool:
            ready = threading.Barrier(5)

            def subscribe():
                with self.client() as peer:
                    ready.wait(timeout=3)
                    return peer.call('present_wait', after=9, timeout_ms=1000)

            waiters = [pool.submit(subscribe) for _ in range(4)]
            server.events.publish(9)
            ready.wait(timeout=3)
            self.assertEqual(self.ping(), {'session': self.session})
            server.events.publish(10)
            self.assertEqual([future.result(timeout=3) for future in waiters], [{'count': 10}] * 4)

    def test_unchanged_present_timeout_and_new_connection(self):
        with self.server() as server, self.client() as peer:
            server.events.publish(4)
            self.assertEqual(peer.call('present_wait', after=4, timeout_ms=20), {'count': None})
            server.events.publish(1)
            self.assertEqual(peer.call('present_wait', after=4, timeout_ms=20), {'count': 1})

    def test_partial_frames_and_idle_timeout_do_not_poison_subsequent_peers(self):
        with self.server(idle_timeout=0.12), self.raw() as stalled:
            with self.raw() as disconnected:
                disconnected.sendall(struct.pack('!I', 100) + b'{')
            stalled.sendall(b'\x00')
            self.assert_refused(stalled)
            self.assertEqual(self.ping(), {'session': self.session})

    def test_client_timeout_does_not_replay_tap(self):
        started = threading.Event()
        release = threading.Event()

        def tap(method, params, deadline, cancelled):
            started.set()
            release.wait(2)
            return {'plan': 1, 'injector': 'done'}

        dispatch = mock.Mock(side_effect=tap)
        with self.server(dispatch), self.client() as peer:
            try:
                with self.assertRaises(TimeoutError):
                    peer.call('tap', timeout=0.2, x=20, y=30, hold_ms=80)
                self.assertTrue(started.wait(2))
                self.assertEqual(self.ping(), {'session': self.session})
                self.assertEqual(dispatch.call_args.args[:2], ('tap', {'x': 20, 'y': 30, 'hold_ms': 80}))
                self.assertEqual(dispatch.call_count, 1)
            finally:
                release.set()

    def test_paired_fixture_roundtrip_latency(self):
        start_poll = threading.Event()
        stop_poll = threading.Event()
        request = self.state / 'ping.req'
        reply = self.state / 'ping.done'

        def poll_worker():
            while not stop_poll.is_set():
                if request.exists():
                    request.rename(reply)
                start_poll.set()
                stop_poll.wait(0.01)

        def compare(peer):
            socket_times, poll_times = [], []
            for _ in range(16):
                t = time.monotonic()
                peer.call('ping')
                socket_times.append(time.monotonic() - t)
                t = time.monotonic()
                request.touch()
                deadline = t + 2
                while not reply.exists() and time.monotonic() < deadline:
                    time.sleep(0.005)
                reply.unlink()
                poll_times.append(time.monotonic() - t)
            return tuple(statistics.median(rows) * 1000 for rows in (socket_times, poll_times))

        with self.server(), self.client() as peer, ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(poll_worker)
            try:
                self.assertTrue(start_poll.wait(2))
                for run in (1, 2):
                    socket_ms, poll_ms = compare(peer)
                    print('MEASURED fixture run %d: socket median %.3f ms, file-drop poll median %.3f ms'
                          % (run, socket_ms, poll_ms), file=sys.stderr, flush=True)
                    self.assertLess(socket_ms, poll_ms)
            finally:
                stop_poll.set()
                worker.result(timeout=2)


    # --- review of #1135 (security) ---------------------------------------------------------------------------------------

    def refused_child(self, count):
        """a same-uid NoNewPrivs process (a guest-like peer: it fails the native check) opening `count` connections"""
        child = """import ctypes, os, socket, sys
fd = os.open(sys.argv[1], os.O_PATH | os.O_DIRECTORY)
assert ctypes.CDLL(None).prctl(38, 1, 0, 0, 0) == 0
for _ in range(int(sys.argv[3])):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(2)
        sock.connect('/proc/self/fd/%d/%s' % (fd, sys.argv[2]))
        try:
            sock.recv(1)
        except OSError:
            pass
"""
        subprocess.run([sys.executable, '-B', '-c', child, str(self.directory), self.name, str(count)],
                       timeout=20, check=True, capture_output=True)

    def test_refused_peers_reserve_no_slot_and_start_no_thread(self):
        # the peer is authenticated in the acceptor, before a slot is reserved or a worker started: a flood of refused peers
        # (more than MAX_CLIENTS) costs the device nothing and a real peer is served at once
        created = []
        real = threading.Thread

        def spy(*args, **kwargs):
            if kwargs.get('name') == 'frostline-control-peer':
                created.append(kwargs['name'])
            return real(*args, **kwargs)

        with mock.patch.object(CTRL.threading, 'Thread', spy), self.server() as server:
            self.refused_child(CTRL.MAX_CLIENTS * 3)
            self.assertEqual(created, [])
            self.assertEqual(len(server._connections), 0)
            self.assertEqual(self.ping(), {'session': self.session})

    def test_one_peer_cannot_hold_every_slot(self):
        with self.server(), contextlib.ExitStack() as stack:
            held = [stack.enter_context(self.raw()) for _ in range(CTRL.MAX_PER_PEER)]
            self.assertLess(CTRL.MAX_PER_PEER, CTRL.MAX_CLIENTS)
            self.assert_refused(stack.enter_context(self.raw()))     # one more from the same process: closed
            ping = b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{}}'
            held[0].sendall(struct.pack('!I', len(ping)) + ping)     # the ones it holds still work
            self.assertEqual(held[0].recv(4)[:3], b'\x00\x00\x00')

    def test_work_beyond_the_device_cap_is_told_busy_before_anything_ran(self):
        release = threading.Event()
        entered = threading.Event()

        def slow(method, params, deadline, cancelled):
            entered.set()
            release.wait(5)
            return {'status': 'ok', 'nodes': []}

        with mock.patch.object(CTRL, 'WORK_WAIT', 0.2), self.server(slow, max_work=1), self.client() as one, self.client() as two:
            holder = threading.Thread(target=lambda: one.call('tree', all_nodes=False, hit=False))
            holder.start()
            try:
                self.assertTrue(entered.wait(2))
                with self.assertRaises(CTRL.RemoteError) as caught:
                    two.call('tree', all_nodes=False, hit=False)
                self.assertEqual(caught.exception.code, 'busy')
            finally:
                release.set()
                holder.join(3)

    def test_calls_get_a_deadline_and_shutdown_waits_for_them(self):
        seen = {}
        entered = threading.Event()
        finished = threading.Event()

        def long_call(method, params, deadline, cancelled):
            seen['left'] = deadline - time.monotonic()
            entered.set()
            while not cancelled():
                time.sleep(0.01)
            time.sleep(0.2)          # the call winds down after it saw the cancellation
            finished.set()
            return {'status': 'ok', 'nodes': []}

        errors = []
        with self.server(long_call, drain_timeout=3) as server:
            peer = self.client().__enter__()
            caller = threading.Thread(target=lambda: errors.append(self._call_quietly(peer)))
            caller.start()
            self.assertTrue(entered.wait(2))
        # leaving the server waited for the call in flight (its generation resources are retired only after this)
        self.assertTrue(finished.is_set())
        self.assertTrue(0 < seen['left'] <= CTRL.CALL_BUDGET)
        caller.join(3)

    @staticmethod
    def _call_quietly(peer):
        try:
            peer.call('tree', all_nodes=False, hit=False, timeout=5)
        except Exception as exc:  # noqa: BLE001 - the connection is shut down under it
            return exc

    def test_guest_shaped_results_are_refused(self):
        for result in ({'status': 'ok', 'nodes': ['not-a-node']}, {'status': 'x' * 100, 'nodes': []},
                       {'status': 'ok', 'nodes': [{}] * (CTRL.MAX_NODES + 1)}):
            with self.subTest(result=str(result)[:40]), self.server(lambda m, p, d, c, r=result: r), self.client() as peer:
                with self.assertRaises(CTRL.RemoteError) as caught:
                    peer.call('tree', all_nodes=False, hit=False)
                self.assertEqual(caught.exception.code, 'internal')

    def stale_socket(self, name, mode=0o600):
        node = self.directory / name
        with socket.socket(socket.AF_UNIX) as old, CTRL.directory_fd(self.directory) as fd:
            old.bind(str(CTRL.fd_path(fd) / name))
        os.chmod(node, mode)           # the listener is gone: the node stays, connections are refused
        return node

    def test_stale_endpoints_of_dead_supervisors_are_reclaimed_and_foreign_ones_kept(self):
        self.directory.mkdir(mode=0o700)
        dead = [self.stale_socket(('%024x' % n) + '.sock') for n in range(1, 4)]
        foreign_mode = self.stale_socket('f' * 24 + '.sock', 0o644)
        odd_name = self.stale_socket('not-an-endpoint.sock')
        regular = self.directory / ('e' * 24 + '.sock')
        regular.write_text('x')
        link = self.directory / ('d' * 24 + '.sock')
        link.symlink_to(self.state)
        with mock.patch.object(CTRL, 'STALE_AGE', 0), \
                CTRL.directory_fd(self.directory) as fd, socket.socket(socket.AF_UNIX) as live:
            live_name = 'c' * 24 + '.sock'
            live.bind(str(CTRL.fd_path(fd) / live_name))
            live.listen(1)
            os.chmod(self.directory / live_name, 0o600)
            with self.server():
                self.assertEqual(self.ping(), {'session': self.session})
                for node in dead:
                    self.assertFalse(node.exists() or node.is_symlink(), node.name)
                for node in (foreign_mode, odd_name, regular, link, self.directory / live_name):
                    self.assertTrue(node.exists() or node.is_symlink(), node.name)

    def test_a_fresh_endpoint_is_not_reclaimed_and_the_pass_is_bounded(self):
        self.directory.mkdir(mode=0o700)
        young = self.stale_socket('a' * 24 + '.sock')
        with self.server():            # STALE_AGE is the default: the just-bound node is too young to judge
            self.assertTrue(young.exists())
        many = [self.stale_socket(('%024x' % n) + '.sock') for n in range(10, 20)]
        with mock.patch.object(CTRL, 'STALE_AGE', 0), mock.patch.object(CTRL, 'STALE_REMOVE', 3), self.server():
            self.assertEqual(sum(1 for node in many if not node.exists()), 3)


class CliBridge(unittest.TestCase):
    def setUp(self):
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(TOOLS.parent), 'FROSTLINE_STATE': str(self.top / 'state')}), \
                mock.patch.object(sys, 'argv', ['frostline']):
            import frostline_core as frostline
        self.cli = frostline
        self.state = self.top / 'agent'
        self.state.mkdir(mode=0o700)
        self.frames = self.top / 'frames'
        self.frames.mkdir(mode=0o700)
        self.session = {'id': 'test', 'state': 'ready', 't_up': time.time(), 'frames': str(self.frames),
                        'supervisor_pid': os.getpid(), 'context': 12}
        self.enterContext(mock.patch.multiple(self.cli, INSTALLED=True, STATE=self.state, SESSION=self.state / 'session.json',
                                             MULTI=False, CALLER=None, DEVICE=None))
        self.enterContext(mock.patch.object(self.cli.USERS, 'multi_user', return_value=False))
        self.enterContext(mock.patch.object(self.cli, 'supervisor_alive', return_value=True))
        self.enterContext(mock.patch.dict(os.environ, {'FROSTLINE_CTRL_SOCKET': '1'}))
        self.cli.SESSION.write_text(json.dumps(self.session))

    def test_tree_and_coordinate_tap_through_supervisor_and_absence_fallback(self):
        def reply():
            for request, response, body in [
                ('frostline-text-cmd-1.txt', 'frostline-text-result-1.json', {'status': 'ok', 'nodes': []}),
                ('frostline-input-plan-1.bin', 'frostline-plan-result-1.json', {'status': 'done'}),
            ]:
                deadline = time.monotonic() + 3
                while not (self.frames / request).is_file():
                    if time.monotonic() >= deadline:
                        self.fail('adapter did not publish ' + request)
                    time.sleep(0.005)
                tmp = self.frames / (response + '.tmp')
                tmp.write_text(json.dumps(body))
                tmp.rename(self.frames / response)

        with self.cli._control_server(self.session), ThreadPoolExecutor(max_workers=1) as pool:
            self.assertIsNotNone(self.cli._control_socket_call(self.session, 'ping'))
            job = pool.submit(reply)
            with mock.patch.object(self.cli, 'name_tabs'), mock.patch.object(self.cli, 'hosted_trees', return_value=[]):
                self.assertEqual(self.cli.get_tree(self.session)['nodes'], [])
            tap = argparse.Namespace(x=10, y=20, text=None, hold=80)
            self.assertEqual(TAP_SPEC.handler(TAP_SPEC.bind(tap), self.cli.CommandHost(vars(self.cli)))['injector'], 'done')
            job.result(timeout=3)
        with mock.patch.object(self.cli, 'text_cmd', return_value={'status': 'ok', 'nodes': []}) as legacy, \
                mock.patch.object(self.cli, 'name_tabs'), mock.patch.object(self.cli, 'hosted_trees', return_value=[]):
            self.cli.get_tree(self.session)
            legacy.assert_called_once_with(self.session, 'tree', '', forget=False)
        with mock.patch.object(self.cli, 'send_plan', return_value=(2, {'status': 'done'})) as legacy:
            self.assertEqual(TAP_SPEC.handler(TAP_SPEC.bind(tap), self.cli.CommandHost(vars(self.cli)))['plan'], 2)
            legacy.assert_called_once()

    def test_lost_tap_reply_never_uses_legacy_fallback(self):
        tap = argparse.Namespace(x=10, y=20, text=None, hold=80)
        with self.cli._control_server(self.session), mock.patch.object(CTRL.Client, 'call', side_effect=TimeoutError), \
                mock.patch.object(self.cli, 'send_plan') as legacy:
            with self.assertRaisesRegex(self.cli.Fail, 'control socket interrupted'):
                TAP_SPEC.handler(TAP_SPEC.bind(tap), self.cli.CommandHost(vars(self.cli)))
            legacy.assert_not_called()

    def test_present_wait_samples_the_bound_frames_directory(self):
        count = 11
        present = self.frames / 'display.present'
        present.write_bytes(present_bytes(count=count))   # r7: present_wait samples the activity count (+192)
        with self.cli._control_server(self.session):
            self.assertEqual(self.cli._control_socket_call(self.session, 'present_wait', after=10, timeout_ms=100),
                             {'count': count})

    def test_bridge_receipts_reject_symlink_fifo_and_oversize(self):
        target = self.top / 'target'
        target.write_text('{"private":true}')
        leaf = self.frames / 'receipt'
        leaf.symlink_to(target)
        with self.assertRaises(OSError):
            self.cli._control_receipt(leaf, 256)
        leaf.unlink()
        os.mkfifo(leaf)
        with self.assertRaises(OSError):
            self.cli._control_receipt(leaf, 256)
        leaf.unlink()
        leaf.write_text(' ' * 512)
        with self.assertRaisesRegex(ValueError, 'read limit'):
            self.cli._control_receipt(leaf, 256)

    def test_team_policy_keeps_socket_disabled(self):
        with mock.patch.object(self.cli.USERS, 'multi_user', return_value=True), self.cli._control_server(self.session):
            self.assertIsNone(self.cli._control_socket_call(self.session, 'ping'))
            self.assertFalse((self.state / 'control-socket').exists())

    # --- review of #1135 (security) ---------------------------------------------------------------------------------------

    def answer_tree(self, frames, index=1):
        """the in-app observer: answers text command `index` in `frames` once it shows up"""
        deadline = time.monotonic() + 4
        request = frames / ('frostline-text-cmd-%d.txt' % index)
        while not request.is_file():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        tmp = frames / 'result.tmp'
        tmp.write_text(json.dumps({'status': 'ok', 'nodes': []}))
        tmp.rename(frames / ('frostline-text-result-%d.json' % index))
        return True

    def tree_through_socket(self):
        with mock.patch.object(self.cli, 'name_tabs'), mock.patch.object(self.cli, 'hosted_trees', return_value=[]):
            return self.cli.get_tree(self.session)

    def test_a_relaunch_moves_the_server_to_the_new_generation(self):
        # relaunch renames frames/ to frames.g1 and creates a fresh frames/, and resets the counters. The server used to keep
        # the descriptor of the archived directory: its commands went where nothing listens (MEASURED in the review fixture:
        # the direct reader saw the replacement directory, the socket the old one).
        with self.cli._control_server(self.session), ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(self.answer_tree, self.frames)
            self.assertEqual(self.tree_through_socket()['nodes'], [])
            self.assertTrue(job.result(timeout=5))
            # the switch, as _relaunch does it: relaunching, archive, fresh directory, counters reset, then ready with the generation
            self.session.update(state='relaunching')
            self.cli.SESSION.write_text(json.dumps(self.session))
            os.rename(self.frames, self.top / 'frames.g1')
            archived = sorted(p.name for p in (self.top / 'frames.g1').iterdir())
            self.frames.mkdir(mode=0o700)
            for name in ('plan', 'text', 'context'):
                with contextlib.suppress(OSError):
                    self.cli.counter_path(self.session, name).unlink()
            job = pool.submit(self.answer_tree, self.frames)
            self.assertEqual(self.tree_through_socket()['nodes'], [])    # mid-switch: the file route, into the live frames/
            self.assertTrue(job.result(timeout=5))
            for name in ('plan', 'text', 'context'):
                with contextlib.suppress(OSError):
                    self.cli.counter_path(self.session, name).unlink()
            for leftover in self.frames.iterdir():
                leftover.unlink()
            self.session.update(state='ready', generation=2)
            self.cli.SESSION.write_text(json.dumps(self.session))
            job = pool.submit(self.answer_tree, self.frames)
            self.assertEqual(self.tree_through_socket()['nodes'], [])
            self.assertTrue(job.result(timeout=5))     # the command went to the NEW directory ...
            self.assertEqual(sorted(p.name for p in (self.top / 'frames.g1').iterdir()), archived)   # ... and nothing to the archive

    def test_a_switch_the_session_has_not_caught_up_with_is_served_by_the_file_route(self):
        # the early-death retry: the directory is replaced (frames.g1 exists) while the session still says generation 1
        with self.cli._control_server(self.session):
            os.rename(self.frames, self.top / 'frames.g1')
            self.frames.mkdir(mode=0o700)
            archived = sorted(p.name for p in (self.top / 'frames.g1').iterdir())
            with ThreadPoolExecutor(max_workers=1) as pool:
                job = pool.submit(self.answer_tree, self.frames)
                self.assertEqual(self.tree_through_socket()['nodes'], [])   # answered in the live directory: the file route served it
                self.assertTrue(job.result(timeout=5))
            self.assertEqual(sorted(p.name for p in (self.top / 'frames.g1').iterdir()), archived)

    def test_present_samples_follow_the_pinned_generation_only(self):
        present = self.frames / 'display.present'
        present.write_bytes(present_bytes(count=11))   # r7: the activity count (+192)
        with self.cli._control_server(self.session):
            self.assertEqual(self.cli._control_socket_call(self.session, 'present_wait', after=10, timeout_ms=100), {'count': 11})
            os.rename(self.frames, self.top / 'frames.g1')       # the archive keeps its old count; nothing new is published yet
            self.frames.mkdir(mode=0o700)
            self.assertEqual(self.cli._control_socket_call(self.session, 'present_wait', after=10, timeout_ms=50), {'count': None})

    def test_an_extension_launched_supervisor_publishes_no_endpoint(self):
        with mock.patch.object(CTRL, 'native_process', return_value=False), self.cli._control_server(self.session):
            self.assertFalse((self.state / 'control-socket').exists())
            self.assertIsNone(self.cli._control_socket_call(self.session, 'ping'))

    def test_occupied_mailbox_names_end_in_a_busy_refusal_not_a_long_walk(self):
        for n in range(1, self.cli.CONTROL_NAME_PROBES + 40):
            (self.frames / ('frostline-text-cmd-%d.txt' % n)).touch()
        started = time.monotonic()
        with self.assertRaises(self.cli.Fail) as caught:
            self.cli.text_cmd(self.session, 'tree', '', pinned_frames=self.frames, deadline=time.monotonic() + 5)
        self.assertEqual(caught.exception.kind, 'busy')
        self.assertLess(time.monotonic() - started, 2)
        with self.assertRaises(self.cli.Fail) as caught:
            for n in range(1, self.cli.CONTROL_NAME_PROBES + 40):
                (self.frames / ('frostline-input-plan-%d.bin' % n)).touch()
            self.cli._send_plan(self.session, [], 1.0, False, False, pinned_frames=self.frames, deadline=time.monotonic() + 5)
        self.assertEqual(caught.exception.kind, 'busy')

    def test_a_held_input_lock_ends_at_the_calls_deadline(self):
        with self.cli.Flock(self.state / 'input.lock'):
            started = time.monotonic()
            with self.assertRaises(self.cli.Fail) as caught:
                self.cli._send_plan(self.session, [], 1.0, False, False, pinned_frames=self.frames,
                                    deadline=time.monotonic() + 0.3)
            self.assertEqual(caught.exception.kind, 'busy')
            self.assertLess(time.monotonic() - started, 2)

    def test_a_guest_receipt_without_a_usable_status_is_not_an_outcome(self):
        (self.frames / 'frostline-plan-result-1.json').write_text(json.dumps({'status': ['done']}))
        with self.assertRaises(self.cli.Fail) as caught:
            self.cli._send_plan(self.session, [], 1.0, False, False, pinned_frames=self.frames, deadline=time.monotonic() + 3)
        self.assertEqual(caught.exception.kind, 'device-failed')
