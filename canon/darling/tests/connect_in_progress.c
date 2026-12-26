/* D389 guest probe: a non-blocking connect answers at once, and an event says when the connection stands or has failed.
 * It used to wait for the other side inside connect(). Network.framework makes all connections of a program on one queue, so one
 * address that never answers stopped every other connection of the program.
 * Checked over 127.0.0.1 and ::1, without a network: a listener whose queue is full answers no first packet, so a connection to it
 * stays "in progress"; when the queue has room again, Linux's next try (after a second) comes through. The event is awaited in
 * every way a program has: kqueue (EVFILT_WRITE, EVFILT_READ and XNU's private EVFILT_SOCK), poll, select, and dispatch sources
 * (write, read, and the socket source Network.framework uses). Also: a refused connection and its one error, a reset one, what the
 * calls on the socket answer meanwhile, a fork while it is on its way, a program that writes without waiting for an event, that
 * closing leaves no descriptor behind, and that blocking, datagram and unix sockets behave as before. Exits 0 when every check
 * holds. */
#include <dispatch/dispatch.h>
#include <errno.h>
#include <fcntl.h>
#include <mach/mach.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define FILTER_SOCK (-13) /* XNU's bsd/sys/event.h, PRIVATE */
#define CONNRESET 0x1u
#define READCLOSED 0x2u
#define WRITECLOSED 0x4u
#define CONNECTED 0x800u
#define DISCONNECTED 0x1000u
#define SOCK_MASK (CONNRESET | READCLOSED | WRITECLOSED | 0x8u | CONNECTED | DISCONNECTED | 0x2000u)
extern const struct dispatch_source_type_s _dispatch_source_type_sock;

enum way { KQ_WRITE, KQ_READ, KQ_SOCK, POLL, SELECT, SOURCE_WRITE, SOURCE_READ, SOURCE_SOCK, WAYS };
static const char *const way_names[WAYS] = { "kqueue write", "kqueue read", "kqueue sock", "poll", "select", "dispatch write", "dispatch read", "dispatch sock" };
static int failed;

static void row(const char *name, bool ok, const char *detail)
{
    printf("ROW %-58s %s %s\n", name, ok ? "ok" : "FAIL", detail);
    fflush(stdout);
    failed += !ok;
}

static double now(void) { return (double)clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) / 1e9; }

static void pause_ms(int ms) { usleep((useconds_t)ms * 1000); }

struct place { struct sockaddr_storage at; socklen_t size; int family; };

static struct place loopback(int family, int port)
{
    struct place p = { .family = family };
    if (family == AF_INET) {
        struct sockaddr_in *in = (struct sockaddr_in *)&p.at;
        *in = (struct sockaddr_in){ .sin_len = sizeof(*in), .sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
        p.size = sizeof(*in);
    } else {
        struct sockaddr_in6 *in = (struct sockaddr_in6 *)&p.at;
        *in = (struct sockaddr_in6){ .sin6_len = sizeof(*in), .sin6_family = AF_INET6, .sin6_port = htons(port), .sin6_addr = IN6ADDR_LOOPBACK_INIT };
        p.size = sizeof(*in);
    }
    return p;
}

static int listener(int family, int queue, struct place *where)
{
    int s = socket(family, SOCK_STREAM, 0);
    *where = loopback(family, 0);
    if (s < 0 || bind(s, (struct sockaddr *)&where->at, where->size) || listen(s, queue) || getsockname(s, (struct sockaddr *)&where->at, &where->size)) {
        perror("listener");
        exit(2);
    }
    return s;
}

/* a listener that drops every first packet: its queue has room for one connection, and that one is there */
static int deaf(int family, struct place *where, int *filler)
{
    int s = listener(family, 0, where);
    *filler = socket(family, SOCK_STREAM, 0);
    if (connect(*filler, (struct sockaddr *)&where->at, where->size)) {
        perror("filler");
        exit(2);
    }
    return s;
}

static void *takes_all_later(void *arg) /* so that a core that waits inside connect() comes back at all */
{
    int *a = arg;
    pause_ms(a[1]);
    fcntl(a[0], F_SETFL, O_NONBLOCK);
    listen(a[0], 64); /* room for all of them from here on */
    for (double end = now() + 1.6; now() < end; pause_ms(20)) {
        int s = accept(a[0], NULL, NULL);
        if (s >= 0 && a[2])
            write(s, "x", 1);
    }
    return NULL;
}

static int nonblocking(int family)
{
    int s = socket(family, SOCK_STREAM, 0);
    if (s < 0 || fcntl(s, F_SETFL, O_NONBLOCK))
        exit(2);
    return s;
}

static int start(int s, const struct place *to, double *took)
{
    double t = now();
    int r = connect(s, (const struct sockaddr *)&to->at, to->size), e = r ? errno : 0;
    if (took)
        *took = now() - t;
    return e;
}

static int so_error(int s)
{
    int e = -1;
    socklen_t n = sizeof(e);
    return getsockopt(s, SOL_SOCKET, SO_ERROR, &e, &n) ? -errno : e;
}

struct seen { double after; int flags; unsigned fflags; long data; };

/* waits in one way for something to happen on s; after < 0: nothing in time. The descriptors it makes are gone when it returns. */
static struct seen await(int s, enum way way, double seconds)
{
    struct seen out = { .after = -1 };
    double t = now();
    if (way <= KQ_SOCK) {
        int kq = kqueue();
        struct kevent change, event;
        struct timespec limit = { (time_t)seconds, (long)((seconds - (double)(time_t)seconds) * 1e9) };
        EV_SET(&change, s, way == KQ_WRITE ? EVFILT_WRITE : way == KQ_READ ? EVFILT_READ : FILTER_SOCK, EV_ADD, way == KQ_SOCK ? SOCK_MASK : 0, 0, NULL);
        int n = kevent(kq, &change, 1, &event, 1, &limit);
        if (n == 1 && !(event.flags & EV_ERROR))
            out = (struct seen){ now() - t, event.flags, event.fflags, (long)event.data };
        else if (n)
            out.data = n < 0 ? -errno : -(long)event.data;
        close(kq);
    } else if (way == POLL) {
        struct pollfd p = { .fd = s, .events = POLLOUT };
        if (poll(&p, 1, (int)(seconds * 1000)) == 1)
            out = (struct seen){ now() - t, p.revents, 0, 0 };
    } else if (way == SELECT) {
        fd_set set;
        struct timeval limit = { (time_t)seconds, (int)((seconds - (double)(time_t)seconds) * 1e6) };
        FD_ZERO(&set);
        FD_SET(s, &set);
        if (select(s + 1, NULL, &set, NULL, &limit) == 1)
            out = (struct seen){ now() - t, 0, 0, 0 };
    } else {
        dispatch_queue_t queue = dispatch_queue_create("await", DISPATCH_QUEUE_SERIAL);
        dispatch_semaphore_t came = dispatch_semaphore_create(0), gone = dispatch_semaphore_create(0);
        dispatch_source_t source = way == SOURCE_SOCK ? dispatch_source_create((dispatch_source_type_t)&_dispatch_source_type_sock, (uintptr_t)s, SOCK_MASK, queue)
            : dispatch_source_create(way == SOURCE_WRITE ? DISPATCH_SOURCE_TYPE_WRITE : DISPATCH_SOURCE_TYPE_READ, (uintptr_t)s, 0, queue);
        __block unsigned notes = 0;
        __block double at = -1;
        dispatch_source_set_event_handler(source, ^{
            if (at < 0) {
                at = now();
                notes = (unsigned)dispatch_source_get_data(source);
                dispatch_semaphore_signal(came);
            }
        });
        dispatch_source_set_cancel_handler(source, ^{ dispatch_semaphore_signal(gone); });
        dispatch_resume(source);
        if (!dispatch_semaphore_wait(came, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(seconds * 1e9))))
            out = (struct seen){ at - t, 0, notes, 0 };
        dispatch_source_cancel(source);
        dispatch_semaphore_wait(gone, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC));
        dispatch_release(source);
        dispatch_release(queue);
    }
    return out;
}

