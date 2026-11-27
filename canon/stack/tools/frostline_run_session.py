"""Bounded stdio transport for one Code Mode run's service process."""

import base64
import contextlib
import io
import math
import os
import re
import select
import signal
import stat
import sys
import threading
import time
from collections.abc import Buffer, Callable
from pathlib import Path
from types import ModuleType

import frostline_ctrl_sock as CTRL
from frostline_served import ORIGIN_ENV

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_PNG_BYTES = (
    64 * 1024 * 1024
)  # a 3x full-screen PNG is ~20 MB; bound the service and client anyway

VERBS = frozenset(
    (
        "tap",
        "tap-label",
        "type",
        "key",
        "swipe",
        "look",
        "screenshot",
        "wait-for",
        "wait-stable",
        "back",
    )
)


def _wait(fd: int, event: int, deadline: float | None) -> None:
    if deadline is None:
        return
    poller = select.poll()
    poller.register(fd, event)
    if not poller.poll(math.ceil(CTRL._remaining(deadline) * 1000)):
        raise TimeoutError("run-session frame deadline expired")


def _read(
    fd: int, size: int, deadline: float | None, *, eof: bool = False
) -> bytearray:
    data = bytearray()
    while len(data) < size:
        _wait(fd, select.POLLIN, deadline)
        chunk = os.read(fd, min(size - len(data), 65536))
        if not chunk:
            if eof and not data:
                raise EOFError
            raise CTRL.ProtocolError("incomplete run-session frame")
        data.extend(chunk)
    return data


def receive(fd: int, maximum: int, deadline: float | None = None) -> object:
    (size,) = CTRL._LENGTH.unpack(_read(fd, CTRL._LENGTH.size, deadline, eof=True))
    if not 0 < size <= maximum:
        raise CTRL.ProtocolError("run-session frame exceeds size limit")
    return CTRL._decode(_read(fd, size, deadline))


def send(fd: int, value: object, maximum: int, deadline: float | None = None) -> None:
    _send(fd, CTRL._encode(value, maximum), deadline)


def _send(fd: int, data: bytes, deadline: float | None) -> None:
    frame = memoryview(data)
    while frame:
        _wait(fd, select.POLLOUT, deadline)
        # A PIPE_BUF write after POLLOUT cannot block on the peer.
        frame = frame[os.write(fd, frame[: select.PIPE_BUF]) :]


# Verbs that change nothing on the device: only these may run again after a sent request got no reply.
_REPEATABLE = frozenset(("look", "screenshot", "wait-for", "wait-stable"))

_FLAGS = {
    "tap": {"--hold"},
    "tap-label": {"--contains", "--index", "--wait"},
    "type": {"--into", "--submit", "--replace", "--via"},
    "key": {"--count", "--hold"},
    "swipe": set(),
    "look": {
        "--broker-frame",
        "--labels",
        "--zoom",
        "--only",
        "--remember-frame",
        "--inline-png",
    },
    "screenshot": {"--native", "--scale"},
    "wait-for": {"--timeout", "--gone", "--contains"},
    "wait-stable": {"--timeout", "--whole", "--or-after"},
    "back": {"--timeout"},
}


def accepts(argv: list[str]) -> bool:
    if not argv or argv[0] not in VERBS:
        return False
    if argv[0] == "screenshot" and argv[1:2] != ["-"]:
        return False
    for word in argv[1:]:
        if word == "--":
            return argv[0] in {"type", "tap-label", "wait-for"}
        if (
            word.startswith("-")
            and word != "-"
            and word.partition("=")[0] not in _FLAGS[argv[0]]
        ):
            return False
    return True


class ReplyLimit(BaseException):
    pass


def _capture_call(
    core: ModuleType, argv: list[str], seconds: float, maximum: int | None
) -> tuple[int, bytes]:
    class Output(io.BytesIO):
        def write(self, data: Buffer, /) -> int:
            if maximum is not None and self.tell() + memoryview(data).nbytes > maximum:
                raise ReplyLimit
            return super().write(data)

    output = Output()
    text = io.TextIOWrapper(output, encoding="utf-8", write_through=True)
    stems = (
        "ARGV",
        "GFLAGS",
        "CALL",
        "HUMAN",
        "UIO",
        "T_START",
        "OUTS",
        "OWNER_FORCE",
        "READ_GATE",
        "READ_SOURCES",
        "DUR_ECHO",
        "DEVICE",
        "STATE",
        "SESSION",
        "LAUNCH_LOCK",
    )
    namespace = vars(core)
    before = {key: namespace[key] for key in stems}
    environment = dict(os.environ)
    cwd = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
    old_argv = sys.argv
    try:
        # The flag must be before any positional argument fence.
        sys.argv = [old_argv[0], "--json", *argv]
        argv, flags = core.H.strip_global_flags(sys.argv[1:])
        namespace.update(
            ARGV=argv,
            GFLAGS=flags,
            CALL={"argv": sys.argv[1:]},
            HUMAN=False,
            UIO=core.U.UI(json_out=True),
            OUTS=None,
            OWNER_FORCE=False,
            READ_GATE=False,
            READ_SOURCES={},
            DUR_ECHO={},
            T_START=time.time(),
        )
        with contextlib.redirect_stdout(text):
            try:
                core.main(session_limit=seconds)
            except SystemExit as stop:
                return (
                    stop.code
                    if isinstance(stop.code, int)
                    else int(stop.code is not None)
                ), output.getvalue()
        return 0, output.getvalue()
    finally:
        sys.argv = old_argv
        try:
            os.fchdir(cwd)
        finally:
            os.close(cwd)
        os.environ.clear()
        os.environ.update(environment)
        namespace.update(before)


