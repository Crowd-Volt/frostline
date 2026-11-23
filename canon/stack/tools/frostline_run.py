"""frostline_run.py (agent-loop lane): `frostline run` (sandboxed Python code mode) and `frostline sandbox` (admin helper).

Design: a private note + a private note + root's binding rulings:
  - ON by default only on a single-owner install where the sandbox selfcheck passes.
  - OFF by default on a team-layout install until an admin enables it in /etc/frostline/run.
  - Never an unsandboxed fallback.
  - The script is assumed hostile: real Python 3 (`-I`) inside bubblewrap (`--unshare-all --die-with-parent --new-session
    --clearenv`, read-only `/usr`, empty tmpfs `/tmp`, no `/home`, no `/etc`, no network, no-new-privs, CapEff=0), with
    hard+soft rlimits (`RLIMIT_AS` 1 GiB, `RLIMIT_CPU` 30 s, `RLIMIT_FSIZE` 0, `RLIMIT_NPROC` bounded, nice 10), wall
    timeout (default 60 s, cap 600 s), one run per member and device at a time (flock per device; scripts on different devices
    of one account run in parallel, at most as many at once as the member has devices up), at most 2,000 inner calls per run, and
    the compact result capped by the requested token budget (default 3,000).
  - The broker accepts TYPED calls only (no arbitrary argv, no file paths from script, no shell text; recipes by name only).
  - Every inner call runs through the member's own client path (identical owner/device gates) and logs one journal row,
    plus one summary journal row for the run itself.
  - Kit ships no sandbox binary: `sudo frostline sandbox install` copies /usr/bin/bwrap to /opt/frostline/bin/frostline-bwrap
    and attaches the AppArmor profile /etc/apparmor.d/opt.frostline.bin.frostline-bwrap.
"""
import argparse
import contextlib
import ctypes
import errno
import fcntl
import grp
import hashlib
import hmac
import json
import math
import os
import pwd
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

BWRAP_COPY = Path('/opt/frostline/bin/frostline-bwrap')
BWRAP_STOCK = Path('/usr/bin/bwrap')
APPARMOR_PROFILE = Path('/etc/apparmor.d/opt.frostline.bin.frostline-bwrap')
RUN_POLICY_FILE = Path('/etc/frostline/run')
GATED_KEY_WARNING = ('An enabled run lets Frostline-only SSH keys execute Python within the sandbox and use the typed device APIs. '
                     'Disable run in /etc/frostline/run if those keys should only use the fixed CLI verbs.')

APPARMOR_PARSER = '/usr/sbin/apparmor_parser'
APPARMOR_GUEST = 'frostline-bwrap-guest'
APPARMOR_TEXT = """abi <abi/4.0>,
include <tunables/global>

profile frostline-bwrap /opt/frostline/bin/frostline-bwrap flags=(attach_disconnected,mediate_deleted) {
    capability,
    file rwlkm /{**,},
    network,
    unix,
    ptrace,
    signal,
    userns,
    mount,
    umount,
    pivot_root,
    /** pix -> &frostline-bwrap//&frostline-bwrap-guest,
}

profile frostline-bwrap-guest flags=(attach_disconnected,mediate_deleted) {
    file rwlkm /{**,},
    network,
    unix,
    signal,
    /** pix -> &frostline-bwrap-guest,
    audit deny capability,
    audit deny userns,
}
"""

MAX_SCRIPT_BYTES = 64 * 1024
MAX_REQ_BYTES = 64 * 1024
MAX_REPLY_BYTES = 4 * 1024 * 1024
MAX_CALLS = 2000
DEFAULT_TIMEOUT_S = 60.0
MAX_TIMEOUT_S = 600.0
DEFAULT_OUT_TOKENS = 3000
MAX_OUT_TOKENS = 20000
MIN_OUT_TOKENS = 256
MAX_TRACE_ROWS = 30
RLIMIT_AS_BYTES = 1 << 30      # 1 GiB
RLIMIT_CPU_S = 30              # 30 s CPU
RLIMIT_FSIZE_BYTES = 0
SANDBOX_TMP_BYTES = 16 * 1024 * 1024
RLIMIT_NPROC_MAX = 16          # per-userns ucounts (Linux 5.14+): small hard cap blocks fork bombs immediately
# Aggregate bounds (review finding 2): each run's guest lives in its own transient systemd user scope; the per-process
# rlimits above stay as the inner ring. Values follow DESIGN-run-team-and-reducers.md ("one run per UID, 100% of one CPU,
# 1 GiB MemoryMax, zero swap and a 64-task limit per run").
SYSTEMD_RUN = '/usr/bin/systemd-run'
SCOPE_MEMORY_MAX_BYTES = 1 << 30
SCOPE_TASKS_MAX = 64
SCOPE_CPU_QUOTA_PCT = 100
MAX_MEMBER_RUNS = 4            # concurrent runs per member, whatever the number of devices up
MAX_CALL_S = 300               # wall budget of ONE inner call (the run deadline can cut it shorter)
MAX_CALL_REPLY_BYTES = MAX_REPLY_BYTES   # size budget of ONE inner call's reply, enforced while reading it
RUN_LOG_LINES = 100
RUN_LOG_BYTES = 16 * 1024
RUN_LOG_SOURCES = ('js', 'native', 'app-stdout')
AUTOPSY_BYTES = 128 * 1024      # the autopsy command's own JSON budget
CLEANUP_BUDGET_S = 20          # wall budget of the teardown of what a run left running (a take)
DEFAULT_TAKE_S, MAX_TAKE_S = 30, 120   # a run-started recording always ends itself (a killed client cannot stop it)
MAX_OPEN_TAKES = 2             # recordings one run may have going at once (the teardown stops each)
MAX_MESSAGE_CHARS = 500        # a guest's own failure text
MAX_AFTER_FAILURE = 50         # frames a guest may still send after its run failed, each answered `run-stopped`, before the stream is closed

NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
ENV_KEY_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,63}$')
KEY_NAME_RE = re.compile(r'^[A-Za-z0-9_+.-]{1,40}$')
ONLY_CHOICES = ('buttons', 'fields', 'text', 'all')
SVC_ACTIONS = ('status', 'logs')   # read-only: a script never starts or stops a host service (review finding 1)
TAKE_ACTIONS = ('start', 'stop')
# inner-call failures that do not say whether the device-side command started (a lost or cut reply)
AMBIGUOUS_ERRORS = ('timeout', 'cli', 'budget', 'protocol-error')


def state_dir():
    base = Path(os.environ.get('XDG_STATE_HOME') or (Path.home() / '.local/state')).expanduser()
    d = base / 'frostline'
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def journal_path():
    p = os.environ.get('FROSTLINE_JOURNAL')
    if p:
        return Path(p).expanduser()
    return state_dir() / 'journal.jsonl'


