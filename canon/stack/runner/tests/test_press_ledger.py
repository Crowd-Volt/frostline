"""The app's word that the last press is over (runtime/app-runner/press_ledger.h and press_answer.h): the ledger's C half, compiled as it is and
run on an arm64 host.

A second `tap LABEL` on the same button goes without a wait only when the app says that nothing the first one started is still to come. A
wrong "nothing" is a tap on a page nobody has seen, so every doubt must end at "cannot tell":

1. Doors: a function's first four instructions run at another place, whatever they are (an address load, a branch out, a branch among the
   four); one that cannot be moved, that is shorter than what is written, or that a loop comes back into leaves every function as it was. Arguments, results and the registers Swift passes things in survive.
2. Who called: the app's code on the stack counts, its main() under UIApplicationMain does not; a broken chain counts; an app's own
   -sendEvent: stands under what UIKit does and does not count.
3. What counts: work for another queue, a delayed call, a thread, a timer due in a moment; not work for the main queue from the main thread.
   A call from another thread of the app counts too. Threads are counted until they end, by return or by pthread_exit, and so is the work
   the app gave to other queues before the finger.
4. How long: a counted call blocks for the finger it came with, and for two seconds more; a press nobody asked about for three is "old".
5. The two halves agree on the names, and the kill switch is read before anything is touched.
On a phone only: that UIKit's and SwiftUI's own work after a press does not count, and what a tap costs. Run:
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_press_ledger"""
import platform
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_fl_image_name import LOADER

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime'
LEDGER = RUNTIME / 'app-runner/press_ledger.h'
ANSWER = (RUNTIME / 'app-runner/press_answer.h').read_text()
OBSERVER = (RUNTIME / 'app-runner/text_input.m').read_text()