/* the internet sockets among the descriptors, also libkqueue's own copies of them: threads come and go with descriptors of theirs */
static int descriptors(void)
{
    int n = 0;
    for (int i = 0; i < 2048; i++) {
        struct sockaddr_storage at;
        n += !getsockname(i, (struct sockaddr *)&at, &(socklen_t){ sizeof(at) }) && (at.ss_family == AF_INET || at.ss_family == AF_INET6);
    }
    return n;
}

/* the same, given a second to come down to `least`: libdispatch lets a cancelled source's copy go on a thread of its own */
static int descriptors_down_to(int least)
{
    int n = descriptors();
    for (double from = now(); n > least && now() - from < 1; n = descriptors())
        pause_ms(5);
    return n;
}

/* one address that does not answer, and what the calls on its socket say meanwhile */
static void in_progress(int family)
{
    char name[90], detail[260];
    const char *v = family == AF_INET ? "IPv4" : "IPv6";
    struct place dead, good, mine;
    int filler, d = deaf(family, &dead, &filler), g = listener(family, 64, &good);
    int later[3] = { d, 2200, 0 };
    pthread_t helper;
    pthread_create(&helper, NULL, takes_all_later, later);
    double took;
    int s = nonblocking(family), first = start(s, &dead, &took);
    snprintf(detail, sizeof(detail), "errno %d (36 is EINPROGRESS) after %.3f s", first, took);
    snprintf(name, sizeof(name), "%s: connect to an address that does not answer", v);
    row(name, first == EINPROGRESS && took < 0.2, detail);

    char byte = 'x';
    int again = start(s, &dead, NULL);
    int peer = getpeername(s, (struct sockaddr *)&mine.at, &(socklen_t){ sizeof(mine.at) }) ? errno : 0;
    mine.size = sizeof(mine.at);
    int own = getsockname(s, (struct sockaddr *)&mine.at, &mine.size) ? errno : 0;
    int wrote = write(s, &byte, 1) < 0 ? errno : 0, sent = send(s, &byte, 1, 0) < 0 ? errno : 0, got = recv(s, &byte, 1, 0) < 0 ? errno : 0, err = so_error(s);
    snprintf(detail, sizeof(detail), "connect %d, getpeername %d, getsockname %d family %d, write %d, send %d, recv %d, SO_ERROR %d", again, peer, own, mine.at.ss_family, wrote, sent, got, err);
    snprintf(name, sizeof(name), "%s: the calls on it meanwhile", v);
    row(name, again == EALREADY && peer == ENOTCONN && !own && mine.at.ss_family == family && wrote == ENOTCONN && sent == ENOTCONN && got == EAGAIN && !err, detail);

    /* a good address beside it, in every way */
    for (enum way w = 0; w < WAYS; w++) {
        int t = nonblocking(family), e = start(t, &good, &took), a = -1;
        if (w == KQ_READ || w == SOURCE_READ) { /* only data makes a socket readable */
            a = accept(g, NULL, NULL);
            write(a, "x", 1);
        }
        struct seen q = await(t, w, 1);
        if (a < 0)
            a = accept(g, NULL, NULL);
        int ok = so_error(t), twice = start(t, &good, NULL);
        bool noted = (w != KQ_SOCK && w != SOURCE_SOCK) || (q.fflags & CONNECTED);
        snprintf(detail, sizeof(detail), "errno %d in %.3f s, event after %.3f s flags %x fflags %x data %ld, SO_ERROR %d, connect again %d, write %zd", e, took, q.after, q.flags, q.fflags, q.data, ok, twice, write(t, "y", 1));
        snprintf(name, sizeof(name), "%s: a good one beside it stands, %s", v, way_names[w]);
        row(name, (e == EINPROGRESS || !e) && took < 0.2 && q.after >= 0 && q.after < 0.5 && noted && !(q.flags & EV_EOF) && !ok && twice == EISCONN, detail);
        close(a);
        close(t);
    }

    /* nothing comes for the one that does not answer */
    int before = descriptors(), quiet = 0;
    double spent = now();
    for (enum way w = 0; w < WAYS; w++)
        quiet += await(s, w, 0.1).after < 0;
    spent = now() - spent;
    int there = descriptors_down_to(before);
    snprintf(detail, sizeof(detail), "%d of %d ways quiet, %.2f s, descriptors %d then %d", quiet, WAYS, spent, before, there);
    snprintf(name, sizeof(name), "%s: no event while it does not answer", v);
    row(name, quiet == WAYS && there == before, detail);

    /* closing it ends it, also with a source on it */
    int kq = kqueue();
    struct kevent k[3];
    EV_SET(&k[0], s, EVFILT_WRITE, EV_ADD, 0, 0, NULL);
    EV_SET(&k[1], s, EVFILT_READ, EV_ADD, 0, 0, NULL);
    EV_SET(&k[2], s, FILTER_SOCK, EV_ADD, SOCK_MASK, 0, NULL);
    kevent(kq, k, 3, NULL, 0, NULL);
    close(s);
    int left = kevent(kq, NULL, 0, k, 3, &(struct timespec){ 0, 50000000 }), after = descriptors(); /* the queue is still there */
    close(kq);
    snprintf(detail, sizeof(detail), "events after close %d, descriptors %d then %d", left, before, after);
    snprintf(name, sizeof(name), "%s: closing it leaves nothing behind", v);
    row(name, left == 0 && after == before - 1, detail);
    pthread_join(helper, NULL);
    close(d);
    close(g);
    close(filler);
}

