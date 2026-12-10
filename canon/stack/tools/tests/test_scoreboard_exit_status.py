"""The scoreboard reads the runner's wait status in hex: linux_child.c logs `status=%x`, so a SIGSEGV with a core dump is
`8b` (signal 11), not decimal 8, and exit(1) is `100`, not signal 100."""

import importlib.util
import sys
import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "sb_run_exit_status", STACK / "scoreboard" / "run.py"
)
assert spec is not None
assert spec.loader is not None
SB = importlib.util.module_from_spec(spec)
sys.modules["sb_run_exit_status"] = SB
spec.loader.exec_module(SB)


class ExitStatus(unittest.TestCase):
    def classify(self, status: str) -> str | None:
        line = f"linux-display real-child pid=42 waited=42 status={status} mono_us=466088901\n"
        return SB.classify(line.encode())

    def test_a_signal_with_a_core_dump(self) -> None:
        self.assertEqual(self.classify("8b"), "signal 11, no app message")

    def test_an_exit_status(self) -> None:
        self.assertEqual(self.classify("100"), "exit(1), no app message")

    def test_a_plain_signal(self) -> None:
        self.assertEqual(self.classify("9"), "signal 9, no app message")


if __name__ == "__main__":
    unittest.main()
