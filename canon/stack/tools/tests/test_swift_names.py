"""Swift tests by their full names (xctconfig2.m, 4.): the rows of a run, what a relaunch leaves out, one device's share, and names on --only."""

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import run_folder_tmp, scratch_dir

config = types.ModuleType("frostline_config")
config.__dict__["resolve"] = lambda **_: types.SimpleNamespace(
    apps=Path(tempfile.gettempdir())
)
sys.modules.setdefault("frostline_config", config)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_test as ft  # noqa: E402

run_folder_tmp()

XCTEST = (
    "Test Suite 'All tests' started at 2026-12-31 10:00:00.000.\n"
    "Test Case '-[Shop.OldTests testOne]' started.\nTest Case '-[Shop.OldTests testOne]' passed (0.010 seconds).\n"
    "Test Suite 'All tests' passed at 2026-12-31 10:00:01.000.\n"
)


class Start:
    """the lines of one start of the app, as the helper in it writes them"""

    def __init__(self, module: str = "Shop") -> None:
        self.text, self.last = "", 0
        self.say(e="names", module=module)
        self.say(e="run")

    def say(self, **record: object) -> None:
        self.text += f"frostline-swift {json.dumps(record)}\n"

    def begin(self, *path: str, case: bool = False) -> int:
        self.last += 1
        self.say(e="test", n=self.last, **{"in": path[:-1]}, name=path[-1], case=case)
        return self.last

    def end(self, number: int, seconds: float = 0.5) -> None:
        self.say(e="end", n=number, s=seconds)

    def test(self, *path: str, issue: str = "", **more: bool) -> None:
        number = self.begin(*path, **more)
        if issue:
            self.say(
                e="issue", n=number, text=issue, file="/work/My Shop/T.swift", line=7
            )
        self.end(number)

    def ran(self, ok: bool = True, text: str = "") -> None:
        self.say(e="ran", ok=ok, text=text)

    def folder(self) -> Path:
        folder = Path(scratch_dir())
        (folder / "stdout.log").write_text(XCTEST)
        (folder / "stderr.log").write_text(self.text)
        return folder


def summary(*starts: tuple[Start, str]) -> dict[str, Any]:
    return ft.aggregate(
        [
            {"name": f"it{i}", "app_run": str(s.folder()), "stop": stop}
            for i, (s, stop) in enumerate(starts)
        ]
    )


def rows(told: dict[str, Any]) -> dict[str, str]:
    return {
        f"{t['class']}/{t['name']}": t["result"]
        for t in told["tests"]
        if t.get("framework")
    }


