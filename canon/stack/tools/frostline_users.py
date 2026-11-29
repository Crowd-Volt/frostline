#!/usr/bin/env python3
"""frostline_users.py (lab 4 L4-0224): several people on one box.

On a team box several people ssh in as their own Unix accounts and run `frostline` through the client, which hands each
command to the service user with sudo. Without this module every caller looked the same to the CLI: the first plain
`frostline up` took the solo session for the whole box (everyone else: busy, exit 4), any member could stop anyone's
device, and app names were one namespace (MEASURED by the build stream on a 4.34 team box).

Multi-user mode is on when the group `frostline-users` exists (the installer's --team creates it and its sudo rule).
Off, nothing changes. On, for a caller who is not the service user or root:

  identity     the account sudo names (SUDO_USER). sudo sets it itself, so a caller cannot choose it; FROSTLINE_CALLER (set
               by the client from $USER) is display only and never decides anything.
  device       the caller's default device is their own name (default_device), not the solo session. --device and
               FROSTLINE_DEVICE still pick another.
  apps         `add` files an app under the caller (`<caller>/<name>`); --shared keeps it at the top level for everyone.
               `up NAME` looks in the caller's apps, then the shared ones; `up bob/NAME` names another caller's app.
  ownership    a device belongs to the caller whose `up` claimed it (frostline-core's ownership store). Commands that change a
               device or its data (down, relaunch, input, data clear, push-file, ...) on another caller's device are refused
               (exit 2, error "permission") unless the caller is an admin (group frostline-admin, root or the service user)
               and passes --force. Screen, log and recording reads require ownership or a session-scoped share. The solo
               session, the runtime's own devices and devices started before multi-user mode belong to the admins.
               `remove` and a re-`add` of another caller's app follow the same rule.

The service user and root (no SUDO_USER, or SUDO_USER=root) keep the single-user behaviour exactly: solo session by
default, every device and app theirs to manage.
"""
import errno
import grp
import json
import os
import pwd
import re
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import socket

USERS_GROUP = 'frostline-users'
ADMIN_GROUP = 'frostline-admin'
DEVICE_NAME_LIMIT = 16
DEVICE_RE = r'[0-9A-Za-z][0-9A-Za-z-]{0,%d}' % (DEVICE_NAME_LIMIT - 1)
SLOT_RE = r'[dt][0-9]{1,2}'          # `up --device auto` / `test` slots: claimed by whoever starts a session on them
RESERVED = {'bgcache', 'bgls', 'auto', 'default'}
MEMBER_NAME_LIMIT = 64
OWNER_RE = r'[A-Za-z0-9_][A-Za-z0-9._-]{0,%d}' % (MEMBER_NAME_LIMIT - 1)
APP_ALIAS_LIMIT = 200
# Reserve room in a 255-byte Linux basename for .source.json.<pid> (up to 10 decimal digits).
APP_ALIAS_BYTES = 255 - len('.source.json.') - 10
# A read is authorized against the content source at delivery. Input keeps its own owner check.
READ_ONLY = {'devices', 'wait', 'ps', 'apps', 'help', 'selftest', 'version', 'skill', '_shot'}
DEVICE_READS = {'status', 'screenshot', 'ui-tree', 'ocr', 'find', 'wait-for', 'wait-stable',
                'look', 'stats', 'logs', 'record', 'audio', 'snapshot', '_evidence', 'expect'}
RESOLVED_READS = {'devices', 'ps', 'run', 'wait', 'doctor', 'report', '_read-run', '_shot'}
# commands that never act on a device (box-wide, or checked inside the command itself: add/remove check the app's owner)
NO_DEVICE = {'artifacts', 'apps', 'add', 'remove', 'help', 'selftest', 'version', 'skill', 'setup', 'update', 'mcp',
             'run', '_blob', '_owner', '_session', '_enroll'}   # tooling lane: `run show/list` checks the run's own owner (frostline.py _run_arg)
# the runtime's own commands (spawned by the CLI itself; never reached directly: the gate marker is not passed by sudo)
INTERNAL = {'prewarm', 'ls-prep'}
GATE_ENV = 'FROSTLINE_GATED'   # set by the top-level CLI for its children; not in the sudoers env_keep, so callers cannot set it


def device_name_error(name, *, allow_auto=True):
    if name is None or name == '':
        return None
    if name == 'auto':
        return None if allow_auto else '--device auto is for up; name the device'
    if not isinstance(name, str):
        return 'device must be a name or auto'
    if not re.fullmatch(DEVICE_RE, name):
        return ('device must match %s: at most %d characters (got %d), starting with an ASCII letter or digit; '
                'the rest may also include hyphens' % (DEVICE_RE, DEVICE_NAME_LIMIT, len(name)))
    return None


def member_name_error(name):
    if len(name) > MEMBER_NAME_LIMIT:
        return 'member name allows at most %d characters (got %d)' % (MEMBER_NAME_LIMIT, len(name))
    if not re.fullmatch(OWNER_RE, name):
        return 'member name must match %s' % OWNER_RE
    return None


def _group(name):
    try:
        return grp.getgrnam(name)
    except KeyError:
        return None


def member_process_problem() -> str | None:
    uid = os.geteuid()
    if not uid:
        return 'run this workflow as your own account without sudo'
    account_file = Path('/etc/frostline/user')
    installed = Path('/opt/frostline/bin/frostline').exists()
    try:
        name = account_file.read_text().strip()
        service_uid = pwd.getpwnam(name).pw_uid
    except (OSError, KeyError):
        if installed or os.path.lexists(account_file):
            return 'the installed Frostline service account could not be verified'
        service_uid = None
    names = {'frostline', os.environ.get('FROSTLINE_SERVICE_USER')}
    try:
        caller = pwd.getpwuid(uid).pw_name
    except KeyError:
        return 'the caller account could not be verified'
    if uid == service_uid or caller in names:
        return 'run this workflow from your own account'
    return None


def multi_user():
    """whether this box runs in multi-user mode (the group frostline-users exists)"""
    return _group(USERS_GROUP) is not None


def caller(env=None, euid=None):
    """the account a command runs for, or None for the service user / root (single-user behaviour). Only SUDO_USER counts:
    sudo always sets it to the invoking account, whatever the caller's environment says."""
    env = os.environ if env is None else env
    euid = os.geteuid() if euid is None else euid
    su = env.get('SUDO_USER') or ''
    if not su or euid == 0 or not re.fullmatch(OWNER_RE, su):
        return None
    try:
        me = pwd.getpwuid(euid).pw_name
    except KeyError:
        me = None
    if su in ('root', me):
        return None
    return su


def in_group(user, name):
    g = _group(name)
    if not g or not user:
        return False
    if user in g.gr_mem:
        return True
    try:
        return pwd.getpwnam(user).pw_gid == g.gr_gid
    except KeyError:
        return False


def is_admin(user):
    """None (service user / root) or a member of frostline-admin"""
    return user is None or user == 'root' or in_group(user, ADMIN_GROUP)


def fold(user):
    """an account name folded into DEVICE_RE (16 characters; reserved names and slot names get a u- prefix so they never
    collide with the runtime's devices)"""
    n = re.sub(r'[^0-9A-Za-z-]+', '-', user).strip('-')[:16].rstrip('-') or 'user'
    # a member namespace prefix (u<uid>-, member_device) is never an account's own name, so the two can never meet
    if (n.lower() in RESERVED or re.fullmatch(SLOT_RE, n) or not re.fullmatch(DEVICE_RE, n)
            or re.match(MEMBER_SPACE_RE, n + '-')):
        n = ('u-' + n)[:16].rstrip('-')
    return n


def members():
    """the accounts in frostline-users (listed members and accounts whose primary group it is)"""
    g = _group(USERS_GROUP)
    if not g:
        return []
    out = set(g.gr_mem)
    try:
        out |= {p.pw_name for p in pwd.getpwall() if p.pw_gid == g.gr_gid}
    except OSError:
        pass
    return sorted(out)


def default_device(user, _members=None):
    """the caller's own device name: the folded account name; lab 4 L4-0228 (#438 review H4): when another member's account
    folds to the same name (bob.smith / bob_smith, or two names alike in their first 16 characters), each gets a -<uid>
    suffix, so the names differ"""
    n = fold(user)
    ms = members() if _members is None else _members
    if any(m != user and fold(m) == n for m in ms):
        try:
            sfx = '-%d' % pwd.getpwnam(user).pw_uid
        except KeyError:
            return n
        n = (n[:16 - len(sfx)].rstrip('-') or 'u') + sfx
    return n


