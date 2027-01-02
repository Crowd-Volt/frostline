"""Device reservation, staging, and readiness for up."""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NamedTuple, cast

import frostline_config as FC
import frostline_errors as ERR
import frostline_forward_lease as FL
import frostline_guard as GUARD
import frostline_labels as LBL
import frostline_runs as FRU
import frostline_sessions as SS
import frostline_stats as ST
from frostline_appstage import content_signature, launch_tree

from . import up_plan as plan
from .host import Host
from .launch_date import launch_date, started_there
from .launch_specs import UP
from .schema import Result

ADD_WARM_UP = "add-warm-"  # #3334: the session name of `add`'s warm-up (lifecycle._warm_launch), which a plain `up` never waits for


def _warming(session: dict[str, Any]) -> bool:
    return str(session.get("id")).startswith(ADD_WARM_UP)


OWN_FIRST_START_S = 300  # MEASURED 12-23: 60 to 90 s, order recording included; 179 s before it when the kit brings a new view of iOS


def share_the_box(host: Host, fd: int) -> float:
    """a device's shared hold of the host LAUNCH.lock. A live solo session holds it exclusive until its down, so no wait ends
    it: the refusal comes at once (dogfood 12-14: a device `up` beside a solo session said nothing for 30 s, then busy). A solo
    launch that is starting or stopping, or a finishing background build, gets the bounded wait (L4-0160). L4-0247: the
    refusal names the solo session and what ends it. The kit's own first start, during an install or an update, ends by itself:
    it is waited for, and said. Answers the seconds waited."""
    try:
        host._launch_lock(fd, fcntl.LOCK_SH, timeout=0)
        return 0.0
    except OSError:
        pass
    started = time.monotonic()
    if host.first_start_yields():
        with contextlib.suppress(OSError):
            host._launch_lock(fd, fcntl.LOCK_SH)
            return time.monotonic() - started
    if host.own_first_start():
        print(
            "frostline up: Frostline is updating: its own first start of the new kit is running, usually a minute; this one "
            "goes on by itself after it",
            file=sys.stderr,
            flush=True,
        )
        with contextlib.suppress(OSError):
            host._launch_lock(fd, fcntl.LOCK_SH, timeout=OWN_FIRST_START_S)
            return time.monotonic() - started
    if not any(host._session_device(p) is None for p, _ in host.live_sessions()):
        try:
            host._launch_lock(fd, fcntl.LOCK_SH)
            return time.monotonic() - started
        except OSError:
            pass
    host.busy_solo_holds_box()
    return time.monotonic() - started


def whole_box(host: Host, fd: int) -> None:
    """the hold of the host LAUNCH.lock of a launch without a device name, which has the machine alone. A phone that runs shares it until
    its own end, so no wait ends that: the caller refuses at once (MEASURED 2026-12-24: 30 s of nothing, then busy). One that is ending,
    an add's first launch, a spare of the pool and a finishing background build get the bounded wait (L4-0160)."""
    try:
        host._launch_lock(fd, fcntl.LOCK_EX, timeout=0, solo=True)
        return
    except OSError:
        if any(
            host._session_device(key) not in (None, host.BG_DEVICE, host.LS_DEVICE)
            and x.get("state") != "stopping"
            and not _warming(x)
            and not (host._free_standby(x) and x["standby"].get("pool"))
            for key, x in host.live_sessions()
        ):
            raise
    host._launch_lock(fd, fcntl.LOCK_EX, solo=True)


def execute(a: argparse.Namespace, host: Host) -> Result:
    """The lab route's `up` (no core there; the installed `up` is the Go core's, which waits itself) and the runtime's own launches."""
    started = begin(a, host)
    if not isinstance(started, Launched):
        return started
    if a.no_wait:
        return no_wait_reply(a, host, started)
    c = carry(a, host, started)
    transient = {"orphan_reads": 0, "foreign_reads": 0}  # L4-0250
    deadline, sid = time.monotonic() + cast(float, c["wait_s"]), cast(str, c["session"])
    proc = started.proc
    proc_alive = lambda: proc.poll() is None  # noqa: E731
    while True:
        s = host.read_session() or {}
        verdict = host.up_poll_verdict(s, sid, proc_alive())
        confirming_until = s.get("ready_confirm_until") if s.get("id") == sid else None
        confirming = (
            confirming_until is not None and time.time() < confirming_until + 0.5
        )
        if time.monotonic() >= deadline and not confirming:
            break
        if verdict in transient:
            transient[verdict] += 1
            time.sleep(0.05)
            continue
        if verdict == "stop":
            break
        time.sleep(0.05 if s.get("state") == "first-ui" else 0.25)
    return finish_launch(a, host, c, running=proc_alive(), transient=transient)


def begin(a: argparse.Namespace, host: Host) -> "Launched | Result":
    """Everything up to the started supervisor: an early answer (a standby claimed, the app already running) or the launch.
    Own refused-run cleanup here so it cannot replace the original startup error."""
    try:
        try:
            return launch(a, host)
        except plan.LaunchUsage as error:
            raise host.Fail("usage", str(error), **error.extra) from error
    except Exception as error:
        if isinstance(error, host.Fail):
            error.extra.setdefault("phases", host.up_phase_times())
            if getattr(a, "_warm", None):
                error.extra.setdefault("warm", a._warm)  # lab 3 v197
        stop = getattr(
            a, "_trace_stop_unrecorded", None
        )  # active density r2: a tracer this refused up started (see below)
        if stop:
            try:
                open(
                    stop + ".abort", "a"
                ).close()  # the tracer polls STOP.abort (L4-0143) and quits without a record
            except OSError:
                pass
        pending = getattr(a, "_pending_run", None)
        if pending is not None:
            try:
                pending.rmdir()  # only an empty, refused run; never erase launch evidence
            except OSError:
                pass
        raise


@dataclass(frozen=True, slots=True)
class LaunchIntent:
    overlay_source: Path | None
    overlay_expected: dict[str, str] | None
    device_type_info: dict[str, object] | None
    deadline: float
    budget: float
    recipe_app: str | None
    given: dict[str, object]
    replayed: dict[str, object]


@dataclass(frozen=True, slots=True)
class Reservation:
    lock_fd: int
    host_fd: int | None
    free_gb: float
    trace_stop: str | None
    ls_wait: object
    bg_stopped: object
    ns_prune: object
    waited_s: float = 0.0  # in the box's line (DESIGN-density-6-admission §9c): not the launch's own time


@dataclass(frozen=True, slots=True)
class StagedLaunch:
    session: dict[str, Any]
    sid: str
    run: Path
    launch_secrets_file: Path | None
    app_seconds: int
    lifetime: dict[str, object] | None


@dataclass(frozen=True, slots=True)
class Launched:
    """A launch whose supervisor is running: what the wait that follows it needs."""

    intent: LaunchIntent
    staged: StagedLaunch
    proc: subprocess.Popen[bytes]
    free_gb: float
    cache_warning: str | None

    @property
    def pid(self) -> int:
        return self.proc.pid


def _check_label(label: str, host: Host) -> None:
    labels = LBL.live_labels(host.stored_sessions(), host.supervisor_alive, host.DEVICE)
    if error := LBL.label_error(label, host.AGENT_ROOT / "devices", labels):
        raise host.Fail(
            "usage",
            error,
            next=host.ERR.Step(hint="repeat the same up with another --label"),
        )


@contextlib.contextmanager
def _label_lock(label: str | None, host: Host) -> Generator[int | None]:
    if label is None:
        yield None
        return
    directory = host.AGENT_ROOT / "devices"
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory / "CPUS.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _check_label(label, host)
        yield fd
    finally:
        os.close(fd)


class LaunchOnly(NamedTuple):
    """An option that only a launch turns on: asked of an app that is up without it, it is refused, never answered as `already`."""

    # whether a launch with these variant tokens is without it
    lacks: Callable[[Sequence[str]], bool]
    flag: str
    without: str  # the app is up without ...
    turns: str
    why: str


def _without_date(a: argparse.Namespace, host: Host, tokens: Sequence[str]) -> bool:
    """`up --date` of a phone that runs on another date: one that started on this very minute, or on this day when only a day was asked for,
    has it."""
    started = [int(t[5:]) for t in tokens if re.fullmatch(r"date\.[0-9]+", t)]
    wanted, exact = _launch_date(a, host, tokens)
    return not started or not started_there(started[0], wanted, exact=exact)


def _launch_date(
    a: argparse.Namespace, host: Host, tokens: Sequence[str]
) -> tuple[int, bool]:
    zone = next((t[3:].replace(".", "/") for t in tokens if t[:3] == "tz."), None)
    try:
        return launch_date(a.date, zone, time.time())
    except ValueError as wrong:
        raise host.Fail("usage", str(wrong)) from None


def date_token(a: argparse.Namespace, host: Host) -> list[str]:
    """up --date: date.<seconds since 1970>, the phone's calendar at its start (launch.py --start-date)"""
    if getattr(a, "date", None) is None:
        return []
    if (getattr(a, "time_scale", None) or 1) > 64:
        raise host.Fail("usage", "--date goes with a --time-scale of 64 or less.")
    return [f"date.{_launch_date(a, host, (a.variant or '').split('+'))[0]}"]


_DECIDED = (
    "is decided before a device's first code runs, and a relaunch keeps the device."
)
LAUNCH_ONLY = {
    "app_logs": LaunchOnly(
        lambda tokens: "applogs" not in tokens,
        "--app-logs",
        "its log lines",
        "turns them on",
        "sets the app's environment, which a running app and a relaunch keep as it was.",
    ),
    "own_localhost": LaunchOnly(
        lambda tokens: "ownlocalhost" not in tokens,
        "--own-localhost",
        "a localhost of its own",
        "gives it one",
        _DECIDED,
    ),
    "machine_localhost": LaunchOnly(
        lambda tokens: "ownlocalhost" in tokens,
        "--machine-localhost",
        "this machine's localhost",
        "opens it",
        _DECIDED,
    ),
}