# The doors of the test: every symbol of the ledger's table is a function of this program, and four of them have an entry of a hard kind.
PROGRAM = r'''
#define _GNU_SOURCE
#include <stdarg.h>
#include <stdint.h>
#include <stddef.h>
#define FL_ENTRY_FLUSH(p, n) __builtin___clear_cache((char *)(p), (char *)(p) + (n))
#include "app-runner/press_ledger.h"

static int failed;
#define EXPECT(what) do { if (!(what)) { printf("line %d: %s (says %s)\n", __LINE__, #what, fl_press_open_question() ?: "clear"); failed = 1; } } while (0)

static uint64_t t_now = 10000000000ull;
static pthread_t t_main;
static uintptr_t t_top[2];
static __thread uintptr_t t_mine;
static void *t_timer;
static uint64_t fl_press_now(void) { return t_now; }
static int64_t fl_press_when(uint64_t w) { return (int64_t)w; }
static int fl_press_is_main(void) { return pthread_equal(pthread_self(), t_main); }
static uint64_t fl_press_main_queue(void) { return 77; }
static uintptr_t fl_press_stack_top(void) { return t_mine; }
static void fl_press_timer_added(void *t) { t_timer = t; }
static int t_gone;
static void fl_press_source_keep(int slot, uint64_t source) { (void)slot; (void)source; }
static int fl_press_source_gone(int slot) { (void)slot; return t_gone; }
static void fl_press_log_stack(uintptr_t pc, uintptr_t fp) { (void)pc; (void)fp; }
static void *fl_press_counted_block(void *block) { return block; }

/* Entries of the kinds the doors have on iOS 26.5, and one that cannot move. Each returns what shows that it ran whole. */
__asm__(".text\n .balign 16\n"
        ".globl hard_adrp\n hard_adrp: stp x29, x30, [sp, #-16]!\n mov x29, sp\n adrp x9, t_word\n ldr w10, [x9, :lo12:t_word]\n add w0, w0, w10\n ldp x29, x30, [sp], #16\n ret\n"
        " .balign 16\n nop\n .globl hard_out\n hard_out: add x8, x0, #1\n mov w9, #1\n nop\n tbnz x8, #63, 1f\n mov x0, x8\n ret\n 1: mov x0, #-7\n ret\n"
        " .balign 16\n .globl hard_in\n hard_in: mov w4, #0\n b 2f\n 2: add x0, x0, #2\n add x0, x0, x4\n ret\n"
        " .balign 16\n .globl hard_no\n hard_no: stp x29, x30, [sp, #-16]!\n bl t_leaf\n ldp x29, x30, [sp], #16\n ret\n t_leaf: ret\n"
        /* shorter than the 16 bytes that are written: what comes after is another function */
        " .balign 16\n .globl short_b\n short_b: mov x0, #1\n b t_leaf\n mov x0, #2\n nop\n ret\n"
        " .balign 16\n .globl short_brk\n short_brk: nop\n nop\n brk #1\n nop\n ret\n"
        " .balign 16\n .globl short_udf\n short_udf: nop\n udf #0\n nop\n nop\n ret\n"
        " .balign 16\n .globl short_self\n short_self: nop\n b short_self\n nop\n nop\n ret\n"
        /* a loop that comes back to the third word */
        " .balign 16\n .globl loop_in\n loop_in: mov x1, #3\n mov x2, #0\n 1: add x2, x2, #1\n sub x1, x1, #1\n cbnz x1, 1b\n mov x0, x2\n ret\n"
        /* whole: something before the jump leads past it; the jump is the fourth word; a loop to the first */
        " .balign 16\n .globl long_past\n long_past: cbz x0, 3f\n sub x0, x0, #1\n b t_leaf\n 3: mov x0, #9\n ret\n"
        " .balign 16\n .globl long_b\n long_b: add x0, x0, #1\n nop\n nop\n b t_leaf\n"
        " .balign 16\n .globl long_loop\n long_loop: nop\n nop\n nop\n nop\n sub x0, x0, #1\n cbnz x0, long_loop\n ret\n");
void short_b(void); void short_brk(void); void short_udf(void); void short_self(void); void loop_in(void); int64_t long_past(int64_t); void long_b(void); void long_loop(void);
int hard_adrp(int); int64_t hard_out(int64_t); int64_t hard_in(int64_t); void hard_no(void);
__attribute__((visibility("default"))) uint32_t t_word = 40;

static void (*refuse)(void);   /* give one door an entry that cannot move */
static int calls;
static uint64_t seen[8];
__attribute__((noinline)) static uint64_t plain(uint64_t a, uint64_t b, uint64_t c, uint64_t d, double e) {
    calls++; seen[0] = a; seen[1] = b; seen[2] = c; seen[3] = d; return a + b + (uint64_t)e;
}
/* one function per symbol: 64 bytes each, all the same, written at run time so that each has an entry of its own */
static uint32_t *made;
static void *find(const char *symbol) {
    for (int i = 0; i < FL_DOORS; i++) if (!strcmp(symbol, fl_doors[i].symbol)) {
        if (!strcmp(symbol, "swift_task_create")) return (void *)hard_adrp;
        if (!strcmp(symbol, "dispatch_semaphore_signal")) return (void *)hard_out;
        if (!strcmp(symbol, "pthread_cond_signal")) return refuse ? (void *)refuse : (void *)hard_in;
        if (!strcmp(symbol, "dispatch_group_notify_f")) return (void *)long_past;
        if (!strcmp(symbol, "pthread_create")) return (void *)(uintptr_t)(made + 16 * FL_DOORS);
        return made + 16 * i;
    }
    return NULL;
}
static void write_functions(void) {
    size_t size = 64 * (size_t)(FL_DOORS + 1);
    made = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    for (int i = 0; i <= FL_DOORS; i++) {
        uint32_t *s = made + 16 * i;
        uint64_t to = i == FL_DOORS ? (uint64_t)pthread_create : (uint64_t)plain;
        s[0] = s[1] = s[2] = s[3] = 0xd503201f;   /* nop */
        s[4] = 0x58000050; s[5] = 0xd61f0200; memcpy(s + 6, &to, 8);
    }
    mprotect(made, size, PROT_READ | PROT_EXEC);
    __builtin___clear_cache((char *)made, (char *)made + size);
}
typedef uint64_t (*door_t)(uint64_t, uint64_t, uint64_t, uint64_t, double);
static door_t door(const char *symbol) { return (door_t)find(symbol); }

/* the app's code: everything in the section "app" */
#define APP __attribute__((section("app"), noinline))
extern char __start_app[], __stop_app[];
APP static uint64_t app_calls(const char *symbol, uint64_t a, uint64_t b, uint64_t c, uint64_t d) {
    uint64_t got = door(symbol)(a, b, c, d, 5.0);
    __asm__ volatile("");   /* a frame of its own: no tail call */
    return got;
}
__attribute__((noinline)) static uint64_t system_calls(const char *symbol, uint64_t a, uint64_t b, uint64_t c, uint64_t d) {
    uint64_t got = door(symbol)(a, b, c, d, 5.0);
    __asm__ volatile("");
    return got;
}
APP static void app_calls_system(const char *symbol, uint64_t a) { system_calls(symbol, a, 0, 0, 0); __asm__ volatile(""); }
/* UIKit's part of an event, called through the app's own -sendEvent: */
__attribute__((noinline)) static void under(void (*what)(void)) {
    uintptr_t was = fl_press.base;
    fl_press.base = (uintptr_t)__builtin_frame_address(0);
    what();
    fl_press.base = was;
}
APP static void app_event(void (*what)(void)) { under(what); __asm__ volatile(""); }
static void uikit_only(void) { system_calls("dispatch_async", 5, 0, 0, 0); }
static void uikit_to_action(void) { app_calls("dispatch_async", 5, 0, 0, 0); }

static void press(void) { t_now += 60000000000ull; fl_press_finger_down(); t_now += 1000000; }
static int says(const char *what) { const char *w = fl_press_open_question(); return what ? w && !strcmp(w, what) : !w; }

static pthread_mutex_t gate = PTHREAD_MUTEX_INITIALIZER;
static void *returns(void *a) { pthread_mutex_lock(&gate); pthread_mutex_unlock(&gate); return a; }
static void *exits(void *a) { pthread_mutex_lock(&gate); pthread_mutex_unlock(&gate); pthread_exit(a); }
static int app_worked;
APP static void app_work(void *with) { app_worked = (int)(intptr_t)with; }
APP static pthread_t app_thread(void *(*run)(void *), void *with) {
    pthread_t t; app_calls("pthread_create", (uint64_t)&t, 0, (uint64_t)run, (uint64_t)with); return t;
}
static void top_here(void) { pthread_attr_t a; void *at; size_t n; pthread_getattr_np(pthread_self(), &a); pthread_attr_getstack(&a, &at, &n); pthread_attr_destroy(&a); t_mine = (uintptr_t)at + n; }
static void *background(void *a) { (void)a; top_here(); app_calls("dispatch_async", 77, 0, 0, 0); return NULL; }
static void *system_background(void *a) { (void)a; top_here(); system_calls("dispatch_async", 5, 0, 0, 0); return NULL; }

__attribute__((noinline)) static void tests(void) {
    /* 1. arguments, results, and every kind of entry, doors looked at and not */
    for (int open = 0; open < 2; open++) {
        fl_press.open = (uint32_t)open;
        press();
        if (!open) fl_press.armed = 0;
        calls = 0;
        EXPECT(system_calls("dispatch_group_leave", 1, 2, 3, 4) == 8 && calls == 1 && seen[0] == 1 && seen[1] == 2 && seen[2] == 3 && seen[3] == 4);
        EXPECT(hard_adrp(2) == 42);
        EXPECT(hard_out(4) == 5 && hard_out(INT64_MIN) == -7);
        EXPECT(hard_in(3) == 5);
        EXPECT(long_past(0) == 9 && long_past(5) == 4);
        register uint64_t self __asm__("x20") = 0x5e1f, async __asm__("x22") = 0xa51c;
        __asm__ volatile("" : "+r"(self), "+r"(async));
        system_calls("dispatch_after", 1, 2, 3, 4);
        __asm__ volatile("" : "+r"(self), "+r"(async));
        EXPECT(self == 0x5e1f && async == 0xa51c);
    }
    /* 2. who called */
    press(); EXPECT(says(NULL));
    system_calls("dispatch_async", 5, 0, 0, 0); EXPECT(says(NULL));
    app_calls("dispatch_async", 5, 0, 0, 0); EXPECT(says("queue"));
    press(); EXPECT(hard_adrp(2) == 42 && says("task"));   /* a Swift task: whoever starts it */
    press(); app_calls_system("dispatch_group_leave", 5); EXPECT(says("group"));
    press(); app_event(uikit_only); EXPECT(says(NULL));
    press(); app_event(uikit_to_action); EXPECT(says("queue"));
    uintptr_t base = fl_press.base;
    EXPECT(base);
    press(); fl_press.base = 0; system_calls("dispatch_async", 5, 0, 0, 0); EXPECT(says(NULL) && fl_press.base == base);   /* found again */
    press();
    uint64_t broken[4] = {(uint64_t)&broken[1], 0, 0, 0};   /* a chain that leaves the stack */
    broken[0] = 0x1000;
    EXPECT(fl_press_app_on_stack((uintptr_t)plain, (uintptr_t)broken) == 1);
    /* 3. what counts */
    press(); app_calls("dispatch_async", 77, 0, 0, 0); EXPECT(says(NULL) && fl_press.sent_at == t_now);   /* the main queue, from the main thread */
    press(); app_calls("dispatch_group_async", 5, 77, 0, 0); EXPECT(says(NULL));   /* the group comes first, then the queue */
    press(); app_calls("dispatch_group_async", 77, 5, 0, 0); EXPECT(says("queue"));
    press(); { pthread_t t; pthread_create(&t, NULL, background, NULL); pthread_join(t, NULL); } EXPECT(says("queue"));
    press(); { pthread_t t; pthread_create(&t, NULL, system_background, NULL); pthread_join(t, NULL); } EXPECT(says(NULL));
    press(); app_calls("CFRunLoopAddTimer", 1, 0x7133, 0, 0); EXPECT(says("timer") && t_timer == (void *)0x7133);
    /* a delayed call from before the finger: in the way only when it is due in a moment */
    t_now += 60000000000ull; app_calls("dispatch_after", t_now + 5000000000ull, 5, 0, 0);
    t_now += 3500000000ull; fl_press_finger_down(); EXPECT(says(NULL));
    t_now += 1200000000ull; EXPECT(says("due"));
    t_now += 350000000ull; EXPECT(says("due"));
    t_now += 100000000ull; EXPECT(says(NULL));
    /* a timer source that comes again and again */
    t_now += 60000000000ull; app_calls("dispatch_source_set_timer", 1, t_now + 100000000ull, 10000000000ull, 0);
    t_now += 25000000000ull; fl_press_finger_down(); EXPECT(says(NULL));
    t_now += 2000000000ull; fl_press_finger_down(); t_now += 2800000000ull; EXPECT(says("due"));
    app_calls("dispatch_source_set_timer", 1, t_now + 100000000000ull, 0, 0); EXPECT(!fl_press_due() && fl_press.laters == 1);   /* set anew: one entry a source */
    app_calls("dispatch_source_set_timer", 1, t_now + 100000000ull, 100000000ull, 0); t_now += 5000000000ull; EXPECT(fl_press_due());
    system_calls("dispatch_source_cancel", 1, 0, 0, 0); EXPECT(!fl_press_due());
    app_calls("dispatch_source_set_timer", 2, t_now + 100000000ull, 100000000ull, 0); EXPECT(fl_press_due() && fl_press.laters == 1);
    t_gone = 1; EXPECT(!fl_press_due()); t_gone = 0;   /* freed without a word */
    /* a library that starts a call for each image it sees: one entry; and more calls than there is room for */
    fl_press.laters = 0;
    for (int i = 0; i < 500; i++) { app_calls("dispatch_after", t_now + 10000000000ull, 5, 0, 0); t_now += 1000000; }
    EXPECT(fl_press.laters == 1 && !fl_press.off && !fl_press_due());
    t_now += 9700000000ull - 500000000ull; EXPECT(fl_press_due());
    t_now += 700000000ull; EXPECT(fl_press_due());
    t_now += 300000000ull; EXPECT(!fl_press_due());
    fl_press.laters = 0;
    for (int i = 0; i < 2 * FL_PRESS_LATER; i++) app_calls("dispatch_after", t_now + (uint64_t)(i + 10) * 1000000000ull, 5, 0, 0);
    EXPECT(!fl_press.off && fl_press.laters == FL_PRESS_LATER && !fl_press_due());
    for (int i = 0; i < 2 * FL_PRESS_LATER; i++) { t_now += (i ? 1 : 10) * 1000000000ull; EXPECT(fl_press_due()); }
    t_now += 2000000000ull; EXPECT(!fl_press_due());
    fl_press.laters = 0;
    /* an app that draws all the time: 60 turns of the main loop a second, also with twelve of our questions among them; not one at rest, nor one
     * whose main thread only we woke in the half second before the finger, as on a busy machine */
    EXPECT(!fl_press_lively(t_now));
    for (int i = 0; i < 30; i++) { t_now += 16666667; fl_press_turn(t_now); }
    EXPECT(fl_press_lively(t_now));
    for (int i = 0; i < 30; i++) { t_now += 16666667; if (i % 5 < 2) fl_press_question(); fl_press_turn(t_now); }
    EXPECT(fl_press_lively(t_now) && fl_press_turns.asked == 12);
    t_now += 1000000000ull; EXPECT(!fl_press_lively(t_now));
    for (int i = 0; i < 25; i++) { t_now += 20000000; if (i % 2) fl_press_question(); fl_press_turn(t_now); }
    EXPECT(!fl_press_lively(t_now));
    /* the app's threads */
    pthread_mutex_lock(&gate);
    pthread_t a = app_thread(returns, (void *)11), b = app_thread(exits, (void *)22);
    press(); EXPECT(says("own-thread") && fl_press.threads == 2);
    pthread_mutex_unlock(&gate);
    void *ra, *rb; pthread_join(a, &ra); pthread_join(b, &rb);
    EXPECT(ra == (void *)11 && rb == (void *)22 && fl_press.threads == 0 && says(NULL));
    /* the app's work on other queues, from before the finger: a function of the app's, a block of the app's; not the system's */
    press(); fl_press.armed = 0;
    app_calls("dispatch_async_f", 5, 33, (uint64_t)app_work, 0);
    EXPECT(fl_press.works == 1 && seen[2] != (uint64_t)app_work);
    press(); EXPECT(says("own-work"));
    ((void (*)(void *))seen[2])((void *)seen[1]);   /* the queue runs it */
    EXPECT(app_worked == 33 && fl_press.works == 0 && says(NULL));
    app_calls("dispatch_async_f", 77, 33, (uint64_t)app_work, 0);   /* the main queue's is not wrapped */
    EXPECT(seen[2] == (uint64_t)app_work && fl_press.works == 0);
    press(); system_calls("dispatch_group_async_f", 5, 6, 33, (uint64_t)returns); EXPECT(seen[3] == (uint64_t)returns && fl_press.works == 0);
    struct { void *isa; int flags, reserved; uintptr_t run; } block = {0, 0, 0, (uintptr_t)app_work}, made_by_dispatch = {0, 0, 0, (uintptr_t)returns};
    press(); app_calls("dispatch_async", 5, (uint64_t)&block, 0, 0); EXPECT(fl_press.works == 1); fl_press_work_ended();
    press(); app_calls("dispatch_async", 5, (uint64_t)&made_by_dispatch, 0, 0); EXPECT(fl_press.works == 0);
    /* what a finger started and what is not there yet: its delayed call until it is due, its work until it is done; not what was there before */
    t_now += 60000000000ull; fl_press.armed = 0; app_calls("dispatch_after", t_now + 2000000000ull, 5, 0, 0);
    app_calls("dispatch_async_f", 5, 33, (uint64_t)app_work, 0);
    fl_press_finger_down(); EXPECT(!fl_press_on_its_way());
    app_calls("dispatch_after", t_now + 5000000000ull, 5, 0, 0); EXPECT(!fl_press_on_its_way());   /* later than anybody waits */
    app_calls("dispatch_after", t_now + 400000000ull, 5, 0, 0); EXPECT(fl_press_on_its_way() && !strcmp(fl_press_on_its_way(), "timer"));
    t_now += 390000000ull; EXPECT(fl_press_on_its_way());
    t_now += 10000000ull; EXPECT(!fl_press_on_its_way());
    app_calls("dispatch_async_f", 5, 34, (uint64_t)app_work, 0); EXPECT(fl_press_on_its_way() && !strcmp(fl_press_on_its_way(), "work"));
    fl_press_work_ended(); EXPECT(!fl_press_on_its_way());
    fl_press_work_ended(); EXPECT(!fl_press_on_its_way() && fl_press.works == 0);
    system_calls("dispatch_after", t_now + 400000000ull, 5, 0, 0); EXPECT(!fl_press_on_its_way());
    /* 4. how long */
    press(); app_calls("dispatch_async", 5, 0, 0, 0); t_now += 100000000ull; fl_press_finger_down(); EXPECT(says("queue"));   /* the finger after it */
    t_now += 1000000000ull; fl_press_finger_down(); EXPECT(says("queue"));
    t_now += 1000000000ull; fl_press_finger_down(); EXPECT(says(NULL));
    t_now += 3100000000ull; EXPECT(says("old"));
    fl_press.off = "images"; press(); EXPECT(says("images")); fl_press.off = NULL;
}
/* UIApplicationMain, and the app's main() under it */
__attribute__((noinline, aligned(2048))) static void application_main(void) { uikit_only(); tests(); __asm__ volatile(""); }
APP static int app_main(void) {
    fl_press.open = 1; press(); uikit_only(); EXPECT(says("queue") && !fl_press.base);   /* before UIApplicationMain the app's main() is a caller like any other */
    fl_press.application_main = (uintptr_t)application_main;
    application_main();
    __asm__ volatile("");
    return failed;
}
int main(void) {
    t_main = pthread_self(); top_here(); (void)t_top;
    write_functions();
    pthread_key_create(&fl_press.thread_key, fl_press_thread_ended);
    fl_press.image[0].from = (uintptr_t)__start_app; fl_press.image[0].to = (uintptr_t)__stop_app; fl_press.images = 1;
    /* one door that cannot be moved: nothing at all is written */
    void (*const no[])(void) = {hard_no, short_b, short_brk, short_udf, short_self, loop_in};
    for (size_t i = 0; i < sizeof no / sizeof *no; i++) {
        uint32_t before[4], after[4], entry[8];
        memcpy(before, made, 16); memcpy(entry, (void *)no[i], 32); refuse = no[i];
        const char *bad = fl_press_open_doors(find);
        memcpy(after, made, 16); refuse = NULL;
        if (!bad || strcmp(bad, "pthread_cond_signal") || memcmp(before, after, 16) || memcmp(entry, (void *)no[i], 32) || fl_doors[0].go) {
            printf("entry %zu was not refused (%s)\n", i, bad ?: "no word"); return 1;
        }
    }
    EXPECT(fl_press_fits((uint32_t *)(uintptr_t)long_b) && fl_press_fits((uint32_t *)(uintptr_t)long_loop));
    EXPECT(!fl_press_open_doors(find) && fl_doors[0].go);
    uint64_t go = fl_doors[0].go;
    EXPECT(!fl_press_open_doors(find) && fl_doors[0].go == go);   /* again: nothing to do */
    int got = app_main();
    __asm__ volatile("");
    puts(got ? "FAILED" : "ok");
    return got;
}
'''

