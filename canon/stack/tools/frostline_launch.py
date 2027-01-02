#!/usr/bin/python3 -IB
"""frostline_launch.py: the account's side of the namespace service (tenancy P2). A client: it holds no privilege, no capability and
no AppArmor label, and it makes no namespace and no mount itself. Everything privileged is done by frostline_nsd.py (root, started
by systemd on the first connection to /run/frostline-nsd/nsd.sock), which takes the caller's identity from the kernel.

  up      [--state DIR]                   make sure the account's namespace exists (idempotent). Its state folder is the account's
                                          own (~/.local/state/frostline by its passwd entry); a DIR that is another folder is refused
  core    --state DIR -- ARGS             the account's core: the kit's libexec/frostline-core ARGS, in the account's namespace, as
                                          the account, with the socket-activation descriptors and the unit's notifications intact.
                                          The program is fixed; only ARGS are the caller's.
  supervise [--cwd D --stdout F --stderr F] -- ARGS
                                          a device launch unit's first process: the kit's frostline_tree.py host ARGS in a mount
                                          namespace of its own (the core's private staging and the home folder hidden), no
                                          capability, no supplementary group, no_new_privs. Only the first and only process of a
                                          device unit may ask.
  tree    [--env NAME=VALUE]... -- WORKER.py ARGS
                                          (the supervisor's child) one device tree running a worker script: its own mount, IPC and
                                          devpts namespaces, the account's session hidden, Landlock, no capability, no supplementary
                                          group, no_new_privs. The program is the service's (frostline_tree.py tree); only the
                                          worker script, its arguments and its environment are the caller's
  enter   [--cwd D --stdout F --stderr F --state DIR] -- PROGRAM ARGS
                                          a kit tool (python3 + a file under <kit>/stack/tools) in the account's namespace, as the
                                          account, with no capability: the Python verbs the core does not serve, a unit's ExecStopPost.
                                          A caller outside a user session (a CI job) is run again as a unit of its user manager.
                                          --state: the folder the caller's environment names, refused unless it is the account's
  selftest | status | down

Every process the service starts for one of these is the account's own, placed in the caller's cgroup (the unit that asked owns it),
and this program stays as its stand-in: it relays signals, relays the unit's notifications (for the core), and exits with the
process's status. frostline_nsd.py's header and canon/docs/LAUNCHER.md say what each kind gets.
"""

import array
import contextlib
import ctypes
import json
import os
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any, NoReturn

HERE = os.path.dirname(os.path.realpath(__file__))
KIT = os.path.dirname(os.path.dirname(HERE))  # <kit>/stack/tools/frostline_launch.py
sys.path.insert(0, HERE)

import frostline_nsproto as proto  # noqa: E402
import frostline_unit as FUN  # noqa: E402

RECORD = "/etc/frostline/userns.json"
FORWARD = (
    signal.SIGTERM,
    signal.SIGINT,
    signal.SIGHUP,
    signal.SIGQUIT,
    signal.SIGUSR1,
    signal.SIGUSR2,
)


class Refused(Exception):
    pass


class ServiceRefused(Refused):
    """The service answered the spawn with a refusal (its `code`: `slots` for a team box's cap, ARBITER.md), or with nothing
    (service_answer): nothing was started."""

    def __init__(self, message: str, code: object = None) -> None:
        super().__init__(message)
        self.code = code if isinstance(code, str) else None


# The controller file a device unit's refused `supervise` leaves for the core's supervisor, which fails the launch with its words
# at once (lab 7, 12-07: the arbiter refused 4 of 8 concurrent launches and each `up` waited its whole 300 s for a worker).
REFUSAL_FILE = "spawn-refused.json"
REFUSAL_MAX = 2000
# `up --queue`: while the spawn waits in line, its progress, for the core's supervisor (the record's `queue`; ARBITER.md "The queue")
QUEUED_FILE = "spawn-queued.json"
QUEUED_KEYS = (
    "position",
    "ahead",
    "waiting",
    "box_held",
    "box_slots",
    "held",
    "slots",
    "waited_s",
    "until",
)


def inside_namespace(record: str = RECORD) -> bool:
    """True inside the account's namespace: its read-only /etc/frostline holds the record the service wrote (a folder only root can
    write on the host, so no account can fake it outside)."""
    try:
        with open(record) as f:
            return json.load(f).get("uid") == os.getuid()
    except (OSError, ValueError, AttributeError):
        return False


ARB_ROOT_OPS = frozenset(
    ("team.add", "team.remove", "team.set", "team.enroll", "team.sync")
)  # frostline_arbiter.ROOT_OPS: root asks them of the root socket


def ask(op: str, **fields: object) -> dict[str, object]:
    try:
        reply = proto.call(
            op,
            {"kit": KIT, **fields},
            path=proto.ROOT_SOCKET if op in ARB_ROOT_OPS else None,
        )
    except (proto.ProtocolError, OSError, EOFError) as e:
        raise Refused(str(e)) from e
    if not reply.get("ok"):
        raise Refused(str(reply.get("err", "refused")))
    return reply


# ---- the mount verbs (a launch's own folders), asked of the service from inside the namespace -----------------------------------


def mount_request(argv: list[str], uid: int | None = None) -> tuple[int, str]:
    """-> (rc, stderr text). A plain function: it needs no capability, so any process of the account may call it; the service
    refuses what is not a launch's own mount. It waits proto.call's own time: longer than the service's wait for one walk ahead and
    its own (WALK_WAIT_S + ACCOUNT_FS_S), so a refusal reaches it, and a mount it gave up on is undone, never left behind."""
    try:
        reply = proto.call("mount", {"argv": list(argv), "kit": KIT})
    except (proto.ProtocolError, OSError, EOFError) as e:
        return 2, f"frostline-nsd: {e}"
    if not reply.get("ok"):
        return 2, "frostline-nsd: " + str(reply.get("err", "refused"))
    return int(reply["rc"]), str(reply.get("err", ""))  # type: ignore[call-overload]


