"""An app at rest is not woken by the JavaScript log (canon/extensions/rn/observer/js_console.m).

The log is in every app, React or not, and it used to visit the main thread every 2 s for the first 20 minutes to see whether React had come and
whether the app had put its own log function in the place of ours. The visits were a fifth of what a still app asked of the processor, and the
glass hints took each of them for a change. Now a pass of the main run loop looks, so nothing looks while nothing happens.

The test compiles the file's own functions against stand-ins for dyld, dispatch and React.
"""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[4] / "canon/extensions/rn/observer/js_console.m").read_text()
CC = shutil.which("cc")

HARNESS = r"""
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef void *CFRunLoopObserverRef; typedef unsigned long CFRunLoopActivity; typedef void *dispatch_queue_t;
typedef void *RCTLogFunctionBlock;
#define RTLD_DEFAULT ((void *)-2)
static uint32_t images = 900; static int counted, searched_for, searched_on_main, on_main = 1, react, looked;
static uint32_t _dyld_image_count(void) { counted++; return images; }
static void add(RCTLogFunctionBlock b) { (void)b; }
static RCTLogFunctionBlock get(void) { return NULL; }
static void *dlsym(void *where, const char *name) {
    (void)where; searched_for++; searched_on_main += on_main;
    if (!react) return NULL;
    return !strcmp(name, "RCTAddLogFunction") ? (void *)add : !strcmp(name, "RCTGetLogFunction") ? (void *)get : NULL;
}
static int main_queue, own_queue; static dispatch_queue_t js_queue = &own_queue;
static dispatch_queue_t dispatch_get_main_queue(void) { return &main_queue; }
static struct { dispatch_queue_t q; void (*f)(void *); } waiting[64]; static int n_waiting;
static void dispatch_async_f(dispatch_queue_t q, void *c, void (*f)(void *)) { (void)c; waiting[n_waiting].q = q; waiting[n_waiting++].f = f; }
static void run(void) { for (int i = 0; i < n_waiting; i++) { on_main = waiting[i].q == &main_queue; waiting[i].f(NULL); on_main = 1; } n_waiting = 0; }
static void (*rct_add_log_function)(RCTLogFunctionBlock);
static RCTLogFunctionBlock (*rct_get_log_function)(void);
static void js_install_log_function(void) { looked += rct_add_log_function == add && rct_get_log_function == get; }
@CODE@
static void pass(void) { js_pass(NULL, 0, NULL); }
int main(void) {
    pass(); printf("first pass: queued=%d", n_waiting); run(); printf(" searched=%d on_main=%d\n", searched_for, searched_on_main);
    searched_for = 0; for (int i = 0; i < 100; i++) { pass(); run(); } printf("100 passes, no new image: searched=%d\n", searched_for);
    images++; pass(); pass(); pass(); printf("a new image, 3 passes: queued=%d", n_waiting); run(); printf(" searched=%d\n", searched_for);
    react = 1; for (int i = 0; i < 10; i++) { pass(); run(); } printf("react without a new image: looked=%d\n", looked);
    images++; pass(); run(); printf("react loaded: looked=%d on_main=%d\n", looked, searched_on_main);
    searched_for = counted = looked = 0; for (int i = 0; i < 5; i++) { images++; pass(); run(); }
    printf("5 passes with react: looked=%d searched=%d counted=%d\n", looked, searched_for, counted);
    return 0;
}
"""


class JsConsoleRest(unittest.TestCase):
    @unittest.skipUnless(CC, "needs a C compiler")
    def test_a_pass_looks_and_nothing_else_does(self) -> None:
        end = SOURCE.index("\n}\n", SOURCE.index("static void js_pass(")) + 3
        code = SOURCE[SOURCE.index("static _Atomic int js_searching;") : end]
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder, "pass.c"), Path(folder, "pass")
            source.write_text(HARNESS.replace("@CODE@", code))
            subprocess.run([str(CC), "-Wall", "-Werror", "-o", str(program), str(source)], check=True)
            said = subprocess.run([str(program)], capture_output=True, text=True, check=True).stdout
        self.assertEqual(said.splitlines(), [
            "first pass: queued=1 searched=2 on_main=0",
            "100 passes, no new image: searched=0",
            "a new image, 3 passes: queued=1 searched=2",
            "react without a new image: looked=0",
            "react loaded: looked=1 on_main=0",
            "5 passes with react: looked=5 searched=0 counted=0",
        ])

    def test_the_visits_from_outside_are_for_react_and_end(self) -> None:
        watch = SOURCE[SOURCE.index("static void *js_watch("):]
        self.assertRegex(watch, r"for \(int k = 0; k < 30; \+\+k\)")
        self.assertRegex(watch, r"if \(rct_add_log_function && rct_get_log_function && pthread_create\(&watcher")
        self.assertEqual(len(re.findall(r"js_watch\b", SOURCE)), 2)
        self.assertRegex(watch, r"CFRunLoopObserverCreate\(NULL, kCFRunLoopBeforeWaiting, true, 0, js_pass, NULL\)")


if __name__ == "__main__":
    unittest.main()
