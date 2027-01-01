"""Stage 1a transport and namespace checks with a synthetic device worker."""

import contextlib
import errno
import fcntl
import hashlib
import io
import json
import os
import resource
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import FrameType, SimpleNamespace
from typing import Any, NoReturn
from unittest import mock

import frostline_exec
import frostline_mount
import frostline_nsguard as guard
import frostline_resident
import frostline_tree as tree

# Its import makes a state folder, which the steps that are killed would leave behind.
if __name__ != "__main__" or sys.argv[1:2] == ["fixture"]:
    from test_resident_worker import COMM, comm, worker_binary
    from test_resident_worker import wait_for as wait_until

VIEW_CACHE = tree.TOOLS.parents[2] / "runtime/ui-runtime-inputs/view_cache.py"
HELPER = Path(tree.__file__).resolve()
SCRIPT = Path(__file__).resolve()
FIXTURE_STABLE_KEY = "b" * 64


class TreeLaunch(unittest.TestCase):
    def test_headless_reentry_requires_namespace_and_no_new_privileges(self) -> None:
        args = ["test", "s-1", "/ctl", "test", "--headless", "Logic.xctest"]
        for inside, nnp in ((False, 1), (True, 0), (True, 1)):
            with (
                self.subTest(inside=inside, nnp=nnp),
                mock.patch.object(guard, "inside", return_value=inside),
                mock.patch.object(
                    Path, "read_text", return_value=f"NoNewPrivs:\t{nnp}\n"
                ),
                mock.patch.object(sys, "argv", []),
                mock.patch.object(tree, "take_handoff", return_value={"id": "s-1"}),
                mock.patch.dict(
                    sys.modules, {"frostline_core": mock.Mock()}
                ) as modules,
                contextlib.redirect_stderr(mock.Mock()) as stderr,
            ):
                cli = modules["frostline_core"].main
                if inside and nnp:
                    cli.side_effect = SystemExit(17)
                    with self.assertRaises(SystemExit) as exited:
                        tree.main(args)
                    self.assertEqual(exited.exception.code, 17)
                    cli.assert_called_once_with(
                        headless_tree=("s-1", "/ctl", {"id": "s-1"})
                    )
                else:
                    self.assertEqual(tree.main(args), 125)
                    stderr.write.assert_any_call(
                        "frostline launch: headless XCTest requires its guarded launch worker"
                    )
                    cli.assert_not_called()

    def test_headless_client_normalizes_output_mode(self) -> None:
        for supplied, expected in (
            ("JSON", {"FROSTLINE_OUTPUT": "json"}),
            ("Human", {"FROSTLINE_OUTPUT": "human"}),
            ("PLAIN", {"FROSTLINE_OUTPUT": "plain"}),
            ("", {}),
            ("auto", {}),
            ("unrecognized", {}),
        ):
            with (
                self.subTest(supplied=supplied),
                mock.patch.dict(os.environ, {"FROSTLINE_OUTPUT": supplied}, clear=True),
                mock.patch.object(tree, "endpoint"),
                mock.patch.object(tree, "packet") as sent,
                mock.patch.object(
                    tree, "receive", return_value=contextlib.nullcontext(([0, ""], []))
                ),
                open(os.devnull, "rb") as stream,
                mock.patch.object(sys, "stdin", stream),
                mock.patch.object(sys, "stdout", stream),
                mock.patch.object(sys, "stderr", stream),
            ):
                self.assertEqual(
                    tree.headless(
                        "/state",
                        Path("/ctl"),
                        {"id": "s-1"},
                        ["test", "--headless"],
                        None,
                    ),
                    (0, ""),
                )
                self.assertEqual(sent.call_args.args[1]["env"], expected)

    def test_fatal_worker_signal_disables_core_dumps_before_raising(self) -> None:
        calls = mock.Mock()
        with (
            mock.patch.object(resource, "setrlimit", calls.setrlimit),
            mock.patch.object(signal, "signal"),
            mock.patch.object(signal, "pthread_sigmask"),
            mock.patch.object(os, "kill", calls.kill),
            self.assertRaises(SystemExit),
        ):
            tree.exit_with_status(-signal.SIGSEGV)
        self.assertEqual(
            calls.mock_calls,
            [
                mock.call.setrlimit(resource.RLIMIT_CORE, (0, 0)),
                mock.call.kill(os.getpid(), signal.SIGSEGV),
            ],
        )

    def test_core_reentry_refuses_non_headless_argv(self) -> None:
        script = """
import frostline_core as core
import frostline_exec
from unittest import mock

with mock.patch.object(core, 'kit_version', return_value={}), \
     mock.patch.object(core, 'emit'), \
     mock.patch.object(frostline_exec, 'test_main', return_value=0):
    try:
        core.main(headless_tree=('s-1', '/ctl', {'id': 's-1'}))
    except SystemExit as error:
        assert error.code == core.EXIT['usage'], error.code
    else:
        raise AssertionError('core accepted an invalid headless invocation')
"""
        with tempfile.TemporaryDirectory() as tmp:
            for command in ("version", "test"):
                with self.subTest(command=command):
                    proc = subprocess.run(
                        [sys.executable, "-B", "-c", script, command],
                        env=dict(
                            os.environ,
                            FROSTLINE_HOME=str(tree.TOOLS.parent),
                            FROSTLINE_STATE=tmp,
                            FROSTLINE_OUTPUT="json",
                            PYTHONPATH=str(tree.TOOLS),
                        ),
                        capture_output=True,
                        text=True,
                        timeout=20,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_the_handed_record_is_sealed_and_only_for_the_session_asked(self) -> None:
        script = (
            "import json, os, sys, frostline_tree as tree\n"
            "try:\n"
            "    got = tree.take_handoff(sys.argv[1])\n"
            "except ValueError as error:\n"
            "    got = 'refused: %s' % error\n"
            "print(json.dumps([got, os.readlink('/proc/self/fd/0')]))\n"
        )

        def take(stdin: int, session: str) -> list[Any]:
            proc = subprocess.run(
                [sys.executable, "-B", "-c", script, session],
                stdin=stdin,
                env=dict(os.environ, PYTHONPATH=str(tree.TOOLS)),
                capture_output=True,
                text=True,
                timeout=20,
                check=True,
            )
            return json.loads(proc.stdout)

        record = {"id": "s-1", "state": "ready"}
        with tree.handoff(record) as fd:
            with self.assertRaises(PermissionError):
                os.write(fd, b"x")
            self.assertEqual(take(fd, "s-1"), [record, "/dev/null"])
            self.assertIn("another session", take(fd, "s-2")[0])
        # a plain file, a pipe and nothing at all are not the host side's sealed record
        with tempfile.TemporaryFile() as plain:
            plain.write(json.dumps(record).encode())
            plain.seek(0)
            self.assertIn("no session record", take(plain.fileno(), "s-1")[0])
        read, write = os.pipe()
        os.close(write)
        try:
            self.assertIn("no session record", take(read, "s-1")[0])
        finally:
            os.close(read)
        with open(os.devnull, "rb") as null:
            self.assertIn("no session record", take(null.fileno(), "s-1")[0])

    def test_the_guarded_run_never_asks_the_session_store(self) -> None:
        """The tree hides the core's socket, so every question to the store fails there (`test --headless` could not run on
        any kit from #1746 until the record was handed over): the run goes on the handed record alone."""

        def store(*_: object) -> NoReturn:
            raise AssertionError("the guarded worker asked the session store")

        asked = []

        def control_dir(app_run: str) -> NoReturn:
            asked.append(app_run)
            raise ValueError("far enough")

        fl = SimpleNamespace(
            read_session=store,
            live_sessions=store,
            supervisor_alive=lambda _: True,
            launch_controller=lambda _: Path("/ctl"),
            control_dir=control_dir,
            Fail=ValueError,
            DEVICE="d1",
            R="/state",
        )
        record = {
            "id": "s-1",
            "state": "ready",
            "run": "/run",
            "app_run": "/app-run",
            "prefix": "/p",
        }
        a = frostline_exec.tool_spec(
            "/bin/true", [], session=record, tree=("s-1", "/ctl"), timeout=1.0
        )
        with self.assertRaisesRegex(frostline_exec.ExecError, "launch record"):
            frostline_exec.run(a, fl, {}, time.time())
        self.assertEqual(asked, ["/app-run"])
        for gone in ({"state": "failed"}, {"id": "s-2"}):
            a._session = dict(record, **gone)
            with self.assertRaises(frostline_exec.ExecError):
                frostline_exec.run(a, fl, {}, time.time())
        self.assertEqual(asked, ["/app-run"])

    def test_headless_dispatch_pins_host_selected_session_and_device(self) -> None:
        with (
            mock.patch.object(
                frostline_exec,
                "device_session",
                return_value={"id": "s-1", "run": "run"},
            ) as select,
            mock.patch.object(tree, "headless", return_value=(14, "")) as launch,
        ):
            fl = SimpleNamespace(
                R="/state", DEVICE="device-1", launch_controller=lambda _: Path("/ctl")
            )
            self.assertEqual(
                frostline_exec.test_dispatch(
                    ["--headless", "Logic.xctest", "--up"], fl
                ),
                14,
            )
        select.assert_called_once_with(fl, "settings")
        launch.assert_called_once_with(
            "/state",
            Path("/ctl"),
            {"id": "s-1", "run": "run"},
            ["test", "--headless", "Logic.xctest", "--up"],
            "device-1",
        )

    def test_in_tree_reentry_refuses_wrong_session_or_controller(self) -> None:
        fl = SimpleNamespace(launch_controller=lambda _: Path("/ctl"))
        session = {"id": "s-1", "run": "/device/run"}
        frostline_exec.check_test_tree(fl, session, ("s-1", "/ctl"))
        for supplied in (("s-2", "/ctl"), ("s-1", "/other")):
            with self.assertRaises(frostline_exec.ExecError):
                frostline_exec.check_test_tree(fl, session, supplied)

    def test_a_launch_tree_runs_the_two_headless_commands_and_no_other(self) -> None:
        doc = {"session": "s-1", "env": {}, "cwd": "/"}
        for argv in (["test", "--headless", "x"], ["device", "spawn", "--", "/t"]):
            self.assertEqual(tree.test_request(dict(doc, argv=argv))[1], argv)
        for argv in (["device", "list"], ["device"], ["spawn"], ["up", "Settings"]):
            with self.assertRaises(ValueError, msg=argv):
                tree.test_request(dict(doc, argv=argv))

    def test_a_headless_command_gets_its_account_from_the_tree(self) -> None:
        """nobody in a tree can be asked who an account is when the answer is behind a socket in /run"""
        doc = {"session": "s-1", "env": {}, "cwd": "/", "argv": ["test", "--headless"]}
        who = {"HOME": "/home/ana", "USER": "ana", "LOGNAME": "ana"}
        with (
            mock.patch.dict(os.environ, who, clear=True),
            mock.patch("pwd.getpwuid", side_effect=KeyError("uid not found")),
        ):
            self.assertEqual(tree.test_request(doc)[2], who)

    def test_a_spawn_env_leaves_the_loaders_and_the_devices_words_alone(self) -> None:
        reserved = frostline_exec.RESERVED_SPAWN_ENV
        for name in (
            "DYLD_ROOT_PATH",
            "DARLING_DIAG_FILE",
            "LD_PRELOAD",
            "SIMULATOR_UDID",
            "IPHONE_SIMULATOR_ROOT",
            "__mldr_ptracer",
        ):
            with self.assertRaises(frostline_exec.ExecError, msg=name):
                frostline_exec.apply_env({}, [f"{name}=x"], reserved)
        self.assertEqual(
            frostline_exec.apply_env({}, ["TOOL_MODE=a"], reserved), {"TOOL_MODE": "a"}
        )
        # a test plan's loader paths are its own
        self.assertIn(
            "DYLD_LIBRARY_PATH", frostline_exec.apply_env({}, ["DYLD_LIBRARY_PATH=/t"])
        )

    def test_a_launch_tree_makes_only_the_cores_copies_writable(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            own = Path(state).resolve() / "dn-0123abcd"
            prefix = own / "p"
            staged = own / "io/test-1/same-0"
            frostline_exec.only_staged([staged, own / "io/test-1/products"], prefix)
            for other in (
                Path(state).resolve(),
                Path("/var/tmp"),
                staged / "../../..",
                own / "io",
                prefix,
                Path(state).resolve() / "device-io/test-1/same-0",
                Path(state).resolve() / "dn-00000001/io/test-1/same-0",
            ):
                with self.assertRaises(frostline_exec.ExecError, msg=str(other)):
                    frostline_exec.only_staged([other.resolve()], prefix)
            # one call's folder: never another call's beside it
            with self.assertRaises(frostline_exec.ExecError):
                frostline_exec.only_staged([staged, own / "io/test-2/same-0"], prefix)

    def test_the_tools_flags_stay_the_tools(self) -> None:
        a = frostline_exec.spawn_args(
            [
                "--timeout=60",
                "--same-path=/copy=/work",
                "--",
                "/usr/bin/t",
                "--timeout",
                "9",
                "--same-path-rw",
                "--",
                "last",
            ]
        )
        self.assertEqual(
            (a.program, a.timeout, a.same_path, a.same_path_rw),
            ("/usr/bin/t", 60.0, ["/copy=/work"], False),
        )
        self.assertEqual(a.args, ["--timeout", "9", "--same-path-rw", "--", "last"])

    def test_headless_rejects_non_test_commands_unlisted_env_and_extra_fds(
        self,
    ) -> None:
        doc = {
            "session": "s-1",
            "argv": ["test", "--headless", "Logic.xctest"],
            "env": {},
            "cwd": "/",
        }
        with open(os.devnull, "rb") as null:
            for bad, count in (
                (dict(doc, argv=["exec", "program"]), 3),
                (dict(doc, env={"PYTHONPATH": "/tmp"}), 3),
                (dict(doc, env={"FROSTLINE_OUTPUT": "invalid"}), 3),
                (doc, 4),
                (doc, 2),
            ):
                first, second = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                with (
                    self.subTest(bad=bad, fds=count),
                    first,
                    second,
                    mock.patch.object(
                        tree.subprocess,
                        "Popen",
                        side_effect=AssertionError("invalid request reached spawn"),
                    ) as spawn,
                ):
                    first.settimeout(2)
                    tree.packet(first, bad, [null.fileno()] * count)
                    tree.handle_test(second, Path("/ctl"))
                    with tree.receive(first) as (result, _):
                        self.assertEqual(result[0], 125)
                    spawn.assert_not_called()

    def test_mount_requests_only_allow_this_prefix_and_generation_view(self) -> None:
        state = Path("/state")
        views = tree.ViewMounts(state, state / "dn-12345678/p", None)
        own = str(views.target)
        other = "/state/dn-87654321/p/runtime-resources"
        source = "/state/protected/views/" + "a" * 64 + "/runtime-resources"
        bind = ["mount", "--bind", "-o", "ro"]
        with mock.patch.object(
            views, "mount", return_value=SimpleNamespace(returncode=0, stderr=b"")
        ) as mount:
            for args in [
                bind + [source, other],
                bind + [str(Path(source).with_name("other-name")), own],
                bind + [source.replace("/protected/views/", "/outside/"), own],
                bind + [source.replace("a" * 64, "not-a-generation"), own],
                bind + [source, "/outside/runtime-resources"],
                ["umount", other],
                ["tmpfs", own],
                ["image-mount", own],
                ["mount", "--bind", "-o", "rw", source, own],
            ]:
                with self.subTest(args=args), self.assertRaises(ValueError):
                    views.request(args)
            mount.assert_not_called()
            self.assertEqual(views.request(bind + [source, own]), [0, ""])
            mount.assert_called_once_with(bind + [source, own])

    def test_stable_mount_is_bound_to_this_launch_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "control-socket").mkdir()
            content = dict(
                schema="lsd-content/1",
                runtime_tree="manifest:" + "a" * 64,
                runtime_base_layer_receipt="base",
                additions_receipt="additions",
                namespace=tmp,
                view_ls_bundles=True,
                ls_view_rules="rules",
            )
            expected = hashlib.sha256(json.dumps(content, sort_keys=True).encode())
            receipt = json.dumps({"manifest_sha256": "a" * 64}).encode()
            (state / "receipt.json").write_bytes(receipt)
            pin = hashlib.sha256(receipt).hexdigest()
            stable_key = tree.launch_stable_view_key(
                state, state, pin, "base", "additions", "rules"
            )
            stable = state / f"sr-{expected.hexdigest()[:8]}/p/runtime-resources"
            views = tree.ViewMounts(state, state / "dn-12345678/p", stable_key)
            fake = dict(content, runtime_tree="manifest:" + "b" * 64)
            fake_hash = hashlib.sha256(json.dumps(fake, sort_keys=True).encode())
            other_stable = state / f"sr-{fake_hash.hexdigest()[:8]}/p/runtime-resources"
            donor_key = {
                k: fake[k] for k in ("namespace", "runtime_tree", "additions_receipt")
            }
            generation = hashlib.sha256(json.dumps(donor_key, sort_keys=True).encode())
            source = (
                state / "protected/views" / generation.hexdigest() / "runtime-resources"
            )
            source.mkdir(parents=True)
            bind = ["mount", "--bind", "-o", "ro"]
            with mock.patch.object(
                views, "mount", return_value=SimpleNamespace(returncode=0, stderr=b"")
            ) as mount:
                with self.assertRaises(ValueError):
                    views.request(bind + [str(source), str(stable)])
                # Old generations without donor.json can still be mounted.
                views.request(bind + [str(source), str(views.target)])
                (source.parent / "donor.json").write_text(
                    json.dumps({"key": donor_key})
                )
                views.request(bind + [str(source), str(views.target)])
                with self.assertRaisesRegex(ValueError, "outside this launch"):
                    views.request(["umount", str(other_stable)])
                with self.assertRaisesRegex(ValueError, "outside this launch"):
                    views.request(bind + [str(source), str(other_stable)])
                with self.assertRaisesRegex(ValueError, "cannot be unmounted"):
                    views.request(["umount", str(stable)])
                with self.assertRaises(ValueError):
                    views.request(
                        bind
                        + [
                            str(source).replace(generation.hexdigest(), "f" * 64),
                            str(stable),
                        ]
                    )
                views.request(bind + [str(source), str(stable)])
                self.assertEqual(mount.call_count, 3)
            (state / "receipt.json").write_text(
                json.dumps({"manifest_sha256": "b" * 64})
            )
            with self.assertRaisesRegex(ValueError, "receipt differs"):
                tree.launch_stable_view_key(
                    state, state, pin, "base", "additions", "rules"
                )

    def test_a_runtime_not_composed_is_named_by_its_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)

            def key(receipt: dict[str, object]) -> str:
                raw = json.dumps(receipt).encode()
                (state / "receipt.json").write_bytes(raw)
                pin = hashlib.sha256(raw).hexdigest()
                return tree.launch_stable_view_key(
                    state, state, pin, "base", "additions", "rules"
                )

            self.assertEqual(
                key({"inventory_sha256": "a" * 64}), key({"manifest_sha256": "a" * 64})
            )
            self.assertNotEqual(
                key({"inventory_sha256": "a" * 64}), key({"inventory_sha256": "b" * 64})
            )
            with self.assertRaisesRegex(ValueError, "invalid manifest hash"):
                key({"complete": True})

    def test_host_mount_authority_comes_from_start_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            prefix = state / "dn-12345678/p"
            with mock.patch.object(tree, "host", return_value=0) as host:
                start = ["host", str(state), str(prefix), "a" * 64]
                self.assertEqual(tree.main([*start, "-", "/bin/true"]), 0)
                self.assertIsNone(host.call_args.args[2].store)
                self.assertEqual(tree.main([*start, "dev1/com.a", "/bin/true"]), 0)
            passed_state, _, views, command = host.call_args.args
            self.assertEqual(passed_state, state)
            self.assertEqual(views.target, prefix / "runtime-resources")
            self.assertEqual(views.stable, state / "sr-aaaaaaaa/p/runtime-resources")
            self.assertEqual((views.store, views.device), ("dev1/com.a", "dn-12345678"))
            self.assertEqual(command, ["/bin/true"])

    def test_refuses_to_enter_if_no_new_privileges_cannot_be_set(self) -> None:
        first, second = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with (
            first,
            second,
            open(os.devnull, "rb") as null,
            mock.patch.object(
                tree, "no_new_privs", side_effect=PermissionError("cannot confine")
            ),
            mock.patch.object(
                tree.subprocess,
                "Popen",
                side_effect=AssertionError(
                    "spawn reached with no-new-privileges unset"
                ),
            ) as spawn,
        ):
            doc = {
                "session": "s-1",
                "argv": ["test", "--headless", "Logic.xctest"],
                "env": {},
                "cwd": "/",
            }
            first.settimeout(2)
            tree.packet(first, doc, [null.fileno()] * 3)
            tree.handle_test(second, Path("/ctl"))
            with tree.receive(first) as (result, _):
                self.assertEqual(result, [125, "cannot confine"])
            spawn.assert_not_called()

    def test_mount_channel_rejects_deep_json_and_can_serve_again(self) -> None:
        first, second = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        state = Path("/state")
        views = tree.ViewMounts(state, state / "dn-12345678/p", None)
        with first, second, mock.patch.object(views, "mount") as mount:
            first.settimeout(2)
            for payload in (b"[" * 9 + b"]" * 9, b"[" * 100_000):
                first.sendall(payload)
                views.serve(second)
                with tree.receive(first) as (result, _):
                    self.assertEqual(result, [1, "launch JSON is too deeply nested"])
            mount.assert_not_called()
            mount.return_value = SimpleNamespace(returncode=0, stderr=b"")
            tree.packet(first, ["umount", str(views.target)])
            views.serve(second)
            with tree.receive(first) as (result, _):
                self.assertEqual(result, [0, ""])

    def test_tree_rejects_wrong_channel_operations(self) -> None:
        for initial, expected in (
            (True, "did not receive its view channel"),
            (False, "invalid tree operation"),
        ):
            first, second = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with (
                self.subTest(initial=initial),
                first,
                second,
                open(os.devnull, "rb") as null,
                subprocess.Popen(
                    [sys.executable, "-B", str(HELPER), "tree", "/bin/sleep", "2"],
                    stdin=second.fileno(),
                    stderr=subprocess.PIPE,
                    text=True,
                    env=dict(os.environ, FROSTLINE_NSGUARD="1"),
                ) as worker,
            ):
                if not initial:
                    tree.packet(first, "view", [null.fileno()])
                tree.packet(first, "invalid", [null.fileno()])
                _, stderr = worker.communicate(timeout=5)
                self.assertEqual(worker.returncode, 125, stderr)
                self.assertIn(expected, stderr)

    def test_headless_client_and_handler_fall_back_to_root(self) -> None:
        first, second = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        spawn = subprocess.Popen
        attempts = []

        def launch(
            _argv: list[str],
            *,
            cwd: str,
            stdin: int,
            stdout: int,
            stderr: int,
            env: dict[str, str],
            start_new_session: bool,
        ) -> subprocess.Popen[bytes]:
            attempts.append(cwd)
            if cwd == "/caller/private":
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), cwd)
            return spawn(
                [
                    "/bin/sh",
                    "-c",
                    'read value; printf "%s:%s:" "$PWD" "$FROSTLINE_OUTPUT"; printf "%s" "$value" >&2; exit 17',
                ],
                cwd=cwd,
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
                env=env,
                start_new_session=start_new_session,
            )

        with (
            first,
            second,
            tempfile.TemporaryFile() as stdout,
            tempfile.TemporaryFile() as stderr,
            mock.patch.object(tree, "no_new_privs"),
            mock.patch.object(tree, "endpoint") as endpoint,
            mock.patch.object(tree.subprocess, "Popen", side_effect=launch),
            mock.patch.object(tree.os, "getcwd", return_value="/caller/private"),
            mock.patch.object(tree.sys, "stdout", stdout),
            mock.patch.object(tree.sys, "stderr", stderr),
            mock.patch.dict(
                tree.os.environ, {"FROSTLINE_OUTPUT": "human", "PYTHONPATH": "/extra"}
            ),
        ):
            first.settimeout(2)
            endpoint.return_value.__enter__.return_value = first
            handler = threading.Thread(
                target=tree.handle_test, args=(second, Path("/ctl")), daemon=True
            )
            handler.start()
            try:
                result = tree.headless(
                    "/state",
                    Path("/ctl"),
                    {"id": "s-1"},
                    ["test", "--headless", "Logic.xctest"],
                    None,
                )
            finally:
                first.close()
                handler.join(timeout=2)
            self.assertFalse(handler.is_alive())
            self.assertEqual(result, (17, ""))
            self.assertEqual(attempts, ["/caller/private", "/"])
            stdout.seek(0)
            stderr.seek(0)
            self.assertEqual(stdout.read(), b"/:human:")
            # what the handler hands its worker as standard input is the record, not the caller's input
            self.assertEqual(stderr.read(), b'{"id": "s-1"}')

    def test_a_view_mount_is_asked_of_the_namespace_service_and_only_by_the_host(
        self,
    ) -> None:
        launch = (tree.TOOLS.parent / "runner/launch.py").read_text()
        install = (tree.TOOLS.parent / "kit/install.sh").read_text()
        self.assertNotIn("frostline_tree.py", install)
        self.assertNotIn("frostline_mount.py", launch)
        import frostline_launch

        with mock.patch.object(
            frostline_launch, "mount_request", return_value=(0, "")
        ) as ask:
            views = tree.ViewMounts(Path("/state"), Path("/state/dn-12345678/p"), None)
            views.mount(["umount", str(views.target)])
        ask.assert_called_once_with(["umount", str(views.target)])

    def test_the_supervisor_starts_only_the_launchers_tree_operation(self) -> None:
        helper = str(tree.TOOLS / "frostline-resident")
        launcher = str(tree.TOOLS / "frostline_launch.py")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        link = Path(folder.name) / "frostline_launch.py"
        for program, words in (
            (launcher, ["tree"]),
            (helper, ["launch", "tree", "--", "/worker.py"]),
        ):
            right = [program, *words]
            self.assertEqual(tree.only_the_tree_operation(right), right)
            link.unlink(missing_ok=True)
            link.symlink_to(program)  # what it leads to is started, never the link
            self.assertEqual(tree.only_the_tree_operation([str(link), *words]), right)
        link.unlink()
        link.symlink_to(tree.TOOLS / "frostline_tree.py")
        for argv in (
            [helper, "launch", "supervise", "--", "tree"],
            [helper, "tree"],
            [helper, "launch"],
            [helper],
            ["/tmp/frostline-resident", "launch", "tree"],
            ["/bin/sh", "tree"],
            [str(tree.TOOLS / "frostline_launch.py"), "enter"],
            ["/tmp/frostline_launch.py", "tree"],
            [str(link), "tree"],  # another program of the kit by the launcher's name
        ):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                tree.only_the_tree_operation(argv)

    def test_namespaces_and_read_only_view_survive_mount_channel_close(self) -> None:
        self.namespace_fixture("run")

    def test_supervisor_channel_loss_stops_tree_and_closes_mounts(self) -> None:
        self.namespace_fixture("kill")

    def test_supervisor_reports_worker_signal_death(self) -> None:
        self.namespace_fixture("signal")

    @unittest.skipIf(shutil.which("go") is None, "no Go here")
    def test_the_same_while_the_kits_helper_waits(self) -> None:
        for mode in ("run", "kill", "signal", "fallback", "scope"):
            if mode == "scope" and guard.landlock_abi(guard.libc()) < 6:
                continue
            with self.subTest(mode=mode):
                self.namespace_fixture(mode, helper=str(worker_binary()))

    def test_host_views_and_headless_work_inside_device_domains(self) -> None:
        try:
            abi = guard.landlock_abi(guard.libc())
        except guard.Refused as error:
            self.skipTest(str(error))
        for mode in ("fallback", "scope") if abi >= 6 else ("fallback",):
            with self.subTest(mode=mode):
                self.namespace_fixture(mode)

    def test_sibling_cannot_unmount_or_overmount_shared_stable_view(self) -> None:
        self.namespace_fixture("stable-swap")

    def namespace_fixture(self, mode: str, helper: str = "") -> None:
        command = [
            "unshare",
            "--user",
            "--map-root-user",
            "--mount",
            "--propagation",
            "private",
            # Both sides have the same capabilities, without CAP_SYS_PTRACE.
            "setpriv",
            "--bounding-set=-sys_ptrace",
        ]
        probe = subprocess.run(
            [*command, "true"], capture_output=True, text=True, timeout=5
        )
        if probe.returncode:
            self.skipTest(
                "unprivileged mount namespace unavailable: " + probe.stderr.strip()
            )
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [*command, sys.executable, "-B", str(SCRIPT), "fixture", mode, tmp],
                env=dict(os.environ, PYTHONPATH=str(tree.TOOLS), FIXTURE_HELPER=helper),
                capture_output=True,
                text=True,
                timeout=30,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)


