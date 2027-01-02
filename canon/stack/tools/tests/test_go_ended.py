"""An app that ends in a Go library which the phone left alone: `up` says so, and what to do (frostline_go_ended)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TOOLS), str(TOOLS / "tests")]
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))  # no kit is needed

import frostline_core as F  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_go_ended as G  # noqa: E402
import frostline_runs as FRU  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # the phone's files are read below a run's folder only

NEW = "MEASURED frostline-gotls refused Gosum: no Go text start in pclntab or __go_module (sites=0, unchanged)\n"
LATE = "MEASURED frostline-gotls refused Gosum: K not measured at start (late image; FROSTLINE_GO_TLS_MEASURE=1 measures at start) (sites=3, unchanged)\n"


class WhereItIsSaid(unittest.TestCase):
    def setUp(self) -> None:
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.run_dir = Path(held.name)

    def ended(self, log: str, **exit_: object) -> dict[str, Any]:
        """the record of an app's end, with LOG in the phone's log"""
        (self.run_dir / "stderr.log").write_text("before\n" + log + "after\n")
        seen = {
            "pid": 41,
            "exit_signal": "SIGSEGV",
            "fault_at": "at Gosum+0x59ce0",
            **exit_,
        }
        with (
            mock.patch.object(FRU, "app_exit", return_value=seen),
            mock.patch.object(FRU, "pid_reaped", return_value=True),
        ):
            return F._how_app_ended({"app_run": str(self.run_dir)}, 41, self.run_dir)

    def test_up_says_it(self) -> None:
        told = FRU.app_ended(41, self.ended(NEW), "before its first picture")
        self.assertEqual(
            told["what"],
            "the app (pid 41) exited before its first picture (SIGSEGV at Gosum+0x59ce0): Gosum is written in Go, and this kit does not "
            "know how it was built: most likely by a Go that is newer than the kit",
        )
        self.assertEqual(ERR.settled(told, "d1")["hint"], G.NEWER_HINT)

    def test_a_library_that_is_opened_later_has_its_own_words(self) -> None:
        said = self.ended(LATE)["go_refused"]
        self.assertEqual(said, {"why": G.LATER.format("Gosum"), "hint": G.LATER_HINT})

    def test_another_end_stays_what_it_was(self) -> None:
        for log, exit_ in (
            ("", {}),
            (NEW.replace("refused", "patched"), {}),
            ("the app says: " + NEW, {}),
            (NEW, {"fault_at": "at Other+0x59ce0"}),
            (NEW, {"fault_at": "at Gosum2+0x59ce0"}),
            (NEW, {"fault_at": None}),
            (NEW, {"exit_signal": "SIGABRT"}),
            (NEW, {"abort_reason": "Fatal error: found nil"}),
        ):
            with self.subTest(log=log[:60], exit_=exit_):
                self.assertNotIn("go_refused", self.ended(log, **exit_))

    def test_a_name_that_the_app_chose_is_shown_safely(self) -> None:
        log = NEW.replace("Gosum", 'a" b\x1b[31m')
        end = self.ended(
            log, fault_at="at " + FRU.program_name('a" b\x1b[31m') + "+0x1"
        )
        self.assertNotIn("\x1b", str(end.get("go_refused", "")))

    def test_the_guard_still_writes_the_lines_that_are_looked_for(self) -> None:
        guard = (
            Path(__file__).resolve().parents[4]
            / "runtime/ui-runtime-inputs/guards/go_tls.c"
        )
        text = guard.read_text()
        self.assertIn(
            '"MEASURED frostline-gotls refused %s: %s (sites=%d, unchanged)\\n"', text
        )
        self.assertIn(G.LATE, text)

    def test_the_go_that_is_named_is_the_newest_one_the_guard_is_tried_with(
        self,
    ) -> None:
        tools = (
            Path(__file__).resolve().parents[4] / "canon/ci/test_tools.py"
        ).read_text()
        newest = tools.split("NEWEST_GO = '", 1)[1].split("'", 1)[0]
        self.assertIn(f"with Go {newest.rsplit('.', 1)[0]}.", G.NEWER_HINT)


if __name__ == "__main__":
    unittest.main()
