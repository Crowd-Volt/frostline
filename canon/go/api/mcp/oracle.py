"""Run frostline_mcp.serve over a scripted session with a fake CLI, for the Go parity test.

stdin: {"requests": [line, ...], "replies": [{"stdout": str, "code": int, "timeout": bool}, ...], "files": "local"|"client",
        "device": str}. stdout: {"responses": [...], "calls": [{"argv": [...], "stdin": str|null}], "version": str}."""

import io
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "stack" / "tools"))

import frostline_mcp as MCP  # noqa: E402


class Reply:
    def __init__(self, stdout, returncode):
        self.stdout, self.returncode = stdout, returncode


def main():
    spec = json.load(sys.stdin)
    replies = list(spec["replies"] or [])
    calls = []

    def invoke(argv, input_data=None):
        calls.append({"argv": argv, "stdin": None if input_data is None else input_data.decode()})
        reply = replies.pop(0) if replies else {"stdout": "", "code": 1}
        if reply.get("timeout"):
            raise subprocess.TimeoutExpired(argv, 1)
        return Reply(reply["stdout"].encode(), reply["code"])

    source = io.BytesIO("".join(line + "\n" for line in spec["requests"]).encode())
    sink = io.BytesIO()
    MCP.ERR.journal_path = lambda env=None: None
    MCP.serve(invoke, source, sink, lambda: spec["device"] or None, files=spec["files"])
    print(json.dumps({"responses": [json.loads(line) for line in sink.getvalue().decode().splitlines()],
                      "calls": calls, "version": MCP.server_version()}))


if __name__ == "__main__":
    main()
