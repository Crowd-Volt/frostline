"""An iPhone's status bar has the size, the places and the parts of SpringBoard's (screen_geometry.h, status_bar.m). The numbers of the two
iPhone 17 models are Apple's simulator's, iOS 26.5: each icon of the bar lies on the same pixels there. On a phone only: what is drawn."""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SOURCE = (ROOT / "runtime/linux-ui-observer/status_bar.m").read_text()
PROGRAM = """
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include "screen_geometry.h"
int main(int argc, char **argv) {
    if (argc != 5) return 2;
    fl_status_bar_edges e = fl_status_bar_insets(atof(argv[2]), atof(argv[3]), atof(argv[4]));
    return printf("%d %.2f %.2f %.2f", fl_status_bar_is_medium(atof(argv[1])), e.top, e.leading, e.trailing) < 0;
}
"""


def body(name: str) -> str:
    """the function's text up to the closing brace at the start of a line"""
    found = re.search(
        r"^static [\w *]+\b" + name + r"\([^;{]*\) \{\n(.*?)^\}", SOURCE, re.M | re.S
    )
    assert found, name
    return found.group(1)


@unittest.skipUnless(shutil.which("cc"), "no host cc")
class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        source = Path(cls.tmp.name) / "bar.c"
        source.write_text(PROGRAM)
        cls.exe = Path(cls.tmp.name) / "bar"
        include = str(ROOT / "runtime/arm-display")
        subprocess.run(
            ["cc", "-Wall", "-Werror", "-I", include, str(source), "-o", str(cls.exe)],
            check=True,
        )

    def ask(self, *numbers: float) -> str:
        args = [str(self.exe), *map(str, numbers)]
        return subprocess.run(args, capture_output=True, text=True, check=True).stdout

    def test_every_phone_with_an_island(self) -> None:
        want = {
            "iphone-16": "1 0.00 17.00 18.00",
            "iphone-17": "1 0.67 17.67 18.67",
            "iphone-air": "0 0.67 15.67 16.67",
            "iphone-16-plus": "0 0.00 17.00 18.00",
            "iphone-17-pro-max": "0 0.67 17.67 18.67",
        }
        for name, answer in want.items():
            with self.subTest(name):
                told = json.loads(
                    (ROOT / f"canon/stack/devices/{name}.json").read_text()
                )
                chrome, screen = told["chrome"], told["screen"]
                got = self.ask(
                    screen["points"][0],
                    chrome["display_corner_radius"],
                    chrome["island_exclusion_rect"][1],
                    screen["scale"],
                )
                self.assertEqual(got, answer)

    def test_what_is_not_known_changes_nothing(self) -> None:
        self.assertEqual(self.ask(0, 0, 0, 0), "0 0.00 17.00 18.00")
        self.assertEqual(self.ask(403, -1, 500, 9), "0 0.00 17.00 18.00")


class Bar(unittest.TestCase):
    def test_the_bar_asks_the_rules(self) -> None:
        self.assertIn(
            "providerName = fsb_island_provider(ws.screen, islandRect);",
            body("fsb_install"),
        )
        made = body("fsb_island_provider")
        self.assertIn("fl_status_bar_is_medium(", made)
        self.assertIn("fl_status_bar_insets(", made)
        self.assertLess(made.index("strcmp(enc,"), made.index("class_addMethod("))

    def test_a_phone_without_a_modem_shows_four_faint_dots(self) -> None:
        host = body("fsb_apply_host")
        self.assertIn("BOOL dots = !cb && !fl_screen_is_pad();", host)
        self.assertIn('fsb_set_bool(cell, "setEnabled:", cb || dots);', host)
        self.assertIn('if (dots) { fsb_set_int(cell, "setStatus:", 1);', host)

    def test_the_dots_are_no_word_of_the_app(self) -> None:
        """MEASURED: else every `look` has a "Cellular", a second one beside the row of that name in Settings"""
        self.assertIn("fsb_dots = dots;", body("fsb_apply_host"))
        self.assertIn('"updateWithData:"', body("fsb_give"))
        for name, gives in (("fsb_install", '"updateWithData:"'), ("fsb_push_time", "fsb_give(")):
            told = body(name)
            self.assertLess(
                told.index(gives),
                told.index("if (fsb_dots) fsb_quiet_dots("),
                name,
            )


if __name__ == "__main__":
    unittest.main()
