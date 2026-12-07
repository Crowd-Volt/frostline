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



class SynthSpace(unittest.TestCase):
    """#1752 follow-up: which space a synthesized touch is delivered in (fl_synth_in_scene, fl_panel_hosted_level). MEASURED
    4.38.32, Moonlight in landscape right: XCTest's tap at scene (163,233) hit the app's own keyboard window, which DisplayHost
    hosts on the unrotated panel; it got the scene point, read it as a display point and typed "e"."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='synth-space-')
        src = Path(cls.tmp.name) / 'check.c'
        src.write_text('#include "screen_geometry.h"\n'
                       'int in_scene(long o, long hit, long scene, int panel) { return fl_synth_in_scene(o, hit, scene, panel); }\n'
                       'int panel_level(double level) { return fl_panel_hosted_level(level); }\n'
                       'int on_panel(int rotated, int upper, double level) { return fl_host_on_unrotated_panel(rotated, upper, level); }\n'
                       'int synth(long o, double nx, double ny, double *out) {\n'
                       '  return fl_synth_point(o, nx, ny, &out[0], &out[1], &out[2], &out[3]); }\n'
                       'void d2s(long o, double *p) { fl_display_to_scene(o, &p[0], &p[1]); }\n')
        lib = Path(cls.tmp.name) / 'check.so'
        subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-Wall', '-Werror', '-shared', '-fPIC', '-I', str(HERE),
                        str(src), '-o', str(lib)], check=True)
        cls.lib = ctypes.CDLL(str(lib))
        cls.lib.in_scene.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_long, ctypes.c_int]
        cls.lib.panel_level.argtypes = [ctypes.c_double]
        cls.lib.on_panel.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_double]
        cls.lib.synth.argtypes = [ctypes.c_long, ctypes.c_double, ctypes.c_double, ctypes.POINTER(ctypes.c_double)]
        cls.lib.d2s.argtypes = [ctypes.c_long, ctypes.POINTER(ctypes.c_double)]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_the_scene_pids_contexts_take_scene_points_unless_on_the_unrotated_panel(self):
        for o in (2, 3, 4):
            self.assertEqual(self.lib.in_scene(o, 42, 42, 0), 1, o)     # the app's own windows in the rotated scene layer
            self.assertEqual(self.lib.in_scene(o, 42, 42, 1), 0, o)     # its keyboard window, hosted unrotated: display points
            self.assertEqual(self.lib.in_scene(o, 77, 42, 0), 0, o)     # another process (a hosted view service)
            self.assertEqual(self.lib.in_scene(o, 42, 0, 0), 0, o)      # no known scene owner
        self.assertEqual(self.lib.in_scene(1, 42, 42, 0), 0)            # portrait: one space

    def test_keyboard_level_band(self):
        for level in (1e7, 10000001.0, 1e6, 99999999.0):
            self.assertEqual(self.lib.panel_level(level), 1, level)
        for level in (0.0, 1.0, 1000.0, 2000.0, 999999.0, 1e8, float('nan')):
            self.assertEqual(self.lib.panel_level(level), 0, level)

    def test_only_the_keyboard_band_below_the_overlay_of_a_rotated_composition_is_hosted_unrotated(self):
        for level in (1e7, 10000001.0):
            self.assertEqual(self.lib.on_panel(1, 0, level), 1, level)
            self.assertEqual(self.lib.on_panel(0, 0, level), 0, level)   # portrait: there is one root
            self.assertEqual(self.lib.on_panel(1, 1, level), 0, level)   # the above-overlay pass (status bar) stays turned
        for level in (0.0, 1.0, 1000.0, 2000.0, 1e8):
            self.assertEqual(self.lib.on_panel(1, 0, level), 0, level)

    def test_moonlight_key_taps_land_where_the_mac_tapped(self):
        """each context reads the delivered point in its own host's space: it must name the scene point XCTest asked for"""
        o, pid = 3, 42
        for sx, sy in ((163.0, 233.0), (163.0, 209.0), (603.0, 291.0)):   # board steps 08, 09, 10 (the Mac: -, -, "j")
            for level in (0.0, 1e7):                                    # the app's window, its keyboard window
                out = (ctypes.c_double * 4)()
                self.assertEqual(self.lib.synth(o, sx / W, sy / H, out), 0)
                panel = self.lib.on_panel(o != 1, 0, level)               # where the compositor hosts that context
                scene = self.lib.in_scene(o, pid, pid, panel)
                p = (ctypes.c_double * 2)(*((out[2], out[3]) if scene else (out[0], out[1])))
                if not panel:
                    self.assertEqual(scene, 1, level)                    # a turned host: delivered in scene space as is
                else:
                    self.lib.d2s(o, p)                                    # the unrotated host reads display points
                self.assertAlmostEqual(p[0], sx, places=6, msg=level)
                self.assertAlmostEqual(p[1], sy, places=6, msg=level)


if __name__ == '__main__':
    unittest.main()
