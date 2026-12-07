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


if __name__ == "__main__":
    unittest.main()
