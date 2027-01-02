"""CLI declarations and effects for lifecycle."""

import argparse
import contextlib
import fcntl
import functools
import io
import json
import os
import re
import shutil
import signal
import sys
import threading
import time
from collections.abc import Callable, Generator
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, Never, TextIO, cast

import frostline_errors as ERR
import frostline_runs as FRU
import frostline_sessions as SS
from frostline_appstage import content_signature

from . import app_only, up_effects
from .host import Host
from .launch_specs import RelaunchArgs
from .schema import Result

if TYPE_CHECKING:
    from .specs import TestArgs


def _ls_prep(host: Host, path: str) -> Result:
    """lab 2 C58, canon4.19 goal 4: the LaunchServices store and this app's registration, in the background, on the background-build
    device (bgcache), queued behind the cache build: it never holds LAUNCH.lock. On by default for an app that needs the services
    (FROSTLINE_LS_PREP=off); for a later `up --variant services`, run `frostline _ls-prep APP` first. The path is the app the
    core's own step just filed (nobody types `_warm-app`), so it needs no read check of a member's."""
    if not (host.INSTALLED and os.environ.get("FROSTLINE_LS_PREP", "on") != "off"):
        return {}
    need = host._app_needs_services(path)
    if not need:
        return {}
    kept = host._ls_kept(path)
    return {
        "ls_prep": {"kept": kept} if kept else dict(host._bg_ls_queue(path), why=need)
    }


def warm_app(a: argparse.Namespace, host: Host) -> Result:
    """`_warm-app`: what `add` leaves to the launch machinery once the Go core has filed an app (service/verbs/lifecycle/add.go).
    One warm-up launch does the app's one-time work (skipped with --no-warm, or while the solo session runs), on a device of
    its own (#3334: never the whole box), then the LaunchServices prep. Prints {"warm": ..., "ls_prep": ...}: the keys the add reply takes over."""
    out: Result = {}
    s = host.read_session()
    if getattr(a, "own_localhost", False) or (
        # `relaunch --app DIR` files the app that goes on in the device
        s
        and host.supervisor_alive(s)
        and "ownlocalhost" in (s.get("variant") or "").split("+")
    ):
        up_effects.note_own_localhost(up_effects.localhost_note(host, a.app))
    host._order_launches(a.app)  # w2-prewarm-order: an add counts as a launch
    if not a.no_warm:
        out["warm"] = _warm_launch(a, host)
    out.update(_ls_prep(host, a.app))
    return out


def _as_typed(argv: list[str]) -> list[str]:
    """the words of an `up` as somebody types them: the app first. The core writes it last, behind `--`, where one more option at the end of
    a command that an answer prints would be read as a second app (MEASURED 2026-12-24: `... -- settings --json`)"""
    if argv[-2:-1] == ["--"] and not argv[-1].startswith("-"):
        return [argv[-1], *argv[:-2]]
    return argv


def _launch_args(
    host: Host, verb: str, a: argparse.Namespace, *, registry: bool = True
) -> argparse.Namespace:
    """the `up` or `relaunch` the Go verb asked for, parsed by the same grammar and bound to its app as the core bound it: an app
    folder the member uploaded is the registry app the verb installed (`--app-path`), else the name or registry path is the
    registry's to resolve"""
    # this verb's own words only, as the command line's are read: the whole grammar is built when they are refused
    ua = host._parse_dispatch([verb, *json.loads(a.argv)])
    ua._typed_argv = _as_typed(json.loads(a.argv))
    host.TYPED_UP[:] = [verb, *ua._typed_argv]
    ua._member_app_snapshot = None
    if (
        not registry
    ):  # the runtime's own launches name the app they mean (a path of their own)
        return ua
    ua._core_registry_app, ua._launch = verb, getattr(a, "launch", None)  # #2089
    if a.app_path:
        if not host.H.is_registry_path(host.CFG, a.app_path):
            raise host.Fail(
                "usage",
                "the app is not one of the registry's",
                next=host.ERR.Step("app", "list"),
            )
        ua.app = ua._member_app_snapshot = a.app_path
        if verb == "up":
            ua.target = None
        if host.H.OWN_COPY:  # an app of the registry again: as `up NAME`, so the launch options saved for the name count
            ua.target, ua.app = a.app_path, None
    elif verb == "up" and ua.app:
        ua.target, ua.app = ua.app, None
    return ua


def up_step(a: argparse.Namespace, host: Host) -> Result:
    """the host phases of `up`, as `serve` asks for them: check (the device gate), launch (configure, reserve, stage, start the
    supervisor), finish (the answer of a launch the Go verb waited for) and run (the runtime's own launches, waiting)."""
    # the shared-cache build, prewarm, the LaunchServices prep and add's warm-up name their own app path
    if a.phase == "run":
        ua = _launch_args(host, "up", a, registry=False)
        ua._by_frostline = True
        return up_effects.execute(ua, host)
    ua = _launch_args(host, "up", a)
    ua._stands_in = getattr(a, "stands_in", False)
    ua._started_by = getattr(a, "started_by", None)
    if a.phase == "check":
        return {}
    if a.phase == "finish":
        return up_effects.finish_launch(
            ua,
            host,
            json.loads(a.carry),
            running=a.running,
            transient=json.loads(a.transient),
        )
    started = up_effects.begin(ua, host)
    if not isinstance(started, up_effects.Launched):
        return {"reply": started}
    if ua.no_wait:
        return {"reply": up_effects.no_wait_reply(ua, host, started)}
    return {"launched": up_effects.carry(ua, host, started)}


def relaunch_step(a: argparse.Namespace, host: Host) -> Result:
    """`relaunch` as `serve` asks for it: the runner's request and the wait for the new generation, as the caller"""
    return relaunch(_launch_args(host, "relaunch", a), host)


# The runtime protocol (ports.Runtime, adapters/pyruntime): `frostline _runtime up|relaunch` answers one request on stdin,
# {"v": 1, "method": "boot.launch", "spec": {...}}: a launch's `words` (its `up`), `app_path` and which build was filed there for it
# (`app_build`), `secrets`. A stop starts no runtime
# step: the core does it, and starts `frostline _cache-kick --after-down` after a clean one's answer (ports.RuntimeJobs).
PROTOCOL = 1
_UP_STEP = ("_runtime", "up")
_BOOT = {
    "boot.admit": "check",
    "boot.launch": "launch",
    "boot.settle": "finish",
    "boot.run": "run",
    "boot.relaunch": None,
}


def device_setting(method: str, spec: dict[str, Any], host: Host) -> Result:
    """`_runtime device` (ports.DeviceSettings): the core's `device appearance` and `device rotate`, after its custody check."""
    named = {"device.appearance": "style", "device.rotate": "orientation"}.get(method)
    allowed = {named, "wait"} if named == "style" else {named}
    if not named or set(spec) - allowed or not isinstance(spec.get(named), str):
        raise host.Fail("usage", f"no device request {method!r} with those fields")
    if method == "device.appearance":
        a = argparse.Namespace(style=spec["style"], wait=spec.get("wait", 3.0))
        return host.cmd_appearance(a)
    from . import input as device_input

    return device_input.rotate(argparse.Namespace(orientation=spec[named]), host)


def serve(a: argparse.Namespace, host: Host, stdin: TextIO) -> Result:
    """`_runtime up|relaunch|state|device`: the one request on `stdin`; core-only, but `boot.run` is also the runtime's own launch."""
    refusal = host.Fail("usage", "unknown command _runtime", next=host.ERR.Step("help"))
    if not (host.CORE_STEP or host.GATED):  # before anything is read
        raise refusal
    try:
        request = json.loads(stdin.read(4 << 20))
        method, spec = request["method"], dict(request["spec"])
        assert set(request) == {"v", "method", "spec"} and request["v"] == PROTOCOL  # noqa: S101
    except (ValueError, KeyError, TypeError, AssertionError):
        raise host.Fail(
            "usage", f"the runtime serves version {PROTOCOL} of its protocol"
        ) from None
    if not (host.CORE_STEP or method == "boot.run"):
        raise refusal
    if (
        a.serves == "state"
    ):  # the runtime's read-only records of a device (ports.Reader)
        from . import host_reads

        return host_reads.state(method, spec, host)
    if a.serves == "device":  # the device's appearance and orientation
        return device_setting(method, spec, host)
    verb = "relaunch" if method == "boot.relaunch" else "up"
    if method not in _BOOT or verb != a.serves:
        raise host.Fail("usage", f"the runtime has no request {method!r} of {a.serves}")
    carried = {}
    if method == "boot.settle":  # the launch's own spec, beside what the settle adds
        carried, spec = spec, spec.get("spec") or {}
    words: Any = spec.get("words")
    secrets: Any = spec.get("secrets") or {}
    path, launch = spec.get("app_path"), spec.get("launch")
    read_only: Any = spec.get("recipe_read_only", False)
    build: Any = spec.get("app_build") or ""
    copy: Any = spec.get("app_copy") or ""
    receipt: Any = spec.get("app_receipt") or ""
    stands_in: Any = spec.get("stands_in", False)
    starter: Any = spec.get("started_by")
    texts = [
        *(words if isinstance(words, list) else [None]),
        *secrets.values(),
        path or "",
        build,
        copy,
        receipt,
    ]
    if (
        not all(isinstance(v, str) for v in texts)
        or set(spec)
        - {"words", "app_path", "app_build", "app_copy", "app_receipt"}
        - {"secrets", "launch", "recipe_read_only", "stands_in", "started_by"}
        or bool(copy) != bool(receipt)
        or copy
        and (build or not path or method == "boot.relaunch")
        or not (
            launch is None
            or host.CORE_STEP  # only the core hands a launch its claim's token (#2089)
            and re.fullmatch(r"[0-9a-f]{32}", str(launch))
        )
        or not isinstance(read_only, bool)
        or not isinstance(stands_in, bool)
        or not isinstance(starter, dict | None)
        or (read_only or stands_in or starter)
        and not host.CORE_STEP  # only the core marks a script's up, or a device's, or says who asked
    ):
        raise host.Fail("usage", f"{method} is not asked with those values")
    # SEC-2758 O4: a script's or an agent's up replays the saved launch options, never replaces them
    if read_only:
        host.H.RECIPE_READ_ONLY = True
    host.H.FILED_BUILD = build if path else ""
    host.H.OWN_COPY = (copy, receipt) if copy else None
    if secrets:  # the launch reads its secrets once, as it reads `--secrets -`: from this request, not from a pipe a caller could fill
        words, sys.stdin = ["--secrets=-", *words], io.StringIO(json.dumps(secrets))
    ns = argparse.Namespace(
        phase=_BOOT[method], argv=json.dumps(words), app_path=path or None
    )
    ns.stands_in, ns.started_by = stands_in, starter
    ns.carry, ns.running = (
        json.dumps(carried.get("token")),
        bool(carried.get("running")),
    )
    ns.transient, ns.launch = json.dumps(carried.get("transient") or {}), launch
    out = relaunch_step(ns, host) if verb == "relaunch" else up_step(ns, host)
    if method != "boot.launch":
        return out
    launched = cast("dict[str, Any] | None", out.get("launched"))
    if launched is None:
        return {"done": out["reply"]}
    keep = {k: launched[k] for k in ("session", "pid", "wait_s", "standby")}
    keep["uncached"] = bool(launched.get("cache_warning"))  # slow: say so
    return {"launch": {**keep, "device": launched.get("device"), "token": launched}}


