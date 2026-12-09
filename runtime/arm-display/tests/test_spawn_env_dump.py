"""metal-16 (AUDIT-spawn-env-dumps fix 2): the hosted jobs' frames/<job>-spawn-env.txt (linux_child.c
linux_display_clone_image_redirect_envp) writes NAME=<n bytes> for the variables that can carry a caller's or a test's
data: FROSTLINE_SECRET_*, __mldr_secret*, FROSTLINE_CHILD_ENV_* and FROSTLINE_GLASS_VS_TOKEN. Every other variable stays
verbatim (lab diagnostics read them). spawn_env_dump.h is built with the host cc under AddressSanitizer."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

PROGRAM = r'''
#include <stdio.h>
#include <string.h>
#include "spawn_env_dump.h"
int main(int argc, char **argv) {
    char line[64];   /* small: long names and values are cut, never overrun */
    for (int i = 1; i < argc; i++) { int n = fl_spawn_env_line(argv[i], line, (int)sizeof(line)); fwrite(line, 1, (size_t)n, stdout); }
    return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
class SpawnEnvDumpTest(unittest.TestCase):
    def dump(self, *entries):
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 't.c', Path(d) / 't'
            src.write_text(PROGRAM)
            build = subprocess.run(['cc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-g', '-fsanitize=address,undefined',
                                    '-fno-sanitize-recover=all', '-I', str(HERE.parent), str(src), '-o', str(exe)],
                                   capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe), *entries], capture_output=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            return run.stdout.decode('utf-8', 'replace').splitlines()

    def test_caller_data_is_masked_by_length(self):
        self.assertEqual(self.dump('FROSTLINE_CHILD_ENV_API_TOKEN=hunter2-value', 'FROSTLINE_SECRET_ENV_FILE=/frames/.fl-child-env',
                                   'FROSTLINE_SECRET_ARGS_FILE=/frames/.fl-child-args', '__mldr_secret_argv=0123456789abcdef:6869',
                                   'FROSTLINE_GLASS_VS_TOKEN=abc', 'FROSTLINE_CHILD_ENV_EMPTY=', 'FROSTLINE_CHILD_ENV_X=café'), [
            'FROSTLINE_CHILD_ENV_API_TOKEN=<13 bytes>', 'FROSTLINE_SECRET_ENV_FILE=<21 bytes>', 'FROSTLINE_SECRET_ARGS_FILE=<22 bytes>',
            '__mldr_secret_argv=<21 bytes>', 'FROSTLINE_GLASS_VS_TOKEN=<3 bytes>', 'FROSTLINE_CHILD_ENV_EMPTY=<0 bytes>',
            'FROSTLINE_CHILD_ENV_X=<5 bytes>'])

    def test_everything_else_is_verbatim(self):
        entries = ['PATH=/usr/bin', 'LINUX_DISPLAY_DAEMONS=a|b', 'DYLD_INSERT_LIBRARIES=/x.dylib', '__mldr_sockpath=/s',
                   'FROSTLINE_GLASS_VS_TOKENS=not-the-token', 'NOEQUALS', 'XFROSTLINE_SECRET_A=1']
        self.assertEqual(self.dump(*entries), entries)

    def test_long_entries_are_cut_inside_the_line(self):
        out = self.dump('A=' + 'x' * 500, 'FROSTLINE_CHILD_ENV_' + 'N' * 100 + '=' + 'v' * 70000)
        self.assertEqual(out[0], 'A=' + 'x' * 60)
        self.assertTrue(out[1].endswith(' bytes>'), out[1])
        self.assertLessEqual(len(out[1]), 62)
        self.assertNotIn('v', out[1].split('=')[-1].replace(' bytes>', ''))


if __name__ == '__main__':
    unittest.main()