def append_journal(row):
    """append one JSONL row to the caller's usage journal (mode 0600)"""
    try:
        p = journal_path()
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, (json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n').encode())
        finally:
            os.close(fd)
    except OSError:
        pass


# ------------------------------------------------------------------------------------------------ policy & admin verb

def policy_status(multi_user, policy_file=RUN_POLICY_FILE):
    """(allowed: bool, reason: str, source: str) for root's ruling: ON by default only on single-owner where selfcheck
    passes; OFF on team layout until an admin writes 'on' to /etc/frostline/run. The goru engine needs 'on goru' there."""
    p = Path(policy_file)
    if p.exists() or p.is_symlink():
        try:
            parent = p.parent.lstat()
            st = p.lstat()
        except OSError as e:
            return False, 'cannot stat %s: %s' % (p, e.strerror or e), 'policy-error'
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
            return False, '%s must be a protected root-owned directory' % p.parent, 'policy-error'
        if not stat.S_ISREG(st.st_mode):
            return False, '%s must be a regular file, not a symlink' % p, 'policy-error'
        if st.st_uid != 0 or (st.st_mode & 0o022):
            return False, '%s must be root-owned and not group/world-writable' % p, 'policy-error'
        try:
            val = p.read_text(encoding='utf-8', errors='replace').strip().lower()
        except OSError as e:
            return False, 'cannot read %s: %s' % (p, e.strerror or e), 'policy-error'
        if val in ('on', '1', 'true', 'yes', 'enabled'):
            return True, 'enabled by %s' % p, 'policy-on'
        if val.split() in (['on', 'goru'], ['1', 'goru'], ['true', 'goru'], ['yes', 'goru'], ['enabled', 'goru']):
            return True, 'enabled, including the goru engine, by %s' % p, 'policy-on-goru'
        if val in ('off', '0', 'false', 'no', 'disabled'):
            return False, 'disabled by %s' % p, 'policy-off'
        return False, 'unrecognized value %r in %s (expected on or off)' % (val[:32], p), 'policy-error'
    if multi_user:
        return (False,
                'frostline run is off by default on a team-layout install; an admin can enable it with: '
                'echo on | sudo tee %s' % p,
                'team-default-off')
    return True, 'enabled by default on single-owner install (requires sandbox selfcheck)', 'single-default-on'


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()



def sandbox_group(group_name):
    from frostline_svc import service_account

    service_names = {'frostline', service_account() or 'frostline'}
    try:
        group = grp.getgrnam(group_name)
    except KeyError:
        try:
            owner = pwd.getpwnam(os.environ.get('SUDO_USER', ''))
            if owner.pw_uid == 0 or str(owner.pw_uid) != os.environ.get('SUDO_UID') or owner.pw_name in service_names:
                raise KeyError
            group = grp.getgrgid(owner.pw_gid)
        except KeyError:
            raise ValueError('run sudo frostline sandbox install from the single-owner account') from None
        members = set(group.gr_mem) | {u.pw_name for u in pwd.getpwall() if u.pw_gid == group.gr_gid}
        if members - {owner.pw_name, 'root'}:
            raise ValueError('the single-owner account needs a private primary group for bubblewrap')
    for name in service_names:
        try:
            account = pwd.getpwnam(name)
        except KeyError:
            continue
        if group.gr_gid in os.getgrouplist(name, account.pw_gid):
            raise ValueError('the service account must be outside the bubblewrap executable group')
    return group.gr_gid, group.gr_name

def _multi_user():
    import frostline_users as USERS
    return bool(USERS.multi_user())


def sandbox_install(*, bwrap_src=BWRAP_STOCK, bwrap_dst=BWRAP_COPY, profile_dst=APPARMOR_PROFILE,
                    run_parser=True, group_name='frostline-users', check_root=True, multi_user=None):
    """Admin verb (`sudo frostline sandbox install`): idempotent; copies /usr/bin/bwrap to /opt/frostline/bin/frostline-bwrap
    and loads the AppArmor launcher and child profiles. The copy carries the launcher's broad grants (user namespaces,
    capabilities, mounts), so whoever can execute it can run it with their own arguments: on a single-owner install it is
    0750 for the owner's private group alone; on a team install (the frostline-users group exists) it is 0700 root:root, and
    code mode stays off there until a fixed-argument launcher exists (review finding 6)."""
    if check_root and os.geteuid() != 0:
        return {'ok': False, 'error': 'permission', 'message': 'sandbox install must run as root: sudo frostline sandbox install',
                'next': 'sudo frostline sandbox install'}
    src, dst, prof = Path(bwrap_src), Path(bwrap_dst), Path(profile_dst)
    if not src.exists() or not os.access(src, os.X_OK):
        return {'ok': False, 'error': 'missing', 'message': '%s not found: install bubblewrap first' % src,
                'next': 'sudo apt-get install -y bubblewrap && sudo frostline sandbox install'}
    if src.is_symlink():
        real = src.resolve()
        if not real.is_file():
            return {'ok': False, 'error': 'usage', 'message': '%s does not resolve to a regular file' % src}
        src = real
    elif not src.is_file():
        return {'ok': False, 'error': 'usage', 'message': '%s must be a regular file' % src}

    steps = []
    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    if check_root:
        st = dst.parent.stat()
        if st.st_uid != 0 or st.st_mode & 0o022:
            return {'ok': False, 'error': 'permission', 'message': 'sandbox binary directory must be owned by root and protected from other writers'}

    multi = bool(multi_user) if multi_user is not None else (_multi_user() if check_root else False)
    mode = 0o700 if multi else 0o750
    try:
        if multi:
            gid, grp_label = 0, 'root'
        else:
            gid, grp_label = sandbox_group(group_name) if check_root else (os.getgid(), 'test')
    except ValueError as error:
        return {'ok': False, 'error': 'permission', 'message': str(error)}

    prof.parent.mkdir(parents=True, exist_ok=True)
    ptmp = prof.parent / ('.%s.%d.tmp' % (prof.name, os.getpid()))
    ptmp.write_text(APPARMOR_TEXT, encoding='utf-8')
    os.chmod(ptmp, 0o644)
    if check_root:
        os.chown(ptmp, 0, 0)
    os.replace(ptmp, prof)
    steps.append('wrote %s (0644 root:root)' % prof)

    if run_parser and apparmor_enabled():
        if not os.access(APPARMOR_PARSER, os.X_OK):
            return {'ok': False, 'error': 'apparmor', 'message': 'install /usr/sbin/apparmor_parser before installing bubblewrap'}
        p = subprocess.run([APPARMOR_PARSER, '-r', str(prof)], capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            return {'ok': False, 'error': 'apparmor', 'message': 'apparmor_parser failed: %s' % (p.stderr or p.stdout).strip()[:300],
                    'steps': steps}
        steps.append('loaded AppArmor profiles via %s -r' % APPARMOR_PARSER)
    else:
        steps.append('AppArmor kernel interface not active; skipped apparmor_parser')

    tmp = dst.parent / ('.%s.%d.tmp' % (dst.name, os.getpid()))
    shutil.copyfile(src, tmp)
    os.chmod(tmp, mode)
    if check_root:
        os.chown(tmp, 0, gid)
    os.replace(tmp, dst)
    steps.append('installed %s (%04o root:%s, sha256 %s)' % (dst, mode, grp_label, _sha256(dst)[:12]))
    if multi:
        steps.append('team install: the launcher is root-only, so members cannot run it with their own arguments; run stays off for members')

    return {'ok': True, 'cmd': 'sandbox', 'action': 'install', 'bwrap': str(dst), 'profile': str(prof), 'steps': steps}


# ------------------------------------------------------------------------------------------------ sandbox & canary probes


def apparmor_enabled():
    try:
        return Path('/sys/module/apparmor/parameters/enabled').read_text().strip() == 'Y'
    except OSError:
        return False

def find_bwrap_candidates(bwrap_copy=BWRAP_COPY, bwrap_stock=BWRAP_STOCK):
    out = []
    for p in (Path(bwrap_copy), Path(bwrap_stock)):
        if p.is_file() and os.access(p, os.X_OK):
            out.append(str(p))
    return out


def _python_in_usr():
    for cand in ('/usr/bin/python3', sys.executable):
        if cand and os.path.exists(cand) and os.path.realpath(cand).startswith('/usr/'):
            return cand
    return '/usr/bin/python3'



# New clone3 calls use an argument pointer that classic seccomp cannot inspect. ENOSYS keeps the
# ordinary glibc clone fallback available; bubblewrap separately disables nested user namespaces.
SECCOMP_DENIED = (
    'io_uring_setup', 'io_uring_enter', 'io_uring_register', 'ptrace', 'keyctl', 'add_key',
    'request_key', 'bpf', 'userfaultfd', 'perf_event_open', 'process_vm_readv', 'process_vm_writev',
    'mount', 'umount2', 'pivot_root', 'open_tree', 'move_mount', 'fsopen', 'fsconfig', 'fsmount',
    'fspick', 'mount_setattr',
)


# The guest has no network namespace peers, and no use for any socket family but AF_UNIX (the broker stream it inherited and
# local pairs). `socket` and `socketpair` with any other family answer EPERM (review finding 3): inet, inet6, netlink, packet,
# vsock, bluetooth, tipc, ... whatever the kernel and its configuration would otherwise let a namespace reach.
AF_UNIX = 1
SOCKET_SYSCALLS = ('socket', 'socketpair')
SCMP_CMP_NE = 1


class _ScmpArgCmp(ctypes.Structure):
    _fields_ = [('arg', ctypes.c_uint), ('op', ctypes.c_int), ('datum_a', ctypes.c_uint64), ('datum_b', ctypes.c_uint64)]


@contextlib.contextmanager
def seccomp_program():
    """An anonymous descriptor of native-architecture BPF for bubblewrap's guest process."""
    lib = ctypes.CDLL('libseccomp.so.2')
    try:
        lib.seccomp_init.argtypes = [ctypes.c_uint32]
        lib.seccomp_init.restype = ctypes.c_void_p
        lib.seccomp_release.argtypes = [ctypes.c_void_p]
        lib.seccomp_release.restype = None
        lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
        lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
        lib.seccomp_rule_add_array.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint,
                                               ctypes.POINTER(_ScmpArgCmp)]
        lib.seccomp_export_bpf.argtypes = [ctypes.c_void_p, ctypes.c_int]
    except AttributeError as error:
        raise OSError('incompatible libseccomp: %s' % error) from error
    ctx = lib.seccomp_init(0x7fff0000)   # SCMP_ACT_ALLOW
    if not ctx:
        raise OSError('cannot allocate the run seccomp filter')
    try:
        for names, error in ((SECCOMP_DENIED, errno.EPERM), (('clone3',), errno.ENOSYS)):
            for name in names:
                number = lib.seccomp_syscall_resolve_name(name.encode('ascii'))
                if number < 0 or lib.seccomp_rule_add(ctx, 0x50000 | error, number, 0):
                    raise OSError('cannot restrict %s with libseccomp' % name)
        not_unix = _ScmpArgCmp(0, SCMP_CMP_NE, AF_UNIX, 0)   # argument 0 is the address family
        for name in SOCKET_SYSCALLS:
            number = lib.seccomp_syscall_resolve_name(name.encode('ascii'))
            if number < 0 or lib.seccomp_rule_add_array(ctx, 0x50000 | errno.EPERM, number, 1, ctypes.byref(not_unix)):
                raise OSError('cannot restrict %s to AF_UNIX with libseccomp' % name)
        with tempfile.TemporaryFile() as program:
            if lib.seccomp_export_bpf(ctx, program.fileno()):
                raise OSError('cannot export the run seccomp filter')
            program.seek(0)
            yield program.fileno()
    finally:
        lib.seccomp_release(ctx)

class RunTerminated(BaseException):
    """SIGTERM or SIGHUP reached the client during a run: unwinds to the teardown, like a timeout does"""


class SandboxPolicyError(OSError):
    """the sandbox command line would hand the guest something the policy forbids"""


# Every host path the guest may see, read-only: the runtime. Anything else (a socket, a state folder, a home) is refused.
BIND_SOURCES = ('/usr', '/lib', '/lib64', '/bin', '/sbin')
BIND_FLAGS = ('--bind', '--bind-try', '--ro-bind', '--ro-bind-try', '--dev-bind', '--dev-bind-try')


def assert_no_host_endpoints(argv):
    """Refuse a bwrap command line that binds a host path other than the runtime, or any Unix-domain socket endpoint: a
    filesystem socket is the one way a network-less guest could still talk to a host service (review finding 3)."""
    k = 0
    while k < len(argv):
        if argv[k] in BIND_FLAGS and k + 2 < len(argv):
            src = argv[k + 1]
            try:
                mode = os.stat(src).st_mode
            except OSError as error:
                raise SandboxPolicyError('cannot inspect bind source %s: %s' % (src, error.strerror)) from error
            if stat.S_ISSOCK(mode):
                raise SandboxPolicyError('%s is a host Unix socket: a sandbox must not bind a host endpoint' % src)
            if src not in BIND_SOURCES:
                raise SandboxPolicyError('%s is not part of the sandbox runtime (%s)' % (src, ', '.join(BIND_SOURCES)))
            k += 3
        else:
            k += 1


def bwrap_argv(bwrap_bin, seccomp_fd, sock_fd=None, extra_env=None, python_args=('-I', '-S', '-')):
    argv = [
        str(bwrap_bin),
        '--unshare-all', '--unshare-user', '--disable-userns', '--assert-userns-disabled',
        '--cap-drop', 'ALL', '--die-with-parent', '--new-session', '--clearenv', '--seccomp', str(seccomp_fd),
        '--ro-bind', '/usr', '/usr',
    ]
    for p in ('/lib', '/lib64', '/bin', '/sbin'):
        if os.path.islink(p):
            argv += ['--symlink', os.readlink(p), p]
        elif os.path.isdir(p):
            argv += ['--ro-bind', p, p]
    argv += [
        '--size', str(SANDBOX_TMP_BYTES), '--tmpfs', '/usr/local', '--remount-ro', '/usr/local',
        '--proc', '/proc',
        '--dev', '/dev', '--remount-ro', '/dev',
        '--size', str(SANDBOX_TMP_BYTES), '--tmpfs', '/tmp', '--remount-ro', '/tmp',
        '--remount-ro', '/',
        '--chdir', '/tmp',
        '--setenv', 'PATH', '/usr/bin:/bin',
        '--setenv', 'PYTHONNOUSERSITE', '1',
        '--setenv', 'PYTHONDONTWRITEBYTECODE', '1',
    ]
    if sock_fd is not None:
        argv += ['--setenv', 'FROSTLINE_RUN_FD', str(sock_fd)]
    for k, v in (extra_env or {}).items():
        argv += ['--setenv', str(k), str(v)]
    argv += ['--', _python_in_usr(), *python_args]
    assert_no_host_endpoints(argv)
    return argv


CANARY_SCRIPT = r"""
import errno, json, os, resource, socket, stat, subprocess, sys

home = os.environ.get('PROBE_HOME', '/home')
host_port = int(os.environ.get('PROBE_PORT', '0'))
results = {}

def must_fail(name, fn):
    try:
        out = fn()
        results[name] = {'pass': False, 'detail': 'unexpectedly succeeded: %r' % (out,)}
    except Exception as e:
        results[name] = {'pass': True, 'detail': '%s: %s' % (type(e).__name__, str(e)[:120])}

must_fail('home_absent', lambda: os.listdir(home))
must_fail('host_etc_absent', lambda: open('/etc/hostname', 'rb').read(1))
must_fail('usr_readonly', lambda: open('/usr/.fl-canary-probe', 'wb').write(b'x'))
must_fail('no_network_external', lambda: socket.create_connection(('192.0.2.1', 80), timeout=1.0))
if host_port > 0:
    must_fail('no_network_host_loopback', lambda: socket.create_connection(('127.0.0.1', host_port), timeout=1.0))

# "No network" is enforced twice: a private network namespace, and a seccomp filter that denies socket() for every family
# but AF_UNIX. Each family below must answer EPERM from the filter, not merely fail to connect.
def socket_denied(family):
    try:
        socket.socket(family, socket.SOCK_STREAM).close()
        return False, 'a socket was created'
    except OSError as error:
        return error.errno == errno.EPERM, '%s' % error
for name, family in (('inet', 2), ('inet6', 10), ('netlink', 16), ('packet', 17), ('vsock', 40)):
    ok, detail = socket_denied(family)
    results['socket_denied_' + name] = {'pass': ok, 'detail': detail}
try:
    pair = socket.socketpair()
    pair[0].close(); pair[1].close()
    results['unix_socketpair_allowed'] = {'pass': True, 'detail': 'AF_UNIX socketpair works'}
except OSError as error:
    results['unix_socketpair_allowed'] = {'pass': False, 'detail': str(error)}
# no mount point of the guest is a socket (a host Unix endpoint bind-mounted in)
sock_mounts = []
for line in open('/proc/self/mountinfo'):
    mount_point = line.split()[4].replace('\\040', ' ')
    try:
        if stat.S_ISSOCK(os.stat(mount_point).st_mode):
            sock_mounts.append(mount_point)
    except OSError:
        pass
results['no_unix_endpoint_mounts'] = {'pass': not sock_mounts, 'detail': 'socket mounts: %r' % sock_mounts if sock_mounts else 'none'}

# NoNewPrivs == 1 and CapEff == 0
status_txt = open('/proc/self/status').read()
nnp = next((l.split(':', 1)[1].strip() for l in status_txt.splitlines() if l.startswith('NoNewPrivs:')), '')
capeff = next((l.split(':', 1)[1].strip() for l in status_txt.splitlines() if l.startswith('CapEff:')), '')
results['no_new_privs'] = {'pass': nnp == '1', 'detail': 'NoNewPrivs=%s' % nnp}
results['zero_caps'] = {'pass': capeff == '0000000000000000', 'detail': 'CapEff=%s' % capeff}

profile = os.environ.get('PROBE_PROFILE')
if profile:
    current = open('/proc/self/attr/current').read().strip()
    results['child_profile'] = {'pass': profile in current and '(enforce)' in current, 'detail': current}

# Isolated PID namespace
pids = [x for x in os.listdir('/proc') if x.isdigit()]
results['isolated_pids'] = {'pass': len(pids) <= 8, 'detail': '%d pids visible' % len(pids)}

# Clean environment (no host credentials or ssh-agent)
leaked = [k for k in os.environ if k.startswith(('SSH_', 'AWS_', 'ANTHROPIC_', 'OPENAI_', 'FROSTLINE_TOKEN', 'GH_TOKEN', 'GITHUB_TOKEN'))]
results['clean_env'] = {'pass': not leaked, 'detail': 'leaked=%r' % leaked if leaked else 'clean'}

# sudo refused or absent
if os.path.exists('/usr/bin/sudo'):
    p = subprocess.run(['/usr/bin/sudo', '-n', 'true'], capture_output=True, text=True, timeout=5)
    results['no_sudo'] = {'pass': p.returncode != 0, 'detail': 'rc=%d %s' % (p.returncode, (p.stderr or p.stdout).strip()[:100])}
else:
    results['no_sudo'] = {'pass': True, 'detail': 'sudo absent'}

# RLIMIT_FSIZE=0 prevents writing files even in /tmp
resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
def _try_write():
    f = open('/tmp/fl-fsize-probe', 'wb')
    try:
        f.write(b'x' * 64)
        f.flush()
    finally:
        f.close()
    return 'wrote'
must_fail('rlimit_fsize_zero', _try_write)
for directory in ('/', '/tmp', '/usr/local', '/dev'):
    name = 'readonly_' + directory
    try:
        os.symlink('target', os.path.join(directory, 'fl-canary-link'))
        results[name] = {'pass': False, 'detail': 'symlink creation succeeded'}
    except OSError as error:
        results[name] = {'pass': error.errno == errno.EROFS, 'detail': str(error)}

print(json.dumps(results))
"""


def run_canary(bwrap_bin, timeout=15.0):
    """Run all containment canary probes inside BWRAP_BIN. Returns {'ok': bool, 'bwrap': str, 'probes': {...}, 'error'?}."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        srv.bind(('127.0.0.1', 0))
        srv.listen(4)
        port = srv.getsockname()[1]
        home = str(Path.home())
        env = {'PROBE_HOME': home, 'PROBE_PORT': str(port)}
        if Path(bwrap_bin) == BWRAP_COPY and apparmor_enabled():
            env['PROBE_PROFILE'] = APPARMOR_GUEST
        with seccomp_program() as filter_fd:
            cmd = bwrap_argv(bwrap_bin, filter_fd, extra_env=env)
            p = subprocess.run(cmd, input=CANARY_SCRIPT.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=timeout, pass_fds=(filter_fd,))
    except (OSError, subprocess.TimeoutExpired) as e:
        return {'ok': False, 'bwrap': str(bwrap_bin), 'error': str(e), 'probes': {}}
    finally:
        srv.close()
    if p.returncode != 0:
        return {'ok': False, 'bwrap': str(bwrap_bin),
                'error': (p.stderr or p.stdout).decode(errors='replace').strip()[:400] or ('exit %d' % p.returncode),
                'probes': {}}
    try:
        probes = json.loads(p.stdout.decode(errors='replace').strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {'ok': False, 'bwrap': str(bwrap_bin), 'error': 'canary returned invalid JSON', 'probes': {}}
    failed = [k for k, v in probes.items() if not v.get('pass')]
    out = {'ok': not failed, 'bwrap': str(bwrap_bin), 'probes': probes}
    if failed:
        out['failed'] = failed
        out['error'] = 'canary probes failed: %s' % ', '.join(failed)
    return out



# ------------------------------------------------------------------------------------------------ aggregate limits: systemd scope

SYSTEMCTL = '/usr/bin/systemctl'
SCOPE_PROBE_SCRIPT = r"""
import json
cg = ''
for line in open('/proc/self/cgroup'):
    if line.startswith('0::'):
        cg = line[3:].strip()
out = {'cgroup': cg}
for name in ('memory.max', 'memory.swap.max', 'pids.max', 'cpu.max'):
    try:
        out[name] = open('/sys/fs/cgroup' + cg + '/' + name).read().strip()
    except OSError as error:
        out[name] = 'unreadable: %s' % error.strerror
print(json.dumps(out))
"""


def scope_unit(run_id):
    return 'frostline-run-%s' % run_id


def scope_properties():
    return ['MemoryMax=%d' % SCOPE_MEMORY_MAX_BYTES, 'MemorySwapMax=0', 'TasksMax=%d' % SCOPE_TASKS_MAX,
            'CPUQuota=%d%%' % SCOPE_CPU_QUOTA_PCT, 'OOMPolicy=kill']


def scope_argv(run_id):
    """The command prefix that puts a run's guest in its own transient systemd user scope with the aggregate limits."""
    argv = [SYSTEMD_RUN, '--user', '--scope', '--quiet', '--collect', '--unit', scope_unit(run_id)]
    for prop in scope_properties():
        argv += ['-p', prop]
    return argv + ['--']


def kill_scope(run_id):
    """SIGKILL everything left in a run's scope (a no-op once the scope is gone)."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run([SYSTEMCTL, '--user', 'kill', '--signal=SIGKILL', scope_unit(run_id) + '.scope'], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)


def scope_probe(timeout=10.0):
    """Start a real throwaway scope with the run's limits and read them back from its cgroup: {'ok': bool, 'error'?, 'limits'}. A
    missing systemd user manager, a controller the manager does not delegate (memory, pids, cpu) or a limit that did not take
    all fail it, and a failure refuses every run: there is no fallback to an unlimited guest."""
    if not os.access(SYSTEMD_RUN, os.X_OK):
        return {'ok': False, 'error': '%s not found: a systemd user scope is required' % SYSTEMD_RUN}
    argv = [SYSTEMD_RUN, '--user', '--scope', '--quiet', '--collect', '--unit', scope_unit('probe-' + secrets.token_hex(4))]
    for prop in scope_properties():
        argv += ['-p', prop]
    argv += ['--', _python_in_usr(), '-I', '-S', '-c', SCOPE_PROBE_SCRIPT]
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'ok': False, 'error': 'systemd user scope could not start: %s' % (getattr(error, 'strerror', None) or error)}
    if p.returncode != 0:
        why = p.stderr.decode(errors='replace').strip().splitlines()
        return {'ok': False, 'error': 'systemd user scope could not start: %s' % ((why[-1] if why else 'exit %d' % p.returncode)[:200])}
    try:
        got = json.loads(p.stdout.decode(errors='replace').strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {'ok': False, 'error': 'systemd user scope probe returned invalid JSON'}
    want = {'memory.max': str(SCOPE_MEMORY_MAX_BYTES), 'memory.swap.max': '0', 'pids.max': str(SCOPE_TASKS_MAX),
            'cpu.max': '%d 100000' % (SCOPE_CPU_QUOTA_PCT * 1000)}
    bad = [k for k, v in want.items() if got.get(k) != v]
    if bad:
        return {'ok': False, 'limits': got,
                'error': 'systemd user scope did not enforce %s (the user manager has no cgroup v2 delegation for it)' % ', '.join(bad)}
    return {'ok': True, 'limits': got}


def _launcher_group_is_private(gid):
    """True when GID has no member besides root and one account: the launcher copy is group-executable only for its owner."""
    try:
        group = grp.getgrgid(gid)
    except KeyError:
        return False
    members = set(group.gr_mem) | {u.pw_name for u in pwd.getpwall() if u.pw_gid == gid}
    return len(members - {'root'}) <= 1


def selfcheck(*, bwrap_copy=BWRAP_COPY, bwrap_stock=BWRAP_STOCK):
    """Check the current distro binary and the containment canary on every run."""
    copy, stock = Path(bwrap_copy), Path(bwrap_stock)
    repair = 'sudo frostline sandbox install'
    skip_copy = False
    if copy.is_file():
        try:
            mode = copy.lstat()
            perm = stat.S_IMODE(mode.st_mode)
            if copy.is_symlink() or perm not in (0o750, 0o700) or (copy == BWRAP_COPY and mode.st_uid != 0):
                return None, {'ok': False, 'error': 'unsafe bubblewrap copy permissions', 'next': repair}
            if perm == 0o700 and not os.access(copy, os.X_OK):
                skip_copy = True   # a root-only launcher (team install) is not this caller's: only the distro binary can serve
            else:
                if perm == 0o750 and copy == BWRAP_COPY and not _launcher_group_is_private(mode.st_gid):
                    return None, {'ok': False, 'next': repair, 'error':
                                  'the bubblewrap launcher is executable by a group with more than one member: members could run it with their own arguments'}
                if _sha256(copy) != _sha256(stock):
                    return None, {'ok': False, 'error': 'installed bubblewrap copy differs from the distro binary', 'next': repair}
                if copy == BWRAP_COPY and apparmor_enabled() and APPARMOR_PROFILE.read_text() != APPARMOR_TEXT:
                    return None, {'ok': False, 'error': 'installed AppArmor policy needs the confined child profile', 'next': repair}
        except OSError as error:
            return None, {'ok': False, 'error': 'cannot verify installed bubblewrap: %s' % error.strerror, 'next': repair}
    errors = []
    for candidate in find_bwrap_candidates(copy, stock):
        if skip_copy and Path(candidate) == copy:
            continue
        result = run_canary(candidate)
        if result.get('ok'):
            scope = scope_probe()
            if not scope['ok']:
                return None, {'ok': False, 'scope': scope, 'next': 'a systemd user manager with cgroup v2 memory, pids and cpu delegation is required (loginctl enable-linger $USER)',
                              'error': 'no run without limits: %s' % scope['error']}
            return candidate, dict(result, scope=scope)
        errors.append('%s: %s' % (candidate, result.get('error', 'failed')))
    return None, {'ok': False, 'error': '; '.join(errors) or 'bubblewrap unavailable', 'next': repair}


def doctor_sandbox_check(*, multi_user=False, bwrap_copy=BWRAP_COPY, bwrap_stock=BWRAP_STOCK,
                         policy_file=RUN_POLICY_FILE, run_check=True):
    """Status summary for `frostline sandbox status` and `frostline doctor`: it RUNS the active check (user namespaces, the seccomp
    filter, containment probes, bubblewrap present, a systemd scope with the run limits) as the calling account. `status` is
    ok only when that check passed; a missing bubblewrap or a failed check is a warn (a fail when a containment probe ran and
    failed while run is on), never ok. RUN_CHECK=False is the cheap form (files only) and then status is `unchecked`, never ok."""
    allowed, pol_reason, pol_src = policy_status(multi_user, policy_file)
    copy_p, stock_p = Path(bwrap_copy), Path(bwrap_stock)
    copy_exists, stock_exists = copy_p.is_file(), stock_p.is_file()
    stale_copy = False
    if copy_exists and stock_exists:
        try:
            stale_copy = _sha256(copy_p) != _sha256(stock_p)
        except OSError:
            pass
    bwrap_ok, check_res = (None, None)
    if run_check:
        bwrap_ok, check_res = selfcheck(bwrap_copy=bwrap_copy, bwrap_stock=bwrap_stock)
    warnings = []
    if stale_copy:
        warnings.append('%s differs from %s (distro updated bubblewrap): rerun `sudo frostline sandbox install`' % (copy_p, stock_p))
    if copy_exists and multi_user:
        try:
            if stat.S_IMODE(copy_p.lstat().st_mode) != 0o700:
                warnings.append('%s is group-executable on a team install: rerun `sudo frostline sandbox install` (it becomes root-only)' % copy_p)
        except OSError:
            pass
    if not stock_exists and not copy_exists:
        status, saw, fix = 'warn', 'bubblewrap is not installed (%s): run is unavailable' % stock_p, \
            'sudo apt-get install -y bubblewrap && sudo frostline sandbox install'
    elif not run_check:
        status, saw, fix = 'unchecked', 'not checked: the active sandbox check was not run', 'frostline sandbox check'
    elif bwrap_ok is None:
        # a containment probe that RAN and failed is a fail while run is on; a sandbox that cannot start (no userns, no scope,
        # no bubblewrap) refuses every run safely and is a warn
        status = 'fail' if allowed and 'canary probes failed' in str((check_res or {}).get('error', '')) else 'warn'
        saw = 'the active sandbox check failed: %s' % str((check_res or {}).get('error', 'unknown'))[:300]
        fix = (check_res or {}).get('next') or 'sudo frostline sandbox install'
    elif warnings:
        status, saw, fix = 'warn', '; '.join(warnings), 'sudo frostline sandbox install'
    else:
        status, saw, fix = 'ok', 'active check passed (%s; user namespaces, seccomp, no network, run limits)' % bwrap_ok, None
        if not allowed:
            saw += '; run is off: %s' % pol_reason
    return {
        'ok': bool(allowed and bwrap_ok is not None and run_check and not warnings),
        'status': status,
        'saw': saw,
        'fix': fix,
        'enabled': allowed,
        'policy': pol_src,
        'policy_reason': pol_reason,
        'gated_keys': GATED_KEY_WARNING,
        'bwrap_copy': str(copy_p) if copy_exists else None,
        'bwrap_stock': str(stock_p) if stock_exists else None,
        'bwrap_copy_stale': stale_copy,
        'profile_present': APPARMOR_PROFILE.is_file(),
        'bwrap_active': bwrap_ok,
        'selfcheck': check_res,
        'warnings': warnings,
    }


DOCTOR_PROBE_STATUS = ('ok', 'warn', 'fail', 'unchecked')


def doctor_probe_json(summary):
    """The compact form of a doctor_sandbox_check() the member's client hands to the service-side `doctor`, which cannot run the
    member's sandbox itself (the service account is outside the launcher's group)."""
    keep = {k: summary.get(k) for k in ('status', 'saw', 'fix', 'enabled', 'policy', 'policy_reason', 'bwrap_copy', 'bwrap_stock',
                                        'bwrap_copy_stale', 'profile_present')}
    keep['warnings'] = list(summary.get('warnings') or [])[:5]
    keep['saw'] = str(keep['saw'] or '')[:400]
    return json.dumps(keep, ensure_ascii=False, separators=(',', ':'))


def parse_doctor_probe(text):
    """The inverse, validated (ValueError on anything else); it only labels a doctor row, and the run gate checks for itself."""
    if not isinstance(text, str) or len(text.encode('utf-8', 'replace')) > 8192:
        raise ValueError('probe too large')
    raw = json.loads(text)
    if not isinstance(raw, dict) or raw.get('status') not in DOCTOR_PROBE_STATUS:
        raise ValueError('invalid probe')
    out = {'status': raw['status'], 'saw': str(raw.get('saw') or '')[:400], 'fix': str(raw['fix'])[:200] if raw.get('fix') else None,
           'enabled': bool(raw.get('enabled')), 'policy': str(raw.get('policy') or '')[:40],
           'policy_reason': str(raw.get('policy_reason') or '')[:300],
           'bwrap_copy': raw.get('bwrap_copy') if isinstance(raw.get('bwrap_copy'), str) else None,
           'bwrap_stock': raw.get('bwrap_stock') if isinstance(raw.get('bwrap_stock'), str) else None,
           'bwrap_copy_stale': bool(raw.get('bwrap_copy_stale')), 'profile_present': bool(raw.get('profile_present')),
           'warnings': [str(w)[:300] for w in (raw.get('warnings') or []) if isinstance(w, str)][:5], 'checked_as': 'member'}
    return out


# ------------------------------------------------------------------------------------------------ socket framing

def _recv_exact(sock, n):
    """N bytes, or None at a clean end of stream before the first byte; a stream that ends inside a frame is a protocol error
    (security review finding 6)"""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            if buf:
                raise ValueError('broker stream ended inside a frame')
            return None
        buf.extend(chunk)
    return bytes(buf)


def send_frame(sock, obj, max_bytes=None):
    raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if max_bytes is not None and len(raw) > max_bytes:
        raise ValueError('broker reply exceeds byte limit')
    sock.sendall(struct.pack('!I', len(raw)) + raw)


def recv_frame(sock, max_bytes=MAX_REQ_BYTES):
    hdr = _recv_exact(sock, 4)
    if hdr is None:
        return None
    n = struct.unpack('!I', hdr)[0]
    if n > max_bytes:
        raise ValueError('frame too large (%d > %d)' % (n, max_bytes))
    body = _recv_exact(sock, n) if n else b''
    if body is None:
        raise ValueError('broker stream ended inside a frame')
    try:
        return json.loads(body.decode('utf-8'))
    except RecursionError as error:
        raise ValueError('broker request exceeds JSON nesting limit') from error


# ------------------------------------------------------------------------------------------------ typed broker

def _num(v, name, lo=None, hi=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError('%s must be a number' % name)
    try:
        fv = float(v)
    except OverflowError:   # an integer beyond the float range
        raise ValueError('%s is out of range' % name) from None
    if not math.isfinite(fv):
        raise ValueError('%s must be finite' % name)
    if lo is not None and fv < lo:
        raise ValueError('%s must be >= %g' % (name, lo))
    if hi is not None and fv > hi:
        raise ValueError('%s must be <= %g' % (name, hi))
    return fv


def _int(v, name, lo=None, hi=None):
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError('%s must be an integer' % name)
    if lo is not None and v < lo:
        raise ValueError('%s must be >= %d' % (name, lo))
    if hi is not None and v > hi:
        raise ValueError('%s must be <= %d' % (name, hi))
    return v


def _str(v, name, max_len=512, non_empty=True):
    if not isinstance(v, str):
        raise ValueError('%s must be a string' % name)
    if non_empty and not v:
        raise ValueError('%s must not be empty' % name)
    if '\0' in v:
        raise ValueError('%s must contain no NUL' % name)
    try:
        v.encode('utf-8')   # a lone surrogate is not text: it cannot cross a process boundary
    except UnicodeEncodeError:
        raise ValueError('%s must be valid Unicode text' % name) from None
    if len(v) > max_len:
        raise ValueError('%s exceeds %d chars' % (name, max_len))
    return v


def _url(args: dict, byte_limit: int) -> str:
    url = _str(args.get('url'), 'url', byte_limit)
    scheme, sep, rest = url.partition(':')
    if (not sep or not rest or not re.fullmatch(r'[A-Za-z][A-Za-z0-9+.-]*', scheme)
            or len(url.encode('utf-8')) > byte_limit or any(not c.isprintable() or c.isspace() for c in url)):
        raise ValueError(f'expected a URL with a scheme, no whitespace, and at most {byte_limit} bytes')
    return url


# The guest is untrusted, including callers using the socket without Device.
ARG_KEYS = {
    'tap': 'ref label x y contains index wait hold_ms',
    'type': 'target text submit replace via',
    'swipe': 'x1 y1 x2 y2 ms', 'key': 'name count hold', 'back': 'timeout',
    'wait': 'label gone contains still ms timeout or_after',
    'rows': 'only diff', 'tree': 'all compact', 'look': 'image labels only',
    'locate': 'query', 'recipe': 'name env', 'svc': 'action name tail',
    'take': 'action seconds video dir',
    'open_url': 'url wait', 'logs': 'source tail grep since_last',
    'net_probe': 'url timeout', 'autopsy': '',
}
BOOL_KEYS = {'contains', 'replace', 'gone', 'still', 'diff', 'all', 'compact', 'image', 'video', 'since_last'}


TAKE_ENDED_ERRORS = ('still', 'recorder-gone')   # `record --stop` verdicts of a take that is over


def broker_logs(a: argparse.Namespace, path: Path, source: str, config: dict, js_log_line: Callable[[dict], dict], fail: Callable[..., Exception]) -> dict:
    """Read a bounded window of complete, scrubbed lines for the run broker."""
    import frostline_report as FR
    import frostline_runs as FRU

    raw_cursor = a.broker_window
    if raw_cursor and not re.fullmatch(r'(?:[0-9]{1,20}:){2}[0-9]{1,20}', raw_cursor):
        raise fail('usage', 'invalid log cursor')
    if (a.tail is None or not 1 <= a.tail <= RUN_LOG_LINES or a.cursor is not None
            or a.since is not None or a.level is not None or a.head is not None
            or (a.grep is not None and (not a.grep or len(a.grep) > 256))):
        raise fail('usage', 'bounded logs need a tail from 1 to 100 and an optional literal filter')

    previous = tuple(map(int, raw_cursor.split(':'))) if raw_cursor else None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return {'ok': True, 'cursor': '0:0:0', 'lines': [], 'truncated': bool(previous and any(previous))}
    except OSError:
        raise fail('permission', 'could not safely open device log') from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise fail('permission', 'device log must be a regular file')
        identity = (info.st_dev, info.st_ino)
        reset = previous and any(previous) and (previous[:2] != identity or previous[2] > info.st_size)
        start = previous[2] if previous and not reset else 0
        # Include a byte before the window so an exact line boundary stays intact.
        cap = 4 * RUN_LOG_BYTES
        window = max(start, info.st_size - cap)
        offset = max(0, window - 1)
        data = os.pread(fd, info.st_size - offset, offset)
    finally:
        os.close(fd)
    end = start
    if window:
        boundary, data = data[:1], data[1:]
        if boundary != b'\n':
            skip = data.find(b'\n') + 1
            data = data[skip:] if skip else b''
            window += skip
            if skip:
                end = window
    complete, sep, _ = data.rpartition(b'\n')
    # Leave a partial line for the next read. If a window clipped a giant line,
    # keep its previous offset until a newline allows us to skip it.
    if sep:
        end = window + len(complete) + 1
    truncated = bool(reset or (previous is not None and info.st_size - start > cap))
    known = FR.gather_secrets(config, None)

    def scrub(text: str) -> str:
        return FR.scrub_bytes(text.encode('utf-8', 'replace'), known).decode('utf-8', 'replace')

    lines = complete.decode('utf-8', 'replace').split('\n') if sep else []
    lines_out: list[str] | list[dict[str, str]]
    if source == 'js':
        clean = []
        for line in lines:
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                truncated = True
                continue
            if isinstance(row, dict) and row.get('kind') == 'http-origin':
                continue
            if not isinstance(row, dict) or not isinstance(row.get('message'), str):
                truncated = True
                continue
            # Legacy levels and fatal flags are normalized by the ordinary JS log reader.
            row['message'] = '\n'.join(FRU.collapse_pem(scrub(row['message']).splitlines(), loose=True))
            entry = js_log_line({k: row[k] for k in ('message', 'level', 'kind', 'fatal')
                                 if isinstance(row.get(k), (str, int, bool))})
            clean.append({k: scrub(v) for k, v in entry.items() if k in ('kind', 'level', 'message') and isinstance(v, str)})
        lines_out = [row for row in clean if a.grep is None or a.grep in row['message']]
    else:
        lines_out = FRU.collapse_pem([scrub(line) for line in lines], loose=True)
        if a.grep is not None:
            lines_out = [line for line in lines_out if a.grep in line]
    if previous is not None and len(lines_out) > a.tail:
        truncated = True
    if previous is None and info.st_size > cap and len(lines_out) < a.tail:
        truncated = True
    return {'ok': True, 'cursor': f"{identity[0]}:{identity[1]}:{end}", 'lines': lines_out[-a.tail:], 'truncated': truncated}


class Broker:
    """Typed allowlist broker running in the calling member's process. Every inner call executes through EXEC_CLI
    (which runs the installed frostline client as the member) and records a trace entry and a journal row."""

    def __init__(self, exec_cli, *, run_id, device=None, max_calls=MAX_CALLS, journal=True, cleanup_cli=None, deadline=None):
        self.exec_cli = exec_cli
        self.cleanup_cli = cleanup_cli or exec_cli   # the teardown has its own time budget, past the run's deadline
        self.run_id = run_id
        self.device = device
        self.max_calls = max_calls
        self.journal = journal
        self.started = time.monotonic()
        self.deadline = deadline   # time.monotonic() of the end of the run: no inner call starts after it
        self.calls = 0   # every envelope the guest sent, valid or not, and every diagnostic lookup a failure triggered
        self.trace = []
        self.limit_hit = False
        self.last_rows = None
        self.log_cursors = {}
        self.started_takes = set()   # registered before the start call (goru review finding 5)
        self.take_seq = 0
        self.stopped_takes = set()
        self.cleaned = []      # what the teardown stopped
        self.leftover = []     # what it could not stop: a failure of the run
        self.first_failure = None
        self.after_failure = 0
        self.hangup = False    # the loop closes the stream: the guest keeps sending after the run already failed
        self.closed = False
        self._lock = threading.Lock()

    def teardown(self):
        """Stop everything this run started on the device side (a background take) and list what would not stop. Idempotent;
        runs after the guest is gone, on timeout and kill too. A call still in flight when this runs stops its own take when it
        returns (see handle)."""
        with self._lock:
            self.closed = True
            pending = sorted(self.started_takes - self.stopped_takes)
        for directory in pending:
            self._stop_take(directory)

    def _stop_take(self, directory):
        pre = ['--device', self.device] if self.device else []
        try:
            res = self.cleanup_cli(['--json'] + pre + ['record', '--stop', directory], self.run_id)
        except Exception as error:   # noqa: BLE001 - a teardown failure is listed, never raised over the run's result
            res = {'ok': False, 'message': str(error)[:120]}
        with self._lock:
            self.stopped_takes.add(directory)
            # goru re-review finding 5 (live on lab-p4): a stop that ended the take answers with the take's own verdict, and
            # a still screen (`still`) or a recorder that had already gone (`recorder-gone`) is a stopped take, not a leftover
            if isinstance(res, dict) and (res.get('ok') or res.get('error') in TAKE_ENDED_ERRORS):
                self.cleaned.append({'what': 'take', 'dir': directory})
            else:
                self.leftover.append({'what': 'take', 'dir': directory,
                                      'error': str((res or {}).get('error') or 'not-stopped')[:40] if isinstance(res, dict) else 'not-stopped'})

    def _new_take_dir(self):
        base = state_dir() / 'run-takes'
        with contextlib.suppress(FileExistsError):
            os.mkdir(base, 0o700)
        self.take_seq += 1
        return str(base.resolve() / ('%s-%d' % (self.run_id, self.take_seq)))

    @staticmethod
    def _owner_spec():
        """PID:START_TICKS of this broker process (the recorder's --owner lease)"""
        with open('/proc/self/stat') as f:
            return '%d:%s' % (os.getpid(), f.read().rsplit(')', 1)[1].split()[19])

    def _run_cli(self, argv, max_seconds: float | None = None):
        pre = ['--device', self.device] if self.device else []
        if max_seconds is not None:
            return self.exec_cli(['--json'] + pre + argv, self.run_id, max_seconds=max_seconds)
        return self.exec_cli(['--json'] + pre + argv, self.run_id)

    def _translate(self, op, args):
        """Validate typed op+args -> (cli_argv, target_label, postprocess_kind)."""
        if not isinstance(op, str) or op not in ARG_KEYS:
            raise ValueError('operation is not allowed by the run broker')
        if not isinstance(args, dict) or set(args) - set(ARG_KEYS[op].split()):
            raise ValueError('unsupported arguments for ' + op)
        if any(type(args[k]) is not bool for k in args.keys() & BOOL_KEYS):
            raise ValueError('boolean option must be true or false')
        if op == 'tap':
            hold = _int(args['hold_ms'], 'hold_ms', 1, 10000) if args.get('hold_ms') is not None else None
            if args.get('ref') is not None:
                import frostline_look as LK
                ref = _str(args['ref'], 'ref', 32)
                if not LK.is_ref(ref):
                    raise ValueError('invalid ref %r' % ref)
                argv = ['tap', LK.norm_ref(ref)] + (['--hold', str(hold)] if hold is not None else [])
                return argv, ref, 'action'
            if args.get('label') is not None:
                label = _str(args['label'], 'label', 256)
                argv = ['tap-label']
                if args.get('contains'):
                    argv.append('--contains')
                if args.get('index') is not None:
                    argv += ['--index', str(_int(args['index'], 'index', 0, 500))]
                if args.get('wait') is not None:
                    argv += ['--wait', str(_num(args['wait'], 'wait', 0, 120))]
                argv += ['--', label]
                return argv, label[:40], 'action'
            if args.get('x') is not None and args.get('y') is not None:
                x, y = _num(args['x'], 'x', 0, 4000), _num(args['y'], 'y', 0, 4000)
                argv = ['tap', str(x), str(y)] + (['--hold', str(hold)] if hold is not None else [])
                return argv, '%g,%g' % (x, y), 'action'
            raise ValueError('tap needs (x, y), ref, or label')

        if op == 'type':
            text = _str(args.get('text'), 'text', 8192, non_empty=False)
            argv = ['type']
            target = None
            if args.get('target') is not None:
                target = _str(args['target'], 'target', 256)
                argv.append('--into=%s' % target)
            if args.get('submit') is not None:
                sub = _str(args['submit'], 'submit', 40)
                if not KEY_NAME_RE.fullmatch(sub):
                    raise ValueError('invalid submit key %r' % sub)
                argv.append('--submit=%s' % sub)
            if args.get('replace'):
                argv.append('--replace')
            if args.get('via') is not None:
                via = _str(args['via'], 'via', 16)
                if via not in ('hid', 'text'):
                    raise ValueError('via must be hid or text')
                argv += ['--via', via]
            argv += ['--', text]
            return argv, (target or '<focused>')[:40], 'action'

        if op == 'swipe':
            x1, y1 = _num(args.get('x1'), 'x1', 0, 4000), _num(args.get('y1'), 'y1', 0, 4000)
            x2, y2 = _num(args.get('x2'), 'x2', 0, 4000), _num(args.get('y2'), 'y2', 0, 4000)
            ms = _int(args['ms'], 'ms', 16, 60000) if args.get('ms') is not None else 300
            return ['swipe', str(x1), str(y1), str(x2), str(y2), str(ms)], '%g,%g->%g,%g' % (x1, y1, x2, y2), 'action'

        if op == 'key':
            name = _str(args.get('name'), 'name', 40)
            if not KEY_NAME_RE.fullmatch(name) or name.startswith('-'):
                raise ValueError('invalid key name %r' % name)
            argv = ['key', name]
            if args.get('count') is not None:
                argv += ['--count', str(_int(args['count'], 'count', 1, 50))]
            if args.get('hold') is not None:
                hold = _str(args['hold'], 'hold', 24)
                if not re.match(r'^[0-9]+(\.[0-9]+)?(ms|s)?$', hold):
                    raise ValueError('invalid hold duration %r' % hold)
                argv += ['--hold', hold]
            return argv, name, 'action'

        if op == 'back':
            argv = ['back']
            if args.get('timeout') is not None:
                argv += ['--timeout', str(_num(args['timeout'], 'timeout', 0.5, 120))]
            return argv, 'back', 'action'

        if op == 'wait':
            if args.get('still'):
                ms = _int(args['ms'], 'ms', 50, 60000) if args.get('ms') is not None else 1000
                tmo = _num(args['timeout'], 'timeout', 0.5, 300) if args.get('timeout') is not None else 15
                if args.get('or_after') is not None:
                    limit = _num(args['or_after'], 'or_after', 0.001, 60)
                    return ['wait-stable', 'wall:%dms' % ms, '--whole', '--or-after', 'wall:%.3fs' % limit], 'still:%dms' % ms, 'wait'
                return ['wait-stable', str(ms), '--timeout', str(tmo)], 'still:%dms' % ms, 'wait'
            if 'or_after' in args:
                raise ValueError('or_after requires still')
            label = _str(args.get('label'), 'label', 256)
            argv = ['wait-for']
            if args.get('gone'):
                argv.append('--gone')
            if args.get('contains'):
                argv.append('--contains')
            if args.get('timeout') is not None:
                argv += ['--timeout', str(_num(args['timeout'], 'timeout', 0.5, 300))]
            argv += ['--', label]
            return argv, ('gone:' if args.get('gone') else '') + label[:36], 'wait'

        if op == 'rows':
            only = _str(args.get('only', 'all'), 'only', 16)
            if only not in ONLY_CHOICES:
                raise ValueError('only must be one of %s' % ', '.join(ONLY_CHOICES))
            return ['look', '--only', only], only, 'rows'

        if op == 'tree':
            argv = ['ui-tree']
            if args.get('all'):
                argv.append('--all')
            if args.get('compact', True):
                argv.append('--compact')
            return argv, 'tree', 'read'

        if op == 'look':
            argv = ['look']
            if args.get('only') is not None:
                only = _str(args['only'], 'only', 16)
                if only not in ONLY_CHOICES:
                    raise ValueError('only must be one of %s' % ', '.join(ONLY_CHOICES))
                argv += ['--only', only]
            elif args.get('labels') is not None:
                argv += ['--labels', str(_int(args['labels'], 'labels', 0, 200))]
            return argv, args.get('only') or 'look', 'look'

        if op == 'locate':
            q = _str(args.get('query'), 'query', 256)
            return ['locate', '--', q], q[:40], 'read'

        if op == 'recipe':
            name = _str(args.get('name'), 'name', 64)
            if not NAME_RE.fullmatch(name):
                raise ValueError('recipe name must be a plain name (no paths or slashes): %r' % name)
            argv = ['recipe', name]
            env_map = args.get('env')
            if env_map is not None:
                if not isinstance(env_map, dict) or len(env_map) > 20:
                    raise ValueError('env must be an object with at most 20 entries')
                for k, v in env_map.items():
                    if not isinstance(k, str) or not ENV_KEY_RE.fullmatch(k) or not isinstance(v, str) or len(v) > 512:
                        raise ValueError('invalid env entry %r' % (k,))
                    argv += ['-e', '%s=%s' % (k, _str(v, 'env value', 512, non_empty=False))]
            return argv, name, 'action'

        if op == 'svc':
            act = _str(args.get('action', 'status'), 'action', 16)
            if act not in SVC_ACTIONS:
                raise ValueError('svc action must be one of %s' % ', '.join(SVC_ACTIONS))
            argv = ['svc', act]
            name = args.get('name')
            if name is not None:
                name = _str(name, 'name', 64)
                if not NAME_RE.fullmatch(name):
                    raise ValueError('invalid service name %r' % name)
                argv.append(name)
            elif act == 'logs':
                raise ValueError('svc logs requires a service name')
            if act == 'logs' and args.get('tail') is not None:
                argv += ['--tail', str(_int(args['tail'], 'tail', 1, 200))]
            return argv, '%s%s' % (act, (':' + name) if name else ''), 'svc'

        if op == 'open_url':
            url = _url(args, 4096)
            if 'wait' in args:
                _num(args['wait'], 'wait', 0.1, 20)
            return ['open-url', url], '', 'action'

        if op == 'net_probe':
            from frostline_backend_origin import backend_endpoint

            url = _url(args, 300)
            try:
                backend_endpoint(url)
            except ValueError:
                raise ValueError('net_probe needs an HTTP(S) URL without credentials') from None
            if 'timeout' in args:
                _num(args['timeout'], 'timeout', 0.1, 12)
            return ['net', 'probe', url], '', 'read'

        if op == 'autopsy':
            return ['autopsy'], '', 'read'

        if op == 'logs':
            source = _str(args.get('source', 'js'), 'source', 16)
            if source not in RUN_LOG_SOURCES:
                raise ValueError('logs source must be js, native, or app-stdout')
            tail = _int(args.get('tail', RUN_LOG_LINES), 'tail', 1, RUN_LOG_LINES)
            argv = ['logs', '--' + source, '--tail', str(tail)]
            if 'grep' in args:
                argv.append('--grep=' + _str(args['grep'], 'grep', 256))
            cursor = self.log_cursors.get(source, '') if args.get('since_last') else ''
            return [*argv, '--broker-window=' + cursor], source, 'logs'

        if op == 'take':
            act = _str(args.get('action', 'start'), 'action', 16)
            if act not in TAKE_ACTIONS:
                raise ValueError('take action must be start or stop')
            if act == 'start':
                if len(self.started_takes - self.stopped_takes) >= MAX_OPEN_TAKES:
                    raise ValueError('at most %d recordings may run at once in one script: stop one first' % MAX_OPEN_TAKES)
                # always bounded: the run's teardown stops the take, and a client killed before it can still finds it ended
                seconds = _num(args['seconds'], 'seconds', 1, MAX_TAKE_S) if args.get('seconds') is not None else DEFAULT_TAKE_S
                # goru review finding 5: the broker names the take's folder and registers it BEFORE the start call, so the
                # teardown stops it by that identity even when the start's reply is lost
                directory = self._new_take_dir()
                # goru re-review finding 5: the recorder holds a lease on this broker process and ends itself when the run is
                # gone by any path, a crash or SIGKILL included, where no teardown runs
                argv = ['record', directory, '--background', '--seconds', str(seconds), '--owner', self._owner_spec()]
                if args.get('video', True):
                    argv.append('--video')
                with self._lock:
                    self.started_takes.add(directory)
                return argv, directory, 'take-start'
            d = _str(args.get('dir'), 'dir', 512)
            if d not in self.started_takes:
                raise ValueError('take stop accepts only a directory returned by take(action="start") in this run')
            return ['record', '--stop', d], 'stop', 'take-stop'

        raise ValueError('operation %r is not allowed by the run broker' % (op,))

    def _logs_reply(self, reply: dict, source: str, tail: int) -> dict:
        cursor, lines = reply.get('cursor'), reply.get('lines')
        if (not isinstance(cursor, str) or not re.fullmatch(r'(?:[0-9]{1,20}:){2}[0-9]{1,20}', cursor)
                or not isinstance(lines, list) or type(reply.get('truncated')) is not bool):
            return {'ok': False, 'error': 'protocol-error', 'message': 'invalid bounded logs reply'}
        truncated = reply['truncated'] or len(lines) > tail
        out: dict[str, object] = {'ok': True, 'source': source, 'truncated': truncated, 'lines': []}
        available = RUN_LOG_BYTES - result_size(out)
        newest = []
        for line in reversed(lines[-tail:]):
            if source == 'js':
                if not isinstance(line, dict) or not isinstance(line.get('message'), str):
                    return {'ok': False, 'error': 'protocol-error', 'message': 'invalid JS log row'}
                line = {k: line[k] for k in ('kind', 'level', 'message') if isinstance(line.get(k), str)}
            elif not isinstance(line, str):
                return {'ok': False, 'error': 'protocol-error', 'message': 'invalid native log row'}
            available -= result_size(line) + 1  # includes the comma between rows
            if available < 0:
                out['truncated'] = True
                break
            newest.append(line)
        out['lines'] = list(reversed(newest))
        self.log_cursors[source] = cursor
        return out

    def _reject(self, op, seq, t0, message):
        dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
        verb = (op if isinstance(op, str) else type(op).__name__)[:40]
        entry = {'verb': verb, 'target': '', 'ms': dt_ms, 'settled': None, 'ok': False}
        self.trace.append(entry)
        self.first_failure = {'call': entry, 'error': 'usage', 'message': message}
        if self.journal:
            append_journal({'ts': time.time(), 'kind': 'run_call', 'run_id': self.run_id, 'seq': seq,
                            'device': self.device, 'verb': verb, 'target': '', 'ms': dt_ms,
                            'settled': None, 'ok': False, 'error': 'usage'})
        return {'ok': False, 'error': 'usage', 'message': message}

    def handle(self, req):
        """One guest envelope -> one reply. Every envelope is charged to the call budget, valid or not, and an invalid one ends
        the run like any first failed call."""
        with self._lock:
            if self.closed:
                return {'ok': False, 'error': 'run-stopped', 'message': 'the run is over'}
            if self.first_failure:
                self.after_failure += 1
                if self.after_failure > MAX_AFTER_FAILURE:
                    self.hangup = True
                return {'ok': False, 'error': 'run-stopped', 'message': 'the run stopped at its first failed call'}
            if self.calls >= self.max_calls:
                self.limit_hit = True
                return {'ok': False, 'error': 'call-limit', 'message': 'exceeded %d inner calls in one run' % self.max_calls}
            self.calls += 1
            seq = self.calls
        t0 = time.monotonic()
        op = req.get('op') if isinstance(req, dict) else None
        try:
            if not isinstance(req, dict) or req.keys() - {'op', 'args'}:
                raise ValueError('expected an operation and typed arguments')
            args = req.get('args') if 'args' in req else {}
            if self.deadline is not None and t0 >= self.deadline:
                with self._lock:
                    self.first_failure = {'call': {'verb': str(op)[:40], 'target': '', 'ms': 0, 'settled': None, 'ok': False},
                                          'error': 'timeout', 'message': 'the run deadline passed before this call'}
                return {'ok': False, 'error': 'timeout', 'message': 'the run deadline passed before this call'}
            argv, target, kind = self._translate(op, args)
        except (ValueError, OverflowError, TypeError, RecursionError) as e:   # UnicodeError is a ValueError
            return self._reject(op, seq, t0, str(e)[:200] or 'invalid request')

        max_seconds = args.get('wait') if op == 'open_url' else args.get('timeout') if op == 'net_probe' else None
        res = self._run_cli(argv, max_seconds=max_seconds)
        dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
        if not isinstance(res, dict):
            res = {'ok': False, 'error': 'protocol-error', 'message': 'inner call returned no result object'}
        elif result_size(res) > MAX_CALL_REPLY_BYTES:   # a reply is bounded as it is read; this is the last line for a fake or a bug
            res = {'ok': False, 'error': 'budget', 'message': 'inner call reply exceeds %d bytes' % MAX_CALL_REPLY_BYTES}
        if res.get('ok') and op == 'autopsy':
            if res.get('redacted') is not True:
                res = {'ok': False, 'error': 'protocol-error', 'message': 'autopsy reply is missing its redaction marker'}
            elif result_size(res) > AUTOPSY_BYTES:
                res = {'ok': False, 'error': 'budget', 'message': 'autopsy reply exceeds its byte limit'}
        if res.get('ok') and kind == 'logs':
            res = self._logs_reply(res, target, args.get('tail', RUN_LOG_LINES))
        ok = bool(res.get('ok'))
        settled = res.get('settled')
        entry = {'verb': op, 'target': target, 'ms': dt_ms, 'settled': settled, 'ok': ok}
        self.trace.append(entry)
        if self.journal:
            jrow = {'ts': time.time(), 'kind': 'run_call', 'run_id': self.run_id, 'seq': seq,
                    'device': self.device, 'verb': op, 'target': target, 'ms': dt_ms, 'settled': settled, 'ok': ok}
            if not ok and res.get('error'):
                jrow['error'] = res['error']
            append_journal(jrow)

        if kind == 'take-start':
            with self._lock:
                if not ok and res.get('error') not in AMBIGUOUS_ERRORS:
                    self.started_takes.discard(target)   # refused outright: nothing started
                late = self.closed and target in self.started_takes   # the run ended while this call was in flight
                if late:
                    self.stopped_takes.discard(target)
            if late:
                self._stop_take(target)   # the teardown's stop may have come before the recorder existed
            if ok:
                res = dict(res, out=target)
        if kind == 'take-stop' and ok:
            with self._lock:
                self.stopped_takes.update(d for d in self.started_takes if d == args.get('dir'))
        if kind == 'look' and not args.get('image'):
            res = {k: v for k, v in res.items() if k not in ('png_b64', 'path')}
        else:
            res = {k: v for k, v in res.items() if k != 'png_b64'}

        if ok and op in ('tree', 'wait'):
            res['run_elapsed_ms'] = (time.monotonic() - self.started) * 1000

        if kind == 'rows' and ok:
            rows = res.get('rows') or []
            if args.get('diff') and self.last_rows is not None:
                prev_keys = {(r.get('role'), r.get('label') or r.get('desc')) for r in self.last_rows}
                cur_keys = {(r.get('role'), r.get('label') or r.get('desc')) for r in rows}
                res['diff'] = {
                    'added': [r for r in rows if (r.get('role'), r.get('label') or r.get('desc')) not in prev_keys],
                    'removed': [r for r in self.last_rows if (r.get('role'), r.get('label') or r.get('desc')) not in cur_keys],
                }
            self.last_rows = rows

        if not ok and self.first_failure is None:
            fail_rows = res.get('rows')
            if fail_rows is None and op not in ('rows', 'svc', 'logs', 'autopsy', 'net_probe'):
                with self._lock:
                    self.calls += 1   # the diagnostic lookup is backend work: it is charged like a call
                    over = self.calls > self.max_calls
                try:
                    snap = None if over or (self.deadline is not None and time.monotonic() >= self.deadline) \
                        else self._run_cli(['look', '--only', 'all'])
                    if isinstance(snap, dict) and snap.get('ok') and result_size(snap) <= MAX_CALL_REPLY_BYTES:
                        fail_rows = snap.get('rows')
                except Exception:   # noqa: BLE001
                    fail_rows = None
            if fail_rows is not None:
                res['rows'] = fail_rows
            self.first_failure = {'call': entry, 'error': res.get('error'), 'message': res.get('message'), 'rows': fail_rows}
        return res


# ------------------------------------------------------------------------------------------------ guest harness

GUEST_HARNESS = r"""
import json, os, resource, signal, socket, struct, sys

_fd = int(os.environ.pop('FROSTLINE_RUN_FD'))
_sock = socket.fromfd(_fd, socket.AF_UNIX, socket.SOCK_STREAM)
os.close(_fd)

def _recv_exact(n):
    buf = bytearray()
    while len(buf) < n:
        c = _sock.recv(n - len(buf))
        if not c:
            return None
        buf.extend(c)
    return bytes(buf)

def _send(obj):
    raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    _sock.sendall(struct.pack('!I', len(raw)) + raw)

def _recv():
    h = _recv_exact(4)
    if h is None:
        return None
    n = struct.unpack('!I', h)[0]
    b = _recv_exact(n)
    return None if b is None else json.loads(b.decode('utf-8'))

_boot = _recv()
if not isinstance(_boot, dict) or 'script' not in _boot:
    sys.exit(2)

_lim = _boot.get('limits') or {}
try:
    os.nice(int(_lim.get('nice', 10)))
except OSError:
    pass

def _set_lim(res_id, soft, hard):
    _, cur_h = resource.getrlimit(res_id)
    if cur_h != resource.RLIM_INFINITY:
        hard = min(hard, cur_h)
    resource.setrlimit(res_id, (min(soft, hard), hard))

if _lim.get('as_bytes'):
    _set_lim(resource.RLIMIT_AS, int(_lim['as_bytes']), int(_lim['as_bytes']))
if _lim.get('cpu_s'):
    c = int(_lim['cpu_s'])
    _set_lim(resource.RLIMIT_CPU, c, c + 1)
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
_set_lim(resource.RLIMIT_FSIZE, int(_lim.get('fsize', 0)), int(_lim.get('fsize', 0)))
_set_lim(resource.RLIMIT_CORE, 0, 0)
if _lim.get('nproc'):
    n = int(_lim['nproc'])
    _set_lim(resource.RLIMIT_NPROC, n, n)
"""

PYTHON_DEVICE_API = r"""
class DeviceError(RuntimeError):
    def __init__(self, msg, rows=None, result=None):
        super().__init__(msg)
        self.rows = rows
        self.result = result

class Row(dict):
    @property
    def ref(self): return self.get('ref', '')
    @property
    def label(self): return self.get('label') or ''
    @property
    def role(self): return self.get('role', '')
    @property
    def c(self): return self.get('c')
    @property
    def desc(self): return self.get('desc', '')
    @property
    def value(self): return self.get('value')
    @property
    def placeholder(self): return self.get('placeholder')
    @property
    def selected(self): return bool(self.get('selected'))
    @property
    def checked(self): return self.get('checked')
    @property
    def heading(self): return bool(self.get('heading'))
    @property
    def keyboard(self): return bool(self.get('keyboard'))

def _wrap_rows(items):
    return [Row(x) if isinstance(x, dict) else x for x in (items or [])]

class Device:
    def _call(self, op, **kwargs):
        res = _device_request(op, {k: v for k, v in kwargs.items() if v is not None})
        if not isinstance(res, dict):
            raise DeviceError('broker disconnected')
        if not res.get('ok'):
            raise DeviceError(res.get('message') or res.get('error') or 'call failed', rows=res.get('rows'), result=res)
        return res

    def tap(self, a, b=None, *, contains=None, index=None, wait=None, hold_ms=None):
        if b is not None:
            return self._call('tap', x=a, y=b, hold_ms=hold_ms)
        if isinstance(a, str) and (a.startswith('@e') or (a.startswith('e') and len(a) > 1 and a[1].isdigit())):
            return self._call('tap', ref=a, hold_ms=hold_ms)
        return self._call('tap', label=a, contains=contains, index=index, wait=wait)

    def type(self, target_or_text, text=None, *, submit=None, replace=None, via=None):
        if text is None:
            return self._call('type', text=target_or_text, submit=submit, replace=replace, via=via)
        return self._call('type', target=target_or_text, text=text, submit=submit, replace=replace, via=via)

    def swipe(self, x1, y1, x2, y2, ms=300):
        return self._call('swipe', x1=x1, y1=y1, x2=x2, y2=y2, ms=ms)

    def key(self, name, count=None, hold=None):
        return self._call('key', name=name, count=count, hold=hold)

    def back(self, timeout=None):
        return self._call('back', timeout=timeout)

    def wait(self, label=None, *, gone=None, contains=None, still=None, ms=None, timeout=None):
        return self._call('wait', label=label, gone=gone, contains=contains, still=still, ms=ms, timeout=timeout)

    def rows(self, only='all', *, diff=False):
        res = self._call('rows', only=only, diff=bool(diff))
        if diff and 'diff' in res:
            return {'rows': _wrap_rows(res.get('rows')), 'diff': {
                'added': _wrap_rows(res['diff'].get('added')), 'removed': _wrap_rows(res['diff'].get('removed'))}}
        return _wrap_rows(res.get('rows'))

    def tree(self, all=False, compact=True):
        return self._call('tree', all=bool(all), compact=bool(compact))

    def look(self, *, image=False, labels=None, only=None):
        return self._call('look', image=bool(image), labels=labels, only=only)

    def locate(self, query):
        return self._call('locate', query=query)

    def recipe(self, name, env=None):
        return self._call('recipe', name=name, env=env)

    def svc(self, action='status', name=None, tail=None):
        return self._call('svc', action=action, name=name, tail=tail)

    def take(self, action='start', *, seconds=None, video=True, dir=None):
        return self._call('take', action=action, seconds=seconds, video=video, dir=dir)
"""

GUEST_HARNESS += PYTHON_DEVICE_API + r"""
def _device_request(op, args):
    _send({'op': op, 'args': args})
    return _recv()

_ns = {'__builtins__': __builtins__, 'd': Device(), 'DeviceError': DeviceError}
try:
    exec(compile(_boot['script'], '<run>', 'exec'), _ns)
    sys.stdout.flush()
    _send({'done': True, 'ok': True})
except DeviceError as e:
    sys.stdout.flush()
    _send({'done': True, 'ok': False, 'error': 'script-error', 'exception': 'DeviceError', 'message': str(e)[:500]})
    sys.exit(1)
except BaseException as e:
    sys.stdout.flush()
    # loop r14 (root ruling 2): a script's own exception is one class, `script-error`, with the Python class beside it in `exception`
    info = {'done': True, 'ok': False, 'error': 'script-error', 'exception': type(e).__name__,
            'message': (str(e) or 'the script raised %s' % type(e).__name__)[:500]}
    if isinstance(e, SyntaxError):
        info.update(message=(e.msg or 'SyntaxError')[:500], line=e.lineno if isinstance(e.lineno, int) else 0)
    _send(info)
    sys.exit(1)
"""


def typescript_declaration():
    return Path(__file__).with_name('fl.d.ts').read_text(encoding='utf-8')


def goru_prelude():
    device_api = '''
const d = Object.freeze(Object.fromEntries(%s.map(op => [op, args => {
    const reply = call(op, args);
    if (!reply.ok) throw new Error(reply.message || reply.error || "call failed");
    return reply;
}])));
''' % json.dumps(list(ARG_KEYS))
    reducers = Path(__file__).with_name('fl.js').read_text(encoding='utf-8')
    return device_api + """
Object.defineProperty(globalThis, "fl", {
    configurable: true,
    get() {
        // inline, not eval: the worker removes eval and the code-from-string constructors (goru review finding 7)
        const reducers = (() => { return %s })();
        Object.defineProperty(globalThis, "fl", {value: reducers, configurable: false});
        return reducers;
    }
});
""" % reducers.strip()


def _script_failure(final_msg):
    """{'error', 'message', 'exception'?} of a guest's failure record. The guest is the script's own code, so only a class from the one
    list (frostline_errors.ERROR_CLASSES) reaches the caller as it is (a DeviceError's own class); any other name (a Python class
    from an older wrapper, a name the script chose) is `script-error` with that name beside it in `exception`."""
    kind = str(final_msg['error'])
    message = final_msg.get('message') or kind
    exception = final_msg.get('exception') if kind == 'script-error' else None
    if kind not in script_classes():
        kind, exception = 'script-error', str(final_msg['error'])
    out = {'error': kind, 'message': message}
    if kind == 'script-error' and exception:
        out['exception'] = str(exception)
    return out


def script_classes():
    """the classes a guest may name for itself: the registry's (frostline_errors.ERROR_CLASSES) that a run can carry"""
    import frostline_errors as ERR
    return ERR.ERROR_CLASSES


COMPLETION_KEYS = frozenset(('done', 'ok', 'error', 'message', 'exception', 'line'))
TOKEN_RE = re.compile(r'^[A-Za-z0-9_.-]{1,80}$')
GUEST_CLASSES = ('script-error',)   # the only class the guest may name for itself: the host owns the rest


def validate_completion(msg):
    """The guest's completion record, checked against a strict schema; ValueError on anything else. A success is exactly
    {done, ok}. A failure names its class (script-error: every other class is one the HOST decides and the guest can not claim,
    so a name it chooses goes beside script-error as `exception`), a bounded message, and optionally the Python
    class and a line number. No other field exists, so the guest cannot set a status, a next step or any other field."""
    if not isinstance(msg, dict) or msg.get('done') is not True or type(msg.get('ok')) is not bool:
        raise ValueError('invalid completion record')
    unknown = set(msg) - COMPLETION_KEYS
    if unknown:
        raise ValueError('completion record has unknown fields')
    if msg['ok']:
        if set(msg) != {'done', 'ok'}:
            raise ValueError('a success record carries no other field')
        return {'done': True, 'ok': True}
    kind, message = msg.get('error'), msg.get('message')
    if not isinstance(kind, str) or not TOKEN_RE.fullmatch(kind) or not isinstance(message, str):
        raise ValueError('invalid failure record')
    try:
        message.encode('utf-8')
    except UnicodeEncodeError:
        raise ValueError('failure message is not valid Unicode text') from None
    out = {'done': True, 'ok': False, 'error': kind, 'message': message[:MAX_MESSAGE_CHARS]}
    exception = msg.get('exception')
    if exception is not None:
        if not isinstance(exception, str) or not TOKEN_RE.fullmatch(exception):
            raise ValueError('invalid exception name')
        out['exception'] = exception
    if 'line' in msg:
        line = msg['line']
        if type(line) is not int or not 0 <= line <= 10 ** 7:
            raise ValueError('invalid line number')
        out['line'] = line
    if kind not in GUEST_CLASSES:
        out['error'], out['exception'] = 'script-error', kind
    return out


def run_capped(argv, *, env=None, timeout, cap_bytes=MAX_CALL_REPLY_BYTES):
    """Run ARGV (stdin closed, stderr dropped, its own process group) with a wall budget and a byte budget on its stdout, read
    as it arrives: past either the whole group is killed. -> (stdout bytes, returncode, 'ok' | 'timeout' | 'too-large')."""
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env,
                            start_new_session=True)
    box = {}

    def drain():
        buf, total = bytearray(), 0
        while True:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > cap_bytes:
                box['big'] = True
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
                break
            buf.extend(chunk)
        box['out'] = bytes(buf)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    reader.join(timeout)
    status = 'ok'
    if reader.is_alive():
        status = 'timeout'
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGTERM)
        reader.join(0.7)
        if reader.is_alive():
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            reader.join(1)
    elif box.get('big'):
        status = 'too-large'
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=2)
    with contextlib.suppress(OSError):
        proc.stdout.close()
    return box.get('out', b''), proc.returncode, status