# #3334: why add keeps the warm launch's order record provisional when the host is not over its budget either
ORDER_LATER = "the background pass records it once the box is quiet"


def _warm_launch(a: argparse.Namespace, host: Host) -> Result:
    """lab 4 L4-0117: the warm-up launch is traced (as prewarm traces its launches), so the order launch has a record of this app's
    files to evict first; untraced, the order launch recorded every already-resident page (MEASURED c415p: Ice Cubes 3.17 GB).

    #3334: with no device it warms up on a free slot (`--device auto`), never the solo session (every other `up` was refused busy
    for the whole add), and its order record stays provisional for the background pass, which records it once the box is quiet."""
    s = host.read_session()
    if s and s.get("state") not in ("ended", "failed") and host.supervisor_alive(s):
        return {"skipped": "another app is running; it warms up on its first launch"}
    t = host.time.time()
    env = dict(os.environ, FROSTLINE_OUTPUT="json")
    env.pop(
        "FROSTLINE_CORE_NONDUMPABLE", None
    )  # the launch is a child of this command, as under sudo
    cli = [sys.executable, "-B", str(Path(host.entry_file).resolve())]
    # the launch is traced only on an otherwise idle box: another device's processes would be in its record (the background
    # devices stop their recordings for any foreground launch, so they do not count)
    shared = any(
        x.get("device") not in (host.DEVICE, host.BG_DEVICE, host.LS_DEVICE)
        for _, x in host.live_sessions()
    )
    # canon4.19 goal 4: the first services launch on a host seeds the LaunchServices store (MEASURED canon4.19 r2 VMs: iSH's
    # warm-up first frame 123-125 s instead of ~12 s; one VM's later launches never drew). For an app that needs the services
    # while no registration is kept yet, the warm-up runs without them (first screen + screenshot only) and the background
    # job (bgcache device) seeds the store, keeps the app's registration and records its first-touch order
    ls_cold = bool(
        host.INSTALLED
        and os.environ.get("FROSTLINE_LS_PREP", "on") != "off"
        and host._app_needs_services(a.app)
        and not host._ls_any_kept()
    )
    words = [
        "--app",
        a.app,
        "--ui-timeout",
        "150",
        "--timeout",
        "400",
        "--minutes",
        "10",
        "--name",  # a plain `up` takes a free device instead of waiting for it (up_effects.reserve_launch)
        f"{up_effects.ADD_WARM_UP}{int(t)}-{os.getpid()}",
    ]
    p = host.subprocess.run(
        [*cli, "--device", host.DEVICE or "auto", *_UP_STEP],
        input=json.dumps(
            {
                "v": PROTOCOL,
                "method": "boot.run",
                "spec": {
                    "words": words
                    + (["--variant", "noautoservices"] if ls_cold else [])
                },
            }
        ),
        capture_output=True,
        text=True,
        env=env if shared else dict(env, FROSTLINE_READAHEAD_TRACE="1"),
    )
    waited = round(host.time.time() - t, 1)
    try:
        r: dict = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        r = {"ok": False, "message": (p.stderr or p.stdout)[-300:]}
    w: dict = {
        "ok": bool(r.get("ok")),
        "message": r.get("message"),
        # until the launch had answered; first_frame_s begins later, with the launch step's own program
        "waited_s": waited,
        "first_frame_s": (r.get("boot") or {}).get("first_frame"),
        "run": r.get("run"),
    }
    if not w["ok"] and r.get("error"):
        # launch-failed is the app's own; any other word (busy, box-full) says nothing about whether it starts
        w["error"] = r["error"]
    device = host.DEVICE or r.get("device")  # the slot `auto` took
    if device:
        cli += ["--device", device]
    if r.get("ok"):
        stem = re.sub(r"[^0-9A-Za-z.-]+", "-", a.name)
        shot = host.warm_shots_dir() / f"{stem}-first.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        # #3342: look cannot reach the warm-up (the core has no channel to its supervisor): this step reads the frame
        sid = host.own_launch_session(r)
        s = next((x for _, x in host.live_sessions() if sid and x.get("id") == sid), {})
        if raw := host.frame_bytes(s) if s else None:
            rgba, sw, sh = host.interface_frame(raw, host.scene_orientation(s))
            shot.write_bytes(host.png_bytes(rgba, w=sw, h=sh))
        w["screenshot"] = str(shot) if shot.exists() else None
    # REVIEW-1286 F8: never after a busy refusal
    own = host.down_own(cli, host.own_launch_session(r), "add: the warm-up launch")
    stopped = host.subprocess.run(own, capture_output=True, env=env) if own else None
    if (
        r.get("error") == "launch-failed"
        and w["message"]
        and stopped is not None
        and stopped.returncode == 0
    ):
        reason = w["message"].split("; the session is kept", 1)[0]
        w["message"] = reason + ". The warm-up session has ended."
    w["seconds"] = round(host.time.time() - t, 1)
    if ls_cold:
        w["services"] = (
            "off for this warm-up; the background LaunchServices prep seeds the store and records the order"
        )
    # #3334: never a second (evicting) launch inside add (see the docstring). The warm-up's own down kicked the background
    # pass before this queued the app, so it is kicked again (advisory).
    if w["ok"] and not ls_cold:
        why = host._order_over_budget(w) or ORDER_LATER
        o = host._order_provisional(Path(a.app), argparse.Namespace(variant=None), why)
        with contextlib.suppress(Exception):
            host._cache_reorder_kick()
        w["order"] = {k: v for k, v in o.items() if k not in ("app", "attempt")}
        w["seconds"] = round(host.time.time() - t, 1)
    return w


def relaunch(a: RelaunchArgs | argparse.Namespace, host: Host) -> Result:
    """canon4.6 (P70): native app relaunch inside the running launch. The DNS-SD daemon, the prefix
    and the caches stay up; the runner kills the app by its exact PID, then starts darlingserver and the DisplayHost chain
    (FrontBoard host, daemons, app) again on a fresh frames/ (the previous one is kept as frames.g<N>, of older ones two small files). The app data container is kept,
    as when an app is relaunched on a device. Also works within 60 s after the app died on its own."""
    s = host.live_session(need_ready=False)
    if s.get("dev_overlay"):
        raise host.Fail(
            "unsupported", "an overlay requires a fresh local up for every launch"
        )
    if s.get("state") not in ("ready", "relaunching") or not s.get("app_run"):
        said, why = host.ERR.no_session(s, True)
        raise host.Fail("no-session", said, **why)
    if "norelaunch" in (s.get("variant") or "").split("+"):
        raise host.Fail(
            "unsupported",
            "this session runs variant norelaunch (no P70 generations)",
            next=host.ERR.start_again(),
        )
    if (
        s.get("bound_end")
        and s["bound_end"] - host.time.time() < host.RELAUNCH_MIN_REMAINING_S
    ):
        raise host.Fail(
            "session",
            "the launch ends in %.0f s, too soon to relaunch"
            % (s["bound_end"] - host.time.time()),
            next=host.ERR.start_again("with --minutes for a longer session"),
        )
    host.expire_rows(s)
    app_run, fr = Path(s["app_run"]), host.frames(s)
    lock_fd = os.open(host.STATE / "relaunch.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        raise host.Fail(
            "busy",
            "Another relaunch of this app is in progress. Wait for it to finish (a few seconds), then try again.",
            next=host.ERR.Step("wait", "--still"),
        ) from None  # L4-0247
    run = _RelaunchRun(s=s, fr=fr)
    try:
        with _relaunch_state_restored(host, run):
            return _relaunch(host, s, a, app_run, fr, run)
    finally:
        _relaunch_over(host, app_run, fr)
        os.close(lock_fd)


def _relaunch_over(host: Host, app_run: Path, fr: Path) -> None:
    """No call waits for this generation any more: the runner must not start another by itself (relaunch_retry_due)."""
    with contextlib.suppress(OSError, host.Fail):
        cfd, _ = host.control_dir(app_run)
        try:
            host.control_write(cfd, f"relaunch-over.g{int(host._generation(fr))}", {})
        finally:
            os.close(cfd)


# W2-observe soak (lab 6, 3 of 84): a relaunch killed at its caller's deadline left the record `relaunching` for good, and
# the resident refuses every control call while it says so. Until the device worker applies GEN_READY itself (machine.py,
# the Go relaunch port), the command settles the record on every way out (REVIEW-1586 r1/r2), and its own waits fit
# inside the caller's limit.
RELAUNCH_CLEANUP_S = 3.0  # what a stopped relaunch keeps of the caller's limit to settle the record (the runner's SIGKILL comes 2 s after SIGINT)
RELAUNCH_COUNTERS = ("plan", "text", "context")


class _RelaunchRun:
    """what this relaunch did so far, for the settle on its way out: the relaunch_t0 it wrote, its request file, the app
    and generation it started from"""

    def __init__(self, s: dict, fr: Path) -> None:
        self.s, self.fr = s, fr
        self.t0: float | None = None
        self.req: Path | None = None
        self.old: int | None = None
        self.gen: int | None = None
        self.app_only = False  # the request asks for the app process alone: the generation and its input plan go on
        self.phase: dict = {}
        self.taken: bool | None = (
            None  # the first withdraw-or-take verdict; a settle retry reuses it
        )


def _taken(req: Path) -> bool:
    """whether the runner took this request. Withdraws it when it did not: the runner's take is a rename too, so exactly
    one side wins. A request that is neither pending nor taken was never written (or was withdrawn already)."""
    try:
        os.rename(req, req.with_suffix(".withdrawn"))
    except FileNotFoundError:
        return req.with_suffix(".taken").exists()
    return False


