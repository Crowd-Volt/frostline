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
 * D375 adds, on a plain kqueue: a bare delete of a delivered, closed note answers EINPROGRESS (D296) until the ack; the write
 * filter, a socket and dup2 over the descriptor keep the registration too; a superseded registration's ghost (lab 3 0221)
 * outlives 200 registrations left behind at close (more than the ghost table holds), so its late delete still leaves the
 * newer registration alone; a kqueue's ghosts go with it. On a workloop: EV_DISABLE and EV_ENABLE of a closed note added
 * with EV_VANISHED answer 0 and its delete still finds it; the number registered again with another udata (a row only).
 * Exits 0 when every check holds. */
#include <dispatch/dispatch.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/event.h>
#include <sys/socket.h>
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
static int change_filter(int kq, int fd, int16_t filter, uint16_t flags, uint64_t udata)
{
    struct kevent64_s c;
    EV_SET64(&c, fd, filter, flags, 0, 0, udata, 0, 0);
    return kevent64(kq, &c, 1, NULL, 0, 0, NULL) ? errno : 0;
}

static int change(int kq, int fd, uint16_t flags, uint64_t udata)
{
    return change_filter(kq, fd, EVFILT_READ, flags, udata);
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

    /* D375: delivered, closed, then a bare delete: EINPROGRESS while a worker may hold the event (D296), then the ack */
    CHECK(pipe(fds) == 0);
    CHECK(change(kq, fds[0], EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 16) == 0);
    CHECK(write(fds[1], "x", 1) == 1);
    CHECK(next(kq) == 16);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    int bare = change(kq, fds[0], EV_DELETE | EV_UDATA_SPECIFIC, 16);
    printf("ROW plain delivered-bare-delete-after-close=%d\n", bare);
    CHECK(bare == EINPROGRESS);
    CHECK(change(kq, fds[0], EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 16) == 0);

    /* D375: the write filter (added disabled, so nothing fires: a bare delete of a disabled EV_DISPATCH2 note answers
     * EINPROGRESS on XNU too, so the owner's delete here is the ack) */
    CHECK(pipe(fds) == 0);
    CHECK(change_filter(kq, fds[1], EVFILT_WRITE, EV_ADD | EV_DISABLE | DISPATCH2 | EV_VANISHED, 17) == 0);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    CHECK(change_filter(kq, fds[1], EVFILT_WRITE, EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 17) == 0);

    /* D375: a socket */
    CHECK(socketpair(AF_UNIX, SOCK_STREAM, 0, fds) == 0);
    CHECK(change(kq, fds[0], EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 18) == 0);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    CHECK(change(kq, fds[0], EV_DELETE | EV_UDATA_SPECIFIC, 18) == 0);

    /* D375: dup2 over the descriptor closes it (D322) */
    int other[2];
    CHECK(pipe(fds) == 0 && pipe(other) == 0);
    CHECK(change(kq, fds[0], EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 19) == 0);
    CHECK(dup2(other[0], fds[0]) == fds[0]);
    int duped = change(kq, fds[0], EV_DELETE | EV_UDATA_SPECIFIC, 19);
    printf("ROW plain dup2-delete=%d\n", duped);
    CHECK(duped == 0);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0 && close(other[0]) == 0 && close(other[1]) == 0);

    /* D375: a superseded registration (lab 3 0221: a newer one of the same number with another udata, its owner's delete
     * still to come), then 200 registrations left behind at close, more than the 128 ghosts the table holds: the late
     * delete of the superseded one is still absorbed by its ghost, so the newer registration still fires */
    int live[2];
    CHECK(pipe(live) == 0);
    CHECK(change(kq, live[0], EV_ADD | EV_ENABLE | DISPATCH2, 31) == 0);
    CHECK(change(kq, live[0], EV_ADD | EV_ENABLE | DISPATCH2, 32) == 0);
    for (int i = 0; i < 200; i++) {
        CHECK(pipe(fds) == 0);
        CHECK(change(kq, fds[0], EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 1000 + i) == 0);
        CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    }
    int late = change(kq, live[0], EV_DELETE | EV_UDATA_SPECIFIC, 31);
    CHECK(write(live[1], "x", 1) == 1);
    uint64_t fired = next(kq);
    printf("ROW plain superseded-after-200-kept late-delete=%d fired=%llu\n", late, (unsigned long long)fired);
    CHECK(late == 0 && fired == 32);
    CHECK(change(kq, live[0], EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 32) == 0);
    int last = fds[0];   /* the last of the 200, its ghost still kept */
    CHECK(close(live[0]) == 0 && close(live[1]) == 0);
    close(kq);

    /* D375: a kqueue's ghosts went with it: a new kqueue (which may take the old one's memory) knows nothing of them */
    int kq2 = kqueue();
    CHECK(kq2 >= 0);
    CHECK(change(kq2, last, EV_DELETE | EV_UDATA_SPECIFIC, 1199) == ENOENT);
    close(kq2);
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

    /* D375: the owner's EV_DISABLE and EV_ENABLE of a closed note added with EV_VANISHED succeed, and its delete still
     * finds it */
    CHECK(pipe(fds) == 0);
    CHECK(wl_change(id, fds[0], EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 23) == 0);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    int disabled = wl_change(id, fds[0], EV_DISABLE | EV_UDATA_SPECIFIC, 23);
    int enabled = wl_change(id, fds[0], EV_ENABLE | EV_UDATA_SPECIFIC, 23);
    int deleted = wl_change(id, fds[0], EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 23);
    printf("ROW workloop closed-disable=%d enable=%d delete=%d\n", disabled, enabled, deleted);
    CHECK(disabled == 0 && enabled == 0 && deleted == 0);
    CHECK(wl_change(id, fds[0], EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 23) == ENOENT);

    /* the number registered again with another udata before the late delete: a row only (not checked yet) */
    CHECK(pipe(fds) == 0);
    int old = fds[0];
    CHECK(wl_change(id, old, EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 24) == 0);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
    CHECK(pipe(fds) == 0);
    CHECK(wl_change(id, fds[0], EV_ADD | EV_ENABLE | DISPATCH2 | EV_VANISHED, 25) == 0);
    int late = wl_change(id, old, EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 24);
    int newer = wl_change(id, fds[0], EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 25);
    printf("ROW workloop reused=%d late-delete=%d newer-delete=%d\n", fds[0] == old, late, newer);
    CHECK(close(fds[0]) == 0 && close(fds[1]) == 0);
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
