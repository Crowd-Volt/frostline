#!/usr/bin/env bash
# D478: uninterruptible waits (TH_UNINT) survive dtape_thread_sigexc_enter(), dtape_thread_dying(),
# and dtape_thread_entering(), deferring interruption to the next interruptible wait.
set -euo pipefail
darling=$(realpath "${1:?usage: run_dserver_unint_wait_test.sh DARLING_TREE}")
ds="$darling/src/external/darlingserver"
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT

python3 - "$ds/duct-tape/src/thread.c" "$tmp/funcs.inc" <<'PY'
import sys
src = open(sys.argv[1]).read()
def cut(sig):
    i = src.index(sig)
    # find matching closing '};'
    j = src.index("\n};", i)
    return src[i:j+3] + "\n"

out = []
for sig in (
    "void dtape_thread_entering(",
    "void dtape_thread_sigexc_enter(",
    "void dtape_thread_dying(",
    "wait_result_t thread_mark_wait_locked(",
):
    out.append(cut(sig))
open(sys.argv[2], "w").write("\n".join(out))
PY

cat > "$tmp/probe.c" <<'C'
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#define TH_WAIT 0x01
#define TH_SUSP 0x02
#define TH_RUN  0x04
#define TH_UNINT 0x08
#define TH_TERMINATE 0x10

#define THREAD_UNINT 0
#define THREAD_INTERRUPTIBLE 1
#define THREAD_ABORTSAFE 2
#define TH_OPT_INTMASK 0x0003

typedef int wait_result_t;
typedef int wait_interrupt_t;
#define THREAD_WAITING -1
#define THREAD_AWAKENED 0
#define THREAD_TIMED_OUT 1
#define THREAD_INTERRUPTED 2
#define kThreadWaitNone 0

struct thread {
    int state;
    wait_result_t wait_result;
    unsigned block_hint;
    unsigned pending_block_hint;
};
typedef struct thread* thread_t;

typedef int dtape_mutex_t;
typedef int dtape_condvar_t;
typedef struct dtape_thread {
    bool lab3_block_wait;
    bool lab3_result_unread;
    bool lab3_interrupt_deferred;
    unsigned long lab3_sigexc_gen;
    bool suspension_dying;
    dtape_mutex_t suspension_mutex;
    dtape_condvar_t suspension_condvar;
    struct thread xnu_thread;
} dtape_thread_t;

static dtape_thread_t* dtape_thread_for_xnu_thread(thread_t x) {
    return (dtape_thread_t*)((char*)x - offsetof(dtape_thread_t, xnu_thread));
}
static int clear_wait_calls, timer_cancel_calls;
static void thread_lock(thread_t t) { (void)t; }
static void thread_unlock(thread_t t) { (void)t; }
static void dtape_stub_safe(void) {}
static void dtape_wait_timer_cancel_locked(thread_t t) { (void)t; timer_cancel_calls++; }
static void dtape_lab3_wr_note(thread_t t, int r, unsigned w) { (void)t; (void)r; (void)w; }
static unsigned long long thread_tid(thread_t t) { (void)t; return 1; }
static void clear_wait_internal(thread_t t, wait_result_t r) { (void)t; (void)r; clear_wait_calls++; }
static void dtape_mutex_lock(dtape_mutex_t* m) { (void)m; }
static void dtape_mutex_unlock(dtape_mutex_t* m) { (void)m; }
static void dtape_condvar_signal(dtape_condvar_t* c, size_t n) { (void)c; (void)n; }
#define dprintf(fd, ...) ((void)0)

#include "funcs.inc"

#define CHECK(cond, msg) do { if (!(cond)) { printf("FAIL %s (line %d)\n", msg, __LINE__); return 1; } else { printf("PASS %s\n", msg); } } while (0)

int main(void) {
    dtape_thread_t t = {0};
    thread_t x = &t.xnu_thread;

    // 1. THREAD_UNINT sets TH_WAIT | TH_UNINT
    wait_result_t wr = thread_mark_wait_locked(x, THREAD_UNINT);
    CHECK(wr == THREAD_WAITING && (x->state & (TH_WAIT | TH_UNINT)) == (TH_WAIT | TH_UNINT), "mark-wait-unint");

    // 2. sigexc_enter leaves TH_UNINT wait intact and sets lab3_interrupt_deferred
    clear_wait_calls = 0;
    dtape_thread_sigexc_enter(&t);
    CHECK((x->state & (TH_WAIT | TH_UNINT)) == (TH_WAIT | TH_UNINT) && x->wait_result == THREAD_WAITING && clear_wait_calls == 0 && t.lab3_interrupt_deferred,
          "sigexc-enter-preserves-unint");

    // 3. dtape_thread_entering preserves TH_WAIT | TH_UNINT
    dtape_thread_entering(&t);
    CHECK((x->state & (TH_WAIT | TH_UNINT | TH_RUN)) == (TH_WAIT | TH_UNINT | TH_RUN), "entering-preserves-unint");

    // 4. Another THREAD_UNINT wait does not consume deferred interrupt
    wr = thread_mark_wait_locked(x, THREAD_UNINT);
    CHECK(wr == THREAD_WAITING && t.lab3_interrupt_deferred, "second-unint-not-interrupted");

    // 5. Next interruptible wait consumes deferred interrupt immediately
    wr = thread_mark_wait_locked(x, THREAD_ABORTSAFE);
    CHECK(wr == THREAD_INTERRUPTED && x->wait_result == THREAD_INTERRUPTED && !t.lab3_interrupt_deferred,
          "next-interruptible-wait-gets-deferred-interrupt");

    // 6. dtape_thread_dying preserves TH_UNINT wait and defers interruption
    wr = thread_mark_wait_locked(x, THREAD_UNINT);
    clear_wait_calls = 0;
    dtape_thread_dying(&t);
    CHECK((x->state & (TH_WAIT | TH_UNINT)) == (TH_WAIT | TH_UNINT) && x->wait_result == THREAD_WAITING && clear_wait_calls == 0 && t.lab3_interrupt_deferred,
          "dying-preserves-unint");

    // 7. Plain interruptible wait IS interrupted by sigexc_enter and cleared by entering
    t.lab3_interrupt_deferred = false;
    wr = thread_mark_wait_locked(x, THREAD_INTERRUPTIBLE);
    CHECK(wr == THREAD_WAITING && x->state == TH_WAIT, "mark-wait-interruptible");
    dtape_thread_entering(&t);
    CHECK((x->state & TH_WAIT) == 0 && (x->state & TH_RUN) != 0, "entering-clears-interruptible-wait");

    wr = thread_mark_wait_locked(x, THREAD_INTERRUPTIBLE);
    clear_wait_calls = 0;
    dtape_thread_sigexc_enter(&t);
    CHECK(x->wait_result == THREAD_INTERRUPTED && clear_wait_calls == 1 && (x->state & TH_WAIT) == 0,
          "sigexc-interrupts-interruptible-wait");
    return 0;
}
C

"${CC:-cc}" -std=gnu11 -O2 -Wall -Wextra -Werror -Wno-unused-function -I"$tmp" "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
