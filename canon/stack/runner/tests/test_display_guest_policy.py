"""Exercise the real ARM clone boundary with an inert Linux provider and guest."""

import os
import platform
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[4]
CC = shutil.which('cc')
FIXTURE = r'''
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int linux_display_guest_policy(int retain);
int linux_display_argv(const char *, char *const *, const char *);
long linux_display_clone_image(const char *, char *const *);
int linux_display_wait_image(long, int);
long linux_display_spawn_child(const char *, char *const *, const char *, int);
long linux_display_nesting_audit(long, int *);

/* #1023 review E. "audit": the audit's answers for a nested guest, an exited one and a child cloned around clone_guest.
 * "watch-nested"/"watch-raw"/"watch-empty": the watcher a serving image starts when it spawns its app.
 * "pid-reuse" (in a private PID namespace; the review's probe): an unconfined child at a reaped guest's PID. */
static int audit(char *self, const char *mode) {
    char *sleeper[] = {self, "sleeper", NULL}, *quits[] = {self, "quits", NULL}, *escapee[] = {self, "escapee", NULL};
    int seen = 0;
    if (!strcmp(mode, "watch-empty")) {   /* a serving image whose child list reads empty is not "all nested" */
        long app = linux_display_spawn_child(self, quits, NULL, 0);
        if (app <= 0 || linux_display_wait_image(app, 0) != 0) return 80;
        if (linux_display_nesting_audit(100, &seen) != -1 || seen != 0) return 87;
        sleep(9);
        return 0;
    }
    long guest = linux_display_spawn_child(self, sleeper, NULL, 0);
    if (guest <= 0) return 80;
    if (!strcmp(mode, "watch-nested")) {
        sleep(9);
        kill((pid_t)guest, SIGKILL);
        return linux_display_wait_image(guest, 0) == 137 ? 0 : 81;
    }
    long raw = -1;
    if (!strcmp(mode, "watch-raw")) {
        raw = linux_display_clone_image(self, escapee);
        if (raw <= 0) return 82;
        dprintf(1, "raw=%ld\n", raw);
        sleep(15);   /* the watcher ends this image first */
        return 83;
    }
    if (!strcmp(mode, "pid-reuse")) {
        kill((pid_t)guest, SIGKILL);
        linux_display_wait_image(guest, 0);
        usleep(30000);   /* more than a clock tick: a real reuse waits for the whole PID space to wrap */
        int last = open("/proc/sys/kernel/ns_last_pid", O_WRONLY);
        if (last < 0 || dprintf(last, "%ld", guest - 1) <= 0) { perror("ns_last_pid"); return 88; }
        close(last);
        raw = linux_display_clone_image(self, sleeper);
        usleep(300000);
        long hidden = linux_display_nesting_audit(100, &seen);
        kill((pid_t)raw, SIGKILL);
        linux_display_wait_image(raw, 0);
        if (raw != guest) { fprintf(stderr, "pid not reused: guest=%ld raw=%ld\n", guest, raw); return 88; }
        if (hidden != raw) { fprintf(stderr, "reused pid=%ld hidden: audit=%ld seen=%d\n", raw, hidden, seen); return 89; }
        puts("the reused pid is named");
        return 0;
    }
    long found = linux_display_nesting_audit(100, &seen);
    if (found != 0 || seen != 1) { fprintf(stderr, "nested found=%ld seen=%d\n", found, seen); return 84; }
    long gone = linux_display_clone_image(self, quits);
    usleep(300000);   /* exited, not yet reaped: a zombie is not a running guest */
    found = linux_display_nesting_audit(100, &seen);
    if (found != 0 || seen != 2) { fprintf(stderr, "zombie found=%ld seen=%d\n", found, seen); return 85; }
    linux_display_wait_image(gone, 0);
    raw = linux_display_clone_image(self, sleeper);
    usleep(300000);
    found = linux_display_nesting_audit(100, &seen);
    if (found != raw) { fprintf(stderr, "raw found=%ld raw=%ld seen=%d\n", found, raw, seen); return 86; }
    kill((pid_t)raw, SIGKILL);
    linux_display_wait_image(raw, 0);
    if (linux_display_nesting_audit(100, &seen) != 0) return 87;
    kill((pid_t)guest, SIGKILL);
    linux_display_wait_image(guest, 0);
    puts("audit answers as expected");
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) return 70;
    if (!strcmp(argv[1], "guest")) {
        if (getenv("LINUX_DISPLAY_GUEST_POLICY_FD") || getenv("LINUX_DISPLAY_PROTECTED_BOOTSTRAP"))
            return 71;
        if (fcntl(atoi(argv[2]), F_GETFD) >= 0 || errno != EBADF) return 72;
        char path[96];
        snprintf(path, sizeof(path), "/proc/%ld/maps", (long)getppid());
        int fd = open(path, O_RDONLY);
        if (fd >= 0 || errno != EACCES) return 73;
        puts("guest proceeded with a private domain");
        return 0;
    }
    if (!strcmp(argv[1], "sleeper")) { close(0); close(1); close(2); sleep(30); return 0; }
    if (!strcmp(argv[1], "quits")) return 0;
    if (!strcmp(argv[1], "escapee")) {   /* its own session, so the runner's killpg misses it; one child of its own */
        setsid();
        pid_t grand = fork();
        if (grand) dprintf(1, "grand=%d\n", (int)grand);
        close(0); close(1); close(2); sleep(30); return 0;
    }
    if (!strcmp(argv[1], "bootstrap")) {
        char *next[] = {argv[0], "provider", argv[2], NULL};
        long pid = linux_display_clone_image(argv[0], next);
        if (pid <= 0) return 74;
        int rc = linux_display_guest_policy(0);
        return rc ? rc : linux_display_wait_image(pid, 0);
    }
    const char *policy = getenv("LINUX_DISPLAY_GUEST_POLICY_FD");
    if (!policy) return 75;
    int ruleset = atoi(policy);
    int rc = linux_display_guest_policy(1);
    if (rc) return rc;
    if (!strcmp(argv[2], "audit") || !strncmp(argv[2], "watch-", 6) || !strcmp(argv[2], "pid-reuse"))
        return audit(argv[0], argv[2]);
    if (!strcmp(argv[2], "invalid")) {
        int fd = open("/dev/null", O_RDONLY);
        if (fd < 0 || dup2(fd, ruleset) != ruleset) return 76;
        close(fd);
    }
    char fd[24];
    snprintf(fd, sizeof(fd), "%d", ruleset);
    char *guest[] = {argv[0], "guest", fd, NULL};
    return linux_display_argv(argv[0], guest, NULL);
}
'''


