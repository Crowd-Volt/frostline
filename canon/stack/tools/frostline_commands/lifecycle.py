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
import stat
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, Never, TextIO, cast

from . import up_effects
from .host import Host
from .schema import Result
from .specs import DATA as DATA
from .specs import DOWN as DOWN
from .specs import RELAUNCH as RELAUNCH
from .specs import TEST as TEST
from .specs import DataArgs as DataArgs
from .specs import DownArgs as DownArgs
from .specs import RelaunchArgs as RelaunchArgs
from .specs import TestArgs as TestArgs


def _ls_prep(host: Host, path: str, bundle_id: str | None) -> Result:
    """lab 2 C58, canon4.19 goal 4: the LaunchServices store and this app's registration, in the background, on the background-build
    device (bgcache), queued behind the cache build: it never holds LAUNCH.lock. On by default for an app that needs the services
    (FROSTLINE_LS_PREP=off); for a later `up --variant services`, run `frostline ls-prep APP` first. The path is the app the
    core's own step just filed (nobody types `_warm-app`), so it needs no read check of a member's."""
    if not (host.INSTALLED and os.environ.get("FROSTLINE_LS_PREP", "on") != "off"):
        return {}
    need = host._app_needs_services(path, bundle_id)
    if not need:
        return {}
    kept = host._ls_kept(path)
    return {
        "ls_prep": {"kept": kept} if kept else dict(host._bg_ls_queue(path), why=need)
    }


def warm_app(a: argparse.Namespace, host: Host) -> Result:
    """`_warm-app`: what `add` leaves to the launch machinery once the Go core has filed an app (service/verbs/lifecycle/add.go).
    One warm-up launch does the app's one-time work (skipped with --no-warm, or while another app runs), then the
    LaunchServices prep. Prints {"warm": ..., "ls_prep": ...}: the keys the add reply takes over."""
    out: Result = {}
    if not a.no_warm:
        out["warm"] = _warm_launch(a, host)
    out.update(_ls_prep(host, a.app, a.bundle_id))
    return out


def _launch_args(
    host: Host, verb: str, a: argparse.Namespace, *, registry: bool = True
) -> argparse.Namespace:
    """the `up` or `relaunch` the Go verb asked for, parsed by the same grammar and bound to its app as the core bound it: an app
    folder the member uploaded is the registry app the verb installed (`--app-path`), else the name or registry path is the
    registry's to resolve"""
    ua = host.parser().parse_args([verb, *json.loads(a.argv)])
    ua._typed_argv = json.loads(a.argv)
    ua._member_app_snapshot = None
    if not registry:  # the runtime's own launches name the app they mean (a path of their own, a member's installed one too)
        return host._member_installed_apps(ua) or ua
    ua._core_registry_app = verb
    host._member_installed_apps(ua)
    if a.app_path:
        if not host.H.is_registry_path(host.CFG, a.app_path):
            raise host.Fail(
                "usage", "the app is not one of the registry's", next="frostline apps"
            )
        ua.app = ua._member_app_snapshot = a.app_path
        if verb == "up":
            ua.target = None
    elif verb == "up" and ua.app:
        ua.target, ua.app = ua.app, None
    return ua


def up_step(a: argparse.Namespace, host: Host) -> Result:
    """the host phases of `up`, as `serve` asks for them: check (the device gate), launch (configure, reserve, stage, start the
    supervisor), finish (the answer of a launch the Go verb waited for) and run (the runtime's own launches, waiting)."""
    # the shared-cache build, prewarm, the LaunchServices prep and add's warm-up name their own app path
    if a.phase == "run":
        return up_effects.execute(_launch_args(host, "up", a, registry=False), host)
    ua = _launch_args(host, "up", a)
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


# The runtime protocol (ports.Runtime, adapters/pyruntime): `frostline _runtime up|relaunch|down` answers one request on stdin,
# {"v": 1, "method": "boot.launch", "spec": {...}}: a stop's typed words, or a launch's `words` (its `up`), `app_path`, `secrets`.
PROTOCOL = 1
_UP_STEP = ("_runtime", "up")
_STOP = {
    f"stop.{p}": p
    for p in ("begin", "refuse", "ask", "reap", "finish", "end", "all-begin", "all-end")
}  # method: phase of `down_step`
_STOP_FIELDS = "session started_before why timeout unclaimed no_refill wait message sid started finish_by execs audio alive_at_down pool_epoch prefixes meant"
_BOOT = {
    "boot.admit": "check",
    "boot.launch": "launch",
    "boot.settle": "finish",
    "boot.run": "run",
    "boot.relaunch": None,
}


def serve(a: argparse.Namespace, host: Host, stdin: TextIO) -> Result:
    """`_runtime up|relaunch|down|state`: the one request on `stdin`; core-only, but `boot.run` is also the runtime's own launch."""
    refusal = host.Fail("usage", "unknown command _runtime", next="frostline help")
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
    verb = (
        "down" if method in _STOP else "relaunch" if method == "boot.relaunch" else "up"
    )
    if method not in _STOP | _BOOT or verb != a.serves:
        raise host.Fail("usage", f"the runtime has no request {method!r} of {a.serves}")
    if verb == "down":
        # the solo session is an admin's. `down --all`'s two phases name no device either, and bound themselves by the caller
        if host.SOLO and method not in ("stop.all-begin", "stop.all-end"):
            host._owner_gate("down", False)
        if set(spec) - set(_STOP_FIELDS.split()):
            raise host.Fail("usage", f"{method} is not asked with those fields")
        stop = dict.fromkeys(
            "sid session started_before why message execs audio pool_epoch".split()
        )
        stop |= dict.fromkeys("unclaimed no_refill wait alive_at_down".split(), False)
        stop |= dict(timeout=240, started=0.0, finish_by=0.0, prefixes="[]", meant="[]")
        stop |= {**spec, "phase": _STOP[method]}
        for key in ("execs", "audio", "prefixes", "meant"):  # JSON text
            if spec.get(key) is not None:
                stop[key] = json.dumps(spec[key])
        out = down_step(argparse.Namespace(**stop), host)
        if method != "stop.begin":
            return out
        started = cast("dict[str, Any]", out.get("session") or {})
        return {
            "pool_epoch": out.get("pool_epoch"),
            "overlay": bool(started.get("dev_overlay")),
        }
    carried = {}
    if method == "boot.settle":  # the launch's own spec, beside what the settle adds
        carried, spec = spec, spec.get("spec") or {}
    words: Any = spec.get("words")
    secrets: Any = spec.get("secrets") or {}
    path = spec.get("app_path")
    texts = [
        *(words if isinstance(words, list) else [None]),
        *secrets.values(),
        path or "",
    ]
    if not all(isinstance(v, str) for v in texts) or set(spec) - {
        "words",
        "app_path",
        "secrets",
    }:
        raise host.Fail("usage", f"{method} is not asked with those values")
    if secrets:  # the launch reads its secrets once, as it reads `--secrets -`: from this request, not from a pipe a caller could fill
        words, sys.stdin = ["--secrets=-", *words], io.StringIO(json.dumps(secrets))
    ns = argparse.Namespace(
        phase=_BOOT[method], argv=json.dumps(words), app_path=path or None
    )
    ns.carry, ns.running = (
        json.dumps(carried.get("token")),
        bool(carried.get("running")),
    )
    ns.transient = json.dumps(carried.get("transient") or {})
    out = relaunch_step(ns, host) if verb == "relaunch" else up_step(ns, host)
    if method != "boot.launch":
        return out
    launched = cast("dict[str, Any] | None", out.get("launched"))
    if launched is None:
        return {"done": out["reply"]}
    keep = {k: launched[k] for k in ("session", "pid", "wait_s", "standby")}
    return {"launch": {**keep, "device": launched.get("device"), "token": launched}}


