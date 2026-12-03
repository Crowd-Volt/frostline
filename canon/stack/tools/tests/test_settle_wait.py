"""A verb the Python CLI serves waits for the settle the Go core is still watching after an input (W2-input review of #1810, B1).
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_settle_wait"""

import fcntl
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-settle-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


class Watch:
    """what adapters/hostfacts settle_hold_linux.go does: a file in the device's folder, locked while the watch runs, naming its end"""

    def __init__(
        self, folder: Path, ends: float, name: str = "settling.aabbccddeeff"
    ) -> None:
        self.path = folder / name
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(self.fd, b"%d\n" % int(ends * 1000))

    def end(self) -> None:
        os.unlink(self.path)
        os.close(self.fd)


class AwaitSettle(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def waited(self, cmd: str) -> float:
        start = time.monotonic()
        F.await_settle(cmd, self.folder)
        return time.monotonic() - start

    def test_a_screen_verb_waits_until_the_watch_ends(self) -> None:
        watch = Watch(self.folder, time.time() + 30)
        threading.Timer(0.3, watch.end).start()
        took = self.waited("ocr")
        self.assertGreaterEqual(took, 0.25)
        self.assertLess(took, 3)

    def test_a_verb_that_never_touches_the_screen_does_not(self) -> None:
        watch = Watch(self.folder, time.time() + 30)
        self.addCleanup(watch.end)
        for cmd in ("status", "device list", "app list", "logs", "version", "doctor"):
            self.assertLess(self.waited(cmd), 0.2, cmd)

    def test_nothing_running_costs_nothing(self) -> None:
        self.assertLess(self.waited("ocr"), 0.1)
        (self.folder / "settling.dead").write_text(
            "1\n"
        )  # a file left by a core that died: its lock is gone with it
        self.assertLess(self.waited("ocr"), 0.1)
        self.assertLess(self.waited("motion"), 0.1)

    def test_a_watch_that_outlives_its_own_end_is_not_waited_for_forever(self) -> None:
        watch = Watch(self.folder, time.time() - F.SETTLE_GRACE_S + 0.3)
        self.addCleanup(watch.end)
        took = self.waited("stats")
        self.assertGreaterEqual(took, 0.2)
        self.assertLess(took, 2)

    def test_the_core_s_own_steps_never_wait(self) -> None:
        watch = Watch(self.folder, time.time() + 30)
        self.addCleanup(watch.end)
        with mock.patch.object(F, "CORE_STEP", True):
            self.assertLess(self.waited("ocr"), 0.2)

    def test_every_manifest_verb_says_whether_it_touches_the_screen(self) -> None:
        verbs = json.loads((HERE / "verbs.json").read_text())["operations"]
        for name, row in verbs.items():
            if (
                row["impl"] != "front"
            ):  # a front command has no guard here: the Go front parses it
                self.assertIsInstance(row["guard"].get("screen"), bool, name)
        for name in (
            "_ocr",
            "motion",
            "frame stats",
            "frame",
            "device appearance",
            "state clear",
            "state list",
            "state save",
            "state push",
            "test flow",
            "record",
        ):
            self.assertIs(F._screen_verbs().get(name), True, name)


if __name__ == "__main__":
    unittest.main()
