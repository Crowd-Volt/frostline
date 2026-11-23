"""Host supervisor control transport. The installed CLI owns session selection."""
import contextlib
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import select
import socket
import stat
import struct
import threading
import time

MAX_REQUEST = 4 * 1024
MAX_RESPONSE = 8 * 1024 * 1024
MAX_ID = (1 << 53) - 1
MAX_PRESENT = (1 << 64) - 1
MAX_HOLD_MS = 10_000
MAX_COORD = 4096
MAX_CLIENTS = 8
MAX_PER_PEER = 5      # connections one authenticated process may hold at once (MAX_CLIENTS - 3 stay free for other callers)
MAX_WORK = 2          # observer and tap calls in flight on one device; the rest wait WORK_WAIT, then get a typed `busy`
WORK_WAIT = 3.0
CALL_BUDGET = 25.0    # the longest a dispatched call may hold its locks and mailbox searches (its shared deadline)
DRAIN_TIMEOUT = 3.0   # how long shutdown waits for calls in flight before it retires the generation's resources
MAX_NODES = 50_000
STALE_AGE = 30.0      # an endpoint younger than this is never reclaimed (bind and listen are two steps)
STALE_SCAN = 64       # entries examined, and
STALE_REMOVE = 16     # entries removed, per server start
IDLE_TIMEOUT = 5
SO_PEERPIDFD = 77  # Linux 6.5, asm-generic/socket.h
_LENGTH = struct.Struct('!I')
_CREDENTIALS = struct.Struct('=iii')


class ProtocolError(ValueError):
    pass


class Unavailable(OSError):
    """There was no endpoint to dispatch to. The caller may use legacy IPC."""


class RemoteError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.data = {} if data is None else data


def _require(ok, reason):
    if not ok:
        raise ProtocolError(reason)


@contextlib.contextmanager
def directory_fd(path):
    """Anchor an absolute directory without resolving any symlink component."""
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('expected an absolute directory')
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def fd_path(fd):
    return Path('/proc/self/fd') / str(fd)


@contextlib.contextmanager
def _endpoint(state, session, *, create=False):
    dirname = 'control-socket'
    with directory_fd(state) as parent:
        if create:
            try:
                os.mkdir(dirname, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
        fd = os.open(dirname, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise PermissionError('control socket directory must be owned by the service user and mode 0700')
            name = hashlib.sha256(session.encode()).hexdigest()[:24] + '.sock'
            address = str(fd_path(fd) / name)
            if len(os.fsencode(address)) > 107:
                raise ValueError('control socket address exceeds Linux sun_path')
            yield fd, name, address
        finally:
            os.close(fd)


def _peer(sock):
    return _CREDENTIALS.unpack(sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDENTIALS.size))


def _peer_pidfd(sock):
    return struct.unpack('=i', sock.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD, 4))[0]


def native_process(pid):
    """Landlocked device processes inherit NoNewPrivs from the installed launcher."""
    try:
        with open('/proc/%d/status' % pid, 'rb') as status:
            return any(line.split() == [b'NoNewPrivs:', b'0'] for line in status)
    except OSError:
        return False


def _verify_peer(sock, uid, *, pid=None, native=False):
    actual_pid, actual_uid, _ = _peer(sock)
    if actual_uid != uid or actual_pid <= 0 or (pid is not None and actual_pid != pid):
        raise PermissionError('control socket peer credentials did not match')
    if native:
        peer_fd = _peer_pidfd(sock)
        try:
            poller = select.poll()
            poller.register(peer_fd, select.POLLIN)
            if not native_process(actual_pid) or poller.poll(0):
                raise PermissionError('control socket requires a live native CLI peer')
        finally:
            os.close(peer_fd)
    return actual_pid


def _unique(fields):
    result = dict(fields)
    _require(len(result) == len(fields), 'duplicate JSON field')
    return result


def _invalid_constant(_token):
    raise ProtocolError('non-finite JSON value')


def _finite_float(token):
    value = float(token)
    _require(math.isfinite(value), 'non-finite JSON value')
    return value


def _encode(value, maximum):
    try:
        payload = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(',', ':')).encode()
    except (ValueError, TypeError, RecursionError) as exc:
        raise ProtocolError('invalid JSON payload') from exc
    _require(0 < len(payload) <= maximum, 'frame exceeds size limit')
    return _LENGTH.pack(len(payload)) + payload


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError('control socket deadline expired')
    return seconds


