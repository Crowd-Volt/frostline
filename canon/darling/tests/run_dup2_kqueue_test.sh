#!/usr/bin/env bash
# D322: dup2() onto a descriptor drops the replaced file's kqueue registrations, as close() does; and on arm64 (dup3
# only) dup2(fd, fd) returns fd when it is open and EBADF when it is not. The tree's dup2.c is compiled for arm64's
# syscall table with linux_syscall() making the matching host call. Two probes:
# - unit: dup2.c with counting kqueue_closed_fd()/kqueue_dup() stand-ins;
# - libkqueue: dup2.c with the tree's libkqueue (common/ and the Linux filters, DARLING mode) built for the host with a
#   stand-in <sys/event.h> holding Darwin's numbers; EVFILT_MACHPORT and EVFILT_PROC (darlingserver channels) are left
#   unimplemented. The fds, the knotes' private dups and the epoll sets are real.
set -euo pipefail
here=$(dirname "$(realpath "$0")")
darling=$(realpath "${1:?usage: run_dup2_kqueue_test.sh DARLING_TREE}")
src=$darling/src/external/libkqueue
emu=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/include
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
case "$(uname -m)" in
    x86_64|aarch64) ;;
    *) echo "dup2 probe needs a 64-bit x86 or ARM host" >&2; exit 2 ;;
esac
# dup2.c is compiled as for arm64 (the dup3-only path) on any host: the tree's arm64 syscall table stands in for its
# linux.h (which would pick the host's table first), and linux_syscall() makes the matching host call.
arm64=(-D__arm64__ -D_ASM_GENERAL_UNISTD_H -include "$emu/linux_premigration/linux-syscalls/linux-arm64.h")
mkdir -p "$tmp/inc/sys" "$tmp/inc/mach" "$tmp/inc/darling" "$tmp/inc/os"
ln -s "$emu" "$tmp/inc/darling/emulation"
cat > "$tmp/inc/pre.h" <<'STUB'
/* glibc's timer_t is a pointer; libkqueue's private.h declares its own int timer_t in DARLING mode. */
#include <sys/types.h>
#include <time.h>
#include <signal.h>
#define timer_t kq_timer_t
STUB
cat > "$tmp/inc/sys/event.h" <<'STUB'
/* Host stand-in for Darwin's <sys/event.h>: the structs and the numbers libkqueue uses. */
#pragma once
#include <stdint.h>
struct kevent { uintptr_t ident; int16_t filter; uint16_t flags; uint32_t fflags; intptr_t data; void *udata; };
struct kevent64_s { uint64_t ident; int16_t filter; uint16_t flags; uint32_t fflags; int64_t data; uint64_t udata; uint64_t ext[2]; };
#define EVFILT_READ (-1)
#define EVFILT_WRITE (-2)
#define EVFILT_AIO (-3)
#define EVFILT_VNODE (-4)
#define EVFILT_PROC (-5)
#define EVFILT_SIGNAL (-6)
#define EVFILT_TIMER (-7)
#define EVFILT_MACHPORT (-8)
#define EVFILT_FS (-9)
#define EVFILT_USER (-10)
#define EVFILT_VM (-12)
#define EVFILT_SOCK (-13)
#define EVFILT_MEMORYSTATUS (-14)
#define EVFILT_EXCEPT (-15)
#define EVFILT_SYSCOUNT 17
#define EV_ADD 0x0001
#define EV_DELETE 0x0002
#define EV_ENABLE 0x0004
#define EV_DISABLE 0x0008
#define EV_ONESHOT 0x0010
#define EV_CLEAR 0x0020
#define EV_RECEIPT 0x0040
#define EV_DISPATCH 0x0080
#define EV_UDATA_SPECIFIC 0x0100
#define EV_DISPATCH2 (EV_DISPATCH | EV_UDATA_SPECIFIC)
#define EV_VANISHED 0x0200
#define EV_ERROR 0x4000
#define EV_EOF 0x8000
#define NOTE_TRIGGER 0x01000000
#define NOTE_FFNOP 0x00000000
#define NOTE_FFAND 0x40000000
#define NOTE_FFOR 0x80000000
#define NOTE_FFCOPY 0xc0000000
#define NOTE_FFCTRLMASK 0xc0000000
#define NOTE_FFLAGSMASK 0x00ffffff
#define NOTE_DELETE 0x1
#define NOTE_WRITE 0x2
#define NOTE_EXTEND 0x4
#define NOTE_ATTRIB 0x8
#define NOTE_LINK 0x10
#define NOTE_RENAME 0x20
#define NOTE_TRUNCATE 0x1000
#define NOTE_EXIT 0x80000000
#define NOTE_FORK 0x40000000
#define NOTE_EXEC 0x20000000
#define NOTE_TRACK 0x00000001
#define NOTE_TRACKERR 0x00000002
#define NOTE_PASSINGFD 0x00000004
#define NOTE_SECONDS 0x1
#define NOTE_USECONDS 0x2
#define NOTE_NSECONDS 0x4
#define NOTE_ABSOLUTE 0x8
#define NOTE_MACH_CONTINUOUS_TIME 0x80
#define NOTE_MACHTIME 0x100
#define KEVENT_FLAG_IMMEDIATE 0x1
#define KEVENT_FLAG_ERROR_EVENTS 0x2
#define VQ_MOUNT 0x8
STUB
cat > "$tmp/inc/mach/mach_time.h" <<'STUB'
#pragma once
#include <stdint.h>
typedef struct { uint32_t numer, denom; } mach_timebase_info_data_t;
#define KERN_SUCCESS 0
static inline int mach_timebase_info(mach_timebase_info_data_t *t) { t->numer = t->denom = 1; return KERN_SUCCESS; }
uint64_t mach_absolute_time(void);
uint64_t mach_continuous_time(void);
STUB
cat > "$tmp/host.c" <<'STUB'
/* What libsystem_kernel and the darlingserver filters give libkqueue in a guest, done with host calls. */
#include "private.h"
#include <sys/syscall.h>
const struct filter evfilt_machport = { 0 };
const struct filter evfilt_proc = { 0 };
int darling_kqueue_arena_full(void) { return 0; }
int __close_for_kqueue(int fd) { return close(fd); }
int _dup_4libkqueue(int fd) { int r = dup(fd); return r < 0 ? -errno : r; }
#undef syscall /* platform.h: the emulation's, which is this one */
extern long syscall(long nr, ...);
int __linux_syscall(int nr, long a1, long a2, long a3, long a4, long a5, long a6)
{
    long r = syscall(nr, a1, a2, a3, a4, a5, a6);
    return r < 0 ? -errno : r;
}
int kevent64(int kq, const struct kevent64_s *ch, int nch, struct kevent64_s *ev, int nev, unsigned int flags,
    const struct timespec *ts)
{
    return kevent64_impl(kq, ch, nch, ev, nev, flags, ts);
}
long long __fl_ts_n = 1;
int __fl_ts_live = 0;
unsigned long long __fl_ts_rel_ns(unsigned long long ns) { return ns; }
unsigned long long __fl_ts_app_now(void) { return 0; }
unsigned long long __fl_ts_slice(unsigned long long d, int *last) { *last = 1; return d; }
uint64_t mach_absolute_time(void) { return 0; }
uint64_t mach_continuous_time(void) { return 0; }
STUB

