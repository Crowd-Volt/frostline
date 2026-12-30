"""`frostline net forward` (box end): one device reaches NAME:PORT and the bytes leave from the caller's laptop (lab 5 r16).

The inverse of a port forward, like `adb reverse`. The laptop front (`frostline net forward`) starts this agent over the
channel it already has (`frostline --device D _forward-agent ...` with frames on stdin/stdout) and keeps the other end:

  device app --TCP--> ADDRESS:PORT (this agent) ==frames==> laptop client --TCP--> a target on the laptop's allowlist

What the agent does:
  * listens on the device's own loopback address (127.x.y.z, derived from the device's name, so two devices can both
    forward port 8081) and the requested port. No listener on 127.0.0.1.
  * admits a connection only when the kernel says the peer socket was created in this device's cgroup (the device's
    systemd unit): one exact-tuple sock_diag query on the accepted connection, attribute INET_DIAG_CGROUP_ID. That is
    the value an nftables `socket cgroupv2` rule would match; nothing is scanned and there is no window between check
    and use, because the connection being checked is the one held. Anything else (another member's shell, another
    device's app, a daemon) is reset before a byte is read, counted, and reported to the laptop.
  * never names a target: it tells the laptop "a connection for forward ID", the laptop owns where that goes.
  * carries bytes only (TLS passes through untouched).
  * ends when the laptop end goes away or the device goes down; `status` and `ps` list it while it lives.

Frames (both directions): 9-byte header `>BII` = type, connection id, payload length; then the payload.
The https transport later carries the same frames over one streaming request (`frostline serve` needs that one endpoint).
"""
import hashlib
import json
import os
import re
import select
import socket
import struct
import sys
import threading
import time
from pathlib import Path

from frostline_errors import Step

CLIENT_INSTALL = 'on the laptop, run `ssh YOU@BOX frostline connect YOU@BOX | sh` (a team box: run the install line `sudo frostline team add NAME` prints)'   # dj-field B1


PROTO = 1
HELLO, OPEN, OPENED, FAIL, DATA, EOF, CLOSE, PING, PONG, EVENT, BYE = range(1, 12)
HDR = struct.Struct('>BII')
MAX_PAYLOAD = 256 * 1024
CHUNK = 64 * 1024
QUEUE_CAP = 64 * 1024 * 1024   # bytes waiting to be written, summed over ALL connections of one forward (review 8 M2)
MAX_OPEN = 128                 # open plus pending connections of one forward (a packager holds fewer than 10)
OPEN_RATE, OPEN_BURST = 50, 100   # new connections per second, and the burst allowed on top
ARM_TTL_S = 120
IF_OWN = 'own'                 # spec['localhost'] of a forward without --localhost: at the app's localhost:PORT too, when the app has a localhost of its own
IDLE_S = 75                    # no frame at all from the laptop for this long: the channel is dead (it pings every 15 s)
ID_RE = __import__('re').compile(r'^[a-z0-9][a-z0-9-]{0,31}\Z')      # I2 (review 13): \Z, so a trailing newline is not an id
NAME_RE = __import__('re').compile(r'^(?=.{1,253}\Z)[A-Za-z0-9]([A-Za-z0-9-]{0,62})(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}))*\Z')


# ------------------------------------------------------------------------------------------------------------- frames
class Mux:
    """frames over a pair of byte streams; send() is safe from any thread"""
    def __init__(self, rfile, wfile):
        self.r, self.w, self.lock, self.last_rx = rfile, wfile, threading.Lock(), time.time()

    def send(self, typ, conn=0, payload=b''):
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload).encode()
        with self.lock:
            self.w.write(HDR.pack(typ, conn, len(payload)) + payload)
            self.w.flush()

    def _read(self, n):
        buf = b''
        while len(buf) < n:
            d = self.r.read(n - len(buf))
            if not d:
                return None
            buf += d
        return buf

    def recv(self):
        """(type, conn, payload) or None at end of stream or on a malformed frame"""
        h = self._read(HDR.size)
        if h is None:
            return None
        typ, conn, n = HDR.unpack(h)
        if n > MAX_PAYLOAD:
            return None
        p = self._read(n) if n else b''
        if p is None:
            return None
        self.last_rx = time.time()
        return typ, conn, p


class Budget:
    """what one forward may hold at a time (review 8 M2): queued bytes over all its connections, and new connections per
    second (a token bucket). Shared by the forward's pipes."""
    def __init__(self, cap=QUEUE_CAP, rate=OPEN_RATE, burst=OPEN_BURST):
        self.cap, self.rate, self.burst = cap, rate, burst
        self.queued, self.tokens, self.at, self.lock = 0, float(burst), time.monotonic(), threading.Lock()

    def add(self, n):
        """count n queued bytes (n < 0: written); True while the forward is within its cap"""
        with self.lock:
            self.queued += n
            return self.queued <= self.cap

    def may_open(self):
        with self.lock:
            now = time.monotonic()
            self.tokens = min(float(self.burst), self.tokens + (now - self.at) * self.rate)
            self.at = now
            if self.tokens < 1:
                return False
            self.tokens -= 1
            return True


