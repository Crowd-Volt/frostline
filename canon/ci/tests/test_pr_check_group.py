"""pr_check's report-only steps run in a process group of their own: a timeout ends the step's children too (port_loc.py
--ledgers measures in a process pool, whose workers outlive a killed parent and keep a piped reader from ever seeing EOF)."""
import importlib.util
from contextlib import AbstractContextManager
import os
import select
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

CI = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('pr_check_under_group_test', CI / 'pr_check.py')
PC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PC)

# A slow step that starts a grandchild, as a process pool does, says so (the pid file appears whole), then hangs.
SLOW = '''
import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
with open(sys.argv[1] + '.tmp', 'w') as f:
    f.write(str(child.pid))
os.replace(sys.argv[1] + '.tmp', sys.argv[1])
time.sleep(60)
'''
READY_S = 120   # how long the step may take to start (an interpreter start, then a fork/exec) before the test gives up on it


def timeout_starts_when_ready(argv: list[str], pidfile: Path) -> AbstractContextManager:
    """subprocess.Popen whose wait(timeout) for ARGV starts counting once the step has written PIDFILE. Without it the 3 s
    included the step's interpreter start, and on a loaded box (load ~178 on 12-08) the timeout could fire while the step
    was still starting: the test then read a pid file that was not there yet (a 3.5 s start delay fails it every time)."""
    class ReadyFirst(subprocess.Popen):
        def wait(self, timeout: float | None = None) -> int:
            if timeout is not None and self.args == argv:
                deadline = time.monotonic() + READY_S
                while not pidfile.exists() and self.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
            return super().wait(timeout)
    return mock.patch.object(PC.subprocess, 'Popen', ReadyFirst)


def gone(pid):
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] in 'ZX'   # a zombie waits for its reaper
    except (FileNotFoundError, ProcessLookupError):   # reaped before the open, or between the open and the read (ESRCH)
        return True


class Group(unittest.TestCase):
    def test_a_timeout_ends_the_grandchild_and_the_pipe(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        pidfile = Path(temp.name) / 'grandchild'
        read, write = os.pipe()
        self.addCleanup(os.close, read)
        argv = [sys.executable, '-c', SLOW, str(pidfile)]
        try:
            with timeout_starts_when_ready(argv, pidfile):
                ended = PC.run_in_group(argv, 3, stdout=write)
        finally:
            os.close(write)
        self.assertFalse(ended)
        self.assertTrue(pidfile.exists(), f'the step did not start its grandchild in {READY_S} s')
        grandchild = int(pidfile.read_text())
        deadline = time.monotonic() + 5
        while not gone(grandchild) and time.monotonic() < deadline:
            time.sleep(0.05)
        alive = not gone(grandchild)
        if alive:
            os.kill(grandchild, 9)    # the test's own grandchild, by PID
        self.assertFalse(alive, 'the step timed out but its grandchild still runs')
        self.assertEqual(select.select([read], [], [], 5)[0], [read], 'a reader of the step\'s output never sees EOF')
        self.assertEqual(os.read(read, 1), b'')

    def test_a_quick_step_says_it_ended(self):
        self.assertTrue(PC.run_in_group([sys.executable, '-c', 'pass'], 30))


if __name__ == '__main__':
    unittest.main()
