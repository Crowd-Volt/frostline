"""examples/basics/check.py: which tests it asks for, and what it makes of a report"""

import importlib.util
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "examples/basics"
spec = importlib.util.spec_from_file_location("basics_check", HERE / "check.py")
assert spec and spec.loader
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class BasicsCheck(unittest.TestCase):
    def test_it_asks_for_every_test_once(self) -> None:
        names = check.names()
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(
            [n[4:6] for n in names], [f"{i:02}" for i in range(1, len(names) + 1)]
        )
        source = (HERE / "BasicsUITests/BasicsTests.swift").read_text()
        self.assertEqual(source.count("func test"), len(names) + len(check.ENDS))

    def test_a_report_is_read_by_what_went_wrong(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "r.xml"
            report.write_text(
                '<testsuites><testsuite><testcase name="test01Tap()"/><testcase name="test51Skip"><skipped message="as asked"/></testcase>'
                '<testcase name="test1EndsAtTheFailure"><failure message="failed">as\nwanted</failure></testcase></testsuite></testsuites>'
            )
            self.assertEqual(
                check.verdicts(report),
                {
                    "test01Tap": "ok",
                    "test51Skip": "skipped: as asked ",
                    "test1EndsAtTheFailure": "failure: failed as wanted",
                },
            )


if __name__ == "__main__":
    unittest.main()
