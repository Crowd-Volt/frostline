/* fl_dir_watch.h: one inotify directory watch for the /frames file readers (lab 3 v176, design note
 * a private note section 1).
 *
 * Three readers wait on files that the CLI publishes in /frames: DisplayHost's input-plan reader (iohid_touch_injector.m),
 * the app's and every hosted process's text-command reader (text_input.m), and DisplayHost's scene followers and native
 * shot/record wake (host_scene.m). Each used to carry its own raw-syscall inotify copy with its own gaps (reviews of #1093,
 * #1094, #1098). This header is the single copy, with one set of rules:
 *
 *  - Open: Darwin open(dir), then raw Linux inotify_init1(NONBLOCK|CLOEXEC) and inotify_add_watch("/proc/self/fd/N",
 *    mask | IN_DELETE_SELF | IN_MOVE_SELF). The directory fd is closed after add_watch. Every open resolves the current path,
 *    so a replaced directory is followed. (Darling has no Darwin inotify; /proc/self/fd/N is the host inode Darwin resolved,
 *    so the guest's vchroot path is never spelled on the host side.)
 *  - Identity (v177, whole-stack review): after add_watch the directory fd's device/inode is compared with a fresh stat of the
 *    path. A directory renamed and recreated between open and add_watch leaves a watch on the old inode that reports no loss
 *    (the reviewer measured two publishes each waiting 1,001 ms); on a mismatch the watch is closed and the open retried at
 *    once (3 tries, then the unarmed backoff). Any later replace is a MOVE_SELF/DELETE_SELF on the watched inode. As a backstop
 *    the armed safety re-check (armed_ms >= 0) stats the path again and rescans on a mismatch.
 *  - Never blocks, never follows (review of the stack, 11-22): the watched paths are guest-writable (/frames, the app tmp), so the
 *    open is O_DIRECTORY | O_NOFOLLOW | O_NONBLOCK and the descriptor must fstat as a directory before any inotify call. A FIFO,
 *    device, regular file or symlink at the path fails the open at once (no blocking open, no armed watch that can never report
 *    a child name) and the reader takes the unarmed poll path with its backoff. inotify_add_watch also gets IN_ONLYDIR. The
 *    identity check uses lstat, so a symlink put in place of the directory is a mismatch, then a refused reopen.
 *  - Bounded drain (same review): one wait reads at most FL_DW_DRAIN_READS buffers before it returns a MATCH or goes back to
 *    its deadline check, so a directory whose queue never empties cannot postpone the caller's claim or its re-check.
 *    An overflow or loss seen in those reads still wins (RESCAN); events left in the queue are read by the next wait.
 *  - Wait, armed: poll the inotify fd for armed_ms (the caller's safety re-check; -1 = block). Unarmed: sleep fast_ms (the
 *    caller's old poll cadence: plans 2/8 ms, text 50 ms, scene 100 ms) and re-arm when the backoff is due (100 ms while the
 *    first 4 attempts fail, then 1 s, then 5 s). The 1 s safety interval is never used while unarmed.
 *  - Revents POLLERR/POLLNVAL/POLLHUP, or a read error other than EAGAIN: disarm and return RESCAN. The same fd is never polled
 *    again, so a dead fd cannot spin. (POLLNVAL means the number is no longer ours: it is dropped, not closed.)
 *  - Drain: IN_Q_OVERFLOW (events were dropped, a loss event maybe among them) and IN_IGNORED / IN_DELETE_SELF / IN_MOVE_SELF /
 *    IN_UNMOUNT (the watch is gone) close the watch, reopen it at once against the current path, and return RESCAN. A name the
 *    caller's match() accepts returns MATCH. match() may also act on a name and return 0 (keep waiting).
 *  - RESCAN means: something may have been missed; the caller does a full claim pass now.
 *  - Forced poll: fl_dir_watch_init with a poll switch set ("1") never opens anything; wait then only sleeps fast_ms and returns
 *    TIMEOUT. That is each reader's old poll path exactly.
 *  - armed is atomic, so another thread may read fl_dir_watch_armed(); every other field belongs to the waiting thread.
 *
 * Pure C, static inline, no Apple API: the same code builds for the iOS simulator target (raw aarch64 svc) and for the host
 * unit test (canon/stack/runner/tests/test_dir_watch.py, real Linux inotify). */
