#!/usr/bin/env python3
"""frostline_mount.py (canon4.11): the installed kit's privileged mount helper, run as root through one sudoers entry
(install.sh). It replaces lab 4's `sudo -n mount` STOPGAP (L4-0039 tmpfs prefix, L4-0052 read-only view)
with exactly two mount shapes, both inside the frostline state root and owned by the calling user:

  mount --bind -o ro VIEW TARGET   VIEW   = STATE/protected/views/<64 hex>/runtime-resources (a directory)
                                   TARGET = STATE/dn-<8 hex>/p/runtime-resources (an empty directory), or
                                            STATE/sr-<8 hex>/p/runtime-resources (lsd's stable simulator root, canon4.12 r18)
  tmpfs PREFIX BYTES               PREFIX = STATE/dn-<8 hex>/p (an empty directory); 256 MiB <= BYTES <= 1/4 MemTotal
  umount [-l] PATH                 PATH   = one of the two targets above, and currently a mount point

canon4.26 (canon/docs/SETUP.md, runtime image): the sealed runtime layer as a read-only squashfs image, kit-pinned (stack/setup/images.json):

  image-install KEY                stdin -> STATE/images/KEY.sqsh (root:root 0444 in a root-owned 0755 directory), sha256
                                   and size checked while it is written against the kit pin; anything else is removed again
  image-mount KEY                  mount -t squashfs -o loop,ro,nodev,nosuid STATE/images/KEY.sqsh
                                   STATE/cache/runtimes/KEY/RuntimeRoot (an empty directory owned by the calling user)
  image-umount KEY                 umount that target if it is a mount point
  image-remove KEY                 delete STATE/images/KEY.sqsh (refused while it is mounted)

There is no standalone verb for changing a forward's firewall rules.

Root only ever mounts an image whose bytes it hashed itself on the way in, so the service user cannot hand the kernel a
crafted file system: the image is root-owned after the check and is never rewritten. lab 4 L4-0243 (review #4 F1-F3): every
image step works on descriptors (see images_fd), because the service user can rename any folder under its STATE at any time.

STATE comes from /etc/frostline/state (written by install.sh), never from the caller. Every path is resolved and checked
(no symlink components, owner = SUDO_UID); anything else is refused with exit 2. lab 4 L4-0240 (review #3 R1c): the bind,
tmpfs and umount targets (and the bind source) are then opened from the state root one component at a time without following
links, checked on the descriptor, and mounted or unmounted through /proc/self/fd/N (as image_mount does), so swapping a
folder for a link between the check and the mount can no longer move the mount onto a system folder. STOPGAP (removal plan): the launch
unit's private mount namespace owns prefix mounts.
"""
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import NoReturn

HEX8, HEX64 = re.compile(r'dn-[0-9a-f]{8}'), re.compile(r'[0-9a-f]{64}')
SR8 = re.compile(r'sr-[0-9a-f]{8}')   # canon4.12 r18: lsd's stable simulator root (run.py --stable-simulator-root)
KEY = re.compile(r'ios-[0-9]+\.[0-9]+(\.[0-9]+)?(-[a-z]{1,12})?-[0-9][0-9A-Za-z]*-arm64')   # canon4.26: a runtime key (frostline_setup BUILDS)
IMAGE_PINS = Path(__file__).resolve().parents[1] / 'setup' / 'images.json'   # the kit's own (root-owned) pin table


def refuse(why: str) -> NoReturn:
    print('frostline_mount: refused: ' + why, file=sys.stderr)
    sys.exit(2)


def state_root():
    try:
        s = Path(open('/etc/frostline/state').read().strip())
    except OSError:
        refuse('no /etc/frostline/state')
    if not s.is_absolute() or os.path.realpath(s) != str(s):
        refuse('state root is not a canonical absolute path')
    return s


def owned_dir(p, uid):
    st = os.lstat(p)
    if not os.path.isdir(p) or os.path.islink(p) or st.st_uid != uid:
        refuse('%s is not a directory owned by uid %d' % (p, uid))


def canonical(p):
    p = Path(p)
    if not p.is_absolute() or os.path.realpath(p) != str(p):
        refuse('%s is not canonical (symlink component or relative)' % p)
    return p


def is_prefix(p, state):
    return p.parent.parent == state and HEX8.fullmatch(p.parent.name) and p.name == 'p'


def is_view_target(p, state):
    stable = p.parent.parent.parent == state and SR8.fullmatch(p.parent.parent.name) and p.parent.name == 'p'   # canon4.12 r18
    return p.name == 'runtime-resources' and (is_prefix(p.parent, state) or bool(stable))


SHOWN = {'apps': 'frostline-apps', 'appdata': 'appdata'}   # a device's own view of these containers: STATE/dn-*/v/<kind>/<name>
SHOWN_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,199}')
DEVICE_CACHES = ('.frostline-indium', '.frostline-indium-daemon')   # appdata.DEVICE_CACHES: a device's own caches beside its stores (an app's are in its store)
LOCK_NAME = re.compile(r'\.([A-Za-z0-9][A-Za-z0-9._-]{0,199})\.lock')   # appdata.store_lock's file for the store named in it


def appdata_entry(name: str) -> tuple[str, str, str | None] | None:
    """`DEVICE/ENTRY` -> (device, entry, the store a lock file belongs to or None), or None for anything else. A device's tree is
    shown one store (a plain name), the device's Indium cache and a store's lock file, never the device folder itself."""
    parts = name.split('/')
    if len(parts) != 2 or not SHOWN_NAME.fullmatch(parts[0]):
        return None
    if SHOWN_NAME.fullmatch(parts[1]) or parts[1] in DEVICE_CACHES:
        return parts[0], parts[1], None
    lock = LOCK_NAME.fullmatch(parts[1])
    return (parts[0], parts[1], lock[1]) if lock else None


