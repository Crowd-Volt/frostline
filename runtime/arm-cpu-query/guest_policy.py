#!/usr/bin/env python3
"""Start DisplayHost in the device's Landlock domain and give it a ruleset for its guest children.

The named source guard applies the device domain exactly as it does for every other guarded launch. This wrapper then
builds a second ruleset with the same write rights over the same roots and passes it to the verified DisplayHost
bootstrap. DisplayHost applies it in each raw guest clone before mldr starts the guest. The extra layer grants nothing;
it makes every guest a descendant Landlock domain, so Linux ptrace access checks refuse guest access to DisplayHost's
descriptors, mappings and memory.
"""
import argparse
import ctypes
import importlib.util
import json
import os
import re
from pathlib import Path
import stat
import struct
import sys

POLICY_FD = 'LINUX_DISPLAY_GUEST_POLICY_FD'
BOOTSTRAP = 'LINUX_DISPLAY_PROTECTED_BOOTSTRAP'
# Linux asm-generic UAPI: landlock_create_ruleset, landlock_add_rule. ABI 3 handles truncate.
CREATE_RULESET, ADD_RULE, PATH_BENEATH = 444, 445, 1
WRITE = (1 << 1) | sum(1 << bit for bit in range(4, 15))


# The guest's write roots, one row per run.py --allow-output grant: (the grant as run.py spells it, the root, the names host
# code reaches a path below it by). Below one the guest can put a link, a FIFO or a sparse file at any name, so host code
# opens such a path as a guest file (frostline_runs.read_guest_file, run.py guest_read); a test holds run.py and readers to it.
WRITE_ROOTS = (
    ('str(run)', 'the app run R/demoapp-launch/r/<ID>', ('app_run', 'stderr.log', 'server-g', 'server.log', 'dserver.log',
                                                           'view-record-lists.json')),
    ('dns_namespace', 'the namespace R/dn-<hex8>, its prefix p and frames', ('dns_namespace', 'prefix', 'frames', 'frames.g',
     'display.present', 'display.rgba', 'client-pid.txt', 'shader-counters.json', '.frostline-exec', 'shared-resources')),
    ('indium_cache_grant(', 'the Indium shader cache R/tmp/<name>', ('indium_cache',)),
    ("get('writable'", 'XCTest --same-path-rw folders', ('writable',)),
    ('msl_requests', "flmslc's request folder STATE/flmsl/<receipt>/req", ('msl_requests',)),
)


