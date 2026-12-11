"""Wave 3 P0 (#1204 review): XCTest digitizer points in a rotated scene (screen_geometry.h fl_synth_point).

Host-only: the header is compiled with the host C compiler; no Apple frameworks. Checks, in all four interface
orientations: interior points round-trip between scene and display space, the first and last hittable scene points land
inside the display's half-open bounds, and malformed or out-of-scene points on every edge are refused.
"""
import ctypes
import math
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


INJECTOR = HERE.parent / 'arm-iohid-transport/iohid_touch_injector.m'


class SynthMultiTouch(unittest.TestCase):
    """parity-ui-g (12-07): XCUITest multi-contact frames (pinch, rotate, two-finger swipe) in a rotated app. Every finger is an
    XCTest contact in the scene's interface space normalized by the portrait display size, like a single touch's; the injector
    read each one as a portrait display point (x*402, y*874) and refused any x or y above 1, which every landscape point past
    402 wide is. Each finger now goes through fl_synth_point and fl_synth_delivered, in the space fl_synth_in_scene picks for
    the gesture's context."""
    PID = 42

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='synth-multi-')
        src = Path(cls.tmp.name) / 'check.c'
        src.write_text('#include "screen_geometry.h"\n'
                       'int synth(long o, double nx, double ny, double *out) {\n'
                       '  return fl_synth_point(o, nx, ny, &out[0], &out[1], &out[2], &out[3]); }\n'
                       'int in_scene(long o, long hit, long scene, int panel) { return fl_synth_in_scene(o, hit, scene, panel); }\n'
                       'void delivered(long o, int s, double dx, double dy, double *p) { fl_synth_delivered(o, s, dx, dy, &p[0], &p[1]); }\n'
                       'void s2d(long o, double *p) { fl_scene_to_display(o, &p[0], &p[1]); }\n')
        lib = Path(cls.tmp.name) / 'check.so'
        subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-Wall', '-Werror', '-shared', '-fPIC', '-I', str(HERE),
                        str(src), '-o', str(lib)], check=True)
        cls.lib = ctypes.CDLL(str(lib))
        cls.lib.synth.argtypes = [ctypes.c_long, ctypes.c_double, ctypes.c_double, ctypes.POINTER(ctypes.c_double)]
        cls.lib.in_scene.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_long, ctypes.c_int]
        cls.lib.delivered.argtypes = [ctypes.c_long, ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.POINTER(ctypes.c_double)]
        cls.lib.s2d.argtypes = [ctypes.c_long, ctypes.POINTER(ctypes.c_double)]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @staticmethod
    def scene_size(o):
        return (H, W) if o in (3, 4) else (W, H)

    def gestures(self, o):
        """XCUIElement pinch (two fingers apart from the centre), rotate (two fingers on a circle) and a two-finger swipe across
        the scene's long side, as frames of scene points"""
        sw, sh = self.scene_size(o)
        cx, cy = sw / 2, sh / 2
        pinch = [((cx - r, cy), (cx + r, cy)) for r in (20.0, 80.0, 160.0, 0.45 * sw)]
        rotate = [((cx - 100 * math.cos(a), cy - 100 * math.sin(a)), (cx + 100 * math.cos(a), cy + 100 * math.sin(a)))
                  for a in (0.0, 0.4, 0.8, 1.2)]
        swipe = [((x, cy - 30), (x, cy + 30)) for x in (0.1 * sw, 0.5 * sw, 0.9 * sw)]
        return {'pinch': pinch, 'rotate': rotate, 'swipe': swipe}

    def deliver(self, o, sx, sy, hit_pid, panel):
        """one finger as the injector's multi-contact branch handles it: the display point it hit-tests and keeps, and the point
        its context gets"""
        out = (ctypes.c_double * 4)()
        self.assertEqual(self.lib.synth(o, sx / W, sy / H, out), 0, (o, sx, sy))
        scene = self.lib.in_scene(o, hit_pid, self.PID, panel)
        p = (ctypes.c_double * 2)()
        self.lib.delivered(o, scene, out[0], out[1], p)
        return (out[0], out[1]), (p[0], p[1])

    def test_every_finger_of_a_gesture_lands_where_xctest_put_it_in_every_orientation(self):
        for o in (1, 2, 3, 4):
            for name, frames in self.gestures(o).items():
                for frame in frames:
                    for sx, sy in frame:
                        want = (ctypes.c_double * 2)(sx, sy)
                        self.lib.s2d(o, want)
                        hit, got = self.deliver(o, sx, sy, self.PID, 0)          # the app's own window: scene space
                        self.assertAlmostEqual(hit[0], want[0], places=6, msg=(o, name))
                        self.assertAlmostEqual(hit[1], want[1], places=6, msg=(o, name))
                        self.assertAlmostEqual(got[0], sx, places=6, msg=(o, name))
                        self.assertAlmostEqual(got[1], sy, places=6, msg=(o, name))
                        for pid, panel in ((77, 0), (self.PID, 1)):              # a hosted view service; the keyboard panel
                            _, got = self.deliver(o, sx, sy, pid, panel)
                            self.assertAlmostEqual(got[0], want[0], places=6, msg=(o, name, pid, panel))
                            self.assertAlmostEqual(got[1], want[1], places=6, msg=(o, name, pid, panel))

    def test_a_pinch_keeps_its_span_and_axis_in_the_scene(self):
        """a recognizer reads the fingers' distance and angle: in landscape a horizontal pinch must stay horizontal and keep
        its span (the old portrait reading squeezed an 874-wide span into 402 or refused it)"""
        for o in (3, 4):
            for a, b in self.gestures(o)['pinch']:
                _, pa = self.deliver(o, *a, self.PID, 0)
                _, pb = self.deliver(o, *b, self.PID, 0)
                self.assertAlmostEqual(abs(pb[0] - pa[0]), abs(b[0] - a[0]), places=6, msg=o)
                self.assertAlmostEqual(pb[1] - pa[1], 0.0, places=6, msg=o)

    def test_landscape_fingers_past_the_portrait_width_are_taken(self):
        out = (ctypes.c_double * 4)()
        for o in (3, 4):
            self.assertEqual(self.lib.synth(o, 800 / W, 200 / H, out), 0, o)     # nx 1.99: the landscape right half
            self.assertEqual(self.lib.synth(o, H / W, W / H, out), 0, o)         # the far corner of the landscape scene
            self.assertEqual(self.lib.synth(o, 200 / W, 403 / H, out), -1, o)    # below the landscape scene: refused
        for o in (1, 2):
            self.assertEqual(self.lib.synth(o, 800 / W, 200 / H, out), -1, o)    # beyond a portrait scene: refused

    def test_the_injector_maps_every_finger_as_a_single_contact(self):
        """the multi-contact branch of cv_iohid_touch_injector_dispatch_decoded uses the same calls (the .m needs the Apple
        frameworks, so it is not built on the host)"""
        src = INJECTOR.read_text()
        start = src.index('if(count>1||synth_multi){')
        multi, single = src[start:src.index('if(count==1)source=', start)], src[src.index('if(count==1)source=', start):]
        self.assertFalse('x<0||x>1||y<0||y>1' in multi, 'a finger past the portrait width is refused')
        self.assertFalse('x*=FL_SCREEN_PT_W' in multi, 'a finger is read as a portrait display point')
        self.assertIn('fl_synth_point(orientation,x,y,&x,&y,&sx,&sy)', multi)
        self.assertIn('fl_synth_in_scene(orientation,route.pid,rotated_pid,panel)', multi)
        self.assertIn('fl_synth_delivered(orientation,in_scene,rx[k],ry[k],&f[k].x,&f[k].y)', multi)
        self.assertLess(multi.index('error=router(f[d].x,f[d].y,0,0,&contact)'), multi.index('fl_synth_delivered('))  # hit-test display
        self.assertIn('fl_synth_delivered(orientation,in_scene,x,y,&deliver_x,&deliver_y)', single)
        # a finger keeps its display point (a later lift is mapped like a live finger), and the offset is added after the mapping
        self.assertIn('synth_finger[sl].x=rx[k];synth_finger[sl].y=ry[k]', multi)
        self.assertLess(multi.index('fl_synth_delivered(orientation,in_scene,rx[k]'), multi.index('f[k].x+=route.dx'))
        self.assertIn('synth_finger[0].x=x;synth_finger[0].y=y', single)          # slot 0 lifts where the single contact was