struct late { int s; enum way way; struct seen seen; };
static void *waits(void *arg)
{
    struct late *l = arg;
    l->seen = await(l->s, l->way, 4);
    return NULL;
}

/* connections that come through a second later, each awaited in its own way at the same time */
static void late(void)
{
    char name[90], detail[260];
    struct place dead;
    int filler, d = deaf(AF_INET, &dead, &filler), later[3] = { d, 300, 1 };
    struct late l[WAYS];
    pthread_t thread[WAYS], helper;
    double took = 0, one;
    pthread_create(&helper, NULL, takes_all_later, later);
    for (enum way w = 0; w < WAYS; w++) {
        l[w] = (struct late){ nonblocking(AF_INET), w, { 0 } };
        start(l[w].s, &dead, &one);
        took += one;
    }
    for (enum way w = 0; w < WAYS; w++)
        pthread_create(&thread[w], NULL, waits, &l[w]);
    for (enum way w = 0; w < WAYS; w++) {
        pthread_join(thread[w], NULL);
        struct seen q = l[w].seen;
        snprintf(detail, sizeof(detail), "event after %.3f s flags %x fflags %x data %ld, SO_ERROR %d", q.after, q.flags, q.fflags, q.data, so_error(l[w].s));
        snprintf(name, sizeof(name), "one that is answered later, %s", way_names[w]);
        row(name, took < 0.5 && q.after > 0.2 && q.after < 3.5 && !(q.flags & EV_EOF && w <= KQ_SOCK), detail);
        close(l[w].s);
    }
    pthread_join(helper, NULL);
    close(d);
    close(filler);
}

/* nobody listens: the error comes with the event, and from SO_ERROR once */
static void refused(void)
{
    char name[90], detail[260];
    for (enum way w = 0; w < WAYS; w++) {
        struct place where;
        close(listener(AF_INET, 1, &where));
        double took;
        int s = nonblocking(AF_INET), e = start(s, &where, &took);
        struct seen q = await(s, w, 1);
        struct seen again = await(s, KQ_WRITE, 0.3);
        int one = so_error(s), two = so_error(s);
        bool carried = w > KQ_SOCK || ((q.flags & EV_EOF) && (w == KQ_SOCK ? q.data == ECONNREFUSED && (q.fflags & (CONNRESET | DISCONNECTED)) : q.fflags == ECONNREFUSED));
        if (w == SOURCE_SOCK)
            carried = q.fflags & (CONNRESET | DISCONNECTED);
        snprintf(detail, sizeof(detail), "errno %d, event after %.3f s flags %x fflags %x data %ld, looked at again fflags %u, SO_ERROR %d then %d", e, q.after, q.flags, q.fflags, q.data, again.fflags, one, two);
        snprintf(name, sizeof(name), "refused, %s", way_names[w]);
        row(name, e == EINPROGRESS && q.after >= 0 && carried && again.fflags == ECONNREFUSED && one == ECONNREFUSED && two == 0, detail);
        close(s);
    }
}

