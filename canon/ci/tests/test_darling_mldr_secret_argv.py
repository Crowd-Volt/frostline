"""D320 (series 0300, metal-16): mldr keeps `up --secret-arg` values out of the Linux arg region.

Every Linux command line of the launch chain carries @fl-secret:<nonce>:<n> in place of each value (/proc/<pid>/cmdline is
readable by every account: MEASURED lab 7, another account read the values in three of the app's processes). DisplayHost hands
the values to the app's mldr in __mldr_secret_argv ("<nonce>:<hex0>,<hex1>,..."). mldr decodes them into one private anonymous
mapping and points the guest argv entries that are exactly a placeholder of that nonce at them; the arg region (what /proc shows)
keeps the placeholder, because setup_stack64 stores the argv pointers and copies no strings. The header then removes the
variable itself: its bytes in the env region are wiped, its pointer leaves envp, and envc is counted again. mldr's generic removal
loop could not do it: setup_space's unset_special_env (glibc unsetenv) shortens the envp array in place without changing envc,
so the loop walked a stale count (MEASURED lab 7: strlen(NULL), every --secret-arg launch ended in SIGSEGV).

The substitution is the series' own src/startup/mldr/secret_argv.h, cut out of the 0300 patch and built with the host cc under
AddressSanitizer against an argv laid out as the kernel lays it out (one contiguous string block). The last tests tie it to
mldr.c: it runs after the argv shift and before the envp scan, and the variable is on the removal list."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
SERIES = REPO / 'canon/darling/series'
PATCH = SERIES / '0300-D320-mldr-keeps-secret-launch-arguments-out-of-the-linux-arg-region.patch'
CC = shutil.which('cc')
NONCE = '0123456789abcdef'


def new_file(patch_text, rel):
    """the whole text of a file the patch adds"""
    lines, take, out = patch_text.split('\n'), False, []
    for i, line in enumerate(lines):
        if line.startswith('diff --git '):
            take = line == 'diff --git a/%s b/%s' % (rel, rel)
            continue
        if take and line.startswith('+') and not line.startswith('+++ '):
            out.append(line[1:])
    return '\n'.join(out) + '\n'


def file_hunks(patch_text, rel):
    m = re.search(r'^diff --git a/%s b/%s\n(.*?)(?=^diff --git |\Z)' % (re.escape(rel), re.escape(rel)), patch_text, re.M | re.S)
    return m.group(1) if m else ''


HARNESS = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "secret_argv.h"

#define NONCE "0123456789abcdef"
static int bad;

/* argv as execve leaves it: every string in one block, pointers into it */
struct args { char *block; size_t size; char **argv; int argc; };
static struct args lay_out(const char **in) {
    struct args a = {0};
    while (in[a.argc]) a.size += strlen(in[a.argc++]) + 1;
    a.block = malloc(a.size);
    a.argv = calloc((size_t)a.argc + 1, sizeof(char *));
    char *p = a.block;
    for (int i = 0; i < a.argc; i++) { a.argv[i] = p; strcpy(p, in[i]); p += strlen(in[i]) + 1; }
    return a;
}
static int in_block(const struct args *a, const char *p) { return p >= a->block && p < a->block + a->size; }
static void check(int ok, const char *name) { printf("%s %s\n", name, ok ? "ok" : "FAIL"); if (!ok) bad = 1; }
static void release(struct args *a) { free(a->block); free(a->argv); }
static int run(const char *var, const char **in, struct args *out, const char **why) {
    const char *env[] = {"PATH=/usr/bin", var, "HOME=/var/root", NULL};
    if (!var) { env[1] = "HOME=/var/root"; env[2] = NULL; }
    struct args e = lay_out(env);   /* the env region: writable, one block, as the kernel lays it out */
    size_t envc = (size_t)e.argc;
    *out = lay_out(in);
    *why = "-";
    int rc = mldr_secret_argv_apply(e.argv, &envc, (size_t)out->argc, out->argv, why);
    release(&e);
    return rc;
}

/* the variable leaves envp: its bytes in the env region are wiped, the pointers after it move down, envc is counted afresh.
   POS is the variable's index in ENV; STALE extra NULL slots follow the terminator and are counted in the envc mldr passes
   (setup_space's unset_special_env shortened the array with glibc unsetenv and left envc alone: MEASURED lab 7, strlen(NULL)) */
static void removal(const char **env, int pos, int stale, const char *name) {
    struct args e = lay_out(env);
    char **envp = calloc((size_t)e.argc + (size_t)stale + 1, sizeof(char *));
    memcpy(envp, e.argv, (size_t)e.argc * sizeof(char *));
    char *saved[16] = {0};
    memcpy(saved, envp, (size_t)e.argc * sizeof(char *));
    size_t envc = (size_t)e.argc + (size_t)stale, var_len = strlen(env[pos]);
    char *var_at = envp[pos];
    struct args a; const char *why = "-";
    const char *in[] = {"/app/App", "@fl-secret:" NONCE ":0", NULL};
    a = lay_out(in);
    int rc = mldr_secret_argv_apply(envp, &envc, (size_t)a.argc, a.argv, &why);
    int ok = rc == 0 && !strcmp(a.argv[1], "hunter2") && envc == (size_t)e.argc - 1;
    for (size_t i = 0; i < var_len; i++) ok = ok && var_at[i] == '\0';             /* wiped where it was */
    ok = ok && memmem(e.block, e.size, "__mldr_secret_argv", 18) == NULL && memmem(e.block, e.size, "68756e", 6) == NULL;
    for (int i = 0, j = 0; i < e.argc; i++) {                                         /* the rest in order, untouched */
        if (i == pos) continue;
        ok = ok && envp[j] == saved[i] && !strcmp(envp[j], env[i]);
        j++;
    }
    for (int i = e.argc - 1; i <= e.argc + stale; i++) ok = ok && envp[i] == NULL;
    check(ok, name);
    free(envp); release(&e); release(&a);
}

int main(void) {
    struct args a; const char *why;
    /* two values in order, plain arguments between and around them */
    const char *two[] = {"/app/App", "-p", "@fl-secret:" NONCE ":0", "plain", "@fl-secret:" NONCE ":1", "-z", NULL};
    char *before = NULL;
    int rc = run("__mldr_secret_argv=" NONCE ":68756e74657232,3432", two, &a, &why);
    before = malloc(a.size); memcpy(before, a.block, a.size);
    check(rc == 0 && !strcmp(a.argv[2], "hunter2") && !strcmp(a.argv[4], "42"), "two-in-order");
    check(!strcmp(a.argv[0], "/app/App") && !strcmp(a.argv[1], "-p") && !strcmp(a.argv[3], "plain") && !strcmp(a.argv[5], "-z")
          && in_block(&a, a.argv[1]) && in_block(&a, a.argv[3]), "plain-untouched");
    check(!in_block(&a, a.argv[2]) && !in_block(&a, a.argv[4]), "values-outside-arg-region");
    check(!memcmp(before, a.block, a.size) && memmem(a.block, a.size, "@fl-secret:" NONCE ":0", 29) != NULL
          && memmem(a.block, a.size, "hunter2", 7) == NULL, "arg-region-keeps-placeholder");
    check(a.argv[6] == NULL, "argv-terminated");
    free(before); release(&a);

    /* a value with spaces, quotes, UTF-8 and a newline; the same value twice */
    const char *odd[] = {"/app/App", "@fl-secret:" NONCE ":0", "@fl-secret:" NONCE ":0", NULL};
    const char *want = "a b \"q\" 's' caf\xc3\xa9 \xe2\x98\x83\nline";
    char var[512] = "__mldr_secret_argv=" NONCE ":";
    for (const unsigned char *p = (const unsigned char *)want; *p; p++) sprintf(var + strlen(var), "%02x", *p);
    rc = run(var, odd, &a, &why);
    check(rc == 0 && !strcmp(a.argv[1], want) && a.argv[2] == a.argv[1], "any-byte-but-nul");
    release(&a);

    /* an empty value */
    const char *empty[] = {"/app/App", "@fl-secret:" NONCE ":1", "@fl-secret:" NONCE ":0", NULL};
    rc = run("__mldr_secret_argv=" NONCE ":,78", empty, &a, &why);
    check(rc == 0 && !strcmp(a.argv[1], "x") && !strcmp(a.argv[2], ""), "empty-value");
    release(&a);

    /* a placeholder of another nonce, or not exactly a placeholder, is an ordinary argument */
    const char *other[] = {"/app/App", "@fl-secret:fedcba9876543210:0", "x@fl-secret:" NONCE ":0", "@fl-secret:" NONCE,
                           "@fl-secret:" NONCE "0", "@fl-secret:", NULL};
    rc = run("__mldr_secret_argv=" NONCE ":78", other, &a, &why);
    check(rc == 0 && !strcmp(a.argv[1], "@fl-secret:fedcba9876543210:0") && in_block(&a, a.argv[1]) && in_block(&a, a.argv[2])
          && in_block(&a, a.argv[3]) && in_block(&a, a.argv[4]) && in_block(&a, a.argv[5]), "other-nonce-untouched");
    release(&a);

    /* no variable: nothing changes, placeholders included */
    rc = run(NULL, two, &a, &why);
    check(rc == 0 && !strcmp(a.argv[2], "@fl-secret:" NONCE ":0") && in_block(&a, a.argv[2]), "no-variable");
    release(&a);

    /* a placeholder of this nonce without a value: refused, the reason names no value */
    const char *missing[][3] = {{"/app/App", "@fl-secret:" NONCE ":2", NULL}, {"/app/App", "@fl-secret:" NONCE ":", NULL},
                                {"/app/App", "@fl-secret:" NONCE ":01", NULL}, {"/app/App", "@fl-secret:" NONCE ":1x", NULL},
                                {"/app/App", "@fl-secret:" NONCE ":99999999999999999999", NULL}};
    for (int i = 0; i < 5; i++) {
        rc = run("__mldr_secret_argv=" NONCE ":68756e74657232,3432", missing[i], &a, &why);
        check(rc == -1 && !strcmp(why, "placeholder-without-value") && !strstr(why, "hunter"), "missing-value");
        release(&a);
    }

    /* a malformed variable: refused */
    const char *malformed[] = {
        "__mldr_secret_argv=",                                  /* no nonce */
        "__mldr_secret_argv=" NONCE,                            /* no ':' */
        "__mldr_secret_argv=0123456789ABCDEF:78",               /* uppercase nonce */
        "__mldr_secret_argv=0123456789abcde:78",                /* short nonce */
        "__mldr_secret_argv=" NONCE ":787",                     /* odd length */
        "__mldr_secret_argv=" NONCE ":7g",                      /* not hex */
        "__mldr_secret_argv=" NONCE ":7A",                      /* uppercase */
        "__mldr_secret_argv=" NONCE ":7800",                    /* a NUL byte */
        "__mldr_secret_argv=" NONCE ":78;79",                   /* another separator */
    };
    for (size_t i = 0; i < sizeof(malformed) / sizeof(*malformed); i++) {
        rc = run(malformed[i], two, &a, &why);
        check(rc == -1 && !strcmp(why, "malformed"), "malformed");
        release(&a);
    }
    /* too many values */
    {
        size_t n = 4097, len = 19 + 17 + n * 3;
        char *big = malloc(len + 1);
        strcpy(big, "__mldr_secret_argv=" NONCE ":");
        for (size_t i = 0; i < n; i++) strcat(big, i ? ",78" : "78");
        rc = run(big, two, &a, &why);
        check(rc == -1 && !strcmp(why, "malformed"), "too-many");
        release(&a); free(big);
    }
    /* two copies of the variable: refused, never one of them silently */
    {
        const char *env[] = {"__mldr_secret_argv=" NONCE ":78", "__mldr_secret_argv=" NONCE ":79", NULL};
        struct args e = lay_out(env);
        size_t envc = 2;
        a = lay_out(two);
        rc = mldr_secret_argv_apply(e.argv, &envc, (size_t)a.argc, a.argv, &why);
        check(rc == -1 && !strcmp(why, "duplicate"), "duplicate");
        release(&a); release(&e);
    }

    /* the variable leaves the env region and envp: last (DisplayHost's setenv appends it), in the middle, first, alone,
       each also with the stale envc unset_special_env leaves */
    {
        const char *last[] = {"PATH=/usr/bin", "HOME=/var/root", "__mldr_secret_argv=" NONCE ":68756e74657232", NULL};
        const char *middle[] = {"PATH=/usr/bin", "__mldr_secret_argv=" NONCE ":68756e74657232", "HOME=/var/root", "TMPDIR=/tmp/", NULL};
        const char *first[] = {"__mldr_secret_argv=" NONCE ":68756e74657232", "PATH=/usr/bin", NULL};
        const char *alone[] = {"__mldr_secret_argv=" NONCE ":68756e74657232", NULL};
        removal(last, 2, 0, "removed-last");
        removal(last, 2, 4, "removed-last-stale-envc");
        removal(middle, 1, 0, "removed-middle");
        removal(middle, 1, 4, "removed-middle-stale-envc");
        removal(first, 0, 1, "removed-first-stale-envc");
        removal(alone, 0, 0, "removed-alone");
    }
    /* no variable: envp and envc stay as they were */
    {
        const char *env[] = {"PATH=/usr/bin", "HOME=/var/root", NULL};
        struct args e = lay_out(env);
        char *p0 = e.argv[0], *p1 = e.argv[1];
        size_t envc = 2;
        a = lay_out(two);
        rc = mldr_secret_argv_apply(e.argv, &envc, (size_t)a.argc, a.argv, &why);
        check(rc == 0 && envc == 2 && e.argv[0] == p0 && e.argv[1] == p1 && e.argv[2] == NULL, "no-variable-envp-unchanged");
        release(&a); release(&e);
    }
    return bad;
}
'''


@unittest.skipUnless(CC, 'no host cc')
class MldrSecretArgv(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patch = PATCH.read_text()

    def test_substitution_cases(self):
        header = new_file(self.patch, 'src/startup/mldr/secret_argv.h')
        self.assertIn('mldr_secret_argv_apply', header)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'secret_argv.h').write_text(header)
            (Path(d) / 't.c').write_text(HARNESS)
            build = subprocess.run([CC, '-std=gnu11', '-D_GNU_SOURCE', '-Wall', '-Wextra', '-Werror', '-g', '-fsanitize=address,undefined',
                                    '-fno-sanitize-recover=all', '-I', d, str(Path(d) / 't.c'), '-o', str(Path(d) / 't')],
                                   capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(Path(d) / 't')], capture_output=True, text=True, timeout=60,
                                 env={'ASAN_OPTIONS': 'detect_leaks=0', 'PATH': '/usr/bin:/bin'})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertNotIn('FAIL', run.stdout)
        self.assertEqual(run.stdout.count(' ok'), 32, run.stdout)

    def test_mldr_substitutes_after_the_argv_shift_and_before_the_envp_scan(self):
        hunks = file_hunks(self.patch, 'src/startup/mldr/mldr.c')
        self.assertIn('+#include "secret_argv.h"', hunks.replace('   // Darling D320: mldr_secret_argv_apply', ''))
        added = [line[1:] for line in hunks.split('\n') if line.startswith('+')]
        self.assertTrue(any(line.strip().startswith('ENV_VAR_MATCHES("__mldr_secret_argv=")') for line in added), added)
        # the call hands envc by address: the header counts it again after removing the variable (stale after unsetenv)
        self.assertIn('mldr_secret_argv_apply(mldr_load_results.envp, &mldr_load_results.envc,', '\n'.join(added))
        context = '\n'.join(line[1:] for line in hunks.split('\n') if line[:1] in (' ', '+'))
        shift = context.index('\t\tvchroot_unexpand_interpreter(&mldr_load_results);')   # just after the argv shift
        call = context.index('mldr_secret_argv_apply(')
        scan = context.index('// adjust envp (remove special mldr variables)')
        self.assertLess(shift, call)
        self.assertLess(call, scan)
        code = [line.split('//')[0] for line in added + new_file(self.patch, 'src/startup/mldr/secret_argv.h').split('\n')]
        self.assertFalse([line for line in code if 'prctl(' in line or 'PR_SET_MM' in line])   # never rewrite the arg region bounds

    def test_the_patch_is_frostline_authored(self):
        self.assertIn('From: The Frostline authors <authors@frostline.invalid>', self.patch)
        self.assertIn('(D320)', self.patch)


if __name__ == '__main__':
    unittest.main()