class Rows(unittest.TestCase):
    def test_every_test_has_its_full_name(self) -> None:
        s = Start()
        s.test("Cart", "adds()")
        s.test("Basket", "adds()", issue="Expectation failed: 3 == 2")
        s.test("Outer", "Inner", "deep()")
        s.test("alone()")
        s.say(e="skip", n=0, **{"in": ["Later"]}, text="not yet")
        number = s.begin("Cart", "later()")
        s.say(e="skip", n=number, **{"in": ["Cart"]}, text="needs a server")
        s.end(number)
        number = s.begin("Cart", "known()")
        s.say(e="known", n=number, text="1 == 2", why="bug 12")
        s.end(number)
        s.ran(ok=False)
        told = summary((s, "suite"))
        self.assertEqual(
            rows(told),
            {
                "Shop.Cart/adds()": "passed",
                "Shop.Basket/adds()": "failed",
                "Shop.Outer/Inner/deep()": "passed",
                "Shop/alone()": "passed",
                "Shop/Later": "skipped",
                "Shop.Cart/later()": "skipped",
                "Shop.Cart/known()": "expected_failure",
            },
        )
        self.assertEqual((told["run"], told["passed"], told["failed"]), (8, 4, 1))
        failed = next(t for t in told["tests"] if t["result"] == "failed")
        self.assertEqual(
            failed["failures"],
            ["/work/My Shop/T.swift:7: Expectation failed: 3 == 2"],
        )
        junit = ft.junit(told, "ShopTests")
        self.assertIn('classname="Shop.Basket" name="adds()"', junit)
        self.assertIn('<skipped message="needs a server"/>', junit)

    def test_the_cases_of_one_test_are_one_row_and_one_bad_case_fails_it(self) -> None:
        s = Start()
        for issue in ("", "2 is odd", ""):
            s.test("Many", "even(n:)", issue=issue, case=True)
        s.ran()
        self.assertEqual(rows(summary((s, "suite"))), {"Shop.Many/even(n:)": "failed"})

    def test_an_issue_of_no_test_is_not_a_green_run(self) -> None:
        s = Start()
        s.test("Cart", "adds()")
        s.say(e="issue", n=0, text="too late")
        s.ran()
        told = summary((s, "suite"))
        self.assertEqual((told["crashed"], told["passed"]), (1, 2))
        self.assertIn("too late", ft.junit(told, "ShopTests"))

    def test_a_broken_line_is_not_a_green_run(self) -> None:
        s = Start()
        s.test("Cart", "adds()")
        s.text += 'frostline-swift {"e":"issue","n":}\n'
        s.ran()
        self.assertEqual(summary((s, "suite"))["crashed"], 1)

    def test_a_line_glued_to_what_the_app_printed_counts(self) -> None:
        s = Start()
        s.text += "no newline here"
        s.test("Cart", "adds()")
        s.ran()
        self.assertEqual(rows(summary((s, "suite"))), {"Shop.Cart/adds()": "passed"})

    def test_an_xctest_without_these_reports_is_read_from_the_console(self) -> None:
        s = Start()
        s.text = "◇ Test run started.\n✔ Test adds() passed after 0.001 seconds.\n✔ Test run with 1 test passed after 0.002 seconds.\n"
        self.assertEqual(rows(summary((s, "suite"))), {"SwiftTesting/adds()": "passed"})
        s.text = Start().text + s.text
        self.assertEqual(rows(summary((s, "suite"))), {"SwiftTesting/adds()": "passed"})


