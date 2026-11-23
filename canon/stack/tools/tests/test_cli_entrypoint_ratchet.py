"""Keep the legacy entry point shrinking as verbs move to the registry."""

import ast
import json
import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
ENTRY = Path("canon/stack/tools/frostline.py")
CAP = ENTRY.with_name("cli_entrypoint_cap.json")


def size(source: str) -> tuple[int, int]:
    functions = sum(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        for node in ast.walk(ast.parse(source))
    )
    return len(source.splitlines()), functions


def verbs(source: str) -> set[str]:
    names = set[str]()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("cmd_"):
            names.add(node.name)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_parser"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            names.add(node.args[0].value)
    return names


def base_file(path: Path) -> str:
    if not (ROOT / ".git").exists():
        return ""
    base = os.environ.get("FROSTLINE_CLI_QUALITY_BASE", "origin/main")
    result = subprocess.run(
        ["git", "show", f"{base}:{path.as_posix()}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return result.stdout if result.returncode == 0 else ""


class EntrypointRatchet(unittest.TestCase):
    def test_entrypoint_shrinks(self) -> None:
        source = (ROOT / ENTRY).read_text()
        cap = json.loads((ROOT / CAP).read_text())
        lines, functions = size(source)
        self.assertLessEqual(lines, cap["lines"])
        self.assertLessEqual(functions, cap["functions"])
        self.assertFalse(verbs(source) - set(cap["verbs"]))
        recorded = base_file(CAP)
        if recorded:
            previous = json.loads(recorded)
            self.assertLessEqual(cap["lines"], previous["lines"])
            self.assertLessEqual(cap["functions"], previous["functions"])
            self.assertFalse(set(cap["verbs"]) - set(previous["verbs"]))
            base_lines, base_functions = size(base_file(ENTRY))
            self.assertLessEqual(lines, base_lines)
            self.assertLessEqual(functions, base_functions)
