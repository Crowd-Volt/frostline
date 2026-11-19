#!/usr/bin/env python3
"""frostline-canon3: compose the one Darling source tree and its ordered patch series.

  darling_series.py init      # copy h84 xnu + darlingserver, overlay o2 overrides, commit "base"
  darling_series.py apply     # apply every series entry in order (one commit per fix)
  darling_series.py export    # git format-patch the series into ../patches/darling/

Tree: /run/ios-linux-lab-1000/frostline-canon3/darling (git), holding src/external/xnu and
src/external/darlingserver as real copies (h84 files are hardlinked into many lab trees and are never
edited). Base = h84 + the 11 o2 source overrides that fall in these two subtrees, i.e. the Frostline
repo's runtime/arm-workqueue series through 0106: the newest correct base, the one every core-sbx*
was linked against.

Each entry carries What / Why / Evidence / Origin; they become the commit message, so the exported
patch headers say the same. Entries marked pending are applied only with --with-pending.
"""
import hashlib, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

C = Path('/run/ios-linux-lab-1000/frostline-canon3')
T = Path(os.environ.get('CANON3_TREE', str(C / 'darling')))
H84 = Path('/run/ios-linux-lab-1000/arm-workqueue/src/darling-wq-h84')
H83 = Path('/run/ios-linux-lab-1000/arm-workqueue/src/darling-wq-h83')
# h84 files edited in place on 2026-11-03, after the h84 build (2026-11-01) and after the o2 build (2026-11-02 22:23), so
# no built core before canon3's D13 rebuild compiled them. The base uses the build-time bytes (= h83's file); the edits
# become explicit series entries (server.cpp: lab 3 wake routing = D16) or are left out (sigexc.c, see below).
#   rel: (h84 bytes now, build-time bytes = h83, what the in-place edit was)
H84_INPLACE = {
    'src/external/darlingserver/src/server.cpp':
        ('79d750b2f19da609f6e5a8516a1a7fdc451c8b18f59fc52c0a55f4bc7dcfb264',
         '263af667713fb3adfc1575de1e186a44d95899720e20cd50c117c5f24cdd0df1',
         'lab 3 kqchan wake routing (0113): h84 = h83 + 0113 byte for byte; canon3 carries it as D16'),
    'src/external/xnu/darling/src/libsystem_kernel/emulation/src/linux_premigration/signal/sigexc.c':
        ('42d6edde6d59fa7792f685df53b384f25700d55729bba59797db4d27fdff8187',
         '10734f8b7bbad789e3557323e0f8b38301a83c5a0dc06aafd5bacd07c3203de4',
         'one line, sys_kill(0, SIGTRAP, 0) -> sys_kill(getpid, SIGTRAP, 0); unattributed, in no built core (o2 sigexc.c.o has '
         'no getpid syscall); not carried'),
}
O2PLAN = Path('/run/ios-linux-lab-1000/fastloop-speed/o2/plan.json')
I = C / 'inputs'
MV = Path('/run/ios-linux-lab-1000/main-visual')
# canon4: libkqueue joins the tree for D25 (h84 bytes; o2 has no libkqueue override). Its objects link into
# libsystem_kernel.dylib (o2 rsp), so build_canon3.py recompiles a changed libkqueue unit like an emulation unit.
SUBTREES = ['src/external/xnu', 'src/external/darlingserver', 'src/external/libkqueue']
EMU = 'src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall'


def sh(*a, cwd=T, check=True, **kw):
    return subprocess.run(a, cwd=cwd, check=check, text=True, capture_output=True, **kw)


def git(*a, **kw):
    return sh('git', '-c', 'user.name=frostline-canon3', '-c', 'user.email=canon3@frostline.invalid', *a, **kw)


def init():
    assert not T.exists(), 'tree exists'
    T.mkdir(parents=True)
    for s in SUBTREES:
        (T / s).parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['rsync', '-a', '--exclude', '.git', str(H84 / s) + '/', str(T / s) + '/'], check=True)
    plan = json.loads(O2PLAN.read_text())
    applied = []
    for h84_path, ov in plan['source_overrides'].items():
        rel = os.path.relpath(h84_path, H84)
        if any(rel.startswith(s + '/') for s in SUBTREES):
            dst = T / rel
            if dst.exists() or dst.is_symlink():
                dst.unlink()
            shutil.copyfile(ov['path'], dst)
            assert hashlib.sha256(dst.read_bytes()).hexdigest() == ov['sha256']
            applied.append(rel)
    pristine = []
    for rel, (now, built, what) in H84_INPLACE.items():
        assert hashlib.sha256((H84 / rel).read_bytes()).hexdigest() == now, 'h84 changed again: ' + rel
        dst = T / rel
        if rel in applied:
            continue  # an o2 override already replaced it
        shutil.copyfile(H83 / rel, dst)
        assert hashlib.sha256(dst.read_bytes()).hexdigest() == built
        pristine.append('  %s: h84 build-time bytes %s (h84 now %s: %s)' % (rel, built[:12], now[:12], what))
    git('init', '-q')
    (T / '.gitattributes').write_text('* -text\n')
    git('add', '-A')
    msg = ('base: darling-wq-h84 xnu + darlingserver + libkqueue with the fastloop o2 source overrides\n\n'
           'h84 tree: %s\no2 plan: %s (%s)\no2 overrides in these subtrees (= Frostline runtime/arm-workqueue\n'
           'patches through 0106):\n%s\n' % (H84, O2PLAN, hashlib.sha256(O2PLAN.read_bytes()).hexdigest(),
                                              '\n'.join('  ' + a for a in applied)))
    msg += ('\nh84 files edited in place after the h84 and o2 builds; the base keeps the bytes those builds compiled:\n%s\n'
            % '\n'.join(pristine))
    git('commit', '-q', '-m', msg)
    git('tag', 'base')
    print('base', git('rev-parse', 'HEAD').stdout.strip(), len(applied), 'overrides')


# ---------------------------------------------------------------------------------------------
# helpers used by series entries

def apply_patch(path, strip_prefix=None, rewrite=None, directory=None):
    """git apply; fall back to patch(1) with fuzz. Returns a note for the commit message."""
    text = Path(path).read_text()
    if rewrite:
        for a, b in rewrite:
            text = re.sub(a, b, text, flags=re.M)
    tmp = Path(tempfile.mkstemp(suffix='.patch')[1])
    tmp.write_text(text)
    args = ['apply', '--whitespace=nowarn'] + (['--directory=' + directory] if directory else []) + [str(tmp)]
    r = git(*args, check=False)
    if r.returncode == 0:
        return 'applied with git apply'
    p = subprocess.run(['patch', '-p1', '--fuzz=3', '--no-backup-if-mismatch', '-i', str(tmp)] +
                       (['-d', directory] if directory else []), cwd=T, text=True, capture_output=True)
    if p.returncode != 0:
        raise SystemExit('patch failed: %s\n%s\n%s' % (path, r.stderr, p.stdout + p.stderr))
    fuzz = [l for l in p.stdout.splitlines() if 'fuzz' in l or 'offset' in l]
    return 'applied with patch(1): ' + ('; '.join(fuzz) if fuzz else 'clean')


def diff_files(old, new, rel):
    """unified diff old->new labelled a/rel b/rel (old may be None for a new file)."""
    r = subprocess.run(['diff', '-u', '--label', 'a/' + rel if old else '/dev/null', '--label', 'b/' + rel,
                        str(old) if old else '/dev/null', str(new)], text=True, capture_output=True)
    assert r.returncode in (0, 1), r.stderr
    return r.stdout


def apply_file_delta(pairs):
    """pairs: [(rel, old_file, new_file)] -- apply the old->new delta onto the tree's current file."""
    notes = []
    for rel, old, new in pairs:
        d = diff_files(old, new, rel)
        if not d:
            continue
        tmp = Path(tempfile.mkstemp(suffix='.patch')[1]); tmp.write_text(d)
        notes.append(rel + ': ' + apply_patch(tmp))
    return '; '.join(notes)


def edit(rel, *pairs):
    p = T / rel
    s = p.read_text()
    for a, b in pairs:
        assert s.count(a) == 1, (rel, s.count(a), a[:100])
        s = s.replace(a, b, 1)
    p.write_text(s)
    return 'edited ' + rel


def run_py(script, *argv):
    r = subprocess.run([sys.executable, str(script), *argv], cwd=T, text=True, capture_output=True)
    if r.returncode:
        raise SystemExit('%s failed\n%s%s' % (script, r.stdout, r.stderr))
    return r.stdout.strip()


# ---------------------------------------------------------------------------------------------
# the series

def d_work_interval():
    # The patch names work_interval.c through the libsystem_kernel/libsyscall symlink; git refuses to
    # patch beyond a symlink, so use the real path (xnu/libsyscall/wrappers/work_interval.c).
    note = apply_patch(I / 'lab3/lab3-flow-client-source/client-source/work-interval.patch',
                       rewrite=[(r'xnu/darling/src/libsystem_kernel/libsyscall/', 'xnu/libsyscall/')])
    # The lab builds linked the new unit in place of csrctl.c.o by hand; a full build needs it listed.
    note += '; ' + edit('src/external/xnu/darling/src/libsystem_kernel/emulation/CMakeLists.txt',
                        ('\tsrc/xnu_syscall/bsd/impl/misc/csrctl.c\n',
                         '\tsrc/xnu_syscall/bsd/impl/misc/csrctl.c\n\tsrc/xnu_syscall/bsd/impl/misc/work_interval_ctl.c\n'))
    return note


def d_sandbox():
    rel = EMU + '/bsd/bsd_syscall_table.c'
    return apply_patch(I / 'lab2/sbx/mac-syscall-sandbox-check.patch',
                       rewrite=[(r'^--- \S+', '--- a/' + rel), (r'^\+\+\+ \S+', '+++ b/' + rel)])


def mine(n):
    pats = {
        1: MV / 'patches/0001-xnu-emulation-implement-renameatx_np.patch',
        2: MV / 'patches/0002-xnu-emulation-propagate-lstat-errors-on-arm64.patch',
        5: MV / 'patches2/0005-xnu-emulation-statfs-family-host-mount-table.patch',
        6: MV / 'patches2/0006-xnu-emulation-implement-clonefileat-fclonefileat.patch',
        7: MV / 'patches2/0007-xnu-emulation-ffsctl-returns-enotty.patch',
    }
    return lambda: apply_patch(pats[n], directory='src/external/xnu')


def d_close_errno():
    # Re-derived on top of the SO_NOSIGPIPE close.c (lab 2 clears the per-fd flag in the same function).
    rel = EMU + '/bsd/impl/unistd/close.c'
    s = (T / rel).read_text()
    old = '\t\tkqueue_closed_fd(fd);\n\t\tdarling_workloop_fd_closed(fd, workloop_before);\n'
    assert s.count(old) == 1, 'close.c anchor'
    new = ('\t\t/* Frostline: a successful close() leaves errno alone, as the XNU syscall stubs do.\n'
           '\t\t * libkqueue\'s kqueue_closed_fd() sends EV_DELETE for this number to every live\n'
           '\t\t * kqueue and ignores the refusals, but each refusal stores ENOENT in errno. The\n'
           '\t\t * simulator\'s libsystem_sim_kernel csops() sets errno=ERANGE for a short\n'
           '\t\t * entitlements buffer and then close()s the executable, so in any process that\n'
           '\t\t * holds a kqueue the ERANGE became ENOENT and SecTask/CloudKit treated the process\n'
           '\t\t * as having no entitlements (securityd aborted with an uncaught CKException). */\n'
           '#ifndef VARIANT_DYLD\n\t\tint *errno_slot = __error();\n\t\tint saved_errno = *errno_slot;\n#endif\n'
           + old +
           '#ifndef VARIANT_DYLD\n\t\t*errno_slot = saved_errno;\n#endif\n')
    s = s.replace(old, new, 1)
    inc = '#include <darling/emulation/common/guarded/table.h>\n'
    assert s.count(inc) == 1
    s = s.replace(inc, inc + '\nextern int *__error(void);\n', 1)
    (T / rel).write_text(s)
    return 'edited ' + rel + ' (re-derived from main-visual 0008 on top of SO_NOSIGPIPE)'


def lab3_stage(name):
    return I / 'lab3/ui-canon2/build/kernel/stage-pool2' / name


def lab3_srv(name):
    return I / 'lab3/ui-canon2/build/server/stage-srv' / name


def d_thread_port_release():
    rel = EMU + '/bsd/impl/bsdthread/bsdthread_terminate.c'
    return apply_file_delta([(rel, H84 / rel, lab3_stage('bsdthread_terminate.c'))])


def d_terminate_dequeue():
    o2 = json.loads(O2PLAN.read_text())['source_overrides']
    tcpp = 'src/external/darlingserver/src/thread.cpp'
    tcpp_base = Path(o2[str(H84 / tcpp)]['path'])
    tc = 'src/external/darlingserver/duct-tape/src/thread.c'
    # lab 3's thread.c is h84 + this fix; its delta goes on top of lab 2's stale-timer thread.c.
    return apply_file_delta([(tc, H84 / tc, lab3_srv('thread.c')), (tcpp, tcpp_base, lab3_srv('thread.cpp'))])


def d_park_pool():
    o2 = json.loads(O2PLAN.read_text())['source_overrides']
    rel = EMU + '/bsd/impl/kqueue/kevent_qos.c'
    return apply_file_delta([(rel, Path(o2[str(H84 / rel)]['path']), lab3_stage('kevent_qos.c'))])


def d_renameatx():
    note = mine(1)()
    rel = EMU + '/bsd/bsd_syscall_table.c'
    p = T / rel; t = p.read_text()
    bad = '\t[488] = sys_renameatx_np,\n\t[483] = sys_csrctl,\n'
    if bad in t:  # fuzz placed the entry above 483; keep the table in syscall order
        p.write_text(t.replace(bad, '\t[483] = sys_csrctl,\n\t[488] = sys_renameatx_np,\n'))
        note += '; table entry reordered after [483]'
    return note


