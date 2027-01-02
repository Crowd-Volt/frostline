"""Render on demand (#1261), the final pre-merge review: the CLI recorder holds its lease on every
path, no request is answered "served" without a render, a fallback launch answers requests, nothing guest-writable can block the
host, and a settle without pixels never trips over its own evidence type."""

import argparse
import contextlib
import fcntl
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="demand-final-test-"))

import frostline_core as F  # noqa: E402
import frostline_demand as D  # noqa: E402
import frostline_record as REC  # noqa: E402
import frostline_tapjudge as TJ  # noqa: E402
import test_render_demand_page as P  # noqa: E402
from test_render_demand_review1261 import ANSWER_WAIT_S, Base  # noqa: E402

S = P.S


class FakeRecorder:
    """stands in for the recorder: says whether the device's frames were leased while it ran"""

    seen: dict[str, Any] = {}
    frames: Path
    more: dict[str, Any] = {}  # of the summary, for a test that reads the answer

    def __init__(self, *a: object, **k: object) -> None:
        self.stop = False

    def run(self) -> dict[str, Any]:
        FakeRecorder.seen["leased"] = D.leased(FakeRecorder.frames)
        return {"ok": True, "frames": 1, "scale": 1, **FakeRecorder.more}


class RecordHoldsItsLease(Base):
    """finding 1: `frostline record` dispatches to CAPTURE.record() (#1342), never to cmd_record(), so a 1x recording had no lease"""

    def record(self, *words: str, worker: bool = False) -> int | None:
        FakeRecorder.seen = {}
        FakeRecorder.frames = self.fr
        session = {
            "id": "s1",
            "state": "ready",
            "frames": str(self.fr),
            "prefix": str(self.fr.parent),
            "run": str(self.fr),
            "app_run": str(self.fr),
        }
        out = Path(tempfile.mkdtemp(prefix="fl-rec-")) / "take"
        self.addCleanup(shutil.rmtree, out.parent, True)
        env = {"FROSTLINE_RECORD_WORKER": "1"} if worker else {}
        # the capture step, as `_record-capture run` calls it once the Go verb has judged the words
        args = F._parse_dispatch(["record", str(out), *words])
        args.background = args.stop = args.status = False
        code: int | None = 0
        with (
            mock.patch.object(REC, "Recorder", FakeRecorder),
            mock.patch.object(F, "read_session", lambda *a, **k: session),
            mock.patch.object(F, "live_session", lambda *a, **k: session),
            mock.patch.dict(os.environ, env),
            open(os.devnull, "w") as devnull,
            contextlib.redirect_stdout(devnull),
        ):
            from frostline_commands import capture

            try:
                FakeRecorder.seen["answer"] = capture.record(
                    args, F.CommandHost(vars(F), entry_file=F.CLI_FILE)
                )
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else None
            except KeyError:  # the fake recorder's summary has no clock: the take's lease was held and let go by then
                code = None
        return code

    def test_a_foreground_recording_through_main_is_leased_and_lets_go(self) -> None:
        self.record("--seconds", "1")
        self.assertIs(FakeRecorder.seen.get("leased"), True)
        self.assertFalse(D.leased(self.fr))
        self.assertEqual(
            self.dev.head()[2], 0
        )  # beat 0: DisplayHost stops drawing at once

    def test_the_background_worker_with_a_region_is_leased(self) -> None:
        # `record DIR --background ...` (and diffsmoke's record_start) re-runs this command in a worker, without --background
        self.record("--seconds", "1", "--region", "0,100,200,200", worker=True)
        self.assertIs(FakeRecorder.seen.get("leased"), True)

    def test_the_note_about_scale_is_for_a_take_without_a_video(self) -> None:
        # an encoded video has the scale asked for: the note that only a video would have it belongs to the other takes
        more = {"scale": 3, "clock": "present", "kept": 1}
        with (
            mock.patch.object(FakeRecorder, "more", more),
            mock.patch.object(REC, "complete_identity", lambda *a: None),
            mock.patch.object(REC, "encode", lambda *a, **k: {"video": "video.mp4"}),
        ):
            for words, noted in (((), True), (("--video",), False)):
                self.record("--seconds", "1", "--scale", "1", *words)
                answer = FakeRecorder.seen["answer"]
                self.assertEqual(answer.get("video") is not None, not noted, answer)
                self.assertEqual("scale_note" in answer, noted, words)

    def test_every_recording_path_converges_on_one_leased_run(self) -> None:
        src = (TOOLS / "frostline_commands/capture.py").read_text()
        body = src[src.index("def record(") :]
        implementation = body.index("\ndef _record(")
        end = body.find(
            "\ndef ", implementation + 1
        )  # _record may be the file's last function
        body = body if end == -1 else body[:end]
        self.assertEqual(
            body.count(".run()"), 1
        )  # foreground, native, region crop, the worker: one place
        run = body.index("summ = rec.run()")
        self.assertIn("with host.pixel_lease(s):", body[run - 120 : run])
        self.assertLess(
            body.index("a.background"), body.index("with host.pixel_lease(s):")
        )  # the parent returns first
        core = (TOOLS / "frostline_core.py").read_text()
        wrapper = core[core.index("def cmd_record(") :][:400]
        self.assertNotIn(
            "pixel_lease", wrapper
        )  # no second lease for the one remaining caller (Maestro's flow recording)

    # every source under canon/stack/tools (not tests/, not examples/) that names display.rgba, and why it is safe while DisplayHost
    # draws nothing for an unobserved screen
    TOOLS_READERS = {
        "frostline_core.py": "frame_bytes / flow_frame ask DisplayHost for a frame (fresh_frame) before they read",
        "frostline_record.py": "the recorder: its caller holds the lease (CAPTURE.record)",
        "monitor.py": "asks for a frame until the first UI frame is found",
        "frostline_ocr.py": "names the file in its docstring; the frame comes from frame_bytes",
        "frostline_demand.py": "the module itself",
        "frostline_commands/lifecycle.py": "names the file in TestPixels' docstring: the UI-test lease it describes is taken there; reads no pixels",
        "resident-worker/monitor.go": "the Go worker parks only after the first UI frame (monitor.py asked for frames until then); "
        "afterwards it hashes what other consumers make DisplayHost draw and never asks, by design (the density saving)",
        "resident-worker/ctrlcapture.go": "frame.capture: bumps want past served and believes only served >= its own request "
        "(fresh_frame's semantics) before it copies",
        "resident-worker/ctrlcapture_test.go": "frame.capture's tests: a DisplayHost simulator (a producer)",
        "resident-worker/ctrlverify1434_test.go": "frame.capture's regression tests: a DisplayHost simulator (a producer)",
        "resident-worker/ctrlscreen_test.go": "the screen size's tests: a frame file as long as each of two screens (a producer)",
        "resident-worker/guestfolder_test.go": "the guest-file tests: plant links and FIFOs at the frame files (a producer)",
    }
    # the runtime side: producers, and the one guest-side reader
    RUNTIME_READERS = {
        "arm-genuine-ca/genuine_ca_output.m": "DisplayHost: the producer",
        "app-runner/ax_lookup_cache.m": "testmanagerd's _UIRenderDisplay hook reads it inside the device: UI tests hold a pixel lease (lifecycle.TestPixels)",
        "arm-display/probe.m": "the display service's own probe: a producer",
        "arm-display/launcher.c": "the display service: a producer",
        "arm-display/display.c": "the display service: a producer",
        "arm-display/screen_geometry.h": "says in a comment how two screens lie in the file; opens nothing",
    }

    def readers(
        self, root: Path, patterns: tuple[str, ...], skip: tuple[str, ...]
    ) -> set[str]:
        found: set[str] = set()
        for pattern in patterns:
            for p in root.rglob(pattern):
                rel = p.relative_to(root)
                if (
                    rel.parts[0] in skip
                    or ".venv" in rel.parts
                    or "__pycache__" in rel.parts
                ):
                    continue
                if re.search(r"display\.rgba", p.read_text(errors="replace")):
                    found.add(rel.as_posix())
        return found

    def test_the_other_pixel_readers_all_ask_for_a_fresh_frame(self) -> None:
        """the audit: every tools source that names display.rgba (py, go, m), and how it gets a current frame"""
        found = self.readers(TOOLS, ("*.py", "*.go", "*.m"), ("tests", "examples"))
        self.assertLessEqual(
            found,
            set(self.TOOLS_READERS),
            f"a new reader of display.rgba: {sorted(found - set(self.TOOLS_READERS))}",
        )
        self.assertEqual(
            set(self.TOOLS_READERS) - found,
            set(),
            "a listed reader no longer names display.rgba: drop it from the audit",
        )

    def test_the_runtime_sources_that_name_display_rgba_are_known(self) -> None:
        found = self.readers(P.REPO / "runtime", ("*.m", "*.c", "*.h"), ())
        self.assertLessEqual(
            found,
            set(self.RUNTIME_READERS),
            f"a new runtime source naming display.rgba: {sorted(found - set(self.RUNTIME_READERS))}",
        )