def _needs_a_launch(
    a: argparse.Namespace, session: dict[str, Any]
) -> LaunchOnly | None:
    tokens = (session.get("variant") or "").split("+")
    return next(
        (
            only
            for name, only in LAUNCH_ONLY.items()
            if getattr(a, name, False) and only.lacks(tokens)
        ),
        None,
    )


def running_app_reply(a: argparse.Namespace, host: Host) -> Result | None:
    session = host.read_session()
    if (
        not session
        or session.get("state") in ("ended", "failed")
        or not host.supervisor_alive(session)
        or (session.get("standby") or {}).get("pool")
        and not session["standby"].get("claimed_at")
    ):
        return None
    app = session.get("app") or {}
    running = host._holder(host.DEVICE, session)["app"]
    target = a.target
    path = host._resolve_caller_app(a, target) if target else None
    requested = (
        (host.H.app_info(launch_tree(path) or path) or {}).get("bundle_id")
        if path
        else None
    )
    if requested:
        same_app = requested == app.get("bundle_id")
    else:
        names = (running, app.get("display"), app.get("bundle_id"))
        same_app = bool(
            target
            and any(name and host.H.norm(target) == host.H.norm(name) for name in names)
        )
    if not same_app:
        raise host.Fail(
            "busy", f"{running} is already running on this device.", running_app=running
        )
    words = (session.get("variant") or "").split("+")
    on = [w[8:] for w in words if w[:8] == "runtime."]
    if on != ([a.runtime] if getattr(a, "runtime", None) else []):  # not this runtime
        why = f"{running} is up on {on[0] if on else 'the default runtime'}, not the one asked for"
        again = f"with --runtime {a.runtime}" if getattr(a, "runtime", None) else ""
        raise host.Fail(
            "busy", why + ".", running_app=running, next=host.ERR.start_again(again)
        )
    if getattr(a, "date", None) and _without_date(a, host, words):
        raise host.Fail(
            "busy",
            f"{running} is up on another date, and only a launch sets it.",
            running_app=running,
            next=host.ERR.start_again("with --date"),
        )
    if only := _needs_a_launch(a, session):
        why = f"{running} is up without {only.without}"
        raise host.Fail(
            "busy",
            why + ".",
            running_app=running,
            next=host.ERR.start_again(f"with {only.flag}"),
        )
    navigation = plan.navigation(session.get("variant"))
    if getattr(a, "instant_navigation", False) and not navigation:
        why = f"{running} is up with sliding pushes, not --instant-navigation"
        raise host.Fail(
            "busy",
            why + ".",
            running_app=running,
            next=host.ERR.start_again("with --instant-navigation"),
        )
    if session.get("state") != "ready":
        raise host.Fail("busy", f"{running} is still starting on this device.")
    return {
        "ok": True,
        "already": True,
        "state": "ready",
        "session": session.get("id"),
        "device": host.DEVICE,
        "ready_by": session.get("ready_by"),
        **({"navigation": navigation} if navigation else {}),
    }


def launch(a: argparse.Namespace, host: Host) -> Launched | Result:
    # The Metal layer logs its present-to-present statistics every N frames, in every launch: `frostline frame stats` reads them as the
    # app's frame rate, with no relaunch (measured: no cost in first UI, CPU or memory, w2-observe r14). It reaches the app as every
    # FROSTLINE_CHILD_ENV_* variable does; a caller's own value of the variable (0 = off) is kept. Set before the standby claim
    # compares this launch's FROSTLINE_* environment with the standby's, which the same default made (canary 11-30).
    os.environ.setdefault(ST.FRAMESTATS_ENV, str(ST.FRAMESTATS_WINDOW))
    label = getattr(a, "label", None)
    if label is not None:
        _check_label(label, host)
    if host.IN_RUN is True and (reply := running_app_reply(a, host)):
        return reply
    intent = configure_launch(a, host)
    if isinstance(intent, dict):
        return intent
    host._sweep_launch_secrets()  # REVIEW-1561 P1: a killed launch's payload is gone by the next launch or down
    a._locks = []  # lock fds still this process's: closed on every refusal
    a._pending_launch_secrets = None
    a._kit_check = None
    try:
        reservation = reserve_launch(a, host, intent)
        intent = replace(intent, deadline=intent.deadline + reservation.waited_s)
        with _label_lock(label, host) as label_fd:
            try:
                staged = stage_launch(a, host, intent, reservation, label_fd=label_fd)
            except Exception:
                # a kit that changed is the cause, whatever it broke
                kit_verified(a, host, max(intent.deadline, time.monotonic() + 5))
                raise
            proc, cache_warning = start_supervisor(a, host, intent, reservation, staged)
    finally:
        while a._locks:
            os.close(a._locks.pop())
        if a._pending_launch_secrets is not None:
            with contextlib.suppress(OSError):
                a._pending_launch_secrets.unlink()
            a._pending_launch_secrets = None
        if a._kit_check is not None:
            a._kit_check.end()
    return Launched(intent, staged, proc, reservation.free_gb, cache_warning)


def no_wait_reply(a: argparse.Namespace, host: Host, launched: Launched) -> Result:
    s = launched.staged
    return {
        "ok": True,
        "session": s.sid,
        "state": "booting",
        "run": str(s.run),
        "disk_free_gb": round(launched.free_gb, 1),
        "device": host.DEVICE,
        "moved": getattr(a, "_moved", None),
        "cpu_budget": s.session.get("cpu_budget"),
        "phases": host.up_phase_times(),
        **({"warnings": [launched.cache_warning]} if launched.cache_warning else {}),
    }


def carry(a: argparse.Namespace, host: Host, launched: Launched) -> Result:
    """What the wait for a started launch needs, as the JSON the Go verb hands back to `finish`."""
    i, s = launched.intent, launched.staged
    return {
        "session": s.sid,
        "run": str(s.run),
        "pid": launched.pid,
        "device": host.DEVICE,
        "budget": i.budget,
        "wait_s": max(0.0, i.deadline - time.monotonic()),
        "app_seconds": s.app_seconds,
        "lifetime": s.lifetime,
        "free_gb": launched.free_gb,
        "cache_warning": launched.cache_warning,
        "moved": getattr(a, "_moved", None),
        "warm": getattr(a, "_warm", None),
        "recipe_app": i.recipe_app,
        "given": i.given,
        "replayed": i.replayed,
        "t_start": host.T_START,
        "app": getattr(a, "app", None),
        "variant": getattr(a, "variant", None),
        "bg_frozen": bool(s.session.get("bg_frozen")),
        "standby": bool(getattr(a, "standby", False)),
        "no_wait": bool(a.no_wait),
    }


