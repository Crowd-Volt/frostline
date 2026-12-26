#!/usr/bin/env bash
# D288: EVFILT_VNODE NOTE_WRITE on a directory fires when an entry is added, removed or renamed, survives the directory being
# listed, and ignores a child's own data changing. The real vnode.c is compiled from the tree with a minimal knote/filter
# environment; the watch is a real inotify instance and the directory a real one. The NOTE_* values are Darwin's
# <sys/event.h> numbers.
set -euo pipefail
darling=$(realpath "${1:?usage: run_libkqueue_dirwatch_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
cp "$darling/src/external/libkqueue/src/linux/vnode.c" "$tmp/vnode.c"
cat > "$tmp/private.h" <<'STUB'
#include <errno.h>
#include <limits.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/inotify.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#define UNUSED __attribute__((unused))
#define dbg_puts(...) ((void)0)
#define dbg_printf(...) ((void)0)
#define dbg_perror(...) ((void)0)
#define EVFILT_VNODE (-4)
#define EVFILT_DROP 100
#define EVFILT_DROP_POSTPROCESS 101
#define EV_ONESHOT 0x10
/* <sys/event.h> of macOS */
#define NOTE_DELETE 0x1
#define NOTE_WRITE 0x2
#define NOTE_EXTEND 0x4
#define NOTE_ATTRIB 0x8
#define NOTE_LINK 0x10
#define NOTE_RENAME 0x20

struct kevent_internal_s { uint64_t ident; int16_t filter; uint16_t flags; uint32_t fflags; int64_t data; uint64_t udata; uint64_t ext[2]; };
struct kevent64_s { uint64_t ident; int16_t filter; uint16_t flags; uint32_t fflags; int64_t data; uint64_t udata; uint64_t ext[2]; };
struct knote {
    struct kevent_internal_s kev;
    int kn_flags;
    struct { struct { nlink_t nlink; off_t size; } vnode; } data;
    struct { int kn_inotifyfd; } kdata;
};
struct filter {
    short kf_id;
    int (*kf_init)(struct filter *);
    void (*kf_destroy)(struct filter *);
    int (*kf_copyout)(struct kevent64_s *, struct knote *, void *);
    int (*kf_knote_create)(struct filter *, struct knote *);
    int (*kf_knote_modify)(struct filter *, struct knote *, const struct kevent64_s *);
    int (*kf_knote_delete)(struct filter *, struct knote *);
    int (*kf_knote_enable)(struct filter *, struct knote *);
    int (*kf_knote_disable)(struct filter *, struct knote *);
    int epfd;
};
static inline int filter_epfd(struct filter *f) { return f->epfd; }
static inline void kevent_int_to_64(const struct kevent_internal_s *i, struct kevent64_s *o)
{ o->ident = i->ident; o->filter = i->filter; o->flags = i->flags; o->fflags = i->fflags; o->data = i->data; o->udata = i->udata; o->ext[0] = i->ext[0]; o->ext[1] = i->ext[1]; }
static inline int linux_fd_to_path(char *buf, size_t size, int fd)
{
    char link[64];
    snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
    ssize_t n = readlink(link, buf, size - 1);
    if (n < 0) return -1;
    buf[n] = '\0';
    return 0;
}
static inline int __close_for_kqueue(int fd) { return close(fd); }
static inline int _own_4libkqueue(int fd) { return fd; }
static inline int _owned_4libkqueue(int fd) { (void)fd; return 1; }
#define O_CLOEXEC_LINUX 02000000
STUB
cat > "$tmp/probe.c" <<'PROBE'
#include "private.h"
#include <assert.h>
#include <dirent.h>
#include <sys/wait.h>

int evfilt_vnode_copyout(struct kevent64_s *dst, struct knote *src, void *ptr);
int evfilt_vnode_knote_create(struct filter *filt, struct knote *kn);
int evfilt_vnode_knote_delete(struct filter *filt, struct knote *kn);
int evfilt_vnode_knote_enable(struct filter *filt, struct knote *kn);
int evfilt_vnode_knote_disable(struct filter *filt, struct knote *kn);

static struct filter filt;
static char dir[256];

static void touch(const char *name, const char *data)
{
    char p[512];
    snprintf(p, sizeof p, "%s/%s", dir, name);
    int fd = open(p, O_CREAT | O_WRONLY | O_APPEND, 0600);
    assert(fd >= 0);
    if (data) assert(write(fd, data, strlen(data)) > 0);
    close(fd);
}

/* wait for the knote's inotify fd on the filter's epoll set; 1 = readable */
static int readable(struct knote *kn, int ms)
{
    struct epoll_event ev;
    int n = epoll_wait(filt.epfd, &ev, 1, ms);
    assert(n >= 0);
    return n == 1 && ev.data.ptr == kn;
}

/* a kevent() that returns the event: -1 = nothing to report (no wakeup, or the event dropped), else the fflags */
static int next_event(struct knote *kn, int ms)
{
    struct kevent64_s dst;
    memset(&dst, 0, sizeof dst);
    if (!readable(kn, ms)) return -1;
    assert(evfilt_vnode_copyout(&dst, kn, NULL) == 0);
    if (dst.filter == EVFILT_DROP || dst.filter == EVFILT_DROP_POSTPROCESS) return -1;
    return (int)dst.fflags;
}

static void settle(struct knote *kn) { while (next_event(kn, 100) != -1) {} }

int main(void)
{
    char tmpl[] = "/tmp/dirwatch.XXXXXX";
    assert(mkdtemp(tmpl));
    snprintf(dir, sizeof dir, "%s", tmpl);
    filt.epfd = epoll_create1(0);
    assert(filt.epfd >= 0);

    touch("existing", "x");
    int dfd = open(dir, O_RDONLY | O_DIRECTORY);
    assert(dfd >= 0);
    struct knote kn;
    memset(&kn, 0, sizeof kn);
    kn.kev.ident = dfd;
    kn.kev.filter = EVFILT_VNODE;
    kn.kev.fflags = NOTE_WRITE;
    assert(evfilt_vnode_knote_create(&filt, &kn) == 0);

    /* an entry is added */
    touch("added", NULL);
    assert(next_event(&kn, 2000) == NOTE_WRITE);
    settle(&kn);

    /* listing the directory (any process opening and closing it) does not end the watch */
    DIR *d = opendir(dir);
    assert(d);
    while (readdir(d)) {}
    closedir(d);
    assert(next_event(&kn, 200) == -1);
    assert(!(kn.kn_flags & EV_ONESHOT));
    touch("added2", NULL);
    assert(next_event(&kn, 2000) == NOTE_WRITE);
    settle(&kn);

    /* an entry is removed, an entry is renamed */
    char a[512], b[512];
    snprintf(a, sizeof a, "%s/added", dir);
    assert(unlink(a) == 0);
    assert(next_event(&kn, 2000) == NOTE_WRITE);
    settle(&kn);
    snprintf(a, sizeof a, "%s/added2", dir);
    snprintf(b, sizeof b, "%s/renamed", dir);
    assert(rename(a, b) == 0);
    assert(next_event(&kn, 2000) == NOTE_WRITE);
    settle(&kn);

    /* a child's own data changing is not a write of the directory */
    touch("existing", "more");
    assert(next_event(&kn, 300) == -1);

    /* two events queued before the kevent() reads them: a child's data change first, an added entry second. The write must
       not be lost behind the first event */
    touch("existing", "again");
    touch("late", NULL);
    assert(next_event(&kn, 2000) == NOTE_WRITE);
    settle(&kn);

    assert(evfilt_vnode_knote_delete(&filt, &kn) == 0);
    close(dfd);

    /* a regular file keeps its behaviour: a write is NOTE_WRITE (plus NOTE_EXTEND when it grew) */
    snprintf(a, sizeof a, "%s/existing", dir);
    int ffd = open(a, O_RDONLY);
    assert(ffd >= 0);
    struct knote fk;
    memset(&fk, 0, sizeof fk);
    fk.kev.ident = ffd;
    fk.kev.filter = EVFILT_VNODE;
    fk.kev.fflags = NOTE_WRITE | NOTE_DELETE | NOTE_RENAME | NOTE_ATTRIB;
    assert(evfilt_vnode_knote_create(&filt, &fk) == 0);
    touch("existing", "grow");
    int fl = next_event(&fk, 2000);
    /* exactly what happened: the knote also asked for NOTE_DELETE, NOTE_RENAME and NOTE_ATTRIB, and a write is none of them */
    assert(fl >= 0 && (fl & NOTE_WRITE) == NOTE_WRITE && (fl & (NOTE_DELETE | NOTE_RENAME)) == 0);
    settle(&fk);
    /* another process closing the file does not end the watch (it used to: the IN_CLOSE kludge) */
    close(open(a, O_RDONLY));
    assert(next_event(&fk, 200) == -1);
    assert(!(fk.kn_flags & EV_ONESHOT));
    touch("existing", "again");
    fl = next_event(&fk, 2000);
    assert(fl >= 0 && (fl & NOTE_WRITE) == NOTE_WRITE);
    settle(&fk);
    /* a change while the knote is disabled (an EV_DISPATCH source between its event and its re-enable) is not lost */
    assert(evfilt_vnode_knote_disable(&filt, &fk) == 0);
    touch("existing", "while disabled");
    assert(next_event(&fk, 200) == -1);
    assert(evfilt_vnode_knote_enable(&filt, &fk) == 0);
    fl = next_event(&fk, 2000);
    assert(fl >= 0 && (fl & NOTE_WRITE) == NOTE_WRITE);
    assert(evfilt_vnode_knote_delete(&filt, &fk) == 0);
    close(ffd);

    puts("libkqueue_dirwatch ok");
    return 0;
}
PROBE
cflags=(-std=gnu11 -O1 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-unused-function -Wno-sign-compare -Wno-missing-field-initializers -I"$tmp")
"${CC:-cc}" "${cflags[@]}" -DNDEBUG -c "$tmp/vnode.c" -o "$tmp/vnode.o"
"${CC:-cc}" "${cflags[@]}" "$tmp/probe.c" "$tmp/vnode.o" -o "$tmp/probe"
"$tmp/probe"
echo 'PASS a directory watch reports added, removed and renamed entries and outlives a listing'
