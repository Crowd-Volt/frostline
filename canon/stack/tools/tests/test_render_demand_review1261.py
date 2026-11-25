"""Render on demand (#1261), the independent review's findings, one group of tests each.

Every group failed against the code the review read (head 5d4e21169) and passes against the fixes; the group names carry the
finding number."""

import argparse
import contextlib
import os
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any, NoReturn, cast
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="demand-review-test-"))

import frostline_core as F  # noqa: E402
import frostline_demand as D  # noqa: E402
import test_render_demand_page as P  # noqa: E402
from frostline_commands.host import Host  # noqa: E402

SOURCE = P.SOURCE
S = P.S
# How long a test waits for a stand-in DisplayHost that WILL answer. The answer is a condition (the wait ends when it comes), so the
# bound only decides how loaded a box may be before the test gives up; 0.1 to 3 s made the gate flaky on a busy runner.
ANSWER_WAIT_S = 60.0


from frostline_commands import lifecycle  # noqa: E402


class Frames:
    """a frames folder: the page, the present file with its activity record, and a stand-in DisplayHost on demand"""

    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="fl-rev-")
        self.fr = Path(self.tmp.name)
        (self.fr / D.PAGE).write_bytes(D.page_bytes().ljust(4096, b"\0"))
        (self.fr / D.PRESENT).write_bytes(b"\0" * 4096)
        self.stop = threading.Event()
        self.threads: list[threading.Thread] = []
        # record() and answers() read the whole present file, change a field and replace it, and the serve() thread (one per call,
        # and a test may start two) calls record() while the test's own thread does: without this lock two writers shared one
        # `.present.tmp` (the second os.replace found it gone: FileNotFoundError) and lost each other's fields.
        self.write_lock = threading.Lock()
        self.record(count=1, ns=1, box=(0, 200, 10, 10))

    def record(
        self,
        count: int = 0,
        ns: int = 0,
        box: tuple[int, int, int, int] = (0, 0, 0, 0),
        served: int = 0,
        demand: bool = True,
        seq: int = 2,
    ) -> None:
        path = self.fr / D.PRESENT
        with self.write_lock:
            raw = bytearray(path.read_bytes())
            raw[D.ACT_OFFSET : D.ACT_OFFSET + D.ACT.size] = D.ACT.pack(
                D.ACT_MAGIC, 1, seq, count, ns, *box, served, 0, int(demand)
            )
            tmp = self.fr / ".present.tmp"
            tmp.write_bytes(bytes(raw))
            os.replace(
                tmp, path
            )  # whole or not at all, as DisplayHost's in-place seqlock write is to a reader

    def answers(self, rendered: int = 0, unchanged: int = 0) -> None:
        """the how-requests-were-answered record at display.present + 256"""
        path = self.fr / D.PRESENT
        with self.write_lock:
            raw = bytearray(path.read_bytes())
            raw[D.STATS_OFFSET : D.STATS_OFFSET + D.STATS.size] = D.STATS.pack(
                D.STATS_MAGIC, 1, 2, rendered, unchanged, rendered + unchanged
            )
            tmp = self.fr / ".present.tmp"
            tmp.write_bytes(bytes(raw))
            os.replace(tmp, path)

    def head(self) -> tuple[int, ...]:
        return D.HEAD.unpack((self.fr / D.PAGE).read_bytes()[: D.HEAD.size])

    def serve(self, demand: bool = True) -> None:
        """answer every request of the page at once, like a DisplayHost in demand mode"""

        def run() -> None:
            while not self.stop.is_set():
                try:
                    want = D.HEAD.unpack(
                        (self.fr / D.PAGE).read_bytes()[: D.HEAD.size]
                    )[1]
                except (OSError, struct.error):
                    want = 0
                if want:
                    with contextlib.suppress(OSError):
                        self.record(count=1, ns=1, served=want, demand=demand)
                time.sleep(0.002)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.threads.append(t)

    def close(self) -> None:
        self.stop.set()
        for t in self.threads:
            t.join(timeout=2)
        self.tmp.cleanup()


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.dev = Frames()
        self.addCleanup(self.dev.close)
        self.fr = self.dev.fr


# ------------------------------------------------------------------------------------------------------------ finding 1