def configure_launch(a: argparse.Namespace, host: Host) -> LaunchIntent | Result:
    a._t_begin = time.time()
    overlay_source = getattr(a, "dev_overlay", None)
    overlay_expected = None
    if overlay_source is not None:
        import frostline_overlay as overlay

        try:
            overlay.require_local(
                host.INSTALLED,
                background=host.GATED
                or a.no_wait
                or getattr(a, "exec_host", False)
                or bool(getattr(a, "xct", None)),
            )
            overlay.session_options(a)
            overlay_source = overlay.source_path(overlay_source)
            content = json.loads((host.CFG.home / "stack/KIT-FILES.json").read_text())[
                "content_sha256"
            ]
            overlay_expected = overlay.requested(overlay_source, content)
            a.ephemeral = True
        except (OSError, ValueError, KeyError) as error:
            raise host.Fail("permission", str(error)) from error
    host._standby_variant_refused(a)  # lab 3 v194 (F3)
    if getattr(a, "standby", False):  # lab 3 v193 (Wave 2C part 1)
        host._warm_pool_args(a)
    recipe_app = None
    given, replayed = {}, {}
    if (
        getattr(a, "target", None)
        and not getattr(a, "app", None)
        and not host.GATED
        and host.DEVICE not in (host.BG_DEVICE, host.LS_DEVICE)
        and not any(
            getattr(a, k, False) for k in ("standby", "exec_host", "xct", "ui_test")
        )
    ):
        hit = host._resolve_caller_app(a, a.target)
        if hit and host.H.recipe_allowed(host.CFG, hit) and _names_the_app(hit, host):
            recipe_app = hit
            given, replayed = host.H.up_recipe(
                a, host.H.launch_settings(hit, host.CFG).get("recipe")
            )
    if not getattr(a, "standby", False):  # a spare phone's words are our own
        host.variant_refused(a.variant, a.target if replayed.get("variant") else None)
    plan.apply_defaults(a)  # after the recipe: caller > recipe > default
    readiness = plan.readiness(a.timeout, getattr(a, "ui_timeout", None))
    budget = readiness.seconds
    budget += max(min(getattr(a, "queue", 0) or 0, 1800), 0)  # up --queue
    if readiness.warning:
        print(readiness.warning, file=sys.stderr)
    if (
        getattr(a, "keychain", False)
        or getattr(a, "keep_keychain", False)
        or getattr(a, "force", False)
    ) and not getattr(a, "clear_state", False):
        raise host.Fail(
            "usage",
            "--keychain / --keep-keychain / --force go with --clear-state (they decide how much of the app data the clear keeps)",
        )
    if not getattr(
        a, "exec_host", False
    ):  # tooling r8: a length this kit cannot start is refused here, not 8 s into the launch
        cannot = host.CU.session_minutes_refusal(
            a.minutes, host.CU.session_limit(host.CANON)
        )
        if cannot:
            target = getattr(a, "target", None) or getattr(a, "app", None)
            raise host.Fail(
                "usage",
                cannot[0],
                why="session-limit",
                minutes_max=host.CU.session_limit(host.CANON)["max"],
                next=ERR.Step("up", target, "--minutes", cannot[1])
                if target
                else ERR.Step(hint=f"the same with --minutes {cannot[1]:d}"),
            )
    if not getattr(a, "standby", False) and host.DEVICE not in (
        host.BG_DEVICE,
        host.LS_DEVICE,
    ):  # lab 3 v197: this device's standby, the solo session's too (.39 said busy)
        claimed = host._pool_up(a)
        if claimed is not None:
            if (
                claimed.get("state") == "ready"
                and recipe_app
                and (
                    recipe := host.H.launch_recipe_result(
                        host.CFG, recipe_app, given, replayed
                    )
                )
            ):
                claimed["recipe"] = recipe
            return claimed
    if getattr(a, "from_device", None) and not (
        getattr(a, "app", None) or getattr(a, "target", None)
    ):
        a.target = host._snapshot_app_target(a.from_device)
    up_deadline = (
        time.monotonic() + budget
    )  # C149: one host readiness budget (L4-0183: also honours --ui-timeout)
    launch_args = UP.bind(a)
    target = plan.target_plan(launch_args, launch_args.target)
    a.target, a.variant = target.target, target.variant
    if target.idle_seconds is not None:
        a.exec_idle_s = target.idle_seconds
    host._profile_variant(a)  # lab 2 t175
    host._locale_variant(a)  # lab 4 t92
    host._timezone_variant(a)  # lab 5 r11
    device_type_info = host._device_type_variant(a)  # device-sizes step 1
    a.variant = host.H.status_bar_variant(
        a.variant, getattr(a, "status_bar_time", None)
    )
    if (
        getattr(a, "app", None)
        and not getattr(a, "target", None)
        and "/" not in a.app
        and not Path(a.app).exists()
    ):
        # tooling lane r6 (lab 4 wishlist): `up --app settings` was read as a path in the current folder and answered with a
        # permission error about /. A bare word that is no path is a name, as `up NAME`
        a.target, a.app = a.app, None
    if getattr(a, "target", None):
        if a.app:
            raise host.Fail(
                "usage", "give the app once: frostline up NAME (or --app PATH)"
            )
        hit = recipe_app or host._resolve_caller_app(a, a.target)
        if not hit:
            names = [x["name"] for x in host.H.list_apps(host.CFG)]
            raise host.Fail(
                "not-found",
                f"no app called {a.target!r}",
                apps=names,
                next=host.ERR.up_not_found_next(
                    a.target, names
                ),  # DOGFOOD-3 F18: from the name asked for
                why=("Added apps: {}.".format(", ".join(names)))
                if names
                else "No apps are added yet.",
            )
        a.app = hit
    if device_type_info and (filed := _filed(a)):  # gone: its copy says so
        host._app_for_device(
            a.app,
            str(device_type_info["id"]),
            getattr(a, "_typed_argv", None),
            tree=filed,
        )
    if getattr(a, "dev", False):
        a.variant = plan.development_variant(a.variant or "")
    return LaunchIntent(
        overlay_source,
        overlay_expected,
        device_type_info,
        up_deadline,
        budget,
        recipe_app,
        given,
        replayed,
    )


def _asks_for_a_place(a: argparse.Namespace) -> bool:
    """whether the typed `up` waits in line for the machine (--queue)"""
    typed: list[str] = list(getattr(a, "_typed_argv", None) or ())
    ours = typed[: typed.index("--")] if "--" in typed else typed
    return any(w.split("=", 1)[0] == "--queue" for w in ours)


def prune_stale(host: Host, keep: list[str], up_deadline: float) -> dict[str, Any]:
    """Remove what starts that died left behind, by nsprune.py, when there is anything old enough to look at."""
    import nsprune

    if not nsprune.anything_stale(str(host.R), keep):
        return {"mode": "stale", "removed": 0, "looked": "names"}
    try:
        pr = host._run_up_preparation(
            ["python3", "-B", str(host.CANON / "tools/nsprune.py"), "stale", *keep],
            up_deadline,
            limit=900,
            capture_output=True,
            text=True,
            env=dict(os.environ, FROSTLINE_STATE=str(host.R)),
        )
        if pr.returncode == 0 and pr.stdout.strip():
            return json.loads(pr.stdout.strip().splitlines()[-1])
        return {"rc": pr.returncode, "stderr": pr.stderr[-300:]}
    except (subprocess.TimeoutExpired, ValueError) as e:
        return {"error": repr(e)}


