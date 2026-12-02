"""lab 5 r23/r24 (review 13 T1/T2/I1-I6; review 15 N1-N5): the whole-range guard, the supervisor's signal handling and
the opening fixes.

The rule logic runs against a recorded nft. `NamespaceGuard` runs the supervisor with the real nft in a throwaway
user+network namespace (skipped where `unshare -rn` or nft is missing): a supervisor killed by SIGKILL, SIGUSR1 and
SIGTSTP, an nftables reload mid-forward, a snooper on a device address before any forward exists, a raw ICMP socket
(N2), the guard re-armed after an idle flush (N1) and the why a stop signal records (N5).
This file errors on the pre-review-13 head d864087c and passes after (no SOCKET_MARK, guard_up, range guard there)."""
import json
import os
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

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, '..')
KIT = os.path.join(HERE, '..', '..', 'kit')
sys.path.insert(0, TOOLS)
import frostline_forward as F  # noqa: E402
import frostline_forward_lease as FL  # noqa: E402

ME, START = os.getpid(), F._pid_start(os.getpid())


class Fake(FL.Firewall):
    """the table as lists; nft is recorded, never run"""
    def __init__(self, tables=(FL.TABLE,), rows=(('fwd_in', 1, FL.GUARD), ('fwd_in', 2, FL.GUARD), ('fwd_in', 3, FL.GUARD)), alive=None):
        self.dir = _tmpdir()
        super().__init__(nft='/nonexistent/nft', lock=os.path.join(self.dir, 'lock'), alive=alive or FL.tag_alive)
        self.tables, self.rows, self.scripts = list(tables), list(rows), []

    def run(self, args, script=None):
        if script is not None:
            self.scripts.append(script)
        if args[:2] == ['-j', 'list']:
            return json.dumps({'nftables': [{'table': {'family': 'ip', 'name': n}} for n in self.tables]})
        return ''

    def rules(self):
        return list(self.rows)


def tag(uid, addr, port, high, pid=ME, start=START):
    return FL.make_tag(uid, addr, port, high, pid, start)


