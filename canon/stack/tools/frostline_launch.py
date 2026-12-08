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
import subprocess
import sys
import time
from typing import NoReturn

HERE = os.path.dirname(os.path.realpath(__file__))
KIT = os.path.dirname(os.path.dirname(HERE))  # <kit>/stack/tools/frostline_launch.py
sys.path.insert(0, HERE)

import frostline_nsproto as proto  # noqa: E402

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
    """The service answered the spawn with a refusal (its `code`: `slots` for a team box's cap, ARBITER.md): nothing was started."""

    def __init__(self, message: str, code: object = None) -> None:
        super().__init__(message)
        self.code = code if isinstance(code, str) else None


# The controller file a device unit's refused `supervise` leaves for the core's supervisor, which fails the launch with its words
# at once (lab 7, 12-07: the arbiter refused 4 of 8 concurrent launches and each `up` waited its whole 300 s for a worker).
REFUSAL_FILE = "spawn-refused.json"
REFUSAL_MAX = 2000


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


def mount_request(
    argv: list[str], uid: int | None = None, timeout: float = 25
) -> tuple[int, str]:
    """-> (rc, stderr text). A plain function: it needs no capability, so any process of the account may call it; the service
    refuses what is not a launch's own mount."""
    try:
        reply = proto.call("mount", {"argv": list(argv), "kit": KIT}, timeout=timeout)
    except (proto.ProtocolError, OSError, EOFError) as e:
        return 2, f"frostline-nsd: {e}"
    if not reply.get("ok"):
        return 2, "frostline-nsd: " + str(reply.get("err", "refused"))
    return int(reply["rc"]), str(reply.get("err", ""))  # type: ignore[call-overload]


def mount_client(argv: list[str]) -> int:
    """frostline_mount.py's entry inside the account's namespace (no sudo there): the same three verbs, asked of the service."""
    if argv[:1] not in (["mount"], ["tmpfs"], ["umount"]):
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


