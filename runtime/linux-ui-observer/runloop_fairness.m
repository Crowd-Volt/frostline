/* Frostline (lab 2 turn 68, C179): the main run loop reaches kCFRunLoopBeforeWaiting at least every few ms while it is busy.
 *
 * CFRunLoop runs its kCFRunLoopBeforeWaiting observers only on a turn that is about to sleep: a turn that handled a version-0
 * source polls instead (__CFRunLoopRun: `poll = sourceHandledThisLoop || timeout == 0`, then `if (!poll) DoObservers(BW)`).
 * UIKit (23F77) does a set of jobs only from BeforeWaiting observers: the gesture environment's update and delayed-touch delivery,
 * _UIActionWhenIdle actions (keyboard input-session setup, keyboard cache, candidate updates), the main-thread autorelease pool
 * pop, the before/after-commit handlers, XCTest's CA-commit quiescence hook and backdrop settings changes.
 *
 * MEASURED (lab 2 t67/t68, rl67/rl68 probes): while an app animates or loads, the UpdateCycle loop tap (UpdateCycle.framework
 * UC::LoopTapCFRunLoop source0) is signalled on almost every turn (UIKit's _UIUpdateInputSetInputChanged), and the turns are
 * CPU-bound here, so frames run back to back and the main loop goes up to 60 turns / 1.3 s without BeforeWaiting.
 * KeePassium's keyboard -[_UIKeyboardStateManager didSetDelegate] idle action ran 244-953 ms late; Menu62's menu dismissal let a
 * delayed touch through (t66, C176). INFERRED: on a Mac the same frames finish well inside the frame interval, the loop sleeps
 * between them and BeforeWaiting runs every frame; UIKit only ever relied on that.
 *
 * Fix: one branch in __CFRunLoopRun. On a polling turn of the MAIN run loop, when no BeforeWaiting has run for
 * FROSTLINE_RUNLOOP_FAIRNESS_MS (default 16 ms, one 60 Hz frame), the mode's BeforeWaiting observers run there, through
 * CoreFoundation's own __CFRunLoopDoObservers (same locks, order, recursion and invalidation rules as the normal call), and the
 * turn then polls as before (no sleep, no AfterWaiting: exactly a turn that slept for zero time). Every other turn and every other
 * thread's run loop is unchanged.
 *
 * Mechanism: CoreFoundation 23F77 (LC_UUID E74D7B62-0AAC-3013-A55B-F15135D4BD2E) is checked, then the 24 bytes at the patch site
 * (__CFRunLoopRun+0x344: `cbz w23, poll; ldrb w8,[x19,#0x90]; tbz w8,#5; mov x0,x20; mov x1,x19; mov w2,#0x20`) and the first
 * 16 bytes of __CFRunLoopDoObservers. The first 16 bytes of the site become an absolute jump to frl_stub (below), which performs
 * the replaced instructions (BeforeWaiting observers when not polling, then +0x360) or asks frl_poll_due and continues at the
 * polling path (+0x3b8). Any mismatch: nothing is patched and one line says why. A process that loads both LinuxUIObserver.dylib
 * and FrostlineHostedTree.dylib patches once (the second image finds the jump already there).
 * Installation safety (lab 2 t70, pre-integration review 4.36 #427): the jump replaces four live instructions, which another thread
 * could be executing; no write order makes that safe on its own. The task is NOT single-threaded at this point (MEASURED t70: 6-7
 * threads in the app child when the constructor runs), so the patch is written with a stop-the-world protocol: every other
 * thread of the task is suspended (thread_suspend), its pc is read (thread_get_state ARM_THREAD_STATE64), and only when no pc is
 * inside the 16 patched bytes are they written (the literal, then the branch, then the first instruction as one aligned 32-bit
 * store) and the icache flushed, before every thread is resumed (a resume returns to user mode through a context-synchronizing
 * exception return, so a resumed thread fetches the new bytes). A thread inside the window: resume all, wait 1 ms, retry (20
 * tries). Between suspend and resume nothing allocates or takes a lock (the only calls are Mach thread calls and stores). If a
 * thread cannot be suspended or read, nothing is written and one line says so: never a torn instruction, only a missing fix.
 * FROSTLINE_RUNLOOP_FAIRNESS_TEST_THREAD=1 (tests only) first starts a thread that runs its own CFRunLoop (spinning in it), so
 * the protocol runs against a live loop.
 * Kill switch: FROSTLINE_RUNLOOP_FAIRNESS=0 in the app's environment. Log: "frostline-runloop-fairness ..." (install line; with
 * FROSTLINE_RUNLOOP_FAIRNESS_LOG=1 a count line every 10 s).
 */