def build_names(staged: dict) -> dict[str, Any]:
    """what a session's record says of the build it runs, from the receipt of the STAGED one (_relaunch_stage)"""
    receipt = staged["receipt"]
    kept = ("bundle_id", "executable", "app_name", "embedded_js_bundle")
    return {
        "source": receipt["app"],
        "dir": staged["dir"],
        "receipt_sha256": staged["receipt_sha256"],
        "signature": content_signature(receipt),
        "version": receipt.get("version"),
        **{key: receipt[key] for key in kept},
    }


def _left_in_the_folder(app: dict, build: dict[str, str] | str) -> dict | None:
    """the names of BUILD, which lies in the folder of the session's APP, when the record names another: a `relaunch --app` that was
    stopped before the runner took its request put it there, and any relaunch after that starts it"""
    if isinstance(build, str) or build["receipt"] == app.get("receipt_sha256"):
        return None
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        receipt = json.loads((Path(app["dir"]) / "receipt.json").read_bytes())
        there = {"dir": app["dir"], "receipt_sha256": build["receipt"]}
        return build_names({"receipt": receipt, **there})
    return None


def _begun_by(cur: dict) -> dict[str, Any]:
    """what the session record CUR says of the command that began its relaunch (relaunch_by). Empty when that was one of an older
    version: it names nobody, and what stands there is of a relaunch before it"""
    by = cur.get("relaunch_by") or {}
    return by if by.get("t0") == cur.get("relaunch_t0") else {}


def relaunch_names(cur: dict) -> dict[str, Any]:
    """the fields of the session record CUR that name the build its relaunch asked for (relaunch_by), for the write that says the
    new app is up. Empty for a relaunch of the app as it was"""
    by = _begun_by(cur)
    if not by.get("app"):
        return {}
    return {
        "app": {**(cur.get("app") or {}), **by["app"]},
        "up_decisions": cur.get("up_decisions") or by.get("up_decisions"),
    }


RELAUNCH_ROWS = 20
RELAUNCHED_PIDS = 1000


def relaunch_rows(cur: dict, row: dict) -> dict[str, Any]:
    """the fields of the session record CUR that say which relaunches it had, with the new one's ROW: the last ones whole, of the
    others the app that each ended. `autopsy` tells a relaunch's kill from anyone else's by them"""
    rows = [*cur.get("relaunches", []), row]
    old = [pid for r in rows[:-RELAUNCH_ROWS] for pid in _ended_app(r)]
    return {"relaunches": rows[-RELAUNCH_ROWS:], **relaunched_pids(cur, *old)}


def relaunched_pids(cur: dict, *pids: int) -> dict[str, Any]:
    known = [*dict.fromkeys([*cur.get("relaunched_pids", []), *pids])]
    return {"relaunched_pids": known[-RELAUNCHED_PIDS:]} if known else {}


def _ended_app(row: dict) -> list[int]:
    """the app that the relaunch of ROW ended: none when nothing ran, or when it was gone before the runner took the request"""
    phases = row.get("phases") or {}
    gone, taken = phases.get("app_exit"), phases.get("request_taken")
    by_itself = gone is not None and (taken is None or gone < taken)
    return [row["from_pid"]] if row.get("from_pid") and not by_itself else []


def _settle_relaunch(host: Host, run: _RelaunchRun) -> str | None:
    """The record this relaunch marked `relaunching` and did not finish (REVIEW-1586 B1/B2):
    - its request withdrawn, or never written: `ready`, or `failed` when the supervisor is gone;
    - its request taken by the runner: `ready` with the new generation only when a new app process is alive; else it stays
      `relaunching` with `relaunch_abandoned`, which the readers report with `next: frostline relaunch` (or `down`), until the
      supervisor sees the app that the runner started after all (relaunch_left).
    `ready` names the app that the new one replaced, as a finished relaunch does (_record_dead_app, and the list of devices).
    Without that the supervisor wrote the old one's end into the record a moment later, and the list said app-exited for as long
    as the new app ran (MEASURED: 2 of 2 relaunches that were stopped 0.8 s after they began).
    Written only over this call's own record (state and relaunch_t0 unchanged since it wrote them)."""
    if run.t0 is None:
        return None
    cur = host.read_session_raw()
    if not cur or cur.get("state") != "relaunching" or cur.get("relaunch_t0") != run.t0:
        return None
    expect = {"state": "relaunching", "relaunch_t0": run.t0}
    if run.taken is None:
        run.taken = run.req is not None and _taken(run.req)
    alive = host.supervisor_alive(cur)
    if not run.taken or not alive:
        host.write_session(
            dict(cur, state="ready" if alive else "failed"),
            fields=("state",),
            expect=expect,
        )
        return "ready" if alive else "failed"
    new = host.app_pid(run.s)
    if new not in (None, run.old):
        now = host._generation(run.fr)
        kept = run.app_only and now == run.gen
        for name in ("text", "context") if kept else RELAUNCH_COUNTERS:
            with contextlib.suppress(OSError):
                host.counter_path(run.s, name).unlink()
        row = {
            "generation": now,
            "t0": run.t0,
            "from_pid": run.old,
            "pid": new,
            "cut_short": True,  # nobody waited for its first picture
        }
        fields = {
            "state": "ready",
            "generation": now,
            # the new app's, or none yet (the next input looks for it): input sent to the old one's says ok and is lost
            "context": host.context_id(run.fr),
            **relaunch_rows(cur, row),
            "relaunch_abandoned": None,
            **relaunch_names(cur),
        }
        host.write_session(dict(cur, **fields), fields=tuple(fields), expect=expect)
        return "ready"
    abandoned = {
        "t0": run.t0,
        "phase": dict(run.phase),
        "at": round(host.time.time(), 3),
    }
    left = {
        "relaunch_abandoned": abandoned,
        **relaunched_pids(cur, *_ended_app({"from_pid": run.old, "phases": run.phase})),
    }
    host.write_session(dict(cur, **left), fields=tuple(left), expect=expect)
    return "abandoned"


def _request_of(host: Host, s: dict, t0: float) -> tuple[Path | None, dict]:
    """the request that the relaunch begun at T0 wrote for the runner, by its first name, and what it asks for; None when it
    wrote none"""
    with contextlib.suppress(OSError, host.Fail):
        fd, folder = host.control_dir(Path(s["app_run"]))
        os.close(fd)
        for at in folder.glob("frostline-relaunch-*"):
            with contextlib.suppress(OSError, ValueError):
                body = json.loads(at.read_text())
                if body.get("t") == t0:
                    return at.with_suffix(".req"), body
    return None, {}


def relaunch_left(host: Host, cur: dict) -> bool:
    """The supervisor's part of a relaunch whose command is gone (its worker asks, relaunchCheck in resident-worker/supervise.go,
    while the record CUR says `relaunching`). The runner carries out the request that it took all the same, and a command that
    was killed outright settled nothing: both are settled here, by the command's own rule. False: ask again, for the command
    still runs, or the runner has not brought the new app up yet."""
    if cur.get("state") != "relaunching":
        return True
    t0, by = cur["relaunch_t0"], _begun_by(cur)
    marked = (cur.get("relaunch_abandoned") or {}).get("t0") == t0
    if not marked and (not by.get("ino") or SS.runs(by.get("pid"), by.get("ino"))):
        return False  # nobody is named: an older version's command, which may still run
    run = _RelaunchRun(s=cur, fr=host.frames(cur))
    run.req, body = _request_of(host, cur, t0)
    run.t0, run.old = t0, body.get("from_pid")
    run.app_only, run.gen = bool(body.get("app_only")), body.get("generation")
    if marked:
        run.taken = True  # that is what the mark says
        if host.app_pid(cur) in (None, run.old):
            return False
    left = _settle_relaunch(host, run) == "abandoned"
    _relaunch_over(host, Path(cur["app_run"]), run.fr)
    return not left


class _RelaunchStopped(BaseException):
    """SIGTERM while a relaunch runs: unwinds like SIGINT so the record is settled before the process ends"""


_STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)
_HELD_SIGNALS: list[int] = []


def _hold_signal(signum: int, frame: object) -> None:
    _HELD_SIGNALS.append(signum)


def _settle_shielded(host: Host, run: _RelaunchRun) -> str | None:
    """_settle_relaunch with SIGINT and SIGTERM held (recorded, not raised) while it runs; returns its outcome. A signal
    already pending when the shield goes up still raises at the next bytecode; the settle then starts again, so a second
    signal never skips it (REVIEW-1586 S1). The settle only writes over its own unchanged record and remembers whether the
    runner took the request, so running it again is harmless. The caller is stopping already: a held signal is dropped."""
    for _ in range(4):
        previous: dict[int, Any] = {}
        try:
            with contextlib.suppress(ValueError):  # not the main thread: no shield
                previous = {n: signal.getsignal(n) for n in _STOP_SIGNALS}
                for n in _STOP_SIGNALS:
                    signal.signal(n, _hold_signal)
            return _settle_relaunch(host, run)
        except (KeyboardInterrupt, _RelaunchStopped):
            continue
        finally:
            for n, handler in previous.items():
                signal.signal(n, handler)
            _HELD_SIGNALS.clear()
    return None


@contextlib.contextmanager
def _relaunch_state_restored(host: Host, run: _RelaunchRun):  # noqa: ANN202
    stopped: list[int] = []

    def stop(signum: int, frame: object) -> None:
        if stopped:  # one unwind: a second signal on the way to the settle skipped it
            return
        stopped.append(signum)
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise _RelaunchStopped(signum)

    previous: dict[int, Any] = {}
    with contextlib.suppress(ValueError):  # not the main thread
        for n in _STOP_SIGNALS:
            previous[n] = signal.signal(n, stop)
    try:
        yield
    finally:
        try:
            _settle_shielded(host, run)
        finally:
            for n, handler in previous.items():
                signal.signal(n, handler)


def _relaunch_budget_end(
    host: Host, a: RelaunchArgs | argparse.Namespace
) -> float | None:
    """the wall time this relaunch's waits must end by, less the cleanup margin: the limit main() armed (the caller's
    --deadline, or a run session's smaller limit), else the caller's --deadline from the command's start; None without one"""
    try:
        armed = host.G.armed_end()
        if isinstance(armed, (int, float)):
            return float(armed) - RELAUNCH_CLEANUP_S
        limit = host.G.limit_s(a, host.session_time_scale())
        start = host.T_START
    except Exception:  # noqa: BLE001 - no caller limit
        return None
    if not isinstance(limit, (int, float)) or not isinstance(start, (int, float)):
        return None
    return float(start) + max(0.0, float(limit) - RELAUNCH_CLEANUP_S)


