"""Readiness for an app whose observer timed out waiting for deferred content."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-ready-hold-"))
import frostline_core as core  # noqa: E402
import frostline_markers as markers  # noqa: E402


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
            mock.patch.object(core, "frame_bytes", side_effect=lambda _: self.frame)
        )
        self.enterContext(
            mock.patch.object(core, "content_sha", side_effect=lambda raw, **_: raw)
        )
        self.enterContext(mock.patch.object(core, "ready_frame_wait", return_value={}))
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
