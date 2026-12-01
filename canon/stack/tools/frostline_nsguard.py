#!/usr/bin/env python3
"""frostline_nsguard.py (lab 3 v142, F1): run the caller's guarded tree in a private mount namespace where the service user's
own unguarded listeners cannot be reached. Run as root through one sudoers entry (install.sh), like frostline_mount.py:

    sudo -n /usr/bin/python3 -B STACK/tools/frostline_nsguard.py run [--env-file FILE] -- PROGRAM [ARGS...]
    sudo -n /usr/bin/python3 -B STACK/tools/frostline_nsguard.py tree [--env-file FILE] -- PROGRAM [ARGS...]
    sudo -n /usr/bin/python3 -B STACK/tools/frostline_nsguard.py check      (exit 0 when the caller is already inside)

Why: the Landlock guard limits writes, abstract sockets and signals, but not connect() on a path socket. The service user's
systemd user manager (/run/user/<uid>/systemd/private, the session bus) starts any command as that user with no guard.

What it does, in order (any failure = exit 2, one line on stderr, nothing run):
 1. Caller = SUDO_UID / SUDO_GID (numeric, not 0, a passwd entry). Real and effective uid must be 0.
 2. argv shape: `run|tree [--env-file FILE] -- PROGRAM ARGS...`; PROGRAM is one of ALLOWED_PROGRAMS (root-owned, not
    group/other writable). Nothing else on the command line is interpreted. `run` (frostline exec) sets no-new-privileges
    after the drop. `tree` (a launch unit: worker + runner + app) does not: the unguarded runner in it still calls the kit's
    own sudo helpers (for example killrun.py). The host supervisor performs view mounts; every guarded
    process in the tree gets no-new-privileges from the Landlock guard itself. Either way the caller ends with no more
    rights than its own sudoers entry gives it outside.
 3. --env-file: only /run/user/<caller uid>/frostline-nsguard/nsguard-env-<pid>-<8 hex>.json (REVIEW-7 N1), opened one
    directory fd at a time with O_NOFOLLOW (directories owned by the caller, the last 0700); a regular file owned by the
    caller, one link, unlinked the moment it is open, then mode 0600, at most 1 MiB, a JSON object of strings. It becomes
    PROGRAM's whole environment. Without it: PATH and LANG only. /run/user/<uid> is hidden in every guarded tree from its
    start, so no guarded guest can read an exec's environment.
 4. unshare(CLONE_NEWNS), propagation slave on / (host mounts come in, none go out), then an empty read-only tmpfs (nosuid,nodev,noexec) over each HIDE entry
    that exists: the targets come from this file, the caller's uid, its passwd home and STATE (/etc/frostline/state, root's),
    never from the command line. Caller-owned targets are opened one component at a time with O_NOFOLLOW, checked on the
    descriptor (a directory owned by the caller) and mounted through /proc/self/fd/N. Socket files get the inaccessible
    socket bound over them.
 5. Enter a Landlock domain. ABI 6 and newer scope signals. Older ABIs also need a file-read rule to establish the process
    boundary. From ABI 2, allow cross-directory rename and link beneath / so guest confinement can stack and apply its
    own restrictions. Linux disallows creating or changing mounts inside either device domain.
 6. Drop: ambient capabilities cleared (`run`: the bounding set too), setgroups([]), setresgid, setresuid to the caller;
    then checks that every uid/gid is the caller's, no supplementary groups, the capability sets are 0 (`tree`: all but the
    bounding set, which a setuid sudo in the tree needs) and setuid(0) fails.
 7. `run`: prctl(PR_SET_NO_NEW_PRIVS); then chdir back to the caller's directory (or / if it is gone), exec PROGRAM.
The caller is not root in the new namespace, so it cannot unmount what was hidden; an outside process's /proc/PID/root and
/proc/PID/ns are refused to guarded code by Landlock's ptrace rule (MEASURED lab 3 v142).

Invariant of `tree` mode (REVIEW-7 N3): it sets no no-new-privileges and keeps the bounding set, so an UNGUARDED process in a
launch tree (the runner, the DNS front, the opt-in flmslc clang that compiles app shader source) can run the service user's
sudoers entries: exactly SUDO_HELPERS below, the same rights it has outside the namespace. None of them can undo the hiding:
frostline_mount.py mounts and unmounts only prefix/view mount points of its own, killrun.py and stallsnap.py act on processes,
sigtrace.sh traces one; this helper builds a new namespace and never unmounts. umount2() of a hiding mount is EPERM (the caller
is not root here) and the caller ends as its own uid. So code that breaks out of an unguarded in-tree process stays the
service uid inside this namespace, with no user manager and no bus (MEASURED REVIEW-7). Keep it so: a new sudo helper, or a
new unguarded program in the launch tree that parses untrusted input, must be checked against this before it is added;
tests/test_nsguard.py pins the sudoers list (SudoersInvariant).

Hiding is a snapshot (REVIEW-7 N5): a HIDE target created after a tree started is not hidden in it. /run/user/<uid> (the
user manager, the buses' user side, exec's env files) always exists before a launch. STATE/dispatch and STATE/view may be
created later: this helper creates STATE/view (0700, the caller's) before it hides anything (precreate); STATE/dispatch is
left to the dispatcher (#768), which refuses any no-new-privileges caller, and every guarded process is one.
"""
import ctypes
import json
import os
import pwd
import re
import stat
import sys