def _until(end: float | None, deadline: float) -> float:
    return deadline if end is None else min(deadline, end)


def _left(host: Host, end: float | None, cap: float) -> float:
    return cap if end is None else max(0.0, min(cap, end - host.time.time()))


def _past(host: Host, end: float | None) -> bool:
    return end is not None and host.time.time() >= end


BUDGET_MSG = "the relaunch did not finish within the caller's time limit"
ABANDONED_NEXT = ERR.Step("relaunch", hint="or take the device down if you started it")
EXIT_RECEIPT_S = (
    1.0  # the launcher writes how the app ended right after its process is gone
)
PHONE_OVER_S = 0.5  # how often a relaunch looks whether its phone is still there
PHONE_OVER_NEXT = ERR.Step(
    "run",
    "show",
    hint="what died and its last lines. Then start the app again with up, once the device is down",
)


def _settled_fail(
    host: Host, run: _RelaunchRun, kind: str, msg: str, phase: dict, out: dict
) -> Never:
    """settle the record, then fail with words that match what the settle left (REVIEW-1586 S5)"""
    outcome = _settle_shielded(host, run)
    if outcome == "abandoned" and "next" not in out:
        raise host.Fail(
            kind,
            msg
            + "; the runner is still switching generations and nothing confirmed the new one",
            phases=phase,
            next=ABANDONED_NEXT,
            **{k: v for k, v in out.items() if k != "next"},
        )
    if msg == BUDGET_MSG:
        msg += "; the session state was restored"
    raise host.Fail(kind, msg, phases=phase, **out)


SESSION_CHANGED_MSG = "the session changed during the relaunch (a down or a new launch); the relaunch was not recorded"


def _record_relaunch(host: Host, cur: dict, fields: tuple[str, ...], t0: float) -> None:
    """the finished relaunch's record, written only over this relaunch's own `relaunching` record: a `down` that started
    meanwhile is never put back to `ready` (REVIEW-1586 r2)"""
    if not host.write_session(
        cur, fields=fields, expect={"state": "relaunching", "relaunch_t0": t0}
    ):
        raise host.Fail("session", SESSION_CHANGED_MSG, next=host.ERR.Step("status"))


def _restarted(host: Host, fr: Path, gen: int, within: float) -> bool:
    """whether the runner starts the device again after the app exited (it retries only a generation that has just begun)"""
    until = host.time.time() + within
    while host._generation(fr) == gen:
        if host.time.time() >= until:
            return False
        host.time.sleep(0.05)
    return True


def _ended_at_start(host: Host, s: dict, pid: int, within: float) -> dict:
    """how the app this relaunch started ended, in the words `status` has for an app that is gone. Waits for its exit receipt, and no
    longer than until the next app is there: that one's first lines are read from then on"""
    import frostline_runs as runs

    seen = {key: value for key, value in s.items() if key != "app_exit"}
    scrub = host.app_exit_scrubber(s)
    until = host.time.time() + within
    while True:
        exit_ = runs.app_exit(seen, pid, scrub)
        known = "exit_signal" in exit_ or "exit_status" in exit_
        next_is_there = host.app_pid(s) not in (None, pid)
        if known or next_is_there or host.time.time() >= until:
            exit_ = host.with_ios_reason(s, pid, s.get("app_run"), exit_)
            return runs.app_ended(pid, exit_, when="at its start")
        host.time.sleep(0.05)


SAME_SETUP = "nothing the device's services were set up from has changed"
NOT_ALONE = "the device could not replace its app alone"


