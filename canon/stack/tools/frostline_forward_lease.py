"""lab 5 r22/r23 (review 10 R2/R3/R5/P1/N5; review 13 T1/T2, I3-I6): the root supervisor of one installed forward.

A member starts it through sudo from their own account (`frostline_mount.py forward-run`), so it knows the real caller's
uid, which the service user does not. It owns everything that must not outlive the forward agent:

- The listening socket. It binds DEVICE_ADDR:0 (a port the kernel picks), sets the box's forward mark on it (SO_MARK
  needs CAP_NET_ADMIN, so only root can), and hands a copy to the agent, which runs as the service user. Nothing is ever
  bound on the port the device dials.
- One nft rule in Frostline's own table, tagged with the caller's uid, the device address, the port, the listener's port
  and the supervisor's pid and start time:
      dnat  : DEVICE_ADDR:PORT -> DEVICE_ADDR:HIGH        (every port, not only below 1024)
  plus the static guard for the whole device range (127.100.0.0-127.199.255.255): input-hook rules reject every new
  connection to a device address whose receiving socket does not carry the mark (one rule for TCP, one for the rest that
  have a socket: a tcp-reset reject alone does not cover UDP, MEASURED) and drop every other protocol outright (review 15
  N2: the kernel's socket lookup only resolves TCP and UDP, so an unmarked raw socket could otherwise be reached). A
  process that binds DEVICE_ADDR:PORT or a freed HIGH therefore never receives a device's connection, live, dead or
  before any forward: the device dials PORT and is NATed to a live marked listener, or refused. The guard is set up at
  boot by the `frostline-forward-guard` unit install.sh installs (ordered after nftables.service and followed by it on
  restart), re-asserted every two minutes by its timer, re-checked on every supervisor tick and re-created by the next
  forward (T2: an nftables reload drops it, and live forwards end visibly). It replaced review 10's per-address
  `reserved` set and per-forward accept rule.

When the agent exits for any reason (including SIGKILL or the OOM killer), the supervisor's wait returns: it deletes its
own rule, then closes the listener, then (as the service user) records why the forward ended and repairs the device's DNS
socket. Rules are only ever added or removed by this file, by exact tag, under one lock: one forward cannot repoint or
remove another's rule (R3); a rule whose supervisor is dead is swept by the next forward. Each member may hold MEMBER_CAP
forwards and the box BOX_CAP (R5/I6).

The supervisor is not root-only to stop (review 13 T1a): a member can signal their own sudo, and loginctl kills their own
session. So it handles every signal sudo relays (TERM, HUP, INT, USR1, USR2, QUIT, ALRM) by stopping the agent and cleaning
up, and ignores TSTP, TTIN and TTOU. When it dies regardless (SIGKILL, the OOM killer, a panic), the guard leaves the
address closed: the stale DNAT rule sends the device to a socket that does not carry the root mark, and it is refused.
Device addresses are forward-only (review 13 I5): nothing else may listen on the range without setting this mark.

Review 16 (lab 5 r24) closes the window a full ruleset replacement opens, and makes the guard observable:
- `frostline-forward-guard-monitor.service` runs `monitor()`: it subscribes to nftables netlink events (`nft monitor`) and
  re-asserts the guard within milliseconds of a delete touching this table (an admin's `nft -f`/flush, a docker, ufw or
  firewalld reload). It also re-asserts at start; `frostline-forward-guard.timer` is the 15 s backstop.
- `guard_check()` is the read-only summary `frostline doctor` reports (table present, exactly the guard rules).
"""

import argparse
import ctypes
import fcntl
import json
import os
import pwd
import re
import signal
import select
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import frostline_forward as FWD
import frostline_sessions as SS
import frostline_users as USERS

NFT = '/usr/sbin/nft'
TABLE = 'frostline_forward'
OLD_TABLE = 'frostline_fwd'      # I4 (review 13): a table an earlier head of this PR left behind
LOCK = '/run/frostline-forward.lock'
MEMBER_CAP = 8
BOX_CAP = 128           # I6 (review 13): 8 members at MEMBER_CAP filled the old cap of 64; 16 members fit with headroom
CHECK_S = 5             # how often the supervisor checks that its rules are still in the kernel (review 10 R8)
GUARD = 'frostline-guard'
DEV_RANGE = '127.100.0.0-127.199.255.255'   # every address device_address() can return (T2)
SOCKET_MARK = 0x464c    # T1b: SO_MARK needs CAP_NET_ADMIN (root); the guard admits only a listener carrying it
GUARD_RULES = 3         # N2 (review 15): the two socket-lookup rules + one drop for every other protocol
NAT_PRIORITY = -101     # I3 (review 13): ahead of Docker's userland proxy, which hooks nat output at -100
ADDR_RE = re.compile(r'127\.(1[0-9]{2})\.(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\.(25[0-4]|2[0-4][0-9]|1[0-9]{2}|[1-9][0-9]?)')


