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
import stat
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import frostline_errors as ERR
import frostline_guard as GUARD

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
# (the Go core's stop tail, then _pool_refill) boots one after an eligible `down`.
STANDBY_REFUSED = (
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
    ("status_bar_941", "--status-bar-941"),
    ("status_bar_time", "--status-bar-time"),
    ("auto_allow_alerts", "--auto-allow-alerts"),
    ("app_logs", "--app-logs"),
    ("date", "--date"),
    ("own_localhost", "--own-localhost"),
    ("machine_localhost", "--machine-localhost"),
    ("instant_navigation", "--instant-navigation"),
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
            next=ERR.Step(
                hint="repeat the call without them, or start the app with a plain up"
            ),
        )
    if getattr(a, "no_warm", False):
        raise fl.Fail("usage", "--no-warm goes with a launch, not with up --standby")
    # lab 3 v194 (F5)
    a.standby_idle_s = fl._standby_idle_s(getattr(a, "standby_idle", None))
    if getattr(a, "minutes", None) is None:  # root 12-13: a refill's lifetime
        a.minutes = pool_minutes(a.standby_idle_s / 60)
    if not getattr(a, "target", None) and not getattr(a, "app", None):
        # the plain UIKit profile: no Metal, no WebKit bridge, scale 3
        a.target = "settings"
    # the device host; no app data until the claim names an app
    a.dev, a.ephemeral, a.variant = True, True, "standby"