def _relaunch(
    host: Host,
    s: dict,
    a: RelaunchArgs | argparse.Namespace,
    app_run: Path,
    fr: Path,
    run: _RelaunchRun,
) -> Result:
    gen = host._generation(fr)
    old = host.app_pid(s)
    t0 = host.time.time()
    end = _relaunch_budget_end(host, a)
    # what the services were started from is written down before a new build takes the running one's place, so that a relaunch
    # that is stopped after that still knows it
    was = app_only.running(s)
    host.write_session(
        dict(s, services_setup=None if isinstance(was, str) else was),
        fields=(app_only.SESSION_FIELD,),
    )
    # lab 4 L4-0140: restage (and refuse) before the session is marked relaunching
    staged = host._relaunch_stage(s, a) if getattr(a, "app", None) else None
    now = s.get("app") or {}
    build = (
        app_only.staged(  # the staged copy: the caller's folder can still be written
            *(staged["dir"], Path(staged["app"]).name)
            if staged
            else (now.get("dir"), now.get("app_name")),
            known=was,
        )
    )
    cfd, ctl = host.control_dir(
        app_run
    )  # lab 3 v163: requests go to the host-owned control folder, never to the run folder
    os.close(cfd)
    cur = host.read_session() or s
    run.t0, run.old, run.gen = (
        t0,
        old,
        gen,
    )  # before the mark: a stop right after it still settles it
    mark = {
        "state": "relaunching",
        "relaunch_t0": t0,
        "relaunch_abandoned": None,
        # an app replaced alone would start with them again
        "start_arguments": bool(getattr(a, "app_arguments", None)),
        # who works on it, and from which app: the supervisor finishes what a command leaves that is killed (relaunch_left)
        "relaunch_by": {
            "t0": t0,
            "pid": os.getpid(),
            "ino": SS.pidfs_inode(os.getpid()),
            "from_pid": old,
            # the build it starts, which the record names once it runs, whoever sees that first (relaunch_names)
            "app": build_names(staged) if staged else _left_in_the_folder(now, build),
            "up_decisions": staged and staged["up_decisions"],
        },
    }
    cur.update(mark)
    host.write_session(cur, fields=tuple(mark))
    # after the mark: from here on no other call turns the screen, freezes it, goes home or answers a prompt
    why = app_only.why_not(host, s, a, fr, old)
    if why is None and (staged or now.get("dir")):  # else nothing was ever staged here
        why = app_only.changed(was, build)
    alone = why is None
    last = app_only.replaced(fr).get("cycle") if alone else None
    if (
        not alone
    ):  # a device that starts again half-way was set up from one build or the other
        host.write_session(
            dict(cur, services_setup=None), fields=(app_only.SESSION_FIELD,)
        )
    if alone:
        n = 1 + sum(1 for _ in ctl.glob(f"frostline-relaunch-{int(gen):d}-ao*"))
        req = ctl / f"frostline-relaunch-{int(gen):d}-ao{n:04d}.req"
    else:
        req = ctl / (f"frostline-relaunch-{int(gen + 1):d}.req")
    body = {
        "t": t0,
        "from_pid": old,
        "generation": gen if alone else gen + 1,
        "clear_state": bool(getattr(a, "clear_state", False)),
    }
    import appdata

    if appdata.begins_a_test(a):
        body["forget_scene"] = True
    if words := getattr(a, "app_arguments", None):  # of this start alone (a flow's)
        body["app_arguments"] = list(words)
    if body["clear_state"] and getattr(a, "keep_permissions", False):
        body["keep_permissions"] = True
    if staged:  # lab 2 C55: the next app on the same device; lab 4 L4-0140: restaged, verified, never ignored
        body.update(
            app=staged["app"],
            app_dir=staged["dir"],
            receipt_sha256=staged["receipt_sha256"],
        )
    # canon4.8 H10 (P79): a relaunch that keeps the data resets the application-home paths of the default set to the launch-time seed
    if not body["clear_state"] and host.RELAUNCH_DEFAULT_RESET:
        body["reset"] = sorted(host.RELAUNCH_DEFAULT_RESET)
    cleared_data = None
    if body["clear_state"] and (s.get("app_data") or {}).get(
        "store"
    ):  # canon4.25 goal 1: the saved copy goes too
        cleared_data = host.app_data_clear(
            Path(s["app_data"]["store"]),
            keychain=host._clear_keychain(a),
            force=False,
            in_use=True,
        )
        # the clear renamed the store aside: the device's tree is shown the store now at its name
        host.show_to_tree(s, host.claim_shown(None, Path(s["app_data"]["store"])))
    early = None
    if alone:
        body["app_only"] = True
        # before the request: an app replaced alone can be ready before this process sees its pid
        early = host.ReadyWatch(
            s, grace=30.0, from_end=True, previous_context=host.context_id(fr)
        )
        early._find()
    run.app_only = alone
    phase: dict = run.phase
    cfd, ctl = host.control_dir(app_run)
    run.req = req  # before the write: a request that was never written is told apart by its missing .taken
    try:
        host.control_write(cfd, req.name, body)
    finally:
        os.close(cfd)
    out = {
        "generation": gen if alone else gen + 1,
        "from_pid": old,
        "clear_state": bool(getattr(a, "clear_state", False)),
        "reset": body.get("reset", []),
    }
    if cleared_data is not None:
        out["app_data"] = cleared_data
    if staged:
        out["stage"] = staged["stats"]
        phase["stage_s"] = staged["stats"]["seconds"]

    out.update(replaced="app" if alone else "services", why=why or SAME_SETUP)

    def fail(kind: str, msg: str) -> Never:
        _settled_fail(host, run, kind, msg, phase, out)

    at_generation = gen

    def device_restarted() -> bool:
        """whether the runner started the device again since the last call: its channels count from 1 again, also when it does so
        a second time because the app ended at its start (the reads of that app had moved the count on, and the next `look`
        wrote a number the new app never reads). When only the app was to be replaced the reply says so"""
        nonlocal alone, at_generation
        now = host._generation(fr)
        if now == at_generation:
            return False
        at_generation = now
        out["generation"] = now
        for name in RELAUNCH_COUNTERS:
            with contextlib.suppress(OSError):
                host.counter_path(s, name).unlink()
        if alone:
            alone = False
            out.update(replaced="services", why=NOT_ALONE)
            host.write_session(
                dict(cur, services_setup=None), fields=(app_only.SESSION_FIELD,)
            )
        return True

    def services_are_from(build: dict[str, str] | str) -> None:
        """the services this relaunch started were set up from BUILD: the next relaunch compares with it"""
        if not alone and isinstance(build, dict):
            host.write_session(
                {**(host.read_session() or s), app_only.SESSION_FIELD: build},
                fields=(app_only.SESSION_FIELD,),
            )

    looked = t0

    def still_there() -> None:
        """fail at once when no new app can come any more, for the phone's server died or its launch ended: the supervisor
        lives on for a while, and the waits below would all run out (MEASURED: 40 s, then `timeout`). Looked up twice a second"""
        nonlocal looked
        if 0 <= host.time.time() - looked < PHONE_OVER_S:
            return
        looked = host.time.time()
        if over := FRU.phone_over(s):
            out["next"] = PHONE_OVER_NEXT
            fail("gone", f"{over}, during the relaunch")

    def new_app(but: int | None, within: float) -> int | None:
        """the pid of an app other than BUT, waited for while the phone is there"""
        until = host.time.time() + within
        while True:
            still_there()
            left = until - host.time.time()
            pid = host._new_app(s, but, min(PHONE_OVER_S, left))
            if pid is not None or left <= PHONE_OVER_S:
                return pid

    archive = fr.parent / (f"frames.g{int(gen):d}")
    deadline = _until(end, t0 + 40)
    while host.time.time() < deadline:
        if "request_taken" not in phase and req.with_suffix(".taken").exists():
            phase["request_taken"] = round(host.time.time() - t0, 2)
        if old and "app_exit" not in phase and FRU.pid_reaped(int(old), s):
            phase["app_exit"] = round(host.time.time() - t0, 2)
        if archive.exists():
            phase["frames_archived"] = round(host.time.time() - t0, 2)
            device_restarted()
            break
        if alone:
            done = app_only.replaced(fr)
            if done.get("cycle") != last and done.get("old") == old:
                phase["replace_us"] = done.get("replace_us")
                if early is not None:
                    early.app_replaced(done.get("cycle"))
                break
        if not host.supervisor_alive(s):
            fail("gone", "the session ended during the relaunch")
        still_there()
        host.time.sleep(0.01 if alone else 0.05)
    else:
        fail(
            "timeout",
            BUDGET_MSG
            if _past(host, end)
            else "the runner did not take the relaunch request within 40 s (is this a canon4.6 launch?)",
        )
    # the new generation: fresh frames/, so the input/text channels restart at 1 and the context id is re-read. An app replaced
    # alone has a new text channel and context too; the input plan is DisplayHost's and goes on
    for name in ("text", "context") if alone else ("plan", "text", "context"):
        try:
            host.counter_path(s, name).unlink()
        except OSError:
            pass
    new = None
    deadline = _until(end, host.time.time() + 30)
    while host.time.time() < deadline and new is None:
        if "displayhost" not in phase and (fr / "provider-stage-pid.txt").exists():
            phase["displayhost"] = round(host.time.time() - t0, 2)
        still_there()
        new = host._new_app(s, old, 0.1)
    device_restarted()
    if new is None:
        # the runner starts a relaunched generation that dies early once more (P70 auto-retry): a further frames switch
        new = new_app(old, _left(host, end, 90))
        phase["auto_retry"] = host._generation(fr) > gen + 1
        if new is None:
            fail(
                "timeout" if _past(host, end) else "launch-failed",
                BUDGET_MSG
                if _past(host, end)
                else "no new app process within 120 s of the frames switch",
            )
    phase["app_spawn"] = round(host.time.time() - t0, 2)
    device_restarted()
    out["pid"] = new
    first = None
    watch = (
        early
        if alone and early is not None
        else host.HomeWatch(s, 0.5)
        if host.fixture(s) and not body.get("app")
        else host.ReadyWatch(s, grace=30.0, from_end=True)
    )  # canon4.11 H13; lab 2 C55: --app = any app
    deadline = _until(end, host.time.time() + a.timeout)
    until_first = getattr(a, "until", None) == "first-ui" and isinstance(
        watch, host.ReadyWatch
    )  # lab 4 L4-0140 (build stream rung 2, ask 2)
    while (
        (
            host.time.time() < deadline
            or isinstance(watch, host.ReadyWatch)
            and watch.deferred_candidate is not None
            and not _past(host, end)
        )
        and watch.ready() is None
        and not (until_first and watch.first_ui)
    ):
        if first is None and host.frame_bytes(s):
            first = phase["framebuffer"] = round(host.time.time() - t0, 2)
        if until_first:
            if watch.poll_first():
                break
        else:
            watch.poll()
        still_there()
        if device_restarted() or not host.app_pid(s):
            ended = _ended_at_start(host, s, new, _left(host, end, EXIT_RECEIPT_S))
            before, out["app_exit"] = out.get("app_exit"), ended["app_exit"]
            if before:  # the runner starts it a second time, not a third
                out.pop("app_ended", None)
                out["next"] = ended["next"]
                fail("gone", f"{ended['what']}, and so did the start before it")
            if alone and not _restarted(host, fr, gen, _left(host, end, 2)):
                out["next"] = ended["next"]
                fail("gone", ended["what"])
            nxt = new_app(new, _left(host, end, 90))  # P70 auto-retry of an early death
            device_restarted()
            if nxt is None:
                out["next"] = ended["next"]
                fail("gone", ended["what"])
            out["app_ended"] = (
                f"{ended['what']}; the device started it again, and this is that second start"
            )
            phase["auto_retry_home"] = round(host.time.time() - t0, 2)
            new = out["pid"] = nxt
            watch = (
                host.HomeWatch(s, 0.5)
                if host.fixture(s)
                else host.ReadyWatch(s, grace=30.0, from_end=True)
            )
            first = None
        # flow-speed r1: ReadyWatch's own interval (POLL_FAST_S while only the marker is awaited, as `up` polls), else 0.25 s
        host.time.sleep(
            0.05
            if until_first
            else watch.interval()
            if hasattr(watch, "interval")
            else 0.25
        )
    device_restarted()  # also between the last look at the app and its first picture
    if watch.ready() is None and not (until_first and watch.first_ui):
        fail(
            "timeout",
            BUDGET_MSG
            if _past(host, end)
            else f"home not ready within {a.timeout:.0f} s of the relaunch",
        )
    if deaf := FRU.deaf_app(s):  # it shows its picture and hears no touch: no start
        out.update(why=deaf["why"], next=deaf["next"])
        fail("launch-failed", deaf["what"])
    if (
        until_first and watch.ready() is None
    ):  # L4-0140: return at the first UI frame; `frostline wait --still` for the rest
        done = host._relaunch_done(
            s,
            a,
            fr,
            old,
            new,
            t0,
            phase,
            out,
            watch,
            watch.first_ui,
            staged,
            until="first-ui",
        )
        services_are_from(build)
        keep = ("replaced", "why", "app_ended", "app_exit")
        return dict(done, **{key: out[key] for key in keep if key in out})
    home = watch.ready()
    ctx = None
    ctx_end = host.time.time() + _left(
        host, end, 10
    )  # REVIEW-1586 S2: inside the caller's limit
    while True:
        ctx = host.context_id(fr)
        if (
            ctx
            or getattr(watch, "by", None) == "no-window"
            or host.time.time() >= ctx_end
        ):
            break
        host.time.sleep(0.25)
    phase.update(home=round(home - t0, 2))
    if isinstance(
        watch, host.ReadyWatch
    ):  # canon4.11 (lab 4 L4-0043): explicit observations, no backdating
        phase.update(
            first_ui_s=round(watch.first_ui - t0, 2) if watch.first_ui else None,
            ready_by=watch.by,
            stable_ready_s=round(watch.ready() - t0, 2) if watch.ready() else None,
            ready_frame=watch.frame_wait,
        )
        if watch.ready_wait_ms is not None:
            phase["ready_wait_ms"] = watch.ready_wait_ms
        if watch.reason and (
            watch.ready_wait_ms is not None or watch.by == "no-window"
        ):
            phase["ready_reason"] = watch.reason
    rec = {
        "generation": host._generation(fr),
        "t0": t0,
        "relaunch_s": round(home - t0, 2),
        "phases": phase,
        "from_pid": old,  # _record_dead_app: how this one ended is no news
        "pid": new,
        "clear_state": out["clear_state"],
        "replaced": out["replaced"],
        "why": out["why"],
        "home_by": "tree"
        if watch.tree and (not watch.pixel or watch.tree <= watch.pixel)
        else "pixel",
    }
    if "app_ended" in out:
        rec["app_ended"] = out["app_ended"]
    rec.update(
        {key: phase[key] for key in ("ready_wait_ms", "ready_reason") if key in phase}
    )
    cur = host.read_session() or s
    names = relaunch_names(cur)
    cur.update(
        state="ready",
        generation=host._generation(fr),
        context=ctx or cur.get("context"),
        **names,
    )
    # `look` goes by the record: the app of this launch has no window of its own, or has one again
    by = getattr(watch, "by", None)
    now = (
        {"ready_by": by, "ready_reason": watch.reason}
        if "no-window" in (by, cur.get("ready_by"))
        else {}
    )
    cur.update(now)
    rows = relaunch_rows(cur, rec)
    cur.update(rows)
    fields = ("state", "generation", "context", *now, *rows, *names)
    _record_relaunch(host, cur, fields, t0)
    services_are_from(build)
    host.counter_set(cur, "reload", home)
    if ctx:
        host.counter_set(cur, "context", ctx)
    with open(Path(s["run"]) / "relaunches.jsonl", "a") as f:
        f.write(json.dumps(rec) + "\n")
    extra = host._relaunch_after(s, staged) if staged else {}
    return dict(
        rec,
        ok=True,
        from_pid=old,
        context=ctx,
        **({"app_exit": out["app_exit"]} if "app_exit" in out else {}),
        **extra,
        kind="native relaunch (the app's process alone; the device's services kept)"
        if alone
        else "native relaunch (app, DisplayHost chain and darlingserver re-spawned; DNS-SD, prefix and caches kept)",
    )


def _last_look(host: Host, ft: ModuleType, app_run: Path, looks: list) -> None:
    """The screen of a UI test that hangs, or whose process is gone, before its phone is stopped: the test itself can no longer take it.
    The last frame that the phone drew, from this side: `look` refuses a phone whose start is not done, as it is when a test ends its
    process within seconds (MEASURED). The elements are not to be had: the test's own process would have to read them."""
    case, session = ft.open_case(ft.logs(app_run)), host.read_session()
    if not case or not session or not session.get("run"):
        return
    if picture := host._keep_last_picture(session, Path(session["run"])):
        with contextlib.suppress(OSError):
            looks.append((case, ".png", Path(picture).read_bytes()))


