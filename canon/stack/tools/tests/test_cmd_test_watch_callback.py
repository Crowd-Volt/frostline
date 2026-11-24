"""`frostline test` hands watch() a launch_failed callback that watch() calls with no arguments.

B10 (canon 4.37.18) build: every `test --variant pbrec` (XCTest prebuilt recording) stopped with an internal TypeError,
"_cmd_test.<locals>.launch_failed() missing 2 required positional arguments: 'iname' and 'app_run'", because _cmd_test
passed its two-argument helper itself. The callback must need no arguments: a partial that binds both, or a bare lambda.
"""

import ast
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]


def _bound_callback(value: ast.expr) -> bool:
    if isinstance(value, ast.Lambda):
        return not value.args.args and not value.args.posonlyargs
    if isinstance(value, ast.Call):
        name = ast.unparse(value.func)
        return name in {"functools.partial", "partial"} and len(value.args) == 3
    return False


class WatchCallback(unittest.TestCase):
    def test_watch_calls_launch_failed_without_arguments(self) -> None:
        tree = ast.parse((TOOLS / "frostline_test.py").read_text())
        watch = next(
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name == "watch"
        )
        calls = [
            n
            for n in ast.walk(watch)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "launch_failed"
        ]
        self.assertTrue(calls)
        self.assertTrue(all(not c.args and not c.keywords for c in calls))

    def test_cmd_test_passes_a_zero_argument_callback(self) -> None:
        tree = ast.parse((TOOLS / "frostline_commands/lifecycle.py").read_text())
        found = [
            kw.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "watch"
            for kw in node.keywords
            if kw.arg == "launch_failed"
        ]
        self.assertTrue(found, "no watch(..., launch_failed=...) call in lifecycle.py")
        for value in found:
            self.assertTrue(
                _bound_callback(value),
                f"watch() calls launch_failed() with no arguments; got {ast.unparse(value)}",
            )


if __name__ == "__main__":
    unittest.main()
