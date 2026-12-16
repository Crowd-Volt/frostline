"""The broker judges `wait --for` only as a door writes it: every spelling the core would run as a ruled condition is refused.
The pinned rules are Go now (codemode/runverbs ported_test.go); what stays here is frostline_run_policy's reading of a run."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import frostline_run_policy as auth

# the core's verdict on each spelling (canon/go/domain/waitcond tests Parse against the same rows)
SPELLINGS = (
    Path(__file__).resolve().parents[3] / "go/domain/waitcond/testdata/spellings.json"
)

MEMBER = {"scopes": ["drive"], "devices": []}


class WaitConditionReading(unittest.TestCase):
    def test_a_scoped_token_reads_only_the_spelling_a_door_writes(self) -> None:
        rows = json.loads(SPELLINGS.read_text())
        ruled = [r for r in rows if r["core"][0] == "run-done"]
        self.assertGreaterEqual(len(ruled), 5)
        for row in ruled:
            argv = ["wait", "--for", *row["words"]]
            with self.subTest(argv=argv):
                if row["words"][0] != "run-done":
                    with self.assertRaises(auth.Refused):
                        auth.run_names(argv)
                else:  # the one spelling a door writes: its run is named, and checked
                    self.assertEqual(auth.run_names(argv), ([3], False))

    def test_quiet_reads_no_run(self) -> None:
        # docs/agent/AGENTS.md's `wait --for quiet [--hold S]`, reachable from Code Mode; the core's own word for it
        rows = json.loads(SPELLINGS.read_text())
        self.assertIn({"words": ["quiet"], "core": ["quiet", ""]}, rows)
        self.assertIsNone(auth.WAIT_CONDS["quiet"])
        self.assertEqual(
            auth.run_names(["wait", "--for", "quiet", "--hold", "3"]), ([], False)
        )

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
