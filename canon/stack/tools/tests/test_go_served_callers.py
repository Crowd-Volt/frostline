"""The verbs the Go core serves (verbs/*.json impl "go") have no Python path: this CLI only declares their arguments and refuses them
(`core_only`). A caller in this tree that ran one as a child of this CLI would get that refusal, so it goes through the installed
front. This test holds the set, the router and every caller to that."""

import ast
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault("FROSTLINE_STATE", _state.name)
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402

RUNNERS = {"run", "Popen", "check_output", "check_call", "call", "_bg_launch"}
PROCESS = ("subprocess", "host.subprocess")


def go_verbs() -> set[str]:
    found = set()
    for path in (TOOLS / "verbs").glob("*.json"):
        source = json.loads(path.read_text())
        if (
            isinstance(source, dict)
            and source.get("impl") == "go"
            and not source["name"].startswith("_")
        ):
            found.add(source["name"])
    return found


def callee(node: ast.Call) -> str:
    return (
        node.func.attr
        if isinstance(node.func, ast.Attribute)
        else getattr(node.func, "id", "")
    )


def runs_a_process(node: ast.Call) -> bool:
    """subprocess.run(...) and its kin, or the bg job's _bg_launch(...); a local helper called run() is not one"""
    if isinstance(node.func, ast.Name):
        return node.func.id == "_bg_launch"
    return (
        callee(node) in RUNNERS and ast.unparse(node.func.value) in PROCESS
        if isinstance(node.func, ast.Attribute)
        else False
    )


def from_the_front(elements: list[ast.expr]) -> bool:
    return bool(elements) and "front" in ast.unparse(elements[0]).lower()


def verb_literals(node: ast.AST) -> list[str]:
    """the Go-served verbs named as elements of a list written in NODE, leaving out what via_front wraps"""
    out: list[str] = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.Call) and callee(child) in (
            "via_front",
            "dispatch_argv",
        ):
            continue
        if isinstance(child, ast.List) and not from_the_front(child.elts):
            for element in child.elts[:6]:
                if isinstance(element, ast.Constant) and element.value in F.GO_SERVED:
                    out.append(str(element.value))
        out.extend(verb_literals(child))
    return out


class GoServedCallers(unittest.TestCase):
    def test_the_set_is_the_manifests_go_verbs(self) -> None:
        self.assertEqual(set(F.GO_SERVED), go_verbs())

    def test_the_code_mode_router_reads_the_same_set(self) -> None:
        import frostline_client_main as client

        self.assertEqual(client.go_served_verbs(), F.GO_SERVED)

    def test_the_router_sends_a_served_verb_to_the_front_only_on_an_installed_kit(
        self,
    ) -> None:
        me = ["python", "-B", "frostline.py", "--device", "bgcache"]
        with mock.patch.object(F, "INSTALLED", True):
            self.assertEqual(
                F.via_front(me, ["ui-tree"]),
                [F.KIT_FRONT, "--device", "bgcache", "ui-tree"],
            )
            self.assertEqual(F.via_front(me, ["status", "a"]), [*me, "status", "a"])
        with mock.patch.object(F, "INSTALLED", False):
            self.assertEqual(F.via_front(me, ["ui-tree"]), [*me, "ui-tree"])

    def test_a_child_verb_the_core_serves_runs_through_the_front(self) -> None:
        seen = []

        def run(argv: list[str], **_kw: object) -> mock.Mock:
            seen.append(argv)
            return mock.Mock(returncode=0, stdout=b'{"ok": true}', stderr=b"")

        with (
            mock.patch.object(F, "INSTALLED", True),
            mock.patch.object(F.subprocess, "run", run),
        ):
            F._capture_child(["find", "--unique", "Done"], 5, mock.Mock())
            F._capture_child(["status", "a"], 5, mock.Mock())
        self.assertEqual(seen[0][0], F.KIT_FRONT)
        self.assertEqual(seen[1][0], sys.executable)

    def test_a_launch_that_ends_its_own_session_does_it_through_the_front(self) -> None:
        # r17c (canary-lite lab 6): the cache build ended its warm-up with `me + down_own(...)`: this CLI refused the `down` (exit 2)
        # and the warm-up stayed live its 23 minutes, holding the device against the update's rollback and every later wait
        me = ["python", "-B", "frostline.py", "--device", "bgcache"]
        want = [
            "down",
            "--session",
            "bgcache-1",
            "--why",
            "cache build: its own launch",
        ]
        with mock.patch.object(F, "INSTALLED", True):
            self.assertEqual(
                F.down_own(me, "bgcache-1", "cache build: its own launch"),
                [F.KIT_FRONT, "--device", "bgcache", *want],
            )
            self.assertIsNone(F.down_own(me, None, "never after a busy refusal"))
        with mock.patch.object(F, "INSTALLED", False):
            self.assertEqual(
                F.down_own(me, "bgcache-1", "cache build: its own launch"),
                [*me, *want],
            )

    def test_no_caller_puts_a_down_in_front_of_this_cli_by_hand(self) -> None:
        # `cli + down_own(...)`: down_own now returns the whole command line (the front on an installed kit)
        bad = []
        for path in sorted(TOOLS.rglob("*.py")):
            rel = path.relative_to(TOOLS)
            if rel.parts[0] in ("tests", "verbs", "resident-worker"):
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.BinOp) and any(
                    isinstance(side, ast.Call) and callee(side) == "down_own"
                    for side in (node.left, node.right)
                ):
                    bad.append(f"{rel}:{node.lineno}")
        self.assertEqual(
            bad, [], "down_own(...) already carries the CLI to run: do not add one"
        )

    def test_no_caller_runs_a_served_verb_as_a_child_of_this_cli(self) -> None:
        bad = []
        for path in sorted(TOOLS.rglob("*.py")):
            rel = path.relative_to(TOOLS)
            if rel.parts[0] in ("tests", "verbs", "resident-worker"):
                continue
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and runs_a_process(node):
                    for argument in node.args:
                        named = verb_literals(
                            ast.Module(body=[ast.Expr(argument)], type_ignores=[])
                        )
                        if named:
                            bad.append(
                                f"{rel}:{node.lineno} runs {named} without via_front"
                            )
        self.assertEqual(
            bad,
            [],
            "a verb the Go core serves reached through this CLI: use via_front(...) or the installed front",
        )


if __name__ == "__main__":
    unittest.main()
