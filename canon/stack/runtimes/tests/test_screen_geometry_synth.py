"""XCTest digitizer points and AX hosted conversions in a rotated scene (screen_geometry.h).

#2606: as on iOS, XCTest works in DISPLAY space in every orientation: the system-wide AX server turns a rotated context's frames
onto the display (fl_axctx_orientation, fl_hosted_turn_rect), XCTest turns them into interface space with the app's interface
orientation, and its synthesized touches are display points normalized by the portrait display size (fl_synth_point). A touch
is then delivered in the touched context's space (fl_synth_in_scene, fl_synth_delivered).
MEASURED 12-11 (Mac, iOS 26.5 simulator, ParityLab multitouch canvas): XCTest's pinch rect in landscapeLeft is
{{99.33, 297}, {252, 280}} and in landscapeRight {{50.67, 297}, {252, 280}}: the scene rect (297, 50.67, 280, 252) on the display.
Host-only: the header is compiled with the host C compiler; the Objective-C call sites are checked by wiring tests.
"""
import ast
import ctypes
import math
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parents[4] / 'runtime/arm-display'   # the header's folder
RUNTIME = HERE.parent
sys.path.insert(0, str(RUNTIME / 'app-runner'))
import device_profile  # noqa: E402
DEVICES = RUNTIME.parent / 'canon/stack/devices'
W, H = 402.0, 874.0
CHECK_C = (
    '#include "screen_geometry.h"\n'
    'int synth(double nx, double ny, double *out) { return fl_synth_point(nx, ny, &out[0], &out[1]); }\n'
    'void light(int w, int h) { fl_screen_light(w, h); }\n'
    'unsigned edges(unsigned said, unsigned *kept, int phase, double x, double y) { return fl_synth_edges(said, kept, phase, x, y); }\n'
    'void d2s(long o, double *p) { fl_display_to_scene(o, &p[0], &p[1]); }\n'
    'void s2d(long o, double *p) { fl_scene_to_display(o, &p[0], &p[1]); }\n'
    'int in_scene(long o, long hit, long scene, int panel) { return fl_synth_in_scene(o, hit, scene, panel); }\n'
    'int panel_level(double level) { return fl_panel_hosted_level(level); }\n'
    'int on_panel(int rotated, double level) { return fl_host_on_unrotated_panel(rotated, level); }\n'
    'void delivered(long o, int s, double dx, double dy, double *p) { fl_synth_delivered(o, s, dx, dy, &p[0], &p[1]); }\n'
    'int axctx(int o, int panel) { return fl_axctx_orientation(o, panel); }\n'
    'void turn(long o, int to_display, int point, double *r) { fl_hosted_turn_rect(o, to_display, point, &r[0], &r[1], &r[2], &r[3]); }\n'
    'long iface(long d) { return fl_interface_for_device(d); }\n'
    'unsigned axreq(double x, double y) { return fl_axctx_request_context(x, y); }\n'
    'int axans(int rc, unsigned asked, unsigned got, int o) { return fl_axctx_answer_orientation(rc, asked, got, o); }\n'
    'int logdue(unsigned long long n) { return fl_log_due(n); }\n'
    'int recorddue(unsigned long long n) { return fl_record_due(n); }\n')


def build(cls, prefix):
    cls.tmp = tempfile.TemporaryDirectory(prefix=prefix)
    src = Path(cls.tmp.name) / 'check.c'
    src.write_text(CHECK_C)
    lib = Path(cls.tmp.name) / 'check.so'
    subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-Wall', '-Werror', '-shared', '-fPIC', '-I', str(HERE),
                    str(src), '-o', str(lib)], check=True)
    cls.lib = ctypes.CDLL(str(lib))
    P = ctypes.POINTER(ctypes.c_double)
    cls.lib.synth.argtypes = [ctypes.c_double, ctypes.c_double, P]
    for f in (cls.lib.d2s, cls.lib.s2d):
        f.argtypes = [ctypes.c_long, P]
    cls.lib.in_scene.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_long, ctypes.c_int]
    cls.lib.panel_level.argtypes = [ctypes.c_double]
    cls.lib.on_panel.argtypes = [ctypes.c_int, ctypes.c_double]
    cls.lib.delivered.argtypes = [ctypes.c_long, ctypes.c_int, ctypes.c_double, ctypes.c_double, P]
    cls.lib.axctx.argtypes = [ctypes.c_int, ctypes.c_int]
    cls.lib.turn.argtypes = [ctypes.c_long, ctypes.c_int, ctypes.c_int, P]
    cls.lib.iface.argtypes = [ctypes.c_long]
    cls.lib.iface.restype = ctypes.c_long
    cls.lib.axreq.argtypes = [ctypes.c_double, ctypes.c_double]
    cls.lib.axreq.restype = ctypes.c_uint
    cls.lib.axans.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_int]
    cls.lib.logdue.argtypes = [ctypes.c_ulonglong]
    cls.lib.recorddue.argtypes = [ctypes.c_ulonglong]


