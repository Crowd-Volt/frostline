"""frostline_forward_lease.py: the box's forward guard and the nft rules of a forward lease (lab 5 r22-r25, reviews 10-20). The supervisor
that used to live here (started through sudo by the member) is gone: the namespace service holds the lease (frostline_fwlease.py,
ARBITER.md) and uses this module's Firewall.

  * The listening socket is bound by the service (root) on DEVICE_ADDR:HIGH, an explicit port (it stays bound when disconnected, so
    it can never be moved), with the box's forward mark (SO_MARK needs CAP_NET_ADMIN), and handed to the member's agent.
  * Two nft rules per forward in Frostline's own table, both tagged with the member's uid, the device address, the port, the
    listener's port and the lease holder's pid and start time, added in one transaction and deleted in one:
        dnat  : DEVICE_ADDR:PORT -> DEVICE_ADDR:HIGH        (every port, not only below 1024)
        admit : new TCP connections to exactly DEVICE_ADDR:HIGH whose receiving socket carries the mark
    plus the static guard for the whole device range (127.100.0.0-127.199.255.255), after every admission: every other new connection
    to a device address is refused (TCP reset, UDP reject, the rest dropped). A marked socket a member moves elsewhere (an accepted
    child can be rebound) or keeps after its lease ended gets no new connection. The guard is asserted on every lease and on every tick
    of a live one (T2: an nftables reload drops it, and live forwards end visibly), which also deletes dead holders' rules.
  * Rules are only ever added or removed by this file, by exact tag, under one lock: one forward cannot repoint or remove another's
    rule (R3); a rule whose holder is dead is swept by the next forward. Each member may hold MEMBER_CAP forwards and the box BOX_CAP.
    A rule on an address that another account's rule holds is refused (address ranges never overlap; this is the second line).
  * The namespace service asserts the guard at its start, before it answers anyone, and on every tick, whether or not a lease is live
    (frostline_nsd.guard_forwards), and a team box makes no member's namespace without it; `guard_uninstall_units` and `guard_inspect` are what the installer's
    removal of the old units uses.
"""

import contextlib
import errno
import fcntl
import glob
import hashlib
import itertools
import json
import os
import re
import select
import signal
import socket
import stat
import subprocess

import frostline_forward as FWD

NFT = '/usr/sbin/nft'
TABLE = 'frostline_forward'
OLD_TABLE = 'frostline_fwd'      # I4 (review 13): a table an earlier head of this PR left behind
LOCK = '/run/frostline-forward.lock'
MEMBER_CAP = 8
BOX_CAP = 128           # I6 (review 13): 8 members at MEMBER_CAP filled the old cap of 64; 16 members fit with headroom
CHECK_S = 5             # how often the supervisor checks that its rules are still in the kernel (review 10 R8)
GUARD = 'frostline-lease-guard'
OLD_GUARD = 'frostline-guard'   # the guard that admitted any marked socket: its rules are deleted
DEV_RANGE = '127.100.0.0-127.199.255.255'   # every address device_address() can return (T2)
SOCKET_MARK = 0x464c    # SO_MARK needs CAP_NET_ADMIN (root): a lease's admission also asks for it
GUARD_RULES = 3         # TCP reset, UDP reject, drop every other protocol (review 15 N2)
NAT_PRIORITY = -101     # I3 (review 13): ahead of Docker's userland proxy, which hooks nat output at -100
ADDR_RE = re.compile(r'127\.(1[0-9]{2})\.(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\.(25[0-4]|2[0-4][0-9]|1[0-9]{2}|[1-9][0-9]?)')


