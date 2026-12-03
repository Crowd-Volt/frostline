#!/usr/bin/env python3
"""frostline_unit.py: a launch ends by its launch unit's cgroup (root ruling 5, 12-01).

Every process of a device is in one user unit (`ios-linux-app-h85-*`): the namespace service puts each process it starts in
the caller's cgroup, and nothing inside can leave it. The supervisor records the unit's name when it spawns the launch, so
cleanup names no process: `cgroup.kill`, then wait until `cgroup.events` says the cgroup is empty (an event, not a poll
loop), then settle the unit's stop job so its ExecStopPost has run.

run.sh (with its monitor) and the sampler run outside that unit. Each is started in a scope named after it, so they and
whatever they leave behind are ended and reported the same way.

  frostline_unit.py stop UNIT             end everything in the unit; exit 1 when something is left
  frostline_unit.py term UNIT PROGRAM     SIGTERM the unit's processes that run PROGRAM and wait up to 1 s for them
                                          to exit (cfprefsd writes dirty preferences when it gets SIGTERM)
  frostline_unit.py list UNIT             `owned PID ARGV` for each process in the unit
"""

import os
import re
import secrets
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

PREFIX = "ios-linux-app-h85-I-"
NAME = re.compile(r"ios-linux-app-h85-I-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}")
CGROUP_ROOT = "/sys/fs/cgroup"
# what a launch runs outside its unit, each in a scope of its own: run.sh with its monitor, and the sampler
HELPERS = ("run", "sample")


def new_name() -> str:
    return f"{PREFIX}{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{secrets.token_hex(3)}"


