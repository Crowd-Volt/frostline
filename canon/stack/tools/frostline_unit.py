#!/usr/bin/env python3
"""frostline_unit.py: a launch ends by its launch unit's cgroup (root ruling 5, 12-01).

Every process of a device is in one user unit (`ios-linux-app-h85-*`): the namespace service puts each process it starts in
the caller's cgroup, and nothing inside can leave it. The supervisor records the unit's name when it spawns the launch, so
cleanup names no process: `cgroup.kill`, then wait until `cgroup.events` says the cgroup is empty (an event, not a poll
loop), then settle the unit's stop job so its ExecStopPost has run.

run.sh (with its monitor) and the sampler run outside that unit. Each is started in a scope named after it, so they and
whatever they leave behind are ended and reported the same way.

  frostline_unit.py stop UNIT [CTL WHY]   end everything in the unit (asking the runner for CTL/ended first); exit 1 if left
  frostline_unit.py list UNIT             `owned PID ARGV` for each process in the unit
  frostline_unit.py ended STATE           the installer, after an update: the files that ended launches of this account left
"""

import os
import re
import secrets
import select
import signal
import stat
import subprocess
import sys
import time
from contextlib import suppress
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


# The account's device slice (runner/launch.py DEVICE_SLICE): a launch's helpers are bounded with its devices.
DEVICE_SLICE = "app-frostline.slice"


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
        f"--slice={DEVICE_SLICE}",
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


def numbers(pid: int) -> list[int]:
    """What process PID is called, by this machine first: a walled device (frostline_nsd.fork_apart) numbers its own processes, so one of
    its has two names, and the last is what the device calls it."""
    try:
        with open(f"/proc/{pid}/status", "rb") as f:
            # bytes, and lines end at a line feed only: the first line is a name that the process chose, any bytes, a carriage return too
            line = next((row for row in f if row.startswith(b"NSpid:")), b"")
        return [int(n) for n in line.split()[1:]]
    except (OSError, ValueError):
        return []


def _children(pid: int) -> list[int]:
    """The processes that PID started and has not taken in yet: one that has ended is on no cgroup's list."""
    out: list[int] = []
    for listed in Path(f"/proc/{pid}/task").glob("*/children"):
        with suppress(OSError):
            out += [int(n) for n in listed.read_text().split()]
    return out


def named(group: Path | None, number: int, ended: bool = False) -> int | None:
    """This machine's number of the process in the launch unit GROUP that its device calls NUMBER, or None. ENDED: also of one that has
    ended and that its parent has not taken in yet."""
    found = pids(group)
    if ended:
        found += [child for pid in found for child in _children(pid)]
    same = None
    for pid in found:
        names = numbers(pid)
        if names and names[-1] == number:
            if len(names) > 1:
                return pid
            same = pid  # a process of the launch outside the device, or of a device that numbers none
    return same


