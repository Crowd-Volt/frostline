"""CLI declarations and effects for host reads."""

import argparse
import os
import shlex
import sys
from dataclasses import fields
from typing import Any

import frostline_config as FC
import frostline_errors as ERR
import frostline_resident as FR

from .host import Host
from .schema import Result
from .specs import APPS as APPS
from .specs import DEVICES as DEVICES
from .specs import DOCTOR as DOCTOR
from .specs import GC as GC
from .specs import VERSION as VERSION
from .specs import AppsArgs as AppsArgs
from .specs import DevicesArgs as DevicesArgs
from .specs import DoctorArgs as DoctorArgs
from .specs import GcArgs as GcArgs


def served_by_core(_a: object, host: Host) -> Result:
    """the app, state and device verbs that read or change the box are served by frostline-core itself (Go handlers); the Python CLI never runs them."""
    raise host.Fail(
        "usage",
        "this command is served by the box service (frostline-core), not by the frostline CLI.",
    )


STATE_METHODS = {
    "state.status": set(),
    "state.background": set(),
    "state.app-pid": set(),
    "state.stats": {"seconds"},
    "state.run-done": {"run"},
    "state.threads": {"seconds"},
    "state.doctor": set(),
    "state.way-out": {"free_gb", "want_gb"},
}


def state(method: str, spec: dict[str, Any], host: Host) -> Result:
    """`_runtime state` (ports.Reader): the runtime's own records of one device, read as the caller; nothing here changes anything."""
    import frostline_sessions as S
    import frostline_stats as ST

    from . import status

    allowed = STATE_METHODS.get(method)
    if allowed is None or set(spec) - allowed:
        raise host.Fail("usage", f"no state request {method!r} with those fields")
    H = host
    if method == "state.doctor":
        return _doctor_request(spec, H)
    if method == "state.way-out":
        return _way_out_request(spec, H)
    if method == "state.status":
        return status.extras(H)
    if method == "state.background":
        sc, live = H._shared_cache_state(), S.live(include_internal=False)
        sb = sum(1 for d in live if d.get("standby"))  # unclaimed pool standby (#3015)
        r = dict(background=H._background_state(), shared_cache=sc)
        return dict(r, ready=H._cache_ready(sc), devices_up=len(live) - sb, standbys=sb)
    if method == "state.app-pid":
        s = H.read_session()
        alive = bool(s) and H.supervisor_alive(s)
        # as this machine numbers it: `wait` holds that process until it ends
        there = s and s.get("frames") and alive
        return {"app_pid": H.app_process(s) if there else None}
    if method == "state.run-done":
        run = spec.get("run")
        if not isinstance(run, str):
            raise host.Fail("usage", "state.run-done names a run")
        _, d, _, s = H._run_arg(run)
        if not s:
            why = f"run {d.name} has no session record, so its end cannot be seen"
            return {"stop": {"message": why, "why": "no-session-record"}, "run": d.name}
        st = s.get("state")
        if not (H.supervisor_alive(s) or st in ("ended", "failed")):
            st = "orphaned"
        seen = {"run": d.name, "state": st, "cause": s.get("reason")}
        return {"done": st in ("ended", "failed", "orphaned"), "seen": seen}
    seconds = spec.get("seconds")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise host.Fail("usage", "state.stats names its window in seconds")
    if not 0.2 <= seconds <= 600:  # a NaN is refused too
        raise host.Fail("usage", "state.stats takes 0.2 to 600 wall seconds")
    if method == "state.threads":
        return _threads(H, float(seconds))
    s = H.live_session(need_ready=False)
    px, pid = str(s.get("prefix") or ""), H.app_process(s)
    pids = sorted(r["pid"] for r in S.scan() if px and r.get("prefix") == px)
    if pid and pid not in pids:
        pids.append(pid)
    if not pids:
        none = "no process of this device is running"
        raise H.Fail("gone", none, next=ERR.Step("status"))
    log = os.path.join(s["app_run"], "stderr.log") if s.get("app_run") else None
    on = bool(s.get("framestats"))
    return ST.measure(s, pids, pid, float(seconds), H.frames(s), log, enabled=on)