#ifndef FL_DIR_WATCH_H
#define FL_DIR_WATCH_H

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#if !defined(__APPLE__)
#include <sys/syscall.h>
#endif

/* Linux inotify ABI (Darling's Darwin headers have none) */
enum {
    FL_IN_CLOSE_WRITE = 0x8, FL_IN_MOVED_FROM = 0x40, FL_IN_MOVED_TO = 0x80, FL_IN_DELETE = 0x200, FL_IN_CREATE = 0x100, FL_IN_DELETE_SELF = 0x400, FL_IN_MOVE_SELF = 0x800,
    FL_IN_UNMOUNT = 0x2000, FL_IN_Q_OVERFLOW = 0x4000, FL_IN_IGNORED = 0x8000, FL_IN_ONLYDIR = 1 << 24,
};
enum { FL_DW_DRAIN_READS = 8 };   /* 8 x 4 KB per wait at most: see Bounded drain */
enum { FL_DW_TIMEOUT = 0, FL_DW_MATCH = 1, FL_DW_RESCAN = 2 };

typedef struct {
    const char *dir, *tag;               /* tag names the reader in its stderr lines */
    uint32_t mask;                       /* the caller's name events; the self-loss bits are added */
    int fd, forced;                      /* fd: the inotify descriptor, -1 when unarmed */
    _Atomic int armed;                   /* a live watch whose events are trusted */
    unsigned failures;                   /* consecutive failed opens: the re-arm backoff */
    uint64_t retry_ns;                   /* CLOCK_MONOTONIC time of the next re-arm attempt */
    uint64_t dev, ino;                   /* identity of the watched directory, compared with the path */
    unsigned long opens, reopens, overflows, losses, nvals, lines, mismatches;
} fl_dir_watch;

static inline uint64_t fl_dw_now_ns(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec;
}

static inline long fl_dw_linux(long n, long a, long b, long c) {
#if defined(__APPLE__) && defined(__aarch64__)
    register long x8 __asm__("x8") = n, x0 __asm__("x0") = a, x1 __asm__("x1") = b, x2 __asm__("x2") = c;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2) : "memory", "cc");
    return x0;   /* -errno on failure */
#else
    long r = syscall(n, a, b, c);
    return r < 0 ? -errno : r;
#endif
}
#if defined(__APPLE__) || defined(__aarch64__)
enum { FL_NR_INOTIFY_INIT1 = 26, FL_NR_INOTIFY_ADD_WATCH = 27 };   /* aarch64 */
#else
enum { FL_NR_INOTIFY_INIT1 = SYS_inotify_init1, FL_NR_INOTIFY_ADD_WATCH = SYS_inotify_add_watch };   /* host test (x86_64) */
#endif

static inline int fl_dir_watch_armed(const fl_dir_watch *w) { return w && atomic_load(&((fl_dir_watch *)w)->armed); }

static inline void fl_dw_log(fl_dir_watch *w, const char *what, long detail) {
    if (w->lines++ < 32) fprintf(stderr, "frostline-dir-watch %s %s (%ld) opens=%lu reopens=%lu overflows=%lu losses=%lu nvals=%lu mismatches=%lu\n",
                                 w->tag ? w->tag : "?", what, detail, w->opens, w->reopens, w->overflows, w->losses, w->nvals, w->mismatches);
}

static inline void fl_dw_disarm(fl_dir_watch *w, int close_fd) {
    atomic_store(&w->armed, 0);
    if (w->fd >= 0 && close_fd) close(w->fd);
    w->fd = -1;
}

/* 1 when the path still names the directory the watch is on. */
static inline int fl_dw_same(const fl_dir_watch *w) {
    struct stat now;
    return lstat(w->dir, &now) == 0 && S_ISDIR(now.st_mode) && (uint64_t)now.st_dev == w->dev && (uint64_t)now.st_ino == w->ino;
}

