/* plan_claim.h: the input-plan claim (iohid_touch_injector.m claim_plan) as Linux probes relative to a held /frames descriptor.
 *
 * MEASURED (lab-parity2, canon 4.37.11, Bark, 2026-11-21): under Darling a path lookup whose last component does not exist
 * re-reads its whole parent directory (an openat of the directory and getdents64 to its end, then the miss). claim_plan polls
 * three names that are almost always absent (.cancel, .taken, then the rename of .bin), so every idle poll read /frames, which
 * holds ~700 entries ten minutes into a session (bootstrap evidence, ui-tree files), five times: ~450 full directory reads/s at
 * the 8 ms idle poll and ~4x that for 3 s after each plan. The injector thread was DisplayHost's second busiest thread during a
 * tap (246 ms of a 1.68 s window, 0.15 core) and 6% of a core at idle, per device.
 *
 * cv_plan_claim_native asks the same three questions in the same order with one Linux syscall each (faccessat2, renameat2 with
 * no flags), relative to a descriptor of the plan directory, so a miss is one failed lookup and never a directory read. The
 * rename stays the admission and cancellation linearization point.
 *
 * CONTRACT:
 *  - Names. The canonical plan names are exact lowercase ("frostline-input-plan-<n>.bin|.taken|.cancel"), the names
 *    frostline.py writes. A native probe matches the directory entry of exactly that name and nothing else: a differently cased
 *    name is not a plan on a case-sensitive directory (as for the path calls). A case-folding directory (the ext4/f2fs casefold
 *    flag) could resolve a variant the native probes would miss, so cv_plan_dir_usable refuses it and the injector keeps the
 *    path calls there.
 *  - Links. Probes never follow a final symlink (faccessat2 with AT_SYMLINK_NOFOLLOW; renameat2 already renames a final symlink
 *    itself): an entry counts as present whatever its type, and its target is never consulted. The caller opens the claimed
 *    ".taken" with O_NOFOLLOW | O_NONBLOCK and accepts regular files only, so a link or a FIFO is consumed as a bad plan
 *    (and unlinked, which never follows a link), not read through and not blocked on.
 *  - Errors. This header answers only what it knows: 0 claimed, ECANCELED, ENOENT (nothing queued, not cancelled). Every other
 *    outcome, including ENOSYS / EPERM / EACCES from a probe or the rename (a seccomp filter, an old kernel, a denied directory)
 *    and an unreadable cancellation recheck after a rename miss, is -1: no answer, the plan is NOT consumed and the caller asks
 *    again with its path calls.
 *
 * sys is Darling's __linux_syscall (fixed-argument ABI, returns -errno), or a test double. Numbers are Linux arm64 (asm-generic). */
#ifndef CV_PLAN_CLAIM_H
#define CV_PLAN_CLAIM_H
#include <errno.h>
#include <stdio.h>

typedef int (*cv_plan_sys_fn)(int nr, long a1, long a2, long a3, long a4, long a5, long a6);
enum {
    CV_PLAN_NR_IOCTL = 29, CV_PLAN_NR_RENAMEAT2 = 276, CV_PLAN_NR_FACCESSAT2 = 439,
    CV_PLAN_LINUX_ENOENT = 2, CV_PLAN_LINUX_ENOTTY = 25, CV_PLAN_LINUX_ENOSYS = 38, CV_PLAN_LINUX_EOPNOTSUPP = 95,
    CV_PLAN_AT_SYMLINK_NOFOLLOW = 0x100,
    CV_PLAN_FS_CASEFOLD_FL = 0x40000000
};
#define CV_PLAN_FS_IOC_GETFLAGS 0x80086601L   /* _IOR('f', 1, long) */

/* 1 present (a directory entry of that exact name, any type, a final symlink not followed), 0 absent, -1 no answer */
static inline int cv_plan_present(cv_plan_sys_fn sys, int dirfd, const char *name) {
    int r = sys(CV_PLAN_NR_FACCESSAT2, dirfd, (long)name, 0 /* F_OK */, CV_PLAN_AT_SYMLINK_NOFOLLOW, 0, 0);
    return r == 0 ? 1 : r == -CV_PLAN_LINUX_ENOENT ? 0 : -1;
}

/* 1 when exact-name probes are equivalent to the path calls on this directory, 0 when it is not (a case-folding directory) or
 * the flags cannot be read for another reason than "this filesystem has no per-directory flags" (ENOTTY, EOPNOTSUPP, ENOSYS:
 * only a filesystem with per-directory flags can case-fold one directory) */
static inline int cv_plan_dir_usable(cv_plan_sys_fn sys, int dirfd) {
    long flags = 0;
    int r = sys(CV_PLAN_NR_IOCTL, dirfd, CV_PLAN_FS_IOC_GETFLAGS, (long)&flags, 0, 0, 0);
    if (r == -CV_PLAN_LINUX_ENOTTY || r == -CV_PLAN_LINUX_EOPNOTSUPP || r == -CV_PLAN_LINUX_ENOSYS) return 1;
    return r == 0 && !(flags & CV_PLAN_FS_CASEFOLD_FL);
}

/* 0 claimed (or a partial publication already taken: the caller re-reads it), ECANCELED, ENOENT (nothing queued yet), or -1:
 * no answer (use the path calls; nothing was consumed). */
static inline int cv_plan_claim_native(cv_plan_sys_fn sys, int dirfd, int index) {
    char queued[64], taken[64], cancelled[64];
    snprintf(queued, sizeof(queued), "frostline-input-plan-%d.bin", index);
    snprintf(taken, sizeof(taken), "frostline-input-plan-%d.taken", index);
    snprintf(cancelled, sizeof(cancelled), "frostline-input-plan-%d.cancel", index);
    int p = cv_plan_present(sys, dirfd, cancelled);
    if (p) return p > 0 ? ECANCELED : -1;
    p = cv_plan_present(sys, dirfd, taken);
    if (p) return p > 0 ? 0 : -1;
    int r = sys(CV_PLAN_NR_RENAMEAT2, dirfd, (long)queued, dirfd, (long)taken, 0, 0);
    if (r == 0) return 0;
    if (r != -CV_PLAN_LINUX_ENOENT) return -1;   /* ENOSYS, EPERM, EACCES, EINVAL, ...: not ours to decide */
    p = cv_plan_present(sys, dirfd, cancelled);   /* a cancel that landed between the first probe and the rename */
    return p > 0 ? ECANCELED : p == 0 ? ENOENT : -1;
}
#endif