#include <CoreFoundation/CoreFoundation.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach/mach_time.h>
#include <libkern/OSCacheControl.h>
#include <mach/mach.h>
#include <pthread.h>
#include <unistd.h>
#include <dlfcn.h>
#include "fl_runloop_fairness_gate.h"
#include <sys/mman.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>

/* The four CoreFoundation sites per LC_UUID: canon/stack/runtimes/<runtime>.json patch anchors corefoundation.runloop.*. */
/* BEGIN GENERATED runtime anchors (canon/stack/runtimes/runtime_anchor_scan.py emit-c): do not edit, rescan. */
#ifndef FL_ANCHOR_ROW_DEFINED
#define FL_ANCHOR_ROW_DEFINED 1
#include <stdint.h>
#include <string.h>
/* One runtime's site of a patch anchor: the image's LC_UUID, the site's offset from the image header, and what the
 * code must find at the site before it touches it (nwords instruction words, or the SHA-256 of sha_bytes bytes). */
typedef struct fl_anchor_row {
    const char *runtime;
    uint8_t uuid[16];
    uint32_t offset, nwords, words[8], sha_bytes;
    uint8_t sha256[32];
} fl_anchor_row;
/* The LC_UUID of a loaded 64-bit Mach-O image (file or shared cache), or NULL. */
static inline __attribute__((unused)) const uint8_t *fl_anchor_image_uuid(const void *header) {
    uint32_t h[6];
    if (!header) return 0;
    memcpy(h, header, sizeof h);
    if (h[0] != 0xfeedfacfu) return 0;
    const uint8_t *lc = (const uint8_t *)header + 32, *end = lc + h[5];
    for (uint32_t i = 0; i < h[4] && lc + 8 <= end; i++) {
        uint32_t c[2];
        memcpy(c, lc, sizeof c);
        if (c[1] < 8 || lc + c[1] > end) return 0;
        if (c[0] == 0x1b && c[1] >= 24) return lc + 8;
        lc += c[1];
    }
    return 0;
}
/* The row for the image at header (matched by its LC_UUID), or NULL: no row means this runtime has no measured site. */
static inline __attribute__((unused)) const fl_anchor_row *fl_anchor_find(const fl_anchor_row *rows, unsigned n, const void *header) {
    const uint8_t *u = fl_anchor_image_uuid(header);
    for (unsigned i = 0; u && i < n; i++)
        if (!memcmp(rows[i].uuid, u, 16)) return &rows[i];
    return 0;
}
#define FL_ANCHOR(name, header) fl_anchor_find(fl_anchor_##name, (unsigned)(sizeof(fl_anchor_##name) / sizeof(fl_anchor_##name[0])), (header))
#endif
/* corefoundation.runloop.before-waiting-resume: __CFRunLoopRun +0x360 in CoreFoundation.framework/CoreFoundation */
static const fl_anchor_row fl_anchor_frl_bw_resume[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0xe7,0x4d,0x7b,0x62,0x0a,0xac,0x30,0x13,0xa5,0x5b,0xf1,0x51,0x35,0xd4,0xbd,0x2e}, 0x92870, 0, {0}, 0, {0}},
};
/* corefoundation.runloop.do-observers: __CFRunLoopDoObservers in CoreFoundation.framework/CoreFoundation */
static const fl_anchor_row fl_anchor_frl_doobs[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0xe7,0x4d,0x7b,0x62,0x0a,0xac,0x30,0x13,0xa5,0x5b,0xf1,0x51,0x35,0xd4,0xbd,0x2e}, 0x92204, 4, {0xa9ba6ffc,0xa90167fa,0xa9025ff8,0xa90357f6}, 0, {0}},
};
/* corefoundation.runloop.poll-path: __CFRunLoopRun +0x3b8 in CoreFoundation.framework/CoreFoundation */
static const fl_anchor_row fl_anchor_frl_poll_path[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0xe7,0x4d,0x7b,0x62,0x0a,0xac,0x30,0x13,0xa5,0x5b,0xf1,0x51,0x35,0xd4,0xbd,0x2e}, 0x928c8, 0, {0}, 0, {0}},
};
/* corefoundation.runloop.observers: __CFRunLoopRun +0x344 in CoreFoundation.framework/CoreFoundation */
static const fl_anchor_row fl_anchor_frl_site[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0xe7,0x4d,0x7b,0x62,0x0a,0xac,0x30,0x13,0xa5,0x5b,0xf1,0x51,0x35,0xd4,0xbd,0x2e}, 0x92854, 6, {0x340003b7,0x39424268,0x362800a8,0xaa1403e0,0xaa1303e1,0x52800402}, 0, {0}},
};
/* END GENERATED runtime anchors */

