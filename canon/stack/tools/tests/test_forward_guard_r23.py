"""lab 5 r23/r24 (review 13 T1/T2/I1-I6; review 15 N1-N5): the whole-range guard, the supervisor's signal handling and
the opening fixes.

The rule logic runs against a recorded nft. `NamespaceGuard` runs the supervisor with the real nft in a throwaway
user+network namespace (skipped where `unshare -rn` or nft is missing): a supervisor killed by SIGKILL, SIGUSR1 and
SIGTSTP, an nftables reload mid-forward, a snooper on a device address before any forward exists, a raw ICMP socket
(N2), the guard re-armed after an idle flush (N1) and the why a stop signal records (N5).
This file errors on the pre-review-13 head d864087c and passes after (no SOCKET_MARK, guard_up, range guard there)."""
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
from argparse import Namespace
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, '..')
KIT = os.path.join(HERE, '..', '..', 'kit')
sys.path.insert(0, TOOLS)
import frostline_forward as F           # noqa: E402
import frostline_forward_lease as FL    # noqa: E402
import frostline_users as USERS         # noqa: E402
from owner_store_fake import owner_store  # noqa: E402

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

    def test_the_docstring_no_longer_says_only_root_can_kill_it(self):
        doc = FL.__doc__ or ''
        self.assertNotIn('nobody else can bind', doc)
        self.assertIn('not root-only to stop', doc)
        self.assertIn('USR1', doc)


class Spec(unittest.TestCase):
    def test_i2_a_trailing_newline_is_not_an_id_or_a_name(self):
        self.assertIsNone(F.check_spec({'id': 'abc', 'port': 443}))
        self.assertEqual(F.check_spec({'id': 'abc\n', 'port': 443})[0], 'usage')
        self.assertEqual(F.check_spec({'id': 'abc', 'port': 443, 'name': 'api.test\n'})[0], 'usage')
        self.assertIsNone(F.check_spec({'id': 'abc', 'port': 443, 'name': 'api.test'}))