class TestPixels:
    """active-density r7: XCTest UI tests take screenshots and compare pixels inside the device (testmanagerd reads
    /frames/display.rgba), so DisplayHost must draw every frame while this iteration's own device runs. The lease is taken by
    poll() on THIS iteration's own session, as soon as that session has its frames (a no_wait `up` writes the session as
    `booting` without them; the supervisor adds `frames` when the runner has made the prefix): a session another command left
    up, or none, is not the test's. The lease does not wait for the first frame. close() before the device goes down."""

    __test__ = False

    def __init__(self, host: Host, cfg: dict, iname: str) -> None:
        self.host, self.iname = host, iname
        self.wanted = bool(cfg.get("ui_target"))
        self.stack = contextlib.ExitStack()
        self.held = False

    def poll(self) -> bool:
        if self.held or not self.wanted:
            return self.held
        own = self.host.read_session() or {}
        if own.get("id") == self.iname and own.get("frames"):
            self.stack.enter_context(self.host.pixel_lease(own, fresh=False))
            self.held = True
        return self.held

    def close(self) -> None:
        self.stack.close()
        self.held = False


def test_step(a: argparse.Namespace, host: Host) -> Result:
    """`_test-step PHASE` (hidden, the core's own; the Go verb is service/verbs/lifecycle/test.go): the XCTest runner behind
    `frostline test`: check (device gate), list, run (one products copy the core staged: launches, watch, JUnit), headless."""
    import frostline_test as ft

    if a.phase == "check":
        return {}
    argv = json.loads(a.argv)
    if a.phase in ("headless", "spawn"):
        import frostline_exec as FX

        if argv[:1] == ["--tree"]:
            return _tree_step(argv[1:], host, a.phase)
        run_it = FX.test_dispatch if a.phase == "headless" else FX.spawn_dispatch
        return _headless_step(argv, host, run_it, whole=a.phase == "spawn")
    ta = host.parser().parse_args(["test", *argv])  # argv starts at `xctest`
    if a.phase == "list":
        return _cmd_test(host, ta, None, ft, None)
    import frostline_exec as FX

    out = host.RUNS / (ta.name + ".test")
    host.RUNS.mkdir(parents=True, exist_ok=True)
    with host.path_lock(out):
        return _cmd_test(host, ta, out, ft, FX)


def _tree_step(words: list[str], host: Host, phase: str) -> Result:
    """`--tree` first in a headless or spawn step's words: the up device the call runs on, picked (for a headless test's --up,
    started) as the call itself picks it, by its prefix; with none, what the call would have said and its exit."""
    import frostline_exec as FX
    from frostline_scrub import gather_secrets, scrub_bytes

    found, said = {}, io.StringIO()

    def pick() -> int:
        up = FX.test_args(words).up if phase == "headless" else None
        found["prefix"] = str(FX.device_session(host, up)["prefix"])
        return 0

    with contextlib.redirect_stderr(said):
        code = FX.dispatched("test" if phase == "headless" else "device spawn", pick)
    if found:
        return found
    # scrubbed as _headless_step scrubs what the call itself says
    secrets = gather_secrets(host.CFG, None)
    text = scrub_bytes(said.getvalue().encode(), secrets, redact_ip_email=False)
    return {"exit": code or FX.EXIT_EXEC, "said": text.decode(errors="replace")}


# the most of each stream of a headless run the caller gets back: its end
HEADLESS_SAID_BYTES = 16 << 20


def _keep_end(pipe: int, end: bytearray, most: int) -> None:
    with os.fdopen(pipe, "rb", buffering=0) as stream:
        while chunk := stream.read(1 << 16):
            end += chunk
            del end[:-most]


def _headless_step(
    argv: list[str], host: Host, run_it: Callable[..., int], *, whole: bool = False
) -> Result:
    """the headless routes (frostline_exec.test_dispatch and spawn_dispatch): what the worker printed and its exit are the
    answer. The two streams go back as files in the core's folder (--said-dir=): the step's own stdout carries only its answer
    line. WHOLE: the caller reads stdout as the tool's product, so a success whose stdout was cut is not one."""
    from frostline_scrub import gather_secrets, scrub_bytes

    secrets = gather_secrets(host.CFG, None)

    def scrub(raw: bytes) -> bytes:
        return scrub_bytes(raw, secrets, redact_ip_email=False)

    # the core's own word, ahead of the tool's: everything from a `--` on is the tool's
    own = argv.index("--") if "--" in argv else len(argv)
    named = [i for i in range(own) if argv[i].startswith("--said-dir=")]
    if not named:
        raise host.Fail("usage", "the headless step needs --said-dir")
    said_dir = argv[named[0]].partition("=")[2]
    argv = [x for i, x in enumerate(argv) if i not in named]
    # fds 1 and 2 become pipes of which only the end is held, with a margin so that a secret across the cut is still whole
    margin = 1 << 16
    most, streams = HEADLESS_SAID_BYTES + margin, []
    try:
        for fd, stream in ((1, sys.stdout), (2, sys.stderr)):
            stream.flush()
            (read, write), end = os.pipe(), bytearray()
            args = (read, end, most)
            reader = threading.Thread(target=_keep_end, args=args, daemon=True)
            reader.start()
            streams.append((fd, stream, os.dup(fd), reader, end))
            os.dup2(write, fd)
            os.close(write)
        code = run_it(argv, host)
    finally:
        for fd, stream, kept, _, _ in streams:
            stream.flush()
            os.dup2(kept, fd)
            os.close(kept)
    deadline = time.monotonic() + 10
    lost = b""
    for (_, _, _, reader, end), name in zip(streams, ("stdout", "stderr"), strict=True):
        reader.join(max(0.0, deadline - time.monotonic()))
        text = bytes(end)
        # a full window may start inside a secret: cut the margin from the scrubbed text (trimming by size can keep it)
        cut = margin if len(text) >= most else 0
        body = scrub(text)[cut:]
        # a redaction can be longer than the secret it replaces, so the cap is judged on what is written
        if whole and name == "stdout" and (cut or len(body) > HEADLESS_SAID_BYTES):
            code = code or 125
            lost = (
                b"frostline device spawn: stdout passed %d bytes and only its end is here;"
                b" have the tool write to a --same-path-rw folder\n"
                % HEADLESS_SAID_BYTES
            )
        Path(said_dir, "headless." + name).write_bytes(
            body[-HEADLESS_SAID_BYTES:] + (lost if name == "stderr" else b"")
        )
    own = argv.index("--") if "--" in argv else len(argv)
    junit = next(
        (x.partition("=")[2] for x in argv[:own] if x.startswith("--junit=")), ""
    )
    # only scrubbed text leaves the core's folder
    if os.path.isfile(junit) and not os.path.islink(junit):
        Path(junit).write_bytes(scrub(Path(junit).read_bytes()))
    return {"exit": code}


def _ios_of(variant: str | None) -> str | None:
    """the setup key of the iOS that VARIANT names (its token runtime.KEY), None for the default one"""
    words = (variant or "").split("+")
    return next((w[8:] for w in words if w.startswith("runtime.")), None)


def _without_ios(variant: str | None) -> str:
    """VARIANT without the iOS in it: `up` takes that as `runtime`, writes the token itself and tells the launcher which one was asked for"""
    words = (variant or "").split("+")
    return "+".join(w for w in words if w and not w.startswith("runtime."))


def _derived_for(state: Path, variant: str | None) -> dict:
    """what setup made on this box for the iOS a launch of VARIANT runs (machine.json: the default's, or runtimes[KEY]'s), {} for nothing"""
    try:
        machine = json.loads((state / "machine.json").read_text())
    except (OSError, ValueError):
        return {}
    key = _ios_of(variant)
    inputs = (machine.get("runtimes") or {}).get(key) if key else machine
    return (inputs or {}).get("derived") or {}


@contextlib.contextmanager
def _refused_leaves_nothing(
    host: "Host", products: Path | None
) -> Generator[None, None, None]:
    """Around the start of a test's device. One that is refused for want of room has started nothing, so the copy of the test products that was
    made for it goes: a suite on several devices asks again and again, and each time a copy of the app would stay."""
    try:
        yield
    except host.Fail as e:
        if products is not None and e.kind in ("full", "busy"):
            shutil.rmtree(products, ignore_errors=True)
        raise


def _xctest_platform(host: Host, variant: str | None) -> Path | None:
    """the folder of the user's XCTest files that a test on VARIANT gets, None when there are none"""
    recipe = json.loads((host.CANON / "core.json").read_text())
    pick = (recipe.get("additions_xct") or {}).get("path")
    if _ios_of(variant):  # another iOS has a tree of its own
        pick = _derived_for(host.R, variant)["additions-xct"]["path"]
    return Path(pick.replace("${STATE}", str(host.R))) / "resources" if pick else None