/* a source that is there before connect(), and one connection reset by the other side */
static void before_and_reset(void)
{
    char detail[260];
    struct place good;
    int g = listener(AF_INET, 8, &good), kq = kqueue(), s = nonblocking(AF_INET), n;
    struct kevent k[3], got[4];
    EV_SET(&k[0], s, EVFILT_WRITE, EV_ADD, 0, 0, NULL);
    EV_SET(&k[1], s, EVFILT_READ, EV_ADD, 0, 0, NULL);
    EV_SET(&k[2], s, FILTER_SOCK, EV_ADD | EV_CLEAR, SOCK_MASK, 0, NULL);
    int added = kevent(kq, k, 3, NULL, 0, NULL);
    int early = kevent(kq, NULL, 0, got, 4, &(struct timespec){ 0, 200000000 });
    int e = start(s, &good, NULL);
    int writable = 0, connected = 0, eof = 0;
    for (double end = now() + 0.3; now() < end;) {
        n = kevent(kq, NULL, 0, got, 4, &(struct timespec){ 0, 50000000 });
        for (int i = 0; i < n; i++) {
            writable |= got[i].filter == EVFILT_WRITE;
            connected |= got[i].filter == FILTER_SOCK && (got[i].fflags & CONNECTED);
            eof |= got[i].flags & EV_EOF;
        }
    }
    snprintf(detail, sizeof(detail), "added %d, events before connect %d, errno %d, writable %d, connected %d, end of file %x", added, early, e, writable, connected, eof);
    row("asked for before connect: quiet, then the connection", !added && !early && e == EINPROGRESS && writable && connected && !eof, detail);

    int a = accept(g, NULL, NULL);
    setsockopt(a, SOL_SOCKET, SO_LINGER, &(struct linger){ 1, 0 }, sizeof(struct linger));
    close(a); /* a reset, not an end */
    unsigned notes = 0, read_error = 0, write_error = 0;
    long data = 0;
    for (double end = now() + 0.3; now() < end;) {
        n = kevent(kq, NULL, 0, got, 4, &(struct timespec){ 0, 50000000 });
        for (int i = 0; i < n; i++) {
            if (got[i].filter == FILTER_SOCK) {
                notes |= got[i].fflags;
                data = got[i].flags & EV_EOF ? (long)got[i].data : data;
            } else if (got[i].flags & EV_EOF)
                *(got[i].filter == EVFILT_READ ? &read_error : &write_error) = got[i].fflags;
        }
    }
    char byte;
    int first = recv(s, &byte, 1, 0) < 0 ? errno : 0, after = so_error(s);
    snprintf(detail, sizeof(detail), "sock fflags %x data %ld, read %u, write %u, recv %d, SO_ERROR after it %d", notes, data, read_error, write_error, first, after);
    row("reset by the other side", (notes & CONNRESET) && data == ECONNRESET && read_error == ECONNRESET && write_error == ECONNRESET && first == ECONNRESET && after == 0, detail);
    close(s);
    close(kq);
    close(g);
}

/* as Network.framework does it: one serial queue, a socket source each, one dead address first */
static void one_queue(void)
{
    enum { GOOD = 24 };
    char detail[260];
    struct place dead, good;
    int filler, d = deaf(AF_INET, &dead, &filler), g = listener(AF_INET, 128, &good), later[3] = { d, 1200, 0 };
    pthread_t helper;
    pthread_create(&helper, NULL, takes_all_later, later);
    int before = descriptors();
    dispatch_queue_t queue = dispatch_queue_create("one", DISPATCH_QUEUE_SERIAL);
    dispatch_semaphore_t all = dispatch_semaphore_create(0), gone = dispatch_semaphore_create(0);
    __block int stand = 0, closed = 0;
    dispatch_source_t *sources = calloc(GOOD + 1, sizeof(*sources));
    double t = now();
    for (int i = 0; i <= GOOD; i++)
        dispatch_async(queue, ^{
            int s = nonblocking(AF_INET);
            start(s, i ? &good : &dead, NULL);
            dispatch_source_t source = dispatch_source_create((dispatch_source_type_t)&_dispatch_source_type_sock, (uintptr_t)s, SOCK_MASK, queue);
            sources[i] = source;
            dispatch_source_set_event_handler(source, ^{
                if ((dispatch_source_get_data(source) & CONNECTED) && i && ++stand == GOOD)
                    dispatch_semaphore_signal(all);
            });
            dispatch_source_set_cancel_handler(source, ^{
                close(s);
                if (++closed == GOOD + 1)
                    dispatch_semaphore_signal(gone);
            });
            dispatch_resume(source);
        });
    dispatch_semaphore_wait(all, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC));
    double took = now() - t;
    dispatch_sync(queue, ^{
        for (int i = 0; i <= GOOD; i++)
            dispatch_source_cancel(sources[i]);
    });
    dispatch_semaphore_wait(gone, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC));
    snprintf(detail, sizeof(detail), "%d of %d stand after %.3f s, descriptors %d then %d", stand, GOOD, took, before, descriptors());
    row("one queue, one dead address first, 24 good ones after it", stand == GOOD && took < 0.5 && descriptors() == before, detail);
    pthread_join(helper, NULL);
    close(d);
    close(g);
    close(filler);
}

