"""CLI frame control and take capture. The entry point supplies the selected session and device operations."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import stat
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Literal, overload

CORE_UNSUPPORTED = "the pinned core does not declare live-time-page (D251)"

# live frame step: unless the box says off, run.py starts every device it can with the frame-step pieces (idle until a take),
# so stepping needs no relaunch. When a device starts without them it says why in CONTROL/frostline-frame-step.off.json
# (run.py frame_step_off); CONTROL/frostline-frame-step.on.json says the runner set them up, so a device with that and no
# FRAMES/display.step is one whose DisplayHost did not.
FRAME_STEP_OFF = "frostline-frame-step.off.json"
FRAME_STEP_ON = "frostline-frame-step.on.json"
RELAUNCH = "frostline down; frostline up APP"
# every hint is one a member may follow: no admin-only option and no host path (frostline_run.safe_next drops those whole)
OFF_NEXT = {
    "box-off": "ask your box admin to turn frame stepping on, then frostline down; frostline up APP",
    "xct": "frostline up APP (frame stepping does not run inside frostline test)",
    "time-scale": RELAUNCH,
    "no-guard": "frostline doctor",
    "path": "ask your box admin to give Frostline a shorter output path",
    "core-lacks-d251": "frostline update",
    "setup": RELAUNCH,
}

FRAME_STEP_ENV = "FROSTLINE_FRAME_STEP_TAKE"


def launch_run(cli: ModuleType | SimpleNamespace, s: dict[str, Any]) -> Path | None:
    """the runner's own run directory of this session's launch, or None (frame control lives in frame_ctl, not here)"""
    if not s:
        return None
    if s.get("app_run"):
        return Path(s["app_run"])
    try:
        return cli.own_app_run(s) if s.get("run") else None
    except (OSError, ValueError):
        return None


@overload
def frame_ctl(
    cli: ModuleType | SimpleNamespace, s: dict[str, Any], quiet: Literal[False] = False
) -> Path: ...


@overload
def frame_ctl(
    cli: ModuleType | SimpleNamespace, s: dict[str, Any], quiet: Literal[True]
) -> Path | None: ...


def frame_ctl(
    cli: ModuleType | SimpleNamespace, s: dict[str, Any], quiet: bool = False
) -> Path | None:
    """frame-step lane (root ruling 2026-11-22): this session's host-owned control folder R/control/<run>/ (control_dir), where
    run.py keeps every time-scale and frame-step request, command, status, reply, step log and frame. The run folder is the
    device's to write, so nothing there is sent to the runner or read back as a result: a device cannot forge one, even about
    itself. Raises Fail (no-session) when the folder is not there; quiet=True returns None instead."""
    run = launch_run(cli, s)
    try:
        if run is None:
            raise cli.Fail(
                "no-session",
                "this session's launch run is not known (no app run directory)",
                next="frostline status",
            )
        fd, ctl = cli.control_dir(run)
    except cli.Fail:
        if quiet:
            return None
        raise
    os.close(fd)
    return ctl


def frame_step_off(ctl: Path | None) -> tuple[str, str]:
    """(why, next) for a device with no FRAMES/display.step: run.py's own reason when it started without the frame-step pieces;
    DisplayHost's failure when the runner set them up; else a launch from an older kit or one started without frame stepping"""
    try:
        doc = json.loads((Path(ctl) / FRAME_STEP_OFF).read_text()[:4096]) if ctl else {}
    except (OSError, ValueError):
        doc = {}
    why = doc.get("why") if isinstance(doc, dict) else None
    if isinstance(why, str) and why:
        code = doc.get("code")
        return (
            "this device started without frame stepping: " + why[:300],
            OFF_NEXT.get(code if isinstance(code, str) else "", RELAUNCH),
        )
    if ctl and (Path(ctl) / FRAME_STEP_ON).is_file():
        return (
            "DisplayHost did not set up frame stepping on this device (no FRAMES/display.step; its lines are in frostline logs)",
            RELAUNCH,
        )
    return (
        "this device started without frame stepping (no FRAMES/display.step: a launch from an older kit, or one started with it off)",
        RELAUNCH,
    )