class Lib(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build(cls, 'synth-')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def s2d(self, o, x, y):
        p = (ctypes.c_double * 2)(x, y)
        self.lib.s2d(o, p)
        return p[0], p[1]

    def d2s(self, o, x, y):
        p = (ctypes.c_double * 2)(x, y)
        self.lib.d2s(o, p)
        return p[0], p[1]

    def synth(self, dx, dy):
        """dx, dy in display points; XCTest normalizes them by the portrait display size"""
        out = (ctypes.c_double * 2)()
        rc = self.lib.synth(dx / W, dy / H, out)
        return rc, (out[0], out[1])

    def turn(self, o, to_display, point, r):
        a = (ctypes.c_double * 4)(*r)
        self.lib.turn(o, to_display, point, a)
        return tuple(a)

    @staticmethod
    def scene_size(o):
        return (H, W) if o in (3, 4) else (W, H)


class SynthPoint(Lib):
    def test_a_display_point_is_the_point_in_every_orientation(self):
        for dx, dy in ((W / 2, H / 2), (10, 20), (W - 10, H - 20), (37.5, H - 3.25), (0, 0)):
            rc, got = self.synth(dx, dy)
            self.assertEqual(rc, 0, (dx, dy))
            self.assertAlmostEqual(got[0], dx, places=6)
            self.assertAlmostEqual(got[1], dy, places=6)

    def test_edges_are_pinned_inside_the_display(self):
        for dx, dy in ((W, 0), (0, H), (W, H), (W / 2, H)):
            rc, (x, y) = self.synth(dx, dy)
            self.assertEqual(rc, 0, (dx, dy))
            self.assertTrue(0 <= x < W and 0 <= y < H, (x, y))
            self.assertLess(abs(x - dx) + abs(y - dy), 0.01)

    def test_points_off_the_display_and_malformed_points_are_refused(self):
        out = (ctypes.c_double * 2)()
        for nx, ny in ((1.0001, 0.5), (0.5, 1.0001), (-0.0001, 0.5), (0.5, -0.0001), (2.17, 0.23),
                       (float('nan'), 0.5), (0.5, float('nan')), (float('inf'), 0.5), (-float('inf'), 0.5)):
            self.assertEqual(self.lib.synth(nx, ny, out), -1, (nx, ny))

    def test_every_landscape_scene_point_is_a_display_point(self):
        """the old interface reading took nx up to 2.17 in landscape; on the display every scene point is inside [0,1]^2"""
        for o in (2, 3, 4):
            sw, sh = self.scene_size(o)
            for sx, sy in ((0, 0), (sw, sh), (sw / 2, sh / 2), (800 if o >= 3 else 300, 200)):
                dx, dy = self.s2d(o, sx, sy)
                self.assertEqual(self.lib.synth(dx / W, dy / H, (ctypes.c_double * 2)()), 0, (o, sx, sy))


class FoldingPhone(unittest.TestCase):
    """The test daemon measures by the display DisplayHost owns, as large as both screens. MEASURED iOS 27.2 24B91016s, the closed phone:
    a tap at 191,80 arrived at 133,57, so a button as wide as the screen still answered and a text field below it did not."""

    def setUp(self):
        d = device_profile.load(DEVICES / 'iphone-duo-closed.json')
        self.outer, self.inner = (tuple(map(float, p['points'])) for p in device_profile.screens(d))
        self.whole = device_profile.framebuffer(d)
        phone = {k: v for k, v in device_profile.env(d).items() if k in ('FROSTLINE_SCREEN_PT', 'FROSTLINE_SCREENS')}
        patch = mock.patch.dict(os.environ, phone)
        patch.start()
        self.addCleanup(patch.stop)
        build(type(self), 'folding-synth-')
        self.addCleanup(self.tmp.cleanup)
        self.lib.edges.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_uint), ctypes.c_int, ctypes.c_double, ctypes.c_double]
        self.lib.edges.restype = ctypes.c_uint

    def light(self, screen):
        self.lib.light(*map(int, screen))

    def tap(self, x, y):
        out = (ctypes.c_double * 2)()
        rc = self.lib.synth(x / self.whole[0], y / self.whole[1], out)
        return None if rc else (round(out[0], 2), round(out[1], 2))

    def test_a_tap_lands_where_it_was_meant_on_both_screens(self):
        for lit in (self.outer, self.inner, self.outer):
            self.light(lit)
            for point in ((191, 80), (191, 217), (0, 0), (lit[0] - 1, lit[1] - 1)):
                self.assertEqual(self.tap(*point), point, lit)
            self.assertEqual(self.tap(*lit), lit)   # the very edge is pinned inside, by less than a hundredth

    def test_a_point_beyond_the_lit_screen_is_refused(self):
        beyond = (self.outer[0] + 1, 300), (600, 600)
        self.light(self.outer)
        self.assertEqual([self.tap(*p) for p in beyond], [None, None])
        self.light(self.inner)
        self.assertEqual([self.tap(*p) for p in beyond], list(beyond))

    def test_a_swipe_from_the_lit_screens_edge_says_so(self):
        self.light(self.outer)
        kept = ctypes.c_uint(0)
        swipe = [self.lib.edges(0x100000, kept, *s) for s in ((0, self.outer[0] - 1, 300), (1, 300, 300), (2, 200, 300))]
        self.assertEqual([hex(f) for f in swipe], ['0x4140000'] * 3)
        self.assertEqual(self.lib.edges(0x8140000, kept, 0, 6, 300), 0x100000)   # the hundredth of the whole display, not of the lit one


