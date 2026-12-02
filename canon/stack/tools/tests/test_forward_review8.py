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
import frostline_forward as F  # noqa: E402
import fwd_lease_fake  # noqa: E402

fwd_lease_fake.install(F)
from test_forward_r16 import Harness, own_cgroup  # noqa: E402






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