class F1XctLease(Base):
    def test_cmd_test_takes_no_lease_before_a_test_device_exists(self) -> None:
        with (
            mock.patch.object(F, "pixel_lease") as lease,
            mock.patch.object(lifecycle, "run_test", return_value="ran"),
        ):
            self.assertEqual(F.cmd_test(argparse.Namespace()), "ran")
        lease.assert_not_called()

    def pixels(
        self, cfg: dict[str, Any], iname: str = "t-r1"
    ) -> tuple[Any, dict[str, Any]]:
        """TestPixels over a session the test moves; the session starts in the shape `up --no-wait` writes: booting, no frames"""
        session: dict[str, Any] = {"id": iname, "state": "booting", "run": "/x/run"}
        host = cast(
            Host,
            types.SimpleNamespace(
                read_session=lambda: session, pixel_lease=F.pixel_lease
            ),
        )
        held = lifecycle.TestPixels(host, cfg, iname)
        self.addCleanup(held.close)
        return held, session

    def supervisor_adds_frames(self, session: dict[str, Any]) -> None:
        session.update(
            prefix=str(self.fr.parent), frames=str(self.fr), state="launching"
        )

    def test_the_lease_waits_for_the_frames_the_supervisor_adds_later(self) -> None:
        held, session = self.pixels({"ui_target": "AppUITests"})
        self.assertFalse(
            held.poll()
        )  # booting: no frames key yet (the old code gave up here for good)
        self.assertFalse(D.leased(self.fr))
        self.supervisor_adds_frames(session)
        self.assertTrue(held.poll())
        self.assertTrue(D.leased(self.fr))
        held.close()
        self.assertFalse(D.leased(self.fr))

    def test_polling_again_takes_one_lease_only(self) -> None:
        held, session = self.pixels({"ui_target": "AppUITests"})
        self.supervisor_adds_frames(session)
        held.poll()
        held.poll()
        held.close()
        self.assertFalse(D.leased(self.fr))  # one count taken, one dropped

    def test_another_devices_session_is_not_the_tests(self) -> None:
        held, session = self.pixels({"ui_target": "AppUITests"})
        session["id"] = "agent-a"
        self.supervisor_adds_frames(session)
        self.assertFalse(held.poll())
        self.assertFalse(D.leased(self.fr))
        session.clear()  # no session at all
        self.assertFalse(held.poll())

    def test_a_unit_test_run_needs_no_pixels(self) -> None:
        held, session = self.pixels({})
        self.supervisor_adds_frames(session)
        self.assertFalse(held.poll())
        self.assertFalse(D.leased(self.fr))

    def test_the_lease_does_not_wait_for_a_device_that_is_still_launching(self) -> None:
        shutil.rmtree(self.fr)  # the runner has not made the frames folder yet
        held, session = self.pixels({"ui_target": "AppUITests"})
        self.supervisor_adds_frames(session)
        t0 = time.monotonic()
        self.assertTrue(held.poll())
        self.assertLess(time.monotonic() - t0, 1.0)
        self.fr.mkdir()
        (self.fr / D.PAGE).write_bytes(D.page_bytes().ljust(4096, b"\0"))
        time.sleep(
            0.8
        )  # the beat thread finds the page the runner made after the lease was taken
        self.assertGreaterEqual(self.dev.head()[2], 1)

    def test_run_test_polls_while_it_waits_and_closes_in_a_finally(self) -> None:
        src = (TOOLS / "frostline_commands/lifecycle.py").read_text()
        body = src[src.index("def run_test(") :]
        launch = body.index("host._launch_up(")
        make = body.index("pixels = TestPixels(")
        loop = body.index("app_run is None", make)
        poll_in_loop = body.index("pixels.poll()", loop)
        sleep = body.index("host.time.sleep(1)", poll_in_loop)
        self.assertLess(launch, make)
        self.assertLess(
            poll_in_loop, sleep
        )  # every second of the wait, until the frames are there
        finally_close = body.index("pixels.close()", sleep)
        self.assertLess(body.rindex("finally:", 0, finally_close), finally_close)
        self.assertLess(finally_close, body.index("host.cmd_down("))


# ------------------------------------------------------------------------------------------------------------ finding 2


class F2WatchBase(Base):
    def setUp(self) -> None:
        super().setUp()
        self.s = {"id": "rev", "state": "ready"}
        for p in (
            mock.patch.object(F, "frames", lambda s: self.fr),
            mock.patch.object(F, "screen_size", lambda s=None, raw=None: (402, 874)),
            mock.patch.object(F, "session_time_scale", lambda s: 1),
            mock.patch.object(F, "animation_pending", lambda s: False),
        ):
            p.start()
            self.addCleanup(p.stop)

    def advance(self, box: tuple[int, int, int, int] = (0, 300, 402, 100)) -> None:
        a = D.activity(self.fr)
        assert a is not None
        self.dev.record(count=a["count"] + 1, ns=2, box=box)


