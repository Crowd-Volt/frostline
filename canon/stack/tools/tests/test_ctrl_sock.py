"""The CLI side of the device control socket (frostline_ctrl_sock.Client) and its bridge in frostline_core.

The server is the parked Go supervisor's (resident-worker ctrlserver.go; contract in resident-worker/CTRL-SPEC.md). Its
own guarantees (peers, framing, limits, endpoint reclaim, the request-ID log) are tested in Go: ctrl_test.go and
ctrlridlog_test.go. Here the client is checked against a stand-in server, and the CLI bridge end to end against the Go
server (`frostline-resident ctrl-serve`, built for this host; skipped without Go)."""

import argparse
import contextlib
import ctypes
import hashlib
import json
import os
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import frostline_ctrl_sock as CTRL  # noqa: E402
import session_store_fake as SSF  # noqa: E402
from _activity import present_bytes  # noqa: E402
from frostline_commands.specs import TAP as TAP_SPEC  # noqa: E402
from test_resident_worker import worker_binary  # noqa: E402


class StandIn:
    """One-connection-at-a-time stand-in server at the endpoint of (state, session): answers each request with
    reply(request) -> bytes (a whole frame), or holds it when reply returns None."""

    def __init__(
        self,
        state: Path,
        session: str,
        reply: Callable[[Any], bytes | None],
    ) -> None:
        self.requests = []
        self.reply = reply
        directory = Path(state) / "control-socket"
        directory.mkdir(mode=0o700, exist_ok=True)
        name = hashlib.sha256(session.encode()).hexdigest()[:24] + ".sock"
        self._dir = CTRL.directory_fd(directory)
        fd = self._dir.__enter__()
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(CTRL.fd_path(fd) / name))
        os.chmod(directory / name, 0o600)
        self.sock.listen(4)
        self.sock.settimeout(0.2)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (TimeoutError, OSError):
                continue
            with conn:
                conn.settimeout(3)
                with contextlib.suppress(OSError, EOFError, CTRL.ProtocolError):
                    while not self.stop.is_set():
                        request = CTRL._receive(
                            conn, CTRL.MAX_REQUEST, time.monotonic() + 3
                        )
                        self.requests.append(request)
                        out = self.reply(request)
                        if out is None:
                            self.stop.wait(3)
                            break
                        conn.sendall(out)

    def close(self) -> None:
        self.stop.set()
        self.thread.join(3)
        self.sock.close()
        self._dir.__exit__(None, None, None)


def frame(value: object) -> bytes:
    body = json.dumps(value, separators=(",", ":")).encode()
    return struct.pack("!I", len(body)) + body


class ClientSide(unittest.TestCase):
    def setUp(self) -> None:
        umask = os.umask(0o002)
        self.addCleanup(os.umask, umask)
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())) / (
            "device-" + "d" * 120
        )
        self.state.mkdir(mode=0o700)
        self.session = "fixture-session"

    def stand_in(self, reply: Callable[[Any], bytes | None]) -> StandIn:
        server = StandIn(self.state, self.session, reply)
        self.addCleanup(server.close)
        return server

    def client(self, pid: int | None = None) -> CTRL.Client:
        return CTRL.Client(
            self.state, self.session, os.getpid() if pid is None else pid
        )

    def test_no_endpoint_is_unavailable(self) -> None:
        with self.assertRaises(CTRL.Unavailable), self.client():
            self.fail("connected without a server")

    def test_a_long_state_path_connects_through_the_directory_descriptor(self) -> None:
        self.stand_in(
            lambda r: frame(
                {"jsonrpc": "2.0", "id": r["id"], "result": {"session": self.session}}
            )
        )
        self.assertGreater(len(os.fsencode(self.state)), 108)
        with self.client() as peer:
            self.assertEqual(peer.call("ping"), {"session": self.session})

    def test_client_refuses_peer_pid_mismatch(self) -> None:
        self.stand_in(
            lambda r: frame(
                {"jsonrpc": "2.0", "id": r["id"], "result": {"session": self.session}}
            )
        )
        with self.assertRaises(PermissionError), self.client(pid=os.getpid() + 1):
            self.fail("connected to an unverified server")

    def test_client_rejects_oversized_reply_before_reading_body(self) -> None:
        self.stand_in(lambda r: struct.pack("!I", CTRL.MAX_RESPONSE + 1))
        with (
            self.client() as peer,
            self.assertRaisesRegex(CTRL.ProtocolError, "size limit"),
        ):
            peer.call("ping", timeout=1)

    def test_client_rejects_mismatched_response_id(self) -> None:
        self.stand_in(
            lambda r: frame(
                {
                    "jsonrpc": "2.0",
                    "id": r["id"] + 1,
                    "result": {"session": self.session},
                }
            )
        )
        with self.client() as peer, self.assertRaisesRegex(CTRL.ProtocolError, "ID"):
            peer.call("ping")

    def test_client_never_follows_a_symlink_at_the_endpoint(self) -> None:
        directory = self.state / "control-socket"
        directory.mkdir(mode=0o700)
        target = self.state / "protected"
        target.write_text("keep")
        (
            directory
            / (hashlib.sha256(self.session.encode()).hexdigest()[:24] + ".sock")
        ).symlink_to(target)
        with self.assertRaises(PermissionError), self.client():
            self.fail("client followed a symlink")

    def test_client_timeout_does_not_replay_tap(self) -> None:
        server = self.stand_in(lambda r: None)  # the tap is held: no reply
        with self.client() as peer, self.assertRaises(TimeoutError):
            peer.call("tap", timeout=0.2, x=20, y=30, hold_ms=80)
        time.sleep(0.2)
        self.assertEqual([r["method"] for r in server.requests], ["tap"])