static void *connects_blocking(void *arg)
{
    struct place *p = arg;
    static double took;
    int s = socket(p->family, SOCK_STREAM, 0), e = start(s, p, &took);
    close(s);
    took = e ? -e : took;
    return &took;
}

/* what must be as before */
static void unchanged(void)
{
    char detail[260];
    struct place dead, a, b;
    int filler, d = deaf(AF_INET, &dead, &filler), later[3] = { d, 400, 0 };
    pthread_t helper, blocked;
    void *took;
    pthread_create(&helper, NULL, takes_all_later, later);
    pthread_create(&blocked, NULL, connects_blocking, &dead);
    pthread_join(blocked, &took);
    snprintf(detail, sizeof(detail), "stands after %.3f s", *(double *)took);
    row("a blocking connect waits for the answer", *(double *)took > 0.3 && *(double *)took < 4, detail);

    int u = socket(AF_INET, SOCK_DGRAM, 0), one = socket(AF_INET, SOCK_DGRAM, 0), two = socket(AF_INET, SOCK_DGRAM, 0);
    a = loopback(AF_INET, 0), b = a;
    bind(one, (struct sockaddr *)&a.at, a.size), getsockname(one, (struct sockaddr *)&a.at, &a.size);
    bind(two, (struct sockaddr *)&b.at, b.size), getsockname(two, (struct sockaddr *)&b.at, &b.size);
    fcntl(u, F_SETFL, O_NONBLOCK);
    int r1 = start(u, &a, NULL), w1 = (int)write(u, "1", 1), r2 = start(u, &b, NULL), w2 = (int)write(u, "2", 1);
    char byte[2] = { 0 };
    recv(one, &byte[0], 1, MSG_DONTWAIT), recv(two, &byte[1], 1, MSG_DONTWAIT);
    snprintf(detail, sizeof(detail), "connect %d write %d, connect again %d write %d, received %c %c", r1, w1, r2, w2, byte[0] ? byte[0] : '-', byte[1] ? byte[1] : '-');
    row("a datagram socket connects, and connects elsewhere", !r1 && w1 == 1 && !r2 && w2 == 1 && byte[0] == '1' && byte[1] == '2', detail);
    close(u), close(one), close(two);

    struct sockaddr_un un = { .sun_len = sizeof(un), .sun_family = AF_UNIX };
    snprintf(un.sun_path, sizeof(un.sun_path), "/tmp/d389.%d", getpid());
    unlink(un.sun_path);
    int l = socket(AF_UNIX, SOCK_STREAM, 0), full[3] = { l, 400, 0 };
    if (bind(l, (struct sockaddr *)&un, sizeof(un)) || listen(l, 0))
        perror("unix");
    struct place p = { .size = sizeof(un), .family = AF_UNIX };
    memcpy(&p.at, &un, sizeof(un));
    int x = nonblocking(AF_UNIX), y = nonblocking(AF_UNIX), e2, e1;
    double t1, t2;
    pthread_t taker;
    pthread_create(&taker, NULL, takes_all_later, full);
    e1 = start(x, &p, &t1);
    e2 = start(y, &p, &t2);
    snprintf(detail, sizeof(detail), "first %d in %.3f s, with a full queue %d in %.3f s", e1, t1, e2, t2);
    row("a unix socket is connected when connect returns", !e1 && t1 < 0.2 && !e2 && t2 > 0.1, detail);
    pthread_join(taker, NULL);
    pthread_join(helper, NULL);
    close(l), close(x), close(y);
    int z = nonblocking(AF_UNIX), nobody = start(z, &p, NULL), gone;
    unlink(un.sun_path);
    gone = start(z, &p, NULL);
    snprintf(detail, sizeof(detail), "nobody listens any more %d, no such file %d", nobody, gone);
    row("a unix socket is refused when connect returns", nobody == ECONNREFUSED && gone == ENOENT, detail);
    close(z), close(d), close(filler);
}

/* hundreds of short ones: refused, standing, never answered, each with all three filters and a source: all gone afterwards */
static void many(void)
{
    char detail[260];
    struct place dead, good, none;
    int filler, d = deaf(AF_INET, &dead, &filler), g = listener(AF_INET, 128, &good), before = descriptors(), top = 0, later[3] = { d, 3000, 0 };
    pthread_t helper;
    pthread_create(&helper, NULL, takes_all_later, later);
    close(listener(AF_INET, 1, &none));
    for (int i = 0; i < 300; i++) {
        double took;
        int s = nonblocking(AF_INET), e = start(s, i % 3 == 0 ? &dead : i % 3 == 1 ? &good : &none, &took);
        if (e != EINPROGRESS || took > 0.2)
            break;
        await(s, (enum way)(i % WAYS), 0.004);
        close(s);
        if (i % 3 == 1)
            close(accept(g, NULL, NULL));
        top += e == EINPROGRESS;
    }
    pause_ms(50);
    int last = socket(AF_INET, SOCK_STREAM, 0);
    snprintf(detail, sizeof(detail), "%d connections, sockets %d then %d, the next descriptor is number %d", top, before, descriptors() - 1, last);
    row("300 connections, one after the other: none stays", top == 300 && descriptors() - 1 == before && last < 120, detail);
    pthread_join(helper, NULL);
    close(last), close(d), close(g), close(filler);
}

