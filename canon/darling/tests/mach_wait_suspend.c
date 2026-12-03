// Run in a Darling guest against the candidate native core (D297).
//
// On XNU a thread_suspend leaves a thread in its Mach wait: it runs no user code until it is resumed and its wait ends
// as it would have (signalled, or timed out on its own deadline). Darling delivers a suspend as a signal, and the
// server used to end the wait THREAD_INTERRUPTED: semaphore_timedwait returned KERN_ABORTED at the first suspend.
// JavaScriptCore suspends threads for every GC stack scan, so WebKit's 15 s sync waits came back early (the WebGL
// context was lost on a cold shader compile).
//
// Waits suspended and resumed several times must end as on XNU; a guest signal handler must still abort the wait, with or
// without SA_RESTART (bsd/kern/kern_sig.c psignal_internal: thread_abort_safely), and a signal that runs no handler (ignored,
// default-ignored, SIGCONT) must not.
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int failures;
static semaphore_t sem_a, sem_b;
static volatile sig_atomic_t handled;

static uint64_t now_ms(void)
{
    static mach_timebase_info_data_t tb;
    if (!tb.denom)
        mach_timebase_info(&tb);
    return mach_absolute_time() * tb.numer / tb.denom / 1000000;
}

enum kind { TIMEDWAIT, WAIT, TIMEDWAIT_SIGNAL, SLEEP };

struct waiter {
    enum kind kind;
    unsigned int timeout_ms;
    pthread_t thread;
    volatile int ready;
    volatile int done;
    kern_return_t kr;
    uint64_t elapsed_ms;
};

static void* wait_body(void* arg)
{
    struct waiter* w = arg;
    mach_timespec_t t = { w->timeout_ms / 1000, (w->timeout_ms % 1000) * 1000000 };
    w->ready = 1;
    uint64_t start = now_ms();
    switch (w->kind) {
    case TIMEDWAIT: w->kr = semaphore_timedwait(sem_a, t); break;
    case WAIT: w->kr = semaphore_wait(sem_a); break;
    case TIMEDWAIT_SIGNAL: w->kr = semaphore_timedwait_signal(sem_a, sem_b, t); break;
    case SLEEP: w->kr = usleep(w->timeout_ms * 1000) ? KERN_ABORTED : KERN_SUCCESS; break;
    }
    w->elapsed_ms = now_ms() - start;
    w->done = 1;
    return NULL;
}

// a case that failed early leaves a count behind; take every one so the next case starts from zero
static void drain(void)
{
    mach_timespec_t none = { 0, 0 };
    while (semaphore_timedwait(sem_a, none) == KERN_SUCCESS || semaphore_timedwait(sem_b, none) == KERN_SUCCESS)
        ;
}

static void start(struct waiter* w)
{
    drain();
    if (pthread_create(&w->thread, NULL, wait_body, w)) {
        printf("FAIL pthread_create\n");
        exit(1);
    }
    while (!w->ready)
        usleep(1000);
    usleep(50 * 1000);   // in its wait
}

// suspend and resume the waiter COUNT times: held 20 ms, then 30 ms running
static void suspend_cycles(struct waiter* w, int count)
{
    thread_act_t act = pthread_mach_thread_np(w->thread);
    for (int i = 0; i < count; i++) {
        kern_return_t kr = thread_suspend(act);
        if (kr != KERN_SUCCESS) {
            printf("FAIL thread_suspend -> %d\n", kr);
            failures++;
            return;
        }
        usleep(20 * 1000);
        thread_resume(act);
        usleep(30 * 1000);
    }
}

static void expect(const char* name, struct waiter* w, kern_return_t kr, uint64_t min_ms, uint64_t max_ms)
{
    // a wait that should have ended and did not: count it, then end it, so one failure does not hang the probe
    uint64_t give_up = now_ms() + max_ms + 2000;
    while (!w->done && now_ms() < give_up)
        usleep(5000);
    if (!w->done) {
        printf("FAIL %s: still waiting %llu ms after it should have ended\n", name, (unsigned long long) max_ms + 2000);
        failures++;
        semaphore_signal(sem_a);
        pthread_join(w->thread, NULL);
        return;
    }
    pthread_join(w->thread, NULL);
    int ok = w->kr == kr && w->elapsed_ms >= min_ms && w->elapsed_ms < max_ms;
    printf("%s %s: kr=%d (want %d) after %llu ms (want %llu..%llu)\n", ok ? "ok" : "FAIL", name, w->kr, kr,
        (unsigned long long) w->elapsed_ms, (unsigned long long) min_ms, (unsigned long long) max_ms);
    failures += !ok;
}

static void on_usr1(int sig)
{
    (void) sig;
    handled = 1;
}

// a signal that runs no handler leaves a timed wait waiting: it ends when the semaphore is signalled
static void ignored_signal_keeps_waiting(const char* name, int sig)
{
    struct waiter w = { TIMEDWAIT, 5000 };
    start(&w);
    pthread_kill(w.thread, sig);
    usleep(100 * 1000);
    semaphore_signal(sem_a);
    expect(name, &w, KERN_SUCCESS, 90, 2000);
}