/* One open against the current path. Returns 1 when armed; -1 when the path was replaced during setup (watch closed). */
static inline int fl_dw_open_once(fl_dir_watch *w, int *dir_out, long *fd_out, long *wd_out) {
    int dir = open(w->dir, O_RDONLY | O_CLOEXEC | O_DIRECTORY | O_NOFOLLOW | O_NONBLOCK);
    long fd = -1, wd = -1;
    struct stat held;
    if (dir >= 0 && (fstat(dir, &held) != 0 || !S_ISDIR(held.st_mode))) { close(dir); dir = -1; }   /* never a non-directory */
    *dir_out = dir;
    if (dir >= 0) {
        char path[48];
        snprintf(path, sizeof(path), "/proc/self/fd/%d", dir);
        fd = fl_dw_linux(FL_NR_INOTIFY_INIT1, 04000 | 02000000, 0, 0);   /* IN_NONBLOCK | IN_CLOEXEC (Linux values) */
        wd = fd >= 0 ? fl_dw_linux(FL_NR_INOTIFY_ADD_WATCH, fd, (long)path, (long)(w->mask | FL_IN_DELETE_SELF | FL_IN_MOVE_SELF | FL_IN_ONLYDIR)) : -1;
        if (fd >= 0 && wd >= 0) {
            int ok = fstat(dir, &held) == 0;
            w->dev = ok ? (uint64_t)held.st_dev : 0; w->ino = ok ? (uint64_t)held.st_ino : 0;
            if (!ok || !fl_dw_same(w)) {   /* the watch is on an inode the path no longer names */
                w->mismatches++; close((int)fd); close(dir);
                *fd_out = -1; *wd_out = -1;
                return -1;
            }
        }
        close(dir);
    }
    *fd_out = fd; *wd_out = wd;
    return dir >= 0 && fd >= 0 && wd >= 0;
}

/* One open attempt against the current path (up to 3 tries while the path is being replaced). Sets the backoff on failure.
 * Returns 1 when armed. */
static inline int fl_dw_open(fl_dir_watch *w) {
    int dir = -1, r = -1;
    long fd = -1, wd = -1;
    for (int tries = 0; tries < 3 && r < 0; tries++) r = fl_dw_open_once(w, &dir, &fd, &wd);
    if (r < 0) { dir = 0; fd = -ESTALE; }   /* still replaced after 3 tries: unarmed, the normal backoff (detail = -ESTALE) */
    if (dir < 0 || fd < 0 || wd < 0) {
        if (fd >= 0) close((int)fd);
        unsigned f = ++w->failures;
        w->retry_ns = fl_dw_now_ns() + (f < 4 ? 100000000ull : f < 8 ? 1000000000ull : 5000000000ull);
        fl_dw_log(w, "off: polling", dir < 0 ? -1 : fd < 0 ? fd : wd);
        return 0;
    }
    w->fd = (int)fd; w->failures = 0; w->opens++;
    atomic_store(&w->armed, 1);
    if (w->opens == 1) fl_dw_log(w, "on", fd);
    return 1;
}

/* Prepares w. poll_switch (an environment value, may be NULL): "1" = the forced old poll, nothing is ever opened. The first
 * open is attempted here, before the caller's first claim, so nothing published after this point is missed. Returns armed. */
static inline int fl_dir_watch_init(fl_dir_watch *w, const char *dir, uint32_t mask, const char *tag, const char *poll_switch) {
    memset(w, 0, sizeof(*w));
    w->dir = dir; w->mask = mask; w->tag = tag; w->fd = -1;
    atomic_store(&w->armed, 0);
    w->forced = poll_switch && !strcmp(poll_switch, "1");
    if (w->forced) { fl_dw_log(w, "off: forced poll", 0); return 0; }
    return fl_dw_open(w);
}

/* Closes the watch (a reader that returns). */
static inline void fl_dir_watch_close(fl_dir_watch *w) { fl_dw_disarm(w, 1); }

/* After a loss or an overflow: close, reopen at once against the current path (backoff if that fails), RESCAN. */
static inline int fl_dw_rescan(fl_dir_watch *w, int close_fd) {
    fl_dw_disarm(w, close_fd);
    w->reopens++;
    fl_dw_open(w);
    return FL_DW_RESCAN;
}

