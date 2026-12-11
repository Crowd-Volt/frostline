#!/usr/bin/env bash
# D336: a Mach port set's kqchan teardown no longer strands, panics or frees under its waiter thread, and
# ipc_mqueue_set_peek() unlocks the mqueue before its invalid-queue return. The real kqchan_waitq_waiter_entry(),
# knote_unlink_waitq() (and D336's kqchan_waiter_assert_wait()) are cut from the tree's duct-tape/src/kqchan.c, and the real
# ipc_mqueue_set_peek() from duct-tape/xnu/osfmk/ipc/ipc_mqueue.c, and run on the host over a model of XNU waits, wait
# queues and duct-tape semaphores, with real threads:
#   S1 the waiter, woken by a message just before the unlink, waits on its read semaphore after the unlink's clear_wait():
#      the unlink then waited for ever for it to die;
#   S2 the port set was destroyed (its waitq invalidated) while the waiter was about to wait: waitq_assert_wait64() panicked;
#   S3 the unlinking thread's wait for the waiter's death is interrupted: the semaphores were destroyed under the waiter;
#   S4 ipc_mqueue_set_peek() of an invalid mqueue returned with the mqueue locked;
#   S5 a message woke the waiter just as filt_machportdetach() cleared the knote's kn_mqueue, before it unlinked the waitq:
#      the waiter peeked the NULL mqueue.
# Adapted from darlinghq/darlingserver affe81f (#174) and 1b3901a (#176) (GPL-3.0). S5 is Frostline's.
set -euo pipefail
darling=$(realpath "${1:?usage: run_kqchan_teardown_test.sh DARLING_TREE [S1|S2|S3|S4|S5]}")
only=${2:-}
case $only in ''|S1|S2|S3|S4|S5) ;; *) echo "usage: run_kqchan_teardown_test.sh DARLING_TREE [S1|S2|S3|S4|S5]"; exit 2 ;; esac
dt=$darling/src/external/darlingserver/duct-tape

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

