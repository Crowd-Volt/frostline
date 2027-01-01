"""secret_env_file.h, the `up --secret-env` values file launcher.c reads for the app child (frames/.fl-child-env), built with the host
cc under AddressSanitizer/LeakSanitizer. Whatever lies at the name is checked before a byte of it is used, nothing is set of a file
that is refused, no refusal names a value, and the file is removed whatever it held."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROGRAM = r'''
#include <stdio.h>
#include "secret_env_file.h"
extern char **environ;
int main(int argc, char **argv) {
    /* argv[1]: the file; its result, whether the file is gone, then every variable whose name begins with T_ */
    int count = -1; const char *why = "-";
    int bad = fl_secret_env_load(argv[1], &count, &why);
    if (bad) printf("refused %s count=%d", why, count); else printf("ok %d", count);
    struct stat st;
    struct rlimit core;
    printf(" removed=%d core=%d\n", lstat(argv[1], &st) != 0, getrlimit(RLIMIT_CORE, &core) || core.rlim_cur || core.rlim_max);
    for (char **e = environ; *e; e++) if (!strncmp(*e, "T_", 2)) printf("%s\n", *e);
    (void)argc;
    return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
class SecretEnvFileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.d.cleanup)
        src, cls.exe = Path(cls.d.name) / 't.c', Path(cls.d.name) / 't'
        src.write_text(PROGRAM)
        build = subprocess.run(['cc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-g', '-fsanitize=address,undefined',
                                '-fno-sanitize-recover=all', '-I', str(HERE.parent), str(src), '-o', str(cls.exe)],
                               capture_output=True, text=True)
        assert build.returncode == 0, build.stderr

    def setUp(self):
        self.path = Path(tempfile.mkdtemp(dir=self.d.name)) / '.fl-child-env'

    def load(self, data=None, mode=0o600):
        if data is not None:
            self.path.write_bytes(data)
            self.path.chmod(mode)
        run = subprocess.run([str(self.exe), str(self.path)], capture_output=True, text=True, timeout=60,
                             env={'ASAN_OPTIONS': 'detect_leaks=1', 'PATH': '/usr/bin:/bin', 'T_OLD': 'old'})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        said, *variables = run.stdout.splitlines()
        return said, set(variables) - {'T_OLD=old'}

    def test_every_line_becomes_a_variable(self):
        long = 'v' * 200_000   # one read by lines of 8 KiB cut such a value short
        said, got = self.load(('T_A\thunter2\nT_B\twith space = "q" caf\u00e9\nT_C\t\nT_OLD\tnew\nT_LONG\t%s\n' % long).encode())
        self.assertEqual(said, 'ok 5 removed=1 core=0')
        self.assertEqual(got, {'T_A=hunter2', 'T_B=with space = "q" caf\u00e9', 'T_C=', 'T_OLD=new', 'T_LONG=' + long})

    def test_of_a_file_that_is_not_right_nothing_is_set(self):
        for name, data in {'no tab': b'T_A\thunter2\nT_B\n', 'no name': b'T_A\thunter2\n\tx\n', 'a name with =': b'T_A\thunter2\nT=B\tx\n',
                           'no last line break': b'T_A\thunter2\nT_B\tx', 'a NUL': b'T_A\thunter2\nT_B\tx\0y\n',
                           'an empty line': b'T_A\thunter2\n\nT_B\tx\n'}.items():
            with self.subTest(name):
                self.assertEqual(self.load(data), ('refused format count=0 removed=1 core=0', set()))
        self.assertEqual(self.load(b''), ('refused size count=0 removed=1 core=0', set()))
        self.assertEqual(self.load(b'T_A\t' + b'x' * (2 << 20) + b'\n'), ('refused size count=0 removed=1 core=0', set()))

    def test_a_link_is_not_followed(self):
        target = self.path.with_name('target')
        target.write_text('T_A\thunter2\n')
        target.chmod(0o600)
        self.path.symlink_to(target)
        self.assertEqual(self.load(), ('refused unreadable count=0 removed=1 core=0', set()))
        self.assertTrue(target.exists())

    def test_what_is_no_file_is_not_read(self):
        os.mkfifo(self.path, 0o600)   # nobody writes to it: an open that waits would never come back
        self.assertEqual(self.load(), ('refused not-a-file count=0 removed=1 core=0', set()))
        self.path.mkdir()
        self.assertEqual(self.load(), ('refused not-a-file count=0 removed=0 core=0', set()))

    def test_a_file_that_others_may_read_is_not_the_runners(self):
        for mode in (0o640, 0o604, 0o620, 0o666):
            self.assertEqual(self.load(b'T_A\thunter2\n', mode), ('refused mode count=0 removed=1 core=0', set()))

    @unittest.skipUnless(shutil.which('unshare') and subprocess.run(['unshare', '-rU', 'true'], capture_output=True).returncode == 0,
                         'no user namespace of one\'s own')
    def test_another_accounts_file_is_not_read(self):
        # /etc/hostname's kind: root's, which this account cannot make. In a user namespace of our own it still is not ours
        theirs = next((p for p in (Path('/etc/shadow-'), Path('/etc/hostname'), Path('/etc/passwd')) if p.is_file() and os.access(p, os.R_OK)), None)
        if theirs is None or theirs.stat().st_uid == os.getuid():
            self.skipTest('no file of another account')
        run = subprocess.run(['unshare', '-rU', str(self.exe), str(theirs)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.stdout.splitlines()[0], 'refused owner count=0 removed=0 core=0', run.stderr)

    def test_a_missing_file(self):
        self.assertEqual(self.load(), ('refused missing count=0 removed=1 core=0', set()))


if __name__ == '__main__':
    unittest.main()