IMAGES = r'''
#include <stdint.h>
#include <stddef.h>
#define FL_ENTRY_FLUSH(p, n) ((void)0)
#include "app-runner/press_ledger.h"
static uint64_t fl_press_now(void) { return 1; }
static int64_t fl_press_when(uint64_t w) { return (int64_t)w; }
static int fl_press_is_main(void) { return 1; }
static uint64_t fl_press_main_queue(void) { return 0; }
static uintptr_t fl_press_stack_top(void) { return 0; }
static void fl_press_timer_added(void *t) { (void)t; }
static void fl_press_source_keep(int slot, uint64_t source) { (void)slot; (void)source; }
static int fl_press_source_gone(int slot) { (void)slot; return 0; }
static void fl_press_log_stack(uintptr_t pc, uintptr_t fp) { (void)pc; (void)fp; }
static void *fl_press_counted_block(void *block) { return block; }
static const char *path;
static const char *path_of(const void *mh) { (void)mh; return path; }
static int own(const char *id, uint32_t flags, const char *at) {
    static _Alignas(8) unsigned char b[4096]; memset(b, 0, sizeof b);
    struct mach_header_64 *mh = (void *)b; mh->magic = MH_MAGIC_64; mh->flags = flags; path = at;
    struct segment_command_64 *s = (void *)(mh + 1); s->cmd = LC_SEGMENT_64; s->cmdsize = sizeof *s; s->initprot = 5; s->vmaddr = 0x1000; s->vmsize = 0x100;
    mh->ncmds = 1; mh->sizeofcmds = sizeof *s;
    if (id) { struct dylib_command *d = (void *)(s + 1); d->cmd = LC_ID_DYLIB; d->dylib.name.offset = sizeof *d; strcpy((char *)(d + 1), id);
        d->cmdsize = (uint32_t)((sizeof *d + strlen(id) + 8) & ~7ul); mh->ncmds = 2; mh->sizeofcmds += d->cmdsize; }
    fl_press.images = 0; fl_press.swift.to = 0;
    fl_press_image(mh, 0x5000, path_of);
    if (fl_press.swift.to) return 2;
    if (fl_press.images && (fl_press.image[0].from != 0x6000 || fl_press.image[0].to != 0x6100)) return 9;
    return (int)fl_press.images;
}
int main(void) {
    printf("%d%d%d%d %d%d%d%d%d%d\n",
        own("@rpath/Kingfisher.framework/Kingfisher", 0, NULL), own(NULL, 0, "/x/My.app/My"), own("@rpath/libhermes.dylib", 0, NULL), own(NULL, 0, NULL),
        own("/System/Library/Frameworks/UIKit.framework/UIKit", 0, NULL), own("/usr/lib/libobjc.A.dylib", 0, NULL), own("/bin/LinuxUIObserver.dylib", 0, NULL),
        own("@rpath/Any.dylib", 0x80000000u, NULL), own(NULL, 0, "/r/System/Library/AccessibilityBundles/UIKit.axbundle/UIKit"), own("/usr/lib/swift/libswift_Concurrency.dylib", 0x80000000u, NULL));
    return 0;
}
'''


