"""review 8 of `frostline forward` (#791): the owner gate (H1), a taken address (M1), limits (M2)."""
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
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import frostline_forward as F     # noqa: E402
import frostline_users as U       # noqa: E402
from owner_store_fake import owner_store   # noqa: E402
from test_forward_r16 import Harness, own_cgroup   # noqa: E402


class OwnerGate(unittest.TestCase):
    """H1: a forward goes only where the caller may start a session"""
    def setUp(self):
        self.root = os.path.join(_tmpdir(), 'devices')
        os.makedirs(self.root)
        self.owners = self.enterContext(owner_store())
        for name, value in (('members', lambda: ['rowan', 'm1']), ('is_admin', lambda u: False),
                            ('tool_device', lambda u: {'rowan': 'flb-u1000', 'm1': 'flb-u1001'}[u])):
            p = mock.patch.object(U, name, value)
            p.start()
            self.addCleanup(p.stop)

    def check(self, user, dev):
        return U.device_check('forward', dev, os.path.join(self.root, dev), user, False, False)

    def test_another_members_unused_names_and_the_shared_slots_are_refused(self):
        for dev in ('rowan', 'rowan-2', 'd3'):
            r = self.check('m1', dev)
            self.assertIsNotNone(r, dev)
            self.assertIn('not', r[0])

    def test_own_names_are_allowed(self):
        for dev in ('m1', 'm1-2'):
            self.assertIsNone(self.check('m1', dev), dev)
        self.assertIsNone(self.check('rowan', 'rowan-2'))

    def test_a_device_owned_by_someone_else_is_refused(self):
        d = os.path.join(self.root, 'd3')
        os.makedirs(d)
        self.owners.claim(d, 'rowan')
        self.assertIsNotNone(self.check('m1', 'd3'))
        self.assertIsNone(self.check('rowan', 'd3'))


@unittest.skipUnless(sys.platform.startswith('linux') and own_cgroup(), 'needs Linux with cgroup v2')
class OwnerPerSession(unittest.TestCase):
    """H1: the agent asks again who owns the device for every new session"""
    def harness(self, session, owner_ok):
        orig = F.Agent.__init__

        def init(self_, *a, **k):
            orig(self_, *a, owner_ok=owner_ok, **k)
        with mock.patch.object(F.Agent, '__init__', init):
            return Harness(session)

    def test_armed_forward_ends_when_someone_else_starts_the_device(self):
        ok = {'v': True}
        h = self.harness(None, lambda: ok['v'])
        self.assertTrue(h.hello[1]['armed'])
        ok['v'] = False
        cg = own_cgroup()
        h.session = {'id': 's-other', 'unit': 'x'}
        with mock.patch.object(F, 'unit_cgroup', lambda unit, uid=None: cg):
            _, bye = h.expect(F.BYE)
        self.assertEqual(bye['reason'], 'owner')
        h.th.join(5)
        self.assertEqual(F.listing(h.dir), [])

    def test_a_forward_on_someone_elses_live_session_is_refused_at_start(self):
        cg = own_cgroup()
        r1, w1 = os.pipe()
        r2, w2 = os.pipe()
        d = _tmpdir()
        with mock.patch.object(F, 'unit_cgroup', lambda unit, uid=None: cg):
            a = F.Agent({'id': 't1', 'port': 0, 'name': None}, lambda: {'id': 's1', 'unit': 'x'}, d, d, 'dev-a',
                        os.fdopen(r1, 'rb', 0), os.fdopen(w2, 'wb', 0), owner_ok=lambda: False)
            self.assertEqual(a.run(), 1)
        fr = F.Mux(os.fdopen(r2, 'rb', 0), os.fdopen(w1, 'wb', 0)).recv()
        self.assertEqual(fr[0], F.BYE)
        self.assertIn(b'"permission"', fr[2])


@unittest.skipUnless(sys.platform.startswith('linux'), 'needs Linux')
class TakenAddress(unittest.TestCase):
    """M1: a port somebody else holds on the device's address is refused with the holder, never moved"""
    def test_refused_and_names_the_holder(self):
        d = _tmpdir()
        addr = F.device_address(d, 'dev-a')
        squat = socket.socket()
        squat.bind((addr, 0))
        squat.listen(1)
        port = squat.getsockname()[1]
        self.addCleanup(squat.close)
        self.assertEqual(F.listener_holder(addr, port), os.getuid())
        r1, w1 = os.pipe()
        a = F.Agent({'id': 't1', 'port': port, 'name': None}, lambda: None, d, d, 'dev-a', os.fdopen(r1, 'rb', 0), open(os.devnull, 'wb'))
        bad = a.bind()
        os.close(w1)
        self.assertEqual(bad[0], 'taken')
        self.assertIn('uid %d' % os.getuid(), bad[1])
        self.assertIsNone(a.listener)

    def test_no_listener_no_holder(self):
        self.assertIsNone(F.listener_holder('127.150.9.9', 1))


class Limits(unittest.TestCase):
    """M2"""
    def test_queued_bytes_are_capped_over_the_whole_forward(self):
        b = F.Budget(cap=100)
        self.assertTrue(b.add(60))
        self.assertFalse(b.add(60))      # a second connection pushes the forward over its cap
        self.assertTrue(b.add(-60))

    def test_opens_per_second(self):
        b = F.Budget(rate=1, burst=3)
        self.assertEqual([b.may_open() for _ in range(5)], [True, True, True, False, False])

    @unittest.skipUnless(sys.platform.startswith('linux') and own_cgroup(), 'needs Linux with cgroup v2')
    def test_open_connections_are_capped_and_counted(self):
        cg = own_cgroup()
        with mock.patch.object(F, 'unit_cgroup', lambda unit, uid=None: cg), mock.patch.object(F, 'MAX_OPEN', 3):
            h = Harness({'id': 's1', 'unit': 'mine'})
            held = []
            for _ in range(5):
                try:
                    held.append(socket.create_connection((h.hello[1]['address'], h.port)))
                except ConnectionResetError:
                    pass   # past the cap the forward resets a connection, on a busy box before connect() has returned
            for _ in range(3):
                h.expect(F.OPEN)
            _, ev = h.expect(F.EVENT)
            while ev.get('event') != 'limit':
                _, ev = h.expect(F.EVENT)
            self.assertEqual(ev['why'], 'too-many-open')
            self.assertGreaterEqual(h.agent.stats['limited'], 1)
            for c in held:
                c.close()
            h.session = None
            h.th.join(5)


if __name__ == '__main__':
    unittest.main()
