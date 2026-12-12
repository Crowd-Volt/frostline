"""The Python tail of a stop (frostline_core._learn_services_at_down, frostline_warm_pool.warm_pool_config and _pool_request_refill)
on the fixture the Go test made: stdin is one JSON object, stdout what Python answered, the refill it would have started and the
files it wrote. argv[1] is the kit's stack/tools."""

import json
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, sys.argv[1])
req = json.load(sys.stdin)
os.environ["FROSTLINE_HOME"] = os.path.dirname(sys.argv[1])
os.environ["FROSTLINE_STATE"] = req["state"]
os.environ.pop("FROSTLINE_WARM_POOL", None)
os.environ.update(req.get("env") or {})
import frostline_core as core  # noqa: E402
import frostline_warm_pool as wp  # noqa: E402

out: dict = {"canon": str(core.CANON), "state": str(core.R)}
spawned: list = []


def request_refill(device: str, token: str) -> bool:
    spawned.append(["--device", device, "_pool-refill", token])  # the step the core runs (pyruntime refillArgv)
    return True


with (
    mock.patch.object(core, "DEVICE", req.get("device")),
    mock.patch.object(wp, "WARM_POOL_FILE", Path(req["policy"])),
    mock.patch.object(core.time, "time", lambda: req["now"]),
    mock.patch.object(wp.os, "urandom", lambda n: b"\x01\x02\x03\x04"),
):
    if req["op"] == "learn":
        out["row"] = core._learn_services_at_down(req["record"], req["alive"])
    elif req["op"] == "config":
        out["config"] = core.warm_pool_config()
    else:
        with (
            mock.patch.object(core, "STATE", Path(req["device_dir"])),
            mock.patch.object(wp.GUARD, "request_refill", request_refill),
            mock.patch.object(core, "_boot_id", lambda: req.get("boot_id")),
        ):
            out["pool"] = core._pool_request_refill(req["record"], {"ok": req["ok"]}, req.get("epoch"))
out["spawned"] = spawned
json.dump(out, sys.stdout, default=str)
