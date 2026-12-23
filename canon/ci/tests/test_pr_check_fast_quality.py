"""`pr_check --fast` checks the CLI quality baseline too (cli_quality.py: Ruff's rules and format, and ty). On 2026-12-23 two pull
requests passed it here and were red on GitHub for that alone. A refusal fails the fast check, tools that cannot run are CANNOT RUN
and never a pass, a change that cannot move the baseline does not pay for it, and a check that runs lint() does not run it twice."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

CI = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "pr_check_fast_quality_under_test", CI / "pr_check.py"
)
PC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PC)

CLI_FILE = "canon/stack/tools/frostline_commands/look.py"
REFUSED = (
    "CLI quality FAIL: findings exceed the baseline\n"
    f"{CLI_FILE}: ruff:unformatted found 1, allowed 0\n"
)


class FastQuality(unittest.TestCase):
    def setUp(self):
        self.said = []
        for patcher in (
            patch.object(PC, "say", side_effect=self.said.append),
            patch.object(PC.shutil, "which", return_value="/usr/bin/uv"),
            patch.object(PC, "merge_base", return_value="b" * 40),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, paths, rc=0, stdout="", stderr="", error=None):
        """fast_cli_quality over PATHS, cli_quality.py answering so -> (its exit, how often it was asked)"""
        answer = SimpleNamespace(returncode=rc, stdout=stdout, stderr=stderr)
        with (
            patch.object(
                PC.subprocess, "run", return_value=answer, side_effect=error
            ) as run,
            patch("builtins.print") as printed,
        ):
            got = PC.fast_cli_quality(paths)
        self.run, self.printed = run, printed
        return got, run.call_count

    def test_a_refusal_fails_and_shows_which_file_and_rule(self):
        self.assertEqual(self.ask([CLI_FILE], rc=1, stdout=REFUSED), (1, 1))
        self.assertEqual(
            self.run.call_args.args[0][1:], [str(PC.REPO / "canon/ci/cli_quality.py")]
        )
        # measured against the commit this change is measured against, as in the full check
        self.assertEqual(
            self.run.call_args.kwargs["env"]["FROSTLINE_PR_CHECK_MAIN"], "b" * 40
        )
        self.assertIn("PR-CHECK FAIL fast CLI quality", self.said)
        self.assertIn(f"{CLI_FILE}: ruff:unformatted", self.printed.call_args.args[0])

    def test_a_refusal_says_the_command_that_mends_or_shows_it(self):
        other, run = "canon/stack/tools/frostline", "uv run --locked --python 3.12"
        rows = (
            f"{CLI_FILE}: ruff:ANN001 found 18, allowed 17",
            f"{CLI_FILE}: ruff:E501 found 2, allowed 0",
            f"{CLI_FILE}: ruff:unformatted found 1, allowed 0",
            f"{other}: ruff:ANN001 found 3, allowed 2",
            f"{other}: ty:unresolved-import found 1, allowed 0",
        )
        self.ask(
            [CLI_FILE], rc=1, stdout=REFUSED.splitlines()[0] + "\n" + "\n".join(rows)
        )
        self.assertEqual(
            self.said[1:],
            [
                f"  fix: {run} ruff format {CLI_FILE}",
                f"  see them: {run} ruff check {other} {CLI_FILE}",
                f"  see them: {run} ty check --extra-search-path canon/stack/tools {other}",
            ],
        )

    def test_tools_that_cannot_run_are_never_a_pass_and_never_a_refusal(self):
        got = self.ask([CLI_FILE], rc=1, stderr="error: Failed to fetch: ruff")
        self.assertEqual(got, (2, 1))
        self.assertIn("CANNOT RUN", self.said[-1])
        self.assertIn("Failed to fetch", self.printed.call_args.args[0])
        for error in (PC.subprocess.TimeoutExpired("uv", 1), OSError("no python")):
            self.assertEqual(self.ask([CLI_FILE], error=error), (2, 1))
            self.assertIn("CANNOT RUN", self.said[-1])
        with patch.object(PC.shutil, "which", return_value=None):
            self.assertEqual(self.ask([CLI_FILE]), (2, 0))
        self.assertIn("install uv", self.said[-1])

    def test_only_a_change_that_can_move_the_baseline_pays_for_it(self):
        for path in (
            CLI_FILE,
            "canon/stack/tools/tests/test_new.py",
            "canon/ci/cli_quality.py",
            "canon/ci/cli_quality_baseline.json",
            "pyproject.toml",
            "uv.lock",
        ):
            self.assertEqual(self.ask([path]), (0, 1), path)
        others = [
            "canon/ci/pr_check.py",
            "canon/stack/runner/run.py",
            "canon/stack/tools/verbs.json",
            "canon/go/a/x.go",
            "review/tests/test_live.py",
            "README.md",
        ]
        self.assertEqual(self.ask(others), (0, 0))
        self.assertEqual(self.said, [])

    def fast(self, answer, **how):
        """fast_check over one changed file that no longer exists: nothing to compile or test -> its exit"""
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(PC, "REPO", Path(tmp)),
            patch.object(PC, "changed_paths", return_value=[CLI_FILE]),
            patch.object(PC, "fast_selection", return_value=([], {})),
            patch.object(PC, "fast_cli_quality", return_value=answer) as asked,
        ):
            got = PC.fast_check([], **how)
        self.asked = asked.call_args_list
        return got

    def test_the_fast_check_ends_with_its_answer(self):
        self.assertEqual(self.fast(1, quality=True), 1)
        self.assertEqual([c.args for c in self.asked], [([CLI_FILE],)])
        self.assertTrue(self.said[-1].startswith("PR-CHECK FAIL fast"), self.said)
        self.assertEqual(self.fast(2, quality=True), 2)
        self.assertEqual(self.fast(0, quality=True), 0)

    def test_fast_asks_for_it_and_a_check_that_lints_does_not_ask_twice(self):
        self.assertEqual(self.fast(1), 0)
        self.assertEqual(self.asked, [])
        with (
            patch.object(PC, "fast_check", return_value=0) as fast,
            patch.object(PC, "local_turn", return_value=tempfile.TemporaryFile()),
        ):
            self.assertEqual(PC.main(["--fast"]), 0)
        self.assertEqual(fast.call_args.kwargs, {"quality": True})


if __name__ == "__main__":
    unittest.main()