SERIES = [
    dict(id='D01', slug='xnu-emulation-work-interval-client', fn=d_work_interval, origin='lab 3 (canon-client3; core-v1 client, adopted by lab 2 core-sbx)',
         evidence='lab3 verdict6 (work_interval_ctl unimplemented-syscall storm); core-v1 receipt client_sources work-interval.patch 7bce583a',
         what='work_interval_ctl(2) (BSD 499) answered locally (create/destroy/notify/join), the libsyscall work_interval wrapper '
              'kept on the real syscall, arm_hello_unimplemented updated; work_interval_ctl.c added to the emulation CMake sources.',
         why='UIKit/QuartzCore create work intervals on every frame source; the unimplemented path logged and returned ENOSYS.'),
    dict(id='D02', slug='xnu-emulation-mac-syscall-sandbox-check', fn=d_sandbox, origin='lab 2',
         evidence='lab2 verdict-dictation.md (d6/d7, mf1-mf3: main thread 71.8% -> 6.8%, dictation flood 234,064 -> 5)',
         what='__mac_syscall (381): policy "Sandbox", call 2 (check) returns 0 (allowed); everything else still __unknown_syscall(381).',
         why='libsystem_sandbox treats a failed check as deny, so CFPreferences\' in-process daemon withheld every cross-domain '
             'plist (com.apple.assistant.support), which drove the offline-dictation notification flood.'),
    dict(id='D03', slug='xnu-emulation-implement-renameatx_np', fn=d_renameatx, origin='main lab (main-visual phase 1)',
         evidence='main-visual verdict.md fix 1 (f5-f8: 17/17 moves, 0 rejections; Ionicons reaches CoreText)',
         what='renameatx_np (488) on Linux renameat2: RENAME_EXCL -> NOREPLACE, RENAME_SWAP -> EXCHANGE, non-atomic fallback '
              'where NOREPLACE is unsupported, EINVAL for unknown bits.',
         why='-[NSFileManager moveItemAtURL:toURL:error:] renames with RENAME_EXCL; ENOSYS surfaced as NSFileWriteFileExistsError, '
             'so expo-asset never cached a download (no app fonts).'),
    dict(id='D04', slug='xnu-emulation-propagate-lstat-errors-on-arm64', fn=mine(2), origin='main lab (main-visual phase 1)',
         evidence='main-visual verdict.md fix 2',
         what='lstat/lstat64 keep the newfstatat result on arm64 (no lstat syscall there).',
         why='The result was stored in an unused local, so lstat() of a missing path returned 0 with garbage stat; every '
             'move-onto-absent-destination failed with EEXIST.'),
    dict(id='D05', slug='machfix-msg2-noimportance-and-mq-call-fallback', fn=lambda: apply_patch(Path('/run/ios-linux-lab-1000/frostline-canon3/inputs/lab3/machfix.patch')),
         origin='lab 3 (lab3-images machfix.patch 7078e581)',
         evidence='lab3 verdict-trustd.md section 1 and 6 (0 SIGTRAP in 15+ runs; pre-fix libxpc _xpc_connection_release_message brk)',
         what='darlingserver mach_msg_send_aux admits MACH_SEND_NOIMPORTANCE; client traced_msg2_implementation falls back from '
              'MSG2_MQ_CALL for a regular port.',
         why='libxpc sends with those options to launchd-style daemons (trustd); the refusals trapped in libxpc.'),
    dict(id='D06', slug='xnu-emulation-mach-trap-11-mach_vm_purgable_control', fn=lambda: apply_patch(Path('/run/ios-linux-lab-1000/frostline-canon3/inputs/lab3/mach_vm_purgable_control.patch')),
         origin='lab 3 (mach_vm_purgable_control.patch 7fbf1493)',
         evidence='lab3 verdict-tlstrust.md sections 1-3 (E prime: no nw_segment_freelist_insert trap, home reached, TLS live)',
         what='Mach trap 11 _kernelrpc_mach_vm_purgable_control_trap: SET_STATE validated and accepted, GET_STATE answers '
              'NONVOLATILE, PURGE_ALL succeeds, others KERN_INVALID_ARGUMENT; foreign task MACH_SEND_INVALID_DEST.',
         why='Network.framework VERIFYs that marking TLS buffers purgable succeeds; the NULL slot returned KERN_FAILURE and '
             'tripped nw_segment_freelist_insert.'),
    dict(id='D07', slug='xnu-emulation-statfs-family-host-mount-table', fn=mine(5), origin='main lab (main-visual phase 2)',
         evidence='main-visual verdict2.md task 2 (fstest 26/29 fail -> 29/29; in-app copyfile/NSFileManager copy rows f8 vs r1)',
         what='statfs/fstatfs/getfsstat read the host /proc/self/mounts with a raw openat that bypasses vchroot.',
         why='sys_open went through vchroot to <prefix>/proc/self/mounts (ENOENT), so copyfile(3) failed on fstatfs(src).'),
    dict(id='D08', slug='xnu-emulation-implement-clonefileat-fclonefileat', fn=mine(6), origin='main lab (main-visual phase 2)',
         evidence='main-visual verdict2.md task 2 (fstest clone checks: mode/mtime, NOFOLLOW, recursive dirs, EEXIST/ENOENT/EINVAL)',
         what='clonefileat/fclonefileat with Darwin semantics: files, symlinks, recursive directories; FICLONE reflink, then '
              'copy_file_range, then pread/write; mode, times, user xattrs; partial clones removed.',
         why='Both were -ENOSYS stubs; NSFileManager copy and copyfile(CLONE) depend on them.'),
    dict(id='D09', slug='xnu-emulation-ffsctl-returns-enotty', fn=mine(7), origin='main lab (main-visual phase 2)',
         evidence='main-visual verdict2.md task 2',
         what='[245] = sys_ffsctl returning ENOTTY.',
         why='copyfile(3) probes ffsctl on every copy; the unimplemented path logged and returned ENOSYS.'),
    dict(id='D10', slug='xnu-emulation-so_nosigpipe', fn=lambda: apply_patch(Path('/run/ios-linux-lab-1000/frostline-canon3/inputs/lab2/reliability/nosigpipe.patch')),
         origin='lab 2 (reliability/nosigpipe.patch 0f58f5ee)',
         evidence='lab2 verdict-reliability.md 1.1 (nstest 2/16 -> 16/16; r2-r9 0 SIGPIPE/EPIPE from run processes)',
         what='SO_NOSIGPIPE emulated: per-fd flag (set/getsockopt round-trip, EINVAL/ENOTSOCK), flagged and MSG_NOSIGNAL sends '
              'use Linux MSG_NOSIGNAL, write/writev on a flagged socket become send(MSG_NOSIGNAL), close clears, dup/dup2/F_DUPFD copy.',
         why='setsockopt(SO_NOSIGPIPE) was a silent no-op and getsockopt never wrote optval, so Darwin code that relies on the '
             'flag got SIGPIPE (DisplayHost exit -13).'),
    dict(id='D11', slug='xnu-emulation-close-preserves-errno', fn=d_close_errno, origin='main lab (main-visual phase 2)',
         evidence='main-visual verdict2.md task 1 (harness A/B: header query errno 2 -> 34, CKEntitlements nil -> object, CKException gone; k3-k9)',
         what='close() saves and restores errno around the libkqueue/workloop post-close hooks.',
         why='kqueue_closed_fd() stores ENOENT from its ignored EV_DELETE refusals; the simulator csops() ERANGE handshake then '
             'reported no entitlements and securityd aborted in CloudKit.'),
    dict(id='D12', slug='darlingserver-cancel-stale-wait-timer', fn=lambda: apply_patch(Path('/run/ios-linux-lab-1000/frostline-canon3/inputs/lab2/waitfix-src/stale-timer.patch')),
         origin='lab 2 (waitfix stale-timer.patch 3c8bb4d1; core-v1/core-sbx darlingserver)',
         evidence='lab2 waitfix receipt (core-v1 "canonical candidate"); carried in every core-sbx launch on labs 2 and main',
         what='dtape_wait_timer_cancel_locked(): cancel a pending wait timer as XNU thread_unblock() does, so a timer callback '
              'already dequeued only drops the count and never touches a later wait.',
         why='A stale wait-timer expiry woke a later, unrelated wait. NOTE: lab 3\'s core-sbx2..6 darlingserver was built from '
             'h84 thread.c without this fix; canon3 carries it; lab 3\'s terminate change (pending D91, superseded) was merged on top of it.'),
    dict(id='D13', slug='darlingserver-reap-memory-entry-records', fn=lambda: apply_patch(I / 'lab2/memfix/memfix.patch'),
         origin='lab 2 (reliability/memfix/memfix.patch)',
         evidence='lab2 verdict-reliability.md F13 (r7: 989 of 1023 fds memfd:darling-memory-entry; r14/r19: fds 337-436 for 20 min)',
         what='Memory-entry records are swept for liveness against one /proc/<pid>/maps read per task (new hook '
              'task_iterate_shared_regions, appended to dtape_hooks_t), so an entry whose mappings are all gone releases its memfd.',
         why='Each MAP_MEM_VM_SHARE memory entry kept its memfd while any import record existed; records were never dropped, '
             'so darlingserver leaked about 2.5 memfds/s, hit the 1024-fd cap at about 500 s and the display froze.'),
    dict(id='D14', slug='darlingserver-procmap-query-region-lookups', fn=lambda: apply_patch(I / 'lab2/memfix/mapq.patch'),
         origin='lab 2 (reliability/memfix/mapq.patch)',
         evidence='lab2 verdict-reliability.md map-scan cost (-12% darlingserver CPU in the first 300 s; r19)',
         what='Process region lookups (getRegionInfo, getNextRegion) use the PROCMAP_QUERY ioctl on /proc/<pid>/maps, '
              'falling back to the text reader when the kernel lacks it.',
         why='Each lookup regex-scanned 40k-93k map lines.'),
    dict(id='D15', slug='xnu-emulation-bsdthread-terminate-releases-thread-port', fn=lambda: apply_patch(I / 'lab3/sbx16/series/0112.patch', directory='src/external/xnu'),
         origin='lab 3 (ui-canon2 darling series 0112; core-sbx16 libsystem_kernel source bsdthread_terminate.c 515a3de0)',
         evidence='lab3 verdict11 sec. 2 (core-sbx16 runs 27-30: task_threads 99-116); handoff-core-sbx16 HANDOFF.json 51a4e9fc',
         what='sys_bsdthread_terminate deallocates the exiting thread\'s kernel thread port before signalling the join semaphore, '
              'as XNU _bsdthread_terminate does.',
         why='Darling leaked one thread send right per exiting pthread, so dead threads stayed referenced in task->threads.'),
    dict(id='D16', slug='darlingserver-kqchan-wake-routing', fn=lambda: apply_patch(I / 'lab3/sbx16/series/0113.patch', directory='src/external/darlingserver'),
         origin='lab 3 (ui-canon2 darling series 0113 = kqchan wake-routing.patch; server.cpp 79d750b2)',
         evidence='lab3 verdict11 sec. 3 (runs 20-30); canon3 c3-1/3/5 (core-v1 without it: close -> kqueue_closed_fd stall, no '
                  'artwork) vs c3-9..13 (server rebuilt with it); a private note',
         what='Route a wakeup for an impersonated client thread to the suspended kernel microthread that waits for it.',
         why='Without it a kqchan Mach-port read never woke after S2C, its reply never came and libkqueue kept its mutex; main, '
             'dispatch and every close() then parked behind kqueue_closed_fd. h84\'s server.cpp was edited in place with this '
             'patch after the h84/o2 builds, so the arm-workqueue series alone does not carry it.'),
    dict(id='D17', slug='darlingserver-reap-dead-threads', fn=lambda: apply_patch(I / 'lab3/sbx16/series/0115.patch', directory='src/external/darlingserver'),
         origin='lab 3 (ui-canon2 darling series 0115; core-sbx16 darlingserver 2e31e395, stage_reap.py)',
         evidence='lab3 verdict11 sec. 2 (run 26: 5152 task_threads entries, 99.6% dead -> runs 27-30: 99-116, at most 18 dead)',
         what='task_threads snapshots the thread list with os_ref_retain_try and, with no duct-tape lock held, checks each '
              'thread against /proc/<pid>/task (tid plus the start time recorded at registration) and the server\'s death '
              'state; threads gone from Linux and dead to the server leave the list (XNU thread_terminate). task_threads_internal '
              'and task_findtid use the same retain-try rule.',
         why='Dead threads were never dequeued: task_threads reached 10k-29k within minutes in canon3 runs.'),
    dict(id='D18', slug='xnu-emulation-so-nosigpipe-per-socket', fn=lambda: apply_patch(I / 'main/d18-nosigpipe-per-socket.patch'),
         origin='main lab (canon3 integration; extends lab 2 D10, generated by inputs/main/make_d18.py)',
         evidence='nstest2 (lab 2 nstest + 9 checks): D10 alone 18/22 (close/reuse race lost the flag on 354 of 80,000 sockets; '
                  'dup-before-set and SCM_RIGHTS raised SIGPIPE); with D18+D19 25/25, 0 lost. c3-20: app SIGPIPE from CFNetwork write() '
                  'on its Metro socket at 489 s.',
         what='SO_NOSIGPIPE is recorded per socket (keyed by the Linux socket inode) as XNU does (SOF_NOSIGPIPE), and every '
              'descriptor is linked to its socket: close() unlinks before the Linux close; dup/dup2/F_DUPFD link the new '
              'descriptor to the same socket; accept() inherits the listening socket\'s flag (XNU sonewconn); descriptors '
              'received through SCM_RIGHTS (and fileport_makefd, inert: Darling has no fileports) are linked by inode; '
              'setsockopt through any descriptor sets or clears the socket\'s flag for all of them.',
         why='D10 kept the flag per descriptor number and cleared it after the Linux close (behind kqueue_closed_fd): a '
             'socket that another thread created on the reused number and flagged in between lost its flag, and its next '
             'write() raised SIGPIPE (CFNetwork writes with write() and relies on SO_NOSIGPIPE). accept() cleared instead '
             'of inheriting, and dups made before setsockopt or descriptors received through SCM_RIGHTS were unflagged.'),
    dict(id='D19', slug='xnu-emulation-accept-null-address', fn=lambda: apply_patch(I / 'main/d19-accept-null-address.patch'),
         origin='main lab (canon3 integration; found by nstest2)',
         evidence='nstest2 on canon3 D17: accept(fd, NULL, NULL) SIGSEGV at address 0 in sys_accept_nocancel; with D19 it passes',
         what='accept() converts the peer address only when the caller passed an address buffer and length.',
         why='sys_accept_nocancel wrote the BSD family through `from` unconditionally, so accept(fd, NULL, NULL) (valid on '
             'Darwin) crashed the process.'),
    dict(id='D20', slug='xnu-emulation-signals-act-on-the-faulting-process-only', fn=lambda: apply_patch(I / 'main/d20-no-process-group-kill.patch'),
         origin='main lab (canon3 integration; owned by canon3; integrator decision 2026-11-04; generated by inputs/main/make_d20.py)',
         evidence='c3-30: the app thread\'s abort SIGABRT reached its parent and grandparent mldr (sigkill.bt, group-wide); '
                  'c3-20: the SIGPIPE re-raise went through __kill_pgrp_info; sigtest (spawned children in the parent\'s group)',
         what='Darling\'s signal and exception paths act on the faulting process only, as XNU does: the emulated default '
              'action re-raises to the current thread (tgkill) instead of kill(0, sig); abort_with_payload sends SIGABRT to '
              'the current thread (tgkill) instead of kill(0); the emulated SIGSTOP/SIGTSTP and the traced-start SIGTRAP '
              'go to this process (kill(getpid())). No kill(0, ...) or killpg remains in the emulation.',
         why='kill(0, sig) signals every process in the caller\'s process group. The app shares DisplayHost\'s group, so an '
             'app abort (c3-30) or a re-raised SIGPIPE also signalled DisplayHost and the launcher. (h84 carried an unattributed '
             'in-place edit of the traced-start line only; it is superseded by this patch.)'),
    dict(id='D21', slug='xnu-emulation-release-sigaltstack-at-thread-exit',
         fn=lambda: apply_patch(I / 'lab3/verdict12/new-series/0116.patch', directory='src/external/xnu') +
             '; overlap: sigexc.c is also edited by D20 (kill(0) lines in the default-action and traced-start paths) and '
             'bsdthread_terminate.c by D15 (thread-port release); 0116 changes sigexc_thread_exit only and calls it after '
             'D15\'s thread-port release and the RPC-fd guard_table_remove, so both hunks apply on D15+D20 with no conflict (sigexc.c +4 lines offset from '
             'D20). No D18 file is touched.',
         origin='lab 3 (ui-canon2 darling series 0116, verdict12 handoff new-series/0116.patch sha256 1e3c4fb2; core-sbx21)',
         evidence='lab3 verdict12 STATE.md finding 3: run 48 full 1,380 s soak, DONE=1, app mappings flat at 5,490-5,650 and '
                  'VmSize 7.65-7.87 GB from 241 s to 1,327 s, altstacks ~= threads (unfixed run 35: 53,838 altstacks at 542 s); '
                  'canon3 c3-13: about 18.6k 48 KiB+4 KiB sigaltstack pairs after 4.5 min',
         what='sys_bsdthread_terminate calls sigexc_thread_exit, which disables the exiting thread\'s signal stack (Linux '
              'SS_DISABLE) and unmaps it with its guard page. The main thread\'s static stack, a disabled stack and a stack '
              'the thread is running on are left alone.',
         why='sigexc_thread_setup maps a 52 KiB signal stack (48 KiB + guard) for every Darwin thread and nothing ever '
             'unmapped it (sigexc_thread_exit had no caller), so every exited thread leaked one: the app\'s mappings and '
             'VmSize grew with thread churn until long sessions approached the address-space limit. Overlap with D15/D20 '
             'is textual only (same files, different functions); resolved by applying 0116 unchanged on top of them.'),
    dict(id='D22', slug='xnu-emulation-workloop-native-notes-256',
         fn=lambda: apply_patch(I / 'lab3/verdict12/new-series/0118.patch', directory='src/external/xnu') +
             '; lab 3 generated 0118 on top of 0117; canon3 applies it before D23 (0117), which touches other hunks of '
             'kevent_qos.c (hunks 4-9 land 16-18 lines earlier without 0117)',
         origin='lab 3 (ui-canon2 darling series 0118, verdict12 handoff new-series/0118.patch sha256 745ec742; core-sbx23)',
         evidence='lab3 verdict12 STATE.md finding 5: run 48 refused 46 EV_ADD EVFILT_READ socket read sources with ENOSPC '
                  '("no space") on the networking workloop; the app held 120 TCP sockets, 105 ESTAB to Metro (run 51). '
                  'With 0118, runs 50/52 still reach 256 by about 270 s (lab 3 0119, in progress, is not in canon3)',
         what='A workloop\'s native kqueue registrations live in a 256-entry array (was 32 inline entries), allocated at the '
              'workloop\'s first native change and never moved; the array is freed when the workloop record is released.',
         why='The app\'s networking workloop registers one read source per socket; past 32 every new socket read source '
             'got ENOSPC and never fired. XNU has no per-workloop bound. 256 is a raised bound, not a fix for the growth.'),
    dict(id='D23', slug='xnu-emulation-retry-thread-create-eagain',
         fn=lambda: apply_patch(I / 'lab3/verdict12/new-series/0117.patch', directory='src/external/xnu'),
         origin='lab 3 (ui-canon2 darling series 0117, verdict12 handoff new-series/0117.patch sha256 c29a33f8; core-sbx21)',
         evidence='lab3 verdict12 STATE.md finding 2: run 48 hit the unit task cap 19 times, 10 retries logged, the app '
                  'survived; canon3 c3-31/c3-32: "workloop dispatcher creation failed: 11" aborts at pids peak 255-256 of '
                  'TasksMax 256. Defense in depth: canon3 raised TasksMax to 4096 (c3-38+).',
         what='The three workqueue thread-request sites in kevent_qos.c (manager worker, workloop worker, workloop '
              'dispatcher pthread_create) retry EAGAIN after a short sleep, 1 ms doubling to 32 ms, instead of aborting; '
              'retry counts are logged at powers of two (darling: thread-create-eagain).',
         why='XNU leaves a thread request pending until a thread can run it; Darling aborted the whole app when a thread '
             'could not be created at that instant (unit task limit or address space), although exiting threads free the '
             'slot moments later.'),
    dict(id='D24', slug='xnu-emulation-workloop-drop-note-after-enoent-delete',
         fn=lambda: apply_patch(I / 'lab3/verdict13/new-series/0119.patch', directory='src/external/xnu') +
             '; same file as D22/D23 (kevent_qos.c), different function (wl_native_change ENOENT paths)',
         origin='lab 3 (ui-canon2 darling series 0119, verdict13 handoff new-series/0119.patch sha256 1e1559bc; core-sbx24/25, '
                'in core-sbx26/27)',
         evidence='lab3 verdict12/13 STATE.md finding 5: ENOENT deletes (flags 0x186 = DELETE|ENABLE|DISPATCH|UDATA_SPECIFIC) '
                  'mean the backend knote is already gone (libkqueue kqueue_closed_fd runs after the Linux close, >= 1,024 per '
                  'run); the shim kept the record, so the slot stayed taken. lab 3 run 57 (core-sbx27 = 0116-0119 + canon3 '
                  'D10/D18/D19/D20, Metro front): note high-water < 32',
         what='When the backend refuses EV_DELETE of a workloop native registration with ENOENT (and no pending cancel '
              'explains it), retry a plain EV_DELETE (keeping EV_UDATA_SPECIFIC) and then clear the shim\'s note record '
              'either way; a dropped record that had a pending event or was a Mach-port note notifies the workloop as '
              'superseded. Returns 0 if the plain delete removed a knote, else ENOENT.',
         why='XNU has no registration left after a refused delete; the shim kept its record, which held one of the 256 '
             'note slots for ever and leaked toward the D22 bound.'),
    dict(id='D25', slug='libkqueue-copyout-no-abort',
         fn=lambda: apply_patch(I / 'lab2/glass/0004-libkqueue-copyout-no-abort.patch'),
         origin='lab 2 (glass-parity phase B patch 0004, sha256 826db0c3; core-glass3)',
         evidence='lab2 glass-parity verdict-impl.md and the 0004 header: gate-open sessions g15/g17 aborted in '
                  'linux_kevent_copyout ("knote_copyout failed") 93-120 s after launch; with 0004 (g18/g20) the drops are '
                  'EVFILT_MACHPORT with errno 0 and both processes still abort 0-15 s later in the next darlingserver call; '
                  'gate closed (g24): 0 drops. canon3 app stdout/stderr of the 27 c3 runs that kept them: 0 "knote_copyout" lines (MEASURED, '
                  'canon4 integration)',
         what='libkqueue machport copyout/modify retry send/recv on EINTR; linux_kevent_copyout stops a batch before the '
              'next Mach-port copyout when the per-thread receive arena metadata is full (events stay queued, epoll is '
              'level-triggered); any other copyout failure logs one line "libkqueue: knote_copyout failed filter=F ident=I '
              'errno=E (event dropped)" (first 32 per process) and drops that event instead of abort(). Includes lab 2 '
              'kqfix2 (signalfd_reset reporting in signal.c).',
         why='A failed knote copyout aborted the whole process (libkqueue XXX-FIXME). Diagnostic and defensive: it removes '
             'one abort site and records the failure; it does not make Liquid Glass gate-open sessions survive (root '
             'cause in the darlingserver kqchan path), and with the Solarium gate closed it is expected to be inert.'),
    dict(id='D26', slug='darlingserver-procmap-query-0121-rebased-on-d14',
         fn=lambda: apply_patch(I / 'main/d26-procmap-0121-on-d14.patch') +
             '; lab 3 0121 re-derived on D14: 0121 applied to the D13 tree reproduces lab 3 stage-mri/process.cpp '
             '(3419072c) byte for byte, and that file differs from D14\'s only in naming, the two includes carried here, '
             'and its error policy (throw on an unexpected errno), which is not taken: D14 falls back to the maps text',
         origin='lab 3 (ui-canon2 verdict14 handoff new-series/0121.patch sha256 bccea7b0, source build/server/stage-mri/process.cpp); '
                're-derived on canon3 D14 by the main lab (canon4.1)',
         evidence='lab3 verdict14: memoryRegionInfo 10.4 ms -> 15-18 us per call, tap->Buy/Sell +6.7 s -> +4.5 s (lab 3 tree, no D14). '
                  'canon4.1 c4-b1 (canon4 core, D14): 4,194 memoryRegionInfo calls, 4,194 PROCMAP_QUERY ioctls returned 0 '
                  '(0 fallbacks), ioctl 0.5-8 us, call 16-64 us; valtools/mapq bench: text scan 8.4 ms/call at 10,830 map '
                  'lines vs 2.6 us, forced ENOTTY latches and falls back with identical results (0/201 mismatches)',
         what='process.cpp includes <cerrno> and <cstdio> itself (errno, snprintf in the PROCMAP_QUERY helper). The '
              'PROCMAP_QUERY lookups for memoryRegionInfo and getNextRegion, and their fallback to the /proc/<pid>/maps '
              'text reader, are D14\'s and unchanged.',
         why='Lab 3\'s 0121 is the same change as D14 made against a tree without D14 (it fails git apply on D14). Its '
             'performance gain is already in canon3/canon4 through D14 (MEASURED in c4-b1). This entry records the '
             'reconciliation and carries the only part of 0121 that D14 lacks without changing D14\'s semantics.'),
    dict(id='D27', slug='darlingserver-thread-policy-get',
         fn=lambda: apply_patch(I / 'lab2/glass/0006-darlingserver-thread-policy-get.patch') +
             '; thread.c is also edited by D12 and D17 (other functions); the hunk lands 5 lines later than in lab 2\'s tree',
         origin='lab 2 (glass-parity phase C patch 0006, sha256 0ecc2dcf; core-glass4)',
         evidence='lab 2 glass-parity phase C (0006 header): gate-open g35 darlingserver SIGABRT in the thread_policy_get '
                  'stub (bpftrace dsexit.bt); the app and DisplayHost died after it with ECONNREFUSED RPCs; g36/g38 with 0006 '
                  'survived the 600 s session. canon4.1 (gate closed): thread_policy_get entry-uprobe count in every c4.1 run',
         what='thread_policy_get reports XNU\'s timeshare defaults for every public flavor with *get_default = TRUE '
              '(darlingserver keeps no per-thread policy; thread_policy_set is a safe stub); unknown flavors and short '
              'counts return KERN_INVALID_ARGUMENT; the first 8 calls are logged.',
         why='It was dtape_stub_unsafe(), which aborts darlingserver; with the Solarium gate open the app\'s main thread '
             'calls it (THREAD_PRECEDENCE_POLICY) and the server, app and DisplayHost die 40-180 s into a session.'),
    dict(id='D28', slug='darlingserver-cache-own-credentials',
         fn=lambda: apply_patch(I / 'lab3/verdict15/0123.patch'),
         origin='lab 3 (ui-canon2 verdict15 handoff new-series/0123.patch sha256 ff967565; core-sbx30)',
         evidence='lab 3 verdict15: getpid+getuid+getgid per Message were about 16% of darlingserver on-CPU samples in the '
                  'event-page window (run 61). canon4.1: darlingserver CPU in the 10 s after the event tap, c4.1 runs',
         what='Message constructors and descriptor-header resizes take the server\'s SCM_CREDENTIALS values (pid, uid, gid) '
              'from a per-process cache filled on first use; a pthread_atfork child handler invalidates it.',
         why='Three syscalls per message for values that cannot change while the server serves (the unprivileged '
             'single-session mode never changes credentials; container mode changes them only during setup).'),
    dict(id='D29', slug='xnu-emulation-native-workloop-pump-deferred-under-thread-pressure',
         fn=lambda: apply_patch(I / 'lab3/canon42/0133-defer-native-workloop-pump-under-thread-pressure.patch',
                                directory='src/external/xnu'),
         origin='lab 3 (ui-canon2 verdict17 handoff new-series/0133 sha256 e7121543)',
         evidence='lab 3 verdict17: forced thread-pressure runs, native faults 1/1 -> 0/3 (the libdispatch _dispatch_kq_poll '
                  'SIGTRAP with Darwin EAGAIN of the verdict16 50 ms trials)',
         what='kevent_id no longer creates the native workloop pump thread itself: it marks the pump pending (native_started '
              '2) and wakes the workloop manager, which creates it outside every event lock and retries EAGAIN with the '
              'existing 1-32 ms backoff (site "native-workloop-pump").',
         why='Under thread pressure pthread_create(wl_native_pump) failed with EAGAIN inside kevent_id, which returned the '
             'error to libdispatch; libdispatch traps on an unexpected kevent error (_dispatch_kq_poll).'),
    dict(id='D30', slug='xnu-emulation-stable-kern-boottime',
         fn=lambda: apply_patch(I / 'lab3/canon42/0134-stabilize-kern-boottime.patch', directory='src/external/xnu'),
         origin='lab 3 (ui-canon2 verdict17 handoff new-series/0134 sha256 3d7c0080)',
         evidence='lab 3 verdict17 (clock-regression-before/after.c: CLOCK_MONOTONIC stepped back by up to about 1 s); '
                  'canon4.2 hosted render times (frostline-frame-timing) before/after',
         what='sysctl kern.boottime samples Linux CLOCK_REALTIME and CLOCK_BOOTTIME once at nanosecond resolution and returns '
              'that one boot timestamp (published atomically) on every query.',
         why='boottime was recomputed per query as realtime minus integer sysinfo.uptime with usec 0, so libc\'s '
             'CLOCK_MONOTONIC (boottime-based) jumped by up to about 1 s, backwards included; that corrupted timers and '
             'the host\'s frame scheduling.'),
    dict(id='D31', slug='xnu-libsyscall-vm-remap-overwrite-alias',
         fn=lambda: apply_patch(I / 'lab2/glass-parity/0011-vm-remap-overwrite-alias.patch'),
         origin='lab 2 (glass-parity patches/0011-vm-remap-overwrite-alias.patch sha256 834fb481; supersedes 0010d)',
         evidence='lab 2 verdict-impl.md section F: agcycle repro (Home, event, Search, Map, back) fix off 2/2 crashed, fix on 0/4 '
                  '(table grew in every session, all 600 s); gate-on g90 grew the table and survived; canon4.3 c4.3-4 session',
         what='mach_vm_remap()/vm_remap() first try __darling_vm_remap_alias(): a copy=FALSE VM_FLAGS_OVERWRITE remap within the '
              'own task (4 KiB aligned, non-overlapping) backs the source with a memfd and maps the same memfd at the requested '
              'address, so both ranges alias as on XNU; later growths reuse and extend the memfd. Everything else goes to '
              'darlingserver unchanged. Logs "darling: vm-remap #N ..." (64 lines per process).',
         why='AttributeGraph grows its attribute table with such a remap; darlingserver ignored VM_FLAGS_OVERWRITE and the '
             'address (and __linux_syscall truncated mmap\'s 64-bit result), so AG indexed past an old-size alias (SIGSEGV) or '
             'aborted in AG::precondition_failure (the canon4.1 event-cycle SIGABRT).'),
    dict(id='D32', slug='xnu-emulation-clock-gettime-vdso',
         fn=lambda: apply_patch(I / 'lab3/verdict19-20/0148-use-linux-vdso-for-realtime-and-monotonic.patch',
                                directory='src/external/xnu'),
         origin='lab 3 (ui-canon2 verdict19 handoff new-series/0148)',
         evidence='lab 3 verdict19 runs 120/121/131 (JS clock_gettime syscalls 125,163 -> 0, JS kernel CPU 0.83 -> 0.71 s with 0148 '
                  'alone, 0.11 s with 0149); canon4.4 c4.4 runs',
         what='libsystem_kernel clock_gettime() serves CLOCK_REALTIME and CLOCK_MONOTONIC (0, 1) through the Linux vDSO '
              '(__kernel_clock_gettime, else __vdso_clock_gettime, resolved once through the ELF bridge and cached atomically); '
              'other clocks, a null result pointer or a missing vDSO keep the raw syscall; errno conversion unchanged.',
         why='mach_absolute_time and every libc time read trapped into the kernel (about 125k clock_gettime syscalls per '
             '8 s on the JS thread).'),
    dict(id='D33', slug='darlingserver-lost-microthread-wakeup',
         fn=lambda: apply_patch(I / 'lab2/glass-parity/0012-darlingserver-lost-microthread-wakeup.patch'),
         origin='lab 2 (glass-parity patches/0012-darlingserver-lost-microthread-wakeup.patch sha256 f7a9f335; the 0012-debug stressor is not taken)',
         evidence='lab 2 verdict-impl.md section G: with the stressor (30 ms sleep inside the window every 200th S2C reply wait) stalls 3/3 '
                  'without the fix, 0/10 with it; full 600 s glass-on sessions 0 deaths in 6; 17 natural races caught (2-5 per session); '
                  'canon4.4 c4.4 runs (render-watchdog kills)',
         what='duct-tape thread_block_parameter() opens a wait window (dserver_thread_wait_window_enter) under the XNU thread lock once '
              'TH_WAIT is seen; Thread::resume() on a not-yet-suspended thread inside its window marks it woken, and Thread::suspend() '
              'closes the window under _rwlock and returns at once if it was woken; impersonating kernel microthreads publish their '
              'wake routing at the same point and retire it if the suspension was skipped.',
         why='thread_block_parameter() dropped the thread lock between deciding to sleep and Thread::suspend(); an S2C reply handled '
             'on the epoll thread inside that gap found _suspended false and was lost, so the DisplayHost CA render-server thread slept '
             'until the 25 s render watchdog killed DisplayHost (canon4.3 c4.3-3; lab 2 about 1 session in 17).'),
    dict(id='D34', slug='darlingserver-release-checked-out-client-threads',
         fn=lambda: apply_patch(I / 'lab3/verdict21/0157-darlingserver-release-checked-out-client-threads.patch'),
         origin='lab 3 (ui-canon2 verdict21 handoff new-series/0157, sha256 06da583e)',
         evidence='lab 3 verdict21 runs 157/158: Threads constructed/checked out/disposed 4,272/4,246/0 in 5 min before, '
                  '1,067/1,056/1,056 after; server heap at 120 s 67 -> 9 MB; canon4.6 runs',
         what='After a call runs, a thread that is dead and still holds that finished call (and is not interrupted for a signal) '
              'drops it, so doneWorking can schedule its release.',
         why='A checkout call kills its own thread and replies through the server, so the dead thread kept _activeCall and was never '
             'released: every checked-out client thread kept its Thread, duct-taped XNU thread and Checkout call for the server\'s life.'),
    dict(id='D35', slug='darlingserver-return-freed-heap-every-30s',
         fn=lambda: apply_patch(I / 'lab3/verdict21/0158-darlingserver-return-freed-heap-every-30s.patch'),
         origin='lab 3 (ui-canon2 verdict21 handoff new-series/0158, sha256 27e16cd0)',
         evidence='lab 3 verdict21: server RSS slope 9.6-10.7 MB/min before, 5.5-6.9 with 0157, 4.7 with 0157+0158; canon4.6 runs',
         what='darlingserver returns freed heap to the host (malloc_trim) every 30 s.',
         why='glibc kept the freed arena pages: server RSS grew with every churned thread and call.'),
    dict(id='D36', slug='retire-idle-native-backed-dynamic-workloops',
         fn=lambda: apply_patch(I / 'main/c47/d36-retire-idle-native-backed-workloops-0156-rebase.patch'),
         origin='lab 3 (ui-canon2 verdict21 handoff new-series/0156 v2, sha256 67077a4f), rebased onto canon by the canon4.7 integrator: hunks 1-6 unchanged; hunk 7 (canon has no wl-native-refused diagnostic wrapper) becomes a minimal wl_native_change wrapper around the renamed wl_native_change_inner',
         evidence='lab 3 verdict21 runs 152/159/161/162 (app epoll fds +270/h -> +2/h, threads +270/h -> +2/h); canon4.6 c4.6-s60 app epoll 31->69 and threads 91->120 in 21 min without it; canon4.7 soaks',
         what='kevent_qos.c: an idle native-backed dynamic workloop record (no thread request, servicer, owner, delivery, sync waiter, live native note or captured expiry) is marked for retirement; its pump re-checks about once a second and retires it under native_gate then wl_lock (closes the native kqueue, frees the note array and arena, exits the pump thread). A successful native EV_DELETE and an fd close also trigger the check.',
         why='A native-backed record (one epoll fd + a 10 ms pump thread) was pinned for process life, so every dynamic workloop that ever registered a Mach-port/timer/fd note leaked; hour-long sessions hit the task cap.'),
    dict(id='D37', slug='workloop-return-applied-before-worker-leaves',
         fn=lambda: apply_patch(I / 'main/c47/d37-workloop-return-applied-before-worker-leaves.patch'),
         origin='canon4.7 main lab (root cause of the canon4.6 c4.6-s60 libdispatch workloop SIGSEGV)',
         evidence="c4.6-s60 fault at libdispatch+0x273e4 (_dispatch_kevent_workloop_poke_drain+0x11c, EV_ERROR/ESTALE branch): ke->udata (x20 0xBF50E7C00) points at a freed workloop whose targetq word holds UTF-16 text (x9 0x6E00750072002F = '/run'), and the ESTALE word ext[3] (x21 0x6C007000700041) is UTF-16 too, so the state word was read after the workloop memory was reused; canon4.7 soaks",
         what='WQOPS_THREAD_WORKLOOP_RETURN for a workloop delivery (sync_return) keeps the returning worker bound until the dispatcher has applied its changelist with kevent_id; error events (ESTALE etc.) are handed back to that same worker, which re-enters the workloop entry point with them, as XNU does. The event-manager path keeps its acknowledge-and-park behaviour. Returned-change errors are logged (darling: wl-return-error, first 8 then powers of two).',
         why='The worker parked as soon as it handed over its changelist; the dispatcher applied the thread-request poke later from another thread. In between userspace could free the workloop: kevent_id then read the ESTALE word from reused memory and the error went to a fresh worker, whose poke_drain dereferenced the freed workloop.'),
    dict(id='D38', slug='libsystem-kernel-doctor-hooks',
         fn=lambda: apply_patch(I / 'main/c47/d38-libsystem-kernel-doctor-hooks.patch'),
         origin='canon4.7 main lab (frostline doctor logging gaps 1, 2, 4 (abort reasons), 9)',
         evidence="a private note 'Gaps: logging hooks to add' 1-3, 5, 10; canon4.7 c4.7 runs (doctor before/after)",
         what="__unknown_syscall/__unknown_syscall_machdep: one stdout line and one stderr 'darling: unknown-syscall nr= n= caller=image+off frames=...' line per number at the 1st, 2nd, 4th, ... call. ioctl passthrough: 'darling: ioctl-passthru cmd= n= fd= ret= target= caller= frames=' per command at powers of two (the per-call stdout line is gone). darling:/Unimplemented/abort lines get ' mono_us=N' (CLOCK_MONOTONIC). abort_with_payload/terminate_with_payload reasons also go to stderr ('darling: abort-reason'). A native fault adds 'darling: native-fault-addr' (si_addr, pid, exe) and 'darling: native-fault-symbol' (pc, lr, each frame -> image+offset+path from the faulting process's own maps). Declarations in the private src/common/frostline_diag.h.",
         why='The doctor could not tell who calls an unimplemented syscall or ioctl, had no time for stdout-only lines, lost abort reasons in stdout, and could symbolize only app faults (maps snapshots covered the app only).'),
    dict(id='D39', slug='darlingserver-doctor-hooks',
         fn=lambda: apply_patch(I / 'main/c47/d39-darlingserver-doctor-hooks.patch'),
         origin='canon4.7 main lab (frostline doctor logging gaps 6 and 7)',
         evidence="a private note 'Gaps' 6-7 (MIG/mach_msg errors visible only when a framework NSLogs them; no darlingserver microthread state in stall captures); canon4.7 c4.7 runs",
         what="duct-tape mach_msg_overwrite_trap: send get/copyin/send and receive-copyin failures go to darlingserver's stderr as 'darlingserver: mach-msg-error stage= mr= msgh_id= port= pid= n= mono_us=', once per (stage, result, msgh_id) at the 1st, 2nd, 4th, ... occurrence. The server loop waits at most 1 s in epoll and, when <prefix>/private/var/run/frostline-dserver-snapshot.req exists, removes it and prints 'darlingserver: snapshot-thread ...' for every microthread (tid, nstid, pid, suspended, running, dead, active/pending call, interrupts), at most 8 snapshots.",
         why='MIG and mach_msg failures were invisible unless a framework logged them, and stall captures could not tell which microthreads were suspended or waiting for which call.'),
    dict(id='D40', slug='close-removes-knotes-before-fd-release',
         fn=lambda: apply_patch(I / 'main/c47/d40-close-knote-removal-before-fd-release-0163.patch'),
         origin="lab 3 verdict22 0163 (final new-series/0163 sha256 0e895145 has the same changed lines; this patch was taken from its work in progress ui-canon2 build/v22/close-fix.diff sha256 2922b973, = its 0163 'close-time knote removal before fd release' in core-sbx53); taken read-only before lab 3's verdict, paths rewritten from stage-wl21b/tree to the canon tree",
         evidence='lab 3 verdict22 (in progress): tab-icon request timeouts with one fd, no dup, unread data in CLOSE-WAIT; canon4.7 c4.7-d1/d2 (D36 adds workloop epoll-fd closes) app idle ~100 s waiting on network before home; canon4.7 A/B c4.7-d3',
         what='close(): kqueue_closed_fd(fd) runs before the Linux close, while the number still belongs to this descriptor (errno preserved as before); it no longer runs after the close.',
         why="kqueue_closed_fd deletes knotes by descriptor number. After the close another thread could already own the number (a new socket) and have registered its read knote; the late delete removed that knote and closed its dup, so the new socket's response was never read and NSURLSession failed the request after 60 s."),
    dict(id='D41', slug='darlingserver-ipc-kmsg-release-ool-slot-tail',
         fn=lambda: apply_patch(I / 'lab3/verdict22/0162-darlingserver-ipc-kmsg-release-ool-slot-tail.patch'),
         origin='lab 3 (ui-canon2 verdict22 handoff new-series/0162, sha256 4555d5cb; same changed lines as the WIP kmsg-fix.diff)',
         evidence='lab 3 verdict22: server PSS slope +309/+307 -> -0.2/-0.0 MB/h, server RSS at 60 min 318 -> 17-20 MB; canon4.7 c4.7-s1 darlingserver RSS +312 MB/h before it; canon4.7 soak 2',
         what='duct-tape ipc_kmsg: an out-of-line descriptor consumes round_page(length) (16 KiB XNU pages) of ipc_kernel_copy_map and zero-fills the balance, but vm_map_copyin(src_destroy) removed only the host-page (4 KiB) rounded part; the zero-filled tail of each slot is now deallocated.',
         why='The tails stayed mapped and resident in darlingserver for good: about +300 MB/h of anonymous zero pages in hour-long sessions.'),
    dict(id='D42', slug='libkqueue-park-read-knotes-of-never-connected-tcp-sockets',
         fn=lambda: apply_patch(I / 'lab3/verdict22/0164-libkqueue-park-read-knotes-of-never-connected-tcp-sockets.patch'),
         origin='lab 3 (ui-canon2 verdict22 handoff new-series/0164, sha256 b81e380b)',
         evidence='lab 3 verdict22: 111-115 of ~280-305 sockets per launch armed their read knote before connect() and got a bogus EV_EOF at once; with 0164 (run 175) 111 parked, 111 re-added, 0 lost; 0 stuck sockets in 12 launches with 0163+0164; canon4.7 relaunch A/B',
         what='libkqueue linux/read.c: an EPOLLHUP without EPOLLERR on a non-listening TCP socket that has never connected is not delivered as EV_EOF; the knote is parked (KNFL_AWAIT_CONNECT). sys_connect calls kqueue_fd_connected(fd), which re-adds the parked knotes.',
         why='Linux reports EPOLLHUP for a never-connected TCP socket where XNU raises nothing, so read sources armed before connect() saw an immediate EOF.'),
    dict(id='D43', slug='libsyscall-local-anonymous-mach-vm-map-below-vm-prot-all',
         fn=lambda: apply_patch(I / 'main/c48/l2-0022/0001'),
         origin='lab 2 0022 patch 1/6 (lab 2 D36), applied unchanged; lab 2 D38 (= lab 3 0163/0164) skipped: already canon D40/D42 (git apply -R --check PASS)',
         evidence='lab 2 wave 1 phase 1b (mirror a private note, sha256 103ed4c9; apps/wave1/RESULTS.md)',
         what='mach_vm_map() of the own task with no memory object and max protection below VM_PROT_ALL is mapped locally (as for VM_PROT_ALL); VM_FLAGS_PERMANENT/RANDOM_ADDR accepted; logs darling: vm-map-local (32/process).',
         why='darlingserver refused every anonymous map (KERN_NOT_SUPPORTED): JavaScriptCore WTF::makePagesFreezable RELEASE_ASSERT (NetNewsWire, every WebKit/JSC user).'),
    dict(id='D44', slug='emulation-kqueue-workloop-ctl',
         fn=lambda: apply_patch(I / 'main/c48/l2-0022/0002'),
         origin='lab 2 0022 patch 2/6 (lab 2 D37), applied unchanged; lab 2 D38 (= lab 3 0163/0164) skipped: already canon D40/D42 (git apply -R --check PASS)',
         evidence='lab 2 wave 1 phase 1b (mirror a private note, sha256 103ed4c9; apps/wave1/RESULTS.md)',
         what='kqueue_workloop_ctl (syscall 530) implemented in the emulation (workloop create/destroy) instead of ENOSYS.',
         why='ENOSYS sent libdispatch down a simulator fallback that crashed (Bluesky dispatch source invoke SIGSEGV).'),
    dict(id='D45', slug='darlingserver-memory-entries-accept-vm-prot-is-mask',
         fn=lambda: apply_patch(I / 'main/c48/l2-0022/0004'),
         origin='lab 2 0022 patch 4/6 (lab 2 D39), applied unchanged; lab 2 D38 (= lab 3 0163/0164) skipped: already canon D40/D42 (git apply -R --check PASS)',
         evidence='lab 2 wave 1 phase 1b (mirror a private note, sha256 103ed4c9; apps/wave1/RESULTS.md)',
         what='mach_make_memory_entry accepts VM_PROT_IS_MASK (WebKit shared memory).',
         why='WebKit shared-memory setup failed.'),
    dict(id='D46', slug='darlingserver-read-only-masked-memory-entries',
         fn=lambda: apply_patch(I / 'main/c48/l2-0022/0005'),
         origin='lab 2 0022 patch 5/6 (lab 2 D39b), applied unchanged; lab 2 D38 (= lab 3 0163/0164) skipped: already canon D40/D42 (git apply -R --check PASS)',
         evidence='lab 2 wave 1 phase 1b (mirror a private note, sha256 103ed4c9; apps/wave1/RESULTS.md)',
         what='read-only masked memory entries are created as such (WebKit shared memory).',
         why='as D45.'),
    dict(id='D47', slug='darlingserver-task-info-unknown-flavors',
         fn=lambda: apply_patch(I / 'main/c48/l2-0022/0006'),
         origin='lab 2 0022 patch 6/6 (lab 2 D40), applied unchanged; lab 2 D38 (= lab 3 0163/0164) skipped: already canon D40/D42 (git apply -R --check PASS)',
         evidence='lab 2 wave 1 phase 1b (mirror a private note, sha256 103ed4c9; apps/wave1/RESULTS.md)',
         what='task_info answers unknown flavors with KERN_INVALID_ARGUMENT instead of aborting darlingserver.',
         why='an app asking an unimplemented task_info flavor killed darlingserver.'),
    dict(id='D48', slug='emulation-getattrlist-subset-and-at-symlink-nofollow-any',
         fn=lambda: apply_patch(I / 'main/c49/d48.patch'),
         origin='lab 3 0168 (lab 3 verdict23/24 new-series (mirror apps/wave1/_lab3-xctest/patches, v24/patches)), applied unchanged',
         evidence='lab 3 XCTEST-RESULTS A7/A8 (probe fstatat rc -1/22 -> 0, getattrlist(OBJTYPE) rc 0)',
         what='getattrlist packs the fix5 attribute subset (ATTR_CMN_OBJTYPE and friends) with a bounded request log; Darwin AT_SYMLINK_NOFOLLOW_ANY (0x0800) is accepted as NOFOLLOW.',
         why='URL.resourceValues / CFURLCopyResourcePropertyForKey and fstatat(AT_SYMLINK_NOFOLLOW_ANY) failed with EINVAL (NetNewsWire tests).'),
    dict(id='D49', slug='darlingserver-proc-identity-uuid-universal-executable',
         fn=lambda: apply_patch(I / 'main/c49/d49.patch'),
         origin='lab 3 0170 (lab 3 verdict23/24 new-series (mirror apps/wave1/_lab3-xctest/patches, v24/patches)), applied unchanged',
         evidence='lab 3 XCTEST-RESULTS A5 (trap gone l3-227..235)',
         what='proc_identity_self reads LC_UUID from the arm64 slice of a universal (fat) executable.',
         why='the universal xctest agent got ENOEXEC, proc_pidinfo(PROC_PIDUNIQIDENTIFIERINFO) failed and libdispatch trapped ("Unable to get the unique pid") at the first signpost of every logic bundle.'),
    dict(id='D50', slug='libpthread-pthread-c-imported-as-built-by-o2',
         fn=lambda: apply_patch(I / 'main/c49/d50.patch'),
         origin='lab 3 0172 part 1 (lab 3 verdict23/24 new-series (mirror apps/wave1/_lab3-xctest/patches, v24/patches)), applied unchanged',
         evidence='byte-identical to the o2 plan source',
         what='libpthread src/pthread.c enters the canon tree unchanged (darling-wq-h84 source, as o2 built it), so the core builder can rebuild libsystem_pthread.',
         why='D51 changes pthread.c.'),
    dict(id='D51', slug='cooperative-workqueue-threads-swift-concurrency',
         fn=lambda: apply_patch(I / 'main/c49/d51.patch'),
         origin='lab 3 0172 part 2 (lab 3 verdict23/24 new-series (mirror apps/wave1/_lab3-xctest/patches, v24/patches)), applied unchanged',
         evidence='lab 3 verdict24 0172: probe 0/5 cooperative before, 5/5 after; XCTest reaches Test Suite All tests started',
         what='workq_kernreturn REQTHREADS2 workers carry WQ_FLAG_THREAD_COOPERATIVE and libpthread maps it to _PTHREAD_PRIORITY_COOPERATIVE_FLAG, so libdispatch drains the cooperative root queues (Swift concurrency global executor).',
         why='Swift Task work (XCTest execution-extension future, every async test) never ran: generic workers drained the plain root queue.'),
    dict(id='D52', slug='emulation-getattrlist-xnu-shaped-packing',
         fn=lambda: apply_patch(I / 'main/c49/d52.patch'),
         origin='lab 3 0175 (lab 3 verdict23/24 new-series (mirror apps/wave1/_lab3-xctest/patches, v24/patches)), applied unchanged',
         evidence='lab 3 verdict24 0175 (core-l3j)',
         what='getattrlist packs XNU-shaped results: ATTR_CMN_RETURNED_ATTRS, FSOPT_PACK_INVAL_ATTRS, common/dir/file groups from stat, ENTRYCOUNT without . and ..',
         why='resource-value lookups with RETURNED_ATTRS/PACK_INVAL failed (NetNewsWire isDirectory, A4).'),
    dict(id='D53', slug='emulation-statfs-flags-converted-from-linux-st-to-darwin-mnt',
         fn=lambda: apply_patch(I / 'main/c49/d53.patch'),
         origin='lab 3 0176 + 0176b (lab 3 verdict23/24 new-series (mirror apps/wave1/_lab3-xctest/patches, v24/patches)), applied unchanged',
         evidence='lab 3 verdict24 0176 bisect: flags only = Mastodon CoreData opens and runs tests (l3-310)',
         what='statfs/fstatfs/getfsstat convert Linux ST_* f_flags to Darwin MNT_* (+MNT_LOCAL for local fs); 0176b keeps the Linux f_fstypename (the hfs name broke CoreData locking).',
         why='ST_NOSUID read as MNT_SYNCHRONOUS, ST_NODEV as MNT_NOEXEC; MNT_LOCAL depended on ST_RELATIME.'),
    dict(id='D54', slug='emulation-ulock-waiter-table-reset-claimed-by-one-thread',
         fn=lambda: apply_patch(I / 'main/c49/d54.patch'),
         origin='canon4.9 (main lab)',
         evidence='canon4.9 c4.9-r2 hang-23/hang-50 (wl_lock word 0, manager in __ulock_wait, table empty); A/B c4.9-r2 vs r3',
         what='the ulock waiter table reset (first use in the process, or a forked child) is claimed by exactly one thread (pid -> -pid) and published before anyone takes the spinlock.',
         why='the reset ran outside the spinlock: at DisplayHost bootstrap a late first-time caller wiped the table after a waiter registered, the next woken waiter got remaining 0, took the lock without the waiters bit, and its fast-path unlock never woke the registered waiter: the workloop manager slept forever on a free wl_lock (the DisplayHost startup hang).'),
    dict(id='D55', slug='emulation-fcntl-darwin-ofd-record-locks',
         fn=lambda: apply_patch(I / 'main/c410/d55.patch'),
         origin='lab 3 verdict25 0178 (cleared by verdict26)',
         evidence='lab 3 verdict25 gap 2 (SQLite NULL pInode / SQLITE_IOERR_LOCK 3850); verdict26 l3-352 OFD trace (no contention), l3-358/359/370 DemoApp with 0185',
         what='fcntl translates the Darwin OFD record-lock commands (F_OFD_SETLK/SETLKW/GETLK and the timeout forms) to Linux OFD locks (36/37/38).',
         why='Apple libsqlite3 selects its locking style with F_OFD_GETLK; Darling answered EINVAL, so SQLite fell back to dot-file locking (no inode record: NULL pInode crash) or failed with SQLITE_IOERR_LOCK.'),
    dict(id='D56', slug='mach-msg2-and-send-aux-admit-mach-send-notify',
         fn=lambda: apply_patch(I / 'main/c411/d56.patch'),
         origin='lab 3 verdict27 0188 (core-l3v = core-l3o + 0188)',
         evidence='lab 3 verdict27 l3-384/386 (core-l3o: SIGTRAP 0x85, 25 native faults) vs l3-387/388/389/418 (core-l3v: NetNewsWire alive 150 s, 0 faults); gdb msg2 refusal block, libdispatch _dispatch_mach_msg_send x0 0x10000013',
         what="MACH_SEND_NOTIFY (0x80) is admitted in libsystem_kernel's mach_msg2 front-end option mask and in darlingserver mach_msg_send_aux's mask, so the same backend semantics apply as for the legacy trap (which already honours it).",
         why='libdispatch ORs MACH_SEND_NOTIFY into every send it drains on the manager queue (after a full destination queue); msg2 refused it with MACH_SEND_INVALID_OPTIONS and libxpc trapped (NetNewsWire, every launch).'),
    dict(id='D57', slug='arm64-linux-signal-frame-layout-stops-truncating-x16',
         fn=lambda: apply_patch(I / 'main/c411/d57-0193.patch'),
         origin='lab 3 verdict28 0193 (orchestrator 2026-11-06: take 0193; lab 4 L4-0030 superseded, it does not stack on 0193)',
         evidence='lab 3 v28 sigctx28.m: core-l3v suspend state x16/x17/pc wrong 300/300, handler 30/30 -> core-l3w 0/0; startup SIGSEGVs l3-414/422/432 (x16 upper half cleared). lab 4 turn 3 (X16.md, LAB4-STATE.md): 0193 alone, 0 x16 faults in 80 runs, 0 of 1,500 register-probe corruptions',
         what='arm64-only struct linux_a64_ucontext / linux_a64_sigcontext with the Linux kernel layout (uc_sigmask 40, uc_mcontext 176, regs 8, pstate 272, __reserved 288; static asserts), used by sigexc.c state_to_kernel/state_from_kernel (incl. the FPSIMD __reserved scan) and sigaction.c ucontext_linux_to_bsd/mcontext_bsd_to_linux (cpsr into the low 32 bits of pstate).',
         why='the shared linux_ucontext keeps the x86 member order on arm64, so Darling read the signal frame 128 bytes early: its pstate was the real x16 and every context round trip (SIGNAL_SIGEXC_SUSPEND behind thread_suspend, sigexc_handler/sigprocess, forwarded app handlers) truncated x16 to 32 bits; thread_get_state and SA_SIGINFO handlers got garbage.'),
    dict(id='D58', slug='copy-false-anywhere-remaps-in-the-own-task-are-aliased',
         fn=lambda: apply_patch(I / 'main/c411/d58-l4d06.patch'),
         origin='lab 4 L4-0022 (L4-D06) (orchestrator 2026-11-06: keep D06 for the JIT)',
         evidence='lab 4 turn 2/3: JSC initializeSeparatedWXHeaps remaps its 512 MiB executable pool copy=FALSE VM_FLAGS_ANYWHERE; without the alias the executable view never saw JIT code (CSS selector JIT SIGILL); JS 202 -> 89 ms per pass with it; stage 1 D06 on 40/40 vs off 37/40 (3 hangs), 0 faults both',
         what='mach_vm_remap with copy=FALSE and VM_FLAGS_ANYWHERE inside the own task reserves an address and aliases both views on one memfd (source keeps its protection; only resident pages are copied, mincore), as D31 already did for fixed OVERWRITE remaps.',
         why='a copy=FALSE remap is a shared alias in XNU; Darling sent the anywhere form to darlingserver, which made a copy, so the second view never saw later writes (W^X JIT heaps).'),
    dict(id='D59', slug='import-the-h84-mldr-sources-unchanged',
         fn=lambda: apply_patch(I / 'main/c411/d59-l4d00-mldr-import.patch'),
         origin='lab 4 L4-0016 (L4-D00), prerequisite of lab 3 0197',
         evidence='lab 4: the imported sources equal the wq-h84 sources the o2 plan compiles (no behaviour change); canon builder: unchanged imported files are no-ops',
         what='src/startup/mldr: the h84 mldr sources as the o2 plan builds them, imported unchanged so the series can patch mldr.',
         why='mldr is built from sources outside the canon Darling tree; lab 3 0197 fixes mldr itself.'),
    dict(id='D60', slug='rpc-atomic-sections-save-the-raw-linux-signal-mask',
         fn=lambda: apply_patch(I / 'main/c411/d60-0195.patch'),
         origin='lab 3 verdict29/30 0195 (validated in verdict30)',
         evidence='lab 3 v30: core-l3w DuckDuckGo stale thread_get_state 24/3000, unpaced 600-suspend burst aborted (2/2); core-l3x 0 stale in 8000 paced + 1800 unpaced get_state calls (DuckDuckGo, NetNewsWire), sigctx28 2000 suspends x16/x17/pc bad 0',
         what='dserver_rpc_hooks_atomic_begin/end save and restore the raw Linux mask with rt_sigprocmask (blocked set unchanged) instead of the emulated 32-bit BSD sigset.',
         why='the 32-bit BSD sigset dropped the Linux RT bits, so atomic_end inside sigrt_handler unblocked SIGNAL_SIGEXC_SUSPEND; a back-to-back suspend nested a second handler and thread_get_state reported the handler frame.'),
    dict(id='D61', slug='mldr-tpidrro-accepts-a-same-file-same-offset-rx-split',
         fn=lambda: apply_patch(I / 'main/c411/d61-0197.patch'),
         origin='lab 3 verdict30 0197',
         evidence="lab 3 v30: vmawatch30 saw libdyld page 0x15000 split by the stack's own TLS guard (0149) in every app child; tlv30 deterministic repro: core-l3x SIGSEGV 139 (Mastodon l3-462 signature, ~1 in 45 launches); core-l3y 1600/1600 correct TLV addresses on Ice Cubes and NetNewsWire",
         what='the TPIDRRO emulation accepts a VMA that is a piece of the bound __TEXT extent, same file (dev, inode) and file offset for pc, private r-x; the faulting load word must still be the pinned one and libsystem_kernel still proves the genuine prefix; anything else is refused and revoked as before.',
         why="any protection change on part of a bound __TEXT (the TLS guard's patch of __tlv_get_addr, or a hooking library) split the VMA, mldr's exact-extent check revoked the binding and the app died SIGSEGV."),
    dict(id='D62', slug='mldr-rpc-socket-bitmap-never-hands-out-a-live-slot',
         fn=lambda: apply_patch(I / 'main/c412/d62-0199.patch'),
         origin='lab 3 verdict31 0199',
         evidence='lab 3 v31: bitmap31.c (the real code) original: a deterministic collision and 4 of 2,000 simulated lifetimes with collisions; fixed: 0 and 0, ASan clean; DemoApp l3-517 EBADF (-9) on psynch_mutexdrop then interrupt_enter',
         what='socket_bitmap_put stops its shrink at an in-use bit, clamps next_index and frees on a shrink to 0; socket_bitmap_get_unused never dup2s over an open descriptor (skips and keeps the slot).',
         why="the shrink loop's inverted test dropped in-use bits, get() handed a live thread's RPC slot to a new thread, dup2 replaced its darlingserver socket and the new owner's exit closed it: EBADF on the first thread's next RPC."),
    dict(id='D63', slug='mldr-tpidrro-waits-while-the-bound-text-page-is-reprotected',
         fn=lambda: apply_patch(I / 'main/c412/d63-0201.patch'),
         origin='lab 3 verdict31 0201',
         evidence='lab 3 v31: tlv31 (page held rwx for 20 ms while 8 threads enter mid-sequence): core-l3y declined -> SIGSEGV; core-l31a waited 14-16 ms then 1,600/1,600 correct on Ice Cubes and NetNewsWire; Wikipedia + AX runtime l3-572',
         what='a fault at the pinned load while the same file, same offset piece of the bound extent is private but writable waits in 100 us steps up to 50 ms for r-x (nanosleep + PROCMAP_QUERY, async-signal-safe), then applies D61\'s checks; a timeout revokes as before.',
         why="D61 accepted only r-x pieces; a thread entering while another thread had the page rwx (the TLS guard writing its branch, or a hooker) was declined: mapping_changed -> SIGSEGV."),
    dict(id='D64', slug='darlingserver-thread-info-implements-the-xnu-flavors',
         fn=lambda: apply_patch(I / 'main/c412/d64-0202.patch'),
         origin='lab 3 verdict31 0202',
         evidence='lab 3 v31: CompatProbe avfoundation.session-engine, uikit.document-picker, photosui.picker, quicklook.preview-controller crash -> PASS 2/2; Ice Cubes with the AX runtime 0 faults; darlingserver abort attributed with bpftrace (l3-580)',
         what='duct-tape thread_info: THREAD_EXTENDED_INFO (basic + priorities), THREAD_SCHED_TIMESHARE_INFO, FIFO/RR -> KERN_INVALID_POLICY, anything else KERN_INVALID_ARGUMENT (logged once).',
         why='every flavor but BASIC and IDENTIFIER was dtape_stub_unsafe() = abort(): one thread_info call killed darlingserver and every Darling process aborted on its next RPC (ECONNREFUSED -111).'),
    dict(id='D65', slug='tpidrro-emulates-the-libpthread-stack-probe',
         fn=lambda: apply_patch(I / 'main/c412/d65-l4-0062.patch'),
         origin='lab 4 L4-0062 (pin re-made for the canon libsystem_pthread, built deterministically with ZERO_AR_DATE)',
         evidence='lab 4 turn 9: native 8 KiB stack-probe executable SIGSEGV before, CHKSTK_OK after; a hash-drifted pthread is refused as designed; canon pthread: same __chkstk_darwin words at file offset 0xed20 in every canon build',
         what="the TPIDRRO emulation's fourth site: libsystem_pthread __chkstk_darwin (+0xed28) in the prefix, hash- and UUID-pinned, with prefix-root pin lookup and own-thread TSD validation.",
         why="cached libpthread's stack probe reads TPIDRRO_EL0 like the other three sites; unbound it faults once the shared cache maps libpthread."),
    dict(id='D66', slug='mldr-host-dyld-above-the-simulator-cache',
         fn=lambda: apply_patch(I / 'main/c412/d66-l4-0063.patch'),
         origin='lab 4 L4-0063 (STOPGAP address policy)',
         evidence='lab 4 turn 9: GDB collision reproduction (the old hint overlapped the simulator cache and its syscall helpers were overwritten during mapping); the generated cache maps and runs after the move',
         what='the low-address hint for host mappings moves from 0x200000000 to 0x300000000.',
         why='the simulator shared cache maps at 0x180000000 and up; host dyld helpers placed at 0x200000000 collided with it. STOPGAP: remove when the guest/host/cache ranges are allocated disjointly.'),
    dict(id='D67', slug='mldr-tpidrro-binds-sites-inside-the-mapped-shared-cache',
         fn=lambda: apply_patch(I / 'main/c412/d67-l4-0065.patch'),
         origin='lab 4 L4-0065',
         evidence='lab 4 turn 10: cached libdyld TLV and pthread stack-probe sites prebound and emulated in every cache-admitted app (Bluesky, Wikipedia, Ice Cubes, T3 Code); tamper 30/30; cache-off pins unchanged',
         what='tpidrro_set_shared_cache() admits DYLD_SHARED_CACHE_DIR (private region, one owner-only directory, owned read-only cache files on one device); an authenticated pin whose file is not mapped is looked up by install name in the mapped cache image table (same UUID, file type, __TEXT at the image address, pinned words) and bound; a cached site is checked by file identity and file offset.',
         why='with the shared cache the pinned images are not mapped from their own files, so the fault-time checks could not bind them and the app faulted.'),
    dict(id='D68', slug='vchroot-host-path-symlinks-after-the-exit-path',
         fn=lambda: apply_patch(I / 'main/c412/d68-l4-0068.patch'),
         origin='lab 4 L4-0068',
         evidence='lab 4 turn 10: Ice Cubes and NetNewsWire CoreGlyphs bundle traps gone (libsystem_kernel rebuilt; the emulation_dyld copy compile-checked only, as every canon core)',
         what='vchroot_userspace.c clears unknown_component when the walk enters /Volumes/SystemRoot.',
         why='a host-path symlink resolved after the exit path kept the unknown-component state and failed lookups in a prefix without /Volumes.'),
    dict(id='D69', slug='csops-identity-and-entitlements-proc-info-extended-id-mach-vm-region-flavors',
         fn=lambda: apply_patch(I / 'main/c412/d69-l2-0038b.patch'),
         origin='lab 2 sharesheet 0038b (L2-SS-0013, 0014, 0015); its thread_info part = D64, its mach_vm_region part = D71 (lab 3 0206), its lab 3 0167 part = D36/D43',
         evidence='lab 2: sharingd abort after an unserved flavor (sd8-sd11); tccd proc_pidpath_audittoken ENOSYS -> resolved (cp10->cp11); tccd identifies com.frostline.compatprobe (cp14, before <ID of InvalidCode>); sharingd reads its 29,552-byte entitlements blob and stays up (nnwg)',
         what='BSD 545 proc_info_extended_id -> sys_proc_info; csops CS_OPS_IDENTITY = the CodeDirectory identifier, CS_OPS_ENTITLEMENTS_BLOB = the simulator __TEXT,__entitlements section as an XML blob (else the code-signature slot), the executable opened by its host path.',
         why='every process reported no code-signing identity and no entitlements; an unserved region flavor aborted darlingserver and with it every process; syscall 545 was unimplemented in every daemon.'),
    dict(id='D70', slug='string-sysctls-report-the-terminating-nul-hw-machine-arm64',
         fn=lambda: apply_patch(I / 'main/c412/d70-0205.patch'),
         origin='lab 3 verdict31 0205',
         evidence='lab 3 v31: CompatProbe header hw.machine = "aarch6" before, "arm64" after; 16 string-sysctl callers use the size-query pattern',
         what='copyout_string reports strlen + 1 for a size query (as XNU), capped at the buffer; hw.machine maps aarch64 to arm64.',
         why='every string sysctl read through query-size/allocate/read lost its last character; Darwin on Apple silicon reports arm64.'),
    dict(id='D71', slug='darlingserver-unimplemented-mach-routines-answer-kern-not-supported',
         fn=lambda: apply_patch(I / 'main/c412/d71-0206.patch'),
         origin='lab 3 verdict31 0206 (supersedes the mach_vm_region hunk of lab 2 0038b)',
         evidence='lab 3 v31: Ice Cubes lost darlingserver after ~30 min on core-l31b (l3-640); core-l31d with 0206: DemoApp 7/7 incl. a 60-min soak',
         what='dtape_stub_unsupported_kr(): the 90 dtape_stub_unsafe() sites inside the 87 kern_return_t routines (host, memory, processor, task, thread, kext) answer KERN_NOT_SUPPORTED with one log line; unsafe stubs stay in void/bool/lock/pmap internals.',
         why='those routines are MIG-served to user messages; one legal call from any process aborted darlingserver and with it every Darling process.'),
    dict(id='D72', slug='workloop-native-gate-handoff-to-parked-kevent-id-callers',
         fn=lambda: apply_patch(I / 'main/c412/d72-l4-0079.patch'),
         origin='lab 4 turn 12 L4-0079 (core-l4o); canon form: the handoff waits only while the count is positive',
         evidence='lab 4: 8-CPU cold launches stalled 5.9-24.4 s in 4 of 6 (main thread in __ulock_wait on workloops[7].native_gate); with L4-0079 0 of 8 and 0 of 6 with the cache; 30-min DemoApp 8 CPUs 0 faults',
         what='kevent_id callers that block on a record\'s native_gate count themselves in gate_waiters first; wl_native_pump does not take the gate (50 us naps) while the count is positive, at both of its gate sites.',
         why='os_unfair_lock is unfair: the pump released and re-took the gate within microseconds, and with idle CPUs a parked caller (the app main thread) kept losing. A count made negative by the plain release zeroing a reused record must not park the pump, so canon tests > 0.'),
    dict(id='D73', slug='protection-class-fcntl-platforminfo-cs-status-cdhash-getattrlistbulk-vm-copy-entries',
         fn=lambda: apply_patch(I / 'main/c412/d73-l2-c03.patch'),
         origin='lab 2 canon-port C03 (lab 2 0040 rebased on canon4.11)',
         evidence='lab 2: lsd MobileInstallation enumeration (getattrlistbulk ENOTSUP before, run ls10), cross-process large XPC data; CompatProbe 69 PASS with canon defaults on core-l2c1',
         what='fcntl F_SETPROTECTIONCLASS/F_GETPROTECTIONCLASS answer ENOTSUP; proc_info PROC_PIDPLATFORMINFO; csops CS_OPS_STATUS and CS_OPS_CDHASH; getattrlistbulk(2) with XNU semantics through getattrlistat; MAP_MEM_VM_COPY memory entries in darlingserver.',
         why='Foundation/CoreFoundation directory enumeration, platform and code-signing queries and large XPC payloads failed or aborted on the stubs.'),
    dict(id='D74', slug='fileports-through-darlingserver',
         fn=lambda: apply_patch(I / 'main/c412/d74-l2-c09.patch'),
         origin='lab 2 canon-port C09 = lab 4 L4-0019 = lab 3 WebKit canon-port darling/0003 (one copy)', evidence='lab 2 REPORT turn 5 (a private note)',
         what='fileport_makeport/fileport_makefd go through two appended darlingserver RPCs (86 s2c_helper_register restored, 87, 88) with a genuine IKOT_FILEPORT kobject.',
         why='the stubs called the removed LKM API; pasteboard reads arrive as file ports (lab 2: paste read-back SIGABRT).'),
    dict(id='D75', slug='iopolicysys-get-set-xnu-semantics',
         fn=lambda: apply_patch(I / 'main/c412/d75-l2-c10.patch'),
         origin='lab 2 canon-port C10', evidence='lab 2 REPORT turn 5 (a private note)',
         what='iopolicysys(2) stores and returns per-(scope, type) policies with xnu command numbers (GET 1, SET 2) and validation; thread scope in TLS.',
         why='the stub returned 0 without writing; NSFileCoordinator asserted materializationOffState (lab 2 fp5).'),
    dict(id='D76', slug='statfs-family-guest-mount-names-and-fsid',
         fn=lambda: apply_patch(I / 'main/c412/d76-l2-c11.patch'),
         origin='lab 2 canon-port C11', evidence='lab 2 REPORT turn 5 (a private note)',
         what='statfs/fstatfs/getfsstat: f_fsid = {st_dev, 0} (as getattrlist ATTR_CMN_FSID); f_mntonname is the guest name of the mount.',
         why='no volume matched a file, LaunchServices returned -43 for bundle containers and registration -10661 (lab 2 fp8/fp9).'),
    dict(id='D77', slug='getattrlist-volume-group-and-dir-mountstatus',
         fn=lambda: apply_patch(I / 'main/c412/d77-l2-c12.patch'),
         origin='lab 2 canon-port C12', evidence='lab 2 REPORT turn 5 (a private note)',
         what='getattrlist packs the xnu volume group (VOLUME_SUPPORTED was 0) and ATTR_DIR_MOUNTSTATUS; a volume request without ATTR_VOL_INFO is EINVAL.',
         why='CoreServices volume queries saw no volume attributes.'),
    dict(id='D78', slug='sandbox-extension-calls-stopgap',
         fn=lambda: apply_patch(I / 'main/c412/d78-l2-c13.patch'),
         origin='lab 2 canon-port C13', evidence='lab 2 REPORT turn 5 (a private note)',
         what='STOPGAP (as D02 call 2): __mac_syscall("Sandbox") extension calls 5, 6, 7, 8, 0x50: issue writes an xnu-shaped token, consume returns a handle, the rest succeed; nothing is enforced.',
         why='pasted: "Could not create sandbox extension ... ENOSYS" (lab 2 fp17). Removal: a sandbox policy model.'),
    dict(id='D79', slug='darlingserver-mach-port-kqchan-notifications-outlive-the-kqchan-safely',
         fn=lambda: apply_patch(I / 'main/c412/d79-l3-0207.patch'),
         origin='lab 3 verdict32 0207', evidence='lab 3 verdict32 (apps/wave1/XCTEST-RESULTS.md); a private note',
         what='Kqchan::MachPort no longer hands a raw this to the duct-taped kqchan: notification delivery and teardown are synchronised, so a knote posted on the microthread worker can no longer run _sendNotification on a kqchan the main thread freed; the waitq-waiter path checks callback.',
         why='THE AX-runtime darlingserver SIGSEGV (lab 3 l3-641, l3-719; canon r4 1 of 3 one-hour runs): use-after-free in Kqchan::_sendNotification from mach_port_destruct; root-caused from a core dump; lab 3: 2 clean one-hour AX-stress runs.'),
    dict(id='D80', slug='csops-simulator-default-entitlements-for-apps-that-carry-none',
         fn=lambda: apply_patch(I / 'main/c412/d80-l3-0208-delta.patch'),
         origin='lab 3 verdict32 0208, lab 3 part only (its lab 2 0038b csops hunk = D69)', evidence='lab 3 verdict32 (apps/wave1/XCTEST-RESULTS.md); a private note',
         what='CS_OPS_ENTITLEMENTS_BLOB: when the target is the main executable of an .app/.appex and carries no entitlements, serve the set Xcode simulator signing would generate from its own Info.plist (application-identifier, keychain-access-groups); anything that carries entitlements gets exactly them.',
         why='apps built without entitlements had no keychain access group: every keychain call -34018 (lab 3 v31 l3-700).'),
    dict(id='D81', slug='darwin-interface-names',
         fn=lambda: apply_patch(I / 'main/c412/d81-l3-0210.patch'),
         origin='lab 3 verdict32 0210', evidence='lab 3 verdict32 (apps/wave1/XCTEST-RESULTS.md); a private note',
         what='Darwin interface names (lo0, en0) for the host interfaces in the network emulation.',
         why='apps and frameworks that look up Darwin interface names found none.'),
    dict(id='D82', slug='xattr-calls-map-darwin-names',
         fn=lambda: apply_patch(I / 'main/c412/d82-l3-0212.patch'),
         origin='lab 3 verdict32 0212', evidence='lab 3 verdict32 (apps/wave1/XCTEST-RESULTS.md); a private note',
         what='every xattr call maps Darwin attribute names onto the Linux user. namespace and back.',
         why='xattr reads and writes of Darwin names failed on Linux.'),
    dict(id='D83', slug='mldr-passes-executable-boothash-in-apple',
         fn=lambda: apply_patch(I / 'main/c412/d83-l4-d01.patch'),
         origin='lab 3 WebKit canon-port darling/0001 = lab 4 L4-D01 (L4-0017)', evidence='lab 3 verdict32 (apps/wave1/XCTEST-RESULTS.md); a private note',
         what='mldr passes executable_boothash in apple[] (libmalloc browser xzone config).',
         why='WebKit helpers expect the boothash entry.'),
    dict(id='D84', slug='memory-entries-starting-inside-a-page-export-as-snapshots',
         fn=lambda: apply_patch(I / 'main/c412/d84-l4-d02-canon.patch'),
         origin='lab 3 WebKit canon-port darling/0002 = lab 4 L4-D02 (L4-0018), canon form on D73 (vm_copy kept)', evidence='lab 3 verdict32 (apps/wave1/XCTEST-RESULTS.md); a private note',
         what='an exported memory entry whose start is not page-aligned is a snapshot (as D39b); page-aligned starts keep the aliasing share; decisions logged (first 400).',
         why='the share path remapped a first page that other threads were writing (malloc sub-allocations).'),
    dict(id='D85', slug='posix-shm-in-the-prefix',
         fn=lambda: apply_patch(I / 'main/c412/d85-l4-d04.patch'),
         origin='lab 3 WebKit canon-port darling/0004 = lab 4 L4-D04 (L4-0020)', evidence='lab 3 verdict32 (apps/wave1/XCTEST-RESULTS.md); a private note',
         what='POSIX shm objects live in the prefix (/private/var/shm), outside the launch Landlock write boundary.',
         why='shm_open failed for WebKit under the Landlock boundary.'),
    dict(id='D86', slug='accessx-np',
         fn=lambda: apply_patch(I / 'main/c412/d86-l2-c20.patch'),
         origin='lab 2 canon-port C20 (turn 6)', evidence='lab 2 REPORT turn 6 (a private note)',
         what='accessx_np (284): XNU access_extended over the descriptor table; R/W/X and extended bits map onto faccessat; _DELETE_OK/_RMFILE_OK check the parent directory.',
         why='CoreServicesInternal _URLReplaceObject calls it before replaceItemAtURL:; ENOSYS failed every atomic replace (lsd CSStore saves, lab 2 fo1).'),
    dict(id='D87', slug='host-procfs-reads-and-proc-info-sizes',
         fn=lambda: apply_patch(I / 'main/c412/d87-l2-c21.patch'),
         origin='lab 2 canon-port C21 (turn 6)', evidence='lab 2 REPORT turn 6 (a private note)',
         what='read_string() reads /proc and /sys through the host namespace with raw openat; PROC_PIDT_SHORTBSDINFO and PROC_PIDTHREADINFO return sizeof their struct.',
         why='a Frostline prefix has no /proc: proc_pidinfo SHORTBSDINFO/TBSDINFO/TASKINFO/THREADINFO and kern.proc.pid answered ESRCH for every process (lab 2 fq2); a return of 1 read as failure.'),
    dict(id='D88', slug='pthread-canceled-cache-and-direct-reply-send',
         fn=lambda: apply_patch(I / 'main/c412/d88-l2-c23.patch'),
         origin='lab 2 canon-port C23 (turn 7)', evidence='lab 2 REPORT turn 7 (a private note)',
         what='the client stores darlingserver ENOSYS for pthread_canceled (one atomic flag per process) and answers later cancellation checks itself; MessageQueue::sendOrPush sends a reply from the calling thread (sendmsg MSG_DONTWAIT) when nothing is queued, else queues as before.',
         why='every libsystem_kernel cancellation point asked darlingserver, which has never implemented cancellation: 40 % of all calls (lab 2 dp2: 129k of 318k RPCs per 40 s launch); each reply woke the epoll thread.'),
    dict(id='D89', slug='darlingserver-per-call-counters-diagnostic',
         fn=lambda: apply_patch(I / 'main/c412/d89-l2-c24.patch'),
         origin='lab 2 canon-port C24 (turn 7)', evidence='lab 2 REPORT turn 7 (a private note)',
         what='DIAGNOSTIC: per-(pid, call) RPC counters, on and dumped by touching <prefix>/private/var/run/frostline-dserver-stats.req; one load per call while off.',
         why='lab 2 attributed the launch RPC load with it.'),
    dict(id='D93', slug='workloop-pump-kick-and-thread-start-futex',
         fn=lambda: apply_patch(I / 'main/c412/d93-l2-c25.patch'),
         origin='lab 2 canon-port C25 (turn 7)', evidence='lab 2 REPORT turn 7 (a private note)',
         what='each workloop native backend gets a non-blocking kick pipe (an EVFILT_READ knote in its own kqueue): a kevent_id caller counts itself and kicks under wl_lock before parking on the gate; idle pumps wait 1 s (was 10 ms) without sched_yield; retire clears the fds under wl_lock. mldr threads.c: the thread creator waits on a futex word instead of sched_yield. Builds on D72 (canon form kept: handoff while > 0).',
         why='timed epoll_pwait 302k and sched_yield 789k per launch window; lab 2 dp5 -> dp8: CPU of all processes 52.2 -> 26.5 s, run-queue wait 62.0 -> 10.7 s.'),
    dict(id='D94', slug='proc-info-host-procfs-opens',
         fn=lambda: apply_patch(I / 'main/c412/d94-l2-c27.patch'),
         origin='lab 2 canon-port C27 (turn 7)', evidence='lab 2 REPORT turn 7 (a private note)',
         what='PROC_PIDTBSDINFO (/proc/stat), PROC_PIDREGIONPATHINFO/REGIONPATH (/proc/<pid>/smaps) and PROC_PIDLISTTHREADS (/proc/<pid>/task) open the host path (D87 covered read_string only).',
         why='PROC_PIDTBSDINFO answered ESRCH for every pid: pkd refused every client (lab 2 ek2).'),
    dict(id='D95', slug='volume-rename-swap-excl-capabilities',
         fn=lambda: apply_patch(I / 'main/c412/d95-l2-c28-volcaps.patch'),
         origin='lab 2 canon-port C28 (turn 7)', evidence='lab 2 REPORT turn 7 (a private note)',
         what='getattrlist ATTR_VOL_CAPABILITIES marks VOL_CAP_INT_RENAME_SWAP/RENAME_EXCL valid and supported on ext2/3/4, tmpfs, xfs, btrfs, f2fs (C28 volume part only; its xattr part = D82).',
         why='renameatx_np RENAME_EXCHANGE/NOREPLACE work there; Foundation replaceItemAt checks the capability.'),
    dict(id='D96', slug='fsgetpath-file-id-table',
         fn=lambda: apply_patch(I / 'main/c412/d96-l2-c04.patch'),
         origin='lab 2 canon-port C04', evidence='lab 2 REPORT turns 1-8 (a private note)',
         what='fsgetpath(2) answers for every (fsid, object id) this process was given by getattrlist (a per-process file-id table noted at getattrlist time); other ids ENOENT. Was ENOTSUP for everything.',
         why='taken now as C30 prerequisite: C30 advertises VOL_CAP_FMT_PATH_FROM_ID, which promises fsgetpath can turn a reported id back into its path (lab 2 tested C30 on a tree with C04 since core-l2c2). Not taken in r8 (no consumer then).'),
    dict(id='D97', slug='getattrlist-cmnext-file-ids-path-from-id',
         fn=lambda: apply_patch(I / 'main/c412/d97-l2-c30.patch'),
         origin='lab 2 canon-port C30', evidence='lab 2 REPORT turns 1-8 (a private note)',
         what='getattrlist packs the common-extended group (FSOPT_ATTR_CMN_EXTENDED: LINKID, REALDEVID, REALFSID, CLONEID, EXT_FLAGS, PRIVATESIZE, NOFIRMLINKPATH, RECURSIVE_GENCOUNT) after the file group; volumes report VOL_CAP_FMT_PATH_FROM_ID; CMNEXT LINKID/CLONEID ids are noted for fsgetpath.',
         why='CoreServicesInternal fills an FSNode file id only with PATH_FROM_ID; without it every FSNode was nil, LaunchServices never parsed a Mach-O, every bundle got platform 0 and nothing bound to its extension point (lab 2 pf3/pf7/fs9).'),
    dict(id='D98', slug='darlingserver-syscall-free-context-switch-and-wake-fd-rearm',
         fn=lambda: apply_patch(I / 'main/c412/d98-l2-c32-c33.patch'),
         origin='lab 2 canon-port C32/C33 (turn 8)', evidence='lab 2 REPORT turns 1-8 (a private note)',
         what='microthread getcontext/setcontext without rt_sigprocmask (glibc aarch64 ucontext layout; the thread real mask read once and stored); the epoll loop resets and re-arms its wakeup eventfd only when its armed state changes.',
         why='lab 2 tp-sn-j -> k: darlingserver syscalls 5.62 M -> 2.89 M per 40 s cold launch (rt_sigprocmask 1.88 M -> 0, epoll_ctl 441k -> ~0).'),
    dict(id='D99', slug='darlingserver-zero-copy-out-of-line-transport-opt-in',
         fn=lambda: apply_patch(I / 'main/c412/d99-l2-c36.patch'),
         origin='lab 2 canon-port C36 (turn 9; canon412 form: one call site moved for D84)', evidence='lab 2 REPORT turn 9 (zc4 vs vm9-sn2)',
         what='OPT-IN (dormant unless <prefix>/private/var/run/frostline-dserver-zerocopy exists; run.py --darlingserver-zerocopy, token dszc): regions of 64 KiB or more travel as pages of a sealed memfd; copyin references a sealed memfd the range still maps unmodified, else reads once into a new one; copyout maps MAP_PRIVATE; sealed snapshot entries map copy-on-write.',
         why='LaunchServices store copies: 26.3 GB copied per 40 s Simplenote launch (3,342 reads + 2,229 writes of 4-8 MB); with it 5.3 GB / 0.9 MB, all-process CPU 24.8 -> 19.0 s (lab 2).'),
    dict(id='D100', slug='STOPGAP-workloop-machport-knote-reacknowledge',
         fn=lambda: apply_patch(I / 'main/c412/d100-l2-c39.patch'),
         origin='lab 2 canon-port C39 (turn 10; lab 2 tree form, which has C25 = canon D93)', evidence='lab 2 REPORT turn 10 (notifyd hang 5/5 -> 0/5)',
         what='STOPGAP: an idle workloop pump re-acknowledges its Mach-port knotes (libkqueue darling_kqueue_machport_resync = kn_modify with each knote\'s own kevent) on its first idle long wait, then every fourth; the first 25 long waits of a pump are 200 ms.',
         why='darlingserver can stop notifying a Mach-port kqchan with queued messages (notifyd service port 5-19 msgs queued, no notification): the genuine notifyd hung its first client in 5/5 launches. Remove when lab 3 fixes kqchan.cpp.'),
    dict(id='D101', slug='setattrlist-xnu-settable-common-attributes',
         fn=lambda: apply_patch(I / 'main/c412/d101-l2-c41.patch'),
         origin='lab 2 canon-port C41 (turn 10; applies unchanged)', evidence='lab 2 REPORT turn 10 (rp10b strace, rpg10 gdb; lsw10-28 vs -29)',
         what='setattrlist accepts XNU settable common attributes up to ATTR_CMN_FLAGS: CRTIME/CHGTIME/BKUPTIME accepted and not stored, FINDERINFO via the com.apple.FinderInfo xattr, OWNERID/GRPID = chown, FLAGS only 0. The builder recompiles setattrlistat.c/fsetattrlist.c (INCLUDERS/INCLUDED).',
         why='EINVAL on ATTR_CMN_CRTIME made CFURLSetResourcePropertiesForKeys fail inside _URLReplaceObject: Foundation replaceItemAt and the LaunchServices store save failed with Cocoa 512.'),
    dict(id='D102', slug='generic-sandbox-extension-without-subject',
         fn=lambda: apply_patch(I / 'main/c412/d102-l2-c50.patch'),
         origin='lab 2 canon-port C50 (turn 13; applies unchanged on D101)', evidence='lab 2 REPORT turn 13',
         what='__mac_syscall sandbox extension issue: a NULL subject (sandbox_extension_issue_generic, type 3) is the empty subject instead of EFAULT.',
         why='tccd issues a generic extension with every camera/microphone grant; EFAULT made it reply kTCCErrorDomain 6 and AVFoundation read the grant as denied.'),
    dict(id='D103', slug='retire-c39-stopgap',
         fn=lambda: apply_patch(I / 'main/c412/d103-revert-c39.patch'),
         origin='canon (orchestrator ROOT, lab 2 t14 LAB2-NOTE-t14-c39-removal.md)', evidence='lab 2 t14: 5/5 UI without C39 with 0220-0222; 0/5 without both',
         what='Reverts D100 (lab 2 C39 STOPGAP: idle workloop Mach-port knote re-acknowledge).',
         why='lab 3 0220-0222 fix the lost kqchan notification in darlingserver and the client shim; C39 retired with them.'),
    dict(id='D104', slug='ulock-leave-never-negative',
         fn=lambda: apply_patch(I / 'main/c412/d105-l3-0216.patch'),
         origin='lab 3 v33 0216 (canon form)', evidence='lab 3 v33 ulkt33',
         what='A leaving ulock waiter never reports a negative waiter count (conservative 1).',
         why='A lost count left a waiter asleep (ulkt33 catches it in ~10 s).'),
    dict(id='D105', slug='readonly-memory-entry-whole-mapping-live',
         fn=lambda: apply_patch(I / 'main/c412/d104-l3-0219-canon.patch'),
         origin='lab 3 v33 0219 (canon form: D73 vm_copy kept)', evidence='lab 3 v33 (Ionic splash -> tutorial)',
         what='A read-only masked memory entry of a range that is a whole anonymous mapping (or a shared region) shares the live pages; heap sub-ranges keep the D39b snapshot.',
         why='Every WebKit IPC::TransferString >= 16 KiB arrived in WebContent as NULs (snapshot taken before WebCore copied the data in).'),
    dict(id='D106', slug='darlingserver-kqchan-in-order-reply-push-recoverable',
         fn=lambda: apply_patch(I / 'main/c412/d106-l3-0220.patch'),
         origin='lab 3 v33 0220', evidence='lab 3 v33 (lab 4 s17 death chain)',
         what='darlingserver: Mach port kqchan requests run in order (no dropped events); reply-push collisions are recoverable (no terminate).',
         why='Lab 4 s17 death chain; the lost notification behind lab 2 C39.'),
    dict(id='D107', slug='kqueue-udata-registration-survives-recreate',
         fn=lambda: apply_patch(I / 'main/c412/d107-l3-0221.patch'),
         origin='lab 3 v33 0221', evidence='lab 3 v33 kqm33 25-28/40 -> 0/140',
         what='A udata-specific registration survives a cancel/recreate on the same ident (workloop shim + libkqueue copyin).',
         why='A MACH_RECV source created while the cancelled one still existed got ENOTSUP and never fired (ports stop draining).'),
    dict(id='D108', slug='workloop-changelist-retry-without-round-limit',
         fn=lambda: apply_patch(I / 'main/c412/d108-l3-0222.patch'),
         origin='lab 3 v33 0222', evidence='lab 3 v33 wlr33',
         what='A workloop callback changelist is retried without a round limit (XNU/libpthread semantics).',
         why='ESTALE from ASYNC_LEAVE under re-enqueue hit the 32-round abort: lab 4 Ice Cubes SIGTRAP (kevent_qos.c:744).'),
    dict(id='D109', slug='s2c-signal-block-and-abandoned-reply-discard',
         fn=lambda: apply_patch(I / 'main/c415/d109-0226-s2c-signal-block-and-abandoned-reply-discard.patch'),
         origin='lab 3 v35 0226', evidence='lab 3 v35 tts35 (darlingserver deaths 2/3 -> 0/3; real apps 10/10)',
         what='The client blocks signals while answering an S2C request; darlingserver discards a late (abandoned) S2C reply and a duplicate reply is no longer fatal.',
         why='A signal during the S2C mmap wait abandoned the reply; the late answer corrupted the next S2C call or killed darlingserver (S2C reply but thread already had one pending): every client then got -111 (NetNewsWire task_threads 0x1000440c, TapLedger). Partial: a signal can still fail the reply copyout.'),
    dict(id='D110', slug='per-device-active-cpu-counts',
         fn=lambda: apply_patch(I / 'main/c415/d110-d110-per-device-cpu-counts.patch'),
         origin='main lab (canon4.15 item 3; owned by canon3)', evidence="canon4.15 r1: CompatProbe darwin.sysinfo per device; v1 (every count = the device's) crashed DisplayHost on CPUs 4-7",
         what="The active/available CPU counts are the CPUs a process may run on (its affinity: the Frostline device's budget): host_info avail_cpus/physical_cpu/logical_cpu, commpage ACTIVE_CPUS, hw.availcpu and the new hw.activecpu. The maximum counts (hw.ncpu, host_info max_cpus and *_max, commpage NCPUS/PHYSICAL/LOGICAL) stay the host's.",
         why="Every device saw the host's CPU count, so apps sized libdispatch root queues and Swift/NSOperation pools for the host, not their budget. The maximum stays the host's because CPU ids index per-CPU arrays (libdispatch: hw.logicalcpu_max)."),
    dict(id='D111', slug='mincore-page-align',
         fn=lambda: apply_patch(I / 'main/c415/d111-C53-darling-mincore-page-align.patch'),
         origin='lab 2 C53 (turn 16)', evidence='lab 2 turn 16 (assistantd via Contacts/SQLite, chain A intents.donations PASS)',
         what='sys_mincore aligns the address down to the 4096-byte page and extends the length (XNU trunc_page/round_page), one vector byte per page.',
         why="Apple's SQLite fts3_tokenizer() validates pointers with mincore(ptr, 8, &v) and trapped on EINVAL for an unaligned address."),
    dict(id='D112', slug='signal-cannot-fail-or-lose-an-rpc',
         fn=lambda: apply_patch(I / 'main/c415/d112-0228-signal-cannot-fail-or-lose-an-rpc.patch'),
         origin='lab 3 v36 0228', evidence='lab 3 v36: tts35 x30 on canon4.14+0228 0 task_threads failures, 0 server deaths, 0 S2C deadlocks; NetNewsWire x20 5.10 s; CompatProbe 67',
         what="An S2C signal can no longer fail or lose an RPC: a reply that reaches the client's interrupt wait while interrupt_enter waits behind the call is kept (pushed back and promoted), not dropped; the drop path logs lab3-0228 pushed-reply-dropped.",
         why='On stock, call.cpp dropped such a reply at warning level and the thread waited forever (3 in 20 plain NetNewsWire launches would have been dropped); completes canon D109 (0226).'),
    dict(id='D113', slug='dtape-waits-survive-spurious-resume',
         fn=lambda: apply_patch(I / 'main/c415/d113-0230-dtape-waits-survive-spurious-resume.patch'),
         origin='lab 3 v36c 0230', evidence='lab 3 v36c: gdb caught dtape_condvar_signal(SIZE_MAX) resuming one thread 756M times; D112+0230 0 darlingserver deaths in 9 CompatProbe runs, the unlink fired in 2 of 6 services runs, tts35 5/5',
         what='A duct-tape condvar or mutex waiter that is resumed by something other than its signaler unlinks itself before it waits again, so it is never queued twice.',
         why='A spuriously resumed waiter re-added itself while still queued; the wait queue became a cycle and darlingserver died with std::bad_alloc (stock canon4.15 and D112 CompatProbe runs; canon4.16 A/B arm A ab1 r6).'),
    dict(id='D114', slug='vm-map-lp64-is-mach-vm-map',
         fn=lambda: apply_patch(I / 'main/c418/d114-L3-0237-vm-map-lp64-is-mach-vm-map.patch'),
         origin='lab 3 v39 0237', evidence='lab 3 v39: Dart VM AllocateAligned uses vm_map; darlingserver refused the anonymous map (timeline.cc:1713 Out of memory) in LocalSend, Habo, Open Food Facts; with 0237 ready and alive 9/9, 0 faults',
         what="On LP64, vm_map forwards to mach_vm_map, so anonymous maps of the caller's own task take the local path; named memory entries still reach darlingserver through mach_vm_map's MIG fallback.",
         why="Every Flutter app aborted at start: darlingserver's MIG vm_map refuses anonymous self-task maps that mach_vm_map serves locally."),
    dict(id='D115', slug='thread-selfusage',
         fn=lambda: apply_patch(I / 'main/c418/d115-L3-0238-thread-selfusage.patch'),
         origin='lab 3 v39 0238', evidence='lab 3 v39: >= 16k unknown-syscall nr=482 per Flutter launch before, 0 after',
         what="BSD 482 thread_selfusage returns the calling thread's CPU time (Linux CLOCK_THREAD_CPUTIME_ID, timebase 1/1).",
         why='The syscall was unknown; per-thread CPU clocks failed and every call logged an unknown-syscall line.'),
    dict(id='D116', slug='csops-der-entitlements',
         fn=lambda: apply_patch(I / 'main/c418/d116-L3-0239-csops-der-entitlements.patch'),
         origin='lab 3 v39 0239', evidence='lab 3 v39: DER byte-exact vs Apple on 4 of 4 samples; in-app Element X DER empty -> 111 B, Dime ad-hoc EINVAL -> 380 B',
         what='csops serves CS_OPS_DER_ENTITLEMENTS_BLOB for the section, signature slot 5 and the default set through a built-in XML plist to CoreEntitlements DER encoder; XML answers unchanged; capped csops-ent diagnostic (16 lines per process).',
         why='DER entitlement queries returned empty or EINVAL, so CoreEntitlements callers saw no entitlements (Element X keychain entitlement error).'),
    dict(id='D117', slug='psynch-errors-are-errno',
         fn=lambda: apply_patch(I / 'main/c419/d117-L3-0248.patch'),
         origin='lab 3 v42 0248', evidence='lab 3 v42: cvprobe timedwait_etimedout 0/20 -> 20/20; LocalSend Dart ConditionVariable::Notify abort 2 of 3 trace-off runs -> 0 of 26',
         what="The nine psynch wrappers (cvbroad, cvclrprepost, cvsignal, cvwait, mutexdrop, mutexwait, rw_rdlock, rw_unlock, rw_wrlock) return darlingserver's positive error as -errno (XNU: errno with the carry set) instead of as the update value.",
         why='pthread_cond_timedwait never returned ETIMEDOUT and libpthread folded error codes into its condvar/mutex sequence words; the counters drifted until pthread_cond_signal aborted with EAGAIN.'),
    dict(id='D118', slug='darlingserver-receive-slots',
         fn=lambda: apply_patch(I / 'main/c419/d118-L3-0253.patch'),
         origin='lab 3 v43 0253', evidence='lab 3 v43: building/destroying the 16-slot array was ~14 % of darlingserver samples under an RPC loop; with the kept slots each RPC ~9 % faster, server CPU -7..-17 %',
         what='MessageQueue::receiveMany keeps its 16 receive slots in the queue across calls; a slot whose message is handed on is replaced with a fresh Message, the others are reused. Same recvmmsg, flags, buffers and descriptors, same lock.',
         why="Every receive round constructed and destroyed 16 Message objects (malloc'd control header, zeroed 256-byte buffer, std::function), two rounds per wake-up."),
    dict(id='D119', slug='run-loop-rpc-elision-and-rseq-getcpu',
         fn=lambda: apply_patch(I / 'main/c420/d119-0116.patch'),
         origin='lab 3 v44 L3-0255 (PR #21)', evidence='lab 3 v44: main-thread RPCs -19..-27 % on every app (Ice Cubes 1.7k -> 1.3k/s), darlingserver CPU -3..-8 %, fps flat',
         what='libsystem_kernel: mach_port_extract_member of the pair this thread last inserted is deferred and cancelled by a re-insert (sent before any call that can observe the membership); getcpu reads rseq cpu_id; unchanged-deadline timer re-arm elision exists, off by default (FROSTLINE_RPC_ELIDE=3). Kill switches FROSTLINE_RPC_ELIDE=0, FROSTLINE_RSEQ_CPU=0.',
         why='CFRunLoop inserts and extracts the main queue port into the mode port set on every iteration: two darlingserver round trips (35-58 us each) per run-loop turn.'),
    dict(id='D120', slug='fcntl-caching-and-read-ahead-hints-succeed',
         fn=lambda: apply_patch(I / 'main/c420/d120-0116-D119-fcntl-caching-and-read-ahead-hints-succeed.patch'),
         origin="lab 2 t28 C76 (PR #26, lab 2's D119)", evidence='lab 2 t28: CoreMedia log `<<<< FigFile >>>> signalled err=-12200 at <>:781`; FigFileForkOpenMainByCFURL line 781 is the fcntl(fd, 48 /* F_NOCACHE */, 1) failure branch. After: asset keys tracks/duration/playable load (2 tracks, 30.00 s) for file:// and http:// clips.',
         what='fcntl F_NOCACHE, F_GLOBAL_NOCACHE, F_NODIRECT, F_SINGLE_WRITER, F_RDAHEAD and F_RDADVISE succeed on an open descriptor (EBADF stays EBADF); F_RDAHEAD and F_RDADVISE pass their advice to posix_fadvise; F_BARRIERFSYNC is fsync.',
         why="They answered EINVAL (no Linux command). CoreMedia's FigFile sets F_NOCACHE on every media file it opens and treats the failure as an open error (-12200), so every AVURLAsset of a local file (and AVPlayer's file and cache loads) failed with AVFoundationErrorDomain -11800. Darwin accepts these hints on any regular file; Linux has no per-descriptor equivalent (O_DIRECT needs aligned buffers)."),
    dict(id='D121', slug='hw-cachelinesize',
         fn=lambda: apply_patch(I / 'main/c420/d121-0117-D120-hw-cachelinesize.patch'),
         origin="lab 2 t28 C76 (PR #26, lab 2's D120)", evidence='lab 2 t28: native fault in H264SW.videocodec +0x1625CC `stur w9, [x8, #-0x4]` with x8 = 0 (alignment global 0, set from sysctlbyname("hw.cachelinesize")). After: the fault is gone; the next failure is D121\'s.',
         what='sysctl hw.cachelinesize (HW_CACHELINE), the data cache line size from CTR_EL0 (DminLine); 64 on other architectures.',
         why="The name did not exist. The simulator runtime's software H.264 codec (H264SW.videocodec) reads it once as the alignment of its aligned allocator; with 0 every aligned block came back as address 0 and the first decoded frame faulted (SIGSEGV, address -4)."),
    dict(id='D122', slug='thread-info-reports-duct-tape-threads-as-timeshare',
         fn=lambda: apply_patch(I / 'main/c420/d122-0118-D121-thread-info-reports-duct-tape-threads-as-timeshare.patch'),
         origin="lab 2 t28 C76 (PR #26, lab 2's D121)", evidence='lab 2 t28: H264SW.videocodec worker creation (pthread_create, then thread_info flavors 3 and 10, policy must be 1, 2 or 4) failed; its pool teardown faulted at +0x1AC6E4 (address 0x8). After: AVPlayer decodes and plays (readyToPlay, playing, currentTime advancing at 1x, 0 native faults).',
         what='thread_info THREAD_BASIC_INFO reports POLICY_TIMESHARE for a thread in TH_MODE_TIMESHARE or TH_MODE_NONE (POLICY_RR otherwise, as XNU); THREAD_SCHED_TIMESHARE_INFO accepts TH_MODE_NONE and reports BASEPRI_DEFAULT / MAXPRI_USER for a thread whose priorities were never set.',
         why="Duct-tape threads are created zeroed (TH_MODE_NONE, priorities 0), so basic info said policy 0 (no valid policy) and the timeshare flavor answered KERN_INVALID_POLICY for every thread. New XNU user threads are timeshare at BASEPRI_DEFAULT. The simulator runtime's H.264 codec checks both on each worker thread it creates, refused them all, and then faulted tearing down its half-built pool (null dereference)."),
    dict(id='D123', slug='socket-service-class-options-are-accepted',
         fn=lambda: apply_patch(I / 'main/c420/d123-0119-D122-socket-service-class-options-are-accepted.patch'),
         origin="lab 2 t28 C76 (PR #26, lab 2's D122)", evidence='lab 2 t28: in-app URLSession to http://127.0.0.1 with networkServiceType Default = 200, AVStreaming / ResponsiveAV / Video = -1000 (_kCFStreamErrorCodeKey 22); AVURLAsset of the same URL -1000. After: all four 200; AVPlayerViewController plays the http:// clip.',
         what='setsockopt SO_TRAFFIC_CLASS, SO_RECV_TRAFFIC_CLASS, SO_TRAFFIC_CLASS_DBG and SO_NET_SERVICE_TYPE succeed on a socket and are dropped; getsockopt of those and SO_NETSVC_MARKING_LEVEL reads the defaults (0).',
         why="They answered EINVAL. Every NSURLSession whose networkServiceType is AV streaming, video, voice or responsive AV failed with NSURLErrorDomain -1000 (POSIX 22) before connecting, which includes AVFoundation's HTTP media loads. The options only mark traffic for QoS; Linux has no equivalent."),
    dict(id='D124', slug='kqchan-copyout-never-waits-for-a-taken-notification',
         fn=lambda: apply_patch(I / 'main/c420/d124-0117-L3-0266-kqchan-copyout-never-waits-for-a-taken-notification.patch'),
         origin="lab 3 v46 (PR #29, lab 3's 0117-L3-0266)", evidence='lab 3 verdict46 (INTEGRATE.md)',
         what='fix(libsystem_kernel): L3 0266 kqchan copyout never',
         why='lab 3 v46 hang family: Wikipedia async stalls, iSH #26 ui-tree stalls, darlingserver std::system_error'),
    dict(id='D125', slug='darlingserver-call-failure-fails-the-call',
         fn=lambda: apply_patch(I / 'main/c420/d125-0118-L3-0267-darlingserver-call-failure-fails-the-call.patch'),
         origin="lab 3 v46 (PR #29, lab 3's 0118-L3-0267)", evidence='lab 3 verdict46 (INTEGRATE.md)',
         what="fix(darlingserver): L3 0267 a call's",
         why='lab 3 v46 hang family: Wikipedia async stalls, iSH #26 ui-tree stalls, darlingserver std::system_error'),
    dict(id='D126', slug='kernel-async-runners-drain-and-recheck',
         fn=lambda: apply_patch(I / 'main/c420/d126-0119-L3-0269-kernel-async-runners-drain-and-recheck.patch'),
         origin="lab 3 v46 (PR #29, lab 3's 0119-L3-0269)", evidence='lab 3 verdict46 (INTEGRATE.md)',
         what='fix(darlingserver): L3 0269 kernel async runners',
         why='lab 3 v46 hang family: Wikipedia async stalls, iSH #26 ui-tree stalls, darlingserver std::system_error'),
    dict(id='D127', slug='named-memory-entries-map-mem-named-create',
         fn=lambda: apply_patch(I / 'main/c420/d127-0121-D124-named-memory-entries-map-mem-named-create.patch'),
         origin="lab 2 t30 C79 (PR #32, lab 2's D124)", evidence='lab 2 t30: AudioQueue 440 Hz tone, AVPlayer H.264+AAC, CompatProbe 85->87',
         what='mach_make_memory_entry_64 MAP_MEM_NAMED_CREATE creates a memfd-backed entry',
         why='AudioToolbox AQ::SharedPageAllocator allocates every AudioQueue buffer this way; it returned KERN_NOT_SUPPORTED (-108)'),
    dict(id='D128', slug='Darling-diagnostics-move-to-DARLING_DIAG_FIL',
         fn=lambda: apply_patch(I / 'main/c420/d128-0125-L3-0271-Darling-diagnostics-move-to-DARLING_DIAG_FIL.patch'),
         origin="lab 3 v48 (PR #43, lab 3's 0125-L3-0271)", evidence='lab 3 verdict48 (PR #43 body)',
         what='L3-0271: Darling diagnostics move to',
         why='lab 3 v48: frostline exec tool stdio + bootstrap port; lost microthread wakeup watchdog'),
    dict(id='D129', slug='mldr-s-own-diagnostics-move-to-DARLING_DIAG',
         fn=lambda: apply_patch(I / 'main/c420/d129-0126-L3-0271b-mldr-s-own-diagnostics-move-to-DARLING_DIAG.patch'),
         origin="lab 3 v48 (PR #43, lab 3's 0126-L3-0271b)", evidence='lab 3 verdict48 (PR #43 body)',
         what="L3-0271b: mldr's own diagnostics move to",
         why='lab 3 v48: frostline exec tool stdio + bootstrap port; lost microthread wakeup watchdog'),
    dict(id='D130', slug='a-process-started-from-Linux-can-inherit-a-d',
         fn=lambda: apply_patch(I / 'main/c420/d130-0127-L3-0272-a-process-started-from-Linux-can-inherit-a-d.patch'),
         origin="lab 3 v48 (PR #43, lab 3's 0127-L3-0272)", evidence='lab 3 verdict48 (PR #43 body)',
         what='L3-0272: a process started from Linux can inherit a',
         why='lab 3 v48: frostline exec tool stdio + bootstrap port; lost microthread wakeup watchdog'),
    dict(id='D131', slug='receiver-watchdog-recovers-lost-microthread-',
         fn=lambda: apply_patch(I / 'main/c420/d131-0128-L3-0274-receiver-watchdog-recovers-lost-microthread-.patch'),
         origin="lab 3 v48 (PR #43, lab 3's 0128-L3-0274)", evidence='lab 3 verdict48 (PR #43 body)',
         what='L3-0274: receiver watchdog recovers lost microthread',
         why='lab 3 v48: frostline exec tool stdio + bootstrap port; lost microthread wakeup watchdog'),
    dict(id='D132', slug='in-place-realloc-growth-maps-fresh-anonymous-pages',
         fn=lambda: apply_patch(I / 'main/c420/d132-0129-L2-C81-realloc-growth-fresh-anonymous-pages.patch'),
         origin="lab 2 t32 (PR #45, lab 2's D126 = series 0123)", evidence='lab 2 t32: rgprobe SIGBUS every run before, 24/24 after; Swiftfin 6/6 played (before 2/9)',
         what='a fixed VM_MEMORY_REALLOC map gets fresh anonymous pages with MAP_FIXED_NOREPLACE',
         why='Swiftfin status=87 (SIGBUS): in-place huge-chunk growth mremapped a D99 darling-ool memfd page past its end'),
    dict(id='D133', slug='DIAG-bootstrap-and-sync-request-ledger-DARLI',
         fn=lambda: apply_patch(I / 'main/c420/d133-0129-L3-0275-DIAG-bootstrap-and-sync-request-ledger-DARLI.patch'),
         origin="lab 3 v49 (PR #52, lab 3's 0129-L3-0275)", evidence='lab 3 verdict49: iSH first-screen stalls 3/40 -> 0/100',
         what='L3-0275 (DIAG): bootstrap and sync request ledger',
         why='iSH first-screen stall: the AXBackBoardServer reply was overwritten by MACH_RCV_INTERRUPTED'),
    dict(id='D134', slug='a-wake-routed-to-a-kernel-microthread-that-n',
         fn=lambda: apply_patch(I / 'main/c420/d134-0130-L3-0278-a-wake-routed-to-a-kernel-microthread-that-n.patch'),
         origin="lab 3 v49 (PR #52, lab 3's 0130-L3-0278)", evidence='lab 3 verdict49: iSH first-screen stalls 3/40 -> 0/100',
         what='L3-0278: a wake routed to a kernel microthread that',
         why='iSH first-screen stall: the AXBackBoardServer reply was overwritten by MACH_RCV_INTERRUPTED'),
    dict(id='D135', slug='a-reply-handed-to-a-waiting-receiver-is-neve',
         fn=lambda: apply_patch(I / 'main/c420/d135-0131-L3-0279-a-reply-handed-to-a-waiting-receiver-is-neve.patch'),
         origin="lab 3 v49 (PR #52, lab 3's 0131-L3-0279)", evidence='lab 3 verdict49: iSH first-screen stalls 3/40 -> 0/100',
         what='L3-0279: a reply handed to a waiting receiver is',
         why='iSH first-screen stall: the AXBackBoardServer reply was overwritten by MACH_RCV_INTERRUPTED'),
    dict(id='D136', slug='a-signal-interrupts-only-a-wait-that-is-stil',
         fn=lambda: apply_patch(I / 'main/c420/d136-0132-L3-0280-a-signal-interrupts-only-a-wait-that-is-stil.patch'),
         origin="lab 3 v49 (PR #52, lab 3's 0132-L3-0280)", evidence='lab 3 verdict49: iSH first-screen stalls 3/40 -> 0/100',
         what='L3-0280: a signal interrupts only a wait that is',
         why='iSH first-screen stall: the AXBackBoardServer reply was overwritten by MACH_RCV_INTERRUPTED'),
    dict(id='D137', slug='Darling-diagnostics-never-go-through-the-pro',
         fn=lambda: apply_patch(I / 'main/c420/d137-0134-L3-0281-Darling-diagnostics-never-go-through-the-pro.patch'),
         origin="lab 3 v50 (branch lab3/v50-diag-exec-necp, lab 3's 0134-L3-0281)", evidence='lab 3 v50: CompatProbe network.tcp-loopback/udp-loopback/bonjour FAIL->PASS; freopen repro clean',
         what='L3-0281: Darling diagnostics never go through the',
         why='Darling diagnostics in app stdout; Network.framework listeners never reached .ready'),
    dict(id='D138', slug='DIAG-a-refused-Darwin-socket-option-is-named',
         fn=lambda: apply_patch(I / 'main/c420/d138-0135-L3-0282-DIAG-a-refused-Darwin-socket-option-is-named.patch'),
         origin="lab 3 v50 (branch lab3/v50-diag-exec-necp, lab 3's 0135-L3-0282)", evidence='lab 3 v50: CompatProbe network.tcp-loopback/udp-loopback/bonjour FAIL->PASS; freopen repro clean',
         what='L3-0282 (DIAG): a refused Darwin socket option is',
         why='Darling diagnostics in app stdout; Network.framework listeners never reached .ready'),
    dict(id='D139', slug='Network.framework-listeners-IP-V6-_BOUND_IF-',
         fn=lambda: apply_patch(I / 'main/c420/d139-0136-L3-0283-Network.framework-listeners-IP-V6-_BOUND_IF-.patch'),
         origin="lab 3 v50 (branch lab3/v50-diag-exec-necp, lab 3's 0136-L3-0283)", evidence='lab 3 v50: CompatProbe network.tcp-loopback/udp-loopback/bonjour FAIL->PASS; freopen repro clean',
         what='L3-0283: Network.framework listeners:',
         why='Darling diagnostics in app stdout; Network.framework listeners never reached .ready'),
    dict(id='D140', slug='IP_RECVTOS-and-its-control-message-SO_NREAD',
         fn=lambda: apply_patch(I / 'main/c420/d140-0137-L3-0284-IP_RECVTOS-and-its-control-message-SO_NREAD.patch'),
         origin="lab 3 v50 (branch lab3/v50-diag-exec-necp, lab 3's 0137-L3-0284)", evidence='lab 3 v50: CompatProbe network.tcp-loopback/udp-loopback/bonjour FAIL->PASS; freopen repro clean',
         what='L3-0284: IP_RECVTOS and its control message, SO_NREAD',
         why='Darling diagnostics in app stdout; Network.framework listeners never reached .ready'),
    dict(id='D141', slug='recvmsg-sets-the-peer-address-length-sa_len',
         fn=lambda: apply_patch(I / 'main/c420/d141-0138-L3-0285-recvmsg-sets-the-peer-address-length-sa_len.patch'),
         origin="lab 3 v50 (branch lab3/v50-diag-exec-necp, lab 3's 0138-L3-0285)", evidence='lab 3 v50: CompatProbe network.tcp-loopback/udp-loopback/bonjour FAIL->PASS; freopen repro clean',
         what='L3-0285: recvmsg sets the peer address length',
         why='Darling diagnostics in app stdout; Network.framework listeners never reached .ready'),
    dict(id='D142', slug='DIAG-a-per-thread-ring-of-wait-result-writes',
         fn=lambda: apply_patch(I / 'main/c420/d142-0139-L3-0287-DIAG-a-per-thread-ring-of-wait-result-writes.patch'),
         origin="lab 3 v50 (branch lab3/v50-diag-exec-necp, lab 3's 0139-L3-0287)", evidence='lab 3 v50: CompatProbe network.tcp-loopback/udp-loopback/bonjour FAIL->PASS; freopen repro clean',
         what='L3-0287 (DIAG): a per-thread ring of wait-result',
         why='Darling diagnostics in app stdout; Network.framework listeners never reached .ready'),
    dict(id='D143', slug='thread-suspend-does-not-wait-for-a-thread-delivering-an-exception',
         fn=lambda: apply_patch(I / 'main/c420/d143-0124-D127-thread-suspend-does-not-wait-for-a-thread-delivering-an-exception.patch'),
         origin="lab 2 t34 (PR #59, lab 2's D127)", evidence='lab 2 t34: Element X logout exits in 5 s with SIGTRAP instead of hanging',
         what='D127: thread_suspend does not wait for a thread that is delivering an exception',
         why='an in-process crash reporter suspending the crashed thread hung the app (thread_wait waited for a SIGRTMIN ack)'),
    dict(id='D144', slug='the-receiver-watchdog-counts-a-thread-as-stuck-only-without-progress',
         fn=lambda: apply_patch(I / 'main/c420/d144-0140-L3-0289-the-receiver-watchdog-counts-a-thread-as-stu.patch'),
         origin="lab 3 v50 (PR #73, lab 3's 0140-L3-0289)", evidence='lab 3 verdict50: the timed-wait lost resume was a false alarm',
         what='L3-0289: the receiver watchdog counts a thread as stuck only',
         why='the L3-0274 watchdog counted a thread as stuck while it made progress'),
    dict(id='D145', slug='sandbox-container-path-and-passthrough-queries-answer-like-an-unsandboxed-process',
         fn=lambda: apply_patch(I / 'main/c420/d145-0126-D129-answer-the-sandbox-container-path-and-passthrough-access-queries-as-for-an-unsandboxed-process.patch'),
         origin="lab 2 t35 (PR #93, lab 2's D129)", evidence='lab 2 t35: the unknown-syscall messages are gone from every daemon',
         what='D129: answer the sandbox container-path and',
         why='syscall 381 calls 4 and 12 were unknown'),
    dict(id='D146', slug='a-signal-keeps-a-wait-result-its-waiter-has-not-read',
         fn=lambda: apply_patch(I / 'main/c420/d146-0141-L3-0291-a-signal-keeps-a-wait-result-its-waiter-has-.patch'),
         origin='lab 3 v51 (PR #95, lab 3s 0141-L3-0291)', evidence='lab 3 verdict51: iSH x50 0 stalls, the L3-0279 net fired 0 times',
         what='L3-0291: a signal keeps a wait result its waiter has not',
         why='a late signal overwrote a delivered, unread receive result (THREAD_INTERRUPTED behind L3-0279)'),
    dict(id='D147', slug='a-retiring-workloop-deletes-its-kick-knote',
         fn=lambda: apply_patch(I / 'main/c420/d147-0134-L4-0143.patch'),
         origin="lab 4 t44 (PR #100, L4-0143; lab 4's series 0134)", evidence='lab 4 t44: DisplayHost fds 213 -> 212 over 50 --app-only cycles (was 161 -> 366, +4.1/cycle); 0 orphan pipe read ends',
         what="the native workloop pump's retire path EV_DELETEs D93's kick knote before closing its kqueue (libkqueue closes the knote's dup only on delete)",
         why='every retired workloop left one read end of its kick pipe open in DisplayHost'),
    dict(id='D148', slug='darlingserver-trap-calls-are-not-leaked',
         fn=lambda: apply_patch(I / 'main/c420/d148-0142-L3-0294-microthreadWorker-holds-no-owning-local-across-.patch'),
         origin="lab 3 v52 (PR #116, lab 3's series 0142)", evidence="lab 3 v52: 100 exec'd UIKit processes +134.6 KB/process before, flat after; a fresh device's server 36.8 -> 12.0 MB",
         what="microthreadWorker holds no owning shared_ptr<Call> across syscallReturn's setcontext (L3-0294)",
         why='every Mach/BSD trap of every process leaked its Call and its Thread block since L3-0267'),
    dict(id='D149', slug='libobjc-cache-scan-answers-thread-state-locally',
         fn=lambda: apply_patch(I / 'main/c420/d149-0143-L3-0295-own-task-thread_get_state-from-the-task_threads.patch'),
         origin="lab 3 v52 (PR #116, lab 3's series 0143)", evidence='lab 3 v52: the replayed 64-thread scan 11-15 ms -> 0.9-1.2 ms; Safari VC median 4.40 -> 3.71 s',
         what='task_threads/thread_get_state of the own task answered in-process unless a signal is handled; port deallocations batched; exited threads count as safe (L3-0295; FROSTLINE_OBJC_SCAN=0 = off)',
         why="libobjc's method-cache scan made one darlingserver round trip per thread"),
    dict(id='D150', slug='execv-of-a-darwin-program-outside-the-device-namespace',
         fn=lambda: apply_patch(I / 'main/c420/d150-0144-L3-0296-execve-of-a-Darwin-program-outside-the-device-n.patch'),
         origin="lab 3 v52 (PR #116, lab 3's series 0144)", evidence="lab 3 v52: execv of a mapped Mach-O from an exec'd tool works (was ENOENT)",
         what="exec resolves mldr outside the device's mount namespace (L3-0296; fork/posix_spawn inside exec still fail: documented)",
         why="the server's mldr path exists only inside the device namespace"),
    dict(id='D151', slug='a-fork-child-grants-darlingserver-ptrace-access-again',
         fn=lambda: apply_patch(I / 'main/c420/d151-0145-L3-0300-a-fork-child-grants-darlingserver-ptrace-acc.patch'),
         origin="lab 3 v53 (PR #131, lab 3's series 0145)", evidence='lab 3 v53: fork, fork+execv and posix_spawn inside frostline exec work; 16 parallel jobs 16/16',
         what='the fork child re-grants PR_SET_PTRACER_ANY (Yama does not inherit it) (L3-0300)',
         why="a forked child of an exec'd tool lost darlingserver's ptrace access"),
    dict(id='D152', slug='the-dead-thread-reap-reads-proc-only-for-threads-seen-dying',
         fn=lambda: apply_patch(I / 'main/c420/d152-0146-L3-0301-the-dead-thread-reap-reads-proc-only-for-thr.patch'),
         origin="lab 3 v53 (PR #131, lab 3's series 0146)", evidence='lab 3 v53: tts35 10/10 with 0301b; task_threads never waits',
         what='the dead-thread reap reads /proc only for threads the server saw die and never waits for a thread lock (L3-0301, 0301b)',
         why='task_threads read /proc for every thread'),
    dict(id='D153', slug='the-fork-childs-mach-init-uses-its-own-reply-port',
         fn=lambda: apply_patch(I / 'main/c420/d153-0147-L3-0302-the-fork-child-s-mach_init-uses-a-reply-port.patch'),
         origin="lab 3 v53 (PR #131, lab 3's series 0147)", evidence='lab 3 v53: posix_spawn of hello-c and hello-uikit under exec',
         what="a fork child's mach_init uses its own reply port; posix_spawn libSystem hooks only for Darling's v4 structure (L3-0302)",
         why="fork children used the parent's reply port; posix_spawn hook slots vs the sim's v5 struct"),
    dict(id='D154', slug='corefoundations-preferences-write-again-sandbox-passthrough-access-is-granted',
         fn=lambda: apply_patch(I / 'main/c420/d154-0151.patch'),
         origin="lab 3 v54 (PR #152, lab 3's series 0151, L3-0303)", evidence="lab 3 v54: 0 CF preference refusals in the cold loop x20 and 5 apps; apps' own plists on disk; CompatProbe defaults.standard synchronize=true",
         what='__mac_syscall(Sandbox) call 12 (sandbox_passthrough_access) returns 0; call 4 stays ESRCH (D145)',
         why='D145 answered call 12 EPERM, which CFPDSource reads as no write access: every CFPreferences write was refused'),
    dict(id='D155', slug='hw-model-exists-hw-cpufrequency-answers-a-size',
         fn=lambda: apply_patch(I / 'main/c420/d155-0152-D155.patch'),
         origin='lab 3 v57 (PR #207, L3-0313; lab 3 series 0152)', evidence='lab 3 v57: sysctlprobe hw.model ENOENT -> VirtualMac2,1; hw.cpufrequency size query SIGSEGV -> size 4; Firefox Welcome 3/3',
         what='sysctl hw.model answers VirtualMac2,1; hw.cpufrequency takes the size-query path and sets the length',
         why='hw.model was ENOENT (Firefox Glean try! trapped before its first screen); hw.cpufrequency wrote through a NULL buffer'),
    dict(id='D156', slug='a-memory-entry-with-no-share-copy-create-flag-shares-the-range',
         fn=lambda: apply_patch(I / 'main/c420/d156-0153-D156-a-memory-entry-with-no-share-copy-create-flag-shar.patch'),
         origin='lab 2 t50 (PR #226, D156; series 0153)', evidence='lab 2 t50: AURemoteIO initialize 46 -> ok; AVAEGaming twin 53/53 s non-silent; OpenAL init ok (ClassiCube)',
         what="darlingserver _mach_make_memory_entry: no MAP_MEM_VM_SHARE/VM_COPY/NAMED_CREATE flag = MAP_MEM_VM_SHARE (XNU's default entry); DARLINGSERVER_MEMORY_ENTRY_DEFAULT_SHARE=0 = refused as before",
         why='caulk SharableMemory (RemoteIOClient IO buffers) calls mach_make_memory_entry_64(RW) with no flag; darlingserver answered KERN_NOT_SUPPORTED, so every AURemoteIO failed (AVAudioEngine 46, OpenAL NULL device)'),
    dict(id='D157', slug='workloop-timers-accept-the-timer-qos-hints',
         fn=lambda: apply_patch(I / 'main/c420/d157-0154-D157-workloop-timers-accept-the-timer-qos-hints.patch'),
         origin='lab 3 v59 (PR #224, L3-0325; lab 3 series 0153)', evidence='lab 3 v59: PhotoProbe add ok, count 0->1, assetsd starts once (before: PHPhotosErrorDomain 3301, 3 assetsd crashes)',
         what="workloop EVFILT_TIMER accepts NOTE_BACKGROUND/NOTE_CRITICAL and XNU's other units under the one-unit rule; FROSTLINE_WL_TIMER_HINTS=0 = off",
         why='libdispatch arms a background-QoS workloop timer with NOTE_BACKGROUND (assetsd); Darling answered ENOTSUP and libdispatch crashed the client'),
    dict(id='D158', slug='thread-state-bits-change-atomically-wake-watchdog-rewaited',
         fn=lambda: apply_patch(I / 'main/c420/d158-0155-D158-thread-state-bits-change-atomically-wake-watchdog.patch'),
         origin='lab 3 v59 (PR #224, L3-0328; lab 3 series 0154)', evidence='lab 3 v59: tts35 base 3 hangs in 5; atomic fix 10/10 + 10/10 done, 0 recoveries',
         what='darlingserver dtape_thread_entering/exiting and thread_unblock change xnu_thread.state with atomic bit operations; the wake watchdog gains a rewaited shape',
         why='a lock-free read-modify-write in dtape_thread_exiting wrote back a TH_WAIT that thread_unblock had just cleared, so the woken microthread was skipped for ever (tts35 hang)'),
    dict(id='D159', slug='device-time-scale-every-clock-the-device-reads',
         fn=lambda: apply_patch(I / 'main/c420/d159-0156-D159-device-time-scale-every-clock-the-device-r.patch'),
         origin='lab 3 v61 (PR #232, L3-0331; lab 3 series 0155)', evidence='lab 3 v61: TimeProbe N=4 600/600 frames; timers read app time at every N; N=1 no behaviour change (CompatProbe 99/98/98)',
         what='with FROSTLINE_TIME_SCALE=N (2..1000): libsystem_kernel clocks and darlingserver Mach time read E + (host - E)/N; relative waits and timer spans last N times longer; unset = unchanged',
         why='frostline up --time-scale N: games and animations run at 1/N speed so a slow CPU path presents every frame (Bananas 12.9 -> 49.3 presented frames per app second at N=4)'),
    dict(id='D160', slug='kern-hv-vmm-present-answers-0',
         fn=lambda: apply_patch(I / 'main/c420/d160-0157-D160-kern-hv-vmm-present-answers-0.patch'),
         origin='lab 3 v62 (PR #240, L3-0343; lab 3 series 0156)', evidence="lab 3 v62 gaps62 probe: kern.hv_vmm_present r=-1 errno=2 before; ImageIO's warning gone from the test output",
         what='sysctl kern.hv_vmm_present (by name and through sysctl.name2oid) answers the int 0, as XNU on a Mac that is not a VM; a size query sets *oldlen to sizeof(int)',
         why="ImageIO printed 'sysctlbyname for kern.hv_vmm_present failed' (no newline) into every thumbnail test's output; the Swift Testing result line that followed was counted as crashed"),
    dict(id='D161', slug='default-memory-entry-shared-only-when-writable-anonymous',
         fn=lambda: apply_patch(I / 'main/c420/d161-D161-raw.patch'),
         origin='canon4.30 (ownCloud regression bisect)', evidence='ownCloud SIGTRAP 13/13 on the 4.29 core; D156 alone reverted: first UI 15.5/14.9 s; with D161: 14.65-14.7 s x3; AVAEGaming 37/38 s non-silent; diagnostic core: 937 read-only default entries per ownCloud launch on r-x file-backed mappings',
         what="D156's default-entry share applies only to a writable request on anonymous (or already shared) memory; other default entries are refused (KERN_NOT_SUPPORTED) as before D156. DARLINGSERVER_MEMORY_ENTRY_DEFAULT_SHARE=all = D156 as in canon4.29, =0 = off",
         why="D156 shared read-only default entries of file-backed image pages through the copy + MAP_FIXED remap path under running threads; ownCloud's BackBoard HID XPC connections then failed their kevent registration and libxpc trapped before the first UI"),
    dict(id='D162', slug='share-exports-retire-stale-records-over-a-private-range',
         fn=lambda: apply_patch(I / 'main/c420/d162-0159-D162.patch'),
         origin='lab 3 v64 (PR #254, L3-0352; lab 3 series 0157; canon4.31)', evidence='lab 3 v64: ClassiCube 10/10 at 46.7-59.9 fps (3 of 10 needed a retire), SuperTuxKart 6/6 ~12 fps; before: ~3 of 7 launches in the GLVM interpreter (CVMS 521)',
         what="darlingserver's MAP_MEM_VM_SHARE export drops recorded shared entries overlapping a range one private unshared VMA covers; share-export refusals logged (first 64); DARLING_EXPORT_STALE_RETIRE=0 = off",
         why="libCoreVMClient's JIT heap (MAP_JIT + mach_make_memory_entry_64(VM_SHARE|RX)) got KERN_NOT_SUPPORTED at a reused address from a stale record; every shader build then failed and GLEngine drew with the interpreter (games at ~1 fps)"),
    dict(id='D163', slug='getattrlist-pack-only-the-vnode-attribute-group',
         fn=lambda: apply_patch(I / 'main/c420/d163-0160-D163.patch'),
         origin='lab 2 t53 (PR #249, C120; lab-numbered D161; canon4.31)', evidence='lab 2 t53: attrrepro 1637 bytes read as 1637<<32 before, 1637 after; KeePassium 2 KB, Delta 25 KB in the picker',
         what='getattrlist under FSOPT_PACK_INVAL_ATTRS sizes and packs only the vnode type group (XNU attr_pack_dir for VDIR, attr_pack_file otherwise)',
         why='a regular file reserved the directory group slot, shifting DATALENGTH by 4 bytes (LocalStorage sizes x 2^32)'),
    dict(id='D164', slug='log-every-shared-export-refusal',
         fn=lambda: apply_patch(I / 'main/c420/d164-0161-D164.patch'),
         origin='lab 3 v65 (PR #262, L3-0358; lab 3 series 0158; canon4.32)', evidence='lab 3 v65: D162-off controls x5 16/0/0/12/0 CVMS failures with 521 identities logged past the old 64-message cap; D162-on ClassiCube x3 0 failures at 41.5/47.8/55.1 fps',
         what="darlingserver logs every MAP_MEM_VM_SHARE export refusal (D162 logged the first 64); DARLING_EXPORT_REFUSAL_LOG=0 = off",
         why='a later pool growth can fail after the first 64 refusals; the counters need every refusal to attribute shader-build failures'),
    dict(id='D166', slug='task-policy-get-foreground-role',
         fn=lambda: apply_patch(I / 'main/c420/d166-0162-D166-task-policy-get-foreground-role.patch'),
         origin='lab 3 v69 (PR #298; canon4.34)', evidence='lab 3 v69: Rocket.Chat 5/5 darlingserver aborts before; ready, ui-ready, 0 faults x3 + 2 kits',
         what='task_policy_get(TASK_CATEGORY_POLICY) answers TASK_FOREGROUND_APPLICATION; the MIG deallocate drops the task reference; DARLINGSERVER_TASK_POLICY_GET=0 = KERN_NOT_SUPPORTED',
         why='task_policy_get_deallocate was dtape_stub_unsafe, so darlingserver aborted (Rocket.Chat, Bugsnag BSGRunContextInit)'),
    dict(id='D167', slug='vm-remap-fixed-address',
         fn=lambda: apply_patch(I / 'main/c420/d167-0163-D167-vm-remap-fixed-address.patch'),
         origin='lab 3 v69 (PR #298; canon4.34)', evidence='lab 3 v69: .NET eShop reaches its UI x4; the kill switch brings the Mono trampoline SIGSEGV back',
         what="a shared vm_remap without VM_FLAGS_ANYWHERE maps at the caller's address; DARLINGSERVER_REMAP_FIXED=0 = off",
         why="it mapped anywhere, so Mono's get_new_trampoline_from_page faulted before the first UI"),
    dict(id='D168', slug='panic-prints-backtrace',
         fn=lambda: apply_patch(I / 'main/c420/d168-0164-D168-panic-prints-backtrace.patch'),
         origin='lab 3 v69 (PR #298; canon4.34)', evidence='lab 3 v69: placed the semaphore_signal <- waitq_select_one panic (fixed by D170)',
         what='a duct-tape panic() prints its backtrace as image offsets (diagnostics only)',
         why='darlingserver panics had no backtrace'),
    dict(id='D169', slug='main-stack-top-page-aligned',
         fn=lambda: apply_patch(I / 'main/c420/d169-0165-D169-main-stack-top-page-aligned.patch'),
         origin='lab 3 v69 (PR #298; canon4.34)', evidence='lab 3 v69: N1 MAUI sgen-stw.c:81 assertion gone x3; the kill switch brings it back',
         what='mldr: kern.usrstack64 is the page-aligned top of the main stack mapping, not the entry sp; FROSTLINE_MAIN_STACK_TOP=entry = old',
         why="Mono's GC scanned from a stack top below the real one and asserted"),
    dict(id='D170', slug='mutex-try-lock-takes-queue-lock',
         fn=lambda: apply_patch(I / 'main/c420/d170-0166-D170-mutex-try-lock-takes-queue-lock.patch'),
         origin='lab 3 v70 (PR #305; canon4.34)', evidence='lab 3 v70: kill switch 3/12 N1 deaths panicked; D170 0/30 deaths across 4 apps',
         what="a microthread's duct-tape mutex try-lock takes the owner's queue lock without blocking; DARLINGSERVER_MUTEX_TRYLOCK=0 = off",
         why='the try read and set the owner without the queue lock, so a timer expiry walked a semaphore waitq under another walker: Invalid queue element pointers panic on app death'),
    dict(id='D171', slug='arm-unified-thread-state',
         fn=lambda: apply_patch(I / 'main/c420/d171-0167-D171-arm-unified-thread-state.patch'),
         origin='lab 3 v70 (PR #305; canon4.34)', evidence='lab 3 v70: N1 MAUI ready 18.9-28.2 s x3 (was 240 s timeout); v71 ustate71 probe 3/3, 0/3 with the kill switch',
         what="ARM_THREAD_STATE (unified) get/set use XNU's layout (header + ts_64, count 70); DARLINGSERVER_ARM_UNIFIED_STATE=0 = off",
         why='Mono read registers at offset 8 of the unified state; Darling returned the bare 64-bit state, so stop-the-world never finished'),
    dict(id='D172', slug='peer-reset-does-not-terminate-darlingserver',
         fn=lambda: apply_patch(I / 'main/c420/d172-0168-D172-peer-reset-does-not-terminate-darlingserver.patch'),
         origin='lab 3 v72 (PR #317, L3-0379; canon4.34)', evidence='lab 3 v72: kqreset72 stress 0 deaths on/off (no regression); lab 2 t58 server.log ended in ECONNRESET before every psynch_mutexdrop -111',
         what='MessageQueue sendMany/receiveMany retry once on ECONNRESET then drop as EPIPE; D172 peer-reset log lines; DARLINGSERVER_PEER_RESET=0 = off',
         why="a client closing a kqchan SEQPACKET end with unread notifications reset the server's end and darlingserver terminated; every client RPC then failed -111"),
    dict(id='D174', slug='read-only-file-backed-entry-is-a-snapshot',
         fn=lambda: apply_patch(I / 'main/c420/d174-0169-D174-read-only-file-backed-entry-is-a-snapshot.patch'),
         origin='lab 3 v79 (PR #368; canon4.35)', evidence='lab 3 v79: ownCloud two faults gone on the lab 3 tree (home-v79a x2, 0 faults); on the canon D161 tree it covers explicit MAP_MEM_VM_SHARE read-only entries and =all; v80g 27-app 26/27 (ownCloud 3/3 on rerun)',
         what='a read-only memory entry of read-only file-backed pages is a snapshot; DARLINGSERVER_RO_FILE_ENTRY_SNAPSHOT=0 = off',
         why="read-only entries of read-only file-backed pages were shared live, not snapshots (lab 3 verdict79: the cause of ownCloud's faults on lab 3's D161-less tree)"),
    dict(id='D175', slug='proc-name-from-executable-path',
         fn=lambda: apply_patch(I / 'main/c420/d175-0170-D175-proc-name-from-executable-path.patch'),
         origin='lab 2 t60/t61 (PR #333/#350; canon4.35)', evidence='t60: AXRequestingClient 0 on 600/600 requests, the six {-1,-1} Wikipedia tests 0/6 with C165 off; t61 core: 6/6 with C165 off, C165 logs name ok',
         what="pbsi_comm from darlingserver's executable path when the Linux comm is mldr; DARLING_PROC_COMM_LINUX=1 = off",
         why='proc_name() was "mldr" in every process, so AXRuntime treated testmanagerd as client 0 and XCTest hit points were {-1,-1}'),
    dict(id='D176', slug='accept-protected-exception-behaviours',
         fn=lambda: apply_patch(I / 'main/c420/d176-0171-D176-accept-protected-exception-behaviours.patch'),
         origin='lab 2 t62 (PR #357; canon4.35)', evidence='lab 2 t62: hosted searchd reaches an open index with D176+D177; Table60 13/14, CompatProbe 96-99, 0 new faults',
         what='the set/swap exception-port routines (thread, task, host; duct-tape ipc_tt.c, ipc_host.c) accept behaviours 4/5 (EXCEPTION_IDENTITY_PROTECTED, EXCEPTION_STATE_PROTECTED), stored as 1/3 with the CODES/ERRORS flags; DARLING_EXC_BEHAVIOR_COMPAT=0 = off',
         why='SpotlightIndex thread_set_exception_ports(..., MACH_EXCEPTION_CODES|EXCEPTION_IDENTITY_PROTECTED) got KERN_INVALID_ARGUMENT, so searchd asserted (ContentIndexExceptionHandler.c:1174) and restarted 7x'),
    dict(id='D177', slug='guarded-write-syscalls',
         fn=lambda: apply_patch(I / 'main/c420/d177-0172-D177-guarded-write-syscalls.patch'),
         origin='lab 2 t62 (PR #357; canon4.35)', evidence='lab 2 t62: unknown-syscall nr=486 gone, the searchd index opens; libsystem_kernel imports/exports identical to the D176 build',
         what='syscalls 485-487 (guarded_write_np, guarded_pwrite_np, guarded_writev_np) are write/pwrite/writev (Darling keeps no descriptor guards, as guarded_close_np); DARLING_GUARDED_WRITE=0 = off',
         why='they were unknown to Darling, so searchd index writes failed (err 78) and the index never opened'),
    dict(id='D179', slug='unreadable-pushed-reply-is-dropped',
         fn=lambda: apply_patch(I / 'main/c420/d179-0173-D179-unreadable-pushed-reply-is-dropped.patch'),
         origin='lab 3 v80 (PR #377; canon4.35)', evidence='lab 3 v80: CompatProbe darlingserver death 1 of 18 ("Failed to read client-pushed reply body"); v80g 0 deaths over x6 CompatProbe + 27 apps',
         what='an unreadable client-pushed reply is dropped (the client sees a failed RPC) instead of terminating darlingserver; DARLINGSERVER_PUSH_REPLY_DROP=0 = off',
         why='darlingserver threw on the short read and terminated, so every client RPC then failed (same class as D172)'),
    dict(id='D173', slug='ipv6-bind-retry-beside-own-ipv4-listener',
         fn=lambda: apply_patch(I / 'main/c420/d173-0174-D173-ipv6-bind-retry-beside-own-ipv4-listener.patch'),
         origin='lab 3 v81 (PR #382, D173 v2; replaces #335 D173; canon4.35)', evidence='lab 3 v81 home-v81d: Code App x2 d173-bind-v6only-retry port=20234 result=0, editor server HTTP 200; a foreign Linux process holding 0.0.0.0:20234 first: no retry, the [::] bind refused',
         what="an IPv6 wildcard TCP bind that fails EADDRINUSE is retried with IPV6_V6ONLY only when this process holds a listening IPv4 wildcard TCP socket on the same port (its own descriptors); never for UDP, TIME_WAIT or another process's socket; each retry logged (8 lines max); FROSTLINE_BIND_V6ONLY=0 = off",
         why="Code App binds [::] beside its own 0.0.0.0 listener (Darwin allows it); D173 v1 retried beside anyone's socket (security review F2)"),
    dict(id='D183', slug='darlingserver-survives-a-failing-call',
         fn=lambda: apply_patch(I / 'main/c420/d183-0175-D183-darlingserver-survives-a-failing-call.patch'),
         origin='lab 3 v81 (PR #382; canon4.35)', evidence='lab 3 v81 home-v81c: a 64-byte junk datagram logs d183-call-dropped what=Invalid call number n=1, darlingserver and the app keep running',
         what='the server loop catches an exception from callFromMessage, logs it (bounded) and drops that message; push_reply checks the message size before reading and caps reply_size at 1 MiB; DARLINGSERVER_STRICT=1 rethrows',
         why='any client-triggerable throw reached std::terminate and took every process of the device down (security review F1)'),
    dict(id='D180', slug='mach-eventlinks',
         fn=lambda: apply_patch(I / 'main/c420/d180-0176-D180-mach-eventlinks.patch'),
         origin='lab 3 v81 (PR #396; canon4.35)', evidence='lab 3 v81: probe create / associate / timed wait / ping-pong x2000 / destroy, raw and via os_eventlink, 0 faults',
         what='Mach eventlinks: MIG client stubs, BSD syscalls 496-498 through darlingserver RPCs to duct-tape ipc_eventlink.c, the eventlink zone at init; DARLINGSERVER_MACH_EVENTLINK=0 = off',
         why='mach_eventlink_create was missing: Pocket Casts stopped when it played a file'),
    dict(id='D181', slug='machport-registration-diagnostics',
         fn=lambda: apply_patch(I / 'main/c420/d181-0177-D181-machport-registration-diagnostics.patch'),
         origin='lab 3 v81 (PR #396; canon4.35)', evidence='lab 3 v81: bounded lines d181-wl-machport-add-refused / -knote-open-refused / -read-failed / -event-error',
         what='a refused or errored Mach-port kevent registration is logged (bounded, always on)',
         why="the libxpc 'disconnect with invalid receive port' trap after MapKit probes had no record of the port and error behind it"),
    dict(id='D184', slug='duct-tape-thread-deallocate-null',
         fn=lambda: apply_patch(I / 'main/c420/d184-0178-D184-duct-tape-thread-deallocate-null.patch'),
         origin='lab 2 t67 (PR #416; canon4.35)', evidence='lab 2 t67: Pocket Casts Play on core-v81c: darlingserver SIGSEGV thread_deallocate(NULL) <- _Xmach_eventlink_associate; with D184 + D185 Pocket Casts plays 3/3',
         what='duct-tape thread_reference / thread_deallocate ignore THREAD_NULL, as XNU does',
         why='AudioToolbox associates eventlinks with a null thread port and the MIG server released the THREAD_NULL it converted: darlingserver died'),
    dict(id='D185', slug='export-shared-anonymous-mappings',
         fn=lambda: apply_patch(I / 'main/c420/d185-0179-D185-export-shared-anonymous-mappings.patch'),
         origin='lab 2 t67 (PR #416; canon4.35; v2 = review 4.36, #427 at 56f011c3)', evidence='lab 2 t67: xpc_shmem_create works 16 KiB-1 MiB; CompatProbe asset-decode PASS (was a crash 10/10), avplayer-m4a PASS; Pocket Casts no longer fails to map shared memory',
         what='a whole /dev/zero (shared anonymous) VMA can be exported as a MAP_MEM_VM_SHARE memory entry (copied into a memfd and remapped); DARLINGSERVER_SHARED_ANON_EXPORT=0 = off',
         why='mach_make_memory_entry_64(MAP_MEM_VM_SHARE) on MAP_ANON|MAP_SHARED memory returned KERN_NOT_SUPPORTED, so xpc_shmem_create returned NULL (AVAssetReader, AudioQueue shared buffers)'),
    dict(id='D190', slug='shared-anon-stale-retire-and-refusal-log',
         fn=lambda: apply_patch(I / 'main/c420/d190-0180-D190-shared-anon-stale-retire-and-refusal-log.patch'),
         origin='lab 2 t70/t72 (#476 c46551c3; review fixes; canon4.36)', evidence='D190-only t72: ARFix 10 log-on + 10 log-off PASS; zero app/daemon native faults; logging off emits no D190 lines',
         what='retire stale records over a quiescent shared-anonymous export and bound switchable diagnostics; snapshot records under lock (DARLINGSERVER_D190_STALE_RETIRE=0, DARLINGSERVER_D190_LOG=0 = off)',
         why='AudioIPC reused a shared-anonymous address while an obsolete import record still occupied it'),
    dict(id='D216', slug='duct-tape-task-deallocate-null',
         fn=lambda: apply_patch(I / 'main/c420/d216-0181-D216-duct-tape-task-deallocate-null.patch'),
         origin='lab 2 t109 (#565; canon4.36.1), the same patch as lab 3 #562 0203', evidence='lab 2 t109: caller trace task_deallocate <- _Xmach_memory_entry_ownership <- ipc_kobject_server; 4.36 + D216 (darlingserver only): relaunch after an On My iPhone pick 8/8 (was 1/6), no darlingserver fault',
         what='duct-tape task_deallocate ignores TASK_NULL, as XNU does (same rule as D184 for threads)',
         why='the MIG server for mach_memory_entry_ownership converted a non-task owner port to TASK_NULL and released it: os_ref_release on NULL+0x20 killed darlingserver whenever searchd ran (document picker, Spotlight index)'),
    # ---- canon 4.37 core round (#562, lab 3 owns the composition): lab 3 D186-D203 + lab 2 D210-D215, then D217, D218, D222,
    #      D223; D216 (0181) went in with canon4.36.1. Lab 3's round-4.37 files 0181-0202 are canon's 0182-0203.
    dict(id='D186', slug='guarded-write-np-guarded-pwrite-np-and-guarded-writev-np-as',
         fn=lambda: apply_patch(I / 'main/c420/d186-0182-D186-guarded-write-np-guarded-pwrite-np-and-guarded-writev-np-as.patch'),
         origin='lab 3 v80-v84 (#368/#382/#421/#436), rebased on canon4.36 D185 v2 + D190 (lab 3 v116) (canon4.37, #562)', evidence='core v87d/v114 (source = this order, tree-identical to lab 3 622a0b8): 27/27 bar apps ready, 0 native faults; CompatProbe 103/103/102 of 114; 0 server deaths (lab 3 v114)',
         what='canon4.37: REPLACES D177 (lab 2 t62, canon4.35; the same syscalls 485-487) in one commit: D177 reverted + lab 3 D186, so the tree is lab 3s. D186 clamps a count over INT_MAX and rejects a negative iovcnt; D177s DARLING_GUARDED_WRITE=0 switch goes. ' + 'guarded_write_np, guarded_pwrite_np and guarded_writev_np as the plain writes they guard',
         why='guarded_write_np, guarded_pwrite_np and guarded_writev_np as the plain writes they guard'),
    dict(id='D187', slug='darlingserver-survives-any-exception-from-a-call-logs-fatal',
         fn=lambda: apply_patch(I / 'main/c420/d187-0183-D187-darlingserver-survives-any-exception-from-a-call-logs-fatal.patch'),
         origin='lab 3 v80-v84 (#368/#382/#421/#436), rebased on canon4.36 D185 v2 + D190 (lab 3 v116) (canon4.37, #562)', evidence='core v87d/v114 (source = this order, tree-identical to lab 3 622a0b8): 27/27 bar apps ready, 0 native faults; CompatProbe 103/103/102 of 114; 0 server deaths (lab 3 v114)',
         what='darlingserver survives any exception from a call, logs fatal signals, checks the checkin size and answers a lost interrupted reply',
         why='darlingserver survives any exception from a call, logs fatal signals, checks the checkin size and answers a lost interrupted reply'),
    dict(id='D188', slug='per-task-cap-on-darlingserver-fds-held-by-shared-memory-desc',
         fn=lambda: apply_patch(I / 'main/c420/d188-0184-D188-per-task-cap-on-darlingserver-fds-held-by-shared-memory-desc.patch'),
         origin='lab 3 v80-v84 (#368/#382/#421/#436), rebased on canon4.36 D185 v2 + D190 (lab 3 v116) (canon4.37, #562)', evidence='core v87d/v114 (source = this order, tree-identical to lab 3 622a0b8): 27/27 bar apps ready, 0 native faults; CompatProbe 103/103/102 of 114; 0 server deaths (lab 3 v114)',
         what='per-task cap on darlingserver fds held by shared memory descriptors',
         why='per-task cap on darlingserver fds held by shared memory descriptors'),
    dict(id='D189', slug='preadv-pwritev-and-their-nocancel-forms-syscalls-540-543-thr',
         fn=lambda: apply_patch(I / 'main/c420/d189-0185-D189-preadv-pwritev-and-their-nocancel-forms-syscalls-540-543-thr.patch'),
         origin='lab 3 v80-v84 (#368/#382/#421/#436), rebased on canon4.36 D185 v2 + D190 (lab 3 v116) (canon4.37, #562)', evidence='core v87d/v114 (source = this order, tree-identical to lab 3 622a0b8): 27/27 bar apps ready, 0 native faults; CompatProbe 103/103/102 of 114; 0 server deaths (lab 3 v114)',
         what='preadv, pwritev and their nocancel forms (syscalls 540-543) through Linux preadv/pwritev',
         why="CoreMedia writes movie files with pwritev (541); it was an unknown syscall, so every AVAssetWriter / AVAssetExportSession run failed with ENOSYS (lab 2 t68, #427). The iovec array is passed as is; the 64-bit offset goes in Linux's low offset word; a negative offset is EINVAL, as on XNU."),
    dict(id='D191', slug='format-log-lines-only-at-or-above-the-log-level',
         fn=lambda: apply_patch(I / 'main/c420/d191-0186-D191-format-log-lines-only-at-or-above-the-log-level.patch'),
         origin='lab 3 v80-v84 (#368/#382/#421/#436), rebased on canon4.36 D185 v2 + D190 (lab 3 v116) (canon4.37, #562)', evidence='core v87d/v114 (source = this order, tree-identical to lab 3 622a0b8): 27/27 bar apps ready, 0 native faults; CompatProbe 103/103/102 of 114; 0 server deaths (lab 3 v114)',
         what='format log lines only at or above the log level',
         why='Every RPC built several debug lines (the reply line, duct-tape lines) into an ostringstream and formatted them before Log::_log dropped them below DSERVER_LOG_LEVEL; duct-tape vsnprintf-ed every line into 4 KiB first. Streams now carry an enabled flag and only enabled lines get a buffer; duct-tape checks a level cutoff the server sets at start. DARLINGSERVER_LOG_EAGER=1 restores eager formatting.'),
    dict(id='D193', slug='a-read-only-entry-of-a-read-only-shared-file-mapping-is-a-sn',
         fn=lambda: apply_patch(I / 'main/c420/d193-0187-D193-a-read-only-entry-of-a-read-only-shared-file-mapping-is-a-sn.patch'),
         origin='lab 3 v80-v84 (#368/#382/#421/#436), rebased on canon4.36 D185 v2 + D190 (lab 3 v116) (canon4.37, #562)', evidence='core v87d/v114 (source = this order, tree-identical to lab 3 622a0b8): 27/27 bar apps ready, 0 native faults; CompatProbe 103/103/102 of 114; 0 server deaths (lab 3 v114)',
         what='a read-only entry of a read-only shared file mapping is a snapshot',
         why="The share path refused an untracked shared range (KERN_NOT_SUPPORTED), so xpc_shmem_create_readonly returned NULL for mmap(PROT_READ, MAP_SHARED) file memory (NSData's mapped files). iconservicesagent builds every icon reply that way and crashed in _xpc_retain(NULL) under xpc_array_create while encoding it (lab 3 v84: shm84 probe, 10 daemon faults in one validation). Such entries now take D174's s"),
    dict(id='D194', slug='in-process-psynch-for-process-private-objects',
         fn=lambda: apply_patch(I / 'main/c420/d194-0188-D194-in-process-psynch-for-process-private-objects.patch'),
         origin='lab 3 v85/v86 (#447/#470), rebased (lab 3 v116) (canon4.37, #562)', evidence='Bevy with DARLING_PSYNCH_INPROC=1: 29.2/28.5 fps vs 16.4/13.2 with it off, same frame, 0 faults (lab 3 v115, kit v121); opt-in by D197; DDG tccd traps (the opt-in reason) are fixed by #553',
         what='in-process psynch for process-private objects',
         why="libsystem_kernel compiles darlingserver's kern_synch.c with a userspace shim (futex per waiter, futex locks with signals blocked, __thread uthreads, CLOCK_MONOTONIC deadlines). Process-shared objects stay with darlingserver. Kill switch: DARLING_PSYNCH_INPROC=0."),
    dict(id='D195', slug='process-shared-psynch-objects-get-a-vm-identity-instead-of-a',
         fn=lambda: apply_patch(I / 'main/c420/d195-0189-D195-process-shared-psynch-objects-get-a-vm-identity-instead-of-a.patch'),
         origin='lab 3 v85/v86 (#447/#470), rebased (lab 3 v116) (canon4.37, #562)', evidence='Bevy with DARLING_PSYNCH_INPROC=1: 29.2/28.5 fps vs 16.4/13.2 with it off, same frame, 0 faults (lab 3 v115, kit v121); opt-in by D197; DDG tccd traps (the opt-in reason) are fixed by #553',
         what='process-shared psynch objects get a VM identity instead of a NULL callback',
         why='libpthread kern_synch.c keys process-shared mutexes, conds and rwlocks by (VM object, offset) through pthread_kern->vm_map_page_info, which darlingserver never set: the first contended process-shared object called NULL and the server died (SIGSEGV), taking every device with it. The identity now comes from the client /proc/PID/maps (shared mapping: device:inode + file offset; private: a per-process'),
    dict(id='D196', slug='stall-snapshot-names-the-port-a-receive-waits-on-and-the-las',
         fn=lambda: apply_patch(I / 'main/c420/d196-0190-D196-stall-snapshot-names-the-port-a-receive-waits-on-and-the-las.patch'),
         origin='lab 3 v85/v86 (#447/#470), rebased (lab 3 v116) (canon4.37, #562)', evidence='Bevy with DARLING_PSYNCH_INPROC=1: 29.2/28.5 fps vs 16.4/13.2 with it off, same frame, 0 faults (lab 3 v115, kit v121); opt-in by D197; DDG tccd traps (the opt-in reason) are fixed by #553',
         what='stall snapshot names the port a receive waits on and the last send',
         why='Every snapshot line of a thread in a Mach receive adds the waited port (address, receiver pid, msgcount/qlimit); every thread adds its last send (msgh_id, destination name and port, receiver pid, queue n/q at send, reply port). A full queue and its blocked senders and drainer correlate by port address across lines.'),
    dict(id='D197', slug='in-process-psynch-is-opt-in-darling-psynch-inproc-1-until-a',
         fn=lambda: apply_patch(I / 'main/c420/d197-0191-D197-in-process-psynch-is-opt-in-darling-psynch-inproc-1-until-a.patch'),
         origin='lab 3 v85/v86 (#447/#470), rebased (lab 3 v116) (canon4.37, #562)', evidence='Bevy with DARLING_PSYNCH_INPROC=1: 29.2/28.5 fps vs 16.4/13.2 with it off, same frame, 0 faults (lab 3 v115, kit v121); opt-in by D197; DDG tccd traps (the opt-in reason) are fixed by #553',
         what='in-process psynch is opt-in (DARLING_PSYNCH_INPROC=1) until a Release Bevy crash is understood',
         why='With D194 on, the Linux-built Release Bevy mobile example crashes 3/3 in wgpu dropping a command buffer (objc_msgSend on a freed MTLCommandBuffer); with it off, 0/2. Default off; =1 enables, and execve hands an explicit 1 on to programs started with a replaced environment.'),
    dict(id='D198', slug='reset-the-in-process-psynch-table-once-per-fork-child-not-tw',
         fn=lambda: apply_patch(I / 'main/c420/d198-0192-D198-reset-the-in-process-psynch-table-once-per-fork-child-not-tw.patch'),
         origin='lab 3 v85/v86 (#447/#470), rebased (lab 3 v116) (canon4.37, #562)', evidence='Bevy with DARLING_PSYNCH_INPROC=1: 29.2/28.5 fps vs 16.4/13.2 with it off, same frame, 0 faults (lab 3 v115, kit v121); opt-in by D197; DDG tccd traps (the opt-in reason) are fixed by #553',
         what='reset the in-process psynch table once per fork child, not twice',
         why='A fork child ran __psynch_inproc_postfork twice (sys_fork, then mach_driver_init(NULL) during libSystem atfork-child handling); psynch state created in between (an atfork unlock prepost) was wiped and a later lock could sleep for ever. The reset is now keyed by pid.'),
    dict(id='D199', slug='a-freed-kqueue-deletes-its-knotes-and-a-knote-delete-always',
         fn=lambda: apply_patch(I / 'main/c420/d199-0193-D199-a-freed-kqueue-deletes-its-knotes-and-a-knote-delete-always.patch'),
         origin='lab 3 v86/v87 (#470/#489), D215 common from lab 2 #515 split, rebased (lab 3 v116) (canon4.37, #562)', evidence='fd gate soft limit 1024 PASS (fds 251->251, 0 refusals, 0 daemon faults); 20/20 exec-host launches; 45/45 same-app relaunches, 0 faults (lab 3 v114)',
         what='a freed kqueue deletes its knotes, and a knote delete always closes its descriptor',
         why='filter_unregister_all had knote_free_all commented out (XXX-FIXME): closing a kqueue left every knote behind, and a Mach-port or proc knote holds a kqchan socket whose peer is a darlingserver descriptor. The machport/proc delete also returned before closing when EPOLL_CTL_DEL failed. darlingserver reached 936-1,023 descriptors (655-700 kqchan sockets, all of live processes) during CompatProbe and '),
    dict(id='D200', slug='server-wide-fd-budget-before-every-memfd-charge-table-reclai',
         fn=lambda: apply_patch(I / 'main/c420/d200-0194-D200-server-wide-fd-budget-before-every-memfd-charge-table-reclai.patch'),
         origin='lab 3 v86/v87 (#470/#489), D215 common from lab 2 #515 split, rebased (lab 3 v116) (canon4.37, #562)', evidence='fd gate soft limit 1024 PASS (fds 251->251, 0 refusals, 0 daemon faults); 20/20 exec-host launches; 45/45 same-app relaunches, 0 faults (lab 3 v114)',
         what='server-wide fd budget before every memfd, charge table reclaims and fails closed',
         why='server-wide fd budget before every memfd, charge table reclaims and fails closed'),
    dict(id='D201', slug='a-record-insert-also-sweeps-a-map-not-swept-for-30-s-so-idle',
         fn=lambda: apply_patch(I / 'main/c420/d201-0195-D201-a-record-insert-also-sweeps-a-map-not-swept-for-30-s-so-idle.patch'),
         origin='lab 3 v86/v87 (#470/#489), D215 common from lab 2 #515 split, rebased (lab 3 v116) (canon4.37, #562)', evidence='fd gate soft limit 1024 PASS (fds 251->251, 0 refusals, 0 daemon faults); 20/20 exec-host launches; 45/45 same-app relaunches, 0 faults (lab 3 v114)',
         what='a record insert also sweeps a map not swept for 30 s, so idle tasks drop dead memory-entry records',
         why='a record insert also sweeps a map not swept for 30 s, so idle tasks drop dead memory-entry records'),
    dict(id='D202', slug='async-signal-safe-fatal-record-send-errors-peer-reset-0-roll',
         fn=lambda: apply_patch(I / 'main/c420/d202-0196-D202-async-signal-safe-fatal-record-send-errors-peer-reset-0-roll.patch'),
         origin='lab 3 v86/v87 (#470/#489), D215 common from lab 2 #515 split, rebased (lab 3 v116) (canon4.37, #562)', evidence='fd gate soft limit 1024 PASS (fds 251->251, 0 refusals, 0 daemon faults); 20/20 exec-host launches; 45/45 same-app relaunches, 0 faults (lab 3 v114)',
         what='async-signal-safe fatal record; send errors: PEER_RESET=0 rollback, bounded retry on ENOBUFS/ENOMEM, logged drops by class',
         why='async-signal-safe fatal record; send errors: PEER_RESET=0 rollback, bounded retry on ENOBUFS/ENOMEM, logged drops by class'),
    dict(id='D203', slug='count-arm64-fds-and-fail-closed-on-census-errors',
         fn=lambda: apply_patch(I / 'main/c420/d203-0197-D203-count-arm64-fds-and-fail-closed-on-census-errors.patch'),
         origin='lab 3 v86/v87 (#470/#489), D215 common from lab 2 #515 split, rebased (lab 3 v116) (canon4.37, #562)', evidence='fd gate soft limit 1024 PASS (fds 251->251, 0 refusals, 0 daemon faults); 20/20 exec-host launches; 45/45 same-app relaunches, 0 faults (lab 3 v114)',
         what='count arm64 fds and fail closed on census errors',
         why='count arm64 fds and fail closed on census errors'),
    dict(id='D215', slug='preserve-pending-fd-reservations-across-census',
         fn=lambda: apply_patch(I / 'main/c420/d215-0198-D215-preserve-pending-fd-reservations-across-census.patch'),
         origin='lab 3 v86/v87 (#470/#489), D215 common from lab 2 #515 split, rebased (lab 3 v116) (canon4.37, #562)', evidence='fd gate soft limit 1024 PASS (fds 251->251, 0 refusals, 0 daemon faults); 20/20 exec-host launches; 45/45 same-app relaunches, 0 faults (lab 3 v114)',
         what='preserve pending fd reservations across census',
         why='Apply lab2 t74 split common patch after exact D203; do not stack monolithic D215.'),
    dict(id='D210', slug='register-shared-anonymous-memfds-at-mmap',
         fn=lambda: apply_patch(I / 'main/c420/d210-0199-D210-register-shared-anonymous-memfds-at-mmap.patch'),
         origin='lab 2 #500 (D210/D211) and #515 split (D212 callers, D213, D214), composed by lab 3 v87, rebased (lab 3 v116) (canon4.37, #562)', evidence='shmrace soft 1024 reserve 128: 60/60 quiescent + 60 race rounds, 0 lost writes, server alive (lab 3 v114); lab 2 owns the Pocket Casts/app proof',
         what='register shared anonymous memfds at mmap',
         why='Replay 90a3f7e; retain D201 sweep timestamp and D194 psynch initializer when resolving context. RPCs append after existing psynch owner call.'),
    dict(id='D211', slug='retain-shared-memfd-identity-across-remap-aliases',
         fn=lambda: apply_patch(I / 'main/c420/d211-0200-D211-retain-shared-memfd-identity-across-remap-aliases.patch'),
         origin='lab 2 #500 (D210/D211) and #515 split (D212 callers, D213, D214), composed by lab 3 v87, rebased (lab 3 v116) (canon4.37, #562)', evidence='shmrace soft 1024 reserve 128: 60/60 quiescent + 60 race rounds, 0 lost writes, server alive (lab 3 v114); lab 2 owns the Pocket Casts/app proof',
         what='retain shared memfd identity across remap aliases',
         why='Replay agreed lab2 69f242b paired protocol extension after D210.'),
    dict(id='D212', slug='pair-shared-fd-callers-with-reservation-tokens',
         fn=lambda: apply_patch(I / 'main/c420/d212-0201-D212-pair-shared-fd-callers-with-reservation-tokens.patch'),
         origin='lab 2 #500 (D210/D211) and #515 split (D212 callers, D213, D214), composed by lab 3 v87, rebased (lab 3 v116) (canon4.37, #562)', evidence='shmrace soft 1024 reserve 128: 60/60 quiescent + 60 race rounds, 0 lost writes, server alive (lab 3 v114); lab 2 owns the Pocket Casts/app proof',
         what='pair shared fd callers with reservation tokens',
         why='Use lab2 t74 callers-only patch after common D215 and D203; no original D212 or monolithic D215.'),
    dict(id='D213', slug='refuse-unrecorded-shared-aliases-without-copying',
         fn=lambda: apply_patch(I / 'main/c420/d213-0202-D213-refuse-unrecorded-shared-aliases-without-copying.patch'),
         origin='lab 2 #500 (D210/D211) and #515 split (D212 callers, D213, D214), composed by lab 3 v87, rebased (lab 3 v116) (canon4.37, #562)', evidence='shmrace soft 1024 reserve 128: 60/60 quiescent + 60 race rounds, 0 lost writes, server alive (lab 3 v114); lab 2 owns the Pocket Casts/app proof',
         what='refuse unrecorded shared aliases without copying',
         why='Replay lab2 paired ENODATA protocol; retain existing map and memory-entry semantics.'),
    dict(id='D214', slug='classify-devzero-mappings-by-access-flags',
         fn=lambda: apply_patch(I / 'main/c420/d214-0203-D214-classify-devzero-mappings-by-access-flags.patch'),
         origin='lab 2 #500 (D210/D211) and #515 split (D212 callers, D213, D214), composed by lab 3 v87, rebased (lab 3 v116) (canon4.37, #562)', evidence='shmrace soft 1024 reserve 128: 60/60 quiescent + 60 race rounds, 0 lost writes, server alive (lab 3 v114); lab 2 owns the Pocket Casts/app proof',
         what='classify devzero mappings by access flags',
         why='Replay lab2 access-mode correction after paired shared-anon protocol.'),
    dict(id='D217', slug='writable-bind-of-a-directory-is-a-folder',
         fn=lambda: apply_patch(I / 'main/c420/d217-0204-D217-writable-bind-of-a-directory-is-a-folder.patch'),
         origin='lab 2 t106/t107 (in-place app home), lab 3 v117 (patch, canon 4.37) (canon4.37, #562)', evidence='lab 2: FileProvider refused the in-place home as its own volume with the same st_dev (prefix on disk); proof (KeePassium bookmark, NetNewsWire) by lab 2 on the 4.37 kit',
         what='statfs/fstatfs/getattrlist name the enclosing mount for a writable bind of a directory inside the prefix, and getfsstat skips it; st_dev, inodes and f_fsid unchanged; DARLING_FOLDER_BINDS=0 = off',
         why='a Mac simulator home is a folder of the data volume; the in-place home bind (Users/runner) answered as a separate volume'),
    dict(id='D218', slug='in-process-psynch-on-by-default',
         fn=lambda: apply_patch(I / 'main/c420/d218-0205-D218-in-process-psynch-on-by-default.patch'),
         origin='lab 3 v117 (canon 4.37); needs the Indium layer L3-0418 (#564) (canon4.37, #562)', evidence='lab 3 v117, kit v121, psynch on vs off: 27-app bar 27/27 x2 each, 0 faults, launch p50 11.8/11.8 s (pass 2); CompatProbe 10/10 each, PASS 90.1 vs 90.4 of 101, 0 faults/server deaths (avplayer-m4a flaky in both: 9/18 vs 9/20); fd gate 1024 PASS both; shmrace 60/60 both; 45/45 relaunches; Bevy 28.6/29.5 vs 15.7/15.3 fps, ClassiCube 54.1/48.0 vs 45.0/50.0, AVAE Metal 28.1 vs 29.5',
         what='in-process psynch for process-private objects is on by default; DARLING_PSYNCH_INPROC=0 = off (execve passes it on)',
         why='every psynch call was a darlingserver RPC (~1,150 per Bevy frame, about 30 us per hand-off)'),
    dict(id='D222', slug='own-d31-alias-source-keeps-copy-over',
         fn=lambda: apply_patch(I / 'main/c420/d222-0206-D222-own-d31-alias-source-keeps-copy-over.patch'),
         origin='lab 2 t113 (diagnosis: Ice Cubes, 0201), lab 3 v118 (patch, canon 4.37) (canon4.37, #562)', evidence='lab 2 t113 + lab 3 v118: Ice Cubes aborts in AttributeGraph ("vm_remap failure: 0x5") 3/3 and 5/5 on core-v117 (D213 refused remap #3, whose source is remap #2\'s own alias), sealed 4.36 22/23; with D222 (core-v119) 3/3 plain launches without abort (lab 3)',
         what="before D213 refuses an unrecorded alias source, a source that is a live entry of the process's own D31 alias table (its memfd still backs it) takes D31's reuse/extend path, as before D213; other unknown or split sources stay refused",
         why="darlingserver never records D31's own memfds, so D213 refused AttributeGraph's table growth (copy=0 OVERWRITE remap of its own earlier alias)"),
    dict(id='D223', slug='fixed-vm-remap-into-free-range-alias',
         fn=lambda: apply_patch(I / 'main/c420/d223-0207-D223-fixed-vm-remap-into-free-range-alias.patch'),
         origin='lab 2 t113 (patch and Delta proof), rebased onto D213/D222 by lab 3 (canon 4.37, the last addition) (canon4.37, #562)', evidence='lab 2 t113: Delta crashed at game start (DeltaCore RingBuffer nil, TPCircularBuffer mirror); with the patch 3x alias-new, the game runs 2/2; Ice Cubes 22/23, NNW 25/25, Wikipedia 30/30, CompatProbe 104 (on 4.36 r4 + D216). Lab 3 core-v120 gate below',
         what='a copy=FALSE VM_FLAGS_FIXED vm_remap (no ANYWHERE, no OVERWRITE) into a wholly free range (MAP_FIXED_NOREPLACE probe, before the D213 lookup) is aliased like OVERWRITE/ANYWHERE; an occupied destination goes to darlingserver as before',
         why="darlingserver could not alias the TPCircularBuffer mirror (vm_allocate 2n, vm_deallocate the upper n, vm_remap the lower n there), so DeltaCore's RingBuffer init returned nil"),
    # ---- canon 4.37.3 (core-only point release on sealed 4.37.2): D228, lab 3 v130 (#660). D224-D227 are the 4.38 train
    #      (#604, #627, #638) and are NOT in this tree; the patch file number 0208 collides with #604's D224 there.
    dict(id='D224', slug='kqchan-eof-exits',
         fn=lambda: apply_patch(I / 'main/c421/d224-0208-D224-kqchan-eof-exits.patch'),
         origin='canon 4.37 main lab (orphans found live, spin located in machport.c), lab 3 v120 (patch, proof) (canon 4.38)',
         evidence='lab 3 v120, canon 4.37 core + D224, in-process psynch on: darlingserver SIGKILLed under a live session x10 -> 19 device processes, 0 alive at +1 s every time (canon core: 14 at +1 s, spinners at 1.2-1.4 cores); 20 relaunches x Ice Cubes and x NetNewsWire under CPU load (some avg10 median 74%, max 88%): 0 older-generation processes after any relaunch or down. Exports unchanged, platform + libSystem linked, no flat binds',
         what='evfilt_machport_copyout and evfilt_proc_copyout: recv() == 0 on the kqchan socket (EOF: darlingserver is gone) writes one line and _exit(70)s the process',
         why='after its darlingserver died a process kept its knotes armed: epoll reported EPOLLIN|EPOLLHUP forever, recv returned 0 (neither EAGAIN nor an error) and every kqueue/workloop thread looped ~10,000 times a second; with in-process psynch on, nothing else ended such a process (canon 4.37: cfprefsd, containermanagerd, trustd at ~100% CPU each, NNW relaunch 33-44 s)'),
    dict(id='D225', slug='kqchan-loss-and-spin-paths',
         fn=lambda: apply_patch(I / 'main/c421/d225-0209-D225-kqchan-loss-and-spin-paths.patch'),
         origin='lab 3 v124 (review of libkqueue machport.c/proc.c after D124 and D224; FeedFlow notifyd first-UI loss, lab 2) (canon 4.38)',
         evidence='lab 3 v124, kit c438d (4.38 gate kit v144 + this core, canon paths: libsystem_kernel 87895cf5, darlingserver a607ba23, 1395 exports, platform + libSystem linked, 0 flat binds), psynch on by capability: Ice Cubes x3 0 aborts; CompatProbe x3 PASS 87/88/88, 0 faults, 0 server deaths; 27-app bar 27/27, 0 faults; darlingserver SIGKILL under a live session x10: 19-20 device processes, 0 alive at +1 s, 0 spinning; 20 relaunches x Ice Cubes + 20 x NetNewsWire under CPU load (avg10 median 73%): 0 orphans; no d225 diagnostic line in any of these runs',
         what='machport.c and proc.c: ECONNRESET/EPIPE/ENOTCONN/ECONNREFUSED on the kqchan socket exit like EOF (D224); a received message whose arena check fails is delivered (logged d225-arena-mismatch) instead of dropped with EIO; a full metadata list delivers instead of failing; reply sizes are checked (short reply = EIO, logged); proc copyout receives its notification non-blocking (EAGAIN = drop the event, never block the kqueue thread); proc modify skips stray notifications (at most 64) instead of reading one as its reply; EINTR retried on send/recvmsg',
         why='the Mach-port filter had three loss/spin paths left after D124 and D224: an errno other than EOF from a dead server spun like the EOF case, a message already read off the port was dropped when the arena bookkeeping disagreed (FeedFlow: notifyd never got its first message, 2 of 160 launches on sealed 4.37), and proc copyout could block the kqueue thread or take a notification for a reply'),
    dict(id='D226', slug='bsdthread-register-main-qos',
         fn=lambda: apply_patch(I / 'main/c421/d226-0210-D226-bsdthread-register-main-qos.patch'),
         origin='lab 3 v125 (Live Activities step 1: liveactivitiesd trapped at its first client) (canon 4.38)',
         evidence='lab 3 v125, kit c438q (c438d + this core, canon paths: libsystem_kernel 7d2b921c, darlingserver a607ba23 unchanged), psynch on by capability: liveactivitiesd + chronod (job.com.apple.liveactivitiesd+job.com.apple.chronod) alive 10.5 min with DIProbe connected, same PIDs, 0 traps, 0 relaunches (c438d: liveactivitiesd brk at BoardServices+0x44518, "unknown qos=0", 3 s after start, every run); Activity.request ok state=active, update ok, end -> dismissed; Ice Cubes x3 0 aborts; CompatProbe x3 PASS 87 x3, 0 faults, 0 server deaths; 27-app bar 27/27 ready, 0 faults, up p50 12.3 s',
         what='sys_bsdthread_register writes main_qos back into the caller registration data: _pthread_priority_make_from_thread_qos(THREAD_QOS_LEGACY, 0, 0) = 0x8ff, as XNU (pthread kern_support.c) does for an unspecified main thread',
         why='Darling only copied the registration data in, so libpthread kept _main_qos at 0 and qos_class_main() answered QOS_CLASS_UNSPECIFIED in every process (Darwin: QOS_CLASS_DEFAULT); BoardServices +[BSServiceQuality main] -> _serviceWithClass:relativePriority:main: traps on qos 0, which killed liveactivitiesd (ActivityKit error 1003 in every app) and any other BoardServices service host'),
    dict(id='D227', slug='tpidrro-pins-per-build-table',
         fn=lambda: apply_patch(I / 'main/c421/d227-0211-D227-tpidrro-pins-per-build-table.patch'),
         origin='lab 3 v127 (iOS 27 device day, #638) (canon 4.38)',
         evidence='lab 3 v127: iOS 27.2 (24B8117) hello on screen at 3x with tap/ui-tree/screenshot through the generated rows; lab 3 v131 4.38 gate on 26.5 (23F77): see ORDER-4.38.md (the 23F77 rows are the old hand pins, same offsets)',
         what='the TPIDRRO_EL0 runtime pins (libsystem_kernel tpidrro_emulation.c) become a per-build table generated by canon/stack/tools/tpidrro_pins.py from each runtime (23F77 and 24B8117); mldr binds only images that authenticate, and an image that exists only in the prebuilt shared cache ("@cache/...") authenticates in the admitted cache by LC_UUID, Mach-O type and words',
         why='the pins were hand-written for 23F77 only, so any other runtime build (iOS 27.x) faulted at the first TSD read'),
    dict(id='D228', slug='kqchan-copyout-takes-its-own-read-reply',
         fn=lambda: apply_patch(I / 'main/c421/d228-0212-D228-kqchan-copyout-takes-its-own-read-reply-438.patch'),
         origin='lab 3 v130 (#660; canon 4.37.3 ships the 4.37 form, series 0208-D228); this is the same change rebased onto D224-D226 (canon 4.38)',
         evidence='lab 3 v130 (4.37 form, kit c4372k2): 528 cached board-like rotation launches, 0 stalls (baseline 9/864), 0 drop pairs (same-day r3 8/96), core gate clean; 4.38 form: lab 3 v131 4.38 gate, see ORDER-4.38.md',
         what="darlingserver Kqchan::_enqueueRequest: _canSendNotification = !_deferredNotification (a deferred notification stays the client's outstanding one); libkqueue evfilt_machport_copyout waits until its own read reply arrives, skipping and logging anything ahead of it (raw-write logger, darling: d228-...), and a read reply found where a notification belongs is delivered while its buffer is still the knote's",
         why="a modify queued behind a finishing read re-allowed notifications while the read's notification was still deferred; two notifications then sat ahead of the next read reply, the client took the second as its reply and dropped the real one, which carried an already dequeued Mach message (notifyd requests lost: the ~1% first-screen stall, iSH / Open Food Facts / FeedFlow)"),
    dict(id='D229', slug='stale-run-never-resumes-an-unsatisfied-wait',
         fn=lambda: apply_patch(I / 'main/c421/d229-0213-D229-stale-run-never-resumes-an-unsatisfied-wait.patch'),
         origin='lab 3 v131 (#666; canon 4.37.3 or 4.37.4 ship the same patch as 0209-D229) (canon 4.38)',
         evidence='lab 3 v131, iSH with lab 2 board args on 4 devices: diagnostic kit 1 darlingserver panic in 32 launches (the panic dump below), D229 kit c4373s1 0 in 96 (10 held stale runs); core gate on c4373s1: rotation 96 launches 0 stalls 0 drop pairs, Ice Cubes 3/3, CompatProbe 88 x3, bar 28/28, server kill x10 clean, relaunch under load 40/40 0 orphans, 0 panics in 184 records',
         what="doWork's 0228 guard (never resume a call parked in thread_block_parameter while its wait is unsatisfied) also covers runs under a pending call override when there is no pending call (logged d229-stale-run-kept-waiting); the strange wait_result panic site logs the thread state and its wait-result ring first",
         why='a satisfied wait kept across a signal (D136/D146) is resumed on its saved stack with _pendingCallOverride set; the same mach_msg trap parks in its receive half; the run scheduled by the original wake-up then resumed that unsatisfied receive: THREAD_WAITING reached ipc_mqueue_receive_results and darlingserver panicked, taking every app on the device (iSH, lab 2 4/1874 launches)'),
    # ---- pending: lab 3's core-sbx6 entries, superseded by D15 (= D90's source) and D17 (dead-thread reap) ----
    dict(id='D90', slug='xnu-emulation-bsdthread-terminate-releases-thread-port', fn=d_thread_port_release, pending='superseded by D15 and D17 (lab 3 core-sbx16; the core-sbx6 dispatcher pool stalled launch)',
         origin='lab 3 (core-sbx4)', evidence='lab3 ui-canon2 core-sbx4 receipt; task_threads 12,013 at +120 s before',
         what='sys_bsdthread_terminate deallocates the exiting thread\'s own port (XNU _bsdthread_terminate).',
         why='Dead thread ports stayed referenced, so dead threads piled up in task->threads and every objc cache collection '
             'walked them.'),
    dict(id='D91', slug='darlingserver-terminate-time-thread-list-removal', fn=d_terminate_dequeue, pending='superseded by D15 and D17 (lab 3 core-sbx16; the core-sbx6 dispatcher pool stalled launch)',
         origin='lab 3 (core-sbx5)', evidence='lab3 ui-canon2 core-sbx5 receipt',
         what='dtape_thread_terminated(): a terminated thread leaves its task\'s thread list at termination (XNU '
              'thread_terminate_daemon); dtape_thread_destroy dequeues only if that has not happened.',
         why='Threads were dequeued only at the last reference, so any dead thread still referenced stayed in task_threads().'),
    dict(id='D92', slug='xnu-emulation-workloop-shared-park-pool', fn=d_park_pool, pending='superseded by D15 and D17 (lab 3 core-sbx16; the core-sbx6 dispatcher pool stalled launch)',
         origin='lab 3 (core-sbx6)', evidence='lab3 ui-canon2 core-sbx6 receipt (validation in progress)',
         what='Workloop dispatcher threads park in one shared pool and are reused, with a 5 s idle timeout (XNU workqueue).',
         why='Each workloop started and retired its own dispatchers: about 60 threads/s of churn.'),
]


