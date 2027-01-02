/* press_ledger.h: did the last press start anything that can still change the screen?
 *
 * `tap LABEL` twice on one button: the second tap must not land where the first one is about to open a page. The app's word "the button
 * stands still" says nothing about that (the page may come in 100 ms), so the core watched the pixels under the button for a while instead.
 * The app knows more. What comes later was started by somebody: a delayed call, work on another thread, a task, a timer, a message to
 * another process. The doors for all of that are a handful of functions. They are watched at their entry (entry_patch.h), for every caller,
 * from the moment a finger goes down; a call counts when a frame of the app's own code stands on the caller's stack. Nothing counted:
 * the press is worked off. Anything counted, or anything this cannot see: "cannot tell", and the core watches the pixels as before.
 *
 * Not seen through the doors, and asked for when the question comes instead: threads the app runs itself (they can look at a variable the
 * press set), and its own timers that are due in a moment.
 *
 * This half is plain C and runs on an arm64 host too (canon/stack/runner/tests/test_press_ledger.py). The other half, press_answer.h,
 * asks UIKit. Kill switch: FROSTLINE_PRESS_LEDGER=0. */
#ifndef FL_PRESS_LEDGER_H
#define FL_PRESS_LEDGER_H
#include <mach-o/loader.h>
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include "../linux-ui-observer/entry_patch.h"
#include "../linux-ui-observer/fl_image_name.h"

/* What the arguments of a door say. */
enum fl_door_kind {
    FL_DOOR_CALL,       /* the call itself is the news */
    FL_DOOR_ANY,        /* the call is news whoever makes it: SwiftUI starts a view's .task and a share button's work itself */
    FL_DOOR_QUEUE,      /* x0 is the queue. Work the main thread gives its own queue is done when it has slept twice since: no news */
    FL_DOOR_QUEUE1,     /* x1 is the queue */
    FL_DOOR_AFTER,      /* x0 is a dispatch_time_t */
    FL_DOOR_SOURCE,     /* x1 is the first dispatch_time_t, x2 the interval in ns */
    FL_DOOR_CANCEL,     /* x0 is a source that ends: no news, and its timer comes no more */
    FL_DOOR_TIMER,      /* x1 is a CFRunLoopTimerRef */
    FL_DOOR_THREAD,     /* x2 and x3 are the routine and its argument */
};
typedef struct {
    const char *symbol, *says;
    enum fl_door_kind kind;
    int needed;         /* 0: an app without this library cannot call it */
    int work;           /* the work that goes to a queue: +n the block is in xn, -n its argument is in xn and its function in the next; 0 none */
    uint64_t go;        /* the way on: the moved entry instructions, then the rest of the function */
} fl_door_t;

static fl_door_t fl_doors[] = {
    {"dispatch_async", "queue", FL_DOOR_QUEUE, 1, 1, 0},
    {"dispatch_async_f", "queue", FL_DOOR_QUEUE, 1, -1, 0},
    {"dispatch_barrier_async", "queue", FL_DOOR_QUEUE, 1, 1, 0},
    {"dispatch_barrier_async_f", "queue", FL_DOOR_QUEUE, 1, -1, 0},
    {"dispatch_group_async", "queue", FL_DOOR_QUEUE1, 1, 2, 0},
    {"dispatch_group_async_f", "queue", FL_DOOR_QUEUE1, 1, -2, 0},
    {"dispatch_group_notify", "group", FL_DOOR_CALL, 1, 0, 0},
    {"dispatch_group_notify_f", "group", FL_DOOR_CALL, 1, 0, 0},
    {"dispatch_group_leave", "group", FL_DOOR_CALL, 1, 0, 0},
    {"dispatch_semaphore_signal", "signal", FL_DOOR_CALL, 1, 0, 0},
    {"dispatch_after", "later", FL_DOOR_AFTER, 1, 0, 0},
    {"dispatch_after_f", "later", FL_DOOR_AFTER, 1, 0, 0},
    {"dispatch_source_set_timer", "timer", FL_DOOR_SOURCE, 1, 0, 0},
    {"dispatch_source_cancel", "timer", FL_DOOR_CANCEL, 1, 0, 0},
    {"dispatch_source_merge_data", "signal", FL_DOOR_CALL, 1, 0, 0},
    {"dispatch_resume", "queue", FL_DOOR_CALL, 1, 0, 0},
    {"dispatch_activate", "queue", FL_DOOR_CALL, 1, 0, 0},
    {"dispatch_async_swift_job", "task", FL_DOOR_QUEUE, 1, 0, 0},
    {"swift_task_create", "task", FL_DOOR_ANY, 0, 0, 0},
    {"CFRunLoopAddTimer", "timer", FL_DOOR_TIMER, 1, 0, 0},
    {"pthread_create", "thread", FL_DOOR_THREAD, 1, 0, 0},
    {"pthread_cond_signal", "signal", FL_DOOR_CALL, 1, 0, 0},
    {"pthread_cond_broadcast", "signal", FL_DOOR_CALL, 1, 0, 0},
    {"xpc_connection_send_message", "message", FL_DOOR_CALL, 1, 0, 0},
    {"xpc_connection_send_message_with_reply", "message", FL_DOOR_CALL, 1, 0, 0},
    {"xpc_session_send_message", "message", FL_DOOR_CALL, 1, 0, 0},
    {"xpc_session_send_message_with_reply_async", "message", FL_DOOR_CALL, 1, 0, 0},
    /* SwiftUI.withAnimation(_:completionCriteria:_:completion:) and Transaction.addAnimationCompletion(criteria:_:) */
    {"$s7SwiftUI13withAnimation_18completionCriteria_0E0xAA0D0VSg_AA0d10CompletionF0VxyKXEyyctKlF", "animation", FL_DOOR_CALL, 0, 0, 0},
    {"$s7SwiftUI11TransactionV22addAnimationCompletion8criteria_yAA0eF8CriteriaV_yyctF", "animation", FL_DOOR_CALL, 0, 0, 0},
};
#define FL_DOORS ((int)(sizeof(fl_doors) / sizeof(fl_doors[0])))

