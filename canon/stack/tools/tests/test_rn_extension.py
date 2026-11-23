import argparse
import base64
import hashlib
import json
import os
import runpy
import socket
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

RN = Path(__file__).resolve().parents[3] / "extensions/rn/frostline-rn"


class RNExtension(unittest.TestCase):
    def test_device_cannot_use_control_paths_including_websocket_upgrade(self) -> None:
        front = runpy.run_path(str(RN))
        for verb in ("app", "ready", "upstream", "reload"):
            with self.subTest(verb=verb):
                client, server = socket.socketpair()
                with client:
                    worker = threading.Thread(target=front["handle"], args=(server,))
                    worker.start()
                    client.sendall(
                        (
                            f"GET /__frostline/{verb} HTTP/1.1\r\n"
                            "Host: localhost\r\nConnection: Upgrade\r\n"
                            "Upgrade: websocket\r\n\r\n"
                        ).encode()
                    )
                    client.settimeout(3)
                    self.assertTrue(client.recv(256).startswith(b"HTTP/1.1 404"))
                    worker.join(3)
                    self.assertFalse(worker.is_alive())
        self.assertEqual(front["STATS"]["reload_sent"], 0)

    def test_control_checks_the_peer_before_reading_commands(self) -> None:
        front = runpy.run_path(str(RN))
        conn = mock.Mock(spec=socket.socket)
        globals_ = front["control_request"].__globals__
        with mock.patch.dict(globals_, {"same_user": lambda _: False}):
            self.assertEqual(
                front["control_request"](conn), {"ok": False, "error": "permission"}
            )
        conn.recv.assert_not_called()

    def test_expo_reload_sends_a_masked_packager_message(self) -> None:
        front = runpy.run_path(str(RN))
        nonce = b"fixture-nonce-16"
        mask = b"test"
        key = base64.b64encode(nonce)
        accept = base64.b64encode(hashlib.sha1(key + front["GUID"]).digest())
        sock = mock.MagicMock(spec=socket.socket)
        sock.__enter__.return_value = sock
        with (
            mock.patch.dict(
                front["expo_reload"].__globals__,
                {
                    "upstream_connect": mock.Mock(return_value=sock),
                    "upstream_name": lambda: "127.0.0.1:8081",
                    "read_head": mock.Mock(
                        return_value=(
                            b"HTTP/1.1 101 Switching Protocols\r\n"
                            b"Sec-WebSocket-Accept: " + accept,
                            b"",
                        )
                    ),
                },
            ),
            mock.patch.object(os, "urandom", side_effect=[nonce, mask]),
        ):
            self.assertTrue(front["expo_reload"]())
        request, frame = (call.args[0] for call in sock.sendall.call_args_list)
        self.assertTrue(request.startswith(b"GET /message HTTP/1.1\r\n"))
        self.assertIn(b"Sec-WebSocket-Key: " + key, request)
        self.assertEqual(frame[:6], bytes((0x81, 0x80 | len(frame[6:]))) + mask)
        decoded = bytes(value ^ mask[i % 4] for i, value in enumerate(frame[6:]))
        self.assertEqual(decoded, b'{"version":2,"method":"reload"}')

    def test_ordered_launch_args_need_no_registry_access(self) -> None:
        front = runpy.run_path(str(RN))
        args = front["app_args"]("127.150.2.3:8081", ["-override", "YES"])
        self.assertEqual(
            args[:4],
            [
                "--app-arg=-RCT_jsLocation",
                "--app-arg=127.150.2.3:8081",
                "--app-arg=--initialUrl",
                "--app-arg=http://127.150.2.3:8081",
            ],
        )
        self.assertEqual(args[-2:], ["--app-arg=-override", "--app-arg=YES"])
        with self.assertRaisesRegex(ValueError, "userinfo"):
            front["app_args"](
                "127.150.2.3:8081", ["demo://example.test/?fixture=private"]
            )

    def test_up_options_pass_through_only_plain_up_options(self) -> None:
        front = runpy.run_path(str(RN))
        self.assertEqual(
            front["up_options"](["--variant=x", "--project-origin=p|https://a"]),
            ["--variant=x", "--project-origin=p|https://a"],
        )
        for bad in (["--app-arg=x"], ["--secrets=-"], ["variant"], ["--json"]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                front["up_options"](bad)

    def test_adapter_up_forks_its_own_session_and_answers_the_launch(self) -> None:
        front = runpy.run_path(str(RN))
        adapter = front["adapter"]
        request = {
            "action": "up",
            "app": "Demo",
            "minutes": 30,
            "launch": ["--variant=x", "--app-arg=-flag"],
            "services": {"packager": {"port": 8095}},
            "config": {"service": "packager", "ready": "Home"},
        }
        with tempfile.TemporaryDirectory() as temp:
            record = Path(temp) / "options.json"

            def launch(cli: list[str], options: object, directory: Path) -> int:
                record.write_text(json.dumps([cli, vars(options), str(directory)]))
                print(json.dumps({"ok": True, "state": "ready"}), flush=True)
                return 0

            with (
                mock.patch.dict(adapter.__globals__, {"launch": launch}),
                mock.patch("sys.stdin", mock.Mock(read=lambda n: json.dumps(request))),
            ):
                result = adapter(["frostline", "--device", "d1"], Path(temp))
            self.assertEqual((result["ok"], result["state"]), (True, "ready"))
            cli, options, directory = json.loads(record.read_text())
            self.assertEqual((cli, directory), (["frostline", "--device", "d1"], temp))
            self.assertEqual(
                options,
                {
                    "app": "Demo",
                    "port": 8095,
                    "host": "127.0.0.1",
                    "minutes": 30,
                    "wait_for": "Home",
                    "app_arg": ["-flag"],
                    "up_option": ["--variant=x"],
                    "prewarm_limit": 400,
                },
            )

    def test_launch_waits_for_cold_prewarm_before_arming_forward(self) -> None:
        front = runpy.run_path(str(RN))
        launch = front["launch"]
        order: list[tuple[str, int]] = []
        elapsed = 0
        instance = mock.Mock()
        instance.hello.get.return_value = {
            "ok": True,
            "armed": True,
            "address": "127.150.2.3",
        }
        instance.closed.is_set.return_value = False

        def prewarm() -> dict:
            nonlocal elapsed
            elapsed += 90
            order.append(("prewarm", elapsed))
            return {"state": "done"}

        def command(cli: list[str], args: list[str], timeout: int = 420) -> dict:
            order.append(("address" if args[0] == "forward" else args[0], elapsed))
            return {"ok": True, "address": "127.150.2.3"}

        def forward(*args: object) -> object:
            order.append(("forward", elapsed))
            return instance

        options = argparse.Namespace(
            app="Demo",
            port=8081,
            host="127.0.0.1",
            minutes=30,
            wait_for=None,
            app_arg=[],
            up_option=[],
        )
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.dict(
                launch.__globals__,
                {
                    "manifest_start": prewarm,
                    "cli_json": command,
                    "Forward": forward,
                    "check_upstream": lambda: {"answering": True},
                    "control_loop": lambda *_: None,
                    "health_loop": lambda: None,
                },
            ),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(launch(["frostline"], options, Path(temp)), 0)
        self.assertEqual(
            order,
            [
                ("status", 0),
                ("address", 0),
                ("prewarm", 90),
                ("forward", 90),
                ("up", 90),
            ],
        )

    def test_live_device_refuses_before_prearming_or_prewarm(self) -> None:
        launch = runpy.run_path(str(RN))["launch"]
        prewarm = mock.Mock()
        arm = mock.Mock()
        options = argparse.Namespace(port=8081, host="127.0.0.1")
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.dict(
                launch.__globals__,
                {
                    "wait_for_prewarm": prewarm,
                    "cli_json": lambda *_args, **_kwargs: {
                        "ok": True,
                        "supervisor_alive": True,
                    },
                    "Forward": arm,
                    "check_upstream": lambda: {"answering": True},
                },
            ),
            self.assertRaisesRegex(ValueError, "device is already up"),
        ):
            launch(["frostline"], options, Path(temp))
        prewarm.assert_not_called()
        arm.assert_not_called()

    def test_prewarm_timeout_returns_typed_failure_before_arming(self) -> None:
        front = runpy.run_path(str(RN))
        launch = front["launch"]
        arm = mock.Mock()
        options = argparse.Namespace(port=8081, host="127.0.0.1")
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.dict(
                launch.__globals__,
                {
                    "wait_for_prewarm": lambda _: {
                        "state": "timeout",
                        "error": "still bundling",
                    },
                    "cli_json": lambda *_args, **_kwargs: {
                        "ok": True,
                        "address": "127.150.2.3",
                    },
                    "Forward": arm,
                    "check_upstream": lambda: {"answering": True},
                },
            ),
            mock.patch("builtins.print") as output,
        ):
            self.assertEqual(launch(["frostline"], options, Path(temp)), 1)
        arm.assert_not_called()
        self.assertEqual(json.loads(output.call_args.args[0])["error"], "cold-bundle")

    def test_adapter_refuses_a_service_without_a_ready_port(self) -> None:
        front = runpy.run_path(str(RN))
        request = {
            "action": "up",
            "app": "Demo",
            "services": {},
            "config": {"service": "packager"},
        }
        with (
            mock.patch(
                "sys.stdin", mock.Mock(read=lambda n: __import__("json").dumps(request))
            ),
            self.assertRaisesRegex(ValueError, "no ready port"),
        ):
            front["adapter"](["/bin/false"], Path("/nonexistent"))

    def test_reload_proof_needs_a_fresh_loaded_bundle_then_the_label(self) -> None:
        front = runpy.run_path(str(RN))
        proof = front["reload_with_proof"]
        clock = [1000.0]
        replies = {"reload": {"ok": True, "reload_sent": 1}}

        def control(directory: Path, verb: str) -> dict:
            if verb == "status":
                return {
                    "app": {
                        "bundle": {
                            "started": clock[0] + 0.5,
                            "state": "loaded",
                            "seconds": 1.0,
                        }
                    }
                }
            return replies[verb]

        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.dict(
                proof.__globals__,
                {
                    "control": control,
                    "cli_json": lambda cli, args, timeout=0: {"ok": args[1] == "Home"},
                },
            ),
            mock.patch.object(proof.__globals__["time"], "time", lambda: clock[0]),
            mock.patch.object(proof.__globals__["time"], "sleep", lambda s: None),
        ):
            out = proof(["frostline"], Path(temp), "Home", 0.0)
            self.assertEqual(
                (out["ok"], out["bundle"], out["bundle_request_s"]),
                (True, "loaded", 0.5),
            )
            out = proof(["frostline"], Path(temp), "Other", 0.0)
            self.assertFalse(out["ok"])
            replies["reload"] = {"ok": False, "reload_sent": 0}
            self.assertFalse(proof(["frostline"], Path(temp), None, 0.0)["ok"])

    def test_executable_runs_from_pinned_fd(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / RN.name
            copy.write_bytes(RN.read_bytes())
            copy.chmod(0o755)
            result = subprocess.run(
                [
                    "/usr/bin/python3",
                    "-IB",
                    "-c",
                    "import os, sys; fd = os.open(sys.argv[1], os.O_RDONLY); "
                    "os.set_inheritable(fd, True); os.execve(fd, [sys.argv[1], '--help'], {})",
                    str(copy),
                ],
                timeout=10,
                capture_output=True,
                check=False,
                env=dict(os.environ, FROSTLINE_HOME="/no-such-kit"),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"usage: frostline rn", result.stdout)

    def test_frame_transport_reaches_the_device_handler(self) -> None:
        front = runpy.run_path(str(RN))
        with tempfile.TemporaryDirectory() as directory:
            driver = Path(directory) / "wire.py"
            driver.write_text(
                """import runpy, sys
p = runpy.run_path(sys.argv[1])
mux = p['Mux'](sys.stdin.buffer, sys.stdout.buffer)
mux.send(p['HELLO'], 0, {'ok': True, 'armed': True, 'address': '127.150.0.2'})
mux.send(p['OPEN'], 1, {'id': 'rn-8081'})
assert mux.recv()[:2] == (p['OPENED'], 1)
mux.send(p['DATA'], 1, b'GET /__frostline/app HTTP/1.1\u005cr\u005cnHost: fixture\u005cr\u005cn\u005cr\u005cn')
mux.send(p['EOF'], 1)
response = b''
while (frame := mux.recv()) and frame[0] != p['EOF']:
    if frame[0] == p['DATA']:
        response += frame[2]
assert response.startswith(b'HTTP/1.1 404'), response
mux.send(p['BYE'], 0, {'ok': True, 'reason': 'down'})
"""
            )
            cli = ["/usr/bin/python3", "-IB", str(driver), str(RN)]
            forward = front["Forward"](cli, 8081, None)
            try:
                self.assertTrue(forward.hello.get(timeout=3)["armed"])
                self.assertTrue(forward.closed.wait(3))
                self.assertEqual(forward.process.wait(timeout=3), 0)
            finally:
                forward.close()

    def test_packager_with_another_unix_owner_is_closed_before_use(self) -> None:
        front = runpy.run_path(str(RN))
        upstream_connect = front["upstream_connect"]
        connected = mock.Mock(spec=socket.socket)
        with (
            mock.patch.dict(
                upstream_connect.__globals__,
                {
                    "UPSTREAM_HOST": "127.0.0.1",
                    "UPSTREAM": 8081,
                    "peer_socket": lambda _: {"uid": os.getuid() + 1},
                },
            ),
            mock.patch.object(socket, "create_connection", return_value=connected),
            mock.patch("sys.platform", "linux"),
            self.assertRaises(PermissionError),
        ):
            upstream_connect()
        connected.close.assert_called_once()
        connected.sendall.assert_not_called()
