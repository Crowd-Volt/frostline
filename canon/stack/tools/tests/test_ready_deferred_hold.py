"""Readiness for an app whose observer timed out waiting for deferred content."""

import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-ready-hold-"))
import frostline_core as core  # noqa: E402
import frostline_markers as markers  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402
from frostline_commands import lifecycle, up_effects  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


class DeferredReady(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = root / "extensions" / "fixture"
        folder.mkdir(parents=True)
        (folder / "markers.json").write_text(
            json.dumps(
                {
                    "deferred_content": [
                        {
                            "classes": ["FixtureRoot"],
                            "content": "WidgetMountedNotification",
                            "ready_hold": {"milestone": "widget-mounted"},
                        }
                    ]
                }
            )
        )
        self.loaded = markers.load(root)
        self.now = 100.0
        self.frame = b"initial frame"
        self.log = root / "stderr.log"
        self.log.write_bytes(b"")
        self.enterContext(mock.patch.object(core.MK, "load", return_value=self.loaded))
        self.enterContext(
            mock.patch.object(core.time, "time", side_effect=lambda: self.now)
        )
        self.enterContext(
            mock.patch.object(
                core, "frame_bytes", side_effect=lambda _, **kwargs: self.frame
            )
        )
        self.enterContext(
            mock.patch.object(core, "content_sha", side_effect=lambda raw, **_: raw)
        )
        self.enterContext(mock.patch.object(core, "context_id", return_value=None))
        self.watch = core.ReadyWatch({"frames": str(root)}, grace=1)
        self.watch.path = self.log
        self.watch.first_ui = self.now

    def poll(self, now: float, lines: str = "") -> None:
        self.now = now
        with self.log.open("a") as log:
            log.write(lines)
        self.watch.poll()

    def timeout_marker(self, cls: str = "FixtureRoot") -> None:
        self.poll(
            102,
            f"frostline-milestone name=deferred-content {cls} mono_us=1\n"
            "frostline-milestone name=ui-ready root=Fixture content=timeout mono_us=2\n",
        )

    def test_waits_for_the_extension_milestone(self) -> None:
        self.timeout_marker()
        for now in (103, 104, 105, 106):
            self.poll(now)
            self.assertIsNone(self.watch.ready())
        self.poll(107, "frostline-milestone name=widget-mounted mono_us=3\n")
        self.assertEqual(self.watch.ready(), 107)
        self.assertIn("deferred content appeared", self.watch.reason or "")
        assert self.watch.hold_config is not None
        self.assertEqual(self.watch.hold_config["cap_s"], 30)

    def test_waits_for_a_changed_screen_to_stay_still_two_seconds(self) -> None:
        self.timeout_marker()
        self.frame = b"new content"
        self.poll(104)
        self.poll(105.75)
        self.assertIsNone(self.watch.ready())
        self.poll(106)
        self.assertEqual(self.watch.ready(), 106)
        self.assertIn("stayed still for 2 s", self.watch.reason or "")

    def test_the_hold_caps_out_on_the_same_screen(self) -> None:
        self.timeout_marker()
        self.poll(131.75)
        self.assertIsNone(self.watch.ready())
        self.poll(132)
        self.assertEqual(self.watch.ready(), 132)
        self.assertIn("within 30 s", self.watch.reason or "")

    def test_supervisor_polls_after_a_late_wakeup_at_the_hold_cap(self) -> None:
        self.timeout_marker()
        self.poll(131.99)
        proc = mock.Mock()
        proc.poll.return_value = None

        def oversleep(interval: float) -> None:
            self.now += interval + 0.5

        with mock.patch.object(core.time, "sleep", side_effect=oversleep):
            core._wait_app_ready(self.watch, proc, self.log.with_name("stop"), 120)
        self.assertEqual(self.watch.by, "ui-ready")
        self.assertIn("within 30 s", self.watch.reason or "")

    def test_an_app_that_shows_a_screen_of_its_own_is_ready_at_once(self) -> None:
        self.poll(
            102,
            "frostline-milestone name=deferred-content FixtureRoot mono_us=1\n"
            "frostline-milestone name=ui-ready root=Fixture content=own-screen mono_us=2\n",
        )
        self.assertEqual(self.watch.ready(), 102)
        self.assertEqual(self.watch.by, "ui-ready")
        self.assertIsNone(self.watch.hold_detail)

    def test_no_hold_applies_without_a_matching_extension_marker(self) -> None:
        self.timeout_marker(cls="OtherRoot")
        self.assertEqual(self.watch.ready(), 102)

    def test_extension_can_select_a_hold_up_to_120_seconds(self) -> None:
        group = self.loaded["deferred_content"][0]
        hold = dict(group["ready_hold"], quiet_s=4, cap_s=120)
        group["ready_hold"] = hold
        self.timeout_marker()
        self.assertEqual(self.watch.hold_deadline(), 222)
        self.assertEqual(self.watch.hold_config, hold)
        with self.assertRaises(ValueError):
            markers._valid(
                {
                    "deferred_content": [
                        dict(group, ready_hold=dict(hold, cap_s=121)),
                    ]
                }
            )


class PresentedDeferredContent(unittest.TestCase):
    width, height = 20, core.STATUS_ROWS + 40
    mount = "frostline-milestone name=content-did-appear Root mono_us=2\n"
    candidate = (
        "frostline-milestone name=ui-ready root=Root content=content mono_us=3\n"
    )

    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = root / "stderr.log"
        self.log.write_text("")
        self.now = 100.0
        self.splash = self.frame((42, 44, 46, 255))
        self.skeleton = self.frame((60, 61, 62, 255))
        self.home = self.frame((104, 105, 106, 255))
        self.current = self.splash
        self.nodes = None
        self.enterContext(
            mock.patch.object(core.time, "time", side_effect=lambda: self.now)
        )
        self.enterContext(
            mock.patch.object(core, "context_id", return_value="new-scene")
        )
        self.enterContext(
            mock.patch.object(
                core, "screen_size", return_value=(self.width, self.height)
            )
        )
        self.enterContext(
            mock.patch.object(
                core, "frame_bytes", side_effect=lambda *a, **k: self.current
            )
        )
        self.enterContext(
            mock.patch.object(
                core,
                "text_cmd",
                side_effect=lambda *a, **k: (
                    {"status": "ok", "nodes": self.nodes}
                    if self.nodes is not None
                    else {"status": "unavailable"}
                ),
            )
        )
        self.watch = core.ReadyWatch(
            {
                "frames": str(root),
                "run": str(root),
                "app": {"embedded_js_bundle": True},
            },
            grace=2.0,
        )
        self.watch.path = self.log
        self.baseline = root / "run" / "first-presented.rgba"
        self.baseline.parent.mkdir()
        self.baseline.write_bytes(self.splash)

    def frame(self, pixel: tuple[int, int, int, int]) -> bytes:
        status = bytes((0, 0, 0, 255)) * (self.width * core.STATUS_ROWS)
        body = bytes(pixel) * (self.width * 40 - 1) + bytes((17, 18, 19, 255))
        return status + body

    def poll(self, now: float, frame: bytes | None, events: str = "") -> None:
        self.now, self.current = now, frame
        with self.log.open("a") as log:
            log.write(events)
        self.watch.poll()

    def test_deferred_marker_waits_past_splash_and_an_unstable_transition(self) -> None:
        self.poll(100.0, self.splash)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        self.assertIsNone(self.watch.ready())
        spinner = self.splash[:-4] + bytes((11, 12, 13, 255))
        self.poll(101.5, spinner)
        self.poll(102.0, spinner)
        self.assertIsNone(self.watch.ready())
        self.poll(102.25, self.skeleton)
        self.poll(102.50, self.home)
        self.poll(102.75, self.home)
        self.poll(103.0, self.home)
        self.assertIsNone(self.watch.ready())
        with mock.patch.object(
            core, "frame_bytes", side_effect=[self.home, self.splash]
        ) as read_frame:
            self.poll(103.25, self.home)
        read_frame.assert_called_once()
        self.assertEqual(self.watch.ready(), 103.25)
        self.assertEqual(self.watch.by, "ui-ready")
        self.assertEqual(self.watch.frame_wait, "served")
        self.assertEqual(self.watch.ready_wait_ms, 2250)
        self.assertIsNone(self.watch.reason)

    def display_says(self, changed_at: float) -> None:
        """the display's own record: nothing has changed on the screen since CHANGED_AT"""
        self.enterContext(
            mock.patch.object(
                core, "_last_present_age", side_effect=lambda _: self.now - changed_at
            )
        )

    def test_a_screen_that_stood_before_the_marker_is_not_waited_for_again(
        self,
    ) -> None:
        self.poll(100.0, self.splash)
        self.display_says(101.3)
        self.poll(101.4, self.home, self.mount)
        self.poll(101.5, self.home, self.candidate)
        self.assertEqual(self.watch.interval(), 0)  # the first look is now
        now = 101.5
        while self.watch.ready() is None and now < 103:
            now += self.watch.interval() + 0.001
            self.poll(now, self.home)
        # 0.75 s after the last change, not after the first look, and not a look later
        self.assertGreaterEqual(now, 102.05)
        self.assertLess(now, 102.06)

    def test_the_wait_counts_from_the_display_s_last_change(self) -> None:
        self.poll(100.0, self.splash)
        self.display_says(101.9)
        self.poll(102.0, self.home, self.mount + self.candidate)
        self.poll(102.6, self.home)
        self.assertIsNone(self.watch.ready())
        self.poll(102.66, self.home)
        self.assertEqual(self.watch.ready(), 102.66)

    def test_a_screen_that_does_not_change_is_drawn_once(self) -> None:
        self.display_says(99.0)
        with mock.patch.object(core, "frame_bytes", return_value=self.splash) as drawn:
            for now in (100.0, 100.3, 100.6, 100.9):
                self.poll(now, self.splash, self.mount if now == 100.0 else "")
        drawn.assert_called_once()

    def test_missing_present_restarts_the_stability_window(self) -> None:
        self.poll(100.0, self.splash)
        self.poll(101.0, self.home, self.mount + self.candidate)
        self.poll(101.25, None)
        self.poll(101.50, self.home)
        self.assertIsNone(self.watch.ready())
        self.poll(102.0, self.home)
        self.assertIsNone(self.watch.ready())
        self.poll(102.25, self.home)
        self.assertEqual(self.watch.ready(), 102.25)

    def test_late_attach_cannot_confirm_its_first_sample(self) -> None:
        self.poll(100.0, self.splash, self.mount + self.candidate)
        self.assertIsNone(self.watch.ready())
        with mock.patch.object(
            core, "frame_bytes", return_value=self.splash
        ) as read_frame:
            self.poll(100.1, self.splash)
        read_frame.assert_not_called()
        self.poll(100.5, self.splash)
        self.assertIsNone(self.watch.ready())
        self.poll(100.75, self.splash)
        self.assertIsNone(self.watch.ready())
        self.poll(103, self.splash)
        self.assertEqual(self.watch.ready(), 103)
        self.assertEqual(self.watch.reason, "static")

    def test_late_attach_reads_the_original_presentation(self) -> None:
        self.poll(100, self.home, self.mount + self.candidate)
        self.poll(100.75, self.home)
        self.assertEqual(self.watch.ready(), 100.75)
        self.assertIsNone(self.watch.reason)

    def test_late_attach_after_relaunch_does_not_read_the_previous_app_frame(
        self,
    ) -> None:
        self.watch.s["relaunches"] = [{"generation": 2}]
        self.poll(100, self.home, self.mount + self.candidate)
        self.poll(100.75, self.home)
        self.assertIsNone(self.watch.ready())
        self.poll(103, self.home)
        self.assertEqual(self.watch.reason, "no-baseline")

    def test_a_relaunch_that_saw_its_launch_confirms_past_its_own_first_frame(
        self,
    ) -> None:
        # density-5 R2.3: a relaunch has no launch record; every React Native relaunch waited out the 3 s deadline (no-baseline)
        self.watch.s["relaunches"] = [{"generation": 2}]
        self.poll(
            100.0, None
        )  # nothing presented yet: the watch is there before the launch draws
        self.poll(100.25, self.splash)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        self.poll(101.25, self.home)
        self.poll(101.5, self.home)
        self.poll(101.75, self.home)
        self.assertIsNone(self.watch.ready())
        self.poll(102.0, self.home)
        self.assertEqual(self.watch.ready(), 102.0)
        self.assertEqual(self.watch.ready_wait_ms, 1000)
        self.assertIsNone(self.watch.reason)

    def test_a_relaunch_that_saw_its_launch_still_waits_on_its_launch_frame(
        self,
    ) -> None:
        self.watch.s["relaunches"] = [{"generation": 2}]
        self.poll(
            100.0, self.frame((0, 0, 0, 255))[:-4] + bytes((0, 0, 0, 255))
        )  # a blank frame
        self.poll(100.25, self.splash)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        self.poll(101.75, self.splash)
        self.poll(102.5, self.splash)
        self.assertIsNone(self.watch.ready())
        self.poll(104.0, self.splash)
        self.assertEqual(self.watch.ready(), 104.0)
        self.assertEqual(self.watch.reason, "static")

    def test_relaunch_first_content_after_the_candidate_is_no_baseline(
        self,
    ) -> None:
        # REV-2517: content that first appears after ui-ready is not a launch frame, so it must not become the baseline
        self.watch.s["relaunches"] = [{"generation": 2}]
        self.poll(100.0, None)
        self.poll(100.25, None, self.mount + self.candidate)
        self.poll(100.5, self.splash)
        self.poll(100.75, self.home)
        for t in (101.0, 101.25, 101.5, 101.75):
            self.poll(t, self.home)
        self.assertIsNone(self.watch.ready())
        self.poll(103.5, self.home)
        self.assertEqual(self.watch.reason, "no-baseline")

    def test_missing_baseline_uses_label_change_and_reports_it(self) -> None:
        self.baseline.unlink()
        self.nodes = []
        self.poll(100, self.splash)
        self.nodes = [{"label": "My events", "c": [7, 130], "vis": True}]
        self.poll(101, self.splash, self.mount + self.candidate)
        self.poll(101.75, self.splash)
        self.assertEqual(self.watch.ready(), 101.75)
        self.assertEqual(self.watch.reason, "no-baseline")

    def test_mount_does_not_lose_the_first_frame_or_its_labels(self) -> None:
        self.poll(100.0, self.splash)
        self.poll(101.0, self.home)  # the frame arrives before the mount log
        self.poll(102.0, self.home, self.mount + self.candidate)
        self.poll(102.75, self.home)
        self.assertEqual(self.watch.ready(), 102.75)
        self.assertIsNone(self.watch.reason)

    def test_poll_samples_the_frame_before_consuming_the_marker(self) -> None:
        self.poll(100, self.splash)

        def present(*_args: object, **_kwargs: object) -> bytes:
            self.log.write_text(self.mount + self.candidate)
            return self.home

        with mock.patch.object(core, "frame_bytes", side_effect=present):
            self.poll(101, self.home)
        self.poll(101.75, self.home)
        self.assertEqual(self.watch.ready(), 101.75)

    def test_labelled_quiet_home_can_confirm_with_under_one_percent_pixel_change(
        self,
    ) -> None:
        self.nodes = []
        self.poll(100.0, self.splash)
        quiet_home = self.splash[:-4] + bytes((1, 2, 3, 255))
        self.poll(101.0, quiet_home, self.mount + self.candidate)
        self.nodes = [{"label": "My events", "c": [7, 130], "vis": True}]
        self.poll(101.25, quiet_home)
        self.poll(102.0, quiet_home)
        self.assertEqual(self.watch.ready(), 102.0)
        self.assertIsNone(self.watch.reason)

    def test_a_fade_already_present_when_the_marker_arrives_is_not_confirmation(
        self,
    ) -> None:
        self.nodes = []
        self.poll(100.0, self.splash)
        self.poll(100.25, self.skeleton)
        self.poll(100.5, self.home)
        self.poll(101.0, self.home, self.mount + self.candidate)
        self.poll(101.75, self.home)
        self.assertIsNone(self.watch.ready())

    def test_a_fade_after_the_marker_keeps_the_same_labelled_screen(self) -> None:
        self.nodes = [{"label": "Welcome", "c": [8, 120], "vis": True}]
        self.poll(100.0, self.splash)
        self.poll(100.25, self.skeleton)
        self.poll(101.0, self.home, self.mount + self.candidate)
        self.poll(101.75, self.home)
        self.assertIsNone(self.watch.ready())

    def test_changed_pixels_can_confirm_with_the_same_labels(self) -> None:
        self.nodes = [{"label": "Title", "c": [8, 120], "vis": True}]
        self.poll(100, self.splash)
        start = self.width * core.STATUS_ROWS * 4
        end = start + self.width * 10 * 4
        canvas = self.splash[:start] + self.home[start:end] + self.splash[end:]
        self.poll(101, canvas, self.mount + self.candidate)
        self.poll(101.75, canvas)
        self.assertEqual(self.watch.ready(), 101.75)
        self.assertIsNone(self.watch.reason)

    def test_returning_to_the_launch_frame_is_not_confirmation(self) -> None:
        self.poll(100.0, self.splash)
        self.poll(100.5, self.skeleton)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        self.poll(101.75, self.splash)
        self.assertIsNone(self.watch.ready())

    def test_status_bar_labels_and_pixels_do_not_confirm_a_screen(self) -> None:
        self.poll(100.0, self.splash)
        changed_status = bytes((4, 5, 6, 255)) * (self.width * core.STATUS_ROWS)
        changed_status += self.splash[len(changed_status) :]
        self.nodes = [
            {"label": "New clock", "c": [8, 15], "vis": True},
            {"label": "Off-screen item", "c": [-8, 123], "vis": True},
            {"label": "Hidden item", "c": [8, 123], "vis": False},
        ]
        self.poll(101.0, changed_status, self.mount + self.candidate)
        self.poll(101.75, changed_status)
        self.assertIsNone(self.watch.ready())

    def test_animation_returns_ready_with_a_reason_at_the_cap(self) -> None:
        self.poll(100.0, self.splash)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        for index in range(1, 12):
            self.poll(101 + index / 4, self.home if index % 2 else self.skeleton)
            self.assertIsNone(self.watch.ready())
        self.poll(104, self.home)
        self.assertEqual(self.watch.ready(), 104)
        self.assertEqual(self.watch.ready_wait_ms, 3000)
        self.assertEqual(self.watch.reason, "still-changing")
        result, updates, stopped = self.supervise()
        self.assertEqual(result, 0)
        self.assertFalse(stopped)
        self.assertEqual(updates[-1]["boot"]["ready_reason"], "still-changing")

    def test_stability_window_uses_app_time(self) -> None:
        self.watch.app_clock_scale = 2
        self.poll(100, self.splash)
        self.poll(101, self.home, self.mount + self.candidate)
        self.poll(101.75, self.home)
        self.assertIsNone(self.watch.ready())
        self.poll(102.5, self.home)
        self.assertEqual(self.watch.ready(), 102.5)
        self.assertEqual(self.watch.ready_wait_ms, 750)

    def test_a_missing_present_does_not_extend_the_wait(self) -> None:
        self.poll(100.0, None, self.mount + self.candidate)
        with (
            mock.patch.object(core, "frame_bytes") as read,
            mock.patch.object(core, "context_id") as context,
        ):
            self.poll(103.0, None)
        read.assert_not_called()
        context.assert_not_called()
        self.assertEqual(self.watch.ready(), 103)
        self.assertEqual(self.watch.ready_wait_ms, 3000)
        self.assertEqual(self.watch.reason, "no-baseline")

    def test_a_bad_launch_tree_keeps_pixel_confirmation_available(self) -> None:
        with mock.patch.object(
            core, "text_cmd", return_value={"status": "ok", "nodes": [None]}
        ) as read:
            self.poll(100, self.splash)
            self.poll(100.25, self.splash)
            self.poll(101, self.home, self.mount + self.candidate)
            self.poll(101.75, self.home)
        read.assert_called_once()
        self.assertEqual(self.watch.ready(), 101.75)
        self.assertIsNone(self.watch.reason)

    def test_frame_requests_cannot_extend_the_candidate_deadline(self) -> None:
        self.nodes = []
        self.poll(100, self.splash)
        self.poll(101, self.splash, self.mount + self.candidate)
        with (
            mock.patch.object(core, "frame_bytes", return_value=self.splash) as read,
            mock.patch.object(
                core, "text_cmd", return_value={"status": "ok", "nodes": []}
            ) as tree,
        ):
            self.poll(103.9375, self.splash)
        read.assert_called_once_with(self.watch.s, timeout=0.0625)
        self.assertEqual(tree.call_args.kwargs["timeout"], 0.0625)
        self.assertEqual(tree.call_args.args[1:], ("tree", "noax"))
        self.assertEqual(self.watch.interval(), 0.0625)

    def test_no_ax_probe_starts_if_the_frame_read_used_the_remaining_budget(
        self,
    ) -> None:
        self.nodes = []
        self.poll(100, self.splash)
        self.poll(101, self.splash, self.mount + self.candidate)

        def last_frame(_session: dict, *, timeout: float) -> bytes:
            self.assertEqual(timeout, 0.0625)
            self.now = 104
            return self.splash

        with (
            mock.patch.object(core, "frame_bytes", side_effect=last_frame),
            mock.patch.object(core, "text_cmd") as tree,
        ):
            self.poll(103.9375, self.splash)
        tree.assert_not_called()
        self.assertEqual(self.watch.ready_wait_ms, 3000)

    def test_candidate_blocks_grace_fallback_on_the_same_splash(self) -> None:
        self.poll(100.0, self.splash)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        for now in (102.25, 102.5, 102.75, 103.0, 103.25, 103.5):
            self.poll(now, self.splash)
            self.assertIsNone(self.watch.ready())

    def test_native_marker_keeps_its_immediate_path(self) -> None:
        self.watch.deferred = False
        self.poll(
            100.0, self.home, "frostline-milestone name=ui-ready content=- mono_us=1\n"
        )
        self.assertEqual(self.watch.ready(), 100.0)

    def supervise(
        self, *, stop: bool = False, proc: mock.Mock | None = None
    ) -> tuple[int, list[dict], bool]:
        run = self.log.parent
        stop_path = run / "stop"
        if stop:
            stop_path.touch()
        update = mock.Mock()
        session = {**self.watch.s, "app_seconds": 60}

        def boot(_session: dict, ready: float | None) -> dict:
            return {
                "milestones": {"ui-ready": 1.0},
                "home_ready": None if ready is None else ready - 100.0,
            }

        with (
            mock.patch.object(core, "ReadyWatch", return_value=self.watch),
            mock.patch.object(core, "_wait_app_ready", return_value=None)
            if proc is None
            else nullcontext(),
            mock.patch.object(core, "_claim_bound_check"),
            mock.patch.object(core, "stop_run") as stop_run,
            mock.patch.object(core, "boot_breakdown", side_effect=boot),
            mock.patch.object(core, "phases", return_value={}),
            mock.patch.object(core, "supervise_tail", return_value=0),
        ):
            result = core._supervise_app_ready(
                session,
                proc if proc is not None else mock.Mock(),
                stop_path,
                update,
                run,
                float("inf"),
            )
        return (
            result,
            [dict(call.kwargs) for call in update.call_args_list],
            stop_run.called,
        )

    def test_a_static_screen_returns_ready_with_reason(self) -> None:
        self.poll(100.0, self.splash)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        self.poll(104.0, self.splash)
        result, updates, stopped = self.supervise()
        self.assertEqual(result, 0)
        self.assertFalse(stopped)
        self.assertEqual(updates[0]["ready_wait_ms"], 3000)
        self.assertEqual(updates[0]["ready_reason"], "static")
        self.assertEqual(updates[-1]["state"], "ready")

    def test_a_ready_record_says_whether_something_will_answer_look_and_tap(
        self,
    ) -> None:
        for channel, installed, due in (
            (7, True, True),
            (None, True, None),
            (7, False, None),
        ):
            self.poll(100.0, self.splash)
            self.poll(101.0, self.splash, self.mount + self.candidate)
            self.poll(104.0, self.splash)
            with (
                mock.patch.object(core.G, "channel_fd", return_value=channel),
                mock.patch.object(core, "INSTALLED", installed),
            ):
                _result, updates, _stopped = self.supervise()
            self.assertEqual(updates[-1]["state"], "ready")
            self.assertIs(updates[-1].get("control_due"), due, (channel, installed))

    def test_launch_deadline_does_not_shorten_app_time_confirmation(self) -> None:
        self.watch.s["time_scale"] = {"n": 2}
        self.watch = core.ReadyWatch(self.watch.s, grace=2.0)
        self.watch.path = self.log
        self.poll(100.0, self.splash)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        self.now = 102.0
        proc = mock.Mock()
        proc.poll.return_value = None
        publish = mock.Mock()

        def sleep(seconds: float) -> None:
            self.now += seconds

        with (
            mock.patch.object(core, "DEVICE", None),
            mock.patch.object(core.time, "sleep", side_effect=sleep),
        ):
            core._wait_app_ready(
                self.watch,
                proc,
                self.log.with_name("stop"),
                102.0,
                on_candidate=publish,
            )
        publish.assert_called_once_with(ready_confirm_until=107.0)
        self.assertEqual(self.watch.ready_wait_ms, 3000)
        self.assertEqual(self.watch.ready(), 107.0)

    def test_up_and_status_expose_the_wait_and_reason(self) -> None:
        self.poll(100, self.splash)
        self.poll(101, self.splash, self.mount + self.candidate)
        self.poll(104, self.splash)
        _, updates, _ = self.supervise()
        folder = self.log.parent
        session = {
            "id": "fixture",
            "run": str(folder),
            "t_up": 100,
            **updates[0],
            **updates[-1],
        }
        host = mock.Mock()
        host.read_session.return_value = host.require_read.return_value = (
            host.live_session.return_value
        ) = session
        host.DEVICE = host.BG_DEVICE = "fixture"
        host.T_START = 100
        host.HUMAN = host.UIO.live = False
        host.GFLAGS = {"quiet": True}
        host.up_poll_verdict.return_value = "stop"
        host.session_device_type.return_value = {"points": [402, 874], "scale": 3}
        host.RECIPE = folder / "recipe.json"
        host.session_time_scale.return_value = 1
        host.dur.return_value = 3
        carry = {
            "session": "fixture",
            "run": str(folder),
            "budget": 10,
            "app_seconds": 10,
            "lifetime": {},
            "free_gb": 10,
            "cache_warning": None,
            "recipe_app": None,
            "given": {},
            "replayed": {},
            "t_start": 100,
        }
        host.RUNS = folder.parent
        host.read_session.side_effect = [session, session]
        result = up_effects.finish_launch(
            Namespace(no_wait=False), host, carry, running=True, transient={}
        )
        host.read_session.side_effect = None
        # status reads the same record in the Go core (service/verbs/lifecycle status_golden_test)
        self.assertEqual(result["ready_wait_ms"], 3000)
        self.assertEqual(result["ready_reason"], self.watch.reason)

    def test_both_relaunch_paths_report_confirmation_past_the_launch_deadline(
        self,
    ) -> None:
        folder = self.log.parent
        frames = folder / "frames"
        frames.mkdir()
        (folder / "frames.g1").mkdir()
        session = {
            **self.watch.s,
            "id": "fixture",
            "run": str(folder),
            "frames": str(frames),
        }
        launch_log, candidate = self.log, self.mount + self.candidate

        class RelaunchWatch(core.ReadyWatch):
            def __init__(
                self,
                s: dict,
                *,
                grace: float,
                from_end: bool,
                previous_context: str | None = None,
            ) -> None:
                super().__init__(
                    s, grace=grace, from_end=from_end, previous_context=previous_context
                )
                self.path = launch_log
                self.poll()
                launch_log.write_text(candidate)

        def sleep(seconds: float) -> None:
            self.now += seconds

        def write_control(_fd: int, _name: str, body: dict[str, object]) -> None:
            return None

        for relaunch in (lifecycle._relaunch,):
            with self.subTest(relaunch=relaunch.__name__):
                self.now = 100
                launch_log.write_text("")
                host = mock.Mock()
                host.ReadyWatch = RelaunchWatch
                host.time = SimpleNamespace(time=lambda: self.now, sleep=sleep)
                host.read_session.return_value = dict(session)
                host.control_dir.side_effect = lambda _: (
                    os.open(folder, os.O_RDONLY),
                    folder,
                )
                host.control_write.side_effect = write_control
                host.counter_path.return_value = folder / "counter"
                host.context_id.return_value = "old-scene"
                host.fixture.return_value = False
                host._generation.return_value = 1
                host._relaunch_stage.return_value = None
                host.RELAUNCH_DEFAULT_RESET = []
                host._new_app.return_value = 43
                host.app_pid.return_value = 42
                receipt = relaunch(
                    host,
                    session,
                    Namespace(timeout=1),
                    folder,
                    frames,
                    lifecycle._RelaunchRun(session, frames),
                )
                phase = receipt["phases"]
                assert isinstance(phase, dict)
                self.assertEqual(phase["ready_wait_ms"], 3000)
                self.assertEqual(phase["ready_reason"], "no-baseline")
                self.assertEqual(receipt["ready_wait_ms"], phase["ready_wait_ms"])
                self.assertEqual(receipt["ready_reason"], phase["ready_reason"])

    def test_requested_stop_still_owns_teardown_with_a_pending_candidate(self) -> None:
        self.poll(100.0, self.splash)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        result, updates, stopped = self.supervise(stop=True)
        self.assertEqual(result, 0)
        self.assertFalse(stopped)
        self.assertFalse(any("state" in row for row in updates))

    def test_app_exit_during_confirmation_does_not_publish_ready(self) -> None:
        self.poll(100.0, self.splash)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        self.assertIsNotNone(self.watch.deferred_candidate)
        self.assertIsNone(self.watch.ready())
        proc = mock.Mock()
        proc.poll.side_effect = (None, -11)
        with (
            mock.patch.object(core, "DEVICE", None),
            mock.patch.object(core.time, "sleep"),
        ):
            result, updates, _ = self.supervise(proc=proc)
        self.assertEqual(result, 0)
        self.assertEqual(proc.poll.call_count, 2)
        self.assertFalse(any(row.get("state") == "ready" for row in updates))
        self.assertFalse(self.log.with_name("boot.json").exists())

    def test_boot_report_separates_the_observer_candidate_and_confirmed_ready(
        self,
    ) -> None:
        self.poll(100.0, self.splash)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        self.poll(102.0, self.home)
        self.poll(102.75, self.home)
        result, updates, stopped = self.supervise()
        self.assertEqual(result, 0)
        self.assertFalse(stopped)
        self.assertEqual(updates[-1]["state"], "ready")
        self.assertEqual(updates[-1]["boot"]["ready_wait_ms"], 1750)
        self.assertNotIn("ready_reason", updates[-1]["boot"])
        self.assertEqual(
            updates[-1]["boot"]["milestones"],
            {"ui-ready-candidate": 1.0, "ui-ready": 2.75},
        )

    def test_permission_alert_can_be_actionable_with_a_pending_candidate(self) -> None:
        self.poll(100.0, self.splash)
        self.poll(101.0, self.splash, self.mount + self.candidate)
        self.poll(
            101.25,
            self.splash,
            'frostline-system-alert show id="fixture" title="Allow"\n',
        )
        self.poll(102.0, self.splash)
        self.assertEqual(self.watch.by, "system-alert")
        self.poll(104.0, self.splash)
        self.assertEqual(self.watch.by, "system-alert")
        result, updates, _ = self.supervise()
        self.assertEqual(result, 0)
        self.assertEqual(updates[-1]["boot"]["milestones"], {"ui-ready-candidate": 1.0})