def load_guard(path):
    spec = importlib.util.spec_from_file_location('display_source_guard', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SCOPE_SIGNAL = 1 << 1   # LANDLOCK_SCOPE_SIGNAL (ABI 6, Linux 6.12)
CREATE_RULESET_VERSION = 1 << 0


def landlock_abi(call):
    """the kernel's Landlock ABI version (landlock_create_ruleset(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION))"""
    return call(CREATE_RULESET, None, ctypes.c_size_t(0), ctypes.c_uint(CREATE_RULESET_VERSION))


def guest_ruleset(outputs):
    """A ruleset with the device domain's filesystem write rights. Creating it and opening O_PATH handles are allowed inside
    the domain; the ruleset adds a layer and grants nothing. #1023 review B: on Landlock ABI 6 or later it also scopes
    signals (LANDLOCK_SCOPE_SIGNAL), so a guest cannot signal DisplayHost or another guest (each guest is its own domain);
    DisplayHost and darlingserver, outside the guest's domain, still signal guests. Abstract sockets are not scoped."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long

    def call(n, *args):
        rc = libc.syscall(ctypes.c_long(n), *args)
        if rc < 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        return rc

    abi = landlock_abi(call)
    if abi >= 6:
        packed = struct.pack('=QQQ', WRITE, 0, SCOPE_SIGNAL)
    else:
        packed = struct.pack('=Q', WRITE)
    attr = ctypes.create_string_buffer(packed, len(packed))
    rules = call(CREATE_RULESET, ctypes.byref(attr), ctypes.c_size_t(len(packed)), ctypes.c_uint(0))
    try:
        for path, rights in [(str(Path(p).resolve(strict=True)), WRITE) for p in outputs] + [('/dev/null', 1 << 1)]:
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                rule = ctypes.create_string_buffer(struct.pack('=Qi', rights, fd))
                call(ADD_RULE, ctypes.c_int(rules), ctypes.c_uint(PATH_BENEATH), ctypes.byref(rule), ctypes.c_uint(0))
            finally:
                os.close(fd)
    except BaseException:
        os.close(rules)
        raise
    return rules


def checked_bootstrap(bootstrap, outputs, command):
    """The bootstrap is the image the runner verified, by an absolute link-free path outside every write root."""
    if not bootstrap.is_absolute() or bootstrap.resolve(strict=True) != bootstrap or not bootstrap.is_file():
        raise ValueError('DisplayHost bootstrap must be an absolute link-free file')
    if any(bootstrap.is_relative_to(Path(p).resolve(strict=True)) for p in outputs):
        raise ValueError('DisplayHost bootstrap must be outside the guest write roots')
    if str(bootstrap) not in command:
        raise ValueError('DisplayHost bootstrap must be the launched image')
    return bootstrap


BOOTSTRAP_PREFIX = '.display-bootstrap-'


def hold_bootstrap_dir(path):
    """#1023 review C: the runner holds an exclusive lock on PATH/.lock for as long as it runs (the descriptor stays open);
    sweep_bootstrap_dirs then knows the folder is in use. Returns the descriptor."""
    import fcntl
    fd = os.open(os.path.join(path, '.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def sweep_bootstrap_dirs(root, grace_s=60, now=None):
    """#1023 review C: remove the verified DisplayHost copies (ROOT/.display-bootstrap-*/, ROOT the device's own launch namespace
    folder R/dn-*: each device keeps its own) that a runner killed with SIGKILL left behind: a folder whose .lock nobody holds, or one without a .lock older than GRACE_S (a runner between making the
    folder and locking it is younger). Links and other names are left alone. Returns the names removed."""
    import fcntl
    import shutil
    import time
    now = time.time() if now is None else now
    gone = []
    try:
        names = os.listdir(root)
    except OSError:
        return gone
    for name in names:
        if not name.startswith(BOOTSTRAP_PREFIX):
            continue
        path = os.path.join(root, name)
        try:
            st = os.lstat(path)
            if not os.path.isdir(path) or os.path.islink(path) or st.st_uid != os.getuid():
                continue
            try:
                fd = os.open(os.path.join(path, '.lock'), os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
            except FileNotFoundError:
                if now - st.st_mtime < grace_s:
                    continue
                fd = None
            if fd is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue   # a live runner holds it
                finally:
                    os.close(fd)
            shutil.rmtree(path, ignore_errors=True)
            gone.append(name)
        except OSError:
            continue
    return gone


LOG_MAX = 16 << 20   # the generation's stderr from its start: DisplayHost logs the retained line before any guest runs


def guest_bytes(anchor: str | Path, path: str | Path, limit: int, start: int = 0) -> bytes:
    """at most LIMIT bytes from START of PATH, a file below the device write root ANCHOR that the device can replace, opened
    as the tools' guest-file reader opens one (the runner cannot import them): no link at any component below ANCHOR, a FIFO
    never blocks, a regular file of ours with one link, never past its size at open; b'' otherwise"""
    anchor, path = Path(os.path.abspath(anchor)), Path(os.path.abspath(path))
    if not path.is_relative_to(anchor) or path == anchor:
        return b''
    *folders, name = path.relative_to(anchor).parts
    d = fd = -1
    try:
        d = os.open(anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        for part in folders:
            d, old = os.open(part, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=d), d
            os.close(old)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=d)
        st = os.fstat(fd)
        ok = stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid()
        return os.pread(fd, max(0, min(limit, st.st_size - start)), start) if ok else b''
    except OSError:
        return b''
    finally:
        for f in (fd, d):
            if f >= 0:
                os.close(f)


def display_policy_held(anchor, log, offset, leader, depth=1):
    """lab 3 v161 (#1023 review A): for a launch marked guest_child_policy required, the generation's serving DisplayHost
    logged that it kept the nested ruleset (a `retained fd=N` line in the log since OFFSET) and that same image holds a
    Landlock ruleset at descriptor N (read from /proc by this runner, outside the device domain).
    {'ok', 'logged', 'holder', 'why'}. Losing the policy keys on the way would otherwise fall back to the old clone.
    #1042 review fix 3: only the serving image counts as the holder, found by its kernel position below the leader the
    runner started: DEPTH 0 is the leader itself (single image), 1 its direct children (stage two of the two-image
    bootstrap), 2 one level deeper (an own-ancestor GDB as leader). Guests run below the serving image, never at its
    level, so a guest that creates and holds its own ruleset cannot satisfy the check, and the log line (device-writable)
    must name the descriptor the serving image really holds. ANCHOR: the device write root that holds LOG (the run folder)."""
    line = rb'(?m)^linux-display guest-policy retained fd=(\d{1,9})\b'   # longer is no descriptor (and no int() past its digit limit)
    fds = {int(m[1]) for m in re.finditer(line, guest_bytes(anchor, log, LOG_MAX, offset))}
    level, holder = [leader], None
    for _ in range(depth):
        level = [int(c) for pid in level for c in children(pid)]
    for pid in level:
        for fd in sorted(fds):
            try:
                if os.readlink('/proc/%d/fd/%d' % (pid, fd)) == 'anon_inode:[landlock-ruleset]':
                    holder = pid
                    break
            except OSError:
                continue
        if holder:
            break
    why = None if fds and holder else ('DisplayHost did not log that it kept the nested ruleset' if not fds
                                       else 'the serving DisplayHost image does not hold a Landlock ruleset at the logged descriptor')
    return {'ok': why is None, 'logged': bool(fds), 'holder': holder, 'why': why}


def app_below(anchor, pid_file, leader):
    """whether the app named by the (device-written) PID file below the device write root ANCHOR is a live process within
    three levels below this generation's leader: the kernel decides, so a stale or forged file only delays the check"""
    try:
        app = int(guest_bytes(anchor, pid_file, 32).strip())
    except ValueError:
        return False
    level = [leader]
    for _ in range(3):
        level = [int(c) for pid in level for c in children(pid)]
        if app in level:
            return True
    return False


def children(pid):
    out = []
    try:
        for tid in os.listdir('/proc/%d/task' % pid):
            try:
                out += open('/proc/%d/task/%s/children' % (pid, tid)).read().split()
            except OSError:
                pass
    except OSError:
        pass
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--source-guard', type=Path, required=True, help='the device write guard to apply first')
    ap.add_argument('--display-bootstrap', type=Path, required=True,
                    help='verified DisplayHost image outside the guest write roots')
    ap.add_argument('--allow-output', action='append', required=True)
    ap.add_argument('command', nargs=argparse.REMAINDER)
    args = ap.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        ap.error('command required')
    try:
        bootstrap = checked_bootstrap(args.display_bootstrap, args.allow_output, command)
    except (OSError, ValueError) as e:
        ap.error(str(e))
    for key in (POLICY_FD, BOOTSTRAP):
        os.environ.pop(key, None)
    abi = load_guard(args.source_guard).restrict(args.allow_output)
    rules = guest_ruleset(args.allow_output)
    os.set_inheritable(rules, True)
    os.environ[POLICY_FD] = str(rules)
    os.environ[BOOTSTRAP] = str(bootstrap)
    print(json.dumps({'source_write_guard': 'Landlock', 'abi': abi, 'allowed_outputs': args.allow_output,
                      'source_data_writes_allowed': False, 'display_child_policy': 'nested',
                      'guest_signal_scope': abi >= 6}), file=sys.stderr, flush=True)   # #1023 review B
    os.execvp(command[0], command)


if __name__ == '__main__':
    main()
