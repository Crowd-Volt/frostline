"""Verify the run result, device scope, and image budgets through code mode. The MCP server itself (protocol, tool list,
execute argument checks) is the Go front's (canon/go/api/mcp, canon/go/cmd/frostline)."""

import base64
import json
import os
import random
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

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


class BrokerRoutes(unittest.TestCase):
    def test_fixed_device_commands_and_projected_replies(self) -> None:
        expected = {
            "up": (
                {"app": "alice/Demo", "minutes": 10},
                ["up", "--minutes", "10", "alice/Demo"],
            ),
            "down": ({}, ["down"]),
            "relaunch": ({}, ["relaunch"]),
            "device_list": ({}, ["device", "list"]),
            "device_rotate": (
                {"orientation": "face-up"},
                ["device", "rotate", "face-up"],
            ),
            "device_appearance": ({"style": "dark"}, ["device", "appearance", "dark"]),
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
                if op == "device_list":
                    self.assertTrue(result["truncated"])
                    self.assertEqual(len(result["devices"]), 64)

    def test_up_waits_in_line_when_asked(self) -> None:
        # the design's d.up({queue: S}) (DESIGN-device-queue.md): an agent on a full team box waits its turn like the CLI's up --queue
        invoke = mock.Mock(return_value={"ok": True, "state": "ready"})
        broker = RUN.Broker(invoke, run_id="script", device="d2", journal=False)
        self.assertTrue(
            broker.handle(
                {
                    "op": "up",
                    "args": {"app": "alice/Demo", "queue": RUN.MAX_CALL_S - 60},
                }
            )["ok"]
        )
        invoke.assert_called_with(
            ["--json", "--device", "d2", "up", "--queue", "240", "alice/Demo"], "script"
        )
        # REV-2653 MED-1: one call has MAX_CALL_S (300 s) for the wait and the launch after the grant: a longer wait could only
        # end in the call's timeout, which ends the run, never in the refusal the script can catch
        for bad in (RUN.MAX_CALL_S - 59, 300, 1800, 0, -1, "240", True, 240.0):
            with self.subTest(queue=bad):
                invoke.reset_mock()
                out = broker.handle(
                    {"op": "up", "args": {"app": "alice/Demo", "queue": bad}}
                )
                self.assertFalse(out["ok"], out)
                invoke.assert_not_called()
        out = broker.handle({"op": "up", "args": {"app": "alice/Demo", "queue": 241}})
        self.assertIn("up --queue", out["message"])  # says how to wait longer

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
        for path, options in [
            ("tap", {"target": "--force"}),
        ]:
            with self.subTest(path=path, options=options):
                result = broker.handle(
                    {"op": "device", "args": {"path": path, "options": options}}
                )
                self.assertEqual(result["error"], "scope", result)
                self.assertIn("permission", result["message"])
        invoke.assert_not_called()
        self.assertIsNone(broker.first_failure)
        self.assertTrue(
            broker.handle({"op": "device", "args": {"path": "down", "options": {}}})[
                "ok"
            ]
        )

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

    def test_scoped_execute_permits_owned_device_flow_and_resumes_after_refusals(
        self,
    ) -> None:
        cli = mock.Mock(return_value={"ok": True, "state": "ready", "rows": []})
        policy = {"scopes": ["drive"], "devices": ["d2"], **TOKEN}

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
            try { d.state.rm({name: 'fixture'}); }   // an admin-scope operation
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
        self.assertEqual((denial["ok"], denial["error"]), (False, "scope"), denial)
        self.assertTrue(
            denial["message"].startswith(
                "state-rm requires admin permission. This token holds drive."
            ),
            denial,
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
