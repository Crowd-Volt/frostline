"""Installed launch control. The headless listener is masked by nsguard.
The runner receives its view-mount channel on stdin, before starting guests.
"""

import array
import contextlib
import ctypes
import errno
import fcntl
import hashlib
import json
import os
import re
import resource
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import time
from collections.abc import Generator, Sequence
from functools import partial
from pathlib import Path
from types import FrameType
from typing import Any

LIMIT = 128 * 1024
MAX_JSON_DEPTH = 8
PR_SET_DUMPABLE = 4
PR_SET_NO_NEW_PRIVS = 38
HANDOFF_LIMIT = 1 << 20


@contextlib.contextmanager
def directory_fd(path: str | os.PathLike[str]) -> Generator[int, None, None]:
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


HANDOFF_SEALS = fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_WRITE
TOOLS = Path(__file__).resolve().parent
TEST_ENV = (
    "FROSTLINE_GATED",
    "FROSTLINE_DEVICE",
    "FROSTLINE_EXEC_SLOTS",
    "FROSTLINE_EXEC_TIMEOUT",
    "FROSTLINE_CORE_NONDUMPABLE",
    "FROSTLINE_OUTPUT",
)
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
# the two commands a launch tree runs for the core: nothing else of this kit's CLI starts there
HEADLESS_COMMANDS = (("test", "--headless"), ("device", "spawn"))
OUTPUT_MODES = ("json", "human", "plain")
STOP_GRACE_S = 5.0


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


RUN_NAME = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{4}")  # launch.py prepare_run names it
PARKED = re.compile(r"runner-park-\d+\.pickle")


def drop_launch_copies(state: str | Path, controller: str | Path) -> bool:
    """what only a running launch needs goes when it has ended, however it ended: the launcher's child environment, the copy for
    `frostline exec`, and the state of a parked runner that nobody took back. The folders and the records stay. -> was one there"""
    gone = False
    with contextlib.suppress(OSError), directory_fd(Path(controller) / "tmp") as fd:
        os.unlink("child-env.json", dir_fd=fd)
        gone = True
    try:
        argv = json.loads((Path(controller) / "launch.json").read_text())["argv"]
        run = argv[argv.index("--run-name") + 1]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return gone
    if not isinstance(run, str) or not RUN_NAME.fullmatch(run):
        return gone
    with (
        contextlib.suppress(OSError),
        directory_fd(Path(state) / "control" / run) as fd,
    ):
        for name in os.listdir(f"/proc/self/fd/{fd}"):
            if name == "launch.json" or PARKED.fullmatch(name):
                with contextlib.suppress(OSError):
                    os.unlink(name, dir_fd=fd)
                    gone = True
    return gone


def cleanup(
    state: str | Path, controller: str | Path, prefix: str | Path | None = None
) -> None:
    drop_launch_copies(state, controller)
    # metal-16 SEC r2: the launch secrets files a killed runner left in frames/; only these two names, never through a link
    if prefix is not None:
        with contextlib.suppress(OSError), directory_fd(Path(prefix) / "frames") as fd:
            for secret in (".fl-child-args", ".fl-child-env"):
                with contextlib.suppress(OSError):  # missing (ENOENT) or not a file
                    os.unlink(secret, dir_fd=fd)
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


