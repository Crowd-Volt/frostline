"""Which window an input plan goes to (screen_geometry.h fl_input_window; genuine_ca_output.m, iohid_touch_injector.m).

A plan carries the number of the app's window. After `relaunch --until first-ui` that was still the ended app's, and every later touch
was answered "done" although nothing on the screen had that number (MEASURED on iOS 26.5: 0 of 4 taps arrived, 8 of 8 with the right
one). The rule is compiled and called here; that the injector asks it before it sends anything is read from the source."""
import ctypes
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
INJECTOR = HERE.parent / 'iohid_touch_injector.m'
GEOMETRY = HERE.parents[1] / 'arm-display/screen_geometry.h'
COMPOSITOR = HERE.parents[1] / 'arm-genuine-ca/genuine_ca_output.m'
SOURCE = '''#include "screen_geometry.h"
uint32_t window(uint32_t asked, long app, const uint32_t *ids, const int *pids, const double *levels, unsigned n) {
    return fl_input_window(asked, app, ids, pids, levels, n);
}
'''
HELD = '''#include <stdint.h>
static uint32_t now = 500, gone;   /* the app's window of this moment, and the one that exists no more */
static int window_gone(uint32_t w) { return w == gone; }
static uint32_t input_window(uint32_t context, long pid) { (void)context; (void)pid; return now; }
struct token { unsigned val[8]; };
void set(uint32_t the_apps, uint32_t dead) { now = the_apps; gone = dead; }
uint32_t part(int down, int touches, int lifts) {
    uint32_t context = 1; struct token audit = {{0}};
    RULE
    return window;
}
'''
APP, SHEET, OLD = 70, 71, 60   # pids: the app, a view service beside it, the app before it


class InputWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='input-window-')
        cls.addClassCleanup(tmp.cleanup)
        (Path(tmp.name) / 't.c').write_text(SOURCE)
        lib = f'{tmp.name}/t.so'
        subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-shared', '-fPIC', '-I', str(GEOMETRY.parent), '-o', lib,
                        f'{tmp.name}/t.c'], check=True, capture_output=True, text=True)
        cls.c = ctypes.CDLL(lib)
        cls.c.window.argtypes = [ctypes.c_uint32, ctypes.c_long, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_int),
                                 ctypes.POINTER(ctypes.c_double), ctypes.c_uint]
        cls.c.window.restype = ctypes.c_uint32

    def goes_to(self, asked, screen, app=APP):
        """the window a plan for ASKED goes to; SCREEN is (number, pid) or (number, pid, level) for each window, the lowest level first"""
        n = len(screen)
        ids, pids, levels = zip(*[(*w, 0.0)[:3] for w in screen or [(0, 0)]])
        return self.c.window(asked, app, (ctypes.c_uint32 * len(ids))(*ids), (ctypes.c_int * len(ids))(*pids), (ctypes.c_double * len(ids))(*levels), n)

    def test_the_apps_own_window_stays_what_was_asked(self):
        self.assertEqual(self.goes_to(500, [(500, APP)]), 500)
        self.assertEqual(self.goes_to(501, [(500, APP), (501, APP), (900, SHEET)]), 501)   # also when it is not the lowest one

    def test_a_number_nobody_has_goes_to_the_apps_lowest_window(self):
        self.assertEqual(self.goes_to(400, [(500, APP), (501, APP)]), 500)
        self.assertEqual(self.goes_to(400, [(900, SHEET), (500, APP)]), 500)   # never to another process's window

    def test_the_ended_apps_picture_is_not_a_window_of_the_new_app(self):
        # an app replaced alone: the old picture can stay on the screen until the new app draws
        self.assertEqual(self.goes_to(400, [(400, OLD), (500, APP)]), 500)

    def test_an_app_without_a_window_takes_nothing(self):
        self.assertEqual(self.goes_to(400, [(400, -1)]), 0)   # its last picture is still there, its window is not
        self.assertEqual(self.goes_to(400, [(400, -1), (900, SHEET)]), 0)
        self.assertEqual(self.goes_to(400, [(900, SHEET)]), 0)
        self.assertEqual(self.goes_to(400, [(900, 0)]), 0)

    def test_our_status_bar_and_the_keyboard_are_no_window_of_the_app(self):
        # both live in the app's process; what the screen was made of after the app closed its window: 1444176747@1000 alone (iOS 26.5)
        self.assertEqual(self.goes_to(400, [(700, APP, 1000.0)]), 0)
        self.assertEqual(self.goes_to(400, [(700, APP, 1000.0), (800, APP, 1e7)]), 0)
        self.assertEqual(self.goes_to(400, [(500, APP, 0.0), (700, APP, 1000.0)]), 500)
        self.assertEqual(self.goes_to(400, [(600, APP, 999.0), (700, APP, 1000.0)]), 600)   # an app may have its only window above the ordinary level
        self.assertEqual(self.goes_to(700, [(500, APP, 0.0), (700, APP, 1000.0)]), 700)   # who asks for one of them gets it

    def test_an_app_that_shows_only_an_alerts_window_has_a_window(self):
        self.assertEqual(self.goes_to(400, [(700, APP, 1000.0), (600, APP, 2000.0)]), 600)
        self.assertEqual(self.goes_to(400, [(600, APP, 2000.0), (601, APP, 2001.0), (800, APP, 1e7)]), 600)
        self.assertEqual(self.goes_to(400, [(500, APP, 0.0), (600, APP, 2000.0)]), 500)   # an ordinary one goes first
        self.assertEqual(self.goes_to(400, [(700, APP, 1000.0), (600, SHEET, 2000.0)]), 0)

    def test_what_is_not_known_stays_as_it_was(self):
        self.assertEqual(self.goes_to(400, []), 400)   # no scene is bound yet
        self.assertEqual(self.goes_to(400, [(400, 0)]), 400)   # on the screen, and nobody can say whose
        self.assertEqual(self.goes_to(400, [(400, SHEET)]), 400)
        self.assertEqual(self.goes_to(400, [(900, 0)], app=0), 0)   # an unknown app is not the owner of a window nobody owns

    def test_a_finger_that_is_held_keeps_its_window_and_never_ends_up_in_another(self):
        text = INJECTOR.read_text()
        rule = text[text.index('        static uint32_t down_window;'):text.index('        if (!window) {')]
        rule = ''.join(line for line in rule.splitlines(True) if 'plan_anchor' not in line)   # which part it is comes from the test
        with tempfile.TemporaryDirectory(prefix='input-held-') as d:
            (Path(d) / 't.c').write_text(HELD.replace('RULE', rule))
            subprocess.run(['cc', '-O1', '-Wall', '-Werror', '-shared', '-fPIC', '-o', f'{d}/t.so', f'{d}/t.c'], check=True, capture_output=True, text=True)
            c = ctypes.CDLL(f'{d}/t.so')
        down, move, lift, key = (1, 1, 0), (0, 1, 0), (0, 1, 1), (0, 0, 0)
        self.assertEqual([c.part(*p) for p in (down, move)], [500, 500])
        c.set(501, 0)   # the app shows another window; the first one still exists
        self.assertEqual([c.part(*p) for p in (move, key, lift, down, lift)], [500, 501, 500, 501, 501])
        c.part(*down)
        c.set(502, 501)   # now the finger's window is gone
        self.assertEqual([c.part(*p) for p in (move, lift, lift, key)], [0, 0, 0, 502])   # a lift sent twice hears it twice
        self.assertEqual([c.part(*p) for p in (down, lift)], [502, 502])
        c.set(503, 0)
        self.assertEqual(c.part(*move), 503)   # once the finger is up, its window is forgotten
        self.assertEqual(c.part(1, 1, 1), 503)   # a whole tap in one plan

    def test_the_injector_asks_before_it_sends_and_says_when_nothing_took_it(self):
        text = INJECTOR.read_text()
        plan = text[text.index('static int run_plan('):text.index('/* Outcome file for the driver')]
        asked, first_send = plan.index('input_window(context, (long)audit.val[5])'), plan.index('cv_iohid_transport_publish(')
        self.assertLess(plan.index('i->read_live_lease('), asked)
        self.assertLess(asked, first_send)
        self.assertIn('if (i != &routed)', plan[:asked])   # a plan for a view service has its window from the hit test
        # a live drag keeps its window as long as that exists, shown or not; the plan that lifts the finger ends it
        self.assertIn('touches && !down && down_window ? (window_gone(down_window) ? 0 : down_window) : input_window(', plan)
        self.assertLess(plan.index('if (down) down_window = window;'), plan.index('if (lifts && window) down_window = 0;'))
        self.assertIn('return cvWindowOwners(&context,&pid,1)&&pid==-1;', COMPOSITOR.read_text())
        self.assertIn('if (error == PLAN_NO_WINDOW) { write_result(index, "no-window", ENXIO); continue; }', text)
        self.assertIn('return fl_input_window(asked,pid,ids,pids,levels,(unsigned)n);', COMPOSITOR.read_text())
        self.assertRegex(COMPOSITOR.read_text(), r'cvHostedBuiltLevel\[cvHostedBuiltN\]=levels\[order\[k\]\];\s+CALayer \*dest=container;cvHostedBuilt\[cvHostedBuiltN\+\+\]')
        self.assertIn('memcpy(cvHostedBoundLevel,cvHostedBuiltLevel,sizeof(cvHostedBoundLevel));', COMPOSITOR.read_text())
        self.assertIn('pids[k]=c?ctxPid(c):-1;', COMPOSITOR.read_text())


if __name__ == '__main__':
    unittest.main()