def tool_device(user):
    """L4-0257: the flb tool device is based on the account's passwd uid, never an environment uid."""
    try:
        return 'flb-u%d' % pwd.getpwnam(user).pw_uid
    except KeyError:
        return None


OWN_MAX = 16


def own_devices(user, _members=None):
    """lab 4 DOGFOOD-1 #3: the device names that are USER's on a shared box: the default device (bob), then bob-2 .. bob-16
    (cut so they stay inside 16 characters). `up --device auto` picks among these only, never a shared d1..d16."""
    base = default_device(user, _members)
    out = [base]
    for k in range(2, OWN_MAX + 1):
        sfx = '-%d' % k
        out.append(base[:16 - len(sfx)].rstrip('-') + sfx)
    return out


SESSION_DEVICE_RE = r'a-[0-9A-Za-z][0-9A-Za-z-]{0,13}'   # r13: an agent session's device (frostline_session.py): free to claim, owned after
MEMBER_SPACE_RE = r'u[0-9]+-'   # a member's own device namespace: u<uid>-NAME (member_device)
MEMBER_DEVICE_CAP = 3            # devices one member may have up at once, unless /etc/frostline/member-device-cap says otherwise
MEMBER_DEVICE_CAP_FILE = Path('/etc/frostline/member-device-cap')


def member_space(uid: int) -> str:
    """the prefix of a member's own device names"""
    return f'u{uid}-'


def in_member_space(uid: int, device: str) -> bool:
    """DEVICE is u<uid>-NAME: a device name as a whole, with a device name after UID's own prefix"""
    prefix = member_space(uid)
    return (device.startswith(prefix) and re.fullmatch(DEVICE_RE, device) is not None
            and re.fullmatch(DEVICE_RE, device[len(prefix):]) is not None)


def member_device(user: str | None, name: str | None, devices: Path | str,
                  _members: list[str] | None = None) -> str | None:
    """The device a member's NAME means. Their own names stay as they are: the default device and NAME-2.., the flb tool
    device, an agent session's device, a name already in their namespace, and a device they already own. Any other name is
    theirs in their own namespace, u<uid>-NAME: two members' "a" are two devices, and neither can reach the other's.
    Admins (and single-owner boxes) address devices by their plain names. Raises ValueError for a name too long once
    prefixed (16 characters in all)."""
    if not name or name == 'auto' or user is None or device_name_error(name) is not None or is_admin(user):
        return name   # an invalid name is refused as it was given
    if (name in own_devices(user, _members) or name == tool_device(user)
            or re.fullmatch(SESSION_DEVICE_RE, name) is not None):
        return name
    if re.fullmatch(SLOT_RE, name) or name.lower() in RESERVED:
        return name   # the box's numbered slots and the runtime's own devices mean the same to everyone
    owner = read_owner(Path(devices) / name)
    if owner is not None or any(m != user for m in reserved_by(name)):
        return name   # their own device, or another member's (their default or tool device, or one they own): refused as theirs
    uid = user_uid(user)
    if uid is None:
        return name
    prefix = member_space(uid)
    if name.startswith(prefix):
        return name
    if device_name_error(prefix + name) is not None:
        raise ValueError(f'device {name} is too long: on a shared box your device names are at most '
                         f'{DEVICE_NAME_LIMIT - len(prefix)} characters (they live under {prefix})')
    return prefix + name


def member_device_cap() -> int:
    """how many devices one member may have up at once: the admin's /etc/frostline/member-device-cap, else MEMBER_DEVICE_CAP"""
    try:
        cap = int(MEMBER_DEVICE_CAP_FILE.read_text().strip())
    except (OSError, ValueError):
        return MEMBER_DEVICE_CAP
    return cap if 0 < cap <= 64 else MEMBER_DEVICE_CAP


def shown_device(user: str | None, device: str | None) -> str | None:
    """a member's device as they named it: u<uid>-NAME is NAME to its owner, every other name is itself"""
    uid = user_uid(user) if user else None
    if device and uid is not None and device.startswith(member_space(uid)):
        return device[len(member_space(uid)):]
    return device


def may_start(user, device, devdir):
    """lab 4 DOGFOOD-1 #3: whether a member may start a session on DEVICE: their own names (own_devices), their flb tool
    device, or a device they already own. Admins (and the service user) may start any free device."""
    if is_admin(user) or device is None:
        return True
    uid = user_uid(user)
    return (device in own_devices(user) or device == tool_device(user) or read_owner(devdir) == user
            or re.fullmatch(SESSION_DEVICE_RE, device or '') is not None
            or (uid is not None and device.startswith(member_space(uid))))


def reserved_by(device):
    """the members whose default or flb tool device is DEVICE (normally none or one; two means a collision: refused for both)"""
    if not device:
        return []
    ms = members()
    return [m for m in ms if default_device(m, ms) == device or tool_device(m) == device]


# REVIEW-1660 finding 4 / root ruling 11-26 "one state store": who owns a device or a run lives only in frostline-core's
# service-only SQLite store (cmd/frostline-core owner_store.go), reached through the core socket's internal verb _owner.
# Device code can read the state tree, so no file in it (the older kits' owner.json) is ever read for ownership. A store
# that cannot answer raises OwnerStoreError: never "no owner", which would leave a device free to claim.
CORE_SOCKET = '/run/frostline/core.sock'
OWNER_CALL_TIMEOUT_S = 10.0
OWNER_FRAME_MAX = 1 << 20
CORE_CALL_MAX = 64 << 10   # wire.MaxRequest: the core hangs up on a longer call, which would read as an outage


# The markers of a call that did not come from a person's own shell, in precedence order: (variable, what to call it,
# the wire origin an _owner call declares). The CLI sets the last two on itself and its own children, so they are no
# origin to declare: a direct `up` carries them.
CALL_ORIGINS = (
    ('SSH_ORIGINAL_COMMAND', 'SSH forced command', 'ssh_forced'),
    ('FROSTLINE_SERVE_CHILD', 'serve', 'serve'),
    ('FROSTLINE_RUN_ID', 'code mode', 'code_mode'),
    ('FROSTLINE_MCP_RUN_AUTH', 'MCP', 'mcp'),
    ('FROSTLINE_MCP_CHILD', 'MCP', 'mcp'),
    ('FROSTLINE_JOURNAL_VIA', 'journal', None),
    (GATE_ENV, 'member gate', None),
)


class OwnerStoreError(OSError):
    """frostline-core could not answer an ownership question."""

    wire_code: str | None = None   # the code of the refusal; None: the core was not reached

    @property
    def unreachable(self) -> bool:
        """nothing ran and a later try may: no reply, or a core that is restarting or full"""
        return self.wire_code in (None, 'service_restarting', 'busy', 'deadline')


class _PreStoreCore(OwnerStoreError):
    """the running frostline-core predates the store (it answers `unknown command _owner`): a lab or dev tree's tools
    against an installed 4.38 core, e.g. the canary's build smoke or pr_proof_box tools-swap. FALLBACK, listed in
    ROOT-RULING-no-dual-tax-1126: owner.json exactly as 4.38 kept it. REMOVE at the 4.39 seal, when no supported
    installed core lacks _owner. A kit install always ships core and tools together, so an installed box never uses it."""


def _owner_kind(path: str | Path | None) -> tuple[str, str] | None:
    """(kind, name) of the ownership record a device or run directory stands for; None for anything else (the solo
    session, a runtime folder): those have no owner."""
    if path is None:
        return None
    p = Path(path)
    kind = {'devices': 'device', 'runs': 'run'}.get(p.parent.name)
    return (kind, p.name) if kind else None


def _read_frame(conn: "socket.socket") -> dict[str, Any]:
    import struct
    head = b''
    while len(head) < 4:
        chunk = conn.recv(4 - len(head))
        if not chunk:
            raise OwnerStoreError(errno.ECONNRESET, 'frostline-core closed the connection')
        head += chunk
    (size,) = struct.unpack('>I', head)
    if not 0 < size <= OWNER_FRAME_MAX:
        raise OwnerStoreError(errno.EPROTO, 'frostline-core sent a bad frame length')
    body = bytearray()
    while len(body) < size:
        chunk = conn.recv(min(65536, size - len(body)))
        if not chunk:
            raise OwnerStoreError(errno.ECONNRESET, 'frostline-core closed the connection')
        body += chunk
    frame = json.loads(bytes(body))
    if not isinstance(frame, dict):
        raise OwnerStoreError(errno.EPROTO, 'frostline-core sent a bad frame')
    return frame


def owner_call(action: str, kind: str, name: str | None = None, owner: str | None = None) -> dict[str, Any]:
    """one _owner call to frostline-core (wire protocol v1: canon/go/api/wire/SPEC.md); its typed result"""
    args = {'action': action, 'kind': kind}
    if name is not None:
        args['name'] = name
    if owner is not None:
        args['owner'] = owner
    return core_call('_owner', args, 'the ownership store', f'{action} {kind}')


