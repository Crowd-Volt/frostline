"""`up` right after `add` waits for the job that registers its app, and for no other background job.

`add` of an app that needs the hosted services queues its registration. An `up` that comes while the background job registers waits for
it, because two registrations at once are slower than one. It waited for every job that was not a cache build, so also for the
load-order pass, which waits up to 1800 s for a quiet host and registers nothing: MEASURED 12-22 on a busy box, `up` right after `add`
failed after 300 s with nothing started. The job's own label (bgcache.holder) now says whether to wait, so each pass must say what it is.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_up_waits_for_registration"""

import argparse
import contextlib
import fcntl
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable, Generator
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-upwait-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


class Job(unittest.TestCase):
    """a background job's lock, label and queue in a folder of its own"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.app = root / "Demo.app"
        self.app.mkdir()
        (self.app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": "com.example.demo"})
        )
        self.kept: list[str] = []
        patches = mock.patch.multiple(
            F,
            R=root,
            AGENT_ROOT=root,
            BG_RECORD=root / "bgcache.json",
            BG_WANT=root / "bgcache.want",
            BG_STARTING=root / "bgcache.starting",
            BG_HOLDER=root / "bgcache.holder",
            BG_LOCK=root / "bgcache.lock",
            LS_PENDING=root / "lsprep-pending.json",
            INSTALLED=True,
            DEVICE=None,
            stored_sessions=lambda *_: {},
            _app_needs_services=lambda *_: "File Provider extension x.appex",
            _ls_kept=lambda *_: next(iter(self.kept), None),
        )
        patches.start()
        self.addCleanup(patches.stop)


class UpBehindAJob(Job):
    @contextlib.contextmanager
    def job(self, kind: str | None) -> Generator[None]:
        """the lock held as a live worker holds it, with the label it writes (None: no label)"""
        F._ls_pending_write([str(self.app)])
        fd = os.open(F.BG_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if kind:
                F._bg_holder_write(kind)
            yield
        finally:
            os.close(fd)

    def up(self, seconds: float = 0.6) -> tuple[dict | None, float]:
        """what the wait answered, and how long it held the `up`"""
        t = time.monotonic()
        out = F._ls_prep_wait(
            argparse.Namespace(app=str(self.app), variant=""), deadline=t + seconds
        )
        return out, time.monotonic() - t

    def test_behind_the_load_order_pass_or_a_build_it_does_not_wait(self) -> None:
        for kind in ("reorder", "build"):
            for state in ("failed", "done", "building"):  # the last build's record
                with self.subTest(kind=kind, state=state), self.job(kind):
                    F._bg_write({"state": state})
                    out, held = self.up()
                    self.assertIsNone(out)
                    self.assertLess(held, 0.3)

    def test_behind_the_registration_it_waits(self) -> None:
        for state in ("failed", "done", "building"):
            with self.subTest(state=state), self.job("ls"):
                F._bg_write({"state": state})
                out, held = self.up()
                assert out is not None
                self.assertGreaterEqual(held, 0.6)
                self.assertTrue(out["prep_live"])

    def test_it_goes_on_as_soon_as_the_registration_is_kept(self) -> None:
        with (
            self.job("ls"),
            mock.patch.object(
                F.time, "sleep", side_effect=lambda _s: self.kept.append("/kept")
            ),
        ):
            out, held = self.up(30)
        assert out is not None
        self.assertTrue(out["kept"])
        self.assertLess(held, 5)

    def test_it_goes_on_when_the_job_moves_on_to_load_order(self) -> None:
        with (
            self.job("ls"),
            mock.patch.object(
                F.time, "sleep", side_effect=lambda _s: F._bg_holder_write("reorder")
            ),
        ):
            out, held = self.up(30)
        assert out is not None
        self.assertFalse(out["prep_live"])
        self.assertLess(held, 5)

    def test_no_label_a_broken_one_or_a_dead_jobs_is_not_waited_for(self) -> None:
        gone = subprocess.Popen(["true"])
        ino = F.SS.pidfs_inode(gone.pid)
        gone.wait()
        dead = json.dumps({"pid": gone.pid, "ino": ino, "kind": "ls", "at": 1.0})
        for name, label in (
            ("none", None),
            ("cut short", '{"kind": "ls"'),
            ("not an object", '["ls"]'),
            ("a dead job's", dead),
        ):
            with self.subTest(name), self.job(None):
                F.BG_HOLDER.unlink(missing_ok=True)
                if label is not None:
                    F.BG_HOLDER.write_text(label)
                self.assertIsNone(self.up()[0])

    def test_a_label_without_the_lock_is_not_waited_for(self) -> None:
        with self.job("ls"):
            pass
        self.assertIsNone(self.up()[0])

    def test_a_live_registration_is_waited_for_whatever_the_label_says(self) -> None:
        live = {"id": "lsprep-1", "device": F.BG_DEVICE, "app": {"source": "x"}}
        with (
            self.job("reorder"),
            mock.patch.object(F, "stored_sessions", lambda *_: {"b": live}),
            mock.patch.object(F, "supervisor_alive", lambda _s: True),
            mock.patch.object(F, "_device_pids", lambda _s: ([], [])),
        ):
            out, held = self.up()
        self.assertIsNotNone(out)
        self.assertGreaterEqual(held, 0.6)


class EachPassSaysWhatItIs(Job):
    """the label at the moment each part of the real job (cmd_cache_build) starts"""

    def run_job(
        self, queued: bool = True, built: bool = False, **words: object
    ) -> list[tuple[str, str]]:
        seen: list[tuple[str, str]] = []

        def part(name: str, answer: object = None) -> Callable[..., object]:
            def look(*_a: object, **_k: object) -> object:
                seen.append((name, json.loads(F.BG_HOLDER.read_text())["kind"]))
                if name == "registration":
                    F._ls_pending_write([])
                return answer

            return look

        F._ls_pending_write([str(self.app)] if queued else [])
        F._bg_write(
            {
                "state": "done",
                "reorder_pending": ["x"],
                "result": {"dyld_cache": {"key": "k"}},
            }
        )
        up = json.dumps({"ok": built}), "", 0, None
        cache = {"state": "admitted" if built else "failed", "key": "k"}
        with (
            mock.patch.multiple(
                F,
                _bg_ls_drain=part("registration", [{"ok": True}]),
                _bg_reorder=part("load order"),
                _bg_restale_drain=part("stale records"),
                _bg_restale=part("stale records"),
                _bg_keyboard=part("keyboard"),
                _bg_launch=lambda *_a, **_k: up,
                _bg_heal_after_build=lambda *_: None,
                _bg_yield_to_build=lambda: None,
                _launch_caches=lambda *_: {"dyld_cache": cache},
                _same_cache_build=lambda *_: None,
                own_app_run=lambda *_: None,
                BG_LAUNCH_RETRIES=0,
            ),
            mock.patch.object(F._bb(), "take", return_value=(None, None)),
            mock.patch.object(F._bb(), "oom_kill", return_value=None),
            mock.patch.dict(os.environ, {"FROSTLINE_BG_REORDER": "on"}),
        ):
            F.cmd_cache_build(
                argparse.Namespace(
                    app=str(self.app), variant="", why="test", **(words or {})
                )
            )
        return seen

    def test_the_registration_job(self) -> None:
        self.assertEqual(
            self.run_job(ls_only=True),
            [
                ("registration", "ls"),
                ("load order", "reorder"),
                ("stale records", "reorder"),
            ],
        )

    def test_the_load_order_job(self) -> None:
        labels = self.run_job(reorder_only=True)
        self.assertEqual({kind for _, kind in labels}, {"reorder"})
        self.assertNotIn("registration", [name for name, _ in labels])

    def test_a_build_registers_after_it_and_then_says_so(self) -> None:
        for built in (True, False):  # a failed build has no load-order pass of its own
            with self.subTest(built=built):
                labels = self.run_job(built=built)
                self.assertIn(("registration", "ls"), labels)
                self.assertIn(("stale records", "reorder"), labels)
                self.assertEqual(
                    {k for name, k in labels if name != "registration"}, {"reorder"}
                )


class ARegistrationThatWasStopped(Job):
    """_ls_prep_once: the launch, then its registration; a foreground `up` can stop that launch at any time"""

    def prep(
        self, launched: bool, registered_at: int | None
    ) -> tuple[dict, list[float]]:
        """the answer, and the pauses between its looks; the registration is there from look REGISTERED_AT on (None: never)"""
        looks: list[int] = []
        pauses: list[float] = []
        now = [1000.0]

        def kept(*_a: object) -> str | None:
            looks.append(1)
            return (
                "/kept"
                if registered_at is not None and len(looks) > registered_at
                else None
            )

        def sleep(seconds: float) -> None:
            pauses.append(seconds)
            now[0] += seconds

        answer = {"ok": launched, "message": None if launched else "stop requested"}
        with (
            mock.patch.object(F, "_ls_kept", kept),
            mock.patch.object(
                F, "_run_up", return_value=mock.Mock(stdout=json.dumps(answer))
            ),
            mock.patch.object(F, "down_own", return_value=["true"]),
            mock.patch.object(F.subprocess, "run"),
            mock.patch.object(F.time, "time", lambda: now[0]),
            mock.patch.object(F.time, "sleep", sleep),
        ):
            return F._ls_prep_once(self.app, [], {}), pauses

    def test_a_launch_that_came_up_is_given_90_s_to_register(self) -> None:
        out, pauses = self.prep(True, None)
        self.assertFalse(out["ok"])
        self.assertEqual(sum(pauses), 90)
        out, pauses = self.prep(True, 3)
        self.assertTrue(out["ok"])
        self.assertEqual(sum(pauses), 3)

    def test_a_launch_that_was_stopped_is_not_waited_for(self) -> None:
        out, pauses = self.prep(False, None)
        self.assertEqual((out["ok"], out["message"]), (False, "stop requested"))
        self.assertEqual(pauses, [])

    def test_a_launch_that_failed_after_it_registered_counts(self) -> None:
        out, pauses = self.prep(False, 0)
        self.assertEqual((out["ok"], out["up_ok"]), (True, False))
        self.assertEqual(pauses, [])

    def test_the_next_try_follows_a_stopped_one(self) -> None:
        tries = iter([{"ok": False}, {"ok": True}])
        F._ls_pending_write([str(self.app)])
        with mock.patch.object(F, "_ls_prep_once", side_effect=lambda *_: next(tries)):
            self.assertEqual(F._bg_ls_drain({}), [{"ok": True, "attempts": 2}])
        self.assertEqual(F._ls_pending(), [])


if __name__ == "__main__":
    unittest.main()
