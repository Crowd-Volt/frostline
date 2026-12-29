"""The stage "Runtime tools" of a setup and of an import: an iOS that brings its own library cache (row 'own_cache') needs no builder for one, and
none is looked for. Both functions are the whole setup, so the stage's own statements are cut out of them and run."""

import ast
import unittest
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parents[2] / "tools"
SAID = "none needed: this iOS brings its own library cache"


class Stage:
    def __init__(self) -> None:
        self.said: list[str] = []

    def ok(self, text: str) -> None:
        self.said.append(text)

    warn = ok


def stage_of(file: str) -> list[ast.stmt]:
    """the statements in the `try` of `with ui.stage("Runtime tools")`"""
    found = [
        inner.body
        for node in ast.walk(ast.parse((TOOLS / file).read_text()))
        if isinstance(node, ast.With)
        and "ui.stage('Runtime tools')" in ast.unparse(node.items[0])
        for inner in node.body
        if isinstance(inner, ast.Try)
    ]
    assert len(found) == 1, (file, len(found))
    return found[0]


class RuntimeToolsStage(unittest.TestCase):
    def run_stage(self, file: str, row: dict[str, Any], **names: object) -> Any:
        prov: dict[str, Any] = {}
        stage = Stage()
        code = compile(ast.Module(stage_of(file), []), file, "exec")
        exec(code, dict(names, row=row, prov=prov, stg=stage, OWN_CACHE=SAID))  # noqa: S102 (our own source)
        return prov, stage.said

    def test_an_ios_with_its_own_cache_gets_no_tools(self) -> None:
        for file in ("frostline_setup.py", "frostline_fetch.py"):
            with self.subTest(file):  # no other name is known here: a look for tools would end in a NameError
                prov, said = self.run_stage(file, {"own_cache": {"uuid": "c" * 32}})
                self.assertEqual(prov, {"runtime_tools": {"skipped": SAID}})
                self.assertEqual(said, [SAID])

    def test_ios_26_5_gets_them(self) -> None:
        got = {"builder": "checked"}
        prov, said = self.run_stage(
            "frostline_setup.py",
            {},
            runtime_tools=lambda *_: got,
            tdir=None,
            final=None,
            digest="d",
        )
        self.assertEqual(prov, {"runtime_tools": got})
        self.assertEqual(said, ["shared-cache builder and order files checked"])
        with self.assertRaises(NameError):
            self.run_stage("frostline_fetch.py", {})


if __name__ == "__main__":
    unittest.main()