def namespace() -> int:
    return os.stat("/proc/self/ns/mnt").st_ino


def wait_file(path: Path, *, empty: bool = False) -> str:
    for _ in range(500):
        if path.is_file():
            text = path.read_text()
            if text or empty:
                return text
        time.sleep(0.02)
    raise AssertionError(f"{path} did not appear")


class WhatASpawnMayDo(unittest.TestCase):
    """frostline_exec.run with a stand-in device: each restriction of `device spawn` is applied by the run itself"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "state"
        self.prefix = self.state / "dn-0123abcd/p"
        self.staged = self.state / "dn-0123abcd/io/test-1/same-0"
        self.runtime = self.root / "runtime"
        for folder in (
            self.staged,
            self.runtime / "usr/bin",
            self.prefix,
            self.root / "else",
        ):
            folder.mkdir(parents=True)
        for program in (
            self.runtime / "usr/bin/tool",
            self.root / "else/tool",
            self.staged / "tool",
        ):
            program.write_bytes(bytes.fromhex("cffaedfe0c000001"))
        self.scope = self.root / "scope"
        guard_record = self.scope
        grants = self.root / "grants"
        landlock = SimpleNamespace(
            restrict=lambda outputs, scope: (
                guard_record.write_text(str(scope)),
                grants.write_text(json.dumps(outputs)),
            )
        )
        for name, value in (
            ("ready_session", lambda session, fl: session),
            ("check_test_tree", lambda *a: None),
            (
                "launch_record",
                lambda s, fl: (
                    {"DYLD_ROOT_PATH": frostline_exec.SYSTEM_ROOT + str(self.runtime)},
                    "/bin/true",
                    False,
                ),
            ),
            ("donor_pid", lambda s, mldr, env, device_host: None),
            ("load_guard", lambda fl: landlock),
            ("slot", lambda state, timeout: (os.open(os.devnull, os.O_RDONLY), 0, 0.0)),
            ("slot_record", lambda *a, **k: None),
            ("activity", lambda fl: None),
            ("tracer_still_current", lambda *a: None),
            ("runtime_base_roots", lambda fl: []),
        ):
            patch = mock.patch.object(frostline_exec, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def run_tool(
        self,
        program: str,
        *,
        verb: str = "device spawn",
        env: tuple[str, ...] = (),
        same_path: tuple[str, ...] = (),
        same_path_rw: bool = False,
    ) -> int:
        fl = SimpleNamespace(R=self.state, STATE=self.state, DEVICE=None)
        a = frostline_exec.tool_spec(
            program,
            [],
            session={"id": "s", "prefix": str(self.prefix)},
            tree=("s", "/ctl"),
            timeout=30,
            verb=verb,
            env=env,
            same_path=same_path,
            same_path_rw=same_path_rw,
        )
        # the run is the tool's subreaper and takes the signals: this process gets its own handlers back
        kept = {s: signal.getsignal(s) for s in tree.SIGNALS}
        try:
            return frostline_exec.run(a, fl, {}, time.time())
        finally:
            for number, handler in kept.items():
                signal.signal(number, handler)

    def test_a_spawned_tools_domain_scopes_signals_and_a_tests_does_not(self) -> None:
        for verb, scope in (("device spawn", "3"), ("test", "1")):
            self.assertEqual(self.run_tool("/usr/bin/tool", verb=verb), 0)
            self.assertEqual(self.scope.read_text(), scope, verb)

    def test_the_tool_may_write_the_prefix_never_the_folder_holding_it(self) -> None:
        self.assertEqual(self.run_tool("/usr/bin/tool", verb="test"), 0)
        grants = json.loads((self.root / "grants").read_text())
        self.assertIn(str(self.prefix), grants)
        self.assertNotIn(str(self.prefix.parent), grants)
        self.assertTrue(
            all(
                Path(g) == self.prefix or not self.prefix.is_relative_to(g)
                for g in grants
            ),
            grants,
        )

    def test_a_program_is_the_runtimes_or_below_a_shown_folder(self) -> None:
        shown = f"{self.staged}=/work"
        self.assertEqual(self.run_tool("/work/tool", same_path=(shown,)), 0)
        with self.assertRaisesRegex(
            frostline_exec.ExecError, "PROGRAM is a runtime path"
        ):
            self.run_tool(str(self.root / "else/tool"))

    def test_the_loader_words_are_the_spawns_to_leave_alone(self) -> None:
        with self.assertRaisesRegex(frostline_exec.ExecError, "reserved"):
            self.run_tool("/usr/bin/tool", env=("DYLD_INSERT_LIBRARIES=/x",))
        self.assertEqual(
            self.run_tool(
                "/usr/bin/tool", verb="test", env=("DYLD_INSERT_LIBRARIES=/x",)
            ),
            0,
        )

    def test_only_a_staged_copy_is_made_writable(self) -> None:
        self.assertEqual(
            self.run_tool(
                "/usr/bin/tool", same_path=(f"{self.staged}=/work",), same_path_rw=True
            ),
            0,
        )
        other = f"{self.root / 'else'}=/other"
        self.assertEqual(self.run_tool("/usr/bin/tool", same_path=(other,)), 0)
        with self.assertRaisesRegex(
            frostline_exec.ExecError, "only the folders the core staged"
        ):
            self.run_tool("/usr/bin/tool", same_path=(other,), same_path_rw=True)
        # a copy is the call's own only beside this device's prefix
        for elsewhere in ("dn-00000001/io/test-1/same-0", "device-io/test-1/same-0"):
            folder = self.state / elsewhere
            folder.mkdir(parents=True)
            with self.assertRaisesRegex(
                frostline_exec.ExecError, "only the folders the core staged"
            ):
                self.run_tool(
                    "/usr/bin/tool", same_path=(f"{folder}=/work",), same_path_rw=True
                )

    def test_a_link_a_killed_run_left_is_replaced_and_a_held_one_is_not(self) -> None:
        old, new = self.staged, self.root / "else"
        left = frostline_exec.SamePaths(self.prefix, [f"{old}=/work"])
        left.__enter__()
        with self.assertRaisesRegex(frostline_exec.ExecError, "already has"):
            frostline_exec.SamePaths(self.prefix, [f"{new}=/work"]).__enter__()
        for (
            lock,
            _,
            _,
        ) in left.held:  # the run is killed: its locks go with it, its link stays
            os.close(lock)
        with frostline_exec.SamePaths(self.prefix, [f"{new}=/work"]):
            self.assertEqual(
                os.readlink(self.prefix / "work"), frostline_exec.SYSTEM_ROOT + str(new)
            )
        self.assertFalse(os.path.lexists(self.prefix / "work"))


class WhenTheCallerIsGone(unittest.TestCase):
    def test_the_tool_is_ended_first_and_the_worker_leaves_its_blocks_itself(
        self,
    ) -> None:
        tool = (
            "import os,signal,sys,time\n"
            "os.setsid()\n"
            "[signal.signal(s, signal.SIG_IGN) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]\n"
            "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
            "time.sleep(60)\n"
        )
        worker = (
            "import ctypes,subprocess,sys\n"
            "ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)\n"
            "try:\n"
            "    subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]]).wait()\n"
            "finally:\n"
            "    open(sys.argv[3], 'w').write('left')\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            pid_file, left = Path(tmp, "pid"), Path(tmp, "left")
            child = subprocess.Popen(
                [sys.executable, "-c", worker, tool, str(pid_file), str(left)],
                start_new_session=True,
            )
            deadline = time.monotonic() + 20
            while (
                not (pid_file.exists() and pid_file.read_text())
                and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            pid = int(pid_file.read_text())
            tree.stop_worker(child)
            self.assertEqual((child.returncode, left.read_text()), (0, "left"))
            self.assertFalse(Path(f"/proc/{pid}").exists())

    def test_the_listener_forwards_the_cores_request_and_answers_a_refused_one(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener,
        ):
            listener.bind(os.path.join(tmp, "s"))
            listener.listen(4)
            ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with ours, theirs:
                theirs.setblocking(False)
                for why in ("the caller is not this account's core", None):
                    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as caller:
                        caller.connect(os.path.join(tmp, "s"))
                        tree.packet(caller, {"session": "s-1"}, [0, 1, 2])
                        before = len(os.listdir("/proc/self/fd"))
                        with (
                            mock.patch.object(tree, "refusal", return_value=why),
                            mock.patch.object(sys, "stderr", open(os.devnull, "w")),
                        ):
                            tree.forward_request(listener, ours)
                        if why:
                            # the dropped request's descriptors are closed, not kept by the listener
                            self.assertEqual(len(os.listdir("/proc/self/fd")), before)
                            # the refused caller hears why, and nothing reaches the tree
                            with tree.receive(caller) as (said, _):
                                self.assertEqual(
                                    said, [125, "headless refused: " + why]
                                )
                            with self.assertRaises(BlockingIOError):
                                theirs.recv(64)
                    if not why:
                        with tree.receive(theirs, 1) as (operation, _):
                            self.assertEqual(operation, "test")


def own_cgroup_id() -> int:
    line = next(
        line
        for line in Path("/proc/self/cgroup").read_text().splitlines()
        if line.startswith("0::/")
    )
    return os.stat(tree.CGROUP_ROOT / line[4:]).st_ino


class ListenerPeer(unittest.TestCase):
    """DESIGN v2: the headless listener admits the account's core alone, judged by the kernel's PIDFD_GET_INFO answer
    about the pidfd SO_PEERPIDFD pins, never by the peer's /proc entry (hidepid=invisible hides the core's)."""

    def setUp(self) -> None:
        try:
            self.cgroup = own_cgroup_id()
            pidfd = os.pidfd_open(os.getpid())
            try:
                tree.pidfd_info(pidfd)
            finally:
                os.close(pidfd)
        except (OSError, StopIteration) as error:
            self.skipTest(f"needs cgroup v2 and PIDFD_GET_INFO (Linux 6.13+): {error}")
        self.tmp = Path(tempfile.mkdtemp(prefix="lp", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(self.listener.close)
        self.listener.bind(str(self.tmp / "s"))
        self.listener.listen(4)

    def peer(
        self, *, stay: bool = True
    ) -> tuple[socket.socket, subprocess.Popen[bytes]]:
        """a child process of the test connects; it lives until its stdin closes (or exits at once)"""
        code = (
            "import socket, sys\n"
            "s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET); s.connect(sys.argv[1])\n"
            "sys.stdin.read() if sys.argv[2] == 'stay' else None\n"
        )
        child = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-c",
                code,
                str(self.tmp / "s"),
                "stay" if stay else "go",
            ],
            stdin=subprocess.PIPE,
        )
        stdin = child.stdin
        assert stdin is not None
        self.addCleanup(lambda: (stdin.close(), child.wait(5)))
        conn = self.listener.accept()[0]
        self.addCleanup(conn.close)
        if not stay:
            child.wait(5)
        return conn, child

    def judged(self, conn: socket.socket, core: int | None = None) -> str | None:
        # no /proc entry but the listener's own is ever read: every other one fails, as hidepid=invisible makes it
        real = Path.read_text

        def hidden(path: Path, *args: str | None, **kwargs: str | None) -> str:
            if str(path) != "/proc/self/cgroup":
                raise FileNotFoundError(errno.ENOENT, "hidden", str(path))
            return real(path, *args, **kwargs)

        with (
            mock.patch.object(
                tree,
                "core_cgroups",
                return_value=frozenset({self.cgroup if core is None else core}),
            ),
            mock.patch.object(
                tree.Path, "read_text", autospec=True, side_effect=hidden
            ),
        ):
            return tree.refusal(conn)

    def test_the_accounts_core_is_admitted_with_its_proc_entry_hidden(self) -> None:
        conn, _ = self.peer()
        self.assertIsNone(self.judged(conn))

    def test_a_caller_in_another_cgroup_is_refused(self) -> None:
        conn, _ = self.peer()
        self.assertEqual(
            self.judged(conn, self.cgroup + 1), "the caller is not this account's core"
        )

    def test_a_caller_of_another_uid_is_refused(self) -> None:
        for field in range(4):  # ruid, euid, suid, fsuid: each alone
            with self.subTest(field=field):
                conn, _ = self.peer()
                pidfd = os.pidfd_open(os.getpid())
                try:
                    mask, _, ids = tree.pidfd_info(pidfd)
                finally:
                    os.close(pidfd)
                odd = tuple(i + 1 if n == field else i for n, i in enumerate(ids))
                with mock.patch.object(
                    tree, "pidfd_info", return_value=(mask, self.cgroup, odd)
                ):
                    self.assertEqual(
                        self.judged(conn), "the caller is not this account"
                    )

    def test_an_answer_without_creds_or_cgroup_is_refused(self) -> None:
        uid = os.getuid()
        for mask, why in (
            (tree.PIDFD_INFO_CGROUPID, "the caller is not this account"),
            (tree.PIDFD_INFO_CREDS, "the caller is not this account's core"),
        ):
            with self.subTest(mask=mask):
                conn, _ = self.peer()
                with mock.patch.object(
                    tree, "pidfd_info", return_value=(mask, self.cgroup, (uid,) * 4)
                ):
                    self.assertEqual(self.judged(conn), why)

    def test_a_kernel_without_pidfd_get_info_refuses_and_says_so(self) -> None:
        for code in (errno.ENOTTY, errno.EINVAL, errno.EOPNOTSUPP):
            with self.subTest(code=code):
                conn, _ = self.peer()
                with mock.patch.object(
                    tree.fcntl, "ioctl", side_effect=OSError(code, os.strerror(code))
                ):
                    self.assertEqual(self.judged(conn), tree.NO_PIDFD_INFO)

    def test_a_failed_read_refuses(self) -> None:
        conn, _ = self.peer()
        with mock.patch.object(
            tree.fcntl, "ioctl", side_effect=OSError(errno.ESRCH, "gone")
        ):
            self.assertEqual(self.judged(conn), "the caller cannot be read (gone)")

    def test_an_unpinnable_caller_is_refused(self) -> None:
        conn = mock.Mock()
        conn.getsockopt.side_effect = OSError(
            errno.ENOPROTOOPT, "Protocol not available"
        )
        self.assertEqual(
            self.judged(conn), "the caller cannot be pinned (Protocol not available)"
        )

    def test_a_caller_that_has_exited_is_refused(self) -> None:
        conn, _ = self.peer(stay=False)
        self.assertIsNotNone(self.judged(conn))
        # even when the kernel still answers for it (a zombie, or PIDFD_INFO_EXIT): the pidfd polls readable
        uid = os.getuid()
        conn, _ = self.peer(stay=False)
        answer = (
            tree.PIDFD_INFO_CREDS | tree.PIDFD_INFO_CGROUPID,
            self.cgroup,
            (uid,) * 4,
        )
        with mock.patch.object(tree, "pidfd_info", return_value=answer):
            self.assertEqual(self.judged(conn), "the caller has exited")

    def test_a_core_that_cannot_be_found_refuses(self) -> None:
        conn, _ = self.peer()
        with (
            mock.patch.object(
                tree,
                "core_cgroups",
                side_effect=ValueError("the listener is not in a launch unit"),
            ),
            mock.patch.object(tree.Path, "read_text", return_value="0::/x\n"),
        ):
            self.assertEqual(
                tree.refusal(conn),
                "the account's core cannot be found (the listener is not in a launch unit)",
            )

    def test_the_uids_are_read_from_their_own_fields(self) -> None:
        # every field of the answer distinct, so a read of the gids (or any other field) for a uid shows
        def ioctl(fd: int, request: int, buf: bytearray, mutate: bool) -> int:
            self.assertEqual(
                (request, len(buf), mutate), (tree.PIDFD_GET_INFO, 64, True)
            )
            buf[:] = tree.PIDFD_INFO.pack(6, 77, *range(100, 112))
            return 0

        with mock.patch.object(tree.fcntl, "ioctl", side_effect=ioctl):
            self.assertEqual(tree.pidfd_info(0), (6, 77, (103, 105, 107, 109)))

    def test_a_refused_caller_that_sends_nothing_never_blocks_the_listener(
        self,
    ) -> None:
        conn_caller = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(conn_caller.close)
        conn_caller.connect(str(self.tmp / "s"))
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)

        def stuck(_sig: int, _frame: FrameType | None) -> NoReturn:
            raise AssertionError("the listener blocked on a refused caller")

        previous = signal.signal(signal.SIGALRM, stuck)
        signal.setitimer(signal.ITIMER_REAL, 3)
        try:
            with (
                mock.patch.object(tree, "refusal", return_value="no"),
                mock.patch.object(sys, "stderr", io.StringIO()),
            ):
                tree.forward_request(self.listener, ours)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
        with tree.receive(conn_caller) as (said, _):
            self.assertEqual(said, [125, "headless refused: no"])

    def test_a_closed_stderr_does_not_end_the_listener(self) -> None:
        conn_caller = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(conn_caller.close)
        conn_caller.connect(str(self.tmp / "s"))
        tree.packet(conn_caller, {"session": "s-1"})
        broken = mock.Mock()
        broken.write.side_effect = BrokenPipeError(errno.EPIPE, "Broken pipe")
        with (
            mock.patch.object(tree, "refusal", return_value="no"),
            mock.patch.object(sys, "stderr", broken),
        ):
            tree.forward_request(self.listener, mock.Mock())
        with tree.receive(conn_caller) as (said, _):
            self.assertEqual(said, [125, "headless refused: no"])

    def test_the_pidfd_is_closed_whatever_the_verdict(self) -> None:
        conn, _ = self.peer()
        before = set(os.listdir("/proc/self/fd"))
        self.judged(conn)
        self.judged(conn, self.cgroup + 1)
        self.assertEqual(set(os.listdir("/proc/self/fd")), before)


class CoreCgroup(unittest.TestCase):
    """the core's cgroup is found from /proc/self/cgroup alone, in two places: beside the launch unit, and beside the slice of the
    launch units"""

    APP = "user.slice/user-1000.slice/user@1000.service/app.slice"
    UNIT = "ios-linux-app-h85-I-x.service"

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="cg", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.root, True)
        patch = mock.patch.object(tree, "CGROUP_ROOT", self.root)
        patch.start()
        self.addCleanup(patch.stop)

    def make(self, rest: str) -> int:
        folder = self.root / self.APP / rest
        folder.mkdir(parents=True)
        return folder.stat().st_ino

    def cores(self, rest: str) -> frozenset[int]:
        return tree.core_cgroups(f"0::/{self.APP}/{rest}\n")

    def test_the_slice_is_the_launchers(self) -> None:
        launch = (Path(tree.__file__).parents[1] / "runner/launch.py").read_text()
        self.assertIn(f"DEVICE_SLICE = '{tree.DEVICE_SLICE}'", launch)

    def test_an_installs_core_is_beside_the_slice_of_the_units(self) -> None:
        self.make(f"{tree.DEVICE_SLICE}/{self.UNIT}")
        core = self.make("frostline-core.service")
        self.assertEqual(self.cores(f"{tree.DEVICE_SLICE}/{self.UNIT}"), {core})

    def test_a_dev_boxs_core_is_beside_the_unit(self) -> None:
        core = self.make(f"{tree.DEVICE_SLICE}/frostline-core.service")
        self.assertEqual(self.cores(f"{tree.DEVICE_SLICE}/{self.UNIT}"), {core})

    def test_a_core_that_moved_is_in_both(self) -> None:
        both = {
            self.make("frostline-core.service"),
            self.make(f"{tree.DEVICE_SLICE}/frostline-core.service"),
        }
        self.assertEqual(self.cores(f"{tree.DEVICE_SLICE}/{self.UNIT}"), both)

    def test_an_older_kits_unit_has_the_core_beside_it(self) -> None:
        core = self.make("frostline-core.service")
        self.assertEqual(self.cores(self.UNIT), {core})

    def test_a_lookalike_inside_a_unit_is_not_the_core(self) -> None:
        unit = f"{tree.DEVICE_SLICE}/{self.UNIT}"
        self.make(f"{unit}/frostline-core.service")
        child = f"{unit}/ios-linux-app-y.service"
        self.make(child)
        with self.assertRaises(ValueError):
            self.cores(child)
        core = self.make("frostline-core.service")
        self.assertEqual(self.cores(child), {core})

    def test_a_slice_of_another_name_is_not_looked_above(self) -> None:
        self.make("frostline-core.service")
        for name in (
            "app-other.slice",
            "app-frostline.slice.d",
            f"{tree.DEVICE_SLICE}/deeper.slice",
        ):
            with self.subTest(name), self.assertRaises(ValueError):
                self.cores(f"{name}/{self.UNIT}")

    def test_the_search_goes_no_further_up(self) -> None:
        (self.root / self.APP).parent.joinpath("frostline-core.service").mkdir(
            parents=True
        )
        with self.assertRaises(ValueError):
            self.cores(f"{tree.DEVICE_SLICE}/{self.UNIT}")

    def test_no_launch_unit_no_v2_line_or_no_core_dir_refuses(self) -> None:
        unit = f"{tree.DEVICE_SLICE}/{self.UNIT}"
        with self.assertRaises(ValueError):
            self.cores(unit)
        self.make("other.service")
        (self.root / self.APP / "frostline-core.service").write_text("")
        with self.assertRaises(ValueError):
            self.cores(unit)
        with self.assertRaises(ValueError):
            self.cores("frostline-core.service")
        with self.assertRaises(ValueError):
            tree.core_cgroups("1:name=systemd:/x\n")


class KernelMounts(tree.ViewMounts):
    """Use the kernel bind in the fixture-private host namespace without requiring sudo."""

    def mount(self, argv: list[str]) -> subprocess.CompletedProcess[bytes]:
        assert namespace() == int((self.state / "host-inode").read_text())
        open_walk = frostline_mount.open_walk
        # The fixture's service user maps to root only within its private user ns.
        with (
            mock.patch.dict(os.environ, {"SUDO_UID": "1000"}),
            mock.patch.object(frostline_mount, "host_namespace"),
            mock.patch.object(frostline_mount, "state_root", return_value=self.state),
            mock.patch.object(
                frostline_mount,
                "open_walk",
                side_effect=lambda state, path, _uid: open_walk(state, path, 0),
            ),
        ):
            return subprocess.CompletedProcess(
                argv, frostline_mount.main(argv), stderr=b""
            )


def stable_swap_fixture(state: Path) -> None:
    (state / "control-socket").mkdir()
    first = KernelMounts(state, state / "dn-12345678/p", FIXTURE_STABLE_KEY)
    sibling = KernelMounts(state, state / "dn-12345679/p", FIXTURE_STABLE_KEY)
    stable = state / "sr-bbbbbbbb/p/runtime-resources"
    stable.mkdir(parents=True)
    sources = []
    bind = ["mount", "--bind", "-o", "ro"]
    for views, generation in ((first, "a" * 64), (sibling, "c" * 64)):
        source = state / "protected/views" / generation / "runtime-resources"
        source.mkdir(parents=True)
        views.target.mkdir(parents=True)
        assert views.request(bind + [str(source), str(views.target)]) == [0, ""]
        sources.append(source)
    check = unittest.TestCase()
    is_mount_root = frostline_mount.fd_is_mount_root

    def locked_mount_check(fd: int) -> bool:
        lock = os.open(state / "control-socket", os.O_RDONLY | os.O_DIRECTORY)
        try:
            with check.assertRaises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(lock)
        return is_mount_root(fd)

    # Keep the mounted view empty to ensure the mount-root check is essential.
    with mock.patch.object(
        frostline_mount, "fd_is_mount_root", side_effect=locked_mount_check
    ):
        assert first.request(bind + [str(sources[0]), str(stable)]) == [0, ""]
    mounted = stable.stat()
    with check.assertRaisesRegex(ValueError, "cannot be unmounted"):
        sibling.request(["umount", str(stable)])
    with (
        contextlib.redirect_stderr(mock.Mock()) as stderr,
        check.assertRaises(SystemExit) as refused,
    ):
        sibling.request(bind + [str(sources[1]), str(stable)])
    check.assertEqual(refused.exception.code, 2)
    stderr.write.assert_any_call(
        "frostline_mount: refused: the shared stable view already has a mount"
    )
    assert os.path.samestat(mounted, stable.stat())
    assert os.path.samefile(stable, sources[0])
    # The same view asked again (a launch whose own mount check could not see the mount) is a success, not a refusal.
    assert first.request(bind + [str(sources[0]), str(stable)]) == [0, ""]
    assert os.path.samestat(mounted, stable.stat())
    assert os.path.samefile(stable, sources[0])


def run_fixture(state: Path, mode: str) -> None:
    subprocess.run(["mount", "--bind", str(state), str(state)], check=True)
    subprocess.run(["mount", "--make-shared", str(state)], check=True)
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/run/user"], check=True)
    os.mkdir("/run/user/0")
    subprocess.run(
        ["mount", "-t", "tmpfs", "-o", "ro,mode=0555", "tmpfs", "/run/user/0"],
        check=True,
    )
    (state / "host-inode").write_text(str(namespace()))
    if mode == "stable-swap":
        stable_swap_fixture(state)
        return
    tools = state / "kit"
    tools.mkdir()
    for module in (
        "frostline_tree.py",
        "frostline_nsguard.py",
        "frostline_resident.py",
    ):
        shutil.copyfile(tree.TOOLS / module, tools / module)
    helper = os.environ["FIXTURE_HELPER"]
    if helper:
        for name in (helper, helper + ".sha256"):
            shutil.copy2(name, tools)
    (tools / "frostline_core.py").write_text("""
