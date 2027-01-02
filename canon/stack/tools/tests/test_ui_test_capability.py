import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path) -> Any:  # noqa: ANN401 - a module loaded by path: its attributes are what the tests use
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = _load("setup", TOOLS / "frostline_setup.py")


class CapabilityTests(unittest.TestCase):
    def test_missing_then_present_runtime_and_helpers(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, FROSTLINE_HOME=tmp, FROSTLINE_STATE=tmp),
        ):
            root = Path(tmp)
            self.assertTrue(setup.ui_test_capability()["supported"])
            self.assertFalse(setup.ui_test_capability()["ready"])
            self.assertNotIn("experimental", setup.ui_test_capability())
            resources = root / "xct/resources/Developer"
            for rel in (
                "Library/Xcode/Agents/XCTRunner.app/XCTRunner",
                "Library/Frameworks/XCTest.framework/XCTest",
                "Library/Frameworks/XCUIAutomation.framework/XCUIAutomation",
                "Library/PrivateFrameworks/XCTAutomationSupport.framework/XCTAutomationSupport",
            ):
                p = resources / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("synthetic")
            (root / "machine.json").write_text(
                json.dumps({"derived": {"additions-xct": {"path": str(root / "xct")}}})
            )
            self.assertFalse(setup.ui_test_capability()["ready"])
            (root / "prebuilt").mkdir()
            (root / "prebuilt/index.json").write_text(
                json.dumps(
                    {
                        "ax-systemwide-compile hash": ["blob"],
                        "ax-systemwide-link hash": ["blob"],
                    }
                )
            )
            self.assertTrue(setup.ui_test_capability()["ready"])


if __name__ == "__main__":
    unittest.main()