class DeviceInterface(unittest.TestCase):
    """#2612: the interface orientation a device orientation gives (UIKit pairs them by value: device LandscapeLeft 3 =
    interface LandscapeRight 3). Frostline mapped 3 to 4 and turned every landscape run 180 degrees from the Mac."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='device-interface-')
        src = Path(cls.tmp.name) / 'check.c'
        src.write_text('#include "screen_geometry.h"\n'
                       'long iface(long d) { return fl_interface_for_device(d); }\n'
                       'void s2d(long o, double *p) { fl_scene_to_display(o, &p[0], &p[1]); }\n')
        lib = Path(cls.tmp.name) / 'check.so'
        subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-Wall', '-Werror', '-shared', '-fPIC', '-I', str(HERE),
                        str(src), '-o', str(lib)], check=True)
        cls.lib = ctypes.CDLL(str(lib))
        cls.lib.iface.argtypes = [ctypes.c_long]
        cls.lib.iface.restype = ctypes.c_long
        cls.lib.s2d.argtypes = [ctypes.c_long, ctypes.POINTER(ctypes.c_double)]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_uikit_pairs_by_value(self):
        self.assertEqual([self.lib.iface(d) for d in range(0, 8)], [0, 1, 2, 3, 4, 0, 0, 0])

    def test_landscape_left_puts_the_scene_where_the_mac_does(self):
        """MEASURED 12-11 (Mac, iOS 26.5 simulator): after XCUIDevice.orientation = .landscapeLeft, XCTest's display-space pinch
        rect on ParityLab's multitouch canvas is {{99.33, 297}, {252, 280}}; the canvas's visible scene rect is
        {{297, 50.67}, {280, 252}}. landscapeRight gives {{50.67, 297}, {252, 280}}."""
        for device, want in ((3, (99.33, 297.0, 252.0, 280.0)), (4, (50.67, 297.0, 252.0, 280.0))):
            corners = []
            for sx, sy in ((297.0, 50.67), (297.0 + 280.0, 50.67 + 252.0)):
                p = (ctypes.c_double * 2)(sx, sy)
                self.lib.s2d(self.lib.iface(device), p)
                corners.append(tuple(p))
            x0, x1 = sorted(c[0] for c in corners)
            y0, y1 = sorted(c[1] for c in corners)
            got = (x0, y0, x1 - x0, y1 - y0)
            for g, w in zip(got, want):
                self.assertAlmostEqual(g, w, places=1, msg=(device, got, want))

    def test_one_table(self):
        """DisplayHost turns the scene by the helper, and `frostline device rotate` waits for the same interface."""
        root = Path(__file__).resolve().parents[4]
        host = (root / 'runtime/arm-frontboard-provider/host_scene.m').read_text()
        self.assertIn('fl_interface_for_device(device)', host)
        self.assertNotIn('CVInterfaceForDevice', host)
        rotate = (root / 'canon/stack/tools/frostline_commands/input.py').read_text()
        line = next(x for x in rotate.splitlines() if x.strip().startswith('expect = '))
        expect = eval(compile('lambda d: ' + line.split('=', 1)[1].split('#')[0].strip(), 'input.py', 'eval'))
        self.assertEqual({d: expect(d) or 0 for d in range(0, 8)}, {d: self.lib.iface(d) for d in range(0, 8)})

if __name__ == '__main__':
    unittest.main()