/* a fork while the connection is on its way: the parent's event still comes, and a child that keeps the socket sees the same
 * connection. (A child that closes its copy first takes the parent's registration away: another fault, older than D389.) */
static void forked(void)
{
    char detail[260];
    struct place dead;
    int filler, d = deaf(AF_INET, &dead, &filler), later[3] = { d, 300, 0 }, kq = kqueue();
    pthread_t helper;
    pthread_create(&helper, NULL, takes_all_later, later);
    int s = nonblocking(AF_INET), first = start(s, &dead, NULL);
    struct kevent k;
    EV_SET(&k, s, EVFILT_WRITE, EV_ADD, 0, 0, NULL);
    kevent(kq, &k, 1, NULL, 0, NULL);
    double from = now();
    pid_t goes = fork();
    if (!goes) {
#ifdef CHILD_CLOSES
        close(s);
#endif
        _exit(0);
    }
    pid_t stays = fork();
    if (!stays) {
        struct pollfd w = { .fd = s, .events = POLLOUT };
        int again = connect(s, (struct sockaddr *)&dead.at, dead.size) ? errno : 0;
        _exit(again == EALREADY && poll(&w, 1, 5000) == 1 && !(w.revents & (POLLHUP | POLLERR)) && !so_error(s) && write(s, "c", 1) == 1 ? 0 : 1);
    }
    int one = -1, two = -1;
    waitpid(goes, &one, 0);
    int n = kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 4, 0 });
    double after = now() - from;
    waitpid(stays, &two, 0);
    int err = so_error(s);
    snprintf(detail, sizeof(detail), "errno %d, children ended %x and %x, event %d after %.3f s flags %x, SO_ERROR %d, write %zd", first, one, two, n, after, k.flags, err, write(s, "p", 1));
    row("a fork while it is on its way", first == EINPROGRESS && !one && !two && n == 1 && !(k.flags & EV_EOF) && !err, detail);
    pthread_join(helper, NULL);
    close(s), close(kq), close(d), close(filler);
}

struct churn { int kq, socket; volatile bool stop; };
static void *changes(void *arg)
{
    struct churn *c = arg;
    struct kevent k;
    while (!c->stop) {
        EV_SET(&k, c->socket, EVFILT_READ, EV_ADD, 0, 0, NULL);
        kevent(c->kq, &k, 1, NULL, 0, NULL);
        EV_SET(&k, c->socket, EVFILT_READ, EV_DELETE, 0, 0, NULL);
        kevent(c->kq, &k, 1, NULL, 0, NULL);
    }
    return NULL;
}

/* children of a program whose other thread changes registrations all the time: a lock that thread holds at the fork is never given
 * back in the child, so connect(), shutdown() and close() there must not wait for it. (close() did until D390: fork_kqueue.c.) */
static void forked_while_busy(void)
{
    char detail[260];
    struct place good;
    struct kevent k;
    int g = listener(AF_INET, 128, &good), kq = kqueue(), s = nonblocking(AF_INET), hang = 0, bad = 0, why = 0;
    start(s, &good, NULL);
    EV_SET(&k, s, FILTER_SOCK, EV_ADD | EV_CLEAR, SOCK_MASK, 0, NULL);
    kevent(kq, &k, 1, NULL, 0, NULL);
    struct churn c = { kq, s, false };
    pthread_t thread;
    pthread_create(&thread, NULL, changes, &c);
    for (int i = 0; i < 30 && hang < 3; i++) {
        pid_t child = fork();
        if (!child) {
            int t = nonblocking(AF_INET), e = start(t, &good, NULL);
            struct pollfd w = { .fd = t, .events = POLLOUT };
            poll(&w, 1, 1000);
            if (e && e != EINPROGRESS)
                _exit(e);
            _exit(shutdown(t, SHUT_WR) ? 100 + errno : close(t) || close(s) ? 200 : 0);
        }
        int status = -1;
        double from = now();
        while (waitpid(child, &status, WNOHANG) == 0 && now() - from < 2)
            pause_ms(2);
        if (status == -1) {
            hang++;
            kill(child, SIGKILL);
            waitpid(child, &status, 0);
        } else if (status)
            bad++, why = status;
    }
    c.stop = true;
    pthread_join(thread, NULL);
    snprintf(detail, sizeof(detail), "children that never ended %d, that failed %d (wait status %x)", hang, bad, why);
    row("30 forks beside a thread that changes registrations", !hang && !bad, detail);
    close(s), close(kq), close(g);
}

/* the same socket once more after a refusal: XNU's tcp_usr_connect() gives the error that is still pending, and clears it */
static void refused_and_again(void)
{
    char detail[260];
    struct place none;
    int gone = listener(AF_INET, 1, &none);
    close(gone);
    int s = nonblocking(AF_INET), first = start(s, &none, NULL), without = first == EINPROGRESS ? start(s, &none, NULL) : first;
    int t = nonblocking(AF_INET), e = start(t, &none, NULL);
    struct seen q = await(t, KQ_WRITE, 1);
    int again = start(t, &none, NULL), err = so_error(t);
    snprintf(detail, sizeof(detail), "no event before it: %d then %d; an event told %d, connect again %d, SO_ERROR %d", first, without, (int)q.fflags, again, err);
    row("connect again after a refusal", (without == ECONNREFUSED || without == EALREADY) && e == EINPROGRESS && q.fflags == ECONNREFUSED && again == ECONNREFUSED && !err, detail);
    close(s), close(t);
}

