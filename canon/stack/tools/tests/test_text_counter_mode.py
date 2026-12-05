"""The device's text counter is written by both sides: Python (`counter_set`, e.g. the ready check of an `up`) and the core,
which refuses one its group or others may write (canon/go/adapters/hostfacts/ref_frame_linux.go ownedRegular). Under a umask
of 002 the Python writer left such a file, and `open-url` right after `up` failed as device-failed until a `look`."""

from __future__ import annotations

import ast
import os
import stat
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent


def writer(root: Path) -> Callable[[dict[str, str], str, int], None]:
    tree = ast.parse((HERE.parent / "frostline_core.py").read_text())
    fns: list[ast.stmt] = [
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "counter_set"
    ]
    ns: dict[str, Any] = {
        "os": os,
        "counter_path": lambda s, name: root / (name + "-s1.n"),
    }
    exec(compile(ast.Module(body=fns, type_ignores=[]), "frostline.py", "exec"), ns)
    return ns["counter_set"]


class CounterMode(unittest.TestCase):
    def test_no_umask_leaves_a_counter_the_core_refuses(self) -> None:
        root = Path(scratch_dir(self.addCleanup))
        counter_set = writer(root)
        self.addCleanup(os.umask, os.umask(0o002))
        for umask, value in ((0o002, 2), (0o000, 3), (0o077, 4)):
            os.umask(umask)
            counter_set({}, "text", value)
            made = root / "text-s1.n"
            self.assertEqual(made.read_text(), str(value))
            self.assertEqual(stat.S_IMODE(made.stat().st_mode) & 0o022, 0, oct(umask))

    def test_a_leftover_staging_file_does_not_keep_its_mode(self) -> None:
        root = Path(scratch_dir(self.addCleanup))
        left = root / "text-s1.tmp"
        left.write_text("999999")
        left.chmod(0o664)
        writer(root)({}, "text", 5)
        made = root / "text-s1.n"
        self.assertEqual(made.read_text(), "5")
        self.assertEqual(stat.S_IMODE(made.stat().st_mode) & 0o022, 0)


if __name__ == "__main__":
    unittest.main()
