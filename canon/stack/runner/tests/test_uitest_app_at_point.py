"""A UI test's tap with several fingers asks the system-wide accessibility server which app lies at each finger's point (attribute 91500,
runtime/app-runner/ax_systemwide.m). The decision is compiled here from its own source, against a stand-in for DisplayHost's hit test; what
XCTest makes of the answer is a device check (buildkit/examples/basics, test10TwoFingerTap)."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SERVER = (
    Path(__file__).resolve().parents[4] / "runtime/app-runner/ax_systemwide.m"
).read_text()
CC = shutil.which("cc")

HARNESS = r"""
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
static int fl_role_sb, on = 1, asked, says; static uint32_t context = 9; static int owner = 41; static double at[2];
static int fl_axhit_enabled(void) { return on; }
static int fl_axhit_query(double x, double y, uint32_t *c, int *p) { asked++; at[0] = x; at[1] = y; *c = says ? 0 : context; *p = says ? 0 : owner; return says; }
@DECIDES@
static void say(const char *what) {
    uint32_t c = 5; int p = 5, rc = fl_axsw_app_at(21, 426.5, &c, &p); printf("%s %d %u %d\n", what, rc != 0, c, p);
}
int main(void) {
    say("app"); printf("at %.1f %.1f\n", at[0], at[1]);
    says = ENOENT; say("nobody"); says = 0;
    owner = 0; say("no-owner"); owner = 41;
    context = 0; say("no-context"); context = 9;
    asked = 0; on = 0; say("off"); on = 1; fl_role_sb = 1; say("springboard"); printf("asked %d\n", asked);
    return 0;
}
"""


class AppAtPoint(unittest.TestCase):
    @unittest.skipUnless(CC, "needs a C compiler")
    def test_an_app_or_no_answer_at_all(self) -> None:
        start = SERVER.index("static int fl_axsw_app_at(")
        decides = SERVER[start : SERVER.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder, "at.c"), Path(folder, "at")
            source.write_text(HARNESS.replace("@DECIDES@", decides))
            subprocess.run(
                [str(CC), "-Wall", "-Werror", "-o", str(program), str(source)],
                check=True,
            )
            said = subprocess.run(
                [str(program)], capture_output=True, text=True, check=True
            ).stdout.splitlines()
        self.assertEqual(said[:2], ["app 0 9 41", "at 21.0 426.5"])
        self.assertEqual(
            said[2:],
            [
                f"{why} 1 0 0"
                for why in ("nobody", "no-owner", "no-context", "off", "springboard")
            ]
            + ["asked 0"],
        )

    def test_the_question_is_answered_with_the_names_that_are_read(self) -> None:
        self.assertRegex(
            SERVER, r"attr == 91500\) \{[^}]*fl_axsw_app_at_point\(param, "
        )
        answer = re.search(r"\*rc \? nil : @\{(.*)\};", SERVER)
        self.assertEqual(
            re.findall(r'@"(\w+)":', answer[1] if answer else ""), ["contextId", "pid"]
        )


if __name__ == "__main__":
    unittest.main()