/* a datagram socket that is watched: what it sends is no news, so the queue stays quiet */
static void datagrams_wake_nobody(void)
{
    char detail[260], byte = 'd';
    struct place to = loopback(AF_INET, 0);
    int r = socket(AF_INET, SOCK_DGRAM, 0), s = socket(AF_INET, SOCK_DGRAM, 0), kq = kqueue(), sent = 0, wakes = 0;
    bind(r, (struct sockaddr *)&to.at, to.size), getsockname(r, (struct sockaddr *)&to.at, &to.size);
    struct kevent k;
    EV_SET(&k, s, FILTER_SOCK, EV_ADD | EV_CLEAR, SOCK_MASK, 0, NULL);
    int added = kevent(kq, &k, 1, NULL, 0, NULL);
    connect(s, (struct sockaddr *)&to.at, to.size);
    int told = kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 0, 200000000 });
    unsigned notes = told == 1 ? k.fflags : 0;
    while (kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 0, 20000000 }) == 1)
        ;
    for (int i = 0; i < 100; i++) {
        struct pollfd w = { .fd = kq, .events = POLLIN };
        sent += send(s, &byte, 1, 0) == 1;
        recv(r, &byte, 1, 0);
        wakes += poll(&w, 1, 1) == 1;
    }
    snprintf(detail, sizeof(detail), "added %d, connect told %x, sent %d, the queue had something to say %d times", added, notes, sent, wakes);
    row("a watched datagram socket sends without waking the queue", !added && (notes & CONNECTED) && sent == 100 && !wakes, detail);
    close(r), close(s), close(kq);
}

/* the other side ends its half, then resets, and the program writes before it looks: the write says EPIPE, the reset stays to be told */
static void end_then_reset(void)
{
    char detail[260], byte = 'e';
    struct place good;
    struct kevent k;
    int g = listener(AF_INET, 8, &good), s = nonblocking(AF_INET), kq = kqueue();
    start(s, &good, NULL);
    int a = accept(g, NULL, NULL);
    EV_SET(&k, s, FILTER_SOCK, EV_ADD | EV_CLEAR, SOCK_MASK, 0, NULL);
    kevent(kq, &k, 1, NULL, 0, NULL);
    kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 1, 0 });
    shutdown(a, SHUT_WR);
    int ended = kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 1, 0 }) == 1 && (k.fflags & READCLOSED);
    setsockopt(a, SOL_SOCKET, SO_LINGER, &(struct linger){ 1, 0 }, sizeof(struct linger));
    close(a);
    pause_ms(50);
    int wrote = write(s, &byte, 1) < 0 ? errno : 0, told = 0;
    while (kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 0, 200000000 }) == 1)
        told |= (int)(k.fflags & CONNRESET);
    int err = so_error(s), then = so_error(s);
    snprintf(detail, sizeof(detail), "told of the end %d, write %d, told of the reset %d, SO_ERROR %d then %d", ended, wrote, told, err, then);
    row("an end, then a reset, and a write before the event", ended && wrote == EPIPE && told && err == ECONNRESET && !then, detail);
    close(s), close(kq), close(g);
}

/* our own end of the sending half is told to who watches; and without any queue, a reset that comes after the other side's end is read after the last byte */
static void halves(void)
{
    char detail[260], b[8];
    struct place good;
    struct kevent k;
    int g = listener(AF_INET, 8, &good), s = nonblocking(AF_INET), kq = kqueue(), closed = 0;
    start(s, &good, NULL);
    int a = accept(g, NULL, NULL);
    EV_SET(&k, s, FILTER_SOCK, EV_ADD | EV_CLEAR, SOCK_MASK, 0, NULL);
    kevent(kq, &k, 1, NULL, 0, NULL);
    kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 1, 0 });
    shutdown(s, SHUT_WR);
    while (kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 0, 200000000 }) == 1)
        closed |= (k.fflags & WRITECLOSED) != 0;
    /* a unix socket, for which Linux wakes nobody at the end that shuts down: only our own shutdown() tells its watcher */
    int u[2], unix_closed = 0;
    socketpair(AF_UNIX, SOCK_STREAM, 0, u);
    EV_SET(&k, u[0], FILTER_SOCK, EV_ADD | EV_CLEAR, READCLOSED | WRITECLOSED, 0, NULL);
    kevent(kq, &k, 1, NULL, 0, NULL);
    while (kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 0, 100000000 }) == 1);
    shutdown(u[0], SHUT_WR);
    while (kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 0, 200000000 }) == 1)
        unix_closed |= k.ident == (uintptr_t)u[0] && (k.fflags & WRITECLOSED) != 0;
    snprintf(detail, sizeof(detail), "told: TCP %d, unix %d", closed, unix_closed);
    row("shutdown for sending is told", closed && unix_closed, detail);
    close(a), close(s), close(u[0]), close(u[1]), close(kq);
    int t = socket(AF_INET, SOCK_STREAM, 0);
    start(t, &good, NULL);
    a = accept(g, NULL, NULL);
    write(a, "abc", 3), shutdown(a, SHUT_WR), pause_ms(20);
    setsockopt(a, SOL_SOCKET, SO_LINGER, &(struct linger){ 1, 0 }, sizeof(struct linger));
    close(a), pause_ms(50);
    int first = (int)recv(t, b, 3, 0), second = (int)recv(t, b, 3, 0), why = second < 0 ? errno : 0, third = (int)recv(t, b, 3, 0);
    snprintf(detail, sizeof(detail), "recv %d, then %d with errno %d, then %d", first, second, why, third);
    row("a blocking socket: three bytes, an end, a reset", first == 3 && second < 0 && why == ECONNRESET && third == 0, detail);
    close(t), close(g);
}

