"""The touch injector's real plan-reading caller (read_plan -> claim_plan_fast -> claim_plan) against a fake `__linux_syscall`.

#1169 review: the first test only compiled plan_claim.h, so it passed with read_plan switched back to the old claim path and
could not see what the caller does with the helper's answers. This one compiles the injector's own text (the plan structs, then
plan_native_ready, claim_plan, claim_plan_fast and read_plan, extracted from iohid_touch_injector.m) into a host program that
exports `__linux_syscall` (found by the injector's dlsym exactly as Darling's is) and drives read_plan, the function the main
loop calls and whose return value decides "keep polling" (ENOENT, EAGAIN), "cancelled" (ECANCELED) or "abort-read" (anything
else, which also advances past the plan).

Cases (read_plan's return value is what the loop acts on): idle miss, claim, publication after a miss, cancellation between the
first probe and the rename, cancellation before queueing, the native rename unsupported / denied (must fall back and still read
or keep polling, never abort-read), an unreadable cancellation recheck, a case variant, a dangling .cancel link, .taken / .bin
links to a file outside the directory (never read), a FIFO and a directory as .bin (consumed as a bad plan, never blocked on), a
case-folding directory and FROSTLINE_PLAN_NATIVE=0 (no native call at all). The last test switches the injector back to the old
claim path and requires this harness to FAIL.
"""
import platform
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
INJECTOR = ROOT / 'runtime/arm-iohid-transport/iohid_touch_injector.m'
CC = shutil.which('cc')