awk '
    /^static wait_result_t kqchan_waiter_assert_wait\(/ || /^static void kqchan_waitq_waiter_entry\(/ || /^int knote_unlink_waitq\(/ { grab = 1 }
    grab { print }
    grab && /^};?$/ { grab = 0; print "" }
' "$dt/src/kqchan.c" >"$work/kqchan.inc"
for fn in 'kqchan_waitq_waiter_entry(' 'knote_unlink_waitq('; do
    grep -qF "$fn" "$work/kqchan.inc" || { echo "FAIL: $fn not found in $dt/src/kqchan.c"; exit 2; }
done
awk '
    /^ipc_mqueue_set_peek\(ipc_mqueue_t mq\)/ { grab = 1; print "unsigned" }
    grab { print }
    grab && /^}/ { exit }
' "$dt/xnu/osfmk/ipc/ipc_mqueue.c" >"$work/peek.inc"
[[ -s $work/peek.inc ]] || { echo "FAIL: ipc_mqueue_set_peek not found"; exit 2; }
sed -n '/^#define imq_from_waitq(waitq)/,/imq_wait_queue))$/p' "$dt/xnu/osfmk/ipc/ipc_mqueue.h" >"$work/imq_from_waitq.inc"
grep -q 'imq_wait_queue))$' "$work/imq_from_waitq.inc" || { echo "FAIL: imq_from_waitq not found"; exit 2; }

cat >"$work/harness.c" <<'C'
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef int wait_result_t;
typedef int kern_return_t;
typedef uint64_t event64_t;
typedef int wait_interrupt_t, wait_timeout_urgency_t;
#define THREAD_WAITING -1
#define THREAD_AWAKENED 0
#define THREAD_INTERRUPTED 2
#define THREAD_INTERRUPTIBLE 1
#define IPC_MQUEUE_RECEIVE 1
#define TIMEOUT_URGENCY_SYS_NORMAL 0
#define TIMEOUT_NO_LEEWAY 0
#define FILTER_ACTIVE 1
#define __container_of(ptr, type, member) ((type*)((char*)(ptr) - offsetof(type, member)))

static void fail(const char* why) {
	printf("FAIL: %s\n", why);
	fflush(stdout);
	_exit(1);
}
#define panic(...) fail("panic: " #__VA_ARGS__)
#define dtape_log_debug(...) ((void)0)
#define dtape_log_warning(...) ((void)0)

/* threads: a wait is a flag and a condvar per thread */
struct thread {
	pthread_mutex_t m;
	pthread_cond_t c;
	bool waiting;
	wait_result_t result;
	bool slow_exit;   /* S3: the waiter takes a while to reach its exit after it is interrupted */
};
typedef struct thread* thread_t;
static __thread thread_t self;
static thread_t current_thread(void) { return self; }
static void thread_init(thread_t t) {
	memset(t, 0, sizeof(*t));
	pthread_mutex_init(&t->m, NULL);
	pthread_cond_init(&t->c, NULL);
}
static volatile int unlink_cleared;
static kern_return_t clear_wait(thread_t t, wait_result_t r) {
	pthread_mutex_lock(&t->m);
	if (t->waiting) {
		t->waiting = false;
		t->result = r;
		pthread_cond_broadcast(&t->c);
	}
	pthread_mutex_unlock(&t->m);
	if (t != self && r == THREAD_INTERRUPTED) {
		unlink_cleared = 1;
	}
	return 0;
}
static wait_result_t thread_block(void* continuation) {
	(void)continuation;
	pthread_mutex_lock(&self->m);
	while (self->waiting) {
		pthread_cond_wait(&self->c, &self->m);
	}
	wait_result_t r = self->result;
	pthread_mutex_unlock(&self->m);
	if (self->slow_exit && r == THREAD_INTERRUPTED) {
		usleep(100000);
	}
	return r;
}
static void thread_deallocate(thread_t t) { (void)t; }
static void thread_terminate_self(void) { pthread_exit(NULL); }

/* wait queues */
struct waitq { pthread_mutex_t lock; bool waitq_isvalid; thread_t waiter; };
#define waitq_valid(wq) ((wq) != NULL && (wq)->waitq_isvalid)
static thread_t waiter_thread_model;
static volatile int waiter_reached_waitq;   /* S2: the unlink starts only once the waiter has gone for the waitq */
static void waitq_lock(struct waitq* wq) {
	if (self == waiter_thread_model) {
		waiter_reached_waitq = 1;
	}
	pthread_mutex_lock(&wq->lock);
}
static void waitq_unlock(struct waitq* wq) { pthread_mutex_unlock(&wq->lock); }
static wait_result_t waitq_assert_wait64_locked(struct waitq* wq, event64_t e, wait_interrupt_t i, wait_timeout_urgency_t u,
    uint64_t d, uint64_t l, thread_t t) {
	(void)e; (void)i; (void)u; (void)d; (void)l;
	if (!waitq_valid(wq)) {
		fail("a wait was asserted on a destroyed port set's waitq");
	}
	pthread_mutex_lock(&t->m);
	t->waiting = true;
	pthread_mutex_unlock(&t->m);
	wq->waiter = t;
	return THREAD_WAITING;
}
/* XNU's: panics on an invalid waitq */
static wait_result_t waitq_assert_wait64(struct waitq* wq, event64_t e, wait_interrupt_t i, uint64_t d) {
	if (self == waiter_thread_model) {
		waiter_reached_waitq = 1;
	}
	if (!waitq_valid(wq)) {
		fail("waitq_assert_wait64 panicked on a destroyed port set's waitq (\"Invalid waitq\"): the server aborts");
	}
	waitq_lock(wq);
	wait_result_t r = waitq_assert_wait64_locked(wq, e, i, 0, d, 0, self);
	waitq_unlock(wq);
	return r;
}

/* duct-tape semaphores */
typedef struct dtape_semaphore {
	pthread_mutex_t m;
	pthread_cond_t c;
	int count, inside;
	bool destroyed;
	int interrupt_next_down;   /* S3: the next down returns false (interrupted) at once */
} dtape_semaphore_t;
static dtape_semaphore_t* sem_new(void) {
	dtape_semaphore_t* s = calloc(1, sizeof(*s));
	pthread_mutex_init(&s->m, NULL);
	pthread_cond_init(&s->c, NULL);
	return s;
}
static void dtape_semaphore_up(dtape_semaphore_t* s) {
	pthread_mutex_lock(&s->m);
	if (s->destroyed) {
		fail("a semaphore was raised after knote_unlink_waitq destroyed it (use after free in the server)");
	}
	s->count++;
	pthread_cond_broadcast(&s->c);
	pthread_mutex_unlock(&s->m);
}
static bool dtape_semaphore_down_simple(dtape_semaphore_t* s) {
	pthread_mutex_lock(&s->m);
	if (s->destroyed) {
		fail("a semaphore was waited on after it was destroyed");
	}
	if (s->interrupt_next_down) {
		s->interrupt_next_down = 0;
		pthread_mutex_unlock(&s->m);
		return false;
	}
	s->inside++;
	while (s->count == 0) {
		pthread_cond_wait(&s->c, &s->m);
	}
	s->count--;
	s->inside--;
	pthread_mutex_unlock(&s->m);
	return true;
}
static void dtape_semaphore_destroy(dtape_semaphore_t* s) {
	pthread_mutex_lock(&s->m);
	if (s->inside) {
		fail("a semaphore was destroyed while a thread waits on it");
	}
	s->destroyed = true;   /* kept allocated so that a later use is caught */
	pthread_mutex_unlock(&s->m);
}

/* ipc mqueues: the port set's waitq lives in its mqueue */
struct waitq_set { struct waitq wqset_q; };
typedef struct ipc_mqueue {
	union {
		struct waitq imq_wait_queue;
		struct waitq_set imq_set_queue;
	};
	bool valid;
} *ipc_mqueue_t;
#define waitq_is_set(wq) 1
#include "imq_from_waitq.inc"
/* S5: the waiter's worker is preempted after its waitq check and before it reads (or locks) the mqueue */
static volatile int s5, s5_paused, s5_in_peek, s5_nulled;
static void s5_pause(void) {
	if (s5 && self == waiter_thread_model && !s5_paused) {
		s5_paused = 1;
		s5_in_peek = 1;
		while (!s5_nulled) {
			usleep(100);
		}
		usleep(1000);
	}
}
static int imq_locks, peek_active;
#define imq_lock(mq) (s5_pause(), imq_locks++)
#define imq_unlock(mq) (imq_locks--)
#define imq_is_valid(mq) ((mq)->valid)
#define WQ_ITERATE_BREAK 1
static int mqueue_peek_iterator(void* a, struct waitq* b, struct waitq* c) { (void)a; (void)b; (void)c; return 0; }
static int waitq_set_iterate_preposts(struct waitq_set* q, void* ctx, int (*it)(void*, struct waitq*, struct waitq*)) {
	(void)q; (void)ctx; (void)it;
	return peek_active ? WQ_ITERATE_BREAK : 0;
}
#include "peek.inc"

/* the kqchan */
struct knote { struct ipc_mqueue* kn_mqueue; };
typedef struct dtape_kqchan_mach_port {
	struct knote knote;
	struct waitq* waitq;
	thread_t waiter_thread;
	dtape_semaphore_t* waiter_death_semaphore;
	dtape_semaphore_t* waiter_read_semaphore;
} dtape_kqchan_mach_port_t;
/* the real one: `return ipc_mqueue_set_peek(kn->kn_mqueue) ? FILTER_ACTIVE : 0;` */
static int filt_machportpeek(struct knote* kn) {
	s5_pause();
	ipc_mqueue_t mqueue = kn->kn_mqueue;
	if (mqueue == NULL) {
		fail("the waiter peeked the knote's mqueue after filt_machportdetach cleared it (a NULL dereference in the server)");
	}
	return ipc_mqueue_set_peek(mqueue) ? FILTER_ACTIVE : 0;
}
/* S1: the callback for the message is still running when the unlink clears the waitq and calls clear_wait() */
static int callback_waits_for_unlink;
static void kqchan_invoke_callback(dtape_kqchan_mach_port_t* kqchan) {
	(void)kqchan;
	if (callback_waits_for_unlink) {
		while (!unlink_cleared) {
			usleep(1000);
		}
		usleep(20000);
	}
}

#include "kqchan.inc"

static dtape_kqchan_mach_port_t kq;
static struct ipc_mqueue set_mq;
#define set_wq (set_mq.imq_set_queue.wqset_q)
static struct thread waiter;

static void* waiter_main(void* arg) {
	(void)arg;
	self = &waiter;
	kqchan_waitq_waiter_entry(&kq, THREAD_AWAKENED);
	return NULL;
}

static void setup(void) {
	memset(&kq, 0, sizeof(kq));
	memset(&set_mq, 0, sizeof(set_mq));
	pthread_mutex_init(&set_wq.lock, NULL);
	set_wq.waitq_isvalid = true;
	set_mq.valid = true;
	thread_init(&waiter);
	waiter_thread_model = &waiter;
	waiter_reached_waitq = 0;
	s5 = s5_paused = s5_in_peek = s5_nulled = 0;
	kq.knote.kn_mqueue = &set_mq;
	kq.waitq = &set_wq;
	kq.waiter_thread = &waiter;
	kq.waiter_death_semaphore = sem_new();
	kq.waiter_read_semaphore = sem_new();
	unlink_cleared = 0;
	peek_active = 0;
	callback_waits_for_unlink = 0;
}

static void wait_until_waiting(void) {
	for (int i = 0; i < 5000; i++) {
		pthread_mutex_lock(&waiter.m);
		bool w = waiter.waiting;
		pthread_mutex_unlock(&waiter.m);
		if (w) {
			return;
		}
		usleep(1000);
	}
	fail("the waiter never waited");
}

static const char* scenario;
static void on_alarm(int sig) {
	(void)sig;
	printf("FAIL: %s: knote_unlink_waitq still waits for the waiter thread after 5 s\n", scenario);
	fflush(stdout);
	_exit(1);
}

int main(int argc, char** argv) {
	const char* only = argc > 1 ? argv[1] : NULL;
#define RUN(id) (!only || strcmp(only, id) == 0)
	static struct thread unlinker;
	thread_init(&unlinker);
	self = &unlinker;
	signal(SIGALRM, on_alarm);
	pthread_t t;

	if (RUN("S1")) {
		scenario = "S1 woken by a message just before the unlink";
		setup();
		pthread_create(&t, NULL, waiter_main, NULL);
		wait_until_waiting();
		peek_active = 1;
		callback_waits_for_unlink = 1;
		clear_wait(&waiter, THREAD_AWAKENED);   /* a message arrives */
		unlink_cleared = 0;
		usleep(10000);
		alarm(5);
		knote_unlink_waitq(&kq.knote, &set_wq);
		alarm(0);
		pthread_join(t, NULL);
		printf("ok %s\n", scenario);
	}

	if (RUN("S2")) {
		scenario = "S2 the port set destroyed before the waiter waits";
		setup();
		set_wq.waitq_isvalid = false;   /* ipc_pset_destroy invalidated the waitq; the unlink is still to come */
		alarm(5);
		pthread_create(&t, NULL, waiter_main, NULL);
		while (!waiter_reached_waitq) {
			usleep(1000);
		}
		knote_unlink_waitq(&kq.knote, &set_wq);
		alarm(0);
		pthread_join(t, NULL);
		printf("ok %s\n", scenario);
	}

	if (RUN("S3")) {
		scenario = "S3 the unlinking thread's death wait is interrupted";
		setup();
		waiter.slow_exit = true;
		pthread_create(&t, NULL, waiter_main, NULL);
		wait_until_waiting();
		kq.waiter_death_semaphore->interrupt_next_down = 1;
		alarm(5);
		knote_unlink_waitq(&kq.knote, &set_wq);
		alarm(0);
		pthread_join(t, NULL);
		printf("ok %s\n", scenario);
	}

	if (RUN("S4")) {
		struct ipc_mqueue mq;
		memset(&mq, 0, sizeof(mq));
		unsigned r = ipc_mqueue_set_peek(&mq);
		if (imq_locks != 0) {
			printf("FAIL: S4 ipc_mqueue_set_peek of an invalid mqueue returned %u with the mqueue still locked\n", r);
			return 1;
		}
		printf("ok S4 ipc_mqueue_set_peek of an invalid mqueue returns %u unlocked\n", r);
	}

	if (RUN("S5")) {
		scenario = "S5 detach clears kn_mqueue just as a message wakes the waiter";
		setup();
		s5 = 1;
		pthread_create(&t, NULL, waiter_main, NULL);
		wait_until_waiting();
		clear_wait(&waiter, THREAD_AWAKENED);   /* a message arrives on a member port */
		while (!s5_in_peek) {
			usleep(100);
		}
		kq.knote.kn_mqueue = NULL;   /* filt_machportdetach: kn->kn_mqueue = IMQ_NULL; imq_unlock(); ... knote_unlink_waitq() */
		s5_nulled = 1;
		alarm(5);
		knote_unlink_waitq(&kq.knote, &set_wq);
		alarm(0);
		pthread_join(t, NULL);
		printf("ok %s\n", scenario);
	}
	puts("PASS: kqchan teardown and ipc_mqueue_set_peek");
	return 0;
}
C
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wno-unused-function -Wno-unused-variable -pthread -I "$work" "$work/harness.c" -o "$work/harness"
"$work/harness" ${only:+"$only"}
