"""Host names for `frostline forward` (lab 5 r17): one device resolves NAME to its own forward address.

An app on a device asks the device's own DNS daemon (the per-device mDNSResponder build, Unix socket
PREFIX/var/run/mDNSResponder). Hosts files in the prefix are not read. So the name map sits on that socket:

  app --connect--> PREFIX/var/run/mDNSResponder   (this hook; the daemon's socket keeps living as mDNSResponder.fwd-real)
        requests for a mapped name: answered here with the device's forward address (A), "no such record" for the rest
        every other request: passed to the daemon unchanged, message by message, with its file descriptors

Only this device's prefix is touched, so other devices and other members keep the normal answer. The hook is put in by
the first forward of the device that has a name and taken out (one atomic rename back) when the last one goes, when the
agent ends or when a later agent finds a dead hook. A message that does not parse switches that connection to a plain
byte pipe: the hook can fail to map a name, it must never break the device's DNS.

Wire format (mDNSResponder dnssd_ipc.h): 28-byte header, big-endian: version, datalen, flags, op, 8 opaque bytes of
client context, reg_index; then datalen bytes. A request on its own connection gets its 4-byte error word on the same
socket; a request on a shared connection (after op 1) starts with a path string and carries a descriptor (SCM_RIGHTS on
its last byte) that the error word is written to. Answers are header + flags, interface, error, full name, type, class,
rdlen, rdata, ttl.
"""
import array
import errno
import fcntl
import json
import os
import select
import socket
import stat
import struct
import threading
import time

HDR = struct.Struct('>IIII8sI')
OP_CONNECTION, OP_QUERY, OP_ADDRINFO, OP_CANCEL = 1, 8, 15, 63
REPLY_QUERY, REPLY_ADDRINFO = 68, 72
F_MORE, F_ADD = 0x1, 0x2
ERR_NOSUCHRECORD = -65554
T_A, T_AAAA = 1, 28
MAX_MSG = 1 << 20
REAL = 'mDNSResponder.fwd-real'
OURS = 'mDNSResponder.fwd-hook'
NAME = 'mDNSResponder'
TTL = 2
MAX_CONNS = 256      # client connections one hook serves at a time (review 9 N4); one more is closed at once
REQUEST_TIMEOUT_S = 5
MAX_MSG_FDS = 2      # descriptors one request may carry (the client library sends at most one)


def norm(name):
    return name.decode('utf-8', 'replace').rstrip('.').lower() if isinstance(name, (bytes, bytearray)) else str(name).rstrip('.').lower()


def cstr(buf, off):
    """(bytes, next offset) of a NUL-ended string, or (None, off)"""
    end = buf.find(b'\0', off)
    if end < 0:
        return None, off
    return bytes(buf[off:end]), end + 1


def parse_request(op, body, shared):
    """{'name', 'rrtype' | 'protocol', 'flags'} for a lookup request this hook understands, else None"""
    off = 0
    if shared:
        s, off = cstr(body, 0)
        if s is None:
            return None
    try:
        flags, _ifx = struct.unpack_from('>II', body, off)
        off += 8
        if op == OP_ADDRINFO:
            proto, = struct.unpack_from('>I', body, off)
            name, off = cstr(body, off + 4)
            return None if name is None else {'name': name, 'protocol': proto, 'flags': flags}
        if op == OP_QUERY:
            name, off = cstr(body, off)
            if name is None:
                return None
            rrtype, rrclass = struct.unpack_from('>HH', body, off)
            return {'name': name, 'rrtype': rrtype, 'rrclass': rrclass, 'flags': flags}
    except struct.error:
        return None
    return None