def launch_stable_view_key(
    state: Path,
    runtime_dir: Path,
    runtime_receipt: str,
    base_receipt: str | None,
    additions_receipt: str,
    rules: str,
) -> str:
    raw = (runtime_dir / "receipt.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != runtime_receipt:
        raise ValueError("runtime composition receipt differs from its pin")
    receipt = json.loads(raw)
    # a runtime that brings its own cache is not composed: its tree is the sealed layer, which its inventory names
    manifest = receipt.get("manifest_sha256", receipt.get("inventory_sha256"))
    if not isinstance(manifest, str) or not re.fullmatch(r"[0-9a-f]{64}", manifest):
        raise ValueError("runtime composition receipt has an invalid manifest hash")

    # Matches the installed runner's lsd-content/1 document.
    doc = {
        "schema": "lsd-content/1",
        "runtime_tree": "manifest:" + manifest,
        "runtime_base_layer_receipt": base_receipt,
        "additions_receipt": additions_receipt,
        "namespace": str(state),
        "view_ls_bundles": True,
        "ls_view_rules": rules,
    }
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


class ViewMounts:
    def __init__(
        self,
        state: Path,
        prefix: Path,
        stable_key: str | None,
        store: str | None = None,
    ) -> None:
        """STORE: DEVICE/APP, the app's saved data this launch keeps its caches in (launch.py held_store), or None"""
        self.state = state
        self.device = prefix.parent.name
        self.store = store
        self.held: set[str] = set()
        self.target = prefix / "runtime-resources"
        if stable_key is not None and not re.fullmatch(r"[0-9a-f]{64}", stable_key):
            raise ValueError("invalid stable view key")
        self.stable = (
            state / f"sr-{stable_key[:8]}/p/runtime-resources"
            if stable_key is not None
            else None
        )
        self.source: Path | None = None

    def request(self, argv: object) -> list[int | str]:
        if not isinstance(argv, list) or not all(
            isinstance(arg, str) and "\0" not in arg for arg in argv
        ):
            raise ValueError("invalid view mount request")
        if argv[:1] == ["hold"]:
            return self.hold(argv[1:])
        mount = len(argv) == 6 and argv[:4] == ["mount", "--bind", "-o", "ro"]
        if not mount and not (len(argv) == 2 and argv[0] == "umount"):
            raise ValueError("invalid view mount verb")
        target = Path(argv[-1])
        if target != self.target and (target != self.stable or self.source is None):
            raise ValueError("view target is outside this launch")
        if target == self.stable and not mount:
            raise ValueError("the shared stable view cannot be unmounted by a launch")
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
        result = self.mount(argv)
        if mount and target == self.target and result.returncode == 0:
            self.source = source
        return [result.returncode, result.stderr[-2000:].decode(errors="replace")]

    def hold(self, words: list[str]) -> list[int | str]:
        """The runner names a cache and nothing else: the folder on disk and the device are this launch's own, known here. Each cache
        once, and before the runner starts a process of the device: it closes the channel first."""
        import frostline_mount

        if len(words) != 1 or words[0] not in frostline_mount.HELD_CACHES:
            raise ValueError("invalid cache to hold")
        if self.store is None or words[0] in self.held:
            raise ValueError(
                "this launch keeps no caches on disk, or holds this one already"
            )
        self.held.add(words[0])
        result = self.mount(["hold", words[0], self.store, self.device])
        return [result.returncode, result.stderr[-2000:].decode(errors="replace")]

    def mount(self, argv: list[str]) -> subprocess.CompletedProcess[bytes]:
        import frostline_launch

        code, err = frostline_launch.mount_request(argv)
        return subprocess.CompletedProcess(argv, code, b"", err.encode())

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


def only_the_tree_operation(argv: list[str]) -> list[str]:
    """The launcher's supervisor starts one child, and that is the launcher's `tree`: the kit's Python or, for the same request, the kit's Go
    helper (resident-worker/serviceclient.go), which knows no other operation that starts something. Neither has a capability.
    The command to start: with the program that was looked at, and not a link to it that could lead elsewhere a moment later."""
    program = Path(argv[0]).resolve()
    if (
        argv[1:3] == ["launch", "tree"] and program == TOOLS / "frostline-resident"
    ) or (argv[1:2] == ["tree"] and program == TOOLS / "frostline_launch.py"):
        return [str(program), *argv[1:]]
    raise ValueError("the supervisor starts only the launcher's tree operation")


# The listener admits only the account's core (DESIGN v2, sec-hardening-14 section 6). Its callers are the core's own Python
# steps (`_test-step headless|spawn` -> frostline_exec.in_launch_tree -> headless), which run in frostline-core.service's
# cgroup, as the account, and non-dumpable: under hidepid=invisible even the account cannot read their /proc entries, so
# the peer is pinned by the pidfd the kernel hands the listener and judged by what the kernel says of that pidfd.
# The numbers are those of the generic socket and ioctl encodings, which arm64 (and x86-64) use; Frostline runs on arm64.
SO_PEERPIDFD = 77  # Linux 6.5, asm-generic/socket.h
PIDFD_GET_INFO = 0xC040FF0B  # Linux 6.13, _IOWR(0xFF, 11, struct pidfd_info), 64 bytes (PIDFD_INFO_SIZE_VER0)
PIDFD_INFO_CREDS = 1 << 1
PIDFD_INFO_CGROUPID = 1 << 2
PIDFD_INFO = struct.Struct(
    "=QQ12I"
)  # mask, cgroupid, pid tgid ppid ruid rgid euid egid suid sgid fsuid fsgid, spare
LAUNCH_UNIT = re.compile(r"ios-linux-app-[A-Za-z0-9_.@-]+\.service")
# The rule is "a process of the account in the core's cgroup". The namespace service starts no device tree there (op_spawn
# refuses a `tree` from the core's cgroup or a child of it; the real asker is the supervisor's child in a launch unit). The
# account can move its own processes into that cgroup, which gains it nothing: the core is its own. A device cannot: its cgroup
# mount is read-only, and its system-call filter refuses clone3, which could start a child there through a read-only mount
# (CLONE_INTO_CGROUP; frostline_seccomp.py). This check rests on both.
CORE_UNIT = "frostline-core.service"
DEVICE_SLICE = (
    "app-frostline.slice"  # runner/launch.py's: the slice every launch unit runs in
)
CGROUP_ROOT = Path("/sys/fs/cgroup")
NO_PIDFD_INFO = (
    "this kernel lacks PIDFD_GET_INFO (Linux 6.13+), which the headless listener needs to know its caller: "
    "`frostline doctor` names the kernel package"
)


def core_cgroups(own: str) -> frozenset[int]:
    """the cgroup ids (their directories' inodes) of the account's frostline-core.service. It has two places and no other: beside
    the launch unit this listener runs in, and, when that unit is in DEVICE_SLICE, beside the slice, where an install puts it
    (docs/DEV-BOX.md moves it into the slice). Both can exist: the core's workers stay in the old one when it moves. One must.
    OWN is /proc/self/cgroup, which a process can always read."""
    line = next((line for line in own.splitlines() if line.startswith("0::/")), None)
    if line is None:
        raise ValueError("the listener is not in a cgroup v2 hierarchy")
    path = Path(line[3:])
    # the outermost launch-unit component is the unit systemd made; a lookalike below it is a child cgroup of the unit
    unit = next(
        (p for p in [*reversed(path.parents), path] if LAUNCH_UNIT.fullmatch(p.name)),
        None,
    )
    if unit is None:
        raise ValueError("the listener is not in a launch unit")
    places = [unit.parent]
    if unit.parent.name == DEVICE_SLICE:
        places.append(unit.parent.parent)
    found = set()
    for place in places:
        try:
            info = os.stat(CGROUP_ROOT / place.relative_to("/") / CORE_UNIT)
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("the account's core cgroup is not a directory")
        found.add(info.st_ino)
    if not found:
        raise ValueError(f"no {CORE_UNIT} in {' or '.join(map(str, places))}")
    return frozenset(found)


def pidfd_info(pidfd: int) -> tuple[int, int, tuple[int, ...]]:
    """(mask, cgroupid, (ruid, euid, suid, fsuid)) of the process PIDFD names, as the kernel answers PIDFD_GET_INFO"""
    buf = bytearray(
        PIDFD_INFO.pack(PIDFD_INFO_CREDS | PIDFD_INFO_CGROUPID, 0, *([0] * 12))
    )
    fcntl.ioctl(pidfd, PIDFD_GET_INFO, buf, True)
    mask, cgroupid, *ids = PIDFD_INFO.unpack(buf)
    return mask, cgroupid, (ids[3], ids[5], ids[7], ids[9])


def refusal(conn: socket.socket) -> str | None:
    """why the peer may not use the listener, or None for the account's own core. Every doubt refuses."""
    try:
        pidfd = conn.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD)
    except OSError as error:
        return f"the caller cannot be pinned ({error.strerror})"
    try:
        try:
            mask, cgroupid, ids = pidfd_info(pidfd)
        except OSError as error:
            if error.errno in (errno.ENOTTY, errno.EINVAL, errno.EOPNOTSUPP):
                return NO_PIDFD_INFO
            return f"the caller cannot be read ({error.strerror})"
        uid = os.getuid()
        if not mask & PIDFD_INFO_CREDS or any(i != uid for i in ids):
            return "the caller is not this account"
        try:
            cores = core_cgroups(Path("/proc/self/cgroup").read_text())
        except (OSError, ValueError) as error:
            return f"the account's core cannot be found ({error})"
        if not mask & PIDFD_INFO_CGROUPID or cgroupid not in cores:
            return "the caller is not this account's core"
        # the answer is of a live caller: a pidfd polls readable once its process has exited
        poll = select.poll()
        poll.register(pidfd, select.POLLIN)
        if poll.poll(0):
            return "the caller has exited"
        return None
    finally:
        os.close(pidfd)