: > "$tmp/inc/os/tsd.h"
cat > "$tmp/sys.c" <<'STUB'
/* What dup2.c links against in libsystem_kernel, done with host calls. linux_syscall() gets arm64's numbers. */
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/syscall.h>
#include <unistd.h>
long linux_syscall(long a1, long a2, long a3, long a4, long a5, long a6, int nr)
{
    long r;
    switch (nr) {
        case 23: r = syscall(SYS_dup, a1); break;
        case 24: r = syscall(SYS_dup3, a1, a2, a3); break;
        case 25: r = syscall(SYS_fcntl, a1, a2, a3); break;
        default: fprintf(stderr, "unexpected arm64 syscall %d\n", nr); abort();
    }
    return r < 0 ? -errno : r;
}
int errno_linux_to_bsd(int err) { return err; }
int guard_table_check(int fd, int flags) { return 0; }
void __simple_kprintf(const char *format, ...) { }
void __simple_abort(void) { abort(); }
int *__error(void) { return &errno; }
STUB
cat > "$tmp/unit.c" <<'PROBE'
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <unistd.h>
long sys_dup2(int fd_from, int fd_to);

static int closed_calls, closed_fd, dup_calls;
void kqueue_closed_fd(int fd) { closed_calls++; closed_fd = fd; errno = ENOENT; }
void kqueue_dup(int oldfd, int newfd) { dup_calls++; }

static int failures;
static const char *current;
#define CHECK(c) do { if (!(c)) { printf("FAIL unit, %s: %s\n", current, #c); failures++; } } while (0)

