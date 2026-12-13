import contextlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))

import frostline_code_mode as code  # noqa: E402
import frostline_run as run  # noqa: E402

DECLARATIONS = (TOOLS / "fl.d.ts").read_text(encoding="utf-8")


class RunTypes(unittest.TestCase):
    def test_diagnostic_declarations_have_typed_arguments_and_replies(self) -> None:
        declaration = DECLARATIONS
        for call in (
            "openUrl(options: { url: string; wait?: number }): FrostlineOpenUrl",
            'probe(options: { url: string; timeout?: number; method?: "GET" | "HEAD"; contains?: string }): FrostlineProbe',
            'logs(options?: { source?: "js" | "native" | "app-stdout"; tail?: number; grep?: string; sinceLast?: boolean; all?: boolean; since?: number }): FrostlineLogs',
            "autopsy(): FrostlineAutopsy",
            "assert_clean(options?: { check_logs?: boolean; timeout?: number })",
        ):
            with self.subTest(call=call):
                self.assertIn(call, declaration)

    def test_checked_in_declaration_matches_broker_and_manifest(self):
        self.assertNotIn("verb", run.GUEST_OPS)
        for unwanted in (
            "FrostlineVerbs",
            "pos: [arg1",
            "tap-label",
            "ui-tree",
            "d." + "verb",
            "_supervise",
        ):
            self.assertNotIn(unwanted, DECLARATIONS)

    def test_the_net_namespace_is_probe_status_and_forward_whatever_the_kit_declares(
        self,
    ) -> None:
        net = DECLARATIONS.split("interface FrostlineNetNamespace {", 1)[1].split(
            "\n}", 1
        )[0]
        self.assertNotIn(
            "record(", net
        )  # d.record is the device's take; net.record (the network tape) is gone
        # the network tape (net.record, net.replay) is gone: no method of the catalog waits on a kit capability
        for capabilities in ((), ("network-tape",)):
            with mock.patch.object(
                code, "kit_capabilities", return_value=capabilities, create=True
            ):
                self.assertEqual(
                    [
                        x["path"]
                        for x in code.entries()
                        if x["path"].startswith("d.net.")
                    ],
                    ["d.net.probe", "d.net.status", "d.net.forward"],
                )

    def test_advanced_methods_remain_in_their_namespaces(self) -> None:
        docs = DECLARATIONS
        self.assertIn("// Advanced\n  /** Check whether the frame", docs)
        self.assertIn("// Advanced\n  /** Remove a named app-data snapshot", docs)


