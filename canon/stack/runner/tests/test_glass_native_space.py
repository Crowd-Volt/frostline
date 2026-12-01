"""glass-artifact (11-23): runtime/arm-display/glass/native_space.h, the pixel space a native render's glass pass is drawn in,
compiled and driven on the host (cc). The regression: a 0.5 backdrop at N = 2 (input 1 px per point) handed the 2x root surface
was treated as an ordinary 1x pass, so the glass landed at half its position (DJ's tray sheet, Ice Cubes' Add Account sheet).
No Apple frameworks or Darling."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISPLAY = HERE.parents[3] / 'runtime/arm-display'   # in the repository; a buildkit-only copy has no runtime sources

# (in px per point, N, native off, output w, output h, expected); screen 402x874 points
CASES = [
    # 1x frames: never decided here
    (1.0, 1, 0, 402, 874, 'INPUT'), (0.5, 1, 0, 402, 874, 'INPUT'), (0.25, 1, 0, 409, 876, 'INPUT'),
    # native, input below 1 px per point: glass_ca.c's subscale rule decides
    (0.5, 2, 0, 804, 1748, 'INPUT'), (0.75, 3, 0, 1206, 2622, 'INPUT'),
    # a lifted backdrop: input and output both at N
    (2.0, 2, 0, 804, 1748, 'INPUT'), (3.0, 3, 0, 1206, 2622, 'INPUT'),
    # lab 2 t134: 0.5 at N = 3 with the 3x root = the render's space (unchanged)
    (1.5, 3, 0, 1206, 2622, 'RENDER'), (1.5, 3, 0, 603, 1311, 'INPUT'),
    # the bug: 0.5 at N = 2 with the 2x root (was drawn as a 1x pass at half its position)
    (1.0, 2, 0, 804, 1748, 'RENDER'), (1.0, 2, 0, 810, 1752, 'RENDER'),
    # same with native glass off (FROSTLINE_GLASS_NATIVE=0): left plain, never drawn at half its position
    (1.0, 2, 1, 804, 1748, 'SKIP'),
    # 1/3 at N = 3 (input 1 px per point) with the 3x root
    (1.0, 3, 0, 1206, 2622, 'RENDER'),
    # input 1 px per point with an output in that space (a capture at 1 px per point): drawn there, as before
    (1.0, 2, 0, 402, 874, 'INPUT'), (1.0, 2, 0, 120, 60, 'INPUT'), (1.0, 2, 0, 409, 876, 'INPUT'),
    # an output bigger than the render: not drawn
    (1.0, 2, 0, 2000, 1748, 'SKIP'),
]

# (capture x, y, w, h, output x, y, w, h, own): which blur outputs the native render may redraw from the capture
BLUR_OUTPUTS = [
    (11, 128, 280, 74, 12, 129, 278, 72, 1),     # SwiftRadio's card backdrop at 3x: 1 px in on every edge
    (0, 0, 282, 162, 0, 0, 282, 162, 1),         # exactly the capture
    (0, 0, 280, 74, 0, 0, 1206, 2622, 0),        # a layer filter drawing onto the page's own surface: left to CA
    (11, 128, 280, 74, 0, 0, 402, 874, 0),
    (11, 128, 280, 74, 14, 131, 274, 68, 0),     # 3 px in
    (11, 128, 280, 74, 10, 128, 280, 74, 0),     # reaches outside the capture
    (0, 0, 2, 2, 1, 1, 0, 0, 0),                 # empty
]

BLUR_PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include "glass/native_space.h"
int main(int argc, char **argv) {
    for (int i = 1; i + 7 < argc; i += 8) {
        int v[8];
        for (int k = 0; k < 8; k++) v[k] = atoi(argv[i + k]);
        printf("%d\n", fg_own_blur_output(v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7]));
    }
    return 0;
}
'''

# r14: which output surfaces already hold the page under a native blur's rect (Damus 06-eula's black page)
HELD_PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "glass/native_space.h"
/* a W x H BGRA surface: every pixel `a` alpha, rgb 0 */
static unsigned char *surf(int w, int h, int a) {
    unsigned char *p = calloc((size_t)w * h, 4);
    for (long i = 0; i < (long)w * h; i++) p[i * 4 + 3] = (unsigned char)a;
    return p;
}
int main(void) {
    int w = 1208, h = 2625;                       /* the capture, 1 px outside the screen at 3x */
    unsigned char *cap = surf(w, h, 0);           /* the layer's own content: blobs over a transparent layer */
    for (int y = 900; y < 1700; y++) for (int x = 200; x < 1000; x++) cap[((long)y * w + x) * 4 + 3] = 255;
    unsigned char *page = surf(1206, 2622, 255);  /* the output holds the opaque page */
    unsigned char *none = surf(1206, 2622, 0);    /* a fresh intermediate */
    unsigned char *own = calloc((size_t)1206 * 2622, 4);   /* an intermediate that holds this filter's earlier result */
    for (int y = 0; y < 2622; y++) memcpy(own + (long)y * 1206 * 4, cap + ((long)(y + 1) * w + 1) * 4, 1206 * 4);
    printf("%d\n", fg_dest_holds_page(page, 1206 * 4, 0, 0, 1206, 2622, cap, (long)w * 4, -1, -1, w, h));
    printf("%d\n", fg_dest_holds_page(none, 1206 * 4, 0, 0, 1206, 2622, cap, (long)w * 4, -1, -1, w, h));
    printf("%d\n", fg_dest_holds_page(own, 1206 * 4, 0, 0, 1206, 2622, cap, (long)w * 4, -1, -1, w, h));
    /* a backdrop capture of an opaque page into an output that holds that page: the same pixels, not "more" */
    unsigned char *opaque = surf(w, h, 255);
    printf("%d\n", fg_dest_holds_page(page, 1206 * 4, 0, 0, 1206, 2622, opaque, (long)w * 4, -1, -1, w, h));
    /* a translucent full-screen layer (an overlay at alpha 0.8) over the page: no pixel rule fires, the output's size does */
    unsigned char *veil = surf(w, h, 205);
    printf("%d\n", fg_dest_holds_page(page, 1206 * 4, 0, 0, 1206, 2622, veil, (long)w * 4, -1, -1, w, h));
    printf("%d %d %d %d\n", fg_output_is_page(1206, 2622, 1206, 2622), fg_output_is_page(1206, 1311, 1206, 2622),
           fg_output_is_page(278 * 3, 72 * 3, 1206, 2622), fg_output_is_page(278, 72, 0, 0));
    free(cap); free(page); free(none); free(own); free(opaque); free(veil);
    return 0;
}
'''

PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include "glass/native_space.h"
int main(int argc, char **argv) {
    for (int i = 1; i + 4 < argc; i += 5) {
        int r = fg_native_space((float)atof(argv[i]), atoi(argv[i + 1]), atoi(argv[i + 2]), atoi(argv[i + 3]), atoi(argv[i + 4]), 402, 874);
        printf("%s\n", r == FG_SPACE_INPUT ? "INPUT" : r == FG_SPACE_RENDER ? "RENDER" : r == FG_SPACE_SKIP ? "SKIP" : "?");
    }
    return 0;
}
'''


class NativeSpaceTest(unittest.TestCase):
    def drive(self, program, argv):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 't.c'; exe = Path(d) / 't'
            src.write_text(program)
            build = subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-g', '-fsanitize=address,undefined',
                                    '-fno-sanitize-recover=all', '-I', str(DISPLAY), str(src), '-o', str(exe)],
                                   capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe), *argv], capture_output=True, text=True, timeout=60, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            return run.stdout.split()

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    @unittest.skipUnless((DISPLAY / 'glass/native_space.h').is_file(), 'runtime sources are outside this copy')
    def test_native_render_output_space(self):
        got = self.drive(PROGRAM, [str(v) for case in CASES for v in case[:5]])
        self.assertEqual(len(got), len(CASES))
        for case, g in zip(CASES, got):
            with self.subTest(case=case[:5]):
                self.assertEqual(g, case[5])

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    @unittest.skipUnless((DISPLAY / 'glass/native_space.h').is_file(), 'runtime sources are outside this copy')
    def test_only_a_blur_output_of_its_own_is_redrawn(self):
        got = self.drive(BLUR_PROGRAM, [str(v) for case in BLUR_OUTPUTS for v in case[:8]])
        self.assertEqual([int(g) for g in got], [case[8] for case in BLUR_OUTPUTS])

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    @unittest.skipUnless((DISPLAY / 'glass/native_space.h').is_file(), 'runtime sources are outside this copy')
    def test_a_blur_over_the_page_is_not_redrawn_from_its_capture(self):
        got = [int(g) for g in self.drive(HELD_PROGRAM, [])]
        # the layer filter onto the page: held; a fresh intermediate, the filter's own earlier result, an opaque backdrop: not; a
        # translucent veil escapes the pixel rule (0), so the size rule: a screen-sized output is the page (1), one of exactly half the screen
        # is not (0: the rule is more than half), nor is a card's (0), and with no destination size nothing is (0)
        self.assertEqual(got, [1, 0, 0, 0, 0, 1, 0, 0, 0])


if __name__ == '__main__':
    unittest.main()