def device_clock(
    cli: ModuleType | SimpleNamespace, s: dict[str, Any]
) -> tuple[str, Any]:
    """Where this device's clock is, from the runner's last published state (CONTROL/frostline-time-page.state.json, run.py
    TimePage._set_state):
      ("launch", None)         the launch mapping: nothing has moved the clock
      ("segment", (n, h, a))   live, off the launch mapping: device time = a + (host - h) / n, CLOCK_MONOTONIC
      ("held", b)              a freeze or take holds it: device time stands at b
      ("unknown", None)        the runner cannot say, or the record cannot be read: no host reading can be compared with it
    After a freeze or take the device runs behind the host by the time it was held, so a host reading compared with a present
    time (the recorder, the tap-ready age, status' frame budget) is mapped through this first."""
    ctl = frame_ctl(cli, s, quiet=True) if s else None
    if not ctl:
        return "launch", None
    try:
        text = (ctl / "frostline-time-page.state.json").read_text()[:4096]
    except FileNotFoundError:
        return "launch", None
    except OSError:
        return "unknown", None
    try:
        doc = json.loads(text)
    except ValueError:
        return "unknown", None
    if not isinstance(doc, dict) or doc.get("clock") not in ("live", "held"):
        return "unknown", None
    n, h, a = (doc.get(k) for k in ("n", "host_mono_ns", "app_mono_ns"))
    if not (type(n) is int and type(h) is int and type(a) is int):
        return "unknown", None
    if not 1 <= n <= 1000 or h <= 0 or a <= 0:
        return "unknown", None
    if doc["clock"] == "held":
        return "held", a
    return ("launch", None) if n == 1 and h == a else ("segment", (n, h, a))


def device_segment(
    cli: ModuleType | SimpleNamespace, s: dict[str, Any]
) -> tuple[int, int, int] | None:
    """the live segment (n, h, a) off the launch mapping, else None (device_clock says which of the other cases it is)"""
    kind, value = device_clock(cli, s)
    return value if kind == "segment" else None


def frame_step_hold(
    cli: ModuleType | SimpleNamespace, s: dict[str, Any]
) -> dict[str, Any] | None:
    """lab 3 v181: the frame-step take holding this session's device clock now ({id, state, step}), else None. While a take
    holds the clock the app's observer cannot answer (it polls on device time), so an input verb writes its plan and returns:
    no tree, no settle, no injector wait; the take picks the plan up at its next step (MEASURED lab 3: a tap during a paused
    take waited out the 10 s tree timeout and filed a stall snapshot)."""
    rid = os.environ.get(FRAME_STEP_ENV)
    ctl = frame_ctl(cli, s, quiet=True)
    found = None
    if ctl:
        try:
            st = sorted(
                ctl.glob("frostline-frame-step-*.status"),
                key=lambda q: q.stat().st_mtime,
            )[-3:]
        except OSError:
            st = []
        for q in reversed(st):
            try:
                doc = json.loads(q.read_text())
            except (OSError, ValueError):
                continue
            if (
                doc.get("state") in ("warmup", "stepping", "paused", "frozen")
                and not (
                    ctl / ("frostline-time-scale-{}.json".format(doc.get("id")))
                ).exists()
            ):
                found = doc
                break
    if (
        found is not None and frame_runner_alive(cli, s) is False
    ):  # review of #1284 (finding 2): a dead runner's status holds nothing
        found = None
    if found is None and rid:
        found = {"id": rid, "state": "paused"}
    return found


def plan_done(r: dict[str, Any]) -> bool:
    """the injector ran the plan, or (lab 3 v181) a frame-step take holds the clock and the plan waits for its next step"""
    return r.get("status") in ("done", "queued")


FRAME_ALIVE_EVERY_S = 0.5
# the largest PNG a frame copy reads
FRAME_PNG_MAX = 80 << 20  # 4096 x 4096 RGB is 48 MB before compression


def frame_page_path(
    cli: ModuleType | SimpleNamespace, s: dict[str, Any]
) -> Path | None:
    """this session's device time page (run.py: R/protected/time-pages/<run>.page), or None"""
    run = launch_run(cli, s)
    return (
        None
        if run is None
        else cli.R / "protected" / "time-pages" / (Path(run).name + ".page")
    )


def frame_runner_alive(
    cli: ModuleType | SimpleNamespace, s: dict[str, Any]
) -> bool | None:
    """review of #1284 (finding 2): the runner holds an exclusive lock on its device's time page for its whole life, and the kernel
    drops it however the runner ends. True: held (the runner lives); False: the page is gone or its lock is free (the runner is
    gone); None: this cannot be told here. The check takes a shared lock for a moment and gives it back at once."""
    p = frame_page_path(cli, s)
    if p is None:
        return None
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    except OSError:
        return None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return None
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def frame_runner_gone(
    cli: ModuleType | SimpleNamespace, s: dict[str, Any], what: str
) -> Exception:
    """the typed answer when the runner died under a frame command: what the warden (run.py TimePage.start_warden) gave back"""
    note = {}
    ctl = frame_ctl(cli, s, quiet=True)
    if ctl is not None:
        try:
            note = json.loads(
                (ctl / "frostline-time-page.warden.json").read_text()[:4096]
            )
        except (OSError, ValueError):
            note = {}
    given = (
        "the warden put the clock back to live time%s"
        % (" and released the display" if note.get("display") else "")
        if note.get("clock") == "live" or note.get("display")
        else "no warden note (the clock may still be held)"
    )
    return cli.Fail(
        "gone",
        f"{what}: the device's runner is gone (its time-page lock is free); {given}",
        code="runner-gone",
        next="frostline status; frostline down",
        warden=note or None,
    )


