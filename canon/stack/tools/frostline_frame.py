"""CLI frame control and take capture. The entry point supplies the selected session and device operations."""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import re
import signal
import stat
import time
from collections.abc import Callable
from pathlib import Path
from types import FrameType, ModuleType, SimpleNamespace
from typing import Any, Literal, overload

CORE_UNSUPPORTED = "the pinned core does not declare live-time-page (D251)"

# live frame step: on a box set to auto, run.py starts every device it can with the frame-step pieces (idle until a take),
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

FRAME_STEP_ENV = "FROSTLINE_FRAME_STEP_TAKE"  # lab 3 v181: set by `frostline take --frame-step` for its --step commands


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


TAKE_TILES = 12
# What a take's step may be: what is done to the screen of the take's own session, and what looks at it. Not the account or the box
# (add, remove, apps, devices, ps, logs, setup, update, exec, run, data, ...): a step runs as a child of the service-side CLI
# (the service user), so what it names must stay the take's own, and the owner rules it meets must be the caller's. REVIEW-1799b P1:
# `take OUT --step 'remove bob/X'` removed another member's app, because the front's call then reached the core as the service.
TAKE_STEP_VERBS = frozenset(
    {
        "tap", "tap-label", "type", "key", "swipe", "pinch", "back", "rotate",
        "wait", "wait-for", "wait-stable", "expect", "find", "look", "ui-tree", "ocr", "screenshot",
    }
)  # fmt: skip
# A step runs the installed front as the service user, in `/`, and the front writes or reads exactly the path a step names with that
# user's rights (no stage, no owner check): a step takes no file path. `multitouch PATH` (reads any service-readable file) is not a
# step, and `screenshot` is only the bare capture, with its own options (REVIEW-1807 B1).
# options that move a step off the take's own device or past the owner gate (the CLI reads a device word anywhere)
TAKE_STEP_MOVES = frozenset({"--device", "--solo", "--force", "--run-owner-only"})
TAKE_PIXEL_TOKENS = 750.0  # about one token per this many pixels of a picture


def _screenshot_step(cli: ModuleType | SimpleNamespace, words: list[str]) -> None:
    """`screenshot` as a step is the capture alone: no path (not even `-`), only its own flags and numeric values"""
    rest = iter(words[1:])
    for w in rest:
        flag, eq, value = w.partition("=")
        if (flag in ("--native", "--alpha") and not eq) or (
            flag in ("--scale", "--hard-timeout")
            and re.fullmatch(r"[0-9.]+", value if eq else next(rest, ""))
        ):
            continue
        raise cli.Fail(
            "usage",
            f"--step screenshot {w}: a step takes no file path (the service user's front would write it): only --native, --alpha, --scale N or --hard-timeout N",
            next="frostline take OUT --step screenshot",
        )


def take_steps(
    cli: ModuleType | SimpleNamespace, a: argparse.Namespace
) -> list[list[str]]:
    import shlex

    steps = []
    for text in a.step or []:
        words = shlex.split(text)
        if words[:1] == ["frostline"]:
            words = words[1:]
        if not words or words[0].startswith("-"):
            raise cli.Fail(
                "usage",
                "--step takes a frostline command line without the word frostline, e.g. --step 'tap-label \"General\"'",
            )
        if words[0] in ("up", "down", "take", "record", "relaunch"):
            raise cli.Fail(
                "usage",
                f"--step {words[0]} would change the session the take is recording: bring the app to its start first, then take",
                next="frostline take OUT --step 'tap-label \"General\"'",
            )
        if words[0] not in TAKE_STEP_VERBS:
            raise cli.Fail(
                "usage",
                f"--step {words[0]} is not something a take does to the screen: a step is {', '.join(sorted(TAKE_STEP_VERBS))}",
                next="frostline take OUT --step 'tap-label \"General\"'",
            )
        options = (
            words[1 : words.index("--")] if "--" in words else words[1:]
        )  # after `--` they are the step's own text
        if moved := [w for w in options if w.split("=", 1)[0] in TAKE_STEP_MOVES]:
            raise cli.Fail(
                "usage",
                f"--step {words[0]} {moved[0]}: a step runs on this take's own device, as you; it takes no {moved[0]}",
                next="frostline --device NAME take OUT --step 'tap-label \"General\"'",
            )
        if words[0] == "screenshot":
            _screenshot_step(cli, words)
        steps.append(words)
    for flow in a.flow or []:
        steps.append(["flow", str(Path(flow).resolve())])
    return steps