/* read by frl_stub */
void *frl_main_rl, *frl_doobs, *frl_bw_resume, *frl_poll_path;
static uint64_t frl_threshold, frl_natural, frl_last_log, frl_tb_numer = 1, frl_tb_denom = 1;
static int frl_log, frl_pair = 1;

/* lab 3 v124 (L3-0435): a forced BeforeWaiting is followed by the mode's AfterWaiting observers, so the turn is exactly one that
 * slept for zero time (BeforeWaiting, sleep 0, AfterWaiting, then the sources). Without them a forced turn ran BeforeWaiting
 * observers twice in a row with no AfterWaiting between, which a real run loop never does; winit (every Rust/Bevy iOS app)
 * moves its state machine on that pairing and aborted at launch: "winit iOS bug: ProcessingRedraws happened unexpectedly"
 * (MEASURED lab 3 on the sealed canon 4.37 kit: Bevy main 3/3, the same build on the clean installed VM 3/3; 0/21 on kits
 * without this patch). FROSTLINE_RUNLOOP_FAIRNESS_PAIR=0 = BeforeWaiting only, as before. Called only on a forced turn. */
void frl_after(void *rl, void *rlm) {
    if (!frl_pair || !(((const uint8_t *)rlm)[0x90] & 0x40)) return;   /* rlm->_observerMask & kCFRunLoopAfterWaiting */
    ((void (*)(void *, void *, int))frl_doobs)(rl, rlm, 0x40);
}

/* bsky-sheet (12-16): a due forced turn waits while the main dispatch queue holds work (fl_runloop_fairness_gate.h says why,
 * with the measurement). The queue's state is its wake-up port: libdispatch sends one message when the main queue goes from
 * empty to non-empty and CoreFoundation receives it to drain the queue, so a queued message = blocks not drained yet. */
static fl_frl_gate frl_gate;
static uint64_t frl_recheck, frl_cap;
static mach_port_t (*frl_dq_port_fn)(void), frl_dq_port;   /* the port is read at the first due turn, inside the run loop */
static int frl_queue_waiting(void *unused) {
    (void)unused;
    if (frl_dq_port_fn) { frl_dq_port = frl_dq_port_fn(); frl_dq_port_fn = NULL; }
    if (!MACH_PORT_VALID(frl_dq_port)) return 0;
    mach_port_status_t st; mach_msg_type_number_t cnt = MACH_PORT_RECEIVE_STATUS_COUNT;
    if (mach_port_get_attributes(mach_task_self(), frl_dq_port, MACH_PORT_RECEIVE_STATUS, (mach_port_info_t)&st, &cnt) != KERN_SUCCESS) return 0;
    return st.mps_msgcount > 0;
}