def serve(core: ModuleType, args: list[str]) -> int:
    import frostline_run as RUN

    if (
        len(args) != 2
        or args[0] != "--run-id"
        or not re.fullmatch(r"r-[0-9a-f]{12}", args[1])
    ):
        return 2
    scope = RUN.scope_unit(args[1]) + ".scope"
    # A served session's call has moved to the service user's manager: where it started says whether it is the run's.
    origin = os.environ.get(ORIGIN_ENV) or Path("/proc/self/cgroup").read_text()
    if (
        not core.INSTALLED
        or not core.CALLER
        or core.GATED
        or not core.RUN_OWNER_ONLY
        or scope not in origin.strip().split("/")
        or not stat.S_ISFIFO(os.fstat(0).st_mode)
        or not stat.S_ISFIFO(os.fstat(1).st_mode)
    ):
        return 2
    if (
        core._DEV_ARG == "auto"
        or (core.MULTI and not core._DEV_GIVEN)
        or core.run_owner_refusal(core._DEV_ARG)
    ):
        return 2
    # The caller's directory may be unreadable to the service. Hot requests
    # carry no service-side file paths.
    os.chdir("/")
    initial = core.read_session()
    threading.Thread(
        target=_watch_device, args=(core.read_session, initial), daemon=True
    ).start()
    with (
        os.fdopen(os.dup(0), "rb", buffering=0) as requests,
        os.fdopen(os.dup(1), "wb", buffering=0) as replies,
    ):
        with open(os.devnull, "r+b") as null:
            os.dup2(null.fileno(), 0)
            os.dup2(null.fileno(), 1)
        return _serve_requests(core, requests.fileno(), replies.fileno())


def _serve_requests(core: ModuleType, requests: int, replies: int) -> int:
    import frostline_run as RUN

    try:
        send(replies, {"ready": True}, CTRL.MAX_RESPONSE)
        while True:
            request = receive(requests, CTRL.MAX_REQUEST)
            if (
                not isinstance(request, dict)
                or set(request) != {"argv", "seconds"}
                or not isinstance(request["argv"], list)
                or any(
                    not isinstance(word, str) or "\0" in word
                    for word in request["argv"]
                )
                or type(request["seconds"]) not in (int, float)
                or not 0 < request["seconds"] <= RUN.MAX_CALL_S
                or not accepts(request["argv"])
            ):
                return 2
            argv = request["argv"]
            screenshot = argv[0] == "screenshot"
            try:
                code, output = _capture_call(
                    core,
                    argv,
                    request["seconds"],
                    MAX_PNG_BYTES if screenshot else RUN.MAX_CALL_REPLY_BYTES,
                )
                if screenshot and code == 0 and output.startswith(PNG_SIGNATURE):
                    # The caller saves raw PNG bytes before emitting a capped JSON receipt.
                    send(replies, {"png_bytes": len(output)}, CTRL.MAX_RESPONSE)
                    _send(replies, output, None)
                    continue
                if len(output) > RUN.MAX_CALL_REPLY_BYTES:
                    raise ReplyLimit
                reply = {
                    "exit": code,
                    "stdout": base64.b64encode(output).decode("ascii"),
                }
            except ReplyLimit:
                reply = {"budget": True}
            except core.RunSessionExpired:
                reply = {"timeout": True}
            send(replies, reply, CTRL.MAX_RESPONSE)
    except EOFError:
        return 0
    except (CTRL.ProtocolError, OSError):
        return 2


def _watch_device(
    read_session: Callable[[], dict[str, object] | None],
    initial: dict[str, object] | None,
) -> None:
    # A spawned up can publish the supervisor after the service is already idle.
    previous = (
        (initial or {}).get("id")
        if (initial or {}).get("state") in ("ended", "failed")
        else None
    )
    session = initial
    while True:
        if session:
            if session.get("state") in ("ended", "failed"):
                if session.get("id") != previous:
                    break
            elif type(pid := session.get("supervisor_pid")) is int:
                try:
                    pidfd = os.pidfd_open(pid)
                except ProcessLookupError:
                    break
                try:
                    poller = select.poll()
                    poller.register(pidfd, select.POLLIN)
                    poller.poll()
                finally:
                    os.close(pidfd)
                break
        time.sleep(
            0.25
        )  # only until the device publishes its supervisor; then pidfd, no polling
        session = read_session()
    os.kill(os.getpid(), signal.SIGTERM)