#define FL_PRESS_LOOK_NS 3000000000ull    /* how long after a finger the doors are looked at */
#define FL_PRESS_SOON_NS 450000000ll      /* a timer of the app's that is due within this may open a page before the pixels would have shown it */
#define FL_PRESS_KEEP_NS 2000000000ull    /* how long a counted call blocks, also when another finger came after it */
#define FL_PRESS_LATER 128
#define FL_PRESS_NEAR_NS 100000000ll      /* single calls that are due this close together share an entry: a library that starts one per image it sees */
#define FL_PRESS_IMAGES 512
#define FL_PRESS_DEPTH 512
#define FL_PRESS_MAIN_SIZE 1024           /* UIApplicationMain is shorter, and nothing of the app's lies near it */

typedef struct { int64_t due, until, every; uint64_t source; } fl_later_t;   /* ns; every 0 = once, some time from due to until */

static struct {
    uint32_t open;                /* set for good once all is in place: the doors for timers and threads are looked at from then on */
    uint32_t armed;               /* a finger's time runs: the other doors are looked at, too */
    uint64_t armed_at;
    uint64_t noted_at;            /* the last counted call; 0 = none yet */
    const char *noted;            /* what it was */
    uint32_t works_before;        /* how much of that there was when the finger went down */
    int64_t soonest;              /* when the next single call comes that was set in a finger's time; past = none */
    uint64_t sent_at;             /* the app's last call that gave the main queue work, on the main thread */
    const char *off;              /* cannot tell, for good: why */
    uint32_t threads;             /* threads of the app's own that run now */
    uint32_t works;               /* work the app gave to other queues that is not done: it can look at a variable the press set, too */
    pthread_key_t thread_key;
    uintptr_t application_main;   /* where UIApplicationMain begins */
    uintptr_t base;               /* its frame, once seen: no frame from here up is a caller of anything */
    struct { uintptr_t from, to; } swift;   /* libswift_Concurrency: what it starts late (Task.sleep) has no frame of the app's under it */
    struct { uintptr_t from, to; } image[FL_PRESS_IMAGES];   /* the code of the app's own images */
    uint32_t images;
    fl_later_t later[FL_PRESS_LATER];
    uint32_t laters;
    pthread_mutex_t mu;           /* later[] */
    int log;                      /* FROSTLINE_PRESS_LEDGER=log: 1, every answer on stderr; =doors: 2, every call through a door while a finger's
                                   * time runs, too (names for every frame: the app gets slower) */
} fl_press = {.mu = PTHREAD_MUTEX_INITIALIZER};

/* Given by press_answer.h (or by the test): the clock in ns, what a dispatch_time_t is in it, whether this is the main thread, the main
 * queue, the top of this thread's stack, and a run loop timer the app added. */
static uint64_t fl_press_now(void);
static int64_t fl_press_when(uint64_t dispatch_time);
static int fl_press_is_main(void);
static uint64_t fl_press_main_queue(void);
static uintptr_t fl_press_stack_top(void);
static void fl_press_timer_added(void *timer);
static void fl_press_source_keep(int slot, uint64_t source);   /* later[slot] is about this source: so that it can be told when it is freed */
static int fl_press_source_gone(int slot);
static void fl_press_log_stack(uintptr_t pc, uintptr_t fp);
static void *fl_press_counted_block(void *block);   /* a block that runs this one once and then takes 1 from fl_press.works */