/* Waits for a matching name event. fast_ms: the unarmed (and forced) poll interval. armed_ms: the safety re-check while armed,
 * -1 = none. Returns FL_DW_TIMEOUT, FL_DW_MATCH or FL_DW_RESCAN. */
static inline int fl_dir_watch_wait(fl_dir_watch *w, int fast_ms, int armed_ms, int (*match)(const char *name, void *ctx), void *ctx) {
    if (w->forced) { usleep((useconds_t)fast_ms * 1000u); return FL_DW_TIMEOUT; }
    if (w->fd < 0) {
        if (fl_dw_now_ns() >= w->retry_ns && fl_dw_open(w)) {   /* re-armed: whatever happened while unarmed is unseen */
            w->reopens++;
            return FL_DW_RESCAN;
        }
        usleep((useconds_t)fast_ms * 1000u);
        return FL_DW_TIMEOUT;
    }
    uint64_t start = fl_dw_now_ns();
    for (;;) {
        int left = -1;
        if (armed_ms >= 0) {
            uint64_t spent = (fl_dw_now_ns() - start) / 1000000ull;
            if (spent >= (uint64_t)armed_ms) {
                if (fl_dw_same(w)) return FL_DW_TIMEOUT;
                w->losses++; fl_dw_log(w, "directory replaced: reopen and rescan", 0);   /* backstop; see Identity above */
                return fl_dw_rescan(w, 1);
            }
            left = armed_ms - (int)spent;
        }
        struct pollfd p = {.fd = w->fd, .events = POLLIN};
        int r = poll(&p, 1, left);
        if (r < 0) {
            if (errno == EINTR) continue;
            w->losses++; fl_dw_log(w, "poll error: rescan", errno);
            return fl_dw_rescan(w, 1);
        }
        if (r == 0) {   /* v177: poll's own timeout ends the wait (the guest clock above can run slow under --time-scale) */
            if (fl_dw_same(w)) return FL_DW_TIMEOUT;
            w->losses++; fl_dw_log(w, "directory replaced: reopen and rescan", 0);
            return fl_dw_rescan(w, 1);
        }
        if (p.revents & POLLNVAL) {   /* the descriptor is not ours any more: drop it, never close a number someone reuses */
            w->nvals++; fl_dw_log(w, "invalid descriptor: rescan", 0);
            return fl_dw_rescan(w, 0);
        }
        if (p.revents & (POLLERR | POLLHUP)) {
            w->losses++; fl_dw_log(w, "descriptor error: rescan", p.revents);
            return fl_dw_rescan(w, 1);
        }
        _Alignas(8) char buffer[4096];
        int hit = 0, lost = 0, overflow = 0;
        for (int reads = 0; reads < FL_DW_DRAIN_READS && !hit; reads++) {   /* bounded: see Bounded drain */
            ssize_t n = read(w->fd, buffer, sizeof(buffer));
            if (n < 0 && errno == EINTR) { reads--; continue; }
            if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) break;
            if (n <= 0) { lost = 1; break; }
            for (ssize_t at = 0; at + 16 <= n;) {   /* struct inotify_event: wd, mask, cookie, len, name[len] */
                uint32_t mask, len;
                memcpy(&mask, buffer + at + 4, 4); memcpy(&len, buffer + at + 12, 4);
                if (mask & FL_IN_Q_OVERFLOW) overflow = 1;
                if (mask & (FL_IN_IGNORED | FL_IN_DELETE_SELF | FL_IN_MOVE_SELF | FL_IN_UNMOUNT)) lost = 1;
                if (len && match && match(buffer + at + 16, ctx)) hit = 1;
                at += 16 + (ssize_t)len;
            }
        }
        if (overflow) { w->overflows++; fl_dw_log(w, "overflow: reopen and rescan", 0); }
        else if (lost) { w->losses++; fl_dw_log(w, "watch lost: reopen and rescan", 0); }
        if (overflow || lost) return fl_dw_rescan(w, 1);
        if (hit) return FL_DW_MATCH;
    }
}

#endif
