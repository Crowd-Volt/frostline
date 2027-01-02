"""runtime/app-runner/uitest_appearance.h: `XCUIDevice.shared.appearance = .dark` in a UI test. Its plain part is compiled on the host (cc):
what it writes and reads is what `frostline device appearance` and the display host (host_scene.m followAppearance) write and read."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
RUNTIME = ROOT / "runtime"
PROGRAM = r"""
#include "uitest_appearance.h"
int main(int argc, char **argv) {
    if (argc == 2) printf("%ld\n", fl_look_said(argv[1]));
    if (argc == 3) printf("%d\n", fl_look_answer(argv[1], atol(argv[2])));
    return 0;
}
"""


def host_line(**said: int) -> str:
    """the display host's own status line, by the format in its source"""
    source = (RUNTIME / "arm-frontboard-provider/host_scene.m").read_text()
    form = re.search(r'"(style=%ld scenes=.*?)\\n"', source)
    assert form, "host_scene.m no longer writes this line"
    return re.sub(
        r"(\w+)=%l?[du]", lambda m: f"{m[1]}={said.get(m[1], 0)}", form[1]
    )


@unittest.skipUnless(shutil.which("cc"), "no host cc")
class AppearanceWord(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        src, cls.exe = Path(cls.tmp.name) / "a.c", Path(cls.tmp.name) / "a"
        src.write_text(PROGRAM)
        subprocess.run(
            ["cc", "-Wall", "-Werror", "-Wno-unused-function", "-I"]
            + [str(RUNTIME / "app-runner"), str(src), "-o", str(cls.exe)],
            check=True,
        )

    def run_c(self, *args: str) -> int:
        out = subprocess.run(
            [str(self.exe), *args], capture_output=True, text=True, check=True
        )
        return int(out.stdout)

    def test_the_look_is_read_from_the_runners_word_and_from_the_file(self) -> None:
        for word, look in (("light", 1), ("dark", 2), ("1\n", 1), ("2\n", 2)):
            self.assertEqual(self.run_c(word), look, word)
        for word in ("", "0\n", "3\n", "2x", "Dark"):
            self.assertEqual(self.run_c(word), 0, word)

    def test_the_word_returns_when_the_host_says_so(self) -> None:
        taken = host_line(style=2, scenes=2, sent=1, same=1, completed=1)
        self.assertEqual(self.run_c(taken, "2"), 1)
        self.assertEqual(self.run_c(taken, "1"), 0, "an answer about another look")
        self.assertEqual(self.run_c(host_line(style=2, pending=1), "2"), 1)
        self.assertEqual(self.run_c(host_line(style=2, timeout=1), "2"), 1)
        self.assertEqual(self.run_c("", "2"), 0)

    def test_an_app_that_did_not_take_it_is_said(self) -> None:
        for what in ("refused", "failed"):
            self.assertEqual(self.run_c(host_line(style=2, **{what: 1}), "2"), -1, what)

    def test_the_runner_turns_it_on_in_ui_tests_only(self) -> None:
        run = (RUNTIME / "app-runner/run.py").read_text()
        at = run.index("['FROSTLINE_CHILD_ENV_FROSTLINE_UITEST_APPEARANCE']")
        self.assertIn("get('ui_target')", run[at - 200 : at])


if __name__ == "__main__":
    unittest.main()
