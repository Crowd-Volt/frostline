/* D386 guest probe: every signal reaches every EVFILT_SIGNAL watch, whichever thread takes it.
 * The emulation has a handler for every signal, so a thread that does not block one takes it, and a watch that looked for signals
 * still pending missed those. Eight idle threads that block nothing stand for an app's. Checked, one signal at a time: two
 * dispatch sources on one ignored signal (a serial and a global queue) each get all of them; a signal with a handler reaches the
 * handler and the watch; one that a thread waits for in sigwait reaches the thread and the watch; pthread_kill reaches the handler
 * and no watch, as on XNU (psignal_internal tells watches only of signals sent to the process); SIGCHLD with its default action;
 * cancelling one of two sources leaves the other; a plain kqueue returns one event with the number of signals since the last one;
 * a fork child's signals are its own, and so is its watch; and a process that watches the signal it dies of still dies of it.
 * It uses only public API, so the same source runs on macOS. Arguments: rounds (200). Exits 0 when every check holds. */
#include <dispatch/dispatch.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/event.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static _Atomic int seen[5], handled, waited, up;
static int failed;

static void on_signal(int signum)
{
    (void)signum;
    handled++;
}

static void *idle(void *arg)
{
    up++;
    for (;;)
        pause();
    return arg;
}

static void *waiter(void *arg)
{
    int got;
    while (sigwait(arg, &got) == 0)
        waited += got == SIGHUP;
    return arg;
}

/* a child that watches these signals and then ends by one; the signal it ended by */
static int ends_by(int signum)
{
    int status = 0;
    pid_t pid = fork();
    if (pid == 0) {
        struct kevent change[4];
        const int signals[4] = { SIGSEGV, SIGABRT, SIGTRAP, SIGTERM };
        for (int i = 0; i < 4; i++)
            EV_SET(&change[i], signals[i], EVFILT_SIGNAL, EV_ADD, 0, 0, NULL);
        kevent(kqueue(), change, 4, NULL, 0, NULL);
        switch (signum) {
        case SIGSEGV: *(volatile int *)8 = 1; break;
        case SIGABRT: abort();
        case SIGTRAP: __builtin_debugtrap(); break;
        case SIGTERM: kill(getpid(), SIGTERM); sleep(5); break;
        }
        _exit(1);
    }
    waitpid(pid, &status, 0);
    return WIFSIGNALED(status) ? WTERMSIG(status) : 0;
}

/* a child of this process, which watches SIGUSR1: 20 signals to itself, then a watch of its own and 20 more; what that one counts */
static int child_counts(void)
{
    int status = 0;
    pid_t pid = fork();
    if (pid == 0) {
        struct kevent change, event;
        struct timespec second = { 1, 0 };
        int counted = 0;
        for (int i = 0; i < 20; i++)
            kill(getpid(), SIGUSR1);
        int kq = kqueue();
        EV_SET(&change, SIGUSR1, EVFILT_SIGNAL, EV_ADD, 0, 0, NULL);
        kevent(kq, &change, 1, NULL, 0, NULL);
        for (int i = 0; i < 20; i++) {
            kill(getpid(), SIGUSR1);
            if (kevent(kq, NULL, 0, &event, 1, &second) == 1)
                counted += (int)event.data;
        }
        _exit(counted);
    }
    waitpid(pid, &status, 0);
    return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

static dispatch_source_t watch(int signum, dispatch_queue_t queue, int slot)
{
    dispatch_source_t source = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, (uintptr_t)signum, 0, queue);
    dispatch_semaphore_t up = dispatch_semaphore_create(0);
    dispatch_source_set_registration_handler(source, ^{ dispatch_semaphore_signal(up); });
    dispatch_source_set_event_handler(source, ^{ seen[slot] += (int)dispatch_source_get_data(source); });
    dispatch_resume(source);
    dispatch_semaphore_wait(up, DISPATCH_TIME_FOREVER);
    return source;
}

/* wait up to a second for a count; a quiet machine needs less than a millisecond */
static void until(_Atomic int *value, int want)
{
    for (int i = 0; i < 10000 && *value < want; i++)
        usleep(100);
}

static void row(const char *what, int want, int got)
{
    printf("ROW %s %s: %d of %d\n", got == want ? "PASS" : "FAIL", what, got, want);
    fflush(stdout);
    failed |= got != want;
}

