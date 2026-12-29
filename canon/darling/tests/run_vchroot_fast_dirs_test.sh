#!/usr/bin/env bash
# D349: vchroot_expand lets openat2 (RESOLVE_BENEATH | RESOLVE_NO_MAGICLINKS) resolve a path's directories before walking
# the rest. The answer is compared with the OLD source (the tree's file before the D349 commit) on the same fixture and
# the same inputs, in the same process state:
#  - eq cases: return code and expanded path must be equal. They include the layouts the security read used:
#    a cwd and a dfd in a sibling directory that only shares the prefix's spelling, a non-directory dfd, links to . and
#    .., escapes above the root, absolute links, magic links and bind mounts (these two only where `unshare -rm` works).
#  - d1/d2/d4 cases: the documented differences (a link text over 511 bytes, link chains past 10, a link that climbs
#    out of a real Volumes/SystemRoot directory in the prefix): the new answer must stay inside the prefix.
#  - a directory deleted between the open and the readback (a test hook in the new code) gives the walk's answer.
#  - the fast check's stack frame stays under 4.5 KB (it runs inside every stat).
# D449: a path that names what it means letter by letter is answered by one question before both. The new source runs twice, without that
# question (against the old source, as said above) and with it: every answer of the two runs is the same one, the documented differences too.
set -euo pipefail
darling=$(realpath "${1:?usage: run_vchroot_fast_dirs_test.sh DARLING_TREE}")
self=$(realpath "$0")
# Two processes: this one makes the work folder and removes it; the one it starts does the test and removes nothing. The mount
# cases bind this machine's /proc below the work folder, and those mounts exist only in the second one's mount namespace, which
# is gone before the clean-up starts: nothing that goes down from the work folder can reach a file of the machine.
if [ -z "${FL_VCHROOT_WORK:-}" ]; then
    work=$(realpath "$(mktemp -d)")
    trap 'chmod u+rwx -- "$work/w/T/dev1/p/noexec" 2>/dev/null || true; rm -rf --one-file-system -- "$work"' EXIT
    ns=(env FL_VCHROOT_MOUNTS=0)
    if unshare -rm true 2>/dev/null; then ns=(env FL_VCHROOT_MOUNTS=1 unshare -rm); fi
    rc=0; FL_VCHROOT_WORK=$work "${ns[@]}" bash "$self" "$darling" || rc=$?
    exit "$rc"
fi
tmp=$FL_VCHROOT_WORK mounts=${FL_VCHROOT_MOUNTS:?}
ulimit -c 0
rel=src/external/xnu/darling/src/libsystem_kernel/emulation/src/linux_premigration/vchroot_userspace.c
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
mkdir -p "$tmp/darling" "$tmp/old" "$tmp/new"
ln -s "$emu/include" "$tmp/darling/emulation"
cp "$darling/$rel" "$tmp/new/vchroot_userspace.c"
d349=$(git -C "$darling" log -1 --format=%H --grep='(D349)' -- "$rel" 2>/dev/null || true)
if [ -n "$d349" ]; then
    # full numbered series (native-checks): the old source is the file at D349's parent commit
    git -C "$darling" show "$d349^:$rel" > "$tmp/old/vchroot_userspace.c"