class Request(unittest.TestCase):
    """the root-side ownership check (no test called request() before review 13)"""
    SVC = Namespace(pw_uid=999, pw_name='frostline', pw_dir='/var/lib/frostline')

    def setUp(self):
        self.enter = mock.patch.multiple(
            FL.USERS, in_group=mock.DEFAULT, default_device=mock.DEFAULT, own_devices=mock.DEFAULT, tool_device=mock.DEFAULT)
        self.m = self.enter.start()
        self.addCleanup(self.enter.stop)
        self.admins: set[str] = set()   # every caller is a plain member unless a test names it an admin
        self.m['in_group'].side_effect = lambda user, group: group == FL.USERS.USERS_GROUP or user in self.admins
        p = mock.patch.object(FL.pwd, 'getpwuid', lambda uid: Namespace(pw_name='m%d' % uid, pw_uid=uid, pw_dir='/home/m'))
        p.start()
        self.addCleanup(p.stop)

    def args(self, *extra):
        return ['--id', 'f1', '--port', '8081', *extra]

    def test_team_box_refuses_the_service_uid(self):
        with self.assertRaises(FL.Refused) as e:
            FL.request(999, self.args('--device', 'm1'), self.SVC, True)
        self.assertEqual(e.exception.kind, 'permission')

    def test_team_box_refuses_a_caller_outside_frostline_users(self):
        self.m['in_group'].side_effect = lambda user, group: False
        with self.assertRaises(FL.Refused) as e:
            FL.request(1002, self.args('--device', 'm2'), self.SVC, True)
        self.assertEqual(e.exception.kind, 'permission')

    def test_team_box_allows_only_the_callers_own_device(self):
        self.m['own_devices'].return_value = ['m2']
        self.m['default_device'].return_value = 'm2'
        with self.assertRaises(FL.Refused) as e:
            FL.request(1002, self.args('--device', 'm1'), self.SVC, True)     # another member's device
        self.assertEqual(e.exception.kind, 'permission')
        caller, a = FL.request(1002, self.args(), self.SVC, True)             # the default device is the caller's
        self.assertEqual((caller, a.device), ('m1002', 'm2'))

    def test_team_box_allows_the_tool_device(self):
        self.m['own_devices'].return_value = []
        self.m['tool_device'].return_value = 'toolx'
        caller, a = FL.request(1002, self.args('--device', 'toolx'), self.SVC, True)
        self.assertEqual((caller, a.device), ('m1002', 'toolx'))

    def test_session_devices_require_a_recorded_matching_owner(self) -> None:
        self.m['own_devices'].return_value = []
        device = 'a-session1'
        with tempfile.TemporaryDirectory() as state, mock.patch.object(FL.USERS, 'read_owner') as owner:
            for identity in (None, 'm1001'):
                with self.subTest(identity=identity):
                    owner.return_value = identity
                    with self.assertRaises(FL.Refused) as denied:
                        FL.request(1002, self.args('--device', device), self.SVC, True, state=Path(state))
                    self.assertEqual(denied.exception.kind, 'permission')
            owner.return_value = 'm1002'
            caller, args = FL.request(1002, self.args('--device', device), self.SVC, True, state=Path(state))
            self.assertEqual((caller, args.device), ('m1002', device))
            owner.assert_called_with(Path(state) / 'frostline-agent' / 'devices' / device)

    def team_request(self, device: str, owners: dict[str, str] | None = None, uid: int = 995) -> tuple[str, str]:
        """request() as member m<uid> on a team box whose device records are OWNERS ({device: account})"""
        self.m['own_devices'].return_value = [f'm{uid}']
        self.m['tool_device'].return_value = f'flb-u{uid}'
        with tempfile.TemporaryDirectory() as state, owner_store() as store:
            for name, owner in (owners or {}).items():
                devdir = Path(state) / 'frostline-agent' / 'devices' / name
                devdir.mkdir(parents=True)
                store.claim(devdir, owner)
            caller, args = FL.request(uid, self.args('--device', device), self.SVC, True, state=Path(state))
        return caller, args.device

    def assert_forward_refused(self, device: str, owners: dict[str, str] | None = None,
                               kind: str = 'permission') -> None:
        with self.subTest(device=device):
            with self.assertRaises(FL.Refused) as denied:
                self.team_request(device, owners)
            self.assertEqual(denied.exception.kind, kind, device)

    def test_member_namespace_device_is_the_members(self) -> None:
        for owners in (None, {'u995-rnprobe': 'm995'}):
            self.assertEqual(self.team_request('u995-rnprobe', owners), ('m995', 'u995-rnprobe'))

    def test_another_members_namespace_device_is_refused(self) -> None:
        for name in ('u996-x', 'u996-rnprobe', 'u9950-rnprobe', 'u99-rnprobe'):
            self.assert_forward_refused(name)
            self.assert_forward_refused(name, {name: 'm996'})

    def test_namespace_device_recorded_to_someone_else_is_refused(self) -> None:
        self.assert_forward_refused('u995-rnprobe', {'u995-rnprobe': 'm996'})

    def test_member_default_and_tool_devices_recorded_to_someone_else_are_refused(self) -> None:
        for name in ('m995', 'flb-u995'):
            self.assert_forward_refused(name, {name: 'm996'})

    def test_member_prefix_tricks_are_refused(self) -> None:
        # a bare or doubled prefix names no device of anyone's
        for name in ('u995-', 'u995--x', 'U995-x', 'u0995-x', 'xu995-x'):
            self.assert_forward_refused(name)
        # not device names at all: refused before any owner record path is built from them
        for name in ('u995-../', 'u995-../u996-x', 'u995-a/../../x', '../u995-x', 'u995-a.b', 'u995-a\n',
                     'u995-' + 'x' * 12):
            with mock.patch.object(FL.USERS, 'read_owner') as owner:
                self.assert_forward_refused(name, kind='usage')
                owner.assert_not_called()

    def test_the_namespace_helper_holds_on_its_own(self) -> None:
        # the whole name must be a device name: a 16-character limit that the part after the prefix alone would pass
        self.assertTrue(FL.USERS.in_member_space(995, 'u995-' + 'x' * 11))
        self.assertFalse(FL.USERS.in_member_space(995, 'u995-' + 'x' * 12))
        self.assertFalse(FL.USERS.in_member_space(996, 'u995-x'))

    def alias_request(self, alias: str, owners: dict[str, str] | None, uid: int = 995) -> tuple[str, str]:
        """team_request() with the box's real uid lookup: member m<uid> is uid <uid>, m996 is 996"""
        uids = {'m995': 995, 'm996': 996}
        with mock.patch.object(FL.USERS, 'user_uid', lambda user: uids.get(user)):
            return self.team_request(alias, owners, uid)

    def test_member_alias_resolves_to_the_members_own_device(self) -> None:
        # `frostline forward --device lap1`: the box keeps the member's lap1 as u<uid>-lap1
        self.assertEqual(self.alias_request('lap1', {'u995-lap1': 'm995'}), ('m995', 'u995-lap1'))
        self.assertEqual(self.alias_request('lap1', {'u996-lap1': 'm996'}, uid=996), ('m996', 'u996-lap1'))

    def test_member_alias_never_reaches_another_members_device(self) -> None:
        owners = {'u995-lap1': 'm995'}   # only m995 has a lap1
        self.assertEqual(self.alias_request('lap1', owners), ('m995', 'u995-lap1'))
        self.assertEqual(self.alias_request('lap1', owners, uid=996), ('m996', 'u996-lap1'))   # m996's own lap1, never m995's
        self.assert_forward_refused_as('u995-lap1', owners, uid=996)   # nor by its raw namespaced name
        # a plain name another account owns stays theirs: the alias is not tried when the name itself has an owner
        self.assert_forward_refused_as('lap1', {'lap1': 'm996', 'u995-lap1': 'm995'}, uid=995)

    def test_alias_of_a_device_not_started_yet_is_the_members_own_namespace(self) -> None:
        # `rn up --device NEW` arms its forwards before `up` makes the device: the alias must reach u<uid>-NEW and nothing else
        self.assertEqual(self.alias_request('lap1', {}), ('m995', 'u995-lap1'))
        self.assertEqual(self.alias_request('lap9', {'u995-lap1': 'm995'}), ('m995', 'u995-lap9'))
        self.assertEqual(self.alias_request('lap1', {}, uid=996), ('m996', 'u996-lap1'))   # the same word is another member's device

    def test_alias_recorded_to_someone_else_is_refused(self) -> None:
        self.assert_forward_refused_as('lap1', {'u995-lap1': 'm996'}, uid=995)

    def test_alias_of_a_name_another_account_owns_stays_theirs(self) -> None:
        self.assert_forward_refused_as('lap1', {'lap1': 'm996'}, uid=995)

    def test_a_failing_owner_store_never_lets_an_alias_through(self) -> None:
        self.m['own_devices'].return_value = []
        with tempfile.TemporaryDirectory() as state, owner_store() as store:
            store.fail = True
            with mock.patch.object(FL.USERS, 'user_uid', lambda user: 995), \
                    self.assertRaises((FL.Refused, USERS.OwnerStoreError)):
                FL.request(995, self.args('--device', 'lap1'), self.SVC, True, state=Path(state))

    def assert_forward_refused_as(self, device: str, owners: dict[str, str], uid: int) -> None:
        with self.subTest(device=device, uid=uid):
            with self.assertRaises(FL.Refused) as denied:
                self.alias_request(device, owners, uid)
            self.assertEqual(denied.exception.kind, 'permission')

    def test_unowned_plain_name_is_refused_for_a_member(self) -> None:
        self.assert_forward_refused('rnprobe')
        self.assert_forward_refused('proof-0a1b2c')

    def test_owner_record_decides_any_device_name(self) -> None:
        self.assertEqual(self.team_request('rnprobe', {'rnprobe': 'm995'}), ('m995', 'rnprobe'))
        for name in ('rnprobe', 'a-session1', 'proof-0a1b2c', 'm996'):
            self.assert_forward_refused(name, {name: 'm996'})

    def test_a_failing_owner_store_never_reads_as_unowned(self) -> None:
        self.m['own_devices'].return_value = []
        with tempfile.TemporaryDirectory() as state, owner_store() as store:
            store.fail = True
            with self.assertRaises((FL.Refused, USERS.OwnerStoreError)):
                FL.request(995, self.args('--device', 'a-session1'), self.SVC, True, state=Path(state))

    def test_admin_may_forward_on_any_valid_device(self) -> None:
        self.admins.add('m995')
        self.assertEqual(self.team_request('proof-0a1b2c3d'), ('m995', 'proof-0a1b2c3d'))
        self.assert_forward_refused('proof-../x', kind='usage')
        self.assert_forward_refused('bgcache', kind='usage')

    def test_admin_still_needs_a_member_account(self) -> None:
        self.admins.add('m995')
        self.m['in_group'].side_effect = lambda user, group: group == FL.USERS.ADMIN_GROUP
        self.assert_forward_refused('proof-0a1b2c3d')

    def test_reserved_and_invalid_device_names(self):
        for name in ('default', 'bgcache', 'bad name', 'x' * 17):
            with self.assertRaises(FL.Refused) as e:
                FL.request(1002, self.args('--device', name), self.SVC, False)
            self.assertEqual(e.exception.kind, 'usage', name)

    def test_single_user_box_still_allows_the_service_uid(self):
        caller, a = FL.request(999, self.args(), self.SVC, False)
        self.assertEqual(caller, 'm999')
        self.assertIsNone(a.device)


