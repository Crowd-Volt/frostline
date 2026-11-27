"""Where a served member's calls to the service user run.

A served MCP session runs in frostline-mcp@NAME. Every process it starts inherits that unit's restrictions (capability
bound, syscall filter, RestrictSUIDSGID, umask), `sudo -u frostline bin/frostline` included, and with it a device's
supervisor, runner and resident worker and the root helpers of a teardown. Those cannot run under them (measured: a
teardown fails and a `look` waits 10 s). So bin/frostline, started by sudo in a process with a syscall filter, runs this:
the same call goes on as a transient service of the service user's own manager (user@UID.service), which has no filter
and the full capability bound. This process stays behind as the relay. It hands over its standard descriptors and the
environment sudo kept, forwards SIGTERM, SIGINT and SIGHUP, and returns the exit status.

All of one member's services share the slice frostline-served-MEMBERUID.slice, which holds their memory and task limits.
They cover what a call starts and leaves running here (the supervisor, runner and resident worker of each device), not
the app, which runs in launch units of its own.
"""

import json
import os
import re
import secrets
import select
import signal
import subprocess
import sys
from pathlib import Path
from types import FrameType

SYSTEMD_RUN = "/usr/bin/systemd-run"
SYSTEMCTL = "/usr/bin/systemctl"
CGROUP_ROOT = Path("/sys/fs/cgroup")
# One member's device cap is 3. Measured on lab 5 with 3 devices up: peak 3.4 GiB with cold caches, almost all of it page
# cache the kernel can take back, and 160 tasks.
MEMORY_MAX_BYTES = 4 << 30
TASKS_MAX = 1024
# property -> (its value, the cgroup file that shows it, how a message says it)
LIMITS = {
    "MemoryMax": (str(MEMORY_MAX_BYTES), "memory.max", "4 GiB of memory"),
    "TasksMax": (str(TASKS_MAX), "pids.max", "1024 processes and threads"),
}
# The supervisor outlives the call that started it, so ending the call's service ends its main process only. UMask is what
# sudo gives an ssh session: the calling unit's own umask must not reach the device's files.
PROPERTIES = ("KillMode=process", "UMask=0022")
FORWARDED = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
# Set to the caller's /proc/self/cgroup: what a check of "where was I started from" reads once the call has moved
# (frostline_run_session). It also stops a second move. sudo drops it from a member's own environment.
ORIGIN_ENV = "FROSTLINE_ORIGIN_CGROUP"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def slice_name(member_uid: str) -> str:
    if not member_uid.isdigit():
        raise ValueError("no member uid from sudo")
    return f"frostline-served-{member_uid}.slice"


def command(
    unit: str, member: str, directory: str, names: list[str], argv: list[str]
) -> list[str]:
    """The systemd-run line. Words are passed as they are: no $VARIABLE expansion, and a fixed description so the journal
    never shows them."""
    line = [
        SYSTEMD_RUN,
        "--user",
        "--wait",
        "--pipe",
        "--quiet",
        "--expand-environment=no",
        "--unit=" + unit,
        "--slice=" + member,
        "--description=frostline served call",
        "--working-directory=" + directory,
    ]
    for prop in PROPERTIES:
        line += ["-p", prop]
    line += ["--setenv=" + name for name in names if _NAME.match(name)]
    return [*line, "--", *argv]


