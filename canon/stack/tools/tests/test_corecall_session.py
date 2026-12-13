"""A Code Mode step's own core call says which agent session it acts for (the seal audit's bug 1: d.device.appearance and
d.device.rotate failed `internal` from MCP execute, because their store read of the session's own a-ID device reached the core as
"no agent session's" and custody refused it)."""

import json
import os
import socket
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_corecall as CC  # noqa: E402
import session_store_fake as SSF  # noqa: E402


def frames_of(env: dict[str, str]) -> dict:
    """the call frame core_call sends with ENV, read by a fake core that answers ok"""
    with tempfile.TemporaryDirectory(prefix="cc") as d:
        path = os.path.join(d, "core.sock")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        server.listen(1)
        seen: dict = {}

        def answer() -> None:
            conn, _ = server.accept()
            with conn:
                (size,) = struct.unpack(">I", conn.recv(4, socket.MSG_WAITALL))
                seen.update(json.loads(conn.recv(size, socket.MSG_WAITALL)))
                body = json.dumps(
                    {"t": "exit", "code": 0, "result": {"doc": None}}
                ).encode()
                conn.sendall(struct.pack(">I", len(body)) + body)

        thread = threading.Thread(target=answer)
        thread.start()
        keep = {
            k: v
            for k, v in os.environ.items()
            if k not in ("FROSTLINE_SESSION", *(m for m, _ in CC.CALL_ORIGINS))
        }
        with (
            mock.patch.dict(os.environ, {**keep, **env}, clear=True),
            mock.patch.object(CC, "CORE_SOCKET", path),
            SSF.real_core_call(),  # the call this module checks, not the fake store's
        ):
            CC.core_call(
                "_session",
                {"action": "get", "device": "a-rot6"},
                "the session store",
                "get",
            )
        thread.join(10)
        server.close()
        return seen


class TheCallSaysItsSession(unittest.TestCase):
    def test_a_code_mode_step_sends_its_session_with_its_origin(self) -> None:
        call = frames_of(
            {
                "FROSTLINE_RUN_ID": "r-abcdef123456",
                "FROSTLINE_MCP_CHILD": "1",
                "FROSTLINE_SESSION": "rot6",
            }
        )
        self.assertEqual(
            (call.get("origin"), call.get("session")), ("code_mode", "rot6")
        )

    def test_a_shell_with_no_session_sends_none(self) -> None:
        self.assertNotIn("session", frames_of({}))

    def test_a_value_that_is_no_session_id_is_not_sent(self) -> None:
        for bad in ("-x", "x" * 15, "a_b", "a b", "é1"):
            with self.subTest(bad=bad):
                self.assertNotIn(
                    "session",
                    frames_of({"FROSTLINE_RUN_ID": "r-1", "FROSTLINE_SESSION": bad}),
                )


if __name__ == "__main__":
    unittest.main()