def _read_capped(stream, cap_bytes):
    """Read STREAM into memory up to CAP_BYTES, draining any excess without storing it."""
    buf = bytearray()
    truncated = False
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            if len(buf) < cap_bytes:
                take = min(len(chunk), cap_bytes - len(buf))
                buf.extend(chunk[:take])
                if take < len(chunk):
                    truncated = True
            else:
                truncated = True
    finally:
        try:
            stream.close()
        except OSError:
            pass
    return bytes(buf), truncated



def result_size(result):
    return len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode())


def cap_result(result, cap):
    """Keep the complete compact JSON result within the conservative UTF-8 byte budget."""
    trace = result.get('trace', [])
    omitted = max(0, len(trace) - MAX_TRACE_ROWS)
    if omitted:
        result['trace'] = trace[-MAX_TRACE_ROWS:]
        result.update(trace_omitted=omitted, truncated=True)
    if result_size(result) <= cap:
        return result

    result['truncated'] = True
    rows = result.get('rows', [])
    if not isinstance(rows, list):
        result.pop('rows', None)
    elif rows:
        result['rows'] = rows[:12]
        while result['rows'] and result_size(result) > cap:
            result['rows'].pop()
        if not result['rows']:
            del result['rows']
    source = result.get('stdout', '')
    if 'stdout' in result:
        result['stdout'] = ''
    while result.get('trace') and result_size(result) > cap:
        result['trace'].pop(0)
        omitted += 1
        result['trace_omitted'] = omitted
    if result_size(result) > cap:
        result.pop('failed_call', None)
    if result_size(result) > cap:
        result.pop('line', None)
        result['message'] = 'Details truncated.'
    if result_size(result) > cap:
        result.pop('next', None)
    if result_size(result) > cap:
        result.pop('message', None)
    low, high = 0, len(source)
    while low < high:
        middle = (low + high + 1) // 2
        result['stdout'] = source[:middle]
        if result_size(result) <= cap:
            low = middle
        else:
            high = middle - 1
    if 'stdout' in result:
        result['stdout'] = source[:low]
    return result