class Pipe:
    """one carried TCP connection: socket -> DATA frames (a thread), frames -> socket (a queue and a thread)"""
    def __init__(self, mux, cid, sock, on_done, budget=None):
        self.mux, self.id, self.sock, self.on_done, self.budget = mux, cid, sock, on_done, budget
        self.q, self.qbytes, self.cv = [], 0, threading.Condition()
        self.rx_done = self.tx_done = self.closed = False
        self.bytes_in = self.bytes_out = 0

    def start(self):
        threading.Thread(target=self._from_sock, daemon=True).start()
        threading.Thread(target=self._to_sock, daemon=True).start()

    def _from_sock(self):
        try:
            while True:
                d = self.sock.recv(CHUNK)
                if not d:
                    break
                self.bytes_out += len(d)
                self.mux.send(DATA, self.id, d)
            self.mux.send(EOF, self.id)
        except (OSError, ValueError):
            try:
                self.mux.send(CLOSE, self.id)
            except (OSError, ValueError):
                pass
            self.close()
        self.rx_done = True
        self._maybe_done()

    def _to_sock(self):
        while True:
            with self.cv:
                while not self.q and not self.closed:
                    self.cv.wait()
                if self.closed and not self.q:
                    break
                d = self.q.pop(0)
                self.qbytes -= len(d or b'')
            if d and self.budget:
                self.budget.add(-len(d))
            if d is None:   # the other side finished sending
                try:
                    self.sock.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                break
            try:
                self.sock.sendall(d)
                self.bytes_in += len(d)
            except OSError:
                try:
                    self.mux.send(CLOSE, self.id)
                except (OSError, ValueError):
                    pass
                self.close()
                break
        self.tx_done = True
        self._maybe_done()

    def feed(self, data):
        """bytes (or None = end of data) from the other end"""
        with self.cv:
            if self.closed:
                return
            self.q.append(data)
            self.qbytes += len(data or b'')
            over = not self.budget.add(len(data or b'')) if self.budget else self.qbytes > QUEUE_CAP
            self.cv.notify()
        if over:
            try:
                self.mux.send(CLOSE, self.id)
            except (OSError, ValueError):
                pass
            self.close()

    def close(self):
        with self.cv:
            if self.closed:
                return
            self.closed = True
            if self.budget and self.qbytes:
                self.budget.add(-self.qbytes)
            self.q[:], self.qbytes = [], 0
            self.cv.notify()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        self.on_done(self)

    def _maybe_done(self):
        if self.rx_done and self.tx_done and not self.closed:
            self.close()


# ------------------------------------------------------------------------------------------- who is the peer (kernel)
def peer_socket(conn, lport=None, destination: str | None = None):
    """{'uid', 'inode', 'cgroup_id'} of the socket at the other end of an accepted loopback TCP connection, from the
    kernel (sock_diag, exact 4-tuple; needs no privilege), or None when the kernel does not answer. cgroup_id is the id
    of the cgroup the peer socket was created in (INET_DIAG_CGROUP_ID): the inode number of its /sys/fs/cgroup folder."""
    try:
        lhost, here = conn.getsockname()[:2]
        lhost = destination or lhost
        lport = lport or here      # a redirected low port: the peer's own socket names the port it asked for
        rhost, rport = conn.getpeername()[:2]
        nl = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW | socket.SOCK_CLOEXEC, 4)   # NETLINK_SOCK_DIAG
    except OSError:
        return None
    try:
        nl.settimeout(2)
        req = struct.pack('=BBBxI', socket.AF_INET, socket.IPPROTO_TCP, 0, 0xffffffff)
        sockid = (struct.pack('!HH', rport, lport) + socket.inet_aton(rhost) + b'\0' * 12 + socket.inet_aton(lhost) + b'\0' * 12
                  + struct.pack('=III', 0, 0xffffffff, 0xffffffff))
        nl.send(struct.pack('=IHHII', 16 + len(req) + len(sockid), 20, 1, 1, 0) + req + sockid)   # SOCK_DIAG_BY_FAMILY, NLM_F_REQUEST
        data = nl.recv(65536)
    except OSError:
        return None
    finally:
        nl.close()
    return parse_diag(data)