# The caches a phone's own daemons read and write in the app's saved data on disk, not in the phone's memory (`hold`): the folder
# below STATE/appdata/<device>/<app>/geo-cache, where it lies in the phone's home, and the folder of it that stays the phone's own.
HELD_CACHES: dict[str, tuple[str, str, str | None]] = {
    'trustd': ('trustd', 'private/var/protected/trustd', 'private'),   # Apple's list of revoked certificates; private: the roots the user trusts
    'maps': ('GeoServices/Resources', 'Library/Caches/GeoServices/Resources', None),
}
HOME = 'Users/runner'   # the app's home in a phone's folder STATE/dn-<8 hex>/p


def is_held(p: Path, state: Path) -> bool:
    """STATE/dn-<8 hex>/p/Users/runner/<the home folder of one of HELD_CACHES>"""
    parts = p.relative_to(state).parts if p.is_relative_to(state) else ()
    return (len(parts) > 2 and bool(HEX8.fullmatch(parts[0])) and parts[1] == 'p'
            and '/'.join(parts[2:]) in [f'{HOME}/{rel}' for _, rel, _ in HELD_CACHES.values()])


def is_shown(p: Path, state: Path) -> bool:
    """STATE/dn-<8 hex>/v/apps/<name> or STATE/dn-<8 hex>/v/appdata/<device>/<entry>: where the host shows one entry of a shared
    container to one device"""
    n = len(p.parts) - len(state.parts)
    if n not in (4, 5) or p.parents[n - 1] != state or not HEX8.fullmatch(p.parents[n - 2].name) or p.parents[n - 3].name != 'v':
        return False
    if n == 4:
        return p.parent.name == 'apps' and bool(SHOWN_NAME.fullmatch(p.name))
    return p.parents[1].name == 'appdata' and appdata_entry(f'{p.parent.name}/{p.name}') is not None


def show(kind: str, name: str, device: str, state: Path, uid: int) -> int:
    """`show apps NAME dn-XXXXXXXX`: bind STATE/frostline-apps/NAME (read-only) onto STATE/dn-XXXXXXXX/v/apps/NAME.
    `show appdata DEVICE/ENTRY dn-XXXXXXXX` (appdata_entry): bind one entry of the device's saved data (writable) onto
    STATE/dn-XXXXXXXX/v/appdata/DEVICE/ENTRY, under a plain folder made here: a store, a device cache, or the lock file of a store
    already shown there. Each target is made empty here if absent. A device tree shows its dn-*/v/<kind> as the container, so a
    mount made here after the tree started appears in it (the bind of a slave mount is a slave). Only the account itself (no root
    helper: the folders are made as the caller)."""
    if os.geteuid() != uid:
        refuse('show runs as the account only')
    entry = appdata_entry(name) if kind == 'appdata' else None
    if (kind not in SHOWN or not HEX8.fullmatch(device) or (kind == 'apps' and not SHOWN_NAME.fullmatch(name))
            or (kind == 'appdata' and entry is None)):
        refuse(f'show {kind!r} {name!r} {device!r}: not apps NAME or appdata DEVICE/ENTRY, dn-<8 hex>')
    folders, leaf, store = ('v', kind), name, None
    source = state / SHOWN[kind]
    if entry is not None:
        folders, leaf, store = ('v', kind, entry[0]), entry[1], entry[2]
        source = source / entry[0]
    with contextlib.ExitStack() as stack:
        pfd = open_walk(state, source, uid)
        stack.callback(os.close, pfd)
        try:
            sfd = os.open(leaf, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC if store else DIRF, dir_fd=pfd)
        except OSError as e:
            refuse(f'{SHOWN[kind]}/{name}: {e.strerror} (a link or not a {"file" if store else "directory"})')
        stack.callback(os.close, sfd)
        held = os.fstat(sfd)
        if (store and not stat.S_ISREG(held.st_mode)) or held.st_uid != uid:
            refuse(f'{SHOWN[kind]}/{name} is not a {"file" if store else "directory"} owned by uid {uid}')
        fd = open_walk(state, state / device, uid)
        stack.callback(os.close, fd)
        for part in folders:
            with contextlib.suppress(FileExistsError):
                os.mkdir(part, 0o700, dir_fd=fd)
            fd = os.open(part, DIRF, dir_fd=fd)
            stack.callback(os.close, fd)
            if os.fstat(fd).st_uid != uid:
                refuse(f'{part} is not a directory owned by uid {uid}')
        if entry is not None and fd_is_mount_root(fd):
            refuse(f'{device}/v/{kind}/{entry[0]} holds another mount')   # the device folder is a plain folder, never shown whole
        if store:
            return show_file(device, name, pfd, sfd, fd, store)
        return show_dir(kind, name, device, sfd, fd, leaf, stack)


def already_shown(kind: str, name: str, device: str, state: Path) -> bool:
    """whether `show KIND NAME DEVICE` has nothing to do: DEVICE has a mount there, of the very file that NAME is now. Asks the kernel,
    without the service; False when that cannot be told."""
    source, target = state / SHOWN[kind] / name, state / device / 'v' / kind / name
    flags = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC
    with contextlib.ExitStack() as stack:
        try:
            below, fd, sfd = fds = [os.open(p, flags) for p in (target.parent, target, source)]
        except OSError:
            return False
        for x in fds:
            stack.callback(os.close, x)
        return mnt_id(fd) != mnt_id(below) and same_file(fd, sfd)