class TypeCheckHook(unittest.TestCase):
    """the broker's side of the pre-run type check: what it asks the front (go/codemode/typecheck) and what it does with the answer"""

    def front(self, reply: str) -> Path:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        front = Path(folder.name) / "front"
        front.write_text(
            f"#!/bin/sh\ncat > \"{folder.name}/request\"\nprintf %s '{reply}'\n"
        )
        front.chmod(0o755)
        return front

    def ask(
        self,
        script: str,
        front: Path,
        listed: dict | None = None,
        token_policy: dict | None = None,
    ) -> tuple[dict, dict, list]:
        calls: list = []

        def exec_cli(argv: list[str], run_id: str) -> dict:
            calls.append(argv)
            return listed or {"ok": False}

        with mock.patch.object(run, "SEARCH_FRONT", front):
            answer = run.type_check(script, "js", "mine", exec_cli, "r-1", token_policy)
        return answer, json.loads((front.parent / "request").read_text()), calls

    def test_the_devices_are_listed_only_for_a_script_that_names_one(self) -> None:
        front = self.front('{"reply": {}}')
        answer, request, calls = self.ask('d.tap("on")', front)
        self.assertEqual(
            (answer, calls, "devices" in request), ({"reply": {}}, [], False)
        )
        listed = {
            "ok": True,
            "devices": [
                {"device": "buyer"},
                {"device": "warm", "internal": True},
                {"device": None},
            ],
        }
        _, request, calls = self.ask('d.on ("buyer").tap("x")', front, listed)
        self.assertEqual(calls, [["device", "list"]])
        self.assertEqual(
            (request["devices"], request["device"], request["lang"]),
            (["buyer"], "mine", "js"),
        )
        _, request, _ = self.ask(
            'd.on("buyer").look()', front, {"ok": False, "error": "scope"}
        )
        self.assertNotIn(
            "devices", request
        )  # a list that cannot be read constrains nothing
        for script, asked in (
            ('d.all(["buyer"]).look()', True),
            ('d.all({devices: ["buyer"]})', True),
            ("d?.all ()", True),
            ("await Promise.all([1]); fl.all(d.look()); list.all()", False),
        ):
            with self.subTest(script=script):
                _, request, calls = self.ask(script, front, listed)
                self.assertEqual(("devices" in request, bool(calls)), (asked, asked))

    def test_a_check_that_cannot_be_made_never_blocks_the_run(self) -> None:
        for front in (
            self.front("not json"),
            self.front("[1]"),
            Path("/nonexistent/front"),
        ):
            with mock.patch.object(run, "SEARCH_FRONT", front):
                reply = run.type_check("d.look()", "js", None, lambda *_: {}, "r-1")[
                    "reply"
                ]
                self.assertEqual(reply["typecheck"], "unavailable")
                self.assertRegex(
                    reply["typecheck_reason"], r"^the broker could not ask: [A-Za-z]+$"
                )

    def run_checked(
        self, front: Path, locks: tuple, **run_args: object
    ) -> tuple[dict, list]:
        calls: list = []
        with (
            mock.patch.object(run, "SEARCH_FRONT", front),
            mock.patch.object(run.AUTH, "require_identity"),
            mock.patch.object(run.os, "access", return_value=True),
            mock.patch.object(run, "acquire_run_locks", return_value=locks),
        ):
            result = run.run_script(
                "d.tapp()",
                lambda *a: calls.append(a),
                device="mine",
                policy=(True, "enabled", "test"),
                **run_args,
            )
        return result, calls

    def test_a_refused_script_runs_nothing_and_gives_its_run_slot_back(self) -> None:
        refused = {
            "refused": {
                "error": "type",
                "message": "one",
                "next": "two",
                "typecheck": "refused",
                "diagnostics": [
                    {"line": 1, "column": 3, "code": "TS2551", "message": "no tapp"}
                ],
            }
        }
        slot, started = mock.Mock(), mock.Mock()
        result, calls = self.run_checked(
            self.front(json.dumps(refused)),
            (slot, None),
            journal=False,
            on_start=started,
        )
        self.assertEqual(
            (result["ok"], result["error"], result["calls"], calls),
            (False, "type", 0, []),
        )
        self.assertEqual(result["diagnostics"][0]["code"], "TS2551")
        slot.release.assert_called_once_with()
        started.assert_not_called()

    def test_a_run_the_cap_refuses_starts_no_checker(self) -> None:
        """SEC-2018 T2: the check runs under the run slot, so a burst starts no more checkers than it has runs"""
        front = self.front('{"reply": {}}')
        result, _ = self.run_checked(front, (None, ("ceiling", 2)), journal=False)
        self.assertEqual(result["error"], "busy")
        self.assertFalse((front.parent / "request").exists())

    def test_a_check_that_breaks_gives_the_run_slot_back(self) -> None:
        slot = mock.Mock()
        with (
            mock.patch.object(run, "type_check", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_checked(self.front("{}"), (slot, None), journal=False)
        slot.release.assert_called_once_with()

    def test_the_journal_says_why_a_run_went_unchecked(self) -> None:
        """SEC-2018 T3: the worker here is /bin/true, so the run itself fails; its journal row is the point"""
        front = self.front(
            '{"reply": {"typecheck": "unavailable", "typecheck_reason": "no Landlock"}}'
        )
        rows: list = []
        with (
            mock.patch.object(run, "append_journal", side_effect=rows.append),
            mock.patch.object(run, "scope_probe", return_value={"ok": True}),
            mock.patch.object(run, "kill_scope"),
            mock.patch.object(
                run, "_verified_goru", return_value=contextlib.nullcontext(0)
            ),
            mock.patch.object(run, "worker_argv", return_value=["/bin/true"]),
        ):
            result, _ = self.run_checked(front, (mock.Mock(), None))
        self.assertEqual(
            (result["typecheck"], result["typecheck_reason"]),
            ("unavailable", "no Landlock"),
        )
        self.assertEqual(
            [
                (row["typecheck"], row["typecheck_reason"])
                for row in rows
                if row["kind"] == "run"
            ],
            [("unavailable", "no Landlock")],
        )

    def test_a_pinned_token_is_checked_against_its_pin_alone(self) -> None:
        """SEC-2018 T1: d.device.list() shows a pinned token its own devices, and so does the check; no list is asked for"""
        front = self.front('{"reply": {}}')
        listed = {"ok": True, "devices": [{"device": "buyer"}, {"device": "pdev"}]}
        for policy, names, lists in (
            ({"scopes": ["drive"], "devices": ["pdev"]}, ["pdev"], 0),
            ({"scopes": ["drive"], "devices": []}, None, 0),
            ({"scopes": ["admin"], "devices": []}, ["buyer", "pdev"], 1),
            (None, ["buyer", "pdev"], 1),
        ):
            with self.subTest(policy=policy):
                _, request, calls = self.ask(
                    'd.on("buyer").look()', front, listed, policy
                )
                self.assertEqual((request.get("devices"), len(calls)), (names, lists))

    def test_a_pinned_tokens_search_in_a_script_names_its_pin_alone(self) -> None:
        """SEC-2018 T1: search() declares DeviceName from the same names"""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        front = Path(folder.name) / "front"
        front.write_text(
            f'#!/bin/sh\nprintf "%s\\n" "$#" "$3" >> "{folder.name}/asked"\n'
            'printf \'{"items":[{"signature":"on(name: DeviceName)"}],"remaining":0,"next":null}\'\n'
        )
        front.chmod(0o755)
        listed = {"ok": True, "devices": [{"device": "buyer"}, {"device": "pdev"}]}
        pinned = {
            "scopes": ["drive"],
            "devices": ["pdev"],
            "name": "x",
            "hash": "0" * 64,
            "uid": os.getuid(),
        }
        for policy, asked, lists in (
            (pinned, ["2", "", "3", '["pdev"]'], 0),
            (None, ["2", "", "3", '["buyer", "pdev"]'], 1),
            (dict(pinned, devices=[]), ["2", ""], 0),
        ):
            with self.subTest(policy=policy):
                (front.parent / "asked").unlink(missing_ok=True)
                cli = mock.Mock(return_value=listed)
                with mock.patch.object(run, "SEARCH_FRONT", front):
                    reply = run.Broker(
                        cli, run_id="r-1", journal=False, token_policy=policy
                    ).handle({"op": "search", "args": "on"})
                self.assertTrue(reply["ok"], reply)
                self.assertEqual(
                    (
                        (front.parent / "asked").read_text().split("\n")[:-1],
                        cli.call_count,
                    ),
                    (asked, lists),
                )

    def test_many_findings_give_way_to_the_budget(self) -> None:
        finding = {"line": 1, "column": 1, "code": "TS2339", "message": "x" * 400}
        capped = run.cap_result(
            {
                "ok": False,
                "diagnostics": [finding] * 20,
                "warnings": [finding] * 10,
                "stdout": "kept",
            },
            700,
        )
        self.assertEqual((len(capped["diagnostics"]), capped["warnings"]), (1, []))
        self.assertLessEqual(run.result_size(capped), 700)