def _read(sock, size, deadline, *, eof=False):
    data = bytearray(size)
    view = memoryview(data)
    while view:
        sock.settimeout(_remaining(deadline))
        got = sock.recv_into(view)
        if not got:
            if eof and len(view) == size:
                raise EOFError
            raise ProtocolError('incomplete control socket frame')
        view = view[got:]
    return data


def _receive(sock, maximum, deadline):
    size, = _LENGTH.unpack(_read(sock, _LENGTH.size, deadline, eof=True))
    _require(0 < size <= maximum, 'frame exceeds size limit')
    return _decode(_read(sock, size, deadline))


def _decode(payload: bytes | bytearray) -> object:
    try:
        return json.loads(payload.decode('utf-8'), object_pairs_hook=_unique,
                          parse_constant=_invalid_constant, parse_float=_finite_float)
    except (ValueError, RecursionError) as exc:
        raise ProtocolError('invalid JSON payload') from exc


def _integer(value, lo, hi):
    return type(value) is int and lo <= value <= hi


def _coord(value):
    return type(value) in (int, float) and 0 <= value < MAX_COORD


def _request(request):
    _require(type(request) is dict and request.keys() == {'jsonrpc', 'id', 'method', 'params'}
             and request['jsonrpc'] == '2.0' and _integer(request['id'], 1, MAX_ID), 'invalid request envelope')
    method, params = request['method'], request['params']
    _require(type(method) is str and type(params) is dict, 'invalid method or params')
    if method == 'ping':
        valid = not params
    elif method in ('tree', 'look'):
        valid = params.keys() == {'all_nodes', 'hit'} and all(type(x) is bool for x in params.values())
    elif method == 'tap':
        valid = (params.keys() == {'x', 'y', 'hold_ms'} and _coord(params['x']) and _coord(params['y'])
                 and _integer(params['hold_ms'], 0, MAX_HOLD_MS))
    elif method == 'present_wait':
        valid = (params.keys() == {'after', 'timeout_ms'} and _integer(params['after'], 0, MAX_PRESENT)
                 and _integer(params['timeout_ms'], 1, 1000))
    else:
        valid = False
    _require(valid, 'unknown method or invalid params')
    return request['id'], method, params


def _result(method, result):
    _require(type(result) is dict, 'invalid result')
    if method == 'ping':
        _require(result.keys() == {'session'} and type(result['session']) is str, 'invalid ping result')
    elif method == 'present_wait':
        _require(result.keys() == {'count'} and (result['count'] is None or _integer(result['count'], 1, MAX_PRESENT)),
                 'invalid present result')
    elif method == 'tap':
        _require(result.keys() == {'plan', 'injector'} and _integer(result['plan'], 1, 2147483646)
                 and type(result['injector']) is str and 0 < len(result['injector']) <= 64, 'invalid tap result')
    elif method in ('tree', 'look'):
        nodes = result.get('nodes', [])
        _require(type(result.get('status')) is str and len(result['status']) <= 64 and type(nodes) is list
                 and len(nodes) <= MAX_NODES and all(type(node) is dict for node in nodes), 'invalid observer result')
    return result


def _response(response, call_id, method):
    _require(type(response) is dict and response.get('jsonrpc') == '2.0' and
             type(response.get('id')) is int and response['id'] == call_id, 'invalid response envelope or ID')
    if response.keys() == {'jsonrpc', 'id', 'result'}:
        return _result(method, response['result'])
    _require(response.keys() == {'jsonrpc', 'id', 'error'}, 'invalid response envelope')
    error = response['error']
    _require(type(error) is dict and error.keys() == {'code', 'message', 'data'} and type(error['code']) is str
             and type(error['message']) is str and type(error['data']) is dict, 'invalid error')
    raise RemoteError(error['code'], error['message'], error['data'])


class PresentEvents:
    """One-shot subscriptions coalesce to the most recent published count."""
    def __init__(self, sample):
        self._changed = threading.Condition()
        self._sample = sample
        self._count = None
        self._closed = False

    def publish(self, count):
        _require(_integer(count, 1, MAX_PRESENT), 'invalid present count')
        with self._changed:
            self._count = count
            self._changed.notify_all()

    def wait(self, after, timeout_ms):
        deadline = time.monotonic() + timeout_ms / 1000
        while True:
            sample = self._sample() if self._sample is not None else None
            with self._changed:
                if self._closed:
                    return None
                current = sample if self._sample is not None else self._count
                if current is not None and current != after:
                    return current
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._changed.wait(min(left, 0.01) if self._sample is not None else left)

    def close(self):
        with self._changed:
            self._closed = True
            self._changed.notify_all()


