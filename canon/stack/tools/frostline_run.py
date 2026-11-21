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
import contextlib
import ctypes
import errno
import fcntl
import grp
import hashlib
import json
import math
import os
import pwd
import re
import secrets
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

NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
ENV_KEY_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,63}$')
KEY_NAME_RE = re.compile(r'^[A-Za-z0-9_+.-]{1,40}$')
ONLY_CHOICES = ('buttons', 'fields', 'text', 'all')
SVC_ACTIONS = ('status', 'logs', 'up', 'down')
TAKE_ACTIONS = ('start', 'stop')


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
    passes; OFF on team layout until an admin writes 'on' to /etc/frostline/run."""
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

def sandbox_install(*, bwrap_src=BWRAP_STOCK, bwrap_dst=BWRAP_COPY, profile_dst=APPARMOR_PROFILE,
                    run_parser=True, group_name='frostline-users', check_root=True):
    """Admin verb (`sudo frostline sandbox install`): idempotent; copies /usr/bin/bwrap to /opt/frostline/bin/frostline-bwrap,
    sets mode 0750 and the allowed caller group, and loads the AppArmor launcher and child profiles."""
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

    try:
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
    os.chmod(tmp, 0o750)
    if check_root:
        os.chown(tmp, 0, gid)
    os.replace(tmp, dst)
    steps.append('installed %s (0750 root:%s, sha256 %s)' % (dst, grp_label, _sha256(dst)[:12]))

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
        with tempfile.TemporaryFile() as program:
            if lib.seccomp_export_bpf(ctx, program.fileno()):
                raise OSError('cannot export the run seccomp filter')
            program.seek(0)
            yield program.fileno()
    finally:
        lib.seccomp_release(ctx)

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
    return argv


CANARY_SCRIPT = r"""
import errno, json, os, resource, socket, subprocess, sys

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



def selfcheck(*, bwrap_copy=BWRAP_COPY, bwrap_stock=BWRAP_STOCK):
    """Check the current distro binary and the containment canary on every run."""
    copy, stock = Path(bwrap_copy), Path(bwrap_stock)
    repair = 'sudo frostline sandbox install'
    if copy.is_file():
        try:
            mode = copy.lstat()
            if copy.is_symlink() or stat.S_IMODE(mode.st_mode) != 0o750 or (copy == BWRAP_COPY and mode.st_uid != 0):
                return None, {'ok': False, 'error': 'unsafe bubblewrap copy permissions', 'next': repair}
            if _sha256(copy) != _sha256(stock):
                return None, {'ok': False, 'error': 'installed bubblewrap copy differs from the distro binary', 'next': repair}
            if copy == BWRAP_COPY and apparmor_enabled() and APPARMOR_PROFILE.read_text() != APPARMOR_TEXT:
                return None, {'ok': False, 'error': 'installed AppArmor policy needs the confined child profile', 'next': repair}
        except OSError as error:
            return None, {'ok': False, 'error': 'cannot verify installed bubblewrap: %s' % error.strerror, 'next': repair}
    errors = []
    for candidate in find_bwrap_candidates(copy, stock):
        result = run_canary(candidate)
        if result.get('ok'):
            return candidate, result
        errors.append('%s: %s' % (candidate, result.get('error', 'failed')))
    return None, {'ok': False, 'error': '; '.join(errors) or 'bubblewrap unavailable', 'next': repair}