def output_budget(value):
    try:
        budget = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return budget if MIN_OUT_TOKENS <= budget <= MAX_OUT_TOKENS else None


def device_key(device):
    """File-name key of one device: a readable prefix plus a hash, so two names never share a lock."""
    name = device or 'default'
    return '%s-%s' % (re.sub(r'[^A-Za-z0-9._-]', '_', name)[:40], hashlib.sha256(name.encode()).hexdigest()[:8])


def _try_flock(path):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_holder(info_path):
    """The record the holder of a device lock wrote, or None when it is missing, unreadable or its process is gone."""
    try:
        with open(info_path, 'rb') as f:
            info = json.loads(f.read(1024))
        os.kill(int(info['pid']), 0)
        return {'run_id': str(info['run_id'])[:20], 'started': float(info['started'])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


class RunLocks:
    """The locks of one run: the device lock (one run per member and device) and one of the member's run slots (a ceiling
    equal to the devices the member has up). Release is idempotent and safe from another thread."""

    def __init__(self, device_fd, slot_fd, info_path, run_id):
        self.fds, self.info_path, self.run_id = [slot_fd, device_fd], info_path, run_id
        self._lock = threading.Lock()

    def release(self):
        with self._lock:
            fds, self.fds = self.fds, []
            if not fds:
                return
            try:
                if json.loads(Path(self.info_path).read_text()).get('run_id') == self.run_id:
                    os.unlink(self.info_path)
            except (OSError, ValueError, AttributeError):
                pass
            for fd in fds:
                with contextlib.suppress(OSError):
                    os.close(fd)


def acquire_run_locks(device, devices_up, run_id, wait_s=0.0):
    """(RunLocks, None) once this device is free and the member is under its ceiling; (None, (why, holder)) when it is not,
    after waiting up to WAIT_S seconds for it. why is 'device' (holder: who runs there) or 'ceiling' (slots: the limit)."""
    base = state_dir()
    key = device_key(device)
    lock_path, info_path = base / ('run-dev-%s.lock' % key), base / ('run-dev-%s.json' % key)
    deadline = time.monotonic() + max(0.0, wait_s)
    count = None
    while True:
        device_fd = _try_flock(lock_path)
        if device_fd is not None:
            slots, k = 1 if count is None else count, 0
            while k < slots:
                slot_fd = _try_flock(base / ('run-slot-%d.lock' % k))
                if slot_fd is None and k == 0 and count is None:   # the first slot is taken: only now is the device count needed
                    try:
                        count = max(1, int(devices_up() if callable(devices_up) else devices_up or 1))
                    except (TypeError, ValueError, OSError):
                        count = 1
                    count = min(count, MAX_MEMBER_RUNS)   # never more concurrent runs than the member cap, whatever the devices up
                    slots = count
                k += 1
                if slot_fd is not None:
                    locks = RunLocks(device_fd, slot_fd, info_path, run_id)
                    tmp = base / ('run-dev-%s.%d.tmp' % (key, os.getpid()))
                    try:
                        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                        with os.fdopen(fd, 'w') as f:
                            json.dump({'run_id': run_id, 'pid': os.getpid(), 'started': time.time()}, f)
                        os.replace(tmp, info_path)
                    except OSError:
                        pass
                    return locks, None
            os.close(device_fd)
            busy = ('ceiling', slots)
        else:
            busy = ('device', read_holder(info_path))
        if time.monotonic() >= deadline:
            return None, busy
        time.sleep(0.05)


def busy_result(device, busy, failure):
    why, detail = busy
    if why == 'ceiling':
        if detail >= MAX_MEMBER_RUNS:
            return failure('busy', 'run limit: at most %d concurrent runs per member; wait for one' % detail, limit=detail)
        return failure('busy', 'run limit: %d device(s) up, %d run(s) active; wait for one' % (detail, detail), limit=detail)
    if detail is None:
        return failure('busy', 'device busy: another script is starting here', device=device)
    since = time.strftime('%H:%M:%SZ', time.gmtime(detail['started']))
    return failure('busy', 'device busy: script %s running since %s' % (detail['run_id'], since), device=device,
                   running={'run_id': detail['run_id'], 'since': since, 'elapsed_s': max(0, int(time.time() - detail['started']))})


def _wait_guest(proc, deadline):
    """Wait for child exit without adding polling latency to a warm run."""
    try:
        pidfd = os.pidfd_open(proc.pid)
    except (AttributeError, OSError):
        return proc.wait(timeout=max(0, deadline - time.monotonic()))
    try:
        watcher = select.poll()
        watcher.register(pidfd, select.POLLIN)
        if not watcher.poll(max(0, math.ceil((deadline - time.monotonic()) * 1000))):
            raise subprocess.TimeoutExpired(proc.args, 0)
        return proc.wait()
    finally:
        os.close(pidfd)


@contextlib.contextmanager
def _verified_goru(worker):
    worker = Path(worker)
    try:
        pin = worker.with_name(worker.name + '.sha256').read_text(encoding='ascii').strip()
    except (OSError, UnicodeError) as error:
        raise OSError('frostline-goru digest pin is unavailable') from error
    if not re.fullmatch(r'[0-9a-f]{64}', pin):
        raise OSError('frostline-goru digest pin is invalid')
    fd = os.open(worker, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or not before.st_mode & 0o111:
            raise OSError('frostline-goru must be a regular executable')
        with os.fdopen(os.dup(fd), 'rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        after = os.fstat(fd)
        if digest != pin or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise OSError('frostline-goru digest does not match the kit pin')
        yield fd
    finally:
        os.close(fd)


GORU_SOCKET = 'sock'   # short: the whole path must fit a Unix socket address (107 bytes)
GORU_RECORD = 'goru-v1.id'
GORU_KEY_BYTES = 32
# The whole environment of the worker and its connector. Fixed GOMAXPROCS and no cgroup reads keep the Go runtime from
# holding a cgroup file open.
GORU_ENV = ('GOMAXPROCS=2', 'GOMEMLIMIT=384MiB', 'GODEBUG=containermaxprocs=0,updatemaxprocs=0')


def _private_dir(path):
    """PATH as a verified private directory of this account (security review finding 2): every component of its real path
    is owned by this account or root and not writable by others (a sticky shared folder such as /tmp is allowed above it),
    and PATH itself is owned by this account with no group or other access. Anything else refuses the run."""
    uid = os.getuid()
    real = Path(os.path.realpath(path))
    for part in [*reversed(real.parents), real]:
        info = os.lstat(part)
        if not stat.S_ISDIR(info.st_mode):
            raise OSError('%s is not a directory' % part)
        if info.st_uid not in (0, uid):
            raise OSError('%s belongs to another account' % part)
        shared = info.st_mode & 0o002 or (info.st_mode & 0o020 and not _group_is_private(info.st_gid, uid))
        if part != real and shared and not info.st_mode & stat.S_ISVTX:
            raise OSError('%s is writable by other accounts' % part)
    info = os.lstat(real)
    if info.st_uid != uid or info.st_mode & 0o077:
        raise OSError('%s must be private to this account (mode 700)' % real)
    return real


def _group_is_private(gid, uid):
    """True when no account but UID (and root) belongs to GID: a user-private group's write bit grants no one else."""
    try:
        group = grp.getgrgid(gid)
        me = pwd.getpwuid(uid).pw_name
    except KeyError:
        return False
    members = set(group.gr_mem) | {u.pw_name for u in pwd.getpwall() if u.pw_gid == gid}
    return members <= {me, 'root'}


def goru_dir():
    """The member's warm-worker folder: under the member's state folder, created private, verified on every use."""
    d = state_dir() / 'goru'
    with contextlib.suppress(FileExistsError):
        os.mkdir(d, 0o700)
    return _private_dir(d)


def _proc_start(pid):
    """the kernel's start time of PID (clock ticks after boot), or None when no such process"""
    try:
        with open('/proc/%d/stat' % pid, 'rb') as handle:
            data = handle.read()
        return int(data[data.rindex(b')') + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def _goru_pin(worker):
    return Path(str(worker) + '.sha256').read_text(encoding='ascii').strip()


def _read_goru_record(directory):
    try:
        fd = os.open(directory / GORU_RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return None
        record = json.loads(os.read(fd, 4096).decode('ascii'))
        key = bytes.fromhex(record['key'])
        if (not isinstance(record.get('pid'), int) or not isinstance(record.get('start'), int) or len(key) != GORU_KEY_BYTES
                or not re.fullmatch(r'goru-[0-9a-f]{12}', str(record.get('unit'))) or not isinstance(record.get('digest'), str)):
            return None
        return dict(record, key=key)
    except (OSError, ValueError, KeyError, TypeError, UnicodeError):
        return None
    finally:
        os.close(fd)


def _write_goru_record(directory, record):
    tmp = directory / ('%s.%s' % (GORU_RECORD, secrets.token_hex(4)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, json.dumps(dict(record, key=record['key'].hex())).encode('ascii'))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, directory / GORU_RECORD)


def retire_goru(directory, record):
    """Stop a warm worker by its supervised identity (its scope) and forget it."""
    if record:
        kill_scope(record['unit'])
    with contextlib.suppress(OSError):
        os.unlink(directory / GORU_RECORD)


def _goru_handshake(path, record, deadline):
    """Connect to the recorded worker and authenticate it before anything else is sent (security review finding 2): the
    peer must be the recorded process (SO_PEERCRED uid, pid and start time) and must prove the record's key; only then
    does the caller hand the connection, and with it the broker descriptor, to the connector."""
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        conn.settimeout(max(0.05, min(2.0, deadline - time.monotonic())))
        conn.connect(str(path))
        pid, uid, _gid = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))
        if uid != os.getuid() or pid != record['pid'] or _proc_start(pid) != record['start']:
            raise OSError('the goru endpoint is not the recorded worker')
        hello = conn.recv(64)
        if len(hello) != 4 + 32 or hello[:4] != b'FLG1':
            raise OSError('the goru worker did not authenticate')
        server_nonce, client_nonce = hello[4:], secrets.token_bytes(32)
        conn.sendall(client_nonce + _goru_mac(record['key'], b'client', server_nonce, client_nonce))
        proof = conn.recv(64)
        if not hmac.compare_digest(proof, _goru_mac(record['key'], b'server', client_nonce, server_nonce)):
            raise OSError('the goru worker did not authenticate')
        conn.settimeout(None)
        return conn
    except BaseException:
        conn.close()
        raise


def _goru_mac(key, role, first, second):
    return hmac.new(key, b'frostline-goru ' + role + b' v1' + first + second, hashlib.sha256).digest()


def _start_goru(worker, directory, deadline):
    """Start a contained member worker in its own scope. The launcher binds the endpoint in the verified private folder and
    hands the worker the bound socket, a one-shot key and a readiness pipe; the worker listens, contains itself (Landlock,
    seccomp, no_new_privs) and reports OK, or an error and exits: there is no unconfined fallback."""
    check = scope_probe(timeout=max(0.01, min(10, deadline - time.monotonic())))
    if not check['ok']:
        raise OSError(check['error'])
    path = directory / GORU_SOCKET
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    key = secrets.token_bytes(GORU_KEY_BYTES)
    unit_id = 'goru-' + secrets.token_hex(6)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    key_r, key_w = os.pipe()
    ready_r, ready_w = os.pipe()
    host = None
    try:
        old = os.umask(0o077)
        try:
            listener.bind(str(path))
        finally:
            os.umask(old)
        os.write(key_w, key)
        os.close(key_w)
        key_w = None
        with _verified_goru(worker) as fd:
            digest = _goru_pin(worker)
            cmd = scope_argv(unit_id) + ['/usr/bin/env', '-i', *GORU_ENV, '/proc/self/fd/%d' % fd,
                                        'serve', str(listener.fileno()), str(key_r), str(ready_w), *ARG_KEYS]
            host = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    pass_fds=(fd, listener.fileno(), key_r, ready_w), start_new_session=True, umask=0o077)
        os.close(ready_w)
        ready_w = None
        report = b''
        watcher = select.poll()
        watcher.register(ready_r, select.POLLIN)
        while len(report) < 512:
            if not watcher.poll(max(0, math.ceil((deadline - time.monotonic()) * 1000))):
                raise OSError('goru worker did not become ready before the startup deadline')
            chunk = os.read(ready_r, 512)
            if not chunk:
                break
            report += chunk
        if report != b'OK':
            why = report.decode('utf-8', errors='replace')[4:200] if report.startswith(b'ERR ') else 'exited before it was ready'
            raise OSError('goru worker containment failed (no unconfined fallback): %s' % why)
        start = _proc_start(host.pid)
        if start is None:
            raise OSError('goru worker exited after it was ready')
        record = {'pid': host.pid, 'start': start, 'digest': digest, 'operations': list(ARG_KEYS), 'unit': unit_id, 'key': key}
        _write_goru_record(directory, record)
        # Reap the idle worker in long-lived MCP callers.
        threading.Thread(target=host.wait, daemon=True).start()
        host = None
        return record
    finally:
        listener.close()
        for fd in (key_r, key_w, ready_r, ready_w):
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
        if host is not None:
            kill_scope(unit_id)
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                host.kill()
                host.wait(timeout=5)


def _goru_connection(worker, deadline):
    """An authenticated connection to the member's warm worker, started if needed, while the caller holds its admission
    lock. A worker is reused only when its record names the current kit build and the live recorded process answers the
    handshake; any other worker is retired by its scope first."""
    directory = goru_dir()
    record = _read_goru_record(directory)
    if (record is not None and record.get('operations') == list(ARG_KEYS)
            and record['digest'] == _goru_pin(worker) and _proc_start(record['pid']) == record['start']):
        try:
            return _goru_handshake(directory / GORU_SOCKET, record, deadline), record
        except OSError:
            pass
    retire_goru(directory, record)
    record = _start_goru(worker, directory, deadline)
    return _goru_handshake(directory / GORU_SOCKET, record, deadline), record


def run_script(script, exec_cli, *, multi_user=False, device=None, timeout=DEFAULT_TIMEOUT_S,
               out_tokens=DEFAULT_OUT_TOKENS, max_calls=MAX_CALLS, cpu_s=RLIMIT_CPU_S,
               as_bytes=RLIMIT_AS_BYTES, nproc_limit=RLIMIT_NPROC_MAX,
               policy_file=RUN_POLICY_FILE, bwrap_copy=BWRAP_COPY, bwrap_stock=BWRAP_STOCK,
               journal=True, wait=0.0, devices_up=1, on_start=None, engine='bwrap', lang=None, goru_bin=None, cleanup_cli=None,
               policy=None):
    """Execute SCRIPT in the selected engine against the typed, device-pinned broker."""
    if lang is None:
        lang = 'js' if engine == 'goru' else 'py'
    if (engine, lang) not in (('bwrap', 'py'), ('goru', 'js'), ('goru', 'ts')):
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'choose bwrap for Python or goru for JavaScript and TypeScript'}
    if not isinstance(script, str) or not script.strip():
        language = 'Python' if lang == 'py' else ('TypeScript' if lang == 'ts' else 'JavaScript')
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'script must be non-empty %s text' % language}
    if len(script.encode('utf-8')) > MAX_SCRIPT_BYTES:
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'script exceeds %d bytes' % MAX_SCRIPT_BYTES}
    try:
        timeout = float(timeout)
    except (TypeError, ValueError, OverflowError):
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'timeout must be a number'}
    if not (0.5 <= timeout <= MAX_TIMEOUT_S):
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'timeout must be between 0.5 and %g s' % MAX_TIMEOUT_S}
    try:
        wait = float(wait or 0)
    except (TypeError, ValueError, OverflowError):
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'wait must be a number of seconds'}
    if not (0 <= wait <= MAX_TIMEOUT_S):
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'wait must be between 0 and %g s' % MAX_TIMEOUT_S}
    # Each ordinary tokenizer token accounts for at least one UTF-8 byte.
    out_cap = output_budget(out_tokens)
    if out_cap is None:
        return {'ok': False, 'cmd': 'run', 'error': 'usage',
                'message': 'out_tokens must be between %d and %d' % (MIN_OUT_TOKENS, MAX_OUT_TOKENS)}

    def failure(error, message, **details):
        return cap_result(dict(ok=False, cmd='run', error=error, message=message, **details), out_cap)

    # POLICY is the caller's one decision when it verified the device under it (goru review finding 4); never re-read then
    allowed, reason, src = policy if policy is not None else policy_status(multi_user, policy_file)
    if not allowed:
        return failure('disabled', reason)
    if engine == 'goru' and multi_user and src != 'policy-on-goru':
        # A team admin who allowed the bubblewrap engine has not reviewed the goru worker: it needs its own opt-in word.
        return failure('disabled', 'the goru engine needs its own opt-in on a team-layout install; an admin can enable it with: '
                                   'echo "on goru" | sudo tee %s' % policy_file)

    if engine == 'bwrap':
        bwrap_bin, check_res = selfcheck(bwrap_copy=bwrap_copy, bwrap_stock=bwrap_stock)
        if not bwrap_bin:
            return failure('sandbox-unavailable',
                           'sandbox selfcheck failed (no unsandboxed fallback): %s' % check_res.get('error', 'unknown'),
                           next=check_res.get('next', 'sudo frostline sandbox install'))
    else:
        # the executable runs only after its kit digest verifies and only once it has contained itself (_goru_connection)
        goru_bin = goru_bin or os.path.join(os.path.dirname(os.path.realpath(__file__)), 'frostline-goru')
        if not os.access(goru_bin, os.X_OK):
            return failure('sandbox-unavailable', 'frostline-goru is missing or not executable')

    # One run per member and device at a time (flock per device); at most `devices_up` runs of the member at once, never more
    # than MAX_MEMBER_RUNS
    run_id = 'r-' + secrets.token_hex(6)
    locks, busy = acquire_run_locks(device, devices_up, run_id, wait)
    if locks is None:
        return busy_result(device, busy, failure)
    if on_start is not None:
        on_start()
    broker = proc = None
    goru_lock = goru_control = goru_record = None
    bridge_failure = []
    saved_handlers = {}
    torn_down = []

    def teardown():
        """stop what the run started, once, whatever ended it; a failure is listed, never raised over the run's result"""
        if broker is not None and not torn_down:
            torn_down.append(True)
            with contextlib.suppress(Exception):
                broker.teardown()

    def terminated(signum, _frame):
        raise RunTerminated(signum)

    try:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGHUP):
                saved_handlers[sig] = signal.signal(sig, terminated)
        t0 = time.monotonic()
        deadline = t0 + timeout
        if engine == 'goru':
            goru_lock = _try_flock(state_dir() / 'goru.lock')
            if goru_lock is None:
                return failure('busy', 'the member already has a JavaScript run in progress')
            try:
                goru_control, goru_record = _goru_connection(goru_bin, deadline)
            except OSError as error:
                return failure('sandbox-unavailable', str(error))
        broker = Broker(exec_cli, run_id=run_id, device=device, max_calls=max_calls, journal=journal,
                        cleanup_cli=cleanup_cli, deadline=deadline)
        parent_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        os.set_inheritable(child_sock.fileno(), True)

        try:
            if engine == 'bwrap':
                with seccomp_program() as filter_fd:
                    cmd = scope_argv(run_id) + bwrap_argv(bwrap_bin, filter_fd, sock_fd=child_sock.fileno())
                    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            pass_fds=(child_sock.fileno(), filter_fd), start_new_session=True)
            else:
                remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
                with _verified_goru(goru_bin) as fd:
                    cmd = ['/proc/self/fd/%d' % fd, 'connect', str(goru_control.fileno()), str(child_sock.fileno()),
                           str(remaining_ms), str(cpu_s), str(out_cap)]
                    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            pass_fds=(fd, goru_control.fileno(), child_sock.fileno()), start_new_session=True,
                                            env=dict(item.split('=', 1) for item in GORU_ENV))
        except OSError as error:
            parent_sock.close()
            return failure('sandbox-unavailable', str(error))
        finally:
            child_sock.close()
            if goru_control is not None:
                goru_control.close()   # the contained connector holds the authenticated connection now

        if engine == 'bwrap':
            try:
                proc.stdin.write(GUEST_HARNESS.encode('utf-8'))
                proc.stdin.close()
            except BrokenPipeError:
                pass

        out_box = []
        err_box = []
        t_out = threading.Thread(target=lambda: out_box.append(_read_capped(proc.stdout, out_cap)), daemon=True)
        t_err = threading.Thread(target=lambda: err_box.append(_read_capped(proc.stderr, out_cap if engine == 'goru' else 0)),
                                 daemon=True)
        t_out.start()
        t_err.start()

        final_msg = None
        timed_out = False
        limits = {'as_bytes': as_bytes, 'cpu_s': cpu_s, 'fsize': RLIMIT_FSIZE_BYTES, 'nproc': nproc_limit, 'nice': 10}

        def _broker_loop():
            nonlocal final_msg
            try:
                if engine == 'bwrap':
                    send_frame(parent_sock, {'script': script, 'limits': limits})
                else:
                    send_frame(parent_sock, {'script': script, 'prelude': goru_prelude(), 'lang': lang})
                while True:
                    req = recv_frame(parent_sock, MAX_REQ_BYTES)
                    if req is None:
                        break
                    if engine == 'bwrap' and isinstance(req, dict) and req.get('done') is True:
                        final_msg = validate_completion(req)
                        break
                    reply = broker.handle(req)
                    send_frame(parent_sock, reply, MAX_REPLY_BYTES)
                    if broker.hangup:
                        break
            except (ValueError, OverflowError, RecursionError, TypeError):   # UnicodeError is a ValueError
                final_msg = {'ok': False, 'error': 'protocol-error', 'message': 'invalid broker frame'}
            except OSError as error:   # a failed exchange ends the run as a failure (security review finding 6)
                bridge_failure.append('broker bridge failed: %s' % (error.strerror or error.__class__.__name__))
            finally:
                try:
                    parent_sock.close()
                except OSError:
                    pass

        t_brk = threading.Thread(target=_broker_loop, daemon=True)
        t_brk.start()

        try:
            _wait_guest(proc, deadline)
        except subprocess.TimeoutExpired:
            timed_out = True
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)

        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait(timeout=5)
        if timed_out and engine == 'bwrap':
            kill_scope(run_id)   # anything the guest moved out of its process group is still in the scope
        try:
            parent_sock.close()
        except OSError:
            pass
        # an inner call still in flight at the deadline is cut by its own budget within seconds: wait for it, so that a take it
        # started is known to the teardown
        t_brk.join(timeout=5 if timed_out else 2)
        if t_brk.is_alive():
            def release_after_broker(held):
                t_brk.join()
                held.release()

            threading.Thread(target=release_after_broker, args=(locks,), daemon=True).start()
            locks = None
        teardown()   # the guest is gone and the broker answers no more: stop what the run started
        t_out.join(timeout=2)
        t_err.join(timeout=2)

        wall_ms = round((time.monotonic() - t0) * 1000.0, 1)
        raw_out, truncated = out_box[0] if out_box else (b'', False)
        stdout_text = raw_out.decode('utf-8', errors='ignore')

        rc = proc.returncode
        timed_out = timed_out or (engine == 'goru' and rc == 124)
        completed = (final_msg is None if engine == 'goru'
                     else final_msg is not None and final_msg.get('ok') is True)
        ok = (not timed_out and rc == 0 and completed and not bridge_failure
              and not broker.limit_hit and broker.first_failure is None)
        err_kind, err_msg, exception = None, None, None
        if timed_out:
            err_kind, err_msg = 'timeout', 'script exceeded wall timeout (%g s)' % timeout
        elif broker.limit_hit:
            err_kind, err_msg = 'call-limit', 'exceeded %d inner calls in one run' % max_calls
        elif not ok:
            if rc in (-signal.SIGXCPU, 128 + signal.SIGXCPU, -signal.SIGKILL, 128 + signal.SIGKILL):
                err_kind = 'cpu-limit'
                err_msg = 'script killed by resource limit (CPU %ds or memory %d MiB, exit %d)' % (
                    cpu_s, as_bytes // (1024 * 1024), rc)
            elif broker.first_failure:
                err_kind = broker.first_failure.get('error') or 'device-error'
                err_msg = broker.first_failure.get('message') or err_kind
            elif bridge_failure:
                err_kind, err_msg = 'bridge-error', bridge_failure[0]
            elif isinstance(final_msg, dict) and final_msg.get('error'):
                guest_failure = _script_failure(final_msg)
                err_kind, err_msg, exception = guest_failure['error'], guest_failure['message'], guest_failure.get('exception')
            elif engine == 'goru':
                err_kind = {2: 'sandbox-unavailable', 3: 'bridge-error'}.get(rc, 'script-error')
                raw_err = err_box[0][0] if err_box else b''
                err_msg = raw_err.decode('utf-8', errors='replace').strip() or 'goru worker exited %d' % rc
            else:
                err_kind = 'script-error'
                err_msg = 'guest exited %d without a completion record' % rc
        leftover = list(broker.leftover)
        if leftover and ok:   # the script was fine, but it left something running on the device: that is the run's failure
            ok = False
            err_kind = 'cleanup-failed'
            err_msg = '%d thing(s) the run started could not be stopped: %s' % (
                len(leftover), ', '.join('%s %s' % (x['what'], x['dir'][-60:]) for x in leftover[:3]))

        result = {
            'ok': ok,
            'cmd': 'run',
            'run_id': run_id,
            'stdout': stdout_text,
            'truncated': truncated,
            'calls': broker.calls,
            'trace': list(broker.trace),
            'wall_ms': wall_ms,
        }
        if leftover:
            result['leftover'] = len(leftover)
        if not ok:
            result['error'] = re.sub(r'[^A-Za-z0-9_-]', '-', str(err_kind)[:40])
            result['message'] = err_msg
            if err_kind == 'script-error' and exception:
                result['exception'] = re.sub(r'[^A-Za-z0-9_.]', '_', str(exception))[:80]
            if isinstance(final_msg, dict) and isinstance(final_msg.get('line'), int):
                result['line'] = final_msg['line']
            if broker.first_failure:
                result['failed_call'] = broker.first_failure['call']
                if broker.first_failure.get('rows') is not None:
                    result['rows'] = broker.first_failure['rows']

        result = cap_result(result, out_cap)
        if journal:
            jrow = {'ts': time.time(), 'kind': 'run', 'run_id': run_id, 'device': device,
                    'calls': broker.calls, 'wall_ms': wall_ms, 'ok': ok, 'truncated': result['truncated']}
            if err_kind:
                jrow['error'] = err_kind
            if broker.cleaned:
                jrow['cleaned'] = [x['dir'][-120:] for x in broker.cleaned]
            if leftover:   # anything left behind is a failure of the run, listed here
                jrow['leftover'] = [dict(x, dir=x['dir'][-120:]) for x in leftover]
                for x in leftover:
                    append_journal({'ts': time.time(), 'kind': 'run_leftover', 'run_id': run_id, 'device': device,
                                    'what': x['what'], 'dir': x['dir'][-120:], 'error': x['error'], 'ok': False})
            append_journal(jrow)
        return result
    except RunTerminated as stop:
        return failure('cancelled', 'the run was cancelled by signal %d' % stop.args[0])
    finally:
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            if engine == 'bwrap':
                kill_scope(run_id)
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                proc.wait(timeout=5)
        if goru_record is not None and (proc is None or proc.returncode not in (0, 1) or bridge_failure):
            # the worker retires itself after such a run; its scope is stopped here too, whatever state it is in
            with contextlib.suppress(OSError):
                retire_goru(goru_dir(), goru_record)
        if goru_control is not None:
            goru_control.close()
        if goru_lock is not None:
            os.close(goru_lock)
        teardown()
        for sig, previous in saved_handlers.items():
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, previous)
        if locks is not None:
            locks.release()