def core_call(verb: str, args: dict[str, Any], store: str, what: str) -> dict[str, Any]:
    """one internal-verb call to frostline-core over its socket (wire v1); its typed result. A core that cannot answer
    raises OwnerStoreError, never an empty answer."""
    import socket
    import struct  # imported here: the CLI's fresh-process import budget (test_cli_dispatch_budget)
    call = {'t': 'call', 'v': 1, 'id': os.urandom(12).hex(), 'verb': verb, 'args': args, 'reply': 'typed',
            'output': 'json', 'tty': {'stdout': False, 'stderr': False, 'cols': 0}, 'env': {}, 'cwd': '/', 'fds': []}
    # the core refuses a person's internal-verb call from one of these; it can only narrow the call
    if origin := next((wire for marker, _, wire in CALL_ORIGINS if wire and marker in os.environ), None):
        call['origin'] = origin
    body = json.dumps(call, separators=(',', ':'), ensure_ascii=True).encode()
    if len(body) > CORE_CALL_MAX:
        too_big = OwnerStoreError(errno.EMSGSIZE, f'{store} refused {what}: the call is over {CORE_CALL_MAX} bytes')
        too_big.wire_code = 'usage'
        raise too_big
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC) as conn:
            conn.settimeout(OWNER_CALL_TIMEOUT_S)
            conn.connect(CORE_SOCKET)
            conn.sendall(struct.pack('>I', len(body)) + body)
            while True:
                frame = _read_frame(conn)
                if frame.get('t') == 'exit':
                    break
    except OwnerStoreError:
        raise
    except (OSError, ValueError) as e:
        raise OwnerStoreError(errno.EIO, f'{store} (frostline-core) did not answer: {e}') from e
    error = frame.get('error')
    if frame.get('code') != 0 or error:
        message = error.get('message') if isinstance(error, dict) else None
        why = message or f"exit {frame.get('code')}"
        old = f'unknown command {verb}' in why
        refused = _PreStoreCore(errno.ENOSYS, why) if old else OwnerStoreError(errno.EIO, f'{store} refused {what}: {why}')
        refused.wire_code = (isinstance(error, dict) and error.get('code')) or 'refused'
        raise refused
    result = frame.get('result')
    return result if isinstance(result, dict) else {}


def read_owner(devdir: str | Path | None) -> str | None:
    """the owner recorded for a device or run directory, or None (unowned, or not a device or run). Single-user boxes
    record no owners."""
    rec = _owner_kind(devdir)
    if rec is None or not multi_user():
        return None
    try:
        o = owner_call('get', *rec).get('owner')
    except _PreStoreCore:   # remove at the 4.39 seal (see _PreStoreCore)
        try:
            o = json.loads((Path(str(devdir)) / 'owner.json').read_text()).get('owner')
        except (OSError, ValueError, AttributeError):
            o = None
    return o if isinstance(o, str) and re.fullmatch(OWNER_RE, o) else None


def owners(kind: str) -> dict[str, str]:
    """every recorded owner of one kind ('device' or 'run'), by name ({} on a single-user box)"""
    if not multi_user():
        return {}
    got = owner_call('list', kind).get('owners')
    return {k: v for k, v in got.items() if isinstance(v, str)} if isinstance(got, dict) else {}



def read_actor(env=None, euid=None):
    """Return a resolved account and whether it is acting as the service account or root."""
    env = os.environ if env is None else env
    euid = os.geteuid() if euid is None else euid
    try:
        service = Path('/etc/frostline/user').read_text().strip() or 'frostline'
    except OSError:
        service = 'frostline'
    try:
        actual = pwd.getpwuid(euid).pw_name
        via = env.get('SUDO_USER')
        if via is not None and actual in ('root', service):
            if not re.fullmatch(OWNER_RE, via):
                return None, False
            pwd.getpwnam(via)
            return via, via in ('root', service)
        return actual, actual in ('root', service)
    except KeyError:
        return None, False


def device_owner(state, device, session=None):
    directory = Path(state) / 'devices' / device if device and device != 'solo' else None
    if session and session.get('run'):
        return read_owner(session['run'])
    return read_owner(directory)


def read_denial(state, device, session=None):
    """Check the device or run whose content is being returned, at the point of delivery."""
    device = device or 'solo'
    if not multi_user():
        return None
    actor, service = read_actor()
    if actor is None:
        return 'Frostline could not resolve the account requesting this device read.'
    owner = device_owner(state, device, session)
    if service or owner == actor or (not session and owner is None and device == default_device(actor)):
        return None
    if not session and owner is None and may_start(actor, device, Path(state)):
        return f'device {device} has no app running yet: start one first'
    return 'Device %s is private to its owner.' % (device or 'solo')


def claim(devdir, user):
    """record USER as the owner of a device or run directory (an `up` that holds the device's lock)"""
    rec = _owner_kind(devdir)
    if rec is None or user is None:
        return
    try:
        owner_call('set', *rec, owner=user)
    except _PreStoreCore:   # remove at the 4.39 seal (see _PreStoreCore): 4.38's owner.json write
        p = Path(devdir) / 'owner.json'
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name('owner.json.%d' % os.getpid())
        tmp.write_text(json.dumps({'owner': user}) + '\n')
        os.replace(tmp, p)


def device_check(cmd, device, devdir, user, live, force, sub=None):
    """None when USER may run CMD on DEVICE (None = the solo session), else (message, next). LIVE: a session runs there.
    lab 4 L4-0228 (#438 review H1/H4): hidden and runtime commands are not exempt (a member reaching them directly is
    refused by hidden_check first; on a device they are owner-only like any change), and an unused device named after
    another member's default device is theirs (it holds their data and is where their plain commands go)."""
    if user is None or cmd in READ_ONLY or cmd in NO_DEVICE:
        return None
    if cmd == 'data' and sub == 'list':
        return None
    # logs, doctor and report are not read-only here: another member's logs can hold their values (owner only)
    owner = read_owner(devdir)
    holders = [m for m in reserved_by(device) if m != user] if device else []
    if owner == user and not holders:
        return None
    admin = is_admin(user)
    if owner is None:
        if device is None or device in RESERVED:
            what = 'the solo session' if device is None else 'the runtime\'s device %s' % device
        elif holders:
            what = 'device %s (the default device of %s)' % (device, ', '.join(holders))
        elif live:
            what = 'device %s (started before multi-user mode, so it belongs to the admins)' % device
        elif cmd in ('up', 'forward', 'push-file') and not may_start(user, device, devdir):
            # forward (review 8 H1): a forward set up on a name its user has not started yet would serve THAT user's app
            # from the next `up` on; so a forward goes only where the caller may start a session
            # lab 4 DOGFOOD-1 #3 (S1): a member's agent took the shared d1 through --device auto and left it running; members
            # start only devices named after them (an admin starts any free device)
            own = own_devices(user)
            return ('device %s is not one of yours: on a shared box you start devices named %s, %s ... %s' % (
                        device, own[0], own[1], own[-1]),
                    'frostline --device %s %s ...%s' % (own[0], cmd, '   (or --device auto: the first free one of yours, or export FROSTLINE_DEVICE=NAME; '
                                                                     '--label NAME shows your own name beside it)' if cmd == 'up' else ''))
        else:
            return None   # an unused device: free to claim
    elif owner == user:   # two accounts fold to one name and the uid suffix did not separate them: fail closed
        what = 'device %s (it is also the default device of %s)' % (device, ', '.join(holders))
    else:
        if cmd == 'up' and not live and re.fullmatch(SLOT_RE, device or '') and may_start(user, device, devdir):
            return None   # a numbered slot is claimed by whoever starts the next session on it (admins only since DOGFOOD-1)
        what = 'device %s (it belongs to %s)' % (device, owner)
    if admin and force:
        return None
    nxt = ('frostline down --all   (you are an admin: it stops every device on the box, other accounts\' too)' if cmd == 'down' else 'frostline %s --force   (you are an admin: act on it anyway)' % cmd) if admin else \
        'frostline %s   (on your own device, %s; frostline devices shows who owns what)' % (cmd, default_device(user))
    return ('%s is not yours: %s needs its owner%s' % (what, cmd, ' or an admin with --force' if not admin else '' if cmd == 'down' else ' (or --force)'), nxt)


