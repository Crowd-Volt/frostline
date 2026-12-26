"""Host tests (ASan/UBSan, with mutation checks) for the motion stand-in (steal-shims, a port of x86Sim's simmotion.m):
runtime/linux-ui-observer/fl_motion_sample.h (the command's sample and the attitude arithmetic) and how motion_sim.m,
text_input.m and run.py use it.

1. Sample: sensor-motion's "set" text is exactly 16 finite numbers separated by single spaces; the quaternion is
   normalized and one far from unit length is refused; values past a phone's widest sensor ranges are refused, never
   clamped. The rest sample is face up and still.
2. Attitude: the yaw taken away by unyaw reads 0 and keeps roll and pitch; heading of the rest attitude is 270 (the
   right edge points north, so the top points west), and a quarter turn moves it by 90.
3. Mutation: removing each check in a copy of the header makes the test program fail.
4. Whose process: fl_app_name.h, compiled as each library has it, with the environments that launcher.c gives.
5. Wiring: motion_sim.m serves the header's sample, only in apps whose bundle id is not Apple's, and checks CoreMotion's
   initializer type encodings before it replaces anything; text_input.m routes sensor-motion to it in both libraries;
   run.py links it into both (test_app_code_pieces.py).
On a lab only: an app reads the sample `frostline device motion set` sent."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
OBS = REPO / 'runtime' / 'linux-ui-observer'
HEADER = OBS / 'fl_motion_sample.h'
SHIM = OBS / 'motion_sim.m'
TEXT_INPUT = REPO / 'runtime' / 'app-runner' / 'text_input.m'
RUN = REPO / 'runtime' / 'app-runner' / 'run.py'

PROGRAM = r'''
#include <stdio.h>
#include "fl_motion_sample.h"
static int failed;
#define EXPECT(cond) do { if (!(cond)) { printf("line %d: %s\n", __LINE__, #cond); failed = 1; } } while (0)
#define NEAR(a, b) (fabs((double)(a) - (double)(b)) < 1e-6)
static const char *ok = "1 0 0 0 0.1 -0.2 0.3 1 2 3 22 0 -42 0.1 -0.2 -0.7";
static int parses(const char *t) { fl_motion_sample s; return fl_motion_parse(t, &s); }
static double roll_of(const double *q) { return atan2(2 * (q[0] * q[2] - q[1] * q[3]), 1 - 2 * (q[1] * q[1] + q[2] * q[2])); }
static double pitch_of(const double *q) { return asin(2 * (q[1] * q[0] + q[2] * q[3])); }
int main(void) {
    fl_motion_sample s = fl_motion_rest;
    EXPECT(fl_motion_parse(ok, &s));
    EXPECT(NEAR(s.q[0], 1) && NEAR(s.ua[1], -0.2) && NEAR(s.rr[2], 3) && NEAR(s.mf[0], 22) && NEAR(s.acc[2], -0.7));
    /* normalized */
    EXPECT(fl_motion_parse("0 0 0 1.5 0 0 0 0 0 0 0 0 0 0 0 -1", &s));
    EXPECT(NEAR(s.q[3], 1) && NEAR(s.q[0], 0));
    /* refused, and *out left alone */
    fl_motion_sample keep = fl_motion_rest, t = keep;
    EXPECT(!fl_motion_parse("1 0 0 0 0 0 0 0 0 0 0 0 0 0 0", &t));                 /* 15 numbers */
    EXPECT(!memcmp(&t, &keep, sizeof t));
    EXPECT(!parses("1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 -1 0"));                          /* 17 */
    EXPECT(!parses("1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 -1 "));                           /* trailing blank */
    EXPECT(!parses(" 1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 -1"));                           /* leading blank */
    EXPECT(!parses("1  0 0 0 0 0 0 0 0 0 0 0 0 0 0 -1"));                           /* two blanks */
    EXPECT(!parses("1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 nan"));
    EXPECT(!parses("1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 -inf"));
    EXPECT(!parses("1 0 0 0 -nan 0 0 0 0 0 0 0 0 0 0 -1"));                        /* a NaN passes every range compare */
    EXPECT(!parses("1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1e999"));                         /* overflows to inf */
    EXPECT(!parses("1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 +1"));
    EXPECT(!parses("1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 -1\n"));
    EXPECT(!parses("0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 -1"));                            /* no attitude */
    EXPECT(!parses("3 0 0 0 0 0 0 0 0 0 0 0 0 0 0 -1"));                            /* far from unit */
    EXPECT(!parses("1 0 0 0 16.5 0 0 0 0 0 0 0 0 0 0 -1"));                         /* user acceleration past 16 g */
    EXPECT(!parses("1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 -17"));                           /* accelerometer past 16 g */
    EXPECT(!parses("1 0 0 0 0 0 0 0 -36 0 0 0 0 0 0 -1"));                          /* rotation past 35 rad/s */
    EXPECT(!parses("1 0 0 0 0 0 0 0 0 0 0 5001 0 0 0 -1"));                         /* field past 5000 uT */
    EXPECT(parses("1 0 0 0 16 0 0 0 0 35 0 0 -5000 0 0 -16"));                      /* the limits themselves */
    EXPECT(!fl_motion_parse(NULL, &t));
    /* rest: face up, still */
    EXPECT(fl_motion_rest.q[0] == 1 && fl_motion_rest.acc[2] == -1 && fl_motion_rest.mf[0] == 22 && fl_motion_rest.mf[2] == -42);
    EXPECT(NEAR(fl_motion_heading_of(fl_motion_rest.q), 270));
    /* yaw: a quarter turn about the vertical reads 90 degrees, unyaw takes it away and keeps roll and pitch */
    double h = M_PI / 4, qz[4] = { cos(h), 0, 0, sin(h) };
    EXPECT(NEAR(fl_motion_yaw_of(qz), M_PI / 2));
    EXPECT(NEAR(fl_motion_heading_of(qz), 180));
    double c = cos(0.3), sn = sin(0.3), a = cos(0.2), b = sin(0.2), yz = cos(0.6), ys = sin(0.6);
    /* yaw 1.2 * pitch 0.6 * roll 0.4 (Z-X-Y), as the host composes it */
    double p[4] = { yz * a, yz * b, ys * b, ys * a };
    double q[4] = { p[0] * c - p[2] * sn, p[1] * c - p[3] * sn, p[0] * sn + p[2] * c, p[3] * c + p[1] * sn };
    EXPECT(NEAR(fl_motion_yaw_of(q), 1.2) && NEAR(pitch_of(q), 0.4) && NEAR(roll_of(q), 0.6));
    fl_motion_unyaw(q, fl_motion_yaw_of(q));
    EXPECT(NEAR(fl_motion_yaw_of(q), 0) && NEAR(pitch_of(q), 0.4) && NEAR(roll_of(q), 0.6));
    if (!failed) printf("sample ok\n");
    return failed;
}
'''

MUTATIONS = [
    ("if (*p != ' ')\n\t\t\t\treturn false;\n\t\t\tp++;", 'while (*p == \' \')\n\t\t\t\tp++;'),   # blanks not exact
    ("if (end == p || !isfinite(v[i]))", 'if (end == p)'),                                     # infinities pass
    ("if (*p != 0)\n\t\treturn false;", ''),                                                    # trailing text passes
    ('if (!(n >= 0.5 && n <= 2.0))', 'if (!(n > 0))'),                                         # any length passes
    ('fabs(v[13 + i]) > FL_MOTION_MAX_G || ', ''),                                             # accelerometer unbounded
    ('s.q[i] = v[i] / n;', 's.q[i] = v[i];'),                                                  # not normalized
    ('if (!p)\n\t\treturn false;', ''),                                                        # NULL dereferenced
]


def cc():
    return shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')


def build_and_run(test, header_dir):
    c = cc()
    if not c:
        test.skipTest('no host C compiler')
    with tempfile.TemporaryDirectory() as d:
        src, exe = Path(d) / 't.c', Path(d) / 't'
        src.write_text(PROGRAM)
        b = subprocess.run([c, '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-g', '-fsanitize=address,undefined',
                            '-fno-sanitize-recover=all', '-I', str(header_dir), str(src), '-o', str(exe), '-lm'],
                           capture_output=True, text=True)
        test.assertEqual(b.returncode, 0, b.stderr)
        return subprocess.run([str(exe)], capture_output=True, text=True, timeout=60, env={'PATH': '/usr/bin:/bin'})


class Sample(unittest.TestCase):
    def test_header(self):
        r = build_and_run(self, OBS)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('sample ok', r.stdout)

    def test_header_mutations_fail(self):
        src = HEADER.read_text()
        for old, new in MUTATIONS:
            with self.subTest(mutation=old):
                self.assertEqual(src.count(old), 1, old)
                with tempfile.TemporaryDirectory() as d:
                    (Path(d) / HEADER.name).write_text(src.replace(old, new))
                    r = build_and_run(self, d)
                    self.assertNotEqual(r.returncode, 0, 'mutation survived: ' + old)


NAME_PROGRAM = r'''
#include <stdio.h>
#include "fl_app_name.h"
int main(void) { printf("%s|%d", fl_app_name(), fl_app_is_theirs()); return 0; }
'''
APP, RUNNER = 'dev.example.app', 'dev.example.suite.xctrunner'
# who -> (the library's define, XPC_SERVICE_NAME, LINUX_UI_OBSERVER_BUNDLE, the name, a person's app?)
PROCESSES = {
    'the app that up starts': ((), APP, APP, APP, True),
    'one of Apple\'s that up starts': ((), 'com.apple.Preferences', 'com.apple.Preferences', 'com.apple.Preferences', False),
    'an app without any name': ((), None, None, '', False),
    'the app under a UI test': (('-DFROSTLINE_HOSTED_TREE=1',), 'UIKitApplication:' + APP, RUNNER, APP, True),
    'the camera in the app under a UI test': ((), 'UIKitApplication:' + APP, RUNNER, APP, True),
    'a view service started as an app': (('-DFROSTLINE_HOSTED_TREE=1',), 'UIKitApplication:com.apple.SafariViewService', APP, 'com.apple.SafariViewService', False),
    'an extension': (('-DFROSTLINE_HOSTED_TREE=1',), APP + '.share', APP, '', False),
    'a view service': (('-DFROSTLINE_HOSTED_TREE=1',), 'com.apple.uikit.viewservice', APP, '', False),
}


class WhoseProcess(unittest.TestCase):
    def test_each_process_knows_its_app(self):
        if not cc():
            self.skipTest('no host C compiler')
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'n.c').write_text(NAME_PROGRAM)
            for who, (define, job, started, name, theirs) in PROCESSES.items():
                with self.subTest(who):
                    subprocess.run([cc(), '-std=gnu11', '-Wall', '-Wextra', '-Werror', *define, '-I', str(OBS), d + '/n.c', '-o', d + '/n'], check=True)
                    env = {k: v for k, v in (('XPC_SERVICE_NAME', job), ('LINUX_UI_OBSERVER_BUNDLE', started)) if v is not None}
                    got = subprocess.run([d + '/n'], capture_output=True, text=True, check=True, env=env).stdout
                    self.assertEqual(got, '%s|%d' % (name, theirs))


class Wiring(unittest.TestCase):
    def setUp(self):
        self.shim = SHIM.read_text()

    def body(self, head):
        start = self.shim.index(head)
        return self.shim[start:self.shim.index('\n}\n', start) + 3]

    def test_shim_serves_the_header_sample(self):
        self.assertIn('#include "fl_motion_sample.h"', self.shim)
        self.assertIn('fl_motion_parse([arg substringFromIndex:4].UTF8String, &s)', self.body('void fl_motion_command('))
        self.assertIn('g_isset ? g_set : fl_motion_rest', self.body('static fl_motion_sample src_now(void)'))

    def test_third_party_apps_only_and_layouts_checked_first(self):
        init = self.body('__attribute__((constructor)) static void motion_sim_init(void)')
        self.assertLess(init.index('if (!fl_app_is_theirs())'), init.index('method_setImplementation'))
        for cls in ('CMAccelerometerData', 'CMGyroData', 'CMMagnetometerData', 'CMDeviceMotion'):
            self.assertLess(re.search(r'layout_ok2?\("%s"' % cls, init).start(), init.index('method_setImplementation'))
        # device motion's internal part: iOS 27's 24 bytes by reference, or iOS 26's 16 bytes of floats in registers
        self.assertIn('{?=f{?=fff}ff}d"', init)
        self.assertIn('{?=f{?=fff}}d", &g_dm26', init)
        # no CoreMotion class is referenced at link time: the observer does not link CoreMotion
        self.assertIsNone(re.search(r'\[CM[A-Za-z]+ (alloc|new)\]', self.shim))
        self.assertIn('__unsafe_unretained Class g_accel_class', self.shim)

    def test_command_route(self):
        ti = TEXT_INPUT.read_text()
        at = ti.index('[verb isEqualToString:@"sensor-motion"]')
        # the app under a UI test has this file in FrostlineHostedTree.dylib: the route stands there too
        self.assertLess(ti.rindex('#if !FROSTLINE_HOSTED_TREE', 0, at), ti.rindex('#endif', 0, at))
        self.assertIn('fl_motion_command(argument, result);', ti[at:at + 300])
        at = ti.index('[verb isEqualToString:@"sensor-camera"]')   # the camera's too
        self.assertLess(ti.rindex('#if !FROSTLINE_HOSTED_TREE', 0, at), ti.rindex('#endif', 0, at))

    def test_linked_into_the_observer(self):
        run = RUN.read_text()
        self.assertIn("observer_o2('motion-sim-compile', 'motion_sim.m')", run)
        self.assertIn("record['motion_sim']", run)
        # the second library is built as WhoseProcess builds its program: else Apple's view services and the extensions, which inherit
        # the started app's name, would have the sensors too
        self.assertRegex(run, r"'motion_sim\.m': \[[^\]]*'-DFROSTLINE_HOSTED_TREE=1'\]")


if __name__ == '__main__':
    unittest.main()
