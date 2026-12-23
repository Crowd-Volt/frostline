/* D392 guest probe: a program may set its own limit of open files, and goes on.
 * Apps and their libraries do that ("raise the limit to 2,560"). Here each thread's socket to darlingserver lies just below Linux's
 * soft limit as the process started with it, so a lower limit ended the program at its next new thread. On XNU the limit counts the
 * program's own descriptors and nothing else (bsd/kern/kern_resource.c, dosetrlimit(); kern_descrip.c, fdalloc()).
 * Needs no network. Exits 0 when every check holds. */
#include <dispatch/dispatch.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

static int failed;

static void row(const char *name, bool ok, const char *detail)
{
    printf("ROW %-66s %s %s\n", name, ok ? "ok" : "FAIL", detail);
    fflush(stdout);
    failed += !ok;
}

static int set(rlim_t soft, rlim_t hard)
{
    struct rlimit r = { soft, hard };
    return setrlimit(RLIMIT_NOFILE, &r) ? errno : 0;
}

static struct rlimit get(void)
{
    struct rlimit r = { 0, 0 };
    getrlimit(RLIMIT_NOFILE, &r);
    return r;
}

static void *runs(void *arg)
{
    int kq = kqueue();
    if (kq >= 0)
        close(kq);
    return arg;
}

static int threads(int n)
{
    int ran = 0;
    for (int i = 0; i < n; i++) {
        pthread_t t;
        void *back = NULL;
        ran += pthread_create(&t, NULL, runs, &t) == 0 && pthread_join(t, &back) == 0 && back == &t;
    }
    return ran;
}

/* a timer on a serial queue, which needs descriptors of the emulation's own */
static bool a_queue_works(void)
{
    dispatch_semaphore_t fired = dispatch_semaphore_create(0);
    dispatch_source_t timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_queue_create("limit.serial", DISPATCH_QUEUE_SERIAL));
    dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, 10000000), DISPATCH_TIME_FOREVER, 0);
    dispatch_source_set_event_handler(timer, ^{ dispatch_semaphore_signal(fired); });
    dispatch_resume(timer);
    return dispatch_semaphore_wait(fired, dispatch_time(DISPATCH_TIME_NOW, 5000000000)) == 0;
}

int main(void)
{
    char detail[300];
    struct rlimit first = get(), r;
    int e, n, last, pair[2], errors[8];
    static int files[4200];

    if (first.rlim_cur < 300) /* the numbers below want room to go down */
        set(1024, first.rlim_max);

    /* as an app writes it: the hard limit as "none" */
    e = set(256, RLIM_INFINITY);
    r = get();
    snprintf(detail, sizeof(detail), "error %d, now %llu and %llu", e, r.rlim_cur, r.rlim_max);
    row("256 files, no hard limit: accepted and read back", !e && r.rlim_cur == 256 && r.rlim_max == RLIM_INFINITY, detail);
    snprintf(detail, sizeof(detail), "%d", getdtablesize());
    row("getdtablesize() says 256", getdtablesize() == 256, detail);
    n = threads(20);
    snprintf(detail, sizeof(detail), "%d of 20", n);
    row("new threads run", n == 20, detail);

    /* the folder that a core's build runs its probes in has no /dev of its own, only the machine's */
    const char *null = access("/dev/null", F_OK) ? "/Volumes/SystemRoot/dev/null" : "/dev/null";
    row("there is a null device to open", access(null, R_OK) == 0, null);
    for (n = 0, last = -1; n < 300 && (files[n] = open(null, O_RDONLY)) >= 0; n++)
        last = files[n];
    snprintf(detail, sizeof(detail), "%d opened, the last is number %d, then error %d", n, last, errno);
    row("files open up to number 255, then EMFILE", errno == EMFILE && last == 255, detail);
    errors[0] = socket(AF_INET, SOCK_STREAM, 0) < 0 ? errno : 0;
    errors[1] = dup(0) < 0 ? errno : 0;
    errors[2] = pipe(pair) < 0 ? errno : 0;
    errors[3] = socketpair(AF_UNIX, SOCK_STREAM, 0, pair) < 0 ? errno : 0;
    errors[4] = kqueue() < 0 ? errno : 0;
    errors[5] = fcntl(0, F_DUPFD, 3) < 0 ? errno : 0;
    errors[6] = fcntl(0, F_DUPFD, 256) < 0 ? errno : 0;
    errors[7] = dup2(0, 256) < 0 ? errno : 0;
    snprintf(detail, sizeof(detail), "socket %d, dup %d, pipe %d, socketpair %d, kqueue %d, F_DUPFD %d; from 256 on %d; dup2 to 256 %d", errors[0], errors[1],
        errors[2], errors[3], errors[4], errors[5], errors[6], errors[7]);
    row("every other way to a new descriptor says so too", errors[0] == EMFILE && errors[1] == EMFILE && errors[2] == EMFILE && errors[3] == EMFILE &&
        errors[4] == EMFILE && errors[5] == EMFILE && errors[6] == EINVAL && errors[7] == EBADF, detail);
    n = threads(20);
    bool queue = a_queue_works();
    snprintf(detail, sizeof(detail), "%d of 20 threads, the queue %s", n, queue ? "works" : "is silent");
    row("with every number in use, threads and a new queue still work", n == 20 && queue, detail);
    for (int i = 0; i < 256; i++)
        if (files[i] > 2)
            close(files[i]);

    pid_t child = fork();
    if (child == 0) {
        r = get();
        alarm(10);
        _exit(r.rlim_cur != 256 ? 1 : threads(5) != 5 ? 2 : dup2(0, 256) >= 0 ? 3 : 0);
    }
    int status = -1;
    waitpid(child, &status, 0);
    snprintf(detail, sizeof(detail), "status 0x%x", status);
    row("a fork child has the limit, and its threads run", status == 0, detail);

    rlim_t more = 3000;
    e = set(more, RLIM_INFINITY);
    for (n = 0; n < 2500 && (files[n] = open(null, O_RDONLY)) >= 0; n++)
        ;
    int why = errno, ran = threads(20);
    snprintf(detail, sizeof(detail), "error %d, %d files open%s, then %d of 20 threads", e, n, n < 2500 ? strerror(why) : "", ran);
    row("raised to 3,000: 2,500 files open at once", !e && n == 2500 && ran == 20, detail);
    while (n > 0)
        close(files[--n]);

    e = set(RLIM_INFINITY, RLIM_INFINITY);
    n = getdtablesize();
    snprintf(detail, sizeof(detail), "error %d, getdtablesize() %d", e, n);
    row("no limit at all: accepted, and there is still a last number", !e && n > 0 && n < 10000000, detail);
    e = set(1000, 500);
    snprintf(detail, sizeof(detail), "error %d", e);
    row("a soft limit above the hard one: EINVAL", e == EINVAL, detail);
    if (geteuid() != 0) {
        e = set(1000, 2000);
        int up = set(1000, 2001), soft = set(1500, 2000);
        r = get();
        snprintf(detail, sizeof(detail), "lower it: %d, raise it: %d, the soft one below it: %d, now %llu and %llu", e, up, soft, r.rlim_cur, r.rlim_max);
        row("the hard limit goes down, and not up again: EPERM", !e && up == EPERM && !soft && r.rlim_cur == 1500 && r.rlim_max == 2000, detail);
    }
    printf("%s open_files_limit: %d failed\n", failed ? "FAIL" : "PASS", failed);
    return failed ? 1 : 0;
}
