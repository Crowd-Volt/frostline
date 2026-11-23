"""Warm standby claims and pool policy for the Frostline CLI."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

Record = dict[str, Any]


class CLI(ModuleType):
    """Resolve the entry point's current device and operations when a pool call needs them."""

    def __init__(self, namespace: Callable[[], Record]) -> None:
        super().__init__("frostline_warm_pool_cli")
        self._namespace = namespace

    def __getattr__(self, name: str) -> object:
        try:
            return self._namespace()[name]
        except KeyError as error:
            raise AttributeError(name) from error


# lab 3 v193: the warm pool. `up --standby [APP]` boots a device up to
# its device host (kept darlingserver, DeviceHost and the device jobs) with APP's launch decisions (default Settings; APP is never
# started) and returns at state standby; the next `up APP` on that device claims it (lab 3 v197: no flag, see _pool_up): the runner
# verifies APP, restores APP's own saved data and starts generation 1 with APP. A standby is fresh (no app ran in it, no data store,
# no secrets), single-use (one claim, then an ordinary session) and ends with `down` like any session. lab 3 v197: the pool manager
# (warm_pool_config, _pool_request_refill) boots one after an eligible `down`.
STANDBY_REFUSED = (
    ("metro", "--metro"),
    ("metro_url", "--metro-url"),
    ("metro_bundle_sha256", "--metro-bundle-sha256"),
    ("app_arg", "--app-arg"),
    ("secrets", "--secrets"),
    ("secret_env", "--secret-env"),
    ("secret_arg", "--secret-arg"),
    ("take_over_data", "--take-over-data"),
    ("from_device", "--from"),
    ("exec_host", "--exec-host"),
    ("variant", "--variant"),
    ("language", "--language"),
    ("locale", "--locale"),
    ("timezone", "--timezone"),
    ("appearance", "--appearance"),
    ("location", "--location"),
    ("scale", "--scale"),
    ("framestats", "--framestats"),
    ("status_bar_941", "--status-bar-941"),
    ("status_bar_time", "--status-bar-time"),
    ("auto_allow_alerts", "--auto-allow-alerts"),
    ("doctor", "--doctor"),
    ("xct", "--xct"),
    ("dev", "--dev"),
    ("sigtrace", "--sigtrace"),
)


def _warm_pool_args(fl: ModuleType, a: argparse.Namespace) -> None:
    """`up --standby`'s options (the pool's refill, or by hand in a lab)"""
    # lab 3 v198 (REVIEW-1266 P2-5): every option a claim compares, as given to this standby (a claim needs none of them)
    a._standby_given = sorted(
        d for d in WARM_DEFAULT_ONLY + WARM_PLAIN_ONLY if fl._warm_given(a, d)
    )
    used = [
        flag
        for dest, flag in STANDBY_REFUSED
        if getattr(a, dest, None) not in (None, False, [], "", 0)
    ]
    if getattr(a, "time_scale", None) not in (None, 1):
        used.append("--time-scale")
    if a.standby and getattr(a, "clear_state", False):
        used.append("--clear-state")
    if used:
        raise fl.Fail(
            "usage",
            "the warm pool takes a plain launch only; drop {} (or use a normal up)".format(
                ", ".join(used)
            ),
            next="frostline up APP",
        )
    if getattr(a, "no_warm", False):
        raise fl.Fail("usage", "--no-warm goes with a launch, not with up --standby")
    a.standby_idle_s = fl._standby_idle_s(
        getattr(a, "standby_idle", None)
    )  # lab 3 v194 (F5)
    if not getattr(a, "target", None) and not getattr(a, "app", None):
        a.target = (
            "settings"  # the plain UIKit profile: no Metal, no WebKit bridge, scale 3
        )
    a.dev, a.ephemeral, a.variant = (
        True,
        True,
        "standby",
    )  # the device host; no app data until the claim names an app


def _standby_decisions(
    fl: ModuleType,
    L: ModuleType,
    staged_dir: str | Path,
    app_path: str | Path,
    recipe: dict[str, Any],
) -> Record:
    """launch.py's own per-app rules (never copies of them) for one staged app dir: what a standby must already have"""
    probe = Path(staged_dir)
    out = {
        "services": L.app_services_need(str(probe)),
        "bridge": L.app_links_webkit(str(probe))
        or L.app_links_webkit(
            str(probe),
            (b"/SafariServices.framework/", b"/AuthenticationServices.framework/"),
        ),
        "tcc": L.app_tcc_prompt_need(str(probe), set(), True, None),
        "scale": L.screen_scale_auto(Path(app_path))[0],
    }
    try:
        out["metal"] = bool(
            L.flutter_metal_auto(
                str(probe), L.expand(recipe) if hasattr(L, "expand") else recipe
            ).get("on")
        )
    except Exception:  # noqa: BLE001 - unknown: refuse below rather than guess
        out["metal"] = None
    return out


def _standby_rules_key(fl: ModuleType) -> str:
    """lab 3 v196: what the standby decisions depend on besides the staged app: launch.py's rules and the recipe"""
    h = hashlib.sha256()
    for f in (fl.CANON / "runner" / "launch.py", fl.CANON / "core.json"):
        h.update(f.read_bytes() + b"\0")
    return h.hexdigest()


def _standby_profile_decisions(fl: ModuleType, app: dict[str, Any]) -> Record | None:
    """lab 3 v196: the standby's own decisions, worked out once at `up --standby` (the claim reused them while the staged profile
    app and the rules are the same; recomputing them cost 0.10 s of every claim, MEASURED lab 3)"""
    try:
        L = fl._launch_module()
        recipe = json.loads((fl.CANON / "core.json").read_text())
        return {
            "rules": fl._standby_rules_key(),
            "receipt_sha256": app["receipt_sha256"],
            "decisions": fl._standby_decisions(
                L, app["dir"], Path(app["dir"]) / "expanded" / app["app_name"], recipe
            ),
        }
    except Exception:  # noqa: BLE001 - the claim works them out (and reports what fails) as before
        return None


def _standby_refusal(
    fl: ModuleType,
    prof: dict[str, Any],
    want: dict[str, Any],
    learned: dict[str, Any] | None,
) -> str | None:
    """why a standby with decisions PROF cannot run an app with WANT, or None. A need the standby has and the app does not is fine
    (relaunch --app's rule); a need it lacks, another screen scale or an unknown Metal answer is not."""
    for key, name in (
        ("services", "the optional services"),
        ("bridge", "the WebKit / view-service bridge"),
        ("tcc", "the genuine tccd (permission prompts)"),
    ):
        if want.get(key) and not prof.get(key):
            return f"the app needs {name} ({want[key]}) and this standby started without it"
    if want.get("metal") is None or prof.get("metal") is None:
        return "the Metal rule could not be read for the standby or the app"
    if want["metal"] and not prof["metal"]:
        return "the app needs the Metal renderer and this standby started without it"
    if want.get("scale") != prof.get("scale"):
        return "the app draws at scale {} and this standby runs scale {}".format(
            want.get("scale"), prof.get("scale")
        )
    if learned and learned.get("state") in ("pending", "on"):
        return "this app has learned services ({}); start it with a normal up".format(
            learned.get("state")
        )
    return None


def _standby_lock(fl: ModuleType, dv: str, target: str | Path) -> int:
    """lab 3 v194 (F2): the device's claim lock; a device with no state folder has no standby (never a raw traceback)"""
    try:
        return os.open(fl.STATE / "standby-claim.lock", os.O_RDWR | os.O_CREAT, 0o600)
    except (FileNotFoundError, NotADirectoryError):
        raise fl.Fail(
            "no-session",
            f"this device has no standby (no device state at {fl.STATE})",
            next=f"frostline {dv}up --standby   (or a normal: frostline {dv}up {target})",
        ) from None


def _standby_variant_refused(fl: ModuleType, a: argparse.Namespace) -> None:
    """lab 3 v194 (F3): the standby variant token only through up --standby; a plain up with it would boot a runner that waits
    for a claim no supervisor serves"""
    if not getattr(a, "standby", False) and "standby" in re.split(
        r"[+,]", getattr(a, "variant", None) or ""
    ):
        raise fl.Fail(
            "usage",
            "the standby variant is set by `up --standby`, not --variant",
            next="frostline up --standby",
        )
    if (
        not getattr(a, "standby", False)
        and getattr(a, "standby_idle", None) is not None
    ):
        raise fl.Fail("usage", "--standby-idle goes with up --standby")


STANDBY_IDLE_DEFAULT_MIN = 30.0  # lab 3 v194 (F5): an unclaimed standby ends after this long (0 = at the session bound)


