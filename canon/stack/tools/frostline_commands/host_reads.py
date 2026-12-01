"""CLI declarations and effects for host reads."""

import argparse
import json
import os
from pathlib import Path
from typing import Any

import frostline_config as FC
import frostline_users as USERS

from .host import Host
from .schema import Result
from .specs import APPS as APPS
from .specs import DEVICES as DEVICES
from .specs import DOCTOR as DOCTOR
from .specs import GC as GC
from .specs import PS as PS
from .specs import VERSION as VERSION
from .specs import AppsArgs as AppsArgs
from .specs import DevicesArgs as DevicesArgs
from .specs import DoctorArgs as DoctorArgs
from .specs import GcArgs as GcArgs
from .specs import PsArgs as PsArgs


def served_by_core(_a: object, host: Host) -> Result:
    """apps, devices and ps are served by frostline-core itself (Go handlers); the Python CLI never runs them."""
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
    "state.doctor": {"run", "host", "last", "stdout", "bisect", "max_launches"},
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
    if method == "state.status":
        return status.extras(H)
    if method == "state.background":
        sc = H._shared_cache_state()
        r = dict(
            background=H._background_state(), shared_cache=sc, ready=H._cache_ready(sc)
        )
        return dict(r, devices_up=len(S.live(include_internal=False)))
    if method == "state.app-pid":
        s = H.require_read(H.read_session(), H.DEVICE)
        alive = bool(s) and H.supervisor_alive(s)
        return {"app_pid": H.app_pid(s) if s and s.get("frames") and alive else None}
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
    px, pid = str(s.get("prefix") or ""), H.app_pid(s)
    pids = sorted(r["pid"] for r in S.scan() if px and r.get("prefix") == px)
    if pid and pid not in pids:
        pids.append(pid)
    if not pids:
        none = "no process of this device is running"
        raise H.Fail("gone", none, next="frostline status")
    log = os.path.join(s["app_run"], "stderr.log") if s.get("app_run") else None
    on = bool(s.get("framestats"))
    return ST.measure(s, pids, pid, float(seconds), H.frames(s), log, enabled=on)


def _threads(H: Host, seconds: float) -> Result:
    """canon4.7 H09: a thread and darlingserver microthread snapshot of the running session (RUN/stallsnap/<n>-manual/), asked of the
    snapshotter the supervisor started."""
    import time

    s = H.require_read(H.read_session(), H.DEVICE)
    if not s or s.get("state") in ("ended", "failed"):
        raise H.Fail("no-session", "no running session")
    snaps = Path(s["run"]) / "stallsnap"
    before = {p.name for p in snaps.glob("*")} if snaps.is_dir() else set()
    H.stall_request(s, "manual")
    deadline = time.time() + seconds
    while time.time() < deadline:
        new = (
            [
                p
                for p in snaps.glob("*")
                if p.name not in before and (p / "done").exists()
            ]
            if snaps.is_dir()
            else []
        )
        if new:
            summ = json.loads((new[0] / "summary.json").read_text())
            return {
                "ok": True,
                "snapshot": str(new[0]),
                "processes": summ.get("processes"),
                "darlingserver_microthreads": summ.get("darlingserver_microthreads"),
            }
        time.sleep(0.25)
    raise H.Fail(
        "timeout",
        f"no snapshot within {seconds:.0f} s (is stallsnap running? see RUN/stallsnap.log)",
    )


def _doctor_request(spec: dict[str, Any], H: Host) -> Result:
    """`state.doctor`: the verb's typed words (the run it names, --host, --last, --stdout, --bisect and its bound), run for the caller."""
    run = spec.get("run")
    flags = {k: spec.get(k, False) for k in ("host", "last", "stdout", "bisect")}
    bound = spec.get("max_launches")
    if (
        run is not None
        and not isinstance(run, str)
        or any(not isinstance(v, bool) for v in flags.values())
        or (
            bound is not None
            and (isinstance(bound, bool) or not isinstance(bound, int))
        )
    ):
        raise H.Fail("usage", "the runtime's doctor request is not as expected")
    ns = argparse.Namespace(run=run, max_launches=bound, **flags)
    if ns.bisect:
        H._owner_gate("doctor", H.OWNER_FORCE, sub=None)
    return doctor(ns, H)