def _systemctl(*args: str, timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["systemctl", "--user", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def helper_scope(unit: str, helper: str) -> str:
    """The scope of one of HELPERS for launch UNIT. The name must not begin as a launch unit's does: the namespace service
    takes an `ios-linux-app-*` cgroup for a device's process."""
    return f"frostline-helper-{unit.removeprefix(PREFIX)}-{helper}.scope"


def in_helper_scope(unit: str, helper: str, argv: list[str]) -> list[str]:
    """ARGV as started in a scope of the launch's own. systemd-run makes the scope and then executes ARGV itself, so the pid,
    the process group, the environment and the descriptors stay the caller's. The bounds are those of the core's unit, where
    these processes ran before."""
    flags = [
        "--user",
        "--scope",
        "--collect",
        "--quiet",
        f"--unit={helper_scope(unit, helper)}",
    ]
    return [
        "systemd-run",
        *flags,
        "--property=MemoryMax=3G",
        "--property=TasksMax=512",
        "--",
        *argv,
    ]


def cgroup(unit: str) -> Path | None:
    """The launch unit's cgroup folder, None when nothing of it can be running. OSError when that cannot be told."""
    if not NAME.fullmatch(unit):
        raise OSError(f"not a launch unit: {unit!r}")
    return _group(f"{unit}.service")


def _group(full: str) -> Path | None:
    p = _systemctl("show", "-p", "ControlGroup", "--value", full, timeout=10)
    if p.returncode:
        raise OSError(f"systemctl show {full}: {p.stderr.strip()[-200:]}")
    rel = p.stdout.strip()
    if not rel:
        return None
    if not rel.startswith("/") or rel.rsplit("/", 1)[-1] != full:
        raise OSError(f"unexpected cgroup of {full}: {rel!r}")
    path = Path(CGROUP_ROOT + rel)
    return path if path.is_dir() else None


def pids(group: Path | None) -> list[int]:
    """Every process of the cgroup and the cgroups below it."""
    out: list[int] = []
    if group is None:
        return out
    for folder, _, files in os.walk(group):
        if "cgroup.procs" in files:
            try:
                out += [
                    int(x) for x in Path(folder, "cgroup.procs").read_text().split()
                ]
            except OSError:  # the cgroup was removed: nothing is in it
                continue
    return sorted(out)


def _argv(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return []
    return [a.decode(errors="replace") for a in raw.split(b"\0")[:-1]]


def listing(group: Path | None) -> list[str]:
    return [f"owned {pid} {' '.join(_argv(pid))[:160]}" for pid in pids(group)][:40]


def wait_empty(group: Path, timeout: float) -> bool:
    """Until the kernel says the cgroup holds no process: `cgroup.events` raises POLLPRI when `populated` changes."""
    try:
        fd = os.open(group / "cgroup.events", os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return not group.is_dir()
    try:
        watch = select.poll()
        watch.register(fd, select.POLLPRI)
        end = time.monotonic() + timeout
        while True:
            try:
                if b"populated 0" in os.pread(fd, 256, 0):
                    return True
            except OSError:  # removed while open
                return True
            left = end - time.monotonic()
            if left <= 0:
                return False
            watch.poll(left * 1000)
    finally:
        os.close(fd)


def inspect(unit: str | None, helpers: bool = True) -> list[str]:
    """What still runs of the launch: its unit and, with HELPERS, its helpers' scopes. A session that never named a unit spawned
    nothing."""
    if not unit:
        return []
    rows = listing(cgroup(unit))
    for helper in HELPERS if helpers else ():
        rows += listing(_group(helper_scope(unit, helper)))
    return rows


def _kill(group: Path | None, timeout: float) -> None:
    if group is None:
        return
    try:
        (group / "cgroup.kill").write_text("1")
    except FileNotFoundError:
        return
    wait_empty(group, timeout)


def stop(
    unit: str | None, timeout: float = 60.0, helpers: bool = True
) -> tuple[list[str], list[str]]:
    """End the launch: (what was still running when this was asked, what is left). Safe to repeat. The helper scopes go first,
    so that none of them acts on the unit's end. run.sh, which runs in one of them, ends the unit alone (HELPERS off)."""
    if not unit:
        return [], []
    found = inspect(unit, helpers)
    for helper in HELPERS if helpers else ():
        _kill(_group(helper_scope(unit, helper)), timeout)
    _kill(cgroup(unit), timeout)
    # the unit's stop job: systemd runs its ExecStopPost (the launch's own cleanup) and answers when that is over
    _systemctl("stop", f"{unit}.service", timeout=timeout)
    _systemctl("reset-failed", f"{unit}.service", timeout=10)
    return found, inspect(unit, helpers)


def term(unit: str, program: str, timeout: float = 1.0) -> list[int]:
    """SIGTERM the unit's processes that run PROGRAM (an argument of theirs ends in /PROGRAM) and wait for their exit; -> those
    still there."""
    group = cgroup(unit)
    held: list[tuple[int, int]] = []
    for pid in pids(group):
        try:
            fd = os.pidfd_open(pid)
        except OSError:
            continue
        argv = _argv(pid)
        if any(a.endswith("/" + program) for a in argv) and pid in pids(group):
            held.append((pid, fd))
        else:
            os.close(fd)
    watch = select.poll()
    for _, fd in held:
        try:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        except OSError:
            pass
        watch.register(fd, select.POLLIN)
    left = {fd: pid for pid, fd in held}
    end = time.monotonic() + timeout
    while left and (remaining := end - time.monotonic()) > 0:
        for fd, _ in watch.poll(remaining * 1000):
            watch.unregister(fd)
            left.pop(fd, None)
            os.close(fd)
    for fd in left:
        os.close(fd)
    print(
        f"{program} flush: term={[pid for pid, _ in held]} left={sorted(left.values())}"
    )
    return sorted(left.values())


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["stop"] and len(argv) == 2:
            found, left = stop(argv[1], helpers=False)
            print("\n".join(found))
            print("unit survivors:", left or "none")
            return 1 if left else 0
        if argv[:1] == ["term"] and len(argv) == 3:
            return 1 if term(argv[1], argv[2]) else 0
        if argv[:1] == ["list"] and len(argv) == 2:
            print("\n".join(inspect(argv[1], helpers=False)))
            return 0
    except (OSError, subprocess.SubprocessError) as error:
        print(f"frostline_unit: {error}", file=sys.stderr)
        return 1
    print(
        "usage: frostline_unit.py stop UNIT | term UNIT PROGRAM | list UNIT",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