@unittest.skipUnless(platform.system() == 'Linux' and platform.machine() == 'aarch64' and shutil.which('cc'), 'needs an arm64 Linux host and a C compiler')
class PressLedger(unittest.TestCase):
    def run_c(self, source: str) -> str:
        with tempfile.TemporaryDirectory() as d:
            at = Path(d)
            (at / 'mach-o').mkdir()
            (at / 'mach-o/loader.h').write_text('#pragma once\n' + LOADER)
            (at / 't.c').write_text(source)
            subprocess.run(['cc', '-std=gnu11', '-O1', '-fno-omit-frame-pointer', '-mno-omit-leaf-frame-pointer', '-fno-pie', '-no-pie', '-pthread', '-Wall', '-Werror',
                            '-Wno-unused-function', '-I', str(at), '-I', str(RUNTIME), str(at / 't.c'), '-o', str(at / 't')], check=True, capture_output=True, text=True)
            got = subprocess.run([str(at / 't')], capture_output=True, text=True, timeout=30)
            return got.stdout.strip() + ('' if got.returncode == 0 else f'\nexit {got.returncode} {got.stderr}')

    def test_the_ledger_keeps_what_a_press_started(self):
        self.assertEqual(self.run_c(PROGRAM), 'ok')

    def test_the_apps_images_are_told_from_the_systems(self):
        """An own framework, the program, an engine, a program whose path nobody knows; then UIKit, libobjc, our observer, anything of the shared
        cache, a system bundle, and Swift's tasks, which have a range of their own."""
        self.assertEqual(self.run_c(IMAGES), '1111 000002')