else
    # a squashed-base tree with no discrete D349 commit (labctl canary-lite/overlay compose the sealed
    # source as one commit): reconstruct the old source by reverse-applying the series' own D349 patch to
    # the current file. The full compare still runs; only its old side comes from the patch, not git history.
    patchfile=$(ls "$(dirname "$self")"/../series/*-D349-*.patch 2>/dev/null | head -1)
    [ -n "$patchfile" ] || { echo 'FAIL vchroot fast dirs: no D349 commit and no D349 series patch to reverse-apply' >&2; exit 1; }
    mkdir -p "$tmp/rev/$(dirname "$rel")"
    cp "$darling/$rel" "$tmp/rev/$rel"
    if patch -R -p1 -f -s --no-backup-if-mismatch -d "$tmp/rev" < "$patchfile" 2>/dev/null; then
        cp "$tmp/rev/$rel" "$tmp/old/vchroot_userspace.c"
    else
        echo 'vchroot fast dirs NO-TEST-RUN: D349 is folded into a squashed base and its patch no longer reverse-applies (a later patch touches the same lines); the full compare runs in native-checks' >&2
        exit 0
    fi
fi
if grep -q vchroot_fast_dirs "$tmp/old/vchroot_userspace.c"; then echo "FAIL vchroot fast dirs: the old source already has the check" >&2; exit 1; fi

W=$tmp/w R=$W/T/dev1/p H=$W/H
mkdir -p "$R/real/a/b/c" "$R/Mixed/Case/dir" "$R/store/s/t/u" "$R/store/System/Library/Fw/X.framework" "$R/view/System/Library" \
    "$R/runtime-resources/view" "$H/x/y/z" "$W/T/dev1/p0/x/a/b/c" "$R/0/x/a/b/c" "$W/T/outside/o/p/q"
touch "$R/real/a/b/c/file" "$R/Mixed/Case/dir/file" "$R/store/s/t/u/file" "$R/store/System/Library/Fw/X.framework/X" \
    "$H/x/y/z/file" "$W/T/dev1/p0/x/a/b/c/file" "$R/0/x/a/b/c/file"
echo SECRET > "$W/T/secret"
ln -s real/a "$R/linkdir"; ln -s /real/a "$R/abslink"; ln -s loop2 "$R/loop1"; ln -s loop1 "$R/loop2"
ln -s real/a/b/c/file "$R/filelink"; ln -s "/Volumes/SystemRoot$H/x" "$R/hostlink"; ln -s ../real "$R/runtime-resources/view/up"
ln -s b "$R/real/a/bl"; ln -s ../y "$H/x/rel"; ln -s /real "$R/view/abs"; ln -s Volumes/SystemRoot "$R/exitlink"
ln -s ../../../store/System/Library/Fw "$R/view/System/Library/Fw"   # the runtime view: relative links into a store
ln -s ../../../.. "$R/view/System/esc"
pad=$(printf './%.0s' $(seq 1 250))   # 500 bytes: the walk reads 511 bytes of a link
ln -s "${pad}real/a/../../store/s" "$R/ll"
ln -s "${pad}real/../../../../../../../../T" "$R/llesc"
mkdir -p "$R/Volumes/SystemRoot/bin/x" "$R/Volumes/SystemRoot/usr/bin" "$R/Volumes/x/y/z" "$R/x/y/z" "$R/Volumes/SystemRoot/x/y/z" \
    "$R/Volumes/SystemRoot/decoy/x" "$R/volumes/systemroot/q/r/s"
ln -s Volumes/SystemRoot/bin/../.. "$R/L1"; ln -s Volumes/SystemRoot/bin/../../.. "$R/L2"; ln -s Volumes/SystemRoot/usr/bin/../.. "$R/L3"
ln -s Volumes/SystemRoot "$R/L4"; ln -s volumes/systemroot "$R/L5"; ln -s Volumes/SystemRoot/x "$R/L6"; ln -s VOLUMES/SYSTEMROOT/bin/.. "$R/L7"
mkdir -p "$R/chain"
for n in 10 11 12 39 40 41; do
    d=$R/chain/c$n; mkdir -p "$d/t/u/v"; prev=t
    for i in $(seq 1 $n); do ln -s $prev "$d/l$i"; prev=l$i; done
done
mkdir -p "$R/seq/d0"; cur=$R/seq/d0
for i in $(seq 1 45); do mkdir -p "$cur/r"; ln -s r "$cur/s"; cur=$cur/r; done
ln -s . "$R/dot"; ln -s .. "$R/real/a/up"; ln -s ../.. "$R/real/a/up2"; ln -s ../../.. "$R/real/a/up3"; ln -s ../../../store "$R/real/a/b/st"
ln -s nothere "$R/real/dangle"; ln -s ../p0/x "$R/sib"; ln -s "$R/real/a" "$R/abs2"
mkdir -p "$R/real/a/$(printf 'n%.0s' $(seq 1 255))/d/e" "$R/$(printf '\xff\xfe')/d/e"
mkdir -p "$R/race/del1" "$R/race/del2" "$R/race/del3"
mkdir -p "$R/noexec/d/e"; chmod 000 "$R/noexec"
if [ "$mounts" = 1 ]; then
    mkdir -p "$R/proc" "$R/mnt" "$R/usrb" "$R/mnt2"
    mount --rbind /proc "$R/proc"; mount --bind "$H" "$R/mnt"; mount --bind "$W/T/outside" "$R/mnt2"
    mount -t tmpfs -o size=1m tmpfs "$R/usrb"; mkdir -p "$R/usrb/share/doc"   # another file system, as this machine's /usr may be
    # /proc and what is mounted on it, read-only: the cases only look names up
    awk -v p="$R/proc" '($5 == p || index($5, p "/") == 1) && !/ - autofs / {print $5}' /proc/self/mountinfo > "$tmp/procmounts"
    while read -r at; do mount -o remount,bind,ro,nosuid,nodev,noexec "$at"; done < "$tmp/procmounts"
    ln -s proc/self/root "$R/pl"; ln -s proc/self "$R/ps"; ln -s proc/self/cwd "$R/pc"; ln -s /proc/self "$R/aps"
fi

python3 -I - "$W" "$mounts" > "$tmp/cases.txt" <<'CASES'
import random, sys
W, mounts = sys.argv[1], sys.argv[2] == '1'
R, H = f'{W}/T/dev1/p', f'{W}/H'
out = []
def c(p, tag='eq', dfds=('-',), flags=(0, 1)):
    for d in dfds:
        for f in flags:
            out.append(f'{tag}\t{d}\t{f}\t{p}')
DF = ('-', f'dfd:{R}/real/a', f'dfd:{H}/x')
fast = ['/real/a/b/c/file', '/view/System/Library/Fw/X.framework/X', f'/Volumes/SystemRoot{H}/x/y/z/file',
        f'/Volumes/SystemRoot{R}/view/System/Library/Fw/X.framework/X']
for p in fast: c(p, 'eqfast', dfds=('cwd:' + R,))
for p in ['/real/a/b/c/', '/real//a/./b/c/file', '/real/a/../a/b/c/file', '/linkdir/b/c/file', '/abslink/b/c/file', '/real/a/b/c/missing',
          '/real/missing/b/c', '/mixed/case/dir/file', '/MIXED/CASE/DIR/FILE', '/loop1/x/y', '/filelink', '/real/a/b/c/file/extra/z',
          '/real/a/bl/c/file', '/hostlink/y/z/file', '/volumes/systemroot/decoy/x', '/Volumes/SystemRoot/decoy/x/y', '/Volumes/decoy/x/y',
          '/runtime-resources/view/up/a/b', '/.nofollow/real/a/b/c/file', '/.nofollow/linkdir/b/c/file',
          '/.nofollow/runtime-resources/view/up/a/b/c', 'b/c/file', './b/c/file', '../a/b/c/file', '../../real/a/b/c', 'y/z/file',
          'y/../y/z/file', '/', '//', '/real/a/b/c/.', '/real/a/b/c/..', '/real/a/b/c//file//', '/view/System/Library/Fw/../Fw/X.framework/X',
          '/view/System/esc/x/y', '/view/System/esc/real/a/b', '/exitlink/decoy/x', '/exitlink/x/y/z', '/view/abs/a/b/c/file',
          '/VIEW/system/Library/Fw/X.framework/X', '/llesc/secret/x/y', '/L4/x/y/z', '/L5/q/r/s', '/L6/y/z/file', '/dot/dot/dot/real/a/b/c',
          '/real/a/up/a/b/c', '/real/a/up2/real/a/b', '/real/a/up3/x/y/z', '/real/a/b/st/s/t/u/file', '/real/a/b/st/../real/a/b',
          '/real/dangle/x/y/z', '/noexec/d/e/f', '/sib/a/b/c/file', '/abs2/b/c/file', f'/real/a/{"n" * 255}/d/e', f'/real/a/{"n" * 256}/d/e',
          '/\\xff\\xfe/d/e/f', '/chain/c10/l10/u/v', '/seq/d0/' + 's/' * 10 + 'x/y', '/..', '/../../real/a/b/c',
          f'/Volumes/SystemRoot{H}/x/rel/z/file', f'/VOLUMES/systemroot{H}/x/./y//z/../z/file', f'/Volumes/SystemRoot{R}/view/System/esc/x',
          f'/Volumes/SystemRoot{R}/../p0/x/a/b/c', f'/Volumes/SystemRoot{W}/T/secret/x/y']:
    c(p, dfds=DF)
# F1: a cwd or dfd in a sibling that only shares the prefix's spelling, and a dfd that is not a directory
for d in (f'cwd:{W}/T/dev1/p0/x', f'dfd:{W}/T/dev1/p0/x', 'efd', f'cwd:{R}'):
    for p in ['a/b/c/file', './a/b/c', 'a/b/c/../../b/c/file', 'x/y/z/q']:
        c(p, dfds=(d,))
for d in (f'cwd:{R}/real/a', f'dfd:{R}/real/a'):
    for p in ['../../../secret/x/y', '../../../../T/secret/a', 'b/c/../../../../real/a/b', '../a/../../store/s/t/u/file']:
        c(p, dfds=(d,))
c('/real/a/b/c/file', dfds=(f'cwd:{R}',), flags=(0,))   # back to the prefix for what follows
# the documented differences
for p in ['/ll/t/u/file', '/ll/t/u', '/real/a/b/../../../ll/t/u/file']: c(p, 'd1')
for n in (11, 12, 39, 40): c(f'/chain/c{n}/l{n}/u/v', 'd2')
for k in (11, 39, 40): c('/seq/d0/' + 's/' * k + 'x/y', 'd2')
for L in ('L1', 'L2', 'L3', 'L7'):
    for t in ('x/y/z/file', 'x/y/z', '../real/a/b/c'): c(f'/{L}/{t}', 'd4')
# F2: the directory goes away between the open and the readback
for i in (1, 2, 3): c(f'/race/del{i}/file', 'f2', flags=(1,))
if mounts:
    for p in ['/proc/self/root/etc/x/y', f'/proc/self/root{R}/real/a/b', '/proc/self/cwd/b/c/file', '/proc/thread-self/root/etc/x/y',
              '/proc/self/fd/0/x/y', '/pl/etc/x/y', f'/pl{R}/real/a/b/c', '/ps/root/etc/x/y', '/pc/b/c/file', '/aps/root/etc/x/y',
              '/proc/self/ns/net/x/y', '/proc/self/task/../root/etc/a', '/ps/../self/root/etc/x']:
        c(p, dfds=('-', f'cwd:{R}/real/a'))
    c('/real/a/b/c/file', dfds=(f'cwd:{R}',), flags=(0,))
    for p in ['/mnt/x/y/z/file', '/mnt/x/../../real/a/b/c', '/mnt/../real/a/b/c/file', '/usrb/share/doc/x', '/usrb/../real/a/b',
              '/mnt2/o/p/q', '/mnt2/o/../../real/a/b', '/mnt2/../mnt/x/y/z']:
        c(p)
words = ['real', 'a', 'b', 'c', 'file', 'bl', 'linkdir', 'abslink', 'missing', 'Mixed', 'mixed', 'Case', 'dir', '.', '..', '', 'loop1',
         'filelink', 'Volumes', 'SystemRoot', 'systemroot', 'decoy', 'x', 'y', 'z', 'hostlink', 'runtime-resources', 'view', 'up', 'up2',
         '.nofollow', 'System', 'Library', 'Fw', 'X.framework', 'X', 'esc', 'rel', 'exitlink', 'abs', 'store', 'st', 's', 't', 'u', 'sib',
         'dot', '0', 'p0', 'L4', 'L5', 'L6']
rnd = random.Random(2768)
starts = ['/', '/', '', '/.nofollow/', f'/Volumes/SystemRoot{R}/', f'/Volumes/SystemRoot{H}/']
dfds = ['-', '-', f'dfd:{R}/real/a', f'dfd:{H}/x', f'dfd:{W}/T/dev1/p0/x', 'efd']
for i in range(20000):
    p = rnd.choice(starts) + '/'.join(rnd.choice(words) for _ in range(rnd.randint(1, 9)))
    out.append(f'eq\t{rnd.choice(dfds)}\t{rnd.randint(0, 1)}\t{p}')
print('\n'.join(out))
CASES

cat > "$tmp/probe.c" <<'PROBE'
#include <assert.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#define dserver_rpc_vchroot_path(...) (-1)
#define __simple_printf(...) ((void)0)
#define __simple_abort() abort()
#define LC_C_LOCALE 0
#define strncasecmp_l(a, b, n, locale) strncasecmp(a, b, n)
#include <sys/syscall.h>
#include <sys/eventfd.h>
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
#define main vchroot_cli_main
#include "vchroot_userspace.c"
#undef main
/* argv: ROOT; stdin: TAG<TAB>DFD<TAB>FLAGS<TAB>PATH (DFD: "-" = AT_FDCWD, "cwd:DIR" = chdir first, "dfd:DIR", "efd" = an eventfd;
 * PATH may hold \xHH; tag f2 deletes the path's directory: the new code between openat2 and the readback, the old one first).
 * stdout per line: RC<TAB>PATH<TAB>FAST|- */
static char del_dir[8192];
#ifdef NEW
static void del_now(void) { if (del_dir[0]) { rmdir(del_dir); del_dir[0] = 0; } }
#endif
static void unesc(char *s) { char *o = s; while (*s) { unsigned v; if (s[0] == '\\' && s[1] == 'x' && sscanf(s + 2, "%2x", &v) == 1) { *o++ = (char)v; s += 4; } else *o++ = *s++; } *o = 0; }
int main(int argc, char **argv)
{
    assert(argc == 2);
    const char *root = argv[1];
    int fd = open(root, O_RDONLY | O_DIRECTORY);
    assert(fd >= 0 && __darling_vchroot(fd) == 0);
    close(fd);
    assert(chdir(root) == 0);
#ifdef PLAIN
    vchroot_test_plain_disabled = getenv("NO_PLAIN") != NULL;
#endif
    static char line[16384];
    while (fgets(line, sizeof(line), stdin)) {
        line[strcspn(line, "\n")] = 0;
        char *tag = strtok(line, "\t"), *d = strtok(NULL, "\t"), *f = strtok(NULL, "\t"), *p = strtok(NULL, "\t");
        static char empty[1];
        if (!p) { empty[0] = 0; p = empty; }
        int dfd = AT_FDCWD, own = 0;
        if (!strncmp(d, "cwd:", 4)) { if (chdir(d + 4)) { printf("CHDIR\t-\t-\n"); continue; } }
        else if (!strncmp(d, "dfd:", 4)) { dfd = open(d + 4, O_RDONLY | O_DIRECTORY); own = 1; if (dfd < 0) { printf("DFD\t-\t-\n"); continue; } }
        else if (!strcmp(d, "efd")) {
#ifndef NEW
            if (p[0] && p[0] != '/') { printf("SKIP\t-\t-\n"); continue; }   /* the old walk read before current_path here */
#endif
            dfd = eventfd(0, 0); own = 1; assert(dfd >= 0);
        }
        struct vchroot_expand_args x = { .dfd = dfd, .flags = atoi(f) };
        unesc(p);
        snprintf(x.path, sizeof(x.path), "%s", p);
        if (!strcmp(tag, "f2")) {
            snprintf(del_dir, sizeof(del_dir), "%s%.*s", root, (int)(strrchr(p, '/') - p), p);
            mkdir(del_dir, 0755);   /* both arms run on one fixture */
#ifdef NEW
            vchroot_test_after_open = del_now;
#else
            rmdir(del_dir); del_dir[0] = 0;
#endif
        }
        int hits = 0;
#ifdef NEW
        hits = vchroot_test_fast_hits;
#endif
#ifdef PLAIN
        int plain = vchroot_test_plain_hits;
#endif
        int rc = vchroot_expand(&x);
#ifdef NEW
        hits = vchroot_test_fast_hits - hits;
        vchroot_test_after_open = NULL;
        assert(!del_dir[0] || strcmp(tag, "f2"));   /* the hook ran: the open happened before the delete */
#endif
        del_dir[0] = 0;
#ifdef PLAIN
        if (vchroot_test_plain_hits != plain) { printf("%d\t%s\tPLAIN\n", rc, x.path); if (own) close(dfd); continue; }
#endif
        printf("%d\t%s\t%s\n", rc, x.path, hits ? "FAST" : "-");
        if (own) close(dfd);
    }
    return 0;
}
PROBE
# each arm's own copy first: the tree's directory holds the new file too
flags=(-std=gnu11 -Wall -Werror -Wno-unused-function)
inc=(-I "$tmp" -I "$emu/src/linux_premigration")
"${CC:-cc}" "${flags[@]}" -fsanitize=address,undefined -fno-sanitize-recover=all -I "$tmp/old" "${inc[@]}" "$tmp/probe.c" -o "$tmp/probe-old"
plain=() # the source of D349's own time has no such question
if grep -q vchroot_test_plain_disabled "$tmp/new/vchroot_userspace.c"; then plain=(-DPLAIN); fi
"${CC:-cc}" "${flags[@]}" -fsanitize=address,undefined -fno-sanitize-recover=all -DNEW "${plain[@]}" -I "$tmp/new" "${inc[@]}" "$tmp/probe.c" -o "$tmp/probe-new"
if nm "$tmp/probe-old" | grep -q vchroot_fast_dirs || ! nm "$tmp/probe-new" | grep -q vchroot_fast_dirs; then
    echo "FAIL vchroot fast dirs: the old arm has the check or the new one lacks it" >&2; exit 1
fi
(cd "$R" && "$tmp/probe-old" "$R" < "$tmp/cases.txt" > "$tmp/old.out")
(cd "$R" && NO_PLAIN=1 "$tmp/probe-new" "$R" < "$tmp/cases.txt" > "$tmp/new.out")
(cd "$R" && "$tmp/probe-new" "$R" < "$tmp/cases.txt" > "$tmp/plain.out")

python3 -I - "$tmp/cases.txt" "$tmp/old.out" "$tmp/new.out" "$R" <<'CMP'
import re, sys
cases = open(sys.argv[1], 'rb').read().split(b'\n')
old = open(sys.argv[2], 'rb').read().split(b'\n'); new = open(sys.argv[3], 'rb').read().split(b'\n')
R = sys.argv[4].encode()
assert len(old) == len(new) == len(cases), (len(old), len(new), len(cases))
bad, counts, fast = [], {}, 0
for cs, o, n in zip(cases, old, new):
    if not cs: continue
    tag = cs.split(b'\t')[0].decode()
    counts[tag] = counts.get(tag, 0) + 1
    orc, op, _ = o.split(b'\t'); nrc, np_, nf = n.split(b'\t')
    fast += nf == b'FAST'
    op, np_ = re.sub(rb'/proc/\d+', b'/proc/PID', op), re.sub(rb'/proc/\d+', b'/proc/PID', np_)
    inside = np_ == R or np_.startswith(R + b'/')
    if orc == b'SKIP':   # a relative path against a non-directory dfd: the old walk had no answer, the new one is ENOTDIR
        counts['enotdir'] = counts.get('enotdir', 0) + 1
        if nrc != b'-20':
            bad.append((cs, o, n))
        continue
    if tag in ('eq', 'eqfast', 'f2'):
        if (orc, op) != (nrc, np_) or (tag == 'eqfast' and nf != b'FAST') or (tag == 'f2' and nf == b'FAST'):
            bad.append((cs, o, n))
    elif (orc, op) != (nrc, np_):
        counts['differ-' + tag] = counts.get('differ-' + tag, 0) + 1
        if not (nrc == b'0' and inside):
            bad.append((cs, o, n))
for cs, o, n in bad[:20]:
    print('DIFFER %s\n  old: %s\n  new: %s' % (cs.decode(errors='replace'), o.decode(errors='replace'), n.decode(errors='replace')), file=sys.stderr)
print('compared %s, fast path taken %d, failing %d' % (counts, fast, len(bad)))
sys.exit(1 if bad or fast < 1000 else 0)
CMP
if [ ${#plain[@]} -gt 0 ]; then
    python3 -I - "$tmp/cases.txt" "$tmp/new.out" "$tmp/plain.out" <<'CMP'
import re, sys
cases, walk, plain = (open(p, 'rb').read().split(b'\n') for p in sys.argv[1:4])
assert len(cases) == len(walk) == len(plain)
taken, bad = 0, []
for c, w, p in zip(cases, walk, plain):
    if not c: continue
    w, p = (re.sub(rb'/proc/\d+', b'/proc/PID', x).split(b'\t') for x in (w, p))
    taken += p[2] == b'PLAIN'
    if w[:2] != p[:2]: bad.append((c, w, p))
for c, w, p in bad[:20]:
    print('DIFFER %s\n  the walk: %s\n  asked: %s' % tuple(str(x) for x in (c, w, p)), file=sys.stderr)
print('asked for whole paths: %d of %d answered at once, %d answered otherwise than by the walk' % (taken, len(cases) - 1, len(bad)))
sys.exit(1 if bad or taken < 5000 else 0)
CMP
fi

# the fast check runs inside every stat: its own frame holds one 4 KB buffer (two made it 8.4 KB), and it is
# never inlined, so vchroot_run's frame, which stays live through the walk's 4 KB casefold call, stays under 1 KB
(cd "$tmp/new" && "${CC:-cc}" "${flags[@]}" -O2 -fstack-usage -DNEW -I "$tmp/new" "${inc[@]}" -c "$tmp/probe.c" -o probe.o)
fast_frame=$(awk '$1 ~ /:vchroot_fast_dirs([.].*)?$/ {print $2}' "$tmp/new/probe.su" | sort -n | tail -1)
run_frame=$(awk '$1 ~ /:vchroot_run([.].*)?$/ {print $2}' "$tmp/new/probe.su" | sort -n | tail -1)
if [ -z "$fast_frame" ] || [ -z "$run_frame" ] || [ "$fast_frame" -gt 4608 ] || [ "$run_frame" -gt 1024 ]; then
    echo "FAIL vchroot fast dirs: frames vchroot_fast_dirs=${fast_frame:-inlined} vchroot_run=${run_frame:-?} (limits 4608, 1024)" >&2; exit 1
fi
echo "PASS vchroot fast directory check: old and new source agree, documented differences stay in the prefix, a deleted directory falls back, frames check ${fast_frame} walk ${run_frame} bytes (mounts=${mounts})"
