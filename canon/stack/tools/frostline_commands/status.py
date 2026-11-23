"""Declaration and handler for frostline status."""

import contextlib
import json
import time
from dataclasses import dataclass
from pathlib import Path

from .host import Host
from .schema import Command, Result, Route, Visibility, flag


@dataclass(frozen=True, slots=True)
class StatusArgs:
    bundle_proof: bool = flag(
        False, "--bundle-proof", action="store_true", visibility=Visibility.HIDDEN
    )
    broker_view_url: bool = flag(
        False, "--broker-view-url", action="store_true", visibility=Visibility.HIDDEN
    )


def run(a: StatusArgs, host: Host) -> Result:
    session = host.read_session()
    if getattr(a, "broker_view_url", False):
        from frostline_run_verbs import checked_viewer_url

        return checked_viewer_url(
            host.DEVICE, session, host.run_owner_refusal, host.require_read, host.Fail
        )
    if host.RUN_OWNER_ONLY and host.MULTI and session is None:
        if refused := host.run_owner_refusal(host.DEVICE, "status"):
            raise host.Fail("permission", refused[0])
        return {"ok": True, "state": "none"}
    s = host.require_read(session, host.DEVICE)
    if not s:
        bg = host._background_state()
        sc = host._shared_cache_state()
        res = {
            "ok": True,
            "session": None,
            "state": "none",
            "config": host.cmd_status_config(),
            "shared_cache": dict(sc, ready=host._cache_ready(sc)),
            "background": bg,
            "shutdown_resources": {
                "runtime_stopped": None,
                "private_mounts": "unknown",
                "retained_shared_caches": [],
                "errors": ["no-session"],
                "cleanup_verified": False,
            },
        }
        try:  # raw frames a killed native take left behind (advisory: it never fails a status)
            o = host.native_raw_orphans()
            if o["count"]:
                res["orphaned_raw"] = {
                    "count": o["count"],
                    "gb": o["gb"],
                    "next": "frostline gc --yes",
                }
        except Exception:  # noqa: BLE001
            pass
        try:  # advisory data: it never fails a status
            res["limits"] = host.status_limits(None)
        except Exception:  # noqa: BLE001
            pass
        return res
    alive = host.supervisor_alive(s)
    out = {
        "ok": True,
        "session": s["id"],
        "state": s.get("state")
        if alive or s.get("state") in ("ended", "failed")
        else "orphaned",
        "run": s["run"],
        "variant": s.get("variant"),
        "profile": "lean" if "lean" in (s.get("variant") or "").split("+") else "warm",
        "supervisor_alive": alive,
        "reason": s.get("reason"),
        "ready_by": s.get("ready_by"),
        "config": host.cmd_status_config(),
        "device": host.DEVICE,
    }
    if hasattr(host, "session_device_type"):
        dt = host.session_device_type(s)
        dw, dh = dt["points"]
        out["device_type"] = dt
        out["screen"] = {
            "points": [dw, dh],
            "scale": dt["scale"],
            "pixels": [dw * dt["scale"], dh * dt["scale"]],
        }
    if s.get("dev_overlay"):
        out["dev_overlay"] = s["dev_overlay"]
    try:  # raw frames a killed native take left behind (advisory: it never fails a status)
        o = host.native_raw_orphans()
        if o["count"]:
            out["orphaned_raw"] = {
                "count": o["count"],
                "gb": o["gb"],
                "next": "frostline gc --yes",
            }
    except Exception:  # noqa: BLE001
        pass
    try:  # advisory data: it never fails a status
        out["limits"] = host.status_limits(s)
    except Exception:  # noqa: BLE001
        pass
    try:  # DOGFOOD-3 F4 / lab 3 v141: a session whose app or darlingserver is gone is not ready, whatever its state file says
        import frostline_runs as _RUNS

        gone = (
            _RUNS.app_gone(s, alive, host.app_exit_scrubber(s))
            if out["state"] != "orphaned"
            else None
        )
        if gone and gone["why"] == "server-died":
            out.update(
                state="ended",
                reason="server-died",
                server_died=gone["what"],
                next=gone["next"],
            )
        elif gone:
            out.update(
                state="app-exited",
                reason="app-exited",
                app_gone=gone["what"],
                app_exit=gone["app_exit"],
                next=gone["next"],
            )
    except Exception:  # noqa: BLE001 - advisory
        pass
    try:  # lab 5 r16: what this device reaches through its owner's laptop (frostline forward)
        import frostline_forward as FWD

        ended = []
        out["forwards"] = host._forward_rows(
            host.SESSION.parent, FWD.listing(host._forward_dir(), stopped=ended)
        )
        if ended:  # lab 5 r22 (review 10): a forward that ended without being removed says so, and why
            out["forwards_ended"] = host._forward_rows(host.SESSION.parent, ended)
        if (
            s.get("prefix")
            and FWD.repair_names(s["prefix"], host._forward_dir()) == "repaired"
        ):  # review 9 N5
            out["forwards_note"] = (
                "a forward that held this device's host names was killed; the device's DNS was put back"
            )
    except Exception:  # noqa: BLE001
        out["forwards"] = []
    if s.get("frames"):
        pid = host.app_pid(s)
        out["app_pid"] = pid
        out["app_alive"] = bool(pid)
        from frostline_record import dev_clock_ns, frame_budget

        scale, epoch = host._record_time_scale(s) or (1, None)
        if scale == 1 or epoch is not None:
            now = dev_clock_ns(time.monotonic_ns(), scale, epoch)
            budget = frame_budget(
                host.frames(s), 0, now, scale, running=bool(pid and alive)
            )
            if budget is not None:
                out["frame_budget"] = budget
        # lab 3 v132 (lab 5's check of v131): the live session's CPUs from the runner's own record. config.resources.app_cpus
        # is the box's planning value (on an installed kit it can show the capped 2-5 while the app runs on 2-7).
        with contextlib.suppress(Exception):
            out["app_cpus"] = host.app_cpus_stated(s)
        with contextlib.suppress(
            Exception
        ):  # lane active-density r3: the adaptive frame rate
            out["frame_rate"] = host.frame_rate_status(
                s, host.frames(s) if pid and alive else None
            )
    if s.get("ready_at"):
        out["uptime_s"] = round(time.time() - s["ready_at"], 1)
        out.update(host.remaining_fields(s))
        if s.get("exec_host"):  # canon4.25 goal 6
            left = host.exec_idle_left(s)
            out["exec_host"] = dict(
                s["exec_host"],
                busy=left is None,
                idle_left_s=None if left is None else round(max(0, left), 1),
            )
        out["up_s"] = round(s["ready_at"] - s["t_up"], 1)
    out["shutdown_resources"] = host.shutdown_resources(s)
    front = host.metro_front(s) if (s.get("app") or {}).get("metro") else s.get("front")
    out["boot"] = (
        host.boot_breakdown(s, s.get("home_wall"))
        if getattr(a, "bundle_proof", False) and front
        else s.get("boot")
    )
    out["context"] = s.get("context")
    try:  # tooling lane (CENSUS-fixed-limits): a bound of ours this run hit, live
        import frostline_runs as FRU

        lim = FRU.run_limits(
            s["run"],
            s.get("app_run"),
            s.get("frames"),
            cache=str(host.STATE / "limit-hits.json"),
        )
        hits = [e for e in lim if e["hit"]]
        out["limits_hit"] = len(hits)
        if lim:
            out = dict(
                {
                    "ok": True,
                    "limits": lim,
                    "limits_note": "; ".join(FRU.limit_text(e) for e in hits)[:1200]
                    or None,
                },
                **out,
            )
    except Exception:  # noqa: BLE001 - status never fails over a log it could not read
        pass
    if (
        alive and not s.get("ready_at") and s.get("state") not in ("ended", "failed")
    ):  # DOGFOOD-2 (run-1 21): a launch on its way
        out["progress"] = host.up_progress(s, Path(s["run"]))
    if s.get("secrets"):  # canon4.26 goal 2: names only
        out["secrets"] = {k: v for k, v in s["secrets"].items() if k != "file"}
    try:
        rb = json.loads(host.RECIPE.read_text()).get("runtime_base")
        out["runtime_base"] = rb and {
            k: rb.get(k)
            for k in ("runtime_build", "receipt_sha256", "complete", "entries")
        }
        out["runtime_base_in_use"] = bool(rb) and "nortbase" not in (
            s.get("variant") or ""
        ).split("+")
    except (OSError, ValueError):
        pass
    if front:
        out["metro_front_port"] = front.get("port")
    try:  # lab 5 r18: the Metro route of this launch and whether Metro answers now
        m = host.metro_route(s["run"], live=out.get("state") == "ready")
        if m:
            out["metro"] = m
            if m.get("front_port"):
                out.setdefault("metro_front_port", m["front_port"])
    except Exception:  # noqa: BLE001
        pass
    app = (
        s.get("app") or {}
    )  # lab 4 L4-0140 (build stream rung 2, ask 6): which app this session runs (it follows relaunch --app)
    out["app"] = (
        {
            k: app.get(k)
            for k in (
                "display",
                "source",
                "dir",
                "bundle_id",
                "receipt_sha256",
                "executable",
                "metro_url",
            )
        }
        if app
        else None
    )
    if app:
        out.update(host.url_routes(s))
    out["dev"] = host._device_host(s) if s.get("prefix") else None
    try:
        shared_cache = host._shared_cache_state(s)  # canon4.24
        out["shared_cache"] = shared_cache
        out["background"] = (
            host._background_state()
        )  # tooling lane (audit row 11): the job, since when, eta
        shared_cache["ready"] = host._cache_ready(shared_cache)
    except Exception:  # noqa: BLE001 - advisory
        pass
    return out


COMMAND = Command[StatusArgs, Host, Result](
    name="status",
    args_type=StatusArgs,
    handler=run,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    manifest_routes={
        "status": {"cli": ["status"], "scope": "drive", "pos": [], "flags": {}}
    },
    manifest_verbs={
        "status": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.status.r_status",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 30,
                "control_lease": False,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_commands/status.py",
                "frostline_core.py",
                "frostline_forward.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_record.py",
                "frostline_run_verbs.py",
                "frostline_runs.py",
            ],
            "policy": ["status", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)
