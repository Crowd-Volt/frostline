"""Keep the legacy look entry confined to Code Mode's run-session."""

import ast
import json
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]


class NativeLookRouteTest(unittest.TestCase):
    def test_look_has_one_public_route(self) -> None:
        verb = json.loads((TOOLS / "verbs" / "look.json").read_text())
        self.assertEqual(verb["impl"], "go")

    def test_python_look_requires_run_session(self) -> None:
        tree = ast.parse((TOOLS / "frostline_core.py").read_text())
        main = next(
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"
        )
        assert isinstance(main, ast.FunctionDef)
        branches = [
            n
            for n in ast.walk(main)
            if isinstance(n, ast.If)
            and ast.unparse(n.test) == "a.cmd == 'look'"
            and any(
                isinstance(x, ast.Call) and ast.unparse(x.func) == "cmd_look"
                for x in ast.walk(n)
            )
        ]
        self.assertEqual(len(branches), 1)
        gate, call = branches[0].body
        assert isinstance(gate, ast.If)
        self.assertEqual(
            ast.unparse(gate.test), "session_limit is None and (not core_look_call())"
        )
        self.assertIsInstance(gate.body[0], ast.Raise)
        self.assertEqual(ast.unparse(call), "out = cmd_look(a)")
        for source in TOOLS.glob("*.py"):
            names = [
                n.id
                for n in ast.walk(ast.parse(source.read_text()))
                if isinstance(n, ast.Name) and n.id == "cmd_look"
            ]
            self.assertEqual(
                len(names), int(source.name == "frostline_core.py"), source.name
            )