class Relaunch(unittest.TestCase):
    def test_a_share_that_this_xctest_says_nothing_of_is_not_a_green_run(self) -> None:
        console = XCTEST + "\u2714 Test adds() passed after 0.001 seconds.\n"
        told = Start()
        told.say(e="part", of=2, mine=1)
        told.test("Cart", "adds()")
        told.ran()
        for text, red in ((console, 1), (told.text, 0)):
            with tempfile.TemporaryDirectory(dir=scratch_dir()) as folder:
                (Path(folder) / "stderr.log").write_text(text)
                it = {"name": "it", "app_run": folder, "stop": "suite"}
                summary = ft.aggregate([dict(it, swift_part="0/2")])
                self.assertEqual(summary["crashed"], red, summary["tests"])
                self.assertEqual(ft.aggregate([it])["crashed"], 0)

    def test_a_warning_stands_in_the_row_of_its_test(self) -> None:
        run = Start()
        number = run.begin("Older", "asserts()")
        said = 'Issue recorded: XCTAssertEqual failed: ("1") is not equal to ("2")'
        run.say(e="warning", n=number, file="/work/T.swift", line=33, text=said)
        run.say(e="warning", n=0, text="of no test")
        run.end(number)
        run.ran()
        (row,) = [t for t in summary((run, "suite"))["tests"] if t.get("framework")]
        self.assertEqual(row["result"], "passed")
        self.assertEqual(row["warnings"], [f"/work/T.swift:33: {said}"])

    def test_a_suite_that_is_left_out_has_no_row_beside_its_tests(self) -> None:
        run = Start()
        run.say(e="skip", n=0, **{"in": ["Outer", "Inner"]}, text="Suite skipped")
        run.say(e="skip", n=0, **{"in": ["Empty"]}, text="Suite skipped")
        number = run.begin("Outer", "Inner", "a()")
        run.say(e="skip", n=number, **{"in": ["Outer", "Inner"]}, text="Test skipped")
        run.end(number)
        run.ran()
        self.assertEqual(
            rows(summary((run, "suite"))),
            {"Shop.Outer/Inner/a()": "skipped", "Shop/Empty": "skipped"},
        )

    def test_a_known_issue_is_read_from_the_console(self) -> None:
        run = Start()
        for path in (("Cart", "bug()"), ("Cart", "two()"), ("Shelf", "two()")):
            run.test(*path)
        for name in ("bug()", "two()", '"a title"'):
            run.text += (
                f"\u2714 Test {name} passed after 0.001 seconds with 1 known issue.\n"
            )
        run.ran()
        told = summary((run, "suite"))
        self.assertEqual(
            rows(told),
            {
                "Shop.Cart/bug()": "expected_failure",
                "Shop.Cart/two()": "passed",
                "Shop.Shelf/two()": "passed",
            },
        )
        self.assertEqual(told["known_issues_of"], ["two()", '"a title"'])

    def test_the_only_open_test_is_to_blame(self) -> None:
        s = Start()
        s.test("Cart", "adds()")
        s.begin("Cart", "hangs()")
        self.assertEqual(
            ft.started(s.folder()),
            ["Shop.OldTests/testOne", "Shop.Cart/adds()", "Shop.Cart/hangs()"],
        )
        self.assertFalse(ft.one_at_a_time(s.folder()))
        self.assertTrue(ft.st_incomplete(ft.logs(s.folder())))
        self.assertEqual(
            rows(summary((s, "test-hang"))),
            {"Shop.Cart/adds()": "passed", "Shop.Cart/hangs()": "crashed"},
        )

    def test_of_several_open_ones_only_the_one_that_hangs_alone_is_to_blame(
        self,
    ) -> None:
        one = Start()
        one.test("Cart", "adds()")
        for name in ("a()", "hangs()", "z()"):
            one.begin("Cart", name)
        self.assertTrue(ft.one_at_a_time(one.folder()))
        self.assertEqual(
            ft.started(one.folder()), ["Shop.OldTests/testOne", "Shop.Cart/adds()"]
        )
        two = Start()
        two.test("Cart", "a()")
        two.begin("Cart", "hangs()")
        three = Start()
        three.test("Cart", "z()")
        three.ran()
        told = summary((one, "test-hang"), (two, "test-hang"), (three, "suite"))
        self.assertEqual(
            rows(told),
            {
                "Shop.Cart/adds()": "passed",
                "Shop.Cart/a()": "passed",
                "Shop.Cart/hangs()": "crashed",
                "Shop.Cart/z()": "passed",
            },
        )

    def test_a_stop_that_nobody_repeats_is_not_a_green_run(self) -> None:
        one, two = Start(), Start()
        for name in ("a()", "b()"):
            one.begin("Cart", name)
            two.test("Cart", name)
        two.ran()
        told = summary((one, "exit"), (two, "suite"))
        self.assertEqual((told["crashed"], told["passed"]), (1, 3))
        self.assertIn("Shop.Cart/a(), Shop.Cart/b()", ft.junit(told, "ShopTests"))

    def test_open_ones_that_are_never_reached_again_are_crashed(self) -> None:
        one = Start()
        one.begin("Cart", "a()")
        one.begin("Cart", "b()")
        self.assertEqual(summary((one, "exit"))["crashed"], 2)