def _cmd_test(
    host: Host,
    a: "TestArgs | argparse.Namespace",
    out: Path | None,
    ft: ModuleType,
    FX: ModuleType | None,
) -> Result:
    """canon4.9 H11: run an XCTest bundle (xcodebuild test-without-building emulation, lab 3 verdict24). Each iteration is
    one frostline session whose DisplayHost child is the test host app (hosted bundle) or the xctest agent (logic
    bundle); after a crash or hang the next iteration skips every test that already started (xcodebuild-style relaunch).
    Writes RUN/summary.json and JUnit XML."""
    if (
        host.INSTALLED and not getattr(a, "list", False)
    ):  # canon4.16 (lab 3 v36): without the user's Xcode XCTest files the launcher had no additions-xct (KeyError); C155: --list needs none
        if "additions-xct" not in _derived_for(host.R, a.variant):
            raise host.Fail(
                "usage",
                "frostline test needs your Xcode's XCTest files on this machine (Xcode 26.6 or later, e.g. 27.2)",
                why="They come from your Mac (Apple files are never in the kit).",
                next=host.ERR.Step(
                    "setup",
                    "--help",
                    hint="copy Xcode.app from a Mac (its iPhoneSimulator.platform or that platform's Developer folder also work) and give its path to "
                    "the installer's option --xctest-platform, as root",
                ),
            )
    # the core staged the products and names the .xctestrun inside them
    xr = Path(str(a.xctestrun)).absolute()
    named = list(getattr(a, "only", None) or [])  # --only
    if getattr(
        a, "list", False
    ):  # lab 2 C155: static listing, no device and no Apple files needed
        try:
            shares = False
            with contextlib.suppress(KeyError, OSError, ValueError):  # no XCTest here
                shares = ft.shares_swift(_xctest_platform(host, a.variant))
            return dict(
                ok=True,
                cmd="test",
                swift_shares=shares,
                **ft.list_tests(xr, a.target_name, named),
            )
        except (ft.TestProductError, OSError, KeyError, TypeError) as e:
            raise host.Fail("usage", f"cannot list the tests: {e}") from e
    host.variant_refused(a.variant)  # before the products are copied
    # xcodebuild's own number, when none is given
    most = (
        (getattr(a, "test_iterations", None) or 3)
        if getattr(a, "retry_tests_on_failure", False)
        else 1
    )
    try:
        platform = _xctest_platform(host, a.variant)
        part = getattr(a, "part", None)
        part_tests = None  # one part of a split run: its tests of the static list
        only_xctest = []  # what keeps Swift Testing out of a run of named classes
        listed = (
            ft.list_tests(xr, a.target_name, named)
            if part or named or most > 1
            else None
        )
        same_name = listed["same_name_classes"] if listed else ()
        d, cfg = ft.prepare(xr, a.target_name, platform=platform)
        if getattr(a, "profiles", False):
            if not ft.counts_lines(d):
                shutil.rmtree(d, ignore_errors=True)
                raise ValueError(
                    "these test products do not count the lines that run: build them with xcodebuild build-for-testing -enableCodeCoverage YES"
                )
            cfg["profiles"] = True
        if named:
            cfg["only_identifiers"] = named
        if part and listed:
            try:
                part_tests = ft.take_part(cfg, listed, part)
            except ft.TestProductError:
                shutil.rmtree(d, ignore_errors=True)
                raise
            note_part = f"part of the bundle: {len(part_tests)} of its {listed['selected_count']} listed tests"
        if named or part and ":only:" in part and "swift_part" not in cfg:
            only_xctest = [ft.NO_SWIFT_TESTING]
        # a part that runs "everything but" has no list to wait for: what no list names runs in it too
        whole = part and ":only:" in part
        expected = part_tests if whole else cfg.get("only_identifiers")
        if listed and listed["same_name_classes"]:
            expected = None  # one name, two tests: only the end of the suite says that both are done
        if named and not whole:
            cfg["only_identifiers"] = [*cfg["only_identifiers"], *only_xctest]
    except (ValueError, OSError, KeyError, TypeError) as e:
        raise host.Fail("usage", str(e)) from e
    receipt = json.loads((d / "receipt.json").read_text())
    io = host.R / "device-io"  # its call folder: launch.py staged_call
    if xr.is_relative_to(io) and len(xr.relative_to(io).parts) > 1:
        cfg["staged"] = str(io / xr.relative_to(io).parts[0])
    dev = host.DEVICE  # the core chose it (a device of its own when another session is live) and asked for it by name
    assert FX is not None
    # lab 3 v58 (L3-0317): the products (at their original path when the client staged them) and every directory compiled into
    # their binaries are shown at their own path inside the device, as on the Mac simulator
    aliases = [
        tuple(x.split("=", 1))
        for x in (getattr(a, "path_alias", None) or [])
        if "=" in x
    ]
    try:
        same = (
            []
            if getattr(a, "no_same_path", False)
            else FX.same_path_specs(
                xr.parent,
                xr.parent,
                aliases,
                getattr(a, "same_path", None) or [],
                scan=[d / "expanded"],
            )
        )
    except FX.ExecError as e:  # lab 3 v62 (L3-0338): a --same-path the service user cannot read is refused, not dropped
        if not getattr(a, "keep_products", False):
            shutil.rmtree(d, ignore_errors=True)
        raise host.Fail(
            "usage",
            str(e),
            why="frostline runs as its service user; a --same-path directory must be readable by it.",
            next=host.ERR.Step(
                hint="let everybody read that folder and pass through every folder above it, or copy it under /var/tmp and give --same-path the copy and "
                "the original path with = between them"
            ),
        ) from e
    try:
        host._app_for_test(a, d, receipt)
    except host.Fail:
        if not getattr(a, "keep_products", False):
            shutil.rmtree(d, ignore_errors=True)
        raise
    assert out is not None
    ft.prepare_evidence_run(out, getattr(a, "replace", False), host.Fail)
    # the core's private folder for what goes back to the caller
    evidence_dir = getattr(a, "evidence_dir", None)
    evidence_out = Path(evidence_dir) if evidence_dir else out
    skip = out / "skip.txt"

    skip.write_text("".join(x + "\n" for x in ft.for_xctest(cfg, "skip_identifiers")))
    log = open(out / "test.log", "a")

    def note(m: str) -> None:
        log.write("{} {}\n".format(host.time.strftime("%H:%M:%S"), m))
        log.flush()

    note(
        "prepared {} target={} mode={} input={} device={} same_paths={}".format(
            xr,
            cfg["blueprint"],
            cfg["mode"],
            d,
            dev or host.DEVICE or "solo",
            " ".join(same) or "-",
        )
    )
    # canon4.33 L4-0184: a clean-state launch on the test path (the UI-test target app). The XCTest run is ephemeral, so this
    # clears the host app's saved data on this device (a prior `up` of the same bundle) before the target launches fresh.
    if getattr(a, "clear_state", False):
        cleared = host.app_data_clear(
            host.app_data_store(receipt["bundle_id"], dev, a.variant),
            keychain=host._clear_keychain(a),
            force=bool(getattr(a, "force", False)),
        )
        note(f"clear-state {json.dumps(cleared)}")
    iterations, t_start = [], host.time.time()
    # lab 2 C173 (t63, ported to 4.34 in t64): a long bundle runs in sessions of a few tests, each sized to end before the session's
    # bound (--minutes), instead of one session cut at the bound (the test running then was lost; MEASURED: Wikipedia
    # ArticleControls, 25 UI tests, ~1 h 45 min, one command 23/1/1 in 3 sessions). --max-tests-per-session N = N tests per session;
    # auto = 7 for the first session, then sized from the per-test time measured so far (75% of the bound, at most double). Each
    # session's selection is the next not-yet-started tests of the bundle's static list (the .xctestrun's own selection kept); the
    # sessions merge into the one summary and JUnit file, as relaunches always did. Unset = one session, as before.
    plan = host._test_session_plan(a, ft, xr, cfg, skip, note)
    if part_tests is not None:
        note(note_part)
        if plan:  # the sessions are of this part's tests alone
            plan.update(tests=part_tests, limit=len(part_tests))
    run_dirs = []
    looks = []  # what was on the screen of a UI test that never ended
    starts = functools.partial(
        _test_starts,
        host,
        a,
        ft,
        FX,
        xr=xr,
        d=d,
        out=out,
        receipt=receipt,
        same=same,
        skip=skip,
        only_xctest=only_xctest,
        iterations=iterations,
        run_dirs=run_dirs,
        looks=looks,
        note=note,
    )
    try:
        starts(cfg=cfg, plan=plan, expected=expected)
    except host.Fail as e:
        if e.kind == "launch-failed":
            log.close()
            ft.publish_test_evidence(host.CFG, out, evidence_out)
        raise
    summary = ft.aggregate(iterations)
    ft.no_such_swift_test(summary, named)
    first = iterations[-1]["stop"] if iterations else None
    summary.update(
        skipped_classes=[
            it["skipped_class"] for it in iterations if it.get("skipped_class")
        ]
    )
    if plan:  # C173
        started_keys = {host._test_id_key(y) for y in ft.started_all(iterations)}
        summary["sessions"] = {
            "max_tests_per_session": plan["n"],
            "selected": len(plan["tests"]),
            "sessions": len(iterations),
            "not_started": [
                x for x in plan["tests"] if host._test_id_key(x) not in started_keys
            ],
            "swift_testing_not_split": plan["swift_testing"],
        }
    for turn in range(2, most + 1):
        names = ft.to_repeat(summary, same_name)
        if not names:
            break
        note(
            f"run {turn} of at most {most} of the {len(names)} tests that did not pass: {' '.join(names[:20])}"
        )
        skip.write_text("")
        before = len(iterations)
        try:
            starts(
                cfg={
                    **{k: v for k, v in cfg.items() if k != "swift_part"},
                    "only_identifiers": ft.alone(names),
                },
                plan=None,
                expected=names,
            )
        except host.Fail as e:  # the results that are there are not lost for it
            note(f"run {turn} did not start: {e}")
            summary["not_repeated"] = str(e)[:300]
            break
        ft.repeated(summary, names, ft.aggregate(iterations[before:]))
    if most > 1:
        summary.update(test_iterations=most, flaky=ft.flaky(summary))
    log.close()
    # lab 3 v62 (L3-0339): the products copy (frostline-apps/xct-*) is removed after the run (2.9 GB after ~30 runs on the build
    # stream's CI host, MEASURED there); --keep-products keeps it. The logs and records stay in the test directory.
    if getattr(a, "keep_products", False):
        summary["products_copy"] = str(d)
    else:
        shutil.rmtree(d, ignore_errors=True)
        summary["products_copy"] = None
    summary.update(
        target=cfg["blueprint"],
        mode=cfg["mode"],
        xctestrun=str(xr),
        input=str(d),
        iterations_detail=iterations,
        seconds=round(host.time.time() - t_start, 1),
        finished=(not summary["sessions"]["not_started"]) if plan else first == "suite",
        recipe_sha256=host.hashlib.sha256(host.RECIPE.read_bytes()).hexdigest(),
        **ft.remarks(cfg, summary["run"], summary["started_twice"], run_dirs),
    )
    ft.note_repeats(summary)
    if cfg.get("ui_target"):
        ft.keep_screens(summary, iterations, out, looks)
    if cfg.get("profiles"):
        ft.keep_profiles(summary, iterations, out)
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    (out / "junit.xml").write_text(ft.junit(summary, cfg["blueprint"]))
    ft.publish_test_evidence(host.CFG, out, evidence_out)
    result = {"ok": True, "out": str(out), "same_paths": same}
    return {**result, "device": dev or host.DEVICE}