def _standby_idle_s(fl: ModuleType, raw: str | None) -> float:
    """--standby-idle MINUTES: seconds, 0 for none"""
    if raw is None:
        return STANDBY_IDLE_DEFAULT_MIN * 60
    try:
        v = float(raw)
    except ValueError:
        raise fl.Fail(
            "usage",
            "--standby-idle takes minutes (for example 30, or 0 for the session bound)",
        ) from None
    if v != v or v < 0:
        raise fl.Fail("usage", "--standby-idle takes minutes >= 0")
    return v * 60


def _standby_expire(
    fl: ModuleType,
    s: dict[str, Any],
    own: Path | None,
    update: Callable[..., None],
    why: str = "idle expiry",
) -> bool | None:
    """lab 3 v194 (F5): end an unclaimed standby at its idle expiry (lab 3 v197: or under memory pressure, WHY). Under the claim lock: a claim either flipped the session
    first (nothing to do) or is refused after this (state ending). The runner's standby wait ends on CONTROL/standby.expire."""
    fd = os.open(fl.STATE / "standby-claim.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:  # lab 3 v198 (REVIEW-1266 P2-10): a claimant holds it: the claim goes first, try again later (None)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None
        cur = fl.read_session() or {}
        states = ("standby",) + (
            STANDBY_BOOTING if why.startswith(("memory", "host")) else ()
        )  # pressure, capacity: booting too
        if (
            cur.get("id") != s.get("id")
            or cur.get("state") not in states
            or (cur.get("standby") or {}).get("claimed_at")
        ):
            return False
        update(
            state="stopping",
            reason="standby " + why,
            standby=dict(
                cur.get("standby") or {}, expired_at=time.time(), expired_why=why
            ),
        )
        if own is not None:
            try:
                cfd, _ = fl.control_dir(own)
                try:
                    fl.control_write(
                        cfd, "standby.expire", {"t": time.time(), "why": why}
                    )
                finally:
                    os.close(cfd)
            except (fl.Fail, OSError):
                pass  # The supervisor still stops the expired run.
        return True
    finally:
        os.close(fd)


def _supervise_standby(
    fl: ModuleType,
    s: dict[str, Any],
    proc: subprocess.Popen[bytes],
    stop_file: Path,
    update: Callable[..., None],
) -> bool:
    """the supervisor's standby phase: state standby once the runner wrote CONTROL/standby.ready; True once the runner took the
    claim (CONTROL/frostline-claim.taken), False on down, the end of run.sh or the bound. Waits on inotify, not a timer.
    lab 3 v194: when the standby ends without a claim (idle expiry, or its launch ended), the run is stopped as `down` stops it
    (stop_run): run.sh's lifetime is its frame monitor's bound, so it would otherwise wait out the whole session bound."""
    import frostline_watch as W

    ctl, watch, ready, expire_at, expired = None, None, False, None, None
    idle_s = float((s.get("standby") or {}).get("idle_s") or 0)
    bound = time.time() + float(s.get("app_seconds") or 600) + 60
    try:
        while time.time() < bound and proc.poll() is None and not stop_file.exists():
            current = s
            if ctl is None:
                own = fl.own_app_run(fl.read_session() or s)
                if own is not None and (fl.R / "control" / own.name).is_dir():
                    ctl = fl.R / "control" / own.name
                    watch = W.PathWatch(
                        [
                            (ctl, W.IN_CREATE | W.IN_MOVED_TO),
                            (stop_file.parent, W.IN_CREATE | W.IN_MOVED_TO),
                            (stop_file.parent.parent, W.IN_MOVED_TO),
                        ]
                    )  # lab 3 v198: devices/pool-reclaim.json
                    update(app_run=str(own))
            if ready:
                current = fl.read_session() or s
                fl._claim_bound_check(current, stop_file, update)
                if stop_file.exists():
                    return False
            done = fl.launch_controller_done(Path(s["run"]))
            # an expired standby is stopped 2 s after its marker (the runner itself lives on until its DNS-SD bound)
            if done is not None or (expired is not None and time.time() - expired > 2):
                if (
                    expired is None
                ):  # the launch unit's worker ended (a refused runner, a dead device): stop
                    update(
                        runner_error=done,
                        reason="the standby launch ended before it was ready",
                    )
                fl.stop_run(s, proc)  # lab 3 v194: now, not at the monitor's bound
                return False
            if ctl is not None:
                if (ctl / "frostline-claim.taken").exists():
                    return True
                if not ready and (ctl / "standby.ready").is_file():
                    ready = True
                    try:
                        info = json.loads((ctl / "standby.ready").read_text())
                    except (OSError, ValueError):
                        info = {}
                    cur = fl.read_session() or s
                    update(
                        state="standby",
                        standby=dict(
                            cur.get("standby") or {},
                            ready_at=time.time(),
                            ready_s=round(time.time() - s["t_up"], 2),
                            device_host_processes=info.get("processes"),
                        ),
                    )
                    expire_at = time.time() + idle_s if idle_s > 0 else None
                pressure = None
                if (
                    expired is None
                ):  # lab 3 v197: an unclaimed standby yields its memory under pressure (v198: booting too)
                    ok, mem = fl._pool_memory(0.0)
                    pressure = None if ok else mem["why"]
                    if pressure is None and fl._pool_should_yield(
                        fl.read_session() or s
                    ):  # lab 3 v198 (P1-1): the host needs the slot
                        pressure = "host capacity (the box is full)"
                if (
                    expire_at is not None and time.time() >= expire_at
                ) or pressure:  # lab 3 v194 (F5)
                    got = fl._standby_expire(
                        s,
                        fl.own_app_run(fl.read_session() or s),
                        update,
                        *((pressure,) if pressure else ()),
                    )
                    if got:
                        expire_at = None
                        expired = time.time()  # the runner's standby wait ends on CONTROL/standby.expire; the run is stopped next
                        continue
                    if got is False:
                        expire_at = None  # claimed or ended; None: a claimant held the lock, so this is tried again
            if watch is not None:
                watch.drain()
                due = expired + 2 if expired is not None else expire_at
                if ready:
                    due = fl._session_bound_end(current, due or time.time() + 5)
                watch.wait(
                    armed_timeout=5.0
                    if due is None
                    else max(0.05, min(5.0, due - time.time()))
                )
            else:
                time.sleep(0.25)
    finally:
        if watch is not None:
            watch.close()
    return False


def _process_age_s(fl: ModuleType) -> float | None:
    """seconds since this process was exec'd (kernel start time; None where /proc has none)"""
    try:
        start = int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
        return round(
            time.clock_gettime(time.CLOCK_BOOTTIME) - start / os.sysconf("SC_CLK_TCK"),
            3,
        )
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def _up_warm(fl: ModuleType, a: argparse.Namespace) -> Record:
    """`up APP` on a device with a free standby: claim it for APP (see the warm-pool notes above; _pool_up decides)"""
    t0 = time.time()
    cli = {
        "process_s": fl._process_age_s()
    }  # lab 3 v196: where the CLI's part of a claim goes, in s since t0

    def stage(name: str) -> None:
        cli[name] = round(time.time() - t0, 3)

    if getattr(a, "target", None):
        hit = fl._resolve_caller_app(a, a.target)
        if not hit:
            raise fl.Fail(
                "not-found",
                f"no app called {a.target!r}",
                apps=[x["name"] for x in fl.H.list_apps(fl.CFG)],
            )
        app = hit
    elif getattr(a, "app", None):
        app = fl._checked_member_app_path(a, a.app)
    else:
        raise fl.Fail("usage", "a claim needs the app: frostline up APP")
    if not (Path(app) / "Info.plist").is_file():
        raise fl.Fail("usage", f"{app} is not a .app directory (with Info.plist)")
    dv = f"--device {fl.DEVICE} " if fl.DEVICE else ""
    lock_fd = fl._standby_lock(dv, getattr(a, "target", None) or app)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise fl.Fail(
                "busy", "another claim of this device's standby is in progress"
            ) from None
        s = fl.read_session() or {}
        if (
            fl.STATE / ("stop-" + str(s.get("id")))
        ).exists():  # REVIEW-1286 F2: a down asked for this standby before the claim began
            raise fl.Fail(
                "no-session",
                "the standby on this device is being stopped (a down asked for it first): it cannot be claimed",
                state="stopping",
                next="frostline {}up --standby   (or a normal: frostline {}up {})".format(
                    dv, dv, getattr(a, "target", None) or app
                ),
            )
        expect = getattr(a, "_pool_expect", None)
        if (
            expect is not None and s.get("id") != expect
        ):  # lab 3 v198 (REVIEW-1266 P2-6): the record _pool_up matched, or none
            raise fl.Fail(
                "no-session",
                "the standby this up matched was replaced ({}, now {})".format(
                    expect, s.get("id")
                ),
            )
        if expect is not None:
            changed = fl._warm_mismatch(a, s) or fl._warm_app_settings_why(
                a
            )  # recheck the record under the claim lock
            if changed:
                raise fl.Fail("unsupported", changed)
        if (
            s.get("dev_overlay")
            or not s.get("standby")
            or s.get("state") != "standby"
            or not fl.supervisor_alive(s)
            or s["standby"].get("claimed_at")
        ):
            raise fl.Fail(
                "no-session",
                "this device has no free standby (state {})".format(s.get("state")),
                state=s.get("state"),
                next="frostline {}up --standby   (or a normal: frostline {}up {})".format(
                    dv, dv, getattr(a, "target", None) or app
                ),
            )
        run = Path(s["run"])
        if (
            fl.launch_controller_done(run) is not None
        ):  # lifecycle N4: its launch ended; a request would be answered by the timeout
            raise fl.Fail(
                "no-session",
                "this device's standby launch has ended",
                state=s.get("state"),
                next="frostline {}up --standby   (or a normal: frostline {}up {})".format(
                    dv, dv, getattr(a, "target", None) or app
                ),
            )
        launch_t = fl.phases(run / "run").get("launch-start") or s["t_up"]
        left = launch_t + float(s["app_seconds"]) - time.time()
        if left < fl.RELAUNCH_MIN_REMAINING_S:
            raise fl.Fail(
                "session",
                f"the standby ends in {left:.0f} s, too soon to claim",
                next=f"frostline {dv}down",
            )
        own = fl.own_app_run(s)
        if own is None:
            raise fl.Fail("no-session", "the standby names no app run yet")
        stage("session_checked")
        d, digest, rc = fl.stage_app(app)
        stage("app_staged")
        rules = fl._standby_rules_key()
        kept = s["standby"].get("profile_decisions") or {}
        if (
            kept.get("rules") == rules
            and kept.get("receipt_sha256") == s["app"].get("receipt_sha256")
            and kept.get("decisions")
        ):
            prof = kept["decisions"]
        else:  # a standby from before the rule change (or one whose decisions failed at up): worked out now, as before
            prof = fl._standby_decisions(
                fl._launch_module(),
                s["app"]["dir"],
                Path(s["app"]["dir"]) / "expanded" / s["app"]["app_name"],
                json.loads((fl.CANON / "core.json").read_text()),
            )
        stage("profile_decisions")
        if digest == s["app"].get(
            "receipt_sha256"
        ):  # the claimed app is the standby's own staged app: same rules, same bytes
            want = dict(prof)
        else:
            want = fl._standby_decisions(
                fl._launch_module(),
                d,
                Path(d) / "expanded" / rc["app_name"],
                json.loads((fl.CANON / "core.json").read_text()),
            )
        stage("app_decisions")
        why = fl._standby_refusal(prof, want, fl._learned_all().get(rc["bundle_id"]))
        stage("compatibility")
        if why:
            raise fl.Fail(
                "unsupported",
                "this standby cannot run {}: {}".format(rc["app_name"], why),
                standby=prof,
                app_needs=want,
                next="frostline {}up {}   (a normal launch), or a standby with this app's decisions: frostline {}up --standby {}".format(
                    dv,
                    getattr(a, "target", None) or app,
                    dv,
                    getattr(a, "target", None) or app,
                ),
            )
        store, app_data = None, None
        if os.environ.get("FROSTLINE_APP_DATA", "") != "off" and not getattr(
            a, "ephemeral", False
        ):
            store = fl.app_data_store(rc["bundle_id"])
        if (
            store is not None
        ):  # as `up`: the app's own saved home on this device, one live session per home
            took = fl.app_data_holder(store, s.get("id"), rc["bundle_id"], None)
            app_data = {
                "store": str(store),
                "device": fl.app_data_device(),
                "clear_state": bool(getattr(a, "clear_state", False)),
            }
            if took and took.get("ended"):
                app_data["took_over"] = took
            if getattr(a, "clear_state", False):
                app_data.update(
                    fl.app_data_clear(
                        store,
                        keychain=fl._clear_keychain(a),
                        force=bool(getattr(a, "force", False)),
                    )
                )
        stage("app_data")
        info = fl.H.app_info(app) or {}
        stage("app_info")
        cur = fl.read_session() or {}
        if (
            cur.get("id") != s["id"]
            or cur.get("state") != "standby"
            or (cur.get("standby") or {}).get("claimed_at")
            or (fl.STATE / ("stop-" + s["id"])).exists()
        ):
            raise fl.Fail("no-session", "the standby is no longer free")
        sb = dict(
            cur.get("standby") or {},
            claimed_at=t0,
            claim_app=str(Path(app).resolve()),
            claim_bundle_id=rc["bundle_id"],
            standby_t_up=cur.get("t_up"),
            decisions=prof,
            app_needs=want,
            claim_bound_end=t0
            + 60
            * float(
                getattr(a, "minutes", None) or 23
            ),  # lab 3 v197: the claim's own --minutes
            claim_ui_timeout=float(a.ui_timeout)
            if getattr(a, "ui_timeout", None) is not None
            else fl.DEFAULT_UI_TIMEOUT,
        )  # v198 (P2-9)
        cfd, _ctl = fl.control_dir(
            own
        )  # lab 3 v194 (F1): before the session flips, so a missing folder leaves the standby free
        before = {k: cur.get(k) for k in ("state", "standby", "app_data", "app")}
        cur.update(
            state="launching",
            standby=sb,
            app_data=app_data,  # t_up stays: the run was created at the standby's up
            app={
                "display": info.get("display"),
                "source": str(Path(app).resolve()),
                "dir": str(d),
                "receipt_sha256": digest,
                "bundle_id": rc["bundle_id"],
                "executable": rc["executable"],
                "app_name": rc["app_name"],
                "version": rc.get("version"),
                "embedded_js_bundle": rc["embedded_js_bundle"],
                "metro": False,
                "metro_url": None,
                "metro_bundle_sha256": None,
            },
        )
        try:
            # lab 3 v198 (REVIEW-1266 P2-6): only over the free standby record read above; a refused write publishes nothing
            if not fl.write_session(
                cur,
                fields=("state", "standby", "app_data", "app"),
                expect={"state": "standby"},
            ):
                raise fl.Fail("no-session", "the standby is no longer free")
            fl.control_write(
                cfd,
                "frostline-claim.req",
                {
                    "t": t0,
                    "app": str(Path(d) / "expanded" / rc["app_name"]),
                    "app_dir": str(d),
                    "receipt_sha256": digest,
                    "app_data_store": str(store) if store else None,
                    "clear_state": bool(getattr(a, "clear_state", False)),
                    "claim_bound_end": sb["claim_bound_end"],
                },
            )
        except BaseException:
            # The runner takes the request with one rename. Check the source before the destination.
            unpublished = False
            with contextlib.suppress(OSError):
                unpublished = (
                    not (_ctl / "frostline-claim.req").exists()
                    and not (_ctl / "frostline-claim.taken").exists()
                    and os.path.samestat(os.fstat(cfd), _ctl.stat())
                )
            if unpublished:
                back = fl.read_session() or {}
                if back.get("id") == cur.get("id") and back.get("state") == "launching":
                    back.update(before)
                    # lifecycle N2: only over the launching record this claim wrote (the supervisor may have ended it since)
                    fl.write_session(
                        back, fields=tuple(before), expect={"state": "launching"}
                    )
            raise
        finally:
            os.close(cfd)
    finally:
        os.close(lock_fd)
    staged_s = round(time.time() - t0, 3)
    cli["request_published"] = staged_s
    if getattr(
        a, "no_wait", False
    ):  # lab 3 v197: as a plain `up --no-wait`: return once the launch is asked for
        return {
            "ok": True,
            "session": s["id"],
            "state": "launching",
            "run": s.get("run"),
            "device": fl.DEVICE,
            "claim": {"staged_s": staged_s, "cli_s": cli},
        }
    sid = s["id"]
    # lab 3 v198 (REVIEW-1266 P2-9): one host timeout for the whole up (boot wait and staging included), not a fresh one here
    deadline = getattr(a, "_t_begin", t0) + (
        float(a.timeout) if a.timeout is not None else fl.DEFAULT_UP_TIMEOUT
    )
    taken = None
    while time.time() < deadline:
        s = fl.read_session() or {}
        if (
            s.get("id") != sid
        ):  # lab 3 v198 (P2-6): a successor is never this claim's result
            break
        if taken is None and (_ctl / "frostline-claim.taken").exists():
            taken = round(time.time() - t0, 3)
        if s.get("state") in ("ready", "failed", "ended") or not fl.supervisor_alive(s):
            break
        time.sleep(0.05 if s.get("state") == "first-ui" else 0.1)
    s = fl.read_session() or {}
    if s.get("id") != sid:
        raise fl.Fail(
            "launch-failed",
            "the claimed session was replaced before it was ready",
            session=sid,
            device=fl.DEVICE,
        )
    boot = s.get("boot") or {}
    off = t0 - (
        s.get("t_up") or t0
    )  # boot times count from the standby's up; the claim's from t0

    def since_claim(v: object) -> float | None:
        return round(v - off, 2) if isinstance(v, (int, float)) else None

    out = {
        "ok": s.get("state") == "ready" and s.get("ui") is not False,
        "session": s.get("id"),
        "state": s.get("state"),
        "run": s.get("run"),
        "device": fl.DEVICE,
        "up_s": round(time.time() - t0, 2),
        "claim": {
            "staged_s": staged_s,
            "request_taken_s": taken,
            "first_frame_s": since_claim(boot.get("first_frame")),
            "home_s": since_claim(boot.get("home_ready")),
            "ready_s": round(s["ready_at"] - t0, 2) if s.get("ready_at") else None,
            "cli_s": cli,
            "milestones_s": {
                k: since_claim(v) for k, v in (boot.get("milestones") or {}).items()
            },
        },
        "boot": boot,
        "app": s.get("app"),
        "ready_by": s.get("ready_by"),
        "app_data": s.get("app_data"),
        "standby": s.get("standby"),
        "kind": "warm-pool claim (the standby's darlingserver and device host kept; generation 1 started for this app)",
    }
    if not out["ok"]:
        why = (
            s.get("runner_error")
            or s.get("reason_ui")
            or s.get("reason")
            or "see frostline status"
        )
        if s.get(
            "stop_by"
        ):  # REVIEW-1286 F9: a claim ended by a stop says who asked for it
            out["stopped_by"] = fl.stop_by_brief(s["stop_by"])
        extra = {
            k: v for k, v in out.items() if k not in ("kind", "ok")
        }  # lab 3 v194: fl.Fail's own first argument is `kind`
        raise fl.Fail(
            "launch-failed"
            if s.get("state") in ("failed", "ended", "ready")
            else "timeout",
            "the claimed app did not get ready ({}): {}".format(
                s.get("state"), str(why)[-300:]
            ),
            **extra,
        )
    return out


# lab 3 v197: the warm pool manager. Every `up` on a named device takes that device's
# standby when one is ready and the launch settings match, with no flag; otherwise it discards the standby and launches plain
# (`up --no-warm` forces plain). After an eligible `down`, a short-lived refill (`frostline _supervise TOKEN --pool-refill`, spawned detached by
# `down`) boots a new standby on the same device for the app that just ran, when the host's pool has room (N standbys per host,
# /etc/frostline/warm-pool or FROSTLINE_WARM_POOL = "N [IDLE_MIN]", 0 = off) and memory to spare. A standby belongs to its
# device name (its trust roots, identifierForVendor seed and owner are fixed at boot), so it is never handed to another device
# or another member. Each standby's supervisor stays its owner (lifecycle ruling): it expires it when idle or under memory
# pressure; the pool manager only boots standbys through `up --standby` and stops them through the standby stop path.
WARM_POOL_DEFAULT = (
    1,
    10.0,
)  # standbys per host, idle minutes of an unclaimed pool standby
WARM_POOL_CLAIM_MINUTES = 60  # the longest --minutes a claim serves: a pool standby boots for its idle time plus this
STANDBY_COST_GB = 1.1  # lab 3 v197 MEASURED: one idle standby's PSS with its runner and supervisor (FROM-lab3-v197.md)
POOL_PSI_REFILL = 1.0  # PSI memory "some avg10" (%) from which no refill starts
POOL_PSI_EXPIRE = 5.0  # ... from which an unclaimed standby ends itself (lab 2 t177: 8-13 % avg60 = first frame 19-56 s)
POOL_LOCK_WAIT_S = 30.0
POOL_REQUEST_TTL_S = 120.0  # lab 3 v198 (REVIEW-1266 P2-8): a refill request older than this (or from another boot) boots nothing
WARM_POOL_FILE = Path("/etc/frostline/warm-pool")
WARM_POOL_IDLE_MAX_MIN = (
    1440 - WARM_POOL_CLAIM_MINUTES
)  # a refill's --minutes (idle + claim) stays within up's 1440
STANDBY_BOOTING = (
    "booting",
    "launching",
)  # an unclaimed standby before ready: `up` writes booting, the supervisor launching
# every `up` option by what it means for a claim (test_warm_pool_auto fails when an option is in none or two of these)
WARM_PLAIN_ONLY = (
    "name",
    "metro",
    "metro_url",
    "metro_bundle_sha256",
    "app_arg",
    "secrets",
    "secret_env",
    "take_over_data",
    "from_device",
    "from_limit_mib",
    "exec_host",
    "idle",
    "xct",
    "doctor",
    "dev",
    "sigtrace",
    "framestats",
    "cpus",
    "slots",
    "deadline",
    "dev_overlay",
    "fixture_route",
    "project_origin",
)
WARM_DEFAULT_ONLY = (
    "variant",
    "profile",
    "time_scale",
    "frame_rate",
    "scale",
    "appearance",
    "language",
    "locale",
    "timezone",
    "location",
    "status_bar_941",
    "status_bar_time",
    "auto_allow_alerts",
    "reduce_motion",
    "non_blinking_cursor",
    "autocorrect",
    "prediction",
    "device_type",
    "posture",
)
WARM_CLAIM_OK = (
    "target",
    "app",
    "minutes",
    "timeout",
    "ui_timeout",
    "no_wait",
    "clear_state",
    "keychain",
    "keep_keychain",
    "force",
    "ephemeral",
    "no_warm",
    "no_recipe",
    "standby",
    "standby_idle",
    "help",
)
# environment that changes no launch (who calls, how the CLI prints, the pool's own knobs)
WARM_ENV_IGNORED = (
    "FROSTLINE_CALLER",
    "FROSTLINE_DEVICE",
    "FROSTLINE_NO_PROGRESS",
    "FROSTLINE_WARM_POOL",
    "FROSTLINE_OUTPUT",
    "FROSTLINE_LOCK_FD",
    "FROSTLINE_POOL_REFILL",
)


def warm_pool_file_read(fl: ModuleType) -> tuple[str | None, str | None]:
    """(text, None), (None, None) when there is no policy file, or (None, why) when one is there but cannot be trusted or read
    (lab 3 v198, REVIEW-1266 P2-11: a regular file owned by root or this service, writable by no one else)"""
    import stat as st_

    try:
        st = os.lstat(WARM_POOL_FILE)
    except FileNotFoundError:
        return None, None
    except OSError as error:
        return None, f"cannot read {WARM_POOL_FILE} ({error.strerror})"
    if not st_.S_ISREG(st.st_mode):
        return None, f"{WARM_POOL_FILE} is not a regular file"
    if st.st_mode & 0o022:
        return (
            None,
            f"{WARM_POOL_FILE} is writable by group or others (mode {st.st_mode & 0o777:03o})",
        )
    if st.st_uid not in (0, os.geteuid()):
        return (
            None,
            f"{WARM_POOL_FILE} belongs to uid {st.st_uid}, not root or this service",
        )
    try:
        return WARM_POOL_FILE.read_text(), None
    except OSError as error:
        return None, f"cannot read {WARM_POOL_FILE} ({error.strerror})"


def warm_pool_config(fl: ModuleType) -> Record:
    """the pool size per host and an unclaimed pool standby's idle minutes. A policy that is there but unusable turns the pool off
    and says why (error); only a missing one is the default."""
    raw, src = os.environ.get("FROSTLINE_WARM_POOL"), "FROSTLINE_WARM_POOL"
    off = {"size": 0, "idle_min": WARM_POOL_DEFAULT[1]}
    if raw is None:
        src = str(WARM_POOL_FILE)
        raw, err = fl.warm_pool_file_read()
        if err:
            return dict(off, **{"from": src, "error": err + ": the pool is off"})
        if raw is None:
            return {
                "size": WARM_POOL_DEFAULT[0],
                "idle_min": WARM_POOL_DEFAULT[1],
                "from": "default",
            }
    bits = raw.replace(",", " ").split()
    try:
        if not 1 <= len(bits) <= 2:
            raise ValueError(raw)
        size = int(bits[0])
        idle = float(bits[1]) if len(bits) > 1 else WARM_POOL_DEFAULT[1]
        if (
            size < 0
            or not math.isfinite(idle)
            or not 0 < idle <= WARM_POOL_IDLE_MAX_MIN
        ):
            raise ValueError(raw)
    except (ValueError, IndexError):
        return dict(
            off,
            **{
                "from": src,
                "error": f'unusable {raw.strip()[:40]!r} (want "N [IDLE_MIN]", N >= 0, 0 < IDLE_MIN <= {WARM_POOL_IDLE_MAX_MIN}): the pool is off',
            },
        )
    return {"size": min(size, fl.DEVICE_MAX), "idle_min": idle, "from": src}


def _warm_kit_id(fl: ModuleType) -> str:
    """the kit a standby booted from: its manifest (runtime and every kit file) and the launch's own sources"""
    h = hashlib.sha256()
    # lab 3 v198 (REVIEW-1266 P2-5): and machine.json, the runtime and derived receipts this machine binds the kit to
    for f in (
        fl.CANON.parent / "KIT-MANIFEST.sha256",
        fl.RECIPE,
        fl.CANON / "runner" / "launch.py",
        fl.CANON / "runner" / "run.py",
        fl.CANON / "runner" / "run.sh",
        fl.CANON / "tools" / "frostline.py",
        fl.R / "machine.json",
    ):
        try:
            h.update(f.read_bytes())
        except OSError:
            h.update(b"-")
        h.update(b"\0")
    return h.hexdigest()[:20]


def _device_trust_roots(fl: ModuleType) -> Path | None:
    """this device's registered trust roots folder (the one the runner seeds the device's trust store from), or None"""
    import trust_roots as trm

    try:
        return trm.device_roots(fl.R, fl.DEVICE)
    except ValueError:
        return None


def _warm_trust_digest(fl: ModuleType) -> str:
    """lab 3 v198 (REVIEW-1266 P1-2): the device's trust roots as the runner reads them at boot (names and bytes)"""
    d = fl._device_trust_roots()
    h = hashlib.sha256()
    try:
        for f in sorted(d.glob("*.der")) if d is not None and d.is_dir() else ():
            h.update(f.name.encode() + b"\0" + f.read_bytes() + b"\0")
    except OSError:
        return "unreadable"
    return h.hexdigest()[:20]


def _warm_env_settings(fl: ModuleType) -> Record:
    """what a launch takes from the host rather than from up's options: the kit, every FROSTLINE_* knob in the environment, the
    device's trust roots and the time zone a device takes when --timezone is not given (lab 3 v198, REVIEW-1266 P1-2)"""
    env = {
        k: v
        for k, v in os.environ.items()
        if k.startswith("FROSTLINE_") and k not in WARM_ENV_IGNORED
    }
    return {
        "kit": fl._warm_kit_id(),
        "env": hashlib.sha256(json.dumps(sorted(env.items())).encode()).hexdigest()[
            :20
        ],
        "env_keys": sorted(env),
        "trust": fl._warm_trust_digest(),
        "tz": fl.host_timezone(),
    }


def _warm_given(fl: ModuleType, a: argparse.Namespace, dest: str) -> bool:
    v = getattr(a, dest, None)
    if dest == "time_scale":
        return v not in (None, 1)
    return v not in (None, False, [], "", 0)


def _warm_mismatch(
    fl: ModuleType, a: argparse.Namespace, s: dict[str, Any], now: float | None = None
) -> str | None:
    """why device's standby S cannot serve this `up`, or None. Only what the CLI sees before it publishes a claim; the app's own
    launch decisions are _standby_refusal's (in _up_warm)."""
    sb = s.get("standby") or {}
    if getattr(a, "no_warm", False):
        return "--no-warm"
    for dest in WARM_PLAIN_ONLY:
        if fl._warm_given(a, dest):
            return "--{} needs a plain launch".format(dest.replace("_", "-"))
    for dest in WARM_DEFAULT_ONLY:
        if fl._warm_given(a, dest):
            return "--{} differs from the standby (booted with the defaults)".format(
                dest.replace("_", "-")
            )
    if not (getattr(a, "target", None) or getattr(a, "app", None)):
        return "no app named"
    minutes = getattr(a, "minutes", None) or 23
    if minutes > WARM_POOL_CLAIM_MINUTES:
        return f"--minutes {minutes} is longer than a claim serves ({WARM_POOL_CLAIM_MINUTES})"
    have = sb.get("settings") or {}
    want = fl._warm_env_settings()
    if have.get("kit") != want["kit"]:
        return "the kit changed since the standby booted"
    if have.get("env") != want["env"]:
        diff = sorted(set(have.get("env_keys") or ()) ^ set(want["env_keys"]))
        return "the launch environment differs from the standby's (%s)" % (
            ", ".join(diff[:4]) or "a FROSTLINE_* value"
        )
    if want["trust"] == "unreadable" or have.get("trust") != want["trust"]:
        return "the device's trust roots changed since the standby booted"
    if have.get("tz") != want["tz"]:
        return "the time zone differs from the standby's ({}, now {})".format(
            have.get("tz") or "UTC", want["tz"] or "UTC"
        )
    if (
        "given" not in sb
    ):  # lab 3 v198 (REVIEW-1266 P2-5): what the standby itself was booted with
        return "the standby records no launch options (booted by an older kit)"
    if sb["given"]:
        return "the standby was booted with --{}".format(
            str(sb["given"][0]).replace("_", "-")
        )
    left = (s.get("t_up") or 0) + float(s.get("app_seconds") or 0) - time.time()
    if (
        left < 60 * minutes
    ):  # lab 3 v198 (REVIEW-1266 P2-9): the claim must fit in what the standby has left
        return f"the standby has {max(0.0, left) / 60:.0f} min left, the claim asks for {minutes}"
    if fl.MULTI and sb.get("owner") != fl.CALLER:
        return "the standby was booted for another member"
    if sb.get("claimed_at"):
        return "the standby was already claimed"
    return None


def _pool_lock(fl: ModuleType, path: Path, timeout: float) -> int | None:
    """an flock on PATH (blocking up to TIMEOUT s; 0 = try once); the fd, or None when it is held"""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fl._launch_lock(fd, fcntl.LOCK_EX, timeout=timeout)
    except OSError:
        os.close(fd)
        return None
    return fd


def _pool_request_path(fl: ModuleType) -> Path:
    return fl.STATE / "pool-refill.json"


def _pool_cancel_request(fl: ModuleType) -> None:
    """an up or a down on this device ends any refill a previous down asked for (the refill re-reads the request under the lock)"""
    with contextlib.suppress(OSError):
        fl._pool_request_path().unlink()


def _pool_epoch(fl: ModuleType, bump: bool = False, state: Path | None = None) -> int:
    """STATE/pool-epoch: how many ups began on this device (read or bumped under the device's pool lock). A down asks for a refill
    only if no up began since it read the device (canon/stack/lifecycle/pool.py found the race: a down finishing after an up
    found the device empty asked for a standby, which then held the device and the up was refused busy)."""
    state = fl.STATE if state is None else Path(state)
    p = state / "pool-epoch"
    try:
        n = int(p.read_text().strip() or 0)
    except (OSError, ValueError):
        n = 0
    if bump:
        n += 1
        tmp = state / f".pool-epoch.{os.getpid()}"
        tmp.write_text(str(n))
        os.replace(tmp, p)
    return n


def _standby_stop(fl: ModuleType, state_dir: Path, s: dict[str, Any], why: str) -> bool:
    """stop an unclaimed standby as `down` stops one (teardown in CONTROL, then the stop marker), under its claim lock. False when
    a claim took it first (then it is a normal session and is left alone). Only this device's own up/down call it (lab 3 v198:
    capacity no longer stops other devices' standbys; they yield themselves, _pool_should_yield)."""
    lock = os.open(
        Path(state_dir) / "standby-claim.lock", os.O_RDWR | os.O_CREAT, 0o600
    )
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            cur = json.loads((Path(state_dir) / "session.json").read_text())
        except (OSError, ValueError):
            return False
        if cur.get("id") != s.get("id") or cur.get("state") in ("ended", "failed"):
            return False
        standby = cur.get("standby") or {}
        if standby.get("claimed_at") or (
            fl.MULTI and standby.get("owner") != fl.CALLER
        ):
            return False
        own = fl.own_app_run(cur)
        if own is not None:
            try:
                cfd, _ = fl.control_dir(own)
                try:
                    fcntl.flock(cfd, fcntl.LOCK_EX)
                    fl.control_write(cfd, "teardown", {"t": time.time(), "why": why})
                finally:
                    os.close(cfd)
            except (fl.Fail, OSError):
                pass  # run.sh also publishes teardown when the supervisor stops it
        (Path(state_dir) / ("stop-" + s["id"])).write_text(str(time.time()))
        return True
    finally:
        os.close(lock)


def _pool_discard(
    fl: ModuleType, s: dict[str, Any], why: str, timeout: float = 30.0
) -> float:
    """end this device's free standby before a plain launch; returns the seconds it took"""
    t = time.time()
    if not fl._standby_stop(fl.STATE, s, "warm pool: " + why):
        return round(
            time.time() - t, 2
        )  # a claim took it first (or it ended): not the pool's to wait for
    deadline = time.time() + timeout
    while time.time() < deadline and fl.supervisor_alive(s):
        time.sleep(0.1)
    cur = fl.read_session() or s
    if cur.get("id") == s.get("id"):
        if cur.get("state") not in (
            "ended",
            "failed",
        ):  # as down: the teardown did not finish in time
            fl.killrun(cur, "KILL")
            cur["state"], cur["ended"] = "ended", time.time()
            fl.write_session(cur, fields=("state", "ended"))
        fl.reap_leftovers(
            cur
        )  # as down (L3-0299): what the teardown left, by exact PID
    return round(time.time() - t, 2)


def _pool_wait_standby(fl: ModuleType, s: dict[str, Any], deadline: float) -> Record:
    """a refill still booting this device's standby: wait for it to be ready (the device is held until it is)"""
    while time.monotonic() < deadline:
        cur = fl.read_session() or {}
        if (
            cur.get("id") != s.get("id")
            or not fl.supervisor_alive(cur)
            or cur.get("state") not in STANDBY_BOOTING + ("standby",)
        ):
            return cur
        if cur.get("state") == "standby":
            return cur
        time.sleep(0.1)
    return fl.read_session() or {}


def _pool_up(fl: ModuleType, a: argparse.Namespace) -> Record | None:
    """`up` on a named device: claim its standby, or say why not and leave the device free for a plain launch. Returns the
    claim's result, or None (plain) with a._warm set."""
    t0 = time.time()
    warm = {"path": "plain", "why": None}
    a._warm = warm
    a._t_begin = getattr(
        a, "_t_begin", t0
    )  # lab 3 v198 (REVIEW-1266 P2-9): the claim's host timeout counts from here, not from its publication
    if not fl.STATE.is_dir():  # a device never used: no standby, no down in progress (the up creates the folder as before)
        warm["why"] = "no standby on this device"
        return None
    fd = fl._pool_lock(
        fl.STATE / "pool.lock", POOL_LOCK_WAIT_S
    )  # a refill holds it from its decision to its session record
    if fd is None:
        warm["why"] = (
            f"the pool lock of this device stayed held for {POOL_LOCK_WAIT_S} s"
        )
        return None
    try:
        s = fl.read_session() or {}
        if fl.MULTI and (
            fl.USERS.read_owner(fl.STATE) not in (None, fl.CALLER)
            or (s.get("standby") and s["standby"].get("owner") != fl.CALLER)
        ):
            warm["why"] = "no standby on this device"
            return None
        fl._pool_epoch(bump=True)
        fl._pool_cancel_request()
    finally:
        os.close(
            fd
        )  # refills start only from a down's request, and this one is gone: nothing else needs excluding
    if not (
        s.get("standby")
        and not (s["standby"] or {}).get("claimed_at")
        and s.get("state") not in ("ended", "failed")
        and fl.supervisor_alive(s)
    ):
        warm["why"] = "no standby on this device"
        return None
    warm["standby_session"] = s.get("id")
    if s.get("state") not in STANDBY_BOOTING + ("standby",):
        why = "the standby is ending ({})".format(
            s.get("state")
        )  # expiry or pressure won: wait for it to end, then plain
    else:
        why = fl._warm_mismatch(a, s) or fl._warm_app_settings_why(a)
    if why is None and s.get("state") in STANDBY_BOOTING:
        if getattr(
            a, "no_wait", False
        ):  # lab 3 v198 (REVIEW-1266 P2-9): --no-wait waits for no boot either
            why = "the standby is still booting (--no-wait does not wait for it)"
        else:
            w0 = time.time()
            timeout = float(getattr(a, "timeout", None) or fl.DEFAULT_UP_TIMEOUT)
            remaining = max(0.0, a._t_begin + timeout - w0)
            s = fl._pool_wait_standby(
                s, time.monotonic() + min(remaining, max(5.0, timeout / 2))
            )
            warm["waited_for_boot_s"] = round(time.time() - w0, 2)
            if s.get("id") != warm["standby_session"]:
                why = "the standby was replaced while booting"
            elif (
                s.get("state") != "standby"
                or (s.get("standby") or {}).get("claimed_at")
                or not fl.supervisor_alive(s)
            ):
                why = "the standby did not get ready ({})".format(s.get("state"))
    if why is None:
        a._pool_expect = warm[
            "standby_session"
        ]  # lab 3 v198 (REVIEW-1266 P2-6): the claim commits only this record
        try:
            out = fl._up_warm(a)
        except fl.Fail as error:
            if (
                error.kind == "busy"
            ):  # lab 3 v198 (P2-6): another up is claiming this standby: busy, never a discard
                error.extra["warm"] = dict(warm, why=str(error))
                raise
            if error.kind not in (
                "unsupported",
                "no-session",
                "session",
            ):  # after publication: the claim's own failure
                error.extra["warm"] = dict(warm, path="warm", why=None)
                raise
            why = f"{error.kind}: {error}"  # refused before publication (expired, incompatible app, too late)
        else:
            warm.update(path="warm", claim_s=round(time.time() - t0, 2))
            out["warm"] = warm
            return out
    warm["why"] = why
    cur = fl.read_session() or {}
    if (
        cur.get("id") == s.get("id")
        and not (cur.get("standby") or {}).get("claimed_at")
        and cur.get("state") not in ("ended", "failed")
        and fl.supervisor_alive(cur)
    ):
        warm["discard_s"] = fl._pool_discard(
            cur, why
        )  # stops it if still free; waits for it to end either way
    return None


def _warm_app_settings_why(fl: ModuleType, a: argparse.Namespace) -> str | None:
    """lab 3 v198 (REVIEW-1266 P2-5): the app's saved launch settings (an added dev-client's Metro) need the plain launch path,
    which reads them; None when it has none"""
    try:
        app = getattr(a, "app", None) or (
            fl._resolve_caller_app(a, a.target) if getattr(a, "target", None) else None
        )
        ls = fl.H.launch_settings(app) if app else {}
    except (fl.Fail, OSError, ValueError):
        return None  # the claim resolves the app itself and says what is wrong
    if (ls or {}).get("metro_url"):
        return "the app was added with Metro ({}): Metro launches are plain".format(
            ls["metro_url"]
        )
    return None


def _pool_psi_some10(fl: ModuleType) -> float | None:
    try:
        for line in Path("/proc/pressure/memory").read_text().splitlines():
            if line.startswith("some "):
                return float(dict(x.split("=") for x in line.split()[1:])["avg10"])
    except (OSError, ValueError, KeyError):
        pass
    return None


def _pool_cgroup_headroom_gb(fl: ModuleType) -> float | None:
    """lab 3 v198 (REVIEW-1266 P2-10): memory.max - memory.current of this process's cgroup (v2) in GB, or None when unlimited"""
    try:
        rel = next(
            line.split("::", 1)[1]
            for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        )
        base = Path("/sys/fs/cgroup") / rel.strip().lstrip("/")
        limit = (base / "memory.max").read_text().strip()
        if limit == "max":
            return None
        return (int(limit) - int((base / "memory.current").read_text())) / float(
            1 << 30
        )
    except (OSError, ValueError, StopIteration):
        return None


def _pool_memory(fl: ModuleType, adding: float = 0.0) -> tuple[bool, Record]:
    """(ok, facts): the host keeps room for a real device (DEVICE_RAM_GB + RAM_RESERVE_GB) after ADDING GB, and no pressure.
    lab 3 v198 (REVIEW-1266 P2-10): a refill (ADDING > 0) also needs a known MemAvailable and room in its own memory cgroup."""
    avail, psi = fl._mem_available_gb(), fl._pool_psi_some10()
    floor = fl.DEVICE_RAM_GB + fl.RAM_RESERVE_GB
    facts = {
        "mem_available_gb": round(avail, 2) if avail is not None else None,
        "psi_some_avg10": psi,
        "floor_gb": floor,
        "standby_cost_gb": adding,
    }
    if adding and avail is None:
        return False, dict(
            facts, why="memory: MemAvailable is unknown, so no standby is started"
        )
    cg = fl._pool_cgroup_headroom_gb() if adding else None
    if cg is not None and cg - adding < fl.DEVICE_RAM_GB:
        return False, dict(
            facts,
            cgroup_headroom_gb=round(cg, 2),
            why=f"memory: the service cgroup has {cg:.1f} GB left, a standby ({adding:.1f} GB) would leave less than {fl.DEVICE_RAM_GB:.1f} GB",
        )
    if avail is not None and avail - adding < floor:
        return False, dict(
            facts,
            why=f"memory: {avail:.1f} GB available, a standby ({adding:.1f} GB) would leave less than {floor:.1f} GB",
        )
    if psi is not None and psi >= (POOL_PSI_REFILL if adding else POOL_PSI_EXPIRE):
        return False, dict(facts, why=f"memory pressure: PSI some avg10 {psi:.1f} %")
    return True, facts


def _pool_standbys(fl: ModuleType) -> list[tuple[str, Record]]:
    """(device, session) of every free standby on this host"""
    out = []
    for p, x in fl.live_sessions():
        d = fl._session_device(p)
        if d and x.get("standby") and not (x["standby"] or {}).get("claimed_at"):
            out.append((d, x))
    return out


def _pool_refill_eligible(
    fl: ModuleType, s: dict[str, Any], out: dict[str, Any]
) -> str | None:
    """a down after which this device gets a standby: a named device's app session that reached its UI and was stopped cleanly"""
    if not fl.DEVICE or fl.DEVICE in (fl.BG_DEVICE, fl.LS_DEVICE) or not out.get("ok"):
        return None
    if s.get("standby") and not (s["standby"] or {}).get("claimed_at"):
        return None  # a standby (stopped by its user, expiry, pressure or the pool) never refills itself
    if (
        not s.get("app")
        or s.get("ui") is False
        or s.get("runner_error")
        or not s.get("ready_at")
    ):
        return None
    if (
        s.get("xct")
        or s.get("exec_host")
        or s.get("doctor")
        or (s.get("app") or {}).get("metro")
        or s.get("time_scale")
    ):
        return None
    # lab 3 v198 (REVIEW-1266 P2-7): the session's staged copy (service-owned, content-addressed), not the caller's input path:
    # a member's input is a per-invocation snapshot that is gone once their up returned
    app = s.get("app") or {}
    if not (app.get("dir") and app.get("app_name")):
        return None
    staged = Path(app["dir"]) / "expanded" / app["app_name"]
    return str(staged) if fl._pool_staged_app(staged) else None


def _pool_staged_app(fl: ModuleType, path: str | Path) -> bool:
    """PATH is an app staged by this host (under APPS, no link on the way) with its Info.plist"""
    try:
        p = Path(path)
        real = p.resolve(strict=True)
        root = Path(fl.APPS).resolve()
    except (OSError, RuntimeError):
        return False
    return (
        real == p.absolute()
        and root in real.parents
        and (real / "Info.plist").is_file()
    )


def _pool_request_refill(
    fl: ModuleType, s: dict[str, Any], out: dict[str, Any], epoch: int | None
) -> Record | None:
    """`down` ended an eligible session: ask for a standby on this device (written under the device's pool lock, then a detached
    refill reads it back under the host pool lock). Advisory: never fails the down."""
    cfg = fl.warm_pool_config()
    if cfg.get(
        "error"
    ):  # lab 3 v198 (REVIEW-1266 P2-11): a policy that is there but unusable is said, never read as on
        return {"skipped": "pool off", "error": cfg["error"]}
    if cfg["size"] <= 0:
        return {"skipped": "pool off ({})".format(cfg["from"])}
    app = fl._pool_refill_eligible(s, out)
    if not app:
        return None
    fd = fl._pool_lock(fl.STATE / "pool.lock", POOL_LOCK_WAIT_S)
    if fd is None:
        return {"skipped": "the device pool lock stayed held"}
    try:
        if epoch is None or fl._pool_epoch() != epoch:
            return {"skipped": "an up began on this device during the down"}
        token = f"{int(time.time() * 1000):x}-{os.urandom(4).hex()}"
        req = {
            "token": token,
            "app": app,
            "owner": fl.CALLER if fl.MULTI else None,
            "kit": fl._warm_kit_id(),
            "t": time.time(),
            "after_session": s.get("id"),
            "boot_id": fl._boot_id(),
        }  # lab 3 v198 (REVIEW-1266 P2-8)
        tmp = fl.STATE / f".pool-refill.{os.getpid()}"
        tmp.write_text(json.dumps(req))
        os.replace(tmp, fl._pool_request_path())
    finally:
        os.close(fd)
    log = open(fl.STATE / "pool-refill.log", "ab")
    try:
        env = {k: v for k, v in os.environ.items() if k != "FROSTLINE_LOCK_FD"}
        env["FROSTLINE_POOL_REFILL"] = token
        argv = [
            sys.executable,
            "-B",
            str(Path(__file__).with_name("frostline.py").resolve()),
            "--device",
            fl.DEVICE,
            "_supervise",
            token,
            "--pool-refill",
        ]
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
        except OSError as error:  # lab 3 v198 (REVIEW-1266 P2-8): no refill runs, so no request stays
            fl._pool_withdraw(token)
            return {
                "skipped": "the refill could not start (%s)" % (error.strerror or error)
            }
    finally:
        log.close()
    return {"requested": token, "refill_pid": proc.pid, "pool": cfg}


def _pool_withdraw(fl: ModuleType, token: str, wait: float | None = None) -> bool:
    """withdraw this device's refill request if it is still TOKEN's (under the device's pool lock); a newer request stays"""
    fd = fl._pool_lock(
        fl.STATE / "pool.lock", POOL_LOCK_WAIT_S if wait is None else wait
    )
    if fd is None:
        return False
    try:
        try:
            req = json.loads(fl._pool_request_path().read_text())
        except (OSError, ValueError):
            return False
        if req.get("token") != token:
            return False
        fl._pool_cancel_request()
        return True
    finally:
        os.close(fd)


def _proc_start_wall(fl: ModuleType, pid: str | int = "self") -> float | None:
    """lab 3 v198: wall time this process was exec'd (/proc stat starttime + btime), or None"""
    try:
        ticks = int(
            Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]
        )
        btime = next(
            int(line.split()[1])
            for line in Path("/proc/stat").read_text().splitlines()
            if line.startswith("btime ")
        )
        return round(btime + ticks / os.sysconf("SC_CLK_TCK"), 3)
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def _pool_refill(fl: ModuleType, a: argparse.Namespace) -> Record:
    """internal `_supervise TOKEN --pool-refill` (spawned by down): boot this device's standby if the request still stands and the host
    has room. One decision under the host pool lock, so two refills never both take the last slot."""
    t0 = time.time()
    host_fd = fl._pool_lock(fl.AGENT_ROOT / "devices" / "pool.lock", POOL_LOCK_WAIT_S)
    if host_fd is None:
        fl._pool_withdraw(
            a.sid
        )  # lab 3 v198 (REVIEW-1266 P2-8): its own request only, never a newer one
        return {"ok": True, "refilled": False, "why": "the host pool lock stayed held"}
    try:
        dev_fd = fl._pool_lock(fl.STATE / "pool.lock", 0)
        if dev_fd is None:
            return {
                "ok": True,
                "refilled": False,
                "why": "an up or down holds this device",
            }
        try:
            why, req = fl._pool_refill_decision(a.sid)
            if why:
                if req is not None and req.get("token") == a.sid:
                    fl._pool_cancel_request()  # a skip withdraws its own request: none outlives its refill (pool.py)
                return {"ok": True, "refilled": False, "why": why, "device": fl.DEVICE}
            fl._pool_cancel_request()
            cfg = fl.warm_pool_config()
            ns = fl.parser().parse_args(
                [
                    "up",
                    "--standby",
                    "--app",
                    req["app"],
                    "--no-wait",
                    "--minutes",
                    str(int(math.ceil(cfg["idle_min"])) + WARM_POOL_CLAIM_MINUTES),
                    "--standby-idle",
                    str(cfg["idle_min"]),
                ]
            )
            ns._member_app_snapshot = str(
                Path(req["app"]).resolve()
            )  # lab 3 v198 (P2-7): the session's staged copy, checked above
            ns._pool = {
                "token": req["token"],
                "refilled_at": time.time(),
                "after_session": req.get("after_session"),
                # lab 3 v198: where a refill's time goes before the up begins (the runner stamps the rest: launch.standby.boot)
                "boot": {
                    "requested": req.get("t"),
                    "refill_exec": fl._proc_start_wall(),
                    "refill_t0": round(t0, 3),
                    "decided": round(time.time(), 3),
                },
            }
            out = fl.launch_up(ns)
            return {
                "ok": bool(out.get("ok")),
                "refilled": True,
                "session": out.get("session"),
                "device": fl.DEVICE,
                "decide_s": round(time.time() - t0, 2),
            }
        finally:
            os.close(dev_fd)
    finally:
        os.close(host_fd)