def parse_diag(data):
    if len(data) < 16 + 72:
        return None
    n, typ = struct.unpack_from('=IH', data, 0)
    if typ != 20:
        return None
    uid, inode = struct.unpack_from('=II', data, 16 + 64)
    out, off, end = {'uid': uid, 'inode': inode, 'cgroup_id': None}, 16 + 72, min(n, len(data))
    while off + 4 <= end:
        alen, atype = struct.unpack_from('=HH', data, off)
        if alen < 4:
            break
        if atype == 21 and alen >= 12:   # INET_DIAG_CGROUP_ID
            out['cgroup_id'] = struct.unpack_from('=Q', data, off + 4)[0]
        off += (alen + 3) & ~3
    return out


def cgroup_id(path):
    """the kernel's id of a cgroup folder (cgroup v2: its inode number), or None"""
    try:
        return os.stat(path).st_ino
    except OSError:
        return None


def unit_cgroup(unit, uid=None):
    """the cgroup folder of a device's app unit under this user's systemd manager"""
    uid = os.getuid() if uid is None else uid
    app = '/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service/app.slice' % (uid, uid)
    for p in (f'{app}/app-frostline.slice/{unit}', f'{app}/{unit}'):   # launch.py DEVICE_SLICE, then a unit an older kit launched
        if os.path.isdir(p):
            return p
    try:
        import subprocess
        cg = subprocess.run(['systemctl', '--user', 'show', unit, '-p', 'ControlGroup', '--value'], capture_output=True,
                            text=True, timeout=10).stdout.strip()
        return '/sys/fs/cgroup' + cg if cg and os.path.isdir('/sys/fs/cgroup' + cg) else None
    except (OSError, ValueError, __import__('subprocess').TimeoutExpired):
        return None


# -------------------------------------------------------------------------------------------------- addresses, state
def listener_holder(addr, port):
    """the uid that holds a listening TCP socket on addr:port (or on every address of that port), from the kernel
    (sock_diag dump of listeners on the port), or None"""
    try:
        nl = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW | socket.SOCK_CLOEXEC, 4)
    except OSError:
        return None
    try:
        nl.settimeout(2)
        req = struct.pack('=BBBxI', socket.AF_INET, socket.IPPROTO_TCP, 0, 1 << 10)   # TCP_LISTEN
        sockid = struct.pack('!HH', port, 0) + b'\0' * 32 + struct.pack('=III', 0, 0xffffffff, 0xffffffff)
        nl.send(struct.pack('=IHHII', 16 + len(req) + len(sockid), 20, 0x301, 1, 0) + req + sockid)   # NLM_F_REQUEST|NLM_F_DUMP
        want, anyaddr = socket.inet_aton(addr), b'\0' * 4
        for _ in range(64):
            data = nl.recv(65536)
            off = 0
            while off + 16 <= len(data):
                n, typ = struct.unpack_from('=IH', data, off)
                if typ == 3 or n < 16:      # NLMSG_DONE
                    return None
                if typ == 20 and n >= 16 + 72:
                    sport, = struct.unpack_from('!H', data, off + 16 + 4)
                    src = data[off + 16 + 8:off + 16 + 12]
                    if sport == port and src in (want, anyaddr):
                        return struct.unpack_from('=I', data, off + 16 + 64)[0]
                off += (n + 3) & ~3
    except OSError:
        return None
    finally:
        nl.close()
    return None


def _user_name(uid):
    try:
        import pwd
        return pwd.getpwuid(uid).pw_name
    except (KeyError, ImportError):
        return None


def device_address(net: int, uid: int, device: str | None, salt: int = 0) -> str:
    """the device's own loopback address: 127.(100+net).x.(1-254), net being the account's own range (team.json; 0 on a box of one
    account), x and the last octet a hash of the account's uid and the device's name. The same for every session of that device.
    Device addresses are forward-only (review 13 I5): the whole range carries the forward guard (frostline_forward_lease), so only a
    live forward lease's own listener, on the exact address and port its lease admits, may receive connections there. Nothing else
    may bind in 127.(100-199).0.0/16: a later feature that needs a listener there must take a lease, not this address alone. Two members'
    ranges never overlap, so no name a member picks lands on another member's address; the Go core computes the same
    (adapters/hostfacts.Forwards.Address) and the namespace service computes it itself for a lease."""
    h = hashlib.sha256(('%d\0%s\0%d' % (uid, device or '', salt)).encode()).digest()
    return '127.%d.%d.%d' % (100 + net, h[1], 1 + h[2] % 254)


def account_net(record: str = '/etc/frostline/userns.json') -> int:
    """this account's forward range, from the record the namespace service wrote for it (0 when there is none: a box of one account)"""
    try:
        with open(record) as f:
            net = json.load(f).get('net', 0)
        return net if isinstance(net, int) and 0 <= net < 99 else 0
    except (OSError, ValueError, AttributeError):
        return 0