def _test_starts(
    host: Host,
    a: "TestArgs | argparse.Namespace",
    ft: ModuleType,
    FX: ModuleType,
    *,
    cfg: dict[str, Any],
    plan: dict[str, Any] | None,
    expected: list[str] | None,
    xr: Path,
    d: Path,
    out: Path,
    receipt: dict[str, Any],
    same: list[str],
    skip: Path,
    only_xctest: list[str],
    iterations: list[dict[str, Any]],
    run_dirs: list,
    looks: list,
    note: Callable[[str], None],
) -> None:
    """The starts of the app that one run of CFG's tests takes, each a row of ITERATIONS: after a crash or a hang the next one goes on without
    the tests that already ran."""
    name = out.stem
    chunk = None
    st_seen_all = set()  # lab 3 v62 (L3-0337): Swift Testing tests seen in any iteration (relaunch progress)
    retries = max(0, getattr(a, "no_progress_retries", 2))
    earlier = len(iterations)  # of the runs before this one
    for i in range(
        earlier, earlier + a.max_iterations + (plan["limit"] if plan else 0)
    ):
        iname = name if i == 0 else f"{name!s}-r{int(i):d}"
        if plan:
            chunk = host._test_session_chunk(plan, skip, note)
            if not chunk:
                break
        c = ft.configure(
            dict(cfg, only_identifiers=chunk + only_xctest) if chunk else cfg, skip
        )
        if getattr(a, "same_path_rw", False):  # run.py grants writes in these
            c["writable"] = [x.split("=", 1)[0] for x in a.same_path]
        cpath = out / (f"config-{int(i):d}.json")
        cpath.write_text(json.dumps(c, indent=1) + "\n")
        t0 = host.time.time()
        with _refused_leaves_nothing(
            host, None if getattr(a, "keep_products", False) else d
        ):
            host._launch_up(
                argparse.Namespace(
                    name=iname,
                    ui_test=bool(cfg.get("ui_target")),
                    minutes=a.minutes,
                    variant=_without_ios(a.variant),
                    runtime=_ios_of(a.variant),
                    timeout=60,
                    no_wait=True,
                    app=None,
                    language=getattr(a, "language", None),
                    locale=getattr(a, "locale", None),  # lab 4 t92
                    device_type=getattr(a, "device_type", None),  # device-sizes step 1
                    **{
                        d: getattr(a, d, None) for _, d in host.DEVICE_SETTING_FLAGS
                    },  # lab 2 C188
                    ui_timeout=60,
                    sigtrace=False,
                    cpus=getattr(a, "cpus", None),
                    slots=getattr(a, "slots", None),
                    time_scale=getattr(a, "time_scale", 1) or 1,  # lab 3 v61 L3-0331
                    status_bar_time=getattr(a, "status_bar_time", None),
                    xct={
                        "xctestrun": str(xr),
                        "dir": str(d),
                        "receipt_sha256": cfg["app_receipt_sha256"],
                        "bundle_id": receipt["bundle_id"],
                        "executable": receipt["executable"],
                        "app_name": receipt["app_name"],
                        "config": str(cpath),
                        "mode": c["mode"],
                        "under_test": {
                            k: v
                            for k, v in (c.get("ui_target") or {}).items()
                            if k in ("app_name", "bundle_id", "executable")
                        },
                    },
                )
            )

        def alive(iname: str) -> bool:
            s2 = host.read_session() or {}
            return (
                s2.get("id") == iname
                and s2.get("state") not in ("ended", "failed")
                and host.supervisor_alive(s2)
            )

        pixels = TestPixels(
            host, cfg, iname
        )  # active-density r7: UI tests read the device's pixels

        same_ctx = None
        app_run = None
        stop = "no-runner"
        try:
            while (
                host.time.time() < t0 + 240 * max(1, getattr(a, "time_scale", 1) or 1)
                and alive(iname)
                and app_run is None
                and not host._test_launch_blocked(
                    host.read_session() or {}, iname, None
                )
            ):
                # the run that this session's own controller names, and never "the newest one": the phone at rest that starts after
                # a `down` is newer than the moment the test began, and its end was then told as this test's end
                app_run = host.own_app_run(host.read_session() or {})
                pixels.poll()
                host.time.sleep(1)
            pixels.poll()
            run_dirs.append(ft.run_of(host.read_session(), iname))
            blocked = None

            def launch_failed(iname: str, app_run: Path | None) -> bool:
                nonlocal blocked
                blocked = host._test_launch_blocked(
                    host.read_session() or {}, iname, app_run
                )
                return blocked is not None

            if not app_run:
                launch_failed(iname, app_run)
            if same and app_run:
                # the links go into the device prefix once the runtime has started (its stderr.log is open): the runtime first checks
                # that the prefix is fresh and empty (MEASURED: links made before that refused the launch, "DNS-SD prefix is not the
                # fresh empty owned short namespace"); the host app starts seconds later
                while (
                    host.time.time() < t0 + 240
                    and alive(iname)
                    and not (Path(app_run) / "stderr.log").exists()
                    and not launch_failed(iname, app_run)
                ):
                    host.time.sleep(0.1)
                pfx = (host.read_session() or {}).get("prefix")
                if pfx and not blocked and alive(iname):
                    try:
                        same_ctx = FX.SamePaths(pfx, same).__enter__()
                        note(f"same-path links in {pfx}")
                    except FX.ExecError as e:
                        note(f"same-path: {e}")
            bound = t0 + a.minutes * 60 - 30
            tsn = max(
                1, getattr(a, "time_scale", 1) or 1
            )  # lab 3 v61 L3-0331: the bounds are app seconds
            if app_run and not blocked:
                stop = ft.watch(
                    app_run,
                    functools.partial(alive, iname),
                    bound,
                    a.test_hang * tsn,
                    a.stall * tsn if a.stall else a.stall,
                    note,
                    launch_failed=functools.partial(launch_failed, iname, app_run),
                    expect=chunk or expected,
                    session=host.read_session(),
                    last_look=functools.partial(_last_look, host, ft, app_run, looks)
                    if cfg.get("ui_target")
                    else None,
                )
        finally:
            pixels.close()
            note(f"iteration {iname} stop={stop} app_run={app_run}")
            # the Go core's `down`, through the front, for this iteration's session only: a runner that outlives its core (or a
            # `down` and an `up` of somebody else) must not stop the phone that runs there next
            try:
                downed = host.subprocess.run(
                    host.via_front(
                        [sys.executable, "-B", str(Path(host.entry_file).resolve())]
                        + (["--device", host.DEVICE] if host.DEVICE else []),
                        [
                            "down",
                            "--json",
                            "--timeout",
                            "300",
                            "--session",
                            iname,
                            "--why",
                            "test: the iteration is over",
                        ],
                    ),
                    capture_output=True,
                    text=True,
                    stdin=host.subprocess.DEVNULL,
                    timeout=420,
                )
                if downed.returncode:
                    note(
                        f"down: exit {downed.returncode} {(downed.stdout or downed.stderr)[-200:]}"
                    )
            except (OSError, host.subprocess.TimeoutExpired) as error:
                note(f"down: {type(error).__name__}")
            if same_ctx is not None:
                try:
                    same_ctx.__exit__(None, None, None)
                except OSError:
                    pass  # the prefix went with the device
        if blocked:
            note(
                f"iteration {iname}: the launch stopped before the test runner started: {blocked}"
            )
            raise host.Fail(
                "launch-failed",
                f"the test launch stopped before the runner started: {blocked[:900]}",
                why="launch-blocked",
                test_dir=str(out),
                iteration=i,
                waited_s=round(host.time.time() - t0, 1),
                failed_step="test launch",
                failure_text=blocked[:900],
                evidence=str(out / "test.log"),
                next=host.ERR.Step(
                    "logs",
                    "--run",
                    iname,
                    "--launcher",
                    hint="correct the launch error, then run the test again"
                    + (" with --replace" if a.name else ""),
                ),
            )
        st = ft.started(app_run) if app_run else []
        old = set(line for line in skip.read_text().splitlines() if line)
        new = [x for x in dict.fromkeys(st) if x not in old]
        skip.write_text("".join(x + "\n" for x in sorted(old | set(new))))
        if app_run and stop != "suite" and ft.one_at_a_time(app_run):
            cfg["swift_serial"] = True
            note(
                f"iteration {iname} stopped with several Swift tests open: those left run one after the other"
            )
        new_st = (ft.st_seen(ft.logs(app_run)) - st_seen_all) if app_run else set()
        st_seen_all |= new_st
        iterations.append(
            {
                "name": iname,
                "app_run": str(app_run) if app_run else None,
                "stop": stop,
                "new_started": len(new),
                "new_swift_testing": len(new_st),
                "seconds": round(host.time.time() - t0, 1),
                **({"session_tests": len(chunk)} if chunk else {}),
                **({"swift_part": cfg["swift_part"]} if "swift_part" in cfg else {}),
            }
        )
        if plan:  # C173: the next session takes the next tests (lab 2 t64: with the relaunch rules below, applied per session)
            cls = (
                ft.open_class(ft.logs(app_run))
                if (
                    app_run
                    and not new
                    and stop in ("exit", "test-hang", "stall", "bound")
                )
                else None
            )
            act, retries = ft.test_session_after(
                plan,
                chunk,
                new,
                new_st,
                cls,
                old,
                retries,
                getattr(a, "no_progress_retries", 2),
                iterations[-1]["seconds"],
            )
            if act == "skip-class":
                assert cls is not None
                skip.write_text("".join(x + "\n" for x in sorted(old | {cls})))
                iterations[-1]["skipped_class"] = cls
                note(
                    f"session {iname} died in class {cls} outside a test case: next session without it"
                )
            elif act == "retry":
                assert chunk is not None
                iterations[-1]["retry"] = True
                note(
                    f"session {iname!s} started none of its {len(chunk):d} tests ({stop!s}): retrying it ({int(retries):d} left)"
                )
            elif act == "drop":
                assert chunk is not None
                note(
                    f"session {iname!s} started none of its {len(chunk):d} tests: not run {' '.join(chunk[:8])!s}"
                )
            continue
        if stop == "suite":
            break
        if new or new_st:
            retries = max(0, getattr(a, "no_progress_retries", 2))
        if not new and app_run and stop in ("exit", "test-hang", "stall", "bound"):
            # lab 3 v58 (L3-0320): the host died outside a test case (a class's setUp/tearDown): skip that class and go on with
            # the tests not yet run (it was the end of the run: DuckDuckGo 974 of 1,429 tests never started)
            cls = ft.open_class(ft.logs(app_run))
            if cls and cls not in old:
                skip.write_text("".join(x + "\n" for x in sorted(old | {cls})))
                iterations[-1]["skipped_class"] = cls
                note(
                    f"iteration {iname} died in class {cls} outside a test case: relaunching without it"
                )
                continue
        if not new and not new_st:
            # canon4.12: a hosted test host can stall before its first test starts (2 of 7 WikipediaUnitTests launches on
            # 2026-11-07). lab 3 v62 (L3-0337): a host that crashes at a random time after launch (DuckDuckGo: SIGSEGV in
            # CoreFoundation from AssistantServices/Speech a few seconds in, MEASURED by the build stream) sometimes dies before
            # its next test starts; that iteration ended the run (--max-iterations 20 gave 4 iterations, 990 tests never ran).
            # Any iteration with no new test (XCTest started or Swift Testing seen) is now retried up to --no-progress-retries
            # times in a row (default 2; progress resets the count), bounded by --max-iterations.
            if retries > 0:
                retries -= 1
                iterations[-1]["retry"] = True
                note(
                    f"iteration {iname!s} started no new test ({stop!s}): retrying ({int(retries):d} left)"
                )
                continue
            break
