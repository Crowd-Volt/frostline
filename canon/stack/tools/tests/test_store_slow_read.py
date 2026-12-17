"""A store read the core took but did not answer within CALL_TIMEOUT_S is asked again for up to RESUME_WAIT_S (MEASURED lab 3 .43 canary
12-16: `_ps` 10.3 s and `_session` 11.4 s on a box near OOM at a shared-cache build's end failed their callers although the core
answered). A write is never sent twice, and a core that is down still fails at once."""

import io
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_corecall as CC  # noqa: E402
import frostline_sessions as SS  # noqa: E402
import session_store_fake as SSF  # noqa: E402


class SlowCore:
    """a fake core that leaves its first SILENT calls unanswered (open, never a reply), then answers ok"""

    def __init__(self, path: str, silent: int) -> None:
        self.silent, self.calls, self.held = silent, [], []
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen(8)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            (size,) = struct.unpack(">I", conn.recv(4, socket.MSG_WAITALL))
            call = json.loads(conn.recv(size, socket.MSG_WAITALL))
            self.calls.append(call["verb"] + ":" + call["args"].get("action", ""))
            if len(self.calls) <= self.silent:
                self.held.append(conn)  # taken, never answered
                continue
            result = {"doc": {"state": "ready"}, "devices": [], "leftover": []}
            body = json.dumps({"t": "exit", "code": 0, "result": result}).encode()
            with conn:
                conn.sendall(struct.pack(">I", len(body)) + body)

    def close(self) -> None:
        self.server.close()
        for c in self.held:
            c.close()


class SlowReads(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="slow")
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "core.sock")
        for patch in (
            mock.patch.object(CC, "CORE_SOCKET", self.path),
            mock.patch.object(CC, "CALL_TIMEOUT_S", 0.2),
            mock.patch.object(SS, "RESUME_WAIT_S", 5.0),
            mock.patch.object(SS, "_held", None),
            mock.patch.object(SS, "_buffer", []),
            SSF.real_core_call(),
        ):
            self.enterContext(patch)

    def core(self, silent: int) -> SlowCore:
        core = SlowCore(self.path, silent)
        self.addCleanup(core.close)
        return core

    def test_a_read_the_core_was_slow_to_answer_is_asked_again(self) -> None:
        core = self.core(silent=2)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(SS.read("d1"), {"state": "ready"})
        self.assertEqual(core.calls, ["_session:get"] * 3)
        self.assertRegex(
            err.getvalue(), r"^store slow: _session get answered after \d+ s\n$"
        )

    def test_a_read_answered_at_once_prints_nothing(self) -> None:
        self.core(silent=0)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            SS.read("d1")
        self.assertEqual(err.getvalue(), "")

    def test_the_process_query_is_asked_again(self) -> None:
        core = self.core(silent=1)
        self.assertEqual(SS.live(), [])
        self.assertEqual(core.calls, ["_ps:", "_ps:"])

    def test_a_write_is_sent_once(self) -> None:
        core = self.core(silent=1)
        with self.assertRaises(SS.SessionStoreError):
            SS.write("d1", {"state": "booting"})
        self.assertEqual(core.calls, ["_session:put"])

    def test_a_core_that_is_down_fails_at_once(self) -> None:
        t = time.monotonic()
        with self.assertRaises(SS.SessionStoreError):
            SS.read("d1")
        self.assertLess(time.monotonic() - t, 1.0)

    def test_a_read_is_asked_again_only_within_the_bound(self) -> None:
        core = self.core(silent=1000)
        with (
            mock.patch.object(SS, "RESUME_WAIT_S", 0.5),
            self.assertRaises(SS.SessionStoreError),
        ):
            SS.read("d1")
        self.assertIn(len(core.calls), range(2, 6))


if __name__ == "__main__":
    unittest.main()
