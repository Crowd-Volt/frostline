"""Verify the run result, device scope, and image budgets through code mode. The MCP server itself (protocol, tool list,
execute argument checks) is the Go front's (canon/go/api/mcp, canon/go/cmd/frostline)."""

import base64
import contextlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import frostline_code_mode as CODE
import frostline_record as RECORD
import frostline_run as RUN
import test_goru_containment as containment

TOKEN = {"name": "fixture", "hash": "f" * 64}

_worker = containment._worker


def execute(
    script: str,
    invoke: Callable[..., subprocess.CompletedProcess[bytes] | SimpleNamespace],
    device: str = "d2",
) -> dict[str, Any]:
    """the one `frostline run -` call an MCP execute makes (the Go front's), and its JSON result"""
    reply = invoke(
        ["--json", "--device", device, "run", "-", "--lang", "js", "--mcp-images"],
        input_data=script.encode(),
    )
    out = json.loads(reply.stdout.splitlines()[-1])
    if reply.returncode:
        out["ok"] = False
    return out


class Search(unittest.TestCase):
    def test_search_finds_an_operation_by_name(self) -> None:
        self.assertEqual(
            CODE.search({"query": "rotate"})["items"][0]["path"], "d.device.rotate"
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
            token_policy={"scopes": ["drive"], "devices": ["d2"], **TOKEN},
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
            token_policy={"scopes": ["drive"], "devices": ["d2"], **TOKEN},
        )
        self.assertEqual(broker.handle({"op": "down"})["error"], "scope")
        invoke.assert_not_called()
        broker = RUN.Broker(
            invoke,
            run_id="x",
            device="other",
            journal=False,
            token_policy={"scopes": ["admin"], "devices": ["d2"], **TOKEN},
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

        metadata = execute(
            """
            const attached = [];
            for (let i = 0; i < 4; i++) {
                try { attached.push(d.look({image: true}).image_attached); } catch (e) { attached.push(e.code); }
            }
            attached.push(d.look().ok);
            console.log(JSON.stringify(attached));
        """,
            invoke,
        )
        # the MCP front sends these as image blocks after the text
        images = metadata.pop("_images", [])
        self.assertTrue(metadata["ok"], metadata)
        self.assertEqual(
            json.loads(metadata["stdout"]), [True, True, True, "image-budget", True]
        )
        self.assertEqual(
            [("--inline-png" in argv) for argv in calls], [True, True, True, False]
        )
        self.assertEqual(len(images), 3)
        for block in images:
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
        import frostline_run_policy as auth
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
                auth, SPOOL=root / "spool", CONF=root / "serve", MIN_FREE=0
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
                        receipt = execute(
                            """
                            const outcome = call => { try { return call().ok; } catch (e) { return e.code; } };
                            return [
                                () => d.up("settings"), () => d.frame.status(),
                                () => d.state.pushFile({app: "settings", source: "input/seed.txt"}),
                                () => d.device.trustAddRoot({certificate: "input/test.pem"}), () => d.down(),
                            ].map(outcome);
                        """,
                            invoke,
                        )
                    self.assertTrue(receipt["ok"], receipt)
                    self.assertEqual(json.loads(receipt["stdout"]), expected)
                    self.assertEqual(commands, calls)
            token.update({"scopes": ["drive"], "devices": ["d3"]})
            commands.clear()
            with mock.patch.dict(os.environ, {auth.MCP_AUTH_ENV: json.dumps(token)}):
                rejected = execute("d.status()", invoke, device="d3")
            self.assertEqual(rejected["error"], "permission")
            self.assertEqual(commands, [])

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

        result = execute(
            """
            const up = d.up({app: 'Settings'});
            const look = d.look();
            let denied;
            try { d.device.trustAddRoot({certificate: 'input/test.pem'}); }
            catch (e) { denied = {ok: e.reply.ok, error: e.code, message: e.message}; }
            const tap = d.tap({x: 10, y: 20});
            const down = d.down();
            console.log(JSON.stringify([up.ok, look.ok, denied, tap.ok, down.ok]));
        """,
            invoke,
        )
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
            token_policy={"scopes": ["install"], "devices": ["d2"], **TOKEN},
            policy_file=Path(self.state) / "policy",
        )
        self.assertTrue(result["ok"], result)
        first, continued = result["stdout"].splitlines()
        self.assertEqual(json.loads(first)["error"], "scope")
        self.assertEqual(continued, "continued")
        cli.assert_not_called()
