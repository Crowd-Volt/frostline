#!/usr/bin/env python3
"""frostline_nsguard.py (lab 3 v142, F1): what a device tree cannot reach. A library: the namespace service (frostline_nsd.py,
the `tree` and `supervise` operations) hides the account's own unguarded listeners and puts the tree in a Landlock domain with it.

Why: the Landlock guard limits writes, abstract sockets and signals, but not connect() on a path socket. The account's
systemd user manager (/run/user/<uid>/systemd/private, the session bus) starts any command as that account with no guard.

hide(): an empty read-only tmpfs over each entry of hide_list() that exists (the targets come from this file, the account's uid,
its passwd home and the state folder, never from a message). Account-owned targets are opened one component at a time with
O_NOFOLLOW, checked on the descriptor and mounted through /proc/self/fd/N; socket files get the inaccessible socket bound over
them. isolate(): a Landlock domain. ABI 6 and newer scope signals; older ABIs also need a file-read rule to establish the process
boundary; from ABI 2 cross-directory rename and link beneath / stay allowed so guest confinement can stack its own restrictions.
Linux disallows creating or changing mounts inside the domain.

Hiding is a snapshot (REVIEW-7 N5): a target created after a tree started is not hidden in it. /run/user/<uid> always exists
before a launch.
"""
import ctypes
import os
import stat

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


def hide_list(uid: int, home: str, state: str) -> list[tuple[str, str, tuple[str, ...], int | None]]:
    """(kind, base, relative parts, owner) for every target; owner None = a system path. The user manager and buses, the core's
    socket folder, the state's private folders. The account's home folder and the core's staging were hidden by the supervisor
    (frostline_nsd.py), whose namespace the tree's copies."""
    out = [('dir', '/run/user', (str(uid),), uid),
           ('dir', '/run', ('dbus',), None),
           ('dir', '/run', ('frostline',), None),
           ('sock', '/run', ('snapd.socket',), None),
           ('sock', '/run', ('snapd-snap.socket',), None)]
    if state:   # core-io is masked once, by the supervisor, before the tree's namespace is made
        for rel in (('dispatch',), ('view',), ('control-socket',)):
            out.append(('dir', state, rel, uid))
    return out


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


def hide(lc, uid, home, state):
    check_errno(lc.unshare(CLONE_NEWNS), 'unshare(CLONE_NEWNS)')
    # slave, not private: the device's view/prefix mounts made in the account's namespace arrive here; nothing mounted here goes back
    check_errno(lc.mount(b'none', b'/', None, MS_REC | MS_SLAVE, None), 'mount --make-rslave /')
    hidden = []
    for kind, base, parts, owner in hide_list(uid, home, state):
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


def inside(uid):
    """True when /run/user/<uid> is this helper's empty tmpfs (the caller is already in a guarded namespace)."""
    p = '/run/user/%d' % uid
    try:
        st = os.statvfs(p)
        return os.environ.get(MARK) == '1' and not os.listdir(p) and bool(st.f_flag & os.ST_RDONLY)
    except OSError:
        return not os.path.exists('/run/user') and os.environ.get(MARK) == '1'
