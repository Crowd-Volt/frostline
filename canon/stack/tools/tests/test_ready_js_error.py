"""Readiness of an app that shows a JavaScript error instead of its first screen."""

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
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-ready-js-"))
import frostline_core as core  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

ERROR = "[runtime not ready]: TypeError: undefined cannot be used as a constructor."


def row(message: str = ERROR, **more: object) -> str:
    return (
        json.dumps(
            {"kind": "js-error", "fatal": True, "message": message, "t": 1.0, **more},
            separators=(",", ":"),
        )
        + "\n"
    )


class JavaScriptError(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.console = self.root / "frostline-js-console.log"
        (self.root / "stderr.log").write_bytes(b"")
        self.now = 100.0
        self.labels: list[str] = [ERROR, "anonymous"]
        self.enterContext(
            mock.patch.object(core.time, "time", side_effect=lambda: self.now)
        )
        self.enterContext(mock.patch.object(core, "frame_bytes", return_value=b"red"))
        self.enterContext(mock.patch.object(core, "context_id", return_value=None))
        self.enterContext(
            mock.patch.object(core, "screen_size", return_value=(1206, 2622))
        )
        self.tree = self.enterContext(
            mock.patch.object(core, "text_cmd", side_effect=self.answer)
        )
        self.watch = self.launch()

    def answer(self, *_: object, **__: object) -> dict:
        nodes = [{"vis": True, "label": text, "c": [600, 400]} for text in self.labels]
        return {"status": "ok", "nodes": nodes}

    def launch(self, **how: bool) -> core.ReadyWatch:
        watch = core.ReadyWatch({"frames": str(self.root)}, grace=60, **how)
        watch.path = self.root / "stderr.log"
        watch.first_ui = self.now
        return watch

    def poll(self, now: float) -> None:
        self.now = now
        self.watch.poll()

    def test_is_ready_with_the_error_once_the_app_shows_it(self) -> None:
        self.poll(101)
        self.assertIsNone(self.watch.ready())
        self.tree.assert_not_called()  # an app without an error is not asked
        self.console.write_text(row("a warning", fatal=False) + row())
        self.poll(102)
        self.assertEqual((self.watch.ready(), self.watch.by), (102, "js-error"))
        self.assertEqual(
            self.watch.reason, f"the app shows a JavaScript error: {ERROR}"
        )

    def test_the_hold_for_deferred_content_ends_with_it(self) -> None:
        self.watch.hold_config = {"milestone": "mounted", "cap_s": 30, "quiet_s": 2}
        self.watch.hold_detail, self.watch.hold_started = b"content=timeout", 100
        self.console.write_text(row())
        self.poll(101)
        self.assertEqual(self.watch.by, "js-error")

    def test_an_error_that_is_not_on_the_screen_changes_nothing(self) -> None:
        self.console.write_text(row())
        self.labels = ["Sign in"]
        for now in (101, 102, 103):
            self.poll(now)
        self.assertIsNone(self.watch.ready())

    def test_an_error_too_short_to_tell_from_a_label_changes_nothing(self) -> None:
        self.console.write_text(row("Error"))
        self.labels = ["Error reports"]
        self.poll(101)
        self.assertIsNone(self.watch.ready())

    def test_a_row_that_is_being_written_is_read_whole_later(self) -> None:
        whole = row()
        self.console.write_text(whole[:40])
        self.poll(101)
        self.assertIsNone(self.watch.ready())
        self.console.write_text(whole)
        self.poll(102)
        self.assertEqual(self.watch.by, "js-error")

    def test_a_relaunch_does_not_read_what_the_app_before_it_wrote(self) -> None:
        self.console.write_text(row())
        self.watch = self.launch(from_end=True)
        self.poll(101)
        self.assertIsNone(self.watch.ready())
        with self.console.open("a") as log:
            log.write(row())
        self.poll(102)
        self.assertEqual(self.watch.by, "js-error")

    def test_a_token_in_the_error_is_hidden(self) -> None:
        said = "Request failed: Authorization: Bearer " + "eyJhbGciOi." * 6
        self.console.write_text(row(said))
        self.labels = [said]
        self.poll(101)
        self.assertEqual(self.watch.by, "js-error")
        self.assertNotIn("eyJhbGciOi.eyJ", self.watch.reason or "")


if __name__ == "__main__":
    unittest.main()