def forward_request(listener: socket.socket, tree: socket.socket) -> None:
    with listener.accept()[0] as conn:
        why = refusal(conn)
        if why is None:
            packet(tree, "test", [conn.fileno()])
            return
        # a full or closed stderr must not end the supervisor (and its device)
        with contextlib.suppress(OSError):
            print(f"frostline launch: refused: {why}", file=sys.stderr)
        answer(conn, [125, f"headless refused: {why}"])


def answer(conn: socket.socket, response: list[Any]) -> None:
    """tell a refused caller why. Its request is read and dropped first (closing a socket with an unread request resets the
    caller's end, so it would read ECONNRESET instead of the reason). It is read with no room for descriptors: the kernel
    drops any the caller sent without installing them, so none is ever closed here (a FUSE file's flush could block)."""
    with contextlib.suppress(OSError):
        conn.recv(LIMIT, socket.MSG_DONTWAIT)
    with contextlib.suppress(OSError):
        conn.send(json.dumps(response).encode(), socket.MSG_DONTWAIT)


def host(state: Path, controller: Path, views: ViewMounts, argv: list[str]) -> int:
    argv = only_the_tree_operation(argv)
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
                        wait_small_host(state, controller, child.pid, listener, tree)
                if listener in ready:
                    forward_request(listener, tree)


