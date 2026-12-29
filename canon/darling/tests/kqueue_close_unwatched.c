/* D447 guest probe: close() asks the kqueues of a process only about descriptors that may be watched, and still ends every watch.
 *   - the close() of a file that nobody watched costs the same whether the process has one kqueue or 200;
 *   - a watch for reading, for writing, of a file and of a socket ends with the close() of its descriptor, on each kqueue that has one, and
 *     again when the number is used and watched a second and a third time; the new watch tells of the new file;
 *   - the same for a number above the 65,536 that are kept as bits;
 *   - a watch that another thread makes while the number is closed is ended by that close() or by the next one, never by none.
 * It asks nothing that a Mac answers otherwise. Exits 0 when every check holds. */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { int e = errno; printf("ROW FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, e); fflush(stdout); return 1; } } while (0)
#define SOCK_FILTER (-13) /* EVFILT_SOCK and its NOTE_READCLOSED, which the SDK's header leaves out */
#define READCLOSED 0x2

static char file[] = "/tmp/close-unwatched.XXXXXX";

static int change(int kq, int fd, int filter, int flags, unsigned int fflags)
{
    struct kevent64_s c;
    EV_SET64(&c, fd, filter, flags, fflags, 0, 1, 0, 0);
    return kevent64(kq, &c, 1, NULL, 0, 0, NULL) ? errno : 0;
}

static int event_on(int kq, int fd)
{
    struct kevent64_s e;
    struct timespec t = { 5, 0 };
    return kevent64(kq, NULL, 0, &e, 1, 0, &t) == 1 && e.ident == (uint64_t)fd;
}

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e6 + t.tv_nsec / 1e3; }

/* microseconds for the open and the close of a file that nobody watches: the best of ten rounds */
static double unwatched(void)
{
    double best = 1e9;
    for (int r = 0; r < 10; r++) {
        double t = now();
        for (int i = 0; i < 300; i++) close(open(file, O_RDONLY));
        t = (now() - t) / 300;
        if (t < best) best = t;
    }
    return best;
}

/* a watch of FILTER on number AT (or where the system puts it) on two kqueues: gone with the close, three times over */
static int ends(const char *name, int filter, int at, int *kqs)
{
    for (int round = 0; round < 3; round++) {
        int p[2], fd;
        unsigned int fflags = filter == EVFILT_VNODE ? NOTE_WRITE : filter == SOCK_FILTER ? READCLOSED : 0;
        if (filter == EVFILT_VNODE) {
            fd = open(file, O_RDWR);
            p[0] = p[1] = -1;
        } else {
            CHECK(filter == EVFILT_READ ? pipe(p) == 0 : socketpair(AF_UNIX, SOCK_STREAM, 0, p) == 0);
            fd = p[0];
        }
        CHECK(fd >= 0);
        if (at) {
            CHECK(dup2(fd, at) == at);
            close(fd);
            fd = at;
        }
        for (int k = 0; k < 2; k++) CHECK(change(kqs[k], fd, filter, EV_ADD | EV_CLEAR, fflags) == 0);
        if (filter == EVFILT_READ) CHECK(write(p[1], "x", 1) == 1);
        if (filter == EVFILT_VNODE) CHECK(write(fd, "x", 1) == 1);
        if (filter == SOCK_FILTER) CHECK(shutdown(p[1], SHUT_WR) == 0);
        for (int k = 0; k < 2; k++) CHECK(event_on(kqs[k], fd));
        CHECK(close(fd) == 0);
        if (p[1] >= 0) close(p[1]);
        for (int k = 0; k < 2; k++) CHECK(change(kqs[k], fd, filter, EV_DELETE, 0) == ENOENT);
    }
    printf("ROW PASS a watch ends with the close: %s%s\n", name, at ? ", a number above the bits" : "");
    return 0;
}

static struct { int kq[4], number, pipe[2]; _Atomic int round, done; _Atomic unsigned made; } race;
enum { ROUNDS = 4000 };
static void *adds(void *arg)
{
    (void)arg;
    for (int r = 1; r <= ROUNDS; r++) {
        while (atomic_load(&race.round) < r);
        for (int k = 0; k < 4; k++) if (change(race.kq[k], race.number, EVFILT_READ, EV_ADD, 0) == 0) atomic_fetch_add(&race.made, 1);
        atomic_store(&race.done, r);
    }
    return NULL;
}

static int races(void)
{
    pthread_t t;
    int left = 0;
    for (int k = 0; k < 4; k++) CHECK((race.kq[k] = kqueue()) >= 0);
    CHECK(pipe(race.pipe) == 0);
    CHECK((race.number = fcntl(race.pipe[0], F_DUPFD, 100)) >= 100);
    CHECK(pthread_create(&t, NULL, adds, NULL) == 0);
    for (int r = 1; r <= ROUNDS; r++) {
        atomic_store(&race.round, r);
        for (volatile int spin = r % 700; spin > 0; spin--);
        close(race.number);
        dup2(race.pipe[0], race.number); /* the number is there again, under the other thread's hands */
        while (atomic_load(&race.done) < r);
        close(race.number); /* what was made is over with this one at the latest */
        dup2(race.pipe[0], race.number);
        for (int k = 0; k < 4; k++) left += change(race.kq[k], race.number, EVFILT_READ, EV_DELETE, 0) != ENOENT;
    }
    pthread_join(t, NULL);
    printf("ROW %s %u watches made while their number was closed, %d of them outlived the next close\n", left ? "FAIL" : "PASS", atomic_load(&race.made), left);
    return left != 0;
}

int main(void)
{
    int many[200], kqs[2];
    CHECK(close(mkstemp(file)) == 0);
    CHECK((kqs[0] = kqueue()) >= 0);
    double one = unwatched();
    for (int i = 0; i < 200; i++) CHECK((many[i] = kqueue()) >= 0);
    double all = unwatched();
    for (int i = 0; i < 200; i++) close(many[i]);
    printf("ROW %s open and close of a file nobody watches: %.1f us with one kqueue, %.1f us with 200\n", all < 3 * one + 5 ? "PASS" : "FAIL", one, all);
    int bad = !(all < 3 * one + 5);
    CHECK((kqs[1] = kqueue()) >= 0);
    struct rlimit l;
    CHECK(getrlimit(RLIMIT_NOFILE, &l) == 0);
    l.rlim_cur = 70000;
    int high = setrlimit(RLIMIT_NOFILE, &l) == 0 ? 68000 : 0;
    for (int at = 0; at <= high; at += 68000) {
        bad |= ends("reading", EVFILT_READ, at, kqs);
        bad |= ends("writing", EVFILT_WRITE, at, kqs);
        bad |= ends("a file's changes", EVFILT_VNODE, at, kqs);
        bad |= ends("a socket's events", SOCK_FILTER, at, kqs);
    }
    if (!high) printf("ROW SKIP no number above the bits here\n");
    bad |= races();
    unlink(file);
    fflush(stdout);
    return bad;
}
