"""Installed launch control. The headless listener is masked by nsguard.
The runner receives its view-mount channel on stdin, before starting guests.
"""

import array
import contextlib
import ctypes
import hashlib
import json
import os
import pwd
import re
import resource
import select
import signal
import socket
import stat
import subprocess
import sys
from collections.abc import Generator, Mapping, Sequence
from functools import partial
from pathlib import Path
from types import FrameType
from typing import Any

from frostline_ctrl_sock import directory_fd

LIMIT = 128 * 1024
MAX_JSON_DEPTH = 8
PR_SET_DUMPABLE = 4
PR_SET_NO_NEW_PRIVS = 38
TOOLS = Path(__file__).resolve().parent
TEST_ENV = (
    "SUDO_USER",
    "FROSTLINE_GATED",
    "FROSTLINE_DEVICE",
    "FROSTLINE_EXEC_SLOTS",
    "FROSTLINE_EXEC_TIMEOUT",
    "FROSTLINE_CORE_NONDUMPABLE",
    "FROSTLINE_OUTPUT",
)
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
OUTPUT_MODES = ("json", "human", "plain")


def decode_json(data: bytes | str) -> object:
    try:
        doc = json.loads(data)
    except RecursionError as error:
        raise ValueError("launch JSON is too deeply nested") from error

    def check_depth(value: object, depth: int) -> None:
        if isinstance(value, (list, dict)):
            if depth > MAX_JSON_DEPTH:
                raise ValueError("launch JSON is too deeply nested")
            for item in value.values() if isinstance(value, dict) else value:
                check_depth(item, depth + 1)

    check_depth(doc, 1)
    return doc


def packet(sock: socket.socket, doc: object, fds: Sequence[int] = ()) -> None:
    data = json.dumps(doc).encode()
    if len(data) > LIMIT:
        raise ValueError("launch request is too large")
    if fds:
        sock.sendmsg(
            [data], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))]
        )
    else:
        sock.sendall(data)


@contextlib.contextmanager
def receive(
    sock: socket.socket, nfds: int = 0
) -> Generator[tuple[Any, list[int]], None, None]:
    size = array.array("i").itemsize
    data, ancillary, flags, _ = sock.recvmsg(
        LIMIT, socket.CMSG_SPACE(nfds * size), socket.MSG_CMSG_CLOEXEC
    )
    fds = []
    try:
        for level, kind, value in ancillary:
            if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                rights = array.array("i")
                rights.frombytes(value)
                fds.extend(rights)
        if not data:
            raise EOFError("launch channel closed")
        if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(fds) != nfds:
            raise ValueError("launch request has the wrong size or descriptor count")
        yield decode_json(data), fds
    finally:
        for fd in fds:
            os.close(fd)


def endpoint_name(controller: str | Path) -> str:
    return "test-" + hashlib.sha256(os.fsencode(controller)).hexdigest()[:24] + ".sock"


@contextlib.contextmanager
def endpoint(
    state: str | Path, controller: str | Path, *, listen: bool = False
) -> Generator[socket.socket, None, None]:
    folder = Path(state) / "control-socket"
    if listen:
        folder.mkdir(mode=0o700, exist_ok=True)
    name = endpoint_name(controller)
    with (
        directory_fd(folder) as fd,
        socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock,
    ):
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise PermissionError("unsafe headless socket directory")
        addr = f"/proc/self/fd/{fd}/{name}"
        if listen:
            sock.bind(addr)
            try:
                os.chmod(name, 0o600, dir_fd=fd)
                sock.listen(8)
                yield sock
            finally:
                os.unlink(name, dir_fd=fd)
        else:
            sock.connect(addr)
            yield sock


def cleanup(state: str | Path, controller: str | Path) -> None:
    folder = Path(state) / "control-socket"
    name = endpoint_name(controller)
    with contextlib.suppress(FileNotFoundError), directory_fd(folder) as fd:
        os.unlink(name, dir_fd=fd)


def launch_prefix(build_record: str | Path, digest: str, state: Path) -> Path:
    raw = Path(build_record).read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("DNS-SD build record differs from its pin")
    prefix = Path(json.loads(raw)["prefix"])
    if (
        prefix.parent.parent != state
        or prefix.name != "p"
        or not re.fullmatch(r"dn-[0-9a-f]{8}", prefix.parent.name)
    ):
        raise ValueError("DNS-SD build record names an invalid launch prefix")
    return prefix


