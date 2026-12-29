#!/usr/bin/env bash
# D360: a name missing from the device's own <root>/frames folder is ENOENT without a case-insensitive scan of that folder.
# The OLD source (the file before D360) and the NEW one run the same cases on one fixture, a frames folder of 6,600
# entries, as on a long-running device:
#  - scans: a miss directly in <root>/frames lists no folder in NEW (one in OLD); every other miss lists the same folders
#    in both: frames reached as frames/../x, a sibling frames2, a link named frames elsewhere, a folder named frames
#    deeper down, a folder inside frames, and a case variant (Frames) that folds to the real folder first.
#  - answers: return code and expanded path are equal in both, except a case variant of an existing name inside
#    <root>/frames, which OLD folded and NEW leaves missing (Frostline writes and reads that folder by exact name).
#  - readback failure (rf, a test hook in NEW): when /proc/self/fd cannot be read back, NEW lists frames exactly as OLD
#    did, so a case variant there still folds; a NEW that answered ENOENT on a failed readback fails these cases.
#  - time: the median frames miss in NEW is under 0.2 ms; OLD's is printed for the record (8-9 ms at 6.6k on shmem).
#  - the casefold function's own frame stays under 4.4 KB (it runs inside a stat).
# D449: a path that names what it means letter by letter is answered by one question before the walk. All of the above is asked of NEW without
# that question. With it every answer is the same one, a miss in <root>/frames lists no folder either, and a path costs one listing more than by
# the walk only when a name on it is there in another case alone: the question has listed that folder when it leaves the path to the walk.
set -euo pipefail
darling=$(realpath "${1:?usage: run_vchroot_frames_miss_test.sh DARLING_TREE}")
self=$(realpath "$0")
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
ulimit -c 0
rel=src/external/xnu/darling/src/libsystem_kernel/emulation/src/linux_premigration/vchroot_userspace.c
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
mkdir -p "$tmp/darling" "$tmp/old" "$tmp/new"
ln -s "$emu/include" "$tmp/darling/emulation"
cp "$darling/$rel" "$tmp/new/vchroot_userspace.c"
d360=$(git -C "$darling" log -1 --format=%H --grep='(D360)' -- "$rel" 2>/dev/null || true)
if [ -n "$d360" ]; then
    git -C "$darling" show "$d360^:$rel" > "$tmp/old/vchroot_userspace.c"