HARNESS = r'''
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>
#define CV_PLAN_DIR "@DIR@"
#include "screen_geometry.h"
#include "plan_claim.h"

@STRUCTS@
@CALLER@

/* ---- the fake Linux syscall layer Darling would export ---- */
static int calls_access, calls_rename, calls_ioctl;
static int fail_rename;                 /* errno for renameat2 */
static int fail_access_after_miss;      /* a rename miss makes later probes fail with EACCES */
static int fail_access;
static long ioctl_flags;
static void (*before_rename)(void);     /* runs between the first probes and the rename */
int __linux_syscall(int nr, long a1, long a2, long a3, long a4, long a5, long a6) {
    (void)a5; (void)a6;
    int r;
    if (nr == CV_PLAN_NR_FACCESSAT2) {
        calls_access++;
        if (fail_access) return -fail_access;
        if (a4 != CV_PLAN_AT_SYMLINK_NOFOLLOW) return -EINVAL;
        r = faccessat((int)a1, (const char *)a2, (int)a3, AT_SYMLINK_NOFOLLOW);
    } else if (nr == CV_PLAN_NR_RENAMEAT2) {
        calls_rename++;
        if (before_rename) { void (*f)(void) = before_rename; before_rename = NULL; f(); }
        if (fail_rename) return -fail_rename;
        r = renameat((int)a1, (const char *)a2, (int)a3, (const char *)a4);
        if (r && errno == ENOENT && fail_access_after_miss) fail_access = EACCES;
    } else if (nr == CV_PLAN_NR_IOCTL) {
        calls_ioctl++;
        *(long *)a3 = ioctl_flags;
        return 0;
    } else return -ENOSYS;
    return r ? -errno : 0;
}

static int fails;
#define CHECK(c) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: %s\n", __LINE__, #c); } } while (0)
static char *P(const char *fmt, int n) { static char b[8][256]; static int k; char *o = b[k++ & 7]; snprintf(o, 256, "%s/", CV_PLAN_DIR); snprintf(o + strlen(o), 200, fmt, n); return o; }
static int exists(const char *p) { struct stat st; return lstat(p, &st) == 0; }
static void clean(void) {
    char cmd[300]; snprintf(cmd, sizeof cmd, "rm -rf %s/* %s/.[a-z]* 2>/dev/null", CV_PLAN_DIR, CV_PLAN_DIR);
    if (system(cmd)) { }
    calls_access = calls_rename = calls_ioctl = fail_rename = fail_access_after_miss = fail_access = 0; ioctl_flags = 0; before_rename = NULL;
    if (plan_dirfd >= 0) close(plan_dirfd);
    plan_dirfd = -2; plan_sys = NULL;
    unsetenv("FROSTLINE_PLAN_NATIVE");
}
static void write_plan(const char *path) {
    struct cv_plan *p = calloc(1, sizeof *p);
    p->header = (struct cv_plan_header){CV_PLAN_MAGIC, CV_PLAN_VERSION, 7, 1};
    p->steps[0] = (struct cv_plan_step){.kind = CV_STEP_SLEEP, .delay_ms = 5};
    size_t n = sizeof(struct cv_plan_header) + sizeof(struct cv_plan_step);
    char tmp[300]; snprintf(tmp, sizeof tmp, "%s.w", path);
    int fd = open(tmp, O_CREAT | O_EXCL | O_WRONLY, 0600);
    if (fd < 0 || write(fd, p, n) != (ssize_t)n || close(fd) || rename(tmp, path)) { perror("write_plan"); exit(70); }
    free(p);
}
static int plan_ok(const struct cv_plan *p) { return p->header.context_id == 7 && p->header.step_count == 1 && p->steps[0].kind == CV_STEP_SLEEP; }
static struct cv_plan *plan;
static int rd(int idx) { memset(plan, 0, sizeof *plan); return read_plan(idx, plan); }
static void cancel_lands(void) { rename(P("frostline-input-plan-%d.bin", 4), P("frostline-input-plan-%d.cancel", 4)); }
static void cancel_before_queue(void) { int fd = open(P("frostline-input-plan-%d.cancel", 15), O_CREAT | O_WRONLY, 0600); if (fd >= 0) close(fd); }
static void on_alarm(int s) { (void)s; fprintf(stderr, "FAIL: read_plan blocked on a non-regular input\n"); _exit(99); }

int main(void) {
    plan = calloc(1, sizeof *plan);
    signal(SIGALRM, on_alarm); alarm(60);
    clean();

    /* idle: the native probes answer ENOENT, and they are the probes that ran */
    CHECK(rd(1) == ENOENT);
    CHECK(calls_access >= 2 && calls_rename == 1);                      /* NATIVE path in use */

    /* claim by rename */
    write_plan(P("frostline-input-plan-%d.bin", 2));
    CHECK(rd(2) == 0 && plan_ok(plan));
    CHECK(exists(P("frostline-input-plan-%d.taken", 2)) && !exists(P("frostline-input-plan-%d.bin", 2)));
    CHECK(rd(2) == 0 && plan_ok(plan));                                 /* a .taken from an earlier poll is read again */

    /* publication after a miss: the next poll picks it up */
    CHECK(rd(3) == ENOENT);
    write_plan(P("frostline-input-plan-%d.bin", 3));
    CHECK(rd(3) == 0 && plan_ok(plan));

    /* cancellation between the first probes and the rename: the writer renames .bin to .cancel */
    write_plan(P("frostline-input-plan-%d.bin", 4));
    before_rename = cancel_lands;
    CHECK(rd(4) == ECANCELED);
    CHECK(!exists(P("frostline-input-plan-%d.taken", 4)));
    /* cancellation before the plan was queued: the rename misses, the recheck sees the cancel */
    before_rename = cancel_before_queue;
    CHECK(rd(15) == ECANCELED);

    /* the native rename unsupported or denied: fall back to the path calls, never abort-read, never consume the plan */
    static const int errs[] = {ENOSYS, EPERM, EACCES, EINVAL, EIO};
    for (unsigned k = 0; k < sizeof errs / sizeof *errs; ++k) {
        int idx = 20 + (int)k;
        clean();
        fail_rename = errs[k];
        CHECK(rd(idx) == ENOENT);                                       /* nothing queued: keep polling (was EIO) */
        write_plan(P("frostline-input-plan-%d.bin", idx));
        CHECK(rd(idx) == 0 && plan_ok(plan));                           /* queued: the path calls claim and read it */
        CHECK(calls_rename >= 1);
    }
    /* an unreadable cancellation recheck after a rename miss: ask again with the path calls */
    clean();
    fail_access_after_miss = 1;
    before_rename = cancel_before_queue;
    CHECK(rd(15) == ECANCELED);                                         /* the path calls still see the cancel */
    clean();
    fail_access_after_miss = 1;
    CHECK(rd(30) == ENOENT);

    /* another case is not a plan on a case-sensitive directory, and is left alone */
    clean();
    { int fd = open(P("FROSTLINE-INPUT-PLAN-%d.BIN", 31), O_CREAT | O_WRONLY, 0600); if (fd >= 0) close(fd); }
    write_plan(P("FROSTLINE-INPUT-PLAN-%d.BIN", 31));
    CHECK(rd(31) == ENOENT && exists(P("FROSTLINE-INPUT-PLAN-%d.BIN", 31)));

    /* links: entries, never followed */
    clean();
    char outside[300]; snprintf(outside, sizeof outside, "%s.outside-plan", CV_PLAN_DIR);
    write_plan(outside);
    CHECK(symlink("/nonexistent/target", P("frostline-input-plan-%d.cancel", 40)) == 0);
    CHECK(rd(40) == ECANCELED);                                         /* the entry is the cancel; its target is not consulted */
    CHECK(symlink(outside, P("frostline-input-plan-%d.taken", 41)) == 0);
    { int r = rd(41); CHECK(r != 0 && r != ENOENT && r != EAGAIN && r != ECANCELED); }   /* abort-read, the outside plan is not read */
    CHECK(!plan_ok(plan));
    CHECK(symlink(outside, P("frostline-input-plan-%d.bin", 42)) == 0);
    { int r = rd(42); CHECK(r != 0 && r != ENOENT && r != EAGAIN && r != ECANCELED); }
    CHECK(!plan_ok(plan));
    CHECK(exists(outside));                                             /* never renamed, read or removed through the link */
    unlink(outside);

    /* non-regular inputs are consumed as bad plans and never block the injector */
    clean();
    CHECK(mkfifo(P("frostline-input-plan-%d.bin", 50), 0600) == 0);
    CHECK(rd(50) == EINVAL);
    CHECK(mkdir(P("frostline-input-plan-%d.bin", 51), 0700) == 0);
    CHECK(rd(51) == EINVAL);

    /* a case-folding directory and the operator switch: no native call at all, the path calls do the work */
    clean();
    ioctl_flags = CV_PLAN_FS_CASEFOLD_FL;
    CHECK(plan_native_ready() == 0);
    calls_access = calls_rename = 0;
    CHECK(rd(60) == ENOENT);
    write_plan(P("frostline-input-plan-%d.bin", 60));
    CHECK(rd(60) == 0 && plan_ok(plan));
    CHECK(calls_access == 0 && calls_rename == 0);
    clean();
    setenv("FROSTLINE_PLAN_NATIVE", "0", 1);
    write_plan(P("frostline-input-plan-%d.bin", 61));
    CHECK(rd(61) == 0 && plan_ok(plan));
    CHECK(calls_access == 0 && calls_rename == 0 && calls_ioctl == 0);

    printf("plan-claim-caller ok=%d\n", !fails);
    return fails ? 1 : 0;
}
'''


