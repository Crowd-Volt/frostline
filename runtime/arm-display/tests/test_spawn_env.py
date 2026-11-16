"""lab 2 t70 (pre-integration review 4.36, #452): spawn_env.h ownership and the C180 Indium environment, built with the host cc
under AddressSanitizer/LeakSanitizer. A leaked owned string or vector fails the run (LeakSanitizer exits non-zero).
No Apple frameworks or Mach calls."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

PROGRAM = r'''
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static int fail_after = -1;   /* malloc failure injection for denv_set: fail when it reaches 0 */
static void *test_malloc(size_t n) { if (fail_after == 0) return NULL; if (fail_after > 0) fail_after--; return malloc(n); }
#define malloc test_malloc
#include "spawn_env.h"
#undef malloc

static char *BASE[] = {
    "PATH=/usr/bin", "HOME=/var/root",
    "FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_VK_ICD=/frostline-vulkan/lvp.json",
    "FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_SHADER_CACHE=/tmp/indium",
    "FROSTLINE_CHILD_ENV_OTHER=1",
    "FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_NOVALUE",
};
#define NB ((int)(sizeof(BASE) / sizeof(BASE[0])))

static int run_case(const char *name, const char *uind, int extra, int inject, int want_rc, int want_added) {
    struct denv e;
    if (denv_init(&e, BASE, NB, extra)) { printf("%s init-failed\n", name); return 1; }
    /* an owned value replaced twice: both earlier copies must be freed (the pre-t70 denv_unset dropped them) */
    if (denv_set(&e, "XPC_SERVICE_NAME", "a") || denv_set(&e, "XPC_SERVICE_NAME", "bb")) { denv_release(&e); return want_rc == -2 ? 0 : 1; }
    /* replacing a borrowed base value must not free it */
    if (denv_set(&e, "HOME", "/tmp/h")) { denv_release(&e); return want_rc == -2 ? 0 : 1; }
    fail_after = inject;
    int added = -9, rc = denv_add_uitarget_indium(&e, uind, &added);
    fail_after = -1;
    int ok = rc == want_rc && (rc != 0 || added == want_added);
    if (ok && rc == 0 && want_added > 0) {
        const char *v = denv_get(&e, "FROSTLINE_INDIUM_VK_ICD"), *c = denv_get(&e, "FROSTLINE_INDIUM_SHADER_CACHE");
        ok = v && !strcmp(v, "/frostline-vulkan/lvp.json") && c && !strcmp(c, "/tmp/indium") && !denv_get(&e, "OTHER");
    }
    if (ok) ok = !strcmp(denv_get(&e, "XPC_SERVICE_NAME"), "bb") && !strcmp(denv_get(&e, "HOME"), "/tmp/h") && !strcmp(BASE[1], "HOME=/var/root");
    printf("%s rc=%d added=%d %s\n", name, rc, added, ok ? "ok" : "MISMATCH");
    denv_release(&e);   /* every path, as daemon_spawn's env_fail does */
    return !ok;
}

int main(void) {
    int bad = 0;
    bad |= run_case("not-this-job", NULL, 16, -1, 0, 0);
    bad |= run_case("empty-value", "", 16, -1, 0, 0);
    bad |= run_case("layer", "/usr/lib/libFrostlineIndiumMetal.dylib", 16, -1, 0, 2);
    bad |= run_case("refused-path", "/tmp/evil.dylib", 16, -1, -1, 0);
    bad |= run_case("vector-full", "/usr/lib/libFrostlineIndiumMetal.dylib", 2, -1, -2, 0);
    bad |= run_case("malloc-fails-2nd", "/usr/lib/libFrostlineIndiumMetal.dylib", 16, 1, -2, 0);
    for (int i = 0; i < 1000; i++) {   /* repeated refusals: LeakSanitizer sees any per-refusal leak */
        struct denv e; if (denv_init(&e, BASE, NB, 8)) return 1;
        denv_set(&e, "A", "1"); int a; if (denv_add_uitarget_indium(&e, "/x", &a) != -1) bad = 1; denv_release(&e);
    }
    return bad;
}
'''


class SpawnEnvTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_ownership_and_indium_table(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 't.c'; exe = Path(d) / 't'
            src.write_text(PROGRAM)
            build = subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-g',
                                    '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-I', str(HERE.parent),
                                    str(src), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60,
                                 env={'ASAN_OPTIONS': 'detect_leaks=1', 'PATH': '/usr/bin:/bin'})
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            lines = dict(l.split(' ', 1) for l in run.stdout.splitlines())
            self.assertEqual(set(lines), {'not-this-job', 'empty-value', 'layer', 'refused-path', 'vector-full', 'malloc-fails-2nd'})
            self.assertTrue(all(v.endswith(' ok') for v in lines.values()), run.stdout)


if __name__ == '__main__':
    unittest.main()