class HostedConversion(Lib):
    MAC_SCENE = (297.0, 50.67, 280.0, 252.0)                   # the canvas in the landscape scene (874 x 402)
    MAC_DISPLAY = {3: (99.33, 297.0, 252.0, 280.0), 4: (50.67, 297.0, 252.0, 280.0)}

    def test_which_contexts_turn(self):
        for o in (2, 3, 4):
            self.assertEqual(self.lib.axctx(o, 0), o)          # inside the rotated scene layer
            self.assertEqual(self.lib.axctx(o, 1), 1)          # the keyboard window on the unrotated panel
        for o in (1, 0, 5, -1):
            self.assertEqual(self.lib.axctx(o, 0), 1, o)       # an unrotated composition

    def test_the_canvas_reaches_xctest_where_the_mac_has_it(self):
        for o, want in self.MAC_DISPLAY.items():
            got = self.turn(o, 1, 0, self.MAC_SCENE)
            for g, w in zip(got, want):
                self.assertAlmostEqual(g, w, places=2, msg=(o, got))
            back = self.turn(o, 0, 0, got)                     # 91506: the display rect back into the context
            for g, w in zip(back, self.MAC_SCENE):
                self.assertAlmostEqual(g, w, places=6, msg=(o, back))

    def test_points_turn_like_the_scene_layer(self):
        for o in (2, 3, 4):
            sw, sh = self.scene_size(o)
            for sx, sy in ((0, 0), (sw, 0), (sw / 3, sh / 5), (sw, sh)):
                x, y, _, _ = self.turn(o, 1, 1, (sx, sy, 0, 0))
                self.assertEqual((round(x, 6), round(y, 6)), tuple(round(v, 6) for v in self.s2d(o, sx, sy)), (o, sx, sy))
                bx, by, _, _ = self.turn(o, 0, 1, (x, y, 0, 0))
                self.assertAlmostEqual(bx, sx, places=6)
                self.assertAlmostEqual(by, sy, places=6)

    def test_a_rect_stays_the_same_rect(self):
        """two opposite corners of the context's rect are two opposite corners of the display rect"""
        for o in (2, 3, 4):
            x, y, w, h = self.turn(o, 1, 0, (10, 20, 30, 40))
            self.assertEqual((round(w, 6), round(h, 6)), (40, 30) if o >= 3 else (30, 40), o)
            turned = {tuple(round(v, 6) for v in self.s2d(o, cx, cy)) for cx, cy in ((10, 20), (40, 60))}
            box = {(round(px, 6), round(py, 6)) for px in (x, x + w) for py in (y, y + h)}
            self.assertEqual(len(turned & box), 2, (o, turned, box))


class SynthSpace(Lib):
    """#1752 follow-up: which space a synthesized touch is delivered in (fl_synth_in_scene, fl_panel_hosted_level). MEASURED
    4.38.32, Moonlight in landscape right: a tap on the app's own keyboard window (hosted on the unrotated panel) got the scene
    point, read it as a display point and typed "e"."""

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

    def test_only_the_keyboard_band_of_a_rotated_composition_is_hosted_unrotated(self):
        for level in (1e7, 10000001.0):
            self.assertEqual(self.lib.on_panel(1, level), 1, level)
            self.assertEqual(self.lib.on_panel(0, level), 0, level)   # portrait: there is one root
        for level in (0.0, 1.0, 1000.0, 2000.0, 1e8):
            self.assertEqual(self.lib.on_panel(1, level), 0, level)

    def test_moonlight_key_taps_land_where_the_app_put_the_keys(self):
        """XCTest taps the display point of a key: its frame in its context's own space, turned by that context's hosted
        conversion. The app's window draws in the rotated scene (scene points); its keyboard window is hosted on the unrotated
        panel, so its own space is the display's. Each context must get back the key's point in its own space."""
        o, pid = 3, 42
        for sx, sy in ((163.0, 233.0), (163.0, 209.0), (603.0, 291.0)):   # scene points (board steps 08, 09, 10)
            for level in (0.0, 1e7):                                    # the app's window, its keyboard window
                panel = self.lib.on_panel(1, level)
                own = self.s2d(o, sx, sy) if panel else (sx, sy)        # the key's point in the context's own space
                dx, dy = self.turn(self.lib.axctx(o, panel), 1, 1, (own[0], own[1], 0, 0))[:2]   # what XCTest taps
                self.assertEqual((round(dx, 6), round(dy, 6)), tuple(round(v, 6) for v in self.s2d(o, sx, sy)), level)
                rc, hit = self.synth(dx, dy)
                self.assertEqual(rc, 0)
                p = (ctypes.c_double * 2)()
                self.lib.delivered(o, self.lib.in_scene(o, pid, pid, panel), hit[0], hit[1], p)
                self.assertAlmostEqual(p[0], own[0], places=6, msg=level)
                self.assertAlmostEqual(p[1], own[1], places=6, msg=level)