class Refused(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


CG_ROOT = '/sys/fs/cgroup'
APP_UNITS = CG_ROOT + '/user.slice/user-*.slice/user@*.service/app.slice/*.service'
DEVICE_UNITS = CG_ROOT + '/user.slice/user-*.slice/user@*.service/app.slice/app-frostline.slice/*.service'   # launch.py DEVICE_SLICE


def plain_cgroup(cgroup: object) -> bool:
    """whether CGROUP is an absolute cgroup path of names as systemd makes them. An account names the folders below its own manager as it likes."""
    return (isinstance(cgroup, str) and len(cgroup) <= 1024 and re.fullmatch(r'(/[A-Za-z0-9@_.:\\-]{1,255}){1,32}', cgroup) is not None
            and not {'.', '..'} & set(cgroup.split('/')))


def nft_cgroup(path: str) -> str:
    """PATH, below the cgroup root, as a rule names it: the only place that writes one into a script. nft takes no number for a cgroup."""
    if not plain_cgroup('/' + path):
        raise Refused('forward-firewall', 'no rule can name this cgroup')
    return f'"{path}"'


def check_cgroup(cgroup: str, uid: int, root: str = CG_ROOT) -> tuple[str, int]:
    """(relative path, level) of a cgroup the caller owns; refused otherwise. Walked from the cgroup root with O_NOFOLLOW."""
    if not plain_cgroup(cgroup):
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
        """the guard over the whole range, after every lease's admission (admit_rule): every other new connection to a
        device address is refused, by protocol: a tcp-reset reject covers only TCP (measured), UDP gets the generic reject,
        and the rest is dropped (review 15 N2: a raw ICMP socket received echo requests). No rule here admits a socket."""
        return ('add rule ip {t} fwd_in ip daddr {r} ct state new meta l4proto tcp reject with tcp reset comment "{g}"\n'
                'add rule ip {t} fwd_in ip daddr {r} ct state new meta l4proto udp reject comment "{g}"\n'
                'add rule ip {t} fwd_in ip daddr {r} ct state new drop comment "{g}"\n'
                ).format(t=TABLE, g=GUARD, r=DEV_RANGE)

    @staticmethod
    def admit_rule(addr: str, high: int, tag: str) -> str:
        """a lease's admission at the head of fwd_in: new TCP connections to its listener's exact pair, on a marked socket;
        tagged as the lease, so it is added and deleted with the DNAT, in the same transaction"""
        return f'insert rule ip {TABLE} fwd_in ip daddr {addr} tcp dport {high} ct state new socket mark {SOCKET_MARK} accept comment "{tag}"\n'

    def _dead_holders(self, rules):   # the rules of a worker killed before it could remove them
        return ''.join('delete rule ip %s %s handle %d\n' % (TABLE, c, h) for c, h, comment in rules
                       if (t := parse_tag(comment)) is not None and not self.alive(t))

    def ensure(self):
        """the table, its chains and the guard; one transaction, so a table never exists without its guard. The caller
        holds LOCK (activate and guard_up() do). Repairs: an earlier layout (no fwd_in chain) is replaced whole, OLD_GUARD
        rules and dead holders' rules go, a missing or duplicated guard is re-asserted, an old frostline_fwd table goes (I4)."""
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
            else:   # OLD_GUARD admitted any marked socket; an old kit's worker may add it back (inert: after our guard)
                script += self._dead_holders(rules) + ''.join(
                    'delete rule ip %s fwd_in handle %d\n' % (TABLE, h) for c, h, x in rules if c == 'fwd_in' and x == OLD_GUARD)
                stale = ['delete rule ip %s fwd_in handle %d\n' % (TABLE, h) for c, h, x in rules if c == 'fwd_in' and x == GUARD]
                if len(stale) != GUARD_RULES:     # guard missing or duplicated: ours exactly, after every admission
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
        except (Refused, OSError):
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
        """ensure() under LOCK: the namespace service at its start and every tick, and every live lease's tick, call this, so
        the range guard exists before any device does and comes back after an nftables reload (review 13 T2)"""
        fd = self._locked()
        try:
            self.ensure()
        finally:
            os.close(fd)

    def activate(self, uid, addr, port, high, pid, start):
        """add this forward's DNAT and admission in one transaction, or refuse; returns the tag (ensure() swept dead holders)"""
        if not ADDR_RE.fullmatch(addr) or not 1 <= port <= 65535 or not 1024 <= high <= 65535:
            raise Refused('usage', 'not a forward the supervisor makes')
        tag = make_tag(uid, addr, port, high, pid, start)
        fd = self._locked()
        try:
            self.ensure()
            live = {comment: t for _c, _h, comment in self.rules() if (t := parse_tag(comment)) is not None and self.alive(t)}
            if any(t[1] == addr and t[0] != uid for t in live.values()):
                raise Refused('exists', 'that address belongs to another account')   # ranges never overlap: this is a bug or an attack
            if any(t[1] == addr and t[2] == port for t in live.values()):
                raise Refused('exists', 'this device already forwards port %d' % port)
            if any(t[1] == addr and t[3] == high for t in live.values()):
                raise Refused('exists', 'that listener already has a rule')
            if sum(1 for t in live.values() if t[0] == uid) >= MEMBER_CAP:
                raise Refused('forward-limit', 'your account has %d forwards running (the limit per member)' % MEMBER_CAP)
            if len(live) >= BOX_CAP:
                raise Refused('forward-limit', 'this box has %d forwards running (the limit per box)' % BOX_CAP)
            script = ('add rule ip {t} fwd_nat ip daddr {a} tcp dport {p} dnat to {a}:{h} comment "{g}"\n'
                      ).format(t=TABLE, a=addr, p=port, h=high, g=tag) + self.admit_rule(addr, high, tag)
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

        # only device app units carry a redirect (frostline_fwlease.unit_cgroup_dir); never a walk of members' own subtrees
        for path in itertools.chain(glob.iglob(DEVICE_UNITS), glob.iglob(APP_UNITS)):
            pending.discard(FWD.cgroup_id(path))
            if not pending:
                break
        return [f'delete rule {family} {TABLE} fwd_out handle {handle}\n'
                for family, handle, group in owned if group in pending]

    def attach_localhost(self, tag: str, cgroup: str, cgroup_id: int, addr: str, port: int, high: int) -> str:
        selector = f'socket cgroupv2 level {len(cgroup.split("/"))} {nft_cgroup(cgroup)}'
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
        """True when this forward's rules (its DNAT, its admission and a localhost redirect it attached) are in the kernel"""
        fd = self._locked()
        try:
            rules = self.rules()
            if sorted(c for c, _h, comment in rules if comment == tag) != ['fwd_in'] + ['fwd_nat'] * (2 if localhost else 1):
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


# Where the big clouds answer any process of a machine as that machine: its identity, its start-up data, often its credentials. No app needs
# them. The conditions relay and the net probe refuse the same ones (go/internal/netprobe/policy.go; a test holds the two lists together).
CLOUD_TABLE = 'frostline_cloud'
CLOUD_V4 = ('100.100.100.200',    # Alibaba
            '168.63.129.16',      # Azure's platform address
            '169.254.169.254',    # AWS, Azure, Google, Oracle and most others
            '169.254.170.2',      # AWS, a container's credentials (ECS)
            '169.254.170.23')     # AWS, a pod's credentials (EKS)
CLOUD_V6 = ('fd00:c1::a9fe:a9fe',   # Oracle
            'fd00:ec2::/32',        # AWS
            'fd20:ce::254')         # Google
DEVICE_SLICE = 'app-frostline.slice'   # runner/launch.py DEVICE_SLICE
DEVICE_SLICES = CG_ROOT + '/user.slice/user-*.slice/user@*.service/app.slice/' + DEVICE_SLICE


def device_group(cgroup: str) -> str:
    """The cgroup whose processes are devices, for the one a tree starts in: the account's device slice, else the unit itself."""
    head, found, _ = cgroup.partition('/' + DEVICE_SLICE + '/')
    return head + '/' + DEVICE_SLICE if found else cgroup


class CloudGuard(Firewall):
    """A table of its own that refuses every device the metadata addresses, at once: a TCP connection is reset, a datagram fails in the
    sender's own call. Port 53 stays open: on Google's, Oracle's and Azure's machines the DNS server has the same address.
    One pair of rules for each account's device slice, by its cgroup (a device cannot leave it), so the account's own programs are not
    touched. A slice may be stopped and come back as another cgroup: the rules follow at each device's start and on every tick.
    A device that starts outside the slice has a pair for its own cgroup, which the table itself remembers until that cgroup is gone.
    The table goes with the last device: an older kit, or none, would not know it and leave it there."""

    @staticmethod
    def inhabited(group: str) -> bool:
        """whether a process lives in the cgroup or below it: a slice stays, empty, after its last unit has ended. Yes when nobody can say."""
        try:
            with open(group + '/cgroup.events') as f:
                return 'populated 0' not in f.read().splitlines()
        except OSError:
            return True

    @classmethod
    def groups(cls, starting: str | None = None, held: dict[int, str] | None = None) -> dict[int, str]:
        """{id: path below the cgroup root} of the device slices with somebody in them, of the one a device starts in, and of those HELD that
        still are"""
        paths = {p for p in glob.glob(DEVICE_SLICES) if cls.inhabited(p)} | ({CG_ROOT + device_group(starting)} if starting else set())
        still = {i: p for i, p in (held or {}).items() if FWD.cgroup_id(CG_ROOT + '/' + p) == i and cls.inhabited(CG_ROOT + '/' + p)}
        return still | {i: os.path.relpath(p, CG_ROOT) for p in paths if (i := FWD.cgroup_id(p)) is not None}

    @staticmethod
    def table(groups: dict[int, str]) -> str:
        t = 'inet ' + CLOUD_TABLE
        out = [f'add table {t}', f'delete table {t}', f'add table {t}',   # replaced whole, in one transaction
               f'add set {t} v4 {{ type ipv4_addr; elements = {{ {", ".join(CLOUD_V4)} }}; }}',
               f'add set {t} v6 {{ type ipv6_addr; flags interval; elements = {{ {", ".join(CLOUD_V6)} }}; }}',
               f'add chain {t} refuse',
               f'add rule {t} refuse meta l4proto {{ tcp, udp }} th dport 53 accept',
               f'add rule {t} refuse meta l4proto tcp reject with tcp reset',
               f'add rule {t} refuse reject with icmpx port-unreachable',
               # before address translation (-100): the agent of a container service redirects its address to a port of the machine
               f'add chain {t} out {{ type filter hook output priority -150; policy accept; }}']
        mark = hashlib.sha256('\n'.join(out).encode()).hexdigest()[:12]   # another kit's table is another mark: it is replaced
        for i, path in sorted(groups.items()):
            who = f'add rule {t} out socket cgroupv2 level {path.count("/") + 1} {nft_cgroup(path)}'
            out += [f'{who} ip daddr @v4 jump refuse comment "cloud:{mark}:{i}:4"', f'{who} ip6 daddr @v6 jump refuse comment "cloud:{mark}:{i}:6"']
        return '\n'.join(out) + '\n'

    def there(self) -> tuple[bool, dict[str, str]] | None:
        """(whether `refuse` has its rules, {comment: cgroup path} of the rules that send a device to it), or None without the table"""
        if not any((x.get('table') or {}).get('name') == CLOUD_TABLE for x in self._listing(['-j', 'list', 'tables'])):
            return None
        rows = [x['rule'] for x in self._listing(['-j', 'list', 'table', 'inet', CLOUD_TABLE]) if 'rule' in x]
        rules = {}
        for r in rows:
            if r.get('chain') == 'out':   # its first expression is the cgroup (a number when that is gone); a rule somebody else put here has another
                match = (r.get('expr') or [{}])[0].get('match') or {}
                rules[r.get('comment') or ''] = str(match.get('right'))
        return sum(r.get('chain') == 'refuse' for r in rows) == 3, rules

    def hold(self, starting: str | None = None) -> bool:
        """Every device slice there is, and the one a device is about to start in, is refused the addresses; without a device there is no
        table. -> whether the kernel's table was changed. A slice that ends between the look and the rules fails the whole transaction: looked
        at again, twice."""
        fd = self._locked()
        try:
            for left in (2, 1, 0):
                there = self.there()
                whole, rules = there or (False, {})
                groups = self.groups(starting, {int(m[1]): p for c, p in rules.items() if (m := re.fullmatch(r'cloud:\w+:(\d+):[46]', c))})
                script = self.table(groups)
                as_wanted = whole and set(rules) == set(re.findall(r'comment "([^"]+)"', script)) if groups else there is None
                if as_wanted:
                    return False
                try:
                    if groups:
                        self.run(['-f', '-'], script)
                    else:
                        self.run(['delete', 'table', 'inet', CLOUD_TABLE])
                    return True
                except Refused:
                    if not left:
                        raise
            return False
        finally:
            os.close(fd)


LOCAL_TABLE = 'frostline_local'
LOCAL_STATE = '/run/frostline-nsd/local-wall.json'   # {cgroup id: [path below the cgroup root, number, whether it is open]}
LOCAL_MARK = 0x46c << 20   # a device's connections to this machine carry this and the device's number, from the sender's side to the receiver's
LOCAL_NUMBERS = (1 << 20) - 1
PROVE_S = 15   # a look from inside may take this long: each of its up to 16 tries gives up after a second
PROVE_MARK = 0x464d    # SO_MARK of the servers that prove() opens: a device that was refused them asked for nothing
BONJOUR_V4, BONJOUR_V6 = 'ip daddr 224.0.0.251 udp dport 5353', 'ip6 daddr ff02::fb udp dport 5353'
ASKED = ('localhost', 'address')   # how a device asked for the machine: at localhost, or at one of the machine's other addresses
LAUNCH_UNIT = re.compile(r'ios-linux-app-[A-Za-z0-9_.@-]+\.service')   # frostline_tree.py's


def launch_unit(cgroup: str) -> str | None:
    """The path of the launch unit CGROUP is or lies in, None outside of one (somebody's terminal, whose other programs are no device)."""
    parts = cgroup.strip('/').split('/')
    return next(('/'.join(parts[:i + 1]) for i, p in enumerate(parts) if LAUNCH_UNIT.fullmatch(p)), None)


class LocalWall(Firewall):
    """A table of its own that gives a device a localhost of its own, when its launch asks for one (frostline_config.own_localhost). Devices
    share the machine's network, so without it an app reaches each service on 127.0.0.1, ::1 and the machine's other addresses, as an app in
    Apple's simulator does. What a walled device sends to this machine gets the device's number (`phones`: launch unit -> number) in the
    kernel's record of the connection, before address translation and once more after it. At the receiving end it goes on when the socket
    there belongs to the same device (`own`), is a forward's (SOCKET_MARK, at its address in DEV_RANGE) or is a DNS server; else it is refused
    at once. One that address translation sent elsewhere, to the container that publishes the port, is refused on the way out. A datagram to
    everybody (broadcast, multicast) goes out to the network and to nobody here, but for the names of Bonjour. A machine that keeps no such
    records of its loopback connections (`notrack`) can give no number: there a device's new connections to this machine are refused on the
    way out, its own servers too. `asked_localhost` and
    `asked_address` remember the ports that a device was refused although a program of this machine listens there, by how it asked:
    `frostline logs` names them. Answers to somebody else's connection into the device are no new connections, so they pass. UDP is judged by
    each datagram: a program's exchange that the kernel remembers is no way in from the same port.
    What is a device, its number and whether it is open are in LOCAL_STATE; the kernel's table is made from it, and there is none while no
    device has a wall."""
    def __init__(self, nft: str = NFT, lock: str = LOCK, state: str = LOCAL_STATE) -> None:
        super().__init__(nft, lock)
        self.state = state

    @staticmethod
    def structure(levels: set[int]) -> tuple[str, str]:
        """(the table without its devices, a word that stands for exactly these rules)"""
        t = 'inet ' + LOCAL_TABLE
        number = f'ct mark and {(1 << 32) - 1 - LOCAL_NUMBERS:#x} == {LOCAL_MARK:#x}'
        # Only the rest of a TCP connection passes unjudged. A SYN and a datagram never do, whatever the record says: a device can leave a record
        # of a call to itself, and a server of the machine that starts there later would be reached through it.
        # The number stands in the record, which all datagrams of one socket share: no rule empties a device's when it sends, not for a moment
        # either, or what another of its threads sends just then arrives as nobody's. A program of the machine that has the same port at the same
        # time (SO_REUSEADDR) and sends to the same server does empty it, and some of the device's datagrams pass then.
        goes_on = ('meta l4proto { icmp, ipv6-icmp } accept', 'ct state != new tcp flags & (fin | syn | rst | ack) != syn accept')
        answer = 'meta l4proto != tcp ct direction reply'
        names = 'ct direction original ct original proto-dst 53'   # a DNS server's: it goes on, so it is not remembered as refused
        out = [f'add map {t} phones {{ type cgroupsv2 : mark; }}',
               f'add set {t} own {{ type cgroupsv2 . mark; }}',
               f'add set {t} walled {{ type cgroupsv2; }}',
               *(f'add set {t} asked_{how} {{ type mark . inet_proto . inet_service; size 4096; flags dynamic, timeout; timeout 1d; }}' for how in ASKED),
               f'add chain {t} number {{ type filter hook output priority -150; policy accept; }}',   # before address translation (-100)
               f'add chain {t} out {{ type filter hook output priority 10; policy accept; }}',   # after it
               f'add chain {t} in {{ type filter hook input priority 10; policy accept; }}',
               *(f'add chain {t} {chain}' for chain in ('give', 'answer', 'untracked', 'judge', 'everybody', 'remember', 'refuse')),
               f'add rule {t} number ct state {{ invalid, untracked }} jump untracked',
               *(f'add rule {t} number {rule}' for rule in (*goes_on, answer + ' goto answer')),
               f'add rule {t} number {number} jump give',   # also to an address that is translated later
               f'add rule {t} number fib daddr type {{ local, broadcast, anycast, multicast }} jump give',
               f'add rule {t} number ip6 daddr ff00::/8 jump give',   # fib goes by a route, and some have one only by interface
               f'add rule {t} number {number} ct mark set 0']   # a device's, from the same port to the same server before this program
        out += [f'add rule {t} give ct mark set socket cgroupv2 level {n} map @phones accept' for n in sorted(levels)]
        # an answer in a device's record: its own keeps the number, another device has no business there, and a program of the machine has the port now
        out += [f'add rule {t} answer socket cgroupv2 level {n} . ct mark @own accept' for n in sorted(levels)]
        out += [f'add rule {t} answer {number} socket cgroupv2 level {n} @walled jump refuse' for n in sorted(levels)]
        out += [f'add rule {t} answer {number} ct mark set 0']
        out += [f'add rule {t} untracked tcp flags & (fin | syn | rst | ack) != syn accept',
                f'add rule {t} untracked meta l4proto {{ tcp, udp }} th dport 53 accept',
                f'add rule {t} untracked {BONJOUR_V4} accept',
                f'add rule {t} untracked {BONJOUR_V6} accept',
                f'add rule {t} untracked fib daddr type unicast ip6 daddr != ff00::/8 accept',
                f'add rule {t} untracked fib daddr type unicast meta nfproto ipv4 accept']
        out += [f'add rule {t} untracked socket cgroupv2 level {n} @walled jump refuse' for n in sorted(levels)]
        out += [*(f'add rule {t} judge {rule}' for rule in goes_on),
                f'add rule {t} judge fib daddr type {{ broadcast, multicast }} jump everybody',
                f'add rule {t} judge ip6 daddr ff00::/8 jump everybody',
                f'add rule {t} everybody {BONJOUR_V4} accept',
                f'add rule {t} everybody {BONJOUR_V6} accept',
                f'add rule {t} everybody drop',
                f'add rule {t} judge ip daddr {DEV_RANGE} socket mark {SOCKET_MARK} accept']
        out += [f'add rule {t} judge socket cgroupv2 level {n} . ct mark @own accept' for n in sorted(levels)]
        out += [f'add rule {t} judge meta l4proto {{ tcp, udp }} socket transparent {{ 0, 1 }} jump remember',
                f'add rule {t} judge jump refuse',
                f'add rule {t} refuse meta l4proto {{ icmp, ipv6-icmp }} accept',
                f'add rule {t} refuse {names} accept',
                f'add rule {t} refuse meta l4proto tcp reject with tcp reset',
                f'add rule {t} refuse reject with icmpx port-unreachable',
                *(f'add rule {t} out {rule}' for rule in (*goes_on, answer + ' accept')),
                f'add rule {t} out ip6 daddr ff00::/8 accept',
                f'add rule {t} out {number} fib daddr type unicast jump remember',
                f'add rule {t} out {number} fib daddr type unicast jump refuse',
                f'add rule {t} out fib daddr type local jump give',
                f'add rule {t} remember socket mark {PROVE_MARK} return',
                f'add rule {t} remember {names} return']
        for at, how in (('ip daddr 127.0.0.0/8', 'localhost'), ('ip6 daddr ::1', 'localhost'), ('ip daddr != 127.0.0.0/8', 'address'), ('ip6 daddr != ::1', 'address')):
            out.append(f'add rule {t} remember ct original {at} update @asked_{how} {{ ct mark . meta l4proto . ct original proto-dst }}')
        word = 'local:' + hashlib.sha256('\n'.join(out).encode()).hexdigest()[:12]
        out.append(f'add rule {t} in {number} jump judge comment "{word}"')
        return '\n'.join(out) + '\n', word

    def _state(self) -> dict[int, tuple[str, int, bool]] | None:
        """None: it is gone or cannot be read, so only the kernel's table can tell"""
        try:
            with open(self.state) as f:
                return {int(i): (str(p), int(n), bool(o)) for i, (p, n, o) in json.load(f).items()}
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def there(self) -> tuple[str, dict[str, int]] | None:
        """(the word of the rules, {launch unit: number}) as the kernel has them, or None without the table"""
        if not any((x.get('table') or {}).get('name') == LOCAL_TABLE for x in self._listing(['-j', 'list', 'tables'])):
            return None
        rows = self._listing(['-j', 'list', 'table', 'inet', LOCAL_TABLE])
        words = [r.get('comment') or '' for x in rows if (r := x.get('rule')) and r.get('chain') == 'in']
        sets = {d['name']: d.get('elem') or [] for x in rows if (d := x.get('map') or x.get('set'))}
        phones = {str(k): int(v) for k, v in sets.get('phones', [])}
        whole = {str(e['concat'][0]): e['concat'][1] for e in sets.get('own', [])} == phones and set(map(str, sets.get('walled', []))) == set(phones)
        return ' '.join(words) if whole else '', phones

    def hold(self, starting: str | None = None, own: bool = False) -> bool:
        """Every device that asked for it has its wall, and the one about to start in the cgroup STARTING if it asks (OWN). -> whether the
        kernel's table was changed. The first word about a device stands for its life. A device that ends between the look and the rules fails
        the whole transaction: looked at again, twice."""
        unit = launch_unit(starting) if starting else None
        if own and not unit:
            raise Refused('own-localhost', f'{starting} is no launch unit')
        if not unit and (state := self._state()) is not None and all(is_open for _, _, is_open in state.values()):
            return False   # nobody asked: a tick has nothing to look after
        look = own or os.access(self.nft, os.X_OK)   # without nftables there is no table to learn from
        fd = self._locked()
        try:
            for left in (2, 1, 0):
                state = self._state()
                was = state or {}
                now = {i: d for i, d in was.items() if FWD.cgroup_id(CG_ROOT + '/' + d[0]) == i}
                there = self.there() if look and (own or state is None or any(not is_open for _, _, is_open in was.values())) else None
                for p, n in (there or ('', {}))[1].items():   # a device that the state lost keeps its wall
                    if p not in {d[0] for d in was.values()} and (i := FWD.cgroup_id(CG_ROOT + '/' + p)) is not None:
                        now[i] = (p, n, False)
                if unit and (i := FWD.cgroup_id(CG_ROOT + '/' + unit)) is not None and i not in now:   # the first word stands
                    taken = {d[1] for j, d in now.items() if j != i}
                    number = next(n for k in range(LOCAL_NUMBERS + 1) if (n := LOCAL_MARK | (i + k) & LOCAL_NUMBERS) not in taken)
                    now[i] = (unit, number, not own)
                want = {p: n for p, n, is_open in now.values() if not is_open}
                if own and unit not in want:
                    raise Refused('own-localhost', 'the device started without one, or is gone')
                t = 'inet ' + LOCAL_TABLE
                if there is None and not want:   # nobody asks, and nobody did
                    changed = False
                elif not want:
                    self.run(['delete', 'table', *t.split()])
                    changed = True
                elif there == ((made := self.structure({p.count('/') + 1 for p in want}))[1], want):
                    changed = False
                else:
                    rules, word = made
                    script = f'flush map {t} phones\nflush set {t} own\nflush set {t} walled\n'
                    if there is None or there[0] != word:   # none, another kit's, or one somebody changed: replaced whole, in one transaction
                        script = f'add table {t}\ndelete table {t}\nadd table {t}\n' + rules
                    for p, n in sorted(want.items()):
                        name = nft_cgroup(p)
                        script += (f'add element {t} phones {{ {name} : {n:#x} }}\nadd element {t} own {{ {name} . {n:#x} }}\n'
                                   f'add element {t} walled {{ {name} }}\n')
                    try:
                        self.run(['-f', '-'], script)
                    except Refused:
                        if not left:
                            raise
                        continue
                    changed = True
                if now != state:
                    new = f'{self.state}.{os.getpid()}'
                    with open(new, 'w') as f:
                        json.dump(now, f)
                    os.replace(new, self.state)
                return changed
            return False
        finally:
            os.close(fd)

    def walled(self, cgroup: str) -> str:
        """The launch unit of the device in CGROUP when it has its wall, "" when it has none"""
        unit, state = launch_unit(cgroup), self._state()
        if state is None:   # it is lost: the kernel's table still knows
            return unit if unit and unit in (self.there() or ('', {}))[1] else ''
        return next((p for p, _, is_open in state.values() if p == unit and not is_open), '')

    def prove(self, cgroup: str) -> None:
        """The wall as a device in CGROUP meets it, tried there before the device's own code runs: a process of ours reaches no server of this
        machine from inside, and reaches one of its own. Another rule of the machine's firewall can take the numbers away: one that keeps no
        record of the loopback's connections, or one that writes over it. No table of ours shows that. Refused, with why, and also when the
        process does not say that the wall holds: the account's cgroup can kill it or stop it."""
        servers = [s for at in ('127.0.0.1', '::1') for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM) if (s := self._server(at, kind, PROVE_MARK)) is not None]
        r, w = os.pipe2(os.O_CLOEXEC)
        word = os.urandom(16)   # anybody on this machine may knock at a server while it is open
        try:
            if (pid := os.fork()) == 0:
                why = 'the look at it from inside ended'
                try:
                    with open(f'{CG_ROOT}/{cgroup.strip("/")}/cgroup.procs', 'w') as f:
                        f.write('0')
                    why = self._reaches(servers, word) or 'it holds'
                except BaseException as e:   # noqa: BLE001  (it is said, and the device does not start)
                    why = f'{type(e).__name__}: {e}'
                finally:
                    os.write(w, why.encode()[:500])
                    os._exit(0)
            os.close(w)
            w = -1
            why = os.read(r, 500).decode(errors='replace') if select.select([r], [], [], PROVE_S)[0] else ''
            with contextlib.suppress(ProcessLookupError):   # what is stopped dies too
                os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            why = '' if why == 'it holds' else why or 'the look at it from inside was ended before it said anything'
            for s in servers:
                if self._heard(s, word):
                    why = why or f'a server at {s.getsockname()[0]} still hears it: another rule of this machine\'s firewall writes over the marks of connections'
            if why:
                raise Refused('own-localhost', why)
        finally:
            for fd in {r, w} - {-1}:
                os.close(fd)
            for s in servers:
                s.close()

    @staticmethod
    def _server(at: str, kind: int, mark: int | None = None) -> socket.socket | None:
        """a server at a free port of AT, None on a machine without that address"""
        try:
            s = socket.socket(socket.AF_INET6 if ':' in at else socket.AF_INET, kind)
        except OSError:
            return None
        try:
            if mark is not None:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_MARK, mark)
            s.bind((at, 0))
            if kind == socket.SOCK_STREAM:
                s.listen(4)
        except OSError as e:
            s.close()
            if e.errno != errno.EADDRNOTAVAIL:
                raise
            return None
        return s

    @staticmethod
    def _heard(server: socket.socket, word: bytes) -> bool:
        """whether WORD is among what came to SERVER"""
        server.setblocking(False)
        with contextlib.suppress(OSError):   # nothing more came
            while True:
                if server.type == socket.SOCK_DGRAM:
                    said = server.recv(64)
                else:
                    with server.accept()[0] as c:
                        c.setblocking(False)
                        said = b''
                        with contextlib.suppress(OSError):
                            said = c.recv(64)
                if said == word:
                    return True
        return False

    @classmethod
    def _reaches(cls, servers: list[socket.socket], word: bytes) -> str:
        """in the device's cgroup: what is wrong with the wall, "" for nothing"""
        for theirs in servers:
            at = theirs.getsockname()[0]
            with socket.socket(theirs.family, theirs.type) as c, contextlib.suppress(OSError):   # refused, as it should be; its server says what came
                c.settimeout(1)
                c.connect(theirs.getsockname()[:2])
                c.send(word)
            own = cls._server(at, theirs.type)
            with socket.socket(theirs.family, theirs.type) as c:
                c.settimeout(1)
                try:
                    if own is None:
                        raise OSError(errno.EADDRNOTAVAIL, 'no server')
                    own.settimeout(1)
                    c.connect(own.getsockname()[:2])
                    c.send(b'x')
                    if own.type == socket.SOCK_DGRAM:
                        own.recv(1)
                except OSError as e:
                    return (f'its app would not reach its own servers at {at} ({type(e).__name__}): this machine does not keep track of its loopback connections '
                            '(a notrack rule in its firewall?), and the wall needs that')
        return ''

    def asked(self, cgroup: str) -> tuple[bool, list[tuple[str, int, str]]]:
        """(whether the device in CGROUP has its wall, [(protocol, port, ASKED's word)] it was refused although a program of this machine listens there)"""
        unit = launch_unit(cgroup)
        number = next((n for p, n, is_open in (self._state() or {}).values() if p == unit and not is_open), None)
        if number is None:
            return False, []
        sets = {x['set']['name']: x['set'].get('elem') or [] for x in self._listing(['-j', 'list', 'table', 'inet', LOCAL_TABLE]) if 'set' in x}
        keys = [(how, *(e['elem']['val'] if 'elem' in e else e)['concat']) for how in ASKED for e in sets['asked_' + how]]
        opened = self._opened(str(unit))
        once: dict[tuple[str, int], str] = {}
        for how, mark, proto, port in keys:   # localhost comes first: a port asked for in both ways is told once
            if int(mark) == number and not (proto == 'tcp' and int(port) in opened):
                once.setdefault((str(proto), int(port)), how)
        return True, sorted((*port, how) for port, how in once.items())

    def _opened(self, unit: str) -> set[int]:
        """the ports that a forward opens at the localhost of the device UNIT now (Firewall.attach_localhost)"""
        try:
            rows = self._listing(['-j', 'list', 'chain', 'ip', TABLE, 'fwd_nat'])
        except Refused:   # no forward has been made yet
            return set()
        rules = [r for x in rows if (r := x.get('rule')) and f'"{unit}"' in json.dumps(r.get('expr'))]
        return {t[2] for r in rules if (t := parse_tag(r.get('comment') or '')) is not None}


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