def _pool_refill_decision(
    fl: ModuleType, token: str
) -> tuple[str | None, Record | None]:
    """(why not, request): the request still stands, the device is free, the pool has room and the host has memory"""
    try:
        req = json.loads(fl._pool_request_path().read_text())
    except (OSError, ValueError):
        return (
            "the request was withdrawn (an up or a down on this device came first)",
            None,
        )
    if req.get("token") != token:
        return "a newer request replaced this one", None
    # lab 3 v198 (REVIEW-1266 P2-8): a request is good for one refill soon after its down, on this boot, after that session
    if req.get("boot_id") != fl._boot_id():
        return "the request is from another boot", req
    age = time.time() - float(req.get("t") or 0)
    if not -5 <= age <= POOL_REQUEST_TTL_S:
        return f"the request is too old ({age:.0f} s)", req
    cfg = fl.warm_pool_config()
    if cfg["size"] <= 0:
        return "pool off (%s)" % (cfg.get("error") or cfg["from"]), req
    s = fl.read_session() or {}
    if s.get("state") not in (None, "ended", "failed") and fl.supervisor_alive(s):
        return "the device is in use ({})".format(s.get("state")), req
    if s.get("id") not in (None, req.get("after_session")):
        return "another session ran on this device after the request", req
    if not fl._pool_staged_app(req.get("app") or ""):
        return "the request names no staged app copy of this host", req
    have = fl._pool_standbys()
    if len(have) >= cfg["size"]:
        return (
            f"the pool is full ({len(have)} of {cfg['size']})",
            req,
        )  # lab 3 v198 (REVIEW-1266 P3): no device names
    # lab 3 v198 (REVIEW-1266 P2-10): a pool standby still booting has not taken its memory yet: reserve its share too
    booting = sum(1 for _d, x in have if x.get("state") in STANDBY_BOOTING)
    ok, mem = fl._pool_memory(STANDBY_COST_GB * (1 + booting))
    if not ok:
        return mem["why"], req
    b = fl.device_budget()
    if len(fl._holders()) + 1 > b["max_devices"]:
        return f"the box holds {b['max_devices']} devices", req
    if req.get("kit") != fl._warm_kit_id():
        return "the kit changed since the down", req
    if fl.MULTI:
        if req.get("owner") != fl.CALLER:
            return "the request is another member's", req
        owner = fl.USERS.read_owner(fl.STATE)
        if owner not in (None, fl.CALLER):
            return "the device now belongs to another member", req
    return None, req