def _threads(H: Host, seconds: float) -> Result:
    """Thread snapshots needed root ptrace of the device's processes; Frostline runs as the account, so there is no snapshotter."""
    raise H.Fail(
        "unsupported",
        "thread snapshots need root and are not available: Frostline runs as your account",
        next=ERR.Step("autopsy"),
    )


def _way_out_request(spec: dict[str, Any], H: Host) -> Result:
    """`state.way-out`: the way out of a disk that is too full for a call. Old records go first, exactly as for a launch below its disk
    floor (preflight): the same pass with the same limits, or the one that runs already, waited for. The disk is measured again whoever
    cleared it: room that came meanwhile is the call's as well. Then what else can go, and the step that makes the room."""
    sizes = []
    for size in (spec.get("free_gb"), spec.get("want_gb")):
        if isinstance(size, bool) or not isinstance(size, (int, float)):
            raise H.Fail("usage", "state.way-out names two sizes in GB")
        sizes.append(float(size))
    was, want = sizes
    cleared = _cleared(H.auto_gc(budget_s=5.0, join=True))
    free = H._state_free_gb()
    if not cleared and (free - was >= 0.05 or was < want <= free):
        cleared = f"what another clean-up took ({free - was:.1f} GB)"
    why, step = H._way_out(free, want)
    return {"cleared": cleared, "why": why, "next": step}


def _cleared(done: dict[str, Any]) -> str:
    """what a pass over the old records took, in words; "" when it made no room"""
    records, freed = done.get("removed_count") or 0, done.get("freed_bytes") or 0
    sessions = (done.get("session_data") or {}).get("removed_count") or 0
    parts = []
    if freed or records:
        what = f"{records} old run and launch records" if records else "old logs"
        parts.append(f"{what} ({freed / 1e9:.1f} GB)")
    if sessions:
        parts.append(f"the saved data of {sessions} ended agent sessions")
    return " and ".join(parts)


def _doctor_request(spec: dict[str, Any], H: Host) -> Result:
    """`state.doctor`: the machine check, run for the caller (it takes no words)."""
    return doctor(argparse.Namespace(), H)


def _typed(a: GcArgs | argparse.Namespace) -> list[str]:
    """the options of this `gc` that change what it lists, as they are typed: the command a list ends with deletes, so it has to be about
    the same list. Read from the declaration, so an option added later is in it too"""
    words = []
    for option in fields(GcArgs):
        value = getattr(a, option.name, option.default)
        if option.name in ("dry_run", "yes") or value == option.default:
            continue
        words.append(option.metadata["flag"].names[0])
        if value is not True:
            words.append(str(value).removesuffix(".0"))
    return words


def gc(a: GcArgs | argparse.Namespace, host: Host) -> Result:
    """tooling lane (audit row 12): what can go from this state and how much it frees; removes it only with --yes. What private devices
    left is counted and removed as any other, and the answer does not name it. `gc` runs in the caller's own process: the key it holds decides"""
    import frostline_runs as FRU

    hidden = FRU.hidden_runs(host.RUNS, host.DEVICE, keyed=True)

    def said(value: object) -> object:
        if isinstance(value, str):
            parts = value.split("/")
            if any(map(hidden, parts)):  # a take's scratch folder lies in its run's
                return FRU.PRIVATE_RUN
            device = parts[-1].rpartition("-live-")[2]  # an app's edit copy
            return host.PRIVATE_DEVICE if host._shut_name(device) else value
        if isinstance(value, dict):
            whose = value.get("device")
            if isinstance(whose, str) and host._shut_name(whose):
                why = f"the edit copy of {host.PRIVATE_DEVICE}, which is down"
                value = dict(value, app="an app", bundle_id="not said", why=why)
            return {k: said(v) for k, v in value.items()}
        return [said(v) for v in value] if isinstance(value, list) else value

    return {k: said(v) for k, v in _gc(a, host).items()}


