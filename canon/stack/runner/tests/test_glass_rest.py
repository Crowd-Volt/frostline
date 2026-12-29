"""The glass hinter of an app at rest (runtime/linux-ui-observer/glass/glass_hint.m).

Its check once a second was 85 of 100 parts of what an app that nobody touches asked of the processor, half of it for the names of classes. A
class is asked for its name once now, and a rest that lasts is checked every four seconds. The test compiles the file's own functions against
stand-ins for dispatch and the check."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[4] / "runtime/linux-ui-observer/glass/glass_hint.m"
CC = shutil.which("cc")

RESTS = r"""
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
typedef int BOOL; enum { NO, YES };
#define NSEC_PER_SEC 1000000000ull
#define DISPATCH_TIME_NOW 0
#define kCFRunLoopBeforeWaiting 0
#define kCFRunLoopCommonModes 0
#define NULL ((void *)0)
typedef void *CFRunLoopObserverRef; typedef unsigned long CFRunLoopActivity; typedef int dispatch_source_t;
static uint64_t period; static int set, found, checks, refreshes, works;
static uint64_t dispatch_time(uint64_t w, int64_t d) { return w + (uint64_t)d; }
static void dispatch_source_set_timer(dispatch_source_t t, uint64_t first, uint64_t p, uint64_t leeway) { (void)t; (void)first; (void)leeway; period = p; set++; }
#define CFRunLoopObserverCreate(a, b, c, d, e, f) ((void *)e)
#define CFRunLoopGetMain() 0
#define CFRunLoopAddObserver(a, b, c) ((void)(b))
enum { GH_REST_OK };
static unsigned gh_ticks = 100, gh_hot_until, gh_n_active, gh_n_changed, gh_n_hot;
static int gh_rest_check(BOOL refresh) { checks++; refreshes += refresh; return found; }
static BOOL gh_tick_work(BOOL a, BOOL b, BOOL c) { (void)a; (void)b; (void)c; works++; return NO; }
static void gh_tick_log(const char *s, unsigned n) { (void)s; (void)n; }
@CODE@
static void tick(void) { gh_tick(); gh_pass(NULL, 0, NULL); }   /* the timer, and the pass that the tick itself is */
static double seconds(void) { return (double)period / NSEC_PER_SEC; }
int main(void) {
    tick(); tick(); printf("asleep after two ticks: %d, a check every %.1f s\n", gh_resting, seconds());
    int n = 0; double t = 0; while (t < 4) { t += seconds(); tick(); n++; } printf("the first 4 s: %d checks, every %.1f s\n", n, seconds());
    for (n = 0, t = 0; t < 120;) { t += seconds(); tick(); n++; } printf("two minutes more: %d checks, every %.1f s\n", n, seconds());
    checks = refreshes = 0; for (int i = 0; i < 5; i++) tick(); printf("5 long checks: %d refreshed\n", refreshes);
    gh_pass(NULL, 0, NULL); printf("a touch: rests=%d, every %.1f s\n", gh_resting, seconds());
    tick(); tick(); printf("the next rest: %d, every %.1f s\n", gh_resting, seconds());
    for (int i = 0; i < 40; i++) tick();
    found = 1; works = 0; tick(); printf("a check finds something: rests=%d, every %.1f s, hints made: %d\n", gh_resting, seconds(), works);
    found = 0; tick(); tick(); for (int i = 0; i < 40; i++) tick();
    gh_on_grid = 1; set = 0; for (int i = 0; i < 40; i++) tick(); printf("in a take the timer is left alone: %d\n", set);
    return 0;
}
"""

CLASSES = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#define __bridge
typedef const char *Class;
static int asked;
static unsigned gh_class_bits(Class c) { asked++; return (unsigned)(uintptr_t)c * 7u | 1u; }
@CODE@
static char many[8 * 4096];
int main(void) {
    int wrong = 0;
    for (int round = 0; round < 50; round++) for (int i = 0; i < 60; i++) wrong += gh_class(many + 8 * 37 * i) != ((unsigned)(uintptr_t)(many + 8 * 37 * i) * 7u | 1u);
    printf("60 classes, 50 scans: asked %d, wrong %d\n", asked, wrong);
    for (int round = 0; round < 2; round++) for (int i = 0; i < 4096; i++) wrong += gh_class(many + 8 * i) != ((unsigned)(uintptr_t)(many + 8 * i) * 7u | 1u);
    printf("more classes than places: wrong %d, none: %u\n", wrong, gh_class(NULL));
    return 0;
}
"""


@unittest.skipUnless(SOURCE.is_file(), "runtime sources are outside this buildkit-only copy")
@unittest.skipUnless(CC, "no C compiler")
class GlassRest(unittest.TestCase):
    def run_c(self, harness, *parts):
        text = SOURCE.read_text()
        code = "\n".join(re.search(part, text, re.S | re.M).group(0) for part in parts)
        with tempfile.TemporaryDirectory() as d:
            source, program = Path(d) / "t.c", Path(d) / "t"
            source.write_text(harness.replace("@CODE@", code))
            built = subprocess.run([CC, "-std=gnu11", "-O1", "-Wall", "-Wno-unused-function", "-o", program, source], capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr)
            return subprocess.run([program], capture_output=True, text=True, timeout=30, check=True).stdout.splitlines()

    def test_a_long_rest_is_checked_every_four_seconds_and_any_pass_ends_it(self):
        said = self.run_c(
            RESTS,
            r"^#define GH_FAST_NS.*?(?=^static dispatch_source_t gh_timer)",
            r"^static dispatch_source_t gh_timer.*?(?=^/\* Review H1)",
            r"^static void gh_tick\(void\) \{.*?^\}",
        )
        self.assertEqual(
            said,
            [
                "asleep after two ticks: 1, a check every 1.0 s",
                "the first 4 s: 4 checks, every 1.0 s",
                "two minutes more: 31 checks, every 4.0 s",
                "5 long checks: 5 refreshed",
                "a touch: rests=0, every 0.1 s",
                "the next rest: 1, every 1.0 s",
                "a check finds something: rests=0, every 0.1 s, hints made: 1",
                "in a take the timer is left alone: 0",
            ],
        )

    def test_a_class_is_asked_for_its_name_once(self):
        said = self.run_c(CLASSES, r"^static unsigned gh_class\(Class c\) \{.*?^\}")
        self.assertEqual(said, ["60 classes, 50 scans: asked 60, wrong 0", "more classes than places: wrong 0, none: 0"])

    def test_a_scan_makes_no_names(self):
        text = SOURCE.read_text()
        for name in ("void gh_walk", "BOOL gh_is_glass_backdrop", "double gh_vblur_radius", "void gh_scan"):
            body = re.search(r"^static %s\(.*?^\}" % name, text, re.S | re.M).group(0)
            self.assertNotIn("NSStringFromClass([v class])", body, name)
            self.assertNotIn("NSStringFromClass([l class])", body, name)
            self.assertNotIn("NSClassFromString", body, name)


if __name__ == "__main__":
    unittest.main()
