"""The thin dark line that iOS 27 draws along the edge of a glass (runtime/arm-display/glass/glass_cpu.c fg_ring_of): without it a bar has no edge on
a white page. Host build of glass_cpu.c; every number asked for is worked out here from the shader's rule. How the app's values come to the
renderer: test_glass_fill.py."""

import math
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[3] / "runtime"
GLASS = RUNTIME / "arm-display/glass"
PROGRAM = r"""
#include "glass_cpu.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
/* driver PX HEIGHT OPACITY BLUR WIDTH OFFSET MASK LENS TURNED: a glass 320 wide and HEIGHT high at 40,60 on a white page of 400 x 320 points; the red channel
 * of the column through its middle on stdout, one byte a row. */
int main(int argc, char **argv) {
    if (argc != 10) return 2;
    int k = atoi(argv[1]), W = 400 * k, H = 320 * k; float v[8];
    for (int i = 0; i < 8; i++) v[i] = atof(argv[2 + i]);
    fg_shape s; memset(&s, 0, sizeof(s)); s.n = 1; s.x[0] = 40; s.y[0] = 60; s.w[0] = 320; s.h[0] = v[0]; s.hh = v[0] > 100 ? 44 : v[0];
    for (int c = 0; c < 4; c++) s.cr[0][c] = 22;
    s.highlight = 1;   /* told, and without light: else the renderer's own white rim lies on the line */
    s.pm = 1; s.pm_white = 1; s.pm_sat = 1; s.pm_cell = 0.75f; s.pm_bo0 = s.pm_bo1 = 1; s.pm_bd0 = -22; s.pm_bd1 = -1;
    if (v[6]) { s.pm_in_amt = -20; s.pm_in_h = 12; s.pm_refr = 1; }
    s.y_up = v[7]; s.pm_ring_op = v[1]; s.pm_ring_blur = v[2]; s.pm_ring_width = v[3]; s.pm_ring_off = v[4]; s.pm_ring_mask = v[5];
    fg_tuning t; fg_default_tuning(&t);
    uint8_t *img = malloc((size_t)W * H * 4); memset(img, 255, (size_t)W * H * 4);
    fg_state st; memset(&st, 0, sizeof(st)); st.used = 1; st.L_cur = st.L_target = 0.5f; st.last_luma_ns = 1; st.last_ease_ns = 1;
    fg_stats stats; fg_pxpt = k;
    fg_render(img, (ptrdiff_t)W * 4, 0, 0, W, H, &s, &t, &st, 2, &stats);
    for (int y = 0; y < H; y++) putchar(img[((size_t)y * W + W / 2) * 4 + 1]);
    return 0;
}
"""
BAR, PANEL = 62, 200  # the renderer has another way for a large panel


def tail(v: float) -> float:
    """what a Gaussian of 1 has beyond v; the shader's polynomial ends at 2 * sqrt 2"""
    return 0.5 * math.erfc(max(-2.0, min(2.0, v / math.sqrt(2))))


@unittest.skipUnless(shutil.which("cc"), "no host cc")
@unittest.skipUnless(
    (GLASS / "glass_cpu.c").is_file(), "runtime sources are outside this copy"
)
class GlassRingTest(unittest.TestCase):
    exe = ""

    @classmethod
    def setUpClass(cls) -> None:
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        source = folder / "t.c"
        source.write_text(PROGRAM)
        cls.exe = str(folder / "t")
        subprocess.run(
            ["cc", "-std=gnu11", "-O1", "-w", "-I", str(RUNTIME / "arm-display")]
            + ["-I", str(GLASS), str(source), str(GLASS / "glass_cpu.c")]
            + ["-o", cls.exe, "-lm"],
            check=True,
        )

    def column(
        self,
        px: int,
        height: int,
        opacity: float,
        *,
        blur: float = 1,
        width: float = 1,
        offset: float = 0,
        mask: float = 1,
        lens: int = 0,
        turned: int = 0,
    ) -> bytes:
        words = [px, height, opacity, blur, width, offset, mask, lens, turned]
        return subprocess.run(
            [self.exe, *map(str, words)], capture_output=True, check=True
        ).stdout

    def test_the_line_is_as_dark_at_each_place_as_apples_rule_says(self) -> None:
        for px, height, lens in (
            (1, BAR, 0),
            (3, BAR, 1),
            (1, PANEL, 0),
            (2, PANEL, 1),
            (3, PANEL, 1),
        ):
            for blur, width, offset, mask in (
                (1, 1, 0, 1),
                (3, 2, 0, 1),
                (2, 1.5, 0, 0),
                (2, 1.5, 0, 0.4),
                (2, 2, 1.5, 0),
            ):
                name = f"{px} px a point, {height} high, lens {lens}, {blur} {width} {offset} {mask}"
                with self.subTest(name):
                    plain = self.column(px, height, 0, lens=lens)
                    got = self.column(
                        px,
                        height,
                        0.6,
                        blur=blur,
                        width=width,
                        offset=offset,
                        mask=mask,
                        lens=lens,
                    )
                    darkest = 0.0
                    # as far out as the renderer's own region goes: a fifth of the height it is made for
                    for row in range((60 - 8) * px, (60 + height + 8) * px):
                        y = (row + 0.5) / px - 60
                        inside = 0 < y < height
                        d = max(-(y - offset), y - offset - height)
                        black = 0.6 * (tail(d / blur) - tail((d + width) / blur))
                        black *= 1 if inside else 1 - mask
                        darkest = max(darkest, black)
                        want = plain[row] * (1 - black)
                        self.assertLess(abs(got[row] - want), 2.5, f"at {y} points")
                    self.assertGreater(darkest, 0.1)

    def test_the_line_moves_down_on_a_page_whose_rows_go_up_too(self) -> None:
        # the glass is not in the middle of the page: its rows 60 to 60 + height are compared, the other way round
        for height in (BAR, PANEL):
            down = self.column(1, height, 0.6, blur=2, width=2, offset=2)
            up = self.column(1, height, 0.6, blur=2, width=2, offset=2, turned=1)
            rows = slice(60, 60 + height)
            self.assertNotEqual(down[rows], down[rows][::-1])
            off = max(
                abs(a - b) for a, b in zip(down[rows], up[rows][::-1], strict=True)
            )
            self.assertLessEqual(off, 1, f"{height} high")

    def test_a_glass_that_says_nothing_of_it_has_no_line(self) -> None:
        for height in (BAR, PANEL):
            plain = self.column(3, height, 0, blur=0, width=0, mask=0, lens=1)
            for opacity, width in ((0, 2), (0.6, 0)):
                got = self.column(3, height, opacity, width=width, lens=1)
                self.assertEqual(got, plain)


if __name__ == "__main__":
    unittest.main()
