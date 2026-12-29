"""The first share sheet of a phone on iOS 27.2 lists the apps' extensions. That iOS makes a sheet's rows from what sharingd has gathered since its start,
and sharingd starts here with the first sheet. So the sheet's questions wait for the first extensions (runtime/linux-uikit-mark/first_extensions.h, compiled
here as it is against a stand-in for sharingd's list), and pkd is started together with sharingd (run.py jobs_started_with, LINUX_DISPLAY_JOB_COMPANIONS).
On a phone only: that the row is then there."""

import ast
import importlib.util
import re
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
RUN = (ROOT / "runtime/app-runner/run.py").read_text()
LAUNCHER = (ROOT / "runtime/arm-display/launcher.c").read_text()
PKD = {"com.apple.pluginkit.pkd": {"tag": "pkd"}, "com.apple.lsd": {"tag": "lsd"}}


MARK = ROOT / "runtime/linux-uikit-mark"
CC = shutil.which("cc")
LOCK = """
#pragma once
#include <pthread.h>
typedef pthread_mutex_t *os_unfair_lock_t;
#define os_unfair_lock_lock pthread_mutex_lock
#define os_unfair_lock_unlock pthread_mutex_unlock
"""
PROGRAM = r"""
#define _GNU_SOURCE
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
static const char *program = "sharingd"; static const char *getprogname(void) { return program; }
/* a serial queue: one worker, in order */
typedef struct queue { pthread_mutex_t m; pthread_cond_t c; int in, out; struct { void (*f)(void *); void *x; } job[16]; } *dispatch_queue_t;
static struct queue queue = {PTHREAD_MUTEX_INITIALIZER, PTHREAD_COND_INITIALIZER, 0, 0, {{0, 0}}};
static void dispatch_async_f(dispatch_queue_t q, void *x, void (*f)(void *)) {
    pthread_mutex_lock(&q->m); q->job[q->in].f = f; q->job[q->in++].x = x; pthread_cond_broadcast(&q->c); pthread_mutex_unlock(&q->m); }
static void *worker(void *u) { (void)u; for (;;) { pthread_mutex_lock(&queue.m); while (queue.in == queue.out) pthread_cond_wait(&queue.c, &queue.m);
    int i = queue.out; pthread_mutex_unlock(&queue.m); queue.job[i].f(queue.job[i].x);
    pthread_mutex_lock(&queue.m); queue.out++; pthread_cond_broadcast(&queue.c); pthread_mutex_unlock(&queue.m); } return 0; }
static void drained(void) { pthread_mutex_lock(&queue.m); int mine = queue.in; while (queue.out < mine) pthread_cond_wait(&queue.c, &queue.m); pthread_mutex_unlock(&queue.m); }
/* the list, and iOS's two questions: prepare works a sheet's rows out in the queue, and the answer is what was worked out */
struct list { long head[2], count; }; struct lock { char head[16]; pthread_mutex_t word; };
struct cache { void *isa; struct list *known; struct lock *lock; dispatch_queue_t queue; };
static struct list empty, two = {{0, 0}, 2}; static struct lock lock = {{0}, PTHREAD_MUTEX_INITIALIZER};
static struct cache cache = {0, &empty, &lock, &queue};
static long worked_out = -1; static void work_out(void *x) { (void)x; if (worked_out < 0) worked_out = cache.known->count; }
static long rows(struct cache *c, void *sel, void *attributes, void *dump) { (void)c; (void)sel; drained(); return (long)attributes + (long)dump + worked_out; }
static long prepare(struct cache *c, void *sel, void *attributes) { (void)sel; dispatch_async_f(c->queue, attributes, work_out); return 7; }
static void *methods[2] = {(void *)rows, (void *)prepare}; static int other;
static void *class_named(const char *n) { return !strcmp(n, "SFApplicationExtensionsCache") ? &cache : 0; }
static void *selector(const char *n) { return (void *)n; }
static void *method(void *c, void *n) { (void)c; return !strcmp(n, "extensionsResultWithMatchingAttributes:testingReferenceDataDump:") ? &methods[0]
    : !strcmp(n, "primeExtensionsResultWithMatchingAttributes:") ? &methods[1] : 0; }
static void *replace(void *m, void *f) { void *was = *(void **)m; *(void **)m = f; return was; }
static void *implementation(void *m) { return *(void **)m; }
static void *field(void *c, const char *n) { (void)c; return other ? 0 : !strcmp(n, "cachedExtensionIdentitiesByIdentifier") ? "8" : !strcmp(n, "cachedExtensionIdentitiesLock") ? "16" : !strcmp(n, "queue") ? "24" : 0; }
static long offset(void *f) { return atol(f); }
#undef RTLD_DEFAULT
#define RTLD_DEFAULT 0
static void *dlsym(void *h, const char *n) { (void)h; return !strcmp(n, "objc_getClass") ? (void *)class_named : !strcmp(n, "sel_registerName") ? (void *)selector
    : !strcmp(n, "class_getInstanceMethod") ? (void *)method : !strcmp(n, "method_setImplementation") ? (void *)replace
    : !strcmp(n, "method_getImplementation") ? (void *)implementation : !strcmp(n, "class_getInstanceVariable") ? (void *)field
    : !strcmp(n, "ivar_getOffset") ? (void *)offset : 0; }
#include "first_extensions.h"
/* the extensions come into the list, and at once iOS has more to work out */
static void later(void *u) { (void)u; }
static void *gathers(void *ms) { usleep((unsigned)(long)ms * 1000); pthread_mutex_lock(&lock.word); cache.known = &two; pthread_mutex_unlock(&lock.word);
    dispatch_async_f(&queue, 0, later); return 0; }
static void sheet(const char *which) {
    int before = cache.known == &empty; long p = ((long (*)(void *, void *, long))methods[1])(&cache, 0, 10); before = before && cache.known == &empty;
    long n = ((long (*)(void *, void *, long, long))methods[0])(&cache, 0, 100, 1000);
    printf("%s: %ld %ld%s\n", which, p, n, before ? ", asked before they came" : "");
}
int main(int argc, char **argv) {   /* the program's name, when the extensions come (ms, 0 = never), whether the fields have other names */
    (void)argc; pthread_t a, w; program = argv[1]; other = atoi(argv[3]); pthread_create(&w, 0, worker, 0);
    frostline_first_extensions_init();
    printf("%s\n", methods[0] == (void *)rows && methods[1] == (void *)prepare ? "as it was" : "waits");
    if (atoi(argv[2])) pthread_create(&a, 0, gathers, (void *)atol(argv[2]));
    sheet("first"); usleep(200000); sheet("second");
    return 0;
}
"""


