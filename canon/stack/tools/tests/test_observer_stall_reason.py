"""Soak 11-25: a timed-out ui-tree or wait-for read was nearly always still
queued on the app's main thread (median queue 3.3 s, the walk 0.13 s), and the CLI said only `no visible node labelled 'Email'`.
The timeout reply now says which of three things happened, from the in-app observer's own marks:
  no-pickup  the observer never claimed the command (no .taken)
  queued     claimed (.taken) but the main queue has not started it (no .started)
  walking    started (.started, with queued_ms) and not finished
  blocked    two commands in a row claimed and never started: the app's main thread is stuck, so a relaunch comes first
and the observer's tree timing is kept in the run record after the session: it is written to a frames/*.stderr file, which the
supervisor's frame-log follower copies with its caps."""

import importlib.util
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, cast

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
TOOLS = HERE.parent
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault("FROSTLINE_STATE", _state.name)
spec = importlib.util.spec_from_file_location("fl_stall", TOOLS / "frostline_core.py")
assert spec is not None and spec.loader is not None
fl = importlib.util.module_from_spec(spec)
sys.argv = ["frostline"]
spec.loader.exec_module(fl)
import frostline_framelogs as FL  # noqa: E402
import test_wait_for_failfast as W  # noqa: E402


class Failure(Protocol):
    """the Fail the code under test raised (it is defined in the module these tests load by path)"""

    kind: str
    message: str
    extra: dict[str, Any]


def caught(call: Callable[[], object]) -> Failure:
    try:
        call()
    except (
        fl.Fail,
        W.fl.Fail,
    ) as error:  # two copies of the module load: this file's and test_wait_for_failfast's
        return cast(Failure, error)
    raise AssertionError("no Fail was raised")


RELAUNCH_HINT = (
    "if reads keep timing out, frostline relaunch restarts the app and keeps its data"
)
OBSERVER = TOOLS.parents[2] / "runtime" / "demoapp-launch" / "text_input.m"


def walked_seconds(why: str) -> float:
    """the seconds a started read says it has been walking, from its sentence"""
    found = re.search(r"after ([0-9.]+) s \(", why)
    assert found is not None, why
    return float(found.group(1))