class InstallText(unittest.TestCase):
    """I1 and the boot unit: the text install.sh writes (no box needed)"""
    def setUp(self):
        self.sh = Path(KIT, 'install.sh').read_text()

    def test_i1_service_user_line_only_on_single_user_boxes(self):
        i = self.sh.index('if [ "$TEAM" != 1 ]; then')
        body = self.sh[i:self.sh.index('\n  fi\n', i)]
        self.assertIn('$SVC_USER ALL=(root) NOPASSWD: $forward_rule', body)
        self.assertNotIn('$SVC_USER ALL=(root) NOPASSWD: $forward_rule', self.sh[:i])

    def test_team_members_still_get_forward_run(self):
        self.assertIn('%frostline-users ALL=(root) NOPASSWD: $forward_rule', self.sh)

    def test_the_boot_guard_unit(self):
        self.assertIn('frostline-forward-guard.service', self.sh)
        self.assertIn('forward-guard', self.sh)
        self.assertIn('ConditionPathExists=/usr/sbin/nft', self.sh)
        self.assertIn('systemctl enable --now frostline-forward-guard.service', self.sh)

    def test_the_guard_unit_is_ordered_with_nftables_and_follows_it(self):
        i = self.sh.index('GUARD_UNIT="[Unit]')
        unit = self.sh[i:i + 2000]
        self.assertIn('Wants=nftables.service', unit)       # N1: at boot
        self.assertIn('After=nftables.service', unit)
        self.assertIn('PartOf=nftables.service', unit)       # N1: follows an nftables restart/stop

    def test_the_guard_timer_re_arms_an_idle_box(self):
        self.assertIn('frostline-forward-guard.timer', self.sh)                  # N1: a manual flush is not visible to
        self.assertIn('frostline-forward-guard-refresh.service', self.sh)        # systemd, so the timer re-asserts
        self.assertIn('Unit=frostline-forward-guard-refresh.service', self.sh)   # ...by running the refresh service (an
        self.assertIn('OnUnitActiveSec=15s', self.sh)                            # active RemainAfterExit oneshot would
        self.assertIn('AccuracySec=1s', self.sh)                                 # not re-run); review 16: 15 s, 1 s accuracy
        self.assertIn('systemctl enable --now frostline-forward-guard.service', self.sh)
        self.assertIn('frostline-forward-guard-monitor.service', self.sh)        # review 16: the event-driven half
        self.assertIn('systemctl start frostline-forward-guard-refresh.service', self.sh)   # run once, not at the next elapse
        for var in ('GUARD_UNIT', 'GUARD_MONITOR', 'GUARD_REFRESH'):
            i = self.sh.index(var + '="[Unit]')
            self.assertIn('ConditionPathExists=$PREFIX/stack/tools/frostline_mount.py', self.sh[i:i + 900])   # review 16

    def test_the_monitor_unit_watches_the_ruleset(self):
        self.assertIn('guard-monitor', self.sh)                                  # review 16: the nft netlink watcher
        i = self.sh.index('GUARD_MONITOR="[Unit]')
        self.assertIn('ExecStart=/usr/bin/python3 -I -B $PREFIX/stack/tools/frostline_mount.py guard-monitor', self.sh[i:i + 900])
        self.assertIn('Restart=always', self.sh[i:i + 900])
        self.assertIn('NoNewPrivileges=true', self.sh[i:i + 900])              # review 17: no extra privilege ever

    def test_uninstall_removes_the_units_and_the_table(self):
        self.assertIn('--uninstall', self.sh)
        i = self.sh.index('if [ "$MODE" = uninstall ]')
        block = self.sh[i:i + 2400]
        self.assertIn('frostline_guard_uninstall.py', block)                   # review 19: installer-only entry point
        self.assertNotIn('forward-guard --uninstall-units', block)              # review 19: the helper no longer carries it
        self.assertIn('exit 1', block)
        # review 18: the installer clears the sudo identity so the helper knows this is the installer's own call,
        # and its failure text says the steps stop at the first failure instead of claiming nothing was removed
        self.assertIn('-u SUDO_UID', block)
        self.assertIn('stop at the first failure', block)

    def test_mount_has_the_verb(self):
        mount = Path(TOOLS, 'frostline_mount.py').read_text()
        self.assertIn("argv == ['forward-guard']", mount)
        self.assertIn('from frostline_forward_lease import guard_up', mount)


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