def doctor_sandbox_check(*, multi_user=False, bwrap_copy=BWRAP_COPY, bwrap_stock=BWRAP_STOCK,
                         policy_file=RUN_POLICY_FILE, run_check=True):
    """Status summary for `frostline sandbox status` and `frostline doctor`."""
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
    return {
        'ok': bool(allowed and (bwrap_ok is not None if run_check else True)),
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


# ------------------------------------------------------------------------------------------------ socket framing

def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def send_frame(sock, obj):
    raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    sock.sendall(struct.pack('!I', len(raw)) + raw)


def recv_frame(sock, max_bytes=MAX_REQ_BYTES):
    hdr = _recv_exact(sock, 4)
    if hdr is None:
        return None
    n = struct.unpack('!I', hdr)[0]
    if n > max_bytes:
        raise ValueError('frame too large (%d > %d)' % (n, max_bytes))
    body = _recv_exact(sock, n)
    if body is None:
        return None
    try:
        return json.loads(body.decode('utf-8'))
    except RecursionError as error:
        raise ValueError('broker request exceeds JSON nesting limit') from error


# ------------------------------------------------------------------------------------------------ typed broker

def _num(v, name, lo=None, hi=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError('%s must be a number' % name)
    fv = float(v)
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
    if len(v) > max_len:
        raise ValueError('%s exceeds %d chars' % (name, max_len))
    return v


# The guest is untrusted, including callers using the socket without Device.
ARG_KEYS = {
    'tap': 'ref label x y contains index wait hold_ms',
    'type': 'target text submit replace via',
    'swipe': 'x1 y1 x2 y2 ms', 'key': 'name count hold', 'back': 'timeout',
    'wait': 'label gone contains still ms timeout',
    'rows': 'only diff', 'tree': 'all compact', 'look': 'image labels only',
    'locate': 'query', 'recipe': 'name env', 'svc': 'action name tail',
    'take': 'action seconds video dir',
}
BOOL_KEYS = {'contains', 'replace', 'gone', 'still', 'diff', 'all', 'compact', 'image', 'video'}


class Broker:
    """Typed allowlist broker running in the calling member's process. Every inner call executes through EXEC_CLI
    (which runs the installed frostline client as the member) and records a trace entry and a journal row."""

    def __init__(self, exec_cli, *, run_id, device=None, max_calls=MAX_CALLS, journal=True):
        self.exec_cli = exec_cli
        self.run_id = run_id
        self.device = device
        self.max_calls = max_calls
        self.journal = journal
        self.calls = 0
        self.trace = []
        self.limit_hit = False
        self.last_rows = None
        self.started_takes = set()
        self.first_failure = None

    def _run_cli(self, argv):
        pre = ['--device', self.device] if self.device else []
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
                return ['wait-stable', str(ms), '--timeout', str(tmo)], 'still:%dms' % ms, 'wait'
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
            elif act in ('logs', 'up', 'down'):
                raise ValueError('svc %s requires a service name' % act)
            if act == 'logs' and args.get('tail') is not None:
                argv += ['--tail', str(_int(args['tail'], 'tail', 1, 200))]
            return argv, '%s%s' % (act, (':' + name) if name else ''), 'svc'

        if op == 'take':
            act = _str(args.get('action', 'start'), 'action', 16)
            if act not in TAKE_ACTIONS:
                raise ValueError('take action must be start or stop')
            if act == 'start':
                argv = ['record', '--background']
                if args.get('seconds') is not None:
                    argv += ['--seconds', str(_num(args['seconds'], 'seconds', 1, 120))]
                if args.get('video', True):
                    argv.append('--video')
                return argv, 'start', 'take-start'
            d = _str(args.get('dir'), 'dir', 512)
            if d not in self.started_takes:
                raise ValueError('take stop accepts only a directory returned by take(action="start") in this run')
            return ['record', '--stop', d], 'stop', 'take-stop'

        raise ValueError('operation %r is not allowed by the run broker' % (op,))

    def handle(self, req):
        if not isinstance(req, dict) or req.keys() - {'op', 'args'}:
            return {'ok': False, 'error': 'usage', 'message': 'expected an operation and typed arguments'}
        if self.first_failure:
            return {'ok': False, 'error': 'run-stopped', 'message': 'the run stopped at its first failed call'}
        op = req.get('op')
        args = req.get('args') if 'args' in req else {}
        if self.calls >= self.max_calls:
            self.limit_hit = True
            return {'ok': False, 'error': 'call-limit', 'message': 'exceeded %d inner calls in one run' % self.max_calls}
        self.calls += 1
        seq = self.calls
        t0 = time.monotonic()
        try:
            argv, target, kind = self._translate(op, args)
        except ValueError as e:
            dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
            entry = {'verb': str(op), 'target': '', 'ms': dt_ms, 'settled': None, 'ok': False}
            entry['verb'] = entry['verb'][:40]
            self.trace.append(entry)
            self.first_failure = {'call': entry, 'error': 'usage', 'message': str(e)}
            if self.journal:
                append_journal({'ts': time.time(), 'kind': 'run_call', 'run_id': self.run_id, 'seq': seq,
                                'device': self.device, 'verb': entry['verb'], 'target': '', 'ms': dt_ms,
                                'settled': None, 'ok': False, 'error': 'usage'})
            return {'ok': False, 'error': 'usage', 'message': str(e)}

        res = self._run_cli(argv)
        dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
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

        if kind == 'take-start' and ok and isinstance(res.get('out'), str):
            self.started_takes.add(res['out'])
        if kind == 'look' and not args.get('image'):
            res = {k: v for k, v in res.items() if k not in ('png_b64', 'path')}
        else:
            res = {k: v for k, v in res.items() if k != 'png_b64'}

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
            if fail_rows is None and op not in ('rows', 'svc'):
                try:
                    snap = self._run_cli(['look', '--only', 'all'])
                    if snap.get('ok'):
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
        _send({'op': op, 'args': {k: v for k, v in kwargs.items() if v is not None}})
        res = _recv()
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

_ns = {'__builtins__': __builtins__, 'd': Device(), 'DeviceError': DeviceError}
try:
    exec(compile(_boot['script'], '<run>', 'exec'), _ns)
    sys.stdout.flush()
    _send({'done': True, 'ok': True})
except DeviceError as e:
    sys.stdout.flush()
    _send({'done': True, 'ok': False, 'error': (e.result or {}).get('error', 'device-error'), 'message': str(e)})
    sys.exit(1)
except BaseException as e:
    sys.stdout.flush()
    # loop r14 (root ruling 2): a script's own exception is one class, `script-error`, with the Python class beside it in `exception`
    info = {'done': True, 'ok': False, 'error': 'script-error', 'exception': type(e).__name__,
            'message': str(e) or 'the script raised %s' % type(e).__name__}
    if isinstance(e, SyntaxError):
        info.update(message=e.msg, line=e.lineno)
    _send(info)
    sys.exit(1)
"""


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
        return failure('busy', 'run limit: %d device(s) up, %d run(s) active; wait for one' % (detail, detail), limit=detail)
    if detail is None:
        return failure('busy', 'device busy: another script is starting here', device=device)
    since = time.strftime('%H:%M:%SZ', time.gmtime(detail['started']))
    return failure('busy', 'device busy: script %s running since %s' % (detail['run_id'], since), device=device,
                   running={'run_id': detail['run_id'], 'since': since, 'elapsed_s': max(0, int(time.time() - detail['started']))})


def run_script(script, exec_cli, *, multi_user=False, device=None, timeout=DEFAULT_TIMEOUT_S,
               out_tokens=DEFAULT_OUT_TOKENS, max_calls=MAX_CALLS, cpu_s=RLIMIT_CPU_S,
               as_bytes=RLIMIT_AS_BYTES, nproc_limit=RLIMIT_NPROC_MAX,
               policy_file=RUN_POLICY_FILE, bwrap_copy=BWRAP_COPY, bwrap_stock=BWRAP_STOCK,
               journal=True, wait=0.0, devices_up=1, on_start=None):
    """Execute SCRIPT inside the bubblewrap sandbox against a typed broker, enforcing all limits and lock."""
    if not isinstance(script, str) or not script.strip():
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'script must be non-empty Python text'}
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

    allowed, reason, _src = policy_status(multi_user, policy_file)
    if not allowed:
        return failure('disabled', reason)

    bwrap_bin, check_res = selfcheck(bwrap_copy=bwrap_copy, bwrap_stock=bwrap_stock)
    if not bwrap_bin:
        return failure('sandbox-unavailable',
                       'sandbox selfcheck failed (no unsandboxed fallback): %s' % check_res.get('error', 'unknown'),
                       next=check_res.get('next', 'sudo frostline sandbox install'))

    # One run per member and device at a time (flock per device); at most `devices_up` runs of the member at once
    run_id = 'r-' + secrets.token_hex(6)
    locks, busy = acquire_run_locks(device, devices_up, run_id, wait)
    if locks is None:
        return busy_result(device, busy, failure)
    if on_start is not None:
        on_start()
    try:
        broker = Broker(exec_cli, run_id=run_id, device=device, max_calls=max_calls, journal=journal)
        parent_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        os.set_inheritable(child_sock.fileno(), True)
        t0 = time.monotonic()

        try:
            with seccomp_program() as filter_fd:
                cmd = bwrap_argv(bwrap_bin, filter_fd, sock_fd=child_sock.fileno())
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        pass_fds=(child_sock.fileno(), filter_fd), start_new_session=True)
        except OSError as error:
            parent_sock.close()
            return failure('sandbox-unavailable', str(error))
        finally:
            child_sock.close()

        # Feed guest harness on stdin and close it immediately
        try:
            proc.stdin.write(GUEST_HARNESS.encode('utf-8'))
            proc.stdin.close()
        except BrokenPipeError:
            pass

        out_box = []
        t_out = threading.Thread(target=lambda: out_box.append(_read_capped(proc.stdout, out_cap)), daemon=True)
        t_err = threading.Thread(target=_read_capped, args=(proc.stderr, 0), daemon=True)
        t_out.start()
        t_err.start()

        final_msg = None
        timed_out = False
        limits = {'as_bytes': as_bytes, 'cpu_s': cpu_s, 'fsize': RLIMIT_FSIZE_BYTES, 'nproc': nproc_limit, 'nice': 10}

        def _broker_loop():
            nonlocal final_msg
            try:
                send_frame(parent_sock, {'script': script, 'limits': limits})
                while True:
                    req = recv_frame(parent_sock, MAX_REQ_BYTES)
                    if req is None:
                        break
                    if isinstance(req, dict) and req.get('done') is True:
                        final_msg = req
                        break
                    reply = broker.handle(req)
                    send_frame(parent_sock, reply)
            except ValueError:
                final_msg = {'ok': False, 'error': 'protocol-error', 'message': 'invalid broker frame'}
            except OSError:
                pass
            finally:
                try:
                    parent_sock.close()
                except OSError:
                    pass

        t_brk = threading.Thread(target=_broker_loop, daemon=True)
        t_brk.start()

        deadline = t0 + timeout
        while proc.poll() is None:
            rem = deadline - time.monotonic()
            if rem <= 0:
                timed_out = True
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                break
            time.sleep(min(0.05, rem))

        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait(timeout=5)
        try:
            parent_sock.close()
        except OSError:
            pass
        t_brk.join(timeout=max(0, deadline - time.monotonic()) if timed_out else 2)
        if t_brk.is_alive():
            def release_after_broker(held):
                t_brk.join()
                held.release()

            threading.Thread(target=release_after_broker, args=(locks,), daemon=True).start()
            locks = None
        t_out.join(timeout=2)
        t_err.join(timeout=2)

        wall_ms = round((time.monotonic() - t0) * 1000.0, 1)
        raw_out, truncated = out_box[0] if out_box else (b'', False)
        stdout_text = raw_out.decode('utf-8', errors='ignore')

        rc = proc.returncode
        ok = (not timed_out and rc == 0 and final_msg is not None and final_msg.get('ok') is True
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
            elif isinstance(final_msg, dict) and final_msg.get('error'):
                failure = _script_failure(final_msg)
                err_kind, err_msg, exception = failure['error'], failure['message'], failure.get('exception')
            else:
                err_kind = 'script-error'
                err_msg = 'guest exited %d without a completion record' % rc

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
            append_journal(jrow)
        return result
    finally:
        if locks is not None:
            locks.release()


def format_run_human(out):
    lines = []
    if out.get('stdout'):
        lines.append(out['stdout'].rstrip('\n'))
    trace = out.get('trace') or []
    if trace:
        lines.append('--- trace (%d calls, %g ms) ---' % (out.get('calls', len(trace)), out.get('wall_ms', 0)))
        for t in trace:
            st = 'settled' if t.get('settled') else ('ok' if t.get('ok') else 'FAIL')
            lines.append('  %-8s %-30s %6.1fms  %s' % (t['verb'], (t.get('target') or '')[:30], t.get('ms', 0), st))
    if out.get('truncated'):
        lines.append('Output truncated within the run budget.')
    if not out.get('ok'):
        lines.append('x %s: %s' % (out.get('error', 'error'), out.get('message', '')))
        for r in (out.get('rows') or [])[:20]:
            import frostline_look as LK
            lines.append(LK.format_row(r))
    return '\n'.join(lines)