def stable_view_key(
    key: Mapping[str, object], base_receipt: str | None, rules: str
) -> str:
    doc = {
        "schema": "lsd-content/1",
        "runtime_tree": key.get("runtime_tree"),
        "runtime_base_layer_receipt": base_receipt,
        "additions_receipt": key.get("additions_receipt"),
        "namespace": key.get("namespace"),
        "view_ls_bundles": rules is not None,
        "ls_view_rules": rules,
    }
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


class ViewMounts:
    def __init__(
        self, state: Path, prefix: Path, base_receipt: str | None, rules: str | None
    ) -> None:
        self.state = state
        self.target = prefix / "runtime-resources"
        self.base_receipt = base_receipt
        self.rules = rules
        self.stable: Path | None = None
        self.source: Path | None = None

    def request(self, argv: object) -> list[int | str]:
        if not isinstance(argv, list) or not all(
            isinstance(arg, str) and "\0" not in arg for arg in argv
        ):
            raise ValueError("invalid view mount request")
        mount = len(argv) == 6 and argv[:4] == ["mount", "--bind", "-o", "ro"]
        if not mount and not (len(argv) == 2 and argv[0] == "umount"):
            raise ValueError("invalid view mount verb")
        target = Path(argv[-1])
        if target not in (self.target, self.stable):
            raise ValueError("view target is outside this launch")
        stable = None
        if mount:
            source = Path(argv[-2])
            if (
                source.name != "runtime-resources"
                or source.parent.parent != self.state / "protected/views"
                or not re.fullmatch(r"[0-9a-f]{64}", source.parent.name)
            ):
                raise ValueError("view source must name a stored generation")
            if target == self.stable and source != self.source:
                raise ValueError("stable view source differs from this launch")
            if target == self.target and self.rules is not None:
                with directory_fd(source.parent) as generation:
                    fd = os.open(
                        "donor.json",
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                        dir_fd=generation,
                    )
                    with os.fdopen(fd) as record:
                        if not stat.S_ISREG(os.fstat(fd).st_mode):
                            raise ValueError(
                                "view generation receipt is not a regular file"
                            )
                        receipt = decode_json(record.read(LIMIT))
                        if not isinstance(receipt, dict):
                            raise ValueError("invalid view generation receipt")
                        key = receipt.get("key")
                if not isinstance(key, dict):
                    raise ValueError("invalid view generation key")
                digest = hashlib.sha256(
                    json.dumps(key, sort_keys=True).encode()
                ).hexdigest()
                if digest != source.parent.name or key.get("namespace") != str(
                    self.state
                ):
                    raise ValueError("view generation key differs from its directory")
                stable = (
                    self.state
                    / ("sr-" + stable_view_key(key, self.base_receipt, self.rules)[:8])
                    / "p/runtime-resources"
                )
        result = self.mount(argv)
        if mount and target == self.target and result.returncode == 0:
            self.source, self.stable = source, stable
        return [result.returncode, result.stderr[-2000:].decode(errors="replace")]

    def mount(self, argv: list[str]) -> subprocess.CompletedProcess[bytes]:
        helper = str(TOOLS / "frostline_mount.py")
        if argv[0] == "mount":
            command = [
                "/usr/bin/sudo",
                "-n",
                "/usr/bin/python3",
                "-B",
                helper,
                "mount",
                "--bind",
                "-o",
                "ro",
                *argv[-2:],
            ]
        else:
            command = [
                "/usr/bin/sudo",
                "-n",
                "/usr/bin/python3",
                "-B",
                helper,
                "umount",
                argv[-1],
            ]
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=25,
        )

    def serve(self, channel: socket.socket) -> None:
        try:
            with receive(channel) as (argv, _):
                response = self.request(argv)
        except (
            ValueError,
            OSError,
            KeyError,
            TypeError,
            subprocess.TimeoutExpired,
        ) as error:
            response = [1, str(error)]
        packet(channel, response)