else
    # a squashed-base tree (labctl canary-lite/overlay): reverse-apply the series' own D360 patch to the current file
    patchfile=$(ls "$(dirname "$self")"/../series/*-D360-*.patch 2>/dev/null | head -1)
    [ -n "$patchfile" ] || { echo 'FAIL vchroot frames miss: no D360 commit and no D360 series patch to reverse-apply' >&2; exit 1; }
    mkdir -p "$tmp/rev/$(dirname "$rel")"
    cp "$darling/$rel" "$tmp/rev/$rel"
    if patch -R -p1 -f -s --no-backup-if-mismatch -d "$tmp/rev" < "$patchfile" >/dev/null 2>&1; then
        cp "$tmp/rev/$rel" "$tmp/old/vchroot_userspace.c"
    else
        echo 'vchroot frames miss NO-TEST-RUN: D360 is folded into a squashed base and its patch no longer reverse-applies; the full compare runs in native-checks' >&2
        exit 0
    fi
fi
if grep -q 'D360' "$tmp/old/vchroot_userspace.c" || ! grep -q 'D360' "$tmp/new/vchroot_userspace.c"; then
    echo 'FAIL vchroot frames miss: the old source has D360 or the new one lacks it' >&2; exit 1
fi

R=$tmp/w/dev1/p
mkdir -p "$R/frames/sub" "$R/frames2" "$R/Docs" "$R/deep/frames" "$R/elsewhere"
python3 -I - "$R/frames" <<'FILL'
import os, sys
d = sys.argv[1]
for i in range(6600):
    open(os.path.join(d, f'shot-{i:05d}.png'), 'w').close()
FILL
touch "$R/frames/text.cmd" "$R/frames/sub/inner" "$R/frames2/Kept" "$R/Docs/MixedName" "$R/deep/frames/Kept" "$R/elsewhere/Kept"
ln -s elsewhere "$R/linkframes"
ln -s ../elsewhere "$R/deep/frames2"
# TAG<TAB>PATH: eq = same answer in both arms, ns = NEW lists no folder, d = the documented difference,
# rf = the readback fails in NEW: same answer and listings as OLD
cat > "$tmp/cases.txt" <<'CASES'
ns	/frames/text.cmd.missing
ns	/frames/shot-99999.png
ns	/Frames/text.cmd.missing
ns	/FRAMES/shot-99999.png
eq	/frames/text.cmd
eq	/frames/shot-00042.png
eq	/Frames/text.cmd
eq	/frames/sub/inner
eq	/frames/sub/INNER
eq	/frames/sub/missing
eq	/frames/../docs/mixedname
eq	/frames/../Docs/missing
eq	/frames2/kept
eq	/frames2/missing
eq	/linkframes/kept
eq	/linkframes/missing
eq	/deep/frames/kept
eq	/deep/frames/missing
eq	/deep/frames2/kept
eq	/docs/mixedname
eq	/DOCS/MIXEDNAME
eq	/docs/missing
eq	/missing/x
d	/frames/TEXT.CMD
d	/frames/Shot-00042.PNG
rf	/frames/TEXT.CMD
rf	/frames/Shot-00042.PNG
rf	/frames/text.cmd.missing
rf	/docs/mixedname
CASES

cat > "$tmp/probe.c" <<'PROBE'
#include <assert.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <time.h>
#define dserver_rpc_vchroot_path(...) (-1)
#define __simple_printf(...) ((void)0)
#define __simple_abort() abort()
#define LC_C_LOCALE 0
#define strncasecmp_l(a, b, n, locale) strncasecmp(a, b, n)
#include <sys/syscall.h>
#include <sys/stat.h>
#define LINUX_AT_FDCWD AT_FDCWD
#define LINUX_AT_SYMLINK_NOFOLLOW AT_SYMLINK_NOFOLLOW
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#define TEST
#define FROSTLINE_VCHROOT_TEST
bool frostline_test_readonly_view(int fd) { return fd >= 0; }
#ifdef NEW
#define SCANS vchroot_test_casefold_scans
#else
/* OLD has no counter: the script adds one at the same place NEW counts */
static int SCANS;
#endif
#define main vchroot_cli_main
#include "vchroot_userspace.c"
#undef main
static double now_ms(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e3 + t.tv_nsec / 1e6; }
static int cmpd(const void *a, const void *b) { double x = *(const double *)a, y = *(const double *)b; return x < y ? -1 : x > y; }
/* argv: ROOT; stdin: TAG<TAB>PATH; stdout per line: RC<TAB>PATH<TAB>SCANS, then one line TIME<TAB>median ms of a frames miss */
int main(int argc, char **argv)
{
    assert(argc == 2);
    int fd = open(argv[1], O_RDONLY | O_DIRECTORY);
    assert(fd >= 0 && __darling_vchroot(fd) == 0);
    close(fd);
    assert(chdir(argv[1]) == 0);
#ifdef PLAIN
    vchroot_test_plain_disabled = getenv("NO_PLAIN") != NULL;
#endif
    static char line[8192];
    while (fgets(line, sizeof(line), stdin)) {
        line[strcspn(line, "\n")] = 0;
        char *p = strchr(line, '\t');
        assert(p);
        struct vchroot_expand_args x = { .dfd = AT_FDCWD, .flags = 0 };
        snprintf(x.path, sizeof(x.path), "%s", p + 1);
#ifdef NEW
        vchroot_test_fail_readback = !strncmp(line, "rf\t", 3);
#endif
        int before = SCANS;
        int rc = vchroot_expand(&x);
#ifdef NEW
        vchroot_test_fail_readback = 0;
#endif
        printf("%d\t%s\t%d\n", rc, x.path, SCANS - before);
    }
    double t[41];
    for (int i = 0; i < 41; i++) {
        struct vchroot_expand_args x = { .dfd = AT_FDCWD, .flags = 0 };
        snprintf(x.path, sizeof(x.path), "/frames/text.cmd.missing");
        double a = now_ms();
        vchroot_expand(&x);
        t[i] = now_ms() - a;
    }
    qsort(t, 41, sizeof(t[0]), cmpd);
    printf("TIME\t%.4f\n", t[20]);
    return 0;
}
PROBE
# OLD has no counter: give it one at the same place NEW counts, the line before the folder is opened for listing
python3 -I - "$tmp/old/vchroot_userspace.c" <<'COUNT'
import sys
p = sys.argv[1]
s = open(p).read()
needle = '\tint scan = LINUX_SYSCALL(__NR_openat, dfd, ".",'
assert s.count(needle) == 1, 'the old casefold scan open moved: update this test'
open(p, 'w').write(s.replace(needle, '\tSCANS++;\n' + needle))
COUNT
flags=(-std=gnu11 -Wall -Werror -Wno-unused-function)
inc=(-I "$tmp" -I "$emu/src/linux_premigration")
"${CC:-cc}" "${flags[@]}" -O2 -I "$tmp/old" "${inc[@]}" "$tmp/probe.c" -o "$tmp/probe-old"
plain=() # the source of D360's own time has no such question
if grep -q vchroot_test_plain_disabled "$tmp/new/vchroot_userspace.c"; then plain=(-DPLAIN); fi
"${CC:-cc}" "${flags[@]}" -O2 -DNEW "${plain[@]}" -I "$tmp/new" "${inc[@]}" "$tmp/probe.c" -o "$tmp/probe-new"
# the sanitizers run the same cases without timing weight
"${CC:-cc}" "${flags[@]}" -fsanitize=address,undefined -fno-sanitize-recover=all -DNEW "${plain[@]}" -I "$tmp/new" "${inc[@]}" "$tmp/probe.c" -o "$tmp/probe-asan"
(cd "$R" && "$tmp/probe-old" "$R" < "$tmp/cases.txt" > "$tmp/old.out")
(cd "$R" && NO_PLAIN=1 "$tmp/probe-new" "$R" < "$tmp/cases.txt" > "$tmp/new.out")
(cd "$R" && NO_PLAIN=1 "$tmp/probe-asan" "$R" < "$tmp/cases.txt" > "$tmp/asan.out")
(cd "$R" && "$tmp/probe-new" "$R" < "$tmp/cases.txt" > "$tmp/plain.out")
(cd "$R" && "$tmp/probe-asan" "$R" < "$tmp/cases.txt" > "$tmp/plain-asan.out")

python3 -I - "$tmp/cases.txt" "$tmp/old.out" "$tmp/new.out" "$tmp/asan.out" <<'CMP'
import sys
cases = [l.split('\t') for l in open(sys.argv[1]).read().splitlines()]
old, new, asan = (open(f).read().splitlines() for f in sys.argv[2:5])
old_t, new_t = float(old.pop().split('\t')[1]), float(new.pop().split('\t')[1])
asan.pop()
assert len(old) == len(new) == len(asan) == len(cases), (len(old), len(new), len(asan), len(cases))
bad = []
for (tag, path), o, n, a in zip(cases, old, new, asan):
    orc, op, osc = o.split('\t'); nrc, np_, nsc = n.split('\t')
    if a != n:
        bad.append(f'{path}: sanitizer build differs: {a!r} vs {n!r}')
    if tag == 'd':
        # OLD folded to the real name; NEW leaves the name missing (no scan of frames)
        if op.lower() != np_.lower() or op == np_ or int(osc) < 1 or int(nsc) != 0:
            bad.append(f'{path} (d): old {o!r} new {n!r}')
        continue
    if (orc, op) != (nrc, np_):
        bad.append(f'{path} ({tag}): answers differ: old {o!r} new {n!r}')
    if tag == 'ns' and int(nsc) != int(osc) - 1:
        bad.append(f'{path} (ns): NEW must skip exactly the frames listing: old scans {osc} new {nsc}')
    if tag in ('eq', 'rf') and osc != nsc:
        bad.append(f'{path} ({tag}): scans differ: old {osc} new {nsc}')
for b in bad:
    print('FAIL ' + b, file=sys.stderr)
print(f'cases {len(cases)}, frames miss median: old {old_t:.3f} ms, new {new_t:.3f} ms')
if new_t >= 0.2:
    bad.append('slow'); print(f'FAIL new frames miss median {new_t:.3f} ms >= 0.2 ms', file=sys.stderr)
sys.exit(1 if bad else 0)
CMP
if [ ${#plain[@]} -gt 0 ]; then
    python3 -I - "$tmp/cases.txt" "$tmp/new.out" "$tmp/plain.out" "$tmp/plain-asan.out" <<'CMP'
import sys
cases = [l.split('\t') for l in open(sys.argv[1]).read().splitlines()]
walk, plain, asan = (open(f).read().splitlines() for f in sys.argv[2:5])
walk.pop(); asan.pop()
ms = float(plain.pop().split('\t')[1])
assert len(walk) == len(plain) == len(asan) == len(cases), (len(walk), len(plain), len(asan), len(cases))
bad, more = [], 0
for (tag, path), w, p, a in zip(cases, walk, plain, asan):
    wrc, wp, wsc = w.split('\t'); prc, pp, psc = p.split('\t')
    there = pp.split('/')
    other = any(n not in there and n.lower() in map(str.lower, there) for n in path.split('/'))   # a name that was found in another case
    if a != p:
        bad.append(f'{path}: sanitizer build differs: {a!r} vs {p!r}')
    if (wrc, wp) != (prc, pp):
        bad.append(f'{path} ({tag}): the walk says {w!r}, asked for the whole path {p!r}')
    if not 0 <= int(psc) - int(wsc) <= other:
        bad.append(f'{path} ({tag}): {psc} folders listed, {wsc} by the walk')
    more += int(psc) - int(wsc)
for b in bad:
    print('FAIL ' + b, file=sys.stderr)
print(f'asked for whole paths: {len(cases)} answers as by the walk, {more} listings more, frames miss median {ms:.3f} ms')
if ms >= 0.2:
    bad.append('slow'); print(f'FAIL frames miss median {ms:.3f} ms >= 0.2 ms, asked for whole paths', file=sys.stderr)
sys.exit(1 if bad else 0)
CMP
fi

(cd "$tmp/new" && "${CC:-cc}" "${flags[@]}" -O2 -fstack-usage -DNEW "${plain[@]}" -I "$tmp/new" "${inc[@]}" -c "$tmp/probe.c" -o probe.o)
frame=$(awk '$1 ~ /:vchroot_casefold_component([.].*)?$/ {print $2}' "$tmp/new/probe.su" | sort -n | tail -1)
if [ -z "$frame" ] || [ "$frame" -gt 4505 ]; then
    echo "FAIL vchroot frames miss: vchroot_casefold_component frame ${frame:-inlined} bytes (limit 4505)" >&2; exit 1
fi
echo "PASS vchroot frames miss: a miss in <root>/frames lists no folder, every other path answers as before and scans as before by the walk, casefold frame ${frame} bytes"
