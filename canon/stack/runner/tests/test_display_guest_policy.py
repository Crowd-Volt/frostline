"""Exercise the real ARM clone boundary with an inert Linux provider and guest."""

import platform
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[4]
CC = shutil.which('cc')
FIXTURE = r'''
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int linux_display_guest_policy(int retain);
int linux_display_argv(const char *, char *const *, const char *);
long linux_display_clone_image(const char *, char *const *);
int linux_display_wait_image(long, int);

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

    def exercise(self, mode):
        return subprocess.run([sys.executable, '-B', '-I', str(ROOT / 'runtime/arm-cpu-query/guest_policy.py'),
                               '--source-guard', str(ROOT / 'runtime/arm-cpu-query/source_guard.py'),
                               '--allow-output', str(self.outputs), '--display-bootstrap', str(self.provider),
                               '--', str(self.provider), 'bootstrap', mode],
                              text=True, capture_output=True, timeout=10)

    def test_nested_bootstrap_preserves_the_fd_until_the_guest_boundary(self):
        result = self.exercise('valid')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('guest proceeded with a private domain', result.stdout)
        self.assertRegex(result.stderr, r'linux-display guest-policy retained fd=\d+\n')   # #1023 review A

    def test_invalid_ruleset_fails_before_guest_exec(self):
        result = self.exercise('invalid')
        self.assertEqual(result.returncode, 96, result.stderr)
        self.assertIn('phase=restrict', result.stderr)
        self.assertIn('errno=77', result.stderr)  # Linux EBADFD
        # status, run show and doctor name the program that was not started and the error
        self.assertRegex(result.stderr, r'frostline-limit-hit name=guest-confinement-setup lane=lab3 pid=\d+ proc=guest '
                                        r'value=77 limit=0 real=none action=refused n=1 t_us=\d+\n')
        self.assertEqual(result.stdout, '')