def host(state: Path, controller: Path, views: ViewMounts, argv: list[str]) -> int:
    set_process_flag(PR_SET_DUMPABLE, 0, "cannot disable launch supervisor dumpability")
    with (
        endpoint(state, controller, listen=True) as listener,
        contextlib.ExitStack() as stack,
    ):
        tree, child_tree = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        mount, child_mount = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        for channel in (tree, child_tree, mount, child_mount):
            stack.enter_context(channel)
        child = subprocess.Popen(argv, stdin=child_tree.fileno())
        child_tree.close()
        packet(tree, "view", [child_mount.fileno()])
        child_mount.close()
        mount_active = True
        with os.fdopen(os.pidfd_open(child.pid)) as watch:
            while True:
                watched = [watch, listener] + ([mount] if mount_active else [])
                ready, _, _ = select.select(watched, [], [])
                if watch in ready:
                    return child.wait()
                if mount in ready:
                    try:
                        views.serve(mount)
                    except (EOFError, BrokenPipeError, ConnectionResetError):
                        mount_active = False
                if listener in ready:
                    with listener.accept()[0] as conn:
                        packet(tree, "test", [conn.fileno()])


def tree(argv: list[str]) -> int:
    if os.environ.get("FROSTLINE_NSGUARD") != "1":
        raise ValueError("launch worker must run through nsguard")
    with socket.socket(fileno=os.dup(0)) as channel:
        with open(os.devnull, "rb") as null:
            os.dup2(null.fileno(), 0)
        with receive(channel, 1) as (operation, fds):
            if operation != "view":
                raise ValueError("launch worker did not receive its view channel")
            worker = subprocess.Popen(argv, stdin=fds[0])
        requests = {}
        worker_fd = os.pidfd_open(worker.pid)
        try:
            while True:
                ready, _, _ = select.select([channel, worker_fd, *requests], [], [])
                if worker_fd in ready:
                    return worker.wait()
                for fd in requests.keys() & set(ready):
                    requests.pop(fd).wait()
                    os.close(fd)
                if channel in ready:
                    with receive(channel, 1) as (operation, fds):
                        if operation != "test":
                            raise ValueError("invalid tree operation")
                        request = subprocess.Popen(
                            ["/usr/bin/python3", "-B", __file__, "handle-test"],
                            stdin=fds[0],
                        )
                    requests[os.pidfd_open(request.pid)] = request
        finally:
            os.close(worker_fd)
            for fd, request in requests.items():
                request.terminate()
                os.close(fd)
            if worker.poll() is None:
                worker.terminate()
                worker.wait(timeout=5)


def test_request(doc: object) -> tuple[str, list[str], dict[str, str], str]:
    if not isinstance(doc, dict) or doc.keys() != {"session", "argv", "env", "cwd"}:
        raise ValueError("invalid headless request")
    session, argv, env, cwd = (doc[key] for key in ("session", "argv", "env", "cwd"))
    if (
        not isinstance(session, str)
        or not re.fullmatch(r"[a-zA-Z0-9.-]+", session)
        or not isinstance(argv, list)
        or argv[:2] != ["test", "--headless"]
        or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
        or not isinstance(env, dict)
        or set(env) - set(TEST_ENV)
        or not all(
            isinstance(value, str) and "\0" not in value for value in env.values()
        )
        or ("FROSTLINE_OUTPUT" in env and env["FROSTLINE_OUTPUT"] not in OUTPUT_MODES)
        or not isinstance(cwd, str)
        or not os.path.isabs(cwd)
        or "\0" in cwd
    ):
        raise ValueError("invalid headless command, environment or session")
    fixed = {
        key: os.environ[key]
        for key in (
            "PATH",
            "LANG",
            "LC_ALL",
            "FROSTLINE_HOME",
            "FROSTLINE_STATE",
            "FROSTLINE_CACHE",
            "FROSTLINE_NSGUARD",
        )
        if key in os.environ
    }
    user = pwd.getpwuid(os.getuid())
    fixed.update(HOME=user.pw_dir, USER=user.pw_name)
    return session, argv, fixed | env, cwd


def set_process_flag(option: int, value: int, error: str) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(option, value, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), error)


def no_new_privs() -> None:
    set_process_flag(
        PR_SET_NO_NEW_PRIVS, 1, "cannot set no-new-privileges for headless XCTest"
    )


