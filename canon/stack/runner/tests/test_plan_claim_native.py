"""runtime/arm-iohid-transport/plan_claim.h: the input-plan claim as Linux probes on a held directory descriptor.

The claim must answer exactly as claim_plan's path calls do (cancel first, a .taken left by an earlier poll is claimed again,
the rename of .bin is the admission point, a rename that misses checks the cancel again), and say "no answer" (-1) for EVERY
other outcome (a probe or the native rename failing with ENOSYS, EPERM, EACCES, EINVAL, EIO, an unreadable cancellation recheck)
without consuming the plan, so the injector falls back to the path calls. Probes never follow a final link, match exact
canonical names only, and a case-folding directory is refused. The caller (read_plan in the injector) is tested in
test_plan_claim_caller.py. The fake syscall maps the two Linux numbers
to libc on any host; on Linux arm64 the same cases also run through the real syscall(2) with those numbers.
"""
import platform
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
CC = shutil.which('cc')
FIXTURE = r'''
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>
#include "plan_claim.h"

static int fail_access;     /* make faccessat2 fail with this errno (an unexpected error) */
static int fail_rename;     /* make renameat2 fail with this errno */
static int fail_access_after_rename_miss;   /* a rename miss (ENOENT) makes every later probe fail with EACCES */
static int ioctl_errno;     /* make the flags ioctl fail with this errno */
static long ioctl_flags;    /* ...or report these flags */
static int fake(int nr, long a1, long a2, long a3, long a4, long a5, long a6) {
    (void)a5; (void)a6;
    int r;
    if (nr == CV_PLAN_NR_FACCESSAT2) {
        if (fail_access) return -fail_access;
        if (a4 != CV_PLAN_AT_SYMLINK_NOFOLLOW) return -EINVAL;      /* a probe must never follow a final link */
        r = faccessat((int)a1, (const char *)a2, (int)a3, AT_SYMLINK_NOFOLLOW);
    } else if (nr == CV_PLAN_NR_RENAMEAT2) {
        if (fail_rename) return -fail_rename;
        r = renameat((int)a1, (const char *)a2, (int)a3, (const char *)a4);
        if (r && errno == ENOENT && fail_access_after_rename_miss) fail_access = EACCES;
    } else if (nr == CV_PLAN_NR_IOCTL) {
        if (ioctl_errno) return -ioctl_errno;
        *(long *)a3 = ioctl_flags;
        return 0;
    } else return -ENOSYS;
    return r ? -errno : 0;
}
static int real(int nr, long a1, long a2, long a3, long a4, long a5, long a6) {
    long r = syscall(nr, a1, a2, a3, a4, a5, a6);
    return r < 0 ? -errno : (int)r;
}
static int touch(int dir, const char *name) { int fd = openat(dir, name, O_CREAT | O_WRONLY, 0600); return fd < 0 ? -1 : close(fd); }
static int has(int dir, const char *name) { return faccessat(dir, name, F_OK, AT_SYMLINK_NOFOLLOW) == 0; }
static void reset(void) { fail_access = fail_rename = fail_access_after_rename_miss = ioctl_errno = 0; ioctl_flags = 0; }

int main(int argc, char **argv) {
    cv_plan_sys_fn sys = argc > 2 && !strcmp(argv[2], "real") ? real : fake;
    int d = open(argv[1], O_RDONLY | O_DIRECTORY);
    if (d < 0) return 70;
    int fails = 0;
#define CHECK(c) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: %s\n", __LINE__, #c); } } while (0)
    CHECK(cv_plan_present(sys, d, ".") == 1);
    CHECK(cv_plan_present(sys, d, "nothing") == 0);
    CHECK(cv_plan_claim_native(sys, d, 1) == ENOENT);                 /* nothing queued */
    touch(d, "frostline-input-plan-1.bin");
    CHECK(cv_plan_claim_native(sys, d, 1) == 0);                      /* the rename admits it */
    CHECK(has(d, "frostline-input-plan-1.taken") && !has(d, "frostline-input-plan-1.bin"));
    CHECK(cv_plan_claim_native(sys, d, 1) == 0);                      /* a .taken from an earlier poll is claimed again */
    touch(d, "frostline-input-plan-2.bin"); touch(d, "frostline-input-plan-2.cancel");
    CHECK(cv_plan_claim_native(sys, d, 2) == ECANCELED);              /* cancel wins, the plan is not taken */
    CHECK(has(d, "frostline-input-plan-2.bin") && !has(d, "frostline-input-plan-2.taken"));
    touch(d, "frostline-input-plan-3.cancel");
    CHECK(cv_plan_claim_native(sys, d, 3) == ECANCELED);              /* cancelled before it was queued */
    CHECK(cv_plan_claim_native(sys, d, 4) == ENOENT);

    /* links are entries, never followed: the target is not consulted, and a linked .bin is renamed as a link */
    CHECK(symlinkat("/nonexistent/target", d, "frostline-input-plan-5.cancel") == 0);
    CHECK(cv_plan_claim_native(sys, d, 5) == ECANCELED);              /* a dangling link IS the cancel entry */
    CHECK(symlinkat("/etc/hostname", d, "frostline-input-plan-6.bin") == 0);
    CHECK(cv_plan_claim_native(sys, d, 6) == 0);
    CHECK(has(d, "frostline-input-plan-6.taken") && !has(d, "frostline-input-plan-6.bin"));
    { struct stat st; CHECK(fstatat(d, "frostline-input-plan-6.taken", &st, AT_SYMLINK_NOFOLLOW) == 0 && S_ISLNK(st.st_mode)); }
    CHECK(access("/etc/hostname", F_OK) == 0);                        /* the target is untouched */

    /* exact canonical names only: another case is not a plan here (a case-sensitive directory; case-folding ones are refused by
     * cv_plan_dir_usable) */
    touch(d, "FROSTLINE-INPUT-PLAN-7.BIN"); touch(d, "Frostline-Input-Plan-7.Cancel");
    CHECK(cv_plan_claim_native(sys, d, 7) == ENOENT);
    CHECK(has(d, "FROSTLINE-INPUT-PLAN-7.BIN") && !has(d, "frostline-input-plan-7.taken"));

    /* non-regular entries are claimed as entries (the reader rejects them by type) */
    CHECK(mkdirat(d, "frostline-input-plan-8.bin", 0700) == 0);
    CHECK(cv_plan_claim_native(sys, d, 8) == 0);
    CHECK(has(d, "frostline-input-plan-8.taken"));

    /* the directory check: a case-folding directory is refused; no per-directory flags is fine; any other error is no answer */
    if (sys == fake) {
        reset(); ioctl_flags = CV_PLAN_FS_CASEFOLD_FL | 0x10; CHECK(cv_plan_dir_usable(sys, d) == 0);
        reset(); ioctl_flags = 0x10;                          CHECK(cv_plan_dir_usable(sys, d) == 1);
        reset(); ioctl_errno = ENOTTY;                        CHECK(cv_plan_dir_usable(sys, d) == 1);
        reset(); ioctl_errno = EOPNOTSUPP;                    CHECK(cv_plan_dir_usable(sys, d) == 1);
        reset(); ioctl_errno = EACCES;                        CHECK(cv_plan_dir_usable(sys, d) == 0);
    } else {
        CHECK(cv_plan_dir_usable(sys, d) == 1);                   /* the temp directory is not case-folding */
    }

    if (sys == fake) {
        /* an unexpected probe error is no answer, never a verdict */
        reset(); fail_access = EACCES;
        CHECK(cv_plan_present(sys, d, ".") == -1);
        CHECK(cv_plan_claim_native(sys, d, 9) == -1);
        reset(); fail_access = ENOSYS; CHECK(cv_plan_claim_native(sys, d, 9) == -1);

        /* a native rename that is unsupported or denied must not consume the queued plan: no answer, the plan stays queued */
        touch(d, "frostline-input-plan-10.bin");
        reset(); fail_rename = ENOSYS; CHECK(cv_plan_claim_native(sys, d, 10) == -1);
        reset(); fail_rename = EPERM;  CHECK(cv_plan_claim_native(sys, d, 10) == -1);
        reset(); fail_rename = EACCES; CHECK(cv_plan_claim_native(sys, d, 10) == -1);
        reset(); fail_rename = EINVAL; CHECK(cv_plan_claim_native(sys, d, 10) == -1);
        reset(); fail_rename = EIO;    CHECK(cv_plan_claim_native(sys, d, 10) == -1);
        CHECK(has(d, "frostline-input-plan-10.bin") && !has(d, "frostline-input-plan-10.taken"));
        reset(); CHECK(cv_plan_claim_native(sys, d, 10) == 0);        /* and the next poll still admits it */

        /* a rename miss whose cancellation recheck is unreadable is indeterminate, not "nothing queued" */
        reset(); fail_access_after_rename_miss = 1;
        CHECK(cv_plan_claim_native(sys, d, 11) == -1);
        reset();
    }
    printf("plan-claim %s ok=%d\n", sys == fake ? "fake" : "real", !fails);
    return fails ? 1 : 0;
}
'''


@unittest.skipUnless(platform.system() == 'Linux' and CC, 'requires Linux and a C compiler')
class PlanClaimNativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.root = Path(work.name)
        src = cls.root / 'plan_claim_test.c'
        src.write_text(FIXTURE)
        cls.exe = cls.root / 'plan_claim_test'
        subprocess.run([CC, '-Wall', '-Werror', '-I', str(ROOT / 'runtime/arm-iohid-transport'), str(src), '-o', str(cls.exe)],
                       check=True, capture_output=True, timeout=60)

    def run_in_fresh_dir(self, mode):
        d = tempfile.mkdtemp(dir=self.root)
        p = subprocess.run([str(self.exe), d, mode], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('ok=1', p.stdout)

    def test_claim_answers_as_the_path_calls(self):
        self.run_in_fresh_dir('fake')

    @unittest.skipUnless(platform.machine() == 'aarch64', 'the syscall numbers are Linux arm64')
    def test_claim_through_the_real_arm64_syscalls(self):
        self.run_in_fresh_dir('real')


if __name__ == '__main__':
    unittest.main()
