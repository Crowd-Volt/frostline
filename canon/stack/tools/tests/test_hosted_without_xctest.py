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

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parents[1]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="hosted-"))
import frostline_test as ft  # noqa: E402

LOADER = "__PLATFORMS__/iPhoneSimulator.platform/Developer/usr/lib/libXCTestBundleInject.dylib"
ON_THE_PHONE = "@SIMROOT@/Developer/usr/lib/libXCTestBundleInject.dylib"
MACHO = b"\xcf\xfa\xed\xfe" + bytes(60)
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
        """the name may be in the app or in a library of it, as Xcode's debug builds have it"""
        for name, data in (
            ("App", b"@rpath/XCTest.framework/XCTest"),
            ("App.debug.dylib", b"/usr/lib/libXCTestBundleInject.dylib"),
            ("Frameworks/Runner.framework/Runner", b"XCTestSuite"),
            ("Frameworks/Runner.framework/Runner", b"XCTestDriver"),
            ("App", b"PlugIns/AppTests.xctest"),
        ):
            with self.subTest(name=name, data=data):
                self.put(name, MACHO + data)
                config = self.prepare()
                self.assertIsNone(self.inserted(config))
                self.lacks(config)
                self.put(name, MACHO)
        self.assertEqual(self.inserted(self.prepare()), ON_THE_PHONE)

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