@unittest.skipUnless(platform.system() == 'Linux' and platform.machine() == 'aarch64' and CC,
                     'requires Linux ARM and a native C compiler')
class DisplayGuestPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        root = Path(work.name)
        cls.outputs = root / 'guest'
        cls.outputs.mkdir()
        src = root / 'provider.c'
        src.write_text(FIXTURE)
        cls.provider = root / 'provider'
        subprocess.run([CC, str(src), str(ROOT / 'runtime/arm-display/linux_child.c'),
                        '-o', str(cls.provider)], check=True, capture_output=True, timeout=30)

    def exercise(self, mode, prefix=(), extra=()):
        return subprocess.run([*prefix, sys.executable, '-B', '-I', str(ROOT / 'runtime/arm-cpu-query/guest_policy.py'),
                               '--source-guard', str(ROOT / 'runtime/arm-cpu-query/source_guard.py'),
                               '--allow-output', str(self.outputs), *extra, '--display-bootstrap', str(self.provider),
                               '--', str(self.provider), 'bootstrap', mode],
                              text=True, capture_output=True, timeout=20)

    @staticmethod
    def running(pid):
        try:
            return Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()[0] not in 'ZX'
        except (FileNotFoundError, ProcessLookupError):
            return False

    def test_a_reused_pid_does_not_hide_an_unconfined_child(self):
        unshare = [shutil.which('unshare') or 'unshare', '-Urpf', '--mount-proc']
        if subprocess.run([*unshare, 'true'], capture_output=True, timeout=10).returncode:
            self.skipTest('this box refuses an unprivileged user and PID namespace')
        result = self.exercise('pid-reuse', prefix=unshare, extra=('--allow-output', '/proc/sys/kernel'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('the reused pid is named', result.stdout)

    def test_an_empty_child_list_is_reported_as_a_limit_not_as_all_nested(self):
        result = self.exercise('watch-empty')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('nesting-audit children=0 result=unavailable reason=-1\n', result.stderr)
        self.assertRegex(result.stderr, r'frostline-limit-hit name=guest-nesting-audit lane=lab3 pid=\d+ proc=DisplayHost '
                                        r'value=-1 limit=1024 real=none action=unavailable n=1 t_us=\d+\n')
        self.assertNotIn('all-nested', result.stderr)

    def test_nested_bootstrap_preserves_the_fd_until_the_guest_boundary(self):
        result = self.exercise('valid')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('guest proceeded with a private domain', result.stdout)
        self.assertRegex(result.stderr, r'linux-display guest-policy retained fd=\d+\n')   # #1023 review A

    def test_the_audit_names_only_a_running_child_that_skipped_the_nested_clone(self):
        result = self.exercise('audit')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('audit answers as expected', result.stdout)

    def test_the_watcher_leaves_a_serving_image_with_only_nested_guests_running(self):
        result = self.exercise('watch-nested')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('linux-display guest-policy nesting-audit children=1 result=all-nested\n', result.stderr)

    def test_the_watcher_kills_an_unnested_child_and_its_session_before_it_ends_the_image(self):
        began = time.monotonic()
        # the escapee and its child keep no pipe open, so the run returns when the image exits
        result = self.exercise('watch-raw')
        said = dict(line.split('=') for line in result.stdout.split())
        pids = [int(said['raw']), int(said['grand'])]
        for pid in pids:
            self.addCleanup(lambda pid=pid: self.running(pid) and os.kill(pid, signal.SIGKILL))
        self.assertEqual(result.returncode, 96, result.stderr)
        self.assertIn('linux-display guest-policy unconfined-child pid=%d children=2 killed=1\n' % pids[0], result.stderr)
        self.assertRegex(result.stderr, r'frostline-limit-hit name=guest-confinement-setup .*proc=unconfined-child ')
        self.assertLess(time.monotonic() - began, 14)
        deadline = time.monotonic() + 2
        while any(map(self.running, pids)) and time.monotonic() < deadline:
            time.sleep(0.02)   # SIGKILL is delivered before exit_group; the wait covers the scheduler only
        self.assertEqual([self.running(pid) for pid in pids], [False, False])

    def test_invalid_ruleset_fails_before_guest_exec(self):
        result = self.exercise('invalid')
        self.assertEqual(result.returncode, 96, result.stderr)
        self.assertIn('phase=restrict', result.stderr)
        self.assertIn('errno=77', result.stderr)  # Linux EBADFD
        # status, run show and doctor name the program that was not started and the error
        self.assertRegex(result.stderr, r'frostline-limit-hit name=guest-confinement-setup lane=lab3 pid=\d+ proc=guest '
                                        r'value=77 limit=0 real=none action=refused n=1 t_us=\d+\n')
        self.assertEqual(result.stdout, '')


RECEIPTS = r'''
#include <unistd.h>
long linux_display_spawn_child(const char *mldr, char *const *args, const char *pid_path, int publish);
int linux_display_wait_child_status(long child, long *waited_out);
long linux_display_clone_image(const char *mldr, char *const *args);
int linux_display_wait_image(long child, int kill_first);
int main(void) {
    char *segv[] = {"/bin/sh", "-c", "kill -SEGV $$", NULL};
    write(2, "x", 1);   /* the app's last byte, with no newline of its own */
    long app = linux_display_spawn_child("/bin/sh", segv, NULL, 1);
    if (app <= 0) return 70;
    write(2, "y", 1);
    linux_display_wait_child_status(app, NULL);
    write(2, "z", 1);
    long image = linux_display_clone_image("/bin/sh", segv);
    if (image <= 0) return 71;
    linux_display_wait_image(image, 0);
    return 0;
}
'''


# launcher.c's stamp hook, lifted out of launcher.c (which needs Mach headers) and built on glibc: funopen becomes fopencookie,
# and every write(2) the hook makes is copied to stdout with a NUL after it, so the test sees each write's bytes
STAMP_PRELUDE = r'''
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
static int (*stamp_shim_write)(void *, const char *, int);
static ssize_t stamp_shim(void *c, const char *b, size_t n) { return stamp_shim_write(c, b, (int)n); }
static FILE *funopen(const void *c, void *r, int (*w)(void *, const char *, int), void *s, void *cl) {
    (void)r; (void)s; (void)cl;
    stamp_shim_write = w;
    cookie_io_functions_t io = {0};
    io.write = stamp_shim;
    return fopencookie((void *)c, "w", io);
}
static ssize_t stamp_rec_write(int fd, const void *b, size_t n) {
    ssize_t r = write(fd, b, n);
    (void)!write(1, b, n);
    (void)!write(1, "", 1);
    return r;
}
#define write stamp_rec_write
'''

STAMP_MAIN = RECEIPTS.replace('int main(void) {', '''#undef write
int main(void) {
    ld_stamp_init();''')


def stamp_block():
    text = (ROOT / 'runtime/arm-display/launcher.c').read_text()
    start = text.index('static int ld_stamp_lock;')
    end = text.index('atexit(ld_stamp_atexit);\n}\n', start) + len('atexit(ld_stamp_atexit);\n}\n')
    return text[start:end]


@unittest.skipUnless(platform.system() == 'Linux' and platform.machine() == 'aarch64' and CC,
                     'requires Linux ARM and a native C compiler')
class LauncherReceiptLineTests(unittest.TestCase):
    def test_each_receipt_starts_its_own_line_after_an_unterminated_app_line(self):
        # SEC-2592 S4-1: the app shares stderr.log; a receipt glued to its unterminated last line was hidden from an anchored
        # reader, and Go leaves out a glued line over 8 KiB. The launcher ends any such line before it writes its own
        with tempfile.TemporaryDirectory() as work:
            src, exe = Path(work) / 'receipts.c', Path(work) / 'receipts'
            src.write_text(RECEIPTS)
            subprocess.run([CC, str(src), str(ROOT / 'runtime/arm-display/linux_child.c'), '-o', str(exe)],
                           check=True, capture_output=True, timeout=30)
            result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=20,
                                    env={**os.environ, 'FROSTLINE_LD_MONO': '0'})
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stderr.split('\n')
        self.assertEqual(lines[0::2], ['x', 'y', 'z', ''], result.stderr)
        launched, real, image = lines[1::2]
        app = launched.removeprefix('linux-display launched actual-child pid=')
        self.assertTrue(app.isdigit(), launched)
        self.assertRegex(real, r'\Alinux-display real-child pid=%s waited=%s status=[0-9a-f]+\Z' % (app, app))
        self.assertRegex(image, r'\Alinux-display bootstrap-stage image pid=(\d+) waited=\1 status=[0-9a-f]+ killed=0\Z')

    def test_with_the_stamp_each_receipt_and_its_leading_newline_are_one_write(self):
        # SEC-2592-delta D5: with mono_us on, launcher.c's stamp hook wrote a receipt's leading newline as a write(2) of its
        # own, and a guest's write could land between it and the receipt. A lone newline now waits for the line after it
        with tempfile.TemporaryDirectory() as work:
            src, exe = Path(work) / 'stamp.c', Path(work) / 'stamp'
            src.write_text(STAMP_PRELUDE + stamp_block() + STAMP_MAIN)
            subprocess.run([CC, str(src), str(ROOT / 'runtime/arm-display/linux_child.c'), '-o', str(exe)],
                           check=True, capture_output=True, timeout=30)
            result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=20,
                                    env={k: v for k, v in os.environ.items() if k != 'FROSTLINE_LD_MONO'})
        self.assertEqual(result.returncode, 0, result.stderr)
        writes = [w for w in result.stdout.split('\0') if w]
        receipts = [w for w in writes if 'linux-display ' in w]
        self.assertEqual(len(receipts), 3, writes)
        for w in receipts:
            self.assertRegex(w, r'\A\nlinux-display [^\n]* mono_us=\d+\n\Z', writes)
        self.assertNotIn('\n', [w for w in writes if w not in receipts], writes)
        lines = result.stderr.split('\n')
        self.assertEqual(lines[0::2], ['x', 'y', 'z', ''], result.stderr)
        self.assertRegex(lines[3], r'\Alinux-display real-child pid=(\d+) waited=\1 status=[0-9a-f]+ mono_us=\d+\Z')