def listing(fdir, *, sweep=True, stopped=None, report_dead: bool = False, session: str | None = None):
    """the live forwards recorded in a device's forward folder (dead agents' files are removed). `stopped`, when given,
    collects the forwards that ended without being removed (review 10: `status` says the forward ended and why)."""
    out = []
    try:
        names = sorted(os.listdir(fdir))
    except OSError:
        return out
    for n in names:
        if not n.endswith('.json'):
            continue
        p = os.path.join(fdir, n)
        d = None
        if n.endswith(ENDED):
            try:
                with open(p) as f:
                    d = json.loads(f.read())
                old = (time.time() - float(d['ended_at']) > ENDED_KEEP_S
                       and (not session or d.get('session') != session))
            except (OSError, ValueError, KeyError, TypeError):
                d, old = None, True
            if old:
                if sweep:
                    try:
                        os.unlink(p)
                    except OSError:
                        pass
            elif stopped is not None and isinstance(d, dict):
                stopped.append({k: d.get(k) for k in ('id', 'reach', 'name', 'why', 'ended_at', 'session')})
            continue
        try:
            with open(p) as f:
                d = json.loads(f.read())
            alive = _pid_start(int(d['pid'])) == str(d.get('pid_start'))
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            alive = False
        if not alive:
            if sweep:
                try:
                    os.unlink(p)
                except OSError:
                    pass
            if (sweep or report_dead) and stopped is not None and isinstance(d, dict) and d.get('id') and d.get('reach'):
                stopped.append(dict(id=d['id'], reach=d['reach'], name=d.get('name'), why='the forward agent exited', ended_at=None))
            continue
        out.append({k: d.get(k) for k in ('id', 'address', 'port', 'name', 'name_mapped', 'name_why', 'reach', 'session', 'since', 'connections',
                                           'open', 'refused', 'limited', 'bytes_to_device', 'bytes_from_device', 'pid',
                                           'localhost_mapped', 'localhost_why', 'target_health', 'target_checked_at')})
    return out


ENDED = '.ended.json'
ENDED_KEEP_S = 3600


def mark_ended(fdir, fid, why):
    """the supervisor's note (as the service user) that forward FID ended unexpectedly: its record becomes FID.ended.json
    with the reason. Refused while the forward's agent still runs."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', fid or ''):
        return 'bad id'
    p = os.path.join(str(fdir), fid + '.json')
    try:
        with open(p) as f:
            d = json.loads(f.read())
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    try:
        if d.get('pid') and _pid_start(int(d['pid'])) == str(d.get('pid_start')):
            return 'alive'
    except (TypeError, ValueError):
        pass
    return record_ended(fdir, fid, d, why)


def record_ended(fdir: str | os.PathLike[str], fid: str, row: dict, why: str) -> str | None:
    rec = {'id': fid, 'reach': row.get('reach'), 'name': row.get('name'), 'session': row.get('session'),
           'why': str(why)[:300], 'ended_at': round(time.time(), 1)}
    tmp = os.path.join(str(fdir), '.%s.ended.tmp' % fid)
    try:
        with open(tmp, 'w') as f:
            f.write(json.dumps(rec))
        os.replace(tmp, os.path.join(str(fdir), fid + ENDED))
    except OSError:
        return 'unwritable'
    try:
        os.unlink(os.path.join(str(fdir), fid + '.json'))
    except OSError:
        pass
    return None


def failure_indicators(fdir: str | os.PathLike[str], session: str | None = None) -> list[str]:
    ended: list[dict] = []
    active = listing(fdir, stopped=ended, session=session, sweep=False)
    active_ids = {row['id'] for row in active}
    rows = [row for row in active if row.get('target_health') == 'unreachable']
    rows.extend(row for row in ended if row['id'] not in active_ids)
    return sorted({f"forward-down: {row.get('name') or row['id']}" for row in rows
                   if not session or row.get('session') == session})


def _pid_start(pid):
    try:
        with open('/proc/%d/stat' % pid) as f:
            fields = f.read().rsplit(')', 1)[1].split()
            return fields[19] if fields[0] not in ('Z', 'X') else None
    except (OSError, IndexError):
        return None


def repair_names(prefix, fdir):
    """Restore the device's daemon socket after the last named agent has stopped."""
    import frostline_fwdnames as FN
    if not os.path.lexists(os.path.join(prefix, 'var', 'run', FN.REAL)):
        return None
    named = any(f.get('name') for f in listing(fdir, sweep=False))
    return FN.repair(prefix, os.path.join(str(fdir), 'names.lock'), named_alive=named)


