"""C143 contract regression, entirely synthetic products/platform, no Apple payload."""

import importlib.util
import os
import plistlib
import tempfile
import unittest
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parents[1]
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parents[1]))


def _load(name: str, path: Path) -> Any:  # noqa: ANN401 - a module loaded by path: its attributes are what the tests use
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ft = _load("frostline_test", TOOLS / "frostline_test.py")


class PrepareUITests(unittest.TestCase):
    def test_two_flattened_products_keep_platform_and_products_immutable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ft.APPS_ROOT = root / "state/frostline-apps"
            platform = root / "derived/resources"
            runner = platform / "Developer/Library/Xcode/Agents/XCTRunner.app"
            runner.mkdir(parents=True)
            plist = runner / "Info.plist"
            original = plistlib.dumps(
                {
                    "CFBundleExecutable": "$(WRAPPEDPRODUCTNAME)",
                    "CFBundleIdentifier": "$(PRODUCT_BUNDLE_IDENTIFIER)",
                }
            )
            plist.write_bytes(original)
            (runner / "XCTRunner").write_text("synthetic runner")
            (runner / "Frameworks/PlatformDependency.framework").mkdir(parents=True)
            (runner / "Frameworks/PlatformDependency.framework/payload").write_text(
                "synthetic platform dependency"
            )
            own = ["-DisableDiagnosticScreenshots", "NO"]  # the target's own word stays
            for name, given, passed in (
                ("First", ["-seed", "1"], ["-seed", "1", own[0], "YES"]),
                ("Second", own, own),
            ):
                products = root / name
                (products / f"{name}.xctest").mkdir(parents=True)
                (products / f"{name}.xctest/test").write_text(name)
                (products / "Frameworks/OwnDependency.framework").mkdir(parents=True)
                (products / "Frameworks/OwnDependency.framework/payload").write_text(
                    name
                )
                app = products / f"{name}.app"
                app.mkdir()
                (app / "Info.plist").write_bytes(
                    plistlib.dumps(
                        {
                            "CFBundleExecutable": name,
                            "CFBundleIdentifier": "example.test." + name,
                        }
                    )
                )
                target = dict(
                    BlueprintName=name,
                    IsAppHostedTestBundle=True,
                    IsUITestBundle=True,
                    TestHostPath="__TESTROOT__/Absent.app",
                    TestBundlePath=f"__TESTHOST__/PlugIns/{name}.xctest",
                    UITargetAppPath=f"__TESTROOT__/{name}.app",
                    CommandLineArguments=given,
                )
                xr = products / "tests.xctestrun"
                xr.write_bytes(plistlib.dumps({name: target}))
                before = ft._entries(products)
                out, cfg = ft.prepare(xr, platform=platform)
                host = out / "expanded/XCTRunner.app"
                info = plistlib.loads((host / "Info.plist").read_bytes())
                self.assertEqual(info["CFBundleExecutable"], "XCTRunner")
                self.assertEqual(
                    (host / f"PlugIns/{name}.xctest/test").read_text(), name
                )
                self.assertEqual(
                    (host / "Frameworks/OwnDependency.framework/payload").read_text(),
                    name,
                )
                self.assertTrue(
                    (host / "Frameworks/PlatformDependency.framework/payload").is_file()
                )
                self.assertEqual(cfg["ui_target"]["bundle_id"], "example.test." + name)
                self.assertEqual(cfg["arguments"], passed)
                self.assertIn(
                    "@SIMROOT@/Developer/Library/PrivateFrameworks",
                    cfg["child_env"]["DYLD_FRAMEWORK_PATH"],
                )
                self.assertEqual(plist.read_bytes(), original)
                self.assertEqual(ft._entries(products), before)

    def test_only_identifiers_reach_helper_without_mutating_the_configuration(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stack = root / "stack"
            (stack / "xct").mkdir(parents=True)
            helper = stack / "xct/helper.dylib"
            helper.write_text("synthetic helper")
            metadata = stack / "xct/helper.json"
            metadata.write_text(
                __import__("json").dumps(
                    {"dylib": helper.name, "sha256": ft.sha(helper)}
                )
            )
            old_stack, old_metadata = ft.STACK, ft.HELPER_JSON
            ft.STACK, ft.HELPER_JSON = stack, metadata
            try:
                cfg = dict(
                    mode="hosted",
                    module="ExampleTests",
                    child_env={},
                    env={},
                    only_identifiers=[
                        "First/testOne",
                        "ExampleTests.Second/testTwo",
                        "Third/three()",
                        "Fourth",
                    ],
                )
                configured = ft.configure(cfg, root / "skip.txt")
                self.assertEqual(
                    (root / "only.txt").read_text(),
                    # Xcode writes no module; XCTest finds some names only with it, and runs a method once for each spelling
                    "First/testOne\nExampleTests.Second/testTwo\n"
                    "Third/three()\nExampleTests.Third/three()\nFourth\nExampleTests.Fourth\n",
                )
                self.assertEqual(
                    configured["child_env"]["FROSTLINE_XCT_ONLY_FILE"],
                    ft.DARWIN + str(root / "only.txt"),
                )
                self.assertNotIn("FROSTLINE_XCT_ONLY_FILE", cfg["child_env"])
            finally:
                ft.STACK, ft.HELPER_JSON = old_stack, old_metadata


if __name__ == "__main__":
    unittest.main()