def handle_test(conn: socket.socket, controller: Path) -> None:
    conn.settimeout(5)
    try:
        with receive(conn, 3) as (doc, fds):
            session, argv, env, cwd = test_request(doc)
            no_new_privs()
            command = [
                "/usr/bin/python3",
                "-B",
                __file__,
                "test",
                session,
                str(controller),
                *argv,
            ]
            spawn = partial(
                subprocess.Popen,
                command,
                stdin=fds[0],
                stdout=fds[1],
                stderr=fds[2],
                env=env,
                start_new_session=True,
            )
            try:
                child = spawn(cwd=cwd)
            except OSError as error:
                if error.filename != cwd or cwd == "/":
                    raise
                child = spawn(cwd="/")
        conn.settimeout(None)
        with os.fdopen(os.pidfd_open(child.pid)) as watch:
            try:
                while True:
                    ready, _, _ = select.select([watch, conn], [], [])
                    if watch in ready:
                        rc = child.wait()
                        packet(conn, [rc if rc >= 0 else 128 - rc, ""])
                        return
                    with receive(conn) as (signum, _):
                        if signum not in SIGNALS:
                            raise ValueError("invalid headless signal")
                        child.send_signal(signum)
            finally:
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
    except EOFError:
        return
    except (OSError, ValueError) as error:
        with contextlib.suppress(OSError):
            packet(conn, [125, str(error)])


def headless(
    state: str | Path,
    controller: Path,
    session: str,
    args: list[str],
    device: str | None,
) -> tuple[int, str]:
    env = {
        key: os.environ[key]
        for key in TEST_ENV
        if key in os.environ and key != "FROSTLINE_DEVICE"
    }
    output_mode = env.pop("FROSTLINE_OUTPUT", "").lower()
    if output_mode in OUTPUT_MODES:
        env["FROSTLINE_OUTPUT"] = output_mode
    if device:
        env["FROSTLINE_DEVICE"] = device
    with endpoint(state, controller) as conn:
        packet(
            conn,
            {
                "session": session,
                "argv": ["test", "--headless", *args],
                "env": env,
                "cwd": os.getcwd(),
            },
            [sys.stdin.fileno(), sys.stdout.fileno(), sys.stderr.fileno()],
        )

        def forward(signum: int, _frame: FrameType | None) -> None:
            with contextlib.suppress(OSError):
                packet(conn, signum)

        previous = {sig: signal.signal(sig, forward) for sig in SIGNALS}
        try:
            with receive(conn) as (response, _):
                code, detail = response
                return code, detail
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def main(args: list[str]) -> int:
    mode, *rest = args
    try:
        if mode == "host":
            plan = json.loads(Path("launch.json").read_text())
            state = Path(plan["output_root"])
            view = plan["host_views"]
            views = ViewMounts(
                state, Path(view["prefix"]), view["base_receipt"], view["rules"]
            )
            return host(state, Path.cwd(), views, rest)
        if mode == "view":
            with socket.socket(fileno=os.dup(0)) as channel:
                packet(channel, rest)
                with receive(channel) as (response, _):
                    code, error = response
                if error:
                    print(error, file=sys.stderr)
                return code
        if mode == "cleanup":
            cleanup(*rest)
            return 0
        if mode == "tree":
            return tree(rest)
        if mode == "handle-test":
            with socket.socket(fileno=os.dup(0)) as conn:
                handle_test(conn, Path.cwd())
            return 0
        if mode == "test":
            from frostline_nsguard import inside

            if (
                not inside(os.getuid())
                or "NoNewPrivs:\t1"
                not in Path("/proc/self/status").read_text().splitlines()
            ):
                raise ValueError("headless XCTest requires its guarded launch worker")
            session, controller, *argv = rest
            sys.argv = [str(TOOLS / "frostline.py"), *argv]
            from frostline_core import main as cli

            cli(headless_tree=(session, controller))
        raise ValueError("unknown launch operation")
    except (ValueError, OSError, EOFError) as error:
        print(f"frostline launch: {error}", file=sys.stderr)
        return 125


def exit_with_status(status: int) -> None:
    if status < 0:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        signum = -status
        if signum not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(signum, signal.SIG_DFL)
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signum})
        os.kill(os.getpid(), signum)
    sys.exit(status)


if __name__ == "__main__":
    exit_with_status(main(sys.argv[1:]))
