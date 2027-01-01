"""`test xctest --retry-tests-on-failure`: what runs again, what a later pass makes of a failure, and what stays red."""

import argparse
import functools
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import run_folder_tmp, scratch_dir

os.environ.setdefault("FROSTLINE_HOME", str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("FROSTLINE_STATE", tempfile.gettempdir())
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_test as ft  # noqa: E402
from frostline_commands import lifecycle  # noqa: E402

run_folder_tmp()


class Refused(Exception):
    def __init__(self, kind: str, message: str, **_: object) -> None:
        super().__init__(message)
        self.kind = kind


def log_of(results: dict[str, str]) -> str:
    """what a start that ran these tests printed: Module.Class/test for XCTest, Module.Suite/test() for Swift Testing"""
    text = "Test Suite 'All tests' started at 2026-12-31 10:00:00.000.\n"
    swift = [{"e": "names", "module": "Shop"}, {"e": "run"}]
    for number, (test, result) in enumerate(results.items(), 1):
        cls, _, name = test.rpartition("/")
        if name.endswith(")"):
            path = cls.split(".", 1)[1].split("/")
            swift.append(
                {"e": "test", "n": number, "in": path, "name": name, "case": False}
            )
            if result == "failed":
                swift.append({"e": "issue", "n": number, "text": "1 is not 2"})
            if result != "crashed":
                swift.append({"e": "end", "n": number, "s": 0.1})
            continue
        text += f"Test Case '-[{cls} {name}]' started.\n"
        if result == "failed":
            text += f"/src/T.swift:7: error: -[{cls} {name}] : 1 is not 2\n"
        if result != "crashed":
            text += f"Test Case '-[{cls} {name}]' {result} (0.100 seconds).\n"
    swift.append({"e": "ran", "ok": True, "text": ""})
    return (
        text
        + "Test Suite 'All tests' passed at 2026-12-31 10:00:01.000.\n"
        + "".join(f"frostline-swift {json.dumps(x)}\n" for x in swift)
    )


class Retry(unittest.TestCase):
    def run_tests(
        self,
        *starts: dict[str, str] | Exception,
        same_name: tuple[str, ...] = (),
        **asked: object,
    ) -> tuple[dict[str, Any], list[list[str]], str]:
        """`_cmd_test` with a stand-in for the phone: each start gives the next of STARTS. -> (summary, what each start was to run, junit)"""
        root = Path(scratch_dir())
        products = root / "products"  # the run's copy, gone at its end
        products.mkdir()
        (products / "receipt.json").write_text(
            json.dumps({"bundle_id": "a.b", "executable": "A", "app_name": "A.app"})
        )
        (root / "core.json").write_text("{}")
        cfg = {
            "mode": "hosted",
            "blueprint": "ShopTests",
            "module": "Shop",
            "only_identifiers": [],
            "skip_identifiers": [],
        }
        left, chosen = list(starts), []

        def start(
            *_: object, cfg: dict[str, Any], iterations: list, **__: object
        ) -> None:
            chosen.append(cfg["only_identifiers"])
            now = left.pop(0)
            if isinstance(now, Exception):
                raise now
            folder = Path(scratch_dir())
            (folder / "stdout.log").write_text(log_of(now))
            (folder / "stderr.log").write_text("")
            iterations.append(
                {
                    "name": f"it{len(iterations)}",
                    "app_run": str(folder),
                    "stop": "suite",
                }
            )

        import hashlib
        import time

        host = types.SimpleNamespace(
            INSTALLED=False,
            Fail=Refused,
            variant_refused=lambda _: None,
            R=root,
            CANON=root,
            DEVICE=None,
            CFG=None,
            RECIPE=root / "core.json",
            time=time,
            hashlib=hashlib,
            _app_for_test=lambda *_: None,
            _test_session_plan=lambda *_: None,
        )
        a = argparse.Namespace(
            xctestrun=str(root / "r.xctestrun"),
            target_name=None,
            variant="",
            no_same_path=True,
            **asked,
        )
        listed = {"same_name_classes": same_name}
        with (
            mock.patch.object(lifecycle, "_test_starts", start),
            mock.patch.object(ft, "prepare", lambda *_, **__: (products, cfg)),
            mock.patch.object(ft, "list_tests", lambda *_: listed),
            mock.patch.object(ft, "publish_test_evidence", lambda *_: None),
        ):
            out = root / "run.test"
            lifecycle._cmd_test(host, a, out, ft, types.ModuleType("FX"))  # ty: ignore[invalid-argument-type]
        self.assertEqual(left, [], "a run that was to happen did not")
        return (
            json.loads((out / "summary.json").read_text()),
            chosen,
            (out / "junit.xml").read_text(),
        )

    retry = functools.partialmethod(run_tests, retry_tests_on_failure=True)
    SHAKY = "Shop.CartTests/testShaky"
    GOOD = "Shop.CartTests/testGood"

    def test_without_the_word_nothing_runs_again(self) -> None:
        told, chosen, junit = self.run_tests(
            {self.GOOD: "passed", self.SHAKY: "failed"}
        )
        self.assertEqual((told["failed"], len(chosen)), (1, 1))
        self.assertFalse({"flaky", "test_iterations"} & set(told))
        self.assertNotIn("flaky", junit)

    def test_one_that_passes_then_is_flaky_and_keeps_its_first_reason(self) -> None:
        swift = "Shop.Outer/Inner/shaky()"
        told, chosen, junit = self.retry(
            {self.GOOD: "passed", self.SHAKY: "failed", swift: "failed"},
            {self.SHAKY: "passed", swift: "passed"},
        )
        self.assertEqual(chosen[1], ["CartTests/testShaky", swift, ft.NO_SWIFT_TESTING])
        self.assertEqual(
            {k: told[k] for k in ("run", "passed", "failed", "crashed", "flaky")},
            {"run": 3, "passed": 1, "failed": 0, "crashed": 0, "flaky": 2},
        )
        row = next(t for t in told["tests"] if t["name"] == "testShaky")
        self.assertEqual(
            (row["result"], row["failures"]), ("flaky", ["/src/T.swift:7: 1 is not 2"])
        )
        self.assertEqual([x["result"] for x in row["tries"]], ["failed", "passed"])
        self.assertIn(
            f"2 flaky, failed at first and passed when run again: {self.SHAKY}, {swift}",
            told["note"],
        )
        self.assertEqual(junit.count("<flakyFailure message="), 2)
        self.assertNotIn("<failure", junit)
        self.assertTrue(told["finished"])

    def test_one_that_never_passes_stays_failed_after_three_runs_or_as_many_as_asked(
        self,
    ) -> None:
        bad = {self.SHAKY: "failed"}
        told, chosen, junit = self.retry(bad, bad, bad)
        self.assertEqual((told["failed"], told["flaky"], len(chosen)), (1, 0, 3))
        self.assertEqual(len(told["tests"][0]["tries"]), 3)
        self.assertIn("<failure", junit)
        self.assertEqual(len(self.retry(bad, bad, test_iterations=2)[1]), 2)

    def test_a_crash_that_does_not_come_again_is_flaky_and_a_missing_result_is_not(
        self,
    ) -> None:
        one = {self.SHAKY: "crashed"}
        told, _, junit = self.retry(one, {self.SHAKY: "passed"})
        self.assertEqual((told["crashed"], told["flaky"]), (0, 1))
        self.assertIn('<flakyFailure message="crashed">', junit)
        self.assertEqual(self.retry(one, {}, {})[0]["crashed"], 1)

    def test_a_start_that_is_refused_keeps_the_first_results(self) -> None:
        told, _, _ = self.retry(
            {self.GOOD: "passed", self.SHAKY: "failed"}, Refused("full", "no room")
        )
        self.assertEqual((told["passed"], told["failed"], told["flaky"]), (1, 1, 0))
        self.assertIn("could not be run again: no room", told["note"])

    def test_what_no_name_reaches_stays_red(self) -> None:
        told, chosen, _ = self.retry({self.SHAKY: "failed"}, same_name=("CartTests",))
        self.assertEqual((told["failed"], len(chosen)), (1, 1))
        fault = {
            "class": "Shop",
            "name": "(outside every test)",
            "result": "crashed",
            "framework": "swift-testing",
            "iteration": "it0",
        }
        self.assertEqual(ft.to_repeat({"tests": [fault]}), [])

    def test_a_run_with_a_fault_of_no_test_clears_nobody(self) -> None:
        row = {
            "class": "Shop.Cart",
            "name": "a()",
            "result": "failed",
            "framework": "swift-testing",
            "iteration": "it0",
        }
        told: dict[str, Any] = {"tests": [row], "failed": 1}
        fault = dict(row, **{"class": "Shop"}, name="(outside every test)")
        ft.repeated(
            told, ["Shop.Cart/a()"], {"tests": [dict(row, result="passed"), fault]}
        )
        self.assertEqual((told["failed"], row["result"]), (1, "failed"))


if __name__ == "__main__":
    unittest.main()