class LeaseRefused(Exception):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def lease(spec: dict, device: str | None) -> tuple[socket.socket, socket.socket]:
    """(listener socket, control socket) from the namespace service: the address is the service's own computation from this account's
    uid and the device, the listener carries the root-only mark, and its rules exist only after the agent asks for them (`R`)."""
    import frostline_nsproto as proto
    try:
        sock = proto.connect(timeout=30)
    except proto.ProtocolError as exc:
        raise LeaseRefused('forward-firewall', str(exc)) from exc
    try:
        proto.send_request(sock, {'v': proto.PROTOCOL, 'op': 'forward.lease', 'device': device, 'id': spec['id'], 'port': int(spec['port']),
                                  'name': spec.get('name'), 'localhost': bool(spec.get('localhost'))})
        reply, fds = proto.recv_frame(sock, want_fds=True)
    except (OSError, EOFError, proto.ProtocolError) as exc:
        sock.close()
        raise LeaseRefused('forward-firewall', 'the namespace service did not answer: %s' % exc) from exc
    if not reply.get('ok') or len(fds) != 1:
        for fd in fds:
            os.close(fd)
        sock.close()
        raise LeaseRefused(str(reply.get('kind') or reply.get('code') or 'forward-firewall'), str(reply.get('err', 'refused')))
    sock.settimeout(None)
    return socket.socket(fileno=fds[0]), sock