def mount_client(argv: list[str]) -> int:
    """frostline_mount.py's entry inside the account's namespace (no sudo there): the same verbs, asked of the service."""
    if argv[:1] not in (["mount"], ["tmpfs"], ["umount"], ["show"], ["hold"]):
        print(
            f"frostline_mount: refused: unsupported arguments {argv!r}", file=sys.stderr
        )
        return 2
    code, err = mount_request(argv)
    if err:
        sys.stderr.write(err if err.endswith("\n") else err + "\n")
    return code


# ---- running a process through the service -------------------------------------------------------------------------------------


def parse_opts(
    args: list[str], allowed: tuple[str, ...]
) -> tuple[dict[str, str], list[str]]:
    """--name VALUE pairs up to `--`; returns (opts, rest). Refuses anything not named in allowed."""
    opts, i = {}, 0
    while i < len(args) and args[i] != "--":
        a = args[i]
        if not a.startswith("--") or a[2:] not in allowed or i + 1 >= len(args):
            raise Refused(f"usage: unexpected option {a}")
        opts[a[2:]] = args[i + 1]
        i += 2
    if i >= len(args) or args[i] != "--":
        raise Refused("usage: expected -- PROGRAM after the options")
    return opts, args[i + 1 :]


def abs_opt(opts: dict[str, str], name: str) -> str | None:
    v = opts.get(name)
    if v is not None and (not v.startswith("/") or "\0" in v):
        raise Refused(f"--{name} must be an absolute path")
    return v


MAX_STORED = 16  # descriptors one notification may carry on (the core stores one channel per message)


class Notify:
    """A unit that is Type=notify listens for its MAIN process; the core is not that process, this stand-in is. The core is given a
    socket of this process as NOTIFY_SOCKET and what it says (READY, WATCHDOG, STATUS...) is passed on to the unit's real one."""

    def __init__(self, real: str) -> None:
        self.real = "\0" + real[1:] if real.startswith("@") else real
        runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        self.path = os.path.join(runtime, f"frostline-notify.{os.getpid()}")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            os.unlink(self.path)
        except OSError:
            pass
        self.sock.bind(self.path)
        os.chmod(self.path, 0o600)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        self.core_pid: int | None = (
            None  # the core nsd started (its spawn reply): the only sender whose descriptors go on
        )

    def forward(self) -> None:
        """one message on, with the descriptors it carries (FDSTORE=1: the core's control channels, go/adapters/ctrlchan) when
        the core sent it; another sender's descriptors are dropped (any process of the account can reach this socket)"""
        fds: list[int] = []
        sender = None
        data, anc, _flags, _addr = self.sock.recvmsg(
            8192, socket.CMSG_SPACE(MAX_STORED * 4) + socket.CMSG_SPACE(12)
        )
        for level, kind, cdata in anc:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                fds.extend(array.array("i", cdata[: len(cdata) - len(cdata) % 4]))
            elif level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS:
                sender = array.array("i", cdata[:12])[0]
        if fds and (self.core_pid is None or sender != self.core_pid):
            for fd in fds:
                os.close(fd)
            fds = []
        out = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            out.sendmsg(
                [data],
                [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))]
                if fds
                else [],
                0,
                self.real,
            )
        except OSError:
            pass
        finally:
            out.close()
            for fd in fds:
                os.close(fd)

    def close(self) -> None:
        self.sock.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass


TAKEN_LIMIT = 5.0


def taken(address: str) -> None:
    """Tell systemd that this unit has started (Type=notify), and wait until it has read that. On a box whose /proc hides a process
    that is not dumpable (hidepid=invisible, a team box) a user manager that looks for its main process after that finds none: it
    takes the unit for dead and kills it, and the device does not start (the numbers: resident-worker/taken.go, the same in Go, whose
    launcher hides itself within milliseconds). The manager closes the barrier's pipe when it has handled all that came before it
    (sd_notify_barrier)."""
    to = "\0" + address[1:] if address.startswith("@") else address
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.connect(to)
        sock.send(b"READY=1")
        r, w = os.pipe()
        try:
            socket.send_fds(sock, [b"BARRIER=1"], [w])
        finally:
            os.close(w)
        try:
            select.select([r], [], [], TAKEN_LIMIT)
        finally:
            os.close(r)