ALLOWED_PROGRAMS = ('/usr/bin/python3', '/usr/bin/env')
# REVIEW-7 N3: the sudoers entries install.sh gives the service user (the tree-mode invariant above was checked for these)
SUDO_HELPERS = ('stack/tools/killrun.py', 'stack/tools/frostline_mount.py', 'stack/tools/frostline_nsguard.py',
                'stack/tools/stallsnap.py', 'stack/tools/sigtrace.sh')
STATE_FILE = '/etc/frostline/state'
ENV_MAX = 1 << 20
MARK = 'FROSTLINE_NSGUARD'
LANDLOCK_CREATE, LANDLOCK_ADD, LANDLOCK_RESTRICT = 444, 445, 446
LANDLOCK_ABI_QUERY, LANDLOCK_PATH_BENEATH = 1, 1
LANDLOCK_READ_FILE, LANDLOCK_REFER, LANDLOCK_SIGNAL_SCOPE = 1 << 2, 1 << 13, 1 << 1
CLONE_NEWNS, MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC, MS_BIND, MS_REC, MS_PRIVATE, MS_SLAVE = (
    0x20000, 1, 2, 4, 8, 4096, 16384, 1 << 18, 1 << 19)
PR_CAPBSET_DROP, PR_SET_NO_NEW_PRIVS, PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL = 24, 38, 47, 4
INACCESSIBLE_SOCK = '/run/systemd/inaccessible/sock'


class Refused(Exception):
    pass


CORE_RUN_DIR = '/run/frostline'   # frostline-core.socket's directory (tmpfiles and install.sh make it, root 0755)


def hide_list_personal(uid: int, home: str, state: str) -> list[tuple[str, str, tuple[str, ...], int | None]]:
    """The launcher's list (tenancy P2): the user manager and buses, the core's socket folder, the state's private folders. The
    account's home folder and the core's staging were hidden by the supervisor (frostline_launch.py), whose namespace this one copies."""
    out = [('dir', '/run/user', (str(uid),), uid),
           ('dir', '/run', ('dbus',), None),
           ('dir', '/run', ('frostline',), None),
           ('sock', '/run', ('snapd.socket',), None),
           ('sock', '/run', ('snapd-snap.socket',), None)]
    if state:   # core-io is masked once, by the supervisor (frostline_launch.py supervise), before the tree's namespace is made
        for rel in (('dispatch',), ('view',), ('control-socket',)):
            out.append(('dir', state, rel, uid))
    return out