static int fl_press_swift_code(uintptr_t pc) { return pc >= fl_press.swift.from && pc < fl_press.swift.to; }
static int fl_press_own_code(uintptr_t pc) {
    uint32_t n = __atomic_load_n(&fl_press.images, __ATOMIC_ACQUIRE);
    for (uint32_t i = 0; i < n; i++) if (pc >= fl_press.image[i].from && pc < fl_press.image[i].to) return 1;
    return 0;
}

/* An image of the app's own: not from the shared cache and not named as a part of the system. */
static int fl_press_own_image(const struct mach_header_64 *mh, const char *(*path_of)(const void *)) {
    if (mh->flags & 0x80000000u) return 0;   /* MH_DYLIB_IN_CACHE */
    const char *name = fl_image_install_name((const struct mach_header *)mh);
    if (!name) {   /* a program or a bundle: only its place says whose it is */
        const char *path = path_of(mh);
        return !path || strstr(path, ".app/") != NULL;
    }
    return strncmp(name, "/System/", 8) && strncmp(name, "/usr/lib/", 9) && strncmp(name, "/bin/", 5) && strncmp(name, "/Developer/", 11);
}

static void fl_press_image(const struct mach_header_64 *mh, intptr_t slide, const char *(*path_of)(const void *)) {
    if (mh->magic != MH_MAGIC_64) return;
    const char *leaf = fl_press.swift.to ? NULL : fl_image_leaf(fl_image_install_name((const struct mach_header *)mh));
    int swift = leaf && !strcmp(leaf, "libswift_Concurrency.dylib");
    if (!swift && !fl_press_own_image(mh, path_of)) return;
    const char *c = (const char *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, c += ((const struct load_command *)c)->cmdsize) {
        const struct segment_command_64 *s = (const struct segment_command_64 *)c;
        if (s->cmd != LC_SEGMENT_64 || !(s->initprot & 4)) continue;
        if (swift) { fl_press.swift.from = (uintptr_t)(s->vmaddr + slide); fl_press.swift.to = (uintptr_t)(s->vmaddr + slide + s->vmsize); return; }
        uint32_t n = fl_press.images;   /* dyld adds one image at a time */
        if (n == FL_PRESS_IMAGES) { fl_press.off = "images"; return; }
        fl_press.image[n].from = (uintptr_t)(s->vmaddr + slide);
        fl_press.image[n].to = (uintptr_t)(s->vmaddr + slide + s->vmsize);
        __atomic_store_n(&fl_press.images, n + 1, __ATOMIC_RELEASE);
    }
}

/* The next frame of a chain: 1, 0 at its end, -1 when it is broken (outside the stack, or not going up). */
static int fl_press_up(uintptr_t *pc, uintptr_t *fp, uintptr_t low, uintptr_t top) {
    uintptr_t at = *fp & 0x0fffffffffffffffull;   /* Swift marks the frame of an async function in the top bits */
    if (!at) return 0;
    if (at < low || (at & 7) || at + 16 > top) return -1;
    uintptr_t next = ((uintptr_t *)at)[0] & 0x0fffffffffffffffull;
    *pc = ((uintptr_t *)at)[1] & 0x0000ffffffffffffull;
    *fp = next;
    if (!next) return *pc ? 1 : 0;
    return next > at ? 1 : -1;
}

/* Whether the app's own code stands on this stack: pc is an address in the innermost function, fp that function's frame. On the main thread
 * the look ends at UIApplicationMain: the app's main() below it stands under everything and is no caller of it. A chain that breaks off, or
 * is longer than this looks, is taken for the app's. */
static int fl_press_app_on_stack(uintptr_t pc, uintptr_t fp) {
    uintptr_t top = fl_press_stack_top(), low = (uintptr_t)__builtin_frame_address(0);
    int main_thread = fl_press_is_main();
    pc &= 0x0000ffffffffffffull;
    for (int depth = 0; depth < FL_PRESS_DEPTH; depth++) {
        if (main_thread && fl_press.base && (fp & 0x0fffffffffffffffull) >= fl_press.base) return 0;
        if (main_thread && pc >= fl_press.application_main && pc < fl_press.application_main + FL_PRESS_MAIN_SIZE) { fl_press.base = fp & 0x0fffffffffffffffull; return 0; }
        if (fl_press_own_code(pc)) return 1;
        int more = fl_press_up(&pc, &fp, low, top);
        if (more < 1) return more < 0;
    }
    return 1;
}