/* called on every non-polling turn (the loop will run BeforeWaiting and sleep) */
void frl_idle_turn(void *rl) {
    if (rl != frl_main_rl) return;
    fl_frl_natural(&frl_gate, mach_absolute_time()); frl_natural++;
}
/* called on every polling turn: 1 = run the BeforeWaiting observers now */
int frl_poll_due(void *rl) {
    if (rl != frl_main_rl) return 0;
    uint64_t now = mach_absolute_time();
    if (!fl_frl_poll(&frl_gate, now, frl_threshold, frl_recheck, frl_cap, frl_queue_waiting, NULL)) return 0;
    if (frl_log && now - frl_last_log > frl_threshold * 625) {   /* threshold 16 ms -> every 10 s */
        frl_last_log = now;
        fprintf(stderr, "frostline-runloop-fairness forced=%llu natural=%llu deferred=%llu capped=%llu max_wait_us=%llu\n",
                (unsigned long long)frl_gate.forced, (unsigned long long)frl_natural, (unsigned long long)frl_gate.deferred,
                (unsigned long long)frl_gate.capped, (unsigned long long)(frl_gate.max_wait * frl_tb_numer / frl_tb_denom / 1000));
    }
    return 1;
}

/* Entered by an absolute jump from __CFRunLoopRun+0x344. Live there: x19 = rlm, x20 = rl, w23 = !poll (callee-saved);
 * x0-x18 and x30 are dead (both continuations reload what they use and call out). sp is 16-byte aligned. */
__asm__(
    ".text\n"
    ".p2align 2\n"
    ".private_extern _frl_stub\n"
    "_frl_stub:\n"
    "    stp x29, x30, [sp, #-16]!\n"
    "    mov x29, sp\n"
    "    cbz w23, 1f\n"
    "    mov x0, x20\n"
    "    bl _frl_idle_turn\n"
    "    b 2f\n"
    "1:  mov x0, x20\n"
    "    bl _frl_poll_due\n"
    "    cbz w0, 3f\n"
    "2:  ldrb w8, [x19, #0x90]\n"
    "    tbz w8, #5, 4f\n"
    "    mov x0, x20\n"
    "    mov x1, x19\n"
    "    mov w2, #0x20\n"
    "    adrp x16, _frl_doobs@PAGE\n"
    "    ldr x16, [x16, _frl_doobs@PAGEOFF]\n"
    "    blr x16\n"
    "4:  cbz w23, 5f\n"
    "    ldp x29, x30, [sp], #16\n"
    "    adrp x16, _frl_bw_resume@PAGE\n"
    "    ldr x16, [x16, _frl_bw_resume@PAGEOFF]\n"
    "    br x16\n"
    "5:  mov x0, x20\n"          /* L3-0435: a forced turn: AfterWaiting observers after the BeforeWaiting ones */
    "    mov x1, x19\n"
    "    bl _frl_after\n"
    "3:  ldp x29, x30, [sp], #16\n"
    "    adrp x16, _frl_poll_path@PAGE\n"
    "    ldr x16, [x16, _frl_poll_path@PAGEOFF]\n"
    "    br x16\n");
extern void frl_stub(void);

static const struct mach_header_64 *frl_cf(void) {
    for (uint32_t i = 0, n = _dyld_image_count(); i < n; ++i) {
        const char *name = _dyld_get_image_name(i);
        static const char suffix[] = "/CoreFoundation.framework/CoreFoundation";
        size_t l = name ? strlen(name) : 0, s = sizeof(suffix) - 1;
        if (l >= s && !strcmp(name + l - s, suffix)) return (const struct mach_header_64 *)_dyld_get_image_header(i);
    }
    return NULL;
}

/* tests only (FROSTLINE_RUNLOOP_FAIRNESS_TEST_THREAD=1): a second thread inside CFRunLoopRun when the installer checks */
static void frl_test_timer(CFRunLoopTimerRef t, void *info) { (void)t; (void)info; }
static void *frl_test_thread(void *arg) {
    CFRunLoopTimerRef t = CFRunLoopTimerCreate(NULL, CFAbsoluteTimeGetCurrent(), 0.0005, 0, 0, frl_test_timer, NULL);   /* busy loop */
    CFRunLoopAddTimer(CFRunLoopGetCurrent(), t, kCFRunLoopDefaultMode);
    __atomic_store_n((int *)arg, 1, __ATOMIC_RELEASE);
    CFRunLoopRun();
    return NULL;
}
static void frl_test_start_thread(void) {
    static int running; pthread_t th;
    if (pthread_create(&th, NULL, frl_test_thread, &running)) return;
    pthread_detach(th);
    for (int i = 0; i < 2000 && !__atomic_load_n(&running, __ATOMIC_ACQUIRE); i++) usleep(1000);
    usleep(20000);   /* well inside CFRunLoopRun by now */
}