def run_through_service(kind: str, argv: list[str], **fields: object) -> int:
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
        proto.send_frame(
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
        reply, _ = proto.recv_frame(sock)
        if not reply.get("ok"):
            raise ServiceRefused(str(reply.get("err", "refused")), reply.get("code"))
        if notify and isinstance(reply.get("pid"), int):
            notify.core_pid = reply["pid"]
        sock.settimeout(None)
        wake_r, wake_w = os.pipe()
        os.set_blocking(wake_w, False)
        for sig in FORWARD:
            signal.signal(sig, lambda n, _f: os.write(wake_w, bytes([n])))
        try:
            while True:
                watched = [sock, wake_r] + ([notify.sock] if notify else [])
                ready, _, _ = select.select(watched, [], [])
                if wake_r in ready:
                    for n in os.read(wake_r, 64):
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
            if notify:
                notify.close()


def finish(msg: dict[str, object]) -> int:
    """The process ended: exit as it did (a signal is raised again on this process, which is what the unit's own accounting expects)."""
    sig = msg.get("signal")
    if isinstance(sig, int):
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
    (systemd-run reads their values from its own environment), so no value is ever in a command line."""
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
    opts, rest = parse_opts(args, ("cwd", "stdout", "stderr", "device"))
    cwd = abs_opt(opts, "cwd")
    try:
        return run_through_service(
            "supervise",
            rest,
            cwd=cwd,
            stdout=abs_opt(opts, "stdout"),
            stderr=abs_opt(opts, "stderr"),
            device=opts.get(
                "device"
            ),  # a label for the team box's slot listing (the service checks it is a plain name)
        )
    except ServiceRefused as e:
        if cwd:
            record_refusal(cwd, e)
        raise


def record_refusal(controller: str, refusal: ServiceRefused) -> None:
    """The refusal into the launch's controller, where the core's supervisor reads it. This process is outside the account's
    namespace, where the controller is not at that path, so the write is a kit tool the service runs in it (`enter`, which a unit's
    first process may ask for while it is the unit's only process, as its ExecStopPost does). Best effort: the unit's journal has
    the refusal anyway, and the core sees the unit end without a worker."""
    try:
        code = run_through_service(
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
    except (Refused, OSError) as e:
        print(f"frostline-launch: the refusal was not recorded: {e}", file=sys.stderr)
        return
    if code:
        print(
            f"frostline-launch: the refusal was not recorded (exit {code})",
            file=sys.stderr,
        )


def launch_refused(run: object) -> dict[str, object] | None:
    """(the core's supervisor, in its wait for the first UI) the session record's fields for a launch whose unit's supervise never
    ran, else None. RUN is the launch's run folder; RUN/run/launch.stdout names its controller and unit. Either the refusal this
    launcher left (record_refusal), or the unit's ExecStopPost record (unit-cgroup.json) with no sign the supervise child ever
    existed (the service opens worker.stdout and worker.stderr in that child only): no worker runs and none will (lab 7, 12-07:
    four refused `up`s each waited 300 s for one). A worker that ran and ended is the core's own wait's to judge. A slot refusal
    gets the class and next step `up`'s own slot check gives (go/service/verbs/lifecycle/slots.go)."""
    if not isinstance(run, (str, os.PathLike)):
        return None
    launched: dict[str, object] = {}
    try:
        with open(os.path.join(os.fspath(run), "run", "launch.stdout"), "rb") as f:
            for line in f.read(1 << 20).decode(errors="replace").splitlines():
                if line.startswith('{"controller"'):
                    with contextlib.suppress(ValueError):
                        launched = json.loads(line)
    except OSError:
        return None
    ctl, unit = launched.get("controller"), launched.get("unit")
    if not isinstance(ctl, str) or not ctl.startswith("/"):
        return None

    def read(name: str) -> object:
        try:
            with open(os.path.join(ctl, name), "rb") as f:
                return json.loads(f.read(1 << 16))
        except (OSError, ValueError):
            return None

    if any(  # the supervise child existed: a worker ran, and nothing it wrote is the service's refusal
        os.path.lexists(os.path.join(ctl, n))
        for n in ("worker.stdout", "worker.stderr", "completion.json")
    ):
        return None
    doc = read(REFUSAL_FILE)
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
            **refusal_answer(message, code),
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
    message = f"the launch unit ended{f' ({how})' if how else ''} before its worker started ({journal} says why)"
    return {"reason": message, "refusal_code": None, **refusal_answer(message, None)}


def refusal_answer(message: str, code: str | None) -> dict[str, str]:
    """-> failure_kind, failure_next and, for a slot refusal, failure_class and failure_reason (the arbiter's words name its cap)"""
    if code != "slots":
        return {"failure_kind": "launch-refused", "failure_next": "frostline autopsy"}
    if "memory share" in message:
        return {
            "failure_kind": "slots",
            "failure_class": "full",
            "failure_reason": "memory-share",
            "failure_next": "frostline limits   (your memory share, and what raises it)",
        }
    if message.startswith("this box"):
        return {
            "failure_kind": "slots",
            "failure_class": "full",
            "failure_reason": "slots",
            "failure_next": "frostline team ls --devices   (who holds the box's slots), then retry when a device is down;"
            " an administrator raises the box's limit: sudo frostline team box --slots N",
        }
    return {
        "failure_kind": "slots",
        "failure_class": "busy",
        "failure_reason": "slots",
        "failure_next": "frostline down --device NAME   (or ask an administrator to raise the limit: sudo frostline team set"
        " NAME --slots N)",
    }


def op_refusal(args: list[str]) -> int:
    """(in the account's namespace) CONTROLLER CODE MESSAGE -> CONTROLLER/spawn-refused.json, written whole (a temporary file
    renamed in the folder), never through a link."""
    if len(args) != 3 or not args[0].startswith("/") or "\0" in args[0]:
        raise Refused("usage: _refusal CONTROLLER CODE MESSAGE")
    folder = os.open(
        args[0], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    )
    try:
        doc = {
            "code": args[1] or None,
            "message": args[2][:REFUSAL_MAX],
            "t": time.time(),
        }
        tmp = f".{REFUSAL_FILE}.{os.getpid()}"
        fd = os.open(
            tmp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=folder,
        )
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(doc) + "\n")
        os.replace(tmp, REFUSAL_FILE, src_dir_fd=folder, dst_dir_fd=folder)
    finally:
        os.close(folder)
    return 0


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
    while args[i : i + 1] == [
        "--env"
    ]:  # the worker's environment: NAME=VALUE, as many as it needs
        name, sep, value = (
            args[i + 1 : i + 2][0].partition("=") if len(args) > i + 1 else ("", "", "")
        )
        if not sep or not name:
            raise Refused("usage: tree [--env NAME=VALUE]... -- WORKER.py ARGS")
        env[name] = value
        i += 2
    if args[i : i + 1] != ["--"] or len(args) < i + 2:
        raise Refused("usage: tree [--env NAME=VALUE]... -- WORKER.py ARGS")
    return run_through_service("tree", args[i + 1 :], tree_env=env)


def op_sync() -> int:
    """The installer's (root): a team box's members pick up the kit that is now active, and /proc is hidden between them; a
    /proc that could not be hidden is said on stderr and fails the call (the box would show each member the others' processes)."""
    reply = ask("team.sync")
    processes = str(reply.get("processes") or "")
    print(
        json.dumps(
            {
                "restarted": reply.get("restarted"),
                "skipped": reply.get("skipped"),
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
            return op_sync()
        if op == "enter":
            return op_enter(args)
        if op == "tree":
            return op_tree(args)
        if op == "_refusal":
            return op_refusal(args)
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
