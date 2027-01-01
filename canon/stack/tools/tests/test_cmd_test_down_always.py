"""`frostline test` stops the device at the end of every iteration, whatever ended it.

Lab 4, 12-07: the core's session store did not answer for 10 s while a test watched its
app; the SessionStoreError left the watch block of _cmd_test's loop, now _test_starts, and skipped the iteration's `down`, so the device ran out its whole lease
(21 minutes) and the next 44 `test` calls on it were refused as busy. The down now runs in the watch block's `finally`.
"""

import ast
import builtins
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]


def _test_starts() -> ast.FunctionDef:
    tree = ast.parse((TOOLS / "frostline_commands/lifecycle.py").read_text())
    return next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_test_starts"
    )


WHY = "test: the iteration is over"


def _says(nodes: list[ast.stmt], text: str) -> int:
    return sum(
        isinstance(n, ast.Constant) and n.value == text
        for s in nodes
        for n in ast.walk(s)
    )


def _watch_try(fn: ast.FunctionDef) -> ast.Try:
    (found,) = [
        t
        for t in ast.walk(fn)
        if isinstance(t, ast.Try)
        and any(
            isinstance(c, ast.Call) and ast.unparse(c.func) == "ft.watch"
            for s in t.body
            for c in ast.walk(s)
        )
    ]
    return found


class CmdTestDownsInFinally(unittest.TestCase):
    def test_the_iteration_down_runs_in_the_watch_blocks_finally(self) -> None:
        fn = _test_starts()
        final = _watch_try(fn).finalbody
        self.assertEqual(_says(final, WHY), 1, "the iteration's down is in the finally")
        self.assertIn("same_ctx.__exit__", ast.unparse(ast.Module(final, [])))
        self.assertEqual(
            _says(fn.body, WHY), 1, "one way: no second down outside the finally"
        )

    def test_the_down_names_the_iterations_own_session(self) -> None:
        """MEASURED 12-23: the core was killed in a test, somebody did `down` and `up`, and the runner, which had outlived the
        core, saw its phone gone and stopped the new one."""
        (words,) = [
            [ast.unparse(x) for x in n.elts]
            for s in _watch_try(_test_starts()).finalbody
            for n in ast.walk(s)
            if isinstance(n, ast.List)
            and any(isinstance(x, ast.Constant) and x.value == WHY for x in n.elts)
        ]
        self.assertEqual(words[words.index("'--session'") + 1], "iname")

    def test_the_finally_reads_only_names_bound_before_the_try(self) -> None:
        """an error early in the watch block must not turn into a NameError in the finally, which would hide it."""
        fn = _test_starts()
        watch = _watch_try(fn)
        loop = next(
            n for n in ast.walk(fn) if isinstance(n, ast.For) and watch in n.body
        )
        start = fn.body.index(loop) if loop in fn.body else len(fn.body)

        def stored(nodes: list[ast.stmt]) -> set[str]:
            return {
                n.id
                for s in nodes
                for n in ast.walk(s)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
            } | {
                h.name
                for s in nodes
                for h in ast.walk(s)
                if isinstance(h, ast.ExceptHandler) and h.name
            }

        module = ast.parse((TOOLS / "frostline_commands/lifecycle.py").read_text())
        known = (
            stored(
                loop.body[: loop.body.index(watch)]
            )  # bound in this iteration before the try
            | stored(fn.body[:start])  # bound in the function before the loop
            | stored(watch.finalbody)  # bound in the finally itself
            | {a.arg for a in [*fn.args.args, *fn.args.kwonlyargs]}
            | {
                (a.asname or a.name).split(".")[0]
                for n in module.body
                if isinstance(n, (ast.Import, ast.ImportFrom))
                for a in n.names
            }
            | {
                n.name
                for n in module.body
                if isinstance(n, (ast.FunctionDef, ast.ClassDef))
            }
            | {n.name for n in fn.body[:start] if isinstance(n, ast.FunctionDef)}
            | set(dir(builtins))
        )
        if isinstance(loop.target, ast.Name):
            known.add(loop.target.id)
        read = {
            n.id
            for s in watch.finalbody
            for n in ast.walk(s)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
        }
        self.assertEqual(
            read - known, set(), "names the finally reads that may be unbound"
        )
        for name in ("same_ctx", "app_run", "stop"):
            self.assertIn(
                name,
                stored(loop.body[: loop.body.index(watch)]),
                f"{name} is read in the finally",
            )

    def test_the_error_itself_still_reaches_the_caller(self) -> None:
        """the finally stops the device; the call still fails (one app fails, not every later one on the device)."""
        watch = _watch_try(_test_starts())
        self.assertEqual(watch.handlers, [])
        self.assertFalse(
            any(isinstance(n, ast.Return) for s in watch.finalbody for n in ast.walk(s))
        )


if __name__ == "__main__":
    unittest.main()
