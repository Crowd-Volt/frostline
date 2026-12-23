"""lab 5 r16: the box end of `frostline forward` (frostline_forward.py): frames, the device address, and the admission rule
(a peer is admitted only when the kernel says its socket was made in the device's cgroup). Uses real loopback sockets and
this process's own cgroup as "the device". Run: python3 -m unittest tests.test_forward_r16"""
import json
import os
import socket
import sys
import tempfile

_TEMP_DIRS = []
def _tmpdir(prefix='tmp'):
    d = tempfile.mkdtemp(prefix=prefix)
    _TEMP_DIRS.append(d)
    return d
import atexit as _atexit
@_atexit.register
def _clean_tmp_dirs():
    import shutil as _sh
    for d in _TEMP_DIRS:
        _sh.rmtree(d, ignore_errors=True)
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_forward as F  # noqa: E402
import fwd_lease_fake  # noqa: E402

fwd_lease_fake.install(F)


def own_cgroup():
    try:
        rel = open('/proc/self/cgroup').read().strip().split('::', 1)[1]
        p = '/sys/fs/cgroup' + rel
        return p if os.path.isdir(p) else None
    except (OSError, IndexError):
        return None


class Harness:
    """an Agent whose "laptop" is this test: frames over two pipes"""
    def __init__(self, session, port=0, device: str = 'dev-a', localhost: bool = False):
        self.dir = _tmpdir()
        a_r, t_w = os.pipe()
        t_r, a_w = os.pipe()
        self.mux = F.Mux(os.fdopen(t_r, 'rb', 0), os.fdopen(t_w, 'wb', 0))
        self.session = session
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        self.port = port or s.getsockname()[1]
        s.close()
        self.agent = F.Agent({'id': 't1', 'port': self.port, 'name': None, 'localhost': localhost}, lambda: self.session, self.dir, self.dir, device,
                             os.fdopen(a_r, 'rb', 0), os.fdopen(a_w, 'wb', 0))
        self.rc = None
        self.th = threading.Thread(target=self._run, daemon=True)
        self.th.start()
        self.hello = self.expect(F.HELLO)

    def _run(self):
        self.rc = self.agent.run()

    def expect(self, typ):
        while True:
            fr = self.mux.recv()
            assert fr is not None, 'stream ended waiting for frame %d' % typ
            if fr[0] == typ:
                return fr[1], (json.loads(fr[2]) if typ in (F.HELLO, F.OPEN, F.EVENT, F.BYE) else fr[2])