int main(int argc, char **argv)
{
    int rounds = argc > 1 ? atoi(argv[1]) : 200;
    dispatch_queue_t serial = dispatch_queue_create("signal.watch", DISPATCH_QUEUE_SERIAL);
    dispatch_queue_t global = dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0);
    pthread_t thread;
    sigset_t hup;
    sigemptyset(&hup);
    sigaddset(&hup, SIGHUP);
    pthread_sigmask(SIG_BLOCK, &hup, NULL);     /* here and in the threads made from here on: only sigwait takes it */
    for (int i = 0; i < 8; i++)
        pthread_create(&thread, NULL, idle, NULL);
    until(&up, 8);   /* a thread that is being made blocks every signal */

    signal(SIGUSR1, SIG_IGN);
    dispatch_source_t first = watch(SIGUSR1, serial, 0);
    watch(SIGUSR1, global, 1);
    for (int i = 0; i < rounds; i++) {
        int a = seen[0], b = seen[1];
        kill(getpid(), SIGUSR1);
        until(&seen[0], a + 1);
        until(&seen[1], b + 1);
    }
    row("an ignored signal, first of two sources, serial queue", rounds, seen[0]);
    row("an ignored signal, second of two sources, global queue", rounds, seen[1]);

    signal(SIGUSR2, on_signal);
    watch(SIGUSR2, serial, 2);
    for (int i = 0; i < rounds; i++) {
        int a = seen[2], b = handled;
        kill(getpid(), SIGUSR2);
        until(&seen[2], a + 1);
        until(&handled, b + 1);
    }
    row("a signal with a handler, the source", rounds, seen[2]);
    row("a signal with a handler, the handler", rounds, handled);

    int source = seen[2], handler = handled;
    for (int i = 0; i < 20; i++) {
        int b = handled;
        pthread_kill(pthread_self(), SIGUSR2);
        until(&handled, b + 1);
    }
    usleep(50000);
    row("pthread_kill, the handler", 20, handled - handler);
    row("pthread_kill, the source", 0, seen[2] - source);

    pthread_create(&thread, NULL, waiter, &hup);
    watch(SIGHUP, serial, 4);
    for (int i = 0; i < 50; i++) {
        int a = seen[4], b = waited;
        usleep(20000);   /* the thread waits again. A signal that comes while it does not, and that every thread blocks, goes to the source alone (D386) */
        kill(getpid(), SIGHUP);
        until(&seen[4], a + 1);
        until(&waited, b + 1);
    }
    row("a signal that a thread waits for, the thread", 50, waited);
    row("a signal that a thread waits for, the source", 50, seen[4]);

    watch(SIGCHLD, global, 3);
    for (int i = 0; i < 5; i++) {
        int a = seen[3];
        pid_t pid = fork();
        if (pid == 0)
            _exit(0);
        waitpid(pid, NULL, 0);
        until(&seen[3], a + 1);
    }
    row("SIGCHLD with its default action", 5, seen[3]);

    dispatch_source_cancel(first);
    usleep(200000);
    int a = seen[0], b = seen[1];
    kill(getpid(), SIGUSR1);
    until(&seen[1], b + 1);
    usleep(50000);
    row("one of two sources cancelled, the other", 1, seen[1] - b);
    row("one of two sources cancelled, the cancelled one", 0, seen[0] - a);

    a = seen[1];
    row("a child's own watch of the same signal", 20, child_counts());
    usleep(50000);
    row("a child's signals to itself, the parent's source", 0, seen[1] - a);

    int kq = kqueue();
    struct kevent change, event;
    struct timespec second = { 1, 0 };
    signal(SIGWINCH, SIG_IGN);
    EV_SET(&change, SIGWINCH, EVFILT_SIGNAL, EV_ADD, 0, 0, NULL);
    kevent(kq, &change, 1, NULL, 0, NULL);
    for (int i = 0; i < 3; i++) {
        kill(getpid(), SIGWINCH);
        usleep(20000);
    }
    int n = kevent(kq, NULL, 0, &event, 1, &second);
    row("a kqueue, three signals before the wait, the count", 3, n == 1 ? (int)event.data : -1);

    /* a signal for the waiting thread alone, which blocks it while others take it: no event, and the wait rests */
    sigset_t winch;
    sigemptyset(&winch);
    sigaddset(&winch, SIGWINCH);
    signal(SIGWINCH, on_signal);
    pthread_sigmask(SIG_BLOCK, &winch, NULL);
    EV_SET(&change, SIGWINCH, EVFILT_SIGNAL, EV_ADD, 0, 0, NULL);
    kq = kqueue();
    kevent(kq, &change, 1, NULL, 0, NULL);
    pthread_kill(pthread_self(), SIGWINCH);
    uint64_t used = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID);
    n = kevent(kq, NULL, 0, &event, 1, &second);
    used = (clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) - used) / 1000000;
    row("a signal for the waiting thread alone, the events", 0, n);
    printf("     %llu ms of processor time in a wait of 1 s\n", used);
    row("... and the wait rests (less than 200 ms of processor time)", 1, used < 200);
    int before = handled;
    pthread_sigmask(SIG_UNBLOCK, &winch, NULL);
    row("... and the signal is still the thread's: its handler runs", 1, handled - before);

    row("a process that watches the signal it dies of: SIGSEGV", SIGSEGV, ends_by(SIGSEGV));
    row("a process that watches the signal it dies of: SIGABRT", SIGABRT, ends_by(SIGABRT));
    row("a process that watches the signal it dies of: SIGTRAP", SIGTRAP, ends_by(SIGTRAP));
    row("a process that watches the signal it dies of: SIGTERM", SIGTERM, ends_by(SIGTERM));

    printf("VERDICT %s\n", failed ? "FAIL" : "PASS");
    return failed;
}