class EndedWhy(unittest.TestCase):
    def test_n5_a_stopped_forward_is_not_recorded_as_a_crash(self):
        self.assertEqual(FL.ended_why(-15, None, True), 'the forward was stopped')          # N5 (review 15)
        self.assertEqual(FL.ended_why(-15), 'the forward agent was killed (SIGTERM)')       # an unhandled death stays one
        self.assertEqual(FL.ended_why(-9, None, False), 'the forward agent was killed (SIGKILL)')
        self.assertEqual(FL.ended_why(-15, 'the box firewall dropped the forward\'s rules (an nftables reload?)', True),
                         "the box firewall dropped the forward's rules (an nftables reload?)")   # `why` wins


def _namespace_ok():
    if not os.path.exists('/usr/sbin/nft') or shutil.which('unshare') is None:
        return False
    try:
        return subprocess.run(['unshare', '-rn', '/usr/sbin/nft', 'list', 'ruleset'], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(_namespace_ok(), 'needs unshare -rn and /usr/sbin/nft')
class NamespaceGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = _tmpdir()
        p = subprocess.run(['unshare', '-rn', sys.executable, '-I', os.path.join(HERE, 'fwd_guard_ns.py'), os.path.abspath(TOOLS), scratch],
                           capture_output=True, text=True, timeout=180)
        shutil.rmtree(scratch, ignore_errors=True)
        cls.out = json.loads(p.stdout.strip().splitlines()[-1]) if p.returncode == 0 and p.stdout.strip() else {'error': p.stderr[-2000:]}

    def setUp(self):
        self.assertNotIn('error', self.out, self.out.get('error'))

    def test_t2_the_guard_is_there_before_any_forward_and_from_boot(self):
        o = self.out
        self.assertEqual(o['guard_up_rc'], 0)
        self.assertEqual(o['guard_up_again_rc'], 0)
        self.assertEqual(o['s0_tables_after'], [FL.TABLE])            # the old frostline_fwd table went (I4) and the
        self.assertEqual(o['s0_guard_count'], 3)                      # r22 layout was replaced: the range guard (T2)
        first, second, third = o['s0_guard_rules']
        self.assertIn(FL.DEV_RANGE, first)
        self.assertIn('socket mark != 0x0000464c', first)
        self.assertIn('comment "%s"' % FL.GUARD, first)
        self.assertIn('meta l4proto != tcp', first)                   # UDP is covered (one tcp-reset rule is not enough)
        self.assertIn('reject with tcp reset', second)
        self.assertIn('meta l4proto != tcp', third)                   # N2: other protocols (raw ICMP) are dropped
        self.assertIn('meta l4proto != udp', third)
        self.assertIn('drop', third)
        self.assertEqual(o['boot_squat_bind'], 'BOUND')               # a snooper bound the device's port before any forward
        self.assertEqual(o['boot_squat_tcp'], 'FAILS (Connection refused)')
        self.assertEqual(o['boot_squat_udp'], 'FAILS (TimeoutError)')
        self.assertEqual(o['boot_squat_got'], 0)
        self.assertEqual(o['boot_udp_got'], 0)
        self.assertEqual(o['boot_marked_tcp'], 'MARKED')              # a listener with the root mark is admitted

    def test_n1_an_idle_flush_is_re_armed_by_the_units_own_command(self):
        o = self.out
        self.assertEqual(o['n1_idle_squat_bind'], 'BOUND')            # after the flush: a squatter gets the device's dial
        self.assertEqual(o['n1_idle_dial_unguarded'], 'N1-UNGUARDED')
        self.assertGreaterEqual(o['n1_idle_got_unguarded'], 1)
        self.assertEqual(o['n1_idle_dial_guarded'], 'FAILS (Connection refused)')   # guard_up() (unit/timer) re-armed it
        self.assertEqual(o['n1_idle_got_guarded'], o['n1_idle_got_unguarded'])

    def test_n2_a_raw_icmp_socket_is_dropped_outright(self):
        o = self.out
        self.assertEqual(o['n2_icmp_unguarded'], 'RECEIVED')          # no guard yet: the raw socket got the echo request
        self.assertEqual(o['n2_icmp_guarded'], 'DROPPED (TimeoutError)')
        self.assertEqual(o['n2_icmp_got'], 0)

    def test_t1b_a_dead_supervisor_fails_closed(self):
        o = self.out
        self.assertEqual(o['s1_live_dial'], 'AGENT')
        self.assertFalse(o['s1_agent_alive'])                         # PDEATHSIG killed the agent
        self.assertEqual(o['s1_rules_left'], 1)                       # the DNAT rule is still in the kernel...
        self.assertEqual(o['s1_squat_high_bind'], 'BOUND')            # ...and the port is free for a snooper
        self.assertEqual(o['s1_dead_dial_port'], 'FAILS (Connection refused)')
        self.assertEqual(o['s1_dead_dial_high'], 'FAILS (Connection refused)')
        self.assertEqual(o['s1_squat_got'], 0)
        self.assertEqual(o['s1_swept'], 0)                            # the next forward still sweeps the dead rule

    def test_t1a_usr1_quit_alrm_and_tstp(self):
        o = self.out
        self.assertEqual(o['s2_wait_status'], 0)
        self.assertLess(o['s2_rules_gone_after_s'], 3)
        self.assertFalse(o['s2_agent_alive'])
        self.assertEqual(o['s2_rules_left'], 0)
        self.assertEqual(o['s2_squat_device_port'], 'FAILS (Connection refused)')
        self.assertEqual(o['s2_squat_got'], 0)
        self.assertLess(o['s3_rules_gone_after_s'], 3)                # SIGTSTP ignored: cleanup still ran
        self.assertEqual(o['s3_rules_left'], 0)

    def test_t2_an_nftables_reload_brings_the_guard_back_and_ends_the_forward(self):
        o = self.out
        self.assertLess(o['s4_ended_after_s'], 5)
        self.assertEqual(o['s4_note'], "the box firewall dropped the forward's rules (an nftables reload?)")
        self.assertEqual(o['s4_guard_back'], 3)
        self.assertEqual(o['s4_rules_left'], 0)
        self.assertEqual(o['s4_squat_device_port'], 'FAILS (Connection refused)')
        self.assertEqual(o['s4_squat_got'], 0)

    def test_a_new_forward_still_works_and_the_guard_stays_single(self):
        o = self.out
        self.assertEqual(o['s5_live_dial'], 'AGENT')
        self.assertEqual(o['s5_guard_count'], 3)
        self.assertLess(o['s5_rules_gone_after_s'], 3)
        self.assertEqual(o['s5_note'], 'the forward agent was killed (SIGKILL)')   # an unhandled death is still a death

    def test_n5_a_stop_signal_records_the_stop_not_a_crash(self):
        o = self.out
        self.assertEqual(o['s6_live_dial'], 'AGENT')
        self.assertLess(o['s6_rules_gone_after_s'], 3)
        self.assertEqual(o['s6_note'], 'the forward was stopped')                   # N5: not 'killed (SIGTERM)'

    def test_r16_the_watcher_re_asserts_the_guard_at_once_after_a_flush(self):
        o = self.out
        self.assertEqual(o['s8_guard_count'], 3)                                    # the monitor (nft netlink events) healed
        self.assertLess(o['s8_guard_back_s'], 1.0)                                  # ...within the second review 16 asks for
        self.assertEqual(o['s8_squat_bind'], 'BOUND')
        self.assertEqual(o['s8_dial'], 'FAILS (Connection refused)')
        self.assertEqual(o['s8_got'], 0)
        self.assertTrue(o['s8_watcher_ended'], 'a set stop must end the watcher and its `nft monitor`')


if __name__ == '__main__':
    unittest.main()