def _standby_decisions(
    fl: ModuleType,
    L: ModuleType,
    staged_dir: str | Path,
    app_path: str | Path,
    recipe: dict[str, Any],
    metal: dict[str, Any] | None = None,
) -> Record:
    """launch.py's own per-app rules (never copies of them) for one staged app dir: what a standby must already have.
    METAL: the Metal rule's answer when this command has it already (metal_refused); each answer starts two programs"""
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
        "sdl2": L.sdl2_canvas_env(Path(app_path)),
    }
    try:
        rule = metal or L.flutter_metal_auto(
            str(probe), L.expand(recipe) if hasattr(L, "expand") else recipe
        )
        out["metal"] = bool(rule.get("need"))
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
    fl: ModuleType, prof: dict[str, Any], want: dict[str, Any]
) -> str | None:
    """why a standby with decisions PROF cannot run an app with WANT, or None. A need the standby has and the app does not is fine
    (relaunch --app's rule); a need it lacks, another screen scale or an unknown Metal answer is not."""
    for key, name in (
        ("services", "the optional services"),
        ("bridge", "the WebKit / view-service bridge"),
        ("tcc", "the genuine tccd (permission prompts)"),
        ("sdl2", "SDL's canvas at one pixel a point"),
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
    return None


def _start_it(target: str | Path) -> ERR.Step:
    """the way on for an up that found no standby to take over"""
    return ERR.Step(
        "up",
        target,
        hint="a normal start; up --standby first makes a standby",
        ways=[ERR.Step("up", "--standby")],
    )


def _standby_lock(fl: ModuleType, target: str | Path) -> int:
    """lab 3 v194 (F2): the device's claim lock; a device with no state folder has no standby (never a raw traceback)"""
    try:
        return os.open(fl.STATE / "standby-claim.lock", os.O_RDWR | os.O_CREAT, 0o600)
    except (FileNotFoundError, NotADirectoryError):
        raise fl.Fail(
            "no-session",
            f"this device has no standby (no device state at {fl.STATE})",
            next=_start_it(target),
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
            next=ERR.Step("up", "--standby"),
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
            STANDBY_BOOTING
            if why.startswith(("memory", "host")) or why == GUARD.CHANNEL_LOST
            else ()
        )  # pressure, capacity, a lost core: booting too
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
    taken = False
    idle_s = float((s.get("standby") or {}).get("idle_s") or 0)
    secrets_dir, touched = fl.SECRETS_DIR / str(s.get("id")), 0.0
    bound = time.time() + float(s.get("app_seconds") or 600) + 60
    try:
        while time.time() < bound and proc.poll() is None and not stop_file.exists():
            if time.monotonic() - touched > 60:
                # its folder for an `up`'s secrets is empty and old, as the ones that the sweeps take after ten minutes
                touched = time.monotonic()
                with contextlib.suppress(OSError):
                    os.utime(secrets_dir, follow_symlinks=False)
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
            # fix b: a claim (and its own bound) can come before ready
            current = fl.read_session() or s
            fl._claim_bound_check(current, stop_file, update)
            if stop_file.exists():
                return False
            done = fl.launch_controller_done(s)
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
                    taken = True
                    return True
                if not ready and (ctl / "standby.ready").is_file():
                    try:
                        info = json.loads((ctl / "standby.ready").read_text())
                    except (OSError, ValueError):
                        info = {}
                    cur = fl.read_session() or s
                    # perf-blitz-01 fix b: a claim can be published while the standby boots: the flip never goes over one (the
                    # store checks EXPECT, also when it replays this write after a core restart); a refused flip is tried again
                    ready = (
                        not (cur.get("standby") or {}).get("claimed_at")
                        and update(
                            expect={k: cur.get(k) for k in ("state", "standby")},
                            state="standby",
                            standby=dict(
                                cur.get("standby") or {},
                                ready_at=time.time(),
                                ready_s=round(time.time() - s["t_up"], 2),
                                device_host_processes=info.get("processes"),
                            ),
                        )
                        is not False
                    )
                    expire_at = time.time() + idle_s if idle_s > 0 else None
                pressure = None
                if (
                    expired is None
                ):  # lab 3 v197: an unclaimed standby yields its memory under pressure (v198: booting too)
                    ok, mem = fl._pool_memory(0.0)
                    pressure = None if ok else mem["why"]
                    if GUARD.channel_lost():  # it would come up and answer nobody
                        pressure = GUARD.CHANNEL_LOST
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
        if not taken:  # no runner reads what is in it any more
            fl._standby_secrets_drop(s.get("id"))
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
        app = a.app
    else:
        raise fl.Fail("usage", "a claim needs the app: frostline up APP")
    from frostline_appstage import content_signature, launch_tree

    filed = launch_tree(app)  # None: its build is gone, which its copy says below
    if filed is not None and not (filed / "Info.plist").is_file():
        raise fl.Fail("usage", f"{app} is not a .app directory (with Info.plist)")
    if filed is not None:  # as a plain `up`: an iPad takes no app made for iPhone only
        fl._app_for_device(
            app,
            getattr(a, "device_type", None),
            getattr(a, "_typed_argv", None),
            tree=filed,
        )
    target = getattr(a, "target", None) or app
    lock_fd = fl._standby_lock(target)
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
                next=_start_it(target),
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
            changed = fl._warm_mismatch(a, s)  # recheck the record under the claim lock
            if changed:
                raise fl.Fail("unsupported", changed)
        if (
            s.get("dev_overlay")
            or not s.get("standby")
            or s.get("state") not in ("launching", "standby")
            or not fl.supervisor_alive(s)
            or s["standby"].get("claimed_at")
        ):
            raise fl.Fail(
                "no-session",
                "this device has no free standby (state {})".format(s.get("state")),
                state=s.get("state"),
                next=_start_it(target),
            )
        run = Path(s["run"])
        if (
            fl.launch_controller_done(s) is not None
        ):  # its launch ended; a request would be answered by the timeout
            raise fl.Fail(
                "no-session",
                "this device's standby launch has ended",
                state=s.get("state"),
                next=_start_it(target),
            )
        launch_t = fl.phases(run / "run").get("launch-start") or s["t_up"]
        left = launch_t + float(s["app_seconds"]) - time.time()
        if left < fl.RELAUNCH_MIN_REMAINING_S:
            raise fl.Fail(
                "session",
                f"the standby ends in {left:.0f} s, too soon to claim",
                next=ERR.Step(
                    "up",
                    target,
                    hint="the standby ends by itself: the same up then makes a normal start",
                ),
            )
        own = fl.own_app_run(s)
        if own is None:
            raise fl.Fail("no-session", "the standby names no app run yet")
        stage("session_checked")
        d, digest, rc = fl.stage_app(app)
        metal = fl.metal_refused(
            d, getattr(a, "variant", None), getattr(a, "target", None) or app
        )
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
                metal,
            )
        stage("app_decisions")
        why = fl._standby_refusal(prof, want)
        if not why and fl._webgl_saved(rc["bundle_id"]) in ("learned", "set"):
            why = "this app starts with WebGL, which a standby has off; use a normal up"
        stage("compatibility")
        if why:
            raise fl.Fail(
                "unsupported",
                "this standby cannot run {}: {}".format(rc["app_name"], why),
                standby=prof,
                app_needs=want,
                next=ERR.Step(
                    "up",
                    target,
                    hint="a normal start; or a standby with this app's decisions",
                    ways=[ERR.Step("up", "--standby", target)],
                ),
            )
        store, app_data = None, None
        if os.environ.get("FROSTLINE_APP_DATA", "") != "off" and not getattr(
            a, "ephemeral", False
        ):
            store = fl.app_data_store(rc["bundle_id"], variant=s.get("variant"))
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
            else:
                import appdata

                if appdata.begins_a_test(a):
                    appdata.forget_scene(store, rc["bundle_id"])
        stage("app_data")
        info = fl.H.app_info(app) or {}
        stage("app_info")
        cur = fl.read_session() or {}
        if (
            cur.get("id") != s["id"]
            or cur.get("state") not in ("launching", "standby")
            or (cur.get("standby") or {}).get("claimed_at")
            or (fl.STATE / ("stop-" + s["id"])).exists()
        ):
            raise fl.Fail("no-session", "the standby is no longer free")
        claim = dict(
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
        sb = dict(cur.get("standby") or {}, **claim)
        fl._claimed_localhost(a, app)
        # lab 3 v194 (F1): before the session flips, so a missing folder leaves the standby free. fix b: an expiry is final
        # even while its record still reads free (its write buffered over a core restart)
        cfd, _ctl = fl.control_dir(own)
        if (_ctl / "standby.expire").exists():
            os.close(cfd)
            raise fl.Fail(
                "no-session", "the standby is ending (idle expiry or pressure)"
            )
        before = {
            k: cur.get(k) for k in ("state", "standby", "app_data", "app", "launch")
        }
        cur.update(
            launch=getattr(a, "_launch", None),  # the agent claim's token (#2089)
            state="launching",
            standby=sb,
            app_data=app_data,  # t_up stays: the run was created at the standby's up
            app={
                "display": info.get("display"),
                "source": str(Path(app).resolve()),
                "dir": str(d),
                "receipt_sha256": digest,
                "signature": content_signature(rc),
                "bundle_id": rc["bundle_id"],
                "executable": rc["executable"],
                "app_name": rc["app_name"],
                "version": rc.get("version"),
                "embedded_js_bundle": rc["embedded_js_bundle"],
            },
        )
        entries, shown = fl.claim_shown(d, store), []
        secrets, named = None, False
        try:
            # the last check that can still send this `up` to a plain start: the values, in a file without a name until the phone is its own
            if fl._warm_given(a, "secret_env"):
                secrets, cur["secrets"] = fl._claim_secrets(a, s)
                before["secrets"] = None
            # lab 3 v198 (REVIEW-1266 P2-6): only over the free standby record read above; a refused write publishes nothing.
            # fix b: a launching (booting) standby the supervisor flipped to standby since that read is claimed once more.
            while not fl.write_session(
                cur, fields=tuple(before), expect={"state": before["state"]}
            ):
                again = fl.read_session() or {}
                if (
                    before["state"] != "launching"
                    or again.get("id") != cur["id"]
                    or again.get("state") != "standby"
                    or (again.get("standby") or {}).get("claimed_at")
                ):
                    raise fl.Fail("no-session", "the standby is no longer free")
                before = {k: again.get(k) for k in before}
                sb = dict(again.get("standby") or {}, **claim)
                cur["standby"] = sb
            # the claim's app and store are shown to the standby's tree only once the claim is its own, before the request
            # and what it has of another app's saved data since its start goes
            if gone := fl.shown_for_its_app(s, entries):
                fl.hide_from_tree(s, gone)
            shown = fl.show_to_tree(s, entries)
            stage("show")
            if secrets is not None:
                named = (
                    True  # from here on a process of the phone may have read the values
                )
                try:
                    secrets.publish()
                except FileExistsError:
                    raise fl.Fail(
                        "no-session",
                        "--secrets: another file lies at their place in the standby",
                    ) from None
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
                    "secrets": secrets
                    is not None,  # that there are some, never what or where
                    "claim_bound_end": sb["claim_bound_end"],
                    "app_arguments": [
                        str(x) for x in getattr(a, "app_arg", None) or []
                    ],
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
            if named and secrets is not None and not _claim_asked(_ctl):
                # the phone has seen the values, or has a file of its own at their place: it is nobody's any more, and ends
                secrets.unlink()
                a._pool_stopped = s["id"]
                with contextlib.suppress(
                    OSError
                ):  # a full disk: its record stays a claimed one's, which no `up` takes, and the claim's bound ends it
                    fl._standby_stop_now(
                        fl.STATE, s, "the claim of a standby with --secrets failed"
                    )
                fl.hide_from_tree(s, shown)
            elif unpublished:
                if secrets is not None:
                    secrets.unlink()
                # what the claim showed goes too (a failed show detached its own)
                fl.hide_from_tree(s, shown)
                back = fl.read_session() or {}
                if back.get("id") == cur.get("id") and back.get("state") == "launching":
                    back.update(before)
                    # only over the launching record this claim wrote (the supervisor may have ended it since)
                    fl.write_session(
                        back, fields=tuple(before), expect={"state": "launching"}
                    )
            raise
        finally:
            if secrets is not None:
                secrets.close()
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
    taken, rev = None, 0
    while time.time() < deadline:
        s = fl.read_session() or {}
        if (
            s.get("id") != sid
        ):  # lab 3 v198 (P2-6): a successor is never this claim's result
            break
        if s.get("state") in ("ready", "failed", "ended") or not fl.supervisor_alive(s):
            break
        rev = fl._session_change(rev, min(CLAIM_LOOK_S, deadline - time.time()))
    s = fl.read_session() or {}
    with contextlib.suppress(OSError):  # when the runner took it: its one rename
        taken = round((_ctl / "frostline-claim.taken").stat().st_ctime - t0, 3)
    if s.get("id") != sid:
        raise fl.Fail(
            "launch-failed",
            "the claimed session was replaced before it was ready",
            session=sid,
            device=fl.DEVICE,
        )
    boot, off = s.get("boot") or {}, t0 - (s.get("t_up") or t0)  # from standby up

    def since_claim(v: object) -> float | None:  # a mark before the claim is null
        r = round(v - off, 2) if isinstance(v, float) else -1
        return abs(r) if r >= 0 else None

    ms = {m: since_claim(v) for m, v in (boot.get("milestones") or {}).items()}
    cb = {k: since_claim(x) if isinstance(x, float) else x for k, x in boot.items()}
    out = {
        "ok": s.get("state") == "ready" and s.get("ui") is not False,
        "session": s.get("id"),
        "state": s.get("state"),
        "run": s.get("run"),
        "device": fl.DEVICE,
        "up_s": round(time.time() - min(t0, getattr(a, "_t_begin", t0)), 2),
        "claim": {
            "staged_s": staged_s,
            "request_taken_s": taken,
            "first_frame_s": cb.get("first_frame"),
            "home_s": cb.get("home_ready"),
            "ready_s": round(s["ready_at"] - t0, 2) if s.get("ready_at") else None,
            "cli_s": cli,
            "milestones_s": ms,
        },
        "boot": dict(
            cb,
            t0="the claim's own start, after the command and the service's part",
            milestones=ms,
        ),
        "phases": None,  # a claim has no prepare, device boot, install or launch phase of its own (specs: unknown phases are null)
        "app": s.get("app"),
        "ready_by": s.get("ready_by"),
        "app_data": s.get("app_data"),
        "standby": s.get("standby"),
        "kind": "warm-pool claim (the standby's darlingserver and device host kept; generation 1 started for this app)",
    }
    if not out["ok"]:
        why = (
            (s.get("own_check") and s.get("reason_ui"))
            or s.get("runner_error")
            or s.get("reason_ui")
            or s.get("reason")
            or "see frostline status"
        )
        if s.get(
            "stop_by"
        ):  # REVIEW-1286 F9: a claim ended by a stop says who asked for it
            out["stopped_by"] = fl.stop_by_brief(s["stop_by"])
        elif (s.get("state") in ("failed", "ended") or not fl.supervisor_alive(s)) and (
            _ctl / "frostline-claim.req"
        ).exists():
            # the request still lies there: the standby ended by itself before it took the app, so nothing of the app ran and
            # nothing of its data was touched. _pool_up starts it plain
            raise fl.Fail(
                "no-session",
                f"the standby ended before it took this app: {str(why)[-300:]}",
                state=s.get("state"),
            )
        extra = {
            k: v for k, v in out.items() if k not in ("kind", "ok")
        }  # lab 3 v194: fl.Fail's own first argument is `kind`
        extra.update({**ERR.own_check_ended(s), **ERR.no_touch(s)})
        said = str(why)  # the check's words stand first, a runner's long line after
        raise fl.Fail(
            "launch-failed"
            if s.get("state") in ("failed", "ended", "ready")
            else "timeout",
            "the claimed app did not get ready ({}): {}".format(
                s.get("state"), said[:300] if s.get("own_check") else said[-300:]
            ),
            **extra,
        )
    return out


# lab 3 v197: the warm pool manager. Every `up` on a named device takes that device's
# standby when one is ready and the launch settings match, with no flag; otherwise it discards the standby and launches plain
# (`up --no-warm` forces plain). After an eligible `down`, a short-lived refill (`frostline _pool-refill TOKEN`, which the
# core runs as its own step once the `down` that asked for it has ended) boots a new standby on the same device for the app that just ran, when the host's pool has room and memory to spare.
# The pool's size and idle minutes are decided once, by the Go core's stop tail (adapters/hostfacts poolConfig: root's
# /etc/frostline/pool/warm-pool = "N [IDLE_MIN]", 0 = off, else the default; a caller's FROSTLINE_WARM_POOL may only lower it),
# and handed to the refill in its request (`pool`): nothing here reads a policy. A standby belongs to its
# device name (its trust roots, identifierForVendor seed and owner are fixed at boot), so it is never handed to another device
# or another member. Each standby's supervisor stays its owner (lifecycle ruling): it expires it when idle or under memory
# pressure; the pool manager only boots standbys through `up --standby` and stops them through the standby stop path.
# The longest --minutes a claim serves: a pool standby boots for its idle time plus this. It was 60, and the hint of an ended session
# says `up APP --minutes 240`: that `up` threw the started device away, waited for its end, and then booted another one.
WARM_POOL_CLAIM_MINUTES = 480
UP_MINUTES_MAX = 1440
WARM_POOL_IDLE_MAX_MIN = UP_MINUTES_MAX - 60  # Go hostfacts warmPoolIdleMax
STANDBY_COST_GB = 1.1  # lab 3 v197 MEASURED: one idle standby's PSS with its runner and supervisor (FROM-lab3-v197.md)
POOL_PSI_REFILL = 1.0  # PSI memory "some avg10" (%) from which no refill starts
POOL_PSI_EXPIRE = 5.0  # ... from which an unclaimed standby ends itself (lab 2 t177: 8-13 % avg60 = first frame 19-56 s)
POOL_LOCK_WAIT_S = 30.0
CLAIM_LOOK_S = 1.0  # a claim hears of its session's changes; this often it looks whether the supervisor still lives
POOL_REQUEST_TTL_S = 120.0  # lab 3 v198 (REVIEW-1266 P2-8): a refill request older than this (or from another boot) boots nothing
STANDBY_BOOTING = (
    "booting",
    "launching",
)  # an unclaimed standby before ready: `up` writes booting, the supervisor launching
# every `up` option by what it means for a claim (test_warm_pool_auto fails when an option is in none or two of these)
WARM_PLAIN_ONLY = (
    "label",  # dj-field B2: a pooled claim returns before the label is written
    "name",
    "take_over_data",
    "from_device",
    "exec_host",
    "idle",
    "xct",
    "dev",
    "sigtrace",
    "date",  # the standby's clock runs already
    "app_logs",  # the standby's app host is up already: its environment is made
    "own_localhost",  # whose localhost it has was decided at the standby's start (frostline_forward_lease.LocalWall)
    "machine_localhost",
    "cpus",
    "slots",
    "deadline",
    "dev_overlay",
    "fixture_route",
    "state",  # up --state: the core takes a paused copy or replays the flow, never a pool claim
    "paused",
)
WARM_DEFAULT_ONLY = (
    "variant",
    "profile",
    "time_scale",
    "scale",
    "appearance",
    "language",
    "locale",
    "timezone",
    "location",
    "status_bar_941",
    "status_bar_time",
    "auto_allow_alerts",
    "instant_navigation",
    "posture",
)
WARM_CLAIM_OK = (
    "secrets",  # the claim hands them over once the phone is its own (_claim_secrets_refused)
    "secret_env",
    "app_arg",  # the claim carries them to the app (_claim_arguments_refused: but no secret one)
    "sleep_idle",  # the core writes it on the claimed session's record once the up has answered
    "requires",  # the core checks it before the launch; nothing of the device depends on it
    "private",  # the core gives the device its word before the launch, and the claim marks its run
    "runtime",  # the standby has the iOS of the phone before it: _warm_mismatch compares the two
    "device_type",  # and its type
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
    "queue",  # a claim takes the standby's own slot: nothing waits in line
    "help",
)
# environment that changes no launch (who calls, how the CLI prints, the pool's own knobs)
WARM_ENV_IGNORED = (
    "FROSTLINE_CALLER",
    "FROSTLINE_DEVICE",
    "FROSTLINE_DEVICE_KEY",  # the file of a private device's key: who may call, not what starts
    "FROSTLINE_NO_PROGRESS",
    "FROSTLINE_SLEEP_IDLE",  # when the core lets a device sleep between calls: nothing of the launch
    "FROSTLINE_WARM_POOL",
    "FROSTLINE_KEPT_SCENE",  # what the app gets back of its scene: the claim takes it from the saved data itself
    "FROSTLINE_OUTPUT",
    "FROSTLINE_LOCK_FD",
    "FROSTLINE_ADMIT_RESERVE",  # a team box's admission figure for one call (#2510), written into the core's environment
)
# a launch's switches whose names do not begin with FROSTLINE_ (verbs.json env_keep lets them through)
WARM_ENV_TOO = ("DARLING_NETPATH", "DARLINGSERVER_WORKER", "DARLINGSERVER_LOOK")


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
    """what a launch takes from the host rather than from up's options: the kit, every launch switch in the environment, the
    device's trust roots and the time zone a device takes when --timezone is not given (lab 3 v198, REVIEW-1266 P1-2)"""
    env = {
        k: v
        for k, v in os.environ.items()
        if (k.startswith("FROSTLINE_") and k not in WARM_ENV_IGNORED)
        or k in WARM_ENV_TOO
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


# what one message to a waiting phone carries for its app: run.py's LAUNCH_ARGUMENTS_MAX less the language's four, and half its 64 KiB
CLAIM_ARGUMENTS_MAX = 52
CLAIM_ARGUMENTS_BYTES = 32768


def _claim_arguments_refused(fl: ModuleType, a: argparse.Namespace) -> str | None:
    """why a claim cannot carry this `up`'s --app-arg and --secret-arg to its app, or None"""
    given = getattr(a, "app_arg", None) or []
    if any(isinstance(x, fl._SecretRef) for x in given):
        return "--secret-arg needs a plain launch"
    if any(set(x) & set("\0\t\r\n") for x in given):
        return "an --app-arg with a tab or a line break needs a plain launch"
    if (
        len(given) > CLAIM_ARGUMENTS_MAX
        or sum(len(x.encode()) for x in given) > CLAIM_ARGUMENTS_BYTES
    ):
        return "that many --app-arg need a plain launch"
    return None


def _standby_secrets_id(fl: ModuleType, sid: object) -> list[int] | None:
    """which folder a waiting phone's tree was shown for the secrets of the `up` that takes it (made empty with the phone, up_effects
    start_supervisor), or None: a folder that was swept and made again is not the one the phone sees"""
    try:
        st = os.lstat(fl.SECRETS_DIR / str(sid))
    except OSError:
        return None
    return [st.st_dev, st.st_ino] if stat.S_ISDIR(st.st_mode) else None


def _standby_secrets_drop(fl: ModuleType, sid: object) -> None:
    """a waiting phone ended without an app: its folder goes, with what an `up` that was killed in its claim left in it, and whatever a
    process of the phone made of that there (another name, a copy). rmtree follows no link"""
    import shutil

    if fl._standby_secrets_id(sid) is not None:
        shutil.rmtree(fl.SECRETS_DIR / str(sid), ignore_errors=True)


def _claim_secrets_refused(
    fl: ModuleType, a: argparse.Namespace, s: dict[str, Any]
) -> str | None:
    """why a claim of the waiting phone S cannot carry this `up`'s --secrets to its app, or None. --secret-arg is _claim_arguments_refused's."""
    if not fl._warm_given(a, "secret_env"):
        return (
            "--secrets needs a plain launch without --secret-env"
            if fl._warm_given(a, "secrets")
            else None
        )
    shown = (s.get("standby") or {}).get("secrets_dir")
    if not shown:
        return "--secrets: the standby cannot take them"
    if fl._standby_secrets_id(s.get("id")) != shown:
        return "--secrets: the standby's folder for them is gone"
    return None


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
    if why := fl._claim_arguments_refused(a) or fl._claim_secrets_refused(a, s):
        return why
    if fl._net_fakes_waiting():
        return "net fake: the app must meet it from its first call"
    for dest in WARM_DEFAULT_ONLY:
        if fl._warm_given(a, dest):
            return "--{} differs from the standby (booted with the defaults)".format(
                dest.replace("_", "-")
            )
    if not (getattr(a, "target", None) or getattr(a, "app", None)):
        return "no app named"
    ios = (fl.SS.runtime_of(s), getattr(a, "runtime", None))
    if ios[0] != ios[1]:
        return "the standby runs {}, this launch asks for {}".format(
            *("iOS " + key.split("-")[1] if key else "the default iOS" for key in ios)
        )  # a key: ios-27.2-BUILD-arm64
    try:
        types = [
            fl.DEV.resolve_type(name or fl.DEV.DEFAULT_ID, fl._devices_dir())
            for name in (fl.SS.type_of(s), getattr(a, "device_type", None))
        ]
    except ValueError as e:  # no such type: the plain launch refuses it in full
        return str(e)
    if types[0]["id"] != types[1]["id"]:
        return "the standby is an {}, this launch asks for an {}".format(
            *(t.get("name") or t["id"] for t in types)
        )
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
    if other := fl._claim_localhost(a, s):
        return other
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
    only if no up began since it read the device (a model check of the pool found the race: a down finishing after an up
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


def _claim_asked(ctl: Path) -> bool:
    """the runner of the phone with the control folder CTL has the request of a claim, or finds it there"""
    # the runner takes the request with one rename: the source is looked for before the destination
    try:
        return (ctl / "frostline-claim.req").exists() or (
            ctl / "frostline-claim.taken"
        ).exists()
    except OSError:
        return False


def _standby_stop(fl: ModuleType, state_dir: Path, s: dict[str, Any], why: str) -> bool:
    """stop an unclaimed standby as `down` stops one (teardown in CONTROL, then the stop marker), under its claim lock. False when
    a claim took it first (then it is a normal session and is left alone). Only this device's own up/down call it (lab 3 v198:
    capacity no longer stops other devices' standbys; they yield themselves, _pool_should_yield)."""
    lock = os.open(
        Path(state_dir) / "standby-claim.lock", os.O_RDWR | os.O_CREAT, 0o600
    )
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cur = fl.read_session_raw()
        if (
            not cur
            or cur.get("id") != s.get("id")
            or cur.get("state") in ("ended", "failed")
        ):
            return False
        standby = cur.get("standby") or {}
        if standby.get("claimed_at"):
            return False
        fl._standby_stop_now(state_dir, cur, why)
        return True
    finally:
        os.close(lock)


def _standby_stop_now(
    fl: ModuleType, state_dir: Path, s: dict[str, Any], why: str
) -> None:
    """the two marks that end the standby S; the caller holds its claim lock. The supervisor's comes last, and also when the other fails"""
    try:
        own = fl.own_app_run(s)
        if own is not None:
            cfd, _ = fl.control_dir(own)
            try:
                fcntl.flock(cfd, fcntl.LOCK_EX)
                fl.control_write(cfd, "teardown", {"t": time.time(), "why": why})
            finally:
                os.close(cfd)
    except (fl.Fail, OSError):
        pass  # run.sh also publishes teardown when the supervisor stops it
    finally:
        (Path(state_dir) / ("stop-" + s["id"])).write_text(str(time.time()))


def _pool_discard(
    fl: ModuleType, s: dict[str, Any], why: str, timeout: float = 30.0
) -> float:
    """end this device's free standby before a plain launch; returns the seconds it took"""
    t = time.time()
    if not fl._standby_stop(fl.STATE, s, "warm pool: " + why):
        return round(
            time.time() - t, 2
        )  # a claim took it first (or it ended): not the pool's to wait for
    return fl._pool_wait_gone(s, timeout)


def _pool_wait_gone(fl: ModuleType, s: dict[str, Any], timeout: float = 30.0) -> float:
    """wait until the standby S, which is ending, has left the device; returns the seconds it took"""
    t = time.time()
    deadline = t + timeout
    while time.time() < deadline and fl.supervisor_alive(s):
        time.sleep(0.1)
    cur = fl.read_session() or s
    if cur.get("id") == s.get("id"):
        if cur.get("state") not in (
            "ended",
            "failed",
        ):  # as down: the teardown did not finish in time
            cur["state"], cur["ended"] = "ended", time.time()
            with contextlib.suppress(fl.Fail):  # the supervisor finished it first
                fl.write_session(cur, fields=("state", "ended"))
        fl.reap_leftovers(
            cur
        )  # as down (L3-0299): what the teardown left, by exact PID
    return round(time.time() - t, 2)


def _pool_wait_standby(fl: ModuleType, s: dict[str, Any], deadline: float) -> Record:
    """a refill still booting this device's standby: wait for it to be ready (the device is held until it is)"""

    def has_control(cur: dict[str, Any]) -> bool:
        own = cur.get("state") == "launching" and fl.own_app_run(cur)
        return bool(own) and (fl.R / "control" / own.name).is_dir()

    while time.monotonic() < deadline:
        cur = fl.read_session() or {}
        if (
            cur.get("id") != s.get("id")
            or not fl.supervisor_alive(cur)
            or cur.get("state") not in STANDBY_BOOTING + ("standby",)
        ):
            return cur
        if cur.get("state") == "standby" or has_control(cur):
            return cur  # fix b: a launching standby is claimed once its runner has a control folder
        # the record, which the core is asked for, is read ten times a second; the folder is looked for a hundred times
        again = min(deadline, time.monotonic() + 0.1)
        while time.monotonic() < again and not has_control(cur):
            time.sleep(0.01)
    return fl.read_session() or {}


def _pool_up(fl: ModuleType, a: argparse.Namespace) -> Record | None:
    """`up` on a named device: claim its standby, or say why not and leave the device free for a plain launch. Returns the
    claim's result, or None (plain) with a._warm set."""
    t0 = time.time()
    warm = {"path": "plain", "why": None}
    a._warm = warm
    fl._app_args_public(a)  # refused before the spare is claimed or ended for it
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
    # from here to the claim or the discard, the boot that it waits for included, the standby is this up's alone: a flow's or another up
    # that comes meanwhile neither claims nor ends it, and is told who has the device as for any phone that is starting
    alone = fl._pool_lock(fl.STATE / "standby-waits.lock", 0)
    if alone is None:
        warm["why"] = "another up on this device waits for its standby"
        return None
    try:
        warm["standby_session"] = s.get("id")
        if s.get("state") not in STANDBY_BOOTING + ("standby",):
            why = "the standby is ending ({})".format(
                s.get("state")
            )  # expiry or pressure won: wait for it to end, then plain
        else:
            why = fl._warm_mismatch(a, s)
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
                    s.get("state") not in ("launching", "standby")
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
                # refused before publication (expired, incompatible app, too late), or the standby ended with the claim still untaken
                why = f"{error.kind}: {error}"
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
        elif cur.get("id") == s.get("id") and (
            cur.get("state") in ("ended", "failed")
            or not fl.supervisor_alive(cur)
            or getattr(a, "_pool_stopped", None) == cur.get("id")
        ):
            # it ended by itself, claimed or not, or this up stopped it in its claim. One that lives on is another up's by now and is left alone
            warm["discard_s"] = fl._pool_wait_gone(cur)
        return None
    finally:
        os.close(alone)


def _pool_psi_some10(fl: ModuleType) -> float | None:
    try:
        for line in Path("/proc/pressure/memory").read_text().splitlines():
            if line.startswith("some "):
                return float(dict(x.split("=") for x in line.split()[1:])["avg10"])
    except (OSError, ValueError, KeyError):
        pass
    return None


def _pool_cgroup_headroom_gb(fl: ModuleType) -> float | None:
    """lab 3 v198 (REVIEW-1266 P2-10): the least memory.max - memory.current (GB) of the cgroups above this process's own unit (a
    member's slice), else None. Not the unit's own: a refill runs in the core's service (3 GiB; lab 10 12-13 refused every refill)."""
    try:
        (rel,) = re.findall(r"^0::(\S*)", Path("/proc/self/cgroup").read_text(), re.M)
        up = Path(rel.strip("/")).parts[:-1]
        room = [
            (int(m) - int((b / "memory.current").read_text())) / float(1 << 30)
            for b in (Path("/sys/fs/cgroup", *up[:n]) for n in range(1, len(up) + 1))
            if (m := (b / "memory.max").read_text().strip()) != "max"
        ]
        return min(room, default=None)
    except (OSError, ValueError):  # ValueError: no (or no one) cgroup v2 line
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


def _pool_line_why(fl: ModuleType, waited: float) -> str | None:
    """one ask for a place in the box's line (kept until the standby's session is written): why a standby waits, None: it starts.
    As an up, it waits for the box's CPU pressure alone at most PRESSURE_WAIT_S. While somebody holds the device (an up that took
    it as `--device auto`, or the ended session in its last moment, which is waited out) it asks for no place."""
    held_fd = fl._pool_lock(fl.LAUNCH_LOCK, 1.0 if waited < 1 else 0)
    if held_fd is None:
        return "another launch holds the device"
    os.close(held_fd)
    budget = fl.capacity_check(evict=False, hold=True, line=True) or {}
    held = budget.get("admit")
    if not held or (held["reason"] == "pressure" and waited >= fl.PRESSURE_WAIT_S):
        return None
    return str(held["why"])


def _pool_refill(fl: ModuleType, a: argparse.Namespace) -> Record:
    """internal `_pool-refill TOKEN` (the core's own step after a down asked for it): boot this device's standby if the
    request still stands and the host has room. The CLI sends what it prints to the device's pool-refill.log (the core keeps no
    output of it).

    A standby stands in the box's line with no lock held: between two asks the device is free, so a person's up or down on it goes
    first and withdraws the request, which ends the refill at its next ask. It held the device's locks for the whole wait before: the
    up after a down was refused as busy after 60 s (12-23: 11 of 961 starts of a day were refused as busy, one of them followed to
    this). The request's age ends the wait (POOL_REQUEST_TTL_S)."""
    t0, held = time.monotonic(), None
    while True:
        out = fl._pool_refill_once(a, time.monotonic() - t0)
        if not isinstance(out, str):
            return dict(out, waited_for=held) if held else out
        held = out
        time.sleep(fl.ADMIT_ASK_S)


def _pool_refill_once(
    fl: ModuleType, a: argparse.Namespace, waited: float
) -> Record | str:
    """one decision under the host pool lock, so two refills never both take the last slot; why, when the standby waits in line"""
    t0 = time.time()
    host_fd = fl._pool_lock(fl.AGENT_ROOT / "devices" / "pool.lock", POOL_LOCK_WAIT_S)
    if host_fd is None:
        fl._pool_withdraw(
            a.token
        )  # lab 3 v198 (REVIEW-1266 P2-8): its own request only, never a newer one
        return {"ok": True, "refilled": False, "why": "the host pool lock stayed held"}
    try:
        dev_fd = fl._pool_lock(fl.STATE / "pool.lock", 0)
        if dev_fd is None:
            why = "an up or down holds this device"
            if 0 < waited <= POOL_REQUEST_TTL_S:
                # in line it asks again: an up or a down of this device has withdrawn the request by then, and one that only
                # looked (a down that names another session) has not
                return why
            return {"ok": True, "refilled": False, "why": why}
        try:
            why, req = fl._pool_refill_decision(a.token)
            if why:
                if req is not None and req.get("token") == a.token:
                    fl._pool_cancel_request()  # a skip withdraws its own request: none outlives its refill (pool.py)
                return {"ok": True, "refilled": False, "why": why, "device": fl.DEVICE}
            try:
                in_line = fl._pool_line_why(waited)
            except BaseException:
                # no room at all: the refill ends here, and so does its request
                fl._pool_cancel_request()
                raise
            if in_line:
                return str(in_line)
            cfg = req["pool"]
            ns = fl.parser().parse_args(
                [
                    "up",
                    "--standby",
                    "--app",
                    req["app"],
                    "--no-wait",
                    "--minutes",
                    str(pool_minutes(cfg["idle_min"])),
                    "--standby-idle",
                    str(cfg["idle_min"]),
                    # the iOS of the phone before it: the next `up` of that app asks for the same one
                    *(["--runtime", req["runtime"]] if req.get("runtime") else []),
                    # and its type
                    *(
                        ["--device-type", req["device_type"]]
                        if req.get("device_type")
                        else []
                    ),
                ]
            )
            ns._member_app_snapshot = str(
                Path(req["app"]).resolve()
            )  # lab 3 v198 (P2-7): the session's staged copy, checked above
            ns._admitted = True  # its place in line is kept: it asks no more under the device's locks
            # the device's localhost is its ended session's (up_effects.whose_localhost), as for a flow that starts it again
            ns._was = fl.read_session()
            ns._pool = {
                "token": req["token"],
                "refilled_at": time.time(),
                "after_session": req.get("after_session"),
                # lab 3 v198: where a refill's time goes before the up begins (the runner stamps the rest: launch.standby.boot)
                "in_line_s": round(waited, 2),
                "boot": {
                    "requested": req.get("t"),
                    "refill_exec": fl._proc_start_wall(),
                    "refill_t0": round(t0, 3),
                    "decided": round(time.time(), 3),
                },
            }
            try:
                out = fl.launch_up(ns)
            finally:  # the request stands until the standby is recorded, so `down --all` waits on its lock and stops it
                fl._pool_cancel_request()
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


def _pool_decision_why(fl: ModuleType, cfg: object) -> str | None:
    """why a request's `pool` (the core's decision, hostfacts poolConfig, in a file of the account's own state) boots nothing: exactly
    {size, idle_min, from}, size an int in 1..DEVICE_MAX, idle_min a float in (0, WARM_POOL_IDLE_MAX_MIN], from a string"""
    if not isinstance(cfg, dict) or set(cfg) != {"size", "idle_min", "from"}:
        return "the request carries no pool decision (want exactly size, idle_min and from)"
    size, idle = cfg["size"], cfg["idle_min"]
    if type(size) is not int or not 0 < size <= fl.DEVICE_MAX:
        return f"the request's pool size {size!r} is not 1..{fl.DEVICE_MAX}"
    if type(idle) is not float or not (
        math.isfinite(idle) and 0 < idle <= WARM_POOL_IDLE_MAX_MIN
    ):
        return f"the request's pool idle_min {idle!r} is not a number in (0, {WARM_POOL_IDLE_MAX_MIN}]"
    if type(cfg["from"]) is not str:
        return "the request's pool from is not a string"
    return None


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
    cfg = req.get("pool")  # the core's one decision at the down (hostfacts poolConfig)
    why = fl._pool_decision_why(cfg)
    if why:
        return why, req
    s = fl.read_session() or {}
    if s.get("state") not in (None, "ended", "failed") and fl.supervisor_alive(s):
        return "the device is in use ({})".format(s.get("state")), req
    if s.get("id") not in (None, req.get("after_session")):
        return "another session ran on this device after the request", req
    if not fl._pool_staged_app(req.get("app") or ""):
        return "the request names no staged app copy of this host", req
    if req.get("runtime") != fl.SS.runtime_of(s):
        return "the request names another iOS than the session before it ran", req
    if req.get("device_type") != fl.SS.type_of(s):
        return "the request names another device type than the session before it", req
    have = fl._pool_standbys()
    if len(have) >= cfg["size"]:  # lab 3 v198 (REVIEW-1266 P3): no device names
        return f"the pool is full ({len(have)} of {cfg['size']})", req
    # lab 3 v198 (REVIEW-1266 P2-10): a pool standby still booting has not taken its memory yet: reserve its share too
    booting = sum(1 for _d, x in have if x.get("state") in STANDBY_BOOTING)
    ok, mem = fl._pool_memory(STANDBY_COST_GB * (1 + booting))
    if not ok:
        return mem["why"], req
    why = fl._pool_slot_why()  # root 12-13: the last device slot stays a real device's
    if why:
        return why, req
    if req.get("kit") != fl._warm_kit_id():
        return "the kit changed since the down", req
    return fl._pool_store_why(s), req


def _pool_reclaim_path(fl: ModuleType) -> Path:
    return fl.AGENT_ROOT / "devices" / "pool-reclaim.json"


def _pool_evict_for_capacity(fl: ModuleType, why: str) -> int:
    """a real up found the box full: ask the host's free pool standbys to yield and wait (up to 20 s) for room. Each standby's
    own supervisor ends it (_pool_should_yield: the oldest free pool standby first, one at a time); this launch never stops,
    names or learns another device's standby, and a member's own `up --standby` never yields (lab 3 v198, REVIEW-1266 P1-1).
    A solo up (root 12-13) waits for every free pool standby to end instead of for room. Returns how many pool standbys went away while it waited."""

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
        if time.time() - asked >= 2.0:  # again: the next oldest yields next
            tmp = fl.AGENT_ROOT / "devices" / f".pool-reclaim.{os.getpid()}"
            req = {"t": time.time(), "device": fl.DEVICE, "why": "the box is full"}
            tmp.write_text(json.dumps(req))
            os.replace(tmp, fl._pool_reclaim_path())
            asked = time.time()
        time.sleep(0.2)
        if not (free() if fl.DEVICE is None else fl._room_why()):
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


def pool_minutes(idle_min: float) -> int:
    """the --minutes a pool standby boots for. A long idle policy leaves less for the claim: _warm_mismatch looks at what is left"""
    return min(int(math.ceil(idle_min)) + WARM_POOL_CLAIM_MINUTES, UP_MINUTES_MAX)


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
