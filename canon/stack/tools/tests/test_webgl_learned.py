"""webgl lane: an app's saved WebGL setting, a row the core files (canon/go/adapters/hostfacts/webgl_apps_linux.go), is read by `up`."""

from __future__ import annotations

import ast
import contextlib
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent


class Saved(unittest.TestCase):
    def test_the_setting_is_the_row_the_core_writes(self) -> None:
        root = Path(scratch_dir(self.addCleanup))
        tree = ast.parse((HERE.parent / "frostline_core.py").read_text())
        fns: list[ast.stmt] = [
            n
            for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "_webgl_saved"
        ]
        ns: dict[str, Any] = {"AGENT_ROOT": root, "contextlib": contextlib}
        exec(compile(ast.Module(body=fns, type_ignores=[]), "frostline.py", "exec"), ns)
        saved: Callable[[str | None], str] = ns["_webgl_saved"]
        self.assertEqual(saved("com.example.a"), "")
        (root / "webgl-apps").mkdir()
        row = root / "webgl-apps" / "com.example.a"
        for word, setting in (
            ("", "learned"),
            ("on", "set"),
            ("off", "off"),
            ("??", ""),
        ):
            row.write_text(word)
            self.assertEqual(saved("com.example.a"), setting, word)
        row.write_text("")
        for other in (
            "com.example.b",
            ".",
            "..",
            "../webgl-apps/com.example.a",
            "",
            None,
        ):
            self.assertEqual(saved(other), "", other)
        core = (
            HERE.parents[2] / "go/adapters/hostfacts/webgl_apps_linux.go"
        ).read_text()
        self.assertIn(
            'openDeviceState(a.State, a.UID, "")', core
        )  # STATE/frostline-agent
        self.assertIn('const webGLRows = "webgl-apps"', core)
        self.assertIn("openShotDirectory(agent, webGLRows, a.UID)", core)
        self.assertIn('webGLSetOn  = "on"', core)
        self.assertIn('webGLSetOff = "off"', core)
        self.assertIn(
            "AGENT_ROOT = STATE\n", (HERE.parent / "frostline_core.py").read_text()
        )


if __name__ == "__main__":
    unittest.main()
