"""dj-field B14 (DJ field report 2026-11-23): the render watchdog's budget follows host pressure.

Two parts, both with the host cc (no Apple frameworks, no Mach calls):
- render_watchdog_budget.h: the PSI parser and budget math.
- display.c's real FIRST_FRAME_KERNEL_WATCHDOG block, cut out of the file, with its one raw-syscall function replaced by a
  fake kernel (fake /proc/pressure files, a recorded timer_settime value, captured stderr writes): what the arm function
  actually arms on a calm host, a loaded host and a host without PSI, and the budget line it logs.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISPLAY_C = HERE.parent / 'display.c'

HEADER_PROGRAM = r'''
#include <stdio.h>
#include "render_watchdog_budget.h"
int main(void) {
    unsigned v = 99;
    const char *calm = "some avg10=0.00 avg60=0.16 avg300=0.98 total=8183998194\nfull avg10=0.00 avg60=0.00 avg300=0.28 total=1\n";
    const char *busy = "some avg10=75.14 avg60=75.68 avg300=76.15 total=13359107662\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n";
    const char *full_only = "full avg10=50.00 avg60=0.00 avg300=0.00 total=0\n";
    int rc;
    rc = rwb_some_avg10_pct(calm, &v); printf("calm %d %u\n", rc, v);
    rc = rwb_some_avg10_pct(busy, &v); printf("busy %d %u\n", rc, v);
    v = 99; rc = rwb_some_avg10_pct(full_only, &v); printf("full_only %d %u\n", rc, v);
    v = 99; rc = rwb_some_avg10_pct("some avg10=x", &v); printf("garbage %d %u\n", rc, v);
    v = 99; rc = rwb_some_avg10_pct("", &v); printf("empty %d %u\n", rc, v);
    rc = rwb_some_avg10_pct("some avg10=1234.5 avg60=0", &v); printf("over %d %u\n", rc, v);
    unsigned stalls[] = {0, 9, 10, 50, 75, 85, 99, 100};
    for (unsigned i = 0; i < sizeof(stalls) / sizeof(stalls[0]); i++) printf("b25_%u %u\n", stalls[i], rwb_budget_seconds(25, stalls[i]));
    printf("b0_75 %u\n", rwb_budget_seconds(0, 75));
    printf("b1_50 %u\n", rwb_budget_seconds(1, 50));
    return 0;
}
'''

# The fake kernel for the cut-out block. Syscall numbers are ARM64 Linux (the block's own comment lists them).
FAKE_KERNEL = r'''
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
static const char *fake_psi[3];          /* cpu, io, memory text; NULL = the file does not exist */
static int64_t fake_now_s = 1000, armed_value_s = -1, timers_live = 0;
static char logged[1024]; static size_t logged_n;
static long frontboard_watchdog_linux_call(long number, long a, long b, long c, long d) {
    (void)d;
    switch (number) {
    case 113: { int64_t *ts = (int64_t *)b; ts[0] = fake_now_s; ts[1] = 0; (void)a; return 0; }
    case 56: {
        const char *path = (const char *)b; (void)a; (void)c;
        const char *names[3] = {"/proc/pressure/cpu", "/proc/pressure/io", "/proc/pressure/memory"};
        for (int i = 0; i < 3; i++) if (!strcmp(path, names[i])) return fake_psi[i] ? 100 + i : -ENOENT;
        return -ENOENT;
    }
    case 63: { const char *t = fake_psi[a - 100]; size_t n = strlen(t); if (n > (size_t)c) n = (size_t)c; memcpy((void *)b, t, n); return (long)n; }
    case 57: return 0;
    case 64: { size_t n = (size_t)c; if (logged_n + n < sizeof(logged)) { memcpy(logged + logged_n, (void *)b, n); logged_n += n; } return (long)n; }
    case 107: { *(int *)c = 7; timers_live++; return 0; }
    case 110: { const int64_t *spec = (const int64_t *)c; armed_value_s = spec[2]; return 0; }
    case 111: timers_live--; return 0;
    case 94: return 0;
    }
    return -ENOSYS;
}
'''

DRIVER = r'''
static unsigned arm_once(void) {
    int t = -1; armed_value_s = -1;
    int rc = frontboard_arm_render_watchdog(NULL, 25, &t);
    if (rc || t != 7) { printf("arm-failed rc=%d\n", rc); return 0; }
    frontboard_disarm_render_watchdog(NULL, t);
    return (unsigned)armed_value_s;
}
int main(void) {
    const char *calm = "some avg10=1.50 avg60=0 avg300=0 total=1\nfull avg10=0.00 avg60=0 avg300=0 total=0\n";
    const char *io75 = "some avg10=75.14 avg60=70 avg300=60 total=1\nfull avg10=40.00 avg60=0 avg300=0 total=0\n";
    fake_psi[0] = calm; fake_psi[1] = calm; fake_psi[2] = calm;
    printf("calm %u\n", arm_once());
    fake_now_s += 2; fake_psi[1] = io75;
    printf("io75 %u\n", arm_once());
    fake_psi[1] = calm;   /* within the same second: the cached reading holds */
    printf("cached %u\n", arm_once());
    fake_now_s += 2;
    printf("calm-again %u\n", arm_once());
    fake_now_s += 2; fake_psi[0] = fake_psi[1] = fake_psi[2] = NULL;
    printf("no-psi %u\n", arm_once());
    int t = 5; printf("einval-26 %d %d\n", frontboard_arm_render_watchdog(NULL, 26, &t), t);
    printf("einval-0 %d\n", frontboard_arm_render_watchdog(NULL, 0, &t));
    printf("timers-live %ld\n", (long)timers_live);
    fwrite(logged, 1, logged_n, stdout);
    return 0;
}
'''


def cut_block():
    text = DISPLAY_C.read_text()
    start = text.index('#include "render_watchdog_budget.h"')
    end = text.index('/* FIRST_FRAME_KERNEL_WATCHDOG_END */')
    block = text[start:end]
    real = re.search(r'static long frontboard_watchdog_linux_call\(.*?\n}\n', block, re.S)
    assert real, 'the raw-syscall function moved: update this test'
    return block[:real.start()] + block[real.end():]


def build_and_run(test, source, extra_include=None):
    with tempfile.TemporaryDirectory() as d:
        src, exe = Path(d) / 't.c', Path(d) / 't'
        src.write_text(source)
        build = subprocess.run(['cc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-g',
                                '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-I', str(extra_include or HERE.parent),
                                str(src), '-o', str(exe)], capture_output=True, text=True)
        test.assertEqual(build.returncode, 0, build.stderr)
        run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60,
                             env={'ASAN_OPTIONS': 'detect_leaks=1', 'PATH': '/usr/bin:/bin'})
        test.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
class RenderWatchdogBudgetTest(unittest.TestCase):
    def test_parser_and_budget(self):
        out = dict(l.split(' ', 1) for l in build_and_run(self, HEADER_PROGRAM).splitlines())
        self.assertEqual(out['calm'], '0 0')
        self.assertEqual(out['busy'], '0 75')
        self.assertEqual(out['full_only'], '-1 99')     # only the "some" line counts
        self.assertEqual(out['garbage'], '-1 99')
        self.assertEqual(out['empty'], '-1 99')
        self.assertEqual(out['over'], '0 100')
        # calm host: the 25 s hang detector holds; loaded: base / (1 - stall), capped at 85 % stall and 150 s
        self.assertEqual([out['b25_%d' % s] for s in (0, 9, 10, 50, 75, 85, 99, 100)],
                         ['25', '25', '28', '50', '100', '150', '150', '150'])
        self.assertEqual(out['b0_75'], '0')
        self.assertEqual(out['b1_50'], '2')

    def test_display_c_arms_the_scaled_budget(self):
        source = FAKE_KERNEL + cut_block() + DRIVER
        out = build_and_run(self, source).splitlines()
        rows = dict(l.split(' ', 1) for l in out if not l.startswith('linux-display'))
        self.assertEqual(rows['calm'], '25')            # calm host: unchanged
        self.assertEqual(rows['io75'], '100')           # 75 % io stall (DJ's team box shape): 25 / 0.25
        self.assertEqual(rows['cached'], '100')         # PSI is read at most once a second
        self.assertEqual(rows['calm-again'], '25')
        self.assertEqual(rows['no-psi'], '25')          # no /proc/pressure: the old behaviour
        self.assertEqual(rows['einval-26'], '22 5')     # the request bound is unchanged (refused before *out is touched)
        self.assertEqual(rows['einval-0'], '22')
        self.assertEqual(rows['timers-live'], '0')
        notes = [l for l in out if l.startswith('linux-display')]
        self.assertEqual(notes, ['linux-display render-watchdog budget=100s base=25s stall=75%',
                                 'linux-display render-watchdog budget=25s base=25s stall=1%'])


if __name__ == '__main__':
    unittest.main()