class Server:
    """One device's control endpoint.

    `dispatch(method, params, deadline, cancelled)` runs observer and tap calls. `deadline` is a time.monotonic() instant that
    covers every lock wait and mailbox search of the call; `cancelled()` turns true when the server is shutting down."""
    def __init__(self, state, session, dispatch, *, sample_present=None, peer_uid=None, idle_timeout=IDLE_TIMEOUT,
                 max_work=MAX_WORK, call_budget=CALL_BUDGET, drain_timeout=DRAIN_TIMEOUT):
        self.state = state
        self.session = session
        self.dispatch = dispatch
        self.events = PresentEvents(sample_present)
        self.peer_uid = os.geteuid() if peer_uid is None else peer_uid
        self.idle_timeout = idle_timeout
        self.call_budget = call_budget
        self.drain_timeout = drain_timeout
        self._work = threading.BoundedSemaphore(max_work)
        self._resources = contextlib.ExitStack()
        self._lock = threading.Lock()
        self._connections = {}       # conn -> peer pid
        self._threads = set()
        self._cancel = threading.Event()
        self._closed = False

    def __enter__(self):
        with contextlib.ExitStack() as resources:
            probe, peer = socket.socketpair()
            with probe, peer:
                # Check kernel support before publishing an endpoint.
                os.close(_peer_pidfd(probe))
            fd, name, address = resources.enter_context(_endpoint(self.state, self.session, create=True))
            self._reclaim_stale(fd, name)
            listener = resources.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
            listener.bind(address)  # EADDRINUSE leaves foreign entries untouched.
            node = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
            resources.callback(os.close, node)
            owned = os.fstat(node)
            if not stat.S_ISSOCK(owned.st_mode):
                raise PermissionError('control socket was replaced during startup')
            resources.callback(self._unlink, fd, name, owned)
            os.chmod(fd_path(node), 0o600)
            listener.listen(MAX_CLIENTS)
            listener.settimeout(0.1)
            self._listener = listener
            self._acceptor = threading.Thread(target=self._accept, name='frostline-control-accept', daemon=True)
            self._acceptor.start()
            self._resources = resources.pop_all()
        return self

    @staticmethod
    def _unlink(fd, name, owned):
        try:
            current = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if os.path.samestat(owned, current):
                os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            pass

    def _reclaim_stale(self, fd, own_name):
        """A supervisor that died hard (SIGKILL, the OOM killer) never ran its cleanup, and every session has its own name, so
        its endpoint stays forever. Remove ours that nothing listens on: only sockets of this service user, mode 0600, named like
        an endpoint, not the one being published, and older than STALE_AGE (bind and listen are two steps); liveness is the
        kernel's: a connection to a socket with no listener is refused. Foreign entries, links and anything else are left alone,
        and the pass is bounded."""
        examined = removed = 0
        try:
            names = sorted(os.listdir(fd_path(fd)))
        except OSError:
            return 0
        for name in names:
            if examined >= STALE_SCAN or removed >= STALE_REMOVE:
                break
            if name == own_name or len(name) != 29 or not name.endswith('.sock') or any(c not in '0123456789abcdef' for c in name[:24]):
                continue
            examined += 1
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600
                        or time.time() - max(info.st_mtime, info.st_ctime) < STALE_AGE):
                    continue
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.setblocking(False)
                    try:
                        probe.connect(str(fd_path(fd) / name))
                        continue                      # a listener answered: live
                    except ConnectionRefusedError:
                        pass                          # nobody listens: stale
                    except OSError:
                        continue                      # busy or unknown: not ours to judge
                self._unlink(fd, name, info)
                removed += 1
            except OSError:
                continue
        return removed

    def _accept(self):
        while not self._closed:
            try:
                conn, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            # Authenticate before anything is reserved: a peer that fails the credential, native-process and live-pidfd checks
            # costs the device a close() and nothing else (no slot, no thread).
            try:
                pid = _verify_peer(conn, self.peer_uid, native=True)
            except (OSError, PermissionError):
                conn.close()
                continue
            with self._lock:
                if (self._closed or len(self._connections) >= MAX_CLIENTS
                        or sum(1 for p in self._connections.values() if p == pid) >= MAX_PER_PEER):
                    conn.close()
                    continue
                self._connections[conn] = pid
                worker = threading.Thread(target=self._serve, args=(conn,), name='frostline-control-peer', daemon=True)
                self._threads.add(worker)
            worker.start()

    def _reply(self, call_id, method, params):
        reply = {'jsonrpc': '2.0', 'id': call_id}
        held = False
        try:
            if method == 'ping':
                result = {'session': self.session}
            elif method == 'present_wait':
                result = {'count': self.events.wait(**params)}
            else:
                # Observer and tap calls hold the device's input/text locks and mailbox searches: only MAX_WORK at a time per
                # device, the rest wait a bounded time and are told `busy` before anything was executed.
                if not self._work.acquire(timeout=WORK_WAIT):
                    raise RemoteError('busy', 'the device is serving other control calls; nothing was sent', {})
                held = True
                deadline = time.monotonic() + self.call_budget
                result = self.dispatch(method, params, deadline, self._cancel.is_set)
            reply['result'] = _result(method, result)
            return _encode(reply, MAX_RESPONSE)
        except RemoteError as exc:
            error = {'code': exc.code, 'message': str(exc), 'data': exc.data}
        except ProtocolError:
            error = {'code': 'internal', 'message': 'device reply exceeded the protocol limits', 'data': {}}
        except Exception:  # noqa: BLE001 - isolate an adapter error from other live clients
            error = {'code': 'internal', 'message': 'device dispatcher failed', 'data': {}}
        finally:
            if held:
                self._work.release()
        reply.pop('result', None)
        reply['error'] = error
        try:
            return _encode(reply, MAX_RESPONSE)
        except ProtocolError:
            reply['error'] = {'code': 'internal', 'message': 'device error exceeded the protocol limits', 'data': {}}
            return _encode(reply, MAX_RESPONSE)

    def _serve(self, conn):
        try:
            while not self._closed:
                call_id, method, params = _request(_receive(conn, MAX_REQUEST, time.monotonic() + self.idle_timeout))
                reply = self._reply(call_id, method, params)
                conn.settimeout(self.idle_timeout)
                conn.sendall(reply)
        except (OSError, EOFError, ProtocolError):
            pass
        finally:
            with self._lock:
                self._connections.pop(conn, None)
                self._threads.discard(threading.current_thread())
            conn.close()

    def __exit__(self, *_exc):
        with self._lock:
            self._closed = True
            self._cancel.set()
            for conn in self._connections:
                with contextlib.suppress(OSError):
                    conn.shutdown(socket.SHUT_RDWR)
            workers = list(self._threads)
        self.events.close()
        try:
            self._acceptor.join()
            # The callbacks in flight hold descriptors of the generation's frames directory: wait for them (bounded; they see
            # `cancelled` at their next lock wait or mailbox step) before the caller retires those resources.
            end = time.monotonic() + self.drain_timeout
            for worker in workers:
                worker.join(max(0.0, end - time.monotonic()))
        finally:
            self._resources.close()