@contextlib.contextmanager
def first_process() -> Generator[list[int], None, None]:
    """What a tree does besides when it is the first process of its own numbers (a walled device's, frostline_nsd.fork_apart). The kernel hands it
    every process that loses its parent, and drops a signal to it that it has no handler for. -> the descriptors that say a child has ended (then:
    reap_strays), none in any other tree. A signal to end it ends its worker first, as the end of its worker does."""
    if os.getpid() != 1:
        yield []
        return

    def end(signum: int, _frame: FrameType | None) -> None:
        raise SystemExit(128 + signum)

    r, w = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
    signal.signal(signal.SIGCHLD, lambda *_: None)  # with a handler it wakes the select
    signal.set_wakeup_fd(w, warn_on_full_buffer=False)
    for signum in SIGNALS:
        signal.signal(signum, end)
    yield [r]  # its end is the process's: nothing is put back


def reap_strays(woken: int, mine: set[int]) -> None:
    """Take in the children that have ended, but for MINE: whoever started those waits for them."""
    with contextlib.suppress(BlockingIOError):
        while os.read(woken, 4096):
            pass
    for pid in Path("/proc/self/task/1/children").read_text().split():
        if int(pid) not in mine:
            with contextlib.suppress(ChildProcessError):
                os.waitpid(int(pid), os.WNOHANG)


