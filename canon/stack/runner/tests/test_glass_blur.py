"""How soft a glass is (runtime/arm-display/glass/glass_cpu.c fg_blur_level): Core Animation's rule, not one Gaussian. The backdrop it captured is
halved level by level, a pixel reads between two levels, and the radius goes from whole in the middle of the shape to half at its edge. Until 12-25
every glass took 3 to 4 times its BlurRadius over its whole face, so a permission alert was fog where Apple's shows what is behind it.
Host build of glass_cpu.c. A page that is black on one side and white on the other goes under a glass whose face changes no colour, so its rows are
the blur's own step; its width is compared with the rule worked out here from the 13 taps and the halvings."""
import math
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[3] / 'runtime'
GLASS = RUNTIME / 'arm-display/glass'
PROGRAM = r'''
#include "glass_cpu.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
/* driver PX W H, x y w h radius of the panel in points, BlurRadius, cell, bo0 bo1 bd0 bd1: a white page, black left of its middle; the red channel of the
 * finished picture on stdout. The face is the identity (black 0, white 1, no fill), without lens and shadow of its own. */
int main(int argc, char **argv) {
    float v[16]; for (int i = 1; i < argc && i < 16; i++) v[i] = atof(argv[i]);
    int k = (int)v[1], W = (int)v[2] * k, H = (int)v[3] * k; if (argc != 14) return 2;
    fg_shape s; memset(&s, 0, sizeof(s)); s.n = 1; s.x[0] = v[4]; s.y[0] = v[5]; s.w[0] = v[6]; s.h[0] = v[7]; s.hh = 44;
    for (int c = 0; c < 4; c++) s.cr[0][c] = v[8];
    s.pm = 1; s.pm_white = 1; s.pm_sat = 1; s.pm_blur = v[9]; s.pm_cell = v[10]; s.pm_bo0 = v[11]; s.pm_bo1 = v[12]; s.pm_bd0 = v[13]; s.pm_bd1 = -1;
    fg_tuning t; fg_default_tuning(&t);
    uint8_t *img = malloc((size_t)W * H * 4);
    for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) for (int c = 0; c < 4; c++) img[((size_t)y * W + x) * 4 + c] = c == 3 || x >= W / 2 ? 255 : 0;
    fg_state st; memset(&st, 0, sizeof(st)); st.used = 1; st.L_cur = st.L_target = 0.5f; st.last_luma_ns = 1; st.last_ease_ns = 1;
    fg_stats stats;
    fg_pxpt = k;
    fg_render(img, (ptrdiff_t)W * 4, 0, 0, W, H, &s, &t, &st, 2, &stats);
    for (int i = 0; i < W * H; i++) putchar(img[i * 4]);
    return 0;
}
'''
W, H = 400, 320
# the reader of the app's hint lines and what the renderer hands on, cut out of glass_ca.c
WIRES = r'''
static int pad; static int fl_screen_is_pad(void) { return pad; }
static fg_hint fg_hints[4];
/* wires PAD FILE: the hint lines of one glass; the scale of its capture on the screen and the blur's ramp, as fg_render gets them */
int main(int argc, char **argv) {
    char line[4096]; fg_hint *cur = NULL; int n = 0; const int gcap = 4; pad = atoi(argv[1]); FILE *f = fopen(argv[2], "r"); if (argc != 3 || !f) return 2;
    while (fgets(line, sizeof(line), f)) {
        %s}
    }
    const fg_mat *g_mat = &fg_hints[0].mat; fg_shape sh; memset(&sh, 0, sizeof(sh));
    %s
    printf("%%g %%g %%g %%g %%g\n", sh.pm_cell, sh.pm_bo0, sh.pm_bo1, sh.pm_bd0, sh.pm_bd1);
    return 0;
}
'''

# the rule: 13 taps a level (the centre, one and two texels along an axis, one along both), after a 2x2 average, read bilinearly
TAPS = 0.10546875, 0.0902099609375, 0.05633544921875, 0.07708740234375


