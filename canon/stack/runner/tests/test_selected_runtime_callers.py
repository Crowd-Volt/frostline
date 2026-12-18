"""Every lab probe that loads ui-frame-probe's run.py calls its selected_runtime() with the parameters it takes.

The probes are run by hand on a lab, never by a gate, so a signature change there broke them only at their next run (SEC-3145:
the runtime stopped taking `formal`, and seven probes still passed it, a TypeError before any step). This reads the calls, so a
change to the signature fails here first."""

import ast
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
DEFINER = REPO / "runtime" / "ui-frame-probe" / "run.py"


def params(path: Path) -> list[str]:
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.FunctionDef) and node.name == "selected_runtime":
            return [a.arg for a in node.args.args]
    raise AssertionError(f"{path} defines no selected_runtime")


def calls(path: Path) -> list[tuple[int, int, list[str | None]]]:
    """(line, positional count, keyword names) of each `<module>.selected_runtime(...)` call"""
    out = []
    for node in ast.walk(ast.parse(path.read_text())):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "selected_runtime"
        ):
            out.append((node.lineno, len(node.args), [k.arg for k in node.keywords]))
    return out


class ProbesCallTheRuntimeSelectorAsItIsDefined(unittest.TestCase):
    def test_every_caller_passes_the_parameters_it_takes(self) -> None:
        want = params(DEFINER)
        callers = [
            p
            for p in sorted((REPO / "runtime").glob("*/*.py"))
            if "ui-frame-probe/run.py" in p.read_text(errors="replace") and p != DEFINER
        ]
        # the shipped caller and at least three more: 11 in the private tree, 4 in the public one (the others are lab probes)
        self.assertIn(REPO / "runtime" / "app-runner" / "run.py", callers)
        self.assertGreaterEqual(
            len(callers), 4, "the probes that load ui-frame-probe were not found"
        )
        wrong = []
        for path in callers:
            for line, positional, keywords in calls(path):
                if keywords or positional != len(want):
                    rel = path.relative_to(REPO)
                    wrong.append(
                        f"{rel}:{line} passes {positional} (+{keywords}), it takes {want}"
                    )
        self.assertEqual(wrong, [])


if __name__ == "__main__":
    unittest.main()
