"""webgl lane: an app the core filed as asking for WebGL (canon/go/adapters/hostfacts/webgl_apps_linux.go) is known to `up`."""

from __future__ import annotations

import ast
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent


class Learned(unittest.TestCase):
    def test_learned_is_the_file_the_core_writes(self) -> None:
        root = Path(scratch_dir(self.addCleanup))
        tree = ast.parse((HERE.parent / "frostline_core.py").read_text())
        fns: list[ast.stmt] = [
            n
            for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "_webgl_learned"
        ]
        ns: dict[str, Any] = {"AGENT_ROOT": root}
        exec(compile(ast.Module(body=fns, type_ignores=[]), "frostline.py", "exec"), ns)
        learned: Callable[[str | None], bool] = ns["_webgl_learned"]
        self.assertFalse(learned("com.example.a"))
        (root / "webgl-apps").mkdir()
        (root / "webgl-apps" / "com.example.a").write_text("")
        self.assertTrue(learned("com.example.a"))
        for other in (
            "com.example.b",
            ".",
            "..",
            "../webgl-apps/com.example.a",
            "",
            None,
        ):
            self.assertFalse(learned(other), other)
        core = (
            HERE.parents[2] / "go/adapters/hostfacts/webgl_apps_linux.go"
        ).read_text()
        self.assertIn(
            'openDeviceState(a.State, a.UID, "")', core
        )  # STATE/frostline-agent
        self.assertIn('openShotDirectory(agent, "webgl-apps", a.UID)', core)
        self.assertIn(
            "AGENT_ROOT = STATE\n", (HERE.parent / "frostline_core.py").read_text()
        )


if __name__ == "__main__":
    unittest.main()
