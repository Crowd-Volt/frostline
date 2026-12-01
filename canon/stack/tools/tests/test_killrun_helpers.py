"""personal mode (12-01, lab 5): killrun.py listed and signalled OTHER killrun invocations. Under sudo they are root's processes, which a
killrun for the service user never touches; as the account's own processes inside its namespace they carried the launch's roots in their
argv, so the cleanup of the run (run.sh's trap) killed the `down` that was listing it (returncode -9, "launch cleanup could not be
verified"), and `down` of an orphaned device failed on its first try.
Run: python3 -m unittest canon/stack/tools/tests/test_killrun_helpers.py"""

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
SLEEP = "import time; time.sleep(60)"


def alive(p: subprocess.Popen[bytes]) -> bool:
    return p.poll() is None


class OtherKillrunsAreNotTheLaunch(unittest.TestCase):
    def setUp(self) -> None:
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        os.chmod(self.state, 0o700)
        self.root = f"{self.state}/dn-0123abcd/p"
        self.procs: list[subprocess.Popen[bytes]] = []
        self.addCleanup(self.reap)

    def reap(self) -> None:
        for p in self.procs:
            if alive(p):
                p.kill()
            p.wait()

    def spawn(self, *argv: str) -> subprocess.Popen[bytes]:
        p = subprocess.Popen(
            [sys.executable, "-c", SLEEP, *argv], env={"PATH": "/usr/bin:/bin"}
        )
        self.procs.append(p)
        return p

    def killrun(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("SUDO_")}
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(TOOLS / "killrun.py"),
                "--state",
                str(self.state),
                *args,
            ],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
        )

    def test_the_launch_is_signalled_and_another_killrun_is_not(self) -> None:
        device = self.spawn(
            self.root
        )  # a process of the launch: its root is an argv token
        helper = self.spawn(
            str(TOOLS / "killrun.py"), "--list", "LIST", self.root
        )  # a cleanup of the same launch
        stand_in = self.spawn(  # the launcher's stand-in that runs one for the account
            "frostline_launch.py",
            "enter",
            "--",
            "python3",
            str(TOOLS / "killrun.py"),
            self.root,
        )
        time.sleep(0.3)
        listed = self.killrun("--list", "LIST", self.root)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn(f"owned {device.pid} ", listed.stdout)
        for other in (helper, stand_in):
            self.assertNotIn(f"owned {other.pid} ", listed.stdout)
        done = self.killrun("TERM", self.root)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(device.wait(timeout=30), -signal.SIGTERM)
        self.assertTrue(
            alive(helper) and alive(stand_in), "another cleanup was signalled"
        )

    def test_a_child_of_another_killrun_is_not_the_launchs(self) -> None:
        helper = subprocess.Popen(
            [
                sys.executable,
                "-c",
                f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','{SLEEP}']); time.sleep(60)",
                str(TOOLS / "killrun.py"),
                self.root,
            ],
            env={"PATH": "/usr/bin:/bin"},
        )
        self.procs.append(helper)
        time.sleep(0.5)
        listed = self.killrun("--list", "LIST", self.root)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertNotIn("owned", listed.stdout)


if __name__ == "__main__":
    unittest.main()
