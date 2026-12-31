"""Declaration and handler for frostline status."""

import contextlib
import json
import os
import time
from pathlib import Path

from .host import Host
from .schema import Result
from .specs import StatusArgs as StatusArgs


def extras(host: Host) -> Result:
    """What `frostline status` reports from the device runtime's own records (`_runtime state`, `state.status`; the Go handler builds the rest and
    merges this over it): the guest's frames, the forwards, the shared cache, the background job, the launch's processes and mounts."""
    s = host.read_session()
    out: dict = {"config": host.cmd_status_config()}
    with contextlib.suppress(Exception):  # advisory
        if aside := host._views_left_aside():
            out["stored_views"] = aside
    try:  # raw frames a killed native take left behind (advisory: it never fails a status)
        import frostline_gc as GC

        o = host.native_raw_orphans()
        if o["count"]:
            out["orphaned_raw"] = {
                "count": o["count"],
                "gb": o["gb"],
                "next": host.ERR.Step("gc", hint=GC.LISTS_FIRST),
            }
    except Exception:  # noqa: BLE001
        pass
    if not s:
        sc = host._shared_cache_state()
        out["shared_cache"] = dict(sc, ready=host._cache_ready(sc))
        out["background"] = host._background_state()
        return out
    alive = host.supervisor_alive(s)
    with contextlib.suppress(Exception):  # advisory: the record's own screen stands
        out.update(host.folded(s))
    try:  # DOGFOOD-3 F4 / lab 3 v141: a session whose app or darlingserver is gone is not ready, whatever its state file says
        import frostline_runs as _RUNS

        gone = (
            _RUNS.app_gone(s, alive, host.app_exit_scrubber(s))
            if alive or s.get("state") in ("ended", "failed")
            else None
        )
        if gone and gone["why"] == "server-died":
            out.update(
                state="ended",
                reason="server-died",
                server_died=gone["what"],
                next=gone["next"],
            )
        elif (
            gone and s.get("state") == "ended"
        ):  # the session is over: `relaunch` has nothing to start again
            out.update(
                app_gone=gone["what"],
                app_exit=gone["app_exit"],
                next=host.ERR.no_session(s, alive, host.DEVICE)[1]["next"],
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
        out["forwards"] = FWD.listing(
            host._forward_dir(), sweep=False, stopped=ended, report_dead=True
        )
        if ended:  # lab 5 r22 (review 10): a forward that ended without being removed says so, and why
            out["forwards_ended"] = ended
    except Exception:  # noqa: BLE001
        out["forwards"] = []
    if s.get("frames"):
        pid = host.app_pid(s)
        out["app_pid"] = pid
        import frostline_runs as FRU

        # app_pid is what the device and its logs call it, and another program's number on this machine
        if FRU.walled(s):
            out["app_pid_on_this_machine"] = host.app_process(s)
        out["app_alive"] = bool(pid)
        from frostline_record import dev_clock_ns, frame_budget

        kind, value = host._record_clock(s)
        clock = (value if kind == "map" else None) or (
            1,
            None,
        )  # (n, epoch) or a live segment (n, h, a)
        scale, epoch = clock[0], clock[1]
        if kind != "unknown" and (kind == "held" or scale == 1 or epoch is not None):
            # held: the device's now is where its clock stands
            now = value if kind == "held" else dev_clock_ns(time.monotonic_ns(), *clock)
            if kind == "held":
                scale = host.session_time_scale(s)
            budget = frame_budget(
                host.frames(s), 0, now, scale, running=bool(pid and alive)
            )
            if budget is not None:
                out["frame_budget"] = budget
        # lab 3 v132 (lab 5's check of v131): the live session's CPUs from the runner's own record. config.resources.app_cpus
        # is the box's planning value (on an installed kit it can show the capped 2-5 while the app runs on 2-7).
        with contextlib.suppress(Exception):
            out["app_cpus"] = host.app_cpus_stated(s)
    with contextlib.suppress(Exception):  # PARK-PICKLE: Go worker or Python
        out["runner_park"] = runner_park(host, s)
    if s.get("ready_at") and s.get("exec_host"):  # canon4.25 goal 6
        left = host.exec_idle_left(s)
        out["exec_host"] = dict(
            s["exec_host"],
            busy=left is None,
            idle_left_s=None if left is None else round(max(0, left), 1),
        )
    out["shutdown_resources"] = host.shutdown_resources(s)
    if (
        alive and not s.get("ready_at") and s.get("state") not in ("ended", "failed")
    ):  # DOGFOOD-2 (run-1 21): a launch on its way
        out["progress"] = host.up_progress(s, Path(s["run"]))
    try:
        rb = json.loads(host.RECIPE.read_text()).get("runtime_base")
        out["runtime_base"] = rb and {
            k: rb.get(k)
            for k in ("runtime_build", "receipt_sha256", "complete", "entries")
        }
        out["runtime_base_in_use"] = bool(rb)
    except (OSError, ValueError):
        pass
    if s.get("app"):
        out.update(host.url_routes(s))
    out["dev"] = host._device_host(s) if s.get("prefix") else None
    try:
        # an ended session is not the last launch: without a device this is the kit's own first start, from before its cache was built
        shared_cache = host._shared_cache_state(s if alive else None)
        out["shared_cache"] = shared_cache
        out["background"] = (
            host._background_state()
        )  # tooling lane (audit row 11): the job, since when, eta
        shared_cache["ready"] = host._cache_ready(shared_cache)
    except Exception:  # noqa: BLE001 - advisory
        pass
    return out


def runner_park(host: Host, s: dict) -> dict:
    """run.py runner_park_note's host-owned copy (the run folder is the device's)"""
    fd, _ = host.control_dir(s["app_run"])
    try:
        f = os.open("runner-park.json", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
        with os.fdopen(f, "rb") as r:
            return json.loads(r.read(4096))
    finally:
        os.close(fd)
