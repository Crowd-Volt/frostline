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
        return lifecycle.down_step(
            argparse.Namespace(**{**asking, "phase": phase, **words}), host
        )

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