# lab 4 L4-0228 (#438 review H1): the hidden commands a member may type (through the client): _shot (the client's screenshot
# copy) and _scrub (a scoreboard run's secret scrub, limited to the caller's own runs by cmd_scrub). The rest (_supervise,
# _cache-build, _views-gc, ...) and prewarm/ls-prep are the runtime's own: the CLI starts them with GATE_ENV set.
MEMBER_HIDDEN = {'_shot', '_scrub', '_evidence', '_read-run', '_blob', '_enroll', '_warm-app'}   # lab 5 r9: _evidence = an unmet expectation's files, own device only; _warm-app = the launch step of a member's add, which the core runs as them. NOT `_down-step`: it is the core's own step, not a command anyone may type (frostline_core.main refuses it without the core's FROSTLINE_CORE_STEP)
# lab 4 L4-0228 (#438 review C2): what a member may run of setup and update (they read; everything else changes the box)
MEMBER_SETUP_FLAGS = {'setup': {'--status', '--list', '--json', '-h', '--help'}, 'update': {'--list', '--json', '-h', '--help'}}


def hidden_check(cmd, user):
    """None when USER may run CMD directly, else (message, next). Runs only for an ungated top-level CLI."""
    if user is None or is_admin(user):
        return None
    if (cmd.startswith('_') and cmd not in MEMBER_HIDDEN) or cmd in INTERNAL:
        return ('%s is the runtime\'s own command: on a shared box only an admin may run it directly' % cmd,
                'frostline help   (the commands for your own device)')
    return None


def setup_check(cmd, args, user):
    """None when USER may run `setup`/`update` with ARGS, else (message, next): members may only look (--status, --list)"""
    if user is None or is_admin(user) or cmd not in MEMBER_SETUP_FLAGS:
        return None
    flags = [x.split('=', 1)[0] for x in args]
    if all(f in MEMBER_SETUP_FLAGS[cmd] for f in flags) and any(f not in ('--json',) for f in flags):
        return None   # only looking flags, and at least one of them (a bare `setup` sets the box up)
    return ('frostline %s %s changes the whole box: on a shared box only an admin (group %s) may run it'
            % (cmd, ' '.join(args) or '(set up)', ADMIN_GROUP),
            'frostline %s %s   (look only), or ask an admin' % (cmd, '--status' if cmd == 'setup' else '--list'))


def user_uid(user):
    """the uid of an account, or None"""
    try:
        return pwd.getpwnam(user).pw_uid
    except (KeyError, TypeError):
        return None


def stage_roots(user):
    """lab 4 L4-0228 (#438 review C3): the host folders a member's exec may map: the client's own stages for that account"""
    uid = user_uid(user)
    if uid is None:
        return []
    return [Path('/var/tmp/frostline-stage-%d' % uid), Path('/var/tmp/frostline-exec-%d' % uid)]


# ---------------------------------------------------------------------------------------------- the caller's stage, by fd
# lab 4 L4-0233 (#438 second review N3/N4/N6/N7): a member names a path, the service user acts on it. Checking the name and then
# using it is a race: the member owns their stage and can swap any folder in it for a link between the check and the use
# (the review's race_poc.py: 10.6% of attempts). So every member path is opened once, from a verified stage-root fd, with
# openat2(RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS) (or, on a kernel without openat2, one O_NOFOLLOW openat
# per component), and the fd is what gets used: read, written, or handed to Landlock.
RESOLVE_NO_XDEV, RESOLVE_NO_MAGICLINKS, RESOLVE_NO_SYMLINKS, RESOLVE_BENEATH = 0x01, 0x02, 0x04, 0x08
_OPENAT2 = []


class StageError(PermissionError):
    """a member path that is not inside the caller's own stage (or goes through a link)"""


def _openat2(dirfd, rel, flags, mode=0, *, follow_links=False, no_xdev=False):
    """openat2(2) with every link refused and no escape from DIRFD; None when the kernel has no openat2"""
    if _OPENAT2 == [False]:
        return None
    import ctypes
    import struct
    if not _OPENAT2:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            libc.syscall.restype = ctypes.c_long
            _OPENAT2[:] = [libc]
        except OSError:
            _OPENAT2[:] = [False]
            return None
    libc = _OPENAT2[0]
    how = ctypes.create_string_buffer(struct.pack('=QQQ', flags | os.O_CLOEXEC, mode if flags & os.O_CREAT else 0,
                                                  RESOLVE_BENEATH | RESOLVE_NO_MAGICLINKS |
                                                  (RESOLVE_NO_XDEV if no_xdev else 0) |
                                                  (0 if follow_links else RESOLVE_NO_SYMLINKS)))
    fd = libc.syscall(ctypes.c_long(437), ctypes.c_int(dirfd), ctypes.c_char_p(os.fsencode(rel)), how, ctypes.c_size_t(24))
    if fd < 0:
        err = ctypes.get_errno()
        if err == 38:   # ENOSYS
            _OPENAT2[:] = [False]
            return None
        raise OSError(err, os.strerror(err), rel)
    return fd


def open_beneath(dirfd, rel, flags, mode=0o600, *, follow_links=False, no_xdev=False):
    """Open inside DIRFD. Only follow links when the kernel can enforce containment."""
    parts = [x for x in str(rel).split('/') if x not in ('', '.')]
    if any(x == '..' for x in parts):
        raise OSError(18, 'a path with .. is refused', rel)
    if not parts:
        return os.open('.', (flags & ~os.O_CREAT) | os.O_CLOEXEC, dir_fd=dirfd)
    fd = _openat2(dirfd, '/'.join(parts), flags, mode, follow_links=follow_links, no_xdev=no_xdev)
    if fd is not None:
        return fd
    if no_xdev:
        raise OSError(errno.ENOSYS, 'mount-confined open requires openat2', rel)
    cur = dirfd   # no openat2: one O_NOFOLLOW openat per component
    try:
        for x in parts[:-1]:
            nxt = os.open(x, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=cur)
            if cur != dirfd:
                os.close(cur)
            cur = nxt
        return os.open(parts[-1], flags | os.O_NOFOLLOW | os.O_CLOEXEC, mode, dir_fd=cur)
    finally:
        if cur != dirfd:
            os.close(cur)


