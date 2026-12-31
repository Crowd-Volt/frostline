"""frostline_nsproto.py: the wire format of the namespace service (frostline_nsd.py) and its clients (frostline_launch.py).

One unix stream socket, `/run/frostline-nsd/nsd.sock` (made by the systemd socket unit, mode 0666: every account may connect, the
service learns who it is from the kernel, never from the message). A message is a 4-byte big-endian length and a JSON object of at
most 64 KiB (`MAX_FRAME`; a spawn request, which carries the caller's argv and environment, up to 256 KiB, `SPAWN_FRAME`); file descriptors
ride (SCM_RIGHTS) on the first message of a connection only.

Request   {"v": 1, "op": "<name>", ...fields}
Reply     {"ok": true, ...} or {"ok": false, "err": "<one line>", "code": "<class>"}

Operations of version 1 (frostline_nsd.OPS is the table; a new operation is one row there and one section in LAUNCHER.md):
  hello                                  who the service thinks you are, which kit it serves, whether your namespace is up
  ns.up      {state?}                    make (or find) the account's mount namespace; idempotent. The state folder is the
                                         account's own (~/.local/state/frostline by its passwd entry): naming another is refused
  ns.down    {uid?}                      forget the namespace (root may name a uid); processes inside keep it until they exit
  ns.selftest                            make a throwaway namespace and mount in it; the installer's check
  facts      {pid, ino, view?}           the cgroup, NoNewPrivs and ids of the asker's own task (named by its pidfs inode) that
                                         hidepid hides from it, with view its process, state, start and mount table too; the
                                         connection stays open for further facts requests, each read afresh (the core's facts
                                         connection)
             {tasks: [[pid, ino], ...], over: [path, ...]}
                                         the same of up to 64 tasks at once, for the core's check of hidden device threads: of
                                         each mount table only the rows that lie over these one or two folders, and `over` again
                                         as the mark of that
  mount      {argv}                      one of the three mount verbs, made inside the account's namespace (a launch's own folders)
  spawn      {kind, argv, env, cwd, stdout, stderr, nfds}
                                         start a process in the account's namespace, as the account. fds: stdin, stdout, stderr,
                                         then nfds more (the socket-activation fds, 3..). The connection is the process's handle:
                                         after {"ok": true, "pid": N} the service sends {"exit": CODE} or {"signal": N} when it ends;
                                         the client may send {"signal": N}; closing the connection kills the process.
                                         kind: core | enter | supervise | tree (what each one gets: LAUNCHER.md)
Extension point for the arbiter (tenancy P3): device slots are operations of the same table, held as leases on a connection
(`slot.acquire` replies when a slot is free and keeps it until the connection closes; the same pidfd rule the namespace
operations use frees a slot whose holder died); the service's peer classes decide who may ask.
"""

import contextlib
import json
import os
import socket
import struct
from typing import Any

PROTOCOL = 1
RUN_DIR = "/run/frostline-nsd"
SOCKET: str = RUN_DIR + "/nsd.sock"
ROOT_SOCKET: str = (
    RUN_DIR + "/root.sock"
)  # 0600, root only: the operations that change who is on the team and what the box gives each member
MAX_FRAME = 64 * 1024  # a message: what the docstring promises, on send and on receive
SPAWN_FRAME = (
    256 * 1024
)  # a spawn request carries the caller's argv and environment: the one request allowed past MAX_FRAME
MAX_FDS = 16  # descriptors a request may carry, but a core spawn (frostline_nsd.Spawn)
SCM_MAX_FD = 253  # the kernel's bound on one message: a core spawn carries its socket and every stored control channel
CHORE_RUNS = "a background job of its own, and one runs at a time"  # the end of the refusal of an account's second one: a build knows it
HEADER = struct.Struct(">I")


class ProtocolError(Exception):
    pass


def send_frame(
    sock: socket.socket, obj: dict[str, Any], fds: list[int] | None = None
) -> None:
    data = json.dumps(obj, separators=(",", ":")).encode()
    if len(data) > (SPAWN_FRAME if obj.get("op") == "spawn" else MAX_FRAME):
        raise ProtocolError("message too large")
    payload = HEADER.pack(len(data)) + data
    if fds:
        socket.send_fds(sock, [payload], fds)
    else:
        sock.sendall(payload)


def send_request(
    sock: socket.socket, obj: dict[str, Any], fds: list[int] | None = None
) -> None:
    """send_frame, for the first message of a call. The service may have answered and closed before it read anything (too many requests
    are open): that answer waits to be read, and it is the reason; "Broken pipe" is not. With no answer there the read says so."""
    with contextlib.suppress(BrokenPipeError):
        send_frame(sock, obj, fds)


def send_within(sock: socket.socket, obj: dict[str, Any], seconds: float) -> bool:
    """send_frame, bounded: False when the frame cannot go out in SECONDS (a caller that stopped reading) or the connection is gone.
    The worker treats False as the caller having left; a frame cut short leaves the connection unusable, so nothing else is sent on it.
    The socket's own timeout is put back."""
    old = sock.gettimeout()
    sock.settimeout(seconds)
    try:
        send_frame(sock, obj)
    except OSError:  # socket.timeout is an OSError
        return False
    finally:
        sock.settimeout(old)
    return True


def _read_exact(sock: socket.socket, n: int, got: bytes = b"") -> bytes:
    while len(got) < n:
        chunk = sock.recv(n - len(got))
        if not chunk:
            raise EOFError("connection closed")
        got += chunk
    return got


def recv_frame(
    sock: socket.socket,
    want_fds: bool = False,
    max_fds: int = MAX_FDS,
    spawn: bool = False,
) -> tuple[dict[str, Any], list[int]]:
    """One message (and the descriptors that came with its first bytes). EOFError on a closed connection. SPAWN: the message may be a
    spawn request, which may be up to SPAWN_FRAME; any other message past MAX_FRAME is refused once read."""
    fds: list[int] = []
    try:
        if want_fds:
            data, fds, _, _ = socket.recv_fds(sock, HEADER.size, max_fds)
            if not data:
                raise EOFError("connection closed")
            head = _read_exact(sock, HEADER.size, data)
        else:
            head = _read_exact(sock, HEADER.size)
        (size,) = HEADER.unpack(head)
        if size > (SPAWN_FRAME if spawn else MAX_FRAME):
            raise ProtocolError("message too large")
        body = _read_exact(sock, size)
        obj = json.loads(body.decode())
        if not isinstance(obj, dict):
            raise ProtocolError("a message is a JSON object")
        if size > MAX_FRAME and obj.get("op") != "spawn":
            raise ProtocolError("message too large")
    except (ValueError, UnicodeDecodeError, struct.error) as e:
        for fd in fds:
            os.close(fd)
        raise ProtocolError("malformed message") from e
    except BaseException:
        for fd in fds:
            os.close(fd)
        raise
    return obj, fds


def connect(path: str | None = None, timeout: float = 30.0) -> socket.socket:
    path = path or SOCKET
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(path)
    except OSError as e:
        sock.close()
        raise ProtocolError(
            f"the namespace service is not reachable at {path} ({e.strerror}); "
            "systemctl status frostline-nsd.socket (the installer starts it)"
        ) from e
    return sock


def call(
    op: str,
    fields: dict[str, object] | None = None,
    *,
    path: str | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """One request, one reply (no descriptors, no long-lived connection)."""
    with connect(path, timeout) as sock:
        send_request(sock, {"v": PROTOCOL, "op": op, **(fields or {})})
        reply, _ = recv_frame(sock)
        return reply