# -------------------------------------------------------------------------------------------------------------- agent
class Agent:
    def __init__(self, spec, session_fn, fdir, state_root, device, rfile, wfile, owner_ok=None):
        self.spec, self.session_fn, self.fdir, self.device = spec, session_fn, Path(fdir), device
        self.control = None        # the lease's control channel to the namespace service
        self.owner_ok = owner_ok   # team boxes: is the device (still) the caller's? asked for every new session (review 8 H1)
        self.budget = Budget()
        self.limited = {}          # why -> count of connections refused by a limit (review 8 M2)
        self.state_root = str(state_root)
        self.mux = Mux(rfile, wfile)
        self.pipes, self.pending, self.lock = {}, {}, threading.Lock()
        self.next_id = 1
        self.state_lock = threading.Lock()
        self.stats = {'connections': 0, 'refused': 0, 'limited': 0, 'bytes_to_device': 0, 'bytes_from_device': 0}
        self.session = None      # the live session admitted now: {'id', 'unit', 'cgroup', 'cgroup_id'}
        self.granted_session = None
        self.arm_deadline = time.monotonic() + ARM_TTL_S
        self.stop = threading.Event()
        self.why = None
        self.listener = None
        self.address = None
        self.hello_sent = False
        self.refused_log = {}    # (uid, cgroup id) -> count, reported once per peer and then as counts
        self.hook = None         # the device DNS hook when this agent holds it (frostline_fwdnames.NameHook)
        self.hook_prefix = None
        self.name_state = None   # (mapped, why) as last told to the laptop
        self.local_control = None
        self.localhost_mapped = False
        self.localhost_why = None
        self.target_health = 'unknown'
        self.target_checked_at = None
        self.redirected = False  # port below 1024: an nft rule sends ADDR:PORT to our listener on a high port (review 9 N3)
        self.note = None
        self.hook_limits = 0

    # ---- setup
    def bind(self):
        port = int(self.spec['port'])
        mine = any(f.get('port') == port and f.get('address') == device_address(account_net(), os.getuid(), self.device) for f in listing(self.fdir))
        if mine:
            return ('exists', 'this device already forwards port %d' % port, Step('net', 'status', hint='end that forward first: net forward --end'))
        try:   # the namespace service (root) computes the address, binds the marked listener and keeps the rules; see frostline_fwlease
            self.listener, control = lease(self.spec, self.device)
        except LeaseRefused as exc:
            return (exc.kind, str(exc), Step('net', 'status'))
        self.address, target = self.listener.getsockname()
        self.redirected = port != target
        self.control = control
        try:
            control.settimeout(25)
            control.sendall(b'R')
            with control.makefile('r') as reply:
                answer = json.loads(reply.readline(2048))
            if answer:
                return (answer['kind'], answer['message'], Step('net', 'status'))
            control.settimeout(None)
            if self.spec.get('localhost'):
                self.local_control = control
        except (OSError, ValueError):
            return ('forward-firewall', 'the namespace service did not confirm the lease', 'frostline net status')
        uid = listener_holder(self.address, port)   # review 9 I3: nothing of theirs gets the device's connections
        if uid is not None:
            self.note = ('port %d at %s is also bound by a process of %s (uid %d): your device\'s connections to it go to '
                         'your forward, not to that process' % (port, self.address, _user_name(uid) or 'an unknown user', uid))
        return None

    def lease_tick(self) -> None:
        """the lease ends with the service's side of the control channel: a service that stopped, or rules it took away"""
        control = self.control
        if control is None or self.stop.is_set():
            return
        try:
            if select.select([control], [], [], 0)[0] and control.recv(1, socket.MSG_PEEK) == b'':
                self.why = 'lease-ended'
                self.stop.set()
        except OSError:
            self.why = 'lease-ended'
            self.stop.set()

    def refresh_session(self):
        if self.granted_session is None and time.monotonic() >= self.arm_deadline:
            self.why = 'arm-timeout'
            self.stop.set()
            return
        try:
            s = self.session_fn()
        except Exception:   # noqa: BLE001  (a half-written session file must not end the forward)
            return
        if self.granted_session is not None and (not s or s.get('id') != self.granted_session):
            self.session = None
            self.why = 'session-changed' if s else 'down'
            self.stop.set()
            return
        if not s or not s.get('unit'):
            return
        first = self.granted_session is None
        if first and self.owner_ok is not None and not self.owner_ok():
            self.why = 'owner'
            self.stop.set()
            return
        if self.session is None or self.session.get('cgroup_id') is None:
            cg = unit_cgroup(s['unit'])
            self.session = {'id': s['id'], 'unit': s['unit'], 'cgroup': cg,
                            'cgroup_id': cgroup_id(cg) if cg else None, 'prefix': s.get('prefix'), 'variant': s.get('variant')}
        if first:
            self.granted_session = s['id']
            if self.hello_sent:
                self.event({'event': 'session', 'session': self.granted_session})
                self.write_state()

    def localhost_tick(self) -> None:
        control = self.local_control
        session = self.session or {}
        unit = session.get('unit')
        if control is None or not unit or not session.get('cgroup_id'):
            return
        if self.spec['localhost'] == IF_OWN and 'ownlocalhost' not in (session.get('variant') or '').split('+'):
            self.local_control = None   # the app's localhost is the box and stays so
            self.spec['localhost'] = False
            return
        retry = False
        try:
            control.sendall(unit.encode() + b'\n')
            with control.makefile('r') as reply:
                answer = json.loads(reply.readline(2048))
            self.localhost_mapped = not answer
            self.localhost_why = answer.get('message')
            retry = answer.get('kind') == 'forward-cgroup-pending'
        except (OSError, ValueError):
            self.localhost_why = 'the box supervisor did not attach localhost'
        finally:
            if not retry:
                self.local_control = None   # asked once; the channel stays open: lease_tick reads the service's end on it
        if self.hello_sent and not retry:
            self.event({'event': 'localhost', 'mapped': self.localhost_mapped, 'why': self.localhost_why})
            self.write_state()

    # ---- the name (lab 5 r17): this device, and only it, resolves spec['name'] to its forward address
    def names(self):
        return {str(f['name']).rstrip('.').lower(): f['address'] for f in listing(self.fdir) if f.get('name') and f.get('address')}

    def names_tick(self):
        """keep the device's DNS hook in while this forward has a name and the device is up. One forward of the device
        holds the hook and answers for all of them; when it goes, the next named forward takes it within a tick."""
        prefix = (self.session or {}).get('prefix')
        if not self.spec.get('name'):
            if prefix:   # review 9 N5: every forward of the device puts the daemon's socket back after a killed hook
                import frostline_fwdnames as FN
                FN.repair(prefix, self.fdir / 'names.lock', named_alive=bool(self.names()))
            return
        if self.hook is not None and (self.hook_prefix != prefix or not self.hook.installed()):
            self.hook.stop()     # another session's prefix, or the daemon made a new socket
            self.hook = None
        mapped, why = self.hook is not None, None
        if self.hook is None and prefix:
            import frostline_fwdnames as FN
            h = FN.NameHook(prefix, self.names, self.fdir / 'names.lock')
            why = h.start()
            if why is None:
                self.hook, self.hook_prefix, mapped = h, prefix, True
            elif why == 'busy':
                mapped, why = True, None     # another forward of this device holds the hook and reads our state file
        elif self.hook is None:
            why = 'no device is up'
        if (mapped, why) != self.name_state:
            self.name_state = (mapped, why)
            if self.hello_sent:
                self.event({'event': 'name', 'name': self.spec['name'], 'mapped': mapped, 'why': why})
                self.write_state()

    def event(self, obj):
        try:
            self.mux.send(EVENT, 0, obj)
        except (OSError, ValueError):
            self.stop.set()

    def write_state(self):
        with self.state_lock:
            live = list(self.pipes.values())
            d = dict(self.stats, id=self.spec['id'], address=self.address, port=int(self.spec['port']), name=self.spec.get('name'),
                     reach='%s:%d' % (self.address, int(self.spec['port'])), session=(self.session or {}).get('id'),
                     since=self.since, pid=os.getpid(), pid_start=_pid_start(os.getpid()), open=len(self.pipes))
            if self.spec.get('name'):
                d['name_mapped'] = bool(self.name_state and self.name_state[0])
                d['name_why'] = self.name_state[1] if self.name_state else None
                if self.hook is not None:
                    d['names_answered'] = self.hook.stats['answered']
                    d['names_limited'] = dict(self.hook.limits)
                    if self.hook.stats['limited'] != self.hook_limits and self.hello_sent:   # review 9 N4: the limit-hit line
                        self.hook_limits = self.hook.stats['limited']
                        self.event({'event': 'limit', 'what': 'name lookups', 'counts': dict(self.hook.limits)})
            if self.spec.get('localhost') is True or self.localhost_mapped or self.localhost_why:
                d.update(localhost_mapped=self.localhost_mapped, localhost_why=self.localhost_why)
            d.update(target_health=self.target_health, target_checked_at=self.target_checked_at)
            if self.redirected:
                d['redirected'] = True
                d['listen_port'] = self.listener.getsockname()[1]
            d['bytes_to_device'] += sum(p.bytes_in for p in live)
            d['bytes_from_device'] += sum(p.bytes_out for p in live)
            try:
                self.fdir.mkdir(parents=True, exist_ok=True, mode=0o700)
                tmp = self.fdir / ('.%s.tmp' % self.spec['id'])
                fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, 'w') as f:
                    f.write(json.dumps(d))
                os.replace(str(tmp), str(self.fdir / ('%s.json' % self.spec['id'])))
            except OSError:
                pass

    # ---- one connection from the box side
    def admit(self, conn):
        """None when the peer socket belongs to this device's live session, else the reason it is refused"""
        s = self.session
        if not s or not s.get('cgroup_id'):
            return 'no-device', None
        destination = None
        if self.localhost_mapped:
            try:
                original = conn.getsockopt(socket.SOL_IP, 80, 16)  # Linux SO_ORIGINAL_DST
                destination = socket.inet_ntoa(original[4:8])
            except OSError:
                pass
        peer = (peer_socket(conn, int(self.spec['port']), destination) if destination
                else peer_socket(conn, int(self.spec['port']) if self.redirected else None))
        if not peer or not peer.get('cgroup_id'):
            return 'unknown-peer', peer
        if peer['uid'] != os.getuid():
            return 'other-user', peer
        if peer['cgroup_id'] != s['cgroup_id'] or cgroup_id(s['cgroup']) != s['cgroup_id']:
            return 'other-cgroup', peer
        return None, peer

    def on_accept(self, conn):
        why, peer = self.admit(conn)
        if why:
            try:   # reset, not a clean close: nothing was read and nothing is said
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                conn.close()
            except OSError:
                pass
            self.stats['refused'] += 1
            key = (why, (peer or {}).get('uid'), (peer or {}).get('cgroup_id'))
            n = self.refused_log.get(key, 0) + 1
            self.refused_log[key] = n
            if n == 1 or n % 100 == 0:
                self.event({'event': 'refused', 'why': why, 'uid': (peer or {}).get('uid'), 'count': n})
            return
        with self.lock:
            busy = len(self.pipes) + len(self.pending)
        limit = 'too-many-open' if busy >= MAX_OPEN else None if self.budget.may_open() else 'too-fast'
        if limit:
            try:
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                conn.close()
            except OSError:
                pass
            self.stats['limited'] += 1
            n = self.limited[limit] = self.limited.get(limit, 0) + 1
            if n == 1 or n % 100 == 0:
                self.event({'event': 'limit', 'why': limit, 'count': n, 'max_open': MAX_OPEN, 'per_second': OPEN_RATE})
            return
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with self.lock:
            cid = self.next_id
            self.next_id += 1
            self.pending[cid] = conn
        self.stats['connections'] += 1
        self.mux.send(OPEN, cid, {'id': self.spec['id']})

    def pipe_done(self, p):
        with self.lock:
            self.pipes.pop(p.id, None)
        self.stats['bytes_to_device'] += p.bytes_in
        self.stats['bytes_from_device'] += p.bytes_out

    # ---- frames from the laptop
    def reader(self):
        while not self.stop.is_set():
            try:
                fr = self.mux.recv()
            except (OSError, ValueError):
                fr = None
            if fr is None:
                self.why = self.why or 'client-gone'
                self.stop.set()
                return
            typ, cid, payload = fr
            if typ == PING:
                try:
                    self.mux.send(PONG, 0, payload)
                except (OSError, ValueError):
                    self.stop.set()
            elif typ == OPENED:
                with self.lock:
                    conn = self.pending.pop(cid, None)
                    if conn is not None:
                        p = self.pipes[cid] = Pipe(self.mux, cid, conn, self.pipe_done, self.budget)
                if conn is not None:
                    self.target_health = 'reachable'
                    self.target_checked_at = time.time()
                    self.write_state()
                    p.start()
            elif typ == FAIL:
                with self.lock:
                    conn = self.pending.pop(cid, None)
                if conn is not None:
                    self.target_health = 'unreachable'
                    self.target_checked_at = time.time()
                    self.write_state()
                    try:
                        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                        conn.close()
                    except OSError:
                        pass
            elif typ in (DATA, EOF, CLOSE):
                p = self.pipes.get(cid)
                if p is not None:
                    if typ == DATA:
                        p.feed(payload)
                    elif typ == EOF:
                        p.feed(None)
                    else:
                        p.close()
            elif typ == BYE:
                self.why = 'removed'
                self.stop.set()
                return

    def run(self):
        self.since = round(time.time(), 1)
        self.refresh_session()
        if self.why == 'owner':
            self.mux.send(BYE, 0, {'ok': False, 'error': 'permission', 'message': 'device %s is up for another member: a forward goes '
                                   'only to your own device' % self.device, **Step('device', 'list', hint='who owns what').said(self.device)})
            return 1
        bad = self.bind()
        if bad:
            self.mux.send(BYE, 0, {'ok': False, 'error': bad[0], 'message': bad[1], **bad[2].said(self.device)})
            return 1
        self.localhost_tick()
        self.write_state()       # the name map is read from the state files, so ours exists before the hook goes in
        self.names_tick()
        self.write_state()
        self.mux.send(HELLO, 0, {'v': PROTO, 'ok': True, 'id': self.spec['id'], 'address': self.address, 'port': int(self.spec['port']),
                                 'name': self.spec.get('name'), 'name_mapped': bool(self.name_state and self.name_state[0]),
                                 'name_why': self.name_state[1] if self.name_state else None, 'device': self.device,
                                 'localhost_mapped': self.localhost_mapped, 'localhost_why': self.localhost_why,
                                 'session': (self.session or {}).get('id'), 'armed': not self.session, 'note': self.note})
        self.hello_sent = True
        threading.Thread(target=self.reader, daemon=True).start()
        last_state = time.time()
        try:
            while not self.stop.is_set():
                r, _, _ = select.select([self.listener], [], [], 0.5)
                if r:
                    try:
                        conn, _ = self.listener.accept()
                    except OSError:
                        continue
                    self.refresh_session()   # the device may have come up since the last look
                    self.localhost_tick()
                    self.lease_tick()
                    if self.stop.is_set():
                        conn.close()
                        break
                    try:
                        self.on_accept(conn)
                    except (OSError, ValueError):
                        self.stop.set()
                else:
                    self.refresh_session()
                self.localhost_tick()
                self.lease_tick()
                self.names_tick()
                now = time.time()
                if now - self.mux.last_rx > IDLE_S:
                    self.why = 'client-silent'
                    break
                if now - last_state > 2:
                    self.write_state()
                    last_state = now
        finally:
            if self.control is not None:
                self.control.close()
            if self.hook is not None:
                # review 9 N6: while another named forward of this device lives, the hook is left for it to take over
                # (lookups fail for at most one tick); the daemon never answers a mapped name in between
                me = self.spec['id']
                self.hook.stop(leave=any(f.get('name') and f.get('id') != me for f in listing(self.fdir)))
            try:
                self.listener.close()
            except OSError:
                pass
            for p in list(self.pipes.values()):
                p.close()
            for c in list(self.pending.values()):
                try:
                    c.close()
                except OSError:
                    pass
            if self.why in ('client-gone', 'client-silent'):
                record_ended(self.fdir, self.spec['id'], {
                    'name': self.spec.get('name'), 'reach': f'{self.address}:{self.spec["port"]}',
                    'session': self.granted_session,
                }, self.why)
            else:
                try:
                    os.unlink(str(self.fdir / ('%s.json' % self.spec['id'])))
                except OSError:
                    pass
            try:
                self.mux.send(BYE, 0, dict(self.stats, ok=True, reason=self.why or 'stopped'))
            except (OSError, ValueError):
                pass
        return 0


def check_spec(spec):
    """(error, message) or None for an agent spec from the laptop: {'id', 'port', 'name'?}"""
    if not isinstance(spec, dict) or not ID_RE.match(str(spec.get('id') or '')):
        return 'usage', 'a forward id is lower-case letters, digits and - (at most 32)'
    try:
        port = int(spec.get('port'))
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        return 'usage', 'a port is 1-65535'
    if spec.get('name') is not None and not NAME_RE.match(str(spec['name'])):
        return 'usage', 'not a host name: %r' % str(spec['name'])[:80]
    return None


def agent(spec, session_fn, fdir, state_root, device, rfile=None, wfile=None, owner_ok=None):
    """run one forward until the laptop end or the device goes away; returns the exit code"""
    rfile = rfile or sys.stdin.buffer
    wfile = wfile or sys.stdout.buffer
    bad = check_spec(spec)
    if bad:
        Mux(rfile, wfile).send(BYE, 0, {'ok': False, 'error': bad[0], 'message': bad[1]})
        return 2
    return Agent(spec, session_fn, fdir, state_root, device, rfile, wfile, owner_ok=owner_ok).run()
