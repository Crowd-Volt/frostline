"""root 12-13: a run's end record. Before the launch unit's kill, run.sh (frostline_unit end_runner) names why the run ends and
sends the runner SIGTERM, only while the runner's pid is in the unit's own cgroup; run.py (end_on_term) writes CONTROL/ended
{status, reason, utc} and dies of the signal. The wait ends at the record, or after 3 s for an expiry and 1 s otherwise."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[2]
sys.path.insert(0, str(TOOLS))
import frostline_unit as FUN  # noqa: E402
from _scratch import scratch_dir  # noqa: E402

UNIT = "ios-linux-app-h85-I-20261213T150000Z-abcdef"
RUNNER = f"""
import importlib.util, os, sys, time
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', {str(TOOLS.parent)!r})
spec = importlib.util.spec_from_file_location('frostline_provider_runner', {str(REPO / "runtime/demoapp-launch/run.py")!r})
m = importlib.util.module_from_spec(spec); sys.modules['frostline_provider_runner'] = m; spec.loader.exec_module(m)
m.end_on_term(sys.argv[1])
print('ready', flush=True)
time.sleep(120)
"""
DEAF = """
import os, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
open(os.path.join(sys.argv[1], 'runner.pid'), 'w').write(str(os.getpid()))
print('ready', flush=True)
time.sleep(120)
"""


class EndRecord(unittest.TestCase):
    def setUp(self) -> None:
        self.control = Path(tempfile.mkdtemp(dir=scratch_dir(prefix="fl-ended-")))
        self.addCleanup(shutil.rmtree, self.control, True)

    def start(self, source: str) -> subprocess.Popen[str]:
        child = subprocess.Popen(
            [sys.executable, "-c", source, str(self.control)],
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "PYTHONPATH": str(TOOLS)},
        )
        assert child.stdout is not None
        self.addCleanup(child.stdout.close)
        self.addCleanup(lambda: child.poll() is None and (child.kill(), child.wait()))
        self.assertEqual(child.stdout.readline().strip(), "ready")
        return child

    def end(self, why: str, members: list[int]) -> tuple[bool, float]:
        with (
            mock.patch.object(FUN, "cgroup", return_value=Path("/unit")),
            mock.patch.object(FUN, "pids", return_value=members),
        ):
            t0 = time.monotonic()
            return FUN.end_runner(UNIT, str(self.control), why), time.monotonic() - t0

    def test_the_runner_writes_expired_and_dies_of_the_signal(self) -> None:
        child = self.start(RUNNER)
        self.assertEqual((self.control / "runner.pid").read_text(), str(child.pid))
        ok, took = self.end("expired", [1, child.pid])
        self.assertTrue(ok)
        self.assertLess(took, 3.0)  # the wait ends at the record, not at the grace
        rec = json.loads((self.control / "ended").read_text())
        self.assertEqual((rec["status"], rec["reason"]), ("expired", "runner-end"))
        self.assertRegex(rec["utc"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(child.wait(10), -signal.SIGTERM)

    def test_a_pid_outside_the_unit_is_never_signalled(self) -> None:
        child = self.start(RUNNER)
        ok, took = self.end("stopped", [1])
        self.assertFalse(ok)
        self.assertLess(took, 0.5)  # straight to the kill: no grace
        self.assertFalse((self.control / "ending").exists())
        self.assertIsNone(child.poll())

    def test_no_record_bounds_the_wait_at_1_s_or_3_s_for_an_expiry(self) -> None:
        for why, grace in (("stopped", 1.0), ("expired", 3.0)):
            with self.subTest(why=why):
                child = self.start(DEAF)
                ok, took = self.end(why, [child.pid])
                self.assertFalse(ok)
                self.assertGreaterEqual(took, grace)
                self.assertLess(took, grace + 1.5)
                self.assertEqual((self.control / "ending").read_text(), why)
                child.kill()
                child.wait()

    def test_no_runner_pid_is_no_signal_and_no_wait(self) -> None:
        ok, took = self.end("expired", [os.getpid()])
        self.assertFalse(ok)
        self.assertLess(took, 0.5)


class RunShEndsWithTheRecord(unittest.TestCase):
    def test_run_sh_asks_for_the_record_before_the_unit_stop_and_maps_the_monitor_end(
        self,
    ) -> None:
        text = (REPO / "canon/stack/runner/run.sh").read_text()
        self.assertIn(
            'frostline_unit.py" stop "$UNIT" ${TEARDOWN_CTL:+"$TEARDOWN_CTL" "$ENDING"}',
            text,
        )
        for reason, ending in (("bound", "expired"), ("terminated", "stopped")):
            self.assertIn(f"""*'"reason": "{reason}"'*) ENDING={ending} ;;""", text)


if __name__ == "__main__":
    unittest.main()