static void fl_press_note(const char *says) {
    __atomic_store_n(&fl_press.noted, says, __ATOMIC_RELEASE);
    __atomic_store_n(&fl_press.noted_at, fl_press_now(), __ATOMIC_RELEASE);
}

/* A delayed call (source 0) or a timer source of the app's. A source has one entry, whatever is set on it later. Full: a single call goes to the
 * entry it widens least, so this says "due" too often and never too seldom. */
static void fl_press_later(int64_t due, int64_t every, uint64_t source) {
    int64_t now = (int64_t)fl_press_now(), least = INT64_MAX;
    int at = -1, near = -1;
    pthread_mutex_lock(&fl_press.mu);
    for (int i = 0; i < (int)fl_press.laters; i++) {
        fl_later_t *e = &fl_press.later[i];
        if (source && e->source == source) { at = i; near = -1; break; }
        if (e->source ? fl_press_source_gone(i) : e->until < now - 1000000000ll) { *e = (fl_later_t){0}; at = i; continue; }
        if (source || e->source) continue;
        int64_t wider = (due < e->due ? e->due - due : 0) + (due > e->until ? due - e->until : 0);
        if (wider < least) { least = wider; near = i; }
    }
    if (at < 0 && fl_press.laters < FL_PRESS_LATER) at = (int)fl_press.laters++;
    if (near >= 0 && (least < FL_PRESS_NEAR_NS || at < 0)) {
        fl_later_t *e = &fl_press.later[near];
        if (due < e->due) e->due = due;
        if (due > e->until) e->until = due;
        if (at == (int)fl_press.laters - 1) fl_press.laters--;
    } else if (at < 0) fl_press.off = "timers";
    else {
        fl_press.later[at] = (fl_later_t){due, due, every, source};
        if (source) fl_press_source_keep(at, source);
    }
    pthread_mutex_unlock(&fl_press.mu);
}
/* A single call set in a finger's time, for the answer "this is still on its way". */
static void fl_press_comes_at(int64_t due) {
    int64_t now = (int64_t)fl_press_now();
    pthread_mutex_lock(&fl_press.mu);
    if (due > now && (fl_press.soonest <= now || due < fl_press.soonest)) fl_press.soonest = due;
    pthread_mutex_unlock(&fl_press.mu);
}
static void fl_press_source_ended(uint64_t source) {   /* dispatch_source_cancel: whoever calls it */
    pthread_mutex_lock(&fl_press.mu);
    for (uint32_t i = 0; i < fl_press.laters; i++) if (source && fl_press.later[i].source == source) fl_press.later[i] = (fl_later_t){0};
    pthread_mutex_unlock(&fl_press.mu);
}

/* A delayed call or a timer source of the app's that is due in a moment, or was due just now. */
static int fl_press_due(void) {
    int64_t now = (int64_t)fl_press_now();
    int due = 0;
    pthread_mutex_lock(&fl_press.mu);
    for (uint32_t i = 0; i < fl_press.laters && !due; i++) {
        fl_later_t *e = &fl_press.later[i];
        if (e->source && fl_press_source_gone((int)i)) { *e = (fl_later_t){0}; continue; }
        int64_t at = e->due, until = e->until, every = e->every;
        if (every > 0 && at < now) until = at += (now - at + every - 1) / every * every;
        due = until > now - 100000000ll && at < now + FL_PRESS_SOON_NS;
        if (every > 0 && !due) due = at - every > now - 100000000ll && at - every >= e->due;
    }
    pthread_mutex_unlock(&fl_press.mu);
    return due;
}

/* The app's own threads: counted from their first instruction to their end, however they end. */
typedef struct { void *(*run)(void *); void *with; } fl_thread_t;
static void fl_press_thread_ended(void *one) { (void)one; __atomic_fetch_sub(&fl_press.threads, 1, __ATOMIC_ACQ_REL); }
static void *fl_press_thread(void *box) {
    fl_thread_t t = *(fl_thread_t *)box;
    free(box);
    pthread_setspecific(fl_press.thread_key, &fl_press);
    return t.run(t.with);
}

static void fl_press_work_ended(void) { __atomic_fetch_sub(&fl_press.works, 1, __ATOMIC_ACQ_REL); }
typedef struct { void (*run)(void *); void *with; } fl_work_t;
static void fl_press_work(void *box) {
    fl_work_t w = *(fl_work_t *)box;
    free(box);
    w.run(w.with);
    fl_press_work_ended();
}
/* Work of the app's for another queue is counted from here to its end. Whose it is, its code says: a plain block of the app's, or a function
 * of the app's. A block made by dispatch_block_create is libdispatch's and stays as it is: it can be waited for and cancelled by its address. */