class Client:
    """Sequential request stream. On failure, a fresh connection needs a fresh call."""
    def __init__(self, state, session, server_pid, *, server_uid=None, timeout=0.5):
        self.state = state
        self.session = session
        if type(server_pid) is not int or server_pid <= 0:
            raise ValueError('expected a positive supervisor PID')
        self.pid = server_pid
        self.uid = os.geteuid() if server_uid is None else server_uid
        self.timeout = timeout
        self._conn = None
        self._id = 0

    def __enter__(self):
        with contextlib.ExitStack() as resources:
            conn = resources.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
            conn.settimeout(self.timeout)
            try:
                with _endpoint(self.state, self.session) as (fd, name, address):
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if (not stat.S_ISSOCK(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                            or info.st_uid != self.uid):
                        raise PermissionError('untrusted control socket entry')
                    conn.connect(address)
            except FileNotFoundError:
                raise Unavailable('no control socket for this session') from None
            except ConnectionRefusedError as exc:
                if exc.errno != errno.ECONNREFUSED:
                    raise
                raise Unavailable('no listener for this session') from exc
            _verify_peer(conn, self.uid, pid=self.pid, native=True)
            self._conn = conn
            self._resources = resources.pop_all()
        return self

    def call(self, method, *, timeout=22.0, **params):
        if self._conn is None:
            raise ProtocolError('control socket connection is closed')
        self._id += 1
        request = {'jsonrpc': '2.0', 'id': self._id, 'method': method, 'params': params}
        _request(request)
        encoded = _encode(request, MAX_REQUEST)
        deadline = time.monotonic() + timeout
        try:
            self._conn.settimeout(_remaining(deadline))
            self._conn.sendall(encoded)
            return _response(_receive(self._conn, MAX_RESPONSE, deadline), self._id, method)
        except (OSError, EOFError, ProtocolError):
            self.__exit__()
            raise

    def __exit__(self, *_exc):
        self._resources.close()
        self._conn = None