def hide_list(uid, home, state):
    """(kind, base, relative parts, owner) for every target. owner None = a system path (root-owned parents, not checked
    per component beyond O_NOFOLLOW); otherwise the caller must own the target."""
    out = [('dir', '/run/user', (str(uid),), uid),            # user manager private socket, session bus, gpg/ssh agents
           ('dir', '/run', ('dbus',), None),                  # the system bus (nothing of ours uses it)
           ('dir', '/run', ('frostline',), None),             # the core's socket (frostline-core.socket makes it, root-owned)
           ('sock', '/run', ('snapd.socket',), None),
           ('sock', '/run', ('snapd-snap.socket',), None)]
    if home:
        for rel in (('.config', 'frostline-serve'), ('.local', 'share', 'frostline-serve'), ('.ssh',), ('.gnupg',)):
            out.append(('dir', home, rel, uid))
    if state:
        # Hide service sockets, viewer tokens, and private caller staging from the device tree.
        for rel in (('dispatch',), ('view',), ('control-socket',), ('core-io',)):
            out.append(('dir', state, rel, uid))
    return out


def parse_argv(argv):
    """-> (mode, env_file, program_argv). Refused on anything but the two shapes."""
    if argv == ['check']:
        return 'check', None, None
    if not argv or argv[0] not in ('run', 'tree'):
        raise Refused('usage: run|tree [--env-file FILE] -- PROGRAM [ARGS...] | check')
    rest, env_file = argv[1:], None
    if rest[:1] == ['--env-file']:
        if len(rest) < 2 or not rest[1].startswith('/'):
            raise Refused('--env-file needs an absolute path')
        env_file, rest = rest[1], rest[2:]
    if rest[:1] != ['--'] or len(rest) < 2:
        raise Refused('expected -- PROGRAM after the options')
    prog = rest[1:]
    if prog[0] not in ALLOWED_PROGRAMS:
        raise Refused('program not allowed: %s (allowed: %s)' % (prog[0], ', '.join(ALLOWED_PROGRAMS)))
    st = os.stat(prog[0])
    if st.st_uid != 0 or st.st_mode & 0o022 or not stat.S_ISREG(st.st_mode):
        raise Refused('program is not a root-owned, non-writable file: %s' % prog[0])
    return argv[0], env_file, prog


def caller():
    try:
        uid, gid = int(os.environ['SUDO_UID']), int(os.environ['SUDO_GID'])
    except (KeyError, ValueError):
        raise Refused('SUDO_UID/SUDO_GID missing or not numeric (run through sudo)')
    if uid == 0 or gid == 0:
        raise Refused('caller is root; nothing to drop to')
    try:
        pw = pwd.getpwuid(uid)
    except KeyError:
        raise Refused('caller uid %d has no passwd entry' % uid)
    return uid, gid, pw.pw_dir


ENV_DIR = 'frostline-nsguard'   # /run/user/<uid>/frostline-nsguard (frostline_exec.nsguard_env_dir)
ENV_NAME = re.compile(r'nsguard-env-[0-9]+-[0-9a-f]{8}\.json')


