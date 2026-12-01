/* diagnosis probe: descriptors opened, watched with EVFILT_VNODE and closed in a loop while another thread waits in kevent() on the
 * same kqueue. Exits 0 and prints the time per close when the process survives. */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static int kq;
static volatile int stop;
static void *waiter(void *arg)
{
    (void)arg;
    struct kevent ev;
    struct timespec ts = { 0, 50 * 1000000L };
    while (!stop) kevent(kq, NULL, 0, &ev, 1, &ts);
    return NULL;
}

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }

static double phase(int n, int watch, int *regs, int *regfail, const char *dir)
{
    double t0 = now();
    for (int i = 0; i < n; i++) {
        int fd = open(watch ? dir : "closestress.file", watch ? (O_RDONLY | O_DIRECTORY) : O_RDONLY);
        if (fd < 0) { printf("open failed %d\n", errno); exit(3); }
        if (watch && i % 4 == 0) {
            struct kevent c;
            EV_SET(&c, fd, EVFILT_VNODE, EV_ADD | EV_CLEAR, NOTE_WRITE, 0, NULL);
            if (kevent(kq, &c, 1, NULL, 0, NULL) == 0) (*regs)++; else (*regfail)++;
        }
        close(fd);
    }
    return (now() - t0) / n * 1e6;
}

int main(void)
{
    int n = 20000, regs = 0, regfail = 0;
    kq = kqueue();
    pthread_t th;
    pthread_create(&th, NULL, waiter, NULL);
    close(open("closestress.file", O_CREAT | O_WRONLY, 0600));
    char dir[] = "closestress.XXXXXX";
    if (!mkdtemp(dir)) return 2;
    double plain = phase(n, 0, &regs, &regfail, dir);
    double watched = phase(n, 1, &regs, &regfail, dir);
    stop = 1;
    pthread_join(th, NULL);
    rmdir(dir);
    unlink("closestress.file");
    if (regfail || watched > 200.0) { printf("FAIL watched descriptors: %d registrations failed, %.1f us per open+close with a quarter watched (plain: %.1f)\n", regfail, watched, plain); return 1; }
    printf("closestress ok n=%d registered=%d failed=%d: %.1f us per plain open+close, %.1f us per open+close with a quarter watched\n", n, regs, regfail, plain, watched);
    return 0;
}