class F2SettleBase(F2WatchBase):
    def test_an_update_that_landed_before_the_watch_started_is_a_change(self) -> None:
        base = F.present_count(self.s)
        self.advance()  # lands while send_plan() waits for the injector's result
        t0 = time.monotonic()
        r = F.watch_screen(self.s, 0.05, 2.0, base=base, no_change_s=0.7)
        self.assertTrue(r["changed"], r)
        self.assertLess(
            time.monotonic() - t0, 0.6
        )  # settled on the quiet window, not the no-change wait

    def test_the_same_update_without_a_base_is_the_baseline(self) -> None:
        self.advance()
        r = F.watch_screen(self.s, 0.05, 2.0, no_change_s=0.2)
        self.assertFalse(r["changed"])

    def test_a_status_bar_tick_before_the_watch_is_no_change(self) -> None:
        base = F.present_count(self.s)
        self.advance(box=(300, 10, 60, 30))
        r = F.watch_screen(self.s, 0.05, 2.0, base=base, no_change_s=0.2)
        self.assertFalse(r["changed"])

    def test_a_base_that_matches_changes_nothing(self) -> None:
        r = F.watch_screen(
            self.s, 0.05, 2.0, base=F.present_count(self.s), no_change_s=0.2
        )
        self.assertFalse(r["changed"])

    def test_a_fast_update_during_send_plan_keeps_settle_changed_and_quick(
        self,
    ) -> None:
        # Settle.arm() read the count, send_plan() waited for the injector, a one-frame change landed, Settle.finish() starts
        # the watch with exactly these arguments: it must say changed (no false screen_may_be_stale, no --strict no-effect)
        # and settle on the quiet window, not burn the whole no-change wait
        base = F.present_count(self.s)
        self.advance()
        t0 = time.monotonic()
        r = F.watch_screen(
            self.s,
            F.SETTLE_QUIET_S,
            2.0,
            base=base,
            no_change_s=F.SETTLE_NO_CHANGE_S,
        )
        self.assertTrue(r["changed"] and r["settled"], r)
        self.assertLess(time.monotonic() - t0, F.SETTLE_NO_CHANGE_S)

    def test_the_activity_watch_seed_is_the_only_new_input(self) -> None:
        recs = iter(
            [
                {"count": 11, "ns": 0, "box": (0, 300, 50, 50)},
                {"count": 11, "ns": 0, "box": (0, 300, 50, 50)},
            ]
        )
        w = D.ActivityWatch(lambda: next(recs), seed=10)
        self.assertTrue(w.feed(1.0).changed)
        self.assertEqual(w.changes, 1)


# ------------------------------------------------------------------------------------------------------------ finding 3 + 8


