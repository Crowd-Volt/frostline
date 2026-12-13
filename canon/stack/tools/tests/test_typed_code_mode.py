"""Exercise catalog discovery, named arguments and the broker's existing policy gates."""

import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_run as run
import frostline_run_policy as run_policy
from frostline_commands import up, up_effects
from frostline_commands.host import Host
from test_flow_maestro import F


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
                run_policy, "room", side_effect=lambda *a, **k: contextlib.nullcontext()
            )
        )

    def broker(
        self, scope: str, *, device: str = "d2", pinned: bool = True
    ) -> run.Broker:
        return run.Broker(
            self.cli,
            run_id="typed",
            device=device,
            journal=False,
            token_policy={
                "scopes": [scope],
                "devices": ["d2"] if pinned else [],
                "name": "fixture",
                "hash": "f" * 64,
            },
        )

    @staticmethod
    def call(broker: run.Broker, path: str, **options: object) -> dict:
        return broker.handle(
            {"op": "device", "args": {"path": path, "options": options}}
        )

    def test_net_status_reads_the_selected_device_only(self) -> None:
        self.cli.return_value = {
            "ok": True,
            "forwards": [{"id": "8081"}],
            "address": "127.100.0.1",
        }
        reply = self.call(self.broker("drive"), "net.status")
        self.assertEqual(reply["forwards"], [{"id": "8081"}])
        self.assertEqual(self.cli.call_args.args[0][-2:], ["net", "status"])
        self.cli.reset_mock()
        self.assertFalse(self.call(self.broker("install"), "net.status")["ok"])
        self.cli.assert_not_called()

    def test_a_member_drives_flow_net_probe_autopsy_and_state_list_on_their_own_device(
        self,
    ) -> None:
        """The CLI's flow, net probe, autopsy and snapshot list are for the drive scope; Code Mode matches them, and a token
        without it is refused with what it needs, what it holds and the command that would work."""
        self.cli.return_value = {"ok": True, "redacted": True}
        for path, options in (
            ("autopsy", {}),
            ("net.probe", {"url": "https://example.test"}),
            ("state.list", {}),
            ("net.status", {}),
        ):
            with self.subTest(path=path):
                self.cli.reset_mock()
                reply = self.call(self.broker("drive"), path, **options)
                self.assertTrue(reply["ok"], reply)
                self.cli.assert_called_once()
                self.cli.reset_mock()
                denied = self.call(self.broker("install"), path, **options)
                self.assertEqual(denied["error"], "scope", denied)
                self.assertIn(
                    "requires drive permission. This token holds install.",
                    denied["message"],
                )
                self.assertIn("--scope install,drive", denied["next"])
                self.assertNotIn("box admin", denied["next"])
                self.cli.assert_not_called()

    def test_a_scope_refusal_comes_before_a_bad_argument(self) -> None:
        """flow without drive and with an absolute path says the scope, not "flow takes a staged Maestro YAML file"."""
        denied = self.call(self.broker("install"), "test.flow", file="/tmp/x.yaml")
        self.assertEqual(denied["error"], "scope", denied)
        self.assertIn("flow requires drive permission", denied["message"])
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

    def test_running_up_uses_bundle_identity_and_keeps_the_running_variant(
        self,
    ) -> None:
        session = {
            "id": "judge-run",
            "state": "ready",
            "app": {"app_name": "Pantry Fixed", "bundle_id": "example.Pantry"},
        }
        start = mock.Mock(return_value={"ok": True, "state": "ready"})
        parser = F.parser()
        host = Host(
            {
                "IN_RUN": True,
                "DEVICE": "d2",
                "read_session": lambda: session,
                "supervisor_alive": lambda _: True,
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
                "admin",
                {"hz": 60},
                ["frame", "--hz=60", "freeze"],
            ),
            (
                "frame.step",
                "admin",
                {"count": 2},
                ["frame", "step", "2"],
            ),
            ("frame.resume", "admin", {}, ["frame", "resume"]),
            ("frame.status", "admin", {}, ["frame", "status"]),
            (
                "net.probe",
                "drive",
                {"url": "https://example.test"},
                ["net", "probe", "https://example.test"],
            ),
            (
                "state.save",
                "admin",
                {"name": "one", "app": "Demo", "replace": True},
                ["state", "save", "--app=Demo", "--replace", "one"],
            ),
            ("state.restore", "admin", {"name": "one"}, ["state", "restore", "one"]),
            ("state.list", "drive", {}, ["state", "list"]),
            ("state.rm", "admin", {"name": "one"}, ["state", "rm", "one"]),
            (
                "state.clear",
                "install",
                {"app": "Demo"},
                ["state", "clear", "Demo"],
            ),
            (
                "state.push",
                "install",
                {"app": "Demo", "source": "input/a"},
                ["state", "push", "Demo", str(self.root / "input/a")],
            ),
            (
                "device.rotate",
                "drive",
                {"orientation": "portrait"},
                ["device", "rotate", "portrait"],
            ),
            (
                "device.appearance",
                "drive",
                {"style": "dark"},
                ["device", "appearance", "dark"],
            ),
            (
                "device.openUrl",
                "drive",
                {"url": "demo:settings"},
                ["device", "open-url", "demo:settings"],
            ),
            ("device.list", "drive", {}, ["device", "list"]),
            ("device.list", "drive", {"all": True}, ["device", "list", "--all"]),
            (
                "test.xctest",
                "admin",
                {"project": "input/Demo", "timeout": 30},
                ["test", "xctest", "--deadline=30", str(self.root / "input/Demo")],
            ),
            (
                "test.flow",
                "drive",
                {"file": "input/check.yaml"},
                [
                    "test",
                    "flow",
                    "--output=" + str(self.root / "out/.code/_none/typed-1"),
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
                    "state.push",
                    "test.flow",
                    "test.xctest",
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
        for path in (
            "net.record",
            "net.replay",
        ):  # deleted: no kit serves a network tape
            for scope in ("drive", "admin"):
                self.assertEqual(
                    self.call(self.broker(scope), path, name="fixture")["error"],
                    "usage",
                )
        with mock.patch.object(run_policy, "area", return_value=self.root):
            self.assertEqual(
                self.call(self.broker("drive"), "artifacts.list")["artifacts"], []
            )
        self.cli.assert_not_called()

    def test_box_reads_are_methods_with_their_cli_scope(self) -> None:
        """the reads a person runs on their box (codemode-parity A1): (path, a scope that may, one that may not, options, CLI)"""
        cases = (
            ("app.list", "install", None, {}, ["app", "list"]),
            ("device.types", "drive", "install", {}, ["device", "types"]),
            ("version", "drive", None, {}, ["version"]),
            ("doctor", "drive", "install", {}, ["doctor"]),
            (
                "doctor",
                "drive",
                "install",
                {"requires": "push,keychain"},
                ["doctor", "--requires=push,keychain"],
            ),
            (
                "frame.stats",
                "drive",
                "install",
                {"seconds": 2},
                ["frame", "stats", "--seconds=2"],
            ),
            (
                "run.list",
                "drive",
                "install",
                {"limit": 5},
                ["run", "list", "--limit=5"],
            ),
        )
        for path, may, may_not, options, expected in cases:
            with self.subTest(path=path, options=options):
                self.cli.reset_mock()
                reply = self.call(self.broker(may, pinned=False), path, **options)
                self.assertTrue(reply["ok"], reply)
                argv = self.cli.call_args.args[0]
                self.assertEqual(argv[:3], ["--json", "--device", "d2"])
                self.assertEqual(
                    [word for word in argv[3:] if not word.startswith("--limit=")],
                    [word for word in expected if not word.startswith("--limit=")],
                )
                F.parser().parse_args(argv[3:])
                if may_not:
                    self.cli.reset_mock()
                    denied = self.call(
                        self.broker(may_not, pinned=False), path, **options
                    )
                    self.assertEqual(denied["error"], "scope", denied)
                    self.cli.assert_not_called()
        member = run.Broker(
            self.cli, run_id="typed", device="d2", journal=False
        )  # a run with no token: its own session's last run, never a named one (SEC-2780 R1, test_agent_runs)
        self.cli.return_value = {"ok": True, "found_by": "this device's last session"}
        self.assertTrue(self.call(member, "run.show")["ok"])
        self.assertEqual(
            self.cli.call_args.args[0], ["--json", "--device", "d2", "run", "show"]
        )
        self.assertEqual(
            self.call(member, "run.show", name="last")["error"], "permission"
        )
        with mock.patch.object(run_policy, "run_cli", return_value=(1, b"", b"")):
            mine = self.call(
                self.broker("drive"), "run.show", name="last"
            )  # a token reads only its own device's runs: none here
        self.assertEqual(mine["error"], "not-found", mine)
        bad = self.call(self.broker("drive"), "frame.stats", seconds="5s")
        self.assertEqual(bad["error"], "usage", bad)
        self.assertIn("d.frame.stats(options?: { seconds?: number })", bad["message"])

    def test_a_direct_method_takes_its_catalog_options_with_their_scope(self) -> None:
        """codemode-parity A2: d.up's launch options reach the CLI for a drive token; an admin-only one is refused, as serve refuses it"""
        reply = self.call(
            self.broker("drive"),
            "up",
            app="demo",
            deviceType="iphone-16",
            timezone="Asia/Kathmandu",
            appArgs=["-Flag"],
        )
        self.assertTrue(reply["ok"], reply)
        argv = self.cli.call_args.args[0][3:]
        self.assertEqual(
            argv,
            [
                "up",
                "--device-type=iphone-16",
                "--timezone=Asia/Kathmandu",
                "--app-arg=-Flag",
                "demo",
            ],
        )
        F.parser().parse_args(argv)
        self.cli.reset_mock()
        denied = self.call(
            self.broker("drive"), "up", app="demo", **{"from": "snapshot"}
        )
        self.assertEqual(denied["error"], "scope", denied)
        self.cli.assert_not_called()
        secret = self.call(self.broker("drive"), "up", app="demo", secrets="vault.json")
        self.assertEqual(secret["error"], "usage", secret)
        self.assertIn(
            "d.up refused secrets (CLI only: secret values must never pass through agent-written code",
            secret["message"],
        )
        bad = self.call(self.broker("drive"), "down", timeout="soon")
        self.assertEqual(bad["error"], "usage", bad)
        self.assertIn(
            "d.down(options: { wait?: boolean; timeout?: number })", bad["message"]
        )
        self.cli.assert_not_called()

    def test_an_action_names_the_conditions_it_checks(self) -> None:
        reply = self.call(
            self.broker("drive"), "type", text="hi", expect={"gone": "Sign in"}
        )
        self.assertEqual(reply["error"], "usage", reply)
        self.assertIn(
            "type takes expect {visible, timeout}; for gone call d.expect({gone}) after it",
            reply["message"],
        )
        self.cli.assert_not_called()

    def test_app_remove_and_report_take_their_cli_scope_and_the_callers_area(
        self,
    ) -> None:
        """codemode-parity B1: d.app.remove names an added app only; d.report writes into the caller's out/"""
        reply = self.call(self.broker("install"), "app.remove", name="demo")
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(self.cli.call_args.args[0][3:], ["app", "remove", "demo"])
        self.cli.reset_mock()
        for path, scope, options in (
            ("app.remove", "drive", {"name": "demo"}),
            ("report", "observe", {}),
        ):
            denied = self.call(self.broker(scope), path, **options)
            self.assertEqual(denied["error"], "scope", denied)
        for name in (
            "../other/demo",
            "input/apps/Demo.app",
        ):  # never a file of the caller's area
            path = self.call(self.broker("install"), "app.remove", name=name)
            self.assertEqual(path["error"], "usage", path)
        self.cli.assert_not_called()
        # a name is passed as written, never as a file of the caller's area
        self.assertTrue(
            self.call(self.broker("install"), "app.remove", name="out/demo.app")["ok"]
        )
        self.assertEqual(
            self.cli.call_args.args[0][3:], ["app", "remove", "out/demo.app"]
        )
        self.cli.reset_mock()
        for flag in ("out", "run", "redact"):
            # each is CLI only, and the refusal says why (the broker picks out/, custody keeps a run to its session)
            denied = self.call(
                self.broker("drive", pinned=False), "report", **{flag: "x"}
            )
            self.assertEqual(denied["error"], "usage", denied)
            self.assertIn("CLI only: ", denied["message"], denied)
        for path in ("report", "doctor", "device.types"):
            # serve refuses these for any device-pinned token: they reach past its device
            for scope in ("drive", "admin"):
                denied = self.call(self.broker(scope), path)
                self.assertEqual(denied["error"], "scope", denied)
                self.assertIn("pinned to a device", denied["message"], denied)
        self.cli.assert_not_called()

        def bundle(argv: list[str], *_: object, **__: object) -> dict:
            out = Path(next(word for word in argv if word.startswith("--out="))[6:])
            out.mkdir(parents=True)
            (out / "report.tar.gz").write_bytes(b"bundle")
            return {
                "ok": True,
                "session": "s1",
                "size_mb": 0.01,
                "screenshots": 2,
                "ips": 0,
                "summary": [f"  bundle   {out}/report.tar.gz"],
            }

        self.cli.side_effect = bundle
        reply = self.call(
            self.broker("drive", pinned=False), "report", maxMb=10, shots=2
        )
        self.assertTrue(reply["ok"], reply)
        self.assertNotIn(
            str(self.root.resolve()), json.dumps(reply), reply
        )  # SEC-2780 F2: no host path in the reply
        self.assertEqual(reply["artifact"]["kind"], "report", reply)
        argv = self.cli.call_args.args[0][3:]
        self.assertEqual(argv[:3], ["report", "--max-mb=10", "--shots=2"])
        self.assertTrue(argv[3].startswith("--out=" + str(self.root.resolve())), argv)
        F.parser().parse_args(argv)

    def test_a_run_makes_at_most_64_probes_with_contains(self) -> None:
        """SEC-2758 O5: each contains probe answers one bit of a page; a run has 64, and a probe without contains is not counted"""
        self.cli.return_value = {"ok": True, "status": 200, "contains_matched": False}
        broker = self.broker("drive")
        for n in range(run.MAX_CONTAINS_PROBES):
            reply = self.call(
                broker, "net.probe", url="https://e.test/", contains="ready"
            )
            self.assertTrue(reply["ok"], (n, reply))
        self.assertTrue(self.call(broker, "net.probe", url="https://e.test/")["ok"])
        self.cli.reset_mock()
        over = self.call(broker, "net.probe", url="https://e.test/", contains="ready")
        self.assertEqual(over["error"], "budget", over)
        self.assertIn("at most 64 net probe calls with contains", over["message"])
        self.cli.assert_not_called()
        self.assertEqual(run.MAX_CONTAINS_PROBES, 64)

    def test_serves_pinned_rules_hold_on_the_command_line(self) -> None:
        """SEC-2787: every serve_pinned flag and value of the catalog is refused to a device-pinned token, admin or not, on the
        words a script's call becomes, and admitted for the person; unprivileged values bind every token but an unpinned admin"""
        catalog = json.loads((Path(run.__file__).parent / "verbs.json").read_text())
        cases = []
        for verb, operation in catalog["operations"].items():
            rule = operation.get("guard", {}).get("serve_pinned") or {}
            words = verb.split()
            cases += [([*words, flag], True) for flag in rule.get("flags", ())]
            # a ruled value as a door writes it (the option, then the word), and any other spelling (`--for=start:x`), which
            # is refused to every token a rule binds: a member too when the option also has an unprivileged rule
            cases += [
                (
                    [*words, f"{flag}={start}:x"],
                    flag not in rule.get("unprivileged_values", {}),
                )
                for flag, starts in rule.get("values", {}).items()
                for start in starts
            ]
            cases += [
                ([*words, flag, start, "x"], True)
                for flag, starts in rule.get("values", {}).items()
                for start in starts
            ]
            cases += [
                ([*words, f"{flag}={start}:x"], False)
                for flag, starts in rule.get("unprivileged_values", {}).items()
                for start in starts
            ]
            for flag in [*rule.get("values", {}), *rule.get("unprivileged_values", {})]:
                self.assertIn(
                    (verb, flag),
                    run.VERBS.PINNED_VALUE_WORDS,
                    "a value rule with no words",
                )
        self.assertGreater(len(cases), 8)
        member, unpinned_admin = (
            {"scopes": ["drive"], "devices": []},
            {"scopes": ["admin"], "devices": []},
        )
        for argv, pinned_only in cases:
            with self.subTest(argv=argv):
                for scopes in (["drive"], ["admin"], ["admin", "drive"]):
                    self.assertTrue(
                        run.VERBS.pinned_refusal(
                            {"scopes": scopes, "devices": ["d2"]}, argv
                        ),
                        (scopes, argv),
                    )
                self.assertIsNone(run.VERBS.pinned_refusal(unpinned_admin, argv))
                self.assertEqual(
                    run.VERBS.pinned_refusal(member, argv) is None, pinned_only
                )
        # SEC-pinned F2: an abbreviation of a ruled flag (argparse would take it as the flag) is refused to every token, so the
        # rule never depends on the spelling; a flag spelled in full that the rule does not name passes
        ruled = [
            (verb.split(), flag)
            for verb, operation in catalog["operations"].items()
            for flag in [
                *(operation.get("guard", {}).get("serve_pinned") or {}).get(
                    "flags", ()
                ),
                *(operation.get("guard", {}).get("serve_pinned") or {}).get(
                    "values", {}
                ),
            ]
        ]
        self.assertIn((["up"], "--from"), ruled)
        for words, flag in ruled:
            for short in (flag[:-1], f"{flag[:-1]}=x"):
                with self.subTest(words=words, short=short):
                    for rec in (
                        member,
                        unpinned_admin,
                        {"scopes": ["drive"], "devices": ["d2"]},
                    ):
                        self.assertIn(
                            "in full",
                            run.VERBS.pinned_refusal(rec, [*words, short]) or "",
                            rec,
                        )
        for rec in (member, unpinned_admin):
            self.assertIsNone(
                run.VERBS.pinned_refusal(
                    rec, ["up", "--label=x", "--minutes=5", "demo"]
                )
            )
        # a pinned admin token's d.up({from}) never reaches the CLI, whatever its scopes say
        for scopes in (["admin"], ["admin", "drive"]):
            broker = run.Broker(
                self.cli,
                run_id="typed",
                device="d2",
                journal=False,
                token_policy={
                    "scopes": scopes,
                    "devices": ["d2"],
                    "name": "fixture",
                    "hash": "f" * 64,
                },
            )
            self.cli.reset_mock()
            refused = self.call(broker, "up", app="demo", **{"from": "snap"})
            self.assertEqual(refused["error"], "scope", refused)
            self.cli.assert_not_called()

    def test_doctor_findings_are_its_answer(self) -> None:
        """a machine check that found something answers ok with its checks: each failed one names its fix"""
        check = {
            "name": "disk",
            "status": "fail",
            "saw": "3 GB free",
            "fix": "frostline gc --dry-run",
        }
        self.cli.return_value = {
            "ok": False,
            "error": "device-failed",
            "message": "the doctor report has findings",
            "status": "fail",
            "checks": [check],
            "cmd": "doctor",
        }
        reply = self.call(self.broker("drive", pinned=False), "doctor")
        self.assertTrue(reply["ok"], reply)
        self.assertEqual((reply["status"], reply["checks"]), ("fail", [check]))
        self.cli.return_value = {
            "ok": False,
            "error": "unsupported",
            "mode": "requires",
            "cmd": "doctor",
            "message": "push is unsupported here",
            "unsupported": ["push"],
            "capabilities": [
                {"name": "push", "title": "Push", "status": "unsupported"}
            ],
        }
        refused = self.call(
            self.broker("drive", pinned=False), "doctor", requires="push"
        )
        self.assertEqual(
            (refused["ok"], refused["error"], refused["message"]),
            (False, "unsupported", "push is unsupported here"),
        )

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
        self.assertEqual(first, ["tap", "--hold-ms", "500", "--", "Go"])
        self.assertEqual(
            second,
            [
                "tap",
                "--expect-visible=Next",
                "--expect-timeout=2s",
                "--hold-ms",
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
            [
                "type",
                "--into=Name",
                "--submit=return",
                "--clear",
                "--",
                "hello",
            ],
        )
        self.assertTrue(
            self.call(broker, "key", name="return", settle=True)["ok"]
        )  # settle: true waits in the call
        self.assertEqual(self.cli.call_args.args[0][3:], ["key", "--settle", "return"])
        for gesture in (
            {"kind": "pinch", "center": {"x": 4, "y": 6}, "scale": 2},
            {
                "kind": "drag",
                "fromPoint": {"x": 4, "y": 6},
                "to": {"x": 40, "y": 60},
                "holdMs": 500,
            },
            {"kind": "multitouch", "planFile": "input/touches.json"},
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
            ("state.push", {"app": "Demo", "source": "../escape"}),
        ):
            with self.subTest(path=path, options=options):
                scope = "install" if path == "state.push" else "drive"
                result = self.call(self.broker(scope), path, **options)
                self.assertEqual(result["error"], "usage")
                self.assertEqual(result["accepted"], run.call_declaration(path))
        self.cli.assert_not_called()
        refused = self.call(self.broker("drive", device="d9"), "frame.step")
        self.assertEqual(refused["error"], "scope")
        self.cli.assert_not_called()

    def test_a_gesture_plan_is_an_object_and_plan_file_names_a_staged_file(
        self,
    ) -> None:
        broker = self.broker("drive")
        fingers = [[{"t": 0, "x": 4, "y": 6}, [300, 40, 60]]]
        for options, word in (
            ({"planFile": "input/touches.json"}, "input/touches.json"),
            ({"plan": {"fingers": fingers}}, "--plan-json={"),
            ({"plan": fingers}, "--plan-json=[[{"),
        ):
            with self.subTest(options=options):
                reply = self.call(broker, "gesture", kind="multitouch", **options)
                self.assertTrue(reply["ok"], reply)
                argv = " ".join(map(str, self.cli.call_args.args[0]))
                self.assertIn(word, argv)
        self.cli.reset_mock()
        for text in ("input/touches.json", json.dumps({"fingers": fingers})):
            with self.subTest(text=text):
                reply = self.call(broker, "gesture", kind="multitouch", plan=text)
                self.assertEqual(reply["error"], "usage", reply)
                said = reply["message"][:400]  # what the script is shown
                self.assertIn("planFile", said)
                self.assertIn("not JSON.stringify", said)
        for options in (
            {},
            {"plan": fingers, "planFile": "input/touches.json"},
            {"planFile": fingers},
            {"planFile": "../escape.json"},
        ):
            with self.subTest(options=options):
                reply = self.call(broker, "gesture", kind="multitouch", **options)
                self.assertEqual(reply["error"], "usage", reply)
        self.cli.assert_not_called()

    def test_catalog_methods_cannot_select_a_cli_only_route(self) -> None:
        for path in ("verb", "doubleTap", "net._broker", "setup", "snapshot"):
            result = self.call(self.broker("admin"), path)
            self.assertEqual(result["error"], "usage")
        self.cli.assert_not_called()
        self.room.assert_not_called()
