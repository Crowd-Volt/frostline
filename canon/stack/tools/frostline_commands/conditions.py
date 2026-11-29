"""CLI declarations and effects for conditions."""

import argparse
import math

import frostline_sessions as S

from .defaults import EXPECT_TIMEOUT_S as EXPECT_TIMEOUT_S
from .defaults import LOOP_SHARE as LOOP_SHARE
from .defaults import WAIT_STILL_S as WAIT_STILL_S
from .host import Host
from .schema import Result
from .specs import EXPECT as EXPECT
from .specs import WAIT as WAIT
from .specs import WAIT_FOR as WAIT_FOR
from .specs import WAIT_STABLE as WAIT_STABLE
from .specs import ExpectArgs as ExpectArgs
from .specs import WaitArgs as WaitArgs
from .specs import WaitForArgs as WaitForArgs
from .specs import WaitStableArgs as WaitStableArgs
from .specs import _rect_arg as _rect_arg


def wait(a: WaitArgs | argparse.Namespace, host: Host) -> Result:
    """tooling lane (audit row 3): frostline wait --for CONDITION [ARG] --timeout S (frostline_wait.py)"""
    import frostline_wait as FW

    try:
        cond, arg = FW.parse(a.cond)
    except FW.Usage as e:
        raise host.Fail("usage", str(e), next="frostline wait --help") from e

    if not math.isfinite(a.timeout) or a.timeout < 0:
        raise host.Fail(
            "usage", "--timeout must be a finite number of seconds, 0 or greater"
        )
    t_wait = host.time.time()
    progress = FW.Progress()
    hold = getattr(a, "hold", None)
    if hold is not None and (cond != "quiet" or not math.isfinite(hold) or hold < 0):
        raise host.Fail(
            "usage",
            "--hold S (seconds, 0 or more) goes with --for quiet",
            next="frostline wait --for quiet --hold 180",
        )
    quiet_hold = FW.Hold(hold or 0.0)

    def probe(cond: str, arg: str | None) -> tuple[bool, dict]:
        if cond == "file":
            if (why := host.file_wait_refusal(arg)) is not None:
                raise FW.Stop(
                    why,
                    why="denied",
                    next="frostline wait --for file PATH   (PATH inside one of your own devices)",
                )
            return FW.check_file(arg)
        if cond in ("cache-ready", "background-idle", "quiet"):
            bg, sc = host._background_state(), host._shared_cache_state()
            seen = {
                "background": bg.get("job") or "idle",
                "eta_s": bg.get("eta_s"),
                "shared_cache": sc.get("background"),
                "last_launch": sc.get("last_launch"),
            }
            # lab 2 t142: a pass that outlived its eta showed "eta_s 0.0" until the wait's own timeout (1,200 s). The wait now
            # says how long it runs, who runs it, and stops at once when it is stalled.
            seen.update(
                {
                    k: bg[k]
                    for k in (
                        "since_s",
                        "overdue_s",
                        "holder_pid",
                        "holder_alive",
                        "holder_cpu_s",
                    )
                    if k in bg
                }
            )
            if cond == "cache-ready":
                ready = host._cache_ready(sc)
                if ready is None:
                    raise FW.Stop(
                        "this is the lab route: it has no shared-cache background build to wait for",
                        why="lab-route",
                    )
                if ready:
                    seen.update(
                        admitted_key=sc["admitted_key"],
                        background_running=bg.get("running", False),
                        background_queued=bg.get("queued", False),
                    )
                    return True, seen
                if not host._cache_build_running(bg) and not bg.get("queued"):
                    failed = sc.get("background") == "failed"
                    message = (
                        sc.get("note")
                        if failed
                        else "no shared-cache build is running or queued"
                    )
                    raise FW.Stop(
                        message or "shared-cache build failed",
                        why="cache-failed" if failed else "no-build",
                        shared_cache=sc,
                        next=sc.get("next") or host.CACHE_RETRY,
                    )
            why = progress.stalled(bg)
            if why:
                raise FW.Stop(
                    f"{why}: waiting longer will not change it",
                    why="stalled",
                    background=bg,
                    next="frostline ps   (what runs on this box); a launch does not need the pass: frostline up works now. "
                    "A stuck pass ends with its process: kill {} as the service user".format(
                        bg.get("holder_pid")
                    ),
                )
            if cond == "background-idle":
                return not bg.get("running") and not bg.get("queued"), seen
            if cond == "quiet":
                # the whole box: every background job of the kit (build, order pass, app registration, queued ones) and every
                # device (an order pass measures a box nobody else uses). A member sees counts, never another member's device.
                up = len(S.live(include_internal=False))
                busy = [
                    x
                    for x in (
                        ("background job: {}".format(bg["job"]))
                        if bg.get("running")
                        else None,
                        ("a background job is queued: {}".format(bg["job"]))
                        if bg.get("queued")
                        else None,
                        (f"{int(up):d} device(s) up") if up else None,
                    )
                    if x
                ]
                done, held = quiet_hold.update(not busy, host.time.monotonic())
                seen.update(
                    devices_up=up, quiet=not busy, held_s=held, hold_s=quiet_hold.hold_s
                )
                if busy:
                    seen["busy"] = "; ".join(busy)
                return done, seen
            return False, seen
        if cond == "run-done":
            FRU, d, how, s = host._run_arg(arg)
            if not s:
                raise FW.Stop(
                    f"run {d.name} has no session record, so its end cannot be seen",
                    why="no-session-record",
                    next=f"frostline run show {d.name}",
                )
            alive = host.supervisor_alive(s)
            st = (
                s.get("state")
                if alive or s.get("state") in ("ended", "failed")
                else "orphaned"
            )
            return st in ("ended", "failed", "orphaned"), {
                "run": d.name,
                "state": st,
                "cause": s.get("reason"),
            }
        s = host.require_read(host.read_session(), host.DEVICE)
        alive = bool(s) and host.supervisor_alive(s)
        st = (s or {}).get("state")
        if cond == "device-gone":
            pid = host.app_pid(s) if s and s.get("frames") and alive else None
            return (not s or st in ("ended", "failed") or not alive) and not pid, {
                "state": st or "none",
                "supervisor_alive": alive,
                "app_pid": pid,
            }
        if (
            not s or st in ("ended", "failed") or not alive
        ):  # first-ui / ready on a device with nothing starting
            if (
                host.time.time() - t_wait < host.WAIT_GRACE_S
            ):  # MEASURED on lab-clean1: `up &` then `wait` saw the previous, ended session
                return False, {
                    "state": "no live session yet (last: %s)" % (st or "none")
                }
            msg, extra = host.ERR.no_session(
                s, alive, host.DEVICE, host.CU.session_limit(host.CANON)
            )
            raise FW.Stop(msg, **extra)
        seen = {
            "state": st,
            "first_ui": bool(s.get("first_ui")),
            "up_for_s": round(host.time.time() - s["t_up"], 1)
            if s.get("t_up")
            else None,
        }
        return (
            bool(s.get("first_ui")) or st == "ready"
        ) if cond == "first-ui" else st == "ready", seen

    # The monotonic loop bounds its sleeps. The CLI's hard timer also bounds a blocked cache probe.
    disarm = (
        host.G.arm("wait", a.timeout)
        if cond == "cache-ready"
        and a.timeout > 0
        and getattr(a, "deadline", None) is None
        else None
    )
    try:
        out = FW.wait(cond, arg, probe, a.timeout)
    except host.G.Expired:
        if disarm is None:
            raise
        raise host.Fail(
            "timeout",
            f"cache-ready did not happen within {a.timeout:g} s (wall time)",
            timeout_s=a.timeout,
            next=FW.NEXT[cond],
            **{"for": cond},
        ) from None
    finally:
        if disarm:
            disarm()
    if not out["ok"]:
        kind = (
            "timeout"
            if out.pop("error") == "timeout"
            else "stalled"
            if out.get("why") == "stalled"
            else (
                "no-session"
                if out.get("why")
                in (
                    "never-started",
                    "down",
                    "minutes",
                    "launch-failed",
                    "ended",
                    "supervisor-gone",
                )
                else "error"
            )
        )
        raise host.Fail(
            kind, out.pop("message"), **{k: v for k, v in out.items() if k != "ok"}
        )
    return out
