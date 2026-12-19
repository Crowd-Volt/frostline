/* D372 guest probe: close() of a descriptor whose registration was added with EV_VANISHED. XNU's knote_fdclose keeps such a
 * knote (EV_VANISHED requires EV_UDATA_SPECIFIC), detached, until its owner's EV_DELETE, and drops any other registration of
 * the descriptor. libdispatch adds its read, write, socket and vnode sources with EV_VANISHED and hands a cancelled source's
 * EV_DELETE over after its cancel handler closed the descriptor; answered ENOENT, libdispatch logs "BUG in libdispatch client:
 * kevent delete". Checked on a plain kqueue (kevent64) and on a workloop (kevent_id, as libdispatch's serial queues use it):
 *   - added with EV_VANISHED, closed, then deleted: 0, and a second delete ENOENT;
 *   - added without EV_VANISHED, closed, then deleted: ENOENT (the registration went at close, as on XNU);
 *   - added with EV_VANISHED, closed, the number registered again with another udata: the late delete of the old one is 0 and
 *     the new registration still delivers its event;
 *   - added with EV_VANISHED, its event delivered (EV_DISPATCH disables it), closed: the delete ack is 0.
 * Exits 0 when every check holds. */
#include <dispatch/dispatch.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/event.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { int e = errno; printf("ROW FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, e); fflush(stdout); return 1; } } while (0)

#define DISPATCH2 (EV_DISPATCH | EV_UDATA_SPECIFIC)

/* XNU's private kevent_qos_s and kevent_id (sys/event_private.h), which the SDK's headers leave out */
struct kq_qos {
    uint64_t ident;
    int16_t filter;
    uint16_t flags;
    int32_t qos;
    uint64_t udata;
    uint32_t fflags;
    uint32_t xflags;
    int64_t data;
    uint64_t ext[4];
};
extern int kevent_id(uint64_t id, const struct kq_qos *changes, int nchanges, struct kq_qos *events, int nevents,
    void *data_out, size_t *data_available, unsigned int flags);
#define KEVENT_FLAG_IMMEDIATE 0x1
#define KEVENT_FLAG_ERROR_EVENTS 0x2
#define KEVENT_FLAG_WORKLOOP 0x400

/* one change on a plain kqueue; 0, or the errno it was refused with */
static int change(int kq, int fd, uint16_t flags, uint64_t udata)
{
    struct kevent64_s c;
    EV_SET64(&c, fd, EVFILT_READ, flags, 0, 0, udata, 0, 0);
    return kevent64(kq, &c, 1, NULL, 0, 0, NULL) ? errno : 0;
}

/* the udata of the next event of a plain kqueue within 2 s, 0 when none */
static uint64_t next(int kq)
{
    struct kevent64_s ev;
    struct timespec ts = { 2, 0 };
    return kevent64(kq, NULL, 0, &ev, 1, 0, &ts) == 1 ? ev.udata : 0;
}

/* one change on workloop ID, as libdispatch sends it; 0, or the error its error event carries */
static int wl_change(uint64_t id, int fd, uint16_t flags, uint64_t udata)
{
    struct kq_qos c, out;
    memset(&c, 0, sizeof(c));
    c.ident = (uint64_t)fd;
    c.filter = EVFILT_READ;
    c.flags = flags;
    c.udata = udata;
    int n = kevent_id(id, &c, 1, &out, 1, NULL, NULL, KEVENT_FLAG_WORKLOOP | KEVENT_FLAG_ERROR_EVENTS | KEVENT_FLAG_IMMEDIATE);
    if (n < 0) return errno;
    return n == 1 && (out.flags & EV_ERROR) ? (int)out.data : 0;
}

static int plain(void)
{
    int kq = kqueue(), fds[2];
    CHECK(kq >= 0);

    /* with EV_VANISHED: the owner's delete after close() succeeds, once */
    CHECK(pipe(fds) == 0);
    CHECK(change(kq, fds[0], EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 11) == 0);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    int vanished = change(kq, fds[0], EV_DELETE | EV_UDATA_SPECIFIC, 11);
    printf("ROW plain vanished-delete-after-close=%d\n", vanished);
    CHECK(vanished == 0);
    CHECK(change(kq, fds[0], EV_DELETE | EV_UDATA_SPECIFIC, 11) == ENOENT);

    /* without EV_VANISHED: the registration went at close() */
    CHECK(pipe(fds) == 0);
    CHECK(change(kq, fds[0], EV_ADD | EV_ENABLE | DISPATCH2, 12) == 0);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    CHECK(change(kq, fds[0], EV_DELETE | EV_UDATA_SPECIFIC, 12) == ENOENT);

    /* the number registered again before the late delete: the delete is 0 and the new one still fires */
    CHECK(pipe(fds) == 0);
    int old = fds[0];
    CHECK(change(kq, old, EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 13) == 0);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    CHECK(pipe(fds) == 0);
    printf("ROW plain reused=%d\n", fds[0] == old);
    CHECK(change(kq, fds[0], EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 14) == 0);
    CHECK(change(kq, old, EV_DELETE | EV_UDATA_SPECIFIC, 13) == 0);
    CHECK(write(fds[1], "x", 1) == 1);
    CHECK(next(kq) == 14);
    CHECK(change(kq, fds[0], EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 14) == 0);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);

    /* delivered (disabled), then closed: the delete ack is 0 */
    CHECK(pipe(fds) == 0);
    CHECK(change(kq, fds[0], EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 15) == 0);
    CHECK(write(fds[1], "x", 1) == 1);
    CHECK(next(kq) == 15);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    CHECK(change(kq, fds[0], EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 15) == 0);
    close(kq);
    return 0;
}

static int workloop(void)
{
    static char anchor;   /* a workloop ID libdispatch would never use: the address of something of ours */
    uint64_t id = (uint64_t)(uintptr_t)&anchor;
    int fds[2];

    CHECK(pipe(fds) == 0);
    CHECK(wl_change(id, fds[0], EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 21) == 0);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    int vanished = wl_change(id, fds[0], EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 21);
    printf("ROW workloop vanished-delete-after-close=%d\n", vanished);
    CHECK(vanished == 0);
    CHECK(wl_change(id, fds[0], EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 21) == ENOENT);

    CHECK(pipe(fds) == 0);
    CHECK(wl_change(id, fds[0], EV_ADD | EV_ENABLE | DISPATCH2, 22) == 0);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    CHECK(wl_change(id, fds[0], EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 22) == ENOENT);
    return 0;
}

static void nothing(void *context)
{
    (void)context;
}

int main(void)
{
    /* the workqueue and its pumps come up as libdispatch's do */
    dispatch_sync_f(dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), NULL, nothing);
    int failed = plain() || workloop();
    printf("VERDICT kevent_vanish_close %s\n", failed ? "FAIL" : "PASS");
    fflush(stdout);
    return failed;
}