def run_through_service(
    kind: str,
    argv: list[str],
    on_queued: Callable[[dict[str, object]], None] | None = None,
    side: bool = False,
    **fields: object,
) -> int:
    if kind == "supervise" and (unit := os.environ.pop("NOTIFY_SOCKET", "")):
        try:
            taken(unit)
        except OSError as e:
            raise Refused(
                f"systemd could not be told that the unit has started: {e}"
            ) from e
    ctypes.CDLL(None).prctl(
        4, 0, 0, 0, 0
    )  # PR_SET_DUMPABLE 0: this stand-in is in the unit's cgroup but not in its namespaces
    nfds = 0
    env = dict(os.environ)
    if kind == "core" and env.get("LISTEN_PID") == str(os.getpid()):
        nfds = int(
            env.get("LISTEN_FDS", "0")
        )  # fd 3...: the socket the unit holds for the core
    notify = (
        Notify(env["NOTIFY_SOCKET"])
        if kind == "core" and env.get("NOTIFY_SOCKET")
        else None
    )
    if notify:
        env["NOTIFY_SOCKET"] = notify.path
    try:
        sock = proto.connect(timeout=60)
    except proto.ProtocolError as e:
        raise Refused(str(e)) from e
    with sock:
        proto.send_request(
            sock,
            {
                "v": proto.PROTOCOL,
                "op": "spawn",
                "kind": kind,
                "kit": KIT,
                "argv": argv,
                "env": env,
                "nfds": nfds,
                "cwd_hint": os.getcwd(),
                **{k: v for k, v in fields.items() if v is not None},
            },
            [0, 1, 2] + list(range(3, 3 + nfds)),
        )
        queue = fields.get("queue")
        if (
            type(queue) is int
        ):  # the service answers at once and then on every change, or every 10 s, while the spawn waits in line
            sock.settimeout(queue + 60)
        reply = service_answer(sock)
        while isinstance(reply.get("queued"), dict):
            if on_queued is not None:
                on_queued(reply["queued"])
            reply = service_answer(sock)
        if not reply.get("ok"):
            raise ServiceRefused(str(reply.get("err", "refused")), reply.get("code"))
        if (
            side
        ):  # run_beside: no forwarding, and the side tool's end is not this process's
            sock.settimeout(SIDE_S)
            msg, _ = proto.recv_frame(sock)
            code = msg.get("exit")
            return code if isinstance(code, int) else 2
        if notify and isinstance(reply.get("pid"), int):
            notify.core_pid = reply["pid"]
        sock.settimeout(None)
        mask = wait_small(sock) if kind in ("supervise", "tree") else None
        wake_r, wake_w = os.pipe()
        os.set_blocking(wake_w, False)
        # REV-2646 #3: a call inside a waiting `supervise` (queued_writer) must leave that process's signals and descriptors as
        # they were, or a stop while it waits in line goes into a pipe no one reads
        # The number goes into the pipe as the signal comes, not when Python runs its handler: one that came just before the select
        # would not end it, and would lie there until something else did
        before = signal.set_wakeup_fd(wake_w, warn_on_full_buffer=False)
        handlers = {sig: signal.signal(sig, lambda _n, _f: None) for sig in FORWARD}
        if mask is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        try:
            while True:
                watched = [sock, wake_r] + ([notify.sock] if notify else [])
                ready, _, _ = select.select(watched, [], [])
                if wake_r in ready:
                    for n in os.read(wake_r, 64):
                        if n in FORWARD:
                            proto.send_frame(sock, {"signal": n})
                if notify and notify.sock in ready:
                    notify.forward()
                if sock in ready:
                    try:
                        msg, _ = proto.recv_frame(sock)
                    except (EOFError, OSError, proto.ProtocolError) as e:
                        raise Refused(
                            "the namespace service closed the connection"
                        ) from e
                    return finish(msg)
        finally:
            for sig, old in handlers.items():
                signal.signal(sig, old)
            signal.set_wakeup_fd(before)
            os.close(wake_r)
            os.close(wake_w)
            if notify:
                notify.close()


def service_answer(sock: socket.socket) -> dict[str, Any]:
    """The service's next word on a spawn. A connection that ends without one (its worker was ended) is a refusal `up` can say."""
    try:
        return proto.recv_frame(sock)[0]
    except (EOFError, ConnectionResetError) as e:
        raise ServiceRefused(
            "the namespace service closed the connection without an answer (journalctl -u frostline-nsd)"
        ) from e


def wait_small(sock: socket.socket) -> set[int]:
    """A device's two stand-ins only wait for its whole life: the kit's Go helper (resident-worker/launchwait.go) does the rest of
    run_through_service in less memory. This returns when it cannot, or when a stop has come already, and Python waits. The stop
    signals are blocked from here on, so that one is there for Python's handlers.
    -> the signal mask to put back once they are in place"""
    import frostline_resident

    old = signal.pthread_sigmask(signal.SIG_BLOCK, FORWARD)
    if not signal.sigpending() & set(FORWARD):  # Go unblocks them before it listens
        fd = sock.fileno()
        rest = frostline_resident.rest_text(FORWARD, ("f", fd))
        frostline_resident.become(["launch-wait", str(fd)], [fd], rest)
    return old


SIDE_S = 30.0  # a side tool's whole run (a write of one small file)


def run_beside(kind: str, argv: list[str]) -> int:
    """A side tool for a process that still waits for something else (queued_writer while its supervise waits in line,
    record_refusal): stop signals stay blocked for the call and reach this process's own disposition after it, never the
    side tool; the side tool's end status is only its exit code (REV-2646-delta LOW-1: forwarded, a SIGTERM that came as the
    tool ended was lost, and the supervise waited on to SIGKILL). The mask defers a stop, it does not save one: the waiting
    supervise has no forwarders yet, so an unmasked stop would end it at once too; held, it waits for the call's bounds
    (connect and answer 60 s, then SIDE_S), within systemd's 90 s stop timeout in practice"""
    old = signal.pthread_sigmask(signal.SIG_BLOCK, FORWARD)
    try:
        return run_through_service(kind, argv, side=True)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old)


def finish(msg: dict[str, object]) -> int:
    """The process ended: exit as it did (a signal is raised again on this process, which is what the unit's own accounting expects)."""
    sig = msg.get("signal")
    if isinstance(sig, int):
        if sig not in (
            signal.SIGKILL,
            signal.SIGSTOP,
        ):  # always the default action: the kernel refuses to set it
            signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)
        return 128 + sig
    code = msg.get("exit")
    return code if isinstance(code, int) else 2


# ---- a caller outside a user session -------------------------------------------------------------------------------------------

REENTERED = "FROSTLINE_ENTER_UNIT"
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def own_cgroup(path: str = "/proc/self/cgroup") -> str:
    with open(path) as f:
        return next((row[3:].strip() for row in f if row.startswith("0::")), "")


def user_unit_argv(
    args: list[str], unit: str, umask: int, names: list[str]
) -> list[str]:
    """systemd-run's argv for this launcher again, as a unit of the account's user manager. Environment variables are named only
    (systemd-run reads their values from its own environment), so no value is ever in a command line. KillMode=process: the
    detached workers a call starts (the shared-cache build, order passes) outlive the call, as in a login session. With the
    default, the unit's stop SIGTERMed them when the call returned (MEASURED 12-16, hosted runner: the build the install's first
    launch started died 3 s later, from systemd's stop of frostline-enter-*.service, and the Self-test failed)."""
    keep = sorted(
        n
        for n in names
        if ENV_NAME.fullmatch(n) and not n.startswith(("LD_", "PYTHON", "SUDO_"))
    )
    return [
        "/usr/bin/systemd-run",
        "--user",
        "--quiet",
        "--pipe",
        "--wait",
        "--collect",
        "--same-dir",
        f"--unit={unit}",
        f"--property=UMask={umask:04o}",
        "--property=KillMode=process",
        *[f"--setenv={n}" for n in keep],
        "--",
        os.path.realpath(__file__),
        *args,
    ]


