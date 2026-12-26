"""An app that brings a File Provider extension starts with iOS's hosted services: it is the one need a bundle names, and the only way
they come on by themselves. The launch (runner/launch.py) and the core (which registers the app beforehand) each read it.
Run: python3 -m unittest canon/stack/tools/tests/test_file_provider_services.py"""

import ast
import importlib
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TOOLS), str(TOOLS.parent / "runner")]
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-file-provider-"))

import frostline_core as core  # noqa: E402

launch = importlib.import_module("launch")


def launch_decides(app_directory: Path, tokens: set[str]) -> tuple[object, object]:
    """(why this app needs them, whether they come on) as `launch.py --app` decides it: the statements of its main() that set the two
    names, run by themselves"""
    decided = {"services_auto", "services_on"}
    source = (TOOLS.parent / "runner/launch.py").read_text()

    def sets_one(node: ast.stmt) -> bool:
        return any(
            isinstance(n, ast.Name) and n.id in decided and isinstance(n.ctx, ast.Store)
            for n in ast.walk(node)
        )

    (main,) = [
        n
        for n in ast.parse(source).body
        if isinstance(n, ast.FunctionDef) and n.name == "main"
    ]
    steps: list[ast.stmt] = [n for n in main.body if sets_one(n)]
    names = {
        **vars(launch),
        "args": SimpleNamespace(xct=None, app_directory=str(app_directory)),
        "tokens": tokens,
        "base_layer_default": True,
        "xct_hosted_run": False,
    }
    exec(compile(ast.Module(body=steps, type_ignores=[]), "launch.py", "exec"), names)  # noqa: S102
    return names["services_auto"], names["services_on"]


class FileProvider(unittest.TestCase):
    def app(self, **extensions: str) -> Path:
        """an app as `up` hands it to the launch, with an extension of each name and point"""
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, point in extensions.items():
            ex = folder / "expanded/Notes.app/PlugIns" / f"{name}.appex"
            ex.mkdir(parents=True)
            (ex / "Info.plist").write_bytes(
                plistlib.dumps({"NSExtension": {"NSExtensionPointIdentifier": point}})
            )
        (folder / "expanded/Notes.app").mkdir(parents=True, exist_ok=True)
        return folder

    def test_both_see_the_need(self) -> None:
        app = self.app(
            Awidget="com.apple.widgetkit-extension",
            Files="com.apple.fileprovider-nonui",
        )
        need = "File Provider extension Files.appex"
        self.assertEqual(launch_decides(app, set()), (need, True))
        self.assertEqual(core._app_needs_services(app / "expanded/Notes.app"), need)

    def test_a_variant_that_speaks_of_them_decides_alone(self) -> None:
        app = self.app(Files="com.apple.fileprovider-nonui")
        for token, on in (
            ("services", True),
            ("noservices", False),
            ("noautoservices", False),
        ):
            self.assertEqual(launch_decides(app, {token}), (None, on), token)

    def test_no_other_app_needs_them(self) -> None:
        for app in (self.app(), self.app(Awidget="com.apple.widgetkit-extension")):
            self.assertEqual(launch_decides(app, set()), (None, False))
            self.assertIsNone(core._app_needs_services(app / "expanded/Notes.app"))


if __name__ == "__main__":
    unittest.main()
