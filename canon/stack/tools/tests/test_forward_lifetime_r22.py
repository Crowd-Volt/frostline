"""lab 5 r22 (review 10 R2, P1, R3, R5, R6, R8, N5): what must not outlive a forward agent.

The rule logic runs against a recorded nft. `NamespaceLifecycle` runs the supervisor with the real nft in a throwaway
user+network namespace (skipped where `unshare -rn` or nft is missing): an agent killed with SIGKILL, a process bound on
the device's port and on the freed listener port, and a new forward afterwards."""
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from unittest import mock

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
from owner_store_fake import owner_store  # noqa: E402
from frostline_users import OwnerStoreError as USERS_ERR  # noqa: E402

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

    def ipv6_localhost_guards(self) -> list[tuple[int, str]]:
        return []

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

    def test_localhost_rule_matches_only_device_cgroup(self) -> None:
        lease = tag(1001, '127.150.7.9', 8081, 40777)
        firewall = Recorded([('fwd_nat', 3, lease)])
        device = 'user.slice/user-999.slice/user@999.service/app.slice/ios-linux-app-' + 'x' * 90 + '.service'
        guard = firewall.attach_localhost(lease, device, 54321, '127.150.7.9', 8081, 40777)
        self.assertEqual(guard, 'fwd-local:54321:8081')
        script = firewall.scripts[-1]
        self.assertIn(f'socket cgroupv2 level 5 "{device}" ip daddr 127.0.0.1 tcp dport 8081 dnat to 127.150.7.9:40777', script)
        self.assertIn(f'socket cgroupv2 level 5 "{device}" ip daddr 127.0.0.1 tcp dport 8081 reject with tcp reset', script)
        self.assertIn('comment "fwd-local:54321:8081"', script)
        self.assertIn(f'socket cgroupv2 level 5 "{device}" ip6 daddr ::1 tcp dport 8081 reject with tcp reset', script)
        self.assertEqual(script.count('ip6 daddr ::1'), 1)

    def test_only_gone_cgroup_guards_are_swept_in_both_families(self) -> None:
        rows = [('ip', 1, 'fwd-local:42:8081'), ('ip6', 2, 'fwd-local:42:8081'),
                ('ip', 3, 'fwd-local:43:8081'), ('ip6', 4, 'fwd-local:44:8081'),
                ('ip6', 5, 'unrelated')]
        with mock.patch.object(FL.os, 'walk', return_value=[('/live', [], [])]), \
                mock.patch.object(F, 'cgroup_id', return_value=43):
            stale = FL.Firewall.stale_localhost_rules(rows, current=44)
        self.assertEqual(stale, [f'delete rule {family} {FL.TABLE} fwd_out handle {handle}\n'
                                 for family, handle in [('ip', 1), ('ip6', 2)]])

    def test_localhost_refuses_other_device_unit_and_account(self) -> None:
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack, subprocess.Popen(
            [sys.executable, '-c', 'import time; print("ready", flush=True); time.sleep(30)',
             '/kit/frostline.py', '_supervise', 'session-d1'], stdout=subprocess.PIPE
        ) as supervisor:
            try:
                assert supervisor.stdout is not None
                self.assertEqual(supervisor.stdout.readline(), b'ready\n')
                state = Path(directory)
                run = state / 'runs' / 'session-d1'
                (run / 'run').mkdir(parents=True)
                (run / 'run' / 'launch.stdout').write_text(
                    '{"unit": "ios-linux-app-forged"}\n'
                    '{"controller": "ctl", "installed": true, "unit": "ios-linux-app-d1"}\n'
                )
                owners = stack.enter_context(owner_store())
                owners.claim(run, 'alice')
                device = state / 'frostline-agent' / 'devices' / 'd1'
                device.mkdir(parents=True)
                boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
                active = {'device': 'd1', 'state': 'ready', 'run': str(run), 'boot_id': boot,
                          'id': 'session-d1', 'supervisor_pid': supervisor.pid}
                receipt = device / 'session.json'
                receipt.write_text(json.dumps(active))
                with contextlib.nullcontext():
                    FL.check_localhost_unit(state, 'd1', 'alice', 'ios-linux-app-d1.service', os.getuid())
                    for other in ('ios-linux-app-d2.service', 'ios-linux-app-forged.service'):
                        with self.assertRaisesRegex(FL.Refused, 'selected device app unit'):
                            FL.check_localhost_unit(state, 'd1', 'alice', other, os.getuid())
                    with self.assertRaisesRegex(FL.Refused, 'owned by this account'):
                        FL.check_localhost_unit(state, 'd1', 'bob', 'ios-linux-app-d1.service', os.getuid())
                    receipt.write_text(json.dumps(dict(active, boot_id='old')))
                    with self.assertRaisesRegex(FL.Refused, 'not ready on this boot'):
                        FL.check_localhost_unit(state, 'd1', 'alice', 'ios-linux-app-d1.service', os.getuid())
                    receipt.write_text(json.dumps(active))
                    (run / 'owner.json').write_text('{"owner": "bob"}')   # a planted file decides nothing
                    FL.check_localhost_unit(state, 'd1', 'alice', 'ios-linux-app-d1.service', os.getuid())
                    with self.assertRaisesRegex(FL.Refused, 'owned by this account'):
                        FL.check_localhost_unit(state, 'd1', 'bob', 'ios-linux-app-d1.service', os.getuid())
                    owners.rows.clear()   # no recorded owner: nobody's run
                    with self.assertRaises(FL.Refused):
                        FL.check_localhost_unit(state, 'd1', 'alice', 'ios-linux-app-d1.service', os.getuid())
                    owners.rows[('run', 'session-d1')] = 'alice'
                    owners.fail = True   # an unreachable store is not "no owner" and not "alice": it is an error
                    with self.assertRaises((FL.Refused, USERS_ERR)):
                        FL.check_localhost_unit(state, 'd1', 'alice', 'ios-linux-app-d1.service', os.getuid())
            finally:
                supervisor.terminate()

    def test_localhost_tick_retries_a_pending_cgroup(self) -> None:
        agent = F.Agent.__new__(F.Agent)
        agent.session = {'unit': 'ios-linux-app-d1', 'cgroup_id': 11}
        agent.hello_sent = False
        control, peer = socket.socketpair()
        with control, peer:
            agent.local_control = control
            peer.sendall(b'{"kind":"forward-cgroup-pending"}\n')
            agent.localhost_tick()
            self.assertIs(agent.local_control, control)
            self.assertFalse(agent.localhost_mapped)
            peer.sendall(b'{}\n')
            agent.localhost_tick()
            self.assertIsNone(agent.local_control)
            self.assertTrue(agent.localhost_mapped)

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

    def test_terminal_forward_remains_visible_to_the_same_session(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(F.time, 'time', return_value=100):
                F.record_ended(directory, '8081', {'name': 'metro.test', 'session': 's1'}, 'client-gone')
            with mock.patch.object(F.time, 'time', return_value=100 + F.ENDED_KEEP_S + 60):
                self.assertEqual(F.failure_indicators(directory, 's1'), ['forward-down: metro.test'])
                self.assertEqual(F.failure_indicators(directory, 's2'), [])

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