def extract(text):
    a = text.index('enum {\n    CV_PLAN_MAGIC')
    structs = text[a:text.index('\n};\n', text.index('struct cv_plan {', a)) + 4]
    b = text.index('#ifndef CV_PLAN_DIR')
    c = text.index('static int read_plan(', b)
    caller = text[b:text.index('\n}\n', c) + 3]
    return structs, caller


@unittest.skipUnless(platform.system() == 'Linux' and CC, 'requires Linux and a C compiler')
class PlanClaimCallerTests(unittest.TestCase):
    def build_and_run(self, text):
        structs, caller = extract(text)
        with tempfile.TemporaryDirectory() as work:
            work = Path(work)
            plans = work / 'plans'
            plans.mkdir()
            src = work / 'caller.c'
            src.write_text(HARNESS.replace('@DIR@', str(plans)).replace('@STRUCTS@', structs).replace('@CALLER@', caller))
            exe = work / 'caller'
            built = subprocess.run([CC, '-Wall', '-Werror', '-Wno-unused-function', '-rdynamic',
                                    '-I', str(ROOT / 'runtime/arm-iohid-transport'), '-I', str(ROOT / 'runtime/arm-display'),
                                    str(src), '-o', str(exe), '-ldl'], capture_output=True, text=True, timeout=120)
            self.assertEqual(built.returncode, 0, built.stderr)
            return subprocess.run([str(exe)], capture_output=True, text=True, timeout=120, cwd=work)

    def test_caller_uses_native_claim_and_falls_back_safely(self):
        run = self.build_and_run(INJECTOR.read_text())
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('ok=1', run.stdout)

    def test_harness_fails_when_the_injector_uses_the_old_claim_path(self):
        text = INJECTOR.read_text()
        self.assertEqual(text.count('int admission = claim_plan_fast(plan);'), 1)
        run = self.build_and_run(text.replace('int admission = claim_plan_fast(plan);', 'int admission = claim_plan(plan);'))
        self.assertNotEqual(run.returncode, 0, 'the harness cannot tell the old claim path from the native one')
        self.assertIn('calls_access >= 2', run.stderr)   # the native probes were never used

    def test_harness_fails_when_a_native_rename_error_is_mapped_to_a_verdict(self):
        # the first review's measured defect, at the caller boundary: an unsupported native rename became EIO (abort-read)
        header = (ROOT / 'runtime/arm-iohid-transport/plan_claim.h').read_text()
        old = '    if (r != -CV_PLAN_LINUX_ENOENT) return -1;   /* ENOSYS, EPERM, EACCES, EINVAL, ...: not ours to decide */\n'
        self.assertIn(old, header)
        bad = header.replace(old, '    if (r != -CV_PLAN_LINUX_ENOENT) return r < 0 && -r < 35 ? -r : EIO;\n')
        with tempfile.TemporaryDirectory() as inc:
            Path(inc, 'plan_claim.h').write_text(bad)
            structs, caller = extract(INJECTOR.read_text())
            work = Path(inc)
            plans = work / 'plans'
            plans.mkdir()
            (work / 'caller.c').write_text(HARNESS.replace('@DIR@', str(plans)).replace('@STRUCTS@', structs).replace('@CALLER@', caller))
            subprocess.run([CC, '-Wall', '-Werror', '-Wno-unused-function', '-rdynamic', '-I', inc,
                            '-I', str(ROOT / 'runtime/arm-display'), str(work / 'caller.c'), '-o', str(work / 'caller'), '-ldl'],
                           check=True, capture_output=True, timeout=120)
            run = subprocess.run([str(work / 'caller')], capture_output=True, text=True, timeout=120, cwd=work)
        self.assertNotEqual(run.returncode, 0)


if __name__ == '__main__':
    unittest.main()