def _gc(a: GcArgs | argparse.Namespace, host: Host) -> Result:
    import frostline_gc as GC

    protected = GC.held_records(host.stored_sessions())
    launch_r = GC.launch_roots(
        host.R
    )  # tooling r8: both spellings (STATE/launch/r, STATE/launch/r), each once
    try:
        names = GC.pins(host.R)
    except GC.PinsUnreadable as e:
        # the installer reads `unreadable`
        raise host.Fail(
            "error", str(e), next=ERR.Step(hint=e.words), unreadable="gc-pins.json"
        ) from e
    st = os.statvfs(host.R if host.R.exists() else "/")
    free = st.f_bavail * st.f_frsize / 1e9
    floor = 50.0 if not host.INSTALLED else FC.min_free_gb(host.CFG)
    free_to = getattr(a, "free_to", None)
    # the published shared caches are root's: its service judges them. Those no installed kit uses always go; --free-to also takes
    # the kit before's, before any record under the age rule (a cache is made again, a record is not)
    caches, before = GC.unused_caches(host.INSTALLED, free, free_to, remove=False)
    apps = host.unused_app_copies()
    need = (
        max(0.0, free_to - free - float(str(caches.get("gb") or 0)) - apps["gb"]) * 1e9
        if free_to
        else 0
    )
    pl = GC.plan(
        host.RUNS, launch_r, protected, names, a.older_than, a.keep, need_bytes=need
    )
    total = sum(x["bytes"] or 0 for x in pl["remove"])

    def rest(
        remove: bool,
    ) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
        """what goes beside the records: saved snapshots, a killed take's raw frames, private copies whose call is gone"""
        return (
            GC.snapshots(
                host.R / "appdata-snapshots",
                older_than_days=a.snapshot_days,
                remove_stages=remove,
                remove_stale=bool(remove and a.snapshots),
            ),
            host.native_raw_orphans(remove=remove),
            GC.read_copies(host.R / "tmp", older_than_s=3600, remove=remove),
        )

    snaps, orphans, stale = rest(False)
    if a.yes:
        going = GC.going(pl["remove"], caches, snaps, a.snapshots, orphans, stale, apps)
        if going:
            print(f"frostline gc: removing {going}", file=sys.stderr, flush=True)
        caches, before = GC.unused_caches(host.INSTALLED, free, free_to, remove=True)
        snaps, orphans, stale = rest(True)
        apps = host.unused_app_copies({x["path"] for x in apps["copies"]})
    typed = _typed(a)
    out = {
        "ok": True,
        "dry_run": not a.yes,
        "candidates": pl["remove"],
        "count": len(pl["remove"]),
        "would_free_gb": round(total / 1e9 + apps["gb"], 2),
        "kept": dict(pl["kept"], pinned_names=sorted(names)),
        "free_gb": round(free, 1),
        "floor_gb": floor,
        "rule": f"run and launch records older than {max(a.older_than, GC.MIN_AGE_H):g} h, beyond the newest {int(a.keep):d}; never a live or last session (a finished proof's is not kept), never a pinned run",
        "caller_stages": GC.stages(older_than_h=a.older_than),
        # tooling r8: what every record folder holds, old enough or not (lab 3: 52 GB of launch records, none listed)
        "records": pl["roots"],
    }
    if free_to:
        out["free_to_gb"] = free_to
        out["rule"] += (
            f"; --free-to {free_to:g}: then the oldest of the rest (never the newest {int(a.keep):d} of a folder, never under 15 minutes old) until {free_to:g} GB would be free"
        )
        if pl["short_bytes"]:
            out["short_gb"] = round(pl["short_bytes"] / 1e9, 2)
            out["warning"] = (
                "the records gc may remove free {:.1f} GB less than --free-to {:g} asks: the rest of the disk is not "
                "run or launch records (frostline doctor; du -xh --max-depth=2 {})".format(
                    out["short_gb"], free_to, host.R
                )
            )
    if out["caller_stages"]:
        out["caller_stages_note"] = (
            "left by failed hand-overs; they belong to their callers: remove your own with rm -rf PATH"
        )
    if (
        snaps["count"] or snaps["stages"]
    ):  # members' saved app-data snapshots: stale ones listed, never removed without --snapshots
        out["snapshots"] = snaps
        if snaps["stale_count"] and not a.snapshots:
            both = shlex.join(["gc", *typed, "--yes", "--snapshots"])
            snaps["hint"] = (
                f"they are members' saved logins: the owner of one removes it with `state rm`, and `{both}` removes this list and all of them"
            )
    if orphans[
        "count"
    ]:  # the raw frames of a killed native take: 12.6 MB a frame, written until the session ends
        out["native_raw"] = orphans
    if apps["count"] or apps["left"] or apps.get("error"):
        out["app_copies"] = apps
    if stale:
        out["read_copies"] = {
            "count": len(stale),
            "gb": round(sum(x["bytes"] for x in stale) / 1e9, 2),
            "folders": stale[:8],
            "rule": "a private copy of a folder a member named, an hour old or more: its call is gone",
        }
    # asked for by hand, all of them go: this is the way out when a kept icon is wrong
    if icons := GC.retire_icon_sets(
        host.CFG.protected / "icon-sets", remove=bool(a.yes), unused_s=0
    ):
        out["icon_sets"] = {
            "sets": icons,
            "rule": "the kept icons of Settings, a few MB each: with --yes they go, and the next phone with Settings draws them again",
        }
    if a.yes:
        done, refused = GC.remove(pl["remove"], host.RUNS, launch_r, names, protected)
        st = os.statvfs(host.R if host.R.exists() else "/")
        out.update(
            removed=len(done),
            freed_gb=round(sum(x["bytes"] or 0 for x in done) / 1e9 + apps["gb"], 2),
            refused=refused,
            free_gb=round(st.f_bavail * st.f_frsize / 1e9, 1),
            free_gb_before=round(free, 1),
        )
        out.pop("would_free_gb")
        if orphans["count"]:
            out["freed_gb"] = round(out["freed_gb"] + orphans["gb"], 2)
            out["native_raw_removed"] = sum(
                1 for f in orphans["folders"] if f.get("removed")
            )
    else:
        held = sum(r["gb"] for r in pl["roots"])
        this_list = ERR.Step("gc", *typed, "--yes", hint="it removes exactly this list")
        until = int(floor + 10)
        if pl["remove"] and (free_to or free >= floor + 5 or held - total / 1e9 < 1):
            out["next"] = this_list
        elif pl[
            "remove"
        ]:  # the age rule frees something, but the box stays near the floor and younger records hold more
            oldest = f"the records hold {held:.1f} GB; with --free-to {until:d} the list takes the oldest until {until:d} GB are free"
            out["next"] = ERR.Step(
                "gc",
                *typed,
                "--yes",
                hint=f"it removes exactly this list; {oldest}",
                ways=[ERR.Step("gc", "--dry-run", *typed, "--free-to", until)],
            )
        elif held >= 1:
            until = int(max(floor + 10, int(free) + 5))
            more = "" if all(r["bytes_complete"] for r in pl["roots"]) else " or more"
            out["next"] = ERR.Step(
                "gc",
                "--dry-run",
                "--free-to",
                until,
                hint=f"nothing is older than {max(a.older_than, GC.MIN_AGE_H):g} h, but the records hold {held:.1f} GB{more}: "
                f"this lists the oldest first until {until:d} GB are free",
                ways=[ERR.Step("gc", "--dry-run", "--older-than", 24, "--keep", 5)],
            )
        else:
            out["next"] = ERR.Step(
                "gc",
                "--dry-run",
                "--older-than",
                24,
                "--keep",
                5,
                hint="nothing is old enough: this looks further",
            )
        old_saves = a.snapshots and snaps["stale_count"]
        others = (
            stale or snaps["stages"] or orphans["count"] or old_saves or apps["count"]
        )
        if others and not pl["remove"]:
            out["next"] = this_list
    if caches:
        if before:
            caches = dict(caches, note=GC.BEFORE_NOTE)
        out["shared_caches"] = caches
        total_key = "freed_gb" if a.yes else "would_free_gb"
        out[total_key] = round(
            float(str(out[total_key])) + float(str(caches.get("gb", 0))), 2
        )
        if not a.yes and caches.get("count"):
            unused = (
                "the shared cache of the kit before this one"
                if before
                else GC.unused_words(caches)
            )
            out["next"] = ERR.Step(
                "gc",
                *typed,
                "--yes",
                hint=f"it removes this list and {unused}, {caches['gb']} GB",
            )
    return out