def reply(op, ctx, name, rrtype, addr, more=False):
    """one answer message: the A record when addr is given, else "no such record" for that type"""
    full = name.rstrip(b'.') + b'.'
    rdata = socket.inet_aton(addr) if addr else b''
    body = (struct.pack('>IIi', F_ADD | (F_MORE if more else 0), 0, 0 if addr else ERR_NOSUCHRECORD) + full + b'\0'
            + struct.pack('>HHH', rrtype, 1, len(rdata)) + rdata + struct.pack('>I', TTL if addr else 0))
    return HDR.pack(1, len(body), 0, op, ctx, 0) + body


def answers(op, ctx, req, addr):
    """the answer messages for a mapped name"""
    if op == OP_QUERY:
        if req.get('rrclass', 1) != 1:
            return [reply(REPLY_QUERY, ctx, req['name'], req['rrtype'], None)]
        return [reply(REPLY_QUERY, ctx, req['name'], req['rrtype'], addr if req['rrtype'] == T_A else None)]
    proto = req['protocol'] & 3 or 3
    out = []
    if proto & 1:
        out.append(reply(REPLY_ADDRINFO, ctx, req['name'], T_A, addr, more=bool(proto & 2)))
    if proto & 2:
        out.append(reply(REPLY_ADDRINFO, ctx, req['name'], T_AAAA, None))
    return out


class Reader:
    """exact reads from a Unix stream socket that keep the descriptors and where in the stream they arrived"""
    def __init__(self, sock):
        self.sock, self.buf, self.pos, self.fds = sock, bytearray(), 0, []   # pos: stream offset of buf[0]; fds: (end offset, fd)

    def fill(self, deadline=None):
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.sock], [], [], remaining)[0]:
                raise TimeoutError('incomplete DNS frame')
        data, anc, flags, _ = self.sock.recvmsg(65536, socket.CMSG_SPACE(4 * 8), socket.MSG_CMSG_CLOEXEC)   # the kernel closes what does not fit
        got = []
        for lvl, typ, cd in anc:
            if lvl == socket.SOL_SOCKET and typ == socket.SCM_RIGHTS:
                a = array.array('i')
                a.frombytes(cd[:len(cd) - len(cd) % a.itemsize])
                got += list(a)
        if flags & socket.MSG_CTRUNC or len(self.fds) + len(got) > MAX_MSG_FDS:
            for fd in got:
                _close(fd)
            self.close_fds()
            raise OSError(errno.EMSGSIZE, 'too many descriptors in a DNS frame')
        if not data:
            for fd in got:
                _close(fd)
            return False
        self.buf += data
        end = self.pos + len(self.buf)
        self.fds += [(end, fd) for fd in got]
        return True

    def take(self, n, deadline=None):
        while len(self.buf) < n:
            if not self.fill(deadline):
                return None
        out = bytes(self.buf[:n])
        del self.buf[:n]
        self.pos += n
        return out

    def fds_upto(self):
        """descriptors that arrived at or before the current position"""
        mine = [fd for end, fd in self.fds if end <= self.pos]
        self.fds = [(end, fd) for end, fd in self.fds if end > self.pos]
        return mine

    def rest(self):
        out, fds = bytes(self.buf), [fd for _, fd in self.fds]
        self.pos += len(self.buf)
        self.buf, self.fds = bytearray(), []
        return out, fds

    def close_fds(self):
        """review 9 N4: descriptors that arrived for a message that never completed are closed with the connection"""
        for _, fd in self.fds:
            _close(fd)
        self.fds = []


def _close(fd):
    try:
        os.close(fd)
    except OSError:
        pass