def _owned_dir(path_or_name, uid, dir_fd=None, mode=None):
    fd = os.open(path_or_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    st = os.fstat(fd)
    if st.st_uid != uid or (mode is not None and stat.S_IMODE(st.st_mode) != mode):
        os.close(fd)
        raise Refused('env file directory %s is not %sowned by the caller' % (path_or_name, 'mode %o and ' % mode if mode else ''))
    return fd


def read_env_file(path, uid, runtime='/run/user'):
    """REVIEW-7 N1: only <runtime>/<uid>/frostline-nsguard/nsguard-env-<pid>-<8 hex>.json, walked one directory fd at a time
    with O_NOFOLLOW (each directory owned by the caller, the last one 0700). Every guarded tree hides <runtime>/<uid> from its
    start, so a guarded guest cannot read it. The file is unlinked (through the directory fd) as soon as it is open and owned
    by the caller, before its content is checked, so it never outlives this helper."""
    want = os.path.join(runtime, str(uid), ENV_DIR)
    d, name = os.path.split(path)
    if d != want or not ENV_NAME.fullmatch(name):
        raise Refused('env file must be %s/nsguard-env-<pid>-<8 hex>.json' % want)
    dfd = fd = None
    try:
        try:
            rfd = _owned_dir(os.path.join(runtime, str(uid)), uid)
            try:
                dfd = _owned_dir(ENV_DIR, uid, dir_fd=rfd, mode=0o700)
            finally:
                os.close(rfd)
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
        except OSError as e:
            raise Refused('env file: %s' % e.strerror)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Refused('env file is not a regular file')
        if st.st_uid != uid:
            raise Refused('env file is not owned by the caller')
        if st.st_nlink != 1:
            raise Refused('env file has %d links' % st.st_nlink)
        try:
            os.unlink(name, dir_fd=dfd)
        except OSError:
            pass
        if stat.S_IMODE(st.st_mode) != 0o600:
            raise Refused('env file mode is %o, not 600' % stat.S_IMODE(st.st_mode))
        if st.st_size > ENV_MAX:
            raise Refused('env file larger than %d bytes' % ENV_MAX)
        data = os.read(fd, ENV_MAX + 1)
    finally:
        for x in (fd, dfd):
            if x is not None:
                os.close(x)
    try:
        env = json.loads(data.decode())
    except (UnicodeDecodeError, ValueError):
        raise Refused('env file is not JSON')
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) and k and '=' not in k and '\0' not in k + v
                                            for k, v in env.items()):
        raise Refused('env file must be a JSON object of strings')
    return env


def state_root():
    try:
        st = os.lstat(STATE_FILE)
        if st.st_uid != 0 or st.st_mode & 0o022 or not stat.S_ISREG(st.st_mode):
            raise Refused('invalid state configuration')
        with open(STATE_FILE) as state_file:
            state = state_file.read().strip()
        if not state.startswith('/') or os.path.realpath(state) != state:
            raise Refused('state directory must be canonical')
        return state
    except FileNotFoundError:
        return None


MANDATORY_STATE_HIDES = ('view', 'control-socket', 'core-io')


def open_target(base, parts, owner, want_dir, *, mandatory: bool = False):
    """Pin a target with O_PATH without following its components."""
    fd = None
    try:
        fd = os.open(base, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        for i, p in enumerate(parts):
            if p in ('', '.', '..') or '/' in p:
                raise Refused('bad component %r' % p)
            last = i == len(parts) - 1
            flags = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC | (os.O_DIRECTORY if (not last or want_dir) else 0)
            nfd = os.open(p, flags, dir_fd=fd)
            os.close(fd)
            fd = nfd
        st = os.fstat(fd)
        ok = stat.S_ISDIR(st.st_mode) if want_dir else stat.S_ISSOCK(st.st_mode)
        if not ok or (owner is not None and st.st_uid != owner) or (mandatory and stat.S_IMODE(st.st_mode) != 0o700):
            if mandatory:
                raise Refused('invalid mandatory hide target ' + os.path.join(base, *parts))
            return None
        result, fd = fd, None
        return result
    except OSError as error:
        if mandatory:
            raise Refused('cannot pin mandatory hide target ' + os.path.join(base, *parts)) from error
        return None
    finally:
        if fd is not None:
            os.close(fd)


def libc():
    lc = ctypes.CDLL(None, use_errno=True)
    lc.syscall.restype = ctypes.c_long
    lc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p]
    return lc


def check_errno(rc, what):
    if rc != 0:
        e = ctypes.get_errno()
        raise Refused('%s: %s' % (what, os.strerror(e)))


class ScopeRuleset(ctypes.Structure):
    _fields_ = [
        ('handled_access_fs', ctypes.c_uint64),
        ('handled_access_net', ctypes.c_uint64),
        ('scoped', ctypes.c_uint64),
    ]