def hold(cache: str, name: str, device: str, state: Path, uid: int) -> int:
    """`hold CACHE DEVICE/APP dn-XXXXXXXX` (HELD_CACHES): the app's own cache folder on disk, STATE/appdata/DEVICE/APP/geo-cache/...,
    becomes the folder its daemon uses in the phone's home, STATE/dn-XXXXXXXX/p/Users/runner/..., writable, nosuid and nodev. Both are
    made by the launch before; nothing is made or emptied here. The target must be an empty folder of the phone's own tmpfs. What of the
    folder stays the phone's own (`private`) is bound over it again; if that fails the first bind is taken off, so a phone has the whole
    of it or its plain folder. Only the account itself, as `show`; every folder is opened once, no link followed, and bound by its
    descriptor."""
    if os.geteuid() != uid:
        refuse('hold runs as the account only')
    entry = appdata_entry(name)
    if cache not in HELD_CACHES or not HEX8.fullmatch(device) or entry is None or not SHOWN_NAME.fullmatch(entry[1]):
        refuse(f'hold {cache!r} {name!r} {device!r}: not {" or ".join(HELD_CACHES)}, DEVICE/APP, dn-<8 hex>')
    kept, rel, own = HELD_CACHES[cache]
    with contextlib.ExitStack() as stack:
        sfd = open_walk(state, state / SHOWN['appdata'] / name / 'geo-cache' / kept, uid)
        stack.callback(os.close, sfd)
        pfd = open_walk(state, state / device / 'p', uid)
        stack.callback(os.close, pfd)
        tfd = open_walk(state, state / device / 'p' / HOME / rel, uid)
        stack.callback(os.close, tfd)
        if not fd_is_mount_root(pfd) or mnt_id(tfd) != mnt_id(pfd):
            refuse(f'{device}/p is not a memory file system of its own, or {rel} holds another mount')
        if os.fstat(sfd).st_mode & 0o022:
            refuse(f'{name}/geo-cache/{kept} may be written by others')
        if set(os.listdir(tfd)) - {own}:
            refuse(f'{device}/p/{HOME}/{rel} is not empty')
        ofd = None
        if own is not None:
            ofd = open_own(tfd, own, uid)
            stack.callback(os.close, ofd)
            os.close(open_own(sfd, own, uid))   # there to bind on, and a real folder: refused before anything is attached
        rc = bind_flags_fd(sfd, tfd, MOUNT_ATTR_NOSUID | MOUNT_ATTR_NODEV)
        if rc is None:
            refuse('this kernel has no mount_setattr (Linux 5.12 or newer is needed)')
        if rc or own is None:
            return rc or attached(tfd)
        top = open_walk(state, state / device / 'p' / HOME / rel, uid)   # the root of the new mount
        stack.callback(os.close, top)
        why = 1
        try:
            if same_file(top, sfd) and ofd is not None:
                over = open_own(top, own, uid)
                stack.callback(os.close, over)
                why = bind_fd(ofd, over, note=False)
        finally:
            if why:
                umount_fd(top)
        return why or attached(top)


def open_own(dfd: int, name: str, uid: int) -> int:
    """the folder NAME of the folder on DFD (made empty here if it is missing), no link followed, owned by uid"""
    with contextlib.suppress(FileExistsError):
        os.mkdir(name, 0o700, dir_fd=dfd)
    try:
        fd = os.open(name, DIRF, dir_fd=dfd)
    except OSError as e:
        refuse(f'{name}: {e.strerror} (a link or not a directory)')
    if os.fstat(fd).st_uid != uid:
        os.close(fd)
        refuse(f'{name} is not a directory owned by uid {uid}')
    return fd


def same_file(a: int, b: int) -> bool:
    x, y = os.fstat(a), os.fstat(b)
    return (x.st_dev, x.st_ino) == (y.st_dev, y.st_ino)


def show_dir(kind: str, name: str, device: str, sfd: int, vfd: int, leaf: str, stack: contextlib.ExitStack) -> int:
    """bind the directory on sfd onto VFD/LEAF (made empty here)"""
    with contextlib.suppress(FileExistsError):
        os.mkdir(leaf, 0o700, dir_fd=vfd)
    fd = os.open(leaf, DIRF, dir_fd=vfd)
    stack.callback(os.close, fd)
    if os.fstat(fd).st_uid != os.geteuid():
        refuse(f'{leaf} is not a directory owned by uid {os.geteuid()}')
    if fd_is_mount_root(fd):
        if same_file(fd, sfd):
            return 0   # already shown
        # only show puts a mount here, so it is an earlier show of NAME whose folder has since been replaced (relaunch --app
        # swaps the live slot by rename, a clear renames a store aside): detach it and show the folder NAME is now; processes
        # keep what they hold open
        rc = umount_fd(fd)
        if rc:
            return rc
        fd = os.open(leaf, DIRF, dir_fd=vfd)   # the folder below the detached mount
        stack.callback(os.close, fd)
        if fd_is_mount_root(fd):
            refuse(f'{device}/v/{kind}/{name} holds another mount')
    if os.listdir(fd):
        refuse(f'{device}/v/{kind}/{name} is not empty')
    if kind == 'apps':
        rc = bind_ro_fd(sfd, fd)
        if rc is None:
            refuse('this kernel has no mount_setattr (Linux 5.12 or newer is needed for a read-only view)')
        return rc
    return bind_fd(sfd, fd)


def show_file(device: str, name: str, pfd: int, sfd: int, vfd: int, store: str) -> int:
    """bind the lock file on sfd onto VFD/.STORE.lock (made empty here), only while STORE itself is shown in VFD"""
    try:
        shown, src = os.open(store, DIRF, dir_fd=vfd), os.open(store, DIRF, dir_fd=pfd)
    except OSError:
        refuse(f'{device}/v/appdata/{name}: its store {store} is not shown')
    try:
        if not fd_is_mount_root(shown) or not same_file(shown, src):
            refuse(f'{device}/v/appdata/{name}: its store {store} is not shown')
    finally:
        os.close(shown)
        os.close(src)
    leaf = name.split('/')[1]
    with contextlib.suppress(FileExistsError):
        os.close(os.open(leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=vfd))
    try:
        fd = os.open(leaf, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=vfd)
    except OSError as e:
        refuse(f'{device}/v/appdata/{name}: {e.strerror}')
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
            refuse(f'{device}/v/appdata/{name} is not a file owned by uid {os.geteuid()}')
        if mnt_id(fd) != mnt_id(vfd):
            if same_file(fd, sfd):
                return 0   # already shown
            refuse(f'{device}/v/appdata/{name} holds another mount')   # a lock file outlives its store: never replaced
        if st.st_size:
            refuse(f'{device}/v/appdata/{name} is not empty')
        return bind_fd(sfd, fd)
    finally:
        os.close(fd)