/* Stop the world, check, write, resume (see the header). 1 = written. */
static int frl_patch_stopped(uint8_t *site, const uint32_t patch[4], int *threads, int *tries, const char **fail, kern_return_t *fkr) {
    thread_act_array_t th = NULL; mach_msg_type_number_t n = 0;
    mach_port_t self = mach_thread_self();
    int written = 0;
    if ((*fkr = task_threads(mach_task_self(), &th, &n)) != KERN_SUCCESS) { *fail = "task_threads failed"; mach_port_deallocate(mach_task_self(), self); return 0; }
    *threads = (int)n;
    uint8_t suspended[256]; if (n > sizeof(suspended)) { *fail = "too many threads"; goto out; }
    for (*tries = 1; *tries <= 20; ++*tries) {
        memset(suspended, 0, sizeof(suspended));
        int busy = 0;
        for (mach_msg_type_number_t i = 0; i < n && !*fail; i++) {
            if (th[i] == self) continue;
            if ((*fkr = thread_suspend(th[i])) != KERN_SUCCESS) { *fail = "thread_suspend failed"; break; }
            suspended[i] = 1;
            arm_thread_state64_t st; mach_msg_type_number_t cnt = ARM_THREAD_STATE64_COUNT;
            if ((*fkr = thread_get_state(th[i], ARM_THREAD_STATE64, (thread_state_t)&st, &cnt)) != KERN_SUCCESS) { *fail = "thread_get_state failed"; break; }
            uintptr_t pc = (uintptr_t)arm_thread_state64_get_pc(st);
            if (pc >= (uintptr_t)site && pc < (uintptr_t)site + 16) busy = 1;
        }
        if (!*fail && !busy) {
            uint32_t *w = (uint32_t *)site;   /* ordered: literal, branch, then the first instruction (one aligned 32-bit store) */
            __atomic_store_n(&w[2], patch[2], __ATOMIC_RELAXED); __atomic_store_n(&w[3], patch[3], __ATOMIC_RELAXED);
            __atomic_store_n(&w[1], patch[1], __ATOMIC_RELEASE);
            __atomic_store_n(&w[0], patch[0], __ATOMIC_RELEASE);
            sys_icache_invalidate(site, 16);
            written = 1;
        }
        for (mach_msg_type_number_t i = 0; i < n; i++) if (suspended[i]) thread_resume(th[i]);
        if (written || *fail) break;
        usleep(1000);
    }
    if (!written && !*fail) *fail = "a thread stayed inside the patch window";
out:
    for (mach_msg_type_number_t i = 0; i < n; i++) mach_port_deallocate(mach_task_self(), th[i]);
    vm_deallocate(mach_task_self(), (vm_address_t)th, n * sizeof(*th));
    mach_port_deallocate(mach_task_self(), self);
    return written;
}

