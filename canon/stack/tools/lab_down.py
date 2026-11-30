#!/usr/bin/env python3
"""The lab route's own stop: ends the session a lab tree's `up` started. `lab_down.py [--device NAME] [--session SID]`

A lab-tree launch runs as the developer, with its state in the tree's own folders, which only the developer can enter. The box
service runs `down` as the service user on the installed state, so its stop request lands in the installed state folder and the
lab supervisor never sees it (canary 11-29: `down` timed out after 240 s and the warm session ran on to its 15 minute bound).
So the tree stops its own launch: the host steps `down` asks for (`ask`, the wait for the supervisor, `finish`; `reap` when the
session is already over), run here, as the developer, on the tree.

Only a lab tree runs this, and only on a session whose run folder is this tree's. It is no verb, no kit ships it, and it goes
with the lab route (run.py). Nothing to stop is a success: the lab scripts call it after every launch, however it ended."""

import argparse
import json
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
            message=None, execs=None, audio=None, alive_at_down=False, pool_epoch=None, prefixes="[]", meant="[]", started=0.0,
            finish_by=0.0,
        )  # fmt: skip
        return lifecycle.down_step(
            argparse.Namespace(**{**asking, "phase": phase, **words}), host
        )

    if s.get("state") in ("ended", "failed") and not host.supervisor_alive(s):
        return step("reap")
    asked = step("ask")
    if asked.get("changed"):
        return {
            "ok": True,
            "already": True,
            "session": sid,
            "superseded_by": asked.get("current"),
        }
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