def send_with_fds(sock, data, fds):
    """the way the client library sends: all but the last byte plain, the descriptors on the last byte"""
    if not fds:
        sock.sendall(data)
        return
    if len(data) > 1:
        sock.sendall(data[:-1])
    sock.sendmsg([data[-1:]], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', fds).tobytes())])


class Conn:
    """one client connection: requests parsed and either answered here or passed to the daemon"""
    def __init__(self, hook, client):
        self.hook, self.c, self.d = hook, client, None
        self.wlock = threading.Lock()
        self.shared = False
        self.mine = set()        # client contexts of requests answered here (for cancel)
        self.dead = False

    def to_client(self, data):
        with self.wlock:
            self.c.sendall(data)

    def daemon(self):
        if self.d is None:
            self.d = self.hook.connect(REAL, timeout=None)
            threading.Thread(target=self.from_daemon, daemon=True).start()
        return self.d

    def from_daemon(self):
        """daemon -> client, whole messages only so answers written here never land inside one"""
        r = Reader(self.d)
        try:
            while True:
                w = r.take(4)
                if w is None:
                    break
                if w == b'\0\0\0\1':                      # a header (an error word is 0 or negative)
                    h = r.take(HDR.size - 4)
                    if h is None:
                        break
                    n = struct.unpack_from('>I', h, 0)[0]
                    if n > MAX_MSG:
                        self.to_client(w + h)
                        self.pipe_raw(r, self.c, self.wlock)
                        break
                    b = r.take(n)
                    if b is None:
                        break
                    self.hook.note('d2c', w + h, b)
                    self.to_client(w + h + b)
                else:
                    self.hook.note('d2c-word', w, b'')
                    self.to_client(w)
        except OSError:
            pass
        r.close_fds()
        self.close()

    @staticmethod
    def pipe_raw(reader, dst, lock=None):
        data, fds = reader.rest()
        try:
            while True:
                if data:
                    if lock:
                        with lock:
                            send_with_fds(dst, data, fds)
                    else:
                        send_with_fds(dst, data, fds)
                for fd in fds:
                    _close(fd)
                if not reader.fill():
                    return
                data, fds = reader.rest()
        except OSError:
            for fd in fds:
                _close(fd)

    def run(self):
        r = Reader(self.c)
        first = True
        try:
            while True:
                # Existing subscriptions may idle. Once a request starts, the same deadline covers its header and body.
                if not first and not r.buf and not r.fill():
                    break
                deadline = time.monotonic() + REQUEST_TIMEOUT_S
                h = r.take(HDR.size, deadline)
                first = False
                if h is None:
                    break
                ver, n, flags, op, ctx, _reg = HDR.unpack(h)
                if ver != 1 or n > MAX_MSG:
                    self.hook.note('raw', h, b'')
                    self.hook.stats['raw'] += 1
                    r.buf[:0] = h
                    r.pos -= len(h)
                    self.pipe_raw(r, self.daemon())
                    break
                body = r.take(n, deadline)
                if body is None:
                    break
                fds = r.fds_upto()
                self.hook.note('c2d', h, body, len(fds))
                req = parse_request(op, body, self.shared) if op in (OP_QUERY, OP_ADDRINFO) else None
                addr = self.hook.lookup(req['name']) if req else None
                if addr:   # review 9 N6: a mapped name is answered here in every form, it never reaches the daemon
                    self.answer(op, ctx, req, addr, fds)
                    continue
                if op == OP_CANCEL and ctx in self.mine:
                    self.mine.discard(ctx)
                    for fd in fds:
                        _close(fd)
                    continue
                if op == OP_CONNECTION:
                    self.shared = True
                try:
                    send_with_fds(self.daemon(), h + body, fds)
                finally:
                    for fd in fds:
                        _close(fd)
        except TimeoutError:
            self.hook.limit('request-timeout')
        except OSError as e:
            if e.errno == errno.EMSGSIZE:
                self.hook.limit('descriptors')
        r.close_fds()
        self.close()

    def answer(self, op, ctx, req, addr, fds):
        ok = struct.pack('>i', 0)
        self.hook.stats['answered'] += 1     # counted before the answer leaves, so a reader of the answer sees it counted
        self.hook.last = {'name': norm(req['name']), 'address': addr, 'at': round(time.time(), 1)}
        try:
            if self.shared:
                if fds:   # the error word goes to the request's descriptor; a request without one gets only the answer
                    try:
                        os.write(fds[0], ok)
                    except OSError:
                        pass
                self.mine.add(ctx)
                self.to_client(b''.join(answers(op, ctx, req, addr)))
            else:
                self.to_client(ok + b''.join(answers(op, ctx, req, addr)))
        finally:
            for fd in fds:   # review 9 N4: on a connection of its own too
                _close(fd)

    def close(self):
        with self.hook.count_lock:
            if self.dead:
                return
            self.dead = True
            self.hook.active -= 1
        for s in (self.c, self.d):
            if s is not None:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    s.close()
                except OSError:
                    pass


def _lstat(name, dirfd):
    try:
        return os.stat(name, dir_fd=dirfd, follow_symlinks=False)
    except OSError:
        return None


def _readlink(name, dirfd):
    try:
        return os.readlink(name, dir_fd=dirfd)
    except OSError:
        return None


def open_run_dir(prefix):
    """(descriptor of PREFIX/var/run, device number of the prefix, None) or (None, None, why).

    review 9 N2: device code can write its prefix, so the folder is reached from the prefix one component at a time
    without following a link (the one link the runtime itself makes, var -> private/var, is walked by hand), and every
    component must be a folder of this user on the prefix's own file system. Each device prefix is its own tmpfs
    (MEASURED 4.37.6), so a link or a move to another device's folder cannot pass."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        cur = os.open(str(prefix), flags)
    except OSError as e:
        return None, None, 'no device folder (%s)' % e.strerror
    top = os.fstat(cur)
    if top.st_uid != os.geteuid():
        os.close(cur)
        return None, None, 'the device folder is not this user\'s'
    comps, linked = ['var', 'run'], False
    try:
        while comps:
            c = comps.pop(0)
            try:
                nxt = os.open(c, flags, dir_fd=cur)
            except OSError as e:
                if c == 'var' and not linked and e.errno in (errno.ELOOP, errno.ENOTDIR) and _readlink(c, cur) == 'private/var':
                    comps = ['private', 'var'] + comps
                    linked = True
                    continue
                return None, None, 'the device DNS folder is not a plain folder of this device (%s at %s)' % (e.strerror, c)
            os.close(cur)
            cur = nxt
            st = os.fstat(cur)
            if st.st_dev != top.st_dev or st.st_uid != top.st_uid:
                return None, None, 'the device DNS folder is outside this device (%s)' % c
        out, cur = cur, None
        return out, top.st_dev, None
    except OSError as e:
        return None, None, 'no DNS daemon folder in the device (%s)' % e.strerror
    finally:
        if cur is not None:
            os.close(cur)


def connect_in(dirfd, dev, name, timeout=2):
    """a connection to the socket NAME in the folder dirfd. The name is opened without following a link and must be a
    socket on the device's own file system (review 9 N1/N2: the unguarded agent never connects where a link points)."""
    fd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dirfd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISSOCK(st.st_mode) or st.st_dev != dev:
            raise OSError(errno.ELOOP, 'not a socket of this device')
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        try:
            s.settimeout(timeout)
            s.connect('/proc/self/fd/%d' % fd)
            s.settimeout(None)
            return s
        except OSError:
            s.close()
            raise
    finally:
        os.close(fd)


def repair(prefix, lock_path, named_alive=False):
    """review 9 N5: a hook whose agent was killed leaves the device with no DNS (its dead socket at the daemon's path, the
    daemon at mDNSResponder.fwd-real). Any tick of the device (every forward agent, status, forward ls) calls this: with
    no live holder and no named forward left to take the hook over, the daemon's socket goes back in one rename.
    Returns 'repaired', 'stale-removed' or None (nothing to do, or a live forward owns it)."""
    dirfd, dev, why = open_run_dir(prefix)
    if why:
        return None
    lf = None
    try:
        r = _lstat(REAL, dirfd)
        if r is None:
            return None
        try:
            lf = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None                   # a live hook holds it
        if named_alive:
            return None                   # a named forward takes the hook over on its next tick, with no window (N6)
        def alive(name):
            try:
                connect_in(dirfd, dev, name).close()
                return True
            except OSError:
                return False
        if stat.S_ISSOCK(r.st_mode) and not alive(NAME) and alive(REAL):
            os.rename(REAL, NAME, src_dir_fd=dirfd, dst_dir_fd=dirfd)
            return 'repaired'
        os.unlink(REAL, dir_fd=dirfd)     # the daemon made a new socket since, or the kept one is dead too
        return 'stale-removed'
    except OSError:
        return None
    finally:
        if lf is not None:
            _close(lf)
        os.close(dirfd)


class NameHook:
    """the hook on one device prefix. names_fn() -> {name: address} is read for every lookup, so a forward that goes
    stops being answered at once.

    review 9 (N1, N2): device code can write the folder the hook works in. So the folder is reached without following a
    link (open_run_dir), nothing in it is ever changed by path (no chmod: the folder is the service user's alone, mode
    0700 MEASURED, and the device runs as that user), every name is used relative to the folder's descriptor with
    follow_symlinks=False, and a connection goes only to a socket on the device's own file system (connect_in)."""
    def __init__(self, prefix, names_fn, lock_path, log=None):
        self.prefix = str(prefix)
        self.names_fn, self.lock_path, self.log = names_fn, str(lock_path), log
        self.dirfd = self.lockfd = self.listener = self.dev = None
        self.our_ino = self.real_ino = None
        self.stats = {'answered': 0, 'raw': 0, 'connections': 0, 'limited': 0}
        self.limits = {}                 # why -> count (review 9 N4)
        self.count_lock = threading.Lock()
        self.active = 0
        self.last = None
        self.stopping = False

    def _p(self, name):
        return '/proc/self/fd/%d/%s' % (self.dirfd, name)   # short, whatever the prefix length (sun_path is 108 bytes)

    def connect(self, name, timeout=2):
        return connect_in(self.dirfd, self.dev, name, timeout)

    def limit(self, why):
        with self.count_lock:
            self.stats['limited'] += 1
            self.limits[why] = self.limits.get(why, 0) + 1

    def lookup(self, name):
        try:
            return (self.names_fn() or {}).get(norm(name))
        except Exception:   # noqa: BLE001  (a bad state file must not break a lookup: pass it on)
            return None

    def note(self, way, head, body, nfds=0):
        if self.log:
            try:
                with open(self.log, 'a') as f:
                    f.write(json.dumps({'t': round(time.time(), 3), 'way': way, 'head': head.hex(), 'body': body[:512].hex(),
                                        'len': len(body), 'fds': nfds}) + '\n')
            except OSError:
                pass

    def installed(self):
        """True while the device's socket path is this hook's listener"""
        st = _lstat(NAME, self.dirfd) if self.dirfd is not None else None
        return st is not None and self.our_ino is not None and st.st_ino == self.our_ino

    def start(self):
        """None when the hook is in, 'busy' when another forward of this device holds it, or the reason it could not go in"""
        self.dirfd, self.dev, why = open_run_dir(self.prefix)
        if why:
            return why
        try:
            lf = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        except OSError as e:
            os.close(self.dirfd)
            self.dirfd = None
            return 'could not hook the device DNS socket (%s)' % (e.strerror or e)
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(lf)
            os.close(self.dirfd)
            self.dirfd = None
            return 'busy'
        self.lockfd = lf
        try:
            why = self._install()
        except OSError as e:
            why = 'could not hook the device DNS socket (%s)' % (e.strerror or e)
        if why is not None:
            self.stop()   # nothing is held between tries
        return why

    def _install(self):
        kept = _lstat(REAL, self.dirfd)
        if kept is not None and not (stat.S_ISSOCK(kept.st_mode) and self._alive(REAL)):
            os.unlink(REAL, dir_fd=self.dirfd)   # left by a hook that died, and the daemon behind it is gone too
            kept = None
        if kept is None:
            st = _lstat(NAME, self.dirfd)
            if st is None or not stat.S_ISSOCK(st.st_mode) or not self._alive(NAME):
                return 'the device DNS daemon is not answering'
        # else: a hook left in place by a forward that went (or died) while the daemon lives on behind it. It is taken
        # over as it is: the dead socket at the daemon's path is replaced by ours in one rename, so there is no moment
        # in which a mapped name is answered by the daemon (review 9 N6).
        try:
            os.unlink(OURS, dir_fd=self.dirfd)
        except OSError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        try:
            s.bind(self._p(OURS))        # bind never follows a link at the last component (it fails on one)
            s.listen(64)
            ours = _lstat(OURS, self.dirfd)
            if ours is None or not stat.S_ISSOCK(ours.st_mode) or ours.st_dev != self.dev:
                return 'the device DNS folder changed under the hook'   # swapped for a link: nothing is done to it
            if kept is None:
                os.link(NAME, REAL, src_dir_fd=self.dirfd, dst_dir_fd=self.dirfd, follow_symlinks=False)
                kept = _lstat(REAL, self.dirfd)
                if kept is None or not stat.S_ISSOCK(kept.st_mode):
                    return 'the device DNS folder changed under the hook'
            self.our_ino, self.real_ino = ours.st_ino, kept.st_ino
            os.rename(OURS, NAME, src_dir_fd=self.dirfd, dst_dir_fd=self.dirfd)   # atomic: a lookup finds one or the other
        except BaseException:
            s.close()
            raise
        if not self.installed():
            s.close()
            return 'the device DNS folder changed under the hook'
        self.listener = s
        threading.Thread(target=self._accept, daemon=True).start()
        return None

    def _alive(self, name):
        try:
            self.connect(name).close()
            return True
        except OSError:
            return False

    def _accept(self):
        ls = self.listener
        while not self.stopping:
            try:
                c, _ = ls.accept()
            except OSError as e:
                if e.errno in (errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM) and not self.stopping:
                    self.limit('descriptors-exhausted')   # review 9 N4: the loop lives on; lookups work again once some close
                    time.sleep(0.2)
                    continue
                return
            with self.count_lock:
                over = self.active >= MAX_CONNS
                if not over:
                    self.active += 1
            if over:
                self.limit('connections')
                try:
                    c.close()
                except OSError:
                    pass
                continue
            self.stats['connections'] += 1
            try:
                threading.Thread(target=Conn(self, c).run, daemon=True).start()
            except RuntimeError:
                self.limit('threads')
                with self.count_lock:
                    self.active -= 1
                c.close()

    def stop(self, leave=False):
        """take the hook out: the daemon's socket is back at its path in one rename. leave=True (another named forward of
        this device is alive): nothing is renamed, the dead socket stays at the daemon's path until that forward takes
        the hook over on its next tick, so a mapped name is never answered by the daemon in between (review 9 N6);
        lookups fail for that moment. Only a mDNSResponder.fwd-real this hook made or took over is ever touched (N2)."""
        self.stopping = True
        if self.dirfd is not None:
            try:
                r = _lstat(REAL, self.dirfd)
                mine = r is not None and self.real_ino is not None and r.st_ino == self.real_ino
                if mine and self.installed():
                    if not leave:
                        os.rename(REAL, NAME, src_dir_fd=self.dirfd, dst_dir_fd=self.dirfd)
                elif mine:
                    os.unlink(REAL, dir_fd=self.dirfd)   # the daemon made a new socket at its path: the kept link is stale
            except OSError:
                pass
        if self.listener is not None:
            try:
                self.listener.shutdown(socket.SHUT_RDWR)   # wakes accept()
            except OSError:
                pass
            try:
                self.listener.close()
            except OSError:
                pass
            self.listener = None
        for fd in (self.lockfd, self.dirfd):
            if fd is not None:
                _close(fd)
        self.lockfd = self.dirfd = self.our_ino = self.real_ino = None
