"""What iOS 27 lays into a glass (runtime/arm-display/glass/glass_cpu.c fg_fill_of): a second, much softer picture of the page, mixed into what the
lens reads before the face takes its levels, and a limit for the brightness. Without them the row under a search field was read as easily as the
field's own word. Host build of glass_cpu.c; the way of the values from the app's filter to the renderer is cut out of the sources."""

import re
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
/* driver PX PAGE BLUR FILL LIGHT DARK NORM LIMIT HEIGHT: a glass 320 wide and HEIGHT high at 40,60 on a page of 400 x 320 points; its three colours
 * on stdout. PAGE: 0 left half black and right half white, 1 rows of thin black strokes on white (words), else one colour RRGGBB. The face is the
 * identity, without lens, light and shadow. */
int main(int argc, char **argv) {
    if (argc != 10) return 2;
    int k = atoi(argv[1]), W = 400 * k, H = 320 * k; long page = strtol(argv[2], NULL, 16);
    float v[8]; for (int i = 0; i < 7; i++) v[i] = atof(argv[3 + i]);
    fg_shape s; memset(&s, 0, sizeof(s)); s.n = 1; s.x[0] = 40; s.y[0] = 60; s.w[0] = 320; s.h[0] = v[6]; s.hh = v[6] > 100 ? 44 : v[6];
    for (int c = 0; c < 4; c++) s.cr[0][c] = 22;
    s.pm = 1; s.pm_white = 1; s.pm_sat = 1; s.pm_blur = v[0]; s.pm_cell = 0.75f; s.pm_bo0 = s.pm_bo1 = 1; s.pm_bd0 = -22; s.pm_bd1 = -1;
    s.pm_fill_blur = v[1]; s.pm_fill_light = v[2]; s.pm_fill_dark = v[3]; s.pm_fill_norm = v[4]; s.pm_max_luma = v[5];
    fg_tuning t; fg_default_tuning(&t);
    uint8_t *img = malloc((size_t)W * H * 4);
    for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) for (int c = 0; c < 4; c++) {
        int px = x / k, py = y / k, on = page == 0 ? x >= W / 2 : !(py % 20 < 11 && px % 5 < 2);
        img[((size_t)y * W + x) * 4 + c] = c == 3 ? 255 : page > 1 ? page >> (16 - 8 * c) & 255 : on ? 255 : 0;
    }
    fg_state st; memset(&st, 0, sizeof(st)); st.used = 1; st.L_cur = st.L_target = 0.5f; st.last_luma_ns = 1; st.last_ease_ns = 1;
    fg_stats stats; fg_pxpt = k;
    fg_render(img, (ptrdiff_t)W * 4, 0, 0, W, H, &s, &t, &st, 2, &stats);
    for (int i = 0; i < W * H; i++) for (int c = 0; c < 3; c++) putchar(img[i * 4 + c]);
    return 0;
}
"""
# the reader of the app's hint lines and what the renderer hands on, cut out of glass_ca.c
WIRES = r"""
static int fl_screen_is_pad(void) { return 0; }
static fg_hint fg_hints[4];
int main(int argc, char **argv) {
    %s fg_hint *cur = NULL; int n = 0; const int gcap = 4; FILE *f = fopen(argv[1], "r"); if (argc != 2 || !f) return 2;
    while (fgets(line, sizeof(line), f)) {
        %s}
    }
    const fg_mat *g_mat = &fg_hints[0].mat; fg_shape sh; memset(&sh, 0, sizeof(sh));
    %s
    printf("%%g %%g %%g %%g %%g ", sh.pm_fill_blur, sh.pm_fill_light, sh.pm_fill_dark, sh.pm_fill_norm, sh.pm_max_luma);
    printf("%%g %%g %%g %%g %%g\n", sh.pm_ring_op, sh.pm_ring_blur, sh.pm_ring_width, sh.pm_ring_off, sh.pm_ring_mask);
    return 0;
}
"""
KEYS = (
    "BlurFillBlurRadius",
    "BlurFillLightenOpacity",
    "BlurFillDarkenOpacity",
    "BlurFillNormalOpacity",
    "FaceColorMatrixMaxLumaSDR",
    "RingShadowOpacity",
    "RingShadowBlurRadius",
    "RingShadowStrokeWidth",
    "RingShadowOffset",
    "RingShadowMask",
)
BAR, PANEL = 62, 200  # the renderer has another way for a large panel
W = 400


@unittest.skipUnless(shutil.which("cc"), "no host cc")
@unittest.skipUnless(
    (GLASS / "glass_cpu.c").is_file(), "runtime sources are outside this copy"
)
class GlassFillTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.exe = self.build("t", PROGRAM, str(GLASS / "glass_cpu.c"))

    def build(self, name: str, text: str, *more: str) -> str:
        src, exe = self.dir / f"{name}.c", self.dir / name
        src.write_text(text)
        run = subprocess.run(
            ["cc", "-std=gnu11", "-O1", "-w", "-I", str(RUNTIME / "arm-display")]
            + ["-I", str(GLASS), str(src), *more, "-o", str(exe), "-lm"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        return str(exe)

    def draw(
        self,
        page: str = "0",
        px: int = 1,
        blur: float = 0,
        fill: float = 12,
        shares: tuple[float, float, float] = (0, 0, 0),
        limit: float = 1,
        height: int = BAR,
    ) -> bytes:
        words = [px, page, blur, fill, *shares, limit, height]
        return subprocess.run(
            [self.exe, *map(str, words)], capture_output=True, check=True
        ).stdout

    @staticmethod
    def inside(px: int, height: int) -> list[int]:
        """places well inside the glass, away from its rim"""
        rows = range(66 * px, (54 + height) * px, 5)
        return [3 * (y * W * px + x) for y in rows for x in range(64 * px, 336 * px, 3)]

    def test_words_under_a_bar_cannot_be_read(self) -> None:
        def step(got: bytes) -> int:
            rows = (y * W for y in range(68, 114))
            return max(
                abs(got[3 * (r + x + 1)] - got[3 * (r + x)])
                for r in rows
                for x in range(70, 330)
            )

        # a bar without a blur of its own, as iOS 27 has them
        sharp = step(self.draw("1"))
        self.assertGreater(sharp, 100)
        self.assertLess(step(self.draw("1", shares=(0.9, 0, 0))), 0.4 * sharp)
        self.assertLess(step(self.draw("1", shares=(0, 0, 0.9))), 0.15 * sharp)

    def test_each_share_is_mixed_as_apples_glass_mixes_it(self) -> None:
        for px, height in ((1, BAR), (3, BAR), (1, PANEL)):
            plain = self.draw(px=px, blur=2, height=height)
            soft = self.draw(px=px, blur=2, shares=(0, 0, 1), height=height)
            # else every mix of the two would be right
            apart = max(abs(plain[i] - soft[i]) for i in self.inside(px, height))
            self.assertGreater(apart, 40, f"{px} px a point, {height} high")
            for light, dark, norm in (
                (0.8, 0, 0),
                (0, 0.6, 0),
                (0.3, 0.2, 0.5),
                (0.9, 0.6, 0.1),
            ):
                name = f"{px} px a point, {height} high, {light} {dark} {norm}"
                with self.subTest(name):
                    got = self.draw(
                        px=px, blur=2, shares=(light, dark, norm), height=height
                    )
                    both = max(1, light + dark)
                    li, da, off = light / both, dark / both, []
                    for i in self.inside(px, height):
                        c, b = plain[i], soft[i]
                        v = li * max(c, b) + da * min(c, b) + (1 - li - da) * c
                        off.append(abs(got[i] - (v + (b - v) * norm)))
                    # a panel mixes on its grid of two points, so where the two pictures cross a few places are read between them
                    crossed = 0.02 if height == PANEL else 0
                    self.assertLessEqual(sum(o > 2 for o in off) / len(off), crossed)
                    self.assertLess(max(off), 12)

    def test_the_soft_picture_is_as_soft_as_its_own_radius_says(self) -> None:
        # one rule for both radii, and the second is not taken for the first
        soft = self.draw(blur=0, fill=9, shares=(0, 0, 1))
        same = self.draw(blur=9, fill=0)
        off = max(abs(soft[i] - same[i]) for i in self.inside(1, BAR))
        self.assertLess(off, 6)  # it is read at two places, which moves nothing
        self.assertGreater(
            max(abs(soft[i] - self.draw()[i]) for i in self.inside(1, BAR)[:300]), 90
        )

    def test_its_radius_is_in_points_at_every_resolution(self) -> None:
        for height in (BAR, PANEL):
            one = self.draw(fill=9, shares=(0, 0, 1), height=height)
            three = self.draw(px=3, fill=9, shares=(0, 0, 1), height=height)
            y = 60 + height // 2
            off = [
                abs(one[3 * (y * W + x)] - three[3 * ((3 * y + 1) * 3 * W + 3 * x + 1)])
                for x in range(170, 230)
            ]
            self.assertLess(max(off), 14, f"{height} high")

    def test_a_panel_whose_soft_picture_is_the_sharper_one_keeps_its_place(
        self,
    ) -> None:
        # a large blur of its own puts a panel on the coarser grid, and the second picture is asked for without any softness
        got = self.draw("0", blur=20, fill=0, shares=(0, 0, 1), height=PANEL)
        row = 160 * W
        self.assertEqual(
            [got[3 * (row + x)] for x in (100, 180, 220, 300)], [0, 0, 255, 255]
        )

    def test_a_glass_that_says_nothing_of_it_is_drawn_as_before(self) -> None:
        for height in (BAR, PANEL):
            self.assertEqual(
                self.draw("1", blur=4, fill=0, height=height, limit=0),
                self.draw("1", blur=4, fill=30, height=height),
            )

    def test_the_limit_takes_the_brightness_down_and_leaves_the_dark_alone(
        self,
    ) -> None:
        def middle(page: str, limit: float) -> tuple[int, ...]:
            at = 3 * (90 * W + 200)
            return tuple(self.draw(page, limit=limit)[at : at + 3])

        self.assertEqual(middle("ffffff", 0.6), (153,) * 3)
        self.assertEqual(middle("808080", 0.6), (102,) * 3)  # 128 x (1 - 0.4 x 0.5)
        self.assertEqual(middle("000002", 0.6), (0, 0, 2))
        self.assertEqual(middle("ffffff", 1), (255,) * 3)
        # colour: by hand from the shader's formula
        c = [0x40, 0x80, 0xC0]
        y = 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
        left = 1 - 0.4 * y / 255
        want = [left * (y + (1 + 0.3 * (1 - left)) * (v - y)) for v in c]
        for a, b in zip(middle("4080c0", 0.6), want, strict=True):
            self.assertLess(abs(a - b), 1.5)

    def test_what_the_app_says_reaches_the_renderer_however_long_its_line_is(
        self,
    ) -> None:
        text = (GLASS / "glass_ca.c").read_text()

        def cut(start: str, end: str) -> str:
            at = text.index(start)
            return text[at : text.index(end, at)]

        shapes = cut(
            "} else if (line[0] == 'S' && cur", "} else if (line[0] == 'P' && cur) {"
        )
        read = cut(
            "if (line[0] == 'G' && n < gcap) {", "} else if (line[0] == 'H' && cur) {"
        )
        rule = "".join(
            f"#define {n} 0\n" for n in sorted(set(re.findall(r"\bQC_\w+", text)))
        )
        rule += cut("struct fg_build {", "#define SF(o)")
        rule += cut("/* fg-empty-begin", "/* fg-empty-end */").split("*/", 1)[1]
        give = cut("    if (g_mat) {\n        sh.pm = 1;", "    fg_state *st = fg_sl")
        room = re.search(r"^    (char line\[\d+\];) .*\n    int n = 0, nv = 0", text, re.M)
        macro = re.search(r"^#define RD\(.*$", text, re.M)
        assert room and macro
        names = ("math", "stdio", "stdlib", "string")
        heads = '#include "glass_cpu.h"\n' + "".join(
            f"#include <{h}.h>\n" for h in names
        )
        wires = WIRES % (room[1], read.replace(shapes, ""), give)
        exe = self.build("wires", f"{heads}{macro[0]}\n{rule}{wires}")
        told = self.told()
        hint = self.dir / "hint"
        for words, want in (
            (
                "".join(
                    f" {k}={i + 1}.2345e-05" for i, k in enumerate(told[: -len(KEYS)])
                )
                + " BlurFillBlurRadius=20 BlurFillLightenOpacity=0.8"
                " BlurFillDarkenOpacity=0.1 BlurFillNormalOpacity=0.3"
                " FaceColorMatrixMaxLumaSDR=0.7 RingShadowOpacity=0.2"
                " RingShadowBlurRadius=1.5 RingShadowStrokeWidth=2"
                " RingShadowOffset=0.5 RingShadowMask=0.25",
                "20 0.8 0.1 0.3 0.7 0.2 1.5 2 0.5 0.25".split(),
            ),
            (" BlurRadius=4", "0 0 0 0 1 0 0 0 0 1".split()),
        ):
            hint.write_text(f"G 8 414 386 451 0.5 1 0\nP{words} src=uikit\n")
            got = subprocess.run(
                [exe, str(hint)], capture_output=True, text=True, check=True
            )
            self.assertEqual(got.stdout.split(), want)

    def told(self) -> list[str]:
        """the inputs that the app's side asks its filter for, iOS 27's last"""
        text = (RUNTIME / "linux-ui-observer/glass/glass_hint.m").read_text()
        at = text.index("static NSArray *gh_material_keys(void) {")
        body = text[at : text.index("\n}\n", at)]
        first, later = body.split("majorVersion >= 27)")
        self.assertEqual(re.findall(r'@"input(\w+)"', later), list(KEYS))
        before = re.findall(r'@"input(\w+)"', first)
        self.assertFalse(set(before) & set(KEYS))  # iOS 26.5 is asked as before
        return before + list(KEYS)


if __name__ == "__main__":
    unittest.main()