@unittest.skipUnless(P.CC, "no C compiler")
class FallbackAnswersRequests(Base):
    """finding 3: with the pin refused or FROSTLINE_ANIM_CLOCK=off DisplayHost (installed 0) still answers requests, and a request
    wakes it (pacingWantsFrame asks cvDemandPending, which used to say 0 unless demand mode was installed)"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="fl-fb-")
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

    def owed(self, mode: int, page: bytes | None, now: int = S) -> int:
        path = self.fr / "page"
        path.unlink(missing_ok=True)
        if page is not None:
            path.write_bytes(page.ljust(4096, b"\0"))
        out = subprocess.run(
            [str(self.exe)],
            input=f"fowedm{mode} {now} {path}\n",
            capture_output=True,
            text=True,
            timeout=5,
        )
        return int(out.stdout.split()[0])

    def test_a_request_wakes_a_launch_that_draws_every_tick(self) -> None:
        self.assertEqual(
            self.owed(0, D.page_bytes(want=1)), 1
        )  # installed 0: a calm screen on the 5 s rest beat is woken

    def test_no_request_no_wake_in_either_mode(self) -> None:
        self.assertEqual(self.owed(0, D.page_bytes()), 0)
        self.assertEqual(self.owed(1, D.page_bytes()), 0)

    def test_without_a_page_demand_mode_renders_and_a_fallback_launch_never_spins(
        self,
    ) -> None:
        self.assertEqual(self.owed(1, None), 1)  # nothing readable: render
        self.assertEqual(
            self.owed(0, None), 0
        )  # an older runner has no page: nothing to wake for, never 60 Hz

    def test_the_call_site_uses_the_mode_aware_question(self) -> None:
        text = P.SOURCE.read_text()
        self.assertIn(
            "fldemand_owed_mode(cvDemand.installed,&cvDemand.st,&cvDemand.src,",
            text[text.index("static int cvDemandPending(void)") :][:300],
        )

    def test_a_host_that_draws_every_tick_answers_a_frame_request_promptly(
        self,
    ) -> None:
        for _ in ("refused pin", "animation clock off"):
            self.dev.record(count=1, ns=1, demand=False)
            self.dev.serve(demand=False)
            # "promptly" = answered by the tick that drew the frame, which `served` True proves: a host that ignored the
            # request could only run out the timeout (served False). The settle's and the monitor's bounds (0.5 s, 3 s) were
            # the timeouts here and failed on a busy runner without the host being slow; the wait is a condition now.
            for _ in range(2):
                self.assertTrue(D.fresh_frame(self.fr, timeout=ANSWER_WAIT_S)["served"])


class MemoHoldNeverAnswers(unittest.TestCase):
    """finding 2c: the no-op box memo hold stores the damage in carry and renders nothing: it must not mark a request served"""

    def test_a_request_is_never_held_and_the_hold_never_answers(self) -> None:
        text = P.SOURCE.read_text()
        body = text[text.index("- (NSDictionary *)renderReservedRoot:") :]
        body = body[: body.index("- (BOOL)pacingWantsFrame {")]
        hold = body[body.index("if(memoHit>=0 && cvdmg.memoCounts[memoHit]>=4") :]
        head, _, rest = hold.partition("Damage is the no-op box; held.")
        self.assertIn(
            "!cvDemandOwed()", head[: head.index("{")]
        )  # an owed request renders
        self.assertNotIn("fldemand_served", head)  # and the hold itself answers nothing
        self.assertNotIn("cvdemand_answered", head)

    def test_the_served_unchanged_lever_is_gone(self) -> None:
        text = P.SOURCE.read_text()
        for gone in (
            "fldemand_saw_change",
            "fldemand_needs_full",
            "cvDemandAnimating",
            "sawChange",
            "cvDemand.dirty",
        ):
            self.assertNotIn(gone, text)
        body = text[text.index("- (NSDictionary *)renderReservedRoot:") :]
        skipped = body[body.index("if(cvDemand.skipped) {") :]
        skipped = skipped[: skipped.index("fail(error")]
        # density-budget: a skipped tick keeps what it consumed (undrawn) instead of the r10 rule's forced full frame, and
        # still forces one whenever it cannot say what changed. Every kept box is drawn: no dirty flag, no served-unchanged
        # for a tick that saw damage.
        rule = skipped[skipped.index("if(cvdmg.undrawnOff") :]
        cond, _, rest = rule.partition("{")
        for why in (
            "cvdmg.undrawnOff",
            "!dmgOk",
            "!cvdmg.preValid",
            "cvdmg.preAnim",
            "cvdmg.lastAnim",
            "cvdmg.glassAnim",
            "cvGlassRedraw.pending",
            "settle",
        ):
            self.assertIn(why, cond)
        full, _, keep = rest.partition("} else {")
        self.assertIn("cvDemand.refresh=1;", full)
        self.assertIn("cvdmg_rect_union(cvdmg.undrawn,dmgBox);", keep)
        self.assertIn("cvdmg_rect_union(cvdmg.undrawn,cvdmg.prePB);", keep)
        self.assertLess(
            skipped.index("cvGlassRedraw.pending"), skipped.index("cvGlassRedrawDone(")
        )  # read before it is cleared
        self.assertIn("if(dmgOk)cvdmg.prev=dmgSeed;", skipped)
        # the first drawn tick adds undrawn to its damage before the clip is decided, and the transition forces a full
        # frame only without damage history
        merge = body.index("if(!suppress && cvdmg.undrawn[2]>0)")
        self.assertLess(merge, body.index("int clip=cvdmg.mode && dmgOk"))
        self.assertIn(
            "if(cvDemand.installed && !suppress && cvDemand.suppressed && (cvdmg.undrawnOff || !cvdmg.mode))cvDemand.refresh=1;",
            body,
        )


class GuestCannotBlockTheHost(Base):
    """finding 4: /frames is guest-writable"""

    def hold_lock(self) -> int:
        fd = os.open(self.fr / D.PAGE, os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_SH)
        self.addCleanup(os.close, fd)
        return fd

    def test_a_guest_holding_the_pages_lock_cannot_hang_a_request(self) -> None:
        self.hold_lock()
        t0 = time.monotonic()
        r = D.fresh_frame(self.fr, timeout=0.5)
        waited = time.monotonic() - t0
        self.assertGreaterEqual(waited, 0.5)  # the reader's own time, no shorter bound
        self.assertLess(waited, 5.0)  # and no longer: the held lock is never waited on
        self.assertFalse(r["served"], r)  # not written, so not served: never stale
        self.assertEqual(r.get("error"), "demand-page-unwritable")

    def test_a_writer_holding_the_lock_longer_than_a_beat_is_waited_for(self) -> None:
        # a racing pixel reader holds the page's lock for a pread and a pwrite; on a starved host that hold can outlast the
        # old fixed 0.25 s wait, which answered "demand-page-unwritable" long before the reader's own timeout (flakes-8c)
        fd = os.open(self.fr / D.PAGE, os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        timer = threading.Timer(0.6, fcntl.flock, (fd, fcntl.LOCK_UN))
        self.addCleanup(timer.cancel)
        self.dev.serve()
        timer.start()
        r = D.fresh_frame(self.fr, timeout=ANSWER_WAIT_S)
        self.assertTrue(r["served"], r)

    def test_a_record_torn_longer_than_the_no_record_bound_is_waited_for(self) -> None:
        # a starved DisplayHost can sit between its odd and even seq writes past NO_RECORD_S: the record is there, so the
        # reader waits its own time for the answer instead of calling it "no-activity-record" (flakes-8c)
        self.dev.record(count=1, ns=1, seq=3)
        timer = threading.Timer(D.NO_RECORD_S * 2, self.dev.serve)
        self.addCleanup(timer.cancel)
        timer.start()
        r = D.fresh_frame(self.fr, timeout=ANSWER_WAIT_S)
        self.assertTrue(r["served"], r)

    def test_the_lease_enters_and_leaves_under_a_held_lock(self) -> None:
        self.hold_lock()
        t0 = time.monotonic()
        with D.Lease(self.fr, beat_s=0.05, fresh=False):
            pass
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertFalse(D.leased(self.fr))

    def test_poke_and_release_are_bounded_too(self) -> None:
        self.hold_lock()
        t0 = time.monotonic()
        D._poke(self.fr)
        D._release_beat(self.fr)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_the_lock_is_taken_again_once_the_guest_lets_go(self) -> None:
        fd = self.hold_lock()
        real = fcntl.flock
        released: list[int] = []

        def flock(f: int, op: int) -> None:
            try:
                real(f, op)
            except BlockingIOError:
                # the host's first try found the guest holding the page: the guest lets go now. A timer (0.1 s against the
                # host's 0.25 s LOCK_WAIT_S) lost that race on a busy runner; the host's next try comes after this whatever
                # the load, and a try is made before the deadline is looked at, so the lock is always taken.
                if not released:
                    released.append(1)
                    real(fd, fcntl.LOCK_UN)
                raise

        self.dev.serve()
        with mock.patch.object(fcntl, "flock", flock):
            r = D.fresh_frame(self.fr, timeout=ANSWER_WAIT_S)
        self.assertTrue(released, "the guest's lock was never met")
        self.assertTrue(r["served"], r)

    def test_no_blocking_flock_is_left(self) -> None:
        text = (TOOLS / "frostline_demand.py").read_text()
        self.assertEqual(
            len(re.findall(r"fcntl\.flock\(fd, fcntl\.LOCK_EX\)", text)), 0
        )

    def frames_session(self) -> dict[str, str]:
        return {"id": "g", "state": "ready", "frames": str(self.fr)}

    def pending(self) -> bool:
        with mock.patch.object(F, "frames", lambda s: self.fr):
            return F.animation_pending(self.frames_session())

    def test_animation_pending_is_read_as_before_when_it_is_a_regular_file(
        self,
    ) -> None:
        self.assertFalse(self.pending())  # none
        (self.fr / "animation-pending").write_bytes(b"1\n")
        self.assertTrue(self.pending())
        (self.fr / "animation-pending").write_bytes(b"0\n")
        self.assertFalse(self.pending())

    def test_a_fifo_in_its_place_does_not_hang_and_is_pending_unknown(self) -> None:
        os.mkfifo(self.fr / "animation-pending")
        self.assertTrue(self.finishes(self.pending))

    def test_a_link_a_directory_or_a_huge_file_are_bounded(self) -> None:
        link = self.fr / "animation-pending"
        link.symlink_to("/dev/zero")  # an endless read, if followed
        self.assertTrue(self.finishes(self.pending))
        link.unlink()
        link.mkdir()
        self.assertTrue(self.finishes(self.pending))
        link.rmdir()
        link.write_bytes(b"0\n" + b"x" * (8 << 20))
        self.assertFalse(self.finishes(self.pending))  # only the first bytes are read

    def finishes(self, fn: Callable[[], bool]) -> bool:
        box: list[bool] = []
        t = threading.Thread(target=lambda: box.append(fn()), daemon=True)
        t.start()
        t.join(3.0)
        self.assertFalse(t.is_alive(), "blocked on a guest-controlled file")
        return box[0]

    def test_pending_unknown_never_lets_a_settle_end_early(self) -> None:
        os.mkfifo(self.fr / "animation-pending")
        with (
            mock.patch.object(F, "frames", lambda s: self.fr),
            mock.patch.object(F, "screen_size", lambda s=None, raw=None: (402, 874)),
            mock.patch.object(F, "session_time_scale", lambda s: 1),
        ):
            box: list[dict[str, Any]] = []
            t = threading.Thread(
                target=lambda: box.append(
                    F._watch_screen_activity(
                        self.frames_session(), 0.1, 0.6, no_change_s=0.2
                    )
                ),
                daemon=True,
            )
            t.start()
            t.join(5.0)
        self.assertFalse(t.is_alive())
        self.assertFalse(box[0]["settled"], box[0])  # held to its limit: not "still"


class RejudgeWithoutPixels(unittest.TestCase):
    """finding 5: Settle.finish -> rejudge_after_animation zipped an activity count"""

    def fin(
        self, base: list[int] | int | None, after: list[int] | int | None
    ) -> TJ.Settling:
        return cast(
            TJ.Settling,
            SimpleNamespace(
                base=base, sig=None, tiles=lambda: after, tree=lambda: (1, [])
            ),
        )

    def test_activity_counts_are_judged_by_the_watch_not_zipped(self) -> None:
        effect: dict[str, Any] = {}
        watch = lambda limit: {"settled": True, "changed": True}  # noqa: E731
        self.assertFalse(
            TJ.rejudge_after_animation(self.fin(10, 12), effect, watch, lambda x: x)
        )
        self.assertTrue(effect["screen_changed"])
        effect = {}
        watch = lambda limit: {"settled": True, "changed": False}  # noqa: E731
        self.assertTrue(
            TJ.rejudge_after_animation(self.fin(10, 10), effect, watch, lambda x: x)
        )
        self.assertFalse(effect["screen_changed"])

    def test_a_base_that_is_pixels_and_an_after_that_is_not_does_not_raise(
        self,
    ) -> None:
        effect: dict[str, Any] = {}
        watch = lambda limit: {"settled": True, "changed": False}  # noqa: E731
        TJ.rejudge_after_animation(self.fin([1, 2, 3], 5), effect, watch, lambda x: x)
        TJ.rejudge_after_animation(self.fin(None, [1]), effect, watch, lambda x: x)

    def test_a_pixel_base_still_compares_the_tiles(self) -> None:
        effect: dict[str, Any] = {}
        watch = lambda limit: {"settled": True, "changed": False}  # noqa: E731
        self.assertFalse(
            TJ.rejudge_after_animation(
                self.fin([1, 2, 3], [1, 9, 3]), effect, watch, lambda x: x
            )
        )
        self.assertTrue(effect["screen_changed"])

    NODES = [
        {
            "label": "Sell",
            "c": [60, 720],
            "f": [20, 700, 80, 40],
            "vis": True,
            "button": True,
        }
    ]

    def finish(
        self, env: dict[str, str], frame: bytes | None
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        calls: list[dict[str, Any]] = []

        def watch_screen(*args: object, **kwargs: object) -> dict[str, Any]:
            if "no_change_s" in kwargs:
                return {
                    "settled": True,
                    "changed": False,
                    "changes": 0,
                    "app_ms": 5,
                    "wall_ms": 5,
                    "animating": None,
                }
            calls.append(kwargs)
            return {
                "settled": True,
                "changed": True,
                "changes": 1,
                "app_ms": 5,
                "wall_ms": 5,
                "animating": None,
            }

        a = argparse.Namespace(cmd="tap-label", strict=False)
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(F, "frame_bytes", return_value=frame),
            mock.patch.object(F, "get_tree", return_value={"nodes": self.NODES}),
            mock.patch.object(F, "scene_orientation", return_value=1),
            mock.patch.object(F, "screen_size", return_value=(402, 874)),
            mock.patch.object(F, "session_time_scale", return_value=1),
            mock.patch.object(
                F,
                "screen_activity",
                return_value={"count": 3, "ns": 1, "box": (0, 300, 10, 10)},
            ),
            mock.patch.object(F, "watch_screen", side_effect=watch_screen),
        ):
            fin = F.Settle({}, a).arm()
            out = fin.finish({"ok": True, "tap": [60, 720], "target_animating": True})
        return out, calls

    def test_the_whole_finish_with_pixels_off_does_not_raise_and_rejudges_on_activity(
        self,
    ) -> None:
        out, calls = self.finish({"FROSTLINE_SETTLE_PIXELS": "0"}, bytes(F.FB_BYTES))
        self.assertTrue(calls, "the rejudge never ran")
        self.assertIs(
            calls[0]["pixels"], False
        )  # the base is a count: the signal watch
        self.assertTrue(out["effect"]["screen_changed"])

    def test_the_whole_finish_after_a_missed_frame_does_not_raise(self) -> None:
        out, calls = self.finish(
            {}, None
        )  # settle_frame found no frame: the base is a count
        self.assertTrue(calls)
        self.assertIs(calls[0]["pixels"], False)

    def test_the_rejudge_watches_pixels_when_the_base_is_pixels(self) -> None:
        out, calls = self.finish({}, bytes(F.FB_BYTES))
        self.assertTrue(calls)
        self.assertIs(calls[0]["pixels"], True)


if __name__ == "__main__":
    unittest.main()
