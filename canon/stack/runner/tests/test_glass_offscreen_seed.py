"""A glass sheet or keyboard sliding past a screen edge keeps the page behind it.

glass_ca.c seeds an output that holds nothing under the glass from the backdrop capture, and asked at the glass's centre. Once the
centre was off the frame, the frame counted as an empty intermediate and the capture was copied over it, clear pixels included: a
full-width black block (MEASURED on sealed 4.38.39, .44 and .45: Bluesky's hosting-provider sheet dragged closed). It now asks at the
centre of the part of the glass that is on the output.
Host build of the real functions, cut out of glass_ca.c, with fake QuartzCore surfaces. No Apple frameworks or Darling."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GLASS = HERE.parents[3] / 'runtime/arm-display/glass'
BEGIN = 'typedef struct { uint8_t *px; long st; int x0, y0, w, h; } fg_dst;'
END = '/* backdrop scale k < 1 (fallback when'
HEAD = r'''
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "native_space.h"
'''
MAIN = r'''
enum { W = 40, H = 80, N = W * H };
static uint8_t page[N * 4], inter[N * 4], cap[N * 4];
static void put(uint8_t *o, size_t at, const void *v, size_t n) { memcpy(o + at, v, n); }
static void fill(uint8_t *p, uint8_t c, uint8_t a) { for (int i = 0; i < N; i++) { memset(p + i * 4, c, 3); p[i * 4 + 3] = a; } }
/* seed x0 y0 x1 y1 SURFACE CAPTURE: the glass's edges; SURFACE frame (the opaque page, 200), empty or held (a 90-grey intermediate
 * pushed on top of it); CAPTURE clear or grey (60). Prints the function's result, seeded, and the output's value and alpha.
 * axis a b o n: fg_seed_axis at 1 px per point.
 * asked x0 y0 x1 y1 SCALE OX OY: the pixel fg_glass_dest reads on an intermediate at OX,OY: the one whose alpha alone makes it held. */
int main(int argc, char **argv) {
    if (!strcmp(argv[1], "axis")) { printf("%d\n", fg_seed_axis(atof(argv[2]), atof(argv[3]), 1.f, atoi(argv[4]), atoi(argv[5]))); return 0; }
    float u[4]; for (int i = 0; i < 4; i++) u[i] = atof(argv[2 + i]);
    int asked = !strcmp(argv[1], "asked"), ox = asked ? atoi(argv[7]) : 0, oy = asked ? atoi(argv[8]) : 0;
    uint8_t ctx[0xb00] = {0}, s0[0x100] = {0}, o[0x100] = {0};
    long st = W * 4; int w = W, h = H; uint8_t *p = page, *q = inter, *c = cap, *op = o;
    fill(page, 200, 255);
    if (!strcmp(argv[6], "held")) fill(inter, 90, 255);
    if (!strcmp(argv[7], "grey")) fill(cap, 60, 255);
    put(ctx, 0x9e0, &p, 8); put(ctx, 0x9f0, &st, 8); put(ctx, 0xa10, &w, 4); put(ctx, 0xa14, &h, 4);
    put(s0, 0xa0, &c, 8); put(s0, 0x98, &st, 8); put(s0, 0x28, &w, 4); put(s0, 0x2c, &h, 4);
    if (strcmp(argv[6], "frame")) {
        put(o, 0x30, &ox, 4); put(o, 0x34, &oy, 4);
        put(o, 0xa0, &q, 8); put(o, 0x98, &st, 8); put(o, 0x38, &w, 4); put(o, 0x3c, &h, 4); put(ctx, 0x2b0, &op, 8);
    }
    if (asked) {
        for (int i = 0; i < N; i++) {
            fg_dst d; int seeded = -1; memset(inter, 0, sizeof(inter)); inter[i * 4 + 3] = 255;
            fg_glass_dest(ctx, s0, &d, &seeded, u, atof(argv[6]));
            if (!seeded) { printf("%d %d\n", i % W + ox, i / W + oy); return 0; }
        }
        return 4;
    }
    fg_dst d; int seeded = -1, dk = fg_glass_dest(ctx, s0, &d, &seeded, u, 1.f);
    for (int i = 1; i < N; i++) if (memcmp(d.px, d.px + i * 4, 4)) return 3;   /* every case leaves one flat colour */
    printf("%d %d %d %d\n", dk, seeded, d.px[0], d.px[3]);
    return 0;
}
'''
INSIDE = (5, 30, 35, 70)
PAST_AN_EDGE = {'bottom': (0, 60, 40, 140), 'top': (0, -60, 40, 20), 'left': (-60, 10, 15, 70), 'right': (25, 10, 100, 70)}
OFF = {'below': (0, 80, 40, 160), 'above': (0, -80, 40, 0), 'left of': (-40, 0, 0, 80), 'right of': (40, 0, 80, 80)}


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
@unittest.skipUnless((GLASS / 'glass_ca.c').is_file(), 'runtime sources are outside this copy')
class OffscreenSeedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (GLASS / 'glass_ca.c').read_text()
        rd = next(line for line in source.splitlines() if line.startswith('#define RD('))
        functions = source[source.index(BEGIN):source.index(END)]
        cls.dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.dir.cleanup)
        src = Path(cls.dir.name) / 'driver.c'
        cls.exe = src.with_suffix('')
        src.write_text(HEAD + rd + '\n' + functions + MAIN)
        build = subprocess.run(['cc', '-std=gnu11', '-O1', '-w', '-I', str(GLASS), str(src), '-o', str(cls.exe), '-lm'], capture_output=True, text=True)
        if build.returncode:
            raise AssertionError(build.stderr)

    def run_driver(self, *args):
        out = subprocess.run([str(self.exe), *map(str, args)], capture_output=True, text=True, check=True)
        return [int(v) for v in out.stdout.split()]

    def check(self, glasses, rest, expected):
        for name, glass in glasses.items():
            with self.subTest(glass=name, surfaces=rest):
                self.assertEqual(self.run_driver('seed', *glass, *rest), expected)

    def test_the_frame_keeps_its_page(self):
        for capture in ('clear', 'grey'):
            self.check({'inside': INSIDE, **PAST_AN_EDGE, **OFF}, ('frame', capture), [2, 0, 200, 255])

    def test_an_intermediate_that_holds_content_is_kept(self):
        self.check({'inside': INSIDE, **PAST_AN_EDGE, **OFF}, ('held', 'clear'), [1, 0, 90, 255])

    def test_an_empty_intermediate_takes_the_capture(self):
        self.check({'inside': INSIDE, **PAST_AN_EDGE}, ('empty', 'grey'), [1, 1, 60, 255])

    def test_an_empty_intermediate_with_a_clear_capture_takes_the_page_below(self):
        self.check({'inside': INSIDE, **PAST_AN_EDGE}, ('empty', 'clear'), [1, 3, 200, 255])

    def test_a_glass_off_the_intermediate_seeds_nothing(self):
        self.check(OFF, ('empty', 'grey'), [1, 0, 0, 0])

    def test_the_asked_pixel_is_under_the_glass_and_clear_of_the_corners(self):
        """A 402x874 screen: a medium sheet (inset 8) and the keyboard, from rest until one row is left."""
        for left, right, height in ((8, 394, 440), (0, 402, 336)):
            self.assertEqual(self.run_driver('axis', left, right, 0, 402), [201])   # the middle column: never a display corner
            for top in (874 - height, 700, 800, 872, 873):
                y = self.run_driver('axis', top, top + height, 0, 874)[0]
                self.assertTrue(top <= y < 874, (top, y))
        self.assertEqual(self.run_driver('axis', 874, 1210, 0, 874), [0])

    def test_a_glass_wholly_on_the_output_is_asked_at_its_centre(self):
        self.assertEqual(self.run_driver('axis', 100, 301, 0, 874), [200])   # lrintf(200.5), as before

    def test_the_asked_pixel_is_in_the_outputs_own_space(self):
        """Pixels, not points, and from the output's origin: a 40x80 px output holding a piece of the glass, at 1 and 3 px per point."""
        for case, pixel in (((5, 60, 35, 140, 1, 0, 0), [20, 70]), ((2, 20, 10, 60, 3, 0, 0), [18, 70]),
                            ((110, 560, 130, 700, 1, 100, 500), [120, 570]), ((-60, 210, 115, 250, 1, 100, 200), [108, 230]),
                            ((40, 180, 42, 220, 3, 100, 500), [123, 560])):
            with self.subTest(case=case):
                self.assertEqual(self.run_driver('asked', *case), pixel)


if __name__ == '__main__':
    unittest.main()