def bind_fd(sfd: int, tfd: int, note: bool = True) -> int:
    """a plain (writable) bind of what sfd is open on onto what tfd is open on, both through /proc/self/fd; NOTE: in MADE"""
    if libc().mount(f'/proc/self/fd/{sfd}'.encode(), f'/proc/self/fd/{tfd}'.encode(), None, MS_BIND, None) != 0:
        print(f'frostline_mount: bind: {os.strerror(ctypes.get_errno())}', file=sys.stderr)
        return 32
    return attached(tfd) if note else 0


def umount_file(state: Path, path: Path, uid: int) -> int:
    """unmount the file bind at PATH (opened below its checked folder without following a link) if it is one"""
    pfd = open_walk(state, path.parent, uid)
    try:
        fd = os.open(path.name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=pfd)
    except OSError as e:
        os.close(pfd)
        refuse(f'{path}: {e.strerror}')
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            refuse(f'{path} is not a file')
        return umount_fd(fd) if mnt_id(fd) != mnt_id(pfd) else 0
    finally:
        os.close(fd)
        os.close(pfd)


def is_mountpoint(p):
    with open('/proc/self/mountinfo') as f:
        return any(line.split()[4] == str(p) for line in f)


IN_HOLDER: bool = False   # set by the launcher's holder (frostline_launch.py): mount(2) itself, no mount(8) child
MADE: list[str] = []   # the mount points this process attached, as it names them (frostline_nsd undoes them for an asker that left)


def attached(tfd: int) -> int:
    """note the mount just attached on the target open on tfd (in MADE) -> 0"""
    with contextlib.suppress(OSError):
        MADE.append(os.readlink(f'/proc/self/fd/{tfd}'))
    return 0
DIRF = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def open_walk(state, p, uid):
    """L4-0240: fd of the directory P = STATE/<parts>, opened from the state root one component at a time with O_NOFOLLOW
    (a mount on a component is crossed, a link is refused); the directory itself must belong to uid"""
    try:
        rel = Path(p).relative_to(state).parts
    except ValueError:
        refuse('%s is not under the state root' % p)
    if not rel or any(x in ('.', '..') for x in rel):
        refuse('%s is not a folder under the state root' % p)
    fd = os.open(state, DIRF)
    try:
        for x in rel:
            nfd = os.open(x, DIRF, dir_fd=fd)
            os.close(fd)
            fd = nfd
    except OSError as e:
        os.close(fd)
        refuse('%s: %s (a link or not a directory)' % (p, e.strerror))
    if os.fstat(fd).st_uid != uid:
        os.close(fd)
        refuse('%s is not a directory owned by uid %d' % (p, uid))
    return fd


def mnt_id(fd):
    with open('/proc/self/fdinfo/%d' % fd) as f:
        for line in f:
            if line.startswith('mnt_id:'):
                return int(line.split()[1])
    return None


def fd_is_mount_root(fd):
    """True when the directory open on fd is the root of a mount (its mount differs from its parent's)"""
    pfd = os.open('..', DIRF, dir_fd=fd)
    try:
        return mnt_id(fd) != mnt_id(pfd) or os.fstat(fd).st_dev != os.fstat(pfd).st_dev
    finally:
        os.close(pfd)


def umount_fd(fd):
    """lazily unmount exactly the mount whose root is open on fd (umount2 MNT_DETACH through /proc/self/fd/N)"""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.umount2(('/proc/self/fd/%d' % fd).encode(), 2) != 0:
        e = ctypes.get_errno()
        print('frostline_mount: umount: %s' % os.strerror(e), file=sys.stderr)
        return 32
    return 0


_LIBC = None


def libc():
    global _LIBC
    if _LIBC is None:
        _LIBC = ctypes.CDLL(None, use_errno=True)
        _LIBC.syscall.restype = ctypes.c_long
        _LIBC.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p]
    return _LIBC


# generic syscall numbers (the same on arm64 and x86_64): open_tree 428, move_mount 429, mount_setattr 442 (Linux >= 5.12)
SYS_OPEN_TREE, SYS_MOVE_MOUNT, SYS_MOUNT_SETATTR = 428, 429, 442
OPEN_TREE_CLONE, AT_EMPTY_PATH, MOVE_F_EMPTY, MOVE_T_EMPTY = 1, 0x1000, 0x4, 0x40
MOUNT_ATTR_RDONLY, MOUNT_ATTR_NOSUID, MOUNT_ATTR_NODEV = 1, 2, 4
MS_BIND = 4096


class _MountAttr(ctypes.Structure):
    _fields_ = [('attr_set', ctypes.c_uint64), ('attr_clr', ctypes.c_uint64), ('propagation', ctypes.c_uint64),
                ('userns_fd', ctypes.c_uint64)]


def bind_ro_fd(vfd, tfd):
    """lab 4 L4-0243 (review #4 F6): a non-recursive bind of the directory on vfd onto the directory on tfd that is read-only,
    nosuid and nodev BEFORE it is attached (bind_flags_fd)"""
    rc = bind_flags_fd(vfd, tfd, MOUNT_ATTR_RDONLY | MOUNT_ATTR_NOSUID | MOUNT_ATTR_NODEV)
    return rc or attached(tfd) if rc is not None else None


