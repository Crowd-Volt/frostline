#!/usr/bin/env python3
"""The lab route's own stop: ends the session a lab tree's `up` started. `lab_down.py [--device NAME] [--session SID]`

A lab-tree launch runs as the developer, with its state in the tree's own folders, which only the developer can enter. The box
service runs `down` as the service user on the installed state, so its stop request lands in the installed state folder and the
lab supervisor never sees it (canary 11-29: `down` timed out after 240 s and the warm session ran on to its 15 minute bound).
So the tree stops its own launch: the stop's ask (its execs, its audio, the standby's teardown and the stop file: what the core
does itself for an installed kit, adapters/hostfacts.Stopper), the wait for the supervisor, then the runtime's `finish` (`reap`
when the session is already over), run here, as the developer, on the tree.

Only a lab tree runs this, and only on a session whose run folder is this tree's. It is no verb, no kit ships it, and it goes
with the lab route (run.py). Nothing to stop is a success: the lab scripts call it after every launch, however it ended."""

import argparse
import fcntl
import json
import os
import re
import sys
import time
from typing import Any

import frostline_core as core
from frostline_commands import lifecycle
from frostline_commands.host import Host

TIMEOUT_S = 240.0
WHY = "lab route: the tree's own launch"


def stop(host: Host, session: str | None, timeout: float = TIMEOUT_S) -> dict[str, Any]:
    """the answer of the stop of this tree's session on HOST's device (SESSION: only if it is still that one)"""
    if host.INSTALLED:
        return {
            "ok": False,
            "error": "usage",
            "message": "lab_down stops a lab tree's own launches only; this is an installed kit (use `frostline down`)",
        }
    s = host.read_session()
    sid = (s or {}).get("id")
    if (
        s is None
        or (session and sid != session)
        or s.get("run") != str(host.RUNS / str(sid))
    ):
        return {
            "ok": True,
            "already": True,
            "session": session,
            "current": sid,
            "message": "nothing of this tree to stop",
        }
    started = host.time.time()
    deadline = started + timeout

    def step(phase: str, **words: Any) -> Any:  # noqa: ANN401 - each phase has its own answer
        asking = dict(
            sid=sid, why=WHY, no_refill=True, wait=True, session=None, started_before=None, unclaimed=False, timeout=240,
            execs=None, audio=None, alive_at_down=False, pool_epoch=None, prefixes="[]", meant="[]", started=0.0,
            finish_by=0.0,
        )  # fmt: skip
        return teardown(argparse.Namespace(**{**asking, "phase": phase, **words}), host)

    if s.get("state") in ("ended", "failed") and not host.supervisor_alive(s):
        return step("reap")
    asked = _ask(host, s)
    while host.supervisor_alive(s):
        if host.time.time() >= deadline:
            return {
                "ok": False,
                "error": "timeout",
                "session": sid,
                "message": f"the stop was asked for, but the supervisor still runs after {int(timeout)} s",
                "supervisor_pid": s.get("supervisor_pid"),
            }
        host.time.sleep(0.25)
    words: dict[str, Any] = {
        "started": started,
        "finish_by": deadline,
        "alive_at_down": bool(asked.get("alive_at_down")),
    }
    for name, key in (("execs", "execs_stopped"), ("audio", "audio")):
        if asked.get(key):
            words[name] = json.dumps(asked[key], default=str)
    return step("finish", **words)