static void fl_press_count_work(const fl_door_t *d, uint64_t *a) {
    if (d->work > 0) {
        struct { void *isa; int flags, reserved; uintptr_t run; } *b = (void *)a[d->work];
        if (!b || !fl_press_own_code(b->run & 0x0000ffffffffffffull)) return;
        void *counted = fl_press_counted_block(b);
        if (!counted) return;
        __atomic_fetch_add(&fl_press.works, 1, __ATOMIC_ACQ_REL);
        a[d->work] = (uint64_t)counted;
    } else {
        uint64_t *with = &a[-d->work], *run = with + 1;
        fl_work_t *w = fl_press_own_code(*run & 0x0000ffffffffffffull) ? malloc(sizeof *w) : NULL;
        if (!w) return;
        *w = (fl_work_t){(void (*)(void *))*run, (void *)*with};
        __atomic_fetch_add(&fl_press.works, 1, __ATOMIC_ACQ_REL);
        *with = (uint64_t)w;
        *run = (uint64_t)fl_press_work;
    }
}

/* A door that is looked at without a finger, too: what it starts is asked for later. */
static int fl_press_keeps(const fl_door_t *d) { return d->work || d->kind == FL_DOOR_AFTER || d->kind == FL_DOOR_SOURCE || d->kind == FL_DOOR_CANCEL || d->kind == FL_DOOR_TIMER || d->kind == FL_DOOR_THREAD; }

/* A call through a door. a[0..7] are x0..x7 as the caller set them; what is written there is what the function gets. */
__attribute__((used)) static void fl_press_door(fl_door_t *d, uint64_t *a, uintptr_t pc, uintptr_t fp) {
    int looks = __atomic_load_n(&fl_press.armed, __ATOMIC_ACQUIRE) != 0;
    if (looks && fl_press_now() - fl_press.armed_at > FL_PRESS_LOOK_NS) { __atomic_store_n(&fl_press.armed, 0, __ATOMIC_RELEASE); looks = 0; }
    uint64_t queue = d->kind == FL_DOOR_QUEUE ? a[0] : d->kind == FL_DOOR_QUEUE1 ? a[1] : 0;
    if (d->work && queue != fl_press_main_queue()) fl_press_count_work(d, a);
    if (d->kind == FL_DOOR_CANCEL) { fl_press_source_ended(a[0]); return; }
    if (!looks && (d->work || !fl_press_keeps(d))) return;
    int main_thread = fl_press_is_main(), own = d->kind == FL_DOOR_ANY || fl_press_app_on_stack(pc, fp) || fl_press_swift_code(pc);
    int sent = main_thread && queue && queue == fl_press_main_queue();
    if (looks && fl_press.log > 1) {
        char line[200];
        int n = snprintf(line, sizeof line, "frostline-press door %s own=%d main=%d sent=%d at_ms=%.1f", d->symbol, own, main_thread, sent, (double)(fl_press_now() - fl_press.armed_at) / 1e6);
        if (n > 0 && write(STDERR_FILENO, line, (size_t)n) < 0) {}
        fl_press_log_stack(pc, fp);
    }
    if (!own) return;
    if (sent) { fl_press.sent_at = fl_press_now(); return; }
    if (looks) fl_press_note(d->says);
    switch (d->kind) {
    case FL_DOOR_AFTER: {
        int64_t due = fl_press_when(a[0]);
        fl_press_later(due, 0, 0);
        if (looks) fl_press_comes_at(due);
        break; }
    case FL_DOOR_SOURCE: fl_press_later(fl_press_when(a[1]), a[2] < (1ull << 62) ? (int64_t)a[2] : 0, a[0]); break;
    case FL_DOOR_TIMER: fl_press_timer_added((void *)a[1]); break;
    case FL_DOOR_THREAD: {
        fl_thread_t *t = malloc(sizeof *t);
        if (!t) { fl_press.off = "thread"; break; }
        *t = (fl_thread_t){(void *(*)(void *))a[2], (void *)a[3]};
        __atomic_fetch_add(&fl_press.threads, 1, __ATOMIC_ACQ_REL);   /* one that fails to start stays counted: cannot tell */
        a[2] = (uint64_t)fl_press_thread;
        a[3] = (uint64_t)t;
        break; }
    default: break;
    }
}

/* What a stub jumps to when the doors are looked at: x17 = the door. Every register a call can use to pass something is kept (these functions
 * are C's and Swift's; the callee keeps x19 to x28), fl_press_door may change x0 to x7, and it goes on at the door's `go`. */
