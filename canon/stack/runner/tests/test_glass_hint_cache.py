"""lab 3 v174 (review of #1099, M5): runtime/arm-display/glass/hint_cache.h, DisplayHost's decision to look up and re-read the glass hint files,
driven with real files on the host (cc). Checks the directory shortcut and its 1 s full check, file identity in the signature
(an atomic replacement with an equal mtime and size), clearing when the last file goes, and the primary-file prerequisite (a
file outside the watched directory is never shortcut). No Apple frameworks or Darling."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISPLAY = HERE.parents[3] / 'runtime/arm-display'   # in the repository; a buildkit-only copy has no runtime sources

PROGRAM = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "glass/hint_cache.h"

static char DIR_[256], HINTS[300], OLD[300], TMP[300];
static uint64_t now_ns;   /* the test's clock: the 1 s full check is about this, not the file times */
static int parses, clears, skips;
static fg_hint_cache hc;

static long mtime_of(const struct stat *st) { return (long)st->st_mtim.tv_sec * 1000000000L + st->st_mtim.tv_nsec; }
/* glass_ca.c fg_load_hints, minus the parser: returns the step taken (-1 skipped by the directory shortcut) */
static int check(void) {
    struct stat st, ds;
    if (hc.dir_cache) {
        long dm = stat(DIR_, &ds) ? -2 : mtime_of(&ds);
        if (fg_hint_dir_unchanged(&hc, dm, now_ns)) { skips++; return -1; }
    }
    const char *hp = HINTS;
    if (stat(hp, &st)) { hp = OLD; if (stat(hp, &st)) hp = NULL; }
    fg_hint_sig sig; memset(&sig, 0, sizeof(sig));
    if (hp) fg_hint_sig_add(&sig, (unsigned long)mtime_of(&st), (long)st.st_size, (unsigned long)st.st_dev, (unsigned long)st.st_ino);
    int plan = fg_hint_decide(&hc, now_ns, hp != NULL, hp == HINTS, &sig);
    if (plan == FG_HINT_PARSE) { parses++; fg_hint_parsed(&hc, &sig); }
    if (plan == FG_HINT_CLEAR) clears++;
    return plan;
}
static void put(const char *path, const char *text) {   /* the writers' tmp + rename */
    FILE *f = fopen(TMP, "w"); assert(f); fputs(text, f); fclose(f); assert(!rename(TMP, path));
}
static void set_mtime(const char *path, const struct timespec *t) {
    struct timespec ts[2] = {*t, *t}; assert(!utimensat(AT_FDCWD, path, ts, 0));
}
static void restore_dir_mtime(const struct timespec *t) { set_mtime(DIR_, t); }

static void run(int dir_cache, const char *base) {
    snprintf(DIR_, sizeof(DIR_), "%s/tmp%d", base, dir_cache); mkdir(DIR_, 0755);
    snprintf(HINTS, sizeof(HINTS), "%s/frostline-glass-hints.txt", DIR_);
    snprintf(OLD, sizeof(OLD), "%s/old%d-frostline-glass-hints.txt", base, dir_cache);
    snprintf(TMP, sizeof(TMP), "%s/.tmp", DIR_);
    fg_hint_cache_init(&hc, dir_cache); now_ns = 5000000000ull; parses = clears = skips = 0;
    struct stat st;

    /* no file at all: nothing held, nothing to clear */
    assert(check() == FG_HINT_KEEP && parses == 0 && clears == 0);
    /* the app writes its file: parsed */
    put(HINTS, "A 1\nG 1 2 3 4 1 1 0\n");
    now_ns += 100000000; assert(check() == FG_HINT_PARSE && parses == 1);
    /* unchanged inside 1 s: the shortcut skips (cache on) or the signature keeps (cache off) */
    now_ns += 100000000; assert(check() == (dir_cache ? -1 : FG_HINT_KEEP));
    /* an atomic replacement with the same size and mtime, and the directory's mtime put back as well: identity tells */
    assert(!stat(HINTS, &st)); struct timespec fm = st.st_mtim; assert(!stat(DIR_, &st)); struct timespec dmt = st.st_mtim;
    put(HINTS, "A 1\nG 9 9 9 9 1 1 0\n"); set_mtime(HINTS, &fm); restore_dir_mtime(&dmt);
    now_ns += 100000000;
    if (dir_cache) assert(check() == -1);              /* the directory shortcut cannot see it inside the second... */
    now_ns += 1000000000; assert(check() == FG_HINT_PARSE && parses == 2);   /* ...the 1 s full check does, by inode */
    /* same-size in-place rewrite, new mtime, directory untouched: found at the 1 s full check */
    assert(!stat(DIR_, &st)); dmt = st.st_mtim;
    { FILE *f = fopen(HINTS, "r+"); assert(f); fputs("A 2", f); fclose(f); }
    struct timespec later = fm; later.tv_sec += 7; set_mtime(HINTS, &later); restore_dir_mtime(&dmt);
    now_ns += 100000000;
    if (dir_cache) assert(check() == -1);
    now_ns += 1000000000; assert(check() == FG_HINT_PARSE && parses == 3);
    /* the last file goes: the held hints are cleared once, then nothing to do. Checked after the 1 s full check is due: with
     * coarse filesystem timestamps the unlink can land in the same directory-mtime tick as the first write (MEASURED under
     * pr_check's scratch), and the shortcut then waits for that check, which is the bound the design gives. */
    assert(!unlink(HINTS));
    now_ns += 1000000000; assert(check() == FG_HINT_CLEAR && clears == 1);
    now_ns += 100000000; assert(check() == FG_HINT_KEEP && clears == 1);
    /* only the fallback file (outside the directory): parsed, and never shortcut while it is the source */
    put(OLD, "A 1\nG 5 5 5 5 1 1 0\n");
    now_ns += 100000000; assert(check() == FG_HINT_PARSE && parses == 4);
    int before = skips;
    now_ns += 100000000; assert(check() == FG_HINT_KEEP);
    put(OLD, "A 1\nG 6 6 6 6 1 1 0 extra\n");   /* its own directory changed, the watched one did not */
    now_ns += 100000000; assert(check() == FG_HINT_PARSE && parses == 5 && skips == before);
    assert(!unlink(OLD));
    now_ns += 100000000; assert(check() == FG_HINT_CLEAR && clears == 2);
    printf("dir_cache=%d ok parses=%d clears=%d skips=%d\n", dir_cache, parses, clears, skips);
}

int main(int argc, char **argv) {
    assert(argc == 2);
    run(1, argv[1]);
    run(0, argv[1]);
    return 0;
}
'''


class HintCacheTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    @unittest.skipUnless((DISPLAY / 'glass/hint_cache.h').is_file(), 'runtime sources are outside this copy')
    def test_identity_last_file_and_shortcut(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 't.c'; exe = Path(d) / 't'; work = Path(d) / 'w'; work.mkdir()
            src.write_text(PROGRAM)
            build = subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-g', '-fsanitize=address,undefined',
                                    '-fno-sanitize-recover=all', '-I', str(DISPLAY), str(src), '-o', str(exe)],
                                   capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe), str(work)], capture_output=True, text=True, timeout=60, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual(run.stdout.split(), ['dir_cache=1', 'ok', 'parses=5', 'clears=2', 'skips=3',
                                                  'dir_cache=0', 'ok', 'parses=5', 'clears=2', 'skips=0'])


if __name__ == '__main__':
    unittest.main()
