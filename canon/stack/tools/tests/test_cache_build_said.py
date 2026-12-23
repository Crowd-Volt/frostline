"""What `up` says while the shared cache is being built: how long the build has run, without its pauses, and how long one takes."""

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_cache_failure import F as CORE

BB = CORE._bb()


class NotFinished(unittest.TestCase):
    def test_the_time_it_has_run_leaves_its_pauses_out(self) -> None:
        for frozen, paused_since, want in (
            (0, None, "it has run 1 min 40 s,"),
            (30, None, "it has run 1 min 10 s,"),
            (30, 1080.0, "it has run 50 s,"),
            (500, None, "it has run 0 s,"),  # a clock that was set back is no negative time
        ):
            said = BB.not_finished(
                {"started": 1000.0, "frozen_s": frozen}, paused_since, now=1100.0
            )
            self.assertIn(want, said)
            self.assertIn(BB.BUILD_USUAL, said)

    def test_a_build_that_waits_has_run_no_time(self) -> None:
        for rec in (None, {}, {"state": "building"}):
            said = BB.not_finished(rec, None)
            self.assertIn("about to start", said)
            self.assertNotIn("has run", said)


class Launch(unittest.TestCase):
    """through the launch's own warning, with the files the background job writes"""

    def warning(self, holder: dict | None) -> str:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        now = time.time()
        rec = {"state": "building", "started": now - 200, "frozen_s": 60}
        # the launch that asks has just paused the build itself
        (root / "frozen").write_text(json.dumps({"since": now - 20}))
        (root / "want").write_text("{}")
        if holder is not None:
            (root / "holder").write_text(json.dumps(holder))
        with (
            mock.patch.multiple(
                CORE,
                INSTALLED=True,
                DEVICE=None,
                BG_FROZEN=root / "frozen",
                BG_HOLDER=root / "holder",
                BG_WANT=root / "want",
                _bg_busy=lambda: holder is not None,
                _bg_record=lambda: rec,
                _cache_tools_problem=lambda: None,
                _admitted_shared_cache=lambda: None,
            ),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            said = CORE._cache_launch_warning("")
        self.assertEqual(stderr.getvalue().splitlines(), [said])
        self.assertTrue(said.startswith(CORE.CACHE_WARNING_PREFIX), said)
        self.assertTrue(said.endswith("Fix: frostline wait --for cache-ready"), said)
        return said

    def test_a_running_build_says_its_time(self) -> None:
        me = os.getpid()
        said = self.warning({"kind": "build", "pid": me, "ino": CORE.SS.pidfs_inode(me)})
        self.assertRegex(said, r"it has run 2 min [0-2] s, usually 4 to 6 minutes")
        self.assertIn("this start is slow", said)

    def test_a_queued_build_does_not_take_an_older_builds_time(self) -> None:
        # the record still says `building` (a build that was killed), and an order pass has the lock or nothing has
        me = os.getpid()
        for holder in (
            None,
            {"kind": "reorder", "pid": me, "ino": CORE.SS.pidfs_inode(me)},
        ):
            with self.subTest(holder=holder):
                self.assertIn("about to start", self.warning(holder))


if __name__ == "__main__":
    unittest.main()