def from_a_user_session(args: list[str]) -> int:
    """The service starts a kit tool only in a cgroup below /user.slice, the caller's own. A caller that is part of a system service
    (a CI runner's job, an agent run by a system unit, the installer's `runuser`) therefore runs this launcher again as a unit of
    its own user manager (lingering, which the installer turns on), with the same environment, folder, umask and standard
    descriptors, and passes signals on to it."""
    uid = os.getuid()
    runtime = f"/run/user/{uid}"
    if os.environ.get(REENTERED) or not os.path.exists(f"{runtime}/bus"):
        raise Refused(
            f"your processes are not in a user session and uid {uid} has no user manager to run in: "
            f"sudo loginctl enable-linger {uid}, then run this again"
        )
    os.environ.update(
        XDG_RUNTIME_DIR=runtime,
        DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus",
        **{REENTERED: "1"},
    )
    umask = os.umask(0)
    os.umask(umask)
    unit = f"frostline-enter-{os.getpid()}-{os.urandom(4).hex()}.service"
    # a process group of its own: a signal to the caller's group must reach the unit through this program, not end systemd-run
    child = subprocess.Popen(
        user_unit_argv(args, unit, umask, list(os.environ)), preexec_fn=os.setpgrp
    )

    def pass_on(number: int, _frame: object) -> None:
        subprocess.run(
            [
                "/usr/bin/systemctl",
                "--user",
                "kill",
                "--kill-whom=main",
                f"--signal={number}",
                unit,
            ],
            stderr=subprocess.DEVNULL,
        )

    for sig in FORWARD:
        signal.signal(sig, pass_on)
    code = child.wait()
    return code if code >= 0 else 128 - code


# ---- the operations ------------------------------------------------------------------------------------------------------------


def op_up(args: list[str]) -> int:
    opts, _ = parse_opts(args + ["--"], ("state",))
    if inside_namespace():
        return 0
    ask("ns.up", **({"state": opts["state"]} if "state" in opts else {}))
    return 0


def op_core(args: list[str]) -> int:
    opts, rest = parse_opts(args, ("state",))
    if "state" not in opts:
        raise Refused("core needs --state DIR")
    return run_through_service("core", rest, state=opts["state"])


def op_supervise(args: list[str]) -> int:
    opts, rest = parse_opts(
        args, ("cwd", "stdout", "stderr", "device", "reserve", "queue", "grant")
    )
    cwd = abs_opt(opts, "cwd")
    # the core's memory figure for the device, BYTES or BYTES:uncached (a team box's check_room: arbiter inside_room)
    reserve, _, cache = opts.get("reserve", "").partition(":")
    queue = opts.get(
        "queue", ""
    )  # `up --queue`: seconds to wait in line for a slot (the service clamps it)
    try:
        return run_through_service(
            "supervise",
            rest,
            on_queued=queued_writer(cwd) if cwd else None,
            queue=int(queue) if queue.isdigit() and 0 < int(queue) <= 86400 else None,
            cwd=cwd,
            stdout=abs_opt(opts, "stdout"),
            stderr=abs_opt(opts, "stderr"),
            device=opts.get(
                "device"
            ),  # a label for the team box's slot listing (the service checks it is a plain name)
            reserve=int(reserve) if reserve.isdigit() and len(reserve) <= 15 else None,
            uncached=True if cache == "uncached" else None,
            grant=opts.get(
                "grant"
            ),  # the device's own entries its tree's state folder shows (the service checks each)
        )
    except ServiceRefused as e:
        if cwd:
            record_refusal(cwd, e)
        raise


def queued_writer(controller: str) -> Callable[[dict[str, object]], None]:
    """The spawn's progress in line into the launch's controller (spawn-queued.json), through the same `enter` as record_refusal:
    on every change of place or count, never the same counts twice (the service's 10 s heartbeat; the supervisor adds the time
    waited itself). A change is never held back: lab 10, 12-11, a 2 s limit dropped one and the place shown was 10 s stale. Best
    effort: the wait goes on whatever the write does."""
    last_key: list[tuple[object, ...]] = []

    def write(progress: dict[str, object]) -> None:
        doc = {k: progress.get(k) for k in QUEUED_KEYS if type(progress.get(k)) is int}
        # only what `up` shows: the line's own count and the bound change nothing there
        key = tuple(
            doc.get(k) for k in QUEUED_KEYS if k not in ("waited_s", "waiting", "until")
        )
        if last_key == [key]:
            return
        last_key[:] = [key]
        # in this process: the service runs `enter` for a unit's only live process, which this waiting supervise is (a child
        # would be a second one, and refused); beside the wait, so a stop signal still ends this supervise
        with contextlib.suppress(Refused, OSError, proto.ProtocolError, EOFError):
            run_beside(
                "enter",
                [
                    "/usr/bin/python3",
                    "-B",
                    "-I",
                    os.path.realpath(__file__),
                    "_queued",
                    controller,
                    json.dumps(doc),
                ],
            )

    return write


def record_refusal(controller: str, refusal: ServiceRefused) -> None:
    """The refusal into the launch's controller, where the core's supervisor reads it. This process is outside the account's
    namespace, where the controller is not at that path, so the write is a kit tool the service runs in it (`enter`, which a unit's
    first process may ask for while it is the unit's only process, as its ExecStopPost does). Best effort: the unit's journal has
    the refusal anyway, and the core sees the unit end without a worker."""
    try:
        code = run_beside(
            "enter",
            [
                "/usr/bin/python3",
                "-B",
                "-I",
                os.path.realpath(__file__),
                "_refusal",
                controller,
                refusal.code or "",
                str(refusal)[:REFUSAL_MAX],
            ],
        )
    except (Refused, OSError, EOFError, proto.ProtocolError) as e:
        print(f"frostline-launch: the refusal was not recorded: {e}", file=sys.stderr)
        return
    if code:
        print(
            f"frostline-launch: the refusal was not recorded (exit {code})",
            file=sys.stderr,
        )


