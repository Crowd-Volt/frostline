"""The Python stop teardown (lab_down.teardown "finish" and "reap", over frostline_unit and frostline_shutdown) on the fixture the
Go test made: stdin is one JSON object, stdout what Python answered and what it ran. argv[1] is the kit's stack/tools. The tail
(learned services, tracer abort, order kick, pool refill) is the runtime's in both, so it answers nothing here.

The request names the fixture state, the cgroup root (frostline_unit.CGROUP_ROOT), the mountinfo file the census reads instead of
/proc/self/mountinfo, the session record the store holds for the device (and the run's copy of a replaced one), the device's
processes `_ps` lists, and the clock."""

import argparse
import json
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, sys.argv[1])
req = json.load(sys.stdin)
os.environ["FROSTLINE_HOME"] = os.path.dirname(sys.argv[1])
os.environ["FROSTLINE_STATE"] = req["state"]
import frostline_core as core  # noqa: E402
import frostline_sessions as S  # noqa: E402
import frostline_shutdown as shutdown  # noqa: E402
import frostline_unit as FUN  # noqa: E402
import lab_down  # noqa: E402
from frostline_commands.host import Host  # noqa: E402

calls: list[list[str]] = []
unmounted: list[str] = []


def systemctl(*args: str, timeout: float) -> object:
    calls.append(list(args))
    if args[0] == "show":
        rel = req["groups"].get(args[-1], "")
        return mock.Mock(returncode=0, stdout=rel + "\n", stderr="")
    if args[0] == "stop":  # the unit's stop job: what it held is gone
        for rel in req["groups"].values():
            procs = Path(req["cgroup"] + rel, "cgroup.procs")
            if procs.exists() and req.get("stop_empties", True):
                procs.write_text("")
    return mock.Mock(returncode=0, stdout="", stderr="")


real_read_bounded = shutdown.read_bounded


def read_bounded(path: object, limit: int) -> str:
    return real_read_bounded(req["mountinfo"] if str(path) == "/proc/self/mountinfo" else path, limit)


real_release = shutdown.release_dead_mounts


def release(state: object, session: dict, unmount: list) -> None:
    real_release(state, session, unmount, run=lambda argv, **kw: unmounted.append(argv[-1]))


def none(*a: object, **k: object) -> None:
    return None


host = Host(vars(core), entry_file=core.CLI_FILE)
spec = dict(
    sid=req["sid"], why="", no_refill=True, wait=req.get("wait", False), session=None, started_before=None, unclaimed=False,
    timeout=240, execs=json.dumps(req["execs"]) if req.get("execs") else None, audio=None, alive_at_down=False, pool_epoch=None,
    prefixes="[]", meant="[]", started=req["started"], finish_by=req["finish_by"], after=None, ok=False, phase=req["phase"],
)  # fmt: skip
with (
    mock.patch.object(core, "DEVICE", "d1"),
    mock.patch.object(FUN, "CGROUP_ROOT", req["cgroup"]),
    mock.patch.object(FUN, "_systemctl", systemctl),
    mock.patch.object(shutdown, "read_bounded", read_bounded),
    mock.patch.object(shutdown, "release_dead_mounts", release),
    mock.patch.object(core, "read_session", lambda: req["record"] and dict(req["record"])),
    mock.patch.object(S, "run_session", lambda sid: req.get("stopped")),
    mock.patch.object(S, "scan", lambda: req.get("procs", [])),
    mock.patch.object(core.time, "time", lambda: req["now"]),
    mock.patch.object(core, "_learn_services_at_down", none),
    mock.patch.object(core, "_trace_abort", none),
    mock.patch.object(core, "_cache_reorder_kick", none),
    mock.patch.object(core, "_pool_request_refill", none),
    mock.patch.object(core, "stop_execs", lambda sid: req.get("reap_execs", [])),
):
    try:
        out = lab_down.teardown(argparse.Namespace(**spec), host)
    except core.Fail as e:
        out = dict(e.extra, error=e.kind, message=e.message)
json.dump({"out": out, "systemctl": calls, "unmounted": unmounted}, sys.stdout, default=str)
