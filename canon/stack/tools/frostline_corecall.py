#!/usr/bin/env python3
"""frostline_corecall.py: one internal-verb call from a Python tool to the account's own core (wire protocol v1:
canon/go/api/wire/SPEC.md), over $XDG_RUNTIME_DIR/frostline/core.sock. The session store (`_session`) and the process query (`ps`) are
reached this way. A core that cannot answer raises CoreCallError, never an empty answer."""

import errno
import json
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import socket

CORE_SOCKET = os.path.join(
    os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}",
    "frostline",
    "core.sock",
)  # the account's own core
CALL_TIMEOUT_S = 10.0
FRAME_MAX = 1 << 20
CALL_MAX = (
    64 << 10
)  # wire.MaxRequest: the core hangs up on a longer call, which would read as an outage

# The markers of a call that did not come from a person's own shell, in precedence order: (variable, the wire origin the call
# declares). The core refuses a person's internal-verb call from one of these; a marker can only narrow the call.
CALL_ORIGINS = (
    ("SSH_ORIGINAL_COMMAND", "ssh_forced"),
    ("FROSTLINE_SERVE_CHILD", "serve"),
    ("FROSTLINE_RUN_ID", "code_mode"),
    ("FROSTLINE_MCP_RUN_AUTH", "mcp"),
    ("FROSTLINE_MCP_CHILD", "mcp"),
)


class CoreCallError(OSError):
    """frostline-core could not answer a call."""

    wire_code: str | None = (
        None  # the code of the refusal; None: the core was not reached
    )

    @property
    def unreachable(self) -> bool:
        """nothing ran and a later try may: no reply, or a core that is restarting or full"""
        return self.wire_code in (None, "service_restarting", "busy", "deadline")


def _read_frame(conn: "socket.socket") -> dict[str, Any]:
    import struct

    head = b""
    while len(head) < 4:
        chunk = conn.recv(4 - len(head))
        if not chunk:
            raise CoreCallError(
                errno.ECONNRESET, "frostline-core closed the connection"
            )
        head += chunk
    (size,) = struct.unpack(">I", head)
    if not 0 < size <= FRAME_MAX:
        raise CoreCallError(errno.EPROTO, "frostline-core sent a bad frame length")
    body = bytearray()
    while len(body) < size:
        chunk = conn.recv(min(65536, size - len(body)))
        if not chunk:
            raise CoreCallError(
                errno.ECONNRESET, "frostline-core closed the connection"
            )
        body += chunk
    frame = json.loads(bytes(body))
    if not isinstance(frame, dict):
        raise CoreCallError(errno.EPROTO, "frostline-core sent a bad frame")
    return frame


def core_call(
    verb: str,
    args: dict[str, Any],
    store: str,
    what: str,
    wait_s: float | None = None,
) -> dict[str, Any]:
    """one internal-verb call to frostline-core over its socket (wire v1); its typed result, waited for up to WAIT_S
    (CALL_TIMEOUT_S by itself). A core that cannot answer raises CoreCallError, never an empty answer."""
    import socket
    import struct  # imported here: the CLI's fresh-process import budget (test_cli_dispatch_budget)

    call = {
        "t": "call",
        "v": 1,
        "id": os.urandom(12).hex(),
        "verb": verb,
        "args": args,
        "reply": "typed",
        "output": "json",
        "tty": {"stdout": False, "stderr": False, "cols": 0},
        "env": {},
        "cwd": "/",
        "fds": [],
    }
    if origin := next(
        (wire for marker, wire in CALL_ORIGINS if marker in os.environ), None
    ):
        call["origin"] = origin
    # the agent session the call acts for (wire.Call.Session), as the Go front sends it: custody counts its devices as its own
    session = os.environ.get("FROSTLINE_SESSION", "")
    if (
        session.replace("-", "").isalnum()
        and session[0].isalnum()
        and session.isascii()
        and len(session) <= 14
    ):
        call["session"] = session
    body = json.dumps(call, separators=(",", ":"), ensure_ascii=True).encode()
    if len(body) > CALL_MAX:
        too_big = CoreCallError(
            errno.EMSGSIZE, f"{store} refused {what}: the call is over {CALL_MAX} bytes"
        )
        too_big.wire_code = "usage"
        raise too_big
    try:
        with socket.socket(
            socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC
        ) as conn:
            conn.settimeout(CALL_TIMEOUT_S)
            conn.connect(CORE_SOCKET)
            conn.sendall(struct.pack(">I", len(body)) + body)
            if wait_s is not None:
                conn.settimeout(wait_s)
            while True:
                frame = _read_frame(conn)
                if frame.get("t") == "exit":
                    break
    except CoreCallError:
        raise
    except (OSError, ValueError) as e:
        raise CoreCallError(
            errno.EIO, f"{store} (frostline-core) did not answer: {e}"
        ) from e
    error = frame.get("error")
    if frame.get("code") != 0 or error:
        message = error.get("message") if isinstance(error, dict) else None
        why = message or f"exit {frame.get('code')}"
        refused = CoreCallError(errno.EIO, f"{store} refused {what}: {why}")
        refused.wire_code = (isinstance(error, dict) and error.get("code")) or "refused"
        raise refused
    result = frame.get("result")
    return result if isinstance(result, dict) else {}