def launch_refused(
    state: object, unit: object, device: str | None = None
) -> dict[str, object] | None:
    """(the core's supervisor, in its wait for the first UI) the session record's fields for a launch whose unit ended before its
    worker completed, else None. STATE is the state root and UNIT the launch unit the supervisor named and recorded: they name its
    controller (launch_controller). Before the supervise child started (the service opens worker.stdout and worker.stderr in that
    child only), the refusal this launcher left (record_refusal) is the service's word (lab 7, 12-07: four refused `up`s each
    waited 300 s for a worker). Else the unit's ExecStopPost record (unit-cgroup.json) with no completion.json: no worker runs and
    none will (#3053, lab 2 12-14: a refused tree ended its unit with status 2 in under a second, and the device sat `launching` to
    its 1380 s bound). A worker that completed is the core's own wait's to judge. A slot refusal gets the class and next step
    `up`'s own slot check gives (go/service/verbs/lifecycle/slots.go), for DEVICE, the launch's own."""
    if launch_controller(state, unit) is None or controller_has(
        state, unit, ("completion.json",)
    ):
        return None
    started = _worker_started(state, unit)

    def read(name: str) -> object:
        return controller_json(state, unit, name)

    doc = None if started else read(REFUSAL_FILE)
    if isinstance(doc, dict) and isinstance(doc.get("message"), str) and doc["message"]:
        message = doc["message"][:REFUSAL_MAX]
        code = (
            doc.get("code")
            if isinstance(doc.get("code"), str) and doc.get("code")
            else None
        )
        return {
            "reason": message,
            "refusal_code": code,
            **refusal_answer(message, code, device),
        }
    ended = read("unit-cgroup.json")
    if not isinstance(ended, dict):
        return None
    how = ", ".join(
        f"{k.replace('_', ' ')} {ended[k]}"
        for k in ("service_result", "exit_status")
        if ended.get(k)
    )
    journal = (
        f"journalctl --user -u {unit}"
        if isinstance(unit, str) and unit
        else "the launch unit's journal"
    )
    said = last_diagnostic_line(
        read_controller(state, unit, "worker.stderr", 8192, tail=True) or b"", 450
    )  # #3053: the unit's own last words (a refused tree)
    message = (
        f"the launch unit ended{f' ({how})' if how else ''} before its worker {'finished' if started else 'started'}"
        f"{f': {said}' if said else ''} ({journal} says why)"
    )
    return {
        "reason": message,
        "refusal_code": None,
        **refusal_answer(message, None, device),
    }


def last_diagnostic_line(path: str | os.PathLike[str] | bytes, cap: int) -> str | None:
    """A bounded, scrubbed line from a failing launcher, preferring its own error over trailing chatter (PATH, or its tail's
    bytes)."""
    try:
        if isinstance(path, bytes):
            tail = path
        else:
            with open(path, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 8192))
                tail = f.read()
    except OSError:
        return None
    lines = [line.strip() for line in tail.splitlines() if line.strip()]
    if not lines:
        return None
    line = next(
        (
            line
            for line in reversed(lines)
            if re.search(rb"(?:^|: )(?:error|blocked|refused):", line, re.I)
        ),
        lines[-1],
    )  # scrub whole, cut after (canon's audit of #695, F1)
    try:
        import frostline_scrub as FR

        line = FR.scrub_bytes(line, (), redact_ip_email=False)
    except Exception:  # noqa: BLE001 - no scrubber, no line
        return None
    return line.decode("utf-8", "replace")[:cap]


def state_root() -> str:
    """the state root a launch's controller is derived from, for every reader: FROSTLINE_STATE,
    which frostline_config.resolve() exports in an installed kit; '' without it, on the lab route (_lab_route)"""
    return os.environ.get("FROSTLINE_STATE") or ""


# The lab route (labs 2 and 3: launch.py's `not INSTALLED` branch) hands the launch to the lab's frozen root launcher, outside
# the kit, which makes LAB_STATE/launch/.local/controller-runs/app-h85-I-<unit suffix> and names it in launch.stdout
# (canary 12-12, MEASURED on lab 3: launch 700, .local 775, controller-runs 775, the controller 700, app.stdout 664,
# all the lab account's with its private group). This branch goes away when the canary build stage moves to the installed route.
LAB_CONTROLLERS = ("launch", ".local", "controller-runs")


def _lab_route(state: object) -> bool:
    """STATE is the lab route's: no installed kit (launch.py's INSTALLED: FROSTLINE_HOME, which frostline_config.resolve()
    exports for one) and STATE '' or LAB_STATE, the lab's own state (launch.py's FL_STATE there)"""
    if os.environ.get("FROSTLINE_HOME") or not isinstance(state, (str, os.PathLike)):
        return False
    import frostline_config as FC

    return os.fspath(state) in ("", os.fspath(FC.LAB_STATE))


def _private_group(gid: int) -> bool:
    """GID is this uid's own group: its primary group, with no listed member and no other account's primary group. The lab
    route's frozen launcher writes under umask 002, so its folders and files are group-writable; that group must be ours alone"""
    import grp
    import pwd

    uid = os.getuid()
    try:
        if pwd.getpwuid(uid).pw_gid != gid or grp.getgrgid(gid).gr_mem:
            return False
        return all(p.pw_uid == uid or p.pw_gid != gid for p in pwd.getpwall())
    except KeyError:
        return False