__attribute__((constructor)) static void frl_install(void) {
    const char *e = getenv("FROSTLINE_RUNLOOP_FAIRNESS");
    if (e && !strcmp(e, "0")) { fprintf(stderr, "frostline-runloop-fairness off (FROSTLINE_RUNLOOP_FAIRNESS=0)\n"); return; }
    const struct mach_header_64 *h = frl_cf();
    const fl_anchor_row *at_site = FL_ANCHOR(frl_site, h), *at_doobs = FL_ANCHOR(frl_doobs, h),
                        *at_bw = FL_ANCHOR(frl_bw_resume, h), *at_poll = FL_ANCHOR(frl_poll_path, h);
    uint8_t *base = (uint8_t *)h, *site = at_site ? base + at_site->offset : NULL;
    const uint32_t jump[2] = {0x58000050, 0xd61f0200};   /* ldr x16, #8; br x16 */
    const char *why = NULL;
    if (!at_site || !at_doobs || !at_bw || !at_poll) why = "no run-loop anchors for this CoreFoundation LC_UUID";
    else if (!memcmp(site, jump, sizeof(jump))) {   /* the other Frostline image patched it */
        fprintf(stderr, "frostline-runloop-fairness already installed by another image\n"); return; }
    else if (memcmp(site, at_site->words, 4 * at_site->nwords)) why = "patch-site bytes differ";
    else if (memcmp(base + at_doobs->offset, at_doobs->words, 4 * at_doobs->nwords)) why = "__CFRunLoopDoObservers bytes differ";
    if (why) { fprintf(stderr, "frostline-runloop-fairness not installed: %s\n", why); return; }
    if (getenv("FROSTLINE_RUNLOOP_FAIRNESS_TEST_THREAD") && !strcmp(getenv("FROSTLINE_RUNLOOP_FAIRNESS_TEST_THREAD"), "1")) frl_test_start_thread();
    double ms = 16; const char *t = getenv("FROSTLINE_RUNLOOP_FAIRNESS_MS");
    if (t && atof(t) > 0) ms = atof(t);
    mach_timebase_info_data_t tb; mach_timebase_info(&tb);
    frl_threshold = (uint64_t)(ms * 1e6 * tb.denom / tb.numer);
    frl_recheck = (uint64_t)(1e6 * tb.denom / tb.numer);              /* 1 ms between queue reads while a turn waits */
    frl_cap = (uint64_t)(500e6 * tb.denom / tb.numer);                /* then at most 500 ms of waiting */
    frl_tb_numer = tb.numer; frl_tb_denom = tb.denom;
    frl_log = getenv("FROSTLINE_RUNLOOP_FAIRNESS_LOG") && !strcmp(getenv("FROSTLINE_RUNLOOP_FAIRNESS_LOG"), "1");
    frl_pair = !(getenv("FROSTLINE_RUNLOOP_FAIRNESS_PAIR") && !strcmp(getenv("FROSTLINE_RUNLOOP_FAIRNESS_PAIR"), "0"));
    frl_main_rl = (void *)CFRunLoopGetMain();
    frl_dq_port_fn = (mach_port_t (*)(void))dlsym(RTLD_DEFAULT, "_dispatch_get_main_queue_port_4CF");
    frl_doobs = base + at_doobs->offset; frl_bw_resume = base + at_bw->offset; frl_poll_path = base + at_poll->offset;
    uint32_t patch[4]; memcpy(patch, jump, sizeof(jump)); *(uint64_t *)&patch[2] = (uint64_t)(uintptr_t)frl_stub;
    uintptr_t pg = (uintptr_t)site & ~(uintptr_t)(PAGE_SIZE - 1);
    size_t len = ((uintptr_t)site + sizeof(patch) - pg + PAGE_SIZE - 1) & ~(size_t)(PAGE_SIZE - 1);
    /* RWX while writing so other threads already running code on this page never see it non-executable */
    if (mprotect((void *)pg, len, PROT_READ | PROT_WRITE | PROT_EXEC)) { fprintf(stderr, "frostline-runloop-fairness not installed: mprotect failed\n"); return; }
    int threads = 0, tries = 0; const char *fail = NULL; kern_return_t fkr = 0;
    int ok = frl_patch_stopped(site, patch, &threads, &tries, &fail, &fkr);
    mprotect((void *)pg, len, PROT_READ | PROT_EXEC);
    if (!ok) { fprintf(stderr, "frostline-runloop-fairness not installed: %s (kr=%d, threads=%d, tries=%d)\n", fail, fkr, threads, tries); return; }
    fprintf(stderr, "frostline-runloop-fairness installed (main run loop, %.1f ms, other threads suspended=%d, tries=%d, after-waiting=%d, queue-gate=%d)\n", ms, threads - 1, tries, frl_pair, frl_dq_port_fn != NULL);
}
