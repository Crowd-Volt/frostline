"""REVIEW-1708 S2: the root half of a served forward never reads the remote stream.

A served forward runs `sudo -n python3 -I -B frostline_mount.py forward-run ...` from the member's forward broker. Its stdin is the
laptop's byte stream, relayed by serve and the broker. The broker's unit does not contain uid 0 (measured: PID 1 and root-owned
files are reachable from inside it), so the boundary is that root never parses those bytes: `default_launch` leaves stdin
inherited for the svc agent, and nothing in the root supervisor reads, peeks at or waits on fd 0. A refactor that makes the
supervisor read the stream (a handshake, "read until EOF to detect the end") fails here."""

import ast
import os
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = Path(HERE, "..")
SOURCES = (
    "frostline_forward_lease.py",
)  # the root helper the broker runs; frostline_mount.py only dispatches to it


def _source(name: str) -> ast.AST:
    return ast.parse(Path(TOOLS, name).read_text(), filename=name)


class RootNeverReadsTheStream(unittest.TestCase):
    def test_no_read_of_stdin_or_fd_zero_in_the_root_supervisor(self) -> None:
        for name in SOURCES:
            for node in ast.walk(_source(name)):
                where = f"{name}:{getattr(node, 'lineno', '?')}"
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "sys"
                    and node.attr in ("stdin", "__stdin__")
                ):
                    self.fail(
                        f"{where}: sys.{node.attr} is the remote stream; root must not touch it"
                    )
                if isinstance(node, ast.Call):
                    func = node.func
                    called = (
                        func.attr
                        if isinstance(func, ast.Attribute)
                        else getattr(func, "id", "")
                    )
                    first = node.args[0] if node.args else None
                    zero = isinstance(first, ast.Constant) and first.value == 0
                    if called == "input":
                        self.fail(f"{where}: input() reads the remote stream")
                    if (
                        called
                        in (
                            "read",
                            "readinto",
                            "fdopen",
                            "open",
                            "dup",
                            "dup2",
                            "select",
                            "poll",
                        )
                        and zero
                    ):
                        self.fail(
                            f"{where}: {called}(0, ...) reads or waits on the remote stream"
                        )

    def test_the_only_stdin_arguments_are_devnull_and_the_launch_inherits(self) -> None:
        stdin_args = []
        for node in ast.walk(_source("frostline_forward_lease.py")):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "stdin":
                        stdin_args.append((node.lineno, ast.unparse(kw.value)))
        self.assertTrue(stdin_args, "the `_forward-ended` note lost its stdin=DEVNULL")
        for line, value in stdin_args:
            self.assertEqual(
                value,
                "subprocess.DEVNULL",
                f"line {line}: stdin={value}: root must not be given the stream, or hand it elsewhere",
            )
        launch = next(
            n
            for n in ast.walk(_source("frostline_forward_lease.py"))
            if isinstance(n, ast.FunctionDef) and n.name == "default_launch"
        )
        popen = [
            n
            for n in ast.walk(launch)
            if isinstance(n, ast.Call) and ast.unparse(n.func) == "subprocess.Popen"
        ]
        self.assertEqual(len(popen), 1)
        self.assertNotIn(
            "stdin",
            [kw.arg for kw in popen[0].keywords],
            "the svc agent must inherit stdin: it is the only parser of the stream",
        )


if __name__ == "__main__":
    unittest.main()
