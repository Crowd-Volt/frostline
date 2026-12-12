"""The Python stop ask and refusal (frostline_core.stop_requester, note_stop and _keep_audio, and the stop file the deleted
lifecycle.down_step "ask" wrote) on the fixture the Go test made: stdin is one JSON object, stdout what Python wrote and answered.
argv[1] is the kit's stack/tools."""

import json
import os
import sys
from unittest import mock

sys.path.insert(0, sys.argv[1])
os.environ.setdefault("FROSTLINE_HOME", os.path.dirname(sys.argv[1]))
import frostline_core as core  # noqa: E402

req = json.load(sys.stdin)
s = {"id": req["sid"], "run": req["run"], "frames": req["frames"]}
with (
    mock.patch.object(core.os, "getpid", lambda: req["pid"]),
    mock.patch.object(core, "_proc_ppid_uid", lambda pid: (7, req["uid"])),
    mock.patch.object(core, "_proc_comm", lambda pid: req["parent"]),
    mock.patch.object(core.time, "time", lambda: req["t"]),
    mock.patch.object(sys, "argv", [req["command"]]),
):
    by = dict(core.stop_requester(req["why"]), addressed=req["addressed"])
core.note_stop(s, dict(by, action="refused", session=s["id"], message=req["message"]))
core.note_stop(s, dict(by, action="stop", session=s["id"]))
audio = core._keep_audio(s)
json.dump({"stop": json.dumps(by, default=str) + "\n", "audio": audio}, sys.stdout)
