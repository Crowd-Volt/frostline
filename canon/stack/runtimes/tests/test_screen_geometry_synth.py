"""Wave 3 P0 (#1204 review): XCTest digitizer points in a rotated scene (screen_geometry.h fl_synth_point).

Host-only: the header is compiled with the host C compiler; no Apple frameworks. Checks, in all four interface
orientations: interior points round-trip between scene and display space, the first and last hittable scene points land
inside the display's half-open bounds, and malformed or out-of-scene points on every edge are refused.
"""
import ctypes
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[4] / 'runtime/arm-display'   # the header's folder
W, H = 402.0, 874.0


class SynthPoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='synth-point-')
        src = Path(cls.tmp.name) / 'check.c'
        src.write_text('#include "screen_geometry.h"\n'
                       'int synth(long o, double nx, double ny, double *out) {\n'
                       '  return fl_synth_point(o, nx, ny, &out[0], &out[1], &out[2], &out[3]); }\n'
                       'void d2s(long o, double *p) { fl_display_to_scene(o, &p[0], &p[1]); }\n'
                       'void s2d(long o, double *p) { fl_scene_to_display(o, &p[0], &p[1]); }\n')
        lib = Path(cls.tmp.name) / 'check.so'
        subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-Wall', '-Werror', '-shared', '-fPIC', '-I', str(HERE),
                        str(src), '-o', str(lib)], check=True)
        cls.lib = ctypes.CDLL(str(lib))
        cls.lib.synth.argtypes = [ctypes.c_long, ctypes.c_double, ctypes.c_double, ctypes.POINTER(ctypes.c_double)]
        for f in (cls.lib.d2s, cls.lib.s2d):
            f.argtypes = [ctypes.c_long, ctypes.POINTER(ctypes.c_double)]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def synth(self, o, sx, sy):
        """sx, sy in scene points; XCTest normalizes them by the portrait display size."""
        out = (ctypes.c_double * 4)()
        rc = self.lib.synth(o, sx / W, sy / H, out)
        return rc, tuple(out)

    @staticmethod
    def scene_size(o):
        return (H, W) if o >= 3 else (W, H)

    def assert_in_display(self, dx, dy):
        self.assertTrue(0 <= dx < W and 0 <= dy < H, (dx, dy))

    def test_interior_round_trip_all_orientations(self):
        for o in (1, 2, 3, 4):
            sw, sh = self.scene_size(o)
            for sx, sy in ((sw / 2, sh / 2), (10, 20), (sw - 10, sh - 20), (37.5, sh - 3.25)):
                rc, (dx, dy, qx, qy) = self.synth(o, sx, sy)
                self.assertEqual(rc, 0, (o, sx, sy))
                self.assert_in_display(dx, dy)
                self.assertAlmostEqual(qx, sx, places=6)
                self.assertAlmostEqual(qy, sy, places=6)
                p = (ctypes.c_double * 2)(dx, dy)
                self.lib.d2s(o, p)
                self.assertAlmostEqual(p[0], sx, places=6)
                self.assertAlmostEqual(p[1], sy, places=6)

    def test_first_and_last_hittable_points_stay_on_the_display(self):
        for o in (1, 2, 3, 4):
            sw, sh = self.scene_size(o)
            for sx, sy in ((0, 0), (sw, 0), (0, sh), (sw, sh), (sw / 2, 0), (sw / 2, sh), (0, sh / 2), (sw, sh / 2)):
                rc, (dx, dy, qx, qy) = self.synth(o, sx, sy)
                self.assertEqual(rc, 0, (o, sx, sy))
                self.assert_in_display(dx, dy)      # was: landscape-right scene (0,0) -> display (402, 0)
                self.assertTrue(0 <= qx <= sw and 0 <= qy <= sh, (o, qx, qy))
                self.assertLess(abs(qx - sx) + abs(qy - sy), 0.01, (o, sx, sy, qx, qy))

    def test_points_beyond_the_scene_are_refused_on_every_edge(self):
        for o in (1, 2, 3, 4):
            sw, sh = self.scene_size(o)
            for sx, sy in ((sw + 0.25, sh / 2), (sw / 2, sh + 0.25), (-0.25, sh / 2), (sw / 2, -0.25), (sw + 0.25, sh + 0.25)):
                rc, _ = self.synth(o, sx, sy)
                self.assertEqual(rc, -1, (o, sx, sy))   # was: up to half a point accepted past the right and bottom edges

    def test_malformed_points_are_refused(self):
        out = (ctypes.c_double * 4)()
        for nx, ny in ((float('nan'), 0.5), (0.5, float('nan')), (float('inf'), 0.5), (0.5, float('inf')), (-float('inf'), 0.5)):
            for o in (1, 3):
                self.assertEqual(self.lib.synth(o, nx, ny, out), -1, (o, nx, ny))

    def test_unknown_orientation_is_portrait(self):
        rc, (dx, dy, qx, qy) = self.synth(9, 100, 200)
        self.assertEqual((rc, round(dx, 6), round(dy, 6)), (0, 100, 200))


if __name__ == '__main__':
    unittest.main()