void fl_press_slow(void) __attribute__((visibility("hidden")));
#ifdef __APPLE__
#define FL_PRESS_C(name) "_" name
#define FL_PRESS_HIDDEN ".private_extern "
#else
#define FL_PRESS_C(name) name
#define FL_PRESS_HIDDEN ".hidden "
#endif
_Static_assert(offsetof(fl_door_t, go) == 32, "fl_press_slow reads it");
__asm__(".text\n .balign 4\n .globl " FL_PRESS_C("fl_press_slow") "\n" FL_PRESS_HIDDEN FL_PRESS_C("fl_press_slow") "\n" FL_PRESS_C("fl_press_slow") ":\n"
        "stp x29, x30, [sp, #-288]!\n mov x29, sp\n"
        "stp x0, x1, [sp, #16]\n stp x2, x3, [sp, #32]\n stp x4, x5, [sp, #48]\n stp x6, x7, [sp, #64]\n"
        "stp x8, x9, [sp, #80]\n stp x10, x11, [sp, #96]\n stp x12, x13, [sp, #112]\n stp x14, x15, [sp, #128]\n str x17, [sp, #144]\n"
        "stp q0, q1, [sp, #160]\n stp q2, q3, [sp, #192]\n stp q4, q5, [sp, #224]\n stp q6, q7, [sp, #256]\n"
        "mov x0, x17\n add x1, sp, #16\n mov x2, x30\n ldr x3, [sp]\n bl " FL_PRESS_C("fl_press_door") "\n"
        "ldp q6, q7, [sp, #256]\n ldp q4, q5, [sp, #224]\n ldp q2, q3, [sp, #192]\n ldp q0, q1, [sp, #160]\n"
        "ldr x17, [sp, #144]\n ldp x14, x15, [sp, #128]\n ldp x12, x13, [sp, #112]\n ldp x10, x11, [sp, #96]\n ldp x8, x9, [sp, #80]\n"
        "ldp x6, x7, [sp, #64]\n ldp x4, x5, [sp, #48]\n ldp x2, x3, [sp, #32]\n ldp x0, x1, [sp, #16]\n"
        "ldp x29, x30, [sp], #288\n ldr x16, [x17, #32]\n br x16\n");

/* The i-th of a function's first four instructions (site) at another address: written to out (one word), with up to one far jump or one
 * literal in far. A jump within the four stays as it is: they stand in the same order at the new place. Returns 0 for a kind this does not
 * know: the door is then left alone. */
static int fl_press_move(const uint32_t *site, int i, uint32_t *out, uint32_t *far, int *far_words) {
    uint32_t w = site[i];
    uint64_t at = (uint64_t)(uintptr_t)(site + i);
    *far_words = 0;
    int64_t reach = (int64_t)((uintptr_t)far - (uintptr_t)out) / 4;
    if ((w & 0x9f000000u) == 0x90000000u || (w & 0x9f000000u) == 0x10000000u) {   /* adrp, adr: load the address instead */
        int64_t imm = (int64_t)((((uint64_t)(w >> 5) & 0x7ffff) << 2 | ((w >> 29) & 3)) << 43) >> 43;
        uint64_t to = w >> 31 ? (at & ~0xfffull) + ((uint64_t)imm << 12) : at + (uint64_t)imm;
        *out = 0x58000000u | ((uint32_t)reach & 0x7ffff) << 5 | (w & 31);   /* ldr x, literal */
        memcpy(far, &to, 8);
        *far_words = 2;
        return 1;
    }
    int bits = (w & 0x7e000000u) == 0x36000000u ? 14 : (w & 0x7e000000u) == 0x34000000u || (w & 0xff000010u) == 0x54000000u ? 19
             : (w & 0xfc000000u) == 0x14000000u ? 26 : 0;
    if (bits) {   /* tbz, tbnz; cbz, cbnz, b.cond; b: jump to a far jump */
        uint32_t mask = (1u << bits) - 1, shift = bits == 26 ? 0 : 5;
        int64_t imm = (int64_t)((uint64_t)(w >> shift & mask) << (64 - bits)) >> (64 - bits);
        if (i + imm >= 0 && i + imm < 4) { *out = w; return 1; }
        *out = (w & ~(mask << shift)) | ((uint32_t)reach & mask) << shift;
        far[0] = 0x58000050u;   /* ldr x16, #8; br x16 */
        far[1] = 0xd61f0200u;
        uint64_t to = at + (uint64_t)(imm * 4);
        memcpy(far + 2, &to, 8);
        *far_words = 4;
        return 1;
    }
    if ((w & 0xfc000000u) == 0x94000000u || (w & 0x3b000000u) == 0x18000000u || (w & 0xfe000000u) == 0xd6000000u) return 0;   /* bl; ldr literal; br, blr, ret */
    *out = w;
    return 1;
}

