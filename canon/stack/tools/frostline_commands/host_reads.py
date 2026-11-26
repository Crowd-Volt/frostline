"""CLI declarations and effects for host reads."""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import frostline_config as FC
import frostline_devices as DEV
import frostline_human as H
import frostline_labels as LBL
import frostline_users as USERS

from .host import Host
from .schema import Result
from .specs import APPS as APPS
from .specs import DEVICES as DEVICES
from .specs import DOCTOR as DOCTOR
from .specs import GC as GC
from .specs import PS as PS
from .specs import AppsArgs as AppsArgs
from .specs import DevicesArgs as DevicesArgs
from .specs import DoctorArgs as DoctorArgs
from .specs import GcArgs as GcArgs
from .specs import PsArgs as PsArgs


def apps(a: AppsArgs | argparse.Namespace, host: Host) -> Result:
    return {
        "ok": True,
        "apps": host.apps_with_up_names(H.list_apps(host.CFG), H.CALLER),
        "dir": str(H.apps_dir(host.CFG)),
    }


def ps(a: PsArgs | argparse.Namespace, host: Host) -> Result:
    """tooling lane (audit row 7): what is up on this box, whose, how old, and what is left over"""
    import frostline_ps as PS

    sessions = host._ps_sessions(readable=True)
    try:
        processes = PS.scan(deadline=host.time.monotonic() + 5)
    except TimeoutError as error:
        raise host.Fail(
            "timeout",
            "process inspection did not finish within 5 seconds",
            phase="process-inspection",
            next="retry frostline ps",
        ) from error
    except OSError as error:
        raise host.Fail(
            "internal",
            "cannot inspect the host process table",
            phase="process-inspection",
            next="frostline doctor",
        ) from error
    out = PS.table(sessions, processes, host.CALLER if host.MULTI else None)
    if USERS.multi_user() and not USERS.read_actor()[1]:
        out[
            "leftover"
        ] = []  # process paths with no authorized session have no readable provenance
    try:  # lab 5 r16: forwards per device (address:port -> the owner's laptop)
        import frostline_forward as FWD

        for row in out["devices"]:
            devdir = (
                host.AGENT_ROOT / "devices" / row["device"]
                if row.get("device")
                else host.STATE
            )
            fl = FWD.listing(host._forward_dir(devdir))
            if fl:
                row["forwards"] = host._forward_rows(
                    devdir,
                    [
                        {
                            "id": x["id"],
                            "reach": x["reach"],
                            "name": x.get("name"),
                            "name_mapped": x.get("name_mapped"),
                        }
                        for x in fl
                    ],
                )
    except Exception:  # noqa: BLE001
        pass
    res = {
        "ok": True,
        "devices": out["devices"],
        "live": len([d for d in out["devices"] if not d.get("internal")]),
        "leftover": out["leftover"],
        "clean": not out["leftover"],
    }
    res["status"] = "running" if res["devices"] or res["leftover"] else "empty"
    if res["status"] == "empty":
        last = host.read_session() or {}
        failed = last.get("state") == "failed" or (
            last.get("state") in ("launching", "ready")
            and last.get("app_exited_before_ui")
        )
        if (
            failed
            and not last.get("orphaned")
            and not USERS.read_denial(host.AGENT_ROOT, host.DEVICE, last)
        ):
            res["status"] = "launch-failed"
            res["launch_failure"] = {"session": last.get("id"), "device": host.DEVICE}
            res["next"] = "frostline doctor --last"
    if out["leftover"]:
        res["next"] = PS.leftover_next(out["leftover"])
    elif out["devices"] and "next" not in res:
        res["next"] = (
            "frostline down --all --wait   (stops your devices and checks nothing is left)"
        )
    return res


