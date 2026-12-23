"""The HID edge flags of our own touches (screen_geometry.h fl_edge_flags, fl_edge_of_touch; iohid_touch_injector.m).

UIScreenEdgePanGestureRecognizer reads the flags, not the place: a touch without them never starts an edge swipe. The rule is
Recap's for its synthetic touches (iOS 26.5): the outer hundredth of the portrait display on each side. MEASURED with XCTest
(lab 4 t129): a drag from x = 0 carries 0x8040000 above the ordinary bits. Host-only: the header is compiled and called; that the
two places which make a plan's touch use it is read from the source."""
import ctypes
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
INJECTOR = HERE.parent / 'iohid_touch_injector.m'
GEOMETRY = HERE.parents[1] / 'arm-display/screen_geometry.h'
LEFT, TOP, RIGHT, BOTTOM, ANY = 0x8000000, 0x2000000, 0x4000000, 0x1000000, 0x40000
SOURCE = '''#include "screen_geometry.h"
uint32_t flags(double x, double y) { return fl_edge_flags(x, y); }
uint32_t touch(uint32_t *kept, int phase, double x, double y) { return fl_edge_of_touch(kept, phase, x, y); }
'''


def build(tmp, header=None):
    (Path(tmp) / 'screen_geometry.h').write_text(header or GEOMETRY.read_text())
    (Path(tmp) / 't.c').write_text(SOURCE)
    lib = f'{tmp}/t.so'
    subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-shared', '-fPIC', '-o', lib, f'{tmp}/t.c'],
                   check=True, capture_output=True, text=True)
    c = ctypes.CDLL(lib)
    c.flags.argtypes, c.flags.restype = [ctypes.c_double] * 2, ctypes.c_uint32
    c.touch.argtypes, c.touch.restype = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_int, ctypes.c_double, ctypes.c_double], ctypes.c_uint32
    return c


class EdgeFlagsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='edge-flags-')
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def screen(self, size=None):
        env = {k: v for k, v in os.environ.items() if k != 'FROSTLINE_SCREEN_PT'}
        patch = mock.patch.dict(os.environ, {**env, **({'FROSTLINE_SCREEN_PT': size} if size else {})}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.setdefault('PATH', '/usr/bin:/bin')
        return build(self.tmp)

    def test_each_side_and_the_corners(self):
        c = self.screen()
        for name, point, want in [
                ('left', (3, 450), LEFT | ANY), ('the very edge', (0, 450), 0x8040000), ('just inside the hundredth', (4.01, 450), LEFT | ANY),
                ('just outside it', (4.03, 450), 0), ('right', (399, 450), RIGHT | ANY), ('just left of the right one', (397.9, 450), 0),
                ('top', (200, 8), TOP | ANY), ('below it', (200, 9), 0), ('bottom', (200, 870), BOTTOM | ANY), ('the tab bar', (200, 850), 0),
                ('a corner', (1, 1), LEFT | TOP | ANY), ('the middle', (201, 437), 0)]:
            with self.subTest(name):
                self.assertEqual(hex(c.flags(*point)), hex(want))

    def test_the_hundredth_is_the_devices_own(self):
        c = self.screen('440,956')
        self.assertEqual((c.flags(4.3, 400), c.flags(4.5, 400), c.flags(435.7, 400)), (LEFT | ANY, 0, RIGHT | ANY))

    def test_the_flags_stay_for_the_whole_touch_and_no_longer(self):
        c, kept = self.screen(), ctypes.c_uint32(0)
        swipe = [c.touch(kept, *s) for s in [(0, 3, 450), (1, 40, 450), (3, 40, 450), (1, 200, 450), (2, 201, 450)]]
        self.assertEqual(swipe, [LEFT | ANY] * 5)
        inside = [c.touch(kept, *s) for s in [(0, 200, 450), (1, 2, 450), (2, 2, 450)]]
        self.assertEqual(inside, [0, 0, 0], 'a drag that ends at the edge did not come in over it')

    def test_a_plans_touches_carry_them(self):
        source = INJECTOR.read_text()
        body = source[source.index('static int run_plan('):]
        body = body[:body.index('\n}\n')]
        self.assertRegex(body, r'make_touch\(context, tx, ty,[^;]*fl_edge_of_touch\(&plan_edges\[0\], phase, s->x, s->y\)\)')
        self.assertRegex(body, r'fl_edge_of_touch\(&plan_edges\[q->arg\], \(int\)q->reserved, q->x, q->y\)\}')
        many = source[source.index('static CVTouchEventRef make_multitouch('):]
        many = many[:many.index('\n}\n')]
        self.assertEqual(len(re.findall(r'\| fingers\[i\]\.edge;', many)), 2, "the finger's own event and the hand's")


if __name__ == '__main__':
    unittest.main()
