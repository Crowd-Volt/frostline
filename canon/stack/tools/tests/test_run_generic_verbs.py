"""Contract tests for the manifest-driven device surface."""

import json
import os
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import frostline_run as run
import frostline_run_policy as auth
import frostline_run_verbs as verbs
from test_flow_maestro import F


class GenericVerbs(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(
            self.enterContext(tempfile.TemporaryDirectory(prefix="fl-verb-test-"))
        )
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root)}))
        self.enterContext(patch.object(auth, "SPOOL", self.root / "spool"))
        self.enterContext(patch.object(auth, "CONF", self.root / "conf"))
        self.enterContext(patch.object(auth, "room"))
        # a named token resolves --run through the CLI; this suite pins the argv a route builds, not that lookup
        self.enterContext(
            patch.object(
                auth,
                "own_runs",
                side_effect=lambda rec, device, argv, cwd: (argv, None),
            )
        )

    @staticmethod
    def token(scope: str) -> dict[str, Any]:
        return {"scopes": [scope], "devices": ["d2"], "name": "verbs", "hash": "d" * 64}

    def execute(
        self,
        name: str,
        options: dict[str, Any] | None = None,
        *,
        scope: str = "admin",
        reply: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], Mock, run.Broker]:
        def respond(
            args: list[str], *_pos: object, **_kwargs: object
        ) -> dict[str, Any]:
            out = next(
                (v.split("=", 1)[1] for v in args if v.startswith("--out=")), None
            )
            if name in ("snapshot", "report"):
                assert out is not None
                folder = Path(out)
                folder.mkdir(parents=True, exist_ok=True)
                (
                    folder / ("snapshot.tar" if name == "snapshot" else "report.tar.gz")
                ).write_bytes(b"fixture")
            elif (
                name in ("screenshot", "take", "record")
                and options
                and options.get("pos")
            ):
                target = (
                    auth.area(self.token(scope))
                    / "out"
                    / ".code"
                    / Path(options["pos"][0]).relative_to("out")
                )
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"fixture")
            return reply or {"ok": True, "state": "ready", "processes": []}

        cli = Mock(side_effect=respond)
        broker = run.Broker(
            cli,
            run_id="r-fixture",
            device="d2",
            journal=False,
            token_policy=self.token(scope),
        )
        try:
            result = broker._generic_call({"name": name, "args": options or {}}, 1, 0)
        except verbs.VerbArgsError:
            result = {"ok": False, "error": "usage"}
        except auth.Refused as error:
            result = {"ok": False, "error": error.error}
        return result, cli, broker

    def entry(
        self,
        verb: str,
        scope: str = "drive",
        pos: Sequence[str | int] = (),
        **flags: object,
    ) -> list[str]:
        opts: dict[str, Any] = {"flags": flags}
        if pos:
            opts["pos"] = list(pos)
        result, cli, broker = self.execute(verb, opts, scope=scope)
        self.assertTrue(result["ok"], (verb, result))
        self.assertEqual(broker.trace[-1]["target"], "")
        self.assertEqual(cli.call_args.args[0][:3], ["--json", "--device", "d2"])
        argv = cli.call_args.args[0][3:]
        if argv[0] != "skill":  # early installed-client command
            F.parser().parse_args(argv)
        return argv

    def test_a_leading_dash_is_refused_in_a_word_or_text_positional_of_a_route_with_no_separator(
        self,
    ) -> None:
        """REVIEW-goru-jail finding 5: add, motion, multitouch and push-file put positionals before options with no `--`"""
        for value in ("-x", "-", "-rf"):
            with self.subTest(value=value):
                result, cli, _ = self.execute(
                    "push-file", {"pos": ["Demo", "out/a", value]}, scope="install"
                )
                self.assertEqual(result["error"], "usage", result)
                cli.assert_not_called()
        result, cli, _ = self.execute(
            "push-file", {"pos": ["Demo", "out/a", "docs/x"]}, scope="install"
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(cli.call_args.args[0][3:5], ["push-file", "Demo"])
        self.assertEqual(cli.call_args.args[0][-1], "docs/x")

    def test_catalog_and_artifact_install(self) -> None:
        self.assertEqual(self.entry("apps")[0], "apps")
        add = self.entry("add", "install", ["input/My.app"], name="Wallet")
        self.assertTrue(add[1].endswith("/input/My.app"))
        self.assertIn("--name=Wallet", add)
        push = self.entry(
            "push-file", "install", ["Wallet", "input/proof.txt", "proof.txt"]
        )
        self.assertEqual(push[0], "push-file")
        self.assertTrue(push[-2].endswith("/input/proof.txt"))

    def test_launch_readiness_clear_state_and_reset(self) -> None:
        argv = self.entry(
            "up",
            pos=[],
            app="input/Fixture.app",
            minutes=5,
            name="trial",
            **{
                "app-arg": ["-demo", "one"],
                "clear-state": True,
                "no-wait": True,
            },
        )
        parsed = F.parser().parse_args(argv)
        self.assertTrue(parsed.app.endswith("Fixture.app"))
        self.assertTrue(parsed.clear_state and parsed.no_wait)
        self.assertEqual(parsed.app_arg, ["-demo", "one"])
        argv = self.entry(
            "up", "admin", ["Fixture"], **{"from": "d3", "take-over-data": True}
        )
        self.assertEqual(F.parser().parse_args(argv).from_device, "d3")
        self.assertTrue(
            F.parser()
            .parse_args(self.entry("relaunch", **{"clear-state": True}))
            .clear_state
        )
        self.assertIn("--wait", self.entry("down", wait=True))
        self.assertIn("--all", self.entry("down-all", "admin"))

    def test_forward_routes(self) -> None:
        self.assertEqual(self.entry("forward"), ["forward", "ls"])
        self.assertEqual(self.entry("forward", pos=["address"]), ["forward", "address"])

    def test_device_inventory_and_stats(self) -> None:
        for name in ("status", "devices", "ps", "stats", "snapshot"):
            with self.subTest(name=name):
                self.assertEqual(self.entry(name)[0], name)

    def test_frames_and_tree(self) -> None:
        argv = self.entry("screenshot", pos=["out/shot.png"], scale="2")
        self.assertEqual(argv[:2], ["screenshot", "--scale=2"])
        self.assertEqual(Path(argv[-1]).name, "shot.png")
        self.assertEqual(self.entry("ui-tree", diff=True), ["ui-tree", "--diff"])

    def test_ocr_match_and_gestures(self) -> None:
        self.assertEqual(
            self.entry("tap-text", text="Continue"),
            ["tap", "--ocr-only", "--text=Continue"],
        )
        self.assertIn("--text=Continue", self.entry("ocr", text="Continue"))
        self.assertEqual(self.entry("find", pos=["Continue"])[-1], "Continue")
        self.assertEqual(self.entry("pinch", pos=[1, 2, 40, 50])[0], "pinch")
        self.assertTrue(
            self.entry("multitouch", pos=["input/touches.json"])[-1].endswith(
                "/input/touches.json"
            )
        )
        drag = self.entry("swipe", pos=[1, 2, 30, 40, 300], hold="500ms", after="1s")
        self.assertTrue({"--hold=500ms", "--after=1s"} <= set(drag), drag)
        double = self.entry("tap", pos=[30, 40], count=2)
        self.assertIn("--count=2", double)

    def test_basic_actions_accept_their_declared_options(self) -> None:
        for name, opts in {
            "tap": {"pos": [1, 2], "flags": {"expect-visible": ["Page"]}},
            "tap-label": {"pos": ["Page"], "flags": {"index": 1}},
            "type": {"pos": ["hello"], "flags": {"replace": True}},
            "swipe": {"pos": [1, 2, 3, 4, 5], "flags": {}},
            "key": {"pos": ["return"], "flags": {"timeline": "0:down,50:up"}},
            "back": {"pos": [], "flags": {"no-wait": True}},
            "rotate": {"pos": ["portrait"], "flags": {"wait": 2}},
            "appearance": {"pos": ["dark"], "flags": {"wait": 1}},
        }.items():
            with self.subTest(name=name):
                result, proxy, _ = self.execute(name, opts, scope="drive")
                self.assertTrue(result["ok"], result)
                self.assertEqual(proxy.call_args.args[0][3], name)

    def test_wait_assertions_and_batch(self) -> None:
        self.assertEqual(
            self.entry("wait", **{"for": ["file", "input/ready"]})[-2], "file"
        )
        self.assertIn("--gone", self.entry("wait-for", pos=["Loading"], gone=True))
        self.assertEqual(self.entry("wait-stable", pos=[300])[-1], "300")
        self.assertIn("--visible=Page", self.entry("expect", visible=["Page"]))

    def test_recording_operations(self) -> None:
        self.assertIn(
            "--max-mb=20",
            self.entry("record", "admin", ["out/movie"], **{"max-mb": 20}),
        )
        self.assertIn("--video", self.entry("take", "admin", ["out/take"], video=True))
        self.assertEqual(
            self.entry("motion", pos=["stutter", "input/motion"])[0], "motion"
        )

    def test_reports_history_and_logs(self) -> None:
        for name in ("report", "doctor", "gc-plan", "run-show", "run-list", "logs"):
            with self.subTest(name=name):
                self.assertTrue(self.entry(name, "admin"))
        self.assertIn("--run=last", self.entry("logs", **{"run": "last"}))

    def test_flows_tests_and_manual(self) -> None:
        for name, pos in (
            ("test", ["input/tests.xctestrun"]),
            ("help", ["up"]),
            ("first-hour", []),
            ("skill", []),
        ):
            with self.subTest(name=name):
                self.assertTrue(self.entry(name, "admin", pos))

    def test_scope_paths_projection_and_recovery(self) -> None:
        for name, options, expected in (
            ("add", {"pos": ["input/My.app"]}, "scope"),
            ("up", {"flags": {"from": "d3"}}, "scope"),
            ("up", {"flags": {"device": "d3"}}, "usage"),
            ("up", {"pos": ["../../Fixture.app"]}, "usage"),
            ("up", {"pos": ["--force"]}, "usage"),
            ("push-file", {"pos": ["Fixture", "../escape"]}, "scope"),
            ("cli", {"pos": ["exec"]}, "usage"),
        ):
            with self.subTest(name=name):
                result, cli, broker = self.execute(name, options, scope="drive")
                self.assertEqual(result["error"], expected, result)
                cli.assert_not_called()
                self.assertIsNone(broker.first_failure)
        result, _, broker = self.execute(
            "status",
            reply={
                "ok": True,
                "state": "ready",
                "device": "d2",
                "secret": "not-for-broker",
                "detail": "token=injected https://example.test/private",
                "path": "/srv/private",
            },
        )
        text = json.dumps([result, broker.trace])
        for private in ("not-for-broker", "injected", "example.test", "/srv/private"):
            self.assertNotIn(private, text)
        self.assertEqual(result["device"], "d2")
        with self.assertRaises(auth.Refused):
            verbs.translate("status", {}, self.root, self.token("drive"), "d3")

    def test_manifest_scope_for_every_shared_public_verb(self) -> None:
        for name, spec in verbs.routes().items():
            if spec["cli"] == [name] and name in auth.VERBS:
                self.assertEqual(
                    spec["scope"], json.loads(json.dumps(auth.VERBS[name][0])), name
                )
