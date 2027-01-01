"""What was on the screen when a UI test failed: files that the test's own process left in the run's folder, and those of a look from outside when the test never ended."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from _scratch import run_folder_tmp, scratch_dir

os.environ.setdefault("FROSTLINE_HOME", str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="failure-screens-"))

import frostline_scrub  # noqa: E402
import frostline_test as ft  # noqa: E402
from frostline_commands import lifecycle  # noqa: E402

run_folder_tmp()  # a run's guest files are opened beneath its folder

PNG = b"\x89PNG\r\n\x1a\nfirst"
BEGUN = "Test Case '-[Shop.CartTests {0}]' started.\n"
ENDED = "Test Case '-[Shop.CartTests {0}]' {1} (1.0 seconds).\n"
SAID = "frostline-xctconfig screen {0} of -[CartTests {1}]\n"  # MEASURED: a Swift class has no module here, and has one in XCTest's lines


class Screens(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run_, self.out = self.root / "run", self.root / "out"
        (self.run_ / ft.SCREENS).mkdir(parents=True)
        self.out.mkdir()

    def left(self, name: str, data: bytes) -> Path:
        file = self.run_ / ft.SCREENS / name
        file.write_bytes(data)
        return file

    def rows(self, log: str, looks: tuple = ()) -> dict[str, dict]:
        (self.run_ / "stderr.log").write_text(log)
        its = [{"name": "it", "app_run": str(self.run_), "stop": "suite"}]
        summary = ft.aggregate(its)
        ft.keep_screens(summary, its, self.out, looks)
        self.note = summary.get("note", "")
        return {t["name"]: t for t in summary["tests"]}

    def test_a_failed_test_has_its_picture_and_its_elements(self) -> None:
        self.left("1.png", PNG)
        self.left("1.txt", b"Button, 'Milk'")
        rows = self.rows(
            BEGUN.format("testTotal")
            + SAID.format(1, "testTotal")
            + ENDED.format("testTotal", "failed")
            + BEGUN.format("testEmpty")
            + ENDED.format("testEmpty", "passed")
        )
        self.assertEqual(rows["testTotal"]["picture"], "failed-CartTests.testTotal.png")
        self.assertEqual(
            rows["testTotal"]["elements"], "failed-CartTests.testTotal.txt"
        )
        self.assertNotIn("picture", rows["testEmpty"])
        self.assertEqual(
            {p.name: p.read_bytes() for p in self.out.iterdir()},
            {
                "failed-CartTests.testTotal.png": PNG,
                "failed-CartTests.testTotal.txt": b"Button, 'Milk'",
            },
        )

    def test_two_classes_of_one_name_keep_both(self) -> None:
        self.left("1.png", PNG)
        self.left("2.png", PNG + b"2")
        log = "".join(
            BEGUN.format("testA")
            + SAID.format(n, "testA")
            + ENDED.format("testA", "failed")
            for n in (1, 2)
        )
        half = len(log) // 2
        rows = self.rows(log[:half] + log[half:].replace("Shop.", "Kit."))
        self.assertEqual(len(rows), 1)  # by name; two rows of one name
        self.assertEqual(
            sorted(p.name for p in self.out.iterdir()),
            ["failed-CartTests.testA-2.png", "failed-CartTests.testA.png"],
        )

    def test_what_the_app_put_there_is_not_followed(self) -> None:
        secret = self.root / "secret"
        secret.write_bytes(PNG)
        (self.run_ / ft.SCREENS / "1.png").symlink_to(secret)
        self.left("1.txt", b"x" * ((1 << 20) + 1))
        self.left("2.png", b"no picture")
        os.mkfifo(self.run_ / ft.SCREENS / "2.txt")
        rows = self.rows(
            "".join(
                BEGUN.format(t) + SAID.format(n, t) + ENDED.format(t, "failed")
                for n, t in ((1, "testA"), (2, "testB"))
            )
            + SAID.format("../../secret", "testA")
        )
        self.assertFalse(
            [t for t in rows.values() if "picture" in t or "elements" in t]
        )
        self.assertEqual(list(self.out.iterdir()), [])

    def test_fifty_red_tests_stay_under_the_bound_and_the_rest_is_said(self) -> None:
        log = ""
        for n in range(1, 13):
            self.left(f"{n}.png", PNG + bytes(100))
            self.left(f"{n}.txt", b"Milk")
            log += BEGUN.format(f"test{n}") + SAID.format(n, f"test{n}")
            log += ENDED.format(f"test{n}", "failed")
        with mock.patch.object(ft, "SCREENS_MAX", 1000):
            rows = self.rows(log)
        kept = sum(p.stat().st_size for p in self.out.iterdir())
        self.assertLessEqual(kept, 1000)
        with_picture = [t for t in rows.values() if "picture" in t]
        self.assertEqual(len(with_picture), 8)
        self.assertIn("4 of the 12 tests that did not pass have no picture", self.note)

    def test_a_test_that_never_ended_has_the_look_from_outside(self) -> None:
        case = ("Shop.CartTests", "testHangs")
        rows = self.rows(
            BEGUN.format("testHangs"), ((case, ".txt", b"Milk"), (case, ".png", PNG))
        )
        self.assertEqual(rows["testHangs"]["result"], "crashed")
        self.assertEqual(rows["testHangs"]["picture"], "failed-CartTests.testHangs.png")
        self.assertEqual(ft.open_case(BEGUN.format("testHangs")), case)
        self.assertIsNone(
            ft.open_case(BEGUN.format("testA") + ENDED.format("testA", "passed"))
        )

    def test_the_look_is_taken_before_the_phone_is_stopped(self) -> None:
        (self.run_ / "stderr.log").write_text(BEGUN.format("testHangs"))
        there = []
        with mock.patch.object(ft, "_xct_stop", lambda run: there.append("stop")):
            stop = ft.watch(
                self.run_,
                lambda: True,
                time.time() + 30,
                test_hang=0.01,
                last_look=lambda: there.append("look"),
            )
        self.assertEqual((stop, there), ("test-hang", ["look", "stop"]))

    def test_the_last_look_is_the_last_frame_of_the_tests_own_phone(self) -> None:
        log, looks = self.run_ / "stderr.log", []
        asked: list = []

        def keep(session: dict, run: Path) -> str | None:
            asked.append((session["device"], run))
            kept = run / "last-picture.png"
            kept.write_bytes(PNG)
            return str(kept)

        session = {"device": "t1", "run": str(self.out), "state": "first-ui"}
        host = SimpleNamespace(read_session=lambda: session, _keep_last_picture=keep)
        log.write_text(BEGUN.format("testA") + ENDED.format("testA", "passed"))
        lifecycle._last_look(cast(Any, host), ft, self.run_, looks)
        self.assertEqual((asked, looks), ([], []))  # no test was open
        log.write_text(BEGUN.format("testHangs"))
        lifecycle._last_look(cast(Any, host), ft, self.run_, looks)
        self.assertEqual(asked, [("t1", self.out)])
        self.assertEqual(looks, [(("Shop.CartTests", "testHangs"), ".png", PNG)])
        host._keep_last_picture = lambda *_: None
        lifecycle._last_look(cast(Any, host), ft, self.run_, looks)
        self.assertEqual(len(looks), 1)  # no picture is no failure

    def test_only_a_ui_test_is_told_where_to_leave_them(self) -> None:
        cfg = {"mode": "hosted", "child_env": {}, "env": {}}
        with (
            mock.patch.object(ft, "sha", return_value="pin"),
            mock.patch.object(
                ft,
                "HELPER_JSON",
                SimpleNamespace(
                    read_text=lambda: json.dumps({"dylib": "x", "sha256": "pin"})
                ),
            ),
        ):
            plain = ft.configure(cfg, self.out / "skip.txt")
            ui = ft.configure(
                dict(cfg, ui_target={"app_name": "A"}), self.out / "skip.txt"
            )
        self.assertNotIn("FROSTLINE_XCT_SCREENS", plain["child_env"])
        self.assertEqual(ui["child_env"]["FROSTLINE_XCT_SCREENS"], "@RUN@/xct-screens")

    def test_the_files_go_back_with_the_evidence(self) -> None:
        dest = self.root / "evidence"
        dest.mkdir()
        for name, data in (
            ("failed-A.b.png", PNG + b"SECRET"),
            ("failed-A.b.txt", b"a SECRET"),
            ("other.png", PNG),
        ):
            (self.out / name).write_bytes(data)
        with mock.patch.object(
            frostline_scrub, "gather_secrets", return_value=["SECRET"]
        ):
            ft.publish_test_evidence(mock.Mock(), self.out, dest)
        self.assertEqual(
            sorted(p.name for p in dest.iterdir()), ["failed-A.b.png", "failed-A.b.txt"]
        )
        self.assertEqual((dest / "failed-A.b.png").read_bytes(), PNG + b"SECRET")
        self.assertNotIn(b"SECRET", (dest / "failed-A.b.txt").read_bytes())


if __name__ == "__main__":
    unittest.main()