def bind_flags_fd(vfd: int, tfd: int, flags: int) -> int | None:
    """a non-recursive bind of the directory on vfd onto the directory on tfd that has FLAGS before it is attached:
    open_tree(OPEN_TREE_CLONE) makes a detached copy, mount_setattr sets the flags on it, move_mount attaches it. No window
    without them, and nothing to undo when a check fails. Returns 0, or None when the kernel lacks the new mount API (ENOSYS:
    refused; the old bind + remount left a window with a writable bind). The caller notes the mount (attached)."""
    L = libc()
    tree = L.syscall(ctypes.c_long(SYS_OPEN_TREE), ctypes.c_int(vfd), ctypes.c_char_p(b''),
                     ctypes.c_uint(OPEN_TREE_CLONE | os.O_CLOEXEC | AT_EMPTY_PATH))
    if tree < 0:
        e = ctypes.get_errno()
        if e == 38:
            return None
        print('frostline_mount: open_tree: %s' % os.strerror(e), file=sys.stderr)
        return 32
    try:
        attr = _MountAttr(flags, 0, 0, 0)
        if L.syscall(ctypes.c_long(SYS_MOUNT_SETATTR), ctypes.c_int(tree), ctypes.c_char_p(b''), ctypes.c_uint(AT_EMPTY_PATH),
                     ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(attr))) < 0:
            e = ctypes.get_errno()
            if e == 38:
                return None
            print('frostline_mount: mount_setattr: %s' % os.strerror(e), file=sys.stderr)
            return 32
        if L.syscall(ctypes.c_long(SYS_MOVE_MOUNT), ctypes.c_int(tree), ctypes.c_char_p(b''), ctypes.c_int(tfd), ctypes.c_char_p(b''),
                     ctypes.c_uint(MOVE_F_EMPTY | MOVE_T_EMPTY)) < 0:
            print('frostline_mount: move_mount: %s' % os.strerror(ctypes.get_errno()), file=sys.stderr)
            return 32
        return 0
    finally:
        os.close(tree)


def image_pin(key):
    if not KEY.fullmatch(key):
        refuse('%r is not a runtime key' % key)
    try:
        pins = json.loads(IMAGE_PINS.read_text())
    except (OSError, ValueError):
        refuse('no image pin table %s' % IMAGE_PINS)
    pin = pins.get('images', {}).get(key)
    if not pin or not re.fullmatch(r'[0-9a-f]{64}', pin.get('sha256', '')) or not isinstance(pin.get('bytes'), int):
        refuse('this kit pins no runtime image for %s' % key)
    return pin


# lab 4 L4-0243 (review #4 F1-F3): STATE belongs to the service user, so it can rename STATE/images (or any folder under it) at
# any moment and put a link or its own folder in its place. Every image step therefore works on descriptors: the images folder
# is opened once from the state root without following links and checked on the fd (root-owned, no group/other write); the
# partial file is created, fchmod-ed and renamed relative to that fd; an image is opened by fd, checked on the fd and
# loop-mounted through /proc/self/fd/N; the layer target is reached with open_walk and unmounted with umount_fd. The folder is
# made by root with mkdirat (root-owned from the start: no chown by path). install.sh also creates it.
FILEF = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
ROOT = 0   # the owner the store and the images must have (tests set their own uid)


def images_fd(state, create=False):
    """fd of STATE/images: a root-owned directory without group/other write, reached from the state root without links"""
    sfd = os.open(state, DIRF)
    try:
        if create:
            try:
                os.mkdir('images', 0o755, dir_fd=sfd)   # as root: root-owned from the start
            except FileExistsError:
                pass
        try:
            fd = os.open('images', DIRF, dir_fd=sfd)
        except OSError as e:
            refuse('%s/images: %s (a link, missing or not a directory)' % (state, e.strerror))
    finally:
        os.close(sfd)
    st = os.fstat(fd)
    if st.st_uid != ROOT or st.st_mode & 0o022:
        os.close(fd)
        refuse('%s/images is not a root-owned directory without group/other write' % state)
    return fd


def image_target_fd(state, key, uid):
    """fd of STATE/cache/runtimes/KEY/RuntimeRoot (owned by uid), reached with open_walk (a mount on it is crossed)"""
    return open_walk(state, state / 'cache' / 'runtimes' / key / 'RuntimeRoot', uid)


PARTIAL = re.compile(r'\.(?:%s)\.(?P<pid>[1-9][0-9]{0,9})\.partial' % KEY.pattern)
PARTIAL_STALE_S = 600


def writer_alive(pid):
    """an image-install by this helper is still running as PID (its argv names frostline_mount.py and image-install)"""
    try:
        with open('/proc/%d/cmdline' % pid, 'rb') as f:
            argv = f.read().split(b'\0')
    except OSError:
        return False
    return b'image-install' in argv and any(a.endswith(b'frostline_mount.py') for a in argv)


def clean_partials(d, now=None):
    """L4-0246 (review #5 N5): a SIGTERM relayed by sudo ends image-install without its finally, leaving a root-owned
    .KEY.PID.partial (up to the pinned size) in the store. Remove each one that is a regular root-owned file, untouched for
    PARTIAL_STALE_S, whose writer is not running. Only names this helper makes; only inside the checked store fd."""
    now = time.time() if now is None else now
    removed = []
    for name in os.listdir(d):
        m = PARTIAL.fullmatch(name)
        if not m:
            continue
        try:
            st = os.stat(name, dir_fd=d, follow_symlinks=False)
        except OSError:
            continue
        if (st.st_mode & 0o170000) != 0o100000 or st.st_uid != ROOT or now - st.st_mtime < PARTIAL_STALE_S:
            continue
        if writer_alive(int(m.group('pid'))):
            continue
        try:
            os.unlink(name, dir_fd=d)
            removed.append(name)
        except OSError:
            pass
    if removed:
        print(json.dumps({'removed_stale_partials': removed}))
    return removed