def reserve_launch(
    a: argparse.Namespace, host: Host, intent: LaunchIntent
) -> Reservation:
    overlay_expected = intent.overlay_expected
    up_deadline = intent.deadline
    ls_wait = (
        host._ls_prep_wait(a, deadline=up_deadline)
        if overlay_expected is None
        and host.DEVICE not in (host.BG_DEVICE, host.LS_DEVICE)
        else None
    )  # canon4.20 goal 4
    if time.monotonic() >= up_deadline and not a.no_wait:
        raise host.Fail(
            "timeout",
            "launch preparation exhausted the host timeout",
            ls_prep_wait=ls_wait,
        )
    bg_stopped = (
        host._bg_stop_recording()
        if overlay_expected is None
        and host.DEVICE not in (host.BG_DEVICE, host.LS_DEVICE)
        else None
    )  # lab 2 t114 (before any lock)
    lock_fd = host_fd = None
    if host.DEVICE is None and not host.SOLO and not host.GATED:
        # lab 4 L4-0232 (team decision c): a plain up while only tool devices (exec-host) are up takes a free device (as
        # --device auto) instead of waiting 30 s on their host lock and failing busy; --solo still waits for the whole box
        # #3334: an add's warm-up (its own short session on a free slot) is one of those too
        live = host.live_sessions()
        if (
            live
            and all(x.get("exec_host") or x.get("xct") or _warming(x) for _, x in live)
            and all(Path(p).parent != host.AGENT_ROOT for p, _ in live)
        ):
            host.select_auto_device()
            os.environ["FROSTLINE_DEVICE"] = "auto"
            a._moved = "only tool devices (exec-host) or an add's warm-up were up: this launch took a free device"
    if host._DEV_ARG == "auto":  # lab 4 L4-0097: first free d1..d16
        lock_fd = host.auto_slot(a)
    trace_stop = (
        host.readahead_start(a) if overlay_expected is None else None
    )  # lab 4 L4-0051/L4-0081: before seal verify (canon4.12 r7)
    # active density r2: cmd_up aborts it if this up fails before the supervisor has been started (the review of #1180: not merely
    # before the session dict holds the path; staging, the capacity check, the supervisor log and the spawn still run after that).
    # MEASURED (r1, 4.37.11): `up --device b1` on a running b1 left the tracer at 100% of a core until its 240 s deadline.
    a._trace_stop_unrecorded = trace_stop
    if not host.DEVICE:
        host.first_start_yields()
    s = host.read_session()
    if s and s.get("state") not in ("ended", "failed") and host.supervisor_alive(s):
        h = host._holder(
            host.DEVICE, s
        )  # L4-0247: say where, since when, and what to do
        cmd = host._down_cmd(h)
        filed = _filed(a)
        app = host.H.app_info(filed) if filed else None
        up_now = (s.get("app") or {}).get("bundle_id")
        same_app = bool(app and app["bundle_id"] == up_now)
        only = _needs_a_launch(a, s)
        if only and same_app:
            where = f" on device {host.DEVICE}" if host.DEVICE else ""
            raise host.Fail(
                "busy",
                f"{h['app']} is up{where} without {only.without}, and only a launch {only.turns}.",
                session=s.get("id"),
                device=host.DEVICE,
                holders=[h],
                next=host.ERR.start_again(f"with {only.flag}"),
                why=f"{only.flag} {only.why}",
            )
        if not host.DEVICE and (
            not same_app or _asks_for_a_place(a) or host.own_first_start()
        ):  # it holds the whole machine: the next step waits for it
            host.busy_solo_holds_box()
        two = host.other_ios(s, getattr(a, "runtime", None))
        exited = FRU.app_gone(s) is not None  # the device stays up for its logs
        if exited:
            h["state"] = "app-exited"
        raise host.Fail(
            "busy",
            "{} {} {}({}). {}".format(
                h["app"],
                "has exited, and is still up"
                if exited
                else "is already running"
                if s.get("state") == "ready"
                else f"is already {s.get('state')}",
                (f"on device {host.DEVICE} " if host.DEVICE else "")
                + (f"on iOS {two[0]} " if two else ""),
                ", ".join(
                    x
                    for x in (
                        "started {}".format(h["started"]) if h.get("started") else None,
                        "ends by {}".format(h["ends_by"]) if h.get("ends_by") else None,
                    )
                    if x
                )
                or "live",
                f"Start another on {host._another_device_text()}, or end this one first if you started it ({host._run_text(cmd)})."
                if host.DEVICE
                else "It has no device name, so it has the whole machine: another starts when it ends.",
            ),
            session=s.get("id"),
            device=host.DEVICE,
            holders=[h],
            next=host.busy_next(s, same_app, exited, two),
            why="One app runs per device (or in the solo session) at a time.",
        )
    if lock_fd is None:
        if host.DEVICE:
            host.STATE.mkdir(parents=True, exist_ok=True)
        else:  # the warm pool's free standbys yield to a solo launch (they hold the host lock shared)
            host.busy_if_devices(evict=True)
        lock_fd = os.open(host.LAUNCH_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            if host.DEVICE:
                host._launch_lock(lock_fd, fcntl.LOCK_EX, solo=False)
            else:
                whole_box(host, lock_fd)
        except OSError:
            os.close(lock_fd)
            if host.DEVICE:  # L4-0247 (was: 'device dN is held by another launch')
                raise host.Fail(
                    "busy",
                    f"Device {host.DEVICE} is busy: another `up` or `down` on it is in progress. Pick {host._another_device_text()}, or wait a moment "
                    "and try again.",
                    next=host._same_up_on_device(
                        getattr(a, "_typed_argv", None),
                        host.DEVICE,
                        hint="the same line again in a moment, when the other call is done; status shows it",
                    ),
                ) from None
            host.busy_if_devices()  # devices hold the host lock shared
            raise host._machine_busy(
                "Another `frostline up` is starting on this box right now.",
                "A solo launch runs alone on the box.",
                [],
            ) from None
        a._locks.append(lock_fd)
    if host._DEV_ARG != "auto":  # under the lock; auto cleaned its slot as it took it
        host.clear_dead_session(host.read_session())
    waited = time.monotonic()
    # a refill waited in line before it took the device's locks
    if not getattr(a, "_admitted", False):
        host.admit_wait(  # lab 4 L4-0245 / DESIGN-density-6-admission: wait in line (checked again under CPUS.lock below)
            None,
            getattr(a, "queue", None),
            evict=not getattr(a, "standby", False),
            uncached=bool(getattr(a, "runtime", None)),  # no shared cache
        )
    waited = time.monotonic() - waited
    up_deadline += waited  # the wait in line is not the launch's own time (the call's deadline has room for it)
    free_gb = host.preflight()
    if (
        host.DEVICE and host.DEVICE not in (host.BG_DEVICE, host.LS_DEVICE)
    ):  # lab 4 L4-0097: devices share the host; a solo session holds LAUNCH.lock exclusive and excludes them (never the kit's own quiet starts)
        host_fd = os.open(host.HOST_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
        a._locks.append(host_fd)
        held = share_the_box(host, host_fd)
        waited, up_deadline = waited + held, up_deadline + held
    # Prune only stale, unused namespaces and keep every live session's namespace.
    keep = sorted(
        {
            os.path.dirname(x["prefix"])
            for _, x in host.live_sessions()
            if x.get("prefix")
        }
    )
    ns_prune = prune_stale(host, keep, up_deadline)
    verifier = (
        host.CANON / "tools/kit_verify.py" if host.INSTALLED else host.CANON / "seal.py"
    )  # canon4.10 H13: the kit + setup outputs
    verify_args = ["--read-only"] if overlay_expected is not None else []
    a._kit_check = host._UpPreparation(  # kit_verified takes its answer
        ["python3", "-B", str(verifier), "verify", *verify_args], cwd=host.CANON
    )
    return Reservation(
        lock_fd, host_fd, free_gb, trace_stop, ls_wait, bg_stopped, ns_prune, waited
    )


def kit_verified(a: argparse.Namespace, host: Host, deadline: float) -> None:
    """refuses the start when the kit, or what `setup` made of it, is not as it was. The check began when this start had its locks, and runs
    beside the staging of the app: no record, secret or supervisor of this start is there before its answer."""
    check = getattr(a, "_kit_check", None)
    if check is None:
        return
    v = check.result(deadline)
    if v.returncode:
        msg, extra = host.ERR.verify_failed(
            Path(v.args[2]).name, v.stdout + v.stderr
        )  # tooling lane: the first file that differs
        raise host.Fail("verify", msg, output=(v.stdout + v.stderr)[-600:], **extra)


class Localhost(NamedTuple):
    own: bool  # whether the launch gets one of its own
    said: list[str]  # what was said about this launch, as variant tokens
    note: (
        Path | None
    )  # the app's localhost_note, None for a launch that says nothing about the app


def _ran_it(was: dict[str, Any], app: str | None, host: Host) -> bool:
    """whether the device with the record WAS ran the app that is filed at APP now: another one can have its name by now"""
    had = was.get("app") or {}
    if host.readahead_key(had.get("source")) != host.readahead_key(app):
        return False
    now = (host.H.app_info(app) or {}) if app else {}
    return bool(had.get("bundle_id") == now.get("bundle_id"))


def whose_localhost(
    a: argparse.Namespace, host: Host, app: str | None = None
) -> Localhost:
    """whose localhost a launch gets, of APP (else a.app); changes nothing. A launch in a device's place (`_stands_in`: the core's; `_was`: the
    record of the one that ended, which a flow starts again) has that device's, and is no word of anybody's about the app; a flow that finds
    another app there than the one that ended goes by what is known of that app. Nor is a phone made
    ready (`standby`): no app runs in it before somebody takes it, and that launch is compared with it (_warm_mismatch). Nor is the start of a
    build that does not lie under the name, but in its own copy (`OWN_COPY`, as of an `up --state`) or moved aside (`FILED_BUILD`): another app
    has the name by now."""
    app = app or getattr(a, "app", None)
    was: dict[str, Any] | None = getattr(a, "_was", None)
    ready = getattr(a, "standby", False)
    again = was is not None and not ready and _ran_it(was, app, host)
    said = [
        t
        for t in ((was or {}).get("variant") or "").split("+")
        if t == "ownlocalhost" or (t == "machinelocalhost" and (ready or again))
    ]
    if getattr(a, "own_localhost", False):
        said.append("ownlocalhost")
    if getattr(a, "machine_localhost", False):
        said.append("machinelocalhost")
    no_word = (
        getattr(a, "_stands_in", False)
        or ready
        or (app and launch_tree(app) != Path(app))
        or again
    )
    note = localhost_note(host, app) if app and not no_word else None
    own = FC.own_localhost(said + (a.variant or "").split("+")) or bool(
        getattr(a, "_by_frostline", False) and note and os.path.lexists(note)
    )
    return Localhost(own, said, note)


def keep_localhost(a: argparse.Namespace, host: Host, its: Localhost) -> None:
    """notes what the person who asked for this launch said, for the ones that Frostline makes of the app by itself. Those note nothing: their
    wall can be the account's file alone, and would outlive it."""
    if its.note is None or getattr(a, "_by_frostline", False):
        return
    if its.own:
        note_own_localhost(its.note)
    elif not host.H.RECIPE_READ_ONLY:
        with contextlib.suppress(OSError):  # it stays: a wall too many
            its.note.unlink()


def localhost_word(a: argparse.Namespace, host: Host) -> list[str]:
    """whose localhost the app has, as a variant token, so that the session's record says it whoever decided it"""
    its = whose_localhost(a, host)
    if its.own and not os.access(FL.NFT, os.X_OK):
        raise host.Fail(
            "unsupported",
            "A localhost of its own needs nftables, which this machine does not have. The app was not started.",
            next=host.ERR.Step("apt", "install", "nftables", program="sudo"),
        )
    keep_localhost(a, host, its)
    return ["ownlocalhost"] if its.own else its.said


def localhost_note(host: Host, app: str) -> Path:
    """A file that is there when the last launch of APP that somebody asked for had a localhost of its own. Frostline starts apps by itself too
    (to record their files, for a new shared cache, for the LaunchServices store), and such a launch gives APP no more than that person did."""
    return Path(host.CFG.protected) / "own-localhost" / host.readahead_key(app)


def note_own_localhost(note: Path) -> None:
    for folder in (note.parent.parent, note.parent):
        folder.mkdir(mode=0o700, exist_ok=True)
    note.touch(mode=0o600)


def staged_variant(a: argparse.Namespace, host: Host, plain_args: list[str]) -> int:
    """the options that reach the runner as variant tokens, written into a.variant; answers the device clocks' scale"""
    # canon4.10 H12 (lab 2 H14): scene appearance, the Mac status-bar override and extra app arguments become variant tokens
    extra = (
        (["uis" + a.appearance] if getattr(a, "appearance", None) else [])
        + (["sb941"] if getattr(a, "status_bar_941", False) else [])
        + (["posture." + a.posture] if getattr(a, "posture", None) else [])
        + (["applogs"] if getattr(a, "app_logs", False) else [])
        + date_token(a, host)
        + localhost_word(a, host)
        + [
            f"set.{n}.{getattr(a, d)}"
            for n, d in host.DEVICE_SETTING_FLAGS
            if getattr(a, d, None)
        ]
        + ["arg." + x.encode().hex() for x in plain_args]
        + (["runtime." + a.runtime] if getattr(a, "runtime", None) else [])  # ios27 R1c
    )  # lab 2 C188: device settings (--reduce-motion on|off, ...)
    if extra:
        a.variant = "+".join(([a.variant] if a.variant else []) + extra)
    if getattr(a, "scale", None):  # lab 3 v126: frostline up --scale N
        a.variant = "+".join(x for x in (a.variant, f"screenscale.{a.scale:d}") if x)
    # canon4.37.6: without --scale no token is added, so launch.py's own default applies: 3x, and 1x by rule for apps that draw
    # their whole screen on the GPU. 4.37.5 forced 1x here because XCUITest found fewer elements hittable at 3x; #730 (hit test
    # answered by DisplayHost) and #739 (web-view helpers are not AX apps) fixed that (parity gate at 3x: hittable 57/57).
    # `--scale 1` is the opt-out.
    ts_n = int(
        getattr(a, "time_scale", 1) or 1
    )  # lab 3 v61 L3-0331: frostline up --time-scale N
    if ts_n != 1:
        a.variant, ts_n = plan.clock_variant(a.variant or "", ts_n)
        # C146: these are host wall-clock budgets. Slowing device clocks must
        # not turn --timeout 240 into a 960-second CLI wait. Callers may ask for
        # longer host budgets explicitly when testing a slow device clock.
    return ts_n


def _filed(a: argparse.Namespace) -> Path | None:
    """the folder of the launch's app, for what is read of it before the copy (None: it names none, or its build is gone)"""
    app = getattr(a, "app", None)
    return launch_tree(app) if app else None


def _names_the_app(path: str, host: Host) -> bool:
    """whether the app filed at PATH is still the one that this launch starts by its copy: options saved for another are not its own"""
    if not host.H.OWN_COPY:
        return True
    own = launch_tree(path)
    ids = [(host.H.app_info(p) or {}).get("bundle_id") for p in (path, own) if p]
    return len(ids) == 2 and ids[0] == ids[1]


def _refuse_no_app(a: argparse.Namespace, host: Host) -> None:
    """refuse a launch whose app is not there; one whose build is gone (None) is refused by its copy, which names what is"""
    filed = _filed(a)
    if filed is None or filed.is_dir():
        return
    why = host.unreadable_why(a.app)  # lab 3 v50: a permission problem is not "no app"
    if why:
        raise host.Fail("usage", why)
    raise host.Fail(
        "usage",
        f"no app at {a.app}",
        next=host.ERR.Step(
            "app",
            "list",
            hint="the added apps; app add takes the path of a built .app",
        ),
    )


def app_record(
    host: Host, filed: str, d: Path, digest: str, rc: dict[str, Any]
) -> dict[str, Any]:
    """What a session's record says of the app filed at FILED, from the launch's copy of it: another build may lie there by now"""
    shown = host.H.app_info(Path(d) / "expanded" / rc["app_name"]) or {}
    return {
        "display": shown.get("display"),
        "source": str(Path(filed).resolve()),
        "dir": str(d),
        "receipt_sha256": digest,
        "signature": content_signature(rc),
        "bundle_id": rc["bundle_id"],
        "executable": rc["executable"],
        "app_name": rc["app_name"],
        "version": rc.get("version"),
        "embedded_js_bundle": rc["embedded_js_bundle"],
    }


def kept_home(a: argparse.Namespace, host: Host, s: dict[str, Any]) -> Path | None:
    """where this launch's app keeps its data on this device, or None when it keeps none. Each iOS has a home of its own there: an older
    one cannot read what a later one wrote."""
    if (
        not s.get("app")
        or getattr(a, "xct", None)
        or host.DEVICE in (host.BG_DEVICE, host.LS_DEVICE)
        or getattr(a, "ephemeral", False)
        or os.environ.get("FROSTLINE_APP_DATA", "") == "off"
    ):
        return None
    return cast(
        "Path | None",
        host.app_data_store(s["app"]["bundle_id"], variant=s.get("variant")),
    )


def stage_launch(
    a: argparse.Namespace,
    host: Host,
    intent: LaunchIntent,
    reservation: Reservation,
    *,
    label_fd: int | None = None,
) -> StagedLaunch:
    overlay_expected = intent.overlay_expected
    device_type_info = intent.device_type_info
    ls_wait = reservation.ls_wait
    ns_prune = reservation.ns_prune
    trace_stop = reservation.trace_stop
    sid = a.name or host._unique_sid()
    if not re.fullmatch(r"[0-9A-Za-z.-]+", sid):
        raise host.Fail("usage", "name must match [0-9A-Za-z.-]+")
    run = host.RUNS / sid
    if (
        run.exists()
    ):  # lab 4 L4-0171: a run name is used once; its evidence is never overwritten
        raise host.Fail(
            "usage",
            f"run name {sid!r} was already used: run names are single-use and its run directory stays ({run}); "
            "pass a new --name, or omit it for agent-<UTC time>",
            run=str(run),
        )
    launch_secrets_file, secrets_kept = host._launch_secrets(
        a, sid
    )  # canon4.26 goal 2 (raises before anything starts)
    a._pending_launch_secrets = launch_secrets_file
    run.mkdir(parents=True)
    a._pending_run = run
    ts_life = int(getattr(a, "time_scale", 1) or 1)
    app_seconds = (
        host.EXEC_HOST_BOUND_S if getattr(a, "exec_host", False) else a.minutes * 60
    )
    lifetime = (
        None
        if getattr(a, "exec_host", False)
        else host.session_lifetime(a.minutes, ts_life)
    )
    plain_args = (
        []
        if launch_secrets_file
        and any(
            isinstance(x, host._SecretRef) for x in (getattr(a, "app_arg", None) or [])
        )
        else (getattr(a, "app_arg", None) or [])
    )  # with a --secret-arg every argument goes through the secrets file, in order
    ts_n = staged_variant(a, host, plain_args)
    s: dict[str, Any] = {
        "id": sid,
        "state": "booting",
        "run": str(run),
        "variant": a.variant or "",
        "profile": "lean" if "lean" in (a.variant or "").split("+") else "warm",
        "app_seconds": app_seconds,
        "t_up": host.T_START,
        "launch": getattr(a, "_launch", None),  # the agent claim's token (#2089)
        "started_by": getattr(
            a, "_started_by", None
        ),  # the agent, or the shell's folder (ports.Starter)
        "recipe_sha256": hashlib.sha256(host.RECIPE.read_bytes()).hexdigest(),
        "sigtrace": bool(a.sigtrace),
        "ui_timeout": float(getattr(a, "ui_timeout", None) or 300),
        "queue_s": max(min(getattr(a, "queue", 0) or 0, 1800), 0) or None,  # --queue
    }
    if os.environ.get(
        "FROSTLINE_FIRST_START_YIELDS"
    ):  # cmd_prewarm's word, for a new member's first setup
        s["yields"] = True
    if device_type_info:
        s["device_type"] = device_type_info
    s["framestats"] = (
        int(os.environ[ST.FRAMESTATS_ENV])
        if os.environ[ST.FRAMESTATS_ENV].isdigit()
        else ST.FRAMESTATS_WINDOW
    )
    if ts_n != 1:  # lab 3 v61 L3-0331
        s["time_scale"] = {
            "n": ts_n,
            "token": f"timescale.{ts_n:d}",
            "clocks": "device time = epoch + (host - epoch) / N",
        }
        filed = _filed(a)
        if filed and filed.is_dir():
            reads = host.direct_timer_reads(filed)
            s["time_scale"]["direct_timer_reads"] = reads
            if reads:
                print(
                    f"frostline: --time-scale: {Path(a.app).name} reads the hardware counter directly in "
                    f"{sum(reads.values()):d} place(s) ({', '.join(sorted(reads)[:3])}); that code sees real time, not app time",
                    file=sys.stderr,
                )
    if overlay_expected is not None:
        s["dev_overlay"] = {"requested": overlay_expected}
    s["ns_prune"] = ns_prune  # lab 4 L4-0095
    if secrets_kept:
        s["secrets"] = secrets_kept  # names only
    if getattr(a, "exec_host", False):  # canon4.25 goal 6
        s["exec_host"] = {"idle_s": a.exec_idle_s, "bound_s": host.EXEC_HOST_BOUND_S}
        with contextlib.suppress(OSError):
            (host.STATE / host.EXEC_ACTIVITY).unlink()
    if ls_wait:
        s["ls_prep_wait"] = ls_wait  # canon4.20 goal 4
    if host.DEVICE:
        s["device"] = host.DEVICE  # lab 4 L4-0097
    if trace_stop:
        s["readahead_trace_stop"] = (
            trace_stop  # lab 4 L4-0081: the supervisor creates it at first UI
        )
    if not getattr(a, "xct", None):
        _refuse_no_app(a, host)
    if getattr(
        a, "xct", None
    ):  # canon4.9 H11: frostline test (an XCTest host / test root input, its run config)
        x = a.xct
        s["app"] = {
            "source": x["xctestrun"],
            "dir": x["dir"],
            "receipt_sha256": x["receipt_sha256"],
            "bundle_id": x["bundle_id"],
            "executable": x["executable"],
            "app_name": x["app_name"],
            "version": None,
            "embedded_js_bundle": False,
        }
        if x.get(
            "under_test"
        ):  # a UI test: the app above is its runner, this one the app it tests
            s["app"]["under_test"] = x["under_test"]
        s["xct"] = x["config"]
        if (
            x["mode"] == "hosted"
        ):  # the host app takes the Metal rule (config is the run config's path)
            host.metal_refused(x["dir"], a.variant, "--app APP")
    elif getattr(a, "app", None):
        if (
            getattr(a, "dev", False) and not getattr(a, "standby", False)
        ):  # lab 4 L4-0140: the live slot, so the first relaunch --app keeps the path (no re-registration); a standby's profile app is only read (lab 3 v193)
            d, digest, rc, s["stage"] = host.stage_live(a.app)
        elif overlay_expected is not None:
            d, digest, rc = host.stage_app(a.app, staging=run / "overlay-app")
        else:
            d, digest, rc = host.stage_app(a.app)
        s["app"] = app_record(host, a.app, d, digest, rc)
        host.metal_refused(d, a.variant, getattr(a, "target", None) or a.app)
        try:  # lab 4 L4-0140 (§4c step 6): each `up` of a new build used to leave its staged copy and LaunchServices store forever
            if overlay_expected is None:
                s["pruned"] = host.prune_staged(rc["bundle_id"], also_keep=(str(d),))
        except Exception as e:
            s["pruned"] = {"error": repr(e)}
    if routes := getattr(a, "fixture_route", []):
        s["fixture_routes"] = host.url_routes(dict(s, fixture_routes=routes[:20]))[
            "fixture_routes"
        ]
    # canon4.25 goal 1 (root's rule: app data persists, as on the simulator): the app's home is seeded from its saved data on this
    # device and saved back when the launch ends (run.sh, before the prefix goes); --clear-state wipes it first (a fresh device;
    # the scoreboard and the gate pass it). Internal launches (cache, order records, LaunchServices prep), XCTest runs and
    # FROSTLINE_APP_DATA=off neither read nor write it (--ephemeral).
    store = kept_home(a, host, s)
    if getattr(a, "take_over_data", None) and (
        store is None or getattr(a, "clear_state", False)
    ):
        raise host.Fail(
            "usage",
            "--take-over-data requires the existing saved app data. Drop --ephemeral and --clear-state.",
        )
    source = getattr(a, "from_device", None)
    if source and (
        store is None
        or getattr(a, "clear_state", False)
        or getattr(a, "take_over_data", None)
    ):
        raise host.Fail(
            "usage",
            "--from copies saved app data into this device: drop --ephemeral, --clear-state and --take-over-data",
        )
    if store is not None:
        # canon4.36 (lab 2 t104): one live session per saved home (a solo `up` and --device auto share device 'default');
        # two would each restore the same data and the later save would silently replace the other's
        took = host.app_data_holder(
            store,
            s.get("id"),
            s["app"]["bundle_id"],
            getattr(a, "take_over_data", None),
        )
        s["app_data"] = {
            "store": str(store),
            "device": host.app_data_device(),
            "clear_state": bool(getattr(a, "clear_state", False)),
        }
        if took and took.get("ended"):
            s["app_data"]["took_over"] = took
            if took.get("session"):
                s["app_data"]["note"] = (
                    "ended session {} on {} and restored its saved app data".format(
                        took["session"], took["device"]
                    )
                )
            else:
                s["app_data"]["note"] = (
                    "ended flb's idle build helper (device {}, idle {:.0f} s) that held this app's saved data".format(
                        took["device"], took.get("idle_s") or 0
                    )
                )
        if getattr(a, "clear_state", False):
            s["app_data"].update(
                host.app_data_clear(
                    store,
                    keychain=host._clear_keychain(a),
                    force=bool(getattr(a, "force", False)),
                )
            )
        else:
            import appdata

            if appdata.begins_a_test(a):
                appdata.forget_scene(store, str(s["app"]["bundle_id"]))
        if source:
            s["app_data"]["forked_from"] = host.app_data_fork(
                source, store, s["app"]["bundle_id"]
            )
        s["app_data"]["restore"] = (
            "saved data"
            if (store / "home").is_dir() or (store / "home.old").is_dir()
            else "none saved"
        )
    elif getattr(a, "clear_state", False):
        s["app_data"] = {
            "store": None,
            "clear_state": True,
            "why": "this launch keeps no app data (ephemeral)",
        }
    # --clear-state is a fresh device for this app, so it also forgets the WebGL it taught (DESIGN-webgl-06)
    if (
        getattr(a, "clear_state", False)
        and s.get("app")
        and not getattr(a, "xct", None)
        and host.DEVICE not in (host.BG_DEVICE, host.LS_DEVICE)
        and os.environ.get("FROSTLINE_LEARNED_CLEAR", "1") != "0"
        and host._webgl_forget_learned(s["app"].get("bundle_id") or "")
    ):
        s["webgl_learned_cleared"] = True
    want = cpu_want(a, host)
    slots = getattr(a, "slots", None) or int(
        os.environ.get("FROSTLINE_DEVICE_SLOTS", "0") or 0
    )
    kit_verified(a, host, intent.deadline)
    publish_session(a, host, s, want, slots, label_fd)
    return StagedLaunch(s, sid, run, launch_secrets_file, app_seconds, lifetime)


def cpu_want(a: argparse.Namespace, host: Host) -> str | None:
    return getattr(a, "cpus", None) or ("share" if host.DEVICE else None)


def cpu_env(env: dict[str, str], s: dict[str, Any], text: Callable[..., str]) -> None:
    """lab 4 L4-0100: the runner's --cpu-list (a held list) and --cpu-budget (a share device's pool, with or without a list)"""
    env.pop("FROSTLINE_CPU_LIST", None)
    env.pop("FROSTLINE_CPU_BUDGET", None)
    if s.get("cpus"):
        env["FROSTLINE_CPU_LIST"] = text(s["cpus"])
    if (s.get("cpu_budget") or {}).get("mode") == "share":
        env["FROSTLINE_CPU_BUDGET"] = str(s["cpu_budget"]["pool_cpus"])


def publish_session(
    a: argparse.Namespace,
    host: Host,
    s: dict[str, Any],
    want: str | None,
    slots: int,
    label_fd: int | None,
) -> None:
    """Count and publish in one step under devices/CPUS.lock (LABEL_FD, when given,
    already holds it): the box's capacity and a member's device cap are re-counted,
    and the session the next count must see is written before the lock is dropped."""
    cpu_fd = None
    if want and label_fd is None:
        (host.AGENT_ROOT / "devices").mkdir(parents=True, exist_ok=True)
        cpu_fd = os.open(
            host.AGENT_ROOT / "devices" / "CPUS.lock", os.O_RDWR | os.O_CREAT, 0o644
        )
    try:
        if cpu_fd is not None:
            fcntl.flock(cpu_fd, fcntl.LOCK_EX)
        if want:
            host.capacity_check(
                evict=False,
                app=s.get("app"),
                uncached=bool(getattr(a, "runtime", None)),  # no shared cache
            )
            cpus, s["cpu_budget"] = host.allocate_cpus(want, slots)
            if cpus is not None:
                s["cpus"] = cpus
        if getattr(
            a, "standby", False
        ):  # lab 3 v193: the supervisor waits for the claim; `up` returns at standby
            s["standby"] = {
                "profile_app": (s.get("app") or {}).get("source"),
                "profile_bundle_id": (s.get("app") or {}).get("bundle_id"),
                "idle_s": a.standby_idle_s,  # lab 3 v194 (F5)
                "profile_decisions": host._standby_profile_decisions(
                    s["app"]
                ),  # lab 3 v196
                # lab 3 v197: what a claim must match (_warm_mismatch)
                "settings": host._warm_env_settings(),
                "given": getattr(a, "_standby_given", None) or [],
                "secrets_dir": standby_secrets(host, s["id"]),
            }  # lab 3 v198 (REVIEW-1266 P2-5)
            if getattr(a, "_pool", None):
                s["standby"]["pool"] = (
                    a._pool
                )  # booted by the pool manager (the host's, not a member's, until claimed)
        elif getattr(a, "_warm", None):
            s["warm"] = (
                a._warm
            )  # lab 3 v197: why this up launched plain (and what discarding a standby cost)
        if getattr(a, "label", None) is not None:
            s["label"] = a.label
        host.write_session(s)
    finally:
        if cpu_fd is not None:
            os.close(cpu_fd)


def standby_secrets(host: Host, sid: str) -> list[int] | None:
    """the empty folder that a waiting phone's tree is shown from its start: the `up` that takes the phone puts its secrets there, once
    the phone is its own (_claim_secrets). Which folder it is, for the record; None: this phone can take none"""
    try:
        (host.SECRETS_DIR / sid).mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        return None
    return cast("list[int] | None", host._standby_secrets_id(sid))


def standby_store(a: argparse.Namespace, host: Host, s: dict[str, Any]) -> str | None:
    """What the app of a warm phone saved on this device: the phone starts with it, since the next `up` is most often of that app. The phone does
    not hold it (no session names it): a claim that finds it changed, or is of another app, puts its own in its place."""
    if (
        not getattr(a, "standby", False)
        or os.environ.get("FROSTLINE_APP_DATA") == "off"
    ):
        return None
    store = host.app_data_store(
        (s.get("app") or {}).get("bundle_id"), variant=s.get("variant")
    )
    if store is None or not any((store / x).is_dir() for x in ("home", "home.old")):
        return None  # it saved nothing yet
    return str(store)


def start_supervisor(
    a: argparse.Namespace,
    host: Host,
    intent: LaunchIntent,
    reservation: Reservation,
    staged: StagedLaunch,
) -> tuple[subprocess.Popen[bytes], str | None]:
    s, sid, run = staged.session, staged.sid, staged.run
    overlay_source, overlay_expected = intent.overlay_source, intent.overlay_expected
    lock_fd, host_fd = reservation.lock_fd, reservation.host_fd
    bg_stopped = reservation.bg_stopped
    log = open(run / "supervisor.log", "ab")
    env = dict(os.environ, FROSTLINE_LOCK_FD=str(lock_fd), OS_ACTIVITY_MODE="disable")
    env.pop("FROSTLINE_WEBGL_SAVED", None)
    env.pop("FROSTLINE_APP_DATA_STORE", None)
    env.pop("FROSTLINE_LAUNCH_SECRETS", None)
    env.pop("FROSTLINE_STANDBY_SECRETS", None)
    # REVIEW-1561 P1: named only now, just before the supervisor starts
    launch_secrets_file, fakes = host._publish_launch_secrets(
        staged.launch_secrets_file, sid
    )
    if launch_secrets_file:  # canon4.26 goal 2: the runner reads it once and deletes it
        a._pending_launch_secrets = launch_secrets_file
        env["FROSTLINE_LAUNCH_SECRETS"] = str(launch_secrets_file)
    if fakes:
        s["net_fakes"] = fakes
    if (s.get("standby") or {}).get("secrets_dir"):
        env["FROSTLINE_STANDBY_SECRETS"] = str(host.SECRETS_DIR / sid)
    env.pop("FROSTLINE_GEO_CACHE_DIR", None)
    env.pop("FROSTLINE_DEVICE_DATA", None)
    store = (s.get("app_data") or {}).get("store")
    if overlay_expected is None and host.DEVICE not in (host.BG_DEVICE, host.LS_DEVICE):
        # the device's own folder (launch.py: its Indium shader cache, the stores a standby claim may name)
        env["FROSTLINE_DEVICE_DATA"] = str(
            host.APP_DATA / host.app_data_key(variant=s.get("variant"))
        )
        if store:  # lab 2 t147: geod's and trustd's caches are the app's own, kept in its store (a launch without one keeps none)
            import appdata

            env["FROSTLINE_GEO_CACHE_DIR"] = str(appdata.geo_cache(store))
    if store:  # canon4.25 goal 1: run.sh saves to it, launch.py hands it to the runner
        env["FROSTLINE_APP_DATA_STORE"] = store
    env.pop("FROSTLINE_STANDBY_STORE", None)
    if "FROSTLINE_DEVICE_DATA" in env and (own := standby_store(a, host, s)):
        env["FROSTLINE_STANDBY_STORE"] = own
    said = {"webgl", "nowebgl"} & set((getattr(a, "variant", None) or "").split("+"))
    if (  # webgl lane: the app's saved setting applies unless the caller's own variant names one (the core saves that)
        (not said or "variant" in intent.replayed)
        and host.DEVICE not in (host.BG_DEVICE, host.LS_DEVICE)
        and not getattr(a, "standby", False)  # a standby is refused to such an app
        and (saved := host._webgl_saved((s.get("app") or {}).get("bundle_id")))
    ):
        env["FROSTLINE_WEBGL_SAVED"] = saved
    env["FROSTLINE_ADMIT_QUEUE"] = str(s.get("queue_s") or "")  # runner/launch.py
    env["FROSTLINE_RUNTIME_ASKED"] = getattr(a, "runtime", None) or ""  # launch.py
    if host.DEVICE:
        env["FROSTLINE_DEVICE"] = (
            host.DEVICE
        )  # lab 4 L4-0097: the supervisor, run.sh and its children act for this device
    elif (
        # canon4.15: a start of the kit's own is live: share UDP/5353 with its mdnsd (run.sh). And the kit's own first start,
        # which checks an install or an update: a person's program that has Bonjour's port is no fault of the kit
        host._bg_processes() or host.OWN_FIRST_START.fullmatch(sid)
    ):
        env["FROSTLINE_SHARE_5353"] = "1"
    else:
        env.pop("FROSTLINE_SHARE_5353", None)
    cpu_env(env, s, host.cpu_text)
    # lab 4 L4-0100: with a pinned budget the supervisor and everything it starts outside the app unit inherit the device's CPUs
    pin = (lambda: os.sched_setaffinity(0, s["cpus"])) if s.get("cpus") else None
    preempt = host.ADMIT_SEEN.get("preempt")  # onboarding-3: pause or stop the build
    if preempt == "stop":
        host._bg_preempt_stop({sid: host.DEVICE or ""})
    if (
        overlay_expected is None
        and host.DEVICE != host.BG_DEVICE
        and (preempt == "pause" or not a.no_wait)
    ):  # canon4.15: the background cache build pauses while this launch boots (held below)
        host._bg_release_if_due()
        s["bg_frozen"] = host._bg_freeze(sid if preempt == "pause" else None)
        if s["bg_frozen"]:
            # The paused job may be taking an older cache over and hold its key. It goes on only when this launch is up, so the
            # launch would wait for nothing until its limit (180 s): it starts without the cache at once. The caller's value wins.
            env.setdefault("FROSTLINE_DYLD_CARRY_WAIT_S", "0")
        if bg_stopped:
            s["bg_stopped"] = bg_stopped
    if (
        overlay_expected is None
        and host.DEVICE not in (host.BG_DEVICE, host.LS_DEVICE)
        and not s.get("bg_frozen")
    ):
        with contextlib.suppress(
            Exception
        ):  # canon4.37.9 (setup 4c): not paused (--no-wait, FROSTLINE_BG_FREEZE=off): the quarter
            host._bg_retune(booting=True)
    xct = s.get("xct")
    cache_warning = host._cache_launch_warning(
        s.get("variant"),
        xct=bool(xct),
        ui_test=bool(getattr(a, "ui_test", False)),
        generic_app=bool(s.get("app") or xct),
    )
    supervisor_argv = [
        "python3",
        "-B",
        str(Path(host.entry_file).resolve()),
        "_supervise",
        sid,
    ]
    if overlay_source is not None:
        import frostline_overlay as overlay

        assert overlay_expected is not None
        env.update(overlay.worker_environment(overlay_expected))
        supervisor_argv.append(str(overlay_source))
    channel = (
        GUARD.new_channel()
    )  # the core's control channel to this supervisor (frostline_guard)
    try:
        proc = subprocess.Popen(
            supervisor_argv,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            pass_fds=(lock_fd,)
            + ((host_fd,) if host_fd is not None else ())
            + GUARD.supervisor_spawn(channel, env),
            env=env,
            preexec_fn=pin,
        )
    except BaseException:
        GUARD.return_channel(channel, 0, None)
        raise
    os.close(
        lock_fd
    )  # the supervisor's copy of the open file description keeps LAUNCH.lock
    if host_fd is not None:
        os.close(host_fd)  # L4-0097: and its shared hold on the solo LAUNCH.lock
    a._locks.clear()
    s["supervisor_pid"] = proc.pid
    s["supervisor_ino"] = SS.pidfs_inode(
        proc.pid
    )  # an unreaped child keeps its pid: no other task can hold it yet
    try:
        GUARD.return_channel(channel, proc.pid, s["supervisor_ino"])
    except OSError:
        # The core this step runs for has stopped (a warm pool's refill outlives it): no record names this supervisor and no core
        # reaches it, yet it would hold LAUNCH.lock, and the device's next up would be refused as busy or wait on its phone.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(
                proc.pid, signal.SIGKILL
            )  # its own session (above); unreaped, so the id is still its own
        proc.wait()
        raise
    a._pending_launch_secrets = None  # the supervisor owns the file from here
    a._trace_stop_unrecorded = None  # the supervisor runs: the session (readahead_trace_stop) and its own end own the abort (the core's stop: hostfacts traceAbort)
    s["supervisor_t"] = time.time()
    host.write_session(
        s,
        fields=(
            "supervisor_pid",
            "supervisor_ino",
            "bg_frozen",
            "supervisor_t",
            "bg_stopped",
            "net_fakes",
        ),
    )
    return proc, cache_warning


def _on(host: Host) -> str:
    """The device a kept session stays on, for a sentence: an agent has more than one, and the one it must end has to have a name."""
    return f" on device {host.DEVICE}" if host.DEVICE else ""


def _down_line(host: Host) -> str:
    """The command that ends this device and no other: without the name it would end the phone that was started without one."""
    return (
        f"frostline --device {shlex.quote(host.DEVICE)} down"
        if host.DEVICE
        else "frostline down"
    )


def finish_launch(
    a: argparse.Namespace,
    host: Host,
    c: dict[str, Any],
    *,
    running: bool,
    transient: dict[str, int],
) -> Result:
    """The answer of a launch the Go verb waited for: `c` is `carry`'s object, `running` whether the supervisor still ran when
    the wait ended, `transient` the reads that wait ignored. The record is read once more; a launch that is not ready raises."""
    # Nothing in `c` names a file or a process: the run is the session's own folder, the app and variant are the record's, and a
    # recipe is read only from an app of the registry. What `c` carries shapes the answer's numbers and words.
    plan.apply_defaults(a)  # the finish step parses the launch's words again
    sid = c["session"]
    if not isinstance(sid, str) or not re.fullmatch(r"[0-9A-Za-z.-]+", sid):
        raise host.Fail("usage", "no such launch")
    run = host.RUNS / sid
    app_seconds, lifetime, free_gb = c["app_seconds"], c["lifetime"], c["free_gb"]
    budget, cache_warning = c["budget"], c["cache_warning"]
    recipe_app, given, replayed = c["recipe_app"], c["given"], c["replayed"]
    if recipe_app and not host.H.is_registry_path(host.CFG, recipe_app):
        recipe_app = None
    a._warm, a._moved = c.get("warm"), c.get("moved")
    try:
        s = host.read_session() or {}
        if (
            s.get("id") == sid
        ):  # as the launch configured them (the cache and order checks read them)
            a.app, a.variant = (
                cast(dict[str, Any], s.get("app") or {}).get("source"),
                s.get("variant"),
            )
    finally:
        if c.get(
            "bg_frozen"
        ):  # canon4.15; canon4.16: held BG_HOLD_S after the launch (resumed by _bg_release_if_due)
            host._bg_hold()
    if s.get("id") not in (
        None,
        sid,
    ):  # L4-0250: never report another session's record as this launch
        s = dict[str, Any](
            state="failed",
            reason="the session record now belongs to session {}".format(s.get("id")),
        )
    if getattr(
        a, "standby", False
    ):  # lab 3 v193 (Wave 2C): the device is up and waits for its app
        if s.get("state") == "standby":
            return {
                "ok": True,
                "session": sid,
                "state": "standby",
                "run": str(run),
                "device": host.DEVICE,
                "standby_s": round(time.time() - c["t_start"], 1),
                "standby": s.get("standby"),
                "disk_free_gb": round(free_gb, 1),
                "next": host.ERR.Step(
                    "app",
                    "list",
                    hint="up with one of these names on this device takes over the standby",
                ),
            }
        raise host.Fail(
            "launch-failed",
            "the standby did not get ready ({}): {}".format(
                s.get("state"), s.get("reason") or "see frostline status"
            ),
            session=sid,
            state=s.get("state"),
            run=str(run),
            **(
                {"stopped_by": host.stop_by_brief(s["stop_by"])}
                if s.get("stop_by")
                else {}
            ),
        )  # REVIEW-1286 F9
    out: dict[str, Any] = {
        "ok": s.get("state") == "ready",
        "session": sid,
        "state": s.get("state"),
        "run": str(run),
        "up_s": round(time.time() - c["t_start"], 1),
        "boot": s.get("boot"),
        "context": s.get("context"),
        "phases": host.up_phase_times(s, run),
        "app_seconds": app_seconds,
        "lifetime": lifetime,
        "disk_free_gb": round(free_gb, 1),
        "app": s.get("app"),
        "ui": s.get("ui", True),
        "ns_prune": s.get("ns_prune"),
        "device": host.DEVICE,
        "label": LBL.shown(s),
        "device_type": host.session_device_type(s),
        "moved": getattr(a, "_moved", None),
        "cpu_budget": s.get("cpu_budget"),
        "ready_by": s.get("ready_by"),
        "ready_reason": s.get(
            "ready_reason"
        ),  # canon4.21 goal 2: how readiness was decided
        "app_data": s.get("app_data"),
        "exec_host": s.get("exec_host"),
    }  # canon4.25 goals 1 and 6
    if s.get("ready_wait_ms") is not None:
        out["ready_wait_ms"] = s["ready_wait_ms"]
        if out["ready_reason"] is None:
            del out["ready_reason"]
    if s.get("dev_overlay"):
        out["dev_overlay"] = s["dev_overlay"]
    if getattr(a, "_warm", None):
        out["warm"] = a._warm  # lab 3 v197: plain, and why
    if cache_warning:
        out["warnings"] = [cache_warning]
    out["app_cpus"] = host.app_cpus_stated(s, run)  # lab 3 v131
    # lab 4 L4-0129: say when a launch ran on the disk path. run.sh puts the prefix on a private tmpfs and the runner bind-mounts
    # the read-only resource view, both through the kit's mount helper; when it refuses (e.g. /etc/frostline/state is not the
    # file install.sh writes: MEASURED lab 4 turn 32, a symlink there), the whole prefix and a rebuilt ~28,000-entry view go to
    # disk silently (turn 32 measured that path as "the launch's own" ~350 discards/s).
    try:
        storage = json.loads((run / "run/prefix-storage.json").read_text())
        out["storage"] = {"prefix_tmpfs": bool(storage.get("prefix_tmpfs"))}
        if host.INSTALLED and not storage.get("prefix_tmpfs"):
            storage_warning = (
                "this launch ran on the disk path: the launch prefix is not on its private tmpfs, so the resource view "
                "was rebuilt on disk too. The kit mount helper refused (sudo -n %s/tools/frostline_mount.py; "
                "/etc/frostline/state must be a file naming the state root, as install.sh writes it), or "
                "FROSTLINE_PREFIX_TMPFS=off."
            )
            out["warning"] = storage_warning % host.CANON
    except (OSError, ValueError):
        pass
    # canon4.22 goal 1: the Metal rule's decision (launch.py: on; an app it cannot draw was refused before boot)
    launch_said = ""
    try:
        # the run folder is the device's to write: bounded, no link, no FIFO that hangs `up` (no record: no Metal/WebGL line)
        if (lo := FRU.own_text(run / "run/launch.stdout")) is None:
            raise OSError("no launch record")
        launch_said = lo
        m = re.search(
            r"canon4\.22 launch: indiummetal on for this (?:Flutter|Metal) app \(([^;]*);",
            lo,
        )
        if m:  # canon4.24: 'flutter-auto' (Flutter.framework) or 'metal-auto' (the app imports MTLCreateSystemDefaultDevice)
            out["metal"] = {
                "on": True,
                "by": "flutter-auto"
                if m.group(1) == "Flutter.framework"
                else "metal-auto",
                "why": m.group(1)[:200],
            }
        elif re.search(r"(?:^|[+ ])indiummetal(?:$|[+ ])", s.get("variant") or ""):
            out["metal"] = {"on": True, "by": "variant"}
        if gl := re.search(r"^webgl launch: on, (learned|set)$", lo, re.M):
            out["webgl"] = {"on": True, "by": gl[1]}
    except OSError:
        pass
    if s.get("state") == "ready" and s.get("ui") is False:
        if s.get(
            "loader_next"
        ):  # tooling r8: the loader said why; say what to do about it
            out.update(host.ERR.loader_says(s))
        elif s.get("touch_refused"):  # it shows its picture and hears nothing
            out.update(host.ERR.no_touch(s))
        elif ended := s.get("app_exit"):  # how it ended is known
            out.update(
                why="app-exited",
                app_exit=ended,
                next=FRU.app_ended(ended["pid"], ended)["next"],
            )
            # nothing drawn, and no word of its own about it: the one thing an app can need that this phone runs without
            if (
                not s.get("first_ui")
                and not (
                    ended.get("abort_reason")
                    or ended.get("killed_by")
                    or ended.get("ended_by_ios")
                    or ended.get("go_refused")
                )
                and "launch: services=False " in launch_said
            ):
                out[
                    "next"
                ].hint += "; if this happens only here, start it on a new device with --variant services"
        if s.get("last_picture"):
            out["last_picture"] = s["last_picture"]
        out.update(host.ERR.own_check_ended(s))
        # DJ trace audit (row 5): ok:false came with state:"ready". The result says what happened; the session file keeps
        # its state (session_state) because the kept session still answers logs, screenshot and doctor.
        out.update(
            session_state=out.get("state") or s.get("state"),
            state=host.ERR.launch_failed_state(s),
        )
        # a step that refused the launch before iOS started: what it means, what to run
        ar = s.get("runner_error") and host.own_app_run(s)
        res = ar and FRU.read_guest_json(f"{ar}/result.json")
        msg, extra = host.ERR.launch_ended_early(res)
        if extra["step"] in host.ERR.PREP_STEP_WORDS:
            msg += f"; the session is kept{_on(host)}: end it with {_down_line(host)}"
            raise host.Fail("launch-failed", msg, **dict(out, **extra))
        if s.get(
            "runner_error"
        ):  # a helper of the launch failed: its own log, by name, through the product
            out.setdefault(
                "next",
                host.ERR.Step(
                    "autopsy",
                    hint="it says why, logs --service has the launch helpers' own logs; then down ends the session",
                    ways=[
                        host.ERR.Step("logs", "--service", "list"),
                        host.ERR.Step("down"),
                    ],
                ),
            )
        # the runner waits 60 s for a relaunch once a running app has ended, then ends the device itself
        kept = (
            "the device stays up for a minute more, for frostline relaunch"
            if s.get("app_exit")
            else f"the session is kept{_on(host)} (screenshot, logs, snapshot, doctor); end it with {_down_line(host)}"
        )
        raise host.Fail(
            "launch-failed", f"{s.get('reason_ui', 'no first UI')}; {kept}", **out
        )
    if s.get("state") == "ready":
        if recipe_app and (
            recipe := host.H.launch_recipe_result(host.CFG, recipe_app, given, replayed)
        ):
            out.update(recipe=recipe)
        out["mcp"] = host.H.mcp_line(host.CFG)
        if (
            host.DEVICE != host.BG_DEVICE
        ):  # canon4.15: no shared cache for this view yet: build it in the background (bounded retries)
            try:
                bg = host._cache_lazy(s, a)
                if bg:
                    out["shared_cache"] = bg
            except Exception:  # noqa: BLE001 - never fails a launch
                pass
            try:  # lab 4 L4-0133: a stale order record is queued for the background pass (started by the next down)
                oc = host._order_check_spawn(
                    s, a
                )  # lab 4 L4-0134: detached, after first UI
                if oc:
                    out["order_record"] = oc
            except Exception as error:  # noqa: BLE001 - advisory, never fails a launch
                out["order_record"] = {"error": repr(error)[:200]}
        if host.HUMAN:  # devx: a person gets the first screen as a file at once (agents call screenshot themselves)
            try:
                raw = host.frame_bytes(s)
                if raw:
                    shots = host.R / "shots"
                    shots.mkdir(parents=True, exist_ok=True)
                    p = shots / (
                        "{}-{}.png".format(
                            re.sub(
                                r"[^0-9A-Za-z.-]+",
                                "-",
                                Path(
                                    (s.get("app") or {}).get("app_name") or "app"
                                ).stem,
                            ),
                            time.strftime("%H%M%S"),
                        )
                    )
                    sw, sh = host.screen_size(s, raw=raw)
                    p.write_bytes(host.png_bytes(raw, w=sw, h=sh))
                    out["screenshot"] = str(p)
            except Exception:  # noqa: BLE001 - a screenshot is a convenience here
                pass
        return out
    if any(transient.values()):
        out["transient_reads"] = transient  # L4-0250: what the wait ignored
    if s.get("state") in ("failed", "ended", "launch-pending") or (
        not running and s.get("state") != "ready"
    ):
        if s.get(
            "stop_by"
        ):  # down-by-session: a launch ended by a stop says who asked for it
            out["stopped_by"] = host.stop_by_brief(s["stop_by"])
        # lab 7 12-07: a team box's cap refused the unit's spawn: `up`'s own slot answer
        if s.get("failure_class") in ("busy", "full"):
            out.update(reason=s.get("failure_reason"), next=host.ERR.failure_step(s))
            raise host.Fail(s["failure_class"], s.get("reason") or "no slot", **out)
        if s.get("failure_kind"):
            out.update(
                why=s["failure_kind"],
                next=host.ERR.failure_step(s) or host.ERR.Step("autopsy"),
            )
        raise host.Fail(
            "launch-failed", host.launch_failed_reason(s, None, run), **out
        )  # L4-0250: a dead supervisor is a failure
    if "cleanup-done" in host.phases(run / "run"):  # dogfood 12-14: say why it ended
        res = (ar := host.own_app_run(s)) and FRU.read_guest_json(f"{ar}/result.json")
        msg, extra = host.ERR.launch_ended_early(res, s.get("reason"))
        raise host.Fail("launch-failed", msg, **dict(out, **extra))
    try:  # tooling lane: the stage reached, the cache state, and whether to wait or stop
        msg, extra = host.ERR.home_not_ready(
            budget,
            host.phases(run / "run"),
            host._shared_cache_state(s),
            s.get("state"),
        )
    except Exception:  # noqa: BLE001 - the plain message is still right
        msg, extra = (
            f"home not ready within {budget:.0f} s (session keeps booting; see status)",
            {},
        )
    raise host.Fail("timeout", msg, **dict(out, **extra))