_LAUNCH = """
input=$1
output=$2
count=$3
shift 3
( exec "${@:1:count}" <&"$input" >&"$output" 2>/dev/null ) &
shift "$count"
exec {input}<&-
exec {output}>&-
exec "$@"
"""


class Client:
    def __init__(self, argv: Callable[[str], list[str]]) -> None:
        self.reason: str | None = None
        self.argv = argv
        self.pipes: tuple[int, int] | None = None
        self.child_fds: tuple[int, ...] = ()
        self.ready = False
        self._lock = threading.Lock()

    def launch(self, run_id: str, worker: list[str], prefix_size: int) -> list[str]:
        with contextlib.ExitStack() as cleanup:
            incoming, sending = os.pipe()
            for fd in (incoming, sending):
                cleanup.callback(os.close, fd)
            receiving, outgoing = os.pipe()
            for fd in (receiving, outgoing):
                cleanup.callback(os.close, fd)
            command = self.argv(run_id)
            guest = worker[prefix_size:]
            self.pipes = sending, receiving
            self.child_fds = (incoming, outgoing)
            cleanup.pop_all()
        launcher = [
            "/usr/bin/bash",
            "--noprofile",
            "--norc",
            "-p",
            "-c",
            _LAUNCH,
            "frostline-run",
            str(incoming),
            str(outgoing),
            str(len(command)),
            *command,
            *guest,
        ]
        return [*worker[:prefix_size], *launcher]

    def close_children(self) -> None:
        for fd in self.child_fds:
            os.close(fd)
        self.child_fds = ()

    def close(self) -> None:
        self.close_children()
        with self._lock:
            pipes, self.pipes = self.pipes, None
        for fd in pipes or ():
            os.close(fd)

    def call(
        self, argv: list[str], deadline: float, seconds: float
    ) -> tuple[bytes, int, str | None] | None:
        if not accepts(argv):
            return None
        with self._lock:
            if self.pipes is None:
                return None
            with contextlib.ExitStack() as cleanup:
                sending = os.dup(self.pipes[0])
                cleanup.callback(os.close, sending)
                receiving = os.dup(self.pipes[1])
                cleanup.callback(os.close, receiving)
                resources = cleanup.pop_all()
        with resources:
            return self._call(sending, receiving, argv, deadline, seconds)

    def _call(
        self,
        sending: int,
        receiving: int,
        argv: list[str],
        deadline: float,
        seconds: float,
    ) -> tuple[bytes, int, str | None] | None:
        request = {"argv": argv, "seconds": max(0.001, seconds - 0.05)}
        try:
            frame = CTRL._encode(request, CTRL.MAX_REQUEST)
        except CTRL.ProtocolError:
            return None
        sent = False
        try:
            if not self.ready:  # no request leaves before the service can take it
                if receive(receiving, CTRL.MAX_RESPONSE, deadline) != {"ready": True}:
                    raise CTRL.ProtocolError("invalid run-session greeting")
                self.ready = True
            _send(sending, frame, deadline)
            sent = True
            response = receive(receiving, CTRL.MAX_RESPONSE, deadline)
            if response == {"timeout": True}:
                return b"", 0, "timeout"
            if response == {"budget": True}:
                return b"", 0, "too-large"
            if (
                argv[0] == "screenshot"
                and isinstance(response, dict)
                and set(response) == {"png_bytes"}
            ):
                size = response["png_bytes"]
                if (
                    type(size) is not int
                    or not len(PNG_SIGNATURE) <= size <= MAX_PNG_BYTES
                ):
                    raise CTRL.ProtocolError("invalid run-session PNG size")
                png = _read(receiving, size, deadline)
                if not png.startswith(PNG_SIGNATURE):
                    raise CTRL.ProtocolError("invalid run-session PNG")
                return bytes(png), 0, None
            if (
                not isinstance(response, dict)
                or set(response) != {"exit", "stdout"}
                or type(response["exit"]) is not int
                or not isinstance(response["stdout"], str)
            ):
                raise CTRL.ProtocolError("invalid run-session reply")
            return (
                base64.b64decode(response["stdout"], validate=True),
                response["exit"],
                None,
            )
        except TimeoutError:
            self.reason = "session reply timed out"
            self.close()
            return b"", 0, "timeout"
        except (OSError, EOFError, ValueError) as error:
            self.reason = f"session transport ended ({type(error).__name__})"
            self.close()
            return (b"", 0, "cut") if sent and argv[0] not in _REPEATABLE else None