@unittest.skipUnless(sys.platform.startswith('linux') and own_cgroup(), 'needs Linux with cgroup v2')
class Admission(unittest.TestCase):
    def setUp(self):
        self.cg = own_cgroup()
        self._unit = F.unit_cgroup
        F.unit_cgroup = lambda unit, uid=None: self.cg if unit == 'mine' else '/sys/fs/cgroup'

    def tearDown(self):
        F.unit_cgroup = self._unit

    def test_kernel_names_the_peer_cgroup(self):
        ls = socket.socket()
        ls.bind(('127.0.0.1', 0))
        ls.listen(1)
        c = socket.create_connection(ls.getsockname())
        a, _ = ls.accept()
        peer = F.peer_socket(a)
        self.assertEqual(peer['uid'], os.getuid())
        self.assertEqual(peer['cgroup_id'], F.cgroup_id(self.cg))
        for s in (a, c, ls):
            s.close()

    def test_own_device_is_carried_both_ways_and_listed(self):
        h = Harness({'id': 's1', 'unit': 'mine'})
        self.assertTrue(h.hello[1]['ok'])
        self.assertRegex(h.hello[1]['address'], r'^127\.200\.\d+\.\d+$')   # the stand-in lease's (fwd_lease_fake)
        c = socket.create_connection((h.hello[1]['address'], h.port))
        cid, o = h.expect(F.OPEN)
        self.assertEqual(o, {'id': 't1'})          # a forward id, never a target
        h.mux.send(F.OPENED, cid)
        c.sendall(b'ping')
        self.assertEqual(h.expect(F.DATA), (cid, b'ping'))
        h.mux.send(F.DATA, cid, b'pong')
        self.assertEqual(c.recv(10), b'pong')
        self.assertEqual([x['id'] for x in F.listing(h.dir)], ['t1'])
        c.close()
        h.session = None                           # the device goes down: the forward ends by itself
        _, bye = h.expect(F.BYE)
        self.assertEqual(bye['reason'], 'down')
        h.th.join(5)
        self.assertEqual(F.listing(h.dir), [])

    def test_a_peer_from_another_cgroup_is_reset_and_never_announced(self):
        h = Harness({'id': 's1', 'unit': 'other'})   # the "device" is another cgroup than this process
        try:
            c = socket.create_connection((h.hello[1]['address'], h.port))
        except ConnectionResetError:   # on a loaded box the reset can land before connect() returns
            c = None
        _, ev = h.expect(F.EVENT)
        self.assertEqual((ev['event'], ev['why']), ('refused', 'other-cgroup'))
        if c is not None:
            c.settimeout(5)
            with self.assertRaises(OSError):
                if c.recv(1) == b'':
                    raise ConnectionResetError
        h.mux.send(F.BYE, 0, b'{}')
        h.th.join(5)
        self.assertEqual(h.agent.stats['connections'], 0)

    def test_two_devices_share_a_port_without_accepting_the_other_cgroup(self) -> None:
        first = Harness({'id': 's1', 'unit': 'mine'})
        second = Harness({'id': 's2', 'unit': 'other'}, first.port, device='dev-b')
        self.assertNotEqual(first.hello[1]['address'], second.hello[1]['address'])
        try:
            try:
                conn = socket.create_connection((second.hello[1]['address'], first.port), timeout=5)
            except ConnectionResetError:
                conn = None
            _, event = second.expect(F.EVENT)
            self.assertEqual((event['event'], event['why']), ('refused', 'other-cgroup'))
            self.assertEqual(second.agent.stats['connections'], 0)
            if conn is not None:
                conn.close()
            with socket.create_connection((first.hello[1]['address'], first.port), timeout=5):
                first.expect(F.OPEN)
        finally:
            for harness in (first, second):
                harness.mux.send(F.BYE, 0, b'{}')
                harness.th.join(5)

    def test_a_localhost_forward_lives_on_after_the_service_mapped_it(self) -> None:
        """the lease's control channel is also how the agent learns that the service went: it must stay open, and usable, once the
        service attached the app's localhost (closing it ended the forward on the next tick)"""
        ours, service = socket.socketpair()
        asked = []

        def serve() -> None:   # frostline_fwlease.op_forward_lease's side: R, then the device's unit, one JSON line each
            for size in (1, 256):
                asked.append(service.recv(size))
                service.sendall(b'{}\n')
        threading.Thread(target=serve, daemon=True).start()
        fake = F.lease

        def lease(spec: dict, device: str) -> tuple[socket.socket, socket.socket]:
            listener, control = fake(spec, device)
            control.close()
            return listener, ours
        vars(F)['lease'] = lease
        self.addCleanup(setattr, F, 'lease', fake)
        h = Harness({'id': 's1', 'unit': 'mine'}, localhost=True)
        self.assertTrue(h.hello[1]['localhost_mapped'], h.hello[1])
        self.assertEqual(asked, [b'R', b'mine\n'])
        h.th.join(1.5)   # three ticks of the agent's loop
        self.assertTrue(h.th.is_alive(), 'the forward ended by itself after it mapped localhost')
        c = socket.create_connection((h.hello[1]['address'], h.port))
        cid, _ = h.expect(F.OPEN)
        h.mux.send(F.OPENED, cid)
        c.sendall(b'ping')
        self.assertEqual(h.expect(F.DATA), (cid, b'ping'))
        c.close()
        service.close()   # the service stopped: the forward ends, and says why
        self.assertEqual(h.expect(F.BYE)[1]['reason'], 'lease-ended')
        h.th.join(5)
        self.assertFalse(h.th.is_alive())

    def test_nothing_is_admitted_before_a_device_is_up(self):
        h = Harness(None)
        self.assertTrue(h.hello[1]['armed'])
        try:
            socket.create_connection((h.hello[1]['address'], h.port)).close()
        except ConnectionResetError:   # on a loaded box the reset can land before connect() returns
            pass
        _, ev = h.expect(F.EVENT)
        self.assertEqual(ev['why'], 'no-device')
        h.mux.send(F.BYE, 0, b'{}')
        h.th.join(5)


class Pure(unittest.TestCase):
    def test_spec(self):
        self.assertIsNone(F.check_spec({'id': '8081', 'port': 8081, 'name': None}))
        self.assertIsNone(F.check_spec({'id': 'api', 'port': 443, 'name': 'api.example.com'}))
        for bad in ({'id': '../x', 'port': 1}, {'id': 'a', 'port': 0}, {'id': 'a', 'port': 70000}, {'id': 'a', 'port': 80, 'name': 'a b'},
                    {'id': 'a', 'port': 80, 'name': '-x.example'}, 'x'):
            self.assertIsNotNone(F.check_spec(bad), bad)

    def test_device_address_is_stable_and_per_device(self):
        a = F.device_address(0, 1001, 'alice')
        self.assertEqual(a, F.device_address(0, 1001, 'alice'))
        self.assertNotEqual(a, F.device_address(0, 1001, 'bob'))
        self.assertNotEqual(a, F.device_address(0, 1001, 'alice', 1))
        first, _, _, last = (int(x) for x in a.split('.'))
        self.assertEqual(first, 127)
        self.assertTrue(1 <= last <= 254)
        self.assertNotEqual(a, '127.0.0.1')

    def test_frames_refuse_an_oversized_payload(self):
        r, w = os.pipe()
        os.write(w, F.HDR.pack(F.DATA, 1, F.MAX_PAYLOAD + 1))
        self.assertIsNone(F.Mux(os.fdopen(r, 'rb', 0), None).recv())
        os.close(w)

    def test_diag_answer_without_a_cgroup_is_not_an_identity(self):
        self.assertIsNone(F.parse_diag(b'\0' * 20))


if __name__ == '__main__':
    unittest.main()