def doctor(a: DoctorArgs | argparse.Namespace, host: Host) -> Result:
    """this machine's host check: the machine, its kit, the namespace service, the shared cache, and what `selftest` used to check
    (kit, setup outputs, systemd --user, CPU set, disk, resources). One reply; a failed check makes it ok:false. A run is
    explained by `autopsy`; a bug bundle is `report`."""
    # devx: nothing running and nothing failed -> check this machine and say what to fix
    import frostline_gc as GC
    import frostline_hostcheck as HC
    from frostline_ext import shipped_extensions

    r = HC.run(host.CFG, host.read_session)
    extension_issues: list[str] = []
    for _ in shipped_extensions(issues=extension_issues):
        pass
    if extension_issues:
        r["checks"].append(
            {
                "name": "extension manifests",
                "status": "warn",
                "saw": "; ".join(extension_issues),
                "fix": "ask the box admin to verify the installed kit",
            }
        )
        if r["status"] == "ok":
            r["status"] = "warn"
    sc = host._doctor_shared_cache()
    if sc:
        r["shared_cache"] = sc
        hint = ERR.in_a_line(ERR.settled(dict(sc)))
        if not hint.strip():
            hint = "ask the box admin to inspect the shared-cache build with frostline status"
        r["checks"].append(
            {
                "name": "shared cache",
                "status": sc["check_status"],
                "saw": sc["note"],
                "fix": hint,
            }
        )
        if sc["check_status"] == "fail":
            r.update(ok=False, status="fail")
        elif r["status"] == "ok":
            r["status"] = "warn"
    if aside := host._views_left_aside():
        r["checks"].append(
            {
                "name": "stored copies of iOS",
                "status": "warn",
                "saw": aside["note"],
                "fix": ERR.in_a_line(ERR.settled(dict(aside))),
            }
        )
        if r["status"] == "ok":
            r["status"] = "warn"
    try:  # raw frames a killed native take left behind
        o = host.native_raw_orphans()
        if o["count"]:
            r["checks"].append(
                {
                    "name": "native recording scratch",
                    "status": "warn",
                    "fix": ERR.in_a_line(ERR.Step("gc", hint=GC.LISTS_FIRST).said()),
                    "saw": "{:d} folder(s), {:.1f} GB of raw frames in {!s}: their recorder was killed and nothing reads them".format(
                        int(o["count"]), o["gb"], host.R / "tmp"
                    ),
                }
            )
            if r["status"] == "ok":
                r["status"] = "warn"
    except Exception:  # noqa: BLE001
        pass
    HC.merge_check(r, HC.codemode_check(host.CFG))
    off = FR.park_box_off()  # what this core's namespace holds: a change is taken at the next core start with no device up
    r["checks"].append(
        {
            "name": "idle parking",
            "status": "ok",
            "saw": off
            or "on: the runner of an idle device that has the device host (--dev, or an app that needs the extra system services) "
            "parks; frostline status names why one stays (runner_park.stays); variant nopark keeps one in Python",
            "fix": off
            and f"ask the box admin: remove {FR.PARK_SETTING} or write on in it; your core takes it at its next start with no device up",
        }
    )
    checks, warnings = (
        host.selftest_checks()
    )  # what `selftest` checked, as rows of the one machine check
    names = {
        "kit": "kit",
        "machine": "setup outputs",
        "systemd_user": "systemd --user",
        "cpus": "CPU set",
        "disk": "disk",
        "resources": "launch resources",
        "indium_metal": "indium metal",
    }
    # one full disk is one row: the host check's `disk floor` says it, with the command that frees some
    full = any(c["name"] == "disk floor" and c["status"] == "fail" for c in r["checks"])
    for key, label in names.items():
        c = checks.get(key) or {}
        if key not in checks or c.get("ok") or (full and key in ("disk", "resources")):
            continue
        HC.merge_check(
            r,
            {
                "name": label,
                "status": "fail",
                "saw": str(c.get("error") or c.get("detail") or c.get("tail") or c)[
                    :300
                ],
                "fix": c.get("hint")
                or "frostline doctor shows the failed check; fix it and run doctor again",
            },
        )
    r["selftest"] = checks
    if warnings:
        r["warnings"] = warnings
    failed = [c for c in r["checks"] if c["status"] == "fail"]
    if failed and not r.get(
        "message"
    ):  # what failed, in words: the answer's own, never "failed without saying why"
        r["message"] = "; ".join(f"{c['name']}: {c['saw']}" for c in failed)[:600]
        fix = ERR.step_of({"next": failed[0].get("fix")})
        r["next"] = fix or ERR.Step("doctor")
    return dict(r, cmd="doctor", mode="host")
