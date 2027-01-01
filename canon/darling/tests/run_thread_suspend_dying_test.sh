#!/usr/bin/env bash
# D335: thread_suspend() of a thread that dies instead of stopping returns, as XNU's does: KERN_SUCCESS when it dies during
# the wait, KERN_TERMINATED without a stop count when it was already dying. thread_wait() waited only for
# the target to park in dtape_thread_wait_while_user_suspended() or to handle a signal, and a dying thread does neither, so
# the suspender waited for ever (a stop-the-world collector or crash reporter that suspends every thread of a task hung on
# a short-lived one). The real thread_suspend(), thread_wait() and dtape_thread_dying() are cut from the tree's
# duct-tape/src/thread.c and run on the host over a model of the duct-tape thread, its lock and its suspension condvar.
# Adapted from darlinghq/darlingserver tests/thread-suspend-dying.* (52d1fc3, GPL-3.0), which runs a guest instead.
set -euo pipefail
darling=$(realpath "${1:?usage: run_thread_suspend_dying_test.sh DARLING_TREE}")
src=$darling/src/external/darlingserver/duct-tape/src/thread.c

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

awk '
    /^void thread_wait\(/ || /^void dtape_thread_dying\(/ { grab = 1 }
    /^thread_suspend\(thread_t thread\)/ { grab = 1; print "kern_return_t" }
    grab { print }
    grab && /^};?$/ { grab = 0; print "" }
' "$src" >"$work/extracted.inc"
for fn in 'void thread_wait(' 'void dtape_thread_dying(' 'thread_suspend(thread_t thread)'; do
    grep -qF "$fn" "$work/extracted.inc" || { echo "FAIL: $fn not found in $src"; exit 2; }
done

cat >"$work/harness.c" <<'C'
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

typedef int kern_return_t;
typedef int boolean_t;
typedef int wait_result_t;
#define TRUE 1
#define FALSE 0
#define KERN_SUCCESS 0
#define KERN_INVALID_ARGUMENT 4
#define KERN_TERMINATED 37
#define THREAD_INTERRUPTED 2
#define TH_WAIT 0x01
#define TH_UNINT 0x08
#define TH_TERMINATE 0x10

typedef pthread_mutex_t dtape_mutex_t;
typedef pthread_cond_t dtape_condvar_t;
#define dtape_mutex_lock(m) pthread_mutex_lock(m)
#define dtape_mutex_unlock(m) pthread_mutex_unlock(m)
#define dtape_condvar_wait(c, m) pthread_cond_wait(c, m)
#define dtape_condvar_signal(c, n) ((void)(n), pthread_cond_broadcast(c))

struct task { int unused; };
static struct task kernel_task_storage, guest_task;
#define kernel_task (&kernel_task_storage)

struct thread {
	pthread_mutex_t sched_lock, mtx;
	int state;
	int wait_result;
	boolean_t active;
	int user_stop_count, suspend_count;
	struct task* task;
};
typedef struct thread* thread_t;
#define THREAD_NULL ((thread_t)NULL)

typedef struct dtape_thread {
	bool processing_signal, waiting_suspended, suspension_dying, lab3_interrupt_deferred;
	unsigned long lab3_sigexc_gen;
	dtape_mutex_t suspension_mutex;
	dtape_condvar_t suspension_condvar;
	struct thread xnu_thread;
} dtape_thread_t;

static dtape_thread_t* dtape_thread_for_xnu_thread(thread_t t) {
	return (dtape_thread_t*)((char*)t - offsetof(dtape_thread_t, xnu_thread));
}
#define thread_lock(t) pthread_mutex_lock(&(t)->sched_lock)
#define thread_unlock(t) pthread_mutex_unlock(&(t)->sched_lock)
#define thread_mtx_lock(t) pthread_mutex_lock(&(t)->mtx)
#define thread_mtx_unlock(t) pthread_mutex_unlock(&(t)->mtx)
static void dtape_lab3_wr_note(thread_t t, int r, unsigned w) { (void)t; (void)r; (void)w; }
static void dtape_wait_timer_cancel_locked(thread_t t) { (void)t; }
static kern_return_t clear_wait_internal(thread_t t, wait_result_t r) { (void)t; (void)r; return 0; }
/* the suspension signal goes to a thread that is exiting: it never takes it, so it never parks */
static void thread_hold(thread_t t) { t->suspend_count++; }
static thread_t current_thread(void) { return NULL; }
#define dtape_log_debug(...) ((void)0)

#include "extracted.inc"

static dtape_thread_t target;
static kern_return_t suspend_result = -1;
static volatile int suspend_returned;

static void* suspender(void* arg) {
	(void)arg;
	suspend_result = thread_suspend(&target.xnu_thread);
	suspend_returned = 1;
	return NULL;
}

static void on_alarm(int sig) {
	(void)sig;
	static const char msg[] = "FAIL: thread_suspend of a thread that died is still waiting after 5 s\n";
	(void)!write(1, msg, sizeof(msg) - 1);
	_exit(1);
}

static void reset(void) {
	pthread_mutex_init(&target.suspension_mutex, NULL);
	pthread_cond_init(&target.suspension_condvar, NULL);
	pthread_mutex_init(&target.xnu_thread.sched_lock, NULL);
	pthread_mutex_init(&target.xnu_thread.mtx, NULL);
	target.processing_signal = target.waiting_suspended = target.suspension_dying = false;
	target.xnu_thread.active = TRUE;
	target.xnu_thread.task = &guest_task;
	target.xnu_thread.state = 0;
	target.xnu_thread.user_stop_count = target.xnu_thread.suspend_count = 0;
	suspend_returned = 0;
	suspend_result = -1;
}

int main(void) {
	signal(SIGALRM, on_alarm);
	int failures = 0;

	/* 1: the suspender waits; then the target dies */
	reset();
	alarm(5);
	pthread_t t;
	pthread_create(&t, NULL, suspender, NULL);
	usleep(50000);
	if (suspend_returned) {
		printf("FAIL: thread_suspend returned (%d) before the target stopped or died\n", suspend_result);
		failures++;
	}
	dtape_thread_dying(&target);
	pthread_join(t, NULL);
	alarm(0);
	printf("%s suspend, then death: thread_suspend returned %d (want KERN_SUCCESS, as XNU answers a thread that dies during the wait)\n",
		suspend_result == KERN_SUCCESS ? "ok" : "FAIL", suspend_result);
	failures += suspend_result != KERN_SUCCESS;

	/* 2: the target is already dying when the suspension comes */
	reset();
	dtape_thread_dying(&target);
	alarm(5);
	kern_return_t kr = thread_suspend(&target.xnu_thread);
	alarm(0);
	bool ok2 = kr == KERN_TERMINATED && target.xnu_thread.user_stop_count == 0;
	printf("%s death, then suspend: thread_suspend returned %d with stop count %d (want KERN_TERMINATED %d, 0)\n",
		ok2 ? "ok" : "FAIL", kr, (int)target.xnu_thread.user_stop_count, KERN_TERMINATED);
	failures += !ok2;

	/* 3: a live thread that parks: thread_suspend still succeeds */
	reset();
	alarm(5);
	pthread_create(&t, NULL, suspender, NULL);
	usleep(20000);
	pthread_mutex_lock(&target.suspension_mutex);
	target.waiting_suspended = true;
	pthread_mutex_unlock(&target.suspension_mutex);
	pthread_cond_broadcast(&target.suspension_condvar);
	pthread_join(t, NULL);
	alarm(0);
	printf("%s a thread that parks: thread_suspend returned %d (want KERN_SUCCESS)\n",
		suspend_result == KERN_SUCCESS ? "ok" : "FAIL", suspend_result);
	failures += suspend_result != KERN_SUCCESS;

	if (failures) {
		printf("FAIL: %d case(s)\n", failures);
		return 1;
	}
	puts("PASS: thread_suspend of a thread that dies instead of stopping returns as XNU's does");
	return 0;
}
C
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wno-unused-function -Wno-unused-variable -pthread -I "$work" "$work/harness.c" -o "$work/harness"
"$work/harness"