class Shares(unittest.TestCase):
    LISTED: dict[str, Any] = {"selected": ["A/t", "B/t", "C/t"], "selected_count": 3}

    def take(self, part: str) -> dict[str, Any]:
        cfg: dict[str, Any] = {"only_identifiers": [], "skip_identifiers": []}
        ft.take_part(cfg, self.LISTED, f"{ft.classes_digest(self.LISTED)}:{part}")
        return cfg

    def test_each_part_has_its_share(self) -> None:
        first, second = self.take("not:1-2:swift:0/2"), self.take("only:1-2:swift:1/2")
        self.assertEqual((first["swift_part"], second["swift_part"]), ("0/2", "1/2"))
        self.assertEqual(second["only_identifiers"], ["B", "C"])

    def test_a_part_without_a_class_runs_its_share_and_no_xctest(self) -> None:
        self.assertEqual(
            self.take("only::swift:2/3")["only_identifiers"], [ft.NO_XCTEST]
        )
        with self.assertRaises(ft.TestProductError):
            self.take("only:")

    def test_an_xctest_that_names_no_swift_test_cannot_share_them_out(self) -> None:
        folder = Path(scratch_dir())
        core = folder / "Developer/Library/PrivateFrameworks/XCTestCore.framework"
        core.mkdir(parents=True)
        (core / "XCTestCore").write_bytes(b"XCTTestEnumerationOptions")
        self.assertFalse(ft.shares_swift(folder))
        self.assertFalse(ft.shares_swift(None))
        (core / "XCTestCore").write_bytes(
            b"XCTTestEnumerationOptions\0XCTReportingSessionTestReporter"
        )
        self.assertTrue(ft.shares_swift(folder))

    def test_a_share_that_is_none_is_refused(self) -> None:
        for share in ("", "1", "1/2/3", "a/2"):
            with self.assertRaises(ft.TestProductError):
                self.take(f"only:1:swift:{share or 'x'}")

    def test_a_test_of_the_share_without_a_result_is_told(self) -> None:
        s = Start()
        s.say(e="part", of=5, mine=2)
        s.test("Cart", "adds()")
        s.ran()
        told = summary((s, "suite"))
        self.assertEqual(told["swift_testing_share"], {"of": 5, "mine": 2})
        self.assertEqual(told["crashed"], 1)
        self.assertIn("1 of this device's 2 Swift tests", ft.junit(told, "ShopTests"))


class Named(unittest.TestCase):
    def test_what_only_may_name(self) -> None:
        """a Swift test is taken as it is, a suite must be a type of the bundle"""
        listed = {"A": ["t"]}
        info = {"BlueprintName": "T", "TestBundlePath": "T.xctest"}
        with (
            mock.patch.object(ft, "_product_plist", lambda *_: {}),
            mock.patch.object(ft, "_targets", lambda _: [info]),
            mock.patch.object(ft, "_resolve", lambda root, _: (Path("/T.xctest"), {})),
            mock.patch.object(ft, "_read_product", lambda *_: b"\0Cart\0adds"),
        ):
            for swift, named, good in (
                (True, "Shop.Cart/adds(n:)", True),
                (True, "alone()", True),
                (True, "Shop.Cart", True),
                (True, "Outer/Cart", True),
                (True, "adds", False),
                (True, "A/typo", False),
                (False, "Cart/adds()", False),
            ):
                with (
                    self.subTest(named=named, swift=swift),
                    mock.patch.object(
                        ft, "_test_binary", lambda *_, s=swift: (listed, s)
                    ),
                ):
                    if good:
                        ft.list_tests("/r.xctestrun", None, [named])
                    else:
                        with self.assertRaises(ft.TestProductError):
                            ft.list_tests("/r.xctestrun", None, [named])

    def test_a_name_that_no_swift_test_has_is_told(self) -> None:
        s = Start()
        s.test("Cart", "adds()")
        s.test("Outer", "Inner", "deep()")
        s.test("alone()")
        s.ran()
        told = summary((s, "suite"))
        named = [
            "Cart/adds()",
            "Shop.Outer/Inner/deep()",
            "alone()",
            "OldTests/testOne",
        ]
        ft.no_such_swift_test(told, named)
        self.assertEqual(told["crashed"], 0)
        ft.no_such_swift_test(told, ["Cart/add()"])
        self.assertEqual((told["crashed"], told["run"]), (1, 5))
        self.assertIn("Suite/test(label:)", ft.junit(told, "ShopTests"))


if __name__ == "__main__":
    unittest.main()