INJECTOR = RUNTIME / 'arm-iohid-transport/iohid_touch_injector.m'


class SynthMultiTouch(Lib):
    """XCUITest multi-contact frames (pinch, rotate, two-finger swipe) in a rotated app: every finger is a display point, like a
    single touch's, delivered in the space fl_synth_in_scene picks for the gesture's context."""
    PID = 42

    def gestures(self, o):
        """XCUIElement pinch, rotate and a two-finger swipe across the scene's long side, as frames of scene points"""
        sw, sh = self.scene_size(o)
        cx, cy = sw / 2, sh / 2
        pinch = [((cx - r, cy), (cx + r, cy)) for r in (20.0, 80.0, 160.0, 0.45 * sw)]
        rotate = [((cx - 100 * math.cos(a), cy - 100 * math.sin(a)), (cx + 100 * math.cos(a), cy + 100 * math.sin(a)))
                  for a in (0.0, 0.4, 0.8, 1.2)]
        swipe = [((x, cy - 30), (x, cy + 30)) for x in (0.1 * sw, 0.5 * sw, 0.9 * sw)]
        return {'pinch': pinch, 'rotate': rotate, 'swipe': swipe}

    def deliver(self, o, sx, sy, hit_pid, panel):
        """one finger at scene (sx, sy): XCTest sends its display point; the injector hit-tests that and delivers"""
        dx, dy = self.s2d(o, sx, sy)
        rc, hit = self.synth(dx, dy)
        self.assertEqual(rc, 0, (o, sx, sy))
        p = (ctypes.c_double * 2)()
        self.lib.delivered(o, self.lib.in_scene(o, hit_pid, self.PID, panel), hit[0], hit[1], p)
        return hit, (p[0], p[1]), (dx, dy)

    def test_every_finger_of_a_gesture_lands_where_xctest_put_it_in_every_orientation(self):
        for o in (1, 2, 3, 4):
            for name, frames in self.gestures(o).items():
                for frame in frames:
                    for sx, sy in frame:
                        hit, got, want = self.deliver(o, sx, sy, self.PID, 0)    # the app's own window: scene space
                        self.assertAlmostEqual(hit[0], want[0], places=6, msg=(o, name))
                        self.assertAlmostEqual(hit[1], want[1], places=6, msg=(o, name))
                        self.assertAlmostEqual(got[0], sx, places=6, msg=(o, name))
                        self.assertAlmostEqual(got[1], sy, places=6, msg=(o, name))
                        for pid, panel in ((77, 0), (self.PID, 1)):              # a hosted view service; the keyboard panel
                            _, got, want = self.deliver(o, sx, sy, pid, panel)
                            self.assertAlmostEqual(got[0], want[0], places=6, msg=(o, name, pid, panel))
                            self.assertAlmostEqual(got[1], want[1], places=6, msg=(o, name, pid, panel))

    def test_a_pinch_keeps_its_span_and_axis_in_the_scene(self):
        for o in (3, 4):
            for a, b in self.gestures(o)['pinch']:
                _, pa, _ = self.deliver(o, *a, self.PID, 0)
                _, pb, _ = self.deliver(o, *b, self.PID, 0)
                self.assertAlmostEqual(abs(pb[0] - pa[0]), abs(b[0] - a[0]), places=6, msg=o)
                self.assertAlmostEqual(pb[1] - pa[1], 0.0, places=6, msg=o)

    def test_the_injector_reads_display_points(self):
        """cv_iohid_touch_injector_dispatch_decoded (the .m needs the Apple frameworks, so it is not built on the host)"""
        src = INJECTOR.read_text()
        start = src.index('if(count>1||synth_multi){')
        multi, single = src[start:src.index('if(count==1)source=', start)], src[src.index('if(count==1)source=', start):]
        self.assertNotIn('LINUX_DISPLAY_SYNTH_ROTATED', src)
        self.assertIn('long orientation=scene_orientation();', src)
        self.assertIn('if(fl_synth_point(x,y,&x,&y)){error=ERANGE;goto done;}', multi)
        self.assertIn('if(fl_synth_point(x,y,&x,&y)){error=ERANGE;goto done;}', single)
        self.assertIn('fl_synth_in_scene(orientation,route.pid,rotated_pid,panel)', multi)
        self.assertIn('fl_synth_delivered(orientation,in_scene,rx[k],ry[k],&f[k].x,&f[k].y)', multi)
        self.assertLess(multi.index('error=router(f[d].x,f[d].y,0,0,&contact)'), multi.index('fl_synth_delivered('))  # hit-test display
        self.assertIn('fl_synth_delivered(orientation,in_scene,x,y,&deliver_x,&deliver_y)', single)
        self.assertIn('synth_finger[sl].x=rx[k];synth_finger[sl].y=ry[k]', multi)
        self.assertLess(multi.index('fl_synth_delivered(orientation,in_scene,rx[k]'), multi.index('f[k].x+=route.dx'))
        self.assertIn('synth_finger[0].x=x;synth_finger[0].y=y', single)


