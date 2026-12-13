"""The broker judges `wait --for` only as a door writes it: every spelling the core would run as a ruled condition is refused."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import frostline_run_policy as auth
import frostline_run_verbs as verbs

# the core's verdict on each spelling (canon/go/domain/waitcond tests Parse against the same rows)
SPELLINGS = (
    Path(__file__).resolve().parents[3] / "go/domain/waitcond/testdata/spellings.json"
)

PINNED = {"scopes": ["drive"], "devices": ["d2"]}
PINNED_ADMIN = {"scopes": ["admin"], "devices": ["d2"]}
MEMBER = {"scopes": ["drive"], "devices": []}
ADMIN = {"scopes": ["admin"], "devices": []}


class WaitConditionReading(unittest.TestCase):
    def test_no_spelling_the_core_runs_as_a_ruled_condition_is_admitted(self) -> None:
        rows = json.loads(SPELLINGS.read_text())
        ruled = [r for r in rows if r["core"][0] in ("run-done", "file")]
        self.assertGreaterEqual(len(ruled), 20)
        for row in ruled:
            for argv in (
                ["wait", "--for", *row["words"]],
                ["wait", "--for=" + " ".join(row["words"])],
            ):
                with self.subTest(argv=argv):
                    for rec in (PINNED, PINNED_ADMIN):
                        self.assertIsNotNone(verbs.pinned_refusal(rec, argv), rec)
                    if row["core"][0] == "file":
                        self.assertIsNotNone(verbs.pinned_refusal(MEMBER, argv))
                    if row["core"][0] == "run-done" and argv[1] == "--for":
                        if row["words"][0] != "run-done":
                            with self.assertRaises(auth.Refused):
                                auth.run_names(argv)
                        else:  # the one spelling a door writes: its run is named, and checked
                            self.assertEqual(auth.run_names(argv), ([3], False))

    def test_a_pinned_rule_judges_the_words_a_door_writes(self) -> None:
        refused = [
            ["wait", "--for", "run-done", "r1"],
            ["wait", "--for", "job", "r1"],
            ["wait", "--for", "run:r1"],
            ["wait", "--for=run-done"],
            [
                "wait",
                "--for=ready",
            ],  # no door writes --for=VALUE: refused whatever the value
            [
                "wait",
                "--for",
                "ready",
                "--for",
                "job",
                "r1",
            ],  # every occurrence, not the last only
            ["wait", "--for", "run-done r1"],
            ["wait", "--for"],
            [
                "wait",
                "--for=job:r1",
                "ready",
            ],  # the core runs run-done r1: the next word is no value of --for=
        ]
        for argv in refused:
            with self.subTest(argv=argv):
                for rec in (PINNED, PINNED_ADMIN):
                    self.assertIn(
                        "pinned to a device", verbs.pinned_refusal(rec, argv) or "", rec
                    )
                self.assertIsNone(verbs.pinned_refusal(ADMIN, argv))
        for argv in (
            ["wait", "--for", "file", "/x"],
            ["wait", "--for", "file:/x"],
            ["wait", "--for=file"],
            [
                "wait",
                "--for=file:/x",
                "ready",
            ],  # the core waits on file /x, label ready
        ):
            with self.subTest(argv=argv):
                for rec in (PINNED, MEMBER):
                    self.assertIsNotNone(verbs.pinned_refusal(rec, argv), rec)
                self.assertIsNone(verbs.pinned_refusal(ADMIN, argv))
        for (
            argv
        ) in (  # after `--`: a ruled option or its abbreviation, whatever the value
            ["wait", "--", "--for", "job"],
            ["wait", "--", "-x", "--for", "run-done", "r1"],
            ["wait", "--", "-x", "--fo=file:/x"],
            ["wait", "--for", "ready", "--", "-x", "--f", "ready"],
        ):
            with self.subTest(argv=argv):
                for rec in (PINNED, PINNED_ADMIN, MEMBER):
                    self.assertIn(
                        "after --", verbs.pinned_refusal(rec, argv) or "", rec
                    )
                self.assertIsNone(verbs.pinned_refusal(ADMIN, argv))
        for argv in (
            ["wait", "--for", "ready"],
            ["wait", "Done", "--timeout", "5"],
            ["wait", "--for", "ready", "--", "-x"],
        ):
            with self.subTest(argv=argv):
                for rec in (PINNED, PINNED_ADMIN, MEMBER, ADMIN):
                    self.assertIsNone(verbs.pinned_refusal(rec, argv), rec)
        for rec in (PINNED, MEMBER):
            self.assertIn(
                "in full",
                verbs.pinned_refusal(rec, ["wait", "--fo", "job", "r1"]) or "",
            )

    def test_quiet_reads_no_run_or_file_and_every_token_may_wait_for_it(self) -> None:
        # docs/agent/AGENTS.md's `wait --for quiet [--hold S]`, reachable from Code Mode; the core's own word for it
        rows = json.loads(SPELLINGS.read_text())
        self.assertIn({"words": ["quiet"], "core": ["quiet", ""]}, rows)
        self.assertIsNone(auth.WAIT_CONDS["quiet"])
        for rec in (PINNED, PINNED_ADMIN, MEMBER, ADMIN):
            with self.subTest(rec=rec):
                argv = ["wait", "--for", "quiet", "--hold", "3"]
                self.assertIsNone(verbs.pinned_refusal(rec, argv))
                self.assertEqual(auth.run_names(argv), ([], False))

    def test_a_member_is_told_its_own_reason(self) -> None:
        # a member's token is not pinned: it is not told so, and an attached value is shown once
        why = verbs.pinned_refusal(MEMBER, ["wait", "--for", "file", "/x"])
        self.assertEqual(
            why, "wait --for file: only an administrator's token can use it"
        )
        why = verbs.pinned_refusal(MEMBER, ["wait", "--for=file:/x"])
        self.assertNotIn("pinned", why or "")
        self.assertEqual(
            (why or "").count("--for"), 2
        )  # the flag once, and its own hint
        self.assertIn(
            "pinned to a device",
            verbs.pinned_refusal(PINNED, ["wait", "--for", "file", "/x"]) or "",
        )

    def test_a_value_rule_judges_only_the_words_named_for_it(self) -> None:
        with patch.dict(verbs.PINNED_VALUE_WORDS, clear=True):
            self.assertIsNotNone(
                verbs.pinned_refusal(PINNED, ["wait", "--for", "ready"])
            )
            self.assertIsNone(verbs.pinned_refusal(PINNED, ["wait", "Done"]))

    def test_a_scoped_token_names_a_run_in_the_one_spelling_and_it_is_checked(
        self,
    ) -> None:
        for argv in (
            ["wait", "--for", "job", "r1"],
            ["wait", "--for=run-done"],
            ["wait", "--for", "ready", "--for", "run", "r1"],
            ["wait", "--", "--for", "job", "r1"],
        ):
            with self.subTest(argv=argv), self.assertRaises(auth.Refused) as refused:
                auth.run_names(argv)
            self.assertEqual(refused.exception.error, "usage")
        self.assertEqual(
            auth.run_names(["wait", "--for", "ready", "--for", "run-done", "r1"]),
            ([5], False),
        )
        self.assertEqual(  # a door's label after `--`, then the condition: the run is still checked
            auth.run_names(["wait", "--", "-x", "--for", "run-done", "r1"]),
            ([5], False),
        )
        with patch.object(auth, "resolve_run", return_value="agent-1") as resolve:
            argv, got = auth.own_runs(
                MEMBER, "d2", ["wait", "--for", "run-done", "mine"], "/"
            )
        self.assertEqual(
            (argv, got), (["wait", "--for", "run-done", "agent-1"], "agent-1")
        )
        resolve.assert_called_once_with(MEMBER, "d2", "mine", "/")


if __name__ == "__main__":
    unittest.main()