def image_install(state, key):
    pin = image_pin(key)
    d = images_fd(state, create=True)
    final, tmp = key + '.sqsh', '.%s.%d.partial' % (key, os.getpid())
    try:
        clean_partials(d)
        try:
            os.stat(final, dir_fd=d, follow_symlinks=False)
            refuse('%s/images/%s exists (image-remove it first)' % (state, final))
        except FileNotFoundError:
            pass
        t0, h, n = time.monotonic(), hashlib.sha256(), 0
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=d)
        ok = False
        try:
            src = sys.stdin.buffer
            while True:
                b = src.read(1 << 22)
                if not b:
                    break
                n += len(b)
                if n > pin['bytes']:
                    break
                h.update(b)
                mv = memoryview(b)
                while mv:
                    mv = mv[os.write(fd, mv):]
            os.fsync(fd)
            ok = n == pin['bytes'] and h.hexdigest() == pin['sha256']
            if ok:
                os.fchmod(fd, 0o444)   # on the descriptor, before close (was: chmod by path, review #4 F1)
        finally:
            os.close(fd)
            if not ok:
                os.unlink(tmp, dir_fd=d)
        if not ok:
            print(json.dumps({'ok': False, 'bytes': n, 'want_bytes': pin['bytes']}))
            refuse('the image is not the one this kit pins for %s (%d bytes read; nothing was kept)' % (key, n))
        os.rename(tmp, final, src_dir_fd=d, dst_dir_fd=d)
        os.fsync(d)
    finally:
        os.close(d)
    print(json.dumps({'ok': True, 'path': str(state / 'images' / final), 'bytes': n, 'sha256': h.hexdigest(),
                      'seconds': round(time.monotonic() - t0, 1)}))
    return 0


def image_open(state, key):
    """fd of the installed image STATE/images/KEY.sqsh: opened without following links inside the checked images fd, and on the
    fd a regular root-owned file without write bits and with one link, starting with the squashfs magic"""
    image_pin(key)
    d = images_fd(state)
    try:
        fd = os.open(key + '.sqsh', FILEF, dir_fd=d)
    except OSError:
        refuse('%s/images/%s.sqsh is not an installed image (frostline setup --import-image)' % (state, key))
    finally:
        os.close(d)
    st = os.fstat(fd)
    if (st.st_mode & 0o170000) != 0o100000 or st.st_uid != ROOT or st.st_mode & 0o222 or st.st_nlink != 1:
        os.close(fd)
        refuse('%s/images/%s.sqsh is not an installed image (frostline setup --import-image)' % (state, key))
    if os.pread(fd, 4, 0) != b'hsqs':
        os.close(fd)
        refuse('%s/images/%s.sqsh is not a squashfs image' % (state, key))
    return fd


def image_mount(state, key, uid):
    ifd = image_open(state, key)
    try:
        tfd = image_target_fd(state, key, uid)
        try:
            if fd_is_mount_root(tfd):
                return 0
            if os.listdir(tfd):
                refuse('target %s/cache/runtimes/%s/RuntimeRoot is not an empty directory' % (state, key))
            # both ends by descriptor: the loop device is bound to the file open on ifd (the inode checked above; mount(8) -o loop
            # would canonicalise /proc/self/fd/N back to a path and reopen it), the mount lands on the directory open on tfd
            return loop_mount_fd(ifd, tfd)
        finally:
            os.close(tfd)
    finally:
        os.close(ifd)


class _LoopInfo64(ctypes.Structure):
    _fields_ = [('lo_device', ctypes.c_uint64), ('lo_inode', ctypes.c_uint64), ('lo_rdevice', ctypes.c_uint64),
                ('lo_offset', ctypes.c_uint64), ('lo_sizelimit', ctypes.c_uint64), ('lo_number', ctypes.c_uint32),
                ('lo_encrypt_type', ctypes.c_uint32), ('lo_encrypt_key_size', ctypes.c_uint32), ('lo_flags', ctypes.c_uint32),
                ('lo_file_name', ctypes.c_char * 64), ('lo_crypt_name', ctypes.c_char * 64), ('lo_encrypt_key', ctypes.c_char * 32),
                ('lo_init', ctypes.c_uint64 * 2)]


class _LoopConfig(ctypes.Structure):
    _fields_ = [('fd', ctypes.c_uint32), ('block_size', ctypes.c_uint32), ('info', _LoopInfo64), ('reserved', ctypes.c_uint64 * 8)]


LOOP_CTL_GET_FREE, LOOP_CONFIGURE, LOOP_CLR_FD = 0x4C82, 0x4C0A, 0x4C01
LO_FLAGS_READ_ONLY, LO_FLAGS_AUTOCLEAR = 1, 4