def _lab_mode_ok(st: os.stat_result) -> bool:
    """the lab route's rule for a folder or file of its controller chain: this uid's, writable by no other account (group-write
    only through this uid's private group, _private_group)"""
    mode = stat.S_IMODE(st.st_mode)
    return (
        st.st_uid == os.getuid()
        and not mode & 0o002
        and (not mode & 0o020 or _private_group(st.st_gid))
    )


def launch_controller(state: object, unit: object) -> tuple[str, str] | None:
    """(controller, unit) of the launch unit UNIT, else None. SEC-2632 F1, as run.sh's control_dir: launch.py names the
    controller STATE/controller-runs/app-h85-I-<unit suffix> (launch_names), the lab route's launcher
    LAB_STATE/launch/.local/controller-runs/app-h85-I-<unit suffix> (_lab_route), so it is derived from the unit the
    supervisor named before anything was spawned, never read from RUN/run/launch.stdout, which a writer of the run folder could
    point at another launch's controller or anywhere (launch.stdout is only checked against it: stdout_names_controller). A
    unit that is not a launch unit name, or a link on the way, is None."""
    if not isinstance(state, (str, os.PathLike)) or not isinstance(unit, str):
        return None
    if not FUN.NAME.fullmatch(unit):
        return None
    fd = _controller_fd(state, unit)
    if fd is None:
        return None
    os.close(fd)
    return _controller_path(state, unit), unit


def _controller_path(state: str | os.PathLike[str], unit: str) -> str:
    name = "app-h85-I-" + unit[len(FUN.PREFIX) :]
    if _lab_route(state):
        import frostline_config as FC

        return os.path.join(FC.LAB_STATE, *LAB_CONTROLLERS, name)
    return os.path.join(os.fspath(state), "controller-runs", name)


def stdout_names_controller(text: str, state: object, unit: object) -> bool:
    """launch.stdout (TEXT, the device's to write) names no controller, or names UNIT's own (launch_controller's path): a
    reader that has launch.stdout takes nothing when it names another (the path is derived, never read from it)"""
    named = set(re.findall(r'"controller": "([^"]+)"', text))
    if not named:
        return True
    found = launch_controller(state, unit)
    return found is not None and named == {found[0]}


def _own_folder(
    name: str, dir_fd: int | None = None, private: bool = False, lab: bool = False
) -> int | None:
    """a descriptor of the folder NAME (beneath DIR_FD) if it is a folder this uid owns, not a link, 0700 when PRIVATE and else
    writable by nobody else (launch.py's rule, SEC-2703 N-1); LAB: the lab route's rule instead (_lab_mode_ok); else None"""
    try:
        fd = os.open(
            name,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=dir_fd,
        )
    except (OSError, TypeError, ValueError):
        return None
    st = os.fstat(fd)
    mode = stat.S_IMODE(st.st_mode)
    if lab:
        ok = _lab_mode_ok(st)
    else:
        ok = st.st_uid == os.getuid() and not (
            mode != 0o700 if private else mode & 0o022
        )
    if not ok:
        os.close(fd)
        return None
    return fd


def _controller_fd(state: object, unit: object) -> int | None:
    """a descriptor of UNIT's controller (launch_controller), opened folder by folder with no link followed:
    the readers below read through it, so a controller swapped for a link after the check is never read"""
    if not isinstance(state, (str, os.PathLike)) or not isinstance(unit, str):
        return None
    if not FUN.NAME.fullmatch(unit):
        return None
    name = "app-h85-I-" + unit[len(FUN.PREFIX) :]
    if _lab_route(state):
        return _open_lab_controller(name)
    if not os.path.isabs(
        os.fspath(state)
    ):  # never a folder relative to where the reader runs
        return None
    return _open_controller(os.fspath(state), name)


def _open_controller(state: str, name: str) -> int | None:
    runs = _own_folder(os.path.join(state, "controller-runs"), private=True)
    if runs is None:
        return None
    try:
        return _own_folder(name, runs)
    finally:
        os.close(runs)


def _open_lab_controller(name: str) -> int | None:
    """the lab route's controller NAME: LAB_STATE/launch this uid's and exactly 0700 (SEC-2729 L-1/L-2: owner-only
    at the top, so neither an ACL that shows as group-write nor a group the passwd/group enumeration cannot see, e.g. under
    sssd, reaches below it; MEASURED 700 on lab 3), every folder below it by the lab rule (_lab_mode_ok)"""
    import frostline_config as FC

    fd = _own_folder(os.path.join(FC.LAB_STATE, LAB_CONTROLLERS[0]), private=True)
    for part in (*LAB_CONTROLLERS[1:], name):
        if fd is None:
            return None
        below = _own_folder(part, fd, lab=True)
        os.close(fd)
        fd = below
    return fd


def read_controller(
    state: object, unit: object, name: str, limit: int = 1 << 16, tail: bool = False
) -> bytes | None:
    """at most LIMIT bytes (the last LIMIT with TAIL) of the file NAME in UNIT's own controller (launch_controller), read through
    the controller's descriptor (_controller_fd): a regular file this uid owns (on the lab route by _lab_mode_ok), no link
    followed, no FIFO waited on; else None"""
    ctl = _controller_fd(state, unit)
    if ctl is None:
        return None
    try:
        fd = os.open(
            name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=ctl,
        )
    except OSError:
        return None
    finally:
        os.close(ctl)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            return None
        if _lab_route(state) and not _lab_mode_ok(st):
            return None
        if tail:
            os.lseek(fd, max(0, st.st_size - limit), os.SEEK_SET)
        return os.read(fd, limit)
    except OSError:
        return None
    finally:
        os.close(fd)


def controller_has(state: object, unit: object, names: tuple[str, ...]) -> bool:
    """any of NAMES is in UNIT's own controller (as an entry, a link too), looked up through its descriptor (_controller_fd)"""
    ctl = _controller_fd(state, unit)
    if ctl is None:
        return False
    try:
        for n in names:
            with contextlib.suppress(OSError):
                os.stat(n, dir_fd=ctl, follow_symlinks=False)
                return True
        return False
    finally:
        os.close(ctl)


