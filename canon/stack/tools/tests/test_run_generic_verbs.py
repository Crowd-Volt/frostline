"""Contract tests for the manifest-driven device surface."""

import contextlib
import json
import os
import tempfile
import unittest
from collections.abc import Generator, Sequence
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

    pinned = True  # the fixture token is pinned to d2; unpinned() lifts it for what serve refuses a pinned token

    def token(self, scope: str) -> dict[str, Any]:
        devices = ["d2"] if self.pinned else []
        return {
            "scopes": [scope],
            "devices": devices,
            "name": "verbs",
            "hash": "d" * 64,
        }

    @contextlib.contextmanager
    def unpinned(self) -> Generator[None]:
        self.pinned = False
        try:
            yield
        finally:
            self.pinned = True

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
            elif name in ("record",) and options and options.get("pos"):
                target = verbs.workspace(auth.area(self.token(scope))) / Path(
                    options["pos"][0]
                ).relative_to("out")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"fixture")
            # found_by: a run show of the device's own last run (an agent's run list reads it first: agent_runs)
            return reply or {
                "ok": True,
                "state": "ready",
                "processes": [],
                "found_by": "this device's last session",
            }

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
                    "state-push", {"pos": ["Demo", "out/a", value]}, scope="install"
                )
                self.assertEqual(result["error"], "usage", result)
                cli.assert_not_called()
        result, cli, _ = self.execute(
            "state-push", {"pos": ["Demo", "out/a", "docs/x"]}, scope="install"
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(cli.call_args.args[0][3:6], ["state", "push", "Demo"])
        self.assertEqual(cli.call_args.args[0][-1], "docs/x")

    def test_device_location_takes_a_route_of_100_points_and_a_southern_point(
        self,
    ) -> None:
        """REV-location F1: a route is text, not a short word; a negative latitude is not read as an option"""
        points = " ".join(
            f"{-33.8 - i / 1000:.6f},{151.2 + i / 1000:.6f}" for i in range(100)
        )
        argv = self.entry("device-location", "drive", ["route", points], speed=15)
        self.assertEqual(
            argv, ["device", "location", "--speed=15", "--", "route", points]
        )
        argv = self.entry("device-location", "drive", ["set", "-33.8688,151.2093"])
        self.assertEqual(argv, ["device", "location", "--", "set", "-33.8688,151.2093"])

    def test_catalog_and_artifact_install(self) -> None:
        add = self.entry("app-add", "install", ["input/My.app"], name="Wallet")
        self.assertEqual(add[:2], ["app", "add"])
        self.assertTrue(add[2].endswith("/input/My.app"))
        self.assertIn("--name=Wallet", add)
        push = self.entry(
            "state-push", "install", ["Wallet", "input/proof.txt", "proof.txt"]
        )
        self.assertEqual(push[:2], ["state", "push"])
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
        with (
            self.unpinned()
        ):  # serve refuses --from and --take-over-data to a pinned token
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
        with self.unpinned():  # serve refuses down --all to a pinned token
            self.assertIn("--all", self.entry("down-all", "admin"))
        result, cli, _ = self.execute("down-all", {"flags": {}}, scope="admin")
        self.assertEqual(result, {"ok": False, "error": "scope"})
        cli.assert_not_called()

    def test_device_inventory_and_stats(self) -> None:
        self.assertEqual(self.entry("status")[0], "status")
        self.assertEqual(
            self.entry("device-list", all=True), ["device", "list", "--all"]
        )

    def test_frames_and_tree(self) -> None:
        self.assertEqual(
            self.entry("look", raw=True), ["look", "--raw", "--broker-frame"]
        )
        self.assertEqual(
            self.entry("look", only="buttons"),
            ["look", "--only=buttons", "--broker-frame"],
        )

    def test_ocr_match_and_gestures(self) -> None:
        self.assertEqual(
            self.entry("tap", text="Continue"),
            ["tap", "--text=Continue"],
        )
        self.assertEqual(self.entry("wait", pos=["Continue"])[-1], "Continue")
        self.assertEqual(
            self.entry("gesture-pinch", pos=[1, 2, "1.5"])[:2], ["gesture", "pinch"]
        )
        self.assertTrue(
            self.entry("gesture-multitouch", pos=["input/touches.json"])[-1].endswith(
                "/input/touches.json"
            )
        )
        drag = self.entry("swipe", pos=[1, 2, 30, 40, 300], hold_ms=500, after="1s")
        self.assertTrue({"--hold-ms=500", "--after=1s"} <= set(drag), drag)
        double = self.entry("tap", pos=[30, 40], count=2)
        self.assertIn("--count=2", double)

    def test_basic_actions_accept_their_declared_options(self) -> None:
        for name, opts in {
            "tap": {"pos": [1, 2], "flags": {"expect-visible": ["Page"]}},
            "type": {"pos": ["hello"], "flags": {"clear": True}},
            "swipe": {"pos": [1, 2, 3, 4, 5], "flags": {}},
            "key": {"pos": ["return"], "flags": {"timeline": "0:down,50:up"}},
            "device-rotate": {"pos": ["portrait"], "flags": {}},
            "device-appearance": {"pos": ["dark"], "flags": {"wait": 1}},
        }.items():
            with self.subTest(name=name):
                result, proxy, _ = self.execute(name, opts, scope="drive")
                self.assertTrue(result["ok"], result)
                words = name.split("-") if name.startswith("device-") else [name]
                self.assertEqual(proxy.call_args.args[0][3 : 3 + len(words)], words)
        result, proxy, _ = self.execute(
            "tap", {"pos": ["Page"], "flags": {"index": 1}}, scope="drive"
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(proxy.call_args.args[0][3:], ["tap", "--index=1", "Page"])

    def test_a_wait_condition_a_token_may_not_use_never_reaches_the_cli_in_any_spelling(
        self,
    ) -> None:
        """the broker's route, for a pinned token and an unpinned member: run-done and file are refused whatever the
        spelling (an alias or `cond:arg` is no declared condition of the route: refused as usage before any reading).
        main's route refuses these too: this shows they cannot be reached, test_wait_condition_reading catches a revert"""
        cases = [
            (True, ["run-done", "r1"], "scope"),
            (True, ["job", "r1"], "usage"),
            (True, ["run:r1"], "usage"),
            (True, ["file", "input/ready"], "scope"),
            (True, ["file:/x"], "usage"),
            (False, ["file", "input/ready"], "scope"),
            (False, ["file:/x"], "usage"),
            (False, ["job", "r1"], "usage"),
        ]
        for pinned, cond, error in cases:
            with self.subTest(pinned=pinned, cond=cond):
                self.pinned = pinned
                try:
                    result, cli, _ = self.execute(
                        "wait", {"flags": {"for": cond}}, scope="drive"
                    )
                finally:
                    self.pinned = True
                self.assertEqual(result.get("error"), error, result)
                cli.assert_not_called()
        self.assertEqual(
            self.entry("wait", **{"for": ["ready"]})[-2:], ["--for", "ready"]
        )

    def test_wait_assertions_and_batch(self) -> None:
        with self.unpinned():  # a file condition is for an unpinned admin only
            self.assertEqual(
                self.entry("wait", "admin", **{"for": ["file", "input/ready"]})[-2],
                "file",
            )
        argv = self.entry("wait", pos=["-x"], **{"for": ["ready"]})
        self.assertEqual(
            argv[-4:], ["--for", "ready", "--", "-x"]
        )  # options before `--`
        self.assertIn("--gone", self.entry("wait", pos=["Loading"], gone=True))
        self.assertEqual(
            self.entry("wait", still=True, ms=300)[-2:], ["--still", "--ms=300"]
        )
        self.assertIn("--visible=Page", self.entry("expect", visible=["Page"]))

    def test_recording_operations(self) -> None:
        self.assertIn(
            "--max-mb=20",
            self.entry("record", "admin", ["out/movie"], **{"max-mb": 20}),
        )
        self.assertIn(
            "--layers", self.entry("record", "admin", ["out/take"], layers=True)
        )

    def test_reports_history_and_logs(self) -> None:
        for name in ("gc-plan", "run-show", "run-list", "logs"):
            with self.subTest(name=name):
                self.assertTrue(self.entry(name, "admin"))
        for name in (
            "report",
            "doctor",
        ):  # serve refuses them a device-pinned token, admin or not
            with self.subTest(name=name):
                result, cli, _ = self.execute(name, {"flags": {}}, scope="admin")
                self.assertEqual(result, {"ok": False, "error": "scope"})
                cli.assert_not_called()
        with self.unpinned():  # serve refuses logs --run to a pinned token
            self.assertIn("--run=last", self.entry("logs", **{"run": "last"}))

    def test_flows_tests_and_manual(self) -> None:
        for name, pos in (
            ("test-xctest", ["input/tests.xctestrun"]),
            ("help", ["up"]),
            ("first-hour", []),
        ):
            with self.subTest(name=name):
                self.assertTrue(self.entry(name, "admin", pos))

    def test_scope_paths_projection_and_recovery(self) -> None:
        for name, options, expected in (
            ("app-add", {"pos": ["input/My.app"]}, "scope"),
            ("up", {"flags": {"from": "d3"}}, "scope"),
            ("up", {"flags": {"device": "d3"}}, "usage"),
            ("up", {"pos": ["../../Fixture.app"]}, "usage"),
            ("up", {"pos": ["--force"]}, "usage"),
            ("state-push", {"pos": ["Fixture", "../escape"]}, "scope"),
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

    def test_frame_is_admitted_alike_by_serve_and_code_mode(self) -> None:
        operations = json.loads(Path(verbs.code_mode.MANIFEST).read_text())[
            "operations"
        ]
        route = operations["frame"]["routes"]["frame"]
        self.assertNotIn("scope", route)
        for action in route["choices"][
            0
        ]:  # serve keys an action that differs by its full path
            served = operations["frame " + action]["guard"]["serve_scope"]
            self.assertEqual(verbs.routes()["frame"]["scope"], served, action)
        with self.assertRaises(auth.Refused):
            verbs.checked_route("frame", self.token("drive"), None)
        self.assertTrue(verbs.checked_route("frame", self.token("admin"), None))

    def test_manifest_scope_for_every_shared_public_verb(self) -> None:
        for name, spec in verbs.routes().items():
            if spec["cli"] == [name] and name in auth.VERBS:
                self.assertEqual(
                    spec["scope"], json.loads(json.dumps(auth.VERBS[name])), name
                )
