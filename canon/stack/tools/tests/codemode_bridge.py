"""Run a Code Mode script the way the worker does, against a real Broker and a fake device.

The guest is node running `goru_prelude()` and `guest_body()`: the same JavaScript the QuickJS worker runs. Its `call`
is a synchronous bridge (a request line out on one pipe, the reply line in on another), and every request is answered by
`Broker.handle`, so a script exercises the prelude, the broker's failure rules and the reducers together.
It does not cover the QuickJS engine itself or bwrap; FROSTLINE_TEST_GORU tests do.
"""

import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))

import frostline_run as RUN  # noqa: E402

NODE = shutil.which("node")

GUEST_BRIDGE = r"""
const fs = require("fs");
let pending = "";
const readLine = () => {
    const chunk = Buffer.alloc(65536);
    for (;;) {
        const at = pending.indexOf("\n");
        if (at >= 0) { const line = pending.slice(0, at); pending = pending.slice(at + 1); return line; }
        const n = fs.readSync(Number(process.env.BRIDGE_IN), chunk, 0, chunk.length, null);
        if (n === 0) throw new Error("bridge closed");
        pending += chunk.subarray(0, n).toString("utf8");
    }
};
// the worker's WASI clock reads one fixed instant (MEASURED 11-24 bench: 1 ms across a 91 s run); node's would advance
Date.now = () => 1700000000000;
globalThis.call = (op, args) => {
    fs.writeSync(Number(process.env.BRIDGE_OUT), JSON.stringify({op, args}) + "\n");
    return JSON.parse(readLine());
};
"""


def run_guest(
    script: str,
    cli: Callable[..., dict[str, Any]],
    *,
    broker: "RUN.Broker | None" = None,
    timeout: float = 30,
    max_calls: int = RUN.MAX_CALLS,
    capture_images: bool = False,
    token_policy: dict[str, Any] | None = None,
) -> tuple[int, str, "RUN.Broker"]:
    """-> (node exit code, stdout + stderr, the broker). The script runs as the body of an async function."""
    assert NODE is not None
    broker = broker or RUN.Broker(
        cli,
        run_id="r-bridge",
        device="d1",
        journal=False,
        max_calls=max_calls,
        capture_images=capture_images,
        token_policy=token_policy,
    )
    source = GUEST_BRIDGE + RUN.goru_prelude() + RUN.guest_body(script)
    to_guest_r, to_guest_w = os.pipe()
    from_guest_r, from_guest_w = os.pipe()
    process = subprocess.Popen(
        [NODE, "-"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        pass_fds=(to_guest_r, from_guest_w),
        env={
            **os.environ,
            "BRIDGE_IN": str(to_guest_r),
            "BRIDGE_OUT": str(from_guest_w),
        },
        text=True,
    )
    os.close(to_guest_r)
    os.close(from_guest_w)
    box: list[str] = []

    def collect() -> None:
        assert process.stdout is not None
        box.append(process.stdout.read())

    reader = threading.Thread(target=collect)
    reader.start()
    assert process.stdin is not None
    process.stdin.write(source)
    process.stdin.close()
    with (
        os.fdopen(from_guest_r, "r", encoding="utf-8") as requests,
        os.fdopen(to_guest_w, "w", encoding="utf-8") as replies,
    ):
        for line in requests:
            reply = broker.handle(json.loads(line))
            replies.write(json.dumps(reply) + "\n")
            replies.flush()
    process.wait(timeout=timeout)
    reader.join(timeout)
    return process.returncode, "".join(box), broker