def create_controller_file(state: object, unit: object, name: str, data: bytes) -> bool:
    """write DATA to a new file NAME in UNIT's own controller, through its descriptor (_controller_fd): never over a file that
    is there, never through a link. -> whether it was written"""
    ctl = _controller_fd(state, unit)
    if ctl is None:
        return False
    try:
        fd = os.open(
            name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=ctl,
        )
    except OSError:
        return False
    finally:
        os.close(ctl)
    try:
        os.write(fd, data)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _worker_started(state: object, unit: object) -> bool:
    """the service opened worker.stdout or worker.stderr in the supervise child: a worker ran"""
    return controller_has(
        state, unit, ("worker.stdout", "worker.stderr", "completion.json")
    )


def _unstarted_controller(state: object, unit: object) -> tuple[str, str] | None:
    """(controller, unit) of a launch whose unit's supervise child has not started (launch_controller), else None:
    once the service opened worker.stdout or worker.stderr in that child, a worker ran and nothing there is the service's word"""
    found = launch_controller(state, unit)
    return None if found is None or _worker_started(state, unit) else found


def controller_json(state: object, unit: object, name: str) -> object:
    """the JSON in the file NAME of UNIT's own controller (read_controller, at most 64 KiB), None when there is none or not JSON"""
    raw = read_controller(state, unit, name)
    try:
        return json.loads(raw) if raw is not None else None
    except ValueError:
        return None


def launch_queued(state: object, unit: object) -> dict[str, object] | None:
    """(the core's supervisor, `up --queue`) the spawn's place in line while its unit's supervise waits for a device slot
    (spawn-queued.json, the counts of QUEUED_KEYS and when they were written), else None: not queued, refused, or started"""
    found = _unstarted_controller(state, unit)
    if found is None:
        return None
    doc = controller_json(state, unit, QUEUED_FILE)
    if not isinstance(doc, dict) or isinstance(
        controller_json(state, unit, REFUSAL_FILE), dict
    ):
        return None
    out: dict[str, object] = {k: doc[k] for k in QUEUED_KEYS if type(doc.get(k)) is int}
    if isinstance(doc.get("t"), (int, float)):
        out["t"] = doc["t"]
    return out


def queue_turn(
    s: dict[str, object], state: object, update: Callable[..., object], deadline: float
) -> float:
    """(the core's supervisor, `up --queue`) while the launch's unit waits in line, the record's `queue` says its place (on a change,
    or every 10 s of waiting) and the first-UI clock does not run: -> the first-UI deadline, from now while in line. Once the
    unit's worker started the record says `granted`, with how long it waited (`waited_s`, 0 when it never did): the session's
    bound counts from the grant, and an `up` whose caller goes stops only a launch not granted yet (lifecycle leaveLine)."""
    now, queue = time.time(), s.get("queue")
    seen = queue if isinstance(queue, dict) else None
    if seen is not None and seen.get("granted"):  # once: nothing to read again
        return deadline
    doc = launch_queued(
        state, s.get("unit")
    )  # the unit the supervisor named (SEC-2632 F1)
    if doc is None:
        if _worker_started(state, s.get("unit")):
            since = seen.get("since") if seen is not None else None
            waited = (
                max(0, round(now - since)) if isinstance(since, (int, float)) else 0
            )  # REV-2646 #9: to the grant
            update(
                queue={
                    **(seen or {}),
                    "granted": True,
                    "position": None,
                    "ahead": None,
                    "waited_s": waited,
                }
            )
        return deadline
    until = doc.get("until")
    if (
        isinstance(until, int) and now > until + 60
    ):  # REV-2646 #5: a place left behind by a launcher that died
        return deadline
    t, before = doc.pop("t", now), doc.get("waited_s")
    t = t if isinstance(t, (int, float)) else now
    since = t - (before if type(before) is int else 0)  # when it entered the line
    doc["since"], doc["waited_s"] = round(since, 1), max(0, int(now - since))
    if (
        seen is None
        or {**doc, "waited_s": 0} != {**seen, "waited_s": 0}
        or doc["waited_s"] - (w if type(w := seen.get("waited_s")) is int else 0) >= 10
    ):
        update(queue=doc)
    ui = s.get("ui_timeout")
    return max(deadline, now + (ui if isinstance(ui, (int, float)) and ui > 0 else 300))


def refusal_answer(
    message: str, code: str | None, device: str | None = None
) -> dict[str, object]:
    """-> failure_kind, the way on (frostline_errors.failure_fields) and, for a slot refusal, failure_class and failure_reason (the arbiter's words
    name its cap)"""
    import frostline_errors as ERR

    if code != "slots":
        return {
            "failure_kind": "launch-refused",
            **ERR.failure_fields(ERR.Step("autopsy"), device),
        }
    kind, reason = "full", "slots"
    if "memory share" in message:
        reason = "memory-share"
        step = ERR.Step("limits", hint="your memory share, and what raises it")
        if "cache-ready" in message:
            step = ERR.Step(
                "wait",
                "--for",
                "cache-ready",
                hint="then the same up: with the shared cache a device needs a quarter of the memory",
            )
    elif message.startswith("this box"):
        step = ERR.Step(
            "team",
            "ls",
            "--devices",
            hint="it says who holds the box's slots: the same up again when a device is down; an administrator raises the box's limit with "
            "`team box --slots`",
        )
    else:
        kind = "busy"
        step = ERR.Step(
            "device",
            "list",
            hint="end a device of yours that you no longer need, or ask an administrator to raise your limit with `team set --slots`",
        )
    return {
        "failure_kind": "slots",
        "failure_class": kind,
        "failure_reason": reason,
        **ERR.failure_fields(step, device),
    }