// two suspends, then a guest signal whose handler runs: the wait ends KERN_ABORTED (XNU, with or without SA_RESTART)
static void handled_signal_after_suspends(const char* name, enum kind kind, int sig)
{
    handled = 0;
    struct waiter w = { kind, 5000 };
    start(&w);
    suspend_cycles(&w, 2);
    pthread_kill(w.thread, sig);
    expect(name, &w, KERN_ABORTED, 90, 2000);
    printf("%s %s-handled: %d\n", handled ? "ok" : "FAIL", name, (int) handled);
    failures += !handled;
}

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (semaphore_create(mach_task_self(), &sem_a, SYNC_POLICY_FIFO, 0)
        || semaphore_create(mach_task_self(), &sem_b, SYNC_POLICY_FIFO, 0)) {
        printf("FAIL semaphore_create\n");
        return 1;
    }

    // a signalled timed wait: suspends do not end it, the signal does (XNU: KERN_SUCCESS)
    struct waiter w1 = { TIMEDWAIT, 5000 };
    start(&w1);
    suspend_cycles(&w1, 6);
    semaphore_signal(sem_a);
    expect("timedwait-suspended-then-signalled", &w1, KERN_SUCCESS, 280, 4000);

    // a timed wait nobody signals: it times out on its own deadline, not at a suspend and not later for one (a restart
    // with the whole timeout again would end at ~820 ms: the last resume is at ~220 ms)
    struct waiter w2 = { TIMEDWAIT, 600 };
    start(&w2);
    suspend_cycles(&w2, 4);
    expect("timedwait-suspended-times-out", &w2, KERN_OPERATION_TIMED_OUT, 560, 760);

    // a timed wait held suspended past its deadline times out when it is resumed (XNU: the timer fires while it is held)
    struct waiter w2b = { TIMEDWAIT, 200 };
    start(&w2b);
    thread_act_t act2b = pthread_mach_thread_np(w2b.thread);
    thread_suspend(act2b);
    usleep(300 * 1000);
    thread_resume(act2b);
    expect("timedwait-suspended-past-deadline", &w2b, KERN_OPERATION_TIMED_OUT, 330, 600);

    // an untimed wait
    struct waiter w3 = { WAIT, 0 };
    start(&w3);
    suspend_cycles(&w3, 6);
    semaphore_signal(sem_a);
    expect("wait-suspended-then-signalled", &w3, KERN_SUCCESS, 280, 4000);

    // wait-and-signal: the signal half runs exactly once however often the wait half is suspended
    struct waiter w4 = { TIMEDWAIT_SIGNAL, 5000 };
    start(&w4);
    suspend_cycles(&w4, 6);
    mach_timespec_t none = { 0, 0 };
    kern_return_t got_b = semaphore_timedwait(sem_b, none);
    semaphore_signal(sem_a);
    expect("timedwait-signal-suspended-then-signalled", &w4, KERN_SUCCESS, 280, 4000);
    kern_return_t again_b = semaphore_timedwait(sem_b, none);
    int once = got_b == KERN_SUCCESS && again_b == KERN_OPERATION_TIMED_OUT;
    printf("%s timedwait-signal-signals-once: first=%d again=%d\n", once ? "ok" : "FAIL", got_b, again_b);
    failures += !once;

    // a guest signal still ends the wait (XNU: KERN_ABORTED; libdispatch retries it)
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_usr1;
    sigaction(SIGUSR1, &sa, NULL);
    struct waiter w5 = { TIMEDWAIT, 5000 };
    start(&w5);
    pthread_kill(w5.thread, SIGUSR1);
    expect("timedwait-guest-signal-aborts", &w5, KERN_ABORTED, 0, 2000);
    printf("%s timedwait-guest-signal-handled: %d\n", handled ? "ok" : "FAIL", (int) handled);
    failures += !handled;

    // the same after suspends, without and with SA_RESTART (XNU aborts the wait for a handler either way)
    handled_signal_after_suspends("timedwait-suspended-then-guest-signal", TIMEDWAIT, SIGUSR1);
    handled_signal_after_suspends("wait-suspended-then-guest-signal", WAIT, SIGUSR1);
    sa.sa_flags = SA_RESTART;
    sigaction(SIGUSR2, &sa, NULL);
    handled_signal_after_suspends("timedwait-suspended-then-sa-restart-signal", TIMEDWAIT, SIGUSR2);

    // no handler runs, so no abort (psignal_internal: no thread_abort_safely): SIG_IGN, default-ignored, SIGCONT
    sa.sa_handler = SIG_IGN;
    sa.sa_flags = 0;
    sigaction(SIGUSR2, &sa, NULL);
    ignored_signal_keeps_waiting("timedwait-ignored-signal-keeps-waiting", SIGUSR2);
    ignored_signal_keeps_waiting("timedwait-default-ignored-signal-keeps-waiting", SIGWINCH);
    ignored_signal_keeps_waiting("timedwait-sigcont-keeps-waiting", SIGCONT);

    // thread_abort: XNU ends the wait KERN_ABORTED. Darling does not implement it (a stub that fails); then the wait
    // must still end on its own deadline, not hang and not end early.
    struct waiter w6 = { TIMEDWAIT, 800 };
    start(&w6);
    kern_return_t abort_kr = thread_abort(pthread_mach_thread_np(w6.thread));
    printf("info thread_abort -> %d\n", abort_kr);
    if (abort_kr == KERN_SUCCESS)
        expect("timedwait-thread-abort-aborts", &w6, KERN_ABORTED, 0, 700);
    else
        expect("timedwait-thread-abort-unsupported-times-out", &w6, KERN_OPERATION_TIMED_OUT, 760, 3000);

    // usleep through __semwait_signal: reported, not gated (the libc in the runtime decides its own retry)
    struct waiter w7 = { SLEEP, 600 };
    start(&w7);
    suspend_cycles(&w7, 4);
    pthread_join(w7.thread, NULL);
    printf("info usleep-600ms-suspended: rc=%d after %llu ms\n", w7.kr, (unsigned long long) w7.elapsed_ms);

    printf("mach_wait_suspend: %d failure(s)\n", failures);
    return failures != 0;
}
