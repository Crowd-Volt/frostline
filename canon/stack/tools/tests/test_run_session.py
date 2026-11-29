import contextlib
import io
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_run_session as SESSION
import session_store_fake  # noqa: F401  (the session store is the fake)

# The real service loop in a process of its own: it delivers one call to the "device" (a line in a log), then is killed
# with the reply unsent, as the worker scope's CPU kill does it.
KILLED_IN_FLIGHT = """
import os, signal, sys
from types import ModuleType
import frostline_run_session as session
def deliver(_core, argv, *_limits):
    with open(sys.argv[1], "a") as log:
        log.write(argv[0] + "\\n")
    os.kill(os.getpid(), signal.SIGKILL)
session._capture_call = deliver
session._serve_requests(ModuleType("core"), 0, 1)
"""


class PipeTests(unittest.TestCase):
    def test_code_mode_hot_calls_use_run_session_instead_of_legacy_adapter(
        self,
    ) -> None:
        import frostline_client_main as caller
        import frostline_run as run
        import frostline_users as users

        run_id = "r-000000000000"
        hot_verbs = (["tap", "10", "10"], ["tap", "20", "20", "--no-wait"])

        def run_script(
            _script: str,
            _exec_cli: object,
            *,
            on_start: Callable[[], None],
            service_session: SESSION.Client,
            session_cli: Callable[[list[str], str], dict[str, object]],
            **_options: object,
        ) -> dict[str, bool]:
            self.assertEqual(
                service_session.argv(run_id)[-5:],
                ["--device", "fixture", "run-session", "--run-id", run_id],
            )
            on_start()
            for args in hot_verbs:
                self.assertTrue(session_cli(args, run_id)["ok"])
            # d.on(NAME): the session drives the run's device only, so a call
            # that names another one must not reach it
            for name in ("fixture", "other"):
                args = ["--json", "--device", name, "tap", "9", "9"]
                self.assertTrue(session_cli(args, run_id)["ok"])
            return {"ok": True}

        with (
            mock.patch.object(caller, "DEVICE_ARG", "fixture"),
            mock.patch.object(users, "member_process_problem", return_value=None),
            mock.patch.object(users, "multi_user", return_value=False),
            mock.patch.object(run, "policy_status", return_value={}),
            mock.patch.object(run, "run_script", side_effect=run_script),
            mock.patch.object(
                run, "run_capped", return_value=(b'{"ok":true}\n', 0, None)
            ) as legacy,
            mock.patch.object(
                SESSION.Client, "call", return_value=(b'{"ok":true}\n', 0, None)
            ) as session,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                caller.run_as_caller(["run", "-c", "d.look()"], True, False), 0
            )
        self.assertEqual(
            [call.args[0] for call in session.call_args_list],
            [*hot_verbs, ["tap", "9", "9"]],
        )
        legacy.assert_called_once()
        self.assertIn("other", legacy.call_args.args[0])

    def test_code_mode_look_and_screenshot_take_the_go_route(self) -> None:
        import frostline_client_main as caller

        with mock.patch.object(caller, "DEVICE_ARG", "fixture"):
            self.assertEqual(
                caller.code_mode_command(["--json", "look", "--broker-frame"])[:3],
                [caller.FRONT, "_dispatch", "--"],
            )
            # the public route writes the PNG as the caller, on the run's device
            self.assertEqual(
                caller.code_mode_command(["--json", "screenshot", "a.png"]),
                [caller.FRONT, "--device", "fixture", "--json", "screenshot", "a.png"],
            )
            self.assertEqual(
                caller.code_mode_command(["--device", "d2", "screenshot"]),
                [caller.FRONT, "--device", "d2", "screenshot"],
            )

    def test_swipe_key_and_back_go_through_the_core_not_a_python_verb(self) -> None:
        import frostline_client_main as caller
        import frostline_run_session as session

        for argv in (
            ["--json", "swipe", "1", "2", "3", "4"],
            ["--json", "key", "return"],
            ["--json", "back", "--timeout", "5"],
            ["--json", "back", "--expect-visible", "Settings"],
        ):
            with self.subTest(argv[1:]):
                self.assertFalse(session.accepts(argv[1:]))
                self.assertEqual(
                    caller.code_mode_command(argv),
                    [caller.FRONT, "_dispatch", "--", *argv],
                )

    def test_every_go_served_verb_goes_to_the_front_not_the_python_cli(self) -> None:
        import frostline_client_main as caller
        import frostline_run_session as session

        for argv in (
            ["--json", "wait-for", "--timeout", "2", "--", "About"],
            ["--json", "wait-stable", "250", "--timeout=wall:2s"],
            ["--json", "find", "Search"],
            ["--json", "expect", "--visible", "Settings"],
            ["--json", "ui-tree", "--compact"],
        ):
            with self.subTest(argv[1:]):
                self.assertFalse(session.accepts(argv[1:]))
                self.assertEqual(
                    caller.code_mode_command(argv),
                    [caller.FRONT, "_dispatch", "--", *argv],
                )

    def test_the_run_session_serves_only_verbs_the_python_cli_has(self) -> None:
        import frostline_client_main as caller
        import frostline_run_session as session

        # the session runs the Python CLI in process: a verb the Go core serves would only be refused there
        self.assertEqual(session.VERBS & caller.go_served_verbs(), {"tap"})

    def test_a_service_killed_mid_input_delivers_it_once(self) -> None:
        for argv in (["tap", "20", "20"],):
            with self.subTest(argv[0]):
                reply, delivered, ends_run = self._killed_in_flight(argv)
                self.assertEqual(delivered, [argv[0]])
                self.assertEqual(reply["error"], "outcome-unknown")
                self.assertTrue(ends_run, "a script must not retry it either")

    def _killed_in_flight(
        self, argv: list[str]
    ) -> tuple[dict[str, object], list[str], bool]:
        """One inner call of a real caller over a real Client; what it answered and every delivery to the device."""
        import frostline_client_main as caller
        import frostline_run as run
        import frostline_users as users

        replies: list[dict[str, object]] = []
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "delivered"
            tools = Path(__file__).resolve().parents[1]
            service = subprocess.Popen(
                [sys.executable, "-c", KILLED_IN_FLIGHT, str(log)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                env=dict(os.environ, PYTHONPATH=str(tools)),
            )
            assert service.stdin is not None and service.stdout is not None
            client = SESSION.Client(lambda _run_id: [])
            client.pipes = (
                os.dup(service.stdin.fileno()),
                os.dup(service.stdout.fileno()),
            )
            service.stdin.close()
            service.stdout.close()

            def cold(*_command: object, **_options: object) -> tuple[bytes, int, None]:
                with log.open("a") as out:
                    out.write("cold\n")
                return b'{"ok":true}\n', 0, None

            def run_script(
                _script: str,
                _exec_cli: object,
                *,
                session_cli: Callable[[list[str], str], dict[str, object]],
                **_options: object,
            ) -> dict[str, bool]:
                replies.append(session_cli(["--json", *argv], "r-000000000000"))
                return {"ok": True}

            try:
                with (
                    mock.patch.object(caller, "DEVICE_ARG", "fixture"),
                    mock.patch.object(
                        users, "member_process_problem", return_value=None
                    ),
                    mock.patch.object(users, "multi_user", return_value=False),
                    mock.patch.object(run, "policy_status", return_value={}),
                    mock.patch.object(run, "run_script", side_effect=run_script),
                    mock.patch.object(run, "run_capped", side_effect=cold),
                    mock.patch.object(SESSION, "Client", return_value=client),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    caller.run_as_caller(["run", "-c", "d.tap()"], True, False)
                self.assertEqual(service.wait(timeout=5), -signal.SIGKILL)
            finally:
                client.close()
                service.kill()
                service.wait()
            delivered = log.read_text().split()
        return replies[0], delivered, run.ends_run(argv[0], replies[0], False)

    def test_scope_launcher_keeps_service_pipes_out_of_worker(self) -> None:
        client = SESSION.Client(
            lambda _run_id: [
                sys.executable,
                "-c",
                "import os,sys; print(os.getpid(), flush=True); sys.stdin.buffer.read()",
            ]
        )
        self.addCleanup(client.close)
        argv = client.launch(
            "r-000000000000",
            [
                sys.executable,
                "-c",
                "import os,sys; assert not any(os.path.exists(p) for p in sys.argv[1:])",
            ],
            0,
        )
        argv += [f"/proc/self/fd/{fd}" for fd in client.child_fds]
        with subprocess.Popen(argv, pass_fds=client.child_fds) as worker:
            client.close_children()
            self.assertEqual(worker.wait(timeout=2), 0)
        assert client.pipes is not None
        with os.fdopen(os.dup(client.pipes[1]), "rb") as reply:
            self.assertTrue(
                select.select([reply], [], [], 2)[0], "service never published its pid"
            )
            pidfd = os.pidfd_open(int(reply.readline()))
        self.addCleanup(os.close, pidfd)
        client.close()
        poller = select.poll()
        poller.register(pidfd, select.POLLIN)
        self.assertTrue(
            poller.poll(2000), "service must exit after the run closes its pipes"
        )

    def test_framing_roundtrip_and_limits(self) -> None:
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        deadline = time.monotonic() + 2
        value = {"argv": ["tap-label", "--", "test ✓"], "seconds": 2}
        SESSION.send(writer, value, 4096, deadline)
        self.assertEqual(SESSION.receive(reader, 4096, deadline), value)
        with self.assertRaises(SESSION.CTRL.ProtocolError):
            SESSION.send(writer, value, 4, deadline)

    def test_dead_service_disables_transport(self) -> None:
        client = SESSION.Client(lambda _run_id: ["/bin/false"])
        self.addCleanup(client.close)
        argv = client.launch("r-000000000000", ["/bin/true"], 0)
        with subprocess.Popen(argv, pass_fds=client.child_fds) as worker:
            client.close_children()
            self.assertEqual(worker.wait(timeout=2), 0)
        # It never greeted, so nothing was sent: even a tap may take the per-call path.
        self.assertIsNone(client.call(["tap", "1", "1"], time.monotonic() + 2, 2))
        self.assertIsNotNone(client.reason)
        self.assertIsNone(client.pipes)

    def test_session_argv_cannot_select_a_device_or_arbitrary_output(self) -> None:
        self.assertFalse(SESSION.accepts(["tap", "--device", "other", "1", "1"]))
        # look and screenshot are the Go core's: the session never takes them
        self.assertFalse(SESSION.accepts(["look", "--broker-frame"]))
        self.assertFalse(SESSION.accepts(["screenshot", "-"]))
        self.assertFalse(
            SESSION.accepts(["tap-label", "--", "--device"])
        )  # `tap-label` is the core's
        self.assertFalse(SESSION.accepts(["tap", "--", "1", "1"]))
        self.assertFalse(SESSION.accepts(["type", "--", "a"]))  # `type` is the core's

    def test_device_started_after_service_open_stops_service_on_down(self) -> None:
        code = """
import json, os, signal, sys, threading
from pathlib import Path
from unittest.mock import patch
from frostline_run_session import _watch_device
pidfd_open = os.pidfd_open
def observe_supervisor(pid):
    fd = pidfd_open(pid)
    print("watching", flush=True)
    return fd
state = Path(sys.argv[1])
def read_session():
    return json.loads(state.read_text()) if state.exists() else None
with patch("os.pidfd_open", observe_supervisor):
    threading.Thread(target=_watch_device, args=(read_session, read_session()), daemon=True).start()
    print("ready", flush=True)
    signal.pause()
"""
        tools = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "session.json"
            service = subprocess.Popen(
                [sys.executable, "-c", code, str(state)],
                stdout=subprocess.PIPE,
                env=dict(os.environ, PYTHONPATH=str(tools)),
            )
            supervisor = subprocess.Popen(["/bin/sleep", "30"])
            try:
                assert service.stdout is not None
                self.assertTrue(select.select([service.stdout], [], [], 3)[0])
                self.assertEqual(service.stdout.readline(), b"ready\n")
                pending = state.with_suffix(".tmp")
                pending.write_text(
                    json.dumps(
                        {
                            "id": "late",
                            "state": "ready",
                            "supervisor_pid": supervisor.pid,
                        }
                    )
                )
                pending.replace(state)
                self.assertTrue(select.select([service.stdout], [], [], 3)[0])
                self.assertEqual(service.stdout.readline(), b"watching\n")
                # The run transport stays open while down ends its device supervisor.
                supervisor.terminate()
                supervisor.wait(timeout=3)
                self.assertLess(service.wait(timeout=3), 0)
            finally:
                for proc in (supervisor, service):
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait(timeout=3)
                if service.stdout:
                    service.stdout.close()


class DispatchTests(unittest.TestCase):
    def test_dispatch_matches_cli_option_parsing_and_resets_globals(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            tools = Path(__file__).resolve().parents[1]
            env = dict(
                os.environ, FROSTLINE_HOME=str(tools.parent), FROSTLINE_STATE=directory
            )
            child_env = dict(
                env,
                FL_FAKE_SESSIONS=str(Path(directory) / "fake-sessions.json"),
                PYTHONPATH=str(Path(__file__).resolve().parent / "fake_core"),
            )
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(sys, "argv", ["frostline"]),
            ):
                import frostline_core as core
            before = (
                list(sys.argv),
                Path.cwd(),
                dict(os.environ),
                core.DEVICE,
                core.READ_SOURCES,
            )
            original_main = core.main

            def mutate_after_dispatch(*, session_limit: float | None = None) -> None:
                try:
                    original_main(session_limit=session_limit)
                finally:
                    os.chdir(directory)
                    os.environ["RUN_SESSION_TEST_CHANGED"] = "1"
                    core.set_device("discarded")
                    core.READ_SOURCES["discarded"] = True

            self.enterContext(mock.patch.object(core, "main", mutate_after_dispatch))
            for command in (
                ["tap", "invalid"],
                ["wait-stable", "--timeout", "0.1"],
            ):
                code, result = SESSION._capture_call(core, command, 5, 4096)
                self.assertNotEqual(code, 0)
                spawned = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(tools / "frostline.py"),
                        "--json",
                        *command,
                    ],
                    env=child_env,
                    capture_output=True,
                    timeout=5,
                )
                self.assertEqual(code, spawned.returncode)
                parsed = [
                    json.loads(raw.splitlines()[-1]) for raw in (result, spawned.stdout)
                ]
                for record in parsed:
                    record.pop("ms", None)
                self.assertEqual(parsed[0], parsed[1])
                self.assertEqual(
                    (
                        list(sys.argv),
                        Path.cwd(),
                        dict(os.environ),
                        core.DEVICE,
                        core.READ_SOURCES,
                    ),
                    before,
                )

    def test_call_deadline_keeps_the_service_dispatch_usable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "FROSTLINE_HOME": str(Path(__file__).resolve().parents[2]),
                        "FROSTLINE_STATE": directory,
                    },
                ),
                mock.patch.object(sys, "argv", ["frostline"]),
            ):
                import frostline_core as core
            with mock.patch.object(
                core, "_member_io", side_effect=lambda _args: time.sleep(0.2)
            ):
                with self.assertRaises(core.RunSessionExpired):
                    SESSION._capture_call(core, ["tap", "1", "1"], 0.03, 4096)
            code, raw = SESSION._capture_call(core, ["tap", "1", "1"], 1, 4096)
        self.assertEqual(code, core.EXIT["no-session"])
        self.assertEqual(json.loads(raw.splitlines()[-1])["error"], "no-session")