def _systemctl(*words: str) -> str:
    done = subprocess.run(
        [SYSTEMCTL, "--user", *words],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if done.returncode:
        raise OSError((done.stderr.strip() or "systemctl --user failed")[:300])
    return done.stdout.strip()


def _slice_dir(member: str) -> Path:
    own = "/user.slice/user-{0}.slice/user@{0}.service".format(os.getuid())
    return (
        CGROUP_ROOT
        / own.lstrip("/")
        / "frostline.slice"
        / "frostline-served.slice"
        / member
    )


def _limit(member: str) -> None:
    """Puts the limits on the member's slice unless its cgroup already has every one of them (a new kit may change one). A
    failure ends the call: a device never starts without its limits."""
    directory = _slice_dir(member)
    try:
        current = all(
            (directory / file).read_text().strip() == value
            for value, file, _ in LIMITS.values()
        )
    except OSError:
        current = False
    if not current:
        _systemctl(
            "set-property",
            "--runtime",
            member,
            *(f"{name}={value}" for name, (value, _, _) in LIMITS.items()),
        )


def counters(directory: Path) -> dict[str, int]:
    """How often the slice has hit each limit: memory.events oom_kill and pids.events max."""
    found = {"MemoryMax": 0, "TasksMax": 0}
    for limit, name, key in (
        ("MemoryMax", "memory.events", "oom_kill"),
        ("TasksMax", "pids.events", "max"),
    ):
        try:
            text = (directory / name).read_text()
        except OSError:
            continue
        for row in text.splitlines():
            if row.split()[0] == key:
                found[limit] = int(row.split()[1])
    return found


def limit_message(before: dict[str, int], after: dict[str, int]) -> str | None:
    hit = [said for name, (_, _, said) in LIMITS.items() if after[name] > before[name]]
    if not hit:
        return None
    return (
        "this call failed because your served devices reached the limit they share: "
        f"{' and '.join(hit)}. Take a device down, or use fewer at once"
    )


def _report(message: str, argv: list[str]) -> None:
    sys.stderr.write(f"frostline: {message}\n")
    # A tool call reads the last line of stdout as its answer. run-session's stdout is a framed protocol.
    if "run-session" not in argv and (
        "--json" in argv or os.environ.get("FROSTLINE_OUTPUT") == "json"
    ):
        record = {
            "ok": False,
            "error": "full",
            "message": message,
            "next": "frostline devices",
        }
        sys.stdout.write("\n" + json.dumps(record) + "\n")
    sys.stdout.flush()


def _directory() -> str:
    try:
        here = os.getcwd()
    except OSError:
        return "/"
    return here if os.access(here, os.X_OK) else "/"


def main(argv: list[str]) -> int:
    if not argv:
        return 2
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    os.environ[ORIGIN_ENV] = Path("/proc/self/cgroup").read_text().strip()
    # A forwarded signal is only written to this pipe (its number, by set_wakeup_fd): the wait below acts on it.
    woken, waker = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    signal.set_wakeup_fd(waker)
    for number in FORWARDED:
        signal.signal(number, _ignore)
    try:
        member = slice_name(os.environ.get("SUDO_UID", ""))
        _limit(member)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        _report(f"the box could not prepare the service for this call: {error}", argv)
        return 3
    before = counters(_slice_dir(member))
    unit = f"frostline-served-{secrets.token_hex(8)}.service"
    # In a group of its own, so that a signal to this one's group reaches the relay only.
    child = subprocess.Popen(
        command(unit, member, _directory(), sorted(os.environ), argv),
        start_new_session=True,
    )
    status = _wait(child, unit, woken)
    if status:
        if message := limit_message(before, counters(_slice_dir(member))):
            _report(message, argv)
        # A failed unit stays loaded until it is reset; one that is already gone refuses, which is fine.
        subprocess.run(
            [SYSTEMCTL, "--user", "reset-failed", unit],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
        )
    return status if status >= 0 else 128 - status


def _ignore(_number: int, _frame: FrameType | None) -> None:
    pass


def _wait(child: "subprocess.Popen[bytes]", unit: str, woken: int) -> int:
    """Waits for systemd-run, passing each signal on to the service's main process. A signal that arrives before the
    service exists is sent again until it takes."""
    ended = os.pidfd_open(child.pid)
    poller = select.poll()
    poller.register(ended, select.POLLIN)
    poller.register(woken, select.POLLIN)
    pending: list[int] = []
    try:
        while True:
            ready = {fd for fd, _ in poller.poll(50 if pending else None)}
            if woken in ready:
                pending += [
                    number for number in os.read(woken, 512) if number in FORWARDED
                ]
            if ended in ready:
                return child.wait()
            if pending:
                try:
                    _systemctl(
                        "kill", "--kill-whom=main", f"--signal={pending[0]}", unit
                    )
                    del pending[0]
                except (OSError, subprocess.TimeoutExpired):
                    pass  # the unit is not loaded yet
    finally:
        os.close(ended)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
