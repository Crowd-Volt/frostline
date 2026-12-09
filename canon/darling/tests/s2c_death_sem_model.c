// D326: XNU semaphore and task model for run_s2c_death_test.sh. The tree's real dtape_semaphore_* functions
// (duct-tape/src/semaphore.c) are appended to this file and call the semaphore_* functions below, which keep the XNU
// behaviour the S2C teardown depends on (osfmk/kern/sync_sema.c): semaphore_destroy wakes every waiter with
// THREAD_RESTART, so its semaphore_wait returns KERN_TERMINATED; a signal on a destroyed semaphore returns
// KERN_TERMINATED; semaphore_destroy of a semaphore the task no longer owns returns KERN_INVALID_ARGUMENT; and a task's
// last reference runs semaphore_destroy_all. panic() exits 70; a destroy on a destroyed (freed) task exits 71.
#include <errno.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

typedef int kern_return_t;
#define KERN_SUCCESS 0
#define KERN_INVALID_ARGUMENT 4
#define KERN_ABORTED 14
#define KERN_TERMINATED 37

struct task {
	int refs;
	bool destroyed;
	int owned;
};
typedef struct task* task_t;
typedef struct dtape_task {
	struct task xnu_task;
} dtape_task_t;

struct semaphore {
	task_t owner;
	bool active;
	int count;
	int waiters;
	struct semaphore* next;
};
typedef struct semaphore* semaphore_t;

// duct-tape/internal-include/darlingserver/duct-tape/semaphore.h
struct dtape_semaphore {
	dtape_task_t* owning_task;
	semaphore_t xnu_semaphore;
};
typedef struct dtape_semaphore dtape_semaphore_t;

typedef enum {
	dtape_semaphore_wait_result_ok,
	dtape_semaphore_wait_result_interrupted,
	dtape_semaphore_wait_result_error,
} dtape_semaphore_wait_result_t;

static pthread_mutex_t model_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t model_changed = PTHREAD_COND_INITIALIZER;
static struct semaphore* model_all = NULL;
static __thread bool model_hold_next_wake = false;
static __thread bool model_hold_next_waking_signal = false;
static bool model_gate_open = false;
static int model_gate_held = 0;

__attribute__((noreturn)) void model_panic(const char* format, ...);
void model_panic(const char* format, ...) {
	va_list args;
	va_start(args, format);
	fputs("PANIC (darlingserver aborts): ", stderr);
	vfprintf(stderr, format, args);
	fputc('\n', stderr);
	va_end(args);
	fflush(stderr);
	_exit(70);
}
#define panic(...) model_panic(__VA_ARGS__)

static void model_destroy_internal(semaphore_t semaphore) {
	semaphore->owner->owned--;
	semaphore->owner = NULL;
	semaphore->active = false;
	semaphore->count = 0;
	// THREAD_RESTART for every waiter
	pthread_cond_broadcast(&model_changed);
}

kern_return_t semaphore_create(task_t task, semaphore_t* out, int policy, int value) {
	(void)policy;
	pthread_mutex_lock(&model_lock);
	if (task->destroyed) {
		model_panic("semaphore_create on a destroyed task");
	}
	semaphore_t semaphore = calloc(1, sizeof(*semaphore));
	semaphore->owner = task;
	semaphore->active = true;
	semaphore->count = value;
	semaphore->next = model_all;
	model_all = semaphore;
	task->owned++;
	*out = semaphore;
	pthread_mutex_unlock(&model_lock);
	return KERN_SUCCESS;
}

kern_return_t semaphore_destroy(task_t task, semaphore_t semaphore) {
	if (!semaphore) {
		return KERN_INVALID_ARGUMENT;
	}
	pthread_mutex_lock(&model_lock);
	if (task->destroyed) {
		fputs("USE AFTER FREE: semaphore_destroy on a destroyed task\n", stderr);
		fflush(stderr);
		_exit(71);
	}
	if (semaphore->owner != task) {
		pthread_mutex_unlock(&model_lock);
		return KERN_INVALID_ARGUMENT;
	}
	model_destroy_internal(semaphore);
	pthread_mutex_unlock(&model_lock);
	return KERN_SUCCESS;
}

kern_return_t semaphore_signal(semaphore_t semaphore) {
	pthread_mutex_lock(&model_lock);
	if (!semaphore->active) {
		pthread_mutex_unlock(&model_lock);
		return KERN_TERMINATED;
	}
	semaphore->count++;
	pthread_cond_broadcast(&model_changed);
	if (model_hold_next_waking_signal && semaphore->waiters > 0) {
		// the scenario holds this thread right after it woke a waiter, before it goes on
		model_hold_next_waking_signal = false;
		model_gate_held++;
		while (!model_gate_open) {
			pthread_cond_wait(&model_changed, &model_lock);
		}
	}
	pthread_mutex_unlock(&model_lock);
	return KERN_SUCCESS;
}