import os
import subprocess
import sys

def main(*, headless_tree):
    assert headless_tree[0] == 'fixture-session'
    assert headless_tree[2] == {'id': 'fixture-session', 'prefix': '/fixture'}
    assert os.readlink('/proc/self/fd/0') == '/dev/null'
    assert sys.argv[1:] == ['test', '--headless', 'Logic.xctest']
    cmd = ('import os; from pathlib import Path; '
           'assert "NoNewPrivs:\\t1" in Path("/proc/self/status").read_text().splitlines(); '
           'ppid = lambda pid: int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1]); '
           'print(os.stat("/proc/self/ns/mnt").st_ino, ppid(ppid(os.getppid())))')
    subprocess.run([sys.executable, '-c', cmd], check=True)
    raise SystemExit(17)
""")
    prefix = state / "dn-12345678/p"
    target = prefix / "runtime-resources"
    target.mkdir(parents=True)
    stable = state / "sr-bbbbbbbb/p/runtime-resources"
    stable.mkdir(parents=True)
    source = state / "protected/views" / ("a" * 64) / "runtime-resources"
    source.mkdir(parents=True)
    (source / "proof").write_text("same view")
    wrapper = [sys.executable, "-B", str(SCRIPT), "host", str(state)]
    with subprocess.Popen(
        wrapper,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=dict(os.environ, FIXTURE_MODE=mode),
    ) as host:
        try:
            tree_inode, tree_pid = map(int, wait_file(state / "worker").split())
        except AssertionError as error:
            host.terminate()
            stdout, stderr = host.communicate(timeout=8)
            raise AssertionError((stdout, stderr)) from error
        assert tree_inode != namespace()
        if helper:
            assert wait_until(lambda: comm(tree_pid) == COMM)
        if mode == "kill":
            host.kill()
            host.wait()
            assert wait_file(state / "closed") == "closed"
            return
        try:
            if helper:
                host_pid = int((state / "host-pid").read_text())
                assert wait_until(lambda: comm(host_pid) == COMM)
            with (
                tempfile.TemporaryFile() as output,
                tree.handoff({"id": "fixture-session", "prefix": "/fixture"}) as handed,
            ):
                with tree.endpoint(state, state) as conn:
                    conn.settimeout(5)
                    tree.packet(
                        conn,
                        {
                            "session": "fixture-session",
                            "argv": ["test", "--headless", "Logic.xctest"],
                            "env": {},
                            "cwd": str(state),
                        },
                        [handed, output.fileno(), output.fileno()],
                    )
                    with tree.receive(conn) as (result, _):
                        output.seek(0)
                        evidence = output.read()
                        assert result == [17, ""], (result, evidence)
                inode, spawner = map(int, evidence.split())
            assert inode == tree_inode and spawner == tree_pid
            assert (target / "proof").read_text() == "same view"
            assert target.stat().st_ino == source.stat().st_ino
            assert (stable / "proof").read_text() == "same view"
            assert stable.stat().st_ino == source.stat().st_ino
        finally:
            (state / "stop").touch()
            stdout, stderr = host.communicate(timeout=8)
            expected = -signal.SIGKILL if mode == "signal" else 0
            assert host.returncode == expected, (host.returncode, stdout, stderr)
            assert not list((state / "control-socket").iterdir())


def fixture_host(state: Path) -> int:
    (state / "host-pid").write_text(str(os.getpid()))
    views = KernelMounts(state, state / "dn-12345678/p", FIXTURE_STABLE_KEY)
    env = dict(os.environ, FROSTLINE_NSGUARD="1")
    argv = [
        "unshare",
        "--mount",
        "--propagation",
        "slave",
        sys.executable,
        "-B",
        str(SCRIPT),
        "child",
        str(state),
    ]
    # as the namespace service starts it: nothing in the tree reaches the supervisor's /proc entries
    tree.set_process_flag(
        tree.PR_SET_DUMPABLE, 0, "cannot disable supervisor dumpability"
    )
    # the fixture stands unshare in for the launcher's `tree` operation
    # and for the core: the fixture's own process sends the headless requests (ListenerPeer judges real callers)
    with (
        mock.patch.dict(os.environ, env),
        mock.patch.object(tree, "only_the_tree_operation", list),
        mock.patch.object(tree, "refusal", return_value=None),
        mock.patch.object(
            frostline_resident, "binary", return_value=state / "kit/frostline-resident"
        ),
        mock.patch.object(tree, "__file__", str(SCRIPT)),  # its `admit` is below
    ):
        return tree.host(state, state, views, argv)


def fixture_child(state: Path) -> NoReturn:
    subprocess.run(
        [
            "mount",
            "-t",
            "tmpfs",
            "-o",
            "ro,mode=0555",
            "tmpfs",
            str(state / "control-socket"),
        ],
        check=True,
    )
    mode = os.environ["FIXTURE_MODE"]
    if mode in ("fallback", "scope"):
        lc = guard.libc()
        abi = guard.landlock_abi(lc)
        guard.isolate(lc, min(5, abi) if mode == "fallback" else abi)
    os.chdir(state)
    helper = state / "kit/frostline_tree.py"
    os.execv(
        sys.executable,
        [
            sys.executable,
            "-B",
            str(helper),
            "tree",
            sys.executable,
            "-B",
            str(SCRIPT),
            "worker",
            str(state),
        ],
    )


def fixture_worker(state: Path) -> int:
    import importlib.util

    mount_client = [sys.executable, "-B", str(HELPER), "view", "mount"]
    os.environ["FROSTLINE_VIEW_MOUNT"] = json.dumps(mount_client)
    spec = importlib.util.spec_from_file_location("fixture_view_cache", VIEW_CACHE)
    assert spec is not None and spec.loader is not None
    view = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(view)
    assert not list((state / "control-socket").iterdir())
    host_pid = int((state / "host-pid").read_text())
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import errno, os, sys\n"
            "try:\n"
            "    os.close(os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY))\n"
            "except PermissionError as error:\n"
            "    assert error.errno == errno.EACCES\n"
            "else:\n"
            "    raise AssertionError('supervisor root was accessible')\n",
            f"/proc/{host_pid}/root",
        ],
        check=True,
        timeout=5,
    )
    source = state / "protected/views" / ("a" * 64) / "runtime-resources"
    target = state / "dn-12345678/p/runtime-resources"
    with open("/proc/1/status", "rb"):
        with unittest.TestCase().assertRaises(PermissionError):
            os.close(os.open("/proc/1/ns/mnt", os.O_RDONLY))
    mount = view._mount(source, target, 0)
    assert (
        "ro" in mount["options"].split(",")
        and (target / "proof").read_text() == "same view"
    )
    stable = state / "sr-bbbbbbbb/p/runtime-resources"
    stable_mount = view._mount(source, stable, 0)
    assert "ro" in stable_mount["options"].split(",")
    assert (stable / "proof").read_text() == "same view"

    def stop(_sig: int, _frame: FrameType | None) -> NoReturn:
        helper = subprocess.run(
            mount_client + ["--bind", "-o", "ro", str(source), str(target)],
            capture_output=True,
            timeout=5,
        )
        assert helper.returncode != 0
        (state / "closed").write_text("closed")
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    mode = os.environ["FIXTURE_MODE"]
    if mode != "kill":
        # The runner retires the view channel once it has set up its mounts.
        with open(os.devnull, "rb") as null:
            os.dup2(null.fileno(), 0)
    (state / "worker").write_text(f"{namespace()} {os.getppid()}")
    wait_file(state / "stop", empty=True)
    if mode == "signal":
        os.kill(os.getpid(), signal.SIGKILL)
    return 0


if __name__ == "__main__":
    mode, *args = sys.argv[1:]
    if mode == "fixture":
        run_fixture(Path(args[1]), args[0])
    elif mode == "admit":
        with mock.patch.object(tree, "refusal", return_value=None):
            sys.exit(tree.main([mode]))
    else:
        tree.exit_with_status(
            {"host": fixture_host, "child": fixture_child, "worker": fixture_worker}[
                mode
            ](Path(args[0]))
        )


class RefusalOnBothLayouts(unittest.TestCase):
    """the listener's whole decision, from its own cgroup line to the verdict: only the kernel's answer is stood in for"""

    APP = "user.slice/user-1000.slice/user@1000.service/app.slice"
    UNIT = f"{tree.DEVICE_SLICE}/ios-linux-app-h85-I-x.service"

    def verdict(self, core: str, caller: str) -> str | None:
        root = Path(tempfile.mkdtemp(prefix="cg"))
        self.addCleanup(shutil.rmtree, root, True)
        for rest in (self.UNIT, core, caller):
            (root / self.APP / rest).mkdir(parents=True, exist_ok=True)
        mask = tree.PIDFD_INFO_CREDS | tree.PIDFD_INFO_CGROUPID
        answer = (mask, (root / self.APP / caller).stat().st_ino, (os.getuid(),) * 4)
        real, own = Path.read_text, f"0::/{self.APP}/{self.UNIT}\n"

        def read_text(path: Path, encoding: str | None = None) -> str:
            return own if str(path) == "/proc/self/cgroup" else real(path, encoding)

        listener, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(listener.close)
        self.addCleanup(peer.close)
        with (
            mock.patch.object(tree, "CGROUP_ROOT", root),
            mock.patch.object(tree, "pidfd_info", return_value=answer),
            mock.patch.object(tree.Path, "read_text", read_text),
        ):
            return tree.refusal(listener)

    def test_the_core_is_served_and_a_device_is_not(self) -> None:
        for core in (tree.CORE_UNIT, f"{tree.DEVICE_SLICE}/{tree.CORE_UNIT}"):
            with self.subTest(core):
                self.assertIsNone(self.verdict(core, core))
                self.assertEqual(
                    self.verdict(core, self.UNIT),
                    "the caller is not this account's core",
                )