class Frames(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fr = Path(self._tmp.name) / "frames"
        self.fr.mkdir()

    def put(self, name: str, body: bytes | str = b"") -> None:
        (self.fr / name).write_bytes(body if isinstance(body, bytes) else body.encode())


class StallState(Frames):
    def stall(self, n: int = 7, waited: float = 5.0) -> dict[str, Any]:
        return fl.text_cmd_stall(self.fr, n, waited, 5.0)

    def test_nothing_claimed_means_the_observer_is_not_running(self) -> None:
        r = self.stall()
        self.assertEqual(
            (r["state"], r["taken"], r["started"], r["queued_ms"]),
            ("no-pickup", False, False, None),
        )
        self.assertIn("did not pick it up", r["why"])
        self.assertIn("relaunch", r["next"])

    def test_claimed_but_not_started_is_queued_on_the_main_thread(self) -> None:
        self.put("frostline-text-cmd-7.taken", "tree\nall")
        r = self.stall(waited=5.04)
        self.assertEqual(
            (r["state"], r["taken"], r["started"]), ("queued", True, False)
        )
        self.assertIn(
            "the app's main thread has not started the read after 5.0 s (busy or blocked)",
            r["why"],
        )
        self.assertNotIn("CPU", r["why"], "nothing measures the host's load")
        self.assertIn("longer timeout", r["next"])
        self.assertIn("frostline relaunch", r["next"])
        self.assertEqual(r["waited_ms"], 5040)

    def test_started_is_walking_and_carries_the_observers_queue_time(self) -> None:
        self.put("frostline-text-cmd-7.taken")
        self.put("frostline-text-cmd-7.started", '{"queued_ms":4812.4}\n')
        r = self.stall()
        self.assertEqual(
            (r["state"], r["started"], r["queued_ms"]), ("walking", True, 4812)
        )
        self.assertIn("started after 4.8 s in the main-thread queue", r["why"])
        self.assertIn("has not finished walking the tree after", r["why"])
        self.assertIn("frostline relaunch", r["next"])

    def test_two_commands_in_a_row_that_never_started_are_blocked_and_relaunch_comes_first(
        self,
    ) -> None:
        self.put("frostline-text-cmd-6.taken")
        self.put("frostline-text-cmd-7.taken")
        r = self.stall()
        self.assertEqual(r["state"], "blocked")
        self.assertIn("has not started this read or the one before it", r["why"])
        self.assertTrue(r["next"].startswith("frostline relaunch"), r["next"])
        self.assertNotIn("CPU", r["why"])

    def test_the_command_before_decides_blocked_only_when_it_too_is_stuck(self) -> None:
        self.put("frostline-text-cmd-7.taken")
        self.assertEqual(self.stall()["state"], "queued", "no command before it")
        self.put("frostline-text-cmd-6.taken")
        self.put("frostline-text-result-6.json", "{}")
        self.assertEqual(
            self.stall()["state"], "queued", "the one before it was answered"
        )
        (self.fr / "frostline-text-result-6.json").unlink()
        self.put("frostline-text-cmd-6.started", '{"queued_ms":1}')
        self.assertEqual(self.stall()["state"], "queued", "the one before it started")
        (self.fr / "frostline-text-cmd-6.started").unlink()
        self.assertEqual(self.stall()["state"], "blocked")
        self.assertEqual(
            self.stall(n=1)["state"], "no-pickup", "command 1 has no command before it"
        )
        self.put("frostline-text-cmd-1.taken")
        self.assertEqual(self.stall(n=1)["state"], "queued")

    def test_a_marks_old_time_cannot_make_the_walk_longer_than_the_wait(self) -> None:
        self.put("frostline-text-cmd-7.taken")
        self.put("frostline-text-cmd-7.started", '{"queued_ms":10}')
        os.utime(self.fr / "frostline-text-cmd-7.started", (0, 0))  # 1970
        r = self.stall(waited=5.0)
        self.assertLessEqual(walked_seconds(r["why"]), 5.0, r["why"])
        os.utime(
            self.fr / "frostline-text-cmd-7.started",
            (time.time() + 3600, time.time() + 3600),
        )  # the future
        self.assertGreaterEqual(walked_seconds(self.stall(waited=5.0)["why"]), 0.0)

    def test_a_duplicate_key_in_the_mark_leaves_no_queue_time(self) -> None:
        self.put("frostline-text-cmd-7.taken")
        self.put("frostline-text-cmd-7.started", '{"queued_ms":1,"queued_ms":9999}')
        r = self.stall()
        self.assertEqual((r["state"], r["queued_ms"]), ("walking", None))
        self.put("frostline-text-cmd-7.started", b'{"queued_ms":1,"x":"\xff"}')
        self.assertEqual(self.stall()["queued_ms"], None, "invalid UTF-8")

    def test_another_commands_marks_are_not_this_ones(self) -> None:
        self.put("frostline-text-cmd-6.taken")
        self.put("frostline-text-cmd-6.started", '{"queued_ms":1}')
        self.assertEqual(self.stall(n=7)["state"], "no-pickup")

    def test_a_marker_the_guest_wrote_is_read_with_care(self) -> None:
        self.put("frostline-text-cmd-7.taken")
        for name, body in {
            "not json": "queued",
            "negative": '{"queued_ms":-1}',
            "huge": '{"queued_ms":1e300}',
            "a string": '{"queued_ms":"4"}',
            "a bool": '{"queued_ms":true}',
            "null": '{"queued_ms":null}',
            "a list": "[1]",
            "past a day": '{"queued_ms":86400001}',
            "oversize": '{"queued_ms":1,"pad":"' + "x" * 400 + '"}',
        }.items():
            with self.subTest(marker=name):
                self.put("frostline-text-cmd-7.started", body)
                r = self.stall()
                self.assertEqual(
                    (r["state"], r["queued_ms"]),
                    ("walking", None),
                    "a marker that says nothing usable still means the read started",
                )
                self.assertNotIn("started after", r["why"])

    def test_a_link_a_pipe_and_a_folder_are_not_the_observers_mark(self) -> None:
        self.put("frostline-text-cmd-7.taken")
        target = self.fr / "target"
        target.write_text('{"queued_ms":5}')
        for name, make in {
            "link": lambda p: os.symlink(target, p),
            "dangling link": lambda p: os.symlink(self.fr / "nowhere", p),
            "pipe": lambda p: os.mkfifo(p),
            "folder": lambda p: os.mkdir(p),
        }.items():
            with self.subTest(marker=name):
                marker = self.fr / "frostline-text-cmd-7.started"
                if marker.is_symlink() or marker.exists():
                    marker.unlink() if not marker.is_dir() else marker.rmdir()
                make(marker)
                r = self.stall()  # a pipe must not block the reader
                self.assertEqual((r["state"], r["started"]), ("queued", False))


class TextCmdTimeout(Frames):
    """text_cmd end to end on a pinned frames folder, with a thread playing the in-app observer"""

    def run_cmd(self, observer: Callable[[], None]) -> Failure:
        thread = threading.Thread(target=observer, daemon=True)
        thread.start()
        x = caught(
            lambda: fl.text_cmd(
                {"id": f"stall-{id(self)}"},
                "tree",
                "all",
                timeout=0.4,
                pinned_frames=self.fr,
                deadline=time.monotonic() + 30,
            )
        )
        thread.join(5)
        return x

    def claim(self, marker: str | None = None, n: int = 1) -> Callable[[], None]:
        def observer() -> None:
            command = self.fr / f"frostline-text-cmd-{n}.txt"
            end = time.time() + 5
            while not command.exists() and time.time() < end:
                time.sleep(0.002)
            os.rename(command, self.fr / f"frostline-text-cmd-{n}.taken")
            if marker is not None:
                (self.fr / f"frostline-text-cmd-{n}.started").write_text(marker)

        return observer

    def test_no_observer(self) -> None:
        x = self.run_cmd(lambda: None)
        self.assertEqual(
            (x.kind, x.extra["read_state"], x.extra["taken"], x.extra["started"]),
            ("timeout", "no-pickup", False, False),
        )
        self.assertIn("did not pick it up", x.message)

    def test_claimed_and_never_started(self) -> None:
        x = self.run_cmd(self.claim())
        self.assertEqual(
            (x.extra["read_state"], x.extra["taken"], x.extra["started"]),
            ("queued", True, False),
        )
        self.assertIn("the app's main thread has not started the read after", x.message)
        self.assertGreaterEqual(x.extra["waited_ms"], 300)
        self.assertIn("longer timeout", x.extra["next"])

    def test_a_second_command_that_is_not_started_either_is_blocked(self) -> None:
        first = self.run_cmd(self.claim())
        self.assertEqual(first.extra["read_state"], "queued")
        second = self.run_cmd(self.claim(n=2))
        self.assertEqual(
            (second.extra["text_cmd"], second.extra["read_state"]), (2, "blocked")
        )
        self.assertTrue(second.extra["next"].startswith("frostline relaunch"))

    def test_started_and_still_walking(self) -> None:
        x = self.run_cmd(self.claim('{"queued_ms":3300}'))
        self.assertEqual(
            (x.extra["read_state"], x.extra["started"], x.extra["queued_ms"]),
            ("walking", True, 3300),
        )
        self.assertIn("started after 3.3 s in the main-thread queue", x.message)
        self.assertIn("has not finished walking the tree", x.message)


class StalledWait(unittest.TestCase):
    """wait-for: the read that was still unanswered at the deadline is named in the reply, not hidden behind 'no visible node'"""

    def stalled_dev(
        self, state: str, queued_ms: int | None = None, why: str = ""
    ) -> W.Dev:
        class Dev(W.Dev):
            def tree(self) -> dict[str, Any]:
                self.t += 5.2  # the read takes the whole timeout
                raise W.fl.Fail(
                    "timeout",
                    f"no observer result for text command 3 (tree): {why}",
                    text_cmd=3,
                    taken=state != "no-pickup",
                    started=state == "walking",
                    read_state=state,
                    queued_ms=queued_ms,
                    waited_ms=5200,
                    read_why=why,
                    next="x",
                )

        return Dev(W.launcher())

    def test_a_read_still_queued_is_said_in_the_timeout_reply(self) -> None:
        why = "the app's main thread has not started the read after 5.2 s (busy or blocked)"
        x = caught(
            lambda: self.stalled_dev("queued", why=why).run(
                label="Email", gone=False, timeout=5.0
            )
        )
        x = x
        self.assertEqual(x.kind, "timeout")
        self.assertIn("no visible node labelled 'Email' after 5.0 s", x.message)
        self.assertIn(why, x.message)
        self.assertEqual(
            (x.extra["read_state"], x.extra["waited_ms"], x.extra["polls"]),
            ("queued", 5200, 0),
        )
        self.assertIn("--timeout 10", x.extra["next"])
        self.assertIn("longer", x.extra["next"])
        self.assertIn(RELAUNCH_HINT, x.extra["next"])

    def test_a_walking_read_carries_the_queue_time(self) -> None:
        why = "read started after 4.8 s in the main-thread queue and has not finished walking the tree after 0.4 s (busy or blocked)"
        x = caught(
            lambda: self.stalled_dev("walking", 4800, why).run(
                label="Email", gone=False, timeout=5.0
            )
        )
        self.assertEqual(
            (x.extra["read_state"], x.extra["queued_ms"]),
            ("walking", 4800),
        )
        self.assertIn(why, x.message)
        self.assertIn(RELAUNCH_HINT, x.extra["next"])

    def test_a_blocked_app_gets_a_relaunch_first_not_a_longer_wait(self) -> None:
        x = caught(
            lambda: self.stalled_dev(
                "blocked",
                why="the app's main thread has not started this read or the one before it (blocked)",
            ).run(label="Email", gone=False, timeout=5.0)
        )
        self.assertEqual(x.extra["read_state"], "blocked")
        self.assertTrue(
            x.extra["next"].startswith("frostline relaunch"), x.extra["next"]
        )
        self.assertNotIn("--timeout 10", x.extra["next"])

    def test_a_gone_wait_keeps_its_gone_flag_in_the_longer_try(self) -> None:
        x = caught(
            lambda: self.stalled_dev("queued", why="read still queued").run(
                label="Spinner", gone=True, timeout=5.0
            )
        )
        self.assertIn("is still on screen after 5.0 s", x.message)
        self.assertIn("read still queued", x.message)
        self.assertIn("--gone --timeout 10", x.extra["next"])
        self.assertIn(RELAUNCH_HINT, x.extra["next"])

    def test_a_missing_observer_keeps_its_own_next_step(self) -> None:
        x = caught(
            lambda: self.stalled_dev(
                "no-pickup", why="the in-app observer did not pick it up"
            ).run(label="Email", gone=False, timeout=5.0)
        )
        self.assertEqual(x.extra["read_state"], "no-pickup")
        self.assertNotIn("--timeout 10", x.extra["next"])

    def test_a_label_that_is_simply_missing_says_nothing_about_a_stall(self) -> None:
        dev = W.Dev(W.launcher())
        x = caught(lambda: dev.run(label="Email", gone=False, timeout=2.0))
        self.assertEqual(x.kind, "timeout")
        self.assertNotIn("read_state", x.extra)
        self.assertNotIn("main thread", x.message)


class ObserverKeepsItsTimingInTheRunRecord(Frames):
    """the in-app observer's tree timing goes to a frames/*.stderr file the supervisor already keeps after the session"""

    def source(self) -> str:
        if not OBSERVER.is_file():
            self.skipTest("the runtime sources are not in this copy of the repository")
        return OBSERVER.read_text()

    def test_the_observer_writes_the_started_mark_and_a_followed_log(self) -> None:
        text = self.source()
        self.assertRegex(text, r"static void mark_started\(int n, double queued\)")
        self.assertIn('"/frames/%s-cmd-%d.started"', text)
        self.assertIn('"/frames/%s-observer.stderr"', text)
        self.assertRegex(text, r"mark_started\(n, queued\);")
        mark = text[
            text.index("static void mark_started") : text.index(
                "static void observer_log(const char *format, ...) __attribute__"
            )
        ]
        self.assertIn(
            "rename(tmp, path)", mark, "a reader sees the whole mark or none of it"
        )
        self.assertIn(
            "if ((size_t)length >= sizeof(line)) length = (int)sizeof(line) - 1;", mark
        )
        self.assertRegex(
            text,
            r'observer_log\("frostline-text-cmd n=%d verb=tree status=ok nodes=%lu web=%lu queued_ms=%.0f run_ms=%.0f',
        )
        self.assertRegex(text, r'queued >= 1000 && \[verb isEqualToString:@"tree"\]')

    def test_the_guests_log_is_capped_at_one_mebibyte(self) -> None:
        text = self.source()
        self.assertIn("#define TI_OBSERVER_LOG_CAP (1 << 20)", text)
        self.assertRegex(
            text, r"info\.st_size >= TI_OBSERVER_LOG_CAP\) \(void\)ftruncate\(fd, 0\)"
        )

    def test_only_numbers_and_fixed_words_reach_the_kept_log(self) -> None:
        calls = re.findall(r'observer_log\(("frostline.*?)\);', self.source(), re.S)
        self.assertGreaterEqual(len(calls), 2)
        for call in calls:
            self.assertNotIn(
                "after=", call, "typed text must never reach the run record"
            )
            self.assertNotIn(
                "%s",
                re.split(r'",', call, maxsplit=1)[0],
                "a string argument could carry typed text",
            )

    def test_the_log_name_is_one_the_supervisor_follows(self) -> None:
        for prefix in ("frostline-text", "frostline-hosted-4242-text"):
            self.assertTrue(FL.NAME.fullmatch(prefix + "-observer.stderr"), prefix)

    def test_the_frame_log_follower_keeps_the_log_with_its_caps_after_the_frames_folder_is_gone(
        self,
    ) -> None:
        lines = "".join(
            f"frostline-text-cmd n={i} verb=tree status=ok nodes=5 web=0 queued_ms={3300 + i} run_ms=130\n"
            for i in range(1, 400)
        )
        self.put("frostline-text-observer.stderr", lines)
        out = Path(self._tmp.name) / "record"
        logs = FL.FrameLogs(self.fr, out, file_cap=4096, total_cap=1 << 20, period=0.01)
        logs.finish()
        kept = (out / "frostline-text-observer.stderr").read_text()
        self.assertTrue(kept.startswith("frostline-text-cmd n=1 verb=tree status=ok"))
        self.assertLessEqual(len(kept), 2048 + 100, "the head is half the per-file cap")
        tail = (out / "frostline-text-observer.stderr.tail").read_text()
        self.assertIn("n=399 verb=tree", tail, "the newest reads survive in the tail")
        self.assertIn("queued_ms=3699 run_ms=130", tail)
        for f in self.fr.iterdir():
            f.unlink()
        self.fr.rmdir()  # the session ended: frames/ is gone, the record is not
        self.assertTrue((out / "frostline-text-observer.stderr").exists())
        self.assertIn(
            "queued_ms=", (out / "frostline-text-observer.stderr.tail").read_text()
        )


if __name__ == "__main__":
    unittest.main()
