"""runtime/app-runner/uitest_hinge.h: `XCUIDevice.shared.hinge?.angle = radians` in a UI test becomes the line that `device posture` writes.
Its plain part is compiled on the host (cc) and driven with the words the runner hands it (device_profile.posture_words); the display host's
own reader of that line (screen_geometry.h) reads it back."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
RUNTIME = ROOT / "runtime"
sys.path.insert(0, str(RUNTIME / "app-runner"))
import device_profile  # noqa: E402

PROGRAM = r"""
#include <stdlib.h>
#include "screen_geometry.h"
#include "uitest_hinge.h"
int main(int argc, char **argv) {
    if (argc == 8) {
        double w = atof(argv[2]), h = atof(argv[3]);
        int whole = fl_lit_picture(&w, &h, atoi(argv[4]), atoi(argv[5]), atoi(argv[6]), atoi(argv[7]));
        printf("%d %g %g\n", whole, w, h); return 0;
    }
    if (argc == 4) { printf("%d\n", fl_hinge_answer(argv[2], strtoull(argv[3], 0, 10))); return 0; }
    char line[512]; fl_posture p;
    int l = fl_hinge_line(line, sizeof line, getenv("FROSTLINE_POSTURES"), atof(argv[1]), 7);
    if (!l) { puts("no"); return 0; }
    if (l != (int)strlen(line) || !fl_posture_parse(line, &p)) return 3;
    printf("%llu %d %d %.5f %.5f [%s]\n", p.seq, p.screen->id, p.status, p.angle, fl_hinge_said(line), p.regions);
    return 0;
}
"""


@unittest.skipUnless(shutil.which("cc"), "no host cc")
class HingeWord(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        src, cls.exe = Path(cls.tmp.name) / "h.c", Path(cls.tmp.name) / "h"
        src.write_text(PROGRAM)
        subprocess.run(
            [
                "cc",
                "-D_GNU_SOURCE",
                "-Wall",
                "-Werror",
                "-Wno-unused-function",
                "-I",
                str(RUNTIME / "arm-display"),
                "-I",
                str(RUNTIME / "app-runner"),
                str(src),
                "-o",
                str(cls.exe),
                "-lm",
            ],
            check=True,
        )
        cls.profile = json.loads(
            (ROOT / "canon/stack/devices/iphone-duo.json").read_text()
        )
        cls.words = device_profile.posture_words(cls.profile)

    def fold(self, radians: float, words: str | None = None) -> str:
        env = {
            "FROSTLINE_SCREENS": device_profile.screen_rows(self.profile),
            "FROSTLINE_POSTURES": self.words if words is None else words,
        }
        return subprocess.run(
            [str(self.exe), repr(radians)],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def said(self, name: str, radians: float | None = None) -> str:
        """what the display host reads in the line for the profile's posture NAME, with RADIANS in place of its own angle"""
        p = self.profile["postures"][name]
        angle = p["hinge"]["angle"] if radians is None else radians
        return f"7 {p['panel']} {p['hinge']['status']} {angle:.5f} {angle:.5f} [{p['regions']}]"

    def test_closed_and_open_are_the_profiles_own(self) -> None:
        for radians, name in (
            (0, "closed"),
            (math.radians(4.4), "closed"),
            (math.radians(175.1), "open"),
            (math.pi, "open"),
        ):
            self.assertEqual(self.fold(radians), self.said(name))

    def test_a_phone_that_is_ajar_is_closed_and_says_its_angle(self) -> None:
        for degrees in (4.6, 10, 17.9):
            radians = math.radians(degrees)
            self.assertEqual(self.fold(radians), self.said("closed", radians))

    def test_between_them_the_half_open_phone_has_the_tests_angle(self) -> None:
        for radians in (math.radians(18.1), math.pi / 2, 2.26893, 3.05):
            self.assertEqual(self.fold(radians), self.said("half", radians))

    def test_no_hinge_has_that_angle(self) -> None:
        for radians in (-0.1, 3.3, 180, math.nan, math.inf):
            self.assertEqual(self.fold(radians), "no")

    def test_words_that_are_not_three_postures(self) -> None:
        closed, half, opened = self.words.split("|")
        for words in (
            "",
            closed,
            closed + "|" + half,
            self.words + "|" + opened,
            half + "|" + closed + "|" + opened,
            "|".join((closed, "posture=half screen=3", opened)),
        ):
            self.assertEqual(self.fold(math.pi / 2, words), "no")

    def test_the_display_hosts_answer(self) -> None:
        def answer(line: str, seq: int = 7) -> str:
            return subprocess.run(
                [str(self.exe), "answer", line, str(seq)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()

        self.assertEqual(
            answer("seq=7 scenes=2 sent=2 applied=2 failed=0 shown=1 ms=212"), "1"
        )
        self.assertEqual(
            answer("seq=7 scenes=1 sent=0 applied=0 failed=0 shown=0 ms=0"), "1"
        )  # no scene is up yet: it starts there
        self.assertEqual(
            answer("seq=7 scenes=2 sent=2 applied=2 failed=0 shown=0 ms=2645"), "1"
        )  # the app is behind the home screen: it moved and drew nothing
        for line in (
            "seq=6 scenes=2 sent=2 applied=2 failed=0 shown=1 ms=212",
            "",
            "seq=7 scenes=2",
        ):
            self.assertEqual(answer(line), "0")
        for line in (
            "seq=7 scenes=2 sent=2 applied=1 failed=1 shown=1 ms=9",
            "seq=7 scenes=2 sent=2 applied=1 failed=0 shown=0 ms=2000",
            "seq=7 scenes=0 sent=0 applied=0 failed=0 shown=0 ms=0 error=regions",
        ):
            self.assertEqual(answer(line), "-1")

    def test_the_whole_displays_picture_is_the_lit_screens(self) -> None:
        def picture(w: float, h: float, lit: tuple[int, int]) -> str:
            sizes = [w, h, 669, 951, *lit]  # the framebuffer of both, then the lit one
            return subprocess.run(
                [str(self.exe), "picture", *map(str, sizes)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()

        closed, opened = (466, 678), (669, 951)
        self.assertEqual(picture(668.667, 950.667, closed), "1 466 678")  # points
        self.assertEqual(picture(2006, 2852, closed), "1 1398 2034")  # Apple's pictures
        self.assertEqual(picture(2006, 2852, opened), "1 2006 2852")
        for element in ((342, 34), (668.667, 44), (2006, 132), (100, 950.667)):
            self.assertEqual(
                picture(*element, closed), f"0 {element[0]:g} {element[1]:g}"
            )

    def test_only_a_ui_test_on_a_phone_with_two_screens_hears_of_it(self) -> None:
        run = (RUNTIME / "app-runner/run.py").read_text()
        self.assertEqual(run.count("FROSTLINE_POSTURES"), 1)
        before = run[: run.index("FROSTLINE_POSTURES")].splitlines()[-2]
        self.assertIn("if line and record.get('xct'):", before)


if __name__ == "__main__":
    unittest.main()
