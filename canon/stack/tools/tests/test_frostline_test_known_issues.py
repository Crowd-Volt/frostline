#!/usr/bin/env python3
"""Swift Testing known issues read as Xcode reports them (frostline_test.aggregate/junit over synthetic console logs, no device).

  python3 canon/stack/tools/tests/test_frostline_test_known_issues.py

A test whose every issue was a known one (withKnownIssue) prints "passed ... with N known issue(s)"; Xcode calls it an expected
failure (x86sim 78ea857a, #211). A parameterized test stays passed (no per-case lines without verbose output). The console wording is
swift-testing's HumanReadableOutputRecorder as read; it NEEDS A MAC CONFIRMATION RUN (lane p-x86sim-product report)."""

import sys
import tempfile
import types
import unittest
from pathlib import Path

from _scratch import scratch_dir

if "frostline_config" not in sys.modules:
    config = types.ModuleType("frostline_config")
    config.__dict__["resolve"] = lambda export=True: types.SimpleNamespace(
        apps=Path(tempfile.gettempdir())
    )
    sys.modules["frostline_config"] = config
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_test as ft  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

RUN = "◇ Test run started.\n%s✔ Test run with %d tests in 1 suite passed after 0.010 seconds.\n"


def summary(body: str, tests: int) -> dict:
    d = Path(scratch_dir())
    (d / "stderr.log").write_text(RUN % (body, tests))
    return ft.aggregate([{"name": "it0", "app_run": str(d), "stop": "suite"}])


def results(summ: dict) -> dict:
    return {t["name"]: t["result"] for t in summ["tests"]}


class KnownIssues(unittest.TestCase):
    def test_a_test_whose_issues_were_all_known_is_an_expected_failure(self) -> None:
        s = summary(
            "◇ Test k() started.\n✘ Test k() recorded a known issue at K.swift:3:5: Expectation failed: 1 == 2\n"
            "✔ Test k() passed after 0.001 seconds with 1 known issue.\n"
            "◇ Test ok() started.\n✔ Test ok() passed after 0.001 seconds.\n",
            2,
        )
        self.assertEqual(results(s), {"k()": "expected_failure", "ok()": "passed"})
        self.assertEqual((s["passed"], s["failed"], s["expected_failure"]), (1, 0, 1))
        self.assertEqual(
            next(t for t in s["tests"] if t["name"] == "k()")["known_issues"], 1
        )
        self.assertNotIn(
            "failures", next(t for t in s["tests"] if t["name"] == "k()")
        )  # a known issue is no failure

    def test_known_issues_plural_and_a_display_name(self) -> None:
        s = summary(
            '✔ Test "Title is shown" passed after 0.002 seconds with 2 known issues.\n',
            1,
        )
        self.assertEqual(results(s), {'"Title is shown"': "expected_failure"})

    def test_a_path_with_a_space_keeps_its_text(self) -> None:
        s = summary(
            "Test Case '-[App.CartTests testTotal]' started.\n"
            "/src/My App/CartTests.swift:5: error: -[App.CartTests testTotal] : 3 is not 2\n"
            "Test Case '-[App.CartTests testTotal]' failed (0.1 seconds).\n"
            "✘ Test f() recorded an issue at My Sums.swift:9:1: Expectation failed\n"
            "✘ Test f() failed after 0.001 seconds with 1 issue.\n",
            2,
        )
        self.assertEqual(
            [t["failures"] for t in s["tests"]],
            [
                ["/src/My App/CartTests.swift:5: 3 is not 2"],
                ["My Sums.swift:9:1: Expectation failed"],
            ],
        )

    def test_a_failure_with_arguments_keeps_its_text(self) -> None:
        s = summary(
            "✘ Test at(time:) recorded an issue with 1 argument time → "
            '"at 5:30" at Sums.swift:9:5: Expectation failed: a\n'
            "✘ Test at(time:) with 2 test cases failed after 0.001 seconds with 1 issue.\n",
            1,
        )
        self.assertEqual(
            s["tests"][0]["failures"], ["Sums.swift:9:5: Expectation failed: a"]
        )

    def test_a_failure_with_a_known_issue_among_others_still_fails(self) -> None:
        s = summary(
            "✘ Test f() recorded an issue at F.swift:9:1: Expectation failed\n"
            "✘ Test f() failed after 0.001 seconds with 2 issues (including 1 known issue).\n",
            1,
        )
        self.assertEqual(results(s), {"f()": "failed"})
        self.assertEqual(s["expected_failure"], 0)

    def test_a_parameterized_test_with_known_issues_stays_passed(self) -> None:
        # the console (not verbose) prints no per-case results, so which case had the issues is unknown: no verdict
        # beyond today's pass, the count recorded
        line = "✔ Test p(x:) with 2 test cases passed after 0.004 seconds with 2 known issues.\n"
        s = summary(line, 1)
        self.assertEqual(results(s), {"p(x:)": "passed"})
        self.assertEqual(s["tests"][0]["known_issues"], 2)

    def test_a_warning_beside_the_known_issue(self) -> None:
        s = summary(
            "✔ Test w() passed after 0.001 seconds with 1 warning and 1 known issue.\n",
            1,
        )
        self.assertEqual(results(s), {"w()": "expected_failure"})

    def test_junit_reports_an_expected_failure_as_a_pass_that_says_so(self) -> None:
        s = summary("✔ Test k() passed after 0.001 seconds with 1 known issue.\n", 1)
        xml = ft.junit(s, "Demo")
        self.assertIn(
            '<testcase classname="SwiftTesting" name="k()" time="0.001"><system-out>expected failure: 1 known issue(s)'
            "</system-out></testcase>",
            xml,
        )
        self.assertIn('failures="0" errors="0"', xml)

    def test_a_plain_pass_is_unchanged(self) -> None:
        s = summary("✔ Test t1() passed after 0.001 seconds.\n", 1)
        self.assertEqual(results(s), {"t1()": "passed"})
        self.assertNotIn("known_issues", s["tests"][0])


if __name__ == "__main__":
    unittest.main()