def stage_split(user, path):
    """(the stage root fd, the path relative to it) for a member PATH inside one of their stage roots; the root itself must be
    a directory the member owns (opened O_NOFOLLOW). Raises StageError. The caller closes the fd."""
    p = os.path.normpath(os.path.abspath(os.path.expanduser(str(path))))
    uid = user_uid(user)
    for r in stage_roots(user):
        r = str(r)
        if p != r and not p.startswith(r + '/'):
            continue
        try:
            fd = os.open(r, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            continue
        st = os.fstat(fd)
        if uid is None or st.st_uid != uid:
            os.close(fd)
            continue   # a root someone else made is never the caller's
        return fd, p[len(r) + 1:]
    raise StageError(13, 'on a shared box a member path must be inside your own stage (/var/tmp/frostline-stage-%s/); run the '
                         'command through the frostline command, which stages it as you' % (uid if uid is not None else 'UID'), str(path))


def stage_open(user, path, flags, mode=0o600):
    """an fd for a member PATH, opened beneath their stage root with no link anywhere on the way (StageError otherwise)"""
    root, rel = stage_split(user, path)
    try:
        return open_beneath(root, rel, flags, mode)
    except StageError:
        raise
    except OSError as e:
        raise StageError(e.errno or 13, 'on a shared box a member path must be inside your own stage, with no link on the way '
                                        '(%s)' % (e.strerror or e), str(path))
    finally:
        os.close(root)


def path_allowed(path, user):
    """whether a member may hand PATH to exec --map/--same-path: only inside their own stage roots, with no link on the way"""
    if user is None or is_admin(user):
        return True
    try:
        os.close(stage_open(user, path, os.O_PATH))
        return True
    except OSError:
        return False


INPUT_TREE_CAP = 50000   # entries a member's input folder may hold for the readability walk (larger: stage it)


def member_may_read(user, path):
    """lab 4 L4-0240 (#438 review #3 R3): an input path a member names (add, up/relaunch --app, test TARGET/--xctestrun,
    trust add-root, exec PROGRAM, a .app given to push-file or data clear) is read as the service user, so it must be one
    the member could read themselves: inside their own stage, or reachable through the ordinary mode bits by their own uid
    and groups (every folder on the way searchable; the file, or every entry of a folder, readable), and holding no link
    that leads outside it (L4-0248). ACL-only access does not count: stage it (the frostline command does). True or a
    StageError."""
    staged = False
    try:
        os.close(stage_open(user, path, os.O_PATH))
        staged = True
    except OSError:
        pass
    import pwd
    def refuse(why):
        raise StageError(13, 'on a shared box an input must be in your own stage or readable by you (%s); run it through the '
                             'frostline command, which stages it as you' % why, str(path))
    try:
        pw = pwd.getpwnam(user)
        uid, gids = pw.pw_uid, set(os.getgrouplist(user, pw.pw_gid))
    except KeyError:   # no such account here: only what everyone may read
        uid, gids = -1, set()

    def can(st, bits):
        if staged:
            return True  # stage ACLs grant access; nested link containment still applies
        if st.st_uid == uid:
            return (st.st_mode >> 6) & bits == bits
        if st.st_gid in gids:
            return (st.st_mode >> 3) & bits == bits
        return st.st_mode & bits == bits

    lex = os.path.abspath(str(path))
    # lab 4 L4-0244 (#438 review #4 F8): the object the name leads to now, pinned by an fd; checked again at the end (same
    # device and inode through the name and through its resolved path), so a link swapped during the walk is refused
    try:
        pin = os.open(lex, os.O_PATH | os.O_CLOEXEC)
    except OSError:
        refuse('it does not exist')
    try:
        return _may_read_walk(lex, os.path.realpath(lex), os.fstat(pin), can, refuse, user)
    finally:
        os.close(pin)


def _may_read_walk(lex, p, pinned, can, refuse, user):
    import stat as st_
    same = lambda a, b: (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
    for d in {os.path.dirname(lex), os.path.dirname(p)}:   # the folders of the name given and of what it resolves to
        cur = '/'
        for x in d.strip('/').split('/') if d != '/' else []:
            cur = os.path.join(cur, x)
            try:
                if not can(os.stat(cur), 1):
                    refuse('%s is not searchable by %s' % (cur, user))
            except FileNotFoundError:
                refuse('%s does not exist' % cur)
    try:
        top = os.stat(p)
    except FileNotFoundError:
        refuse('it does not exist')
    if not same(top, pinned):
        refuse('it changed while it was checked')

    def unchanged():
        try:
            if same(os.stat(lex), pinned) and same(os.stat(os.path.realpath(lex)), pinned):
                return True
        except OSError:
            pass
        refuse('it changed while it was checked')
    if not st_.S_ISDIR(top.st_mode):
        if not can(top, 4):
            refuse('not readable by %s' % user)
        return unchanged()
    n = 0
    for root, dirs, files in os.walk(p, followlinks=False):
        for name in [root] + [os.path.join(root, f) for f in files] + [os.path.join(root, x) for x in dirs]:
            n += 1
            if n > INPUT_TREE_CAP:
                refuse('more than %d entries' % INPUT_TREE_CAP)
            try:
                st = os.lstat(name)
            except FileNotFoundError:
                continue
            if st_.S_ISLNK(st.st_mode):
                # L4-0244 (review #4 F8): `test` and `up --app` follow links inside the input. L4-0248 (review #5 N3): a link
                # that leads outside the input is refused, existing or not (checking its target alone missed links nested
                # in an outside folder, and a dangling one could be pointed anywhere after the check); a link that stays
                # inside is checked by this walk with the rest of the tree.
                t = os.path.realpath(name)
                if t == p or t.startswith(p.rstrip('/') + '/'):
                    continue
                refuse('%s is a link inside it that leads outside it (to %s); an input checked this way may only hold links '
                       'that stay inside it: replace the link with a copy' % (name, t))
            if not can(st, 5 if st_.S_ISDIR(st.st_mode) else 4):
                refuse('%s is not readable by %s' % (name, user))
    return unchanged()


def _extract_input_archive(fd: int, work: Path, size: int, *, root_name: str | None, allow_links: bool = False, reserve: Callable[[int], None] | None = None) -> list[str]:
    """Extract a pinned, size-bounded tar into an empty private directory."""
    import tarfile

    class BoundedReader:
        def __init__(self, stream):
            self.stream = stream
        def read(self, size=-1):
            if not 0 <= size <= 1 << 20:
                raise ValueError('snapshot header read exceeds 1 MiB')
            return self.stream.read(size)
        def seek(self, offset, whence=0):
            return self.stream.seek(offset, whence)
        def tell(self):
            return self.stream.tell()

    class PlainInfo(tarfile.TarInfo):
        def _proc_member(self, archive):
            if self.type == tarfile.GNUTYPE_SPARSE:
                raise ValueError('sparse snapshot entry')
            if self.type == tarfile.XGLTYPE:
                raise ValueError('global snapshot headers are not allowed')
            if self.type in (tarfile.XHDTYPE, tarfile.SOLARIS_XHDTYPE,
                             tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK):
                entry_bytes = getattr(archive, '_entry_header_bytes', 0) + self.size
                archive_bytes = getattr(archive, '_archive_header_bytes', 0) + self.size
                headers = getattr(archive, '_entry_headers', 0) + 1
                if not 0 <= self.size <= 64 << 10 or entry_bytes > 1 << 20 or archive_bytes > 16 << 20 or headers > 4:
                    raise ValueError('snapshot extended-header budget exceeded')
                archive._entry_header_bytes, archive._archive_header_bytes = entry_bytes, archive_bytes
                archive._entry_headers = headers
            return super()._proc_member(archive)
        def _no_sparse(self, *args):
            raise ValueError('sparse snapshot entry')
        _proc_gnusparse_00 = _proc_gnusparse_01 = _proc_gnusparse_10 = _no_sparse

    from frostline_app_blobs import BundlePaths

    count = total = written = 0
    regular_roots: list[str] = []
    paths = BundlePaths(INPUT_TREE_CAP, 32)
    links: dict[tuple[str, ...], str] = {}
    with os.fdopen(fd, 'rb', closefd=False) as stream, tarfile.open(
            fileobj=BoundedReader(stream), mode='r:', tarinfo=PlainInfo) as archive:
        while True:
            entry = archive.next()
            if entry is None:
                break
            archive.members.clear()
            archive._entry_header_bytes = archive._entry_headers = 0
            count += 1
            total += entry.size
            parts = entry.name.split('/')
            link = allow_links and entry.issym()
            if (entry.sparse is not None or entry.type == tarfile.GNUTYPE_SPARSE
                    or entry.size < 0 or count > INPUT_TREE_CAP or total > size or len(parts) > 32 or (root_name is not None and parts[0] != root_name)
                    or any(p in ('', '.', '..') for p in parts) or not (entry.isdir() or entry.isreg() or link)
                    or ((link or entry.isdir()) and entry.size != 0)):
                raise ValueError('unsafe or excessive snapshot entry')
            paths.add(entry.name, entry.isdir(), entry.linkname if link else None)
            dst = work.joinpath(*parts)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if link:
                if not entry.linkname or Path(entry.linkname).is_absolute():
                    raise ValueError('invalid snapshot link')
                key = tuple(parts)
                if key in links:
                    raise ValueError('duplicate snapshot link')
                links[key] = entry.linkname
            elif entry.isdir():
                dst.mkdir(exist_ok=True)
            else:
                if len(parts) == 1:
                    regular_roots.append(parts[0])
                if reserve is not None:
                    reserve(entry.size)
                out = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(out, 'wb') as target, archive.extractfile(entry) as inp:
                    while True:
                        block = inp.read(1 << 20)
                        if not block:
                            break
                        written += len(block)
                        if written > size:
                            raise ValueError('snapshot output exceeds archive size')
                        target.write(block)
                os.chmod(dst, 0o700 if entry.mode & 0o111 else 0o600)
        # tarfile treats an invalid later header as EOF. Require two zero blocks
        # at the next header offset and only zero padding after them.
        stream.seek(archive.offset)
        if stream.read(1024) != b'\0' * 1024:
            raise ValueError('snapshot has no clean end-of-archive')
        while True:
            padding = stream.read(1 << 20)
            if not padding:
                break
            if padding.strip(b'\0'):
                raise ValueError('snapshot has data after end-of-archive')

    paths.finish()
    for path, target in links.items():
        work.joinpath(*path).symlink_to(target)
    return regular_roots


def extract_app_archive(source: Path, work: Path, *, owner: int | None = None,
                        reserve: Callable[[int], None] | None = None) -> None:
    """Validate and expand uncompressed app tar framing into private staging."""
    _extract_quarantined_archive(source, work, owner=owner, limit=4 << 30, allow_links=True, reserve=reserve)


def extract_push_archive(source: Path, work: Path, *, owner: int, root_name: str | None) -> list[str]:
    """Extract a caller's push tar without links, devices or sparse entries."""
    return _extract_quarantined_archive(source, work, owner=owner, limit=64 << 20, root_name=root_name)


def _extract_quarantined_archive(source: Path, work: Path, *, owner: int | None, limit: int,
                                 root_name: str | None = None, allow_links: bool = False,
                                 reserve: Callable[[int], None] | None = None) -> list[str]:
    import stat

    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit
                or (owner is not None and info.st_uid != owner)):
            raise ValueError('invalid input archive descriptor')
        return _extract_input_archive(fd, work, info.st_size, root_name=root_name, allow_links=allow_links, reserve=reserve)
    finally:
        os.close(fd)


def snapshot_input(user, path, scratch, cache=None):
    """Consume only member-produced archive bytes, never the mutable staged tree.

    The client makes the archive with the member's credentials. Extraction is private,
    accepts regular files/directories only, and never calls tarfile.extract.
    """
    import shutil
    import stat
    import tempfile
    source = Path(os.path.abspath(str(path)))
    root = source
    fd = None
    while root != root.parent:
        try:
            fd = stage_open(user, str(root) + '.fl-input.tar', os.O_RDONLY | os.O_NONBLOCK)
            break
        except OSError:
            root = root.parent
    if fd is None:
        raise StageError(13, 'input needs a member-produced snapshot; sudo preserved your member identity. '
                         'Run frostline from your own account to stage the input', str(path))
    if cache is not None and str(root) in cache:
        os.close(fd)
        return cache[str(root)] / source.relative_to(root)
    work = Path(tempfile.mkdtemp(prefix='input-', dir=str(scratch)))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != user_uid(user) or st.st_size > 4 << 30:
            raise StageError(13, 'invalid member snapshot archive', str(path))
        _extract_input_archive(fd, work, st.st_size, root_name=root.name)
        result = work / root.name / source.relative_to(root)
        if not result.exists():
            raise StageError(13, 'snapshot does not contain input', str(path))
        if cache is not None:
            cache[str(root)] = work / root.name
        return result
    except BaseException as error:
        shutil.rmtree(work, ignore_errors=True)
        raise StageError(13, 'invalid snapshot: %s' % error, str(path)) from None
    finally:
        os.close(fd)


def read_stage_file(user, path, limit=1 << 20, private=False):
    """the bytes of a member's input file, read through a stage fd (regular file only; at most LIMIT bytes). PRIVATE (a secrets
    file): it must be the member's own file, and nobody but them (and the service user, through the stage ACL) may read it."""
    import stat as st_
    fd = stage_open(user, path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not st_.S_ISREG(st.st_mode):
            raise StageError(13, 'not a regular file', str(path))
        if private and (st.st_uid != user_uid(user) or st.st_mode & 0o007):
            raise StageError(13, 'a secrets file must be your own (owner %s) and not readable by others (mode %o)'
                             % (user, st.st_mode & 0o777), str(path))
        if st.st_size > limit:
            raise StageError(27, 'larger than %d bytes' % limit, str(path))
        out = b''
        while len(out) <= limit:
            b = os.read(fd, 1 << 16)
            if not b:
                break
            out += b
        return out[:limit]
    finally:
        os.close(fd)


def _acl(entries):
    import struct
    return struct.pack('<I', 2) + b''.join(struct.pack('<HHI', t, perm, i) for t, perm, i in sorted(entries))


def grant(fd, uid, is_dir, *, strict=False, read_only=False):
    """give UID read and write on the object FD (a file or folder the service user made for a member's output), so the member's
    client can copy it out and remove it; a folder's default ACL passes that on. READ_ONLY keeps the named caller's write bit
    and the ACL write mask clear, preserving a receipt's ownership checks. dj-field (B7 review, High 2): an ACL failure raises
    (STRICT or not); the old fallback to 0777/0666 (0755/0644 read-only) let every other account on the box read or change
    the output. The caller keeps the output in its private scratch and reports it for recovery."""
    undef = 0xFFFFFFFF
    p = (5 if is_dir else 4) if read_only else (7 if is_dir else 6)
    try:
        os.setxattr(fd, 'system.posix_acl_access', _acl([(1, 7 if is_dir else 6, undef), (2, p, uid), (4, 0, undef),
                                                         (0x10, p, undef), (0x20, 0, undef)]))
        if is_dir:
            os.setxattr(fd, 'system.posix_acl_default', _acl([(1, 7, undef), (2, p, uid), (4, 0, undef), (0x10, p, undef),
                                                              (0x20, 0, undef)]))
    except OSError:
        raise


def member_area(agent_root, user):
    """lab 4 L4-0233: the service user's own folder for one member (AGENT_ROOT/members/@<account>): where the MCP server, which
    runs as the service user, puts a member's default outputs and yaml= flows. Only the service user writes it."""
    return Path(agent_root) / 'members' / ('@' + user)


def in_member_area(agent_root, user, path):
    a = os.path.normpath(str(member_area(agent_root, user)))
    p = os.path.normpath(os.path.abspath(str(path)))
    return p.startswith(a + '/') and not any(os.path.islink(x) for x in _ancestors(p, a))


def _ancestors(p, top):
    out = []
    while p != top and len(p) > len(top):
        out.append(p)
        p = os.path.dirname(p)
    return out


class Outputs:
    """lab 4 L4-0233 (#438 second review N1/N3): every member-supplied output path, through one helper. The command writes into
    a scratch folder of the service user's own (0700, outside every Landlock grant); at the end each result is moved (or copied)
    into the member's stage through fds: the target folder is opened beneath the stage root with no link on the way, files
    are created O_EXCL|O_NOFOLLOW, and a planted link is replaced, never followed. The member's client then copies them out as
    the member, as before. A path outside the caller's stage is refused up front (StageError).

        out = Outputs(user, scratch_root)
        a.out = out.dir(a.out)           # record OUT, report --out, flow --output, strip --out, motion stop DIR
        a.plot = out.file(a.plot)        # exec --report, test --junit, audio --out, motion --plot, screenshot PATH
        ... the command runs ...
        problems = out.finish()
    """

    def __init__(self, user, scratch_root, agent_root=None, *, strict_acl=False):
        self.strict_acl = strict_acl
        self.user, self.uid = user, user_uid(user)
        self.root = Path(scratch_root)
        self.agent_root = agent_root   # the member area under it (the MCP server's outputs for this member) is written as is
        self.recovery = []
        self.created = set()   # (st_dev, st_ino) of the folders this request made in the stage (only those are granted)
        self.items = []    # (kind, requested, scratch, copy_only)
        self.map = {}      # scratch path -> requested path (for messages)

    def _scratch(self, key=None):
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        if key:   # a background recording: the same folder for `record DIR --background` and `record --stop DIR`
            import hashlib
            d = self.root / ('%s-%s' % (self.uid, hashlib.sha256(key.encode()).hexdigest()[:16]))
            return d
        import tempfile
        return Path(tempfile.mkdtemp(prefix='%s-' % self.uid, dir=str(self.root)))

    def _check(self, requested, is_dir):
        p = os.path.normpath(os.path.abspath(str(requested)))
        parent = p if is_dir else os.path.dirname(p)
        try:
            fd = stage_open(self.user, parent, os.O_PATH | os.O_DIRECTORY)
        except StageError:
            if not is_dir or os.path.lexists(p):   # a link (or a file) where the folder should be: refused now, not at the move
                raise
            fd = stage_open(self.user, os.path.dirname(p), os.O_PATH | os.O_DIRECTORY)   # a new folder in the stage
        os.close(fd)
        return p

    def file(self, requested, copy_from=None):
        """the path the command writes instead of REQUESTED (a file); COPY_FROM: a file someone else writes (a tool's diag
        file in its own scratch), copied (never moved, never re-moded) at finish"""
        if requested in (None, '-'):
            return requested
        if self.agent_root and in_member_area(self.agent_root, self.user, requested):
            return requested
        p = self._check(requested, False)
        s = Path(copy_from) if copy_from else self._scratch() / os.path.basename(p)
        self.items.append(('file', p, s, bool(copy_from)))
        self.map[str(s)] = p
        return str(s)

    def dir(self, requested, key=None, existing=False, *, skip_empty=False):
        """the folder the command writes instead of REQUESTED; KEY: a stable scratch (background recording); EXISTING: only
        an existing scratch for KEY (record --stop), else StageError. SKIP_EMPTY removes scratch without publishing when it
        contains no results."""
        if requested is None:
            return None
        if self.agent_root and in_member_area(self.agent_root, self.user, requested):
            return requested   # lab 4 t95: background recordings too (MCP record start was refused its own default folder)
        p = self._check(requested, True)
        d = self._scratch(key and p)
        if existing:
            if not d.is_dir() or d.is_symlink():
                raise StageError(2, 'no background recording of yours for %s' % requested, str(requested))
        elif key:
            if d.is_dir():
                raise StageError(2, 'recording scratch already exists; retain it and use a new output', str(requested))
            d.mkdir(mode=0o700)
        # A background start owns temporary scratch until the recorder is launched.
        # The later stop call registers that same path for publication.
        kind = 'nonempty-dir' if skip_empty else 'dir'
        if key and not existing:
            kind = 'temp-dir'
        self.items.append((kind, p, d, False))
        self.map[str(d)] = p
        return str(d)

    def temp(self, name, body):
        """lab 4 L4-0240 (#438 review #3 R2): a private scratch copy of an input the command reads by path (report --redact's
        secrets): removed by finish() and discard(), never moved anywhere"""
        f = self._scratch() / os.path.basename(name)
        fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            while body:
                body = body[os.write(fd, body):]
        finally:
            os.close(fd)
        self.items.append(('temp', None, f, False))
        return f

    def discard(self):
        """remove every scratch without moving anything (a command refused after its outputs were registered)"""
        import shutil
        for kind, p, s, copy_only in self.items:
            if not copy_only:
                shutil.rmtree(s if kind in ('dir', 'temp-dir', 'nonempty-dir') else s.parent, ignore_errors=True)
        self.items = []

    def forget(self, scratch):
        """leave this scratch where it is (a background recording keeps writing it)"""
        self.items = [x for x in self.items if str(x[2]) != str(scratch)]

    def public(self, text):
        """TEXT with scratch paths replaced by the paths the member named"""
        for s, p in sorted(self.map.items(), key=lambda kv: -len(kv[0])):
            text = text.replace(s, p)
        return text

    # -- finish
    @staticmethod
    def _ident(fd: int) -> tuple[int, int]:
        st = os.fstat(fd)
        return st.st_dev, st.st_ino

    def _mkdir(self, dfd: int, name: str) -> None:
        """make NAME in DFD; remember it as this request's only when the folder opened afterwards is a new empty one of the
        service user's (a folder swapped in between is entered by the ownership rule like any existing one)"""
        try:
            os.mkdir(name, 0o700, dir_fd=dfd)
        except FileExistsError:
            return
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
        try:
            if os.fstat(fd).st_uid == os.geteuid() and not os.listdir(fd):
                self.created.add(self._ident(fd))
        finally:
            os.close(fd)

    def _may_enter(self, fd: int) -> bool:
        """dj-field (B7 review, High 1): an existing folder on the way to an output is the member's own, one this request made,
        or one the service user made for this member before (its ACL names their uid); anything else is refused, so a folder
        of another principal is never written into or granted"""
        st = os.fstat(fd)
        if st.st_uid == self.uid or (st.st_dev, st.st_ino) in self.created:
            return True
        if st.st_uid != os.geteuid():
            return False
        import struct
        try:
            data = os.getxattr(f'/proc/self/fd/{fd}', 'system.posix_acl_access')   # works for an O_PATH fd too
        except OSError:
            return False
        return any(struct.unpack_from('<HHI', data, k)[0::2] == (2, self.uid) for k in range(4, len(data) - 7, 8))

    def _target(self, path: str, mkdir: bool) -> int:
        """the member's folder PATH, opened one component at a time beneath their stage root with no link, every existing
        component passing _may_enter; MKDIR makes the last component when it is missing"""
        root, rel = stage_split(self.user, path)
        cur = None
        try:
            parts = [x for x in rel.split('/') if x not in ('', '.')]
            if '..' in parts:
                raise OSError(18, 'a path with .. is refused', rel)
            last = len(parts) - 1
            cur = os.open('.', (os.O_RDONLY if last < 0 else os.O_PATH) | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=root)
            for i, name in enumerate(parts):
                if mkdir and i == last:
                    self._mkdir(cur, name)
                nxt = os.open(name, (os.O_RDONLY if i == last else os.O_PATH) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                              dir_fd=cur)
                os.close(cur)
                cur = nxt
                if not self._may_enter(cur):
                    raise StageError(13, 'a folder on the way to the output is not yours', str(path))
            out, cur = cur, None
            return out
        finally:
            if cur is not None:
                os.close(cur)
            os.close(root)

    @staticmethod
    def _entry_ident(fd: int, name: str) -> tuple[int, int]:
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        return st.st_dev, st.st_ino

    def _rollback(self, entries: list[tuple[int, str, tuple[int, int], int | None]]) -> None:
        error = None
        for tfd, name, identity, sfd in reversed(entries):
            try:
                if self._entry_ident(tfd, name) != identity:
                    continue
                if sfd is None:
                    os.unlink(name, dir_fd=tfd)
                else:
                    os.rename(name, name, src_dir_fd=tfd, dst_dir_fd=sfd)
            except FileNotFoundError:
                continue
            except OSError as exc:
                error = exc
        if error is not None:
            raise OSError(error.errno, f'could not roll back output publication: {error.strerror}') from error

    def _still(self, path: str, fd: int) -> None:
        """raise unless PATH still leads (beneath the stage, through folders that pass _may_enter) to the folder FD: a folder
        renamed, replaced or moved out of the stage after it was opened gets no output"""
        cur = self._target(path, False)
        try:
            if self._ident(cur) != self._ident(fd):
                raise OSError(116, 'the output folder changed during publication')
        finally:
            os.close(cur)

    def _grant(self, fd, uid, is_dir, *, read_only=False):
        if self.strict_acl:
            st = os.fstat(fd)
            if st.st_uid != os.geteuid() or (not is_dir and st.st_nlink != 1):
                raise OSError(13, 'output is not exclusively service-owned')
            grant(fd, uid, is_dir, strict=True, read_only=read_only)
        else:
            grant(fd, uid, is_dir, read_only=read_only)

    def _prepare(self, dfd, name, *, read_only=False):
        """make NAME (in the service user's scratch DFD) the member's to read and remove; links and specials are dropped;
        a file with other names (a hard link) is replaced by a copy first, so no other file's mode or ACL ever changes"""
        import stat as st_
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        if st_.S_ISDIR(st.st_mode):
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
            try:
                opened = os.fstat(fd)
                if (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
                    raise OSError(116, 'output directory identity changed before preparation')
                if self.strict_acl and os.fstat(fd).st_uid != os.geteuid():
                    raise OSError(13, 'output directory is not service-owned')
                for n in os.listdir(fd):
                    self._prepare(fd, n, read_only=read_only)
                self._grant(fd, self.uid, True, read_only=read_only)
            finally:
                os.close(fd)
            return
        if not st_.S_ISREG(st.st_mode):
            if self.strict_acl:
                raise OSError(22, 'unsafe output entry', name)
            os.unlink(name, dir_fd=dfd)
            return
        if st.st_nlink > 1:
            import uuid
            tmp = '.fl-copy-' + uuid.uuid4().hex
            dst = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                          0o600, dir_fd=dfd)
            identity = os.fstat(dst)
            try:
                self._copy_file(dfd, name, dfd, tmp, destination_fd=dst)
                current = os.stat(tmp, dir_fd=dfd, follow_symlinks=False)
                if (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
                    raise OSError(116, 'output copy temporary identity changed')
                os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
                published = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                if (published.st_dev, published.st_ino) != (identity.st_dev, identity.st_ino):
                    raise OSError(116, 'prepared output identity changed')
                st = identity   # Carry the verified copy identity through the ACL-grant reopen.
            finally:
                os.close(dst)
                try:
                    current = os.stat(tmp, dir_fd=dfd, follow_symlinks=False)
                    if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                        os.unlink(tmp, dir_fd=dfd)
                except FileNotFoundError:
                    pass
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
        try:
            opened = os.fstat(fd)
            if (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
                raise OSError(116, 'output file identity changed before ACL grant')
            self._grant(fd, self.uid, False, read_only=read_only)
        finally:
            os.close(fd)

    @staticmethod
    def _copy_file(sfd, sname, tfd, tname, sfd_is_file=False, destination_fd=None):
        import stat as st_
        src = sfd if sfd_is_file else os.open(sname, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=sfd)
        try:
            st = os.fstat(src)
            if not st_.S_ISREG(st.st_mode):
                raise OSError(22, 'not a regular file', sname)
            if destination_fd is None:
                try:
                    st2 = os.stat(tname, dir_fd=tfd, follow_symlinks=False)
                    if not st_.S_ISDIR(st2.st_mode):
                        os.unlink(tname, dir_fd=tfd)   # a planted link (or an old file) is removed, never followed
                except FileNotFoundError:
                    pass
                dst = os.open(tname, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=tfd)
            else:
                dst = os.dup(destination_fd)
            try:
                os.lseek(src, 0, 0)
                while True:
                    b = os.read(src, 1 << 20)
                    if not b:
                        break
                    while b:
                        b = b[os.write(dst, b):]
            finally:
                os.close(dst)
        finally:
            if not sfd_is_file:
                os.close(src)

    def _publish_copy(self, sfd: int, sname: str | None, tfd: int, name: str, path: str,
                      entries: list[tuple[int, str, tuple[int, int], int | None]], *,
                      source_fd: bool = False) -> None:
        self._still(path, tfd)
        try:
            os.unlink(name, dir_fd=tfd)
        except FileNotFoundError:
            pass
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=tfd)
        try:
            identity = self._ident(fd)
            entries.append((tfd, name, identity, None))  # a copy leaves the original available for recovery
            self._copy_file(sfd, sname, tfd, name, sfd_is_file=source_fd, destination_fd=fd)
            st = os.fstat(fd)
            if st.st_uid != os.geteuid() or st.st_nlink != 1 or self._entry_ident(tfd, name) != identity:
                raise OSError(errno.ESTALE, 'output file identity changed during publication')
            self._still(path, tfd)
            self._grant(fd, self.uid, False)
            self._still(path, tfd)
        finally:
            os.close(fd)

    def _move(self, sfd: int, name: str, tfd: int, path: str,
              entries: list[tuple[int, str, tuple[int, int], int | None]],
              directories: ExitStack, merged: list[tuple[str, int]]) -> None:
        import stat as st_
        self._still(path, tfd)
        identity = self._entry_ident(sfd, name)
        try:
            os.rename(name, name, src_dir_fd=sfd, dst_dir_fd=tfd)   # rename replaces a planted link, it never follows one
        except OSError as e:
            if e.errno not in (errno.EXDEV, errno.ENOTEMPTY, errno.EISDIR, errno.ENOTDIR, errno.EEXIST):
                raise
        else:
            entries.append((tfd, name, identity, sfd))
            self._still(path, tfd)
            return
        st = os.stat(name, dir_fd=sfd, follow_symlinks=False)
        if not st_.S_ISDIR(st.st_mode):
            self._publish_copy(sfd, name, tfd, name, path, entries)
            return
        self._still(path, tfd)
        self._mkdir(tfd, name)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        s2 = os.open(name, flags, dir_fd=sfd)
        directories.callback(os.close, s2)
        t2 = os.open(name, flags, dir_fd=tfd)
        directories.callback(os.close, t2)
        child_path = os.path.join(path, name)
        merged.append((child_path, t2))
        self._still(child_path, t2)
        if self._ident(t2) in self.created:
            self._grant(t2, self.uid, True)
        for child in os.listdir(s2):
            self._move(s2, child, t2, child_path, entries, directories, merged)
        self._still(child_path, t2)

    def _publish(self, kind: str, path: str, source: Path, copy_only: bool) -> None:
        folder = os.path.dirname(path) if kind == 'file' else path
        with ExitStack() as directories:
            tfd = self._target(folder, kind == 'dir')
            directories.callback(os.close, tfd)
            entries: list[tuple[int, str, tuple[int, int], int | None]] = []
            merged: list[tuple[str, int]] = []
            try:
                self._still(folder, tfd)
                if kind == 'dir' and self._ident(tfd) in self.created:
                    self._grant(tfd, self.uid, True)
                    self._still(folder, tfd)
                if copy_only:
                    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
                    directories.callback(os.close, fd)
                    if os.fstat(fd).st_nlink != 1:
                        raise OSError(errno.EMLINK, 'the file has other names (a hard link): not copied', str(source))
                    self._publish_copy(fd, None, tfd, os.path.basename(path), folder, entries, source_fd=True)
                    return
                scratch = source.parent if kind == 'file' else source
                sfd = os.open(scratch, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
                directories.callback(os.close, sfd)
                if kind == 'file':
                    leaf = os.path.basename(path)
                    if source.name != leaf:
                        os.rename(source.name, leaf, src_dir_fd=sfd, dst_dir_fd=sfd)
                    self._prepare(sfd, leaf)
                    if os.path.lexists(scratch / leaf):
                        self._move(sfd, leaf, tfd, folder, entries, directories, merged)
                else:
                    for name in os.listdir(sfd):
                        self._prepare(sfd, name)
                    for name in os.listdir(sfd):
                        self._move(sfd, name, tfd, folder, entries, directories, merged)
                for child_path, child_fd in merged:
                    self._still(child_path, child_fd)
                self._still(folder, tfd)
            except OSError:
                self._rollback(entries)
                raise

    def finish(self):
        """move every result into the member's stage; returns a list of problems (empty: all done)"""
        import shutil
        problems = []
        for kind, p, s, copy_only in self.items:
            complete = False
            try:
                if kind in ('temp', 'temp-dir'):   # temporary inputs and unlaunched takes are only removed
                    complete = True
                    continue
                if kind == 'nonempty-dir':
                    kind = 'dir'
                    try:
                        s.rmdir()
                    except OSError as e:
                        if e.errno != errno.ENOTEMPTY:
                            raise
                    else:
                        continue
                if kind != 'file' or os.path.lexists(s):
                    self._publish(kind, p, s, copy_only)
                complete = True
            except OSError as e:
                problems.append('%s: %s; unpublished output retained at %s' % (p, e.strerror or e, s))
                self.recovery.append({'path': str(s), 'role': 'unpublished-service-output',
                                      'authorization': 'service-administrator', 'target': p,
                                      'state': 'publication-failed; inspect remaining contents'})
            finally:
                if not copy_only and complete:
                    try:
                        shutil.rmtree(s if kind in ('dir', 'temp-dir') else s.parent)
                    except OSError as e:
                        problems.append('cleanup %s: %s' % (s, e.strerror or e))
                        self.recovery.append({'path': str(s), 'role': 'service-cleanup',
                                              'authorization': 'service-administrator',
                                              'state': 'cleanup-failed; inspect remaining contents'})
        self.items = []
        return problems


def app_owner(apps_dir, path):
    """the owner of an added app: its namespace folder (apps/<owner>/X.app), the added_by of a shared app, else None"""
    p = Path(path)
    try:
        rel = p.resolve().relative_to(Path(apps_dir).resolve())
    except (OSError, ValueError):
        return None
    if len(rel.parts) == 2:
        return rel.parts[0]
    try:
        return json.loads(p.with_name(p.stem + '.added.json').read_text()).get('by')
    except (OSError, ValueError, AttributeError):
        return None


def app_check(apps_dir, path, user, force, verb):
    """None when USER may replace or remove the added app at PATH, else (message, next)"""
    if user is None:
        return None
    owner = app_owner(apps_dir, path)
    if owner == user:
        return None
    admin = is_admin(user)
    if admin and force:
        return None
    name = Path(path).stem if owner is None or len(Path(path).resolve().relative_to(Path(apps_dir).resolve()).parts) == 1 \
        else '%s/%s' % (owner, Path(path).stem)
    who = ('it belongs to %s' % owner) if owner else 'a shared app added before multi-user mode belongs to the admins'
    nxt = ('frostline %s %s --force   (you are an admin)' % (verb, name)) if admin else \
        ('frostline add PATH --name %s   (your own copy, %s/%s)' % (Path(path).stem, user, Path(path).stem) if verb == 'add' else
         'frostline apps   (yours are listed as %s/NAME)' % user)
    return ('%s is not yours (%s): %s needs its owner%s' % (name, who, verb, ' or an admin with --force' if not admin else ' (or --force)'), nxt)


def namespaced(name, user, shared):
    """the name `add` files an app under: <user>/<name> in multi-user mode (unless --shared or a name with its own owner/)"""
    if user is None or shared or '/' in name:
        return name
    return '%s/%s' % (user, name)


def app_name_error(name):
    parts = name.split('/')
    if len(parts) > 2:
        return '--name takes an app alias or MEMBER/ALIAS'
    if len(parts) == 2 and (problem := member_name_error(parts[0])):
        return problem
    alias = parts[-1]
    if len(alias) > APP_ALIAS_LIMIT:
        return 'app alias allows at most %d characters (got %d)' % (APP_ALIAS_LIMIT, len(alias))
    size = len(os.fsencode(alias))
    if size > APP_ALIAS_BYTES:
        return 'app alias allows at most %d filename bytes (got %d)' % (APP_ALIAS_BYTES, size)
    if not alias or alias.startswith('.') or '\x00' in alias:
        return 'app alias must be nonempty and cannot start with a dot or contain a NUL'
    return None


def code_read_denial(root: Path, device: str | None, session: dict[str, Any] | None, selected: str, owner_only: bool) -> str | None:
    if owner_only and multi_user():
        actor = read_actor()[0]
        owner = device_owner(root, device, session)
        if device != selected or actor is None or owner != actor:
            return 'A code-mode run reads only the selected device and its own run records.'
    return read_denial(root, device, session)