class _FrameWait:
    """one client wait: checks the runner's liveness every FRAME_ALIVE_EVERY_S and raises runner-gone when it is not alive"""

    def __init__(
        self, cli: ModuleType | SimpleNamespace, s: dict[str, Any], what: str
    ) -> None:
        self.cli = cli
        self.s, self.what, self.next = s, what, 0.0

    def check(self) -> None:
        now = time.monotonic()
        if now >= self.next:
            self.next = now + FRAME_ALIVE_EVERY_S
            if frame_runner_alive(self.cli, self.s) is False:
                raise frame_runner_gone(self.cli, self.s, self.what)


def _frame_write_new(dest: Path | str, data: bytes) -> None:
    """review of #1284 (finding 1): write DEST through a fresh file in its folder and a rename, so a link already at DEST is
    replaced, never followed (its target is untouched)"""
    dest = Path(dest)
    tmp = dest.parent / (f".{dest.name}.{os.urandom(4).hex()}.tmp")
    fd = os.open(
        tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def frame_png_open(src_dir: Path, k: object) -> bytes | None:
    """frame k's PNG in the runner's CONTROL/frame-step-<id>/ as bytes, or None: the name computed here (never a path from a
    reply), the folder and the file opened without following links, a regular file of bounded size with the PNG magic"""
    if not isinstance(k, int) or isinstance(k, bool) or not 0 <= k < 10**5:
        return None
    try:
        dfd = os.open(
            src_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        )
    except OSError:
        return None
    try:
        fd = os.open(
            f"f{k:05d}.png",
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=dfd,
        )
    except OSError:
        os.close(dfd)
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > FRAME_PNG_MAX:
            return None
        with os.fdopen(os.dup(fd), "rb") as f:
            data = f.read(FRAME_PNG_MAX + 1)
        return (
            data if len(data) <= FRAME_PNG_MAX and data.startswith(b"\x89PNG") else None
        )
    finally:
        os.close(fd)
        os.close(dfd)


def frame_png_copy(src_dir: Path, k: object, dest: Path | str) -> Path | None:
    """copy frame k's PNG from the runner's CONTROL/frame-step-<id>/ (frame_ctl: host-owned) to DEST, or None. The source name is
    computed here (never a path from a reply), the folder and the file are opened without following links, and only a regular
    file of bounded size is copied: defence in depth, kept from when the frames lived in the device-writable run folder. The
    destination is written new and renamed into place (review of #1284, finding 1: a link at DEST is replaced, not followed)."""
    data = frame_png_open(src_dir, k)
    if data is None:
        return None
    _frame_write_new(dest, data)
    return Path(dest)


def _frame_rid(kind: str) -> str:
    """a request id no other caller can pick (review of #1284, finding 4: milliseconds alone collided)"""
    return f"{kind}{int(time.time() * 1000)}{os.urandom(4).hex()}"


TAKE_PAUSE_WAIT_S = 120  # warm-up, an idle device (up to 30 s) and the frames up to the pause; the reply gets this plus 2 s a frame
TAKE_DONE_GRACE_S = 10.0  # lab 3 v185: a take whose status says done gets this long for its reply, then fails (not 300 s)


def add_parsers(
    sub: argparse._SubParsersAction,
    ex: Callable[..., dict[str, Any]],
    *,
    command: str | None = None,
) -> None:
    if command is None or command == "frame":
        fz = sub.add_parser(
            "frame",
            help="freeze the device clock, advance exactly N frames, resume: every frame rendered and kept",
            **ex(
                "frostline frame freeze",
                "frostline frame step",
                "frostline frame step 30 --out /tmp/sheet",
                "frostline frame resume",
            ),
        )
        fz.add_argument(
            "action",
            choices=("freeze", "step", "resume", "status", "stats"),
            help="freeze: hold every device clock (already frozen: "
            "a no-op); step [N]: advance N frames (default 1; a live device is frozen first) and return the last index, whether "
            "the frame changed and presented vs expected; resume: let time flow again (already live: a no-op); status: frozen "
            "or not, and whether frame stepping is available; stats: is it smooth, is it leaking: one measured window with the "
            "app's frame rate (apps that draw with Metal), what the screen showed (labelled: not the app's rate), and memory and "
            'CPU of every process of the device. Code mode: set({time: "frozen" | "live"}) and step(n)',
        )
        fz.add_argument(
            "n",
            nargs="?",
            type=int,
            default=1,
            help="with step: how many frames (1..600, default 1)",
        )
        fz.add_argument(
            "--hz",
            type=int,
            default=60,
            help="with freeze (or a step that freezes): frames per app second (default 60)",
        )
        fz.add_argument(
            "--out", metavar="DIR", help="with step: copy each frame to DIR/NNNNNN.png"
        )
        fz.add_argument(
            "--seconds",
            type=float,
            default=5.0,
            metavar="N",
            help="with stats: the window, in wall seconds (default 5; 0.2 to 600)",
        )
