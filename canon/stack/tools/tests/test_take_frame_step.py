"""lab 3 v181 (Wave 2A): `frostline take OUT --frame-step HZ` against a stand-in runner (request file -> paused -> the steps write
their plans -> go file -> frames, log and reply), and the input verbs while a frame-step take holds the device clock (plan
only: no tree, no settle, no wait for the injector). Run: python3 -m unittest canon/stack/tools/tests/test_take_frame_step.py"""

import fcntl
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-take-fs-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_cliux as CU  # noqa: E402
import frostline_core as F  # noqa: E402
import frostline_frame as FRAME  # noqa: E402
import frostline_motion as MO  # noqa: E402

B0 = 1_000_000_000_000


RUN_NAME = "20261122T220000Z-f5e1"


def runner_lock(test: unittest.TestCase, root: Path) -> int:
    """review of #1284 (finding 2): the runner holds an exclusive lock on its device's time page for its life; clients take a
    free lock (or no page) as the runner gone"""
    page = root / "protected/time-pages" / (RUN_NAME + ".page")
    page.parent.mkdir(parents=True)
    page.write_bytes(b"\0" * 4096)
    fd = os.open(page, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    test.addCleanup(os.close, fd)
    return fd


class FakeRunner(threading.Thread):
    """run.py's side of a take: the request, warm-up, paused at pause_at until the go file, then every step's row and PNG, the reply"""

    def __init__(
        self,
        run: Path,
        frames: int = 6,
        change_from: int = 3,
        ok: bool = True,
        reply: bool = True,
        extra: dict[str, Any] | None = None,
        hang: bool = False,
    ) -> None:
        super().__init__(daemon=True)
        self.extra, self.hang = (
            extra or {},
            hang,
        )  # review of #1136: reply fields; hang = never pause, answer only a cancel
        self.ctl, self.n, self.change_from, self.ok, self.reply = (
            run,
            frames,
            change_from,
            ok,
            reply,
        )
        self.request: dict[str, Any] = {}
        self.go_seen, self.stop = None, False

    def run(self) -> None:
        while not self.stop:
            reqs = list(self.ctl.glob("frostline-time-scale-*.req"))
            if reqs:
                break
            time.sleep(0.005)
        else:
            return
        body = json.loads(reqs[0].read_text())
        reqs[0].unlink()
        self.request = body
        rid, fs = body["id"], body["frame_step"]
        status = self.ctl / (f"frostline-frame-step-{rid}.status")
        if self.hang:  # a take stuck before its pause: only the client's cancel file ends it, with the clocks given back
            cancel = self.ctl / (f"frostline-frame-step-{rid}.cancel")
            while not cancel.exists() and not self.stop:
                time.sleep(0.005)
            self.cancel_seen = cancel.exists()
            cancel.unlink(missing_ok=True)
            (self.ctl / (f"frostline-time-scale-{rid}.json")).write_text(
                json.dumps(
                    {
                        "ok": False,
                        "id": rid,
                        "cancelled": True,
                        "error": "cancelled: the client cancelled the take",
                        "released": 4,
                        "frame_exact": False,
                    }
                )
            )
            return
        if not self.ok:
            (self.ctl / (f"frostline-time-scale-{rid}.json")).write_text(
                json.dumps({"ok": False, "error": "refused: no display.step"})
            )
            return
        out = self.ctl / (f"frame-step-{rid}")
        out.mkdir()
        rows = []
        for k in range(fs["frames"]):
            shade = 40 if k < self.change_from else 40 + 30 * (k - self.change_from + 1)
            MO.png_write(
                out / (f"f{k:05d}.png"),
                8,
                16,
                bytes([shade % 256, 90, 40, 255]) * (8 * 16),
            )
            rows.append(
                {
                    "k": k,
                    "b_ns": B0 + round(k * 1e9 / fs["hz"]),
                    "same": 0 < k < self.change_from,
                    "sha": f"{shade:016x}",
                }
            )
            if fs.get("pause_at") == k:
                status.write_text(json.dumps({"state": "paused", "step": k, "id": rid}))
                go = self.ctl / (f"frostline-frame-step-{rid}.go")
                while not go.exists() and not self.stop:
                    time.sleep(0.005)
                self.go_seen = {
                    p.name
                    for p in self.ctl.parents[1].glob("frames/frostline-input-plan-*")
                }
        (self.ctl / (f"frostline-frame-step-{rid}.jsonl")).write_text(
            "".join(json.dumps(r) + "\n" for r in rows)
        )
        if not self.reply:  # v184: the take ended ok:false as the launch died, and nobody wrote the reply
            status.write_text(json.dumps({"state": "done", "ok": False, "id": rid}))
            return
        status.write_text(json.dumps({"state": "done", "ok": True, "id": rid}))
        (self.ctl / (f"frostline-time-scale-{rid}.json")).write_text(
            json.dumps(
                {
                    "ok": True,
                    "steps": fs["frames"],
                    "composed_steps": fs["frames"],
                    "unchanged_steps": 0,
                    "missed": 0,
                    "busy_steps": 0,
                    "d_steps": 1,
                    "unique_frames": fs["frames"] - self.change_from + 1,
                    "b0_ns": B0,
                    "sha_all": "feedfacecafebeef",
                    "frame_exact": True,
                    "released": 4,
                    **self.extra,
                }
            )
        )


class TakeFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(scratch_dir(self.addCleanup, prefix="fl-take-fs-run-"))
        # root ruling 2026-11-22: the runner reads requests and writes replies only in the host-owned control folder R/control/<run>/
        self.app_run, self.ctl, self.frames = (
            self.t / "demoapp-launch/r" / RUN_NAME,
            self.t / "control" / RUN_NAME,
            self.t / "frames",
        )
        self.app_run.mkdir(parents=True)
        self.ctl.mkdir(parents=True)
        self.ctl.chmod(0o700)
        self.frames.mkdir()
        (self.frames / "display.step").write_bytes(b"\0" * 4096)
        runner_lock(self, self.t)
        patch = mock.patch.object(F, "R", self.t)
        patch.start()
        self.addCleanup(patch.stop)
        self.session = {
            "state": "ready",
            "id": "fs1",
            "run": str(self.t / "cli"),
            "app_run": str(self.app_run),
            "frames": str(self.frames),
        }
        self.calls = []
        self.found = (0, {"ok": True, "matches": [{"i": 3, "c": [200.0, 320.0]}]})
        self.take_index = 0

    def child(
        self,
        args: list[str | Path | int | float],
        timeout: float,
        log: list[str],
        shown: list[str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        args = [str(x) for x in args]
        self.calls.append((args, os.environ.get(FRAME.FRAME_STEP_ENV)))
        # a removed verb answers the real CLI with `removed`: a take must never run one
        self.assertNotIn(args[0], CU.REPLACED)
        if args[0] == "find":
            return self.found
        if args[0] == "tap":
            n = len(list(self.frames.glob("frostline-input-plan-*"))) + 1
            (self.frames / (f"frostline-input-plan-{n}.bin")).write_bytes(b"plan")
            return 0, {"ok": True, "plan": n, "injector": "queued"}
        if args[0] == "motion" and args[1] == "stop":
            Path(str(args[2])).mkdir(parents=True, exist_ok=True)
        if args[0] == "type":
            return 0, {"ok": True}
        return 0, {"ok": True}

    def take(
        self, *argv: str, runner: FakeRunner | None = None
    ) -> tuple[dict[str, Any], FakeRunner]:
        runner = runner or FakeRunner(self.ctl)
        runner.start()
        self.addCleanup(setattr, runner, "stop", True)
        self.take_index += 1
        out = self.t / ("out" if self.take_index == 1 else f"out{self.take_index}")
        a = F.parser().parse_args(["take", str(out)] + list(argv))
        with (
            mock.patch.object(F, "read_session", return_value=self.session),
            mock.patch.object(F, "_capture_child", self.child),
            mock.patch.object(F, "session_time_scale", return_value=1),
        ):
            r = F.cmd_take(a)
        runner.join(10)
        return r, runner


class TakeFrameStep(TakeFixture):
    def test_a_done_take_without_a_reply_fails_fast_not_at_the_timeout(self) -> None:
        t0 = time.time()
        with mock.patch.object(FRAME, "TAKE_DONE_GRACE_S", 0.3):
            r, _ = self.take(
                "--frame-step",
                "60",
                "--frames",
                "6",
                runner=FakeRunner(self.ctl, reply=False),
            )
        self.assertLess(time.time() - t0, 8)
        self.assertFalse(r["ok"])
        self.assertIn("no reply", json.dumps(r))

    def test_steps_run_while_paused_then_go_and_the_frames_land_in_the_recorder_layout(
        self,
    ) -> None:
        r, runner = self.take(
            "--frame-step",
            "60",
            "--frames",
            "6",
            "--pause-at",
            "1",
            "--step",
            'tap-label "General"',
            "--step",
            "tap 10 20",
        )
        self.assertTrue(r["ok"], r)
        fs = runner.request["frame_step"]
        self.assertEqual(
            (fs["hz"], fs["frames"], fs["pause_at"], fs["resume"], fs["save"]),
            (60, 6, 1, "go", "all"),
        )
        # tap-label became a point with the live clock (no variable), the taps ran with the take's id set, both before go
        self.assertEqual(self.calls[0], (["find", "--unique", "General"], None))
        self.assertEqual(
            [c[0] for c in self.calls[1:]],
            [["tap", "200.0", "320.0"], ["tap", "10", "20"]],
        )
        self.assertTrue(all(env == runner.request["id"] for _, env in self.calls[1:]))
        self.assertEqual(
            runner.go_seen, {"frostline-input-plan-1.bin", "frostline-input-plan-2.bin"}
        )
        self.assertEqual(r["steps"][0]["from"], "tap-label General")
        self.assertNotIn(FRAME.FRAME_STEP_ENV, os.environ)
        rec = self.t / "out/take"
        doc = json.loads((rec / "frames.json").read_text())
        self.assertEqual(doc["origin_ns"], B0)
        self.assertEqual(
            [x["t_ms"] for x in doc["frames"]],
            [round(k * 1000 / 60, 3) for k in range(6)],
        )
        self.assertEqual(
            sorted(p.name for p in (rec / "frames").iterdir()),
            [f"{k:06d}.png" for k in range(6)],
        )
        self.assertEqual(len((rec / "steps.jsonl").read_text().splitlines()), 6)
        self.assertFalse(
            (self.ctl / ("frame-step-{}".format(runner.request["id"]))).exists()
        )  # no megabytes left in the run
        self.assertEqual(
            (r["mode"], r["sha_all"], r["frames"]["kept"], r["frames"]["kernel_waits"]),
            ("frame-step", "feedfacecafebeef", 6, 1),
        )
        self.assertEqual(r["changes"][0]["start_ms"], doc["frames"][3]["t_ms"])
        self.assertTrue(Path(r["strip"]["path"]).is_file())
        self.assertTrue((self.t / "out/take.json").is_file())
        self.assertFalse(
            (
                self.ctl / ("frostline-frame-step-{}.go".format(runner.request["id"]))
            ).exists()
        )

    def test_label_step_accepts_mcp_positional_separator(self) -> None:
        r, runner = self.take(
            "--frame-step",
            "60",
            "--frames",
            "6",
            "--step",
            'tap-label -- "Animate spring"',
        )
        self.assertTrue(r["ok"], r)
        self.assertEqual(
            self.calls[0], (["find", "--unique", "--", "Animate spring"], None)
        )
        self.assertEqual(runner.go_seen, {"frostline-input-plan-1.bin"})

    def test_label_step_command_parses_in_the_real_cli_and_reads_its_reply(
        self,
    ) -> None:
        # the fake above answers for the CLI: check the argv it was given against the real parser and the real find reply
        for words in (["General"], ["--", "--odd label"]):
            a = F.parser().parse_args(["find", "--unique", *words])
            self.assertEqual((a.unique, a.label), (True, words[-1]))
        node = {
            "i": 3,
            "label": "General",
            "c": [200.0, 320.0],
            "f": [0, 0, 400, 640],
            "cls": "UIButton",
        }
        with (
            mock.patch.object(F, "live_session", return_value=self.session),
            mock.patch.object(F, "find_nodes", return_value=([node], [node])),
            mock.patch.object(F, "hit_annotate"),
            mock.patch.object(F, "scene_orientation", return_value=1),
            mock.patch.object(F, "screen_size", return_value=(402, 874)),
            mock.patch.object(
                F, "nodes_to_interface", side_effect=lambda _o, hits, size: hits
            ),
        ):
            reply = F.cmd_find(F.parser().parse_args(["find", "--unique", "General"]))
        self.found = (0, reply)
        r, _ = self.take(
            "--frame-step", "60", "--frames", "6", "--step", 'tap-label "General"'
        )
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.calls[1][0], ["tap", "200.0", "320.0"])

    def test_label_step_refuses_zero_or_several_matches_before_the_take(self) -> None:
        two = [{"c": [1.0, 2.0]}, {"c": [3.0, 4.0]}]
        for found in (
            (
                1,
                {
                    "ok": False,
                    "error": "not-found",
                    "message": "no visible node labelled 'General'",
                },
            ),
            (
                1,
                {
                    "ok": False,
                    "error": "ambiguous",
                    "message": "expected one visible match",
                },
            ),
            (0, {"ok": True, "matches": []}),
            (0, {"ok": True, "matches": two}),
        ):
            with self.subTest(found=found):
                self.found, self.calls = found, []
                with self.assertRaises(F.Fail) as refused:
                    self.take(
                        "--frame-step",
                        "60",
                        "--frames",
                        "6",
                        "--step",
                        'tap-label "General"',
                    )
                self.assertEqual(refused.exception.kind, "not-found")
                self.assertEqual([c[0][0] for c in self.calls], ["find"])

    def test_motion_is_started_before_the_request_and_stopped_after_the_reply(
        self,
    ) -> None:
        r, runner = self.take(
            "--frame-step",
            "60",
            "--frames",
            "4",
            "--motion",
            "General",
            "--step",
            "tap 1 2",
        )
        self.assertTrue(r["ok"], r)
        order = [c[0][:2] for c in self.calls]
        self.assertEqual(order[0], ["motion", "start"])
        self.assertIn(["motion", "stop"], order)
        self.assertLess(order.index(["tap", "1"]), order.index(["motion", "stop"]))
        self.assertEqual(
            runner.request["frame_step"]["pause_at"], 2
        )  # the default pause with steps
        self.assertIn("motion", r["paths"])

    def test_refusals_before_anything_starts(self) -> None:
        (self.frames / "display.step").unlink()
        a = F.parser().parse_args(["take", str(self.t / "o1"), "--frame-step", "60"])
        with (
            mock.patch.object(F, "read_session", return_value=self.session),
            mock.patch.object(F, "_capture_child", self.child),
        ):
            with self.assertRaises(F.Fail) as e:
                F.cmd_take(a)
        self.assertEqual(e.exception.kind, "unsupported")
        self.assertEqual(e.exception.extra["next"], "frostline down; frostline up APP")
        self.assertIn("started without frame stepping", str(e.exception))
        (self.frames / "display.step").write_bytes(b"\0" * 4096)
        for argv, word in (
            (["--step", "type hello"], "type"),
            (["--frames", "0"], "--frames"),
            (["--frames", "5", "--pause-at", "5"], "--pause-at"),
        ):
            a = F.parser().parse_args(
                ["take", str(self.t / "o2"), "--frame-step", "60"] + argv
            )
            with (
                mock.patch.object(F, "read_session", return_value=self.session),
                mock.patch.object(F, "_capture_child", self.child),
            ):
                with self.assertRaises(F.Fail) as e:
                    F.cmd_take(a)
            self.assertIn(word, e.exception.message)
        self.assertEqual(self.calls, [])
        self.assertEqual(list(self.ctl.glob("*.req")), [])

    def test_a_refused_request_is_a_device_failure_and_the_go_file_is_gone(
        self,
    ) -> None:
        with self.assertRaises(F.Fail) as e:
            self.take(
                "--frame-step",
                "60",
                "--frames",
                "4",
                "--step",
                "tap 1 2",
                runner=FakeRunner(self.ctl, ok=False),
            )
        self.assertEqual(e.exception.kind, "device-failed")
        self.assertIn("no display.step", e.exception.message)
        self.assertEqual(
            [c[0][0] for c in self.calls], []
        )  # no step ran without a pause
        self.assertEqual(list(self.ctl.glob("*.go")), [])


class TakeCancelAndExactness(TakeFixture):
    """review of #1136: a client that stops waiting cancels the runner's take (P1 3); frame_exact only as the runner claims it (P2 4)"""

    def test_a_take_that_never_pauses_is_cancelled_not_left_running(self) -> None:
        runner = FakeRunner(self.ctl, hang=True)
        with (
            mock.patch.object(FRAME, "TAKE_PAUSE_WAIT_S", 0.5),
            self.assertRaises(F.Fail) as e,
        ):
            self.take(
                "--frame-step",
                "60",
                "--frames",
                "4",
                "--step",
                "tap 1 2",
                runner=runner,
            )
        self.assertTrue(
            runner.cancel_seen, "the CLI gave up without telling the runner"
        )
        self.assertTrue(e.exception.extra["take"]["cancelled"])
        self.assertEqual(e.exception.extra["take"]["released"], 4)

    def test_a_request_nobody_took_is_withdrawn(self) -> None:
        class Absent(FakeRunner):
            def run(self) -> None:
                pass

        with (
            mock.patch.object(FRAME, "TAKE_PAUSE_WAIT_S", 0.3),
            self.assertRaises(F.Fail) as e,
        ):
            self.take("--frame-step", "60", "--frames", "2", runner=Absent(self.ctl))
        self.assertEqual(e.exception.kind, "timeout")
        self.assertIn("withdrawn", e.exception.extra["take"]["error"])
        self.assertEqual(
            list(self.ctl.glob("*.req")),
            [],
            "the request stays for a runner to start later",
        )

    def test_frame_exact_only_when_the_runner_claims_it(self) -> None:
        r, _ = self.take("--frame-step", "60", "--frames", "4")
        self.assertIs(r["frame_exact"], True)
        self.assertFalse(any("NOT frame-exact" in f for f in r["flags"]))
        r, _ = self.take(
            "--frame-step",
            "60",
            "--frames",
            "4",
            runner=FakeRunner(self.ctl, extra={"frame_exact": None}),
        )
        self.assertIs(
            r["frame_exact"], False, "a reply without the claim is not frame-exact"
        )

    def test_release_errors_and_an_unbounded_synchronize_are_flagged(self) -> None:
        extra = {
            "ok": False,
            "frame_exact": False,
            "release_error": "no release ack from DisplayHost within 5 s",
            "sync_bound_unavailable": True,
            "inexact": ["release_error: no release ack from DisplayHost within 5 s"],
            "error": "the take ran, but the device was not given back cleanly",
        }
        r, _ = self.take(
            "--frame-step",
            "60",
            "--frames",
            "4",
            runner=FakeRunner(self.ctl, extra=extra),
        )
        self.assertFalse(r["ok"])
        self.assertFalse(r["frame_exact"])
        flags = " | ".join(r["flags"])
        self.assertIn("release error: no release ack", flags)
        self.assertIn("synchronize bound was unavailable", flags)
        self.assertIn("NOT frame-exact: release_error", flags)


class HeldClockInput(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(scratch_dir(self.addCleanup, prefix="fl-take-fs-in-"))
        self.app_run, self.ctl = (
            self.t / "demoapp-launch/r" / RUN_NAME,
            self.t / "control" / RUN_NAME,
        )
        self.app_run.mkdir(parents=True)
        self.ctl.mkdir(parents=True)
        self.ctl.chmod(0o700)
        (self.t / "frames").mkdir()
        runner_lock(self, self.t)
        patch = mock.patch.object(F, "R", self.t)
        patch.start()
        self.addCleanup(patch.stop)
        self.s = {
            "state": "ready",
            "id": f"fsin{int(time.time() * 1e6)}",
            "run": str(self.t / "cli"),
            "app_run": str(self.app_run),
            "frames": str(self.t / "frames"),
            "context": 77,
        }

    def status(
        self,
        state: str,
        rid: str = "t1",
        reply: bool = False,
        where: Path | None = None,
    ) -> None:
        where = where or self.ctl
        (where / (f"frostline-frame-step-{rid}.status")).write_text(
            json.dumps({"state": state, "step": 4, "id": rid})
        )
        if reply:
            (where / (f"frostline-time-scale-{rid}.json")).write_text('{"ok": true}')

    def test_a_status_the_device_writes_in_the_run_folder_holds_nothing(self) -> None:
        """root ruling 2026-11-22: the run folder is the device's to write; a status planted there (the old place) is not a freeze,
        so input is never queued behind a hold the runner did not make"""
        self.status("frozen", rid="frz1", where=self.app_run)
        self.status("paused", rid="take1", where=self.app_run)
        self.assertIsNone(FRAME.frame_step_hold(F, self.s))
        self.assertIsNone(FRAME.frame_frozen(F, self.s))
        self.status("paused", rid="take2")
        self.assertEqual((FRAME.frame_step_hold(F, self.s) or {})["id"], "take2")

    def test_no_control_folder_means_no_hold_and_no_frame_step(self) -> None:
        self.ctl.rmdir()
        self.status("paused", rid="take1", where=self.app_run)
        self.assertIsNone(FRAME.frame_step_hold(F, self.s))
        (self.t / "frames" / "display.step").write_bytes(b"\0" * 72)
        ok, why = FRAME.frame_step_available(F, self.s)
        self.assertFalse(ok)
        self.assertIn("control folder", why or "")

    def test_a_paused_or_stepping_take_holds_and_a_finished_one_does_not(self) -> None:
        self.assertIsNone(FRAME.frame_step_hold(F, self.s))
        self.status("paused")
        self.assertEqual((FRAME.frame_step_hold(F, self.s) or {})["step"], 4)
        self.status(
            "stepping", rid="t1", reply=True
        )  # the runner replied: over, whatever the status says
        self.assertIsNone(FRAME.frame_step_hold(F, self.s))
        self.status("done", rid="t2")
        self.assertIsNone(FRAME.frame_step_hold(F, self.s))
        with mock.patch.dict(os.environ, {FRAME.FRAME_STEP_ENV: "take9"}):
            self.assertEqual((FRAME.frame_step_hold(F, self.s) or {})["id"], "take9")

    def test_a_plan_under_a_held_clock_is_written_and_not_waited_for(self) -> None:
        self.status("paused")
        F.counter_path(self.s, "context").parent.mkdir(parents=True, exist_ok=True)
        F.counter_path(self.s, "context").write_text("77")
        t0 = time.time()
        with (
            mock.patch.object(F, "_raise_if_app_exited", lambda s: None),
            mock.patch.object(F, "expire_rows", lambda s: None),
        ):
            n, r = F.send_plan(
                self.s, [F.step(F.STEP_DOWN, 1, 2, 0), F.step(F.STEP_UP, 1, 2, 0)]
            )
        self.assertLess(time.time() - t0, 2.0)
        self.assertEqual((r["status"], r["frame_step"]["id"]), ("queued", "t1"))
        self.assertTrue(
            (self.t / "frames" / (f"frostline-input-plan-{n}.bin")).is_file()
        )
        self.assertTrue(FRAME.plan_done(r))

    def test_concurrent_senders_are_serialised_by_the_native_input_lock(self) -> None:
        """the live viewer's control lock is gone: STATE/input.lock (the native input lock) alone orders the plans that
        several CLI processes write into one device, so each gets its own number and none is written while another is"""
        import threading

        self.status("paused")
        F.counter_path(self.s, "context").parent.mkdir(parents=True, exist_ok=True)
        F.counter_path(self.s, "context").write_text("77")
        inside, worst, errors, numbers = [0], [0], [], []
        guard = threading.Lock()
        real = F.Flock

        class Watched(real):
            def __enter__(self_) -> object:
                out = real.__enter__(self_)
                with guard:
                    inside[0] += 1
                    worst[0] = max(worst[0], inside[0])
                time.sleep(0.01)
                return out

            def __exit__(self_, *exc: object) -> None:
                with guard:
                    inside[0] -= 1
                real.__exit__(self_, *exc)

        def send() -> None:
            try:
                n, _ = F.send_plan(
                    self.s, [F.step(F.STEP_DOWN, 1, 2, 0), F.step(F.STEP_UP, 1, 2, 0)]
                )
                with guard:
                    numbers.append(n)
            except BaseException as e:  # noqa: BLE001
                errors.append(e)

        with (
            mock.patch.object(F, "_raise_if_app_exited", lambda s: None),
            mock.patch.object(F, "expire_rows", lambda s: None),
            mock.patch.object(F, "Flock", Watched),
        ):
            threads = [threading.Thread(target=send) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
        self.assertEqual(errors, [])
        self.assertEqual(worst[0], 1)
        self.assertEqual(sorted(numbers), list(range(min(numbers), min(numbers) + 8)))
        for n in numbers:
            self.assertEqual(
                (self.t / "frames" / f"frostline-input-plan-{n}.bin").stat().st_size,
                16 + 2 * len(F.step(F.STEP_UP, 1, 2, 0)),
            )

    def test_tap_label_refuses_at_once_under_a_held_clock(self) -> None:
        self.status("paused")
        a = F.parser().parse_args(["tap-label", "General"])
        with (
            mock.patch.object(F, "read_session", return_value=self.s),
            mock.patch.object(F, "get_tree", side_effect=AssertionError("tree read")),
        ):
            with self.assertRaises(F.Fail) as e:
                F.cmd_tap_label(a)
        self.assertIn("tap X Y", e.exception.message)


if __name__ == "__main__":
    unittest.main()