def _warm_launch(a: argparse.Namespace, host: Host) -> Result:
    """lab 4 L4-0117: the warm-up launch is traced (as prewarm traces its launches), so the order launch has a record of this app's
    files to evict first; untraced, the order launch recorded every already-resident page (MEASURED c415p: Ice Cubes 3.17 GB)."""
    s = host.read_session()
    if s and s.get("state") not in ("ended", "failed") and host.supervisor_alive(s):
        return {"skipped": "another app is running; it warms up on its first launch"}
    t = host.time.time()
    owner = host.CALLER if host.MULTI else None
    env = dict(os.environ, FROSTLINE_OUTPUT="json")
    env.pop(
        "FROSTLINE_CORE_NONDUMPABLE", None
    )  # the launch is a child of this command, as under sudo
    cli = [sys.executable, "-B", str(Path(host.entry_file).resolve())]
    if host.DEVICE:
        cli += ["--device", host.DEVICE]
    shared = bool(host.DEVICE) and any(
        x.get("device") != host.DEVICE for _, x in host.live_sessions()
    )
    # canon4.19 goal 4: the first services launch on a host seeds the LaunchServices store (MEASURED canon4.19 r2 VMs: iSH's
    # warm-up first frame 123-125 s instead of ~12 s; one VM's later launches never drew). For an app that needs the services
    # while no registration is kept yet, the warm-up runs without them (first screen + screenshot only) and the background
    # job (bgcache device) seeds the store, keeps the app's registration and records its first-touch order
    ls_cold = bool(
        host.INSTALLED
        and os.environ.get("FROSTLINE_LS_PREP", "on") != "off"
        and host._app_needs_services(a.app, a.bundle_id)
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
    ]
    p = host.subprocess.run(
        [*cli, *_UP_STEP],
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
    try:
        r: dict = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        r = {"ok": False, "message": (p.stderr or p.stdout)[-300:]}
    w: dict = {
        "ok": bool(r.get("ok")),
        "message": r.get("message"),
        "first_frame_s": (r.get("boot") or {}).get("first_frame"),
        "run": r.get("run"),
    }
    if r.get("ok"):
        shot = host.warm_shots_dir(owner) / (
            "{}-first.png".format(re.sub(r"[^0-9A-Za-z.-]+", "-", a.name))
        )
        shot.parent.mkdir(parents=True, exist_ok=True)
        front = [host.KIT_FRONT]
        if host.DEVICE:
            front += ["--device", host.DEVICE]
        host.subprocess.run(
            [*front, "screenshot", str(shot)], capture_output=True, env=env
        )
        w["screenshot"] = str(shot) if shot.exists() else None
    own = host.down_own(
        cli, host.own_launch_session(r), "add: the warm-up launch"
    )  # REVIEW-1286 F8: never after a busy refusal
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
    over = (
        host._order_over_budget(w) if w["ok"] and not ls_cold and not shared else None
    )  # lab 4 L4-0140
    if over:  # bounded under host load: the warm launch's record, provisional; the background pass refines it
        o = host._order_provisional(Path(a.app), argparse.Namespace(variant=None), over)
        w["order"] = {k: o.get(k) for k in ("ok", "seconds", "order", "provisional")}
        w["seconds"] = round(host.time.time() - t, 1)
    elif (
        w["ok"] and not ls_cold
    ):  # canon4.12 r7 (lab 4 L4-0081): record the first-touch order (one evicted launch, ~15-20 s)
        o = host._prewarm_order(
            cli, env, Path(a.app), argparse.Namespace(variant=None, timeout=400)
        )
        w["order"] = {
            k: o.get(k)
            for k in (
                "ok",
                "seconds",
                "first_frame_s",
                "order",
                "message",
                "skipped",
                "coverage",
            )
        }
        w["seconds"] = round(host.time.time() - t, 1)
    return w


def data(a: DataArgs | argparse.Namespace, host: Host) -> Result:
    """canon4.25 goal 1: the apps' saved data (STATE/appdata/<device>/<bundle id>): list it, or erase one app's (or every app's)
    data on a device, as `xcrun simctl erase` / deleting the app does on the simulator."""
    rows = []
    try:
        devs = sorted(p for p in host.APP_DATA.iterdir() if p.is_dir())
    except OSError:
        devs = []
    for d in devs:
        for st in sorted(
            p for p in d.iterdir() if p.is_dir() and not p.name.startswith(".")
        ):
            info = host.app_data_info(st)
            rows.append(dict(info, device=d.name, bundle_id=st.name))
    if a.action == "list":
        if host.MULTI and not host.USERS.is_admin(
            host.CALLER
        ):  # L4-0228: a member sees their own saved data only
            rows = [
                r
                for r in rows
                if r["device"] == "@" + host.CALLER
                or r["device"].startswith(f"@{host.CALLER}@")
            ]  # the account's default device and its others
        return {"ok": True, "dir": str(host.APP_DATA), "data": rows}
    dev = host.app_data_device()
    if a.all:
        targets = [r for r in rows if r["device"] == dev]
    else:
        if not a.target:
            raise host.Fail(
                "usage", "name the app (its name, bundle id or .app path), or --all"
            )
        bid = a.target
        hit = host._resolve_caller_app(a, a.target)
        if hit:
            info = host.H.app_info(hit)
            if not info or not info["bundle_id"]:
                raise host.Fail("usage", f"cannot read the bundle id of {hit}")
            bid = info["bundle_id"]
        targets = [r for r in rows if r["device"] == dev and r["bundle_id"] == bid]
        if not targets:
            return {
                "ok": True,
                "cleared": [],
                "note": f"no saved data for {bid} on device {dev}",
            }
    s = host.read_session() if host.DEVICE or dev == "default" else None
    live = (
        s
        and s.get("state") not in ("ended", "failed")
        and host.supervisor_alive(s)
        and (s.get("app_data") or {}).get("store")
    )
    out = []
    for r in targets:
        if live and live == r["store"]:
            raise host.Fail(
                "busy",
                "{} is running on device {}; end it first (frostline down)".format(
                    r["bundle_id"], dev
                ),
            )
        out.append(
            dict(
                host.app_data_clear(
                    Path(r["store"]),
                    keychain=host._clear_keychain(a),
                    force=bool(getattr(a, "force", False)),
                ),
                bundle_id=r["bundle_id"],
                device=dev,
            )
        )
    return {"ok": True, "cleared": out}


def _teardown_result(out: Result) -> Result:
    resources = out.get("shutdown_resources")
    if not isinstance(resources, dict):
        resources = {}
    remaining = []
    leftover = out.get("leftover")
    if leftover or resources.get("runtime_stopped") is False:
        remaining.append(
            {
                "kind": "runtime-processes",
                "count": len(leftover) if isinstance(leftover, list) else 0,
            }
        )
    if resources.get("private_mounts") == "remaining":
        remaining.append({"kind": "private-mounts"})
    execs = out.get("execs_stopped")
    for row in execs if isinstance(execs, list) else []:
        if not (row.get("released") or row.get("left_alone")):
            resource = {"kind": "exec"}
            if type(row.get("pid")) is int:
                resource["pid"] = row["pid"]
            remaining.append(resource)
    out["remaining_resources"] = remaining
    if out["ok"]:
        out["teardown"] = "already-stopped" if out.get("already") else "complete"
    else:
        out["teardown"] = "partial" if remaining else "unverified"
        out["error"] = "cleanup-failed"
        out["message"] = (
            "resources remain after teardown: "
            + ", ".join(str(r["kind"]) for r in remaining)
            if remaining
            else "resource cleanup could not be verified"
        )
        out["next"] = "frostline down --wait (retry cleanup), or frostline ps"
    return out


def _down_args(a: argparse.Namespace) -> argparse.Namespace:
    """the `down` words a step needs (the pool's cancel judges `down_mismatch` of them)"""
    return argparse.Namespace(
        session=a.session,
        started_before=a.started_before,
        unclaimed=a.unclaimed,
        timeout=a.timeout,
        no_refill=a.no_refill,
        wait=a.wait,
        why=a.why,
    )


def down_step(a: argparse.Namespace, host: Host) -> Result:
    """the host effects of `down` that the Go verb (service/verbs/lifecycle/down.go) asks for one at a time through `serve`, as
    the caller: begin (the pool's cancel, the background build's thaw), refuse (a refused stop is noted), ask (execs, audio, the
    standby's teardown, the stop file), reap (an ended session with no supervisor), finish (everything after the supervisor is
    gone), end (the background build's hold), all-begin / all-end (`down --all`). Go decides; these do what only the host can,
    on the record the store holds for --sid and for the caller they run as (never a record or a scope they are handed)."""
    phase = a.phase
    if phase == "begin":
        s, epoch = host._pool_down_cancel(_down_args(a))
        if (s or {}).get("dev_overlay"):
            return {"session": s, "pool_epoch": epoch}
        if host.DEVICE == host.BG_DEVICE:
            host._bg_thaw()  # a frozen unit takes no stop signal: its own `down` resumes it first (lab 2 t127)
        else:
            host._bg_release_if_due()  # canon4.15/4.16
        return {"session": s, "pool_epoch": epoch}
    if phase == "end":
        host._bg_hold()  # canon4.16: the hold counts from the user's last down
        return {}
    if phase == "all-begin":
        # lab 3 v198 (REVIEW-1266 P1-3): before the Go verb's snapshot, so no refill starts after it. A member's own only: who the
        # caller is says so, never a flag (REVIEW-1787 B1)
        who = host.CALLER if host.MULTI and not host.GATED else None
        return {
            "withdrawn": host._pool_withdraw_all(
                bool(who and not host.USERS.is_admin(who))
            )
        }
    if phase == "all-end":
        return _down_all_end(a, host)
    by = dict(host.stop_requester(a.why), addressed=_addressed(a))
    s = host.read_session()
    if phase == "finish":
        if s is not None and s.get("id") == a.sid:
            return _teardown_result(_down_finish(a, host, s, None))
        newer = (s or {}).get(
            "id"
        )  # the device runs another session now: the verb's session is the one that ended
        old = _stopped_record(host, a.sid)
        if old is not None:
            return _teardown_result(_down_finish(a, host, old, newer))
        if newer is None:
            raise host.Fail("no-session", "no frostline session")
        # nothing is left that a record can name: the newer session's `up` ended this launch before it replaced the record
        return _teardown_result(
            {"ok": True, "session": a.sid, "already": True, "superseded_by": newer}
        )
    if phase == "refuse":
        host.note_stop(
            s,
            dict(by, action="refused", session=(s or {}).get("id"), message=a.message),
        )
        return {}
    if phase == "ask":
        if s is None or s.get("id") != a.sid:
            return {"changed": True, "current": (s or {}).get("id")}
        stopped_execs = host.stop_execs(
            sid=s["id"]
        )  # lab 4 t86; REVIEW-1286 F6: this session's
        alive_at_down = (
            host.app_pid(s) is not None
        )  # canon4.19 goal 4 (learned services)
        out_audio = host._keep_audio(
            s
        )  # lab 2 C109: before the stop (the teardown removes the device's frames)
        if s.get("standby") and (own := host.own_app_run(s)) is not None:
            try:
                cfd, _ = host.control_dir(own)
                try:
                    fcntl.flock(cfd, fcntl.LOCK_EX)
                    host.control_write(cfd, "teardown", {"t": host.time.time()})
                finally:
                    os.close(cfd)
            except (host.Fail, OSError):
                pass  # run.sh also publishes teardown when the supervisor stops it
        (host.STATE / ("stop-" + s["id"])).write_text(
            json.dumps(by, default=str) + "\n"
        )
        host.note_stop(s, dict(by, action="stop", session=s["id"]))
        return {
            "session": s,
            "by": by,
            "execs_stopped": stopped_execs,
            "alive_at_down": alive_at_down,
            "audio": out_audio,
        }
    if s is None or s.get("id") != a.sid:
        raise host.Fail("no-session", "no frostline session")
    if phase == "reap":
        stopped_execs, left, reaped = host.reap_dead_session(s)
        out: Result = {
            "ok": not left,
            "session": s["id"],
            "state": s["state"],
            "already": True,
            "leftover": left,
            "reaped": reaped,
        }
        if stopped_execs:
            out["execs_stopped"] = stopped_execs
            out["ok"] = out["ok"] and all(
                r.get("released") or r.get("left_alone") for r in stopped_execs
            )
        out["shutdown_resources"] = host.shutdown_resources(s, left)
        out["ok"] = out["ok"] and out["shutdown_resources"]["cleanup_verified"]
        if s.get("doctor") and not os.path.exists(
            os.path.join(s["run"], "doctor", "doctor.json")
        ):
            out["doctor"] = host.run_doctor(s)
        return _teardown_result(out)
    raise host.Fail("usage", f"the runtime has no stop phase {phase!r}")


def _stopped_record(host: Host, sid: str | None) -> dict[str, Any] | None:
    """the last record of session SID, which the device's record no longer is (a newer session replaced it): the copy the core
    wrote into the session's run folder (runs/SID/session.json). Read only as the core wrote it (a regular file this user owns and
    nobody else may write, in a folder of that kind, never through a link) and only when it names this session, this run folder
    and this device."""
    if (
        not sid
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", sid)
        or ".." in sid
    ):
        return None
    run, me, fds = host.RUNS / sid, os.geteuid(), []

    def own(fd: int, kind: Callable[[int], bool]) -> bool:
        st = os.fstat(fd)
        return (
            kind(st.st_mode)
            and st.st_uid == me
            and not st.st_mode & 0o022
            and st.st_size < 1 << 18
        )

    try:
        fds.append(os.open(run, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
        fds.append(
            os.open(
                "session.json",
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=fds[0],
            )
        )
        doc = (
            json.loads(os.read(fds[1], 1 << 18))
            if own(fds[0], stat.S_ISDIR) and own(fds[1], stat.S_ISREG)
            else None
        )
    except (OSError, ValueError):
        doc = None
    finally:
        for fd in fds:
            os.close(fd)
    ours = isinstance(doc, dict) and (doc.get("id"), doc.get("run")) == (sid, str(run))
    return (
        doc if ours and (doc.get("device") or None) == (host.DEVICE or None) else None
    )


def _down_all_end(a: argparse.Namespace, host: Host) -> Result:
    """`down --all` after its devices were stopped: until none of their launch's processes and none of the devices the verb meant
    is left (--wait, up to --timeout), else what is there now; what anyone else left over; the shared roots no launch uses"""
    import frostline_sessions as S

    prefixes = set(json.loads(a.prefixes))
    meant = {(device or "", sid) for device, sid in json.loads(a.meant)}

    def live_fn() -> list[str]:
        return sorted(
            str(x["device"])
            for x in S.live(include_internal=False)
            if ((x["device"] or ""), x.get("session")) in meant
        )

    if a.wait:
        ok, waited, left, live = _wait_gone(
            host, prefixes, S.scan, live_fn, timeout=a.timeout
        )
    else:
        left, live = [p for p in S.scan() if p.get("prefix") in prefixes], live_fn()
        ok, waited = not left and not live, 0.0
    release = getattr(host, "_release_stale_stable_roots", None)
    return {
        "settled": ok,
        "waited": waited,
        "left": [
            {k: p.get(k) for k in ("pid", "comm", "prefix", "age_s")} for p in left
        ],
        "live": live,
        "others": [] if host.MULTI and host.CALLER else S.ps()["leftover"],
        "freed": release() if release else [],
    }


def _addressed(a: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if a.session:
        out["session"] = a.session
    if a.started_before is not None:
        out["started_before"] = a.started_before
    if a.unclaimed:
        out["unclaimed"] = True
    return out or {"device": "default"}


def _down_finish(
    a: argparse.Namespace, host: Host, s0: dict, superseded: str | None
) -> Result:
    """the second half of the old `_cmd_down`, from the record read after the supervisor ended (REVIEW-1263 F4: it acts on
    the session this down meant; a newer one on the device, SUPERSEDED, is never touched)"""
    s = s0
    stopped_execs = json.loads(a.execs) if a.execs else []
    out_audio = json.loads(a.audio) if a.audio else None
    host._drop_launch_secrets(
        s
    )  # canon4.26 goal 2: normally the runner deleted it already
    host._sweep_launch_secrets()  # REVIEW-1561 P1: and any killed launch's payload older than 10 minutes
    if s.get("state") not in ("ended", "failed"):
        host.killrun(s, "KILL")
        s["state"], s["ended"] = "ended", host.time.time()
    left, reaped = host.reap_leftovers(
        s
    )  # lab 3 v53 L3-0299: down reaps what the teardown left (exact PIDs)
    waited = None
    if a.wait and s.get("prefix"):
        import frostline_sessions as S

        _gone, waited, still, _ = _wait_gone(
            host,
            {s["prefix"]},
            S.scan,
            lambda: [],
            timeout=max(1.0, a.finish_by - host.time.time()),
        )
        left = left or [p["pid"] for p in still]
    mldr = [
        p
        for p in os.listdir("/proc")
        if p.isdigit() and host._comm(p) in (b"mldr", b"DisplayHost", b"darlingserver")
    ]
    out: Result = {
        "ok": not left,
        "session": s["id"],
        "state": s.get("state"),
        "down_s": round(host.time.time() - a.started, 1),
        "leftover": left,
        "reaped": reaped,
        "darling_procs_on_host": len(mldr),
        "reason": s.get("reason"),
    }
    if superseded:
        out["superseded_by"] = (
            superseded  # the device runs a newer session now; this down left it alone
        )
    out["shutdown_resources"] = host.shutdown_resources(s, left)
    out["ok"] = out["ok"] and out["shutdown_resources"]["cleanup_verified"]
    if waited is not None:
        out["waited_s"], out["processes_left"] = waited, len(left)
    if stopped_execs:
        out["execs_stopped"] = stopped_execs
        out["ok"] = out["ok"] and all(r.get("released") for r in stopped_execs)
    if out_audio:
        out["audio"] = out_audio
    if s.get(
        "doctor"
    ):  # lab 2 wave 1 (H11): every --doctor session ends with its report in RUN/doctor/
        out["doctor"] = host.run_doctor(s)
    try:  # canon4.19 goal 4
        lr = host._learn_services_at_down(s, a.alive_at_down)
        if lr:
            out["services_learned"] = lr
    except Exception as error:  # noqa: BLE001 - advisory, never fails down
        out["services_learned"] = {"error": repr(error)[:200]}
    host._trace_abort(s)  # lab 4 L4-0143
    if not out["ok"] or s.get("dev_overlay"):
        return out
    try:  # lab 4 L4-0122: an order-record pass that left apps pending starts again (it waits for a quiet host)
        kick = host._cache_reorder_kick()
    except Exception as error:  # noqa: BLE001 - advisory, never fails down
        kick = {"error": repr(error)[:200]}
    if kick:
        out["order_records"] = kick
    try:  # lab 3 v197: the warm pool boots this device's next standby (advisory, never fails down)
        pool = None if a.no_refill else host._pool_request_refill(s, out, a.pool_epoch)
        if pool:
            out["warm_pool"] = pool
    except Exception as error:  # noqa: BLE001
        out["warm_pool"] = {"error": repr(error)[:200]}
    return out


def _wait_gone(
    host: Host,
    prefixes: set[str],
    scan_fn: Callable[[], list[dict[str, Any]]],
    live_fn: Callable[[], list[str]],
    timeout: float = 60.0,
    period: float = 0.25,
) -> tuple[bool, float, list[dict[str, Any]], list[str]]:
    """until no process names one of `prefixes` and live_fn() (device names still live) is empty, or timeout.
    -> (ok, waited_s, left processes, still-live devices)"""
    t0 = host.time.time()
    while True:
        left = [p for p in scan_fn() if p.get("prefix") in prefixes]
        live = live_fn()
        waited = host.time.time() - t0
        if not left and not live:
            return True, round(waited, 2), [], []
        if waited >= timeout:
            return False, round(waited, 2), left, live
        host.time.sleep(period)


def relaunch(a: RelaunchArgs | argparse.Namespace, host: Host) -> Result:
    """canon4.6 (P70): native app relaunch inside the running launch. The DNS-SD daemon, the prefix
    and the caches stay up; the runner kills the app by its exact PID, then starts darlingserver and the DisplayHost chain
    (FrontBoard host, daemons, app) again on a fresh frames/ (the previous one is kept as frames.g<N>). The app data container is kept,
    as when an app is relaunched on a device. Also works within 60 s after the app died on its own."""
    if (
        getattr(a, "keychain", False)
        or getattr(a, "keep_keychain", False)
        or getattr(a, "force", False)
    ) and not getattr(a, "clear_state", False):
        raise host.Fail(
            "usage", "--keychain / --keep-keychain / --force go with --clear-state"
        )
    s = host.live_session(need_ready=False)
    if s.get("dev_overlay"):
        raise host.Fail(
            "unsupported", "an overlay requires a fresh local up for every launch"
        )
    if s.get("state") not in ("ready", "relaunching") or not s.get("app_run"):
        raise host.Fail(
            "no-session",
            "session is {}, not ready".format(s.get("state")),
            state=s.get("state"),
        )
    if "norelaunch" in (s.get("variant") or "").split("+"):
        raise host.Fail(
            "unsupported",
            "this session runs variant norelaunch (no P70 generations)",
            next="frostline down; frostline up APP",
        )
    if (
        s.get("bound_end")
        and s["bound_end"] - host.time.time() < host.RELAUNCH_MIN_REMAINING_S
    ):
        raise host.Fail(
            "session",
            "the launch ends in %.0f s, too soon to relaunch"
            % (s["bound_end"] - host.time.time()),
            next="frostline down; frostline up APP --minutes 30",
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
            next="frostline wait-stable",
        ) from None  # L4-0247
    run = _RelaunchRun(s=s, fr=fr)
    try:
        with _relaunch_state_restored(host, run):
            if getattr(a, "app_only", False):  # lab 4 L4-0141
                return _relaunch_app_only(host, s, a, app_run, fr, run)
            return _relaunch(host, s, a, app_run, fr, run)
    finally:
        os.close(lock_fd)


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
        self.app_only = False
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


def _settle_relaunch(host: Host, run: _RelaunchRun) -> str | None:
    """The record this relaunch marked `relaunching` and did not finish (REVIEW-1586 B1/B2):
    - its request withdrawn, or never written: `ready`, or `failed` when the supervisor is gone;
    - its request taken by the runner: `ready` with the new generation only when a new app process is alive; else it stays
      `relaunching` with `relaunch_abandoned`, which the readers report with `next: frostline relaunch` (or `down`).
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
        fields = {"state": "ready"}
        if not run.app_only:
            fields["generation"] = host._generation(run.fr)
        for name in RELAUNCH_COUNTERS if not run.app_only else ("text", "context"):
            with contextlib.suppress(OSError):
                host.counter_path(run.s, name).unlink()
        host.write_session(dict(cur, **fields), fields=tuple(fields), expect=expect)
        return "ready"
    abandoned = {
        "t0": run.t0,
        "phase": dict(run.phase),
        "at": round(host.time.time(), 3),
    }
    host.write_session(
        dict(cur, relaunch_abandoned=abandoned),
        fields=("relaunch_abandoned",),
        expect=expect,
    )
    return "abandoned"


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
    def stop(signum: int, frame: object) -> None:
        raise _RelaunchStopped(signum)

    try:
        previous = signal.signal(signal.SIGTERM, stop)
    except ValueError:  # not the main thread
        previous = None
    try:
        yield
    finally:
        try:
            _settle_shielded(host, run)
        finally:
            if previous is not None:
                signal.signal(signal.SIGTERM, previous)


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
ABANDONED_NEXT = "frostline relaunch   (or frostline down)"


def _settled_fail(
    host: Host, run: _RelaunchRun, kind: str, msg: str, phase: dict, out: dict
) -> Never:
    """settle the record, then fail with words that match what the settle left (REVIEW-1586 S5)"""
    outcome = _settle_shielded(host, run)
    if outcome == "abandoned":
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
        raise host.Fail("session", SESSION_CHANGED_MSG, next="frostline status")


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
    # lab 4 L4-0140: restage (and refuse) before the session is marked relaunching
    staged = host._relaunch_stage(s, a) if getattr(a, "app", None) else None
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
    cur.update(state="relaunching", relaunch_t0=t0, relaunch_abandoned=None)
    host.write_session(cur, fields=("state", "relaunch_t0", "relaunch_abandoned"))
    req = ctl / (f"frostline-relaunch-{int(gen + 1):d}.req")
    body = {
        "t": t0,
        "from_pid": old,
        "generation": gen + 1,
        "clear_state": bool(getattr(a, "clear_state", False)),
    }
    if staged:  # lab 2 C55: the next app on the same device; lab 4 L4-0140: restaged, verified, never ignored
        body.update(
            app=staged["app"],
            app_dir=staged["dir"],
            receipt_sha256=staged["receipt_sha256"],
        )
    # canon4.8 H10 (P79): reset only some application-home paths to the launch-time seed, or start from a prepared tree
    reset = list(getattr(a, "reset", None) or [])
    if (
        not body["clear_state"]
        and not getattr(a, "state_from", None)
        and not getattr(a, "keep_all_state", False)
    ):
        reset = sorted(set(reset) | set(host.RELAUNCH_DEFAULT_RESET))
    if reset:
        body["reset"] = reset
    state_from = getattr(a, "state_from", None)
    if state_from:
        body["state_from"] = str(Path(state_from).resolve())
    cleared_data = None
    if body["clear_state"] and (s.get("app_data") or {}).get(
        "store"
    ):  # canon4.25 goal 1: the saved copy goes too
        cleared_data = host.app_data_clear(
            Path(s["app_data"]["store"]),
            keychain=host._clear_keychain(a),
            force=bool(getattr(a, "force", False)),
        )
    phase: dict = run.phase
    cfd, ctl = host.control_dir(app_run)
    run.req = req  # before the write: a request that was never written is told apart by its missing .taken
    try:
        host.control_write(cfd, req.name, body)
    finally:
        os.close(cfd)
    out = {
        "generation": gen + 1,
        "from_pid": old,
        "clear_state": bool(getattr(a, "clear_state", False)),
        "reset": body.get("reset", []),
        "state_from": body.get("state_from"),
    }
    if cleared_data is not None:
        out["app_data"] = cleared_data
    if staged:
        out["stage"] = staged["stats"]
        phase["stage_s"] = staged["stats"]["seconds"]

    def fail(kind: str, msg: str) -> Never:
        _settled_fail(host, run, kind, msg, phase, out)

    archive = fr.parent / (f"frames.g{int(gen):d}")
    deadline = _until(end, t0 + 40)
    while host.time.time() < deadline:
        if "request_taken" not in phase and req.with_suffix(".taken").exists():
            phase["request_taken"] = round(host.time.time() - t0, 2)
        if (
            old
            and "app_exit" not in phase
            and not os.path.exists(f"/proc/{int(old):d}")
        ):
            phase["app_exit"] = round(host.time.time() - t0, 2)
        if archive.exists():
            phase["frames_archived"] = round(host.time.time() - t0, 2)
            break
        if not host.supervisor_alive(s):
            fail("gone", "the session ended during the relaunch")
        host.time.sleep(0.05)
    else:
        fail(
            "timeout",
            BUDGET_MSG
            if _past(host, end)
            else "the runner did not take the relaunch request within 40 s (is this a canon4.6 launch?)",
        )
    # the new generation: fresh frames/, so the input/text channels restart at 1 and the context id is re-read
    for name in ("plan", "text", "context"):
        try:
            host.counter_path(s, name).unlink()
        except OSError:
            pass
    new = None
    deadline = _until(end, host.time.time() + 30)
    while host.time.time() < deadline and new is None:
        if "displayhost" not in phase and (fr / "provider-stage-pid.txt").exists():
            phase["displayhost"] = round(host.time.time() - t0, 2)
        new = host._new_app(s, old, 0.1)
    if new is None:
        # the runner starts a relaunched generation that dies early once more (P70 auto-retry): a further frames switch
        new = host._new_app(s, old, _left(host, end, 90))
        phase["auto_retry"] = host._generation(fr) > gen + 1
        if new is None:
            fail(
                "timeout" if _past(host, end) else "launch-failed",
                BUDGET_MSG
                if _past(host, end)
                else "no new app process within 120 s of the frames switch",
            )
    phase["app_spawn"] = round(host.time.time() - t0, 2)
    out["pid"] = new
    first = None
    watch = (
        host.HomeWatch(s, 0.5)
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
        if not host.app_pid(s):
            if phase.get("auto_retry_home"):
                fail("gone", "the relaunched app exited twice")
            nxt = host._new_app(
                s, new, _left(host, end, 90)
            )  # P70 auto-retry of an early death
            if nxt is None:
                fail("gone", "the relaunched app exited")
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
    if watch.ready() is None and not (until_first and watch.first_ui):
        fail(
            "timeout",
            BUDGET_MSG
            if _past(host, end)
            else f"home not ready within {a.timeout:.0f} s of the relaunch",
        )
    if (
        until_first and watch.ready() is None
    ):  # L4-0140: return at the first UI frame; `frostline wait-stable` for the rest
        return host._relaunch_done(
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
    home = watch.ready()
    ctx = None
    ctx_end = host.time.time() + _left(
        host, end, 10
    )  # REVIEW-1586 S2: inside the caller's limit
    while True:
        ctx = host.context_id(fr)
        if ctx or host.time.time() >= ctx_end:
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
            if watch.reason:
                phase["ready_reason"] = watch.reason
    rec = {
        "generation": host._generation(fr),
        "t0": t0,
        "relaunch_s": round(home - t0, 2),
        "phases": phase,
        "pid": new,
        "clear_state": out["clear_state"],
        "home_by": "tree"
        if watch.tree and (not watch.pixel or watch.tree <= watch.pixel)
        else "pixel",
    }
    rec.update(
        {key: phase[key] for key in ("ready_wait_ms", "ready_reason") if key in phase}
    )
    cur = host.read_session() or s
    cur.update(
        state="ready",
        generation=host._generation(fr),
        context=ctx or cur.get("context"),
    )
    cur["relaunches"] = [*cur.get("relaunches", []), rec][-20:]
    _record_relaunch(host, cur, ("state", "generation", "context", "relaunches"), t0)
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
        **extra,
        kind="native relaunch (app, DisplayHost chain and darlingserver re-spawned; DNS-SD, prefix and caches kept)",
    )


def _relaunch_app_only(
    host: Host,
    s: dict,
    a: RelaunchArgs | argparse.Namespace,
    app_run: Path,
    fr: Path,
    run: _RelaunchRun,
) -> Result:
    """lab 4 L4-0141 (build stream ask 3): `relaunch [--app PATH] --app-only`. The runner verifies the restaged build, writes
    frames/app-only.req and kills the app by its exact PID; DisplayHost retires the old scene and leases and spawns the app again
    in the same generation (a new scene client for the same bundle id). No frames archive, no new darlingserver, DisplayHost or
    jobs. Refused (the reason, and `next`) when the build needs a full relaunch."""
    gen, old, t0 = host._generation(fr), host.app_pid(s), host.time.time()
    end = _relaunch_budget_end(host, a)
    staged = host._relaunch_stage(s, a, app_only_frames=fr)
    old_done = None
    try:
        old_done = json.loads((fr / "app-only.done").read_text()).get("cycle")
    except (OSError, ValueError):
        pass
    watch = host.ReadyWatch(
        s, grace=30.0, from_end=True, previous_context=host.context_id(fr)
    )
    watch._find()  # the milestone offset before the new app writes any
    cfd, ctl = host.control_dir(
        app_run
    )  # lab 3 v163: the host-owned control folder (refused before the session changes)
    cur = host.read_session() or s
    run.t0, run.old, run.gen = (
        t0,
        old,
        gen,
    )  # before the mark: a stop right after it still settles it
    cur.update(state="relaunching", relaunch_t0=t0, relaunch_abandoned=None)
    host.write_session(cur, fields=("state", "relaunch_t0", "relaunch_abandoned"))
    n = 1 + sum(1 for _ in ctl.glob(f"frostline-relaunch-{int(gen):d}-ao*"))
    req = ctl / (f"frostline-relaunch-{int(gen):d}-ao{int(n):04d}.req")
    body = {"t": t0, "from_pid": old, "generation": gen, "app_only": True}
    if staged:
        body.update(
            app=staged["app"],
            app_dir=staged["dir"],
            receipt_sha256=staged["receipt_sha256"],
        )
    run.req, run.app_only = req, True
    try:
        host.control_write(cfd, req.name, body)
    finally:
        os.close(cfd)
    phase: dict = run.phase
    if staged:
        phase["stage_s"] = staged["stats"]["seconds"]
    out = {"generation": gen, "from_pid": old, "app_only": True, "request": req.name}
    if staged:
        out["stage"] = staged["stats"]

    def fail(kind: str, msg: str) -> Never:
        _settled_fail(host, run, kind, msg, phase, out)

    new, deadline = None, _until(end, t0 + 30)
    while host.time.time() < deadline and new is None:
        if "request_taken" not in phase and req.with_suffix(".taken").exists():
            phase["request_taken"] = round(host.time.time() - t0, 3)
        if (
            old
            and "app_exit" not in phase
            and not os.path.exists(f"/proc/{int(old):d}")
        ):
            phase["app_exit"] = round(host.time.time() - t0, 3)
        try:
            done = json.loads((fr / "app-only.done").read_text())
        except (OSError, ValueError):
            done = {}
        if done.get("cycle") != old_done and done.get("old") == old and done.get("new"):
            new = int(done["new"])
            phase["app_spawn"] = round(host.time.time() - t0, 3)
            phase["replace_us"] = done.get("replace_us")
            out["cycle"] = done.get("cycle")
            break
        if host._generation(fr) != gen:
            fail(
                "error",
                "the runner ran a full relaunch instead (its reason is in the app stderr: frostline-app-only); see status",
            )
        if not host.supervisor_alive(s):
            fail("gone", "the session ended during the relaunch")
        host.time.sleep(0.01)
    if new is None:
        fail(
            "timeout",
            BUDGET_MSG
            if _past(host, end)
            else "DisplayHost did not replace the app within 30 s",
        )
    out["pid"] = new
    for name in (
        "text",
        "context",
    ):  # the new observer's text channel starts at 1; the new scene has another context id
        try:
            host.counter_path(s, name).unlink()
        except OSError:
            pass
    until_first = getattr(a, "until", None) == "first-ui"
    deadline = _until(end, host.time.time() + a.timeout)
    while (
        (
            host.time.time() < deadline
            or watch.deferred_candidate is not None
            and not _past(host, end)
        )
        and watch.ready() is None
        and not (until_first and watch.first_ui)
    ):
        if until_first:
            if watch.poll_first():
                break
        else:
            watch.poll()
        if not host.app_pid(s):
            fail("gone", "the replaced app exited")
        host.time.sleep(
            0.02 if until_first else watch.interval()
        )  # flow-speed r1: as `up` polls
    if watch.first_ui is None and watch.ready() is None:
        fail(
            "timeout",
            BUDGET_MSG
            if _past(host, end)
            else f"no first UI within {a.timeout:.0f} s of the app-only relaunch",
        )
    phase["first_ui_s"] = round(watch.first_ui - t0, 3) if watch.first_ui else None
    if not until_first:
        phase.update(
            ready_by=watch.by,
            stable_ready_s=round(watch.ready() - t0, 3) if watch.ready() else None,
            ready_frame=watch.frame_wait,
        )
        if watch.ready_wait_ms is not None:
            phase["ready_wait_ms"] = watch.ready_wait_ms
            if watch.reason:
                phase["ready_reason"] = watch.reason
    rec = {
        "generation": gen,
        "t0": t0,
        "app_only": True,
        "phases": phase,
        "pid": new,
        "cycle": out.get("cycle"),
        "relaunch_s": phase["first_ui_s"]
        if until_first
        else phase.get("stable_ready_s"),
        "until": "first-ui" if until_first else "ready",
    }
    rec.update(
        {key: phase[key] for key in ("ready_wait_ms", "ready_reason") if key in phase}
    )
    cur = host.read_session() or s
    cur.update(state="ready", generation=gen)
    ctx = host.context_id(fr)
    if ctx:
        cur["context"] = ctx
    cur["relaunches"] = [*cur.get("relaunches", []), rec][-20:]
    _record_relaunch(host, cur, ("state", "generation", "context", "relaunches"), t0)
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
        **extra,
        kind="app-only relaunch (the app process replaced; DisplayHost, the FrontBoard host, the generation's jobs and darlingserver kept)",
    )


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
    if a.phase == "headless":
        return _headless_step(argv, host)
    ta = host.parser().parse_args(["test", *argv])
    if a.phase == "list":
        return _cmd_test(host, ta, None, ft, None)
    import frostline_exec as FX

    out = host.RUNS / (ta.name + ".test")
    host.RUNS.mkdir(parents=True, exist_ok=True)
    with host.path_lock(out):
        return _cmd_test(host, ta, out, ft, FX)


# the most of each stream of a headless run the caller gets back: its end
HEADLESS_SAID_BYTES = 16 << 20


def _keep_end(pipe: int, end: bytearray, most: int) -> None:
    with os.fdopen(pipe, "rb", buffering=0) as stream:
        while chunk := stream.read(1 << 16):
            end += chunk
            del end[:-most]


def _headless_step(argv: list[str], host: Host) -> Result:
    """the logic-test route (frostline_exec.test_dispatch): what the worker printed and its exit are the answer. The two
    streams go back as files in the core's folder (--said-dir=): the step's own stdout carries only its answer line."""
    import frostline_exec as FX
    from frostline_scrub import gather_secrets, scrub_bytes

    secrets = gather_secrets(host.CFG, None)

    def scrub(raw: bytes) -> bytes:
        return scrub_bytes(raw, secrets, redact_ip_email=False)

    said_dir = next(
        (x.partition("=")[2] for x in argv if x.startswith("--said-dir=")), ""
    )
    if not said_dir:
        raise host.Fail("usage", "the headless step needs --said-dir")
    argv = [x for x in argv if not x.startswith("--said-dir=")]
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
        code = FX.test_dispatch(argv, host)  # ty: ignore[invalid-argument-type]
    finally:
        for fd, stream, kept, _, _ in streams:
            stream.flush()
            os.dup2(kept, fd)
            os.close(kept)
    deadline = time.monotonic() + 10
    for (_, _, _, reader, end), name in zip(streams, ("stdout", "stderr"), strict=True):
        reader.join(max(0.0, deadline - time.monotonic()))
        text = bytes(end)
        # a full window may start inside a secret: cut the margin from the scrubbed text (trimming by size can keep it)
        cut = margin if len(text) >= most else 0
        Path(said_dir, "headless." + name).write_bytes(
            scrub(text)[cut:][-HEADLESS_SAID_BYTES:]
        )
    junit = next((x.partition("=")[2] for x in argv if x.startswith("--junit=")), "")
    # only scrubbed text leaves the core's folder
    if os.path.isfile(junit) and not os.path.islink(junit):
        Path(junit).write_bytes(scrub(Path(junit).read_bytes()))
    return {"exit": code}


def _cmd_test(
    host: Host,
    a: TestArgs | argparse.Namespace,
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
        try:
            derived = (
                json.loads((host.R / "machine.json").read_text()).get("derived") or {}
            )
        except (OSError, ValueError):
            derived = {}
        if "additions-xct" not in derived:
            raise host.Fail(
                "usage",
                "frostline test needs your Xcode's XCTest files on this machine (Xcode 26.6 or later, e.g. 27.2)",
                why="They come from your Mac (Apple files are never in the kit).",
                next="frostline setup --derive --xctest-platform /path/to/Xcode.app   (copied from a Mac; its "
                "iPhoneSimulator.platform or that platform's Developer folder also work)",
            )
    # the core staged the products and names the .xctestrun inside them
    xr = Path(str(a.xctestrun)).absolute()
    if getattr(
        a, "list", False
    ):  # lab 2 C155: static listing, no device and no Apple files needed
        try:
            return dict(ok=True, cmd="test", **ft.list_tests(xr, a.target_name))
        except (ft.TestProductError, OSError, KeyError, TypeError) as e:
            raise host.Fail("usage", f"cannot list the tests: {e}") from e
    try:
        recipe = json.loads((host.CANON / "core.json").read_text())
        pick = (recipe.get("additions_xct") or {}).get("path")
        platform = (
            Path(pick.replace("${STATE}", str(host.R))) / "resources" if pick else None
        )
        d, cfg = ft.prepare(xr, a.target_name, platform=platform)
    except (ValueError, OSError, KeyError, TypeError) as e:
        raise host.Fail("usage", str(e)) from e
    receipt = json.loads((d / "receipt.json").read_text())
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
            next="chmod o+x every parent and chmod -R a+rX the folder, or copy it under /var/tmp and pass "
            "--same-path COPY=ORIGINAL_PATH",
        ) from e
    assert out is not None
    name = out.stem
    ft.prepare_evidence_run(out, host.CALLER, getattr(a, "replace", False), host.Fail)
    # the core's private folder for what goes back to the caller
    evidence_dir = getattr(a, "evidence_dir", None)
    evidence_out = Path(evidence_dir) if evidence_dir else out
    skip = out / "skip.txt"

    skip.write_text("".join(x + "\n" for x in cfg.get("skip_identifiers") or []))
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
            host.app_data_store(receipt["bundle_id"], dev or host.app_data_device()),
            keychain=host._clear_keychain(a),
            force=bool(getattr(a, "force", False)),
        )
        note(f"clear-state {json.dumps(cleared)}")
    iterations, t_start = [], host.time.time()
    st_seen_all = set()  # lab 3 v62 (L3-0337): Swift Testing tests seen in any iteration (relaunch progress)
    retries = max(0, getattr(a, "no_progress_retries", 2))
    # lab 2 C173 (t63, ported to 4.34 in t64): a long bundle runs in sessions of a few tests, each sized to end before the session's
    # bound (--minutes), instead of one session cut at the bound (the test running then was lost; MEASURED: Wikipedia
    # ArticleControls, 25 UI tests, ~1 h 45 min, one command 23/1/1 in 3 sessions). --max-tests-per-session N = N tests per session;
    # auto = 7 for the first session, then sized from the per-test time measured so far (75% of the bound, at most double). Each
    # session's selection is the next not-yet-started tests of the bundle's static list (the .xctestrun's own selection kept); the
    # sessions merge into the one summary and JUnit file, as relaunches always did. Unset = one session, as before.
    plan = host._test_session_plan(a, ft, xr, cfg, skip, note)
    chunk = None
    for i in range(a.max_iterations + (plan["limit"] if plan else 0)):
        iname = name if i == 0 else f"{name!s}-r{int(i):d}"
        if plan:
            chunk = host._test_session_chunk(plan, skip, note)
            if not chunk:
                break
        c = ft.configure(
            dict(cfg, only_identifiers=chunk) if chunk else cfg, skip, a.test_timeout
        )
        cpath = out / (f"config-{int(i):d}.json")
        cpath.write_text(json.dumps(c, indent=1) + "\n")
        t0 = host.time.time()
        host._launch_up(
            argparse.Namespace(
                name=iname,
                ui_test=bool(cfg.get("ui_target")),
                minutes=a.minutes,
                variant=a.variant or "",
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
                doctor=False,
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

        try:
            same_ctx = None
            app_run = None
            while (
                host.time.time() < t0 + 240 * max(1, getattr(a, "time_scale", 1) or 1)
                and alive(iname)
                and app_run is None
                and not host._test_launch_blocked(
                    host.read_session() or {}, iname, None
                )
            ):
                # lab 4 L4-0100: a device takes its own run (the newest run may be another device's); solo unchanged
                app_run = (
                    host.own_app_run(host.read_session() or {})
                    if host.DEVICE
                    else (
                        host.own_app_run(host.read_session() or {})
                        or host._app_run_since(t0)
                    )
                )  # canon4.18
                pixels.poll()
                host.time.sleep(1)
            pixels.poll()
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
            stop = "no-runner"
            if app_run and not blocked:
                stop = ft.watch(
                    app_run,
                    functools.partial(alive, iname),
                    bound,
                    a.test_hang * tsn,
                    a.stall * tsn if a.stall else a.stall,
                    note,
                    launch_failed=functools.partial(launch_failed, iname, app_run),
                    expect=chunk or cfg.get("only_identifiers"),
                )
        finally:
            pixels.close()
        note(f"iteration {iname} stop={stop} app_run={app_run}")
        try:  # the Go core's `down`, through the front (the device's own stop, whatever session runs there)
            downed = host.subprocess.run(
                host.via_front(
                    [sys.executable, "-B", str(Path(host.entry_file).resolve())]
                    + (["--device", host.DEVICE] if host.DEVICE else []),
                    [
                        "down",
                        "--json",
                        "--timeout",
                        "300",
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
            log.close()
            ft.publish_test_evidence(host.CFG, out, evidence_out)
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
                next="frostline logs --run {} --launcher   (correct the launch error, then rerun the test{})".format(
                    iname, " with --replace" if a.name else ""
                ),
            )
        st = ft.started(app_run) if app_run else []
        old = set(line for line in skip.read_text().splitlines() if line)
        new = [x for x in dict.fromkeys(st) if x not in old]
        skip.write_text("".join(x + "\n" for x in sorted(old | set(new))))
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
    log.close()
    summary = ft.aggregate(iterations)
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
        finished=(not summary["sessions"]["not_started"])
        if plan
        else (iterations[-1]["stop"] == "suite" if iterations else False),
        recipe_sha256=host.hashlib.sha256(host.RECIPE.read_bytes()).hexdigest(),
    )
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    (out / "junit.xml").write_text(ft.junit(summary, cfg["blueprint"]))
    ft.publish_test_evidence(host.CFG, out, evidence_out)
    result = {"ok": True, "out": str(out), "same_paths": same}
    return {**result, "device": dev or host.DEVICE}
