"""parityfix r15 (12-01): glass_cpu.c fg_shape.cap, the group's backdrop layer rect. The glass samples only inside it: the capture
region's margin past the rect (a black band above Moonlight's landscape navigation bar) took part in the rim's refraction and
darkened the capsule's top edge by a 7 px ramp the Mac does not draw. Taps past the rect read it mirrored at its edge (glass-2). Since
glass-3 the inner lens samples inward (the Mac's), so only the rim's and the outer lens's outward taps and the blur reach the margin.
Host build of glass_cpu.c with a small driver."""
import shutil
import struct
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
/* driver CAP_ON=0|1: a W x H RGBA image on stdin, one capsule (x,y,w,h), optional backdrop rect; the image on stdout */
int main(int argc, char **argv) {
    int W = atoi(argv[1]), H = atoi(argv[2]);
    fg_shape s; memset(&s, 0, sizeof(s)); s.saturation = 1; s.fill_alpha = 1; s.n = 1; s.hh = 20;
    s.x[0] = atof(argv[3]); s.y[0] = atof(argv[4]); s.w[0] = atof(argv[5]); s.h[0] = atof(argv[6]);
    if (argc > 10) { s.cap = 1; s.capx = atof(argv[7]); s.capy = atof(argv[8]); s.capw = atof(argv[9]); s.caph = atof(argv[10]); }
    fg_tuning t; fg_default_tuning(&t);
    uint8_t *img = malloc((size_t)W * H * 4);
    if (fread(img, 1, (size_t)W * H * 4, stdin) != (size_t)W * H * 4) return 2;
    fg_state st; memset(&st, 0, sizeof(st)); st.used = 1; st.L_cur = st.L_target = 0.7f; st.last_luma_ns = 1; st.last_ease_ns = 1;
    fg_stats stats;
    fg_render(img, (ptrdiff_t)W * 4, 0, 0, W, H, &s, &t, &st, 2, &stats);
    fwrite(img, 1, (size_t)W * H * 4, stdout);
    return 0;
}
'''
W, H = 160, 100
BAND = 20            # rows 0..19 black, the page below is light
SHAPE = (20, 20, 120, 44)   # a capsule whose top edge is the band's lower edge


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
@unittest.skipUnless((GLASS / 'glass_cpu.c').is_file(), 'runtime sources are outside this copy')
class CaptureRectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        d = Path(cls.dir.name)
        cls.exe = d / 'driver'
        src = d / 'driver.c'
        src.write_text(PROGRAM)
        build = subprocess.run(['cc', '-std=gnu11', '-O1', '-w', '-I', str(RUNTIME / 'arm-display'), '-I', str(GLASS), str(src), str(GLASS / 'glass_cpu.c'),
                                '-o', str(cls.exe), '-lm'], capture_output=True, text=True)
        if build.returncode:
            raise AssertionError(build.stderr)
        rows = [bytes([0, 0, 0, 255]) * W if y < BAND else bytes([200, 200, 200, 255]) * W for y in range(H)]
        cls.img = d / 'in.rgba'
        cls.img.write_bytes(b''.join(rows))

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def render(self, *cap, image=None):
        run = subprocess.run([str(self.exe), str(W), str(H), *map(str, SHAPE), *map(str, cap)], input=image or self.img.read_bytes(),
                             capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        data = run.stdout
        return lambda x, y: data[(y * W + x) * 4]   # the red channel

    def test_the_top_rows_carry_no_ramp_from_the_band_and_the_band_is_untouched(self):
        plain = self.render()
        capped = self.render(20, 20, 120, 44)
        x = 80
        # the reported 7 px ramp: the capsule's top rows took the band's black. glass-3: the inner lens samples inward, so neither
        # render reads the band there any more; the rows below the edge are the capsule's interior in both
        for y in range(BAND + 2, BAND + 7):
            # one level: without the rect the blur's own wide taps (glass_cpu.c fg_halve) do reach the band, as anything beside a glass does
            self.assertLessEqual(abs(plain(x, y) - plain(x, BAND + 12)), 1, (y, plain(x, y)))
            self.assertEqual(capped(x, y), capped(x, BAND + 12), (y, capped(x, y)))
        # the band above the rect is the capture as it was in both
        for y in range(0, BAND - 6):
            self.assertEqual(plain(x, y), 0)
            self.assertEqual(capped(x, y), 0)

    def test_taps_past_the_rect_read_it_mirrored_not_its_edge_row(self):
        # glass-2 (Backyard Birds): the rect's top 2 rows are white page, the card below them is dark. The Mac's tab bar shows the
        # card mirrored at the edge; reading the edge row drew a flat white band over the capsule's top rows.
        rows = [bytes([0, 0, 0, 255]) * W if y < BAND else bytes([250, 250, 250, 255]) * W if y < BAND + 2 else bytes([60, 60, 60, 255]) * W
                for y in range(H)]
        px = self.render(20, 20, 120, 44, image=b''.join(rows))
        x = 80
        top = [px(x, y) for y in range(BAND + 3, BAND + 6)]
        self.assertTrue(all(v < 150 for v in top), top)

    def test_a_rect_holding_the_whole_region_changes_nothing(self):
        plain = self.render()
        wide = self.render(0, 0, 160, 100)
        for y in range(H):
            for x in range(0, W, 7):
                self.assertEqual(plain(x, y), wide(x, y), (x, y))


if __name__ == '__main__':
    unittest.main()
