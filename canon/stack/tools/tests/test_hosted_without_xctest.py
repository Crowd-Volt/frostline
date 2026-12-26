"""`frostline test xctest` with a test that runs inside its app: without the entry that loads XCTest into the app no test ever starts.
A file without it gets it, unless the file or the app may load XCTest in another way: that run stays as it was, and the note says what
is missing."""

import os
import plistlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parents[1]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="hosted-"))
import frostline_test as ft  # noqa: E402

LOADER = "__PLATFORMS__/iPhoneSimulator.platform/Developer/usr/lib/libXCTestBundleInject.dylib"
ON_THE_PHONE = "@SIMROOT@/Developer/usr/lib/libXCTestBundleInject.dylib"
MACHO = b"\xcf\xfa\xed\xfe" + bytes(60)
FAT = b"\xca\xfe\xba\xbe" + bytes(60)
UNIT = {
    "BlueprintName": "AppTests",
    "IsAppHostedTestBundle": True,
    "TestHostPath": "__TESTROOT__/App.app",
    "TestBundlePath": "__TESTHOST__/PlugIns/AppTests.xctest",
}


class HostedWithoutXCTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        old, ft.APPS_ROOT = ft.APPS_ROOT, self.root / "state"
        self.addCleanup(setattr, ft, "APPS_ROOT", old)
        self.products = self.root / "products"
        self.app = self.products / "App.app"
        self.put("PlugIns/AppTests.xctest/AppTests", MACHO + b"XCTest.framework")
        self.put("App", MACHO + b"XCTestConfigurationFilePath")
        self.put(
            "Info.plist",
            plistlib.dumps(
                {"CFBundleExecutable": "App", "CFBundleIdentifier": "example.app"}
            ),
        )

    def put(self, name: str, data: bytes) -> None:
        f = self.app / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.unlink(missing_ok=True)
        f.write_bytes(data)

    def prepare(self, **more: object) -> dict[str, Any]:
        run = self.products / "tests.xctestrun"
        run.write_bytes(plistlib.dumps({"AppTests": UNIT | more}))
        _, config = ft.prepare(run)
        return config

    def inserted(self, config: dict[str, Any]) -> str | None:
        return config["child_env"].get("DYLD_INSERT_LIBRARIES")

    def lacks(self, config: dict[str, Any]) -> None:
        """the run was left alone: the missing entry is named only when no test ran"""
        said = ft.test_note(config, 0)
        self.assertIn("DYLD_INSERT_LIBRARIES = " + LOADER, said)
        self.assertNotIn("added", said)
        self.assertEqual(ft.test_note(config, 3), "")

    def test_a_file_without_the_entry_gets_it(self) -> None:
        """also beside Apple's own test libraries, which Xcode may copy into the app"""
        self.put("Frameworks/XCTest.framework/XCTest", MACHO + b"XCTestSuite")
        self.put("Frameworks/libXCTestSwiftSupport.dylib", MACHO + b"XCTest.framework")
        self.put("notes.txt", b"run AppTests.xctest with XCTest.framework")
        self.put("empty", b"")
        for name, env in (
            ("nothing", {}),
            ("empty", {"DYLD_INSERT_LIBRARIES": ""}),
            ("Xcode's other library", {"DYLD_INSERT_LIBRARIES": "/x/libRPAC.dylib"}),
            ("the paths only", {"DYLD_LIBRARY_PATH": LOADER.rsplit("/", 1)[0]}),
        ):
            with self.subTest(name):
                config = self.prepare(TestingEnvironmentVariables=env)
                self.assertEqual(self.inserted(config), ON_THE_PHONE)
                self.assertIn("AppTests", config["note"])
                self.assertIn("DYLD_INSERT_LIBRARIES = " + LOADER, config["note"])
                self.assertTrue(config["note"].endswith("This run added it"))
                for run in 0, 3:
                    self.assertEqual(ft.test_note(config, run), config["note"])

    def test_a_file_that_inserts_another_library_stays_as_it_is(self) -> None:
        config = self.prepare(
            TestingEnvironmentVariables={"DYLD_INSERT_LIBRARIES": "/x/mine.dylib"}
        )
        self.assertEqual(self.inserted(config), "/x/mine.dylib")
        self.lacks(config)

    def test_an_app_that_may_start_its_own_tests_stays_as_it_is(self) -> None:
        """the name may be in the app or in a library of it, as Xcode's debug builds have it, for one processor or for more"""
        for name, data in (
            ("App", MACHO + b"@rpath/XCTest.framework/XCTest"),
            ("App", FAT + b"@rpath/XCTest.framework/XCTest"),
            ("App.debug.dylib", MACHO + b"/usr/lib/libXCTestBundleInject.dylib"),
            ("Frameworks/Runner.framework/Runner", MACHO + b"XCTestSuite"),
            ("Frameworks/Runner.framework/Runner", MACHO + b"XCTestDriver"),
            ("Testing", MACHO + b"XCTestSuite"),
            ("App", MACHO + b"PlugIns/AppTests.xctest"),
        ):
            with self.subTest(name=name, data=data):
                self.put(name, data)
                config = self.prepare()
                self.assertIsNone(self.inserted(config))
                self.lacks(config)
                self.put(name, MACHO)
        self.assertEqual(self.inserted(self.prepare()), ON_THE_PHONE)

    def test_a_test_that_runs_twice_in_one_start_keeps_its_worse_result(self) -> None:
        """the entry is there and the app starts its tests by itself too"""
        suite = "Test Suite 'All tests' %s at 2026-12-23 12:00:00.000.\n"
        case = "Test Case '-[T testA]' started.\n%s"
        ends = "Test Case '-[T testA]' %s (0.100 seconds).\n"
        for first, then, result in (
            ("passed", "", "passed"),
            ("passed", "passed", "passed"),
            ("failed", "passed", "failed"),
            ("passed", "failed", "failed"),
            ("failed", "skipped", "failed"),
        ):
            with self.subTest(first=first, then=then):
                log = "".join(
                    suite % "started" + case % (ends % r) + suite % "passed"
                    for r in (first, then)
                    if r
                )
                got = self.count(log)
                self.assertEqual((got["run"], got[result]), (1, 1))
                self.assertIs(got["started_twice"], bool(then))
        log = suite % "started" + case % (ends % "passed") + suite % "passed"
        again = suite % "started" + case % ""
        for stop, result in ("exit", "crashed"), ("suite", "passed"):
            with self.subTest("the second one never ended", stop=stop):
                got = self.count(log + again, stop)
                self.assertEqual((got["run"], got[result]), (1, 1))

    def test_a_swift_testing_run_that_comes_twice_is_told_too(self) -> None:
        run = "Test run started.\n\u2714 Test a() %s after 0.001 seconds.\n"
        once, twice = (
            self.count(run % "passed"),
            self.count(run % "failed" + run % "passed"),
        )
        self.assertEqual((once["run"], once["started_twice"]), (1, False))
        self.assertEqual((twice["failed"], twice["passed"]), (1, 1))
        self.assertIs(twice["started_twice"], True)

    def test_the_note_names_a_double_start_only_when_the_entry_is_ours(self) -> None:
        config = self.prepare()
        self.assertIn("ran twice", ft.test_note(config, 1, True))
        self.assertNotIn("twice", ft.test_note(config, 1, False))
        theirs = {"DYLD_INSERT_LIBRARIES": LOADER}
        config = self.prepare(TestingEnvironmentVariables=theirs)
        self.assertEqual(ft.test_note(config, 1, True), "")

    def count(self, log: str, stop: str = "suite") -> dict[str, Any]:
        with mock.patch.object(ft, "logs", return_value=log):
            return ft.aggregate([{"name": "1", "app_run": "/x", "stop": stop}])

    def test_what_xcode_writes_goes_through_without_a_note(self) -> None:
        mine = "/usr/lib/libRPAC.dylib:" + LOADER
        for where in "TestingEnvironmentVariables", "EnvironmentVariables":
            with self.subTest(where):
                config = self.prepare(**{where: {"DYLD_INSERT_LIBRARIES": mine}})
                self.assertEqual(self.inserted(config), ON_THE_PHONE)
                self.assertEqual(ft.test_note(config, 0), "")

    def test_a_ui_test_and_a_logic_test_need_no_entry(self) -> None:
        """a UI test's runner brings XCTest, and Apple's xctest tool runs a logic test"""
        for kind in "IsUITestBundle", "IsXCTRunnerHostedTestBundle":
            with self.subTest(kind):
                config = self.prepare(**{kind: True})
                self.assertEqual(config["mode"], "hosted")
                self.assertIsNone(self.inserted(config))
                self.assertEqual(ft.test_note(config, 0), "")
        shutil.copytree(self.app, self.products / "App-Runner.app")
        for name, more in (
            ("only the host's name", {"TestHostPath": "__TESTROOT__/App-Runner.app"}),
            ("only an app under test", {"UITargetAppPath": "__TESTROOT__/App.app"}),
        ):
            with self.subTest(name):
                config = self.prepare(**more)
                self.assertIsNone(self.inserted(config))
                self.assertEqual(ft.test_note(config, 0), "")
        logic = self.products / "Logic.xctest"
        logic.mkdir()
        run = self.products / "logic.xctestrun"
        row = {
            "BlueprintName": "Logic",
            "TestBundlePath": "__TESTROOT__/Logic.xctest",
        }
        run.write_bytes(plistlib.dumps({"Logic": row}))
        config = ft.prepare(run)[1]
        self.assertEqual(config["mode"], "logic")
        self.assertEqual(ft.test_note(config, 0), "")


if __name__ == "__main__":
    unittest.main()