kern_return_t semaphore_wait(semaphore_t semaphore) {
	pthread_mutex_lock(&model_lock);
	bool blocked = false;
	semaphore->waiters++;
	pthread_cond_broadcast(&model_changed);
	while (semaphore->active && semaphore->count <= 0) {
		blocked = true;
		pthread_cond_wait(&model_changed, &model_lock);
	}
	semaphore->waiters--;
	if (!semaphore->active) {
		pthread_mutex_unlock(&model_lock);
		return KERN_TERMINATED;
	}
	semaphore->count--;
	if (blocked && model_hold_next_wake) {
		// the scenario holds this thread right after its wake-up, before it acts on it
		model_hold_next_wake = false;
		model_gate_held++;
		pthread_cond_broadcast(&model_changed);
		while (!model_gate_open) {
			pthread_cond_wait(&model_changed, &model_lock);
		}
	}
	pthread_mutex_unlock(&model_lock);
	return KERN_SUCCESS;
}

static bool model_wait_until(bool (*done)(void*), void* arg, int timeout_ms) {
	struct timespec deadline;
	clock_gettime(CLOCK_REALTIME, &deadline);
	deadline.tv_sec += timeout_ms / 1000;
	deadline.tv_nsec += (long)(timeout_ms % 1000) * 1000000L;
	if (deadline.tv_nsec >= 1000000000L) {
		deadline.tv_sec++;
		deadline.tv_nsec -= 1000000000L;
	}
	pthread_mutex_lock(&model_lock);
	bool ok = done(arg);
	while (!ok) {
		if (pthread_cond_timedwait(&model_changed, &model_lock, &deadline) == ETIMEDOUT) {
			ok = done(arg);
			break;
		}
		ok = done(arg);
	}
	pthread_mutex_unlock(&model_lock);
	return ok;
}

struct model_waiters_arg {
	semaphore_t semaphore;
	int n;
};
static bool model_has_waiters(void* p) {
	struct model_waiters_arg* arg = p;
	return arg->semaphore->waiters >= arg->n;
}
bool model_wait_for_waiters(dtape_semaphore_t* semaphore, int n, int timeout_ms) {
	struct model_waiters_arg arg = { semaphore->xnu_semaphore, n };
	return model_wait_until(model_has_waiters, &arg, timeout_ms);
}

static bool model_is_held(void* p) {
	return model_gate_held >= *(int*)p;
}
bool model_wait_for_held(int n, int timeout_ms) {
	return model_wait_until(model_is_held, &n, timeout_ms);
}

void model_hold_next_wake_of_this_thread(void) {
	model_hold_next_wake = true;
}

void model_hold_after_next_waking_signal_of_this_thread(void) {
	model_hold_next_waking_signal = true;
}

void model_open_gate(void) {
	pthread_mutex_lock(&model_lock);
	model_gate_open = true;
	pthread_cond_broadcast(&model_changed);
	pthread_mutex_unlock(&model_lock);
}

int model_count(dtape_semaphore_t* semaphore) {
	pthread_mutex_lock(&model_lock);
	int count = semaphore->xnu_semaphore->count;
	pthread_mutex_unlock(&model_lock);
	return count;
}

void model_task_init(dtape_task_t* task) {
	task->xnu_task.refs = 1;
	task->xnu_task.destroyed = false;
	task->xnu_task.owned = 0;
}

void model_task_retain(dtape_task_t* task) {
	pthread_mutex_lock(&model_lock);
	task->xnu_task.refs++;
	pthread_mutex_unlock(&model_lock);
}

// task_deallocate: the last reference destroys the task, and dtape_task_destroy runs semaphore_destroy_all
void model_task_release(dtape_task_t* task) {
	pthread_mutex_lock(&model_lock);
	if (--task->xnu_task.refs == 0) {
		for (semaphore_t semaphore = model_all; semaphore; semaphore = semaphore->next) {
			if (semaphore->active && semaphore->owner == &task->xnu_task) {
				model_destroy_internal(semaphore);
			}
		}
		task->xnu_task.destroyed = true;
	}
	pthread_mutex_unlock(&model_lock);
}

bool model_task_destroyed(dtape_task_t* task) {
	pthread_mutex_lock(&model_lock);
	bool destroyed = task->xnu_task.destroyed;
	pthread_mutex_unlock(&model_lock);
	return destroyed;
}

int model_task_owned(dtape_task_t* task) {
	pthread_mutex_lock(&model_lock);
	int owned = task->xnu_task.owned;
	pthread_mutex_unlock(&model_lock);
	return owned;
}

// the tree's dtape_semaphore_* functions follow (appended by run_s2c_death_test.sh)
