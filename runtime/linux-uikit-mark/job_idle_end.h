// launchd's idle exit for Apple's own services. On iOS a service that an app asked something is not there for the rest of the day: libxpc
// counts what it still has to do (a request that waits for its answer, an os_transaction the service holds), tells the kernel when that
// count leaves 0 and when it is 0 again, and a service whose launch list has EnableTransactions or EnablePressuredExit may be ended at any
// moment while it is 0. launchd keeps its names, and the next message starts it again. Here nobody ended one: each stayed for as long as the
// phone ran, 14 to 95 MB apiece (MEASURED iOS 26.5).
//
// Included by uikit_mark.c: its dylib is already in every job DisplayHost starts. This part does something only in a job that gets
// FROSTLINE_JOB_IDLE_END=<seconds> (launcher.c daemon_spawn; run.py takes the jobs from their own launch lists):
// - transactions are turned on, as launchd turns them on for such a job (xpc_transactions_enable);
// - what libxpc tells the kernel (proc_set_dirty, which Darling's does not keep) is heard here instead: the pointer in libxpc's own table, on
//   iOS 27 the one entry of the table all libraries share (shared_slots.h; nobody but libxpc calls it);
// - a service that has had nothing to do for that long writes its preferences and calls xpc_transaction_try_exit_clean, which ends the
//   program when the count is still 0, under libxpc's own lock, and does nothing otherwise.
// One thread, asleep while there is something to do; it wakes at most once in that time. A runtime whose libxpc lacks one of these keeps its
// services as before and says so once.
#include <errno.h>
#include <mach-o/getsect.h>
#include <mach-o/loader.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include "../linux-ui-observer/shared_slots.h"
#include "idle_clock.h"

static struct {
    pthread_mutex_t lock;
    pthread_cond_t clean;
    struct idle_clock clock;
    int waits;                       // the thread waits for the service to have nothing to do
    void (*try_exit)(void);          // xpc_transaction_try_exit_clean
    const void *set_dirty;           // the runtime's proc_set_dirty
    unsigned rebound;
} fl_idle = {.lock = PTHREAD_MUTEX_INITIALIZER, .clean = PTHREAD_COND_INITIALIZER};

static unsigned long long fl_idle_now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (unsigned long long)t.tv_sec * 1000 + (unsigned long long)t.tv_nsec / 1000000;
}

// In place of proc_set_dirty(pid, dirty), called by libxpc with its own lock held: nothing here calls libxpc.
static int fl_idle_set_dirty(pid_t pid, bool dirty) {
    (void)pid;
    pthread_mutex_lock(&fl_idle.lock);
    idle_clock_set(&fl_idle.clock, dirty, fl_idle_now());
    if (!dirty && fl_idle.waits) pthread_cond_signal(&fl_idle.clean);
    pthread_mutex_unlock(&fl_idle.lock);
    return 0;
}

static void *fl_idle_main(void *unused) {
    (void)unused;
    pthread_mutex_lock(&fl_idle.lock);
    for (;;) {
        long long left = idle_clock_left(&fl_idle.clock, fl_idle_now());
        if (left < 0) {
            fl_idle.waits = 1;
            pthread_cond_wait(&fl_idle.clean, &fl_idle.lock);
            fl_idle.waits = 0;
        } else if (left > 0) {
            struct timespec t = {left / 1000, left % 1000 * 1000000};
            pthread_mutex_unlock(&fl_idle.lock);
            nanosleep(&t, NULL);
            pthread_mutex_lock(&fl_idle.lock);
        } else {
            int secs = (int)(fl_idle.clock.idle_ms / 1000);
            pthread_mutex_unlock(&fl_idle.lock);
            // Preferences live in the program itself here (launcher.c: __CFPREFERENCES_AVOID_DAEMON), so what iOS leaves with cfprefsd is
            // written first, by CoreFoundation's own step for a program that ends.
            void (*write_preferences)(void) = (void (*)(void))dlsym(RTLD_DEFAULT, "_CFPrefsSynchronizeForProcessTermination");
            if (write_preferences) write_preferences();
            fprintf(stderr, "frostline-job-idle-end pid=%d idle_s=%d preferences=%d\n", (int)getpid(), secs, write_preferences != NULL);
            fl_idle.try_exit();
            pthread_mutex_lock(&fl_idle.lock);
            if (!fl_idle.clock.busy) idle_clock_set(&fl_idle.clock, 0, fl_idle_now());   // it was asked something just now: from the start
        }
    }
    return NULL;
}

static void fl_idle_image(const struct mach_header *mh, intptr_t slide) {
    const char *name = fl_idle.rebound ? NULL : fl_image_install_name(mh);
    if (!name || strcmp(name, "/usr/lib/system/libxpc.dylib")) return;
    static const char *const segments[] = {"__DATA_CONST", "__DATA", "__AUTH_CONST"}, *const sections[] = {"__got", "__auth_got", "__la_symbol_ptr"};
    uintptr_t page = (uintptr_t)sysconf(_SC_PAGESIZE);
    for (unsigned s = 0; s < 3; s++)
        for (unsigned t = 0; t < 3; t++) {
            unsigned long size = 0;
            const void **slot = (const void **)(void *)getsectiondata((const struct mach_header_64 *)(const void *)mh, segments[s], sections[t], &size);
            for (unsigned long i = 0; slot && i < size / sizeof(*slot); i++) {
                if (slot[i] != fl_idle.set_dirty) continue;
                if (mprotect((void *)((uintptr_t)&slot[i] & ~(page - 1)), page, PROT_READ | PROT_WRITE)) continue;
                slot[i] = (const void *)(uintptr_t)fl_idle_set_dirty;
                fl_idle.rebound++;
            }
        }
    void *const from[] = {(void *)(uintptr_t)fl_idle.set_dirty}, *const to[] = {(void *)(uintptr_t)fl_idle_set_dirty};
    if (!fl_idle.rebound) fl_idle.rebound += (unsigned)fl_shared_rebind(mh, slide, from, to, 1);
}

static void frostline_job_idle_end_init(void) {
    const char *said = getenv("FROSTLINE_JOB_IDLE_END");
    int secs = said ? atoi(said) : 0;
    if (secs <= 0) return;
    unsetenv("FROSTLINE_JOB_IDLE_END");   // this job's alone, not a program's that it starts
    void (*enable)(void) = (void (*)(void))dlsym(RTLD_DEFAULT, "xpc_transactions_enable");
    fl_idle.try_exit = (void (*)(void))dlsym(RTLD_DEFAULT, "xpc_transaction_try_exit_clean");
    fl_idle.set_dirty = dlsym(RTLD_DEFAULT, "proc_set_dirty");
    if (enable && fl_idle.try_exit && fl_idle.set_dirty) _dyld_register_func_for_add_image(fl_idle_image);
    if (!fl_idle.rebound) {
        fprintf(stderr, "frostline-job-idle-end: this runtime's libxpc is not the one it knows (%d %d %d); the service stays\n", enable != NULL,
                fl_idle.try_exit != NULL, fl_idle.set_dirty != NULL);
        return;
    }
    idle_clock_start(&fl_idle.clock, secs, fl_idle_now());
    enable();   // from here on: a service that has something to do already says so at once
    pthread_t thread;
    if (!pthread_create(&thread, NULL, fl_idle_main, NULL)) pthread_detach(thread);
}