def loop_mount_fd(ifd, tfd):
    """L4-0243: a free loop device configured on the file open on ifd (read-only, autoclear: it goes with the unmount), then
    mount(2) of it as squashfs ro,nodev,nosuid onto the directory open on tfd"""
    import fcntl
    L = libc()
    cfd = os.open('/dev/loop-control', os.O_RDWR | os.O_CLOEXEC)
    try:
        for _ in range(8):
            n = fcntl.ioctl(cfd, LOOP_CTL_GET_FREE)
            try:
                lfd = os.open('/dev/loop%d' % n, os.O_RDWR | os.O_CLOEXEC)
            except OSError:
                continue
            cfg = _LoopConfig()
            cfg.fd = ifd
            cfg.info.lo_flags = LO_FLAGS_READ_ONLY | LO_FLAGS_AUTOCLEAR
            cfg.info.lo_file_name = b'frostline-image'
            try:
                fcntl.ioctl(lfd, LOOP_CONFIGURE, cfg)
            except OSError as e:
                os.close(lfd)
                if e.errno == 16:   # EBUSY: taken by someone else since GET_FREE
                    continue
                print('frostline_mount: loop configure: %s' % e.strerror, file=sys.stderr)
                return 32
            break
        else:
            print('frostline_mount: no free loop device', file=sys.stderr)
            return 32
    finally:
        os.close(cfd)
    try:
        L.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_void_p]
        MS_RDONLY, MS_NOSUID, MS_NODEV = 1, 2, 4
        if L.mount(('/dev/loop%d' % n).encode(), ('/proc/self/fd/%d' % tfd).encode(), b'squashfs',
                   MS_RDONLY | MS_NOSUID | MS_NODEV, None) != 0:
            e = ctypes.get_errno()
            try:
                fcntl.ioctl(lfd, LOOP_CLR_FD)
            except OSError:
                pass
            print('frostline_mount: mount: %s' % os.strerror(e), file=sys.stderr)
            return 32
        return 0
    finally:
        os.close(lfd)   # autoclear: the device detaches when the mount goes


def image_umount(state, key, uid):
    image_pin(key)
    if not os.path.lexists(state / 'cache' / 'runtimes' / key / 'RuntimeRoot'):
        return 0
    tfd = image_target_fd(state, key, uid)
    try:
        return umount_fd(tfd) if fd_is_mount_root(tfd) else 0
    finally:
        os.close(tfd)


def image_remove(state, key, uid):
    image_pin(key)
    if os.path.lexists(state / 'cache' / 'runtimes' / key / 'RuntimeRoot'):
        tfd = image_target_fd(state, key, uid)
        try:
            if fd_is_mount_root(tfd):
                refuse('%s/images/%s.sqsh is mounted (image-umount it first)' % (state, key))
        finally:
            os.close(tfd)
    d = images_fd(state)
    try:
        try:
            st = os.stat(key + '.sqsh', dir_fd=d, follow_symlinks=False)
        except FileNotFoundError:
            return 0
        if (st.st_mode & 0o170000) != 0o100000 or st.st_uid != ROOT:
            refuse('%s/images/%s.sqsh is not an installed image' % (state, key))
        os.unlink(key + '.sqsh', dir_fd=d)   # inside the checked images folder only
    finally:
        os.close(d)
    return 0


def host_namespace():
    """lab 3 v142 (F1): a launch tree runs in frostline_nsguard's mount namespace, a slave of the host's. Every mount and
    umount here is made in the host's (PID 1's) namespace, so it propagates into that tree and stays visible to the CLI and
    to exec, while the tree's own hiding mounts never propagate out."""
    try:
        if os.stat('/proc/self/ns/mnt').st_ino == os.stat('/proc/1/ns/mnt').st_ino:
            return
        fd = os.open('/proc/1/ns/mnt', os.O_RDONLY | os.O_CLOEXEC)
    except OSError as e:
        refuse('cannot reach the host mount namespace: %s' % e.strerror)
    try:
        lc = ctypes.CDLL(None, use_errno=True)
        if lc.setns(fd, 0x20000) != 0:   # CLONE_NEWNS
            refuse('setns to the host mount namespace: %s' % os.strerror(ctypes.get_errno()))
    finally:
        os.close(fd)
    os.chdir('/')


def mount_tmpfs_fd(pfd: int, size: int, uid: int, gid: int) -> int:
    """a private tmpfs on the directory open on pfd (the target is the descriptor, not a name). Root's helper runs mount(8); the
    account's launcher namespace (tenancy P2) calls mount(2) itself: its holder keeps the capability only in its own process, which a
    child that execs mount(8) would lose."""
    options = f'size={size},mode=0700,uid={uid},gid={gid}'
    if IN_HOLDER:
        rc = libc().mount(b'tmpfs', f'/proc/self/fd/{pfd}'.encode(), b'tmpfs', 2 | 4, options.encode())  # MS_NOSUID | MS_NODEV
        if rc != 0:
            print(f'frostline_mount: tmpfs: {os.strerror(ctypes.get_errno())}', file=sys.stderr)
            return 32
        return attached(pfd)
    return subprocess.run(['/usr/bin/mount', '--no-canonicalize', '-t', 'tmpfs', '-o', options + ',nosuid,nodev', 'tmpfs', f'/proc/self/fd/{pfd}'],
                          stdin=subprocess.DEVNULL, pass_fds=(pfd,)).returncode or attached(pfd)