def wait_small_host(
    state: Path,
    controller: Path,
    child: int,
    listener: socket.socket,
    tree: socket.socket,
) -> None:
    """The view channel is closed, so nothing is left to mount: the kit's Go helper (resident-worker/treewait.go) waits for the
    child and for a caller, and starts `admit` below for each one. It returns when the helper cannot, and Python waits on."""
    from frostline_resident import become, rest_text

    with directory_fd(state / "control-socket") as folder:
        fds = [listener.fileno(), tree.fileno(), folder]
        numbers = map(str, [child, *fds])
        name = endpoint_name(controller)
        rest = rest_text([signal.SIGINT], ("p", child), ("f", listener.fileno()))
        become(["host-wait", *numbers, name, os.path.abspath(__file__)], fds, rest)


def tree(argv: list[str]) -> int:
    if os.environ.get("FROSTLINE_NSGUARD") != "1":
        raise ValueError("launch worker must run through nsguard")
    with first_process() as children, socket.socket(fileno=os.dup(0)) as channel:
        with open(os.devnull, "rb") as null:
            os.dup2(null.fileno(), 0)
        with receive(channel, 1) as (operation, fds):
            if operation != "view":
                raise ValueError("launch worker did not receive its view channel")
            worker = subprocess.Popen(argv, stdin=fds[0])
        if not children:
            # a first process waits in Python: it loses a stop signal, or ends by it without a word to its worker, while Go starts up
            # (MEASURED: 3 of 12 in its first 24 ms; the runtime takes the signals out of the mask before it has a handler for them)
            from frostline_resident import become, rest_text

            become(
                [
                    "tree-wait",
                    str(worker.pid),
                    str(channel.fileno()),
                    os.path.abspath(__file__),
                ],
                [channel.fileno()],
                rest_text([signal.SIGINT], ("p", worker.pid), ("f", channel.fileno())),
            )
        requests = {}
        worker_fd = os.pidfd_open(worker.pid)
        try:
            while True:
                watched = [channel, worker_fd, *requests, *children]
                ready, _, _ = select.select(watched, [], [])
                if worker_fd in ready:
                    return worker.wait()
                for fd in requests.keys() & set(ready):
                    requests.pop(fd).wait()
                    os.close(fd)
                for woken in set(children) & set(ready):
                    waited = {worker.pid, *(r.pid for r in requests.values())}
                    reap_strays(woken, waited)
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
        or tuple(argv[:2]) not in HEADLESS_COMMANDS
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
            "HOME",
            "USER",
            "LOGNAME",  # the account, from the service: nothing in a tree can be asked for it (frostline_nsd.tree_env)
            "LANG",
            "LC_ALL",
            "FROSTLINE_HOME",
            "FROSTLINE_STATE",
            "FROSTLINE_CACHE",
            "FROSTLINE_NSGUARD",
        )
        if key in os.environ
    }
    return session, argv, fixed | env, cwd


def set_process_flag(option: int, value: int, error: str) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(option, value, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), error)


def no_new_privs() -> None:
    set_process_flag(
        PR_SET_NO_NEW_PRIVS, 1, "cannot set no-new-privileges for headless XCTest"
    )


