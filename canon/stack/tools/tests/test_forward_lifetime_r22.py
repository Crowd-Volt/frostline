"""lab 5 r22 (review 10 R2, P1, R3, R5, R6, R8, N5): what must not outlive a forward agent.

The rule logic runs against a recorded nft. `NamespaceLifecycle` runs the supervisor with the real nft in a throwaway
user+network namespace (skipped where `unshare -rn` or nft is missing): an agent killed with SIGKILL, a process bound on
the device's port and on the freed listener port, and a new forward afterwards."""
import json
import os
import shutil
import subprocess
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
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, '..')
sys.path.insert(0, TOOLS)
import frostline_forward as F           # noqa: E402
import frostline_forward_lease as FL    # noqa: E402

ME, START = os.getpid(), F._pid_start(os.getpid())


class Recorded(FL.Firewall):
    """the table as a list of (chain, handle, comment); scripts are recorded, not run"""
    def __init__(self, rules=(), alive=None):
        self.dir = _tmpdir()
        super().__init__(nft='/nonexistent/nft', lock=os.path.join(self.dir, 'lock'), alive=alive or FL.tag_alive)
        self.table, self.scripts = list(rules), []

    def ensure(self):
        pass

    def rules(self):
        return list(self.table)

    def run(self, args, script=None):
        self.scripts.append(script)
        return ''


def tag(uid, addr, port, high, pid=ME, start=START):
    return FL.make_tag(uid, addr, port, high, pid, start)


class Rules(unittest.TestCase):
    def test_one_rule_every_port_one_transaction(self):
        for port in (443, 8081):
            fw = Recorded()
            t = fw.activate(1001, '127.150.7.9', port, 40777, ME, START)
            self.assertEqual(len(fw.scripts), 1)
            self.assertIn('add rule ip %s fwd_nat ip daddr 127.150.7.9 tcp dport %d dnat to 127.150.7.9:40777 comment "%s"'
                          % (FL.TABLE, port, t), fw.scripts[0])
            # review 13 T1b/T2: no per-address set and no per-forward accept rule; the range guard admits the mark
            self.assertNotIn('reserved', fw.scripts[0])
            self.assertNotIn('fwd_guard', fw.scripts[0])

    def test_r3_a_live_rule_is_never_replaced(self):
        live = tag(1001, '127.150.7.9', 443, 40001)
        fw = Recorded([('fwd_guard', 3, live), ('fwd_nat', 4, live)])
        for uid in (1001, 1002):   # the same member again, or another member
            with self.assertRaises(FL.Refused) as e:
                fw.activate(uid, '127.150.7.9', 443, 40777, ME, START)
            self.assertEqual(e.exception.kind, 'exists')
        self.assertEqual(fw.scripts, [])

    def test_r3_cleanup_removes_only_its_own_tag(self):
        mine, other = tag(1001, '127.150.7.9', 443, 40001), tag(1002, '127.150.7.10', 443, 40002)
        fw = Recorded([('fwd_guard', 3, mine), ('fwd_nat', 4, mine), ('fwd_guard', 5, other), ('fwd_nat', 6, other)])
        fw.deactivate(mine)
        self.assertEqual(fw.scripts[-1].splitlines(), ['delete rule ip %s fwd_guard handle 3' % FL.TABLE,
                                                      'delete rule ip %s fwd_nat handle 4' % FL.TABLE])

    def test_r3_no_root_verb_changes_rules(self):
        src = Path(TOOLS, 'frostline_mount.py').read_text()
        for verb in ("'redirect'", "'unredirect'", 'def redirect_low'):
            self.assertNotIn(verb, src)

    def test_r5_cap_per_member_and_per_box(self):
        rows = []
        for i in range(FL.MEMBER_CAP):
            t = tag(1001, '127.150.7.%d' % (i + 1), 443, 41000 + i)
            rows += [('fwd_guard', 2 * i + 10, t), ('fwd_nat', 2 * i + 11, t)]
        fw = Recorded(rows)
        with self.assertRaises(FL.Refused) as e:
            fw.activate(1001, '127.150.8.1', 443, 42000, ME, START)
        self.assertEqual(e.exception.kind, 'forward-limit')
        fw.activate(1002, '127.150.8.1', 443, 42000, ME, START)     # another member is not affected
        rows = []
        for i in range(FL.BOX_CAP):
            t = tag(2000 + i, '127.151.%d.1' % i, 443, 43000 + i)
            rows.append(('fwd_guard', i + 100, t))
        with self.assertRaises(FL.Refused) as e:
            Recorded(rows).activate(1003, '127.150.8.2', 443, 42001, ME, START)
        self.assertEqual(e.exception.kind, 'forward-limit')

    def test_rules_of_a_dead_supervisor_are_swept(self):
        dead = tag(1001, '127.150.7.9', 443, 40001, pid=ME, start='not-a-start-time')
        fw = Recorded([('fwd_guard', 3, dead), ('fwd_nat', 4, dead)])
        fw.activate(1002, '127.150.7.9', 443, 40777, ME, START)    # the dead one does not block, and goes
        self.assertTrue(fw.scripts[-1].startswith('delete rule ip %s fwd_guard handle 3\ndelete rule ip %s fwd_nat handle 4\n'
                                                  % (FL.TABLE, FL.TABLE)))

    def test_r6_a_listing_error_is_not_an_empty_table(self):
        class Broken(FL.Firewall):
            def run(self, args, script=None):
                if args[:1] == ['-j']:
                    return json.dumps({'nftables': [{'table': {'family': 'ip', 'name': FL.TABLE}}]})
                raise FL.Refused('forward-firewall', 'nft: Operation not permitted')
        fw = Broken(lock=os.path.join(_tmpdir(), 'lock'))
        with self.assertRaises(FL.Refused):
            fw.activate(1001, '127.150.7.9', 443, 40777, ME, START)
        with self.assertRaises(FL.Refused):
            fw.deactivate(tag(1001, '127.150.7.9', 443, 40777))

    def test_only_device_addresses(self):
        for addr in ('127.0.0.1', '0.0.0.0', '192.0.2.4', '127.200.1.1'):
            with self.assertRaises(FL.Refused):
                Recorded().activate(1001, addr, 443, 40777, ME, START)