class OneShot:
    """the harness of test_render_demand_page, driven with files; every answer is waited for at most five seconds"""

    def __init__(self, exe: Path) -> None:
        self.p = subprocess.Popen(
            [str(exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )

    def ask(self, op: str, now: int, arg: str) -> str:
        assert self.p.stdin is not None and self.p.stdout is not None
        self.p.stdin.write(f"{op} {now} {arg}\n")
        self.p.stdin.flush()
        ready, _, _ = select.select([self.p.stdout], [], [], 5.0)
        if not ready:
            self.p.kill()
            raise AssertionError(f"{op} blocked on {arg}: the page was waited on")
        line = self.p.stdout.readline()
        if not line:
            self.p.wait(timeout=5)
            raise AssertionError(
                f"the compositor died (rc {self.p.returncode}) on {op} {arg}"
            )
        return line.strip()

    def close(self) -> None:
        assert self.p.stdin is not None and self.p.stdout is not None
        self.p.stdin.close()
        with contextlib.suppress(Exception):
            self.p.wait(timeout=5)
        self.p.stdout.close()


@unittest.skipUnless(P.CC, "no C compiler")
class F3GuestWritablePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="fl-rev-c-")
        src = Path(cls.tmp) / "d.c"
        src.write_text(P.HARNESS % P.region())
        cls.exe = Path(cls.tmp) / "d"
        assert P.CC is not None
        subprocess.run(
            [P.CC, "-O1", "-Wall", "-Werror", "-o", str(cls.exe), str(src)], check=True
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self) -> None:
        self.d = Path(tempfile.mkdtemp(prefix="fl-rev-f-"))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.page = self.d / "display.demand"
        self.page.write_bytes(D.page_bytes().ljust(4096, b"\0"))
        self.c = OneShot(self.exe)
        self.addCleanup(self.c.close)

    def decide(self, now: int) -> tuple[int, int]:
        opened, decision = self.c.ask("fdecide", now, str(self.page)).split()
        return int(opened), int(decision)

    def test_the_page_is_read_never_mapped(self) -> None:
        text = SOURCE.read_text()
        start = text.index("/* fldemand-page-begin */")
        end = text.index("static int cvDemandSuppressed(void)")
        self.assertNotIn("mmap(", text[start:end])
        self.assertIn("O_NONBLOCK", text[start:end])

    def test_a_truncated_page_never_kills_the_compositor(self) -> None:
        self.assertEqual(self.decide(S), (1, 0))  # idle: nothing drawn
        os.truncate(
            self.page, 0
        )  # a guest process truncates it under the open descriptor
        self.assertEqual(
            self.decide(S + 1)[1], 1
        )  # nothing readable: draw (never SIGBUS)
        self.assertEqual(self.decide(2 * S + 1), (0, 1))  # the next check drops it
        self.page.write_bytes(
            D.page_bytes(want=1).ljust(4096, b"\0")
        )  # the host repairs it
        self.assertEqual(
            self.decide(4 * S), (1, 1)
        )  # and it is read again: request pending

    def test_a_fifo_in_the_pages_place_is_refused_not_waited_on(self) -> None:
        self.assertEqual(self.decide(S), (1, 0))
        self.page.unlink()
        os.mkfifo(self.page)
        self.assertEqual(self.decide(3 * S), (0, 1))  # refused: every tick draws
        self.assertEqual(self.decide(6 * S), (0, 1))

    def test_a_fifo_at_the_very_first_open_does_not_block(self) -> None:
        self.page.unlink()
        os.mkfifo(self.page)
        self.assertEqual(self.decide(S), (0, 1))

    def test_a_symlink_is_not_followed(self) -> None:
        real = self.d / "real"
        real.write_bytes(D.page_bytes().ljust(4096, b"\0"))
        self.page.unlink()
        self.page.symlink_to(real)
        self.assertEqual(self.decide(S), (0, 1))

    def test_an_unlinked_page_draws_every_tick_until_the_host_recreates_it(
        self,
    ) -> None:
        self.assertEqual(self.decide(S), (1, 0))
        self.page.unlink()
        self.assertEqual(self.decide(3 * S), (0, 1))
        self.page.write_bytes(D.page_bytes().ljust(4096, b"\0"))
        self.assertEqual(self.decide(5 * S), (1, 0))  # the new page is read; idle again

    def test_a_replaced_page_is_the_pages_now(self) -> None:
        self.assertEqual(self.decide(S), (1, 0))
        new = self.d / "new"
        new.write_bytes(D.page_bytes(want=7).ljust(4096, b"\0"))
        os.replace(new, self.page)  # a different inode
        self.assertEqual(self.decide(3 * S), (1, 1))  # want 7 is owed

    def test_a_directory_is_refused(self) -> None:
        self.page.unlink()
        self.page.mkdir()
        self.assertEqual(self.decide(S), (0, 1))

    def test_the_page_is_open_when_the_second_frame_asks_for_it(self) -> None:
        # render 1 decides (and so opens the page); a request made after it is pending at once, not a heartbeat later (finding 8)
        self.assertEqual(self.decide(S), (1, 0))
        self.page.write_bytes(D.page_bytes(want=1).ljust(4096, b"\0"))
        self.assertEqual(self.c.ask("fpending", S + 1, str(self.page)), "1")

    def test_a_dropped_page_is_a_render_never_a_sleep_until_the_rest_beat(self) -> None:
        # finding (re-review 2): after a replace or unlink a calm screen must not wait for the 5 s rest beat
        self.assertEqual(self.decide(S), (1, 0))
        self.assertEqual(
            self.c.ask("fowed", S + 1, str(self.page)), "0"
        )  # idle: nothing owed
        self.page.unlink()
        self.assertEqual(
            self.c.ask("fowed", S + 300_000_000, str(self.page)), "1"
        )  # looked for again at once: render
        self.page.write_bytes(D.page_bytes().ljust(4096, b"\0"))
        self.assertEqual(
            self.c.ask("fowed", S + 600_000_000, str(self.page)), "0"
        )  # a new idle page: calm again
        new = self.d / "new"
        new.write_bytes(D.page_bytes(want=9).ljust(4096, b"\0"))
        os.replace(new, self.page)  # replaced by another inode asking for a frame
        self.assertEqual(self.c.ask("fowed", S + 900_000_000, str(self.page)), "1")

    def test_a_truncated_page_is_owed_a_render(self) -> None:
        self.assertEqual(self.decide(S), (1, 0))
        os.truncate(self.page, 0)
        self.assertEqual(
            self.c.ask("fowed", S + 1, str(self.page)), "1"
        )  # unreadable: render

    def test_a_launch_that_draws_every_tick_still_answers_requests(self) -> None:
        self.page.write_bytes(D.page_bytes(want=3).ljust(4096, b"\0"))
        self.assertEqual(
            self.c.ask("fskip0", S, str(self.page)), "0"
        )  # never skips (not demand mode) ...
        self.assertEqual(
            self.c.ask("served", S, "none"), "3"
        )  # ... and the request it read is marked served
        self.assertEqual(
            self.c.ask("fskip1", 2 * S, str(self.page)), "1"
        )  # demand mode: idle again, skip

    def test_pending_asks_for_the_page_again(self) -> None:
        text = SOURCE.read_text()
        self.assertIn(
            "fldemand_owed_mode(cvDemand.installed,&cvDemand.st,&cvDemand.src", text
        )
        self.assertIn("FLDEMAND_RECHECK_NS", text)

    def test_the_first_render_opens_the_page_and_the_install_does(self) -> None:
        text = SOURCE.read_text()
        body = text[text.index("- (NSDictionary *)renderReservedRoot:") :]
        body = body[: body.index("- (BOOL)pacingWantsFrame {")]
        decide = body.index("int demandQuiet=cvDemandSuppressed();")
        self.assertLess(decide, body.index("BOOL suppress=_previous"))
        self.assertNotIn("&& cvDemandSuppressed()", body)
        self.assertIn("(void)cvDemandPage(nowNS());", text)


# ------------------------------------------------------------------------------------------------------------ finding 4


class F4NoStalePixels(Base):
    def test_a_page_unlinked_while_demand_mode_runs_is_made_again_and_answered(
        self,
    ) -> None:
        (self.fr / D.PAGE).unlink()
        self.dev.serve()
        r = D.fresh_frame(self.fr, timeout=ANSWER_WAIT_S)
        self.assertTrue(r["requested"] and r["served"], r)
        self.assertTrue((self.fr / D.PAGE).is_file())

    def test_a_request_nobody_answers_is_not_served(self) -> None:
        (self.fr / D.PAGE).unlink()
        r = D.fresh_frame(self.fr, timeout=0.1)
        self.assertFalse(r["served"], r)

    def test_a_corrupted_page_never_hands_back_old_pixels(self) -> None:
        self.dev.record(
            count=1, ns=1, served=10
        )  # DisplayHost has answered ten requests
        page = bytearray((self.fr / D.PAGE).read_bytes())
        page[8] ^= 0xFF  # a guest corrupts the page: the check word no longer matches
        (self.fr / D.PAGE).write_bytes(bytes(page))
        r = D.fresh_frame(self.fr, timeout=0.1)  # no DisplayHost answers
        self.assertFalse(r["served"], r)
        self.assertEqual(
            self.dev.head()[1], 11
        )  # the new request is strictly after what was served

    def test_a_reset_page_still_asks_for_a_new_frame(self) -> None:
        self.dev.record(count=1, ns=1, served=3)
        (self.fr / D.PAGE).write_bytes(
            D.page_bytes(want=3).ljust(4096, b"\0")
        )  # want == served
        r = D.fresh_frame(self.fr, timeout=0.1)
        self.assertFalse(r["served"], r)
        self.assertEqual(self.dev.head()[1], 4)

    def test_a_page_truncated_between_the_size_check_and_the_read(self) -> None:
        real = os.pread

        def short(fd: int, n: int, off: int) -> bytes:
            return real(fd, 3, off)

        with mock.patch.object(D.os, "pread", short):
            self.assertIsNotNone(D._bump(self.fr, 1, served=0))  # no struct.error
        self.assertEqual(self.dev.head()[1], 1)

    def test_a_page_truncated_to_nothing_is_written_again(self) -> None:
        os.truncate(self.fr / D.PAGE, 0)
        self.assertEqual(D._bump(self.fr, 2), 1)
        self.assertEqual(self.dev.head()[2], 1)

    def test_a_fifo_in_the_pages_place_neither_blocks_nor_serves(self) -> None:
        (self.fr / D.PAGE).unlink()
        os.mkfifo(self.fr / D.PAGE)
        t0 = time.monotonic()
        r = D.fresh_frame(self.fr, timeout=0.1)
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertFalse(r["served"], r)

    def test_frame_bytes_reads_nothing_when_the_request_went_unanswered(self) -> None:
        (self.fr / "display.rgba").write_bytes(bytes(402 * 874 * 4))
        with (
            mock.patch.object(F, "frames", lambda s: self.fr),
            mock.patch.object(F, "screen_size", lambda s=None, raw=None: (402, 874)),
            mock.patch.object(D, "FRESH_TIMEOUT_S", 0.1),
        ):
            self.assertIsNone(
                F.frame_bytes({})
            )  # nobody answers: a short wait is all it needs
        self.dev.serve()
        with (
            mock.patch.object(F, "frames", lambda s: self.fr),
            mock.patch.object(F, "screen_size", lambda s=None, raw=None: (402, 874)),
            mock.patch.object(D, "FRESH_TIMEOUT_S", ANSWER_WAIT_S),
        ):
            self.assertIsNotNone(
                F.frame_bytes({})
            )  # answered: the bound is a limit, not the thing under test

    def test_flow_frame_says_the_render_went_unanswered(self) -> None:
        with (
            mock.patch.object(F, "screen_size", lambda s=None, raw=None: (402, 874)),
            mock.patch.object(F, "frames", lambda s: self.fr),
            mock.patch.object(D, "FRESH_TIMEOUT_S", 0.1),
        ):
            raw, meta = F.flow_frame({})
        self.assertIsNone(raw)
        self.assertEqual(meta["quality"], "render-unanswered")

    def test_report_frame_of_an_unanswered_request_is_named_stale(self) -> None:
        import frostline_report as FR

        (self.fr / "display.rgba").write_bytes(bytes(FR.FRAME_BYTES))
        shots = Path(tempfile.mkdtemp(prefix="fl-rev-s-"))
        self.addCleanup(shutil.rmtree, shots, True)
        s = {"state": "launching", "frames": str(self.fr)}
        with mock.patch.object(D, "FRESH_TIMEOUT_S", 0.1):
            self.assertEqual(FR.collect_live_frame(s, shots), 1)
        self.assertTrue((shots / "live-launching-stale.png").is_file())


# ------------------------------------------------------------------------------------------------------------ finding 5


class F5GuestCannotSkipARequest(Base):
    """FRAMES is guest-writable: nothing in it may switch a host request off or make the host believe it was answered"""

    def test_the_record_carries_the_flag_but_no_reader_acts_on_it(self) -> None:
        self.dev.record(count=1, ns=1, demand=False)
        a = D.activity(self.fr)
        assert a is not None
        self.assertFalse(a["demand"])
        text = (TOOLS / "frostline_demand.py").read_text()
        body = text[text.index("def fresh_frame(") : text.index("def require_fresh(")]
        self.assertNotIn('["demand"]', body)

    def test_a_cleared_flag_does_not_skip_the_request(self) -> None:
        self.dev.record(
            count=1, ns=1, demand=False
        )  # a guest cleared bit 0 on a demand-mode DisplayHost
        r = D.fresh_frame(self.fr, timeout=0.1)  # nobody answers
        self.assertFalse(r["served"], r)
        self.assertEqual(self.dev.head()[1], 1)  # the request was written

    def test_a_cleared_flag_with_an_answering_host_is_served(self) -> None:
        self.dev.record(count=1, ns=1, demand=False)
        self.dev.serve(demand=False)
        r = D.fresh_frame(self.fr, timeout=ANSWER_WAIT_S)
        self.assertTrue(r["requested"] and r["served"], r)

    def test_an_unlinked_record_is_not_served(self) -> None:
        (self.fr / D.PRESENT).unlink()
        t0 = time.monotonic()
        r = D.fresh_frame(self.fr)  # the default 3 s timeout
        self.assertFalse(r["served"], r)
        self.assertLess(
            time.monotonic() - t0, 1.0
        )  # said so quickly: nothing was drawn yet, or the record was taken away
        self.assertEqual(r.get("error"), "no-activity-record")

    def test_a_corrupt_record_is_not_served(self) -> None:
        raw = bytearray((self.fr / D.PRESENT).read_bytes())
        raw[D.ACT_OFFSET : D.ACT_OFFSET + 4] = b"\xff\xff\xff\xff"
        (self.fr / D.PRESENT).write_bytes(bytes(raw))
        self.assertFalse(D.fresh_frame(self.fr, timeout=0.2)["served"])

    def test_a_forged_served_cannot_be_older_than_the_hosts_own_request(self) -> None:
        self.dev.record(
            count=1, ns=1, served=5
        )  # DisplayHost has answered five requests
        r = D.fresh_frame(self.fr, timeout=0.1)
        self.assertFalse(r["served"], r)  # five is not an answer to request six

    def test_a_fallback_launch_is_asked_and_answers_at_once(self) -> None:
        self.dev.record(count=1, ns=1, demand=False)
        self.dev.serve(demand=False)  # draws every tick, and marks each request served
        r = D.fresh_frame(self.fr, timeout=ANSWER_WAIT_S)
        self.assertTrue(
            r["served"], r
        )  # answered by the tick that drew it, not by running out a timeout (which would say served False)

    def test_the_hosts_own_switch_is_its_environment(self) -> None:
        with mock.patch.dict(os.environ, {"FROSTLINE_DEMAND": "0"}):
            r = D.fresh_frame(self.fr, timeout=0.1)
        self.assertEqual((r["requested"], r["served"]), (False, True))
        self.assertEqual(self.dev.head()[1], 0)

    def test_frame_bytes_without_a_record_reads_nothing(self) -> None:
        (self.fr / D.PRESENT).unlink()
        (self.fr / "display.rgba").write_bytes(bytes(402 * 874 * 4))
        with (
            mock.patch.object(F, "frames", lambda s: self.fr),
            mock.patch.object(F, "screen_size", lambda s=None, raw=None: (402, 874)),
        ):
            self.assertIsNone(F.frame_bytes({}))

    def test_the_host_publishes_the_flag_but_serves_in_both_modes(self) -> None:
        text = SOURCE.read_text()
        publish = text[text.index("static void cvact_publish(") :]
        publish = publish[: publish.index("\n}\n")]
        self.assertIn("a->reserved=cvDemand.installed?1u:0u", publish)
        body = text[text.index("- (NSDictionary *)renderReservedRoot:") :]
        body = body[: body.index("- (BOOL)pacingWantsFrame {")]
        self.assertNotIn("cvDemand.installed && !cvDemand.refresh", body)
        self.assertNotIn("if(cvDemand.installed && nonzero", body)


# ------------------------------------------------------------------------------------------------------------ finding 6


class F6Lease(Base):
    def threads(self) -> list[str]:
        return [t.name for t in threading.enumerate() if "demand-lease" in t.name]

    def test_a_failed_enter_leaves_no_thread_and_no_count(self) -> None:
        before = self.threads()
        with mock.patch.object(D, "fresh_frame", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                D.Lease(self.fr, beat_s=0.02).__enter__()
        self.assertEqual(self.threads(), before)
        self.assertFalse(D.leased(self.fr))
        self.assertNotIn(str(self.fr), D._LEASES)

    def test_a_struct_error_in_enter_is_cleaned_up_too(self) -> None:
        with mock.patch.object(D, "fresh_frame", side_effect=struct.error("short")):
            with self.assertRaises(struct.error):
                D.Lease(self.fr).__enter__()
        self.assertNotIn(str(self.fr), D._LEASES)
        self.assertEqual(self.threads(), [])

    def test_leaving_twice_is_harmless(self) -> None:
        self.dev.serve()
        lease = D.Lease(self.fr, beat_s=0.02)
        lease.__enter__()
        lease.__exit__(None, None, None)
        lease.__exit__(None, None, None)
        self.assertFalse(D.leased(self.fr))
        self.assertNotIn(str(self.fr), D._LEASES)

    def test_leaving_without_entering_is_harmless(self) -> None:
        D.Lease(self.fr).__exit__(None, None, None)
        self.assertNotIn(str(self.fr), D._LEASES)

    def test_a_second_exit_does_not_take_another_holders_lease(self) -> None:
        self.dev.serve()
        a, b = D.Lease(self.fr, beat_s=0.02), D.Lease(self.fr, beat_s=0.02)
        a.__enter__()
        b.__enter__()
        b.__exit__(None, None, None)
        b.__exit__(None, None, None)
        self.assertTrue(D.leased(self.fr))  # A still holds it
        a.__exit__(None, None, None)
        self.assertFalse(D.leased(self.fr))

    def test_a_second_holder_still_asks_for_its_own_first_frame(self) -> None:
        self.dev.serve()
        a = D.Lease(self.fr, beat_s=0.05)
        a.__enter__()
        self.addCleanup(a.__exit__, None, None, None)
        before = self.dev.head()[1]
        with D.Lease(self.fr, beat_s=0.05) as b:
            assert b.fresh is not None
            self.assertTrue(
                b.fresh["requested"], b.fresh
            )  # A's lease is no answer for B's first frame
        self.assertGreater(self.dev.head()[1], before)

    def test_the_first_frame_under_a_lease_is_checked_not_assumed(self) -> None:
        with D.Lease(self.fr, beat_s=0.05) as held:  # nobody answers
            pass
        assert held.fresh is not None
        self.assertFalse(held.fresh["served"])


# ------------------------------------------------------------------------------------------------------------ finding 7


class F7Look(unittest.TestCase):
    def run_look(self, *words: str) -> list[str]:
        import frostline_client_main as client

        seen: list[list[str]] = []

        class Stop(Exception):
            pass

        def run(argv: list[str], *_a: object, **_k: object) -> NoReturn:
            seen.append(list(argv))
            raise Stop

        with (
            mock.patch.object(
                client, "dispatch_argv", lambda argv, *_a, **_k: list(argv)
            ),
            mock.patch.object(client.subprocess, "run", run),
            mock.patch.object(
                client.sys, "argv", ["frostline", "--json", "look", *words]
            ),
        ):
            with contextlib.suppress(Stop):
                client.main()
        self.assertEqual(len(seen), 1, seen)
        return seen[0]

    def test_a_text_look_does_not_ask_for_pixels(self) -> None:
        argv = self.run_look()
        self.assertIn("--perception-wire", argv)
        self.assertNotIn("--broker-frame", argv)

    def test_the_service_reads_pixels_only_when_the_look_needs_them(self) -> None:
        import frostline_look as LK

        text = (TOOLS / "frostline_look.py").read_text()
        start = text.index("    if (image or zoom")
        cond = text[start : text.index("raw = host.frame_bytes(s)", start)]
        self.assertNotIn("perception_wire", cond)
        self.assertIn("broker_frame", cond)
        self.assertTrue(hasattr(LK, "observe"))

    def test_a_text_look_through_the_service_reads_no_pixels(self) -> None:
        import frostline_look as LK

        tree = {
            "nodes": [
                {"label": "One", "vis": 1, "f": [0, 100, 50, 20], "c": [25, 110]},
                {"label": "Two", "vis": 1, "f": [0, 200, 50, 20], "c": [25, 210]},
            ]
        }
        pixels: list[str] = []

        def no_pixels(*_a: object, **_k: object) -> None:
            pixels.append("read")
            return None

        host = types.SimpleNamespace(
            **{k: getattr(F, k) for k in dir(F) if not k.startswith("__")}
        )
        host.live_session = lambda need_ready=True: {"id": "d", "state": "ready"}
        host.get_tree = lambda s, *a, **k: tree
        host.screen_size = lambda s=None, raw=None: (402, 874)
        host.scene_orientation = lambda s: 1
        host.frame_bytes = no_pixels
        a = argparse.Namespace(
            labels=40,
            all_labels=False,
            zoom=None,
            image=False,
            only=None,
            inline_png=False,
            broker_frame=False,
            perception_wire=True,
            remember_frame=True,
        )
        try:
            LK.observe(a, host)
        except Exception:  # noqa: BLE001 - only the pixel read is under test
            pass
        self.assertEqual(pixels, [])


class F7Monitor(unittest.TestCase):
    def test_the_monitor_finds_the_first_ui_frame_on_a_screen_that_stopped_drawing(
        self,
    ) -> None:
        import test_monitor_park as M

        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as td:
            launch = M.Launch(Path(td), 30, None)
            stop = threading.Event()
            frames = launch.prefix / "frames"
            (frames / D.PAGE).write_bytes(D.page_bytes().ljust(4096, b"\0"))
            present = frames / D.PRESENT
            raw = bytearray(present.read_bytes().ljust(4096, b"\0"))

            def record(served: int) -> None:
                raw[D.ACT_OFFSET : D.ACT_OFFSET + D.ACT.size] = D.ACT.pack(
                    D.ACT_MAGIC, 1, 2, 1, 1, 0, 200, 10, 10, served, 0, 1
                )
                tmp = frames / ".present"
                tmp.write_bytes(bytes(raw))
                os.replace(tmp, present)

            record(0)

            def host() -> (
                None
            ):  # DisplayHost in demand mode: draws only what is asked; the launch screen is already up
                while not stop.is_set():
                    want = D.HEAD.unpack((frames / D.PAGE).read_bytes()[: D.HEAD.size])[
                        1
                    ]
                    if want:  # the splash first, the app's UI from the next request on
                        tmp = frames / ".rgba"
                        tmp.write_bytes(
                            M.frame(
                                b"\x44\x55\x66\xff"
                                if want == 1
                                else b"\x01\x02\x03\xff"
                            )
                        )
                        os.replace(tmp, frames / "display.rgba")
                        record(want)
                    time.sleep(0.01)

            t = threading.Thread(target=host, daemon=True)
            t.start()
            try:
                self.assertTrue(
                    M.wait_for(
                        lambda: launch.has(lambda r: r["event"] == "first-ui-frame"),
                        timeout=20,
                    ),
                    launch.rows(),
                )
            finally:
                stop.set()
                t.join(timeout=2)
                launch.close()


if __name__ == "__main__":
    unittest.main()