AXSW = (RUNTIME / 'app-runner/ax_systemwide.m').read_text()
GCA = (RUNTIME / 'arm-genuine-ca/genuine_ca_output.m').read_text()
LISTENER = (RUNTIME / 'arm-uis-initialization/listener.m').read_text()
HOST_SCENE = (RUNTIME / 'arm-frontboard-provider/host_scene.m').read_text()


class DisplaySpaceWiring(unittest.TestCase):
    """#2606: the Objective-C call sites of the display-space contract"""

    def test_the_ax_server_turns_each_context_by_what_displayhost_names(self):
        conv = AXSW[AXSW.index('static id fl_axsw_hosted_conversion'):AXSW.index('// A bounded check of the per-pid path')]
        self.assertIn('fl_axsw_context_orientation(items.count >= 2 ? items[1] : nil)', conv)
        self.assertIn('fl_hosted_turn_rect(orientation, attr == 91503 || attr == 91505, point, &x, &y, &w, &h)', conv)
        self.assertIn('return fl_axctx_answer_orientation(rc, (uint32_t)c, r.context, r.orientation);', AXSW)
        self.assertIn('#define FL_AXCTX_MAGIC 0x43484146u', AXSW)
        self.assertIn('#define CV_AXCTX_MAGIC 0x43484146u', GCA)
        self.assertIn('int32_t orientation; };', AXSW)
        self.assertIn('int32_t orientation;};', GCA)

    def test_displayhost_names_the_contexts_of_the_bound_composition(self):
        self.assertIn('CALayer *dest=container;cvHostedBuilt[cvHostedBuiltN++]=ids[order[k]];', GCA)
        self.assertIn('cvHostedBuiltOrient=container!=root?(int)geometry.interface_orientation:1;', GCA)
        self.assertIn('cvHostedBuiltN=0;cvHostedBuiltOrient=1;cvPanelPublishBuilt();', GCA)   # the next child starts empty
        self.assertIn('fl_axctx_orientation(cvHostedBoundOrient,cv_gca_context_on_unrotated_panel_locked(context))', GCA)
        server = GCA[GCA.index('static void *cv_axhit_main'):GCA.index('static void cv_axhit_start_once')]
        self.assertIn('a.rc=ctx?cv_gca_context_orientation(ctx,&a.orientation):EINVAL;', server)
        self.assertIn('uint32_t ctx=fl_axctx_request_context(q.x,q.y);', server)   # SEC-2618 F4: the tested helper
        # the AX hit server no longer guesses interface points (parityfix-B r14): the points are display points now
        self.assertNotIn('cv_axhit_interface_point', GCA)
        self.assertNotIn('LINUX_DISPLAY_AX_HIT_INTERFACE', GCA)

    def test_testmanagerd_reads_the_interface_orientation(self):
        self.assertIn('@"com.apple.frontboard.orientation-observer"];', LISTENER)
        self.assertIn('[r isEqualToString:@"com.apple.frontboard.orientation-observer"]&&[owner acceptedOrientationObserver:connection]',
                      LISTENER)
        accept = LISTENER[LISTENER.index('- (BOOL)acceptedOrientationObserver:(id)connection {'):]
        self.assertIn('NSClassFromString(@"FBSOrientationServiceSpecification")', accept)
        self.assertIn('[c setInterface:interface];[c setInterfaceTarget:target];[c setQueue:queue];', accept)
        self.assertIn('[genuine mutableCopy]', accept)                  # ManualSession domain: AfterHandshake, as configureOpenConnection:
        self.assertIn('[interface setClientMessagingExpectation:1];', accept)
        self.assertIn('- (void)requestActiveOrientationCompletion:(void (^)(id, NSError *))completion {', LISTENER)
        # every method of FBSOrientationServiceServerInterface (read from FrontBoardServices' protocol metadata; BoardServices
        # traps on a target that lacks one), each completion with (update, error)
        self.assertIn('- (id)requestActiveOrientation {', LISTENER)
        self.assertIn('- (void)registerOrientationInterest:(NSNumber *)interest completion:(void (^)(id, NSError *))completion {', LISTENER)
        self.assertEqual(LISTENER.count('completion(arm_uis_orientation_update(o), nil);'), 2)
        self.assertIn('[remote activeOrientationDidUpdate:update]', LISTENER)
        # the later form of the same service (all four methods, READ from 24B8117 and 24C64): each answer is the state update
        for method in ('- (id)activeInterfaceOrientationStateUpdate {',
                       '- (void)activeInterfaceOrientationStateUpdateWithCompletion:(void (^)(id, NSError *))completion {',
                       '- (void)registerInterestWithCompletion:(void (^)(id, NSError *))completion {', '- (void)unregisterInterest {'):
            self.assertEqual(LISTENER.count(method), 1, method)
        self.assertEqual(LISTENER.count('completion(arm_uis_orientation_state_update(o), nil);'), 2)
        # its two private initialisers are called only with the exact type string that was read, never by name alone
        self.assertIn('arm_uis_typed_method(states, initState, "@32@0:8@16q24")', LISTENER)
        self.assertIn('arm_uis_typed_method(updates, initUpdate, "@48@0:8@16d24q32Q40")', LISTENER)
        self.assertLess(LISTENER.index('if (!identity) return nil;'), LISTENER.index('[states alloc], initState, identity'))
        # a client of the first form is told exactly as before; only a connection that registered in the later form hears the later push
        self.assertIn('} else if (update && [remote respondsToSelector:@selector(activeOrientationDidUpdate:)]) [remote activeOrientationDidUpdate:update];',
                      LISTENER)
        self.assertIn('long live = atomic_load(&cv_live_scene_orientation);', LISTENER)
        self.assertIn('if (!error && want && cv_uis_orientation_changed) cv_uis_orientation_changed(want);', HOST_SCENE)

    def test_the_orientation_observer_is_read_only_and_bounded(self):
        # security read #2606: a client learns the interface orientation and sets nothing; its interest value is only logged
        # as a number; live connections are capped; every answer is an orientation from 1 to 4
        target = LISTENER[LISTENER.index('@implementation ArmOrientationObserverTarget'):]
        target = target[:target.index('@end')]
        self.assertEqual(target.count('\n- ('), 3 + 4)                   # the server methods of both forms, no setter
        self.assertNotIn('interest.description', LISTENER)
        self.assertIn('[interest isKindOfClass:[NSNumber class]] ? interest.longLongValue : -1', target)
        accept = LISTENER[LISTENER.index('- (BOOL)acceptedOrientationObserver:(id)connection {'):]
        # SEC-2618 F2: the count and the reservation are one critical section, before any setup
        self.assertIn('live=armOrientationConnections.count+armOrientationReserved;reserved=live<ARM_ORIENTATION_OBSERVER_MAX;\n'
                      '        if(reserved)armOrientationReserved++;', accept)
        self.assertLess(accept.index('if(reserved)armOrientationReserved++;'), accept.index('configureConnection:^'))
        self.assertIn('if(held)armOrientationReserved--;', accept)                     # given back when setup fails
        close = LISTENER[LISTENER.index('- (void)close {'):]
        close = close[:close.index('\n}\n')]
        self.assertIn('[armOrientationConnections removeAllObjects];}\n      for(id c in obs)[c invalidate];', close)
        # SEC-2618 F3: every per-request line is bounded, and refusals are counted, not recorded one by one
        lines = [x for x in target.splitlines() if 'fprintf(stderr, "frostline-orientation-observer' in x]
        self.assertEqual(len(lines), 3 + 4)
        for x in lines:
            self.assertIn('if (arm_uis_orientation_log_due()) fprintf(', x)
        # SEC-2618 delta R2: the refusal and connection records only at 1, 10, 100, ... (record: keeps 32 events in all)
        self.assertIn('if(fl_record_due(refused))[self record:@{@"event":@"orientation-observer-refused"', accept)
        self.assertIn('if(fl_record_due(connections))[self record:@{@"event":@"orientation-observer-connection"', accept)
        method = accept[:accept.index('\n- (BOOL)acceptedDaemonApplicationSupport:')]
        self.assertEqual(method.count('[self record:'), 2)
        self.assertIn('#define ARM_ORIENTATION_OBSERVER_MAX 8', LISTENER)
        self.assertIn('if (live >= 1 && live <= 4) return live;', LISTENER)
        self.assertIn("return (e && e[0] >= '1' && e[0] <= '4' && !e[1]) ? e[0] - '0' : 1;", LISTENER)