def teardown(a: argparse.Namespace, host: Host) -> dict[str, Any]:
    """the stop's teardown of A.sid on the tree, as the developer: `finish` after the supervisor ended, `reap` when the session
    was already over. The core runs the same teardown itself for an installed kit (adapters/hostfacts.Stopper Reap and Finish).
    Parked here for the lab route only: L3c runs the lab route through the tree's own core and deletes it, and the stack merges
    back to back with no release cut in between, so no release ships it."""
    phase = a.phase
    s = host.read_session()
    if phase == "finish":
        if s is not None and s.get("id") == a.sid:
            return _result(_finish(a, host, s, None))
        newer = (s or {}).get(
            "id"
        )  # the device runs another session now: the verb's session is the one that ended
        old = _stopped_record(host, a.sid)
        if old is not None:
            return _result(_finish(a, host, old, newer))
        if newer is None:
            raise host.Fail("no-session", "no frostline session")
        # nothing is left that a record can name: the newer session's `up` ended this launch before it replaced the record
        return _result(
            {"ok": True, "session": a.sid, "already": True, "superseded_by": newer}
        )
    if s is None or s.get("id") != a.sid:
        raise host.Fail("no-session", "no frostline session")
    if phase == "reap":
        stopped_execs, left, reaped = host.reap_dead_session(s)
        out: dict[str, Any] = {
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
        return _result(out)
    raise host.Fail("usage", f"lab_down has no teardown phase {phase!r}")


def _result(out: dict[str, Any]) -> dict[str, Any]:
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
        out["next"] = "frostline down --wait (retry cleanup), or frostline device list"
    return out


def _finish(
    a: argparse.Namespace, host: Host, s0: dict, superseded: str | None
) -> dict[str, Any]:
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
        s["state"], s["ended"] = "ended", host.time.time()
    left, reaped = host.reap_leftovers(
        s
    )  # lab 3 v53 L3-0299: down reaps what the teardown left (exact PIDs)
    if not left:  # a runner killed before its EXIT trap (an orphaned session) left its prefix mounts
        host.release_dead_mounts(s)
    waited = None
    if a.wait and s.get("prefix"):
        import frostline_sessions as S

        _gone, waited, still, _ = lifecycle._wait_gone(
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
    out: dict[str, Any] = {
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
    return out | _tail(a, host, s, "finish", out["ok"])


def _stopped_record(host: Host, sid: str | None) -> dict[str, Any] | None:
    """the last record of session SID, which the device's record no longer is (a newer session replaced it): the copy the core
    keeps in its store under the session's run (the run's folder holds none: a device can write there). Used only when it names
    this session, this run folder and this device."""
    import frostline_sessions as S

    if (
        not sid
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", sid)
        or ".." in sid
    ):
        return None
    doc = S.run_session(sid)
    ours = isinstance(doc, dict) and (doc.get("id"), doc.get("run")) == (
        sid,
        str(host.RUNS / sid),
    )
    return (
        doc if ours and (doc.get("device") or None) == (host.DEVICE or None) else None
    )


def _tail(
    a: argparse.Namespace, host: Host, s: dict, after: str, ok: bool
) -> dict[str, Any]:
    """what follows the lab route's teardown (the core does it itself for an installed kit: adapters/hostfacts.Stopper): the
    learned services, the first-touch tracer's abort, the order-record kick and the warm pool's refill; the fields it adds"""
    out: dict[str, Any] = {}
    if after != "finish":
        return out
    try:  # canon4.19 goal 4
        lr = host._learn_services_at_down(s, a.alive_at_down)
        if lr:
            out["services_learned"] = lr
    except Exception as error:  # noqa: BLE001 - advisory, never fails down
        out["services_learned"] = {"error": repr(error)[:200]}
    host._trace_abort(s)  # lab 4 L4-0143
    if not ok or s.get("dev_overlay"):
        return out
    try:  # lab 4 L4-0122: an order-record pass that left apps pending starts again (it waits for a quiet host)
        kick = host._cache_reorder_kick()
    except Exception as error:  # noqa: BLE001 - advisory, never fails down
        kick = {"error": repr(error)[:200]}
    if kick:
        out["order_records"] = kick
    try:  # lab 3 v197: the warm pool boots this device's next standby (advisory, never fails down)
        pool = (
            None
            if a.no_refill
            else host._pool_request_refill(s, {"ok": ok}, a.pool_epoch)
        )
        if pool:
            out["warm_pool"] = pool
    except Exception as error:  # noqa: BLE001
        out["warm_pool"] = {"error": repr(error)[:200]}
    return out


def _ask(host: Host, s: dict[str, Any]) -> dict[str, Any]:
    """the stop asked of the tree's session S: its execs end, its audio is kept, its standby is told to tear down, and the stop
    file its supervisor watches is written in the tree's state folder and noted in its run"""
    by = dict(host.stop_requester(WHY), addressed={"device": "default"})
    stopped_execs = host.stop_execs(sid=s["id"])
    alive_at_down = host.app_pid(s) is not None
    audio = host._keep_audio(s)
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
    (host.STATE / ("stop-" + s["id"])).write_text(json.dumps(by, default=str) + "\n")
    host.note_stop(s, dict(by, action="stop", session=s["id"]))
    return {
        "execs_stopped": stopped_execs,
        "alive_at_down": alive_at_down,
        "audio": audio,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lab_down.py", allow_abbrev=False)
    ap.add_argument("--session", help="stop only if the device still runs this session")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    began = time.monotonic()
    host = Host(vars(core), entry_file=core.CLI_FILE)
    try:
        out = stop(host, a.session)
    except core.Fail as e:
        out = dict(e.extra, ok=False, error=e.kind, message=e.message)
    out = dict(out, cmd="lab-down", seconds=round(time.monotonic() - began, 1))
    print(json.dumps(out, default=str), flush=True)
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