def rule(
    name: str = "jobs_started_with",
) -> Callable[..., list[str] | int]:
    ns = {}
    body = [n for n in ast.parse(RUN).body if getattr(n, "name", None) == name]
    exec(compile(ast.Module(body=body, type_ignores=[]), "run.py", "exec"), ns)
    return ns[name]


class ShareSheetFirst(unittest.TestCase):
    def test_pkd_with_sharingd_on_a_runtime_with_its_own_cache_only(self) -> None:
        for own_cache, sharingd, jobs, want in (
            (True, True, PKD, ["sharingd=pkd"]),
            (False, True, PKD, []),
            (True, False, PKD, []),
            (True, True, {}, []),
        ):
            with self.subTest(
                own_cache=own_cache, sharingd=sharingd, jobs=sorted(jobs)
            ):
                self.assertEqual(rule()(own_cache, sharingd, jobs), want)

    def test_the_launch_adds_it_to_what_is_there(self) -> None:
        call = "together = jobs_started_with(own_row is not None, args.sharingd_daemon, record.get("
        at = RUN.index(call)
        self.assertIn(
            "env['LINUX_DISPLAY_JOB_COMPANIONS'] = ','.join([x for x in [env.get('LINUX_DISPLAY_JOB_COMPANIONS')] if x] + together)",
            RUN[at : at + 400],
        )
        self.assertLess(
            RUN.index("record.setdefault('launchd_jobs', {})[label] = "), at
        )

    def test_the_limit_is_given_on_a_runtime_with_its_own_cache_only(self) -> None:
        limit = rule("first_extensions_ms")
        self.assertEqual(
            [limit(*x) for x in ((True, True), (False, True), (True, False))],
            [4000, 0, 0],
        )
        at = RUN.index(
            "wait_ms = first_extensions_ms(own_row is not None, args.sharingd_daemon)\n"
        )
        self.assertIn(
            "if wait_ms:\n                env['LINUX_DISPLAY_FIRST_EXTENSIONS_MS'] = str(wait_ms)\n",
            RUN[at : at + 300],
        )

    @unittest.skipUnless(CC, "needs a C compiler")
    def test_the_first_sheet_waits_for_the_extensions_and_no_later_one_does(
        self,
    ) -> None:
        said = "frostline-first-extensions"
        with tempfile.TemporaryDirectory() as folder:
            top = Path(folder)
            (top / "os").mkdir()
            (top / "os/lock.h").write_text(LOCK)
            (top / "run.c").write_text(PROGRAM)
            subprocess.run(
                [CC, "-Wall", "-Werror", "-Wno-unused-function", "-pthread"]
                + ["-I", str(top), "-I", str(MARK), "-o", str(top / "run")]
                + [str(top / "run.c")],
                check=True,
            )
            for case, args, limit, rows, log in (
                (
                    "they come late",
                    ("sharingd", "120", "0"),
                    "5000",
                    "waits\nfirst: 7 1102, asked before they came\nsecond: 7 1102\n",
                    f"{said} known=2 waited_ms=",
                ),
                (
                    "they never come",
                    ("sharingd", "0", "0"),
                    "400",
                    "waits\nfirst: 7 1100, asked before they came\nsecond: 7 1100, asked before they came\n",
                    f"{said} LIMIT waited_ms=",
                ),
                (
                    "another service",
                    ("pkd", "0", "0"),
                    "400",
                    "as it was\nfirst: 7 1100, asked before they came\nsecond: 7 1100, asked before they came\n",
                    "",
                ),
                (
                    "iOS 26.5 gets no limit",
                    ("sharingd", "0", "0"),
                    None,
                    "as it was\nfirst: 7 1100, asked before they came\nsecond: 7 1100, asked before they came\n",
                    "",
                ),
                (
                    "an iOS with other fields",
                    ("sharingd", "0", "1"),
                    "400",
                    "as it was\nfirst: 7 1100, asked before they came\nsecond: 7 1100, asked before they came\n",
                    f"{said}: this iOS keeps its extensions another way",
                ),
            ):
                with self.subTest(case):
                    ran = subprocess.run(
                        [str(top / "run"), *args],
                        env={"LINUX_DISPLAY_FIRST_EXTENSIONS_MS": limit}
                        if limit
                        else {},
                        capture_output=True,
                        text=True,
                        timeout=20,
                        check=True,
                    )
                    self.assertEqual(ran.stdout, rows)
                    self.assertTrue(ran.stderr.startswith(log), ran.stderr)
                    self.assertEqual(
                        ran.stderr.count("\n"), 1 if log else 0, ran.stderr
                    )

    def test_every_service_carries_the_wait(self) -> None:
        mark = (MARK / "uikit_mark.c").read_text()
        self.assertIn(
            "frostline_first_extensions_init();",
            mark.split("__attribute__((constructor))", 1)[1],
        )

    def test_the_words_are_the_launchers(self) -> None:
        self.assertIn('getenv("LINUX_DISPLAY_JOB_COMPANIONS")', LAUNCHER)
        daemon = re.search(
            r"daemons\.append\('/usr/libexec/sharingd\|=' \+ ','\.join\(services\) \+ '\|(\w+)'\)",
            RUN,
        )
        self.assertEqual(daemon and daemon[1], "sharingd")

    def test_ios_27_2_has_its_own_cache_and_26_5_has_not(self) -> None:
        path = ROOT / "runtime/ui-runtime-inputs/runtime_pins.py"
        spec = importlib.util.spec_from_file_location("runtime_pins_share_sheet", path)
        pins = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pins)
        self.assertIn("24B8117", pins.OWN_CACHES)
        self.assertNotIn("23F77", pins.OWN_CACHES)


if __name__ == "__main__":
    unittest.main()
