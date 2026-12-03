"""An `up` client killed between starting its supervisor and recording it left a session without `supervisor_pid` (lab 7,
12-03): after 600 s no judge counted it, while its supervisor ran on and held the device."""

import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]


class SupervisorRecordsItself(unittest.TestCase):
    def test_the_supervisor_writes_its_own_pid_before_the_runner_starts(self) -> None:
        source = (TOOLS / "frostline_core.py").read_text()
        body = source[
            source.index("def cmd_supervise(") : source.index("def supervise_tail(")
        ]
        self.assertLess(
            body.index("supervisor_pid=os.getpid()"),
            body.index("update(runsh_pid=proc.pid)"),
        )


if __name__ == "__main__":
    unittest.main()
