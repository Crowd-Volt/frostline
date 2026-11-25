"""Verify the stdio result, device scope, and image budgets through code mode."""

import ast
import base64
import contextlib
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import frostline_mcp as MCP
import frostline_record as RECORD
import frostline_run as RUN
import test_goru_containment as containment

_worker = containment._worker


def record(answer: dict[str, Any]) -> dict[str, Any]:
    return json.loads(answer["content"][0]["text"])


def call(
    name: str,
    args: dict[str, Any],
    invoke: Callable[..., subprocess.CompletedProcess[bytes] | SimpleNamespace]
    | None = None,
) -> dict[str, Any]:
    return MCP.request(
        {"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
        invoke,
        "d2",
    )["result"]


class Protocol(unittest.TestCase):
    def test_only_code_mode_and_types_are_discoverable(self) -> None:
        stdin = io.BytesIO(
            b'{"id":1,"method":"tools/list"}\n{"id":2,"method":"resources/list"}\n'
        )
        stdout = io.BytesIO()
        MCP.serve(mock.Mock(), stdin, stdout, lambda: None)
        tools, resources = map(json.loads, stdout.getvalue().splitlines())
        self.assertEqual(
            [tool["name"] for tool in tools["result"]["tools"]], ["execute", "search"]
        )
        self.assertEqual(
            resources["result"]["resources"],
            [MCP.RUN_TYPES_RESOURCE, MCP.ARTIFACT_RESOURCE],
        )
        self.assertEqual(record(call("look", {}))["error"], "usage")
        self.assertEqual(
            record(call("search", {"query": "rotate"}))["items"][0]["path"],
            "d.device.rotate",
        )

    def test_validates_arguments_before_invoking_member(self) -> None:
        invoke = mock.Mock()
        for extra in (
            {"device": "auto"},
            {"device": "../d"},
            {"lang": "py"},
            {"timeout": float("inf")},
            {"out_tokens": "256"},
            {"wait": True},
            {"argv": []},
            {"scopes": ["admin"]},
        ):
            with self.subTest(extra=extra):
                result = call("execute", {"script": "console.log(1)", **extra}, invoke)
                self.assertEqual(record(result)["error"], "usage")
        invoke.assert_not_called()

    def test_child_owns_the_device_and_receives_source_over_stdin(self) -> None:
        invoke = mock.Mock(
            return_value=SimpleNamespace(
                stdout=b'{"ok":true,"calls":0}\n', returncode=0
            )
        )
        self.assertTrue(
            record(
                call("execute", {"lang": "ts", "script": "const x: number = 1"}, invoke)
            )["ok"]
        )
        invoke.assert_called_once_with(
            ["--json", "--device", "d2", "run", "-", "--lang", "ts", "--mcp-images"],
            input_data=b"const x: number = 1",
        )


class BrokerRoutes(unittest.TestCase):
    def test_fixed_device_commands_and_projected_replies(self) -> None:
        expected = {
            "up": (
                {"app": "alice/Demo", "minutes": 10},
                ["up", "--minutes", "10", "alice/Demo"],
            ),
            "down": ({}, ["down"]),
            "relaunch": ({}, ["relaunch"]),
            "devices": ({}, ["devices"]),
            "rotate": ({"orientation": "face-up"}, ["rotate", "face-up"]),
            "appearance": ({"style": "dark"}, ["appearance", "dark"]),
            "inspect": ({}, ["status"]),
        }
        rows = [
            {
                "role": "app",
                "threads": 1,
                "path": "/secret",
                "device": "d2",
                "owner": "alice",
            }
        ] * 65
        invoke = mock.Mock(
            return_value={
                "ok": True,
                "devices": rows,
                "processes": rows,
                "run": "/secret",
                "state": "ready",
                "shutdown_resources": {"cleanup_verified": True},
            }
        )
        broker = RUN.Broker(invoke, run_id="script", device="d2", journal=False)
        for op, (args, argv) in expected.items():
            with self.subTest(op=op):
                result = broker.handle({"op": op, "args": args})
                invoke.assert_called_with(["--json", "--device", "d2", *argv], "script")
                self.assertTrue(result["ok"])
                self.assertNotIn("secret", json.dumps(result))
                if op == "devices":
                    self.assertTrue(result["truncated"])
                    self.assertEqual(len(result["devices"]), 64)

    def test_rejects_flags_paths_and_device_overrides_and_scrubs_errors(self) -> None:
        invoke = mock.Mock(
            return_value={
                "ok": False,
                "error": "not-found",
                "message": "https://example.test/key?secret=fixture",
            }
        )
        for op, args in [
            ("up", {"app": "--app"}),
            ("up", {"app": "../Demo.app"}),
            ("up", {"app": "alice/../../Demo.app"}),
            ("up", {"app": "Demo", "env": ["TOKEN=fixture"]}),
            ("down", {"all": True}),
            ("snapshot", {"timeout": 31}),
            ("rotate", {"orientation": "--force"}),
            ("inspect", {"device": "other"}),
            ("relaunch", {"app": "/tmp/x.app"}),
        ]:
            with self.subTest(op=op, args=args):
                broker = RUN.Broker(invoke, run_id="script", journal=False)
                self.assertEqual(
                    broker.handle({"op": op, "args": args})["error"], "usage"
                )
        invoke.assert_not_called()
        broker = RUN.Broker(invoke, run_id="script", journal=False)
        result = broker.handle({"op": "open_url", "args": {"url": "demo:fixture"}})
        self.assertNotIn(
            "fixture", json.dumps([result, broker.first_failure, broker.trace])
        )


class ScopeBroker(unittest.TestCase):
    def test_scoped_denial_has_no_side_effect_and_does_not_stop_run(self) -> None:
        invoke = mock.Mock(return_value={"ok": True})
        broker = RUN.Broker(
            invoke,
            run_id="x",
            device="d2",
            journal=False,
            token_policy={"scopes": ["drive"], "devices": ["d2"]},
        )
        for op, args in [
            ("take", {}),
            ("tap", {"label": "--force"}),
        ]:
            with self.subTest(op=op):
                result = broker.handle({"op": op, "args": args})
                self.assertEqual(result["error"], "scope", result)
                self.assertIn("permission", result["message"])
        invoke.assert_not_called()
        self.assertIsNone(broker.first_failure)
        self.assertTrue(broker.handle({"op": "down"})["ok"])

    def test_device_binding_and_admin_policy(self) -> None:
        invoke = mock.Mock(return_value={"ok": True})
        broker = RUN.Broker(
            invoke,
            run_id="x",
            device="other",
            journal=False,
            token_policy={"scopes": ["drive"], "devices": ["d2"]},
        )
        self.assertEqual(broker.handle({"op": "down"})["error"], "scope")
        invoke.assert_not_called()
        broker = RUN.Broker(
            invoke,
            run_id="x",
            device="other",
            journal=False,
            token_policy={"scopes": ["admin"], "devices": ["d2"]},
        )
        self.assertTrue(broker.handle({"op": "down"})["ok"])
        invoke.assert_called_once()


@unittest.skipUnless(
    os.environ.get("FROSTLINE_TEST_GORU") and _worker(), "requires a built worker"
)
class WorkerPictures(unittest.TestCase):
    def setUp(self) -> None:
        # Take temporary state and worker cleanup from the containment fixture
        # without loading its tests into this suite.
        self.state = self.enterContext(tempfile.TemporaryDirectory(prefix="fl-gw-"))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.state}))

    def test_execute_attaches_three_bounded_images_and_keeps_text_small(self) -> None:
        png = RECORD.png(bytes([230, 20, 60, 255]) * 16, 4, 4, 6)
        calls = []

        def cli(argv: list[str], _run_id: str) -> dict[str, Any]:
            calls.append(argv)
            return {
                "ok": True,
                "labels": [],
                "path": "/box/look.png",
                **(
                    {"png_b64": base64.b64encode(png).decode()}
                    if "--inline-png" in argv
                    else {}
                ),
            }

        def invoke(
            argv: list[str], input_data: bytes | None
        ) -> subprocess.CompletedProcess[bytes] | SimpleNamespace:
            assert input_data is not None
            assert input_data is not None
            out = RUN.run_script(
                input_data.decode(),
                cli,
                goru_bin=str(_worker()),
                device="d2",
                journal=False,
                capture_images="--mcp-images" in argv,
                policy_file=Path(self.state) / "policy",
            )
            return SimpleNamespace(
                stdout=json.dumps(out).encode(), returncode=int(not out["ok"])
            )

        answer = call(
            "execute",
            {
                "script": """
            const attached = [];
            for (let i = 0; i < 4; i++) {
                try { attached.push(d.look({image: true}).image_attached); } catch (e) { attached.push(e.code); }
            }
            attached.push(d.look().ok);
            console.log(JSON.stringify(attached));
        """
            },
            invoke,
        )
        metadata = record(answer)
        self.assertFalse(answer["isError"], metadata)
        self.assertEqual(
            json.loads(metadata["stdout"]), [True, True, True, "image-budget", True]
        )
        self.assertNotIn("_images", metadata)
        self.assertEqual(
            [("--inline-png" in argv) for argv in calls], [True, True, True, False]
        )
        self.assertEqual(len(answer["content"]), 4)
        for block in answer["content"][1:]:
            self.assertEqual((block["type"], block["mimeType"]), ("image", "image/png"))
            self.assertEqual(base64.b64decode(block["data"]), png)

    def test_unfit_and_untrusted_picture_data_never_replaces_text_or_reads_paths(
        self,
    ) -> None:
        noise = random.Random(1248).randbytes(512 * 512 * 4)
        png = RECORD.png(noise, 512, 512, 6)
        self.assertGreater(len(png), RUN.MAX_RUN_IMAGE_BYTES)
        shots = [
            {
                "ok": True,
                "rows": [{"label": "fitted"}],
                "png_b64": base64.b64encode(png).decode(),
            },
            {
                "ok": True,
                "rows": [{"label": "text only"}],
                "png_b64": "invalid base64",
                "path": "/fake/private.png",
            },
            {"ok": True, "rows": [{"label": "missing"}], "path": "/fake/private.png"},
        ]
        broker = RUN.Broker(
            mock.Mock(side_effect=shots),
            run_id="fixture",
            device="d2",
            journal=False,
            capture_images=True,
        )
        request = {"op": "look", "args": {"image": True}}
        for label, attached in [
            ("fitted", True),
            ("text only", False),
            ("missing", False),
        ]:
            observed = broker.handle(request)
            self.assertEqual(observed["rows"][0]["label"], label)
            self.assertEqual(observed["image_attached"], attached)
            self.assertNotIn("path", observed)
            self.assertNotIn("png_b64", observed)
        self.assertEqual(len(broker.images), 1)
        self.assertLessEqual(
            len(base64.b64decode(broker.images[0]["data"])), RUN.MAX_RUN_IMAGE_BYTES
        )

    def test_token_scope_and_device_admission_through_member_execute(self) -> None:
        import pwd

        import frostline_client_main as client
        import frostline_serve as serve
        import frostline_serve_policy as auth
        import frostline_users as member
        import frostline_users as users

        actor = pwd.getpwuid(os.getuid()).pw_name
        fixtures = {
            "ok": True,
            "devices": [
                {"device": "d2", "owner": actor},
                {"device": "d3", "owner": "someone-else"},
            ],
        }
        commands = []
        real_run = RUN.run_script
        real_subprocess = cast(
            Callable[..., subprocess.CompletedProcess[bytes]], subprocess.run
        )
        root = Path(self.state)

        def inventory(
            argv: list[str], *args: object, **kwargs: object
        ) -> subprocess.CompletedProcess[bytes] | SimpleNamespace:
            if argv[-3:] == ["devices", "--all", "--json"]:
                return SimpleNamespace(
                    returncode=0, stdout=json.dumps(fixtures).encode()
                )
            return real_subprocess(argv, *args, **kwargs)

        def inner(argv: list[str], **options: object) -> tuple[bytes, int, str]:
            self.assertIn("--device", argv)
            self.assertEqual(argv[argv.index("--device") + 1], "d2")
            commands.append(argv[argv.index("--device") + 2])
            return b'{"ok":true,"state":"ready","nodes":[],"apps":[]}\n', 0, "ok"

        def invoke(
            argv: list[str], input_data: bytes | None
        ) -> subprocess.CompletedProcess[bytes] | SimpleNamespace:
            device = argv[argv.index("--device") + 1]
            assert input_data is not None
            result = io.StringIO()
            with (
                mock.patch.object(client, "DEVICE_ARG", device),
                mock.patch.object(sys, "stdin", io.StringIO(input_data.decode())),
                contextlib.redirect_stdout(result),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                rc = client.run_as_caller(argv[argv.index("run") :], True, False)
            return SimpleNamespace(stdout=result.getvalue().encode(), returncode=rc)

        def fixture_run(*args: dict[str, Any], **kw: object) -> dict[str, Any]:
            return real_run(*args, goru_bin=str(_worker()), journal=False, **kw)

        with (
            mock.patch.object(member, "member_process_problem", return_value=None),
            mock.patch.object(users, "multi_user", return_value=True),
            mock.patch.object(client.subprocess, "run", side_effect=inventory),
            mock.patch.object(
                RUN, "policy_status", return_value=(True, "enabled", "explicit-on")
            ),
            mock.patch.object(RUN, "run_script", side_effect=fixture_run),
            mock.patch.object(RUN, "run_capped", side_effect=inner),
            mock.patch.multiple(
                serve, SPOOL=root / "spool", CONF=root / "serve", MIN_FREE=0
            ),
        ):
            for scope, expected, calls in (
                (
                    "drive",
                    [True, True, "scope", "scope", True],
                    ["up", "frame", "down"],
                ),
                ("install", ["scope", "scope", True, "scope", "scope"], ["push-file"]),
                (
                    "admin",
                    [True, True, True, True, True],
                    ["up", "frame", "push-file", "trust", "down"],
                ),
            ):
                with self.subTest(scope=scope):
                    commands.clear()
                    token = {
                        "name": "fixture-" + scope,
                        "hash": "a" * 64,
                        "uid": os.getuid(),
                        "scopes": [scope],
                        "devices": ["d2"],
                    }
                    with mock.patch.dict(
                        os.environ, {auth.MCP_AUTH_ENV: json.dumps(token)}
                    ):
                        reply = call(
                            "execute",
                            {
                                "script": """
                            const outcome = call => { try { return call().ok; } catch (e) { return e.code; } };
                            return [
                                () => d.up("settings"), () => d.frame.status(),
                                () => d.state.pushFile({app: "settings", source: "input/seed.txt"}),
                                () => d.device.trustAddRoot({certificate: "input/test.pem"}), () => d.down(),
                            ].map(outcome);
                        """,
                            },
                            invoke,
                        )
                    receipt = record(reply)
                    self.assertTrue(receipt["ok"], receipt)
                    self.assertEqual(json.loads(receipt["stdout"]), expected)
                    self.assertEqual(commands, calls)
            token.update({"scopes": ["drive"], "devices": ["d3"]})
            commands.clear()
            with mock.patch.dict(os.environ, {auth.MCP_AUTH_ENV: json.dumps(token)}):
                rejected = record(
                    call(
                        "execute",
                        {"script": "d.status()", "device": "d3"},
                        invoke,
                    )
                )
            self.assertEqual(rejected["error"], "permission")
            self.assertEqual(commands, [])

    def test_packaged_file_list_can_search_and_execute_using_the_member_entry(
        self,
    ) -> None:
        kit = Path(
            self.enterContext(tempfile.TemporaryDirectory(prefix="fl-packaged-"))
        )
        tools = kit / "stack" / "tools"
        tools.mkdir(parents=True)
        original = Path(MCP.__file__).parent
        spec = ast.parse((original.parent / "kit" / "make_kit412.py").read_text())
        files = next(
            ast.literal_eval(node.value)
            for node in spec.body
            if isinstance(node, ast.Assign)
            and any(getattr(t, "id", None) == "TOOLS" for t in node.targets)
        )
        for name in files:
            if (original / name).is_file():
                shutil.copy2(original / name, tools / name)
            elif name == "frostline-goru":
                worker = _worker()
                assert worker is not None
                shutil.copy2(worker, tools / name)
                shutil.copy2(Path(str(worker) + ".sha256"), tools / (name + ".sha256"))
        requests = [
            {"id": 1, "method": "tools/list"},
            {
                "id": 2,
                "method": "resources/read",
                "params": {"uri": MCP.RUN_TYPES_RESOURCE["uri"]},
            },
            {
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "search",
                    "arguments": {"namespace": "frame", "limit": 2},
                },
            },
            {
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "execute",
                    "arguments": {
                        "script": 'return search({namespace: "frame", limit: 2})'
                    },
                },
            },
        ]
        env = dict(
            os.environ,
            FROSTLINE_HOME=str(kit),
            FROSTLINE_STATE=str(kit / "state"),
            PYTHONPATH="",
        )
        proc = subprocess.run(
            [sys.executable, "-B", str(tools / "frostline_mcp.py")],
            input="".join(json.dumps(req) + "\n" for req in requests),
            text=True,
            capture_output=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        listed, types, search, execute = [
            json.loads(line)["result"] for line in proc.stdout.splitlines()
        ]
        self.assertEqual({x["name"] for x in listed["tools"]}, {"execute", "search"})
        self.assertIn(
            "readonly frame: FrostlineFrameNamespace", types["contents"][0]["text"]
        )
        self.assertNotIn("d." + "verb", types["contents"][0]["text"])
        self.assertFalse(search["isError"])
        self.assertTrue(record(execute)["ok"], execute)
        self.assertEqual(json.loads(record(execute)["stdout"]), record(search))
        self.assertEqual(
            [row["path"] for row in record(search)["items"]],
            ["d.frame.freeze", "d.frame.step"],
        )
        self.assertEqual(record(search)["next"], 2)

    def test_scoped_execute_permits_owned_device_flow_and_resumes_after_refusals(
        self,
    ) -> None:
        cli = mock.Mock(return_value={"ok": True, "state": "ready", "rows": []})
        policy = {"scopes": ["drive"], "devices": ["d2"]}

        def invoke(
            argv: list[str], input_data: bytes | None
        ) -> subprocess.CompletedProcess[bytes] | SimpleNamespace:
            assert input_data is not None
            result = RUN.run_script(
                input_data.decode(),
                cli,
                goru_bin=str(_worker()),
                device="d2",
                journal=False,
                token_policy=policy,
                policy_file=Path(self.state) / "policy",
            )
            return SimpleNamespace(
                stdout=json.dumps(result).encode(), returncode=int(not result["ok"])
            )

        answer = call(
            "execute",
            {
                "script": """
            const up = d.up({app: 'Settings'});
            const look = d.look();
            let denied;
            try { d.device.trustAddRoot({certificate: 'input/test.pem'}); }
            catch (e) { denied = {ok: e.reply.ok, error: e.code, message: e.message}; }
            const tap = d.tap({x: 10, y: 20});
            const down = d.down();
            console.log(JSON.stringify([up.ok, look.ok, denied, tap.ok, down.ok]));
        """
            },
            invoke,
        )
        result = record(answer)
        self.assertTrue(result["ok"], result)
        up, look, denial, tap, down = json.loads(result["stdout"])
        self.assertTrue(all([up, look, tap, down]))
        self.assertEqual(
            denial,
            {
                "ok": False,
                "error": "scope",
                "message": "trust-add-root requires admin permission",
            },
        )
        self.assertEqual(
            [c.args[0][3] for c in cli.call_args_list], ["up", "look", "tap", "down"]
        )

    def test_fl_helper_propagates_scope_denial_as_a_typed_error(self) -> None:
        cli = mock.Mock()
        result = RUN.run_script(
            'try { fl.snapshot() } catch (e) { console.log(JSON.stringify({error: e.code, name: e.name})) } console.log("continued")',
            cli,
            goru_bin=str(_worker()),
            device="d2",
            journal=False,
            token_policy={"scopes": ["install"], "devices": ["d2"]},
            policy_file=Path(self.state) / "policy",
        )
        self.assertTrue(result["ok"], result)
        first, continued = result["stdout"].splitlines()
        self.assertEqual(json.loads(first)["error"], "scope")
        self.assertEqual(continued, "continued")
        cli.assert_not_called()