def gc(a: GcArgs | argparse.Namespace, host: Host) -> Result:
    """tooling lane (audit row 12): what can go from this state and how much it frees; removes it only with --yes"""
    import frostline_gc as GC

    if (
        host.MULTI
        and not host.GATED
        and host.CALLER
        and not USERS.is_admin(host.CALLER)
    ):
        raise host.Fail(
            "permission",
            f"gc looks at every member's runs: it is for admins (group {USERS.ADMIN_GROUP})",
            next="frostline run list   (your own runs)",
        )
    protected = []
    for s in (
        host.stored_sessions().values()
    ):  # live sessions and the last session of every device
        protected += [s.get("run"), s.get("app_run")]
    launch_r = GC.launch_roots(
        host.R
    )  # tooling r8: both spellings (STATE/demoapp-launch/r, STATE/launch/r), each once
    names = GC.pins(host.R)
    st = os.statvfs(host.R if host.R.exists() else "/")
    free = st.f_bavail * st.f_frsize / 1e9
    floor = 50.0 if not host.INSTALLED else FC.min_free_gb(host.CFG)
    free_to = getattr(a, "free_to", None)
    need = max(0.0, free_to - free) * 1e9 if free_to else 0
    pl = GC.plan(
        host.RUNS, launch_r, protected, names, a.older_than, a.keep, need_bytes=need
    )
    total = sum(x["bytes"] or 0 for x in pl["remove"])
    out = {
        "ok": True,
        "dry_run": not a.yes,
        "candidates": pl["remove"],
        "count": len(pl["remove"]),
        "would_free_gb": round(total / 1e9, 2),
        "kept": dict(pl["kept"], pinned_names=sorted(names)),
        "free_gb": round(free, 1),
        "floor_gb": floor,
        "rule": f"run and launch records older than {max(a.older_than, GC.MIN_AGE_H):g} h, beyond the newest {int(a.keep):d}; never a live or last session, never a pinned run",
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
                "run or launch records (frostline doctor --host; du -xh --max-depth=2 {})".format(
                    out["short_gb"], free_to, host.R
                )
            )
    if out["caller_stages"]:
        out["caller_stages_note"] = (
            "left by failed hand-overs; they belong to their callers: remove your own with rm -rf PATH"
        )
    snaps = GC.snapshots(
        host.R / "appdata-snapshots",
        older_than_days=a.snapshot_days,
        remove_stages=bool(a.yes),
        remove_stale=bool(a.yes and a.snapshots),
    )
    if (
        snaps["count"] or snaps["stages"]
    ):  # members' saved app-data snapshots: stale ones listed, never removed without --snapshots
        out["snapshots"] = snaps
        if snaps["stale_count"] and not (a.yes and a.snapshots):
            snaps["next"] = (
                "frostline gc --yes --snapshots   (removes these stale snapshots: members' saved logins), or the owner: frostline snapshot rm NAME"
            )
    orphans = host.native_raw_orphans(remove=bool(a.yes))
    if orphans[
        "count"
    ]:  # the raw frames of a killed native take: 12.6 MB a frame, written until the session ends
        out["native_raw"] = orphans
    stale = GC.read_copies(
        host.R / "tmp", older_than_s=3600, remove=bool(a.yes)
    )  # private copies of members' folders a killed strip/motion/mux left
    if stale:
        out["read_copies"] = {
            "count": len(stale),
            "gb": round(sum(x["bytes"] for x in stale) / 1e9, 2),
            "folders": stale[:8],
            "rule": "a private copy of a folder a member named, an hour old or more: its call is gone",
        }
    if a.yes:
        done, refused = GC.remove(pl["remove"], host.RUNS, launch_r, names, protected)
        st = os.statvfs(host.R if host.R.exists() else "/")
        out.update(
            removed=len(done),
            freed_gb=round(sum(x["bytes"] or 0 for x in done) / 1e9, 2),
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
        yes = "frostline gc %s--yes   (removes exactly this list)" % (
            f"--free-to {free_to:g} " if free_to else ""
        )
        if pl["remove"] and (free_to or free >= floor + 5 or held - total / 1e9 < 1):
            out["next"] = yes
        elif pl[
            "remove"
        ]:  # the age rule frees something, but the box stays near the floor and younger records hold more
            out["next"] = (
                yes
                + f", or frostline gc --dry-run --free-to {int(floor + 10):d}   (the records hold {held:.1f} GB; this takes the oldest until {int(floor + 10):d} GB are free)"
            )
        elif held >= 1:
            out["next"] = (
                "nothing is older than {:g} h, but the records hold {:.1f} GB{!s}: frostline gc --dry-run --free-to {:d}   (the oldest first until {:d} GB are free), or --older-than 24 --keep 5".format(
                    max(a.older_than, GC.MIN_AGE_H),
                    held,
                    "" if all(r["bytes_complete"] for r in pl["roots"]) else " or more",
                    int(max(floor + 10, int(free) + 5)),
                    int(max(floor + 10, int(free) + 5)),
                )
            )
        else:
            out["next"] = (
                "nothing old enough: frostline gc --dry-run --older-than 24 --keep 5 looks further"
            )
        if orphans["count"] and not pl["remove"]:
            out["next"] = (
                "frostline gc --yes   (removes the {:.1f} GB of raw frames a killed native take left in {})".format(
                    orphans["gb"], host.R / "tmp"
                )
            )
    return out


def doctor(a: DoctorArgs | argparse.Namespace, host: Host) -> Result:
    """canon4.6: the compatibility report of one run (stack/tools/frostline_doctor.py = frostline-doctor 1.0.0): ranked
    missing links, root-cause signatures, resource trends. Default RUN = the current/last session's run directory;
    writes RUN/doctor/doctor.{json,md} unless --stdout. Read-only on the run's files."""
    import importlib.util

    if getattr(a, "bisect", False):
        return host._doctor_bisect(a)
    run = a.run
    s = host.read_session()
    live = (
        bool(s)
        and s.get("state") not in ("ended", "failed")
        and host.supervisor_alive(s)
    )
    failed = bool(s) and s.get("state") == "failed"
    if getattr(a, "host", False) or (
        not run and not live and not failed and not getattr(a, "last", False)
    ):
        # devx: nothing running and nothing failed -> check this machine and say what to fix
        import frostline_hostcheck as HC
        from frostline_ext import shipped_extensions

        r = HC.run(host.CFG, host.visible_session)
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
            hint = sc.get("next")
            if not isinstance(hint, str) or not hint.strip():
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
        try:  # raw frames a killed native take left behind
            o = host.native_raw_orphans()
            if o["count"]:
                r["checks"].append(
                    {
                        "name": "native recording scratch",
                        "status": "warn",
                        "fix": "frostline gc --yes",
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
        HC.merge_check(r, HC.service_group_check())
        return dict(r, cmd="doctor", mode="host")
    if run or USERS.multi_user():
        # a run of this box's runs folder, named as every run verb names one (a name, or the folder's own path): never any other
        # directory, whoever the caller is
        _, selected_run, _, s = host._run_arg(run or "last")
        run = str(selected_run)
        live = (
            bool(s)
            and s.get("state") not in ("ended", "failed")
            and host.supervisor_alive(s)
        )
    elif not run:
        if not s:
            raise host.Fail(
                "no-session", "no launch to explain yet", next="frostline doctor --host"
            )
        run = s["run"]
    run = str(Path(run).resolve())
    if not os.path.isdir(run):
        raise host.Fail("usage", f"not a directory: {run}")
    spec = importlib.util.spec_from_file_location(
        "fl_doctor",
        str(Path(host.entry_file).resolve().with_name("frostline_doctor.py")),
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    import frostline_hostcheck as HC

    namespace = HC.launch_namespace_check(host.CFG)
    failed_ns = bool(namespace and namespace["status"] == "fail")
    if failed_ns:
        mod.HOST_CHECKS = [namespace]  # ty: ignore[missing-attribute] - dynamically loaded doctor script
    argv = [run, "--stdout"] if a.stdout else [run, "-o", os.path.join(run, "doctor")]
    if (
        live and s.get("run") and str(Path(s["run"]).resolve()) == run
    ):  # DOGFOOD-3 F4: what status and run show say
        try:
            import frostline_runs as FRU

            mod.LIVE_APP_GONE = FRU.app_gone(s, True)  # ty: ignore[missing-attribute]
        except Exception:  # noqa: BLE001 - advisory
            pass
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = mod.main(argv)
    sc = host._shared_cache_state()
    try:
        report = json.loads(buf.getvalue().strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {
            "raw": buf.getvalue(),
            "_exit": rc or 0,
        }  # the Go verb prints it as the report printed it
    report["run_dir"] = run
    with contextlib.suppress(
        Exception
    ):  # advisory: free space and inodes per file system the run wrote to
        report["disk"] = host.doctor_disk(run, s)
    if sc.get("background") == "failed":
        report["shared_cache"] = sc
    if failed_ns and namespace:
        report["launch_namespace"] = namespace
    return dict(report, _exit=rc or 0)
