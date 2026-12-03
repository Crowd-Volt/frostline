"""A laptop's `frostline mcp` runs Code Mode on the box: no value a script chooses opens a box file outside the caller's
own area (REVIEW-1685 finding 2)."""

import json
import os
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import frostline_client_main as client  # noqa: E402
import frostline_overlay as overlay  # noqa: E402
import frostline_run as run  # noqa: E402
import frostline_run_policy as policy  # noqa: E402
import frostline_run_verbs as verbs  # noqa: E402

PATH_KINDS = ("PI", "PO", "PO-", "A", "APP")
OUTSIDE = (
    "/etc/passwd",
    "/home/alice/.ssh/id_ed25519",
    "~/.ssh/id_ed25519",
    "../../.ssh/id_ed25519",
    "out/../../x",
    "link/secret",
    "out/link/secret",
)


class BrokerPaths(unittest.TestCase):
    def setUp(self) -> None:
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root, secrets = base / "area", base / "secrets"
        for folder in (secrets, self.root / "out" / ".artifacts-workspace"):
            folder.mkdir(parents=True)
        (secrets / "secret").write_text("key")
        (self.root / "link").symlink_to(secrets)
        for name in (p.name for p in (self.root / "out").iterdir()):
            (self.root / "out" / name / "link").symlink_to(secrets)

    def slots(self) -> Iterator[tuple[str, str]]:
        for name, route in verbs.routes().items():
            kinds = [
                *route["pos"],
                *route["flags"].values(),
                *route.get("admin_flags", {}).values(),
            ]
            if route.get("outputs_on"):
                kinds.append("PO")
            for kind in {k.rstrip("+") for k in kinds} & set(PATH_KINDS):
                yield name, kind
            if "COND" in kinds:
                yield name, "PI"  # wait --for file PATH

    def test_every_path_kind_of_every_route_stays_in_the_area(self) -> None:
        checked = list(self.slots())
        self.assertIn(("state-push", "PI"), checked)
        self.assertIn(("test-flow", "PI"), checked)
        for name, kind in checked:
            for value in OUTSIDE:
                with self.subTest(verb=name, kind=kind, value=value):
                    try:
                        got = verbs.value_for(
                            kind, verbs.caller_path(kind, value), self.root
                        )
                    except ValueError:
                        continue
                    if kind in ("A", "APP") and policy.APPNAME.fullmatch(got):
                        # an app's name, not a path: it cannot be absolute or climb, and a piped session's folder
                        # (its working directory) is new and empty
                        self.assertFalse(
                            Path(got).is_absolute()
                            or ".." in Path(got).parts
                            or got.startswith("~")
                        )
                        continue
                    self.assertTrue(Path(got).resolve().is_relative_to(self.root), got)
                    self.assertEqual(str(Path(got).resolve()), got)

    def test_push_file_never_reads_the_members_home(self) -> None:
        _, argv = verbs.translate(
            "state-push",
            {"pos": ["Demo", "/home/alice/.ssh/id_ed25519"]},
            self.root,
            None,
            "d1",
        )
        self.assertTrue(Path(argv[-1]).is_relative_to(self.root), argv)


class FlowReferences(unittest.TestCase):
    def test_a_file_reference_is_refused_wherever_it_hides(self) -> None:
        head = "appId: a.b\n---\n"
        for flow in (
            head + "- runFlow: /home/alice/x.yaml\n",
            head + "- runFlow:\n    file: ../x.yaml\n",
            head + "- retry:\n    file: ${PATH}\n",
            head + "- runFlow: {commands: [{runFlow: x.yaml}]}\n",
            "appId: a.b\nonFlowStart:\n  - runFlow: x.yaml\n---\n- back\n",
            head + '- "run\\u0046low": x.yaml\n',
            head + "- runFlow: !!pairs [file: /home/alice/x.yaml]\n",
            head + "- runFlow: [[file, /home/alice/x.yaml]]\n",
            head + "- runFlow: {<<: {file: x.yaml}}\n",
            head + "- &a {runFlow: {commands: [*a]}}\n- runFlow: {file: x.yaml}\n",
            "- runFlow: [unclosed\n",
        ):
            with self.subTest(flow=flow):
                self.assertIsNotNone(policy.piped_flow_refusal(flow))

    def test_inline_commands_stay(self) -> None:
        flow = (
            "appId: a.b\n---\n- tapOn: file\n- runFlow:\n    when: {visible: x}\n    commands:\n      - back\n"
            "- retry: {maxRetries: 1, commands: [back]}\n- takeScreenshot: shot\n"
        )
        self.assertIsNone(policy.piped_flow_refusal(flow))
        self.assertIsNone(
            policy.piped_flow_refusal(
                "appId: a.b\n---\n- &a {runFlow: {commands: [*a]}}\n"
            )
        )

    def run_flow(self, piped: bool) -> tuple[list[tuple[str, str]], bool]:
        failures: list[tuple[str, str]] = []

        def fail(error: str, message: str) -> int:
            failures.append((error, message))
            return 2

        env = {policy.PIPE_ENV: "id"} if piped else {}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch(
                "frostline_run.run_capped",
                return_value=(json.dumps({"ok": True}).encode(), 0, None),
            ) as ran,
            mock.patch("builtins.print"),
        ):
            if not piped:
                os.environ.pop(policy.PIPE_ENV, None)
            client.flow_text_as_caller(
                "appId: a.b\n---\n- runFlow: /etc/x.yaml\n",
                "c.yaml",
                "d1",
                None,
                30,
                None,
                True,
                fail,
            )
        return failures, ran.called

    def test_flow_text_in_a_pipe_runs_nothing_that_names_a_file(self) -> None:
        failures, ran = self.run_flow(piped=True)
        self.assertFalse(ran)
        self.assertEqual([error for error, _ in failures], ["usage"])
        self.assertIn("runFlow cannot open a file", failures[0][1])
        failures, ran = self.run_flow(
            piped=False
        )  # the member's own `frostline run` keeps subflows
        self.assertEqual((failures, ran), ([], True))

    def test_a_flow_the_script_names_is_read_for_file_references_too(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        flow = Path(verbs.artifact_path(root, "flows/check.yaml"))
        flow.parent.mkdir(parents=True)
        flow.write_text("appId: a.b\n---\n- runFlow: /etc/x.yaml\n")
        ran = mock.Mock(return_value={"ok": True})
        request = {
            "op": "device",
            "args": {"path": "test.flow", "options": {"file": "flows/check.yaml"}},
        }
        with (
            mock.patch.object(run, "artifact_root", return_value=root),
            mock.patch.dict(os.environ, {policy.PIPE_ENV: "id"}),
        ):
            broker = run.Broker(ran, run_id="r", device="d1", journal=False)
            reply = broker.handle(request)
        self.assertFalse(reply["ok"], reply)
        self.assertIn("runFlow cannot open a file", json.dumps(reply))
        ran.assert_not_called()

    def test_a_piped_session_never_gets_the_dev_overlay(self) -> None:
        self.assertIn(policy.PIPE_ENV, overlay.ROUTE_ENV)


if __name__ == "__main__":
    unittest.main()