def apply_all(with_pending):
    assert git('status', '--porcelain').stdout == '', 'tree dirty'
    for e in SERIES:
        if e.get('pending') and not with_pending:
            print('skip (pending %s)' % e['pending'], e['id']); continue
        note = e['fn']()
        git('add', '-A')
        if git('diff', '--cached', '--quiet', check=False).returncode == 0:
            raise SystemExit('empty change: ' + e['id'])
        msg = '%s: %s\n\nWhat: %s\n\nWhy: %s\n\nEvidence: %s\nOrigin: %s\nCanon3-Id: %s%s\nApplied: %s\n' % (
            e['id'], e['slug'].replace('-', ' '), e['what'], e['why'], e['evidence'], e['origin'], e['id'],
            ('\nPending: ' + e['pending']) if e.get('pending') else '', note)
        git('commit', '-q', '-m', msg)
        print(e['id'], note[:160])


def apply_pending():
    for e in SERIES:
        if not e.get('pending'):
            continue
        note = e['fn']()
        git('add', '-A')
        msg = '%s: %s\n\nWhat: %s\n\nWhy: %s\n\nEvidence: %s\nOrigin: %s\nCanon3-Id: %s\nPending: %s\nApplied: %s\n' % (
            e['id'], e['slug'].replace('-', ' '), e['what'], e['why'], e['evidence'], e['origin'], e['id'], e['pending'], note)
        git('commit', '-q', '-m', msg)
        print(e['id'], note[:200])


def export(out):
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    for p in out.glob('*.patch'):
        p.unlink()
    r = git('format-patch', '-q', '--zero-commit', '--no-signature', '--numbered-files' if False else '-N', 'base..HEAD', '-o', str(out))
    print('\n'.join(sorted(os.listdir(out))))


if __name__ == '__main__':
    cmd = sys.argv[1]
    if cmd == 'init':
        init()
    elif cmd == 'apply':
        apply_all('--with-pending' in sys.argv)
    elif cmd == 'apply-pending':
        apply_pending()
    elif cmd == 'export':
        export(sys.argv[2])
