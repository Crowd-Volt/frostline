"""The colour of a glass over a coloured page on iOS 27 (runtime/arm-display/glass/glass_cpu.c fg_face, neutral range).

iOS 27.2's regular light glass comes with black 0.4, white 1.03, saturation 1.2 and a white fill of 0.2. Core Animation lifts the brightness
and keeps the colour's own distance from it; each channel lifted alone came out pale. PAGE and GLASS are measured on Apple's simulator: the
page beside a glass and the glass over it, in the same row of a gradient. iOS 26.5 keeps the rule it had: the build's row says which
(glass_ca.c fg_builds)."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[3] / "runtime"
GLASS = RUNTIME / "arm-display/glass"
MEASURED = {
    (213, 146, 64): (255, 204, 123),
    (184, 149, 80): (248, 212, 141),
    (161, 157, 96): (223, 217, 158),
    (135, 161, 113): (197, 220, 173),
    (110, 165, 128): (174, 228, 191),
    (85, 170, 143): (149, 234, 208),
    (15, 180, 194): (82, 245, 255),
    (34, 168, 184): (103, 237, 253),
    (59, 153, 173): (131, 225, 244),
}
PROGRAM = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "glass_cpu.h"
/* R G B: the middle of a 170x130 glass of iOS 27.2 over a page of that one colour */
int main(int argc, char **argv) {
    enum { W = 170, H = 130 };
    static uint8_t img[W * H * 4];
    int c[3] = {atoi(argv[1]), atoi(argv[2]), atoi(argv[3])};
    for (int i = 0; i < W * H; i++) {
        for (int k = 0; k < 3; k++) img[i * 4 + k] = (uint8_t)c[k];
        img[i * 4 + 3] = 255;
    }
    fg_shape s; memset(&s, 0, sizeof s);
    s.n = 1; s.hh = 80; s.style = 1; s.fill_alpha = 1; s.w[0] = W; s.h[0] = H;
    for (int k = 0; k < 4; k++) s.cr[0][k] = 20;
    s.pm = 1; s.pm_black = .4f; s.pm_white = 1.03f; s.pm_sat = 1.2f; s.pm_fill[3] = .2f;
    s.pm_fill[0] = s.pm_fill[1] = s.pm_fill[2] = 1;
    fg_tuning t; fg_default_tuning(&t); t.bgra = 0; t.pm_chan_n = (float)atof(argv[4]);
    fg_state st; memset(&st, 0, sizeof st);
    st.used = 1; st.last_luma_ns = 1; st.last_ease_ns = 1;
    st.L_cur = st.L_target = (.2126f * c[0] + .7152f * c[1] + .0722f * c[2]) / 255;
    fg_stats stats; fg_render(img, W * 4, 0, 0, W, H, &s, &t, &st, 2, &stats);
    uint8_t *p = img + (H / 2 * W + W / 2) * 4;
    printf("%d %d %d\n", p[0], p[1], p[2]);
    return argc > 5;
}
"""


@unittest.skipUnless(shutil.which("cc"), "no host cc")
@unittest.skipUnless(
    (GLASS / "glass_cpu.c").is_file(), "runtime sources are outside this copy"
)
class NeutralFaceTest(unittest.TestCase):
    def off(self, chan: str) -> list[int]:
        """how far each channel of the nine glasses is from Apple's, with the face's rule CHAN"""
        off = []
        for page, want in MEASURED.items():
            words = [str(self.exe), *map(str, page), chan]
            out = subprocess.run(words, capture_output=True, check=True).stdout
            off += [abs(int(a) - b) for a, b in zip(out.split(), want, strict=True)]
        return off

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        src, self.exe = Path(tmp.name) / "t.c", Path(tmp.name) / "t"
        src.write_text(PROGRAM)
        subprocess.run(
            ["cc", "-std=gnu11", "-O1", "-w", "-I", str(RUNTIME / "arm-display")]
            + ["-I", str(GLASS), str(src), str(GLASS / "glass_cpu.c")]
            + ["-o", str(self.exe), "-lm"],
            check=True,
        )

    def test_a_coloured_page_keeps_its_colour_under_the_glass(self) -> None:
        off = self.off(self.rows()["24B8117"])
        self.assertLessEqual(max(off), 9)  # 45 with each channel lifted alone
        self.assertLess(sum(off) / len(off), 5)  # 16

    def rows(self) -> dict[str, str]:
        """each build's rule, the last number of its row"""
        text = (GLASS / "glass_ca.c").read_text()
        table = text[text.index("fg_builds[] = {") : text.index("fg_build_of(")]
        return {
            build: rule
            for build, rule in re.findall(r'\{"(\w+)",.*?, (-?1)\.f\}', table, re.S)
        }

    def test_the_default_ios_keeps_the_rule_it_had(self) -> None:
        self.assertEqual(self.rows(), {"23F77": "1", "24B8117": "-1", "24B91016s": "-1"})
        default = (GLASS / "glass_cpu.c").read_text()
        self.assertIn("t->pm_chan_n = 1.f;", default)
        self.assertGreater(max(self.off("1")), 40)
        # and the row reaches the renderer: every place that begins the tuning goes through fg_tune_start
        text = (GLASS / "glass_ca.c").read_text()
        self.assertEqual(text.count("fg_default_tuning("), 1)
        self.assertIn("fg_tune.pm_chan_n = fg_q->neutral_chan;", text)
        self.assertRegex(text, r"fg_q = row;\n\s*fg_tune_start\(\);")


if __name__ == "__main__":
    unittest.main()