def _pool_reclaim_path(fl: ModuleType) -> Path:
    return fl.AGENT_ROOT / "devices" / "pool-reclaim.json"


def _pool_evict_for_capacity(fl: ModuleType, why: str) -> int:
    """a real up found the box full: ask the host's free pool standbys to yield and wait (up to 20 s) for room. Each standby's
    own supervisor ends it (_pool_should_yield: the oldest free pool standby first, one at a time); this launch never stops,
    names or learns another device's standby, and a member's own `up --standby` never yields (lab 3 v198, REVIEW-1266 P1-1).
    Returns how many pool standbys went away while it waited."""

    def free() -> set[str]:
        return {
            x.get("id")
            for d, x in fl._pool_standbys()
            if d != fl.DEVICE and (x.get("standby") or {}).get("pool")
        }

    before = free()
    if not before:
        return 0
    deadline, asked = time.time() + 20, 0.0
    while time.time() < deadline:
        if (
            time.time() - asked >= 2.0
        ):  # again while still full: the next oldest yields once the first is gone
            tmp = fl.AGENT_ROOT / "devices" / f".pool-reclaim.{os.getpid()}"
            tmp.write_text(
                json.dumps(
                    {"t": time.time(), "device": fl.DEVICE, "why": "the box is full"}
                )
            )
            os.replace(tmp, fl._pool_reclaim_path())
            asked = time.time()
        time.sleep(0.2)
        if fl._capacity_why(fl.device_budget(), fl._holders()) is None:
            break
    return len(before - free())


