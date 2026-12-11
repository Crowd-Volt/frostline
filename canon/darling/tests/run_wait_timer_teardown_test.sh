#!/usr/bin/env bash
# D334: dtape_thread_destroy() waits for a wait-timer expiration already in flight with the thread lock dropped. The
# expiration (thread_timer_expire) drops its own count under that lock, so spinning on the count with the lock held never
# ended: the server thread tearing the thread down and the timer thread deadlocked. The real cancel-and-wait section of
# dtape_thread_destroy() and the real dtape_wait_timer_cancel_locked() are cut from the tree's duct-tape/src/thread.c and
# run on the host against a model thread lock, with a timer thread that is already expiring (timer_call_cancel() misses it).
set -euo pipefail
darling=$(realpath "${1:?usage: run_wait_timer_teardown_test.sh DARLING_TREE}")
src=$darling/src/external/darlingserver/duct-tape/src/thread.c

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

awk '
    /^static void dtape_wait_timer_cancel_locked\(/ { grab = 1 }
    grab { print }
    grab && /^}/ { exit }
' "$src" >"$work/cancel.inc"
awk '
    /^void dtape_thread_destroy\(/ { in_fn = 1 }
    in_fn && /Cancel wait timer/ { armed = 1 }
    armed && !grab && /^\t \*\// { grab = 1; next }
    grab && /pull the thread from any waitqs/ { exit }
    grab { print }
' "$src" >"$work/section.inc"
[[ -s $work/section.inc ]] || { echo "FAIL: the wait-timer section of dtape_thread_destroy not found in $src"; exit 2; }
grep -q 'wait_timer_active' "$work/section.inc" || { echo "FAIL: the extracted section does not wait for wait_timer_active"; exit 2; }

cat >"$work/harness.c" <<'C'
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#define TRUE 1
#define FALSE 0
typedef int boolean_t;
struct timer_call { int unused; };
struct thread {
	pthread_mutex_t lock;
	boolean_t wait_timer_is_set;
	int wait_timer_active;
	struct timer_call wait_timer;
};
typedef struct thread* thread_t;
typedef struct { struct thread xnu_thread; } dtape_thread_t;

#define thread_lock(th) pthread_mutex_lock(&(th)->lock)
#define thread_unlock(th) pthread_mutex_unlock(&(th)->lock)
static void delay(int us) { usleep(us); }
/* the expiration was already dequeued and is running: the cancel misses it, as timer_call_cancel() does then */
static boolean_t timer_call_cancel(struct timer_call* call) { (void)call; return FALSE; }

#if HAVE_CANCEL
#include "cancel.inc"
#endif

static void destroy_section(dtape_thread_t* thread) {
#include "section.inc"
}

static dtape_thread_t victim;
static volatile int expire_started;

/* thread_timer_expire(): takes the thread lock to drop its count */
static void* expire(void* arg) {
	(void)arg;
	expire_started = 1;
	thread_lock(&victim.xnu_thread);
	victim.xnu_thread.wait_timer_active--;
	thread_unlock(&victim.xnu_thread);
	return NULL;
}

static void on_alarm(int sig) {
	(void)sig;
	static const char msg[] = "FAIL: dtape_thread_destroy still waits for the wait timer after 5 s (deadlock with its expiration)\n";
	(void)!write(1, msg, sizeof(msg) - 1);
	_exit(1);
}

#include <signal.h>
int main(void) {
	pthread_mutex_init(&victim.xnu_thread.lock, NULL);
	victim.xnu_thread.wait_timer_is_set = TRUE;
	victim.xnu_thread.wait_timer_active = 1;   /* the expiration in flight holds it */
	signal(SIGALRM, on_alarm);
	alarm(5);

	thread_lock(&victim.xnu_thread);   /* dtape_thread_destroy() holds the lock across the section */
	pthread_t timer;
	pthread_create(&timer, NULL, expire, NULL);
	while (!expire_started) {
		usleep(100);
	}
	usleep(10000);   /* the expiration now waits for the lock */
	destroy_section(&victim);
	bool still_held = pthread_mutex_trylock(&victim.xnu_thread.lock) != 0;
	thread_unlock(&victim.xnu_thread);
	pthread_join(timer, NULL);

	if (victim.xnu_thread.wait_timer_active != 0 || victim.xnu_thread.wait_timer_is_set || !still_held) {
		printf("FAIL: after the section: active=%d is_set=%d lock held=%d\n", victim.xnu_thread.wait_timer_active,
			victim.xnu_thread.wait_timer_is_set, still_held);
		return 1;
	}
	puts("PASS: dtape_thread_destroy waits for an in-flight wait-timer expiration without holding the thread lock");
	return 0;
}
C
have_cancel=0
grep -q 'dtape_wait_timer_cancel_locked' "$work/section.inc" && have_cancel=1
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wno-unused-function -DHAVE_CANCEL=$have_cancel -pthread -I "$work" "$work/harness.c" -o "$work/harness"
"$work/harness"
