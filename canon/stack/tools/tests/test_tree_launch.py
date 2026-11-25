"""Stage 1a transport and namespace checks with a synthetic device worker."""

import contextlib
import errno
import hashlib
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
from typing import NoReturn
from unittest import mock

import frostline_exec
import frostline_mount
import frostline_nsguard
import frostline_tree as tree

VIEW_CACHE = tree.TOOLS.parents[2] / "runtime/ui-runtime-inputs/view_cache.py"
HELPER = Path(tree.__file__).resolve()
SCRIPT = Path(__file__).resolve()


class TreeLaunch(unittest.TestCase):
    def test_headless_reentry_requires_namespace_and_no_new_privileges(self) -> None:
        args = ["test", "s-1", "/ctl", "test", "--headless", "Logic.xctest"]
        for inside, nnp in ((False, 1), (True, 0), (True, 1)):
            with (
                self.subTest(inside=inside, nnp=nnp),
                mock.patch.object(frostline_nsguard, "inside", return_value=inside),
                mock.patch.object(
                    Path, "read_text", return_value=f"NoNewPrivs:\t{nnp}\n"
                ),
                mock.patch.object(sys, "argv", []),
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
                    cli.assert_called_once_with(headless_tree=("s-1", "/ctl"))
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
                    tree.headless("/state", Path("/ctl"), "s-1", [], None), (0, "")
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
        core.main(headless_tree=('s-1', '/ctl'))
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
            "/state", Path("/ctl"), "s-1", ["Logic.xctest", "--up"], "device-1"
        )

    def test_in_tree_reentry_refuses_wrong_session_or_controller(self) -> None:
        fl = SimpleNamespace(launch_controller=lambda _: Path("/ctl"))
        session = {"id": "s-1", "run": "/device/run"}
        frostline_exec.check_test_tree(fl, session, ("s-1", "/ctl"))
        for supplied in (("s-2", "/ctl"), ("s-1", "/other")):
            with self.assertRaises(frostline_exec.ExecError):
                frostline_exec.check_test_tree(fl, session, supplied)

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
        views = tree.ViewMounts(state, state / "dn-12345678/p", None, None)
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
            views = tree.ViewMounts(state, state / "dn-12345678/p", "base", "rules")
            key = {
                "namespace": tmp,
                "runtime_tree": "manifest:runtime",
                "additions_receipt": "additions",
            }
            generation = hashlib.sha256(
                json.dumps(key, sort_keys=True).encode()
            ).hexdigest()
            source = state / "protected/views" / generation / "runtime-resources"
            source.mkdir(parents=True)
            (source.parent / "donor.json").write_text(json.dumps({"key": key}))
            # The runner's lsd-content/1 document determines the directory name.
            content = dict(
                key,
                schema="lsd-content/1",
                runtime_base_layer_receipt="base",
                view_ls_bundles=True,
                ls_view_rules="rules",
            )
            stable_hash = hashlib.sha256(json.dumps(content, sort_keys=True).encode())
            stable = state / f"sr-{stable_hash.hexdigest()[:8]}/p/runtime-resources"
            bind = ["mount", "--bind", "-o", "ro"]
            with mock.patch.object(
                views, "mount", return_value=SimpleNamespace(returncode=0, stderr=b"")
            ) as mount:
                with self.assertRaises(ValueError):
                    views.request(bind + [str(source), str(stable)])
                views.request(bind + [str(source), str(views.target)])
                views.request(["umount", str(stable)])
                with self.assertRaises(ValueError):
                    views.request(
                        bind + [str(source).replace(generation, "f" * 64), str(stable)]
                    )
                views.request(bind + [str(source), str(stable)])
                self.assertEqual(mount.call_count, 3)

    def test_generation_receipt_must_match_directory_digest_and_namespace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            views = tree.ViewMounts(state, state / "dn-12345678/p", "base", "rules")
            bind = ["mount", "--bind", "-o", "ro"]
            with mock.patch.object(views, "mount") as mount:
                for namespace, correct_digest in ((tmp, False), ("/other", True)):
                    key = {"namespace": namespace, "runtime_tree": "manifest:runtime"}
                    digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode())
                    generation = digest.hexdigest() if correct_digest else "f" * 64
                    source = (
                        state / "protected/views" / generation / "runtime-resources"
                    )
                    source.mkdir(parents=True)
                    (source.parent / "donor.json").write_text(json.dumps({"key": key}))
                    with (
                        self.subTest(
                            namespace=namespace, correct_digest=correct_digest
                        ),
                        self.assertRaisesRegex(ValueError, "key differs"),
                    ):
                        views.request(bind + [str(source), str(views.target)])
                mount.assert_not_called()
                source = state / "protected/views" / ("f" * 64) / "runtime-resources"
                depth = 100_000
                (source.parent / "donor.json").write_text("[" * depth)
                with self.assertRaisesRegex(ValueError, "deeply nested"):
                    views.request(bind + [str(source), str(views.target)])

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
        views = tree.ViewMounts(state, state / "dn-12345678/p", None, None)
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
            tempfile.TemporaryFile() as stdin,
            tempfile.TemporaryFile() as stdout,
            tempfile.TemporaryFile() as stderr,
            mock.patch.object(tree, "no_new_privs"),
            mock.patch.object(tree, "endpoint") as endpoint,
            mock.patch.object(tree.subprocess, "Popen", side_effect=launch),
            mock.patch.object(tree.os, "getcwd", return_value="/caller/private"),
            mock.patch.object(tree.sys, "stdin", stdin),
            mock.patch.object(tree.sys, "stdout", stdout),
            mock.patch.object(tree.sys, "stderr", stderr),
            mock.patch.dict(
                tree.os.environ, {"FROSTLINE_OUTPUT": "human", "PYTHONPATH": "/extra"}
            ),
        ):
            first.settimeout(2)
            stdin.write(b"stdio\n")
            stdin.seek(0)
            endpoint.return_value.__enter__.return_value = first
            handler = threading.Thread(
                target=tree.handle_test, args=(second, Path("/ctl")), daemon=True
            )
            handler.start()
            try:
                result = tree.headless(
                    "/state", Path("/ctl"), "s-1", ["Logic.xctest"], None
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
            self.assertEqual(stderr.read(), b"stdio")

    def test_mount_uses_existing_sudo_helper_and_only_host_callsite(self) -> None:
        launch = (tree.TOOLS.parent / "runner/launch.py").read_text()
        install = (tree.TOOLS.parent / "kit/install.sh").read_text()
        self.assertNotIn("frostline_tree.py", install)
        self.assertNotIn("frostline_mount.py", launch)
        with mock.patch.object(tree.subprocess, "run") as run:
            views = tree.ViewMounts(
                Path("/state"), Path("/state/dn-12345678/p"), None, None
            )
            views.mount(["umount", str(views.target)])
        self.assertEqual(
            run.call_args.args[0],
            [
                "/usr/bin/sudo",
                "-n",
                "/usr/bin/python3",
                "-B",
                str(tree.TOOLS / "frostline_mount.py"),
                "umount",
                str(views.target),
            ],
        )

    def test_namespaces_and_read_only_view_survive_mount_channel_close(self) -> None:
        self.namespace_fixture("run")

    def test_supervisor_channel_loss_stops_tree_and_closes_mounts(self) -> None:
        self.namespace_fixture("kill")

    def test_supervisor_reports_worker_signal_death(self) -> None:
        self.namespace_fixture("signal")

    def namespace_fixture(self, mode: str) -> None:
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
                env=dict(os.environ, PYTHONPATH=str(tree.TOOLS)),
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


class KernelMounts(tree.ViewMounts):
    """Use the kernel bind in the fixture-private host namespace without requiring sudo."""

    def mount(self, argv: list[str]) -> subprocess.CompletedProcess[bytes]:
        assert namespace() == int((self.state / "host-inode").read_text())
        if argv[0] == "umount":
            return subprocess.run(["umount", argv[-1]], check=True, capture_output=True)
        source, target = argv[-2:]
        source_fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY)
        try:
            target_fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY)
            try:
                result = frostline_mount.bind_ro_fd(source_fd, target_fd)
                assert result == 0, result
            finally:
                os.close(target_fd)
        finally:
            os.close(source_fd)
        return subprocess.CompletedProcess(argv, 0, stderr=b"")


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
    tools = state / "kit"
    tools.mkdir()
    for module in (
        "frostline_tree.py",
        "frostline_nsguard.py",
        "frostline_ctrl_sock.py",
    ):
        shutil.copyfile(tree.TOOLS / module, tools / module)
    (tools / "frostline_core.py").write_text("""
import os
import subprocess
import sys

def main(*, headless_tree):
    assert headless_tree[0] == 'fixture-session'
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
        if mode == "kill":
            host.kill()
            host.wait()
            assert wait_file(state / "closed") == "closed"
            return
        try:
            with tempfile.TemporaryFile() as output, open(os.devnull, "rb") as null:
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
                        [null.fileno(), output.fileno(), output.fileno()],
                    )
                    with tree.receive(conn) as (result, _):
                        output.seek(0)
                        evidence = output.read()
                        assert result == [17, ""], (result, evidence)
                inode, spawner = map(int, evidence.split())
            assert inode == tree_inode and spawner == tree_pid
            assert (target / "proof").read_text() == "same view"
            assert target.stat().st_ino == source.stat().st_ino
        finally:
            (state / "stop").touch()
            stdout, stderr = host.communicate(timeout=8)
            expected = -signal.SIGKILL if mode == "signal" else 0
            assert host.returncode == expected, (host.returncode, stdout, stderr)


def fixture_host(state: Path) -> int:
    (state / "host-pid").write_text(str(os.getpid()))
    views = KernelMounts(state, state / "dn-12345678/p", None, None)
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
    with mock.patch.dict(os.environ, env):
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
    else:
        tree.exit_with_status(
            {"host": fixture_host, "child": fixture_child, "worker": fixture_worker}[
                mode
            ](Path(args[0]))
        )
