"""A stop finds the run's frame monitor by the pid and pidfs inode it wrote in the run folder (monitor.py, SS.write_identity),
never by listing /proc: hidepid=invisible hides the non-dumpable monitor even from its own account (#2134 row 6: `down` took
the full 180 s wait on lab 8)."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_wait import (
    F,
)  # the CLI module, imported with its test kit and state (test_wait sets them)

SS = F.SS  # frostline_sessions, importable once test_wait has set the path
TOOLS = Path(SS.__file__).resolve().parent


class MonitorStop(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.run_dir = self.base / "run"
        self.run_dir.mkdir()

    def monitor(self) -> subprocess.Popen[bytes]:
        p = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys, time; sys.path.insert(0, sys.argv[1]); import frostline_sessions as SS; "
                "SS.write_identity(sys.argv[2]); time.sleep(60)",
                str(TOOLS),
                str(self.run_dir),
            ]
        )
        self.addCleanup(lambda: (p.kill(), p.wait()))
        while not (self.run_dir / SS.IDENTITY_FILE).exists():
            time.sleep(0.01)
        return p

    def test_the_named_monitor_is_signalled_by_pidfd(self) -> None:
        mon = self.monitor()
        self.assertTrue(SS.signal_identity(self.run_dir, signal.SIGTERM))
        self.assertEqual(mon.wait(5), -signal.SIGTERM)

    def test_a_reused_pid_is_left_alone(self) -> None:
        mon = self.monitor()
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        (self.run_dir / SS.IDENTITY_FILE).write_text(
            json.dumps({"pid": mon.pid, "ino": SS.pidfs_inode(other.pid)})
        )
        self.assertFalse(SS.signal_identity(self.run_dir, signal.SIGTERM))
        self.assertIsNone(mon.poll())
        for bad in (
            "",
            "[]",
            '{"pid": 0, "ino": 1}',
            '{"pid": true, "ino": 1}',
            json.dumps({"pid": mon.pid}),
        ):
            (self.run_dir / SS.IDENTITY_FILE).write_text(bad)
            self.assertFalse(SS.signal_identity(self.run_dir, signal.SIGTERM), bad)
        self.assertIsNone(mon.poll())

    def test_stop_run_lists_no_proc(self) -> None:
        mon = self.monitor()
        proc = mock.Mock()
        real = os.listdir

        def listdir(path: str = ".") -> list[str]:
            if str(path) == "/proc":
                raise AssertionError("stop_run listed /proc")
            return real(path)

        with (
            mock.patch.object(F, "_frame_logs_finish"),
            mock.patch.object(F.os, "listdir", listdir),
        ):
            F.stop_run({"run": str(self.base), "prefix": "/p"}, proc)
        self.assertEqual(mon.wait(5), -signal.SIGTERM)
        proc.wait.assert_called_once()


if __name__ == "__main__":
    unittest.main()