class Ended(unittest.TestCase):
    """c / N5: status says the forward ended and why"""
    def test_mark_ended_and_listing(self):
        d = _tmpdir()
        self.addCleanup(shutil.rmtree, d)
        rec = {'id': 'f1', 'reach': '127.150.7.9:443', 'name': None, 'pid': 2 ** 22 + 7, 'pid_start': 'x'}
        Path(d, 'f1.json').write_text(json.dumps(rec))
        self.assertIsNone(F.mark_ended(d, 'f1', FL.ended_why(-9)))
        stopped = []
        self.assertEqual(F.listing(d, stopped=stopped), [])
        self.assertEqual(stopped[0]['why'], 'the forward agent was killed (SIGKILL)')
        self.assertEqual(stopped[0]['reach'], '127.150.7.9:443')
        self.assertFalse(Path(d, 'f1.json').exists())

    def test_mark_ended_refused_while_the_agent_lives(self):
        d = _tmpdir()
        self.addCleanup(shutil.rmtree, d)
        Path(d, 'f1.json').write_text(json.dumps({'id': 'f1', 'reach': 'x', 'pid': ME, 'pid_start': START}))
        self.assertEqual(F.mark_ended(d, 'f1', 'x'), 'alive')
        self.assertEqual(F.mark_ended(d, '../f1', 'x'), 'bad id')


def _namespace_ok():
    if not os.path.exists('/usr/sbin/nft') or shutil.which('unshare') is None:
        return False
    try:
        return subprocess.run(['unshare', '-rn', '/usr/sbin/nft', 'list', 'ruleset'], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(_namespace_ok(), 'needs unshare -rn and /usr/sbin/nft')
class NamespaceLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = _tmpdir()
        p = subprocess.run(['unshare', '-rn', sys.executable, '-I', os.path.join(HERE, 'fwd_lifetime_ns.py'), os.path.abspath(TOOLS), scratch],
                           capture_output=True, text=True, timeout=120)
        shutil.rmtree(scratch, ignore_errors=True)
        cls.out = json.loads(p.stdout.strip().splitlines()[-1]) if p.returncode == 0 and p.stdout.strip() else {'error': p.stderr[-2000:]}

    def check(self, r, presquat):
        self.assertEqual(r['live_dial_port'], 'AGENT')
        self.assertEqual(r['live_squat_high'], 'FAILS (Address already in use)')          # (a) held, not bindable
        self.assertEqual(r['live_second_rule'], 'refused exists')                          # R3
        self.assertEqual(r['supervise_rc'], -9)
        self.assertEqual(r['rules_left'], [])                                              # (b) gone with the agent
        self.assertLess(r['rules_gone_after_s'], 2)
        self.assertEqual(r['note'][0], 'the forward agent was killed (SIGKILL)')           # (c) why
        self.assertEqual(r['dead_squat_high'], 'BOUND')                                    # somebody takes the freed port...
        self.assertEqual(r['dead_dial_port'], 'FAILS (Connection refused)')                # ...the device fails cleanly
        self.assertEqual(r['dead_dial_high'], 'FAILS (Connection refused)')
        self.assertEqual(r['dead_squatter_high_got'], 'nothing')
        self.assertEqual(r['recovered_dial_port'], 'AGENT')                                # a new forward works
        self.assertEqual(r['recovered_squatter_high_got'], 'nothing')
        if presquat:                                                                       # P1: bound on the device's own port
            for k in ('live_presquatter_got', 'dead_presquatter_got', 'recovered_presquatter_got'):
                self.assertEqual(r[k], 'nothing', k)

    def test_high_port_p1(self):
        self.assertNotIn('error', self.out, self.out.get('error'))
        self.check(self.out['high_port'], True)

    def test_low_port_r2(self):
        self.assertNotIn('error', self.out, self.out.get('error'))
        self.check(self.out['low_port'], False)

    def test_r5_and_sweep_with_real_nft(self):
        self.assertEqual(self.out['member_a_caps'], ['ok'] * FL.MEMBER_CAP + ['forward-limit'])
        self.assertEqual(self.out['member_b_same_addr_port'], 'refused exists')
        self.assertEqual(self.out['member_b_own'], 'ok')
        self.assertTrue(self.out['stale_rule_swept'])


if __name__ == '__main__':
    unittest.main()