class PathBeneath(ctypes.Structure):
    _pack_ = 1
    _fields_ = [('allowed_access', ctypes.c_uint64), ('parent_fd', ctypes.c_int32)]


def landlock_abi(lc: ctypes.CDLL) -> int:
    abi = lc.syscall(LANDLOCK_CREATE, None, ctypes.c_size_t(0), ctypes.c_uint(LANDLOCK_ABI_QUERY))
    if abi <= 0:
        raise Refused(f'Landlock is unavailable: {os.strerror(ctypes.get_errno())}')
    return abi


def isolate(lc: ctypes.CDLL, abi: int, abstract_sockets: bool = False) -> None:
    """Apply the device domain while the namespace helper still has CAP_SYS_ADMIN."""
    # REFER is initially denied on each filesystem layer, including a scope
    # layer when the guest later stacks its own filesystem rules on top.
    rights = LANDLOCK_REFER if abi >= 2 else 0
    if abi >= 6:
        attr = ScopeRuleset(rights, 0, LANDLOCK_SIGNAL_SCOPE | int(abstract_sockets))   # bit 0: abstract unix sockets
    else:
        rights |= LANDLOCK_READ_FILE
        attr = ctypes.c_uint64(rights)
    ruleset = lc.syscall(LANDLOCK_CREATE, ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint(0))
    if ruleset < 0:
        check_errno(ruleset, 'create Landlock device ruleset')
    try:
        root = os.open('/', os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            rule = PathBeneath(rights, root)
            check_errno(lc.syscall(LANDLOCK_ADD, ctypes.c_int(ruleset), ctypes.c_int(LANDLOCK_PATH_BENEATH),
                                   ctypes.byref(rule), ctypes.c_uint(0)), 'allow device filesystem rights below /')
        finally:
            os.close(root)
        check_errno(lc.syscall(LANDLOCK_RESTRICT, ctypes.c_int(ruleset), ctypes.c_uint(0)), 'enter Landlock device domain')
    finally:
        os.close(ruleset)


def precreate(state, uid, gid, names=MANDATORY_STATE_HIDES):
    """Publish private mountpoints directly with their final owner and mode."""
    made = []
    try:
        sfd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as error:
        raise Refused('cannot pin state directory for mandatory hides') from error
    original_uid, original_gid = os.geteuid(), os.getegid()
    original_umask = os.umask(0o077)
    try:
        if os.fstat(sfd).st_uid != uid:
            raise Refused('invalid state owner for mandatory hides')
        os.setegid(gid)
        os.seteuid(uid)
        for name in names:
            try:
                os.mkdir(name, 0o700, dir_fd=sfd)
            except FileExistsError:
                continue
            made.append(name)
    except OSError as error:
        raise Refused('cannot create mandatory hide targets') from error
    finally:
        os.seteuid(original_uid)
        os.setegid(original_gid)
        os.umask(original_umask)
        os.close(sfd)
    return made


def hide(lc, uid, home, state, personal: bool = False):
    check_errno(lc.unshare(CLONE_NEWNS), 'unshare(CLONE_NEWNS)')
    # slave, not private: host mounts (the kit's frostline_mount.py makes the device's view/prefix mounts in the host
    # namespace) arrive here; nothing mounted here (the hiding mounts) goes back out.
    check_errno(lc.mount(b'none', b'/', None, MS_REC | MS_SLAVE, None), 'mount --make-rslave /')
    hidden = []
    # The core's socket directory is masked in every guarded tree: made here (root's, empty) when it does not exist yet,
    # so a tree started before the core's socket unit created it can never see the socket appear later.
    if not personal:
        try:
            os.mkdir(CORE_RUN_DIR, 0o755)
        except FileExistsError:
            pass
    for kind, base, parts, owner in (hide_list_personal if personal else hide_list)(uid, home, state):
        mandatory = (base == state and len(parts) == 1 and parts[0] in MANDATORY_STATE_HIDES)
        fd = open_target(base, parts, owner, kind == 'dir', mandatory=mandatory)
        if fd is None:
            continue
        try:
            tgt = ('/proc/self/fd/%d' % fd).encode()
            if kind == 'dir':
                check_errno(lc.mount(b'frostline-nsguard', tgt, b'tmpfs', MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC,
                                     b'size=4k,nr_inodes=2,mode=0555'), 'hide ' + os.path.join(base, *parts))
            else:
                if not os.path.exists(INACCESSIBLE_SOCK):
                    raise Refused('no %s to cover %s' % (INACCESSIBLE_SOCK, os.path.join(base, *parts)))
                check_errno(lc.mount(INACCESSIBLE_SOCK.encode(), tgt, None, MS_BIND, None), 'hide ' + os.path.join(base, *parts))
            hidden.append(os.path.join(base, *parts))
        finally:
            os.close(fd)
    return hidden


def caps_zero(sets=('CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb')):
    s = open('/proc/self/status').read()
    return all(int(line.split()[1], 16) == 0 for line in s.splitlines() if line.split(':')[0] in sets)


def drop(lc, uid, gid, nnp=True):
    # `tree` keeps the bounding set: a setuid sudo in the tree gets no capabilities without it ("unable to change to root
    # gid", MEASURED lab 3). Permitted, effective, inheritable and ambient are 0 in both modes.
    for cap in range(64 if nnp else 0):
        if lc.prctl(PR_CAPBSET_DROP, cap, 0, 0, 0) != 0 and ctypes.get_errno() != 22:   # EINVAL = past the last cap
            raise Refused('PR_CAPBSET_DROP %d: %s' % (cap, os.strerror(ctypes.get_errno())))
    lc.prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL, 0, 0, 0)
    os.setgroups([])
    os.setresgid(gid, gid, gid)
    os.setresuid(uid, uid, uid)
    if os.getresuid() != (uid, uid, uid) or os.getresgid() != (gid, gid, gid) or os.getgroups():
        raise Refused('uid/gid switch did not hold')
    try:
        os.setuid(0)
        raise Refused('setuid(0) still works after the drop')
    except PermissionError:
        pass
    if not caps_zero() if nnp else not caps_zero(('CapInh', 'CapPrm', 'CapEff', 'CapAmb')):
        raise Refused('capabilities left after the drop')
    if nnp:
        check_errno(lc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), 'no_new_privs')


