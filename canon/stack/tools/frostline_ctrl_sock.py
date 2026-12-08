"""The CLI side of the device control socket. The server is the parked Go supervisor's (resident-worker ctrlserver.go,
same protocol and limits); the installed CLI owns session selection."""

import contextlib
import errno
import hashlib
import json
import math
import os
import select
import socket
import stat
import struct
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any, Never, Self, cast

MAX_REQUEST = 4 * 1024
MAX_RESPONSE = 8 * 1024 * 1024
MAX_ID = (1 << 53) - 1
MAX_PRESENT = (1 << 64) - 1
MAX_HOLD_MS = 10_000
MAX_COORD = 4096
MAX_NODES = 50_000
SO_PEERPIDFD = 77  # Linux 6.5, asm-generic/socket.h
_LENGTH = struct.Struct("!I")
_CREDENTIALS = struct.Struct("=iii")


class ProtocolError(ValueError):
    pass


class Unavailable(OSError):
    """There was no endpoint to dispatch to. The caller may use legacy IPC."""


class RemoteError(Exception):
    def __init__(
        self, code: str, message: str, data: dict[str, object] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.data = {} if data is None else data


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise ProtocolError(reason)


@contextlib.contextmanager
def directory_fd(path: str | Path) -> Generator[int, None, None]:
    """Anchor an absolute directory without resolving any symlink component."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("expected an absolute directory")
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def fd_path(fd: int) -> Path:
    return Path("/proc/self/fd") / str(fd)


@contextlib.contextmanager
def _endpoint(
    state: str | Path, session: str
) -> Generator[tuple[int, str, str], None, None]:
    dirname = "control-socket"
    with directory_fd(state) as parent:
        fd = os.open(dirname, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise PermissionError(
                    "control socket directory must be owned by the service user and mode 0700"
                )
            name = hashlib.sha256(session.encode()).hexdigest()[:24] + ".sock"
            address = str(fd_path(fd) / name)
            if len(os.fsencode(address)) > 107:
                raise ValueError("control socket address exceeds Linux sun_path")
            yield fd, name, address
        finally:
            os.close(fd)


def _peer(sock: socket.socket) -> tuple[int, int, int]:
    return _CREDENTIALS.unpack(
        sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDENTIALS.size)
    )


def _peer_pidfd(sock: socket.socket) -> int:
    return struct.unpack("=i", sock.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD, 4))[0]


def native_process(pid: int) -> bool:
    """Landlocked device processes inherit NoNewPrivs from the installed launcher."""
    try:
        with open(f"/proc/{pid:d}/status", "rb") as status:
            return any(line.split() == [b"NoNewPrivs:", b"0"] for line in status)
    except OSError:
        return False


def _verify_peer(
    sock: socket.socket, uid: int, *, pid: int | None = None, native: bool = False
) -> int:
    actual_pid, actual_uid, _ = _peer(sock)
    if actual_uid != uid or actual_pid <= 0 or (pid is not None and actual_pid != pid):
        raise PermissionError("control socket peer credentials did not match")
    if native:
        peer_fd = _peer_pidfd(sock)
        try:
            poller = select.poll()
            poller.register(peer_fd, select.POLLIN)
            if not native_process(actual_pid) or poller.poll(0):
                raise PermissionError("control socket requires a live native CLI peer")
        finally:
            os.close(peer_fd)
    return actual_pid


def _unique(fields: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(fields)
    _require(len(result) == len(fields), "duplicate JSON field")
    return result


def _invalid_constant(_token: str) -> Never:
    raise ProtocolError("non-finite JSON value")


def _finite_float(token: str) -> float:
    value = float(token)
    _require(math.isfinite(value), "non-finite JSON value")
    return value


def _encode(value: object, maximum: int) -> bytes:
    try:
        payload = json.dumps(
            value, ensure_ascii=True, allow_nan=False, separators=(",", ":")
        ).encode()
    except (ValueError, TypeError, RecursionError) as exc:
        raise ProtocolError("invalid JSON payload") from exc
    _require(0 < len(payload) <= maximum, "frame exceeds size limit")
    return _LENGTH.pack(len(payload)) + payload


def _remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("control socket deadline expired")
    return seconds


def _read(
    sock: socket.socket, size: int, deadline: float, *, eof: bool = False
) -> bytearray:
    data = bytearray(size)
    view = memoryview(data)
    while view:
        sock.settimeout(_remaining(deadline))
        got = sock.recv_into(view)
        if not got:
            if eof and len(view) == size:
                raise EOFError
            raise ProtocolError("incomplete control socket frame")
        view = view[got:]
    return data


def _receive(sock: socket.socket, maximum: int, deadline: float) -> object:
    (size,) = _LENGTH.unpack(_read(sock, _LENGTH.size, deadline, eof=True))
    _require(0 < size <= maximum, "frame exceeds size limit")
    return _decode(_read(sock, size, deadline))


def _decode(payload: bytes | bytearray) -> object:
    try:
        return json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_constant=_invalid_constant,
            parse_float=_finite_float,
        )
    except (ValueError, RecursionError) as exc:
        raise ProtocolError("invalid JSON payload") from exc


def _integer(value: object, lo: int, hi: int) -> bool:
    return type(value) is int and lo <= value <= hi


def _coord(value: float) -> bool:
    return type(value) in (int, float) and 0 <= value < MAX_COORD


def _request(request: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
    _require(
        type(request) is dict
        and request.keys() == {"jsonrpc", "id", "method", "params"}
        and request["jsonrpc"] == "2.0"
        and _integer(request["id"], 1, MAX_ID),
        "invalid request envelope",
    )
    method, params = request["method"], request["params"]
    _require(type(method) is str and type(params) is dict, "invalid method or params")
    if method == "ping":
        valid = not params
    elif method in ("tree", "look"):
        valid = params.keys() == {"all_nodes", "hit"} and all(
            type(x) is bool for x in params.values()
        )
    elif method == "tap":
        valid = (
            params.keys() == {"x", "y", "hold_ms"}
            and _coord(params["x"])
            and _coord(params["y"])
            and _integer(params["hold_ms"], 0, MAX_HOLD_MS)
        )
    elif method == "present_wait":
        valid = (
            params.keys() == {"after", "timeout_ms"}
            and _integer(params["after"], 0, MAX_PRESENT)
            and _integer(params["timeout_ms"], 1, 1000)
        )
    else:
        valid = False
    _require(valid, "unknown method or invalid params")
    return request["id"], method, params


def _result(method: str, result: dict[str, Any]) -> dict[str, Any]:
    _require(type(result) is dict, "invalid result")
    if method == "ping":
        _require(
            result.keys() == {"session"} and type(result["session"]) is str,
            "invalid ping result",
        )
    elif method == "present_wait":
        _require(
            result.keys() == {"count"}
            and (result["count"] is None or _integer(result["count"], 1, MAX_PRESENT)),
            "invalid present result",
        )
    elif method == "tap":
        _require(
            result.keys() == {"plan", "injector"}
            and _integer(result["plan"], 1, 2147483646)
            and type(result["injector"]) is str
            and 0 < len(result["injector"]) <= 64,
            "invalid tap result",
        )
    elif method in ("tree", "look"):
        nodes = result.get("nodes", [])
        _require(
            type(result.get("status")) is str
            and len(result["status"]) <= 64
            and type(nodes) is list
            and len(nodes) <= MAX_NODES
            and all(type(node) is dict for node in nodes),
            "invalid observer result",
        )
    return result


def _response(response: dict[str, Any], call_id: int, method: str) -> dict[str, Any]:
    _require(
        type(response) is dict
        and response.get("jsonrpc") == "2.0"
        and type(response.get("id")) is int
        and response["id"] == call_id,
        "invalid response envelope or ID",
    )
    if response.keys() == {"jsonrpc", "id", "result"}:
        return _result(method, response["result"])
    _require(response.keys() == {"jsonrpc", "id", "error"}, "invalid response envelope")
    error = response["error"]
    _require(
        type(error) is dict
        and error.keys() == {"code", "message", "data"}
        and type(error["code"]) is str
        and type(error["message"]) is str
        and type(error["data"]) is dict,
        "invalid error",
    )
    raise RemoteError(error["code"], error["message"], error["data"])


class Client:
    """Sequential request stream. On failure, a fresh connection needs a fresh call."""

    def __init__(
        self,
        state: str | Path,
        session: str,
        server_pid: int,
        *,
        server_uid: int | None = None,
        timeout: float = 0.5,
    ) -> None:
        self.state = state
        self.session = session
        if type(server_pid) is not int or server_pid <= 0:
            raise ValueError("expected a positive supervisor PID")
        self.pid = server_pid
        self.uid = os.geteuid() if server_uid is None else server_uid
        self.timeout = timeout
        self._conn = None
        self._id = 0

    def __enter__(self) -> Self:
        with contextlib.ExitStack() as resources:
            conn = resources.enter_context(
                socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            )
            conn.settimeout(self.timeout)
            try:
                with _endpoint(self.state, self.session) as (fd, name, address):
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if (
                        not stat.S_ISSOCK(info.st_mode)
                        or stat.S_IMODE(info.st_mode) != 0o600
                        or info.st_uid != self.uid
                    ):
                        raise PermissionError("untrusted control socket entry")
                    conn.connect(address)
            except FileNotFoundError:
                raise Unavailable("no control socket for this session") from None
            except ConnectionRefusedError as exc:
                if exc.errno != errno.ECONNREFUSED:
                    raise
                raise Unavailable("no listener for this session") from exc
            _verify_peer(conn, self.uid, pid=self.pid, native=True)
            self._conn = conn
            self._resources = resources.pop_all()
        return self

    def call(
        self, method: str, *, timeout: float = 22.0, **params: object
    ) -> dict[str, Any]:
        if self._conn is None:
            raise ProtocolError("control socket connection is closed")
        self._id += 1
        request = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        _request(request)
        encoded = _encode(request, MAX_REQUEST)
        deadline = time.monotonic() + timeout
        try:
            self._conn.settimeout(_remaining(deadline))
            self._conn.sendall(encoded)
            return _response(
                cast("dict[str, Any]", _receive(self._conn, MAX_RESPONSE, deadline)),
                self._id,
                method,
            )
        except (OSError, EOFError, ProtocolError):
            self.__exit__()
            raise

    def __exit__(self, *_exc: object) -> None:
        self._resources.close()
        self._conn = None