def op_refusal(args: list[str]) -> int:
    """(in the account's namespace) CONTROLLER CODE MESSAGE -> CONTROLLER/spawn-refused.json"""
    if len(args) != 3 or not args[0].startswith("/") or "\0" in args[0]:
        raise Refused("usage: _refusal CONTROLLER CODE MESSAGE")
    write_controller(
        args[0],
        REFUSAL_FILE,
        {"code": args[1] or None, "message": args[2][:REFUSAL_MAX], "t": time.time()},
    )
    return 0


def op_queued(args: list[str]) -> int:
    """(in the account's namespace) CONTROLLER JSON -> CONTROLLER/spawn-queued.json: the counts of QUEUED_KEYS only"""
    if (
        len(args) != 2
        or not args[0].startswith("/")
        or "\0" in args[0]
        or len(args[1]) > REFUSAL_MAX
    ):
        raise Refused("usage: _queued CONTROLLER JSON")
    try:
        got = json.loads(args[1])
    except ValueError as e:
        raise Refused("usage: _queued CONTROLLER JSON") from e
    if not isinstance(got, dict):
        raise Refused("usage: _queued CONTROLLER JSON")
    doc: dict[str, object] = {k: got[k] for k in QUEUED_KEYS if type(got.get(k)) is int}
    write_controller(args[0], QUEUED_FILE, doc | {"t": time.time()})
    return 0


def write_controller(controller: str, name: str, doc: dict[str, object]) -> None:
    """CONTROLLER/NAME, written whole (a temporary file renamed in the folder), never through a link: CONTROLLER is
    STATE/controller-runs/app-h85-I-*, opened folder by folder as the readers open it (_open_controller, SEC-2703 N-3)"""
    runs, ctl = os.path.split(os.path.normpath(controller))
    folder = None
    if (
        os.path.isabs(controller)
        and os.path.basename(runs) == "controller-runs"
        and ctl.startswith("app-h85-I-")
    ):
        folder = _open_controller(os.path.dirname(runs), ctl)
    if folder is None:
        raise Refused(f"{controller}: not a launch controller of this account's")
    try:
        tmp = f".{name}.{os.getpid()}"
        fd = os.open(
            tmp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=folder,
        )
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(doc) + "\n")
        os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
    finally:
        os.close(folder)


def op_enter(args: list[str]) -> int:
    opts, rest = parse_opts(args, ("cwd", "stdout", "stderr", "state"))
    if not own_cgroup().startswith("/user.slice/"):
        return from_a_user_session(["enter", *args])
    os.environ.pop(REENTERED, None)
    return run_through_service(
        "enter",
        rest,
        cwd=abs_opt(opts, "cwd"),
        stdout=abs_opt(opts, "stdout"),
        stderr=abs_opt(opts, "stderr"),
        state=opts.get("state"),
    )


def op_tree(args: list[str]) -> int:
    env: dict[str, str] = {}
    i = 0
    localhost = None
    if args[:1] == ["--own-localhost"]:
        localhost, args = "own", args[1:]
    while args[i : i + 1] == [
        "--env"
    ]:  # the worker's environment: NAME=VALUE, as many as it needs
        name, sep, value = (
            args[i + 1 : i + 2][0].partition("=") if len(args) > i + 1 else ("", "", "")
        )
        if not sep or not name:
            raise Refused(
                "usage: tree [--own-localhost] [--env NAME=VALUE]... -- WORKER.py ARGS"
            )
        env[name] = value
        i += 2
    if args[i : i + 1] != ["--"] or len(args) < i + 2:
        raise Refused(
            "usage: tree [--own-localhost] [--env NAME=VALUE]... -- WORKER.py ARGS"
        )
    return run_through_service("tree", args[i + 1 :], tree_env=env, localhost=localhost)


def op_sync(accounts: list[str]) -> int:
    """The installer's (root): a team box's members pick up the kit that is now active, and /proc is hidden between them; a
    /proc that could not be hidden is said on stderr and fails the call (the box would show each member the others' processes).
    Without a team: the ACCOUNTS named, which installed Frostline for themselves, and /proc stays as it is."""
    reply = ask("team.sync", **({"accounts": accounts} if accounts else {}))
    processes = str(reply.get("processes") or "")
    print(
        json.dumps(
            {
                "restarted": reply.get("restarted"),
                "skipped": reply.get("skipped"),
                "deferred": reply.get("deferred"),
                "silent": reply.get("silent"),
                "processes": processes,
            }
        )
    )
    if processes.startswith("failed"):
        print(
            f"frostline: team box: /proc is not hidden between members ({processes})",
            file=sys.stderr,
        )
        return 1
    return 0


def op_selftest() -> int:
    reply = ask("ns.selftest")
    print(json.dumps({"ok": True, "uid": reply.get("uid")}))
    return 0


def op_status() -> int:
    reply = ask("hello")
    print(
        json.dumps(
            {
                "up": reply.get("up"),
                "inside": inside_namespace(),
                "kit": reply.get("kit"),
                "class": reply.get("class"),
            }
        )
    )
    return 0 if reply.get("up") or inside_namespace() else 1


def op_down() -> int:
    ask("ns.down")
    return 0


def main(argv: list[str]) -> int:
    try:
        if not argv:
            print((__doc__ or "").split("\n\n")[0], file=sys.stderr)
            return 2
        op, args = argv[0], argv[1:]
        if op == "up":
            return op_up(args)
        if op == "down":
            return op_down()
        if op == "status":
            return op_status()
        if op == "selftest":
            return op_selftest()
        if op == "core":
            return op_core(args)
        if op == "supervise":
            return op_supervise(args)
        if op == "sync":
            return op_sync(args)
        if op == "enter":
            return op_enter(args)
        if op == "tree":
            return op_tree(args)
        if op == "_refusal":
            return op_refusal(args)
        if op == "_queued":
            return op_queued(args)
        raise Refused(f"unknown operation {op}")
    except Refused as e:
        print(f"frostline-launch: refused: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"frostline-launch: {e}", file=sys.stderr)
        return 2


def _exit(code: int) -> NoReturn:
    sys.exit(code)


if __name__ == "__main__":
    _exit(main(sys.argv[1:]))
