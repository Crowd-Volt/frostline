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


MS_REMOUNT = 32
STATE_FS = b'frostline-state'


def open_entry(base: str, parts: tuple[str, ...], kind: str, owner: int) -> int | None:
    """An O_PATH descriptor of base/parts, no component followed, the last one a `dir` or a `file` owned by owner; None when an
    entry is absent."""
    fd = None
    try:
        fd = os.open(base, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        for i, p in enumerate(parts):
            if p in ('', '.', '..') or '/' in p or '\0' in p:
                raise Refused('bad component %r' % p)
            last = i == len(parts) - 1
            flags = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC | (os.O_DIRECTORY if (not last or kind == 'dir') else 0)
            nfd = os.open(p, flags, dir_fd=fd)
            os.close(fd)
            fd = nfd
        st = os.fstat(fd)
        shaped = stat.S_ISDIR(st.st_mode) if kind == 'dir' else stat.S_ISREG(st.st_mode)
        if not shaped or st.st_uid != owner:
            raise Refused('%s is not the account\'s own %s' % (os.path.join(base, *parts), kind))
        result, fd = fd, None
        return result
    except FileNotFoundError:
        return None
    except OSError as error:
        raise Refused('cannot open %s: %s' % (os.path.join(base, *parts), os.strerror(error.errno or 0))) from error
    finally:
        if fd is not None:
            os.close(fd)


def confine_state(lc, state: str, owner: int, entries, masks=()) -> list[str]:
    """Show at `state` only the listed entries: a read-only tmpfs over it, and each entry bound back from the state below, its own
    mounts with it (later mounts under a bound entry still arrive: a bind of a slave mount is a slave). A name made at the state
    after this, a sibling device's or a run's, is under the tmpfs and never seen. Entries, in order:
      (dir|file, parts, required[, source parts])  bind state/source (default: parts) at parts
      (cover, parts)                               an empty tmpfs over a folder of a bound entry (its own entries bound into it after)
      (link, parts, target)                        a symbolic link to target
    A placeholder is only ever made on this tmpfs or a cover, never in a bound folder. Each of `masks` (a name at the state) gets the
    empty read-only frostline-nsguard tmpfs the core looks for. Every tmpfs made here is read-only at the end. -> the entries bound."""
    pinned = []
    try:
        for kind, parts, *rest in entries:
            if kind not in ('dir', 'file'):
                pinned.append((kind, parts, rest, None))
                continue
            required, source = rest[0], tuple(rest[1]) if len(rest) > 1 else parts
            fd = open_entry(state, source, kind, owner)
            if fd is None:
                if required:
                    raise Refused('%s is missing' % os.path.join(state, *source))
                continue
            pinned.append((kind, parts, rest, fd))
        ours = [state]   # the tmpfs mounts made here, each made read-only at the end

        group = os.stat(state).st_gid
        # the account's own, as the state folder is (0700): the runner refuses a state root that is not
        tmpfs_opts = f'nr_inodes=4096,mode=0700,uid={owner},gid={group}'

        def mount_tmpfs(place, size) -> None:
            check_errno(lc.mount(STATE_FS, place.encode(), b'tmpfs', MS_NOSUID | MS_NODEV | MS_NOEXEC,
                                 f'size={size},{tmpfs_opts}'.encode()), 'cover ' + place)
            ours.append(place)

        bound = []

        def on_ours(place) -> bool:
            """the nearest mount made here that holds `place` is one of our tmpfs mounts (not a bound folder)"""
            holders = [top for top in ours + bound if place.startswith(top + '/')]
            return bool(holders) and max(holders, key=len) in ours

        def pin(parts, kind, create) -> int:
            """an O_PATH fd on state/parts, walked one name at a time without following a link (a link planted in a shared
            folder never moves where an entry lands); with `create`, an absent folder or the entry itself is made, only on a tmpfs
            of ours, else it must be of the entry's kind"""
            d = os.open(state, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                for i, name in enumerate(parts[:-1]):
                    here = os.path.join(state, *parts[:i + 1])
                    try:
                        nd = os.open(name, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=d)
                    except FileNotFoundError:
                        if not create or not on_ours(here):
                            raise Refused(f'{here} would be made in a bound folder')
                        os.mkdir(name, 0o700, dir_fd=d)
                        os.chown(name, owner, group, dir_fd=d, follow_symlinks=False)
                        nd = os.open(name, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=d)
                    except OSError:
                        raise Refused(f'{here} is not a plain folder') from None
                    os.close(d)
                    d = nd
                place = os.path.join(state, *parts)
                try:
                    os.stat(parts[-1], dir_fd=d, follow_symlinks=False)
                except FileNotFoundError:
                    if not create or not on_ours(place):
                        raise Refused(f'{place} would be made in a bound folder')
                    if kind == 'dir':
                        os.mkdir(parts[-1], 0o700, dir_fd=d)
                    else:
                        os.close(os.open(parts[-1], os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                                         dir_fd=d))
                    os.chown(parts[-1], owner, group, dir_fd=d, follow_symlinks=False)
                fd = os.open(parts[-1], os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=d)
            finally:
                os.close(d)
            st = os.fstat(fd)
            if not (stat.S_ISDIR(st.st_mode) if kind == 'dir' else stat.S_ISREG(st.st_mode)):
                os.close(fd)
                raise Refused(f'{os.path.join(state, *parts)} is in the way')
            return fd

        def at(fd) -> bytes:
            return f'/proc/self/fd/{fd}'.encode()

        mount_tmpfs(state, '64k')
        covers = []
        for kind, parts, rest, fd in pinned:
            place = os.path.join(state, *parts)
            if kind == 'cover':
                if on_ours(place):   # nothing is made in it: it is covered
                    raise Refused(f'{place} is not a folder of a bound entry')
                try:
                    target = pin(parts, 'dir', False)
                except Refused:
                    raise Refused(f'{place} is not a folder of a bound entry') from None
                try:
                    check_errno(lc.mount(STATE_FS, at(target), b'tmpfs', MS_NOSUID | MS_NODEV | MS_NOEXEC,
                                         f'size=16k,{tmpfs_opts}'.encode()), 'cover ' + place)
                finally:
                    os.close(target)
                ours.append(place)
                covers.append(parts)
            elif kind == 'link':
                if not on_ours(place):
                    raise Refused(f'{place} cannot be a link here')
                parent = pin(parts[:-1], 'dir', True) if len(parts) > 1 else os.open(state, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
                try:
                    os.symlink(rest[0], parts[-1], dir_fd=parent)
                    os.chown(parts[-1], owner, group, dir_fd=parent, follow_symlinks=False)
                except FileExistsError:
                    raise Refused(f'{place} cannot be a link here') from None
                finally:
                    os.close(parent)
            else:
                target = pin(parts, kind, True)
                try:
                    check_errno(lc.mount(at(fd), at(target), None, MS_BIND | MS_REC, None), 'bind ' + place)
                finally:
                    os.close(target)
                bound.append(place)
        for name in masks:
            place = os.path.join(state, name)
            os.mkdir(place, 0o755)
            check_errno(lc.mount(b'frostline-nsguard', place.encode(), b'tmpfs', MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC,
                                 b'size=4k,nr_inodes=2,mode=0555'), 'mask ' + place)
        check_errno(lc.mount(STATE_FS, state.encode(), None, MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC, None),
                    f'make {state} read-only')
        for parts in covers:   # walked again: the cover is the mount on top there now
            target = pin(parts, 'dir', False)
            try:
                check_errno(lc.mount(STATE_FS, at(target), None, MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC, None),
                            f'make {os.path.join(state, *parts)} read-only')
            finally:
                os.close(target)
        return bound
    finally:
        for *_, fd in pinned:
            if fd is not None:
                os.close(fd)


def inside(uid):
    """True when /run/user/<uid> is this helper's empty tmpfs (the caller is already in a guarded namespace)."""
    p = '/run/user/%d' % uid
    try:
        st = os.statvfs(p)
        return os.environ.get(MARK) == '1' and not os.listdir(p) and bool(st.f_flag & os.ST_RDONLY)
    except OSError:
        return not os.path.exists('/run/user') and os.environ.get(MARK) == '1'