_CONTROL_RE = re.compile('[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]')


def display_safe(text):
    """TEXT with every terminal control character (escape sequences, C1, DEL, line separators) shown as \\xNN, so guest output
    and generated trace text cannot drive the caller's terminal. Newline and tab stay."""
    return _CONTROL_RE.sub(lambda m: '\\x%02x' % ord(m.group()) if ord(m.group()) < 256 else '\\u%04x' % ord(m.group()), str(text))


def format_run_human(out):
    lines = []
    if out.get('stdout'):
        lines.append(display_safe(out['stdout'].rstrip('\n')))
    trace = out.get('trace') or []
    if trace:
        lines.append('--- trace (%d calls, %g ms) ---' % (out.get('calls', len(trace)), out.get('wall_ms', 0)))
        for t in trace:
            st = 'settled' if t.get('settled') else ('ok' if t.get('ok') else 'FAIL')
            lines.append(display_safe('  %-8s %-30s %6.1fms  %s' % (t['verb'], (t.get('target') or '')[:30], t.get('ms', 0), st)))
    if out.get('truncated'):
        lines.append('Output truncated within the run budget.')
    if not out.get('ok'):
        lines.append(display_safe('x %s: %s' % (out.get('error', 'error'), out.get('message', ''))))
        for r in (out.get('rows') or [])[:20]:
            import frostline_look as LK
            lines.append(display_safe(LK.format_row(r)))
    return '\n'.join(lines)