def take_fit(
    cli: ModuleType | SimpleNamespace,
    a: argparse.Namespace,
    n: int,
    frame_mb: float | None = None,
    native: int | None = None,
    *,
    native_rate: float = 60,
) -> float:
    """Check the host time and disk budgets before starting a take."""
    import frostline_record as REC

    host = a.max_s * n
    if host > REC.MAX_SECONDS:
        fits = math.floor(REC.MAX_SECONDS / float(n) * 10) / 10
        scale = max(1, int(REC.MAX_SECONDS // a.max_s))
        slower = (
            f"; or a time scale of at most {scale} for {a.max_s:g} s"
            if n > scale
            else ""
        )
        raise cli.Fail(
            "usage",
            f"this take cannot fit: --max-s {a.max_s:g} x time scale {n} = {host:g} host seconds, "
            f"over the {REC.MAX_SECONDS} s a take may last on the host. Fits: --max-s {fits:g} at this scale{slower}",
            host_s=round(host, 1),
            host_cap_s=REC.MAX_SECONDS,
            fits_seconds=fits,
        )
    if native:
        cli.native_fit(a.max_s, "--max-s", a.max_mb, frame_mb, native, rate=native_rate)
    elif frame_mb:
        rate = min(60.0, float(a.fps)) if a.fps else 60.0
        need = a.max_s * rate * frame_mb
        if need > a.max_mb:
            fits_s = math.floor(a.max_mb / (rate * frame_mb) * 10) / 10
            fps = (
                f", or --fps 15 ({int(a.max_s * 15 * frame_mb)} MB)"
                if not a.fps
                else ""
            )
            raise cli.Fail(
                "usage",
                f"this take cannot fit --max-mb: --max-s {a.max_s:g} x about {rate:g} frames a second "
                f"x {frame_mb:.1f} MB a frame = {int(need)} MB, over --max-mb {a.max_mb}. "
                f"Fits: --max-s {fits_s:g}, or --max-mb {math.ceil(need)}{fps}",
                need_mb=math.ceil(need),
                max_mb=a.max_mb,
                fits_seconds=fits_s,
            )
    return host


def _take_recorder_alive(out: Path) -> bool:
    """whether the take's background recorder process (DIR/recorder.pid) still runs; False when that is not known"""
    try:
        pid = int((Path(out) / "recorder.pid").read_text())
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[
            0
        ] not in ("Z", "X")
    except (OSError, ValueError, IndexError):
        return False


def take_element_namer(
    nodes: list[dict[str, Any]],
) -> Callable[[float, float, float, float], str | None]:
    """(x, y, w, h) in points -> the label of the smallest labelled on-screen element that holds that box's centre (the ui-tree names the change map's
    regions), else the one it overlaps most, or None"""
    cands = []
    for n in nodes or ():
        f, label = n.get("f"), n.get("label") or n.get("text")
        if (
            label
            and n.get("vis", True)
            and isinstance(f, (list, tuple))
            and len(f) == 4
            and f[2] > 0
            and f[3] > 0
        ):
            cands.append((f[2] * f[3], label, f))

    def name(x: float, y: float, w: float, h: float) -> str | None:
        cx, cy = x + w / 2.0, y + h / 2.0
        for _area, label, (fx, fy, fw, fh) in sorted(
            cands, key=lambda c: c[0]
        ):  # the smallest labelled element that holds the region's centre
            if fx <= cx <= fx + fw and fy <= cy <= fy + fh:
                return label
        best, best_overlap = None, 0.0
        for _area, label, (
            fx,
            fy,
            fw,
            fh,
        ) in cands:  # none holds it: the one it overlaps most
            ov = max(0.0, min(x + w, fx + fw) - max(x, fx)) * max(
                0.0, min(y + h, fy + fh) - max(y, fy)
            )
            if ov > best_overlap:
                best, best_overlap = label, ov
        return best

    return name


def take_native_scale(a: argparse.Namespace) -> int | None:
    """None = the presented frames (402x874 at 1x: cheap, the default); 2 = the middle option; 3 = the app's own scale (opt-in)"""
    if a.scale:
        return int(a.scale)
    return 3 if a.native else None


def _take_motion_moves(
    cli: ModuleType | SimpleNamespace,
    a: argparse.Namespace,
    out: Path,
    log: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """the --motion elements of a take: their moves (curve, duration, overshoot, settle) and any position jumps"""
    import frostline_motion as MO

    moves = []
    try:
        mo_all = MO.Motion(out / "motion")
    except (MO.MotionError, OSError):
        mo_all = None
    jumps = []
    for element in a.motion:
        if mo_all is not None:
            try:
                for t_j, d_j in MO.position_jumps(mo_all, MO.resolve(mo_all, element)):
                    jumps.append(
                        f"position jump of {d_j:.0f} pt at {t_j:.0f} ms ({element}: a snap or a missed frame, not an animation)"
                    )
            except (MO.MotionError, KeyError, ValueError):
                pass
        rc_a, ra = cli._capture_child(
            ["motion", "analyze", out / "motion", "--element", element], 120, log
        )
        if rc_a:
            moves.append(
                {
                    "element": element,
                    "error": ra.get("error") or "analyze failed",
                    "message": ra.get("message"),
                }
            )
            continue
        moves.append(
            {
                "element": element,
                "moves": [  # the numbers, not the fit's whole record
                    {
                        "channel": m.get("channel"),
                        "from": m.get("from"),
                        "to": m.get("to"),
                        "curve": m.get("curve"),
                        "duration_ms": None
                        if m.get("duration_s") is None
                        else round(m["duration_s"] * 1000.0),
                        "overshoot_pct": m.get("overshoot_pct"),
                        "settle_ms": None
                        if m.get("settle_s") is None
                        else round(m["settle_s"] * 1000.0),
                    }
                    for m in (ra.get("moves") or [])
                ][:8],
            }
        )
    return moves, jumps


def take_frame_step(
    cli: ModuleType | SimpleNamespace,
    a: argparse.Namespace,
    out: Path,
    cur: dict[str, Any],
    steps: list[list[str]],
) -> dict[str, Any]:
    """lab 3 v181 (Wave 2A): `frostline take OUT --frame-step HZ`. The runner holds every device clock at B_k = B_0 + k/HZ until
    the device is idle (CPU and no thread waiting in the kernel), DisplayHost renders frame k at B_k, the runner saves it and
    waits for the device to settle again, then moves the clocks on (run.py FrameStep). The take pauses after --pause-at; the
    steps run then (they only write input plans: the app cannot answer a tree while its clock is held, so tap-label steps
    are turned into tap X Y with the live clock first), and one go file starts it again, so all input begins on the same
    frame in every run. OUT/take/ is the recorder's layout (frames/NNNNNN.png at t_ms = (B_k - B_0) / 1e6, frames.json), so
    the strip, the change analysis and `frostline motion` (--motion) read it as they read a recording."""
    import shutil

    import frostline_motion as MO

    hz = a.frame_step
    if not 1 <= hz <= 240:
        raise cli.Fail("usage", "--frame-step is 1..240 frames per second")
    run, fr = launch_run(cli, cur), cli.frames(cur)
    if run is None or not run.is_dir():
        raise cli.Fail(
            "no-session",
            "this session's launch run is not known (no app run directory)",
            next="frostline status",
        )
    ctl = frame_ctl(
        cli, cur
    )  # requests, status, replies and frames: the host-owned control folder, never the device-writable run
    if (ctl / "frostline-time-page.unsupported").exists():
        raise cli.Fail(
            "unsupported",
            CORE_UNSUPPORTED,
            code="core-lacks-d251",
            next="frostline update",
        )
    if not (fr / "display.step").exists():
        why, nxt = frame_step_off(ctl)
        raise cli.Fail("unsupported", why, next=nxt)
    if frame_step_hold(cli, cur):
        raise cli.Fail(
            "busy",
            "a frame-step take is already running on this device",
            next="wait for it, then repeat",
        )
    count = (
        a.frames
        if a.frames is not None
        else (int(round(a.max_s * hz)) if a.max_s else 90)
    )
    if not 1 <= count <= 7200:
        raise cli.Fail("usage", "--frames is 1..7200")
    pause = a.pause_at if a.pause_at is not None else (2 if steps else None)
    if pause is not None and not 0 <= pause < count:
        raise cli.Fail(
            "usage", f"--pause-at must be a frame of the take (0..{count - 1})"
        )
    if steps and pause is None:
        raise cli.Fail("usage", "steps need a pause: --pause-at K")
    save = (
        a.save
        if a.save in ("all", "none")
        else [int(x) for x in str(a.save).split(",") if x.strip().isdigit()]
    )
    try:
        out.mkdir(parents=True, exist_ok=True)
        if any(out.iterdir()):
            raise cli.Fail("usage", f"{out} is not empty: take writes a new directory")
    except PermissionError:
        raise cli.Fail(
            "permission",
            f"cannot write into {out}",
            next='frostline take /tmp/take1 --frame-step 60 --step "tap 200 320"',
        ) from None
    log, t0, ran = [], time.time(), []
    plain = []  # the live clock still answers trees: a label becomes a point now, not during the take
    for words in steps:
        if words[0] == "tap-label" and (
            len(words) == 2 or (len(words) == 3 and words[1] == "--")
        ):
            rc, r = cli._capture_child(["find", "--unique", *words[1:]], 60, log)
            matches = r.get("matches") or []
            m = matches[0] if len(matches) == 1 else {}
            label = words[-1]
            if rc or not m.get("c"):
                raise cli.Fail(
                    "not-found",
                    "tap-label {!r}: no single match on the screen before the take ({})".format(
                        label, r.get("message") or "unresolved"
                    ),
                    next='frostline look, then --step "tap X Y"',
                )
            plain.append(
                (["tap", str(m["c"][0]), str(m["c"][1])], f"tap-label {label}")
            )
        elif words[0] in (
            "tap",
            "swipe",
            "pinch",
            "key",
        ):
            plain.append((words, None))
        else:
            raise cli.Fail(
                "usage",
                f"--step {words[0]} needs the screen or the keyboard to answer, which a frame-step take holds still; steps here are "
                "tap, tap-label, swipe, pinch and key",
            )
    motion = bool(a.motion)
    if motion:
        rc, r = cli._capture_child(["motion", "start"], 60, log)
        if rc:
            raise cli.Fail(
                r.get("error") or "device-failed",
                "motion start: %s" % (r.get("message") or f"exit {rc}"),
                next=r.get("next"),
            )
    rid = _frame_rid(
        "take"
    )  # review of #1284 (finding 4): never the id of another caller's take
    opts = {"hz": hz, "frames": count, "save": save}
    if pause is not None:
        opts.update(pause_at=pause, resume="go")
    if a.quiet_ms:
        opts["quiet_ms"] = a.quiet_ms
    if a.quiet_core:
        opts["quiet_core"] = a.quiet_core
    status, reply_p, go = (
        ctl / (f"frostline-frame-step-{rid}.status"),
        ctl / (f"frostline-time-scale-{rid}.json"),
        ctl / (f"frostline-frame-step-{rid}.go"),
    )
    tmp = ctl / (f".frostline-time-scale-{rid}.tmp")
    req_p, cancel_p = (
        ctl / (f"frostline-time-scale-{rid}.req"),
        ctl / (f"frostline-frame-step-{rid}.cancel"),
    )
    reply, failed, requested = None, None, False

    def _state() -> dict[str, Any]:
        try:
            return json.loads(status.read_text())
        except (OSError, ValueError):
            return {}

    wait = _FrameWait(cli, cur, "the frame-step take got no reply")

    def _reply(limit: float) -> dict[str, Any] | None:
        end, done_at, done_grace = time.time() + limit, None, TAKE_DONE_GRACE_S
        while time.time() < end:
            try:
                return json.loads(reply_p.read_text())
            except (OSError, ValueError):
                time.sleep(0.05)
            if (
                frame_runner_alive(cli, cur) is False
            ):  # review of #1284 (finding 2): a dead runner never replies
                return {
                    "ok": False,
                    "id": rid,
                    "error": "the runner is gone (its time-page lock is free)",
                    "code": "runner-gone",
                    "frame_exact": False,
                }
            if (
                done_at is None and _state().get("state") == "done"
            ):  # lab 3 v185: the take ended; the runner replies at once
                done_at = time.time()
            if done_at is not None and time.time() - done_at > done_grace:
                return {
                    "ok": False,
                    "id": rid,
                    "error": "the take ended (status done, ok {}) but the runner wrote no reply in {}s: "
                    "the launch probably ended during the take".format(
                        _state().get("ok"), done_grace
                    ),
                    "no_reply": True,
                }
        return None

    def _cancel(why: str) -> dict[str, Any]:
        """review of #1136 (P1 3): the client stops waiting, so the runner must stop too: a request it has not taken is withdrawn,
        a running take gets the cancel file (every wait of the worker checks it) and the reply it then writes, with the clocks given
        back, is waited for (15 s)"""
        try:
            req_p.unlink()
            return {
                "ok": False,
                "id": rid,
                "error": f"withdrawn before the runner took it: {why}",
                "cancelled": True,
                "frame_exact": False,
            }
        except FileNotFoundError:
            pass
        try:
            cancel_p.write_text(why[:200])
        except OSError:
            pass
        got = _reply(15)
        return (
            got
            if got is not None
            else {
                "ok": False,
                "id": rid,
                "error": f"{why}; the runner did not confirm the cancel within 15 s",
                "cancelled": True,
                "frame_exact": False,
                "cancel_unconfirmed": True,
            }
        )

    try:
        tmp.write_text(json.dumps({"id": rid, "frame_step": opts}))
        os.replace(tmp, req_p)
        requested = True
        if pause is not None:
            end = (
                time.time() + TAKE_PAUSE_WAIT_S
            )  # warm-up, an idle device (up to 30 s), then the frames up to the pause
            while (
                time.time() < end
                and _state().get("state") != "paused"
                and not reply_p.exists()
            ):
                wait.check()
                time.sleep(0.02)
            if _state().get("state") != "paused":
                reply = _reply(5) or _cancel(f"no pause within {TAKE_PAUSE_WAIT_S} s")
                if (
                    reply.get("code") == "busy"
                ):  # review of #1284 (finding 4): another take or freeze won the race
                    raise cli.Fail(
                        "busy",
                        "the frame-step take did not start: {}".format(
                            reply.get("error")
                        ),
                        code="busy",
                        take=reply,
                    )
                raise cli.Fail(
                    "device-failed",
                    "the frame-step take did not reach frame {}: {}".format(
                        pause,
                        reply.get("error") or f"no pause within {TAKE_PAUSE_WAIT_S} s",
                    ),
                    take=reply,
                )
            os.environ[FRAME_STEP_ENV] = (
                rid  # the steps' own calls: plan only, no tree, no settle
            )
            try:
                for words, shown in plain:
                    t1 = time.time()
                    rc, r = cli._capture_child(words, 60, log)
                    ran.append(
                        dict(
                            {
                                "cmd": " ".join(words),
                                "ok": rc == 0,
                                "wall_s": round(time.time() - t1, 2),
                                "plan": r.get("plan"),
                            },
                            **({"from": shown} if shown else {}),
                        )
                    )
                    if rc:
                        failed = {
                            "step": ran[-1]["cmd"],
                            "error": r.get("error") or "error",
                            "message": r.get("message") or f"exit {rc}",
                        }
                        break
            finally:
                os.environ.pop(FRAME_STEP_ENV, None)
                go.write_text(
                    ""
                )  # failed or not: the take runs to its end and gives the clock back
        reply = _reply(TAKE_PAUSE_WAIT_S + count * 2.0)
        if reply is not None and reply.get("code") == "runner-gone":
            raise frame_runner_gone(cli, cur, "the frame-step take")
        if reply is None:
            reply = _cancel(f"no reply within {int(TAKE_PAUSE_WAIT_S + count * 2.0)} s")
            raise cli.Fail(
                "timeout",
                "no reply from the frame-step take {}; it was cancelled ({})".format(
                    rid, reply.get("error")
                ),
                next="frostline logs",
                take=reply,
            )
    finally:
        if (
            requested and reply is None and not reply_p.exists()
        ):  # any other way out (an interrupt, an error): stop the runner too
            _cancel("the client stopped before the take ended")
        if motion:
            cli._capture_child(["motion", "stop", out / "motion"], 120, log)
        go.unlink(missing_ok=True)
    rec = out / "take"
    (rec / "frames").mkdir(parents=True, exist_ok=True)
    src = ctl / (f"frame-step-{rid}")
    rows = []
    try:
        step_rows = [
            json.loads(x)
            for x in (ctl / (f"frostline-frame-step-{rid}.jsonl"))
            .read_text()
            .splitlines()
            if x.strip()
        ]
    except (OSError, ValueError):
        step_rows = []
    b0 = reply.get("b0_ns") or (step_rows[0]["b_ns"] if step_rows else 0)
    for r in step_rows:
        if (
            isinstance(r.get("k"), int)
            and frame_png_copy(
                src, r["k"], rec / "frames" / ("{:06d}.png".format(r["k"]))
            )
            is None
        ):
            pass  # not saved, or not a plain file the runner wrote
        rows.append(
            {
                "i": r["k"],
                "t_ms": round((r["b_ns"] - b0) / 1e6, 3),
                "present_ns": r["b_ns"],
                "content_new": not r.get("same"),
                "sha": r.get("sha"),
                **({"busy": True} if r.get("busy") else {}),
            }
        )
    (rec / "frames.json").write_text(
        json.dumps(
            {"origin_ns": b0, "frame_step": {"hz": hz, "id": rid}, "frames": rows}
        )
    )
    (rec / "steps.jsonl").write_text("".join(json.dumps(r) + "\n" for r in step_rows))
    shutil.rmtree(
        src, ignore_errors=True
    )  # the control folder keeps the log and the reply, not megabytes of frames
    an = MO.take_analysis(rows, a.until_still)
    flags = []
    if reply.get("busy_steps"):
        flags.append(
            "{} frames were made before the device went idle (busy: the quiet budget ran out); those are not claimed byte-identical across runs".format(
                reply["busy_steps"]
            )
        )
    if reply.get("missed"):
        flags.append("{} steps rendered no frame (missed)".format(reply["missed"]))
    if reply.get(
        "stalled_steps"
    ):  # lab 3 v185: DisplayHost's sample bound moved the clock; those frames are not frame-exact
        flags.append(
            "{} steps stalled (the app or the scene did not answer within {} ms; the clock moved on): steps {} are NOT frame-exact".format(
                reply["stalled_steps"],
                reply.get("sample_timeout_ms"),
                ", ".join(map(str, (reply.get("stalled_k") or [])[:20])),
            )
        )
    if reply.get(
        "sync_bounded_steps"
    ):  # lab 3 v186: DisplayHost rendered without waiting for a commit held for device time
        flags.append(
            "{} steps rendered what Core Animation had applied at the step without waiting for a commit that needs device time (steps {}; FROSTLINE_FRAME_STEP_SYNC_BOUND); check them across runs before claiming them byte-identical".format(
                reply["sync_bounded_steps"],
                ", ".join(map(str, (reply.get("sync_bounded_k") or [])[:20])),
            )
        )
    if reply.get("start_busy"):
        flags.append(
            "the device was not idle in {}s before the take (post-launch work?): start it later".format(
                reply.get("start_wait_s")
            )
        )
    if reply.get("pause_timed_out"):
        flags.append("the pause timed out before the steps were written")
    if reply.get(
        "sync_bound_unavailable"
    ):  # review of #1136 (P2 4): DisplayHost could not start its synchronize helper
        flags.append(
            "the synchronize bound was unavailable (DisplayHost could not start its helper): synchronize was unbounded"
        )
    for key in ("release_error", "clock_release_error", "cleanup_error"):
        if reply.get(key):
            flags.append("{}: {}".format(key.replace("_", " "), reply[key]))
    if reply.get("frame_exact") is not True:
        flags.append(
            "NOT frame-exact: {}".format(
                "; ".join(reply.get("inexact") or ["the runner did not claim it"])
            )
        )
    strip = None
    kept = sorted((rec / "frames").glob("*.png"))
    if len(kept) > 1:
        try:
            tiles = MO.take_tiles(an, a.tiles, first_ms=0.0)
            sr = MO.strip(rec, out / "strip.png", times=tiles, cols=min(len(tiles), 6))
            sw, sh, _px = MO.png_read(out / "strip.png")
            strip = {
                "path": str(out / "strip.png"),
                "tiles_ms": tiles,
                "width": sw,
                "height": sh,
                "tile": sr.get("tile"),
                "image_tokens_estimate": int(sw * sh / TAKE_PIXEL_TOKENS),
            }
        except MO.MotionError as e:
            strip = {"error": str(e)}
    moves = jumps = None
    if motion:
        moves, jumps = _take_motion_moves(cli, a, out, log)
        flags.extend((jumps or [])[:6])
    result: dict[str, Any] = {
        "ok": bool(reply.get("ok")) and not failed,
        "out": str(out),
        "mode": "frame-step",
        "hz": hz,
        "seconds_app": round(count / float(hz), 4),
        "seconds_host": round(time.time() - t0, 1),
        "frames": {
            "steps": reply.get("steps"),
            "kept": len(kept),
            "composed": reply.get("composed_steps"),
            "unchanged": reply.get("unchanged_steps"),
            "missed": reply.get("missed"),
            "busy": reply.get("busy_steps"),
            "kernel_waits": reply.get("d_steps"),
            "unique": reply.get("unique_frames"),
            "stalled": reply.get("stalled_steps") or 0,
            "stalled_k": reply.get("stalled_k") or [],
            "sync_bounded": reply.get("sync_bounded_steps") or 0,
            "sync_bounded_k": reply.get("sync_bounded_k") or [],
        },
        "frame_exact": reply.get("frame_exact")
        is True,  # review of #1136 (P2 4): only what the runner claimed
        "sha_all": reply.get("sha_all"),
        "pause_at": pause,
        "still_at_ms": an["still_at_ms"],
        "changes": an["changes"][:12],
        "flags": flags,
        "steps": ran,
        "strip": strip,
        "paths": {
            "frames": str(rec / "frames"),
            "frames_json": str(rec / "frames.json"),
            "steps_log": str(rec / "steps.jsonl"),
        },
        "note": "frame k is the screen at app time t_ms = k x %.3f ms; sha_all digests every full frame. Use up --status-bar-time "
        "to pin the display clock across takes." % (1000.0 / hz),
    }
    if moves is not None:
        result["motion"] = moves
        result["paths"]["motion"] = str(out / "motion")
    if failed:
        result.update(
            error="step-failed",
            message='step "{}" failed ({}): {}. The take ran to its end without it.'.format(
                failed["step"], failed["error"], failed["message"]
            ),
            failed_step=failed["step"],
        )
    elif not reply.get("ok"):
        result.update(
            error="device-failed",
            message="the frame-step take ended early: {}".format(reply.get("error")),
        )
    (out / "take.json").write_text(json.dumps(dict(result, reply=reply), indent=1))
    return result


# review of #1284 (finding 2): every wait checks the runner's liveness (its lock on the device's time page) this often, so a dead
# runner is a `runner-gone` answer within a second; a step command is bounded by progress (no new frame for this long), not N x 35 s
FRAME_ALIVE_EVERY_S = 0.5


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


def take(cli: ModuleType | SimpleNamespace, a: argparse.Namespace) -> dict[str, Any]:
    import frostline_look as LK
    import frostline_motion as MO

    out = Path(a.out).resolve()
    cur = cli.read_session() or {}
    if cur.get("state") != "ready":
        raise cli.Fail(
            "no-session",
            "take records a running device, and none is ready (%s): bring the app to the screen the take starts from first"
            % (cur.get("state") or "no session"),
            next="frostline up APP",
        )
    n = cli.session_time_scale(cur)
    steps = take_steps(cli, a)
    if getattr(a, "frame_step", None) is not None:
        return take_frame_step(cli, a, out, cur, steps)
    native = take_native_scale(a)
    frame_mb, _ = cli.record_frame_mb(
        cur,
        argparse.Namespace(native=bool(native), scale=str(native)),
        cur.get("frames"),
    )
    native_rate = cli.native_pacing_rate(cur)
    if a.max_s is None:
        limit, _ = (
            cli.native_seconds_fit(a.max_mb, frame_mb, rate=native_rate)
            if native
            else (30.0, 0)
        )
        a.max_s = min(30.0, limit or 0.001)
    if (
        not 0 < a.until_still <= 60000
        or not 0 < a.max_s < math.inf
        or not 1 <= a.tiles <= 24
    ):
        raise cli.Fail(
            "usage", "--until-still is 1..60000 ms, --max-s above 0, --tiles 1..24"
        )
    try:
        checks = MO.parse_assertions(
            a.assertion
        )  # a check that cannot be read is refused before anything starts: it must not pass by default
    except MO.MotionError as e:
        raise cli.Fail("usage", str(e), next="frostline take --help") from None
    take_fit(cli, a, n, frame_mb, native, native_rate=native_rate)
    try:
        out.mkdir(parents=True, exist_ok=True)
        if any(out.iterdir()):
            raise cli.Fail("usage", f"{out} is not empty: take writes a new directory")
    except PermissionError:
        raise cli.Fail(
            "permission",
            f"cannot write into {out}",
            next="frostline take /tmp/take1 --step 'tap-label \"General\"'",
        ) from None
    log, t0 = [], time.time()
    rec = out / "take"
    rec_args = [
        "record",
        rec,
        "--seconds",
        a.max_s,
        "--background",
        "--min-frames",
        1,
        "--max-mb",
        a.max_mb,
    ]
    if native:
        rec_args += ["--native", "--scale", native] + (
            ["--quality", "full"] if a.quality == "full" else []
        )  # fast is the recorder's default (kits before it have no flag)
    if a.video:
        rec_args += ["--video"]
    if a.fps:
        rec_args += ["--fps", a.fps]
    rc, r = cli._capture_child(rec_args, 90, log)
    if rc:  # the recorder's own refusal carries the arithmetic: pass it on, nothing was started
        raise cli.Fail(
            r.get("error") or "error",
            r.get("message") or f"record did not start (exit {rc})",
            next=r.get("next"),
            take=str(rec),
        )
    # From here a recorder (and maybe a motion capture) is running: every way out of this function stops them: a step that fails, a Ctrl-C, a SIGTERM
    # (an MCP client's timeout), an exception. A SIGKILL cannot be caught: the recorder ends at --max-s by itself, and a native one's switch is removed
    # by its watchdog.
    state = {"motion": False, "recorder_stopped": False, "motion_stopped": False}
    interrupted = None
    summ, rc_s, still, moves = {}, 1, None, None
    ran, failed = [], None

    def _terminate(signum: int, _frame: FrameType | None) -> None:
        raise KeyboardInterrupt(f"signal {signum}")

    old_term = signal.signal(signal.SIGTERM, _terminate)
    try:
        if a.motion:
            rc, r = cli._capture_child(["motion", "start"], 60, log)
            state["motion"] = rc == 0
        for words in steps:
            t1 = time.time()
            shown = (
                ["type", "<text>"] if words[:1] == ["type"] else words
            )  # typed text (a password) is never copied into the result or a log line
            rc, r = cli._capture_child(words, 120 + 30 * n, log, shown=shown)
            ran.append(
                {
                    "cmd": " ".join(shown),
                    "ok": rc == 0,
                    "wall_s": round(time.time() - t1, 1),
                }
            )
            if rc:
                failed = {
                    "step": ran[-1]["cmd"],
                    "error": r.get("error") or "error",
                    "message": r.get("message") or f"exit {rc}",
                }
                break
        if not failed:
            left = max(1.0, a.max_s - (time.time() - t0) / float(n))
            rc, r = cli._capture_child(
                [
                    "wait-stable",
                    a.until_still,
                    "--timeout",
                    round(left, 1),
                    "--or-after",
                    round(left, 1),
                ],
                60 + left * n,
                log,
            )
            still = bool(r.get("still", rc == 0)) if rc == 0 else False
            if still and a.tail > 0:
                time.sleep(
                    a.tail / 1000.0 * n
                )  # the recorder keeps going a moment: a change after "still" is a late shift
    except KeyboardInterrupt as e:
        interrupted = str(e) or "interrupted"
    finally:
        try:
            rc_s, summ = cli._capture_child(
                ["record", "--stop", rec], 300 + 20 * n, log
            )
            state["recorder_stopped"] = rc_s == 0
            if (
                rc_s and _take_recorder_alive(rec)
            ):  # the stop failed and the recorder is still going: one more try, never a silent leak
                rc_s, summ = cli._capture_child(["record", "--stop", rec], 120, log)
                state["recorder_stopped"] = rc_s == 0 or not _take_recorder_alive(rec)
        finally:
            try:
                if state["motion"]:
                    rc_m, _ = cli._capture_child(
                        ["motion", "stop", out / "motion"], 120, log
                    )
                    state["motion_stopped"] = rc_m == 0
            finally:
                signal.signal(signal.SIGTERM, old_term)
    if interrupted:
        failed = {
            "step": ran[-1]["cmd"] if ran else "(before the first step)",
            "error": "cancelled",
            "message": f"the take was interrupted ({interrupted})",
        }
    if state["motion"]:
        moves, jumps = _take_motion_moves(cli, a, out, log)
    try:
        frames_doc = json.loads((rec / "frames.json").read_text())
        rows = (
            frames_doc.get("frames", []) if isinstance(frames_doc, dict) else frames_doc
        )
    except (OSError, ValueError):
        rows = []
    an = MO.take_analysis(rows, a.until_still)
    take_ms = float(summ.get("seconds") or 0) * 1000.0
    flags = []
    if still is False and not failed:
        flags.append(
            f"never still: the screen was still changing after --max-s {a.max_s:g} app s (--until-still {a.until_still} ms)"
        )
    late = [
        sg
        for sg in an["changes"]
        if take_ms and still and sg["end_ms"] > take_ms - a.tail - 100
    ]
    if (
        late and a.tail > 0 and an["change_source"] == "pixels"
    ):  # a native take counts every present as a change: an app that keeps presenting (a cursor) would always "shift late"
        flags.append(
            "late change: the screen moved again at {:.0f} ms, after it had been still for {} ms (a late layout shift)".format(
                late[-1]["end_ms"], a.until_still
            )
        )
    for t in an["flicker_ms"]:
        flags.append(f"flicker at {t:.0f} ms (two buffers alternating: A B A)")
    if an["gaps"]:  # one line, not one per frame: how many, how long, where it started
        gl = an["gaps"]
        flags.append(
            "{} gaps of {:.0f}-{:.0f} ms between presents during motion (first at {:.0f} ms; a 60 Hz present is 17 ms)".format(
                len(gl),
                min(g["gap_ms"] for g in gl),
                max(g["gap_ms"] for g in gl),
                gl[0]["t_ms"],
            )
        )
    if summ.get("ended_by") == "seconds" and not failed:
        flags.append(
            f"the take ended at --max-s {a.max_s:g} app s (ended_by: seconds), not because the screen was still: more may have happened after it"
        )
    if (summ.get("missed") or 0) > 0:
        flags.append(
            "{} presented frames were not recorded (the recorder could not keep up)".format(
                summ["missed"]
            )
        )
    strip = None
    cmap = None
    blank = []
    if len(rows) > 1 and (rec / "frames").is_dir():
        tiles = MO.take_tiles(an, a.tiles, first_ms=float(rows[0].get("t_ms") or 0.0))
        try:
            sr = MO.strip(rec, out / "strip.png", times=tiles, cols=min(len(tiles), 6))
            sw, sh, _px = MO.png_read(out / "strip.png")
            strip = {
                "path": str(out / "strip.png"),
                "tiles_ms": tiles,
                "width": sw,
                "height": sh,
                "tile": sr.get("tile"),
                "image_tokens_estimate": int(sw * sh / TAKE_PIXEL_TOKENS),
            }
        except MO.MotionError as e:
            strip = {"error": str(e)}
        for t in tiles:
            j = max(
                (k for k, r in enumerate(rows) if float(r.get("t_ms") or 0) <= t),
                default=0,
            )
            try:
                w, h, px = MO.png_read(
                    rec / "frames" / ("{:06d}.png".format(rows[j]["i"]))
                )
                pct, _colour = LK.blank_pct(px, w, h)
                if pct is not None and pct >= 99.9:
                    blank.append(round(t, 1))
            except (OSError, ValueError, KeyError, MO.MotionError):
                pass
    if getattr(a, "map", False) and len(rows) > 1 and (rec / "frames").is_dir():
        try:
            names = None
            try:
                cur2 = cli.read_session() or {}
                names = (
                    take_element_namer(cli.get_tree(cur2, False).get("nodes", []))
                    if cur2.get("state") == "ready"
                    else None
                )
            except Exception:  # noqa: BLE001 - the device may be gone: the regions are then unnamed
                names = None
            cm = MO.change_map(
                rec,
                rows,
                out / "change-map.png",
                cell_px=8 * (int(native) if native else 1),
                names=names,
                scale_w=cli.screen_size(cur)[0],
            )
            if cm:
                cm["image_tokens_estimate"] = int(
                    cm["width"] * cm["height"] / TAKE_PIXEL_TOKENS
                )
                cmap = cm
        except (MO.MotionError, OSError, ValueError) as e:
            cmap = {"error": f"the change map could not be made: {e}"}
    if blank:
        flags.append(
            "blank screen in the tile(s) at {} ms (one colour: it may be what the app shows)".format(
                ", ".join(f"{t:.0f}" for t in blank[:4])
            )
        )
    result: dict[str, Any] = {
        "ok": not failed and rc_s == 0,
        "out": str(out),
        "seconds_app": summ.get("seconds"),
        "seconds_host": round(time.time() - t0, 1),
        "time_scale": n,
        "time_scale_note": f"the session's time scale ({n}) applies throughout: a take of A app seconds costs A x {n} host seconds",
        "frames": {
            "kept": summ.get("frames"),
            "presented": summ.get("presented"),
            "missed": summ.get("missed"),
            "dropped_by_fps": (summ.get("fps_cap") or {}).get("dropped"),
        },
        "still_at_ms": an["still_at_ms"],
        "ended_still": still,
        "changes": an["changes"][:12],
        "late_frames": an["late"],
        "change_source": an["change_source"],
        "flags": flags,
        "blank_frames": blank,
        "steps": ran,
        "strip": strip,
        "frame_size": {"scale": native or 1, "quality": a.quality if native else None},
        "paths": {
            "frames": str(rec / "frames"),
            "summary": str(rec / "summary.json"),
            **(
                {"video": str(rec / "video.mkv")}
                if a.video and (rec / "video.mkv").exists()
                else {}
            ),
        },
    }
    if summ.get("frame_gap"):
        result["frame_gap"] = summ["frame_gap"]
        flags.append(
            "no new frame for {:.1f} app s while the tree changed".format(
                summ["frame_gap"]["app_s"]
            )
        )
    if cmap is not None:
        result["change_map"] = cmap
    if moves is not None:
        result["motion"] = moves
    if state["motion"] and jumps:
        flags.extend(jumps[:6])
    if summ.get("ended_by") in ("max_mb", "session-ended"):
        result["stopped_by"] = summ["ended_by"]
        flags.append(
            "the take ended early ({}) with the frames it had".format(summ["ended_by"])
        )
    if checks:  # pass or fail per line: a check needs no picture to be read
        result["assertions"] = MO.check_assertions(checks, result)
        result["assertions_ok"] = all(r["ok"] for r in result["assertions"])
    if failed:
        if failed["error"] == "cancelled":
            result.update(
                error="cancelled",
                message='{} (at step "{}"): the recorder and the motion capture were stopped, and the take kept what it recorded'.format(
                    failed["message"], failed["step"]
                ),
                failed_step=failed["step"],
            )
        else:
            result.update(
                error="step-failed",
                message='step "{}" failed ({}): {}. The take kept what it recorded.'.format(
                    failed["step"], failed["error"], failed["message"]
                ),
                failed_step=failed["step"],
            )
    elif rc_s:
        result.update(
            error=summ.get("error") or "device-failed",
            message="the take could not be stopped cleanly: %s"
            % (summ.get("message") or f"exit {rc_s}"),
        )
    if checks and not result["assertions_ok"] and not result.get("error"):
        bad = [r for r in result["assertions"] if not r["ok"]]
        result.update(
            ok=False,
            error="expectation",
            message="{} of {} assertions failed: {}".format(
                len(bad),
                len(result["assertions"]),
                "; ".join(
                    "{} ({})".format(r["assert"], r.get("why") or "failed")
                    for r in bad[:4]
                ),
            ),
        )
    (out / "take.json").write_text(json.dumps(result, indent=1))
    return result


# ------------------------------------------------------------------------------------------- motion (lab 4 L4-0196, L4-0197)
def add_parsers(
    sub: argparse._SubParsersAction,
    ex: Callable[..., dict[str, Any]],
    *,
    command: str | None = None,
) -> None:
    if command is None or command == "take":
        tk = sub.add_parser(
            "take",
            help="one call: start the recorder, run the steps, wait until the screen is still, return numbers, flags and one strip",
            **ex(
                "frostline take /tmp/take1 --step 'tap-label \"General\"'",
                'frostline take /tmp/take1 --flow open-card.yaml --motion "Card" --video',
                "frostline take /tmp/take1 --step 'tap-label \"General\"' --scale 2",
                "frostline take /tmp/take1 --frame-step 60 --frames 90 --pause-at 10 --step 'tap-label \"General\"' --motion General",
            ),
        )
        tk.add_argument(
            "out",
            help="a new directory: take/ (frames, frames.json, summary), strip.png, take.json, video.mkv with --video",
        )
        tk.add_argument(
            "--step",
            action="append",
            metavar="CMD",
            help="a screen command to run while recording, without the word frostline: tap, tap-label, type, key, swipe, wait-stable, ... (repeatable, in order)",
        )
        tk.add_argument(
            "--flow",
            action="append",
            metavar="FILE",
            help="a flow file to run while recording (repeatable)",
        )
        tk.add_argument(
            "--until-still",
            type=int,
            default=800,
            metavar="MS",
            help="stop when the screen has been still this long, app ms (default 800)",
        )
        tk.add_argument(
            "--max-s",
            type=float,
            metavar="S",
            help="the longest take in app seconds (default up to 30 within the native raw budget); at time scale N it costs S x N host seconds, at most 600",
        )
        tk.add_argument(
            "--tail",
            type=int,
            default=400,
            metavar="MS",
            help="keep recording this long after the screen is still: a change in it is a late layout shift (default 400 app ms)",
        )
        tk.add_argument(
            "--assert",
            dest="assertion",
            action="append",
            metavar="CHECK",
            help="a check on the take, pass or fail per line, no picture needed (repeatable): still_at<=MS, "
            "changes=N, late_frames<=N, no:flicker|gap|late-change|blank|missed|position-jump|never-still, moved:ELEMENT, duration:ELEMENT=LO..HI (ms), "
            "curve:ELEMENT=NAME, overshoot:ELEMENT<=PCT; the element ones need --motion. A failed check makes the take fail with error expectation",
        )
        tk.add_argument(
            "--map",
            action="store_true",
            help="also write change-map.png: one frame-sized picture, brightness = how often each part of the screen changed, every changed region boxed and named by the ui-tree element it overlaps (text beside it: element, region, first and last change)",
        )
        tk.add_argument(
            "--tiles",
            type=int,
            default=TAKE_TILES,
            metavar="N",
            help="tiles in strip.png, chosen at the change points (default 12)",
        )
        tk.add_argument(
            "--motion",
            action="append",
            metavar="ELEMENT",
            help="time this element (needs the app to export layers: duration, curve, overshoot, stutter); repeatable",
        )
        tk.add_argument(
            "--video",
            action="store_true",
            help="also write video.mkv (a person will watch it: an agent does not need it)",
        )
        tk.add_argument(
            "--fps",
            type=int,
            default=None,
            help="keep at most this many frames per app second. Native recording budgets every raw present.",
        )
        tk.add_argument(
            "--scale",
            choices=("2", "3"),
            help="frames at this scale instead of the presented 402x874: 2 is the middle option (5.6 MB a frame, 27 ms of render), 3 the app's own scale",
        )
        tk.add_argument(
            "--native",
            action="store_true",
            help="frames at the app's own 3x: 12.6 MB and about 43 ms of render each, so a take stops at --max-mb after about 330 frames",
        )
        tk.add_argument(
            "--quality",
            choices=("fast", "full"),
            default="fast",
            help="with --scale/--native: fast (video as the frames arrive) or full (lossless PNG)",
        )
        tk.add_argument(
            "--max-mb",
            type=int,
            default=4096,
            help="a safety stop for the recorder (default 4096)",
        )
        # lab 3 v181 (Wave 2A): deterministic frame stepping; live frame step: on any device this kit's up started
        tk.add_argument(
            "--frame-step",
            type=int,
            metavar="HZ",
            help="deterministic frames: the device clock stands still at each frame time "
            "(1/HZ apart) until the device is idle, one frame is rendered and saved, then the clock moves on. The steps run while "
            "the take is paused at --pause-at. Needs a device with frame stepping (off by default: `frostline frame status` says "
            "whether this one has it, and if not why); `frostline up APP --status-bar-time 9:41` pins the display clock across takes.",
        )
        tk.add_argument(
            "--frames",
            type=int,
            metavar="N",
            help="with --frame-step: how many frames (default --max-s x HZ, else 90)",
        )
        tk.add_argument(
            "--pause-at",
            type=int,
            metavar="K",
            help="with --frame-step: the frame the steps start after (default 2 with steps)",
        )
        tk.add_argument(
            "--save",
            default="all",
            metavar="all|none|K,K",
            help="with --frame-step: which frames to keep as PNG (default all; every frame is hashed)",
        )
        tk.add_argument("--quiet-ms", type=int, metavar="MS", help=argparse.SUPPRESS)
        tk.add_argument("--quiet-core", type=float, metavar="C", help=argparse.SUPPRESS)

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
            choices=("freeze", "step", "resume", "status"),
            help="freeze: hold every device clock (already frozen: "
            "a no-op); step [N]: advance N frames (default 1; a live device is frozen first) and return the last index, whether "
            "the frame changed and presented vs expected; resume: let time flow again (already live: a no-op); status: frozen "
            'or not, and whether frame stepping is available. Code mode: set({time: "frozen" | "live"}) and step(n)',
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
            "--idle-timeout",
            type=int,
            default=300,
            metavar="S",
            help="with freeze (or a step that freezes): resume by itself after S seconds without a command (default 300)",
        )
        fz.add_argument(
            "--out", metavar="DIR", help="with step: copy each frame to DIR/NNNNNN.png"
        )
        fz.add_argument(
            "--no-save",
            action="store_true",
            help="with step: hash the frames, keep no PNG",
        )