class GoServer:
    """`frostline-resident ctrl-serve` for one session: the parked supervisor's control server alone."""

    def __init__(
        self,
        cli: ModuleType,
        session: dict[str, Any],
        core: SSF.CoreSocket,
        *,
        preexec_fn: Callable[[], object] | None = None,
    ) -> None:
        binary = worker_binary()
        if binary is None:
            raise unittest.SkipTest("no Go toolchain to build the resident worker")
        self.proc = subprocess.Popen(
            [str(binary), "ctrl-serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            preexec_fn=preexec_fn,
        )
        assert (
            self.proc.stdin is not None
            and self.proc.stdout is not None
            and self.proc.stderr is not None
        )
        self.stdin, self.stdout, self.stderr = (
            self.proc.stdin,
            self.proc.stdout,
            self.proc.stderr,
        )
        session["supervisor_pid"] = self.proc.pid
        SSF.STORE.put("@solo", session)
        with (
            mock.patch.object(cli, "SCREEN_W", 402),
            mock.patch.object(cli, "SCREEN_H", 874),
            mock.patch.object(os, "getpid", return_value=self.proc.pid),
        ):
            record = cli._control_record(session)
        record["text_timeout_s"] = 3.0
        record["core_socket"] = core.path
        path = Path(cli.STATE) / "ctrl-record.json"
        path.write_text(json.dumps(record))
        self.stdin.write(str(path) + "\n")
        self.stdin.flush()
        self.ready = self.stdout.readline().strip() == "ready"

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.stdin.close()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.stdout.close()
        self.stderr.close()


class CliBridge(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.core = SSF.CoreSocket(
            str(self.top / "core.sock")
        )  # the store the Go worker reads the session from
        self.addCleanup(self.core.close)
        with (
            mock.patch.dict(
                os.environ,
                {
                    "FROSTLINE_HOME": str(TOOLS.parent),
                    "FROSTLINE_STATE": str(self.top / "state"),
                },
            ),
            mock.patch.object(sys, "argv", ["frostline"]),
        ):
            import frostline_core as frostline
        self.cli = frostline
        self.state = self.top / "agent"
        self.state.mkdir(mode=0o700)
        self.frames = self.top / "frames"
        self.frames.mkdir(mode=0o700)
        self.session: dict[str, Any] = {
            "id": "test",
            "state": "ready",
            "t_up": time.time(),
            "frames": str(self.frames),
            "supervisor_pid": os.getpid(),
            "context": 12,
        }
        self.root = (
            self.top / "root"
        )  # the state root: every device's control socket (nsguard hides it)
        self.root.mkdir(mode=0o700)
        self.enterContext(
            mock.patch.multiple(
                self.cli, INSTALLED=True, STATE=self.state, R=self.root, DEVICE=None
            )
        )
        self.enterContext(
            mock.patch.object(self.cli, "supervisor_alive", return_value=True)
        )
        SSF.STORE.put("@solo", self.session)

    def serve(self, **options: Callable[[], object] | None) -> GoServer:
        server = GoServer(self.cli, self.session, self.core, **options)
        self.addCleanup(server.close)
        return server

    def write_session(self, **changes: object) -> None:
        self.session.update(changes)
        SSF.STORE.put("@solo", self.session)

    def answer(
        self,
        request: str,
        response: str,
        body: object,
        frames: Path | None = None,
        timeout: float = 4,
    ) -> bool:
        """the guest: answers `request` in `frames` with `body` once it shows up"""
        frames = frames or self.frames
        deadline = time.monotonic() + timeout
        while not (frames / request).is_file():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        tmp = frames / (response + ".tmp")
        tmp.write_text(json.dumps(body))
        tmp.rename(frames / response)
        return True

    def answer_tree(self, frames: Path, index: int = 1) -> bool:
        return self.answer(
            f"frostline-text-cmd-{index:d}.txt",
            f"frostline-text-result-{index:d}.json",
            {"status": "ok", "nodes": []},
            frames,
        )

    def tree_through_socket(self) -> dict[str, Any]:
        with (
            mock.patch.object(self.cli, "name_tabs"),
            mock.patch.object(self.cli, "hosted_trees", return_value=[]),
        ):
            return self.cli.get_tree(self.session)

    def test_the_record_names_this_session(self) -> None:
        record = self.cli._control_record(self.session)
        self.assertEqual(
            record["key"], self.cli._control_session_key(self.session, os.getpid())
        )
        self.assertEqual(
            (record["sid"], record["frames"], record["t_up"]),
            ("test", str(self.frames), self.session["t_up"]),
        )
        self.assertEqual(
            (record["state"], record["session_key"]), (str(self.state), "@solo")
        )
        self.assertEqual(record["socket_root"], str(self.root))

    def test_a_checkout_that_is_not_installed_publishes_no_socket(self) -> None:
        with mock.patch.object(self.cli, "INSTALLED", False):
            self.assertIsNone(self.cli._control_record(self.session))

    def test_a_session_without_frames_publishes_no_socket(self) -> None:
        self.assertIsNone(
            self.cli._control_record(
                {k: v for k, v in self.session.items() if k != "frames"}
            )
        )

    def test_tree_and_coordinate_tap_through_the_go_server_and_absence_fallback(
        self,
    ) -> None:
        server = self.serve()
        self.assertTrue(
            server.ready, server.stderr.read() if server.proc.poll() is not None else ""
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertIsNotNone(self.cli._control_socket_call(self.session, "ping"))
            job = pool.submit(
                self.answer,
                "frostline-text-cmd-1.txt",
                "frostline-text-result-1.json",
                {"status": "ok", "nodes": []},
            )
            self.assertEqual(self.tree_through_socket()["nodes"], [])
            self.assertTrue(job.result(timeout=5))
            job = pool.submit(
                self.answer,
                "frostline-input-plan-1.bin",
                "frostline-plan-result-1.json",
                {"status": "done"},
            )
            tap = argparse.Namespace(x=10, y=20, text=None, hold=80)
            self.assertEqual(
                TAP_SPEC.handler(
                    TAP_SPEC.bind(tap), self.cli.CommandHost(vars(self.cli))
                )["injector"],
                "done",
            )
            self.assertTrue(job.result(timeout=5))
        server.close()
        with (
            mock.patch.object(
                self.cli, "text_cmd", return_value={"status": "ok", "nodes": []}
            ) as legacy,
            mock.patch.object(self.cli, "name_tabs"),
            mock.patch.object(self.cli, "hosted_trees", return_value=[]),
        ):
            self.cli.get_tree(self.session)
            legacy.assert_called_once_with(self.session, "tree", "", forget=False)
        with mock.patch.object(
            self.cli, "send_plan", return_value=(2, {"status": "done"})
        ) as legacy:
            self.assertEqual(
                TAP_SPEC.handler(
                    TAP_SPEC.bind(tap), self.cli.CommandHost(vars(self.cli))
                )["plan"],
                2,
            )
            legacy.assert_called_once()

    def test_lost_tap_reply_never_uses_legacy_fallback(self) -> None:
        self.assertTrue(self.serve().ready)
        tap = argparse.Namespace(x=10, y=20, text=None, hold=80)
        with (
            mock.patch.object(CTRL.Client, "call", side_effect=TimeoutError),
            mock.patch.object(self.cli, "send_plan") as legacy,
        ):
            with self.assertRaisesRegex(self.cli.Fail, "control socket interrupted"):
                TAP_SPEC.handler(
                    TAP_SPEC.bind(tap), self.cli.CommandHost(vars(self.cli))
                )
            legacy.assert_not_called()

    def test_present_wait_samples_the_bound_frames_directory(self) -> None:
        (self.frames / "display.present").write_bytes(
            present_bytes(count=11)
        )  # r7: the activity count (+192)
        self.assertTrue(self.serve().ready)
        self.assertEqual(
            self.cli._control_socket_call(
                self.session, "present_wait", after=10, timeout_ms=100
            ),
            {"count": 11},
        )

    def test_bridge_receipts_reject_symlink_fifo_and_oversize(self) -> None:
        target = self.top / "target"
        target.write_text('{"private":true}')
        leaf = self.frames / "receipt"
        leaf.symlink_to(target)
        with self.assertRaises(OSError):
            self.cli._control_receipt(leaf, 256)
        leaf.unlink()
        os.mkfifo(leaf)
        with self.assertRaises(OSError):
            self.cli._control_receipt(leaf, 256)
        leaf.unlink()
        leaf.write_text(" " * 512)
        with self.assertRaisesRegex(ValueError, "read limit"):
            self.cli._control_receipt(leaf, 256)

    def test_a_relaunch_moves_the_server_to_the_new_generation(self) -> None:
        # relaunch renames frames/ to frames.g1 and creates a fresh frames/, and resets the counters: the server must follow
        self.assertTrue(self.serve().ready)
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(self.answer_tree, self.frames)
            self.assertEqual(self.tree_through_socket()["nodes"], [])
            self.assertTrue(job.result(timeout=5))
            self.write_session(state="relaunching")
            os.rename(self.frames, self.top / "frames.g1")
            archived = sorted(p.name for p in (self.top / "frames.g1").iterdir())
            self.frames.mkdir(mode=0o700)
            for name in ("plan", "text", "context"):
                with contextlib.suppress(OSError):
                    self.cli.counter_path(self.session, name).unlink()
            job = pool.submit(self.answer_tree, self.frames)
            self.assertEqual(
                self.tree_through_socket()["nodes"], []
            )  # mid-switch: the file route, into the live frames/
            self.assertTrue(job.result(timeout=5))
            for name in ("plan", "text", "context"):
                with contextlib.suppress(OSError):
                    self.cli.counter_path(self.session, name).unlink()
            for leftover in self.frames.iterdir():
                leftover.unlink()
            self.write_session(state="ready", generation=2)
            job = pool.submit(self.answer_tree, self.frames)
            self.assertEqual(self.tree_through_socket()["nodes"], [])
            self.assertTrue(
                job.result(timeout=5)
            )  # the command went to the NEW directory ...
            self.assertEqual(
                sorted(p.name for p in (self.top / "frames.g1").iterdir()), archived
            )  # ... nothing to the archive

    def test_a_switch_the_session_has_not_caught_up_with_is_served_by_the_file_route(
        self,
    ) -> None:
        self.assertTrue(self.serve().ready)
        os.rename(self.frames, self.top / "frames.g1")
        self.frames.mkdir(mode=0o700)
        archived = sorted(p.name for p in (self.top / "frames.g1").iterdir())
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(self.answer_tree, self.frames)
            self.assertEqual(
                self.tree_through_socket()["nodes"], []
            )  # answered in the live directory: the file route
            self.assertTrue(job.result(timeout=5))
        self.assertEqual(
            sorted(p.name for p in (self.top / "frames.g1").iterdir()), archived
        )

    def test_present_samples_follow_the_pinned_generation_only(self) -> None:
        (self.frames / "display.present").write_bytes(present_bytes(count=11))
        self.assertTrue(self.serve().ready)
        self.assertEqual(
            self.cli._control_socket_call(
                self.session, "present_wait", after=10, timeout_ms=100
            ),
            {"count": 11},
        )
        os.rename(
            self.frames, self.top / "frames.g1"
        )  # the archive keeps its old count; nothing new is published yet
        self.frames.mkdir(mode=0o700)
        self.assertEqual(
            self.cli._control_socket_call(
                self.session, "present_wait", after=10, timeout_ms=50
            ),
            {"count": None},
        )

    def test_an_extension_launched_supervisor_publishes_no_endpoint(self) -> None:
        def sandboxed() -> None:
            ctypes.CDLL(None).prctl(
                38, 1, 0, 0, 0
            )  # NoNewPrivs, as frostline_ext.py's children inherit it

        server = self.serve(preexec_fn=sandboxed)
        self.assertFalse(server.ready)
        self.assertFalse((self.root / "control-socket").exists())
        self.assertIsNone(self.cli._control_socket_call(self.session, "ping"))

    def test_paired_fixture_roundtrip_latency(self) -> None:
        """MEASURED on each run: a ping through the Go server against the file-drop poll it replaces"""
        self.assertTrue(self.serve().ready)
        request, reply = self.state / "ping.req", self.state / "ping.done"
        stop = threading.Event()

        def poll_worker() -> None:
            while not stop.is_set():
                if request.exists():
                    request.rename(reply)
                stop.wait(0.01)

        pid = self.session["supervisor_pid"]
        with (
            CTRL.Client(
                self.root, self.cli._control_session_key(self.session, pid), pid
            ) as peer,
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            worker = pool.submit(poll_worker)
            try:
                socket_times, poll_times = [], []
                for _ in range(16):
                    t = time.monotonic()
                    peer.call("ping")
                    socket_times.append(time.monotonic() - t)
                    t = time.monotonic()
                    request.touch()
                    deadline = t + 2
                    while not reply.exists() and time.monotonic() < deadline:
                        time.sleep(0.005)
                    reply.unlink()
                    poll_times.append(time.monotonic() - t)
                socket_ms, poll_ms = (
                    statistics.median(rows) * 1000
                    for rows in (socket_times, poll_times)
                )
                print(
                    f"MEASURED Go ctrl server: socket median {socket_ms:.3f} ms, file-drop poll median {poll_ms:.3f} ms",
                    file=sys.stderr,
                    flush=True,
                )
                self.assertLess(socket_ms, poll_ms)
            finally:
                stop.set()
                worker.result(timeout=2)

    def test_occupied_mailbox_names_end_in_a_busy_refusal_not_a_long_walk(self) -> None:
        for n in range(1, self.cli.CONTROL_NAME_PROBES + 40):
            (self.frames / (f"frostline-text-cmd-{n:d}.txt")).touch()
        started = time.monotonic()
        with self.assertRaises(self.cli.Fail) as caught:
            self.cli.text_cmd(
                self.session,
                "tree",
                "",
                pinned_frames=self.frames,
                deadline=time.monotonic() + 5,
            )
        self.assertEqual(caught.exception.kind, "busy")
        self.assertLess(time.monotonic() - started, 2)
        with self.assertRaises(self.cli.Fail) as caught:
            for n in range(1, self.cli.CONTROL_NAME_PROBES + 40):
                (self.frames / (f"frostline-input-plan-{n:d}.bin")).touch()
            self.cli._send_plan(
                self.session,
                [],
                1.0,
                False,
                False,
                pinned_frames=self.frames,
                deadline=time.monotonic() + 5,
            )
        self.assertEqual(caught.exception.kind, "busy")

    def test_a_held_input_lock_ends_at_the_calls_deadline(self) -> None:
        with self.cli.Flock(self.state / "input.lock"):
            started = time.monotonic()
            with self.assertRaises(self.cli.Fail) as caught:
                self.cli._send_plan(
                    self.session,
                    [],
                    1.0,
                    False,
                    False,
                    pinned_frames=self.frames,
                    deadline=time.monotonic() + 0.3,
                )
            self.assertEqual(caught.exception.kind, "busy")
            self.assertLess(time.monotonic() - started, 2)

    def test_a_guest_receipt_without_a_usable_status_is_not_an_outcome(self) -> None:
        (self.frames / "frostline-plan-result-1.json").write_text(
            json.dumps({"status": ["done"]})
        )
        with self.assertRaises(self.cli.Fail) as caught:
            self.cli._send_plan(
                self.session,
                [],
                1.0,
                False,
                False,
                pinned_frames=self.frames,
                deadline=time.monotonic() + 3,
            )
        self.assertEqual(caught.exception.kind, "device-failed")
