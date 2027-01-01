import ast
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

SOURCE = Path(__file__).resolve().parents[1] / "frostline_core.py"


class Failure(Exception):
    def __init__(self, kind: str, *args: object, **kwargs: object) -> None:
        super().__init__(kind, *args)
        self.kind = kind


class PreparationDeadlineTests(unittest.TestCase):
    def test_slow_external_preparation_is_bounded_and_reaped(self) -> None:
        tree = ast.parse(SOURCE.read_text())
        node = next(
            n
            for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "_run_up_preparation"
        )
        namespace: dict[str, Any] = dict(
            time=time, subprocess=subprocess, Path=Path, Fail=Failure
        )
        exec(
            compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"),
            namespace,
        )
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "pid"
            code = f"import os,time;from pathlib import Path;Path({str(marker)!r}).write_text(str(os.getpid()));time.sleep(10)"
            start = time.monotonic()
            with self.assertRaises(Failure) as caught:
                namespace["_run_up_preparation"](
                    [sys.executable, "-c", code], start + 1.0, capture_output=True
                )
            self.assertEqual(caught.exception.kind, "timeout")
            self.assertLess(time.monotonic() - start, 3)
            pid = int(marker.read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_a_step_beside_the_others_answers_or_ends(self) -> None:
        tree = ast.parse(SOURCE.read_text())
        node = next(
            n
            for n in tree.body
            if isinstance(n, ast.ClassDef) and n.name == "_UpPreparation"
        )
        names: dict[str, Any] = dict(
            time=time, subprocess=subprocess, Path=Path, Fail=Failure
        )
        exec(
            compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"),
            names,
        )
        begin = names["_UpPreparation"]
        said = begin(
            [
                sys.executable,
                "-c",
                "import os,sys; print('x' * 200000); print(os.getcwd(), file=sys.stderr); sys.exit(3)",
            ],
            cwd="/",
        )
        try:
            got = said.result(time.monotonic() + 20)
        finally:
            said.end()
        self.assertEqual(
            (got.returncode, len(got.stdout), got.stderr), (3, 200001, "/\n")
        )
        self.assertIs(said.result(0), got)  # asked again: the same answer
        for how in ("result", "end"):
            with self.subTest(how):
                slow = begin(
                    [sys.executable, "-c", "import time; time.sleep(30)"], cwd="/"
                )
                started = time.monotonic()
                if how == "result":
                    with self.assertRaises(Failure) as caught:
                        slow.result(started + 0.2)
                    self.assertEqual(caught.exception.kind, "timeout")
                else:
                    slow.end()
                self.assertLess(time.monotonic() - started, 5)
                with self.assertRaises(ProcessLookupError):
                    os.kill(slow.proc.pid, 0)


if __name__ == "__main__":
    unittest.main()
