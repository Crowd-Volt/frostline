"""Exercise the real LS-preparation wait with a live prep that never completes."""

import argparse
import ast
import time
import types
import unittest
from pathlib import Path
from typing import Any

SOURCE = Path(__file__).resolve().parents[1] / "frostline_core.py"


class TimeoutTests(unittest.TestCase):
    def test_live_prep_obeys_callers_deadline(self) -> None:
        module = ast.parse(SOURCE.read_text())
        node = next(
            n
            for n in module.body
            if isinstance(n, ast.FunctionDef) and n.name == "_ls_prep_wait"
        )
        namespace: dict[str, Any] = dict(
            time=time,
            Path=Path,
            INSTALLED=True,
            os=types.SimpleNamespace(environ={}),
            LS_WAIT_S=420,
            _ls_kept=lambda app: False,
            _ls_prep_live=lambda: {"app": {"source": "synthetic.app"}},
            UIO=types.SimpleNamespace(live=False),
            GFLAGS={"quiet": True},
            host_cpus=lambda: [0],
            _device_pids=lambda prep: ([], []),
        )
        exec(
            compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"),
            namespace,
        )
        start = time.monotonic()
        result = namespace["_ls_prep_wait"](
            argparse.Namespace(app="synthetic.app", variant="services"),
            deadline=start + 0.05,
        )
        self.assertLess(time.monotonic() - start, 0.3)
        self.assertTrue(result["prep_live"])
        self.assertFalse(result["kept"])


if __name__ == "__main__":
    unittest.main()