def devices(a: DevicesArgs | argparse.Namespace, host: Host) -> Result:
    """lab 4 L4-0097: every device's session (and the solo one); `devices types` lists the supported device profiles."""
    if getattr(a, "action", None) == "types":
        return {
            "ok": True,
            "default": DEV.DEFAULT_ID,
            "types": DEV.list_types(host._devices_dir()),
        }
    rows = []
    for p in host.session_files():
        try:
            s = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        alive = host.supervisor_alive(s)
        dname = s.get("device") or (
            None if p.parent == host.AGENT_ROOT else p.parent.name
        )
        if USERS.read_denial(host.AGENT_ROOT, dname, s):
            continue
        rows.append(
            {
                "device": dname,
                "session": s.get("id"),
                "label": LBL.shown(s, alive=alive),
                # lab 4 L4-0224: who it belongs to (the ownership store; None: the solo session, the runtime's devices, single-user)
                "owner": USERS.read_owner(p.parent) if dname else None,
                # lab 3 v62 (L3-0340): the runtime's own device (the background shared-cache build and its order and
                # LaunchServices passes): tools need not know its name to tell it from a user's session
                "internal": dname == host.BG_DEVICE,
                "state": s.get("state")
                if alive or s.get("state") in ("ended", "failed")
                else "orphaned",
                "orphaned": not alive and s.get("state") not in ("ended", "failed"),
                "app": (s.get("app") or {}).get("app_name")
                or ("demoapp" if s.get("id") else None),
                "device_type": host.session_device_type(s),
                "prefix": s.get("prefix"),
                "run": s.get("run"),
                "profile": "lean"
                if "lean" in (s.get("variant") or "").split("+")
                else "warm",
                "cpu_budget": {
                    k: (s.get("cpu_budget") or {}).get(k)
                    for k in ("mode", "cpus", "pool_cpus")
                }
                if s.get("state") not in ("ended", "failed") and s.get("cpu_budget")
                else None,
            }
        )
    for row in (
        rows
    ):  # a member's u<uid>-NAME device is NAME to them (frostline_users.member_device)
        owner, name = row["owner"], row["device"]
        if (
            isinstance(owner, str)
            and isinstance(name, str)
            and (shown := USERS.shown_device(owner, name)) != name
        ):
            row["name"] = shown
    if host.IN_RUN and host.MULTI:
        actor = USERS.read_actor()[0]
        rows = [
            row
            for row in rows
            if actor is not None and row["owner"] == actor and not row["internal"]
        ]
    fr = (
        host._bg_frozen_rec()
    )  # canon4.16: the background build waits while the user works
    for r in rows:
        if (
            r.get("device") == host.BG_DEVICE
            and fr
            and r["state"] not in ("ended", "failed")
        ):
            r["paused"] = {
                "why": "an app is starting"
                if fr.get("launching")
                else "waiting while you use frostline",
                "until": None
                if fr.get("launching")
                else time.strftime("%H:%M:%S", time.localtime(fr.get("hold_until", 0))),
            }
    live = sum(1 for r in rows if r["state"] not in ("ended", "failed", "orphaned"))
    out = {
        "ok": True,
        "devices": rows,
        "host_cpus": host.cpu_text(host.host_cpus()),
        "live": live,
    }
    if not getattr(a, "all", True):
        # DOGFOOD run-1 #18: a box that ran many sessions listed every old record (19 rows for 1 live). Ended and failed
        # records and the runtime's own device are left out unless --all; an orphaned session stays (it needs a down).
        shown = [
            r
            for r in rows
            if r["state"] not in ("ended", "failed") and not r["internal"]
        ]
        if len(shown) < len(rows):
            out["not_listed"] = (
                f"{int(len(rows) - len(shown)):d} ended or internal (--all lists them)"
            )
        out["devices"] = shown
    return out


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
    for (
        sp
    ) in host.session_files():  # live sessions and the last session of every device
        try:
            s = json.loads(sp.read_text())
        except (OSError, ValueError):
            continue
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

    if getattr(a, "bundle", False):
        return host._doctor_bundle(a)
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
        if host.HUMAN:
            print("\n".join(HC.render(host.UIO, r)))
            sys.exit(0 if r["ok"] else host.EXIT["error"])
        return dict(r, cmd="doctor", mode="host")
    if USERS.multi_user():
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
    if namespace and namespace["status"] == "fail":
        mod.HOST_CHECKS = [namespace]  # ty: ignore[missing-attribute] - dynamically loaded doctor script
        if host.HUMAN and not a.stdout:
            print(
                "{} {}\n  {}".format(
                    host.UIO.mark("fail"), namespace["saw"], namespace["fix"]
                )
            )
    argv = [run, "--stdout"] if a.stdout else [run, "-o", os.path.join(run, "doctor")]
    if (
        live and s.get("run") and str(Path(s["run"]).resolve()) == run
    ):  # DOGFOOD-3 F4: the live answer status and run show give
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
        try:
            report["disk"] = host.doctor_disk(
                run, s
            )  # free space and inodes per file system the run wrote to
        except Exception:  # noqa: BLE001 - advisory
            pass
        if host.HUMAN and not a.stdout:
            r = report["runs"][0]
    except (ValueError, IndexError, KeyError):
        print(buf.getvalue(), end="")
        sys.exit(rc or 0)
    if not host.HUMAN or a.stdout:
        if sc.get("background") == "failed":
            report["shared_cache"] = sc
        print(json.dumps(report))
        sys.exit(rc or 0)
    if sc.get("background") == "failed":
        print("{} {}. Next: {}".format(host.UIO.mark("warn"), sc["note"], sc["next"]))
    fs = r.get("findings") or []
    print(
        "{} Launch {}: {}".format(
            host.UIO.mark(
                "ok" if r.get("outcome") in ("ok", "ready", "pass") else "warn"
            ),
            Path(run).name,
            r.get("outcome"),
        )
    )
    for line in (
        r.get("limits_hit") or []
    ):  # tooling lane: a bound of ours this run hit, before every other finding
        print("  {} {}".format(host.UIO.mark("warn"), line))
    for f in (fs if isinstance(fs, list) else [])[:5]:
        t = (
            f.get("title") or f.get("summary") or f.get("id")
            if isinstance(f, dict)
            else str(f)
        )
        print(f"  · {str(t)[:140]}")
    for d in report.get("disk") or []:
        print(
            "  Disk    {} {}: {:.2f} GB free{}".format(
                d.get("what"),
                d.get("path"),
                d["free_gb"],
                ", {}% of inodes".format(d["inodes_free_pct"])
                if d.get("inodes_free_pct") is not None
                else "",
            )
        )
    if r.get("report"):
        print("  Report  {}".format(r["report"]))
    sys.exit(rc or 0)