def _pool_should_yield(
    fl: ModuleType, s: dict[str, Any], now: float | None = None
) -> bool:
    """lab 3 v198 (REVIEW-1266 P1-1): a fresh host capacity request stands and S, a free pool standby, is the oldest one not on
    the asking device: S's own supervisor ends it ('host capacity'). A manual `up --standby` never yields."""
    now = time.time() if now is None else now
    try:
        req = json.loads(fl._pool_reclaim_path().read_text())
    except (OSError, ValueError):
        return False
    sb = s.get("standby") or {}
    if (
        not isinstance(req, dict)
        or not 0 <= now - float(req.get("t") or 0) <= 10
        or not sb.get("pool")
        or sb.get("claimed_at")
    ):
        return False
    if req.get("device") == fl.DEVICE:
        return False
    mine = (s.get("t_up") or 0, fl.DEVICE or "")
    for d, x in fl._pool_standbys():
        if d in (fl.DEVICE, req.get("device")) or not (x.get("standby") or {}).get(
            "pool"
        ):
            continue
        if (x.get("t_up") or 0, d) < mine:
            return False  # an older one yields first
    return True


def _member_view(fl: ModuleType) -> bool:
    """lab 3 v198 (REVIEW-1266 P3): a team member (not an admin) sees no other member's standby"""
    return bool(fl.MULTI and fl.CALLER and not fl.USERS.is_admin(fl.CALLER))


