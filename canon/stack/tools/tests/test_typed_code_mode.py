"""Exercise catalog discovery, named arguments and the broker's existing policy gates."""

import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_code_mode as code
import frostline_mcp as mcp
import frostline_run as run
import frostline_serve as serve
from frostline_commands import capture, up, up_effects
from frostline_commands.host import Host
from test_flow_maestro import F
from test_motion import clamp, export, samples


class TypedDiscovery(unittest.TestCase):
    def test_inline_signatures_and_namespace_index(self) -> None:
        execute = mcp.listed_tools()[0]["description"].splitlines()
        self.assertEqual(
            [line for line in execute if line.startswith("d.") and ":" in line],
            [row["signature"] for row in code.entries() if row["path"].count(".") == 1],
        )
        self.assertEqual(
            [line.split(" · ")[0] for line in execute if " · " in line],
            [
                "d.frame (4)",
                "d.motion (5)",
                "d.net (1)",
                "d.forward (1)",
                "d.state (5)",
                "d.device (6)",
                "d.test (3)",
            ],
        )
        self.assertIn(code.surface()["saved_check_lifecycle"], execute)
        self.assertLess(len("\n".join(execute)), 3500)

    def test_discovery_uses_public_paths_and_stable_pagination(self) -> None:
        first = code.search({"namespace": "frame", "limit": 2})
        last = code.search({"namespace": "frame", "offset": first["next"]})
        self.assertEqual(
            (first["remaining"], last["remaining"], last["next"]), (2, 0, None)
        )
        self.assertEqual(
            [row["path"] for row in [*first["items"], *last["items"]]],
            ["d.frame.freeze", "d.frame.step", "d.frame.resume", "d.frame.status"],
        )
        self.assertEqual(
            code.search("device rotate")["items"][0]["path"], "d.device.rotate"
        )
        self.assertEqual(
            code.search({"namespace": "frame", "query": "resume"})["items"],
            last["items"][:1],
        )
        for query in (
            "_supervise",
            "double-tap",
            "tap-label",
            "ui-tree",
            "screenshot",
            "d." + "verb",
        ):
            self.assertEqual(code.search(query)["items"], [], query)
        for options in (
            {"limit": True},
            {"offset": -1},
            {"namespace": "internal"},
            {"query": None},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                code.search(options)


class TypedBroker(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(
            self.enterContext(tempfile.TemporaryDirectory(prefix="fl-typed-"))
        )
        self.enterContext(
            mock.patch.object(run, "artifact_root", return_value=self.root)
        )
        self.cli = mock.Mock(
            return_value={
                "ok": True,
                "state": "ready",
                "devices": [{"device": "d2"}, {"device": "d3"}],
            }
        )
        self.room = self.enterContext(
            mock.patch.object(
                serve, "room", side_effect=lambda *a, **k: contextlib.nullcontext()
            )
        )

    def broker(self, scope: str, *, device: str = "d2") -> run.Broker:
        return run.Broker(
            self.cli,
            run_id="typed",
            device=device,
            journal=False,
            token_policy={
                "scopes": [scope],
                "devices": ["d2"],
                "name": "fixture",
                "hash": "f" * 64,
            },
        )

    @staticmethod
    def call(broker: run.Broker, path: str, **options: object) -> dict:
        return broker.handle(
            {"op": "device", "args": {"path": path, "options": options}}
        )

    def test_forward_status_reads_the_selected_device_only(self) -> None:
        self.cli.return_value = {"ok": True, "forwards": [{"id": "8081"}]}
        reply = self.call(self.broker("drive"), "forward.status")
        self.assertEqual(reply["forwards"], [{"id": "8081"}])
        self.assertIn("forward", self.cli.call_args.args[0])
        self.assertIn("ls", self.cli.call_args.args[0])
        self.cli.reset_mock()
        self.assertFalse(self.call(self.broker("install"), "forward.status")["ok"])
        self.cli.assert_not_called()

    def test_down_reports_partial_cleanup_through_the_broker(self) -> None:
        self.cli.return_value = {
            "ok": False,
            "error": "cleanup-failed",
            "teardown": "partial",
            "remaining_resources": [
                {"kind": "runtime-processes", "count": 1},
                {"kind": "private-mounts"},
            ],
        }
        broker = self.broker("drive")
        result = self.call(broker, "down")
        self.assertEqual(result["teardown"], "partial")
        self.assertEqual(
            result["remaining_resources"],
            [
                {"kind": "runtime-processes", "count": 1},
                {"kind": "private-mounts"},
            ],
        )

        assert broker.first_failure is not None
        self.assertEqual(broker.first_failure["teardown"], "partial")
        self.assertEqual(
            broker.first_failure["remaining_resources"], result["remaining_resources"]
        )

    def test_documented_motion_examples_run_through_broker_and_cli(self) -> None:
        parser = F.parser()
        track = samples(lambda t: clamp(t / 0.6), 0.2, 0.6, 60, 340)

        def stop(_session: object, directory: str, _max_mb: int) -> dict:
            out = Path(directory)
            out.mkdir(exist_ok=True)
            export(out, {"EaseInOut": track, "Badge": track})
            return {"ok": True, "out": str(out)}

        host = Host(
            {
                "live_session": lambda: {},
                "motion_start": lambda *_: {"t_start": 1},
                "motion_stop": stop,
                "session_time_scale": lambda _: 1,
                "_read_copy": contextlib.nullcontext,
                "_unmask": lambda reply, *_: reply,
                "Fail": F.Fail,
            }
        )

        def cli(argv: list[str], _run_id: str) -> dict:
            return capture.motion(parser.parse_args(argv[3:]), host)

        self.cli.side_effect = cli
        no_capture = self.call(self.broker("drive"), "motion.timeline", element="Badge")
        self.assertEqual(no_capture["error"], "not-found")
        self.cli.assert_not_called()
        declarations = Path(code.__file__).with_name("fl.d.ts").read_text()
        for entry in code.search({"namespace": "motion"})["items"]:
            path = entry["path"].removeprefix("d.")
            method = code.methods()[path]
            examples = method["examples"]
            self.assertEqual(
                {key.removesuffix("?") for key in method["args"]},
                {key for example in examples for key in example},
            )
            for options in examples:
                argument = json.dumps(options) if options else ""
                example = f"Example: d.{path}({argument})"
                with self.subTest(example=example):
                    self.assertIn(example, declarations)
                    self.assertIn(example, entry["description"])
                    # A new broker for each call mirrors separate MCP executions.
                    reply = self.call(self.broker("drive"), path, **options)
                    self.assertTrue(reply["ok"], reply)
                    if path == "motion.stop":
                        self.assertEqual(
                            reply["capture"],
                            options.get("output", "out/typed-1-motion"),
                        )
                        self.assertIn("artifact", reply)
                        self.assertNotIn("out", reply)
                    elif path == "motion.analyze":
                        self.assertTrue(reply["moves"])
                        if "plot" in options:
                            self.assertIn("artifact", reply)
                    elif path == "motion.timeline":
                        self.assertTrue(reply["timeline"])
                        if "fields" in options:
                            self.assertEqual(set(reply["timeline"][0]), {"t", "x"})
                    if path in ("motion.analyze", "motion.stutter", "motion.timeline"):
                        self.assertEqual(
                            self.cli.call_args.args[0][5],
                            str(self.root / "out/.code/tap-motion"),
                        )

    def test_running_up_uses_bundle_identity_and_keeps_the_running_variant(
        self,
    ) -> None:
        session = {
            "id": "judge-run",
            "state": "ready",
            "app": {"app_name": "Pantry Fixed", "bundle_id": "example.Pantry"},
        }
        require_read = mock.Mock()
        start = mock.Mock(return_value={"ok": True, "state": "ready"})
        parser = F.parser()
        host = Host(
            {
                "IN_RUN": True,
                "DEVICE": "d2",
                "SESSION": self.root / "session.json",
                "read_session": lambda: session,
                "supervisor_alive": lambda _: True,
                "require_read": require_read,
                "_holder": F._holder,
                "_resolve_caller_app": lambda _, name: name,
                "up_phase_times": dict,
                "Fail": F.Fail,
                "H": mock.Mock(app_info=lambda name: {"bundle_id": f"example.{name}"}),
            },
        )

        def cli(argv: list[str], _run_id: str) -> dict:
            try:
                return up.COMMAND.handler(
                    up.COMMAND.bind(parser.parse_args(argv[3:])), host
                )
            except F.Fail as error:
                return {
                    "ok": False,
                    "error": error.kind,
                    "message": error.message,
                    **error.extra,
                }

        self.cli.side_effect = cli
        with mock.patch.object(up_effects, "configure_launch", start):
            reply = self.call(self.broker("drive"), "up", app="Pantry", minutes=10)
            self.assertEqual(
                {
                    k: v
                    for k, v in reply.items()
                    if k not in ("run_elapsed_ms", "call_ms")
                },
                {
                    "ok": True,
                    "state": "ready",
                    "session": "judge-run",
                    "device": "d2",
                    "ready_by": None,
                    "already": True,
                },
            )
            require_read.assert_called_once_with(session, "d2")
            refusal = self.call(self.broker("drive"), "up", app="Another")
            self.assertEqual(refusal["error"], "busy")
            self.assertEqual(refusal["running_app"], "Pantry Fixed")
            self.assertIn("Pantry Fixed", refusal["message"])
            start.assert_not_called()
            session["state"] = "ended"
            self.assertTrue(self.call(self.broker("drive"), "up", app="Pantry")["ok"])
            start.assert_called_once()

    def test_every_namespace_method_has_a_bounded_route(self) -> None:
        cases = (
            (
                "frame.freeze",
                "drive",
                {"hz": 60, "idleTimeout": 5},
                ["frame", "--hz=60", "--idle-timeout=5", "freeze"],
            ),
            (
                "frame.step",
                "drive",
                {"count": 2, "save": False},
                ["frame", "--no-save", "step", "2"],
            ),
            ("frame.resume", "drive", {}, ["frame", "resume"]),
            ("frame.status", "drive", {}, ["frame", "status"]),
            ("motion.start", "drive", {"maxMiB": 16}, ["motion", "start", "--mb=16"]),
            (
                "motion.stop",
                "drive",
                {},
                ["motion", "stop", str(self.root / "out/.code/typed-1-motion")],
            ),
            (
                "motion.analyze",
                "drive",
                {"element": "Card", "capture": "input/motion"},
                [
                    "motion",
                    "analyze",
                    str(self.root / "input/motion"),
                    "--element=Card",
                ],
            ),
            (
                "motion.stutter",
                "drive",
                {"targetFps": 60, "capture": "input/motion"},
                [
                    "motion",
                    "stutter",
                    str(self.root / "input/motion"),
                    "--target-fps=60",
                ],
            ),
            (
                "motion.timeline",
                "drive",
                {"element": "Card", "every": 2, "capture": "input/motion"},
                [
                    "motion",
                    "timeline",
                    str(self.root / "input/motion"),
                    "--element=Card",
                    "--every=2",
                ],
            ),
            (
                "net.probe",
                "admin",
                {"url": "https://example.test"},
                ["net", "probe", "https://example.test"],
            ),
            (
                "state.save",
                "admin",
                {"name": "one", "app": "Demo", "limitMiB": 8},
                ["snapshot", "save", "--limit-mib=8", "one", "Demo"],
            ),
            ("state.restore", "admin", {"name": "one"}, ["snapshot", "restore", "one"]),
            ("state.list", "admin", {}, ["snapshot", "list"]),
            ("state.rm", "admin", {"name": "one"}, ["snapshot", "rm", "one"]),
            (
                "state.pushFile",
                "install",
                {"app": "Demo", "source": "input/a"},
                ["push-file", "Demo", str(self.root / "input/a")],
            ),
            (
                "device.rotate",
                "drive",
                {"orientation": "portrait"},
                ["rotate", "portrait"],
            ),
            ("device.appearance", "drive", {"style": "dark"}, ["appearance", "dark"]),
            ("device.posture", "drive", {"state": "half"}, ["posture", "half"]),
            (
                "device.openUrl",
                "drive",
                {"url": "demo:settings"},
                ["open-url", "demo:settings"],
            ),
            (
                "device.trustAddRoot",
                "admin",
                {"certificate": "input/root.pem"},
                ["trust", "add-root", str(self.root / "input/root.pem")],
            ),
            ("device.list", "drive", {}, ["devices"]),
            (
                "test.xctest",
                "admin",
                {"project": "input/Demo", "timeout": 30},
                ["test", "--timeout=30", str(self.root / "input/Demo")],
            ),
            (
                "test.flow",
                "admin",
                {"file": "input/check.yaml"},
                [
                    "flow",
                    "--output=" + str(self.root / "out/.code/typed-1"),
                    str(self.root / "input/check.yaml"),
                ],
            ),
        )
        for path, scope, options, expected in cases:
            with self.subTest(path=path):
                self.cli.reset_mock()
                self.room.reset_mock()
                broker = self.broker(scope)
                reply = self.call(broker, path, **options)
                self.assertTrue(reply["ok"], reply)
                self.cli.assert_called_once()
                argv = self.cli.call_args.args[0]
                self.assertEqual(argv, ["--json", "--device", "d2", *expected])
                F.parser().parse_args(expected)
                if path in (
                    "state.save",
                    "state.restore",
                    "state.pushFile",
                    "motion.start",
                    "motion.stop",
                    "test.flow",
                    "test.xctest",
                    "device.trustAddRoot",
                ):
                    self.room.assert_called_once()
                if path == "device.list":
                    self.assertEqual(reply["devices"], [{"device": "d2"}])
                self.cli.reset_mock()
                wrong_scope = "install" if scope == "drive" else "drive"
                denied = self.call(self.broker(wrong_scope), path, **options)
                self.assertEqual(denied["error"], "scope", denied)
                self.cli.assert_not_called()

        self.cli.reset_mock()
        for path in ("net.record", "net.replay", "net.status"):
            args = {} if path.endswith(".status") else {"name": "fixture"}
            self.assertEqual(
                self.call(self.broker("drive"), path, **args)["error"], "scope"
            )
            self.assertEqual(
                self.call(self.broker("admin"), path, **args)["error"], "unsupported"
            )
        with mock.patch.object(serve, "area", return_value=self.root):
            self.assertEqual(
                self.call(self.broker("drive"), "test.artifacts")["artifacts"], []
            )
        self.cli.assert_not_called()

    def test_expect_keeps_the_requested_screen_diagnostics(self) -> None:
        screen = {
            "labels": ["Home"],
            "diff": {"added": [], "removed": [], "changed": []},
        }
        self.cli.return_value = {
            "ok": False,
            "error": "expectation",
            "first_unmet": "visible 'Done'",
            "screen": screen,
            "tree": "/private/screen.json",
        }
        broker = self.broker("drive")
        result = self.call(broker, "expect", visible="Done")
        self.assertEqual(result["first_unmet"], "visible 'Done'")
        self.assertEqual(result["screen"], screen)
        self.assertNotIn("tree", result)
        # an unmet expectation is the script's to catch: the run goes on
        self.assertIsNone(broker.first_failure)
        self.assertEqual([f["screen"] for f in broker.failures.values()], [screen])

    def test_tap_type_gestures_and_validation(self) -> None:
        broker = self.broker("drive")
        self.assertTrue(
            self.call(
                broker,
                "tap",
                target="Go",
                count=2,
                holdMs=500,
                expect={"visible": "Next", "timeout": 2},
            )["ok"]
        )
        first, second = [call.args[0][3:] for call in self.cli.call_args_list]
        self.assertEqual(first, ["tap-label", "--hold", "500", "--", "Go"])
        self.assertEqual(
            second,
            [
                "tap-label",
                "--expect-visible=Next",
                "--expect-timeout=2s",
                "--hold",
                "500",
                "--",
                "Go",
            ],
        )
        self.assertTrue(
            self.call(
                broker, "type", text="hello", into="Name", clear=True, submit=True
            )["ok"]
        )
        self.assertEqual(
            self.cli.call_args.args[0][3:],
            ["type", "--into=Name", "--submit=return", "--replace", "--", "hello"],
        )
        for gesture in (
            {"kind": "pinch", "center": {"x": 4, "y": 6}, "scale": 2},
            {
                "kind": "drag",
                "fromPoint": {"x": 4, "y": 6},
                "to": {"x": 40, "y": 60},
                "moveMs": 500,
            },
            {"kind": "multitouch", "plan": "input/touches.json"},
        ):
            with self.subTest(gesture=gesture):
                reply = self.call(broker, "gesture", **gesture)
                self.assertTrue(reply["ok"], reply)
                F.parser().parse_args(self.cli.call_args.args[0][3:])
        self.cli.reset_mock()
        for path, options in (
            ("tap", {"target": {"x": 1, "y": 2, "label": "x"}}),
            ("tap", {"target": "Go", "holdMs": "500"}),
            ("type", {"text": "x", "expect": {"timeout": "5s"}}),
            ("frame.step", {"count": 1.5}),
            ("device.rotate", {"orientation": "Landscape"}),
            ("state.pushFile", {"app": "Demo", "source": "../escape"}),
        ):
            with self.subTest(path=path, options=options):
                scope = "install" if path == "state.pushFile" else "drive"
                result = self.call(self.broker(scope), path, **options)
                self.assertEqual(result["error"], "usage")
                self.assertEqual(result["accepted"], run.call_declaration(path))
        self.cli.assert_not_called()
        refused = self.call(self.broker("drive", device="d9"), "frame.step")
        self.assertEqual(refused["error"], "scope")
        self.cli.assert_not_called()

    def test_catalog_methods_cannot_select_a_cli_only_route(self) -> None:
        for path in ("verb", "doubleTap", "net._broker", "setup", "snapshot"):
            result = self.call(self.broker("admin"), path)
            self.assertEqual(result["error"], "usage")
        self.cli.assert_not_called()
        self.room.assert_not_called()