/* many watched at once, all reset by the other side: each is told */
static void many_reset(void)
{
    enum { N = 150 };
    char detail[260];
    struct place good;
    struct kevent k;
    int g = listener(AF_INET, 128, &good), kq = kqueue(), s[N], a[N], stand = 0, reset = 0, wrong = 0;
    for (int i = 0; i < N; i++) {
        s[i] = nonblocking(AF_INET), start(s[i], &good, NULL), a[i] = accept(g, NULL, NULL);
        EV_SET(&k, s[i], FILTER_SOCK, EV_ADD | EV_CLEAR, SOCK_MASK, 0, NULL);
        kevent(kq, &k, 1, NULL, 0, NULL);
    }
    while (kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 0, 100000000 }) == 1)
        stand += (k.fflags & CONNECTED) != 0;
    for (int i = 0; i < N; i++) {
        setsockopt(a[i], SOL_SOCKET, SO_LINGER, &(struct linger){ 1, 0 }, sizeof(struct linger));
        close(a[i]);
        char byte;
        wrong += !(recv(s[i], &byte, 1, 0) < 0 && errno == ECONNRESET); /* the program takes the error before the event */
    }
    while (kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 0, 100000000 }) == 1)
        reset += (k.fflags & CONNRESET) != 0;
    snprintf(detail, sizeof(detail), "told that they stand %d, that they were reset %d, of %d; reads without the error %d", stand, reset, N, wrong);
    row("150 watched connections, all reset", stand == N && reset == N && !wrong, detail);
    for (int i = 0; i < N; i++)
        close(s[i]);
    close(kq), close(g);
}

/* as a program does it that never asks for an event: it connects, and writes until that goes through */
static void writes_at_once(void)
{
    char detail[260], got[2] = { 0 };
    struct place good, none;
    int g = listener(AF_INET, 8, &good), s = nonblocking(AF_INET), e = start(s, &good, NULL), r, tries = 0, last = 0;
    double from = now();
    while ((r = (int)write(s, "w", 1)) < 0 && ((last = errno) == ENOTCONN || last == EAGAIN) && now() - from < 2)
        tries++;
    int a = accept(g, NULL, NULL);
    read(a, got, 1);
    /* and one that nobody listens for: the write says so, once */
    int gone = listener(AF_INET, 1, &none);
    close(gone);
    int t = nonblocking(AF_INET), f = start(t, &none, NULL), w = -1;
    from = now();
    while (write(t, "w", 1) < 0 && ((w = errno) == ENOTCONN || w == EAGAIN) && now() - from < 2)
        ;
    snprintf(detail, sizeof(detail), "connect %d, write %d after %d tries (last errno %d), received %c; refused: connect %d, write errno %d", e, r, tries, last, got[0] ? got[0] : '-', f, w);
    row("written at once, without waiting for an event", (e == EINPROGRESS || !e) && r == 1 && got[0] == 'w' && (f == EINPROGRESS || f == ECONNREFUSED) && (w == ECONNREFUSED || w == EPIPE), detail);
    close(s), close(a), close(g), close(t);
}

static void with_connectx(void)
{
    char detail[260];
    struct place dead, good;
    int filler, d = deaf(AF_INET, &dead, &filler), g = listener(AF_INET, 8, &good), later[3] = { d, 900, 0 };
    pthread_t helper;
    pthread_create(&helper, NULL, takes_all_later, later);
    int s = nonblocking(AF_INET), t = nonblocking(AF_INET);
    sae_connid_t id = 0, id2 = 0;
    sa_endpoints_t to = { .sae_dstaddr = (struct sockaddr *)&dead.at, .sae_dstaddrlen = dead.size };
    double from = now();
    int e = connectx(s, &to, SAE_ASSOCID_ANY, 0, NULL, 0, NULL, &id) ? errno : 0;
    double took = now() - from;
    to.sae_dstaddr = (struct sockaddr *)&good.at;
    int f = connectx(t, &to, SAE_ASSOCID_ANY, 0, NULL, 0, NULL, &id2) ? errno : 0;
    struct seen q = await(t, SOURCE_SOCK, 1);
    snprintf(detail, sizeof(detail), "dead: errno %d in %.3f s, id %u; good: errno %d, event after %.3f s fflags %x", e, took, id, f, q.after, q.fflags);
    row("connectx, a dead address and a good one", e == EINPROGRESS && took < 0.2 && id && (f == EINPROGRESS || !f) && q.after >= 0 && (q.fflags & CONNECTED), detail);
    close(s), close(t);
    pthread_join(helper, NULL);
    close(d), close(g), close(filler);
}

int main(void)
{
    signal(SIGPIPE, SIG_IGN);
    double t = now();
    await(0, SOURCE_WRITE, 0.01); /* libdispatch's own descriptors are there from now on */
    in_progress(AF_INET);
    in_progress(AF_INET6);
    late();
    refused();
    before_and_reset();
    one_queue();
    with_connectx();
    forked();
    forked_while_busy();
    refused_and_again();
    datagrams_wake_nobody();
    end_then_reset();
    halves();
    many_reset();
    writes_at_once();
    many();
    unchanged();
    printf("VERDICT %s in %.1f s\n", failed ? "FAIL" : "PASS", now() - t);
    return failed != 0;
}