class Refused(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


CG_ROOT = '/sys/fs/cgroup'


def check_cgroup(cgroup: str, uid: int, root: str = CG_ROOT) -> tuple[str, int]:
    """(relative path, level) of a cgroup the caller owns; refused otherwise. Walked from the cgroup root with O_NOFOLLOW."""
    if (not isinstance(cgroup, str) or not cgroup.startswith('/') or len(cgroup) > 1024
            or not re.fullmatch(r'(/[A-Za-z0-9@_.:\\-]{1,255})+', cgroup) or any(p in ('.', '..') for p in cgroup.split('/'))):
        raise Refused('forward-firewall', 'cgroup must be an absolute cgroup path (letters, digits, @ _ . : \\ -)')
    parts = cgroup.strip('/').split('/')
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        for p in parts:
            nfd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = nfd
        st = os.fstat(fd)
    except OSError as e:
        raise Refused('forward-firewall', f'no cgroup {cgroup} ({e.strerror})') from None
    finally:
        os.close(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
        raise Refused('forward-firewall', f'cgroup {cgroup} is not yours')
    return '/'.join(parts), len(parts)


def request(uid, argv, svc, team, *, state: Path | None = None):
    parser = argparse.ArgumentParser(prog='frostline forward agent')
    parser.add_argument('--device')
    parser.add_argument('--id', required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--name')
    parser.add_argument('--localhost', action='store_true')
    args = parser.parse_args(argv)
    bad = FWD.check_spec(vars(args))
    if bad:
        raise Refused(*bad[:2])
    caller = pwd.getpwuid(uid).pw_name
    if team:
        if uid == svc.pw_uid or not USERS.in_group(caller, USERS.USERS_GROUP):
            raise Refused('permission', 'a team forward must be started from your member account')
        args.device = args.device or USERS.default_device(caller)
    if args.device is not None and (not re.fullmatch(USERS.DEVICE_RE, args.device) or args.device.lower() in USERS.RESERVED):
        raise Refused('usage', 'invalid device name for a forward')
    if team:   # only a valid name reaches an owner record's path
        args.device = _member_forward_device(uid, caller, args.device, state)
    return caller, args


def _member_forward_device(uid: int, caller: str, device: str, state: Path | None) -> str:
    """the device a member's forward is for. A member types the name they gave `up` (`lap1`); the box keeps it as
    u<uid>-lap1 (frostline_users.member_device, which every other verb applies). The alias resolves only into THIS caller's
    own namespace: to their device, or to one `up` has not made yet (a client may arm its forwards first; the agent asks for the
    owner record again when the session appears). A name another member owns or reserves is refused as theirs, and so is an
    alias recorded to someone else. An admin, or a name that is already the caller's, is unchanged."""
    devices = state / 'frostline-agent' / 'devices' if state is not None else Path('/nonexistent')
    try:
        mapped = USERS.member_device(caller, device, devices) or device
    except ValueError:   # too long once prefixed: no alias, so the name is judged as it was given
        mapped = device
    if mapped != device:   # an alias: always u<uid>-NAME, the caller's own namespace
        if state is None or USERS.read_owner(devices / mapped) not in (None, caller):
            raise Refused('permission', 'start forwards on a device assigned to your member account')
        device = mapped
    if not _team_may_forward(uid, caller, device, state):
        raise Refused('permission', 'start forwards on a device assigned to your member account')
    return device


def _team_may_forward(uid: int, caller: str, device: str, state: Path | None) -> bool:
    """an admin: any device. A member: the device's owner record decides when there is one; an unowned device must be in
    their own namespace (u<uid>-NAME) or be one of their account's names. An agent session's a-* needs the record.
    The forward agent's own owner check still runs before any rule is added."""
    if USERS.is_admin(caller):
        return True
    owner = USERS.read_owner(state / 'frostline-agent' / 'devices' / device) if state is not None else None
    if owner is not None:
        return owner == caller
    return USERS.in_member_space(uid, device) or device in USERS.own_devices(caller) or device == USERS.tool_device(caller)


# ------------------------------------------------------------------------------------------------------------ firewall
def make_tag(uid, addr, port, high, pid, start):
    return 'fwd:%d:%s:%d:%d:%d:%s' % (uid, addr, port, high, pid, start)


def parse_tag(comment):
    """(uid, addr, port, high, pid, start) of a forward tag, else None"""
    f = (comment or '').split(':')
    if len(f) != 7 or f[0] != 'fwd' or not ADDR_RE.fullmatch(f[2]):
        return None
    try:
        return int(f[1]), f[2], int(f[3]), int(f[4]), int(f[5]), f[6]
    except ValueError:
        return None


def tag_alive(tag):
    return FWD._pid_start(tag[4]) == tag[5]


class Firewall:
    """Frostline's own nft table; only exact tags are added or removed, always under LOCK"""
    def __init__(self, nft=NFT, lock=LOCK, alive=tag_alive):
        self.nft, self.lock, self.alive = nft, lock, alive

    def run(self, args, script=None):
        try:
            p = subprocess.run([self.nft] + args, input=script, capture_output=True, text=True, timeout=10,
                               env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'})
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Refused('forward-firewall', 'nft: %s' % exc) from exc
        if p.returncode:
            msg = (p.stderr or '').strip().splitlines()
            raise Refused('forward-firewall', 'nft: %s' % (msg[0][:200] if msg else 'exit %d' % p.returncode))
        return p.stdout

    def _guard_rules(self):
        """the guard over the whole range: every new connection to a device address is refused unless its receiving
        socket carries the root-only mark (the socket lookup happens in the input hook, after the DNAT). Three rules:
        `reject with tcp reset` alone does NOT cover UDP (measured: an unmarked UDP socket received the datagram),
        because the kernel answers a tcp-reset reject only for TCP and leaves other packets alone, so the generic rule
        goes first (review 13 T1b/T2); and the kernel's socket lookup only resolves TCP and UDP at all, so every other
        protocol is dropped outright (review 15 N2: measured an unmarked raw ICMP socket receiving echo requests)."""
        return ('add rule ip {t} fwd_in ip daddr {r} ct state new socket mark != {m} meta l4proto != tcp reject comment "{g}"\n'
                'add rule ip {t} fwd_in ip daddr {r} ct state new socket mark != {m} reject with tcp reset comment "{g}"\n'
                'add rule ip {t} fwd_in ip daddr {r} ct state new meta l4proto != tcp meta l4proto != udp drop comment "{g}"\n'
                ).format(t=TABLE, g=GUARD, r=DEV_RANGE, m=SOCKET_MARK)

    def ensure(self):
        """the table, its chains and the guard; one transaction, so a table never exists without its guard. The caller
        holds LOCK (activate and guard_up() do). Repairs: an earlier head's layout (no fwd_in chain) is replaced whole,
        a missing or duplicated guard is re-asserted, and an old frostline_fwd table is removed (I4)."""
        tables = [x.get('table') or {} for x in json.loads(self.run(['-j', 'list', 'tables']) or '{}').get('nftables', [])]

        def have(name):
            return any(t.get('name') == name and t.get('family') == 'ip' for t in tables)

        structure = ('add table ip {t}\n'
                     'add chain ip {t} fwd_nat {{ type nat hook output priority {p}; policy accept; }}\n'
                     'add chain ip {t} fwd_in {{ type filter hook input priority 0; policy accept; }}\n'
                     ).format(t=TABLE, p=NAT_PRIORITY) + self._guard_rules()
        script = 'delete table ip %s\n' % OLD_TABLE if have(OLD_TABLE) else ''
        if not have(TABLE):
            script += structure
        else:
            rules = self.rules()
            if 'fwd_in' not in {chain for chain, _h, _x in rules}:   # a head before the range guard: replace the table
                script += 'delete table ip %s\n' % TABLE + structure
            else:
                stale = ['delete rule ip %s fwd_in handle %d\n' % (TABLE, h) for c, h, x in rules if c == 'fwd_in' and x == GUARD]
                if len(stale) != GUARD_RULES:     # guard missing, duplicated, or the pre-N2 two-rule set: ours exactly
                    script += ''.join(stale) + self._guard_rules()
        if script:
            self.run(['-f', '-'], script)

    def _listing(self, args):
        """the nftables array from ONE successful JSON listing. Empty stdout, a non-object document or a missing
        'nftables' array is NOT a listing: it raises, so a blank or malformed read is never read as 'no table'."""
        text = self.run(args)
        try:
            doc = json.loads(text)
        except ValueError as exc:
            raise Refused('forward-firewall', 'nft: unreadable listing (%s)' % exc) from exc
        if not isinstance(doc, dict) or not isinstance(doc.get('nftables'), list):
            raise Refused('forward-firewall', 'nft: unreadable listing (no nftables array)')
        return doc['nftables']

    def rules(self):
        """[(chain, handle, comment)] of the table's rules (the table must exist: an error is never read as 'no rules')"""
        out = []
        for item in self._listing(['-a', '-j', 'list', 'table', 'ip', TABLE]):
            r = item.get('rule')
            if r:
                out.append((r.get('chain'), int(r['handle']), r.get('comment') or ''))
        return out

    def table_names(self):
        """review 18/20: the ip tables that exist, from ONE successful listing. The maintenance verbs decide that our
        table is absent only from this (an empty result is a successful listing), never from an error message's text.
        Raises when the listing itself fails or its output cannot be read, and the caller propagates that as an
        inspection failure."""
        tables = [x.get('table') or {} for x in self._listing(['-j', 'list', 'tables'])]
        return [t.get('name') for t in tables if t.get('family') == 'ip']

    def table_inspectable_or_absent(self):
        """review 18: (rows, present): our table's rules when it exists; ([], False) when a successful listing says it is
        absent; raises when the table exists but cannot be read, or when the listing itself fails. 'No such file or
        directory' from rules() is never taken at face value - only the listing decides."""
        try:
            return self.rules(), True
        except (Refused, OSError) as exc:
            try:
                listed = TABLE in self.table_names()
            except (Refused, OSError):
                listed = True       # cannot even list: unreadable is never 'absent'
            if listed:
                raise
            return [], False

    def _locked(self):
        fd = os.open(self.lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def guard_up(self):
        """ensure() under LOCK: the boot unit and every supervisor tick call this, so the range guard exists before a
        device's first forward and comes back after an nftables reload (review 13 T2)"""
        fd = self._locked()
        try:
            self.ensure()
        finally:
            os.close(fd)

    def activate(self, uid, addr, port, high, pid, start):
        """add this forward's rule, or refuse; returns the tag. Rules of dead supervisors are swept first."""
        if not ADDR_RE.fullmatch(addr) or not 1 <= port <= 65535 or not 1024 <= high <= 65535:
            raise Refused('usage', 'not a forward the supervisor makes')
        tag = make_tag(uid, addr, port, high, pid, start)
        fd = self._locked()
        try:
            self.ensure()
            rules = self.rules()
            stale, live = [], {}
            for chain, handle, comment in rules:
                t = parse_tag(comment)
                if t is None:
                    continue
                if self.alive(t):
                    live[comment] = t
                else:
                    stale.append((chain, handle))
            script = ''.join('delete rule ip %s %s handle %d\n' % (TABLE, c, h) for c, h in stale)
            if any(t[1] == addr and t[2] == port for t in live.values()):
                raise Refused('exists', 'this device already forwards port %d' % port)
            if any(t[1] == addr and t[3] == high for t in live.values()):
                raise Refused('exists', 'that listener already has a rule')
            if sum(1 for t in live.values() if t[0] == uid) >= MEMBER_CAP:
                raise Refused('forward-limit', 'your account has %d forwards running (the limit per member)' % MEMBER_CAP)
            if len(live) >= BOX_CAP:
                raise Refused('forward-limit', 'this box has %d forwards running (the limit per box)' % BOX_CAP)
            script += ('add rule ip {t} fwd_nat ip daddr {a} tcp dport {p} dnat to {a}:{h} comment "{g}"\n'
                       ).format(t=TABLE, a=addr, p=port, h=high, g=tag)
            self.run(['-f', '-'], script)
            return tag
        finally:
            os.close(fd)

    def ipv6_table_present(self) -> bool:
        return any(row.get('table', {}).get('family') == 'ip6' and row['table']['name'] == TABLE
                   for row in self._listing(['-j', 'list', 'tables']))

    def ipv6_localhost_guards(self) -> list[tuple[int, str]]:
        if not self.ipv6_table_present():
            return []
        rows = self._listing(['-a', '-j', 'list', 'table', 'ip6', TABLE])
        return [(int(row['rule']['handle']), row['rule'].get('comment', ''))
                for row in rows if 'rule' in row and row['rule']['chain'] == 'fwd_out']

    @staticmethod
    def stale_localhost_rules(guards: list[tuple[str, int, str]], current: int) -> list[str]:
        # The kernel caps comments at 128 bytes. Track cgroups by inode, without putting their path in a comment.
        owned = [(family, handle, int(match[1])) for family, handle, comment in guards
                 if (match := re.fullmatch(r'fwd-local:(\d+):\d+(?::.*)?', comment))]
        pending = {group for _, _, group in owned} - {current}
        if not pending:
            return []

        def fail(error: OSError) -> None:
            raise error

        for path, _, _ in os.walk('/sys/fs/cgroup', onerror=fail):
            pending.discard(FWD.cgroup_id(path))
            if not pending:
                break
        return [f'delete rule {family} {TABLE} fwd_out handle {handle}\n'
                for family, handle, group in owned if group in pending]

    def attach_localhost(self, tag: str, cgroup: str, cgroup_id: int, addr: str, port: int, high: int) -> str:
        selector = f'socket cgroupv2 level {len(cgroup.split("/"))} "{cgroup}"'
        guard = f'fwd-local:{cgroup_id}:{port}'
        fd = self._locked()
        try:
            rules = self.rules()
            if not any(chain == 'fwd_nat' and comment == tag for chain, _handle, comment in rules):
                raise Refused('forward-firewall', 'the forwarding lease ended before localhost could be attached')
            guard_rows = [(handle, comment) for chain, handle, comment in rules if chain == 'fwd_out']
            v6 = self.ipv6_localhost_guards()
            guards = [('ip', handle, comment) for handle, comment in guard_rows]
            guards.extend(('ip6', handle, comment) for handle, comment in v6)
            script = ''.join(self.stale_localhost_rules(guards, cgroup_id))
            if not guard_rows:
                script += f'add chain ip {TABLE} fwd_out {{ type filter hook output priority 0; policy accept; }}\n'
            if not any(comment == guard for _handle, comment in guard_rows):
                script += (f'add rule ip {TABLE} fwd_out {selector} ip daddr 127.0.0.1 tcp dport {port} '
                           f'reject with tcp reset comment "{guard}"\n')
            script += (f'add rule ip {TABLE} fwd_nat {selector} ip daddr 127.0.0.1 tcp dport {port} '
                       f'dnat to {addr}:{high} comment "{tag}"\n')
            if not v6:
                script += f'add table ip6 {TABLE}\n'
                script += f'add chain ip6 {TABLE} fwd_out {{ type filter hook output priority 0; policy accept; }}\n'
            if not any(comment == guard for _handle, comment in v6):
                script += (f'add rule ip6 {TABLE} fwd_out {selector} ip6 daddr ::1 tcp dport {port} '
                           f'reject with tcp reset comment "{guard}"\n')
            self.run(['-f', '-'], script)
            return guard
        finally:
            os.close(fd)

    def present(self, tag, localhost: str | None = None):
        """True when this forward's rule is in the kernel"""
        fd = self._locked()
        try:
            rules = self.rules()
            if [c for c, _h, comment in rules if comment == tag] != ['fwd_nat'] * (2 if localhost else 1):
                return False
            return not localhost or (
                any(chain == 'fwd_out' and comment == localhost for chain, _h, comment in rules)
                and any(comment == localhost for _h, comment in self.ipv6_localhost_guards())
            )
        except Refused:
            return False
        finally:
            os.close(fd)

    def deactivate(self, tag):
        fd = self._locked()
        try:
            try:
                rules = self.rules()
            except Refused:
                tables = json.loads(self.run(['-j', 'list', 'tables']) or '{}').get('nftables', [])
                if not any(x.get('table', {}).get('name') == TABLE for x in tables):
                    return     # the table is gone (flushed): nothing of ours is left
                raise
            script = ''.join('delete rule ip %s %s handle %d\n' % (TABLE, c, h) for c, h, comment in rules if comment == tag)
            if script:
                self.run(['-f', '-'], script)
        finally:
            os.close(fd)


def guard_up():
    """the boot unit (`frostline_mount.py forward-guard`) and every supervisor tick call this: create or repair the table
    and the one range guard, under LOCK. Returns 0, or 1 with a JSON line on stderr (the unit's exit code)."""
    try:
        Firewall().guard_up()
        return 0
    except (Refused, OSError) as exc:
        print(json.dumps({'ok': False, 'error': getattr(exc, 'kind', 'forward-firewall'), 'message': str(exc)}), file=sys.stderr)
        return 1


def guard_check():
    """review 16 (lab 5 r24): what `frostline doctor` reads. Read-only, never raises for the state it reports:
    {'table': True/False, 'rules': n, 'ok': expected} - the caller adds the unit facts (systemd is not ours to read)."""
    out = {'table': False, 'rules': 0, 'ok': False, 'expected': GUARD_RULES}
    try:
        rows = Firewall().rules()
    except (Refused, OSError) as exc:
        out['error'] = str(exc)[:200]      # no table, no nft, or nft refused
        return out
    out['table'] = True
    out['rules'] = sum(1 for c, _h, x in rows if c == 'fwd_in' and x == GUARD)
    out['ok'] = out['rules'] == GUARD_RULES
    return out


GUARD_UNIT_NAMES = ('frostline-forward-guard.service', 'frostline-forward-guard-refresh.service',
                    'frostline-forward-guard-monitor.service', 'frostline-forward-guard.timer')
GUARD_UNIT_DIR = '/etc/systemd/system'


def guard_uninstall_units(units=None, unit_dir=None, runner=None):
    """review 17/18 (root's decisions): the WHOLE maintenance critical section, one side of the activation lock -
    inspect, stop and remove the guard units, drop the guard table, verify - so no activation can slip between the
    check and the teardown. Every step's failure is a HARD STOP: the sequence goes no further, `ok` is False, the error
    names the unit that is still active (or the artifact still present), and the JSON lists exactly what was removed
    before it stopped. Refuses (and changes nothing) when a forward is live or when the table cannot be inspected - an
    absent table counts only from a successful listing (Firewall.table_inspectable_or_absent), never from error text.
    The final verification fails closed too: a unit state that cannot be read is an error, and the table must be
    confirmed absent by a successful listing, not assumed from a successful delete.
    The monitor is stopped FIRST: while the lock is held it cannot repair, and after it is stopped it cannot restore the
    table between the deletion and the unit removal."""
    import subprocess as _sp
    names = list(units or GUARD_UNIT_NAMES)
    udir = unit_dir or GUARD_UNIT_DIR

    def default_runner(argv):
        p = _sp.run(argv, capture_output=True, text=True, timeout=60)
        return p.returncode, (p.stdout or '').strip()

    run = runner or default_runner
    out = {'ok': False, 'table': False, 'fwd_rules': 0, 'units_removed': [], 'table_removed': False, 'errors': []}

    def call(argv):
        r = run(argv)
        return r if isinstance(r, tuple) else (r, '')

    def stop_it(reason):
        """one step failed: record it, name it, and stop the sequence here"""
        out['error'] = reason
        out['errors'].append(reason)
        return out

    def state_of(name):
        try:
            rc, text = call(['systemctl', 'is-active', name])
            text = (text or '').strip()
            if rc == 0:
                return text or 'active'
            if rc == 3:
                return text or 'inactive'
            return 'unknown (rc=%d%s)' % (rc, (', ' + text) if text else '')
        except OSError:
            return 'unknown'

    fw = Firewall()
    fd = fw._locked()
    try:
        try:
            rows, present = fw.table_inspectable_or_absent()
            present_v6 = fw.ipv6_table_present()
        except (Refused, OSError) as exc:
            return stop_it('the guard table cannot be inspected: %s' % str(exc)[:200])
        out['table'] = present or present_v6
        out['fwd_rules'] = sum(1 for _c, _h, x in rows if x.startswith('fwd:'))
        if out['fwd_rules']:
            return stop_it('table ip %s still carries %d live forward rule(s)' % (TABLE, out['fwd_rules']))
        # 1. stop and disable the units (the monitor first), still under the lock; a failure stops everything
        order = ['frostline-forward-guard-monitor.service'] + [n for n in names if n != 'frostline-forward-guard-monitor.service']
        for name in order:
            rc, _ = call(['systemctl', 'disable', '--now', name])
            if rc != 0:
                return stop_it('%s: disable --now failed (rc=%d); it is still %s - no unit file was removed and the guard '
                               'table was not touched' % (name, rc, state_of(name)))
        # 2. remove the unit files; a failure stops before the table is touched
        for name in names:
            p = os.path.join(udir, name)
            try:
                if os.path.lexists(p):
                    os.unlink(p)
                    out['units_removed'].append(name)
            except OSError as exc:
                return stop_it('%s: the unit file could not be removed (%s); the guard table was not touched' % (name, exc))
        # 3. daemon-reload, checked before anything else is dropped
        rc, _ = call(['systemctl', 'daemon-reload'])
        if rc != 0:
            return stop_it('systemctl daemon-reload failed (rc=%d); the guard table was not touched' % rc)
        # 4. the table (we hold the lock: no activation can have added a rule meanwhile)
        try:
            if present_v6:
                fw.run(['delete', 'table', 'ip6', TABLE])
            if present:
                fw.run(['delete', 'table', 'ip', TABLE])
            out['table_removed'] = present or present_v6
        except (Refused, OSError) as exc:
            return stop_it('the guard table could not be dropped: %s' % str(exc)[:200])
        # 5. verify the final state: no unit file, nothing still active or enabled, and the table confirmed absent.
        # The FULL accepted set (rc, text), MEASURED on systemd 255.4 (Ubuntu 24.04; 255.4-1ubuntu8.18):
        #   is-active:  (3, 'inactive')  - the unit is known and inactive
        #               (4, 'inactive')  - unknown to the manager after the unit file is unlinked and reloaded
        #   is-enabled: (0, 'disabled'), (1, 'disabled')  - the unit file is present but disabled
        #               (4, 'not-found') - the unit file is gone after unlink + reload
        # Every other rc/text pair, a blank or unrecognized output, and any read error is an error - never "gone"
        # (review 21, root's twelfth read: the two rc-4 pairs are accepted exactly as measured; 'disabled' or
        # 'not-found' with any other rc must not pass). The table is only concluded absent from a successful listing,
        # so a read-back failure or a present table is an error too.
        for name in names:
            if os.path.lexists(os.path.join(udir, name)):
                out['errors'].append('the unit file %s is still present' % name)
            try:
                rc, text = call(['systemctl', 'is-active', name])
                text = (text or '').strip()
                if rc == 0:
                    out['errors'].append('%s is still %s' % (name, text or 'active'))
                elif (rc, text) not in ((3, 'inactive'), (4, 'inactive')):
                    out['errors'].append('%s: the active state could not be read (rc=%d%s)'
                                         % (name, rc, (', ' + text) if text else ''))
                rc, text = call(['systemctl', 'is-enabled', name])
                text = (text or '').strip()
                if rc == 0 and text == 'disabled':
                    pass
                elif rc == 1 and text == 'disabled':
                    pass
                elif rc == 4 and text == 'not-found':
                    pass
                elif text == 'disabled' or text == 'not-found':
                    out['errors'].append('%s: the enabled state could not be read (rc=%d%s)'
                                         % (name, rc, (', ' + text) if text else ''))
                else:
                    out['errors'].append('%s is still %s' % (name, text or 'unknown'))
            except OSError as exc:
                out['errors'].append('%s: %s' % (name, exc))
        try:
            _rows, present = fw.table_inspectable_or_absent()
            present_v6 = fw.ipv6_table_present()
        except (Refused, OSError) as exc:
            out['errors'].append('the guard table could not be read back: %s' % str(exc)[:200])
        else:
            if present or present_v6:
                out['errors'].append('the guard table is still present after the drop')
        out['ok'] = not out['errors']
        return out
    finally:
        os.close(fd)


def guard_inspect(remove=False):
    """review 16/17 (root's decision): the maintenance check an uninstall or a rollback reconciliation runs. It takes the
    SAME lock the supervisor's activation takes (tools/frostline_forward_lease.LOCK), so a check-then-remove cannot race
    a new forward: while this holds the lock no activation can add a rule. Reports the guard table and how many live
    `fwd:` rules are in it; with remove=True, deletes the table only when there are none. Never touches a live forward.
    review 18: an absent table is decided by a successful listing (table_inspectable_or_absent), and any other inspection
    failure is reported as an error, never read as 'nothing to remove'."""
    fw = Firewall()
    fd = fw._locked()
    try:
        out = {'table': False, 'fwd_rules': 0, 'removed': False}
        try:
            rows, present = fw.table_inspectable_or_absent()
            present_v6 = fw.ipv6_table_present()
        except (Refused, OSError) as exc:
            out['error'] = str(exc)[:200]
            return out
        out['table'] = present or present_v6
        out['fwd_rules'] = sum(1 for _c, _h, x in rows if x.startswith('fwd:'))
        if remove and out['table'] and out['fwd_rules'] == 0:
            if present_v6:
                fw.run(['delete', 'table', 'ip6', TABLE])
            if present:
                fw.run(['delete', 'table', 'ip', TABLE])
            out['removed'] = True
        return out
    finally:
        os.close(fd)


def monitor(stop=None, fw=None):
    """review 16 (lab 5 r24), the event-driven half of the guard: `frostline-forward-guard-monitor.service` runs this as
    root. `nft monitor` streams netlink events; when a delete touches our table, a chain in it or one of its rules (a
    full `nft flush ruleset` shows as one delete per table), the guard is re-asserted at once - an admin's flush, a
    docker/ufw/firewalld reload, without waiting for the 15 s timer. Also re-asserts at start (an nftables restart heals
    immediately). The watcher restarts itself if nft exits; `stop` (a threading.Event) ends it and `fw` (a Firewall) is
    for the tests, whose namespace has its own lock path."""
    fw = fw or Firewall()

    def heal(line=None):
        t0 = time.time()
        try:
            fw.guard_up()
            if line is not None:
                print('frostline guard monitor: re-asserted after: %s (%.3f s)' % (line.strip()[:160], time.time() - t0), flush=True)
        except (Refused, OSError, ValueError) as exc:
            print('frostline guard monitor: could not re-assert the guard: %s' % exc, file=sys.stderr, flush=True)

    while not (stop is not None and stop.is_set()):
        try:
            p = subprocess.Popen([NFT, 'monitor'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True, bufsize=1, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'})
        except OSError as exc:
            heal()      # no subscription possible: still try to repair, then retry the watcher
            print('frostline guard monitor: nft monitor could not start: %s' % exc, file=sys.stderr, flush=True)
            if stop is not None:
                stop.wait(5)
            else:
                time.sleep(5)
            continue
        if stop is not None:
            # a set stop ends `nft monitor` at once: the loop below is blocked reading its output, and a caller that exits right after
            # setting stop left the subscriber running (check-speed 2026-11-22: 49 orphaned `nft monitor` on dev-box from the tests)
            threading.Thread(target=lambda p=p: (stop.wait(), p.poll() is None and p.terminate()), daemon=True).start()
        try:
            heal()      # review 17: subscribed FIRST, then reconcile, so a delete during startup is an event too
            for line in p.stdout:
                if stop is not None and stop.is_set():
                    break
                if line.startswith('delete') and TABLE in line:
                    heal(line)
        finally:
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        if stop is not None:
            stop.wait(1)
        else:
            time.sleep(1)   # nft exited on its own: watch again



# ---------------------------------------------------------------------------------------------------------- supervisor
def ended_why(rc, why=None, stopped=False):
    if why:
        return why
    if stopped:   # N5 (review 15): the member's own stop (or their session ending), not a death
        return 'the forward was stopped'
    if rc < 0:
        try:
            name = signal.Signals(-rc).name
        except ValueError:
            name = 'signal %d' % -rc
        return 'the forward agent was killed (%s)' % name
    return 'the forward agent exited with status %d' % rc


def _pdeathsig():
    try:   # the agent never outlives its supervisor
        ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0)   # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


def read_state_receipt(state: Path, path: Path) -> str:
    parts = path.relative_to(state).parts
    if not parts or '..' in parts:
        raise ValueError('receipt must stay under the state directory')
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    parent = os.open(state, flags | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'r', encoding='utf-8', errors='replace') as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError('receipt must be a regular file')
            return source.read(1 << 20)
    finally:
        os.close(parent)


def check_localhost_unit(state: Path, device: str | None, caller: str, unit: str, svc_uid: int) -> None:
    """Match the unit to the device launch receipt and a live controller for this boot."""
    if not re.fullmatch(r'ios-linux-app-[A-Za-z0-9_.@\-]+\.service', unit):
        raise Refused('usage', 'localhost requires the device app unit')
    try:
        session = SS.read(device or SS.SOLO) or {}
        run = Path(session['run'])
        if session.get('device') != device or session.get('state') in ('failed', 'ended') or run.parent != state / 'runs':
            raise Refused('permission', 'localhost requires the active run for the selected device')
        if USERS.multi_user() and USERS.read_owner(run) != caller:   # the ownership store (REVIEW-1660 finding 4)
            raise Refused('permission', 'localhost requires a device run owned by this account')
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        pid, sid = session.get('supervisor_pid'), session.get('id')
        if session.get('boot_id') != boot or not isinstance(sid, str) or type(pid) is not int or pid <= 0:
            raise Refused('forward-cgroup-pending', 'the device supervisor is not ready on this boot')
        process = Path(f'/proc/{pid}')
        birth = FWD._pid_start(pid)
        with os.fdopen(os.pidfd_open(pid), 'rb') as supervisor:
            argv = (process / 'cmdline').read_bytes().split(b'\x00')
            if (not birth or process.stat().st_uid != svc_uid or not any(arg.endswith(b'/frostline.py') for arg in argv)
                    or b'_supervise' not in argv or sid.encode() not in argv):
                raise Refused('forward-cgroup-pending', 'the device supervisor is not ready')
            recorded = None
            for line in read_state_receipt(state, run / 'run' / 'launch.stdout').splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get('installed') is True and isinstance(row.get('controller'), str):
                    recorded = row.get('unit')
                    break
            if select.select([supervisor], [], [], 0)[0] or FWD._pid_start(pid) != birth:
                raise Refused('forward-cgroup-pending', 'the device supervisor ended during verification')
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refused('forward-cgroup-pending', 'the device launch receipt is not ready') from exc
    if not isinstance(recorded, str):
        raise Refused('forward-cgroup-pending', 'the device app unit is not ready')
    expected = recorded if recorded.endswith('.service') else recorded + '.service'
    if unit != expected:
        raise Refused('permission', 'localhost requires the selected device app unit')


def supervise(state, svc, caller, args, uid, fw=None, launch=None, note=None):
    """run one forward's agent as the service user and outlive it. `launch(fds_env, pass_fds)` and `note(why)` are
    replaced by tests (a stand-in agent; a recorder)."""
    fw = fw or Firewall()
    addr = FWD.device_address(str(state / 'frostline-agent'), args.device)
    try:
        with open('/proc/self/oom_score_adj', 'w') as f:   # the OOM killer takes the agent, not the rules' owner
            f.write('-900')
    except OSError:
        pass
    me, start = os.getpid(), FWD._pid_start(os.getpid())
    parent, child = socket.socketpair()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_MARK, SOCKET_MARK)   # T1b: only root can set it; the guard admits it
        listener.bind((addr, 0))
        listener.listen(64)
    except OSError as exc:
        listener.close()
        raise Refused('listen', 'could not listen for the device: %s' % exc) from exc
    high = listener.getsockname()[1]
    device = ['--device', args.device] if args.device else []
    cli = Path(__file__).resolve().with_name('frostline.py')
    env = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'HOME': svc.pw_dir, 'USER': svc.pw_name, 'LOGNAME': svc.pw_name,
           'SUDO_USER': caller, 'FROSTLINE_HOME': str(cli.parents[2]), 'FROSTLINE_STATE': str(state),
           'XDG_RUNTIME_DIR': '/run/user/%d' % svc.pw_uid, 'OS_ACTIVITY_MODE': 'disable'}
    as_svc = dict(cwd='/', user=svc.pw_uid, group=svc.pw_gid, extra_groups=os.getgrouplist(svc.pw_name, svc.pw_gid))
    name = ['--name', args.name] if args.name else []
    localhost = bool(getattr(args, 'localhost', False))

    def default_launch(fds_env, pass_fds):
        # THE BOUNDARY (REVIEW-1708 S2): stdin is inherited, never read here. It is the member's remote stream (the laptop's frames,
        # relayed by serve and the forward broker), and the unit the broker runs in does not contain uid 0 (PID 1 and root-owned
        # files are reachable). Only the svc agent below parses those bytes; root must never read, peek at or wait on fd 0.
        return subprocess.Popen([sys.executable, '-B', str(cli), *device, '_forward-agent', '--id', args.id, '--port', str(args.port), *name, *(['--localhost'] if localhost else [])],
                                env=dict(env, **fds_env), pass_fds=pass_fds, start_new_session=True, preexec_fn=_pdeathsig, **as_svc)

    def default_note(text):
        try:   # status says the forward ended and why; the device's DNS socket is put back (review 10 N5)
            subprocess.run([sys.executable, '-B', str(cli), *device, '_forward-ended', '--id', args.id, '--why', text],
                           env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, **as_svc)
        except (OSError, subprocess.TimeoutExpired):
            pass
    agent = (launch or default_launch)({'FROSTLINE_FORWARD_FDS': '%d %d' % (listener.fileno(), child.fileno())},
                                       (listener.fileno(), child.fileno()))
    child.close()
    tag, why, stopped = None, None, False

    def stop_agent(*_):
        nonlocal stopped
        stopped = True     # N5 (review 15): a relayed signal is the member's stop, not a crash
        try:
            agent.terminate()
        except ProcessLookupError:
            pass
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGUSR1, signal.SIGUSR2, signal.SIGQUIT, signal.SIGALRM):
        signal.signal(sig, stop_agent)          # T1a: every signal sudo can relay from the member is a clean shutdown
    for sig in (signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU):
        signal.signal(sig, signal.SIG_IGN)      # T1a: a stopped supervisor cannot clean up or end; refuse to stop
    try:
        parent.settimeout(30)
        try:
            asked = parent.recv(1) == b'R'
        except OSError:
            asked = False
        if asked and agent.poll() is None:
            try:   # only after the agent's own owner check (review 10 R1)
                tag = fw.activate(uid, addr, args.port, high, me, start)
                answer = {}
            except Refused as exc:
                answer = {'kind': exc.kind, 'message': str(exc)}
            try:
                parent.sendall(json.dumps(answer).encode() + b'\n')
            except OSError:
                pass
        local_attached = None
        local_input = parent.makefile('rb') if localhost and tag else None
        if local_input is None:
            parent.close()
        try:
            while local_input is not None and agent.poll() is None and not local_attached:
                ready, _, _ = select.select([parent], [], [], CHECK_S)
                if not ready:
                    try:
                        fw.guard_up()
                    except (Refused, OSError) as exc:
                        print(f'frostline forward: could not re-assert the device guard: {exc}', file=sys.stderr)
                    if not fw.present(tag):
                        why = "the box firewall dropped the forward's rules"
                        stop_agent()
                        break
                    continue
                raw = local_input.readline(256)
                if not raw:
                    break
                unit = raw.decode(errors='replace').strip()
                if not unit.endswith('.service'):
                    unit += '.service'
                try:
                    check_localhost_unit(state, args.device, caller, unit, svc.pw_uid)
                    cgroup = FWD.unit_cgroup(unit, svc.pw_uid)
                    if cgroup is None:
                        raise Refused('forward-cgroup-pending', 'the device cgroup is not ready')
                    rel, _level = check_cgroup(cgroup.removeprefix('/sys/fs/cgroup'), svc.pw_uid)
                    group_id = FWD.cgroup_id(cgroup)
                    if group_id is None:
                        raise Refused('forward-cgroup-pending', 'the device cgroup has exited')
                    if tag is None:
                        raise Refused('forward-firewall', 'the forwarding lease is no longer active')
                    local_attached = fw.attach_localhost(tag, rel, group_id, addr, args.port, high)
                    answer = {}
                except (Refused, OSError) as exc:
                    answer = {'kind': getattr(exc, 'kind', 'forward-firewall'), 'message': str(exc)}
                parent.sendall(json.dumps(answer).encode() + b'\n')
        finally:
            if local_input is not None:
                local_input.close()
                parent.close()
        while True:
            try:
                rc = agent.wait(timeout=CHECK_S)
                break
            except subprocess.TimeoutExpired:
                if tag:
                    try:   # T2: every tick re-asserts the range guard (an nftables reload drops it)
                        fw.guard_up()
                    except (Refused, OSError) as exc:
                        print('frostline forward: could not re-assert the device guard: %s' % exc, file=sys.stderr)
                    if not (fw.present(tag, localhost=local_attached) if local_attached else fw.present(tag)):     # review 10 R8: somebody flushed the rules; the forward ends visibly
                        why = 'the box firewall dropped the forward\'s rules (an nftables reload?)'
                        stop_agent()
        return rc
    finally:
        rc = None
        try:    # T1a: the cleanup runs even when the agent already went away or something here throws
            if agent.poll() is None:
                agent.kill()
                agent.wait()
            rc = agent.returncode
            if tag:
                delay = 0.1
                while True:     # the listener is held until the rules are gone, however long the firewall takes
                    try:
                        fw.deactivate(tag)
                        break
                    except (Refused, OSError, ValueError) as exc:
                        if delay == 0.1:
                            print('frostline forward: holding the listener while the rule cleanup retries: %s' % exc, file=sys.stderr)
                        select.select([], [], [], delay)
                        delay = min(10, delay * 2)
        except Exception as exc:   # noqa: BLE001  (review 13 T1a: cleanup itself must not lose the rule or the why)
            print('frostline forward: cleanup failed: %s' % exc, file=sys.stderr)
            rc = rc if rc is not None else agent.returncode
        finally:
            listener.close()
        if tag and rc is not None and (rc not in (0, 1, 2) or why):
            try:
                (note or default_note)(ended_why(rc, why, stopped))
            except Exception as exc:   # noqa: BLE001  (the forward already ended; recording why is best effort)
                print('frostline forward: could not record why the forward ended: %s' % exc, file=sys.stderr)


def run(state, uid, argv):
    try:
        svc = pwd.getpwnam(Path('/etc/frostline/user').read_text().strip())
        if svc.pw_uid == 0:
            raise Refused('permission', 'the forward agent requires an unprivileged service account')
        if not os.access(NFT, os.X_OK):
            raise Refused('unsupported', 'this box has no nftables (%s): an installed forward needs it' % NFT)
        caller, args = request(uid, argv, svc, USERS.multi_user(), state=state)
        return supervise(state, svc, caller, args, uid)
    except (Refused, OSError, KeyError) as exc:
        kind = getattr(exc, 'kind', 'forward')
        nxt = ('ask the box admin: sudo apt install nftables' if kind == 'unsupported'
               else 'frostline forward ls; ask the box admin to check the installed forward helper')
        print(json.dumps({'ok': False, 'error': kind, 'message': str(exc), 'next': nxt}), file=sys.stderr)
        return 1