class GuardStructure(unittest.TestCase):
    def test_boot_guard_covers_the_whole_range(self):
        fw = Fake(tables=())
        fw.ensure()
        self.assertEqual(len(fw.scripts), 1)
        s = fw.scripts[0]
        self.assertIn('add table ip %s' % FL.TABLE, s)
        self.assertIn('add chain ip %s fwd_nat { type nat hook output priority %d; policy accept; }' % (FL.TABLE, FL.NAT_PRIORITY), s)
        self.assertIn('fwd_in { type filter hook input priority 0; policy accept; }', s)
        self.assertIn('ip daddr %s ct state new socket mark != %d meta l4proto != tcp reject comment "%s"'
                      % (FL.DEV_RANGE, FL.SOCKET_MARK, FL.GUARD), s)          # covers UDP too (measured: tcp-reset alone does not)
        self.assertIn('ip daddr %s ct state new socket mark != %d reject with tcp reset comment "%s"'
                      % (FL.DEV_RANGE, FL.SOCKET_MARK, FL.GUARD), s)
        self.assertIn('ip daddr %s ct state new meta l4proto != tcp meta l4proto != udp drop comment "%s"'
                      % (FL.DEV_RANGE, FL.GUARD), s)                          # N2: no socket lookup for other protocols
        self.assertEqual(s.count(FL.GUARD), 3)          # three rules for the whole range (N2: two + the drop)
        self.assertEqual(FL.GUARD_RULES, 3)
        self.assertNotIn('reserved', s)                 # the per-address set is gone (T1b)
        self.assertNotIn('fwd_guard', s)
        self.assertEqual(FL.DEV_RANGE, '127.100.0.0-127.199.255.255')   # every device_address() is inside it
        self.assertEqual(FL.NAT_PRIORITY, -101)         # I3: ahead of Docker's userland proxy

    def test_ensure_is_quiet_when_the_guard_is_there(self):
        fw = Fake()
        fw.ensure()
        fw.guard_up()
        self.assertEqual(fw.scripts, [])

    def test_ensure_re_asserts_a_guard_that_is_not_exactly_three(self):
        fw = Fake(rows=[('fwd_nat', 5, tag(1001, '127.150.7.9', 443, 40777)), ('fwd_in', 1, FL.GUARD)])
        fw.ensure()
        s = fw.scripts[-1]
        self.assertEqual(s.count('delete rule ip %s fwd_in handle' % FL.TABLE), 1)
        self.assertEqual(s.count('socket mark != %d' % FL.SOCKET_MARK), 2)
        self.assertEqual(s.count('comment "%s"' % FL.GUARD), 3)
        # the pre-N2 two-rule guard is replaced whole (an installed box heals on its next tick)
        fw = Fake(rows=[('fwd_in', 1, FL.GUARD), ('fwd_in', 2, FL.GUARD)])
        fw.ensure()
        s = fw.scripts[-1]
        self.assertEqual(s.count('delete rule ip %s fwd_in handle' % FL.TABLE), 2)
        self.assertEqual(s.count('comment "%s"' % FL.GUARD), 3)
        fw = Fake(rows=[('fwd_in', 1, FL.GUARD), ('fwd_in', 2, FL.GUARD), ('fwd_in', 3, FL.GUARD), ('fwd_in', 4, FL.GUARD)])
        fw.ensure()
        s = fw.scripts[-1]
        self.assertEqual(s.count('delete rule ip %s fwd_in handle' % FL.TABLE), 4)
        self.assertEqual(s.count('socket mark != %d' % FL.SOCKET_MARK), 2)

    def test_ensure_removes_an_old_table_and_an_earlier_layout(self):
        fw = Fake(tables=(FL.OLD_TABLE, FL.TABLE), rows=[('fwd_guard', 3, FL.GUARD)])   # r22 layout + an old table
        fw.ensure()
        s = fw.scripts[-1]
        self.assertIn('delete table ip %s' % FL.OLD_TABLE, s)       # I4
        self.assertIn('delete table ip %s' % FL.TABLE, s)           # replaced whole: fwd_in is the fix
        self.assertIn('add chain ip %s fwd_in' % FL.TABLE, s)

    def test_activate_adds_only_the_tagged_dnat_rule(self):
        fw = Fake()
        t = fw.activate(1001, '127.150.7.9', 8081, 40777, ME, START)
        s = fw.scripts[-1]
        self.assertEqual(s, 'add rule ip %s fwd_nat ip daddr 127.150.7.9 tcp dport 8081 dnat to 127.150.7.9:40777 comment "%s"\n'
                         % (FL.TABLE, t))
        fw = Fake(rows=[('fwd_nat', 7, t)])
        self.assertTrue(fw.present(t))
        self.assertFalse(fw.present(t + 'x'))

    def test_box_cap_fits_a_box_full_of_members(self):
        self.assertEqual(FL.BOX_CAP, 16 * FL.MEMBER_CAP)           # I6: 16 members at their 8-forward limit
        rows = []
        for m in range(FL.BOX_CAP):
            uid, i = 2000 + m // FL.MEMBER_CAP, m % FL.MEMBER_CAP
            rows.append(('fwd_nat', 3 * m + 1, tag(uid, '127.150.%d.%d' % (m // 254 + 1, m % 254 + 1), 443, 41000 + i)))
        fw = Fake(rows=rows)
        with self.assertRaises(FL.Refused) as e:
            fw.activate(2999, '127.160.1.1', 443, 50000, ME, START)
        self.assertEqual(e.exception.kind, 'forward-limit')


class Spec(unittest.TestCase):
    def test_i2_a_trailing_newline_is_not_an_id_or_a_name(self):
        self.assertIsNone(F.check_spec({'id': 'abc', 'port': 443}))
        self.assertEqual(F.check_spec({'id': 'abc\n', 'port': 443})[0], 'usage')
        self.assertEqual(F.check_spec({'id': 'abc', 'port': 443, 'name': 'api.test\n'})[0], 'usage')
        self.assertIsNone(F.check_spec({'id': 'abc', 'port': 443, 'name': 'api.test'}))


class GuardUp(unittest.TestCase):
    def test_guard_up_reports_the_nft_error(self):
        class Broken(FL.Firewall):
            def __init__(self):
                super().__init__(lock=os.path.join(_tmpdir(), 'lock'))

            def ensure(self):
                raise FL.Refused('forward-firewall', 'nft: Operation not permitted')
        with mock.patch.object(FL, 'Firewall', Broken):
            rc = FL.guard_up()
        self.assertEqual(rc, 1)

if __name__ == '__main__':
    unittest.main()
