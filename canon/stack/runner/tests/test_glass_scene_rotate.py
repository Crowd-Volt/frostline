"""parityfix r7 (11-27): runtime/linux-ui-observer/glass/scene_rotate.h, the turn the glass hints of a rotated scene take so
DisplayHost can match them to its panel-space capture boxes, compiled and driven on the host (cc) against the compositor's own
point map (runtime/arm-display/screen_geometry.h fl_scene_to_display). The regression: every landscape app's glass was drawn
as one capsule over the whole capture box (Moonlight's navigation bar: one capsule over its title, the Mac has two)."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[3] / 'runtime'   # in the repository; a buildkit-only copy has no runtime sources
GLASS = RUNTIME / 'linux-ui-observer/glass'

PROGRAM = r'''
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "screen_geometry.h"
#include "scene_rotate.h"
static void box(int o, double x, double y, double w, double h) {
    /* the compositor's map of two opposite corners, as a rect */
    double ax = x, ay = y, bx = x + w, by = y + h;
    fl_scene_to_display(o, &ax, &ay);
    fl_scene_to_display(o, &bx, &by);
    printf("%g %g %g %g\n", fmin(ax, bx), fmin(ay, by), fabs(ax - bx), fabs(ay - by));
}
int main(int argc, char **argv) {
    if (argc < 3) return 2;
    if (!strcmp(argv[1], "hosted")) { printf("%d\n", gh_window_panel_hosted(atof(argv[2]))); return 0; }
    if (!strcmp(argv[1], "turn")) { printf("%d\n", gh_panel_turn(atol(argv[2]), atof(argv[3]), atof(argv[4]))); return 0; }
    int o = atoi(argv[2]);
    if (!strcmp(argv[1], "rect") || !strcmp(argv[1], "compositor")) {
        double x = atof(argv[3]), y = atof(argv[4]), w = atof(argv[5]), h = atof(argv[6]);
        if (argv[1][0] == 'c') { box(o, x, y, w, h); return 0; }
        gh_panel_rect(o, o >= 3 ? 874 : 402, o >= 3 ? 402 : 874, &x, &y, &w, &h);
        printf("%g %g %g %g\n", x, y, w, h);
        return 0;
    }
    if (!strcmp(argv[1], "corners")) {
        /* four different radii on the four corners of a rect: where the compositor puts each corner names its new slot */
        double r[4] = {1, 2, 3, 4}, want[4] = {0, 0, 0, 0}, x = 100, y = 50, w = 200, h = 60;
        double cx[4] = {x, x + w, x, x + w}, cy[4] = {y, y, y + h, y + h};
        double mx = x + w / 2, my = y + h / 2;
        fl_scene_to_display(o, &mx, &my);
        for (int i = 0; i < 4; i++) { fl_scene_to_display(o, &cx[i], &cy[i]); want[(cy[i] > my ? 2 : 0) + (cx[i] > mx ? 1 : 0)] = i + 1; }
        gh_panel_corners(o, r);
        printf("%g %g %g %g\n%g %g %g %g\n", r[0], r[1], r[2], r[3], want[0], want[1], want[2], want[3]);
        return 0;
    }
    /* angle: the light's direction in the scene, carried by the compositor map, against the turned angle's direction */
    double a = atof(argv[3]), x0 = 100, y0 = 100, x1 = 100 + cos(a), y1 = 100 - sin(a), t = gh_panel_angle(o, a);
    fl_scene_to_display(o, &x0, &y0);
    fl_scene_to_display(o, &x1, &y1);
    printf("%.6f %.6f %.6f %.6f\n", x1 - x0, y1 - y0, cos(t), -sin(t));
    return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
@unittest.skipUnless((GLASS / 'scene_rotate.h').is_file(), 'runtime sources are outside this copy')
class SceneRotateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        src = Path(cls.dir.name) / 't.c'
        cls.exe = Path(cls.dir.name) / 't'
        src.write_text(PROGRAM)
        build = subprocess.run(['cc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-g',
                                '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-I', str(GLASS),
                                '-I', str(RUNTIME / 'arm-display'), str(src), '-o', str(cls.exe), '-lm'],
                               capture_output=True, text=True)
        if build.returncode:
            raise AssertionError(build.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def drive(self, *argv):
        run = subprocess.run([str(self.exe), *map(str, argv)], capture_output=True, text=True, timeout=60,
                             env={'PATH': '/usr/bin:/bin'})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout.splitlines()

    def test_only_a_scene_whose_shape_agrees_is_turned(self):
        for orientation, w, h, want in [(1, 402, 874, 1), (3, 874, 402, 3), (4, 874, 402, 4), (2, 402, 874, 2),
                                        (3, 402, 874, 1), (4, 402, 874, 1), (0, 402, 874, 1), (0, 874, 402, 1)]:
            self.assertEqual(self.drive('turn', orientation, w, h), [str(want)], (orientation, w, h))

    def test_the_keyboard_window_is_hosted_on_the_panel_and_takes_no_turn(self):
        # r15 (Moonlight): the keyboard window's hints were turned a second time and matched no capture box
        for level, want in [(0, 0), (1, 0), (1000, 0), (10, 0), (1e7, 1), (10000001, 1), (1e6, 1), (1e8, 0)]:
            self.assertEqual(self.drive('hosted', repr(float(level))), [str(want)], level)

    def test_the_host_and_the_observer_agree_on_the_hosted_band(self):
        host = (RUNTIME / 'arm-genuine-ca/genuine_ca_output.m').read_text()
        self.assertIn('fl_host_on_unrotated_panel(container!=root,pass==1,levels[order[k]])', host)
        self.assertIn('return level >= 1e6 && level < 1e8;', (RUNTIME / 'arm-display/screen_geometry.h').read_text())
        self.assertIn('return level >= 1e6 && level < 1e8;', (GLASS / 'scene_rotate.h').read_text())

    def test_landscape_navigation_bar_lands_on_the_measured_capture_box(self):
        # Moonlight's 874x54 bar at 0,24; DisplayHost's capture box was 327,11,45x849 (the bar less its bleed)
        x, y, w, h = map(float, self.drive('rect', 3, 0, 24, 874, 54)[0].split())
        self.assertEqual((x, y, w, h), (324, 0, 54, 874))
        self.assertTrue(x <= 327 and y <= 11 and x + w >= 327 + 45 and y + h >= 11 + 849)

    def test_rects_take_the_compositor_map(self):
        for orientation in (1, 2, 3, 4):
            for rect in [(38, 24, 97, 44), (486, 24, 350, 44), (0, 0, 10, 20)]:
                self.assertEqual(self.drive('rect', orientation, *rect), self.drive('compositor', orientation, *rect),
                                 (orientation, rect))

    def test_corner_radii_follow_their_corners(self):
        for orientation in (1, 2, 3, 4):
            got, want = self.drive('corners', orientation)
            self.assertEqual(got, want, orientation)

    def test_light_angles_turn_with_the_scene(self):
        for orientation in (1, 2, 3, 4):
            for angle in (-0.7854, 0, 2.356):
                u, v, c, s = map(float, self.drive('angle', orientation, angle)[0].split())
                self.assertAlmostEqual(u, c, places=4, msg=(orientation, angle))
                self.assertAlmostEqual(v, s, places=4, msg=(orientation, angle))


if __name__ == '__main__':
    unittest.main()
