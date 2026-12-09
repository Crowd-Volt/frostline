"""metal-16: secret_args_file.h, the `up --secret-arg` values file launcher.c reads for the app child (frames/.fl-child-args), built
with the host cc under AddressSanitizer/LeakSanitizer. It turns the file into the value of __mldr_secret_argv, refuses a
malformed or oversized file or a link without naming any value, and always removes the file. No Apple frameworks or Mach calls."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
NONCE = '0123456789abcdef'

PROGRAM = r'''
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include "secret_args_file.h"

int main(int argc, char **argv) {
    /* argv[1]: the file; prints "ok <count> <value>" or "refused <why> removed=<0|1>" */
    int count = -1; const char *why = "-";
    char *v = fl_secret_args_load(argv[1], &count, &why);
    int removed = access(argv[1], F_OK) != 0;
    if (v) printf("ok %d %s removed=%d\n", count, v, removed);
    else printf("refused %s removed=%d\n", why, removed);
    free(v);
    (void)argc;
    return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
class SecretArgsFileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.TemporaryDirectory()
        src, cls.exe = Path(cls.d.name) / 't.c', Path(cls.d.name) / 't'
        src.write_text(PROGRAM)
        build = subprocess.run(['cc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-g', '-fsanitize=address,undefined',
                                '-fno-sanitize-recover=all', '-I', str(HERE.parent), str(src), '-o', str(cls.exe)],
                               capture_output=True, text=True)
        assert build.returncode == 0, build.stderr

    @classmethod
    def tearDownClass(cls):
        cls.d.cleanup()

    def load(self, data, link=False):
        path = Path(self.d.name) / 'frames-child-args'
        if link:
            target = Path(self.d.name) / 'target'
            target.write_bytes(data)
            os.symlink(target, path)
        else:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, data)
            os.close(fd)
        run = subprocess.run([str(self.exe), str(path)], capture_output=True, text=True, timeout=60,
                             env={'ASAN_OPTIONS': 'detect_leaks=1', 'PATH': '/usr/bin:/bin'})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertFalse(os.path.lexists(path), 'the file is removed whatever it held')
        return run.stdout.strip()

    def test_values_become_the_mldr_variable(self):
        values = [b'hunter2', b'with space "q" \'s\' caf\xc3\xa9\nline', b'']
        text = '\n'.join([NONCE] + [v.hex() for v in values]) + '\n'
        self.assertEqual(self.load(text.encode()), 'ok 3 %s:%s removed=1' % (NONCE, ','.join(v.hex() for v in values)))

    def test_one_value(self):
        self.assertEqual(self.load(('%s\n%s\n' % (NONCE, b'x'.hex())).encode()), 'ok 1 %s:78 removed=1' % NONCE)

    def test_malformed_files_are_refused_without_values(self):
        cases = {
            'no-values': NONCE + '\n',
            'unterminated': NONCE + '\n7878',
            'nonce': NONCE.upper() + '\n78\n',
            'nonce-short': NONCE[:15] + '\n78\n',
            'odd-length': NONCE + '\n787\n',
            'not-hex': NONCE + '\n7G\n',
            'uppercase': NONCE + '\n7A\n',
            'nul': NONCE + '\n78\0\n',
            'empty': '',
            'count': NONCE + '\n' + '78\n' * 4097,
            'size': NONCE + '\n' + '78' * (48 * 1024) + '\n',
        }
        want = {'nonce-short': 'nonce', 'uppercase': 'not-hex', 'nul': 'not-hex', 'empty': 'size'}
        for name, text in cases.items():
            with self.subTest(name):
                out = self.load(text.encode())
                self.assertEqual(out, 'refused %s removed=1' % want.get(name, name))
                self.assertNotIn('78', out)

    def test_a_link_is_never_followed(self):
        self.assertEqual(self.load(('%s\n78\n' % NONCE).encode(), link=True), 'refused unreadable removed=1')

    def test_a_missing_file(self):
        run = subprocess.run([str(self.exe), str(Path(self.d.name) / 'absent')], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.stdout.strip(), 'refused missing removed=1')


if __name__ == '__main__':
    unittest.main()