int main(void)
{
    int a[2], b[2];
    if (pipe(a) || pipe(b))
        return 2;

    current = "dup2 onto an open descriptor";
    closed_calls = dup_calls = 0;
    errno = ERANGE;
    CHECK(sys_dup2(a[0], b[0]) == b[0]);
    CHECK(closed_calls == 1 && closed_fd == b[0]);
    CHECK(dup_calls == 1);
    CHECK(errno == ERANGE);

    current = "a failed dup2 leaves the registrations";
    closed_calls = dup_calls = 0;
    CHECK(sys_dup2(1000, b[1]) == -EBADF);
    CHECK(closed_calls == 0 && dup_calls == 0);
    CHECK(fcntl(b[1], F_GETFD) >= 0);

    current = "dup2(fd, fd) on an open descriptor";
    closed_calls = dup_calls = 0;
    CHECK(fcntl(a[1], F_SETFD, FD_CLOEXEC) == 0);
    CHECK(sys_dup2(a[1], a[1]) == a[1]);
    CHECK(fcntl(a[1], F_GETFD) == FD_CLOEXEC);
    CHECK(closed_calls == 0 && dup_calls == 0);

    current = "dup2(fd, fd) on a closed descriptor";
    CHECK(sys_dup2(1001, 1001) == -EBADF);
    CHECK(closed_calls == 0 && dup_calls == 0);

    printf(failures ? "FAILED unit\n" : "PASS dup2 tells libkqueue about the replaced descriptor; dup2(fd, fd) checks fd\n");
    return failures != 0;
}
PROBE
cat > "$tmp/probe.c" <<'PROBE'
#include <dirent.h>
#include <errno.h>
#include <signal.h>
#include <sys/wait.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <unistd.h>

int kqueue_impl(void);
int kevent64_impl(int kq, const struct kevent64_s *ch, int nch, struct kevent64_s *ev, int nev, unsigned int flags,
    const struct timespec *ts);
long sys_dup2(int fd_from, int fd_to);
long dup2_internal(int fd_from, int fd_to) __attribute__((weak));
void __darling_kqueue_register_listen(int fd);
_Bool __darling_kqueue_get_listen_status(int fd);

static int failures;
static const char *current;
#define CHECK(c) do { if (!(c)) { printf("FAIL libkqueue, %s: %s\n", current, #c); failures++; } } while (0)

static int open_fds(void)
{
    int n = 0;
    DIR *d = opendir("/proc/self/fd");
    while (readdir(d) != NULL)
        n++;
    closedir(d);
    return n;
}

static int change(int kq, int fd, uint16_t flags)
{
    struct kevent64_s ch = { .ident = (uint64_t)fd, .filter = EVFILT_READ, .flags = flags };
    return kevent64_impl(kq, &ch, 1, NULL, 0, 0, NULL);
}

static int wait_read(int kq, struct kevent64_s *out)
{
    struct timespec ts = { 0, 100 * 1000 * 1000 };
    memset(out, 0, sizeof(*out));
    return kevent64_impl(kq, NULL, 0, out, 1, 0, &ts);
}

/* D447: whatever a watch asks for, its number counts as watched, and so does one above the 65,536 that are kept as bits. (A
 * socket's own watch: kqueue_close_unwatched.c, in the guest.) AT: the number, 0 for any */
static void each_kind_ends(int kq, int other, int at)
{
    static const struct { const char *low, *high; int16_t filter; uint32_t fflags; } kinds[] = {
        { "a watch for reading", "a watch for reading, a number above the bits", EVFILT_READ, 0 },
        { "a watch for writing", "a watch for writing, a number above the bits", EVFILT_WRITE, 0 },
        { "a watch of a file", "a watch of a file, a number above the bits", EVFILT_VNODE, NOTE_WRITE } };
    for (unsigned i = 0; i < sizeof(kinds) / sizeof(kinds[0]); i++) {
        char file[] = "/tmp/dup2-kqueue.XXXXXX";
        int pair[2] = { -1, -1 };
        current = at ? kinds[i].high : kinds[i].low;
        if (kinds[i].filter == EVFILT_VNODE) {
            pair[0] = mkstemp(file);
            unlink(file);
        } else if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair))
            pair[0] = -1;
        int m = at ? dup2(pair[0], at) : dup(pair[0]);
        CHECK(m >= 0);
        struct kevent64_s ch = { .ident = (uint64_t)m, .filter = kinds[i].filter, .flags = EV_ADD | EV_CLEAR, .fflags = kinds[i].fflags };
        CHECK(kevent64_impl(kq, &ch, 1, NULL, 0, 0, NULL) == 0);
        CHECK(sys_dup2(other, m) == m);
        ch.flags = EV_DELETE;
        errno = 0;
        CHECK(kevent64_impl(kq, &ch, 1, NULL, 0, 0, NULL) == -1 && errno == ENOENT);   /* it went with its file */
        close(m);
        close(pair[0]);
        close(pair[1]);
    }
}