def _visible_holders(fl: ModuleType, rows: list[Record]) -> list[Record]:
    """holder rows a caller may see: on a team host a member does not see another member's pool standby (device, app, times)"""
    if not fl._member_view():
        return rows
    return [
        r
        for r in rows
        if not (r.get("pool") and r.get("owner") not in (None, fl.CALLER))
    ]


def _session_bound_end(fl: ModuleType, s: dict[str, Any], launch_bound: float) -> float:
    """lab 3 v197: the session's end: the launch's bound, or a claim's own --minutes when that is sooner (a pool standby boots
    for its idle time plus WARM_POOL_CLAIM_MINUTES)"""
    claim = (s.get("standby") or {}).get("claim_bound_end")
    return min(launch_bound, claim) if claim else launch_bound


def _claim_ui_deadline(fl: ModuleType, s: dict[str, Any], now: float) -> float:
    """lab 3 v198 (REVIEW-1266 P2-9): a claimed standby waits for its first frame as long as the claim's --ui-timeout says (else
    the session's), and never past the claim's own --minutes"""
    sb = s.get("standby") or {}
    end = now + float(sb.get("claim_ui_timeout") or s.get("ui_timeout") or 300)
    return min(end, float(sb["claim_bound_end"])) if sb.get("claim_bound_end") else end


