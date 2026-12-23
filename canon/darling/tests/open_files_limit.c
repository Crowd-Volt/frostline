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
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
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

/* a file of ours with 21 bytes in it */
static const char kept[] = "what the person wrote";
static long size_of(const char *path)
{
    struct stat s;
    return stat(path, &s) ? -1 : (long)s.st_size;
}
static bool fill(const char *path)
{
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    bool ok = fd >= 0 && write(fd, kept, 21) == 21;
    if (fd >= 0)
        close(fd);
    return ok;
}

/* a lock as SQLite takes it; does another program find it? */
static bool lock(int fd)
{
    struct flock l = { .l_type = F_WRLCK, .l_whence = SEEK_SET, .l_start = 0, .l_len = 10 };
    return fcntl(fd, F_SETLK, &l) == 0;
}
static bool locked(int fd)
{
    int status = -1;
    pid_t child = fork();
    if (child == 0) {
        struct flock l = { .l_type = F_WRLCK, .l_whence = SEEK_SET, .l_start = 0, .l_len = 10 };
        _exit(fcntl(fd, F_GETLK, &l) ? 2 : l.l_type == F_UNLCK);
    }
    waitpid(child, &status, 0);
    return status == 0;
}

/* four threads want the last free number again and again, each for a file of its own that it empties and writes anew */
static _Atomic int got, above, refused, spoiled, wrong;
static void *wants(void *arg)
{
    const char *path = arg;
    for (int i = 0; i < 400; i++) {
        int fd = open(path, O_WRONLY | O_TRUNC);
        if (fd < 0) {
            refused++;
            wrong += errno != EMFILE;
            spoiled += size_of(path) != 21;
            continue;
        }
        got++;
        above += fd > 255;      /* here it can happen when two ask at once; on XNU it cannot */
        wrong += write(fd, kept, 21) != 21;
        close(fd);
    }
    return NULL;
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

    /* Linux drops a process's locks on a file when it closes any descriptor of it: ours must not close one behind the program's back */
    char base[] = "/tmp/open_files_limit.db.XXXXXX";
    int db = mkstemp(base);
    bool before = db >= 0 && lock(db) && locked(db);
    int second = open(base, O_RDWR | O_CREAT, 0600), third = dup(db);
    snprintf(detail, sizeof(detail), "locked %d; opened again as %d, duplicated as %d; still locked %d", before, second, third, locked(db));
    row("a locked file, opened again and duplicated: the lock stays", before && second > db && third > second && locked(db), detail);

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

    /* XNU takes the number before it touches the file: at the limit nothing is emptied and nothing is made */
    char dir[] = "/tmp/open_files_limit.XXXXXX", old[64], fresh[64], own[4][64], shared[32];
    for (int i = 0; i < 2; i++) {      /* two numbers free */
        close(files[i]);
        files[i] = -1;
    }
    bool made = mkdtemp(dir) != NULL;
    snprintf(old, sizeof(old), "%s/old", dir);
    snprintf(fresh, sizeof(fresh), "%s/fresh", dir);
    snprintf(shared, sizeof(shared), "limit.%d", getpid());
    made = made && fill(old);
    for (int i = 0; i < 4; i++) {
        snprintf(own[i], sizeof(own[i]), "%s/own%d", dir, i);
        made = made && fill(own[i]);
    }
    int a = open(null, O_RDONLY), b = open(null, O_RDONLY);
    errors[0] = open(old, O_WRONLY | O_TRUNC) < 0 ? errno : 0;
    errors[1] = open(fresh, O_WRONLY | O_CREAT | O_EXCL, 0600) < 0 ? errno : 0;
    errors[2] = shm_open(shared, O_RDWR | O_CREAT | O_EXCL, 0600) < 0 ? errno : 0;
    long left = size_of(old), there = size_of(fresh);
    close(b);
    errors[3] = shm_open(shared, O_RDWR, 0600) < 0 ? errno : 0;
    snprintf(detail, sizeof(detail), "emptying: error %d, %ld of 21 bytes left; making: error %d, size %ld; shm_open: error %d, then %d", errors[0], left, errors[1],
        there, errors[2], errors[3]);
    row("at the limit, no file is emptied and none is made", made && errors[0] == EMFILE && left == 21 && errors[1] == EMFILE && there == -1 &&
        errors[2] == EMFILE && errors[3] == ENOENT, detail);
    close(a);
    a = open(old, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    int flags_a = fcntl(a, F_GETFD);
    b = open(fresh, O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    int flags_b = fcntl(b, F_GETFD);
    char back[8] = "";
    bool works = write(a, "new", 3) == 3 && size_of(old) == 3 && write(b, "made", 4) == 4 && pread(b, back, 8, 0) == 4 && !strcmp(back, "made");
    snprintf(detail, sizeof(detail), "numbers %d and %d, closed at exec %d and %d", a, b, flags_a, flags_b);
    row("the last two numbers: two such files, both work", works && a < b && b <= 255 && !(flags_a & FD_CLOEXEC) && (flags_b & FD_CLOEXEC), detail);
    close(b);
    pthread_t want[4];
    for (int i = 0; i < 4; i++)
        pthread_create(&want[i], NULL, wants, own[i]);
    for (int i = 0; i < 4; i++)
        pthread_join(want[i], NULL);
    snprintf(detail, sizeof(detail), "%d got one (%d of them above the last), %d were refused, %d files spoiled, %d wrong", got, above, refused, spoiled, wrong);
    row("four threads want the last number: who is refused keeps the file", got > 0 && got + refused == 1600 && !spoiled && !wrong, detail);
    unlink(old);
    unlink(fresh);
    for (int i = 0; i < 4; i++)
        unlink(own[i]);
    rmdir(dir);
    while ((b = open(null, O_RDONLY)) >= 0)
        ;
    errors[0] = open(base, O_RDWR | O_CREAT, 0600) < 0 ? errno : 0;
    errors[1] = open(base, O_RDWR) < 0 ? errno : 0;
    errors[2] = dup(db) < 0 ? errno : 0;
    errors[3] = fcntl(db, F_DUPFD, 100) < 0 ? errno : 0;
    snprintf(detail, sizeof(detail), "open %d and %d, dup %d, F_DUPFD %d; still locked %d", errors[0], errors[1], errors[2], errors[3], locked(db));
    row("at the limit all these are refused, and the lock stays", errors[0] == EMFILE && errors[1] == EMFILE && errors[2] == EMFILE && errors[3] == EMFILE &&
        locked(db), detail);
    unlink(base);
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
