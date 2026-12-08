"""webgl lane: an app's saved WebGL setting, a row the core files (canon/go/adapters/hostfacts/webgl_apps_linux.go), is read by `up`."""

from __future__ import annotations

import ast
import contextlib
import os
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


class ClearState(unittest.TestCase):
    """FROM-webgl-teambox-433 §6: `up --clear-state` is a fresh device for the app, so it forgets the WebGL the app taught
    (DESIGN-webgl-06), as it forgets the learned services; a caller's own setting (up --variant webgl/nowebgl) stays."""

    def setUp(self) -> None:
        self.root = Path(scratch_dir(self.addCleanup))
        tree = ast.parse((HERE.parent / "frostline_core.py").read_text())
        names = {"_webgl_saved", "_webgl_forget_learned"}
        fns: list[ast.stmt] = [
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names
        ]
        self.ns: dict[str, Any] = {
            "AGENT_ROOT": self.root,
            "contextlib": contextlib,
            "os": os,
        }
        exec(
            compile(ast.Module(body=fns, type_ignores=[]), "frostline.py", "exec"),
            self.ns,
        )
        (self.root / "webgl-apps").mkdir()

    def test_a_learned_row_goes_and_a_callers_setting_stays(self) -> None:
        forget: Callable[[str], bool] = self.ns["_webgl_forget_learned"]
        rows = self.root / "webgl-apps"
        (rows / "com.example.learned").write_text("")
        (rows / "com.example.on").write_text("on")
        (rows / "com.example.off").write_text("off")
        self.assertTrue(forget("com.example.learned"))
        self.assertFalse((rows / "com.example.learned").exists())
        self.assertEqual(self.ns["_webgl_saved"]("com.example.learned"), "")
        for kept in ("com.example.on", "com.example.off"):
            self.assertFalse(forget(kept), kept)
            self.assertTrue((rows / kept).is_file(), kept)
        for none in ("com.example.none", "", "..", "../webgl-apps/com.example.on"):
            self.assertFalse(forget(none), none)
        self.assertTrue((rows / "com.example.on").is_file())

    def test_a_link_in_place_of_the_rows_folder_is_not_followed(self) -> None:
        (self.root / "webgl-apps").rmdir()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "com.example.a").write_text("")
        (self.root / "webgl-apps").symlink_to(elsewhere)
        self.assertFalse(self.ns["_webgl_forget_learned"]("com.example.a"))
        self.assertTrue((elsewhere / "com.example.a").exists())

    def test_up_clear_state_forgets_it_beside_the_learned_services(self) -> None:
        src = (HERE.parent / "frostline_commands" / "up_effects.py").read_text()
        block = src[src.index("gone = host._learned_forget(") :]
        block = block[: block.index("# lab 4 L4-0100")]
        self.assertIn(
            'host._webgl_forget_learned(s["app"].get("bundle_id") or "")', block
        )


if __name__ == "__main__":
    unittest.main()