class AxContextRequest(Lib):
    """SEC-2618 F4: the context-orientation request's check (DisplayHost) and the answer's clamp (the AX server)"""

    def test_only_an_integer_context_with_y_zero_is_asked(self):
        for x, y, want in ((1, 0, 1), (5, 0, 5), (4294967295.0, 0, 4294967295), (5, -0.0, 5),
                           (0, 0, 0), (-1, 0, 0), (1.5, 0, 0), (4294967296.0, 0, 0), (math.nan, 0, 0),
                           (math.inf, 0, 0), (-math.inf, 0, 0), (5, 1, 0), (5, math.nan, 0), (5, math.inf, 0)):
            self.assertEqual(self.lib.axreq(x, y), want, (x, y))

    def test_the_answer_turns_only_for_the_context_asked_and_only_by_1_to_4(self):
        for rc, asked, got, o, want in ((0, 5, 5, 3, 3), (0, 5, 5, 4, 4), (0, 5, 5, 2, 2), (0, 5, 5, 1, 1),
                                        (0, 5, 5, 5, 1), (0, 5, 5, 0, 1), (0, 5, 5, -3, 1), (0, 5, 6, 3, 1),
                                        (2, 5, 5, 3, 1), (110, 5, 5, 3, 1)):
            self.assertEqual(self.lib.axans(rc, asked, got, o), want, (rc, asked, got, o))

    def test_per_request_lines_are_bounded(self):
        due = [n for n in range(1, 100001) if self.lib.logdue(n)]
        self.assertEqual(due, list(range(1, 65)) + [100, 1000, 10000, 100000])

    def test_records_are_rarer_than_lines(self):
        self.assertEqual([n for n in range(0, 100001) if self.lib.recorddue(n)], [1, 10, 100, 1000, 10000, 100000])

    def test_the_cast_is_never_out_of_range(self):
        """SEC-2618 delta N1: the request check is built with the float-cast sanitizer, so a request that reaches the uint32_t
        cast out of range (NaN, the infinities, -1, 2^32) aborts instead of passing by luck on one target"""
        src = Path(self.tmp.name) / 'cast.c'
        src.write_text('#include "screen_geometry.h"\n#include <math.h>\n'
                       'int main(void) { const double x[] = {NAN, INFINITY, -INFINITY, -1, 0, 0.5, 1.5, 4294967296.0, 1e300, -1e300,'
                       ' 4294967295.0, 1, 5};\n'
                       ' unsigned long long sum = 0; for (unsigned i = 0; i < sizeof x / sizeof x[0]; i++) sum += fl_axctx_request_context(x[i], 0);\n'
                       ' return sum == 4294967295ULL + 1 + 5 ? 0 : 3; }\n')
        exe = Path(self.tmp.name) / 'cast'
        subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-O1', '-fsanitize=float-cast-overflow', '-fno-sanitize-recover=all',
                        '-I', str(HERE), str(src), '-o', str(exe), '-lm'], check=True)
        run = subprocess.run([str(exe)], capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stderr), (0, ''))


