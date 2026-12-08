#!/usr/bin/env bash
# D304: execve of a #! script builds mldr's argv inside its alloca'd array. The real block of sys_execve, from
# "// Count original arguments" to "argvp = modargvp;", is compiled under AddressSanitizer with the caller's argv as the
# only input; before D304 it read one entry past the caller's NULL and wrote one slot past the array.
set -euo pipefail
darling=$(realpath "${1:?usage: run_execve_script_argv_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
src="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/process/execve.c"
block=$(awk '/\/\/ Count original arguments/ && !seen {on=1; seen=1} on {print} on && /argvp = modargvp;/ {exit}' "$src")
[ -n "$block" ] || { echo "FAIL: script argv block not found in $src" >&2; exit 1; }
{
    cat <<'HEAD'
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static const char *mldr_path = "/mldr";
static struct { char path[64]; } vc = { "/bin/sh" };
static void check(const char **out, const char **want)
{
    int k = 0;
    for (; want[k]; k++) {
        if (!out[k] || strcmp(out[k], want[k]) != 0) {
            fprintf(stderr, "FAIL entry %d: %s, want %s\n", k, out[k] ? out[k] : "(null)", want[k]);
            exit(1);
        }
    }
    if (out[k] != NULL) { fprintf(stderr, "FAIL entry %d is not NULL\n", k); exit(1); }
}
/* the caller's argv sits on the heap with nothing after its NULL, so a read past it is caught */
static const char **heap_argv(const char **v, int n)
{
    const char **h = malloc(sizeof(*h) * (n + 1));
    memcpy(h, v, sizeof(*h) * n);
    h[n] = NULL;
    return h;
}
static void run(const char **argvp, char *arg, const char *fname, const char **want)
{
    const char **modargvp;
    int i, j, len = 0, orig_argc = 0;
    (void)len; (void)orig_argc;
HEAD
    printf '%s\n' "$block"
    cat <<'TAIL'
    check(argvp, want);
}
int main(void)
{
    char shflag[] = "-e";
    const char *a3[] = { "script", "x", "y" };
    run(heap_argv(a3, 3), shflag, "/s.sh", (const char *[]){ "/mldr", "/bin/sh", "-e", "/s.sh", "x", "y", NULL });
    run(heap_argv(a3, 3), NULL, "/s.sh", (const char *[]){ "/mldr", "/bin/sh", "/s.sh", "x", "y", NULL });
    const char *a1[] = { "script" };
    run(heap_argv(a1, 1), shflag, "/s.sh", (const char *[]){ "/mldr", "/bin/sh", "-e", "/s.sh", NULL });
    /* an empty caller argv: no argv[0] to drop */
    run(heap_argv(a1, 0), shflag, "/s.sh", (const char *[]){ "/mldr", "/bin/sh", "-e", "/s.sh", NULL });
    puts("execve_script_argv ok");
    return 0;
}
TAIL
} > "$tmp/probe.c"
"${CC:-cc}" -std=gnu11 -g -O0 -fsanitize=address -fno-omit-frame-pointer -Wall -Wno-unused-variable -Wno-unused-but-set-variable "$tmp/probe.c" -o "$tmp/probe"
ASAN_OPTIONS=detect_leaks=0 "$tmp/probe"
echo 'PASS execve of a #! script builds its argv inside the array (no read past argv, no write past the alloca)'