def stop_worker(child: subprocess.Popen[bytes]) -> None:
    """The caller is gone. What the worker started is ended first, so the worker leaves its own blocks (the folder links, the
    tool slot); it is the tool's subreaper, so nothing of the tool gets away while it lives. Only a worker that stays is
    killed (VERIFY-2137 C1)."""
    from frostline_exec import children_of, kill_exact

    end = time.monotonic() + STOP_GRACE_S
    while child.poll() is None and time.monotonic() < end:
        kill_exact(children_of(child.pid))
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(0.2)
    if child.poll() is None:
        kill_exact(children_of(child.pid))
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()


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
                    stop_worker(child)
    except EOFError:
        return
    except (OSError, ValueError) as error:
        with contextlib.suppress(OSError):
            packet(conn, [125, str(error)])


@contextlib.contextmanager
def handoff(record: dict[str, Any]) -> Generator[int, None, None]:
    """The session record the guarded worker runs on, as a sealed memory file. The worker's tree hides the core's socket,
    so it cannot ask the session store; this host side, which can, hands the record over as the worker's standard input."""
    data = json.dumps(record).encode()
    if len(data) > HANDOFF_LIMIT:
        raise ValueError("the session record is too large to hand over")
    fd = os.memfd_create("frostline-headless-session", os.MFD_ALLOW_SEALING)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, HANDOFF_SEALS)
        os.lseek(fd, 0, os.SEEK_SET)
        yield fd
    finally:
        os.close(fd)


def take_handoff(session: str) -> dict[str, Any]:
    """The worker's side of handoff: only the host side's sealed memory file is read from standard input, only for the
    session the worker was asked to join; standard input then becomes /dev/null (the test tool inherits it)."""
    try:
        info = os.fstat(0)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= HANDOFF_LIMIT:
            raise ValueError("the headless worker was handed no session record")
        if fcntl.fcntl(0, fcntl.F_GET_SEALS) & HANDOFF_SEALS != HANDOFF_SEALS:
            raise ValueError("the handed session record is not sealed")
        record = json.loads(os.pread(0, info.st_size, 0))
    except (OSError, RecursionError) as error:
        raise ValueError("the headless worker was handed no session record") from error
    finally:
        with open(os.devnull, "rb") as null:
            os.dup2(null.fileno(), 0)
    if not isinstance(record, dict) or record.get("id") != session:
        raise ValueError("the handed session record is for another session")
    return record


def headless(
    state: str | Path,
    controller: Path,
    record: dict[str, Any],
    command: list[str],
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
    with endpoint(state, controller) as conn, handoff(record) as handed:
        packet(
            conn,
            {
                "session": record["id"],
                "argv": command,
                "env": env,
                "cwd": os.getcwd(),
            },
            [handed, sys.stdout.fileno(), sys.stderr.fileno()],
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
            state_arg, prefix, stable_key, store, *command = rest
            state = Path(state_arg)
            views = ViewMounts(
                state,
                Path(prefix),
                None if stable_key == "-" else stable_key,
                None if store == "-" else store,
            )
            return host(state, Path.cwd(), views, command)
        if mode == "view":
            with socket.socket(fileno=os.dup(0)) as channel:
                packet(channel, rest)
                with receive(channel) as (response, _):
                    code, error = response
                if error:
                    print(error, file=sys.stderr)
                return code
        if mode == "admit":  # host-wait's: the listener is 0, the channel to the tree 3
            with (
                socket.socket(fileno=0) as listener,
                socket.socket(fileno=3) as tree_end,
            ):
                forward_request(listener, tree_end)
            return 0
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
            record = take_handoff(session)
            sys.argv = [str(TOOLS / "frostline.py"), *argv]
            from frostline_core import main as cli

            cli(headless_tree=(session, controller, record))
        raise ValueError("unknown launch operation")
    except (ValueError, OSError, EOFError) as error:
        print(f"frostline launch: {error}", file=sys.stderr)
        return 125


def exit_with_status(status: int) -> None:
    if status < 0 and os.getpid() == 1:  # the kernel lets no signal end it from inside
        sys.exit(128 - status)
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