class TwoHalves(unittest.TestCase):
    def test_the_core_reads_the_names_the_app_answers_with(self):
        core = (RUNTIME.parent / 'canon/go/adapters/hostfacts/observer_linux.go').read_text()
        core = core[core.index('func decodeHits('):core.index('func (o observer) Activity(')]
        answered = set(re.findall(r'out\[@"(\w+)"\]', ANSWER)) | set(re.findall(r'forKey:@"(\w+)"\]', ANSWER))
        self.assertEqual(answered, {'clear', 'why', 'coming', 'page', 'x', 'y', 'down_ms'})
        self.assertLessEqual(answered | {'press'}, set(re.findall(r'`json:"(\w+)"`', core)))
        self.assertIn('@"press"]) if (node[k]) h[k] = node[k];', OBSERVER)

    def test_clear_is_a_json_boolean(self):
        """A number would lose the node's whole answer in the core (see test_hit_rest)."""
        self.assertIn('dictionaryWithObject:(why ? @NO : @YES) forKey:@"clear"', ANSWER)
        # the app's timers are not kept alive: a run loop that ends with its thread lets go of one that is still valid
        self.assertIn('static __weak id fl_press_timers[FL_PRESS_TIMERS];', ANSWER)
        self.assertNotIn('kCFTypeArrayCallBacks', ANSWER)

    def test_the_kill_switch_comes_first(self):
        install = ANSWER[ANSWER.index('static void fl_press_install(void) {'):]
        self.assertRegex(install, r'^[^\n]*\n    const char \*v = getenv\("FROSTLINE_PRESS_LEDGER"\);\n    if \(v && !strcmp\(v, "0"\)\) return;\n')


if __name__ == '__main__':
    unittest.main()