def _argv(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return []
    return [a.decode(errors="replace") for a in raw.split(b"\0")[:-1]]


def listing(group: Path | None) -> list[str]:
    return [f"owned {pid} {' '.join(_argv(pid))[:160]}" for pid in pids(group)][:40]


LOOK_AGAIN_S = 0.25


def wait_empty(group: Path, timeout: float) -> bool:
    """Until the kernel says the cgroup holds no process: `cgroup.events` raises POLLPRI when `populated` changes. The event is late
    when another came just before it, and lost when systemd removes the cgroup meanwhile: then the file is read again all the same
    (MEASURED 2027-01-01: 5 of 450 downs waited out their 60 s for a unit that had gone at once)."""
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
            watch.poll(min(left, LOOK_AGAIN_S) * 1000)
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


def end_runner(unit: str, control: str, why: str) -> bool:
    """root 12-13: SIGTERM the runner in CONTROL/runner.pid (pinned by pidfd) only while it is in the unit's cgroup, CONTROL/ending
    saying WHY; it writes CONTROL/ended. Advisory: the wait ends at that or after 3 s (expired) / 1 s; the kill follows as before."""
    try:
        # the runner writes its own number: in a walled device that is another process's here, or nobody's
        group, number = cgroup(unit), int(Path(control, "runner.pid").read_text()[:16])
        pid = named(group, number)
        if pid is None:
            return False
        fd = os.pidfd_open(pid)
        try:
            # the pidfd is of whoever had the number by then
            if named(group, number) != pid:
                return False
            Path(control, "ending").write_text(why)
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return False
    end = time.monotonic() + (3.0 if why == "expired" else 1.0)
    while not Path(control, "ended").exists() and time.monotonic() < end:
        time.sleep(0.02)
    return Path(control, "ended").exists()


def stop(
    unit: str | None, timeout: float = 60.0, helpers: bool = True
) -> tuple[list[str], list[str]]:
    """End the launch: (what was still running when this was asked, what is left). Safe to repeat. The helper scopes go first,
    so that none of them acts on the unit's end. run.sh, which runs in the first of them, ends all but that one (HELPERS off):
    nobody else ends the sampler when the supervisor was killed, and it looks for the device for up to five minutes."""
    if not unit:
        return [], []
    found = inspect(unit, helpers)
    for helper in HELPERS if helpers else HELPERS[1:]:
        _kill(_group(helper_scope(unit, helper)), timeout)
    _kill(cgroup(unit), timeout)
    # the unit's stop job: systemd runs its ExecStopPost (the launch's own cleanup) and answers when that is over
    _systemctl("stop", f"{unit}.service", timeout=timeout)
    _systemctl("reset-failed", f"{unit}.service", timeout=10)
    return found, inspect(unit, helpers)


JUST_MADE_S = 600.0  # a launch makes its folder before its unit


def cleanup_ended(state: str | Path) -> int:
    """frostline_tree.drop_launch_copies for every launch of this account that has ended (a kit from before it left them there):
    the installer runs it as the account. A launch whose unit systemd still names, in whatever state, is left alone, and so is
    one that was made just now. When the units cannot be read, nothing is removed. -> how many launches had something to remove"""
    from frostline_tree import drop_launch_copies

    state = Path(state).resolve()
    listed = _systemctl(
        "list-units",
        "--all",
        "--plain",
        "--full",
        "--no-legend",
        PREFIX + "*",
        timeout=30,
    )
    if listed.returncode:
        raise OSError(f"the units cannot be read: {listed.stderr.strip()[-200:]}")
    alive = {line.split()[0] for line in listed.stdout.splitlines() if line.strip()}
    done, runs = 0, state / "controller-runs"
    for name in os.listdir(runs) if runs.is_dir() else ():
        unit = PREFIX + name.removeprefix("app-h85-I-")
        if not NAME.fullmatch(unit) or f"{unit}.service" in alive:
            continue
        made = os.lstat(runs / name)
        if (
            not stat.S_ISDIR(made.st_mode)
            or made.st_uid != os.getuid()
            or time.time() - made.st_mtime < JUST_MADE_S
        ):
            continue
        done += drop_launch_copies(state, runs / name)
    return done


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["stop"] and len(argv) in (2, 4):
            _ = len(argv) == 4 and end_runner(*argv[1:])
            found, left = stop(argv[1], helpers=False)
            print("\n".join(found))
            print("unit survivors:", left or "none")
            return 1 if left else 0
        if argv[:1] == ["list"] and len(argv) == 2:
            print("\n".join(inspect(argv[1], helpers=False)))
            return 0
        if argv[:1] == ["ended"] and len(argv) == 2:
            print(f"files of ended launches removed: {cleanup_ended(argv[1])} launches")
            return 0
    except (OSError, subprocess.SubprocessError) as error:
        print(f"frostline_unit: {error}", file=sys.stderr)
        return 1
    print(
        "usage: frostline_unit.py stop UNIT [CONTROL WHY] | list UNIT | ended STATE",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
