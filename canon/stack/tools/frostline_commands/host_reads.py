"""CLI declarations and effects for host reads."""

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import frostline_config as FC
import frostline_devices as DEV
import frostline_human as H
import frostline_labels as LBL
import frostline_users as USERS

from .host import Host
from .schema import CodeMode, Command, Result, Route, flag


@dataclass(frozen=True, slots=True)
class AppsArgs:
    """This command has no command-specific options."""


def apps(a: AppsArgs | argparse.Namespace, host: Host) -> Result:
    return {
        "ok": True,
        "apps": host.apps_with_up_names(H.list_apps(host.CFG), H.CALLER),
        "dir": str(H.apps_dir(host.CFG)),
    }


APPS = Command(
    name="apps",
    args_type=AppsArgs,
    handler=apps,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="list installed apps",
    examples=("frostline apps", "frostline apps --json"),
    manifest_routes={
        "apps": {"cli": ["apps"], "scope": ["drive", "install"], "pos": [], "flags": {}}
    },
    manifest_verbs={
        "apps": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.apps.r_apps",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 30,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["apps", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class PsArgs:
    """This command has no command-specific options."""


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


PS = Command(
    name="ps",
    args_type=PsArgs,
    handler=ps,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="what is up on this box: devices, whose, how old, time left, and processes left over from ended sessions",
    examples=(
        "frostline ps --json",
        "frostline down --all --wait   (stop your devices and check nothing is left)",
    ),
    manifest_routes={"ps": {"cli": ["ps"], "scope": "drive", "pos": [], "flags": {}}},
    manifest_verbs={
        "ps": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_forward.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_ps.py",
                "frostline_users.py",
            ],
            "policy": ["ps", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class DevicesArgs:
    action: str | None = flag(
        None,
        "action",
        nargs="?",
        choices=("types",),
        help="types: list the supported device types and screen sizes",
    )
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="also ended and failed sessions and the runtime's own background device",
    )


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
                # lab 4 L4-0224: who it belongs to (owner.json; None: the solo session, the runtime's devices, single-user)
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


DEVICES = Command(
    name="devices",
    args_type=DevicesArgs,
    handler=devices,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    summary="the devices on this host in use: session, state, CPU budget (lab 4 L4-0097); --all adds ended ones; `devices types` lists screen sizes",
    code_mode=CodeMode(
        ((),),
        "FrostlineResult & { devices: { device?: string | null; state?: string; app?: string; profile?: string }[]; truncated: boolean }",
        doc="List up to 64 devices visible to this account.",
    ),
    manifest_routes={
        "devices": {"cli": ["devices"], "scope": "drive", "pos": [], "flags": {}}
    },
    manifest_verbs={
        "devices": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.devices.r_devices",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 30,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_devices.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_labels.py",
                "frostline_parser.py",
                "frostline_users.py",
            ],
            "policy": ["devices", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class GcArgs:
    dry_run: bool = flag(
        False,
        "--dry-run",
        action="store_true",
        help="list what would go (the default without --yes)",
    )
    yes: bool = flag(
        False,
        "--yes",
        action="store_true",
        help="remove exactly the listed records (and the dead hidden stages of snapshot saves)",
    )
    snapshots: bool = flag(
        False,
        "--snapshots",
        action="store_true",
        help="with --yes: also remove the stale app-data snapshots listed under `snapshots` (members' saved logins; without this flag they are only listed)",
    )
    snapshot_days: float = flag(
        30.0,
        "--snapshot-days",
        metavar="DAYS",
        help="an app-data snapshot older than this is stale (default 30)",
        convert=float,
    )
    older_than: float = flag(
        72.0,
        "--older-than",
        metavar="HOURS",
        help="only records older than this (default 72; never under 0.25: a record that young may still be written)",
        convert=float,
    )
    keep: int = flag(
        20,
        "--keep",
        metavar="N",
        help="always keep the newest N of each kind (default 20)",
        convert=int,
    )
    free_to: float | None = flag(
        None,
        "--free-to",
        metavar="GB",
        help="beyond the age rule, also take the oldest of the remaining records until this many GB would be free (never the newest --keep of a folder, a record under 15 minutes old, a pinned or a live run); `records` in the result says what each folder holds",
        convert=float,
    )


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


GC = Command(
    name="gc",
    args_type=GcArgs,
    handler=gc,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="what Frostline keeps on disk that can go (old run and launch records), how much it frees, what each record folder holds, free space against the floor; removes only with --yes, never a pinned or live run",
    examples=(
        "frostline gc --dry-run",
        "frostline gc --dry-run --older-than 24 --keep 5",
        "frostline gc --yes",
        "frostline gc --dry-run --free-to 60   (the oldest records first until 60 GB are free)",
        "touch RUN/PINNED   (keep a run for good; names also in STATE/gc-pins.json or FROSTLINE_GC_PIN)",
    ),
    manifest_verbs={
        "gc": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.gc.r_gc",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_config.py",
                "frostline_core.py",
                "frostline_gc.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_users.py",
            ],
            "policy": ["gc", "plan"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class DoctorArgs:
    run: str | None = flag(None, "run", nargs="?")
    host: bool = flag(
        False,
        "--host",
        action="store_true",
        help="check this machine even when a launch could be explained",
    )
    last: bool = flag(
        False,
        "--last",
        action="store_true",
        help="explain the last launch even if it ended normally",
    )
    bisect: bool = flag(
        False,
        "--bisect",
        action="store_true",
        help="after a failed launch: find which option it was by launching Settings, the app with default options, then one option at a time (each launch is ended again; needs the device free)",
    )
    max_launches: int = flag(
        8,
        "--max-launches",
        help="with --bisect: stop after this many launches (default 8)",
        convert=int,
    )
    bundle: bool = flag(
        False,
        "--bundle",
        action="store_true",
        help="write one redacted, audited .tar.gz to attach to a bug report: versions, kit sha, this check, the last launch's doctor report and logs (secure text and tokens removed; never uploads)",
    )
    out: str | None = flag(
        None, "--out", help="with --bundle: the folder to write it in (default: .)"
    )
    redact: str | None = flag(
        None,
        "--redact",
        help="with --bundle: a JSON file of extra secret values to remove",
    )
    stdout: bool = flag(False, "--stdout", action="store_true")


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

        r = HC.run(host.CFG, host.visible_session)
        sc = host._shared_cache_state()
        if sc.get("background") == "failed":
            r["shared_cache"] = sc
            r["checks"].append(
                {
                    "name": "shared cache",
                    "status": "warn",
                    "saw": sc["note"],
                    "fix": sc["next"],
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


DOCTOR = Command(
    name="doctor",
    args_type=DoctorArgs,
    handler=doctor,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        "frostline doctor            check this machine (no app running) or explain the last launch",
        "frostline doctor RUN_DIR",
    ),
    manifest_routes={
        "doctor": {
            "cli": ["doctor", "--stdout"],
            "scope": "drive",
            "pos": ["RUN"],
            "flags": {"--last": "F", "--out": "PO", "--host": "F", "--bundle": "F"},
            "writes": False,
            "admin_flags": {"--bisect": "F", "--max-launches": "N:8"},
            "writes_flags": ["--bundle"],
        }
    },
    manifest_verbs={
        "doctor": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/host_reads.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_doctor.py",
                "frostline_guard.py",
                "frostline_hostcheck.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_runs.py",
                "frostline_users.py",
            ],
            "policy": ["doctor", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)

COMMANDS = (APPS, PS, DEVICES, GC, DOCTOR)