/* Where a direct jump at SITE[i] goes, as an index from SITE; *ALWAYS: it is no condition (b). Anything else: i itself and 0. */
static int64_t fl_press_jump(const uint32_t *site, int64_t i, int *always) {
    uint32_t w = site[i];
    int bits = (w & 0x7e000000u) == 0x36000000u ? 14 : (w & 0x7e000000u) == 0x34000000u || (w & 0xff000000u) == 0x54000000u ? 19 : (w & 0xfc000000u) == 0x14000000u ? 26 : 0;
    *always = bits == 26;
    if (!bits) return i;
    return i + ((int64_t)((uint64_t)(w >> (bits == 26 ? 0 : 5)) << (64 - bits)) >> (64 - bits));
}

/* Are the 16 bytes at SITE one function's, and its entry alone? A function can be shorter: after an instruction that never goes on (b, brk, udf)
 * the next word is the next function's, unless something before it jumps there. And a loop can come back to the second, third or fourth word,
 * which would find half an address: looked for as far as the function's page goes, 1,024 words at most. */
static int fl_press_fits(const uint32_t *site) {
    int64_t reached = 0;   /* the last word that something before it leads to */
    for (int i = 0; i < 4; i++) {
        if (i > reached) return 0;
        int always;
        int64_t to = fl_press_jump(site, i, &always);
        int ends = always || (site[i] & 0xffe0001fu) == 0xd4200000u || !(site[i] >> 16);
        if (!ends && reached < i + 1) reached = i + 1;
        if (to > reached && to < 4) reached = to;
    }
    int64_t rest = (int64_t)((4096 - ((uintptr_t)site & 4095)) / 4);
    for (int64_t i = 4; i < rest && i < 1024; i++) {
        int always;
        int64_t to = fl_press_jump(site, i, &always);
        if (to > 0 && to < 4) return 0;
    }
    return 1;
}

/* The way through a door, 40 words at most: look at the flag; closed: the moved instructions and on; open: fl_press_slow, which comes back
 * to the moved instructions. x16 and x17 are free at a function's entry. */
enum { FL_PRESS_STUB = 48 };
static int fl_press_stub(uint32_t *s, fl_door_t *d, uint32_t *site) {
    uint32_t far = 24;
    uint64_t flag = (uint64_t)(fl_press_keeps(d) ? &fl_press.open : &fl_press.armed), slow = (uint64_t)fl_press_slow, self = (uint64_t)d, on = (uint64_t)(site + 4);
    if (!fl_press_fits(site)) return 0;
    memset(s, 0, FL_PRESS_STUB * 4);
    s[0] = 0x58000000u | 16u << 5 | 16;          /* ldr x16, flag   (word 16) */
    s[1] = 0xb9400210u;                          /* ldr w16, [x16] */
    s[2] = 0x35000000u | 8u << 5 | 16;           /* cbnz w16, word 10 */
    for (int i = 0; i < 4; i++) {
        int words = 0;
        if (!fl_press_move(site, i, s + 3 + i, s + far, &words)) return 0;
        far += (uint32_t)(words + 1) & ~1u;
    }
    s[7] = 0x58000000u | 15u << 5 | 16;          /* ldr x16, on     (word 22) */
    s[8] = 0xd61f0200u;                          /* br x16 */
    s[9] = 0xd4200000u;                          /* brk */
    s[10] = 0x58000000u | 8u << 5 | 17;          /* ldr x17, self   (word 18) */
    s[11] = 0x58000000u | 9u << 5 | 16;          /* ldr x16, slow   (word 20) */
    s[12] = 0xd61f0200u;                         /* br x16 */
    memcpy(s + 16, &flag, 8);
    memcpy(s + 18, &self, 8);
    memcpy(s + 20, &slow, 8);
    memcpy(s + 22, &on, 8);
    d->go = (uint64_t)(s + 3);
    return 1;
}

