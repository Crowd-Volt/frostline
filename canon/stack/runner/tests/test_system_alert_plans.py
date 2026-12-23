"""Which plans a system alert takes (runtime/arm-iohid-transport/iohid_touch_injector.m, system_alert_takes).

A permission prompt is modal: while it is up a tap, a swipe or a key reaches the alert and not the app. `device appearance` and
`device rotate` travel as plans too, and the alert took them as well: nothing changed and the call answered `no-effect` after
its whole wait. This compiles the injector's own text (the plan structs, then system_alert_takes) into a host program with an
alert that is always up. The second test takes the exception out again and requires the harness to fail.
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
INJECTOR = ROOT / 'runtime/arm-iohid-transport/iohid_touch_injector.m'
CC = shutil.which('cc')

HARNESS = r'''
#include <stdint.h>
#include <stdio.h>
#include <string.h>
@STRUCTS@
static int asked;
@CALLER@
int cv_system_alert_consume(double dx, double dy, double ux, double uy) { (void)dx; (void)dy; (void)ux; (void)uy; asked++; return 1; }

static struct cv_plan plan;
static int takes(int n, const uint32_t *kinds) {
    memset(&plan, 0, sizeof plan);
    plan.header.step_count = (uint32_t)n;
    for (int k = 0; k < n; ++k) { plan.steps[k].kind = kinds[k]; plan.steps[k].arg = 2; }
    asked = 0;
    int taken = system_alert_takes(&plan);
    return taken == asked ? taken : -1;
}
#define CHECK(want, ...) do { const uint32_t k[] = {__VA_ARGS__}; int got = takes((int)(sizeof k / sizeof k[0]), k); \
    if (got != want) { fails++; printf("%s: %d, not %d\n", #__VA_ARGS__, got, want); } } while (0)
int main(void) {
    int fails = 0;
    CHECK(0, CV_STEP_APPEARANCE);
    CHECK(0, CV_STEP_DEVICE_ORIENTATION);
    CHECK(1, CV_STEP_DOWN, CV_STEP_UP);
    CHECK(1, CV_STEP_DOWN, CV_STEP_MOVE, CV_STEP_UP);
    CHECK(1, CV_STEP_KEY_DOWN, CV_STEP_KEY_UP);
    CHECK(1, CV_STEP_TOUCH_FRAME, CV_STEP_FINGER);
    CHECK(1, CV_STEP_APPEARANCE, CV_STEP_DOWN);   /* a setting is a plan's only step: anything else is input */
    return fails != 0;
}
'''


def extract(text):
    structs = text[text.index('enum {\n    CV_PLAN_MAGIC'):text.index('struct injector {')]
    start = text.index('/* lab 2 C47: a system alert hosted by DisplayHost')
    end = text.index('\n}\n', text.index('static int system_alert_takes(')) + 3
    return structs, text[start:end]


@unittest.skipUnless(CC and INJECTOR.is_file(), 'needs cc and the runtime sources')
class SystemAlertPlans(unittest.TestCase):
    def run_harness(self, text):
        structs, caller = extract(text)
        with tempfile.TemporaryDirectory() as d:
            source, program = Path(d) / 'plans.c', Path(d) / 'plans'
            source.write_text(HARNESS.replace('@STRUCTS@', structs).replace('@CALLER@', caller.replace('__attribute__((weak)) int', '__attribute__((unused)) static int weak_default_', 1).replace('weak_default_ cv_system_alert_consume', 'weak_default')
                              .replace('static int plan_is_setting', 'int cv_system_alert_consume(double, double, double, double);\nstatic int plan_is_setting', 1)))
            subprocess.run([CC, '-std=gnu11', '-Wall', '-Werror', str(source), '-o', str(program)], check=True, capture_output=True, text=True)
            return subprocess.run([str(program)], capture_output=True, text=True)

    def test_an_alert_takes_input_and_leaves_the_settings(self):
        done = self.run_harness(INJECTOR.read_text())
        self.assertEqual((done.returncode, done.stdout), (0, ''))

    def test_the_harness_fails_when_the_alert_takes_everything(self):
        text = INJECTOR.read_text()
        self.assertIn('    if (plan_is_setting(plan)) return 0;\n', text)
        done = self.run_harness(text.replace('    if (plan_is_setting(plan)) return 0;\n', '    (void)plan_is_setting;\n'))
        self.assertEqual(done.returncode, 1)
        self.assertIn('CV_STEP_APPEARANCE: 1, not 0', done.stdout)


if __name__ == '__main__':
    unittest.main()