def mount_verb(argv: list[str], state: Path, uid: int, gid: int) -> int:
    """The mount verbs, for the account uid/gid and the state root: `mount --bind -o ro VIEW TARGET`, `tmpfs PREFIX BYTES`,
    `show KIND NAME DEVICE`, `hold CACHE STORE DEVICE`, `umount [-l] PATH`. The root helper (main, through sudo) and the launch
    supervisor (frostline_tree.py host, in the account's own namespace with CAP_SYS_ADMIN, no sudo) run exactly this code. A refusal is
    SystemExit(2), as before."""
    if argv[:4] == ['mount', '--bind', '-o', 'ro'] and len(argv) == 6:
        view, target = canonical(argv[4]), canonical(argv[5])
        views = state / 'protected' / 'views'
        if not (view.name == 'runtime-resources' and view.parent.parent == views and HEX64.fullmatch(view.parent.name)):
            refuse('view %s is not STATE/protected/views/<generation>/runtime-resources' % view)
        if not is_view_target(target, state):
            refuse('target %s is not STATE/dn-*/p/runtime-resources' % target)
        stable = bool(SR8.fullmatch(target.parent.parent.name))
        with contextlib.ExitStack() as stack:
            if stable:
                # This directory is masked in each tree. Serialize the check and
                # attach in the helper so its lock outlives a dying supervisor.
                lock_fd = open_walk(state, state / 'control-socket', uid)
                stack.callback(os.close, lock_fd)
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            vfd = open_walk(state, view, uid)
            stack.callback(os.close, vfd)
            tfd = open_walk(state, target, uid)
            stack.callback(os.close, tfd)
            if stable and fd_is_mount_root(tfd):
                held, wanted = os.fstat(tfd), os.fstat(vfd)
                if (held.st_dev, held.st_ino) == (wanted.st_dev, wanted.st_ino):
                    return 0   # this very view is already the shared stable view (a launch that could not see the mount asked again)
                refuse('the shared stable view already has a mount')   # another generation's view: never replaced by a launch
            if os.listdir(tfd):
                refuse('target %s is not empty' % target)
            # mount(8)'s own `--bind -o ro` on a /proc/self/fd target left a WRITABLE bind (MEASURED lab 4 t81), and the t81 bind +
            # remount had a window and a refusal path that left it writable (review #4 F6): the new mount API instead
            rc = bind_ro_fd(vfd, tfd)   # L4-0243 (review #4 F6): read-only before it is attached
            if rc is None:
                refuse('this kernel has no mount_setattr (Linux 5.12 or newer is needed for a read-only view)')
            return rc
    elif argv[:1] == ['tmpfs'] and len(argv) == 3:
        prefix = canonical(argv[1])
        if not is_prefix(prefix, state):
            refuse('prefix %s is not STATE/dn-*/p' % prefix)
        if not re.fullmatch(r'[0-9]{1,15}', argv[2]):
            refuse('size %r is not a byte count' % argv[2])
        size = int(argv[2])
        total = os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES')
        if not (256 << 20) <= size <= total // 4:
            refuse('size %d outside 256 MiB .. 1/4 of memory' % size)
        pfd = open_walk(state, prefix, uid)
        try:
            if os.listdir(pfd):
                refuse('prefix %s is not empty' % prefix)
            return mount_tmpfs_fd(pfd, size, uid, gid)
        finally:
            os.close(pfd)
    elif argv[:1] == ['show'] and len(argv) == 4:
        return show(argv[1], argv[2], argv[3], state, uid)
    elif argv[:1] == ['hold'] and len(argv) == 4:
        return hold(argv[1], argv[2], argv[3], state, uid)
    elif argv[:1] == ['umount'] and (len(argv) == 2 or (len(argv) == 3 and argv[1] == '-l')):
        path = canonical(argv[-1])
        if not (is_prefix(path, state) or is_view_target(path, state) or is_shown(path, state) or is_held(path, state)):
            refuse('%s is not a frostline prefix or view mount point' % path)
        if os.path.isfile(path) and is_shown(path, state):
            return umount_file(state, path, uid)   # a store's lock file shown to a device
        if not os.path.isdir(path):
            return 0
        fd = open_walk(state, path, uid)   # a mount on the target is crossed: fd is that mount's root
        try:
            if not fd_is_mount_root(fd):
                return 0
            return umount_fd(fd)
        finally:
            os.close(fd)
    else:
        refuse('unsupported arguments %r' % (argv,))


def main(argv):
    import frostline_launch
    if os.geteuid() != 0 and frostline_launch.inside_namespace():   # the one mode check: the namespace service mounts for the account
        return frostline_launch.mount_client(argv)
    if os.geteuid() != 0:
        refuse('must run as root (sudo)')
    if argv == ['forward-guard', '--uninstall-units']:
        # review 19 (root's decision): the teardown left this helper. The service account's sudoers entry no longer
        # names this helper with arbitrary arguments, and the installer-only script
        # frostline_guard_uninstall.py is the one way in. Reaching this verb here is a refusal, not a teardown.
        print(json.dumps({'ok': False, 'error': 'permission',
                          'message': 'the guard unit uninstall moved to the installer-only frostline_guard_uninstall.py; '
                                     'run: sudo bash install.sh --uninstall'}))
        return 1
    host_namespace()
    if argv == ['image-boot'] and 'SUDO_UID' not in os.environ:   # canon4.26: systemd at boot, as root
        state = state_root()
        uid, rc = os.lstat(state).st_uid, 0
        try:
            d = images_fd(state)
        except SystemExit:
            return 0
        try:
            names = sorted(os.listdir(d))
        finally:
            os.close(d)
        for name in names:
            key = name[:-len('.sqsh')] if name.endswith('.sqsh') else ''
            if KEY.fullmatch(key) and (state / 'cache' / 'runtimes' / key / 'RuntimeRoot').is_dir():
                try:
                    rc |= image_mount(state, key, uid)
                except SystemExit as e:   # one refused image does not stop the others
                    rc |= int(e.code or 2)
        return rc
    if argv[:1] == ['forward-guard'] and argv[1:] in (['--inspect'], ['--remove']):
        # review 16/17: uninstall and the rollback reconciliation: inspect (and, with --remove, drop) the guard table
        # under the supervisor's own activation lock, refusing to touch a live forward
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from frostline_forward_lease import guard_inspect
        print(json.dumps(guard_inspect(remove=argv[1] == '--remove')))
        return 0
    uid, gid = int(os.environ.get('SUDO_UID', '-1')), int(os.environ.get('SUDO_GID', '-1'))
    if uid <= 0:
        refuse('no unprivileged SUDO_UID')
    state = state_root()
    if len(argv) == 2 and argv[0] in ('image-install', 'image-mount', 'image-umount', 'image-remove'):   # canon4.26
        key = argv[1]
        if argv[0] == 'image-install':
            return image_install(state, key)
        if argv[0] == 'image-mount':
            return image_mount(state, key, uid)
        if argv[0] == 'image-umount':
            return image_umount(state, key, uid)
        return image_remove(state, key, uid)
    return mount_verb(argv, state, uid, gid)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
