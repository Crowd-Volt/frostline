"""canon/stack/kit/xct-fixtures: the test bundles a kit's test launches are recorded with. The build itself needs Apple's SDK, so
here: its products are ones `frostline test` reads as a logic, a hosted and a UI test, and its sources hold only our code."""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
FIXTURES = TOOLS.parent / "kit/xct-fixtures"
sys.path.insert(0, str(TOOLS))
os.environ.setdefault(
    "FROSTLINE_HOME", str(TOOLS)
)  # frostline_test asks for an installed kit when it is imported
import frostline_test  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "xct_fixtures_build", FIXTURES / "build.py"
)
assert spec is not None and spec.loader is not None
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class Fixtures(unittest.TestCase):
    def test_frostline_test_reads_the_products_as_one_test_of_each_kind(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            build.write_plists(out)
            run = out / "Fixture.xctestrun"
            self.assertEqual(
                {
                    t["name"]: (t["hosted"], t["bundle"])
                    for t in frostline_test.targets(run)
                },
                {
                    "LogicTests": (False, "LogicTests.xctest"),
                    "HostedTests": (True, "HostedTests.xctest"),
                    "UITests": (True, "UITests.xctest"),
                },
            )
            rows = {
                t["BlueprintName"]: t
                for t in frostline_test._targets(
                    frostline_test._product_plist(out, run)
                )
            }
            self.assertEqual(
                [n for n, t in rows.items() if t.get("IsUITestBundle")], ["UITests"]
            )
            for name, (bundle, _) in build.TESTS.items():
                info = frostline_test._product_plist(out, out / bundle / "Info.plist")
                self.assertEqual(info["CFBundleExecutable"], name)
            self.assertEqual(
                frostline_test._resolve(out, rows["HostedTests"]["TestHostPath"])[0],
                out / "Fixture.app",
            )
            self.assertEqual(
                frostline_test._resolve(out, rows["UITests"]["UITargetAppPath"])[0],
                out / "Fixture.app",
            )

    def test_the_test_inside_the_app_loads_xctest_into_it(self) -> None:
        """without this line the app starts, no test does, and the run ends at its time limit"""
        with tempfile.TemporaryDirectory() as d:
            build.write_plists(Path(d))
            run = frostline_test._product_plist(Path(d), Path(d) / "Fixture.xctestrun")
            inserted = {
                t["BlueprintName"]: frostline_test.test_plan_env(t).get(
                    "DYLD_INSERT_LIBRARIES"
                )
                for t in frostline_test._targets(run)
            }
        self.assertEqual(
            inserted,
            {
                "LogicTests": None,
                "HostedTests": "__PLATFORMS__/iPhoneSimulator.platform/Developer/usr/lib/libXCTestBundleInject.dylib",
                "UITests": None,
            },
        )

    def test_the_sources_are_ours_and_need_no_xctest_file(self) -> None:
        self.assertEqual(
            {p.name for p in FIXTURES.iterdir() if p.name != "__pycache__"},
            {"App.m", "LogicTests.m", "HostedTests.m", "UITests.m", "build.py"},
        )
        for source in FIXTURES.glob("*.m"):
            text = source.read_text()
            self.assertTrue(
                text.startswith("// SPDX-License-Identifier: GPL-3.0-only\n"),
                source.name,
            )
            self.assertLessEqual(
                set(re.findall(r"#\s*(?:import|include)\s*(\S+)", text)),
                {"<UIKit/UIKit.h>", "<Foundation/Foundation.h>"},
            )


if __name__ == "__main__":
    unittest.main()
