"""Cut A (rn-onboard 12-18): add's warm-up of a dev client is ready at its quiet first UI.

A dev client's script comes from a dev server the warm-up never starts, so its deferred content never mounts: MEASURED lab 6,
4.38.47, an EAS dev client waited 45 s for the observer's content timeout and 30 s of ready hold after a first frame at 7.3 s.
Only the warm-up (a session id starting add-warm-) of an app with a held deferred-content class and no embedded script changes.
"""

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
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-ready-warm-"))
import frostline_core as core  # noqa: E402
import frostline_markers as markers  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

run_folder_tmp()

MOUNT = "frostline-milestone name=deferred-content FixtureRoot mono_us=1\n"


class WarmDevClient(unittest.TestCase):
    width, height = 20, core.STATUS_ROWS + 40

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = self.root / "extensions" / "fixture"
        folder.mkdir(parents=True)
        (folder / "markers.json").write_text(
            json.dumps(
                {
                    "deferred_content": [
                        {
                            "classes": ["FixtureRoot"],
                            "content": "WidgetMounted",
                            "ready_hold": {"milestone": "widget-mounted"},
                        }
                    ]
                }
            )
        )
        self.loaded = markers.load(self.root)
        self.now = 100.0
        self.current = self.frame(40)
        self.enterContext(mock.patch.object(core.MK, "load", return_value=self.loaded))
        self.enterContext(
            mock.patch.object(core.time, "time", side_effect=lambda: self.now)
        )
        self.enterContext(mock.patch.object(core, "context_id", return_value="scene"))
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
            mock.patch.object(core, "text_cmd", return_value={"status": "unavailable"})
        )

    def frame(self, shade: int) -> bytes:
        status = bytes((0, 0, 0, 255)) * (self.width * core.STATUS_ROWS)
        return (
            status
            + bytes((shade, shade + 1, shade + 2, 255)) * (self.width * 40 - 1)
            + bytes((17, 18, 19, 255))
        )

    def watch(self, session_id: str, embedded: bool = False) -> core.ReadyWatch:
        log = self.root / f"{session_id}.log"
        log.write_text("")
        w = core.ReadyWatch(
            {
                "frames": str(self.root),
                "id": session_id,
                "app": {"embedded_js_bundle": embedded},
            },
            grace=60.0,
        )
        w.path = log
        return w

    def poll(
        self,
        w: core.ReadyWatch,
        now: float,
        events: str = "",
        frame: bytes | None = None,
    ) -> None:
        self.now = now
        if frame is not None:
            self.current = frame
        assert w.path is not None
        with w.path.open("a") as log:
            log.write(events)
        w.poll()

    def test_the_warm_up_of_a_dev_client_is_ready_at_its_quiet_first_ui(self) -> None:
        w = self.watch(up_effects.ADD_WARM_UP + "1-2")
        self.poll(w, 100.0, MOUNT)
        for now in (100.5, 101.0, 101.5):
            self.poll(w, now)
            self.assertIsNone(w.ready())
        self.poll(w, 102.5)
        self.assertEqual((w.ready(), w.by), (102.5, "warm-first-ui"))
        self.assertIn("dev client", w.reason or "")
        for now in (
            105.0,
            161.0,
            163.5,
        ):  # once ready, a later quiet frame (past the grace too) does not move it
            self.poll(w, now)
            self.assertEqual((w.ready(), w.by), (102.5, "warm-first-ui"), now)

    def test_a_blank_frame_is_not_a_first_ui(self) -> None:
        w = self.watch(up_effects.ADD_WARM_UP + "1-2")
        blank = self.frame(40)[:-4] + bytes(
            (40, 41, 42, 255)
        )  # one colour under the status rows
        self.poll(w, 100.0, MOUNT, frame=blank)
        for now in (101.0, 102.5, 105.0):
            self.poll(w, now)
            self.assertIsNone(w.ready(), now)

    def test_a_ui_ready_with_content_is_not_taken_over(self) -> None:
        w = self.watch(up_effects.ADD_WARM_UP + "1-2")
        self.poll(w, 100.0, MOUNT)
        self.poll(
            w, 100.5, "frostline-milestone name=ui-ready content=content mono_us=2\n"
        )
        self.assertIsNotNone(w.deferred_candidate)
        for now in (101.0, 102.5, 105.0, 110.0):
            self.poll(w, now)
        self.assertNotEqual(w.by, "warm-first-ui")

    def test_a_changing_first_ui_is_ready_at_the_cap(self) -> None:
        w = self.watch(up_effects.ADD_WARM_UP + "1-2")
        self.poll(w, 100.0, MOUNT)
        shade = 40
        now = 100.0
        while now < 100.0 + core.ReadyWatch.CAP_S - 0.5:
            now += 0.5
            shade = 120 - shade  # every sample differs from the last
            self.poll(w, now, frame=self.frame(shade))
            if now < 100.0 + core.ReadyWatch.CAP_S:
                self.assertIsNone(w.ready(), now)
        self.poll(w, 100.0 + core.ReadyWatch.CAP_S + 0.5, frame=self.frame(120 - shade))
        self.assertEqual(w.by, "warm-first-ui")

    def test_a_plain_up_and_an_embedded_script_keep_waiting(self) -> None:
        for w in (
            self.watch("my-device"),
            self.watch("other-warm-1"),  # the prefix, not any name with "warm" in it
            self.watch(up_effects.ADD_WARM_UP + "3-4", embedded=True),
        ):
            self.poll(w, 100.0, MOUNT)
            for now in (101.0, 102.5, 105.0, 110.0):
                self.poll(w, now)
            self.assertIsNone(w.ready(), w.s["id"])

    def test_an_app_without_held_deferred_content_is_unchanged(self) -> None:
        w = self.watch(up_effects.ADD_WARM_UP + "5-6")
        self.poll(
            w, 100.0, "frostline-milestone name=deferred-content OtherRoot mono_us=1\n"
        )
        for now in (101.0, 102.5, 105.0):
            self.poll(w, now)
        self.assertNotEqual(w.by, "warm-first-ui")


if __name__ == "__main__":
    unittest.main()