/* Puts a stub at every door that is there and has none yet. Returns the door that cannot be watched, or NULL. */
static const char *fl_press_open_doors(void *(*find)(const char *)) {
    size_t page = (size_t)getpagesize();
    uint32_t *site[FL_DOORS] = {0};
    int todo = 0;
    for (int i = 0; i < FL_DOORS; i++) {
        if (fl_doors[i].go) continue;
        site[i] = find(fl_doors[i].symbol);
        if (!site[i] && fl_doors[i].needed) return fl_doors[i].symbol;
        todo += site[i] != NULL;
    }
    if (!todo) return NULL;
    size_t size = ((size_t)todo * FL_PRESS_STUB * 4 + page - 1) & ~(page - 1);
    uint32_t *s = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (s == MAP_FAILED) return "no room for the stubs";
    const char *bad = NULL;
    for (int i = 0, k = 0; i < FL_DOORS && !bad; i++)
        if (site[i] && !fl_press_stub(s + FL_PRESS_STUB * k++, &fl_doors[i], site[i])) bad = fl_doors[i].symbol;
    if (!bad && mprotect(s, size, PROT_READ | PROT_EXEC)) bad = "stubs not executable";
    if (bad) {   /* nothing was written yet: no function has changed */
        for (int i = 0; i < FL_DOORS; i++) if (site[i]) fl_doors[i].go = 0;
        munmap(s, size);
        return bad;
    }
    FL_ENTRY_FLUSH(s, size);
    for (int i = 0, k = 0; i < FL_DOORS; i++) {
        if (!site[i]) continue;
        uint32_t *stub = s + FL_PRESS_STUB * k++;
        uintptr_t at = (uintptr_t)site[i] & ~(uintptr_t)(page - 1), end = (uintptr_t)site[i] + 16;
        if (mprotect((void *)at, end - at, PROT_READ | PROT_WRITE | PROT_EXEC)) { bad = fl_doors[i].symbol; continue; }
        fl_entry_write(site[i], (uint64_t)stub);
        if (mprotect((void *)at, end - at, PROT_READ | PROT_EXEC) && !bad) bad = "code page left writable";
    }
    return bad;
}

static void fl_press_finger_down(void) {
    fl_press.armed_at = fl_press_now();
    fl_press.works_before = __atomic_load_n(&fl_press.works, __ATOMIC_ACQUIRE);
    __atomic_store_n(&fl_press.armed, 1, __ATOMIC_RELEASE);
}

/* What a finger started and what is not there yet; NULL when nothing is known of. */
static const char *fl_press_on_its_way(void) {
    int64_t now = (int64_t)fl_press_now();
    pthread_mutex_lock(&fl_press.mu);
    int later = fl_press.soonest > now && fl_press.soonest < now + (int64_t)FL_PRESS_LOOK_NS;
    pthread_mutex_unlock(&fl_press.mu);
    return later ? "timer" : __atomic_load_n(&fl_press.works, __ATOMIC_ACQUIRE) > fl_press.works_before ? "work" : NULL;
}

/* Why the ledger cannot say that the press is worked off; NULL when it can. */
static const char *fl_press_open_question(void) {
    if (fl_press.off) return fl_press.off;
    if (!__atomic_load_n(&fl_press.armed, __ATOMIC_ACQUIRE) || fl_press_now() - fl_press.armed_at > FL_PRESS_LOOK_NS) return "old";
    uint64_t noted = __atomic_load_n(&fl_press.noted_at, __ATOMIC_ACQUIRE);
    if (noted && (noted >= fl_press.armed_at || fl_press_now() - noted < FL_PRESS_KEEP_NS)) return __atomic_load_n(&fl_press.noted, __ATOMIC_ACQUIRE);
    if (__atomic_load_n(&fl_press.threads, __ATOMIC_ACQUIRE)) return "own-thread";
    if (__atomic_load_n(&fl_press.works, __ATOMIC_ACQUIRE)) return "own-work";
    return fl_press_due() ? "due" : NULL;
}
/* Does the app's main thread never rest, because something draws all the time? It is asked when a finger comes, of the half second before: so many
 * turns of the main loop say yes. A turn that one of our own questions to the app woke it for does not count: a tap by label asks about a
 * dozen, and on a busy machine the last tap's lie in that half second. All on the main thread. */
#define FL_PRESS_PASSES 16
#define FL_PRESS_LIVELY_NS 500000000ull
static struct { uint64_t at[FL_PRESS_PASSES]; uint32_t n, asked; int ours; } fl_press_turns;
static void fl_press_question(void) { fl_press_turns.ours = 1; }
static void fl_press_turn(uint64_t now) {   /* the main thread goes to sleep */
    if (fl_press_turns.ours) { fl_press_turns.ours = 0; fl_press_turns.asked++; return; }
    fl_press_turns.at[fl_press_turns.n++ % FL_PRESS_PASSES] = now;
}
static int fl_press_lively(uint64_t now) {
    uint64_t oldest = fl_press_turns.at[fl_press_turns.n % FL_PRESS_PASSES];
    return oldest && now - oldest < FL_PRESS_LIVELY_NS;
}
#endif