def level_variance(i):
    """along an axis, in texels of the capture, of what a read of level i holds: every halving adds an average and the taps on its own grid"""
    taps = 2 * TAPS[1] + 8 * TAPS[2] + 4 * TAPS[3]
    v = 1 / 12   # a texel of the capture is itself an average
    for level in range(1, i + 1):
        coarse, fine = 4 ** level, 4 ** (level - 1)
        v += fine / 4 + taps * coarse
    return v + 4 ** i / 6   # the bilinear read, over all places between two texels


def rule(radius, cell, opacity=1.0):
    """the width (standard deviation, points) for a BlurRadius, cell texels a point in the capture"""
    r = 1.6 * radius * opacity * cell
    level = math.log2(r if r >= 2 else 1 + r / 2)
    i = int(level)
    return math.sqrt(level_variance(i) + (level_variance(i + 1) - level_variance(i)) * (level - i)) / cell


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
@unittest.skipUnless((GLASS / 'glass_cpu.c').is_file(), 'runtime sources are outside this copy')
class GlassBlurTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.dir.cleanup)
        src, cls.exe = Path(cls.dir.name) / 'driver.c', Path(cls.dir.name) / 'driver'
        src.write_text(PROGRAM)
        build = subprocess.run(['cc', '-std=gnu11', '-O2', '-w', '-I', str(RUNTIME / 'arm-display'), '-I', str(GLASS), str(src), str(GLASS / 'glass_cpu.c'),
                                '-o', str(cls.exe), '-lm'], capture_output=True, text=True)
        if build.returncode:
            raise AssertionError(build.stderr)

    def widths(self, radius, *, px=1, panel=(20, 60, 360, 200, 24), cell=0, ramp=(0, 0, 0)):
        """the blur's width in points on every row of the picture, from the step's own rise"""
        run = subprocess.run([str(self.exe), *map(str, (px, W, H, *panel, radius, cell, *ramp))], capture_output=True, timeout=120, check=True)
        self.assertEqual(len(run.stdout), W * H * px * px)

        def width(y):
            row = run.stdout[y * W * px:(y + 1) * W * px]
            rise = [(x, row[x + 1] - row[x]) for x in range(60 * px, 340 * px)]
            n = sum(d for _, d in rise)
            mean = sum(x * d for x, d in rise) / n
            return math.sqrt(sum((x - mean) ** 2 * d for x, d in rise) / n) / px
        return width

    def near(self, got, want, part=0.12):
        self.assertLess(abs(got / want - 1), part, f'{got:.2f} pt, the rule says {want:.2f}')

    def test_a_panel_is_as_soft_as_apples_in_its_middle_and_half_the_radius_at_its_edge(self):
        for radius in (4, 3.81, 2.667):   # a sheet, a permission alert, a context menu
            for px in (1, 3):
                with self.subTest(radius=radius, px=px):
                    width = self.widths(radius, px=px)
                    self.near(width(160 * px), rule(radius, 0.75))
                    self.near(width(61 * px + 1), rule(radius, 0.75, 0.5), 0.2)
                    self.assertGreater(width(160 * px), 1.5 * width(61 * px + 1))

    def test_bars_and_buttons_follow_the_same_rule(self):
        for radius, h in ((1.667, 62), (1.333, 44)):
            for px in (1, 3):
                with self.subTest(radius=radius, px=px):
                    self.near(self.widths(radius, px=px, panel=(20, 60, 360, h, h / 2))((60 + h // 2) * px), rule(radius, 0.75), 0.15)

    def test_a_radius_of_nothing_leaves_what_the_capture_holds(self):
        self.assertLess(self.widths(0, px=3)(160 * 3), 1.3)

    def test_the_apps_own_ramp_and_the_scale_of_its_capture_count(self):
        whole = self.widths(4, ramp=(1, 1, -100))
        self.near(whole(62), whole(160), 0.1)
        self.near(self.widths(4, ramp=(0.5, 0.5, -100))(160), rule(4, 0.75, 0.5))
        for px in (1, 3):   # half way between 1 pt and 10 pt inside
            self.near(self.widths(4, px=px, ramp=(1, 0.5, -10))(int(65.5 * px)), rule(4, 0.75, 0.75))
        for cell in (0.75, 1.5, 3):   # a small radius: what the capture itself has lost counts
            self.near(self.widths(1, px=3, cell=cell)(480), rule(1, cell))

    def test_what_the_app_says_of_its_capture_and_its_ramp_reaches_the_blur(self):
        text = (GLASS / 'glass_ca.c').read_text()

        def cut(start, end):
            at = text.index(start)
            return text[at:text.index(end, at)]
        shapes = cut("} else if (line[0] == 'S' && cur", "} else if (line[0] == 'P' && cur) {")
        read = cut("if (line[0] == 'G' && n < gcap) {", "} else if (line[0] == 'H' && cur) {").replace(shapes, '')
        rule = ''.join(f'#define {n} 0\n' for n in sorted(set(re.findall(r'\bQC_\w+', text)))) + cut('struct fg_build {', '#define SF(o)')
        rule += cut('/* fg-empty-begin', '/* fg-empty-end */').split('*/', 1)[1]
        heads = ''.join(f'#include {h}\n' for h in ('"glass_cpu.h"', '<math.h>', '<stdio.h>', '<stdlib.h>', '<string.h>'))
        give = cut('    if (g_mat) {\n        sh.pm = 1;', '    fg_state *st = fg_slot_for(')
        source, exe = Path(self.dir.name) / 'wires.c', Path(self.dir.name) / 'wires'
        source.write_text(heads + re.search(r'^#define RD\(.*$', text, re.M)[0] + '\n' + rule + WIRES % (read, give))
        build = subprocess.run(['cc', '-std=gnu11', '-O1', '-w', '-I', str(GLASS), str(source), '-o', str(exe), '-lm'], capture_output=True, text=True)
        self.assertEqual(build.returncode, 0, build.stderr)
        told = 'P BlurRadius=4 BlurOpacity0=1 BlurOpacity1=0.5 BlurDistance0=-40 BlurDistance1=-1 src=uikit\n'
        for pad, scale, cell in ((0, '0.250', '0.75'), (0, '0.500', '1.5'), (1, '0.500', '1'), (0, '1.000', '3'), (0, '0.000', '0')):
            with self.subTest(pad=pad, scale=scale):
                lines = Path(self.dir.name) / 'hint'
                lines.write_text(f'G 8 414 386 451 {scale} 1 0\n' + told)
                got = subprocess.run([str(exe), str(pad), str(lines)], capture_output=True, text=True, check=True).stdout
                self.assertEqual(got.split(), [cell, '1', '0.5', '-40', '-1'])

    def test_the_app_side_tells_the_scale_the_app_gave_and_not_the_one_we_lifted_it_to(self):
        text = (RUNTIME / 'linux-ui-observer/glass/glass_hint.m').read_text()
        lift = text[text.index('static void gh_lift_scale(CALayer *b, double scale) {'):]
        lift = lift[:lift.index('\n}\n')]
        self.assertLess(lift.index('[b setValue:@(1.0) forKey:@"scale"];'), lift.index('objc_setAssociatedObject(b, &gh_scale_key, @(scale),'))
        self.assertIn('q.size.height, gh_own_scale(b, scale), n, gh_tint(b)', text)

    def test_the_picture_under_the_glass_ends_at_its_edge(self):
        width = self.widths(4)
        self.assertLess(width(20), 0.6)   # beside the panel the page is as it was

    def test_the_system_alerts_own_blur_is_as_wide_as_the_rule_makes_its_platter(self):
        # system_alert.m draws the permission alert with one Gaussian (Core Animation's gaussianBlur, whose radius is its width)
        text = (RUNTIME / 'arm-display/system_alert.m').read_text()
        self.assertEqual(len(re.findall(r'"gaussianBlur", @\{@"inputRadius": @\(SA_BLUR_PT\),', text)), 1)
        radius = float(re.search(r'^#define SA_BLUR_PT ([0-9.]+)$', text, re.M).group(1))
        width = self.widths(3.81, panel=(40, 53, 320, 214, 34), ramp=(1, 0.5, -107))   # Apple's platter, its ramp from the middle to the edge, row by row
        rows = [width(y) for y in range(58, 262)]   # from 5 pt inside: the rim is no blur
        self.near(radius, sum(rows) / len(rows))


if __name__ == '__main__':
    unittest.main()
