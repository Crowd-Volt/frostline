"""A touch from outside waits for the finger of a running UI test (iohid_touch_injector.m wait_for_test_finger).

Both are one finger to UIKit, so a touch that starts while the test's finger is down is felt by nobody. The function is cut out of the
injector and compiled with a clock that only its own waiting moves; where it is asked is read from the source."""
import ctypes
import subprocess
import tempfile
import unittest
from pathlib import Path

INJECTOR = Path(__file__).resolve().parents[1] / 'iohid_touch_injector.m'
SHIM = '''#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <string.h>
#define CV_MAX_FINGERS 5
typedef int BOOL;
enum { NO, YES };
typedef struct { uint32_t numer, denom; } mach_timebase_info_data_t;
static uint64_t clock_ticks, lift_at;   /* 24 MHz, as on the machine: a tick is 125/3 ns */
int scale = 1;
static int host_ms(int ms) { return ms / scale; }
double slow = 1;   /* how much longer than asked a sleep takes; 0: a take holds the clock */
static void mach_timebase_info(mach_timebase_info_data_t *t) { t->numer = 125; t->denom = 3; }
static uint64_t mach_absolute_time(void) { return clock_ticks; }
static pthread_mutex_t decoded_input_lock = PTHREAD_MUTEX_INITIALIZER;
static struct { BOOL on; long identity; double x, y; } synth_finger[CV_MAX_FINGERS];
static BOOL synth_multi, synth_touching;
static uint64_t synth_touching_since;
static void usleep(unsigned us) {
    if (pthread_mutex_trylock(&decoded_input_lock)) __builtin_trap();   /* it never sleeps with the test's lock */
    clock_ticks += (uint64_t)(us * 24 * slow);
    if (lift_at && clock_ticks >= lift_at) { synth_touching = NO; synth_touching_since = 0; }
    pthread_mutex_unlock(&decoded_input_lock);
}
'''
CALL = '''
/* the test's finger went down DOWN_S seconds ago and is lifted after LIFT_S more (both 0: never down, never lifted) */
int waits(double down_s, double lift_s, double *took) {
    clock_ticks = 24000000ull * 100;
    synth_touching = synth_multi = synth_finger[0].on = down_s > 0;
    synth_touching_since = down_s > 0 ? clock_ticks - (uint64_t)(down_s * 24e6) : 0;
    lift_at = lift_s > 0 ? clock_ticks + (uint64_t)(lift_s * 24e6) : 0;
    uint64_t began = clock_ticks;
    int rc = wait_for_test_finger();
    *took = (clock_ticks - began) / 24e6;
    return rc;
}
int still_down(void) { return synth_touching || synth_multi || synth_finger[0].on || synth_touching_since; }
'''


class TestFingerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = INJECTOR.read_text()
        start = cls.text.index('enum { SYNTH_FINGER_WAIT_MS')
        tmp = tempfile.TemporaryDirectory(prefix='test-finger-')
        cls.addClassCleanup(tmp.cleanup)
        (Path(tmp.name) / 't.c').write_text(SHIM + cls.text[start:cls.text.index('\n}\n', start) + 3] + CALL)
        lib = f'{tmp.name}/t.so'
        subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-shared', '-fPIC', '-o', lib, f'{tmp.name}/t.c'], check=True, capture_output=True, text=True)
        cls.c = ctypes.CDLL(lib)
        cls.c.waits.argtypes = [ctypes.c_double, ctypes.c_double, ctypes.POINTER(ctypes.c_double)]

    def waits(self, down, lift):
        took = ctypes.c_double()
        return self.c.waits(down, lift, ctypes.byref(took)), took.value

    def test_without_a_test_it_costs_nothing(self):
        self.assertEqual(self.waits(0, 0), (0, 0.0))

    def test_it_goes_as_soon_as_the_test_lifts_its_finger(self):
        rc, took = self.waits(0.02, 0.045)   # a tap of XCTest is about 65 ms long
        self.assertEqual(rc, 0)
        self.assertTrue(0.045 <= took <= 0.048, took)

    def test_a_long_press_of_the_test_is_not_broken(self):
        rc, took = self.waits(0.5, 0)
        self.assertNotEqual(rc, 0)
        self.assertTrue(3.0 <= took <= 3.1, took)
        self.assertTrue(self.c.still_down())

    def test_three_seconds_are_three_on_a_busy_machine_and_under_a_held_clock(self):
        slow = ctypes.c_double.in_dll(self.c, 'slow')
        self.addCleanup(setattr, slow, 'value', 1)
        slow.value = 5   # each sleep of 2 ms takes 10: counted by sleeps alone it was 15 s, and the sender gives up after 10
        rc, took = self.waits(0.5, 0)
        self.assertNotEqual(rc, 0)
        self.assertTrue(3.0 <= took <= 3.1, took)
        slow.value = 0
        self.assertNotEqual(self.waits(0.5, 0)[0], 0)   # it comes back

    def test_three_seconds_are_the_hosts_with_a_time_scale(self):
        scale = ctypes.c_int.in_dll(self.c, 'scale')
        self.addCleanup(setattr, scale, 'value', 1)
        scale.value = 10   # the device's clock is ten times slower, and the sender waits its 10 s all the same
        rc, took = self.waits(0.5, 0)
        self.assertNotEqual(rc, 0)
        self.assertTrue(0.3 <= took <= 0.31, took)

    def test_a_finger_left_behind_by_a_test_that_ended_is_given_up(self):
        self.assertEqual(self.waits(31, 0), (0, 0.0))
        self.assertFalse(self.c.still_down())

    def test_only_a_touch_that_starts_waits_and_the_test_never_does(self):
        plan = self.text[self.text.index('static int run_plan('):self.text.index('/* Outcome file for the driver')]
        self.assertIn('if (plan_anchor(plan, &px, &py, &keys_only) && !keys_only && wait_for_test_finger())', plan)
        self.assertLess(plan.index('wait_for_test_finger()'), plan.index('router(ax, ay'))   # before the place under the finger is looked up
        self.assertEqual(self.text.count('wait_for_test_finger()'), 1)
        self.assertIn('if (error == PLAN_FINGER_DOWN) { write_result(index, "finger-down", EBUSY); continue; }', self.text)
        decoded = self.text[self.text.index('int cv_iohid_touch_injector_dispatch_decoded('):self.text.index('enum { SYNTH_FINGER_WAIT_MS')]
        self.assertIn('if(!synth_touching)synth_touching_since=0;else if(!synth_touching_since)synth_touching_since=ticks;', decoded)
        for noted in ('if(!error&&type==11)synth_touching=phase!=2;', 'synth_touching=synth_multi;'):   # one finger, and several
            self.assertEqual(decoded.count(noted), 1)


if __name__ == '__main__':
    unittest.main()