int main(void)
{
    int a[2], b[2];
    struct kevent64_s out;
    char c;
    alarm(10);
    int kq = kqueue_impl();
    if (kq < 0 || pipe(a) || pipe(b))
        return 2;
    int n = a[0];
    int a_reader = dup(a[0]);   /* keeps the first pipe readable after n is replaced, so the write below is no SIGPIPE */
    if (a_reader < 0)
        return 2;

    current = "register the first file";
    CHECK(change(kq, n, EV_ADD) == 0);
    int before = open_fds();

    current = "dup2 replaces the number";
    CHECK(sys_dup2(b[0], n) == n);
    CHECK(open_fds() == before - 1);   /* the old file's knote dup is closed with its knote */

    current = "a registration on the number watches the new file";
    CHECK(change(kq, n, EV_ADD) == 0);
    CHECK(write(b[1], "b", 1) == 1);
    CHECK(wait_read(kq, &out) == 1 && out.ident == (uint64_t)n && out.data == 1);
    CHECK(read(n, &c, 1) == 1 && c == 'b');

    current = "the old file's data is not reported on the number";
    CHECK(write(a[1], "a", 1) == 1);
    CHECK(wait_read(kq, &out) == 0);
    CHECK(read(a_reader, &c, 1) == 1 && c == 'a');

    each_kind_ends(kq, b[0], 0);
    struct rlimit files;
    if (getrlimit(RLIMIT_NOFILE, &files) == 0 && files.rlim_max > 70000) {
        files.rlim_cur = files.rlim_cur > 70001 ? files.rlim_cur : 70001;
        CHECK(setrlimit(RLIMIT_NOFILE, &files) == 0);
        each_kind_ends(kq, b[0], 70000);
    } else
        printf("SKIP a number above 65,536: this account may not have one\n");

    current = "a listener that nobody watched: its number is no listener any more";
    int heard = dup(a_reader);
    __darling_kqueue_register_listen(heard);
    CHECK(__darling_kqueue_get_listen_status(heard));
    CHECK(sys_dup2(b[0], heard) == heard);
    CHECK(!__darling_kqueue_get_listen_status(heard));

    /* posix_spawn's child: libkqueue is not fork-aware, so a delete there would go through the epoll set it shares
       with the parent and silently end the parent's registration on that number. */
    current = "a forked child's dup2_internal leaves the parent's registration";
    CHECK(dup2_internal != NULL);
    if (dup2_internal != NULL) {
        int c2[2], d[2];
        CHECK(pipe(c2) == 0 && pipe(d) == 0);
        int m = c2[0];
        CHECK(change(kq, m, EV_ADD) == 0);
        pid_t pid = fork();
        if (pid == 0)
            _exit(dup2_internal(d[0], m) == m ? 0 : 1);
        int st = -1;
        CHECK(waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == 0);
        CHECK(write(c2[1], "c", 1) == 1);
        CHECK(wait_read(kq, &out) == 1 && out.ident == (uint64_t)m && out.data == 1);
    }

    printf(failures ? "FAILED libkqueue\n" : "PASS a dup2-replaced descriptor's knotes go with its file\n");
    return failures != 0;
}
PROBE
flags=(-std=gnu11 -O1 -w -include "$tmp/inc/pre.h" -DDARLING=1 -D_GNU_SOURCE -DNDEBUG
    -DHAVE_SYS_EVENTFD_H=1 -DHAVE_SYS_TIMERFD_H=1 -DHAVE_SYS_SIGNALFD_H=1
    -I"$tmp/inc" -I"$src/include" -I"$src/src/common")
objs=()
for f in common/filter.c common/knote.c common/map.c common/kevent.c common/kqueue.c linux/platform.c linux/read.c \
        linux/write.c linux/sock.c linux/user.c linux/timer.c linux/signal.c linux/vnode.c linux/fs.c darling/listenregistry.c; do
    o=$tmp/$(echo "$f" | tr / _).o
    ${CC:-cc} "${flags[@]}" -c -o "$o" "$src/src/$f"
    objs+=("$o")
done
${CC:-cc} "${flags[@]}" -c -o "$tmp/host.o" "$tmp/host.c"
strict=(-std=gnu11 -O1 -Wall -Wextra -Werror -Wno-unused-parameter)
${CC:-cc} "${strict[@]}" -Wno-attributes "${arm64[@]}" -I"$tmp/inc" -c -o "$tmp/dup2.o" \
    "$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/unistd/dup2.c"
${CC:-cc} "${strict[@]}" -c -o "$tmp/sys.o" "$tmp/sys.c"
${CC:-cc} "${strict[@]}" -c -o "$tmp/sockets.o" "$here/socket_state_standins.c"
${CC:-cc} "${strict[@]}" -o "$tmp/unit" "$tmp/unit.c" "$tmp/dup2.o" "$tmp/sockets.o" "$tmp/sys.o"
${CC:-cc} "${strict[@]}" -I"$tmp/inc" -o "$tmp/probe" "$tmp/probe.c" "$tmp/dup2.o" "$tmp/sockets.o" "$tmp/sys.o" "$tmp/host.o" "${objs[@]}" \
    -lpthread
rc=0
"$tmp/unit" || rc=1
"$tmp/probe" || rc=1
exit $rc