def inside(uid):
    """True when /run/user/<uid> is this helper's empty tmpfs (the caller is already in a guarded namespace)."""
    p = '/run/user/%d' % uid
    try:
        st = os.statvfs(p)
        return os.environ.get(MARK) == '1' and not os.listdir(p) and bool(st.f_flag & os.ST_RDONLY)
    except OSError:
        return not os.path.exists('/run/user') and os.environ.get(MARK) == '1'


def main(argv):
    try:
        mode, env_file, prog = parse_argv(argv)
        if mode == 'check':
            return 0 if inside(os.getuid()) else 1
        if os.getuid() != 0 or os.geteuid() != 0:
            raise Refused('must run as root (sudo)')
        uid, gid, home = caller()
        env = read_env_file(env_file, uid) if env_file else {'PATH': '/usr/bin:/bin', 'LANG': 'C'}
        env[MARK] = '1'
        try:
            cwd = os.getcwd()
        except OSError:
            cwd = '/'
        lc = libc()
        abi = landlock_abi(lc)
        state = state_root()
        if state:
            precreate(state, uid, gid)
        hidden = hide(lc, uid, home, state)
        isolate(lc, abi)
        drop(lc, uid, gid, nnp=(mode == 'run'))
        try:
            os.chdir(cwd)
        except OSError:
            os.chdir('/')
        env.setdefault('FROSTLINE_NSGUARD_HIDDEN', ':'.join(hidden))
        os.execve(prog[0], prog, env)
    except Refused as e:
        print('frostline-nsguard: refused: %s' % e, file=sys.stderr)
        return 2
    except OSError as e:
        print('frostline-nsguard: refused: %s' % e, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