class AxHitServer(unittest.TestCase):
    """SEC-2618 F1: DisplayHost's AX hit server (genuine_ca_output.m, the real loop compiled on the host with stub lookups) is one
    thread for every client. A client that sends part of a request, or never reads its answers, must not block the others:
    since #2606 every XCTest hosted conversion asks it."""

    @classmethod
    def setUpClass(cls):
        start = GCA.index('#define CV_AXHIT_MAGIC')
        loop = GCA[start:GCA.index('static void cv_axhit_start_once')]
        cls.tmp = tempfile.TemporaryDirectory(prefix='axhit-', dir='/tmp')   # a short socket path (sun_path is 108 bytes)
        src = Path(cls.tmp.name) / 'axhit.c'
        src.write_text(
            '#define _GNU_SOURCE\n#include <errno.h>\n#include <math.h>\n#include <poll.h>\n#include <pthread.h>\n'
            '#include <stdint.h>\n#include <stdio.h>\n#include <string.h>\n#include <sys/socket.h>\n#include <time.h>\n'
            '#include <unistd.h>\n#include "screen_geometry.h"\n'
            '#define fprintf(...) ((void)0)\ntypedef unsigned long NSUInteger;\n#define CVGCAOwnedPortraitMaxLayers 64\n'
            'static int cv_gca_hit_test(double x, double y, uint32_t *c, int *pid) { (void)x; (void)y; *c = 7; *pid = 42; return 0; }\n'
            + loop +
            'static int cv_gca_context_orientation(uint32_t c, int *o) { if (c == 5) { *o = 3; return 0; } return ENOENT; }\n'
            'int t_start(int fd) { pthread_t t; int rc = pthread_create(&t, NULL, cv_axhit_main, (void *)(intptr_t)fd);'
            ' if (!rc) pthread_detach(t); return rc; }\n')
        lib = Path(cls.tmp.name) / 'axhit.so'
        subprocess.run([os.environ.get('CC', 'cc'), '-std=gnu11', '-shared', '-fPIC', '-w', '-I', str(HERE), str(src), '-o', str(lib),
                        '-lm', '-lpthread'], check=True)
        cls.lib = ctypes.CDLL(str(lib))
        cls.path = str(Path(cls.tmp.name) / 's')
        cls.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        cls.listener.bind(cls.path)
        cls.listener.listen(8)
        assert cls.lib.t_start(cls.listener.fileno()) == 0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()   # the server thread stays in poll on the listener; the process exit ends it

    def client(self):
        c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        c.settimeout(2.0)
        c.connect(self.path)
        self.addCleanup(c.close)
        return c

    def ask(self, c, magic, x, y, seq=1):
        c.sendall(struct.pack('=IIdd', magic, seq, x, y))
        got = b''
        while len(got) < 24:
            part = c.recv(24 - len(got))
            self.assertTrue(part, 'the server closed the connection')
            got += part
        return struct.unpack('=IIiIii', got)

    def test_answers(self):
        c = self.client()
        self.assertEqual(self.ask(c, 0x54484146, 10.0, 20.0), (0x54484146, 1, 0, 7, 42, 0))   # hit test
        self.assertEqual(self.ask(c, 0x43484146, 5.0, 0.0, 2), (0x43484146, 2, 0, 5, 0, 3))   # context orientation
        self.assertEqual(self.ask(c, 0x43484146, 9.0, 0.0, 3)[2], 2)                           # ENOENT
        self.assertEqual(self.ask(c, 0x43484146, math.nan, 0.0, 4)[2:6], (22, 0, 0, 1))         # EINVAL, identity

    def test_a_client_that_sends_part_of_a_request_does_not_block_another(self):
        stalled = self.client()
        stalled.sendall(b'FAH')
        time.sleep(0.1)   # the server is reading the stalled request now
        t0 = time.monotonic()
        self.assertEqual(self.ask(self.client(), 0x43484146, 5.0, 0.0)[2:6], (0, 5, 0, 3))
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(stalled.recv(1), b'')   # and the stalled client was closed

    def test_stalls_do_not_add_up_past_the_ax_servers_patience(self):
        """SEC-2618 delta R1: clients are served one after another, so stalls add up. A blocker holds the server while six more
        clients send part of a request and a good client asks; the good one is served after all six stalls, and must still be
        answered well inside the AX server's 1 s patience (fl_axhit_io)."""
        time.sleep(0.3)   # the earlier tests' clients are closed and dropped
        blocker, *stallers = [self.client() for _ in range(7)]
        good = self.client()
        time.sleep(0.3)   # all eight accepted, in this order
        blocker.sendall(b'FAH')
        time.sleep(0.01)  # the server is reading the blocker's request now
        for s in stallers:
            s.sendall(b'FAH')
        t0 = time.monotonic()
        self.assertEqual(self.ask(good, 0x43484146, 5.0, 0.0)[2:6], (0, 5, 0, 3))
        self.assertLess(time.monotonic() - t0, 0.8)

    def test_a_client_that_never_reads_its_answers_does_not_block_another(self):
        flood = self.client()
        flood.setblocking(False)
        sent = 0
        try:
            while sent < 20000:
                flood.send(struct.pack('=IIdd', 0x54484146, sent, 1.0, 1.0))
                sent += 1
        except BlockingIOError:
            pass
        time.sleep(0.3)
        t0 = time.monotonic()
        self.assertEqual(self.ask(self.client(), 0x54484146, 10.0, 20.0)[2:5], (0, 7, 42))
        self.assertLess(time.monotonic() - t0, 1.5)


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
        # on a phone with two screens the lit one has its say (host.interface_for); every other phone's interface is what it is asked for
        rotate = ast.parse((root / 'canon/stack/tools/frostline_commands/input.py').read_text())
        line = next(n for n in ast.walk(rotate) if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'expect')
        one = SimpleNamespace(interface_for=lambda _session, held: held)
        expect = eval('lambda d: ' + ast.unparse(line.value), {'host': one, 's': None})
        self.assertEqual({d: expect(d) or 0 for d in range(0, 8)}, {d: self.lib.iface(d) for d in range(0, 8)})

if __name__ == '__main__':
    unittest.main()