def _claim_bound_check(
    fl: ModuleType, s: dict[str, Any], stop_file: Path, update: Callable[..., None]
) -> None:
    """lab 3 v197: a claimed pool standby ends at the claim's own --minutes, not at the standby's longer bound (v198: in any
    state, not only once ready)"""
    end = (s.get("standby") or {}).get("claim_bound_end")
    if (
        end
        and time.time() >= end
        and not stop_file.exists()
        and s.get("state") not in ("ended", "failed", "stopping")
    ):
        update(reason="session bound (claimed standby)")
        stop_file.write_text(str(time.time()))


def _pool_withdraw_all(fl: ModuleType, member: bool) -> list[str]:
    """lab 3 v198 (REVIEW-1266 P1-3): `down --all` withdraws every pending refill of the caller's devices and bumps each device's
    epoch under its pool lock: a refill still deciding finishes first (and its standby is in the snapshot), none starts after"""
    out = []
    for req in sorted((fl.AGENT_ROOT / "devices").glob("*/pool-refill.json")):
        d = req.parent
        if member and fl.USERS.read_owner(d) not in (None, fl.CALLER):
            continue
        fd = fl._pool_lock(d / "pool.lock", POOL_LOCK_WAIT_S)
        if fd is None:
            continue
        try:
            with contextlib.suppress(OSError):
                req.unlink()
                out.append(d.name)
            fl._pool_epoch(bump=True, state=d)
        finally:
            os.close(fd)
    return out


def _pool_down_cancel(
    fl: ModuleType, args: argparse.Namespace | None = None
) -> tuple[Record | None, int | None]:
    """lab 3 v197: a down withdraws the refill a previous down asked for, under the device's pool lock: a refill that already
    decided has written its standby's session by then (and this down stops it), one that has not finds no request"""
    if not fl.DEVICE or not fl.STATE.is_dir():
        return fl.read_session(), None
    fd = fl._pool_lock(fl.STATE / "pool.lock", POOL_LOCK_WAIT_S)
    if (
        fd is None
    ):  # lab 3 v198 (REVIEW-1266 P1-4): never past a refill still deciding; down said nothing it did not do
        raise fl.Fail(
            "busy",
            f"this device's pool lock stayed held for {POOL_LOCK_WAIT_S} s (a refill, up or down is deciding); nothing was stopped",
            next=f"frostline --device {fl.DEVICE} down   (again)",
        )
    try:
        s = fl.read_session()
        if (s or {}).get("dev_overlay") or (
            args is not None and fl.down_mismatch(args, s)
        ):
            return s, None
        fl._pool_cancel_request()
        return s, fl._pool_epoch(bump=True)
    finally:
        os.close(fd)
