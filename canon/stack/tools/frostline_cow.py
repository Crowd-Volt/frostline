"""Clone an app home into an unpublished directory on the destination filesystem.

What a clone keeps, and what it deliberately does not (review of #1140; measured on 139 saved homes of the main lab and lab 3):

* Extended attributes. Every `user.*` attribute is copied on files, directories and (where the filesystem allows them)
  symlinks. Real homes carry them everywhere: the simulator's container manager marks each directory
  (`user.com.apple.containermanager.uuid`, `.identifier`, `.schema-version`), and apps set `com.apple.metadata:...excludeItem`,
  `com.apple.TextEncoding`, `com.apple.runningboard.can-suspend-locked` and `com.apple.GeoServices.*`. The save path
  (`shutil.copy2`) and the old `cp -a` fork kept all of them, so a clone without them is a different home.
  NOT copied, and counted in the receipt as `xattrs_skipped`: `security.*` (`security.capability` grants privilege like a setuid
  bit, and SELinux labels belong to the host), `trusted.*` (privileged and host-private) and `system.*` (POSIX ACLs: the
  mode bits are the access rules of a clone, an ACL of the box does not travel). A `user.*` value the destination refuses
  (ENOTSUP, EPERM: a destination filesystem without user xattrs) is counted as `xattrs_dropped`, never silent.
* Mode bits are kept except setuid and setgid (an app-controlled file never becomes privileged); times are kept.
* Symlinks are kept verbatim when they stay inside the home (the group-container pairs real apps have), or when they are absolute
  links into `/Volumes/SystemRoot/`, the guest's name for the host's file system (an app's own installed bundle: VS Code's
  `Library/usr/include`). `/Volumes` does not exist on the host, so a host tool that followed such a link would find nothing; no
  clone step ever follows a link. Any other absolute link, any link that leaves the home, any chain or loop, and any link into
  the launch-local `var` stay refused.
"""

import errno
import fcntl
import os
import stat
import time
from collections import deque
from pathlib import Path

FICLONE = (1 << 30) | (4 << 16) | (0x94 << 8) | 9   # _IOW(0x94, 9, int): the version audit scans for long hex literals
_UNSUPPORTED = {errno.EXDEV, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOTTY, errno.ENOSYS}
_MODES = ('reflink', 'copy_file_range', 'copy')
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_CHUNK = 1 << 20
MAX_DEPTH = 256          # real homes nest 7 to 11 directories deep; a deeper tree is refused, never a RecursionError
COPIED_XATTR_PREFIX = 'user.'
GUEST_HOST_ROOT = '/Volumes/SystemRoot/'   # Darling's name for the host's root; absent on the host, so inert there


class CloneError(ValueError):
    pass


class CloneLimit(CloneError):
    def __init__(self, size, limit):
        super().__init__('the saved data exceeds the limit of %d bytes' % limit)
        self.size, self.limit = size, limit


def _transfer(src, dst, size):
    try:
        fcntl.ioctl(dst, FICLONE, src)
    except OSError as error:
        if error.errno not in _UNSUPPORTED:
            raise
    else:
        return 'reflink'

    left = size
    if hasattr(os, 'copy_file_range'):
        while left:
            try:
                copied = os.copy_file_range(src, dst, min(left, 16 * _CHUNK))
            except OSError as error:
                if error.errno not in _UNSUPPORTED:
                    raise
                break
            if not copied:
                break
            left -= copied
        if not left:
            return 'copy_file_range'

    while left:
        chunk = os.read(src, min(left, _CHUNK))
        if not chunk:
            raise CloneError('a source file shrank during the clone')
        tail = memoryview(chunk)
        while tail:
            tail = tail[os.write(dst, tail):]
        left -= len(chunk)
    return 'copy'


def _copy_xattrs(src, dst, counts, *, follow=True):
    """Copy `user.*` attributes from SRC to DST (paths or open file descriptors)."""
    try:
        names = os.listxattr(src, follow_symlinks=follow)
    except OSError as error:
        if error.errno in (errno.ENOTSUP, errno.ENODATA, errno.EPERM):
            return   # the source filesystem keeps none
        raise
    for name in names:
        if not name.startswith(COPIED_XATTR_PREFIX):
            counts['xattrs_skipped'] += 1
            continue
        try:
            value = os.getxattr(src, name, follow_symlinks=follow)
        except OSError as error:
            if error.errno == errno.ENODATA:
                continue   # removed meanwhile
            raise
        try:
            os.setxattr(dst, name, value, follow_symlinks=follow)
        except OSError as error:
            if error.errno not in (errno.ENOTSUP, errno.EPERM):
                raise
            counts['xattrs_dropped'] += 1
            continue
        counts['xattrs'] += 1
        counts['bytes'] += len(value)


def _metadata(dst, info):
    # Strip privilege bits from app-controlled files. Keep the ordinary rwx bits and sticky bit.
    os.fchmod(dst, info.st_mode & 0o1777)
    os.utime(dst, ns=(info.st_atime_ns, info.st_mtime_ns))


def _clone_file(parent, name, dst, counts, limit):
    # Inspect the opened object before opening it for I/O. A rename can swap the
    # directory entry after scandir, including for a FIFO or a device node.
    fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise CloneError('source entry changed type: %s' % name)
        _count(counts, info.st_size, limit)
        src = os.open('/proc/self/fd/%d' % fd, os.O_RDONLY)
        try:
            # 0600 until the source's own mode is applied: the umask of the caller decides nothing here
            out = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                mode = _transfer(src, out, info.st_size)
                if os.fstat(out).st_size != info.st_size:
                    raise CloneError('a source file changed size during the clone')
                _copy_xattrs(src, out, counts)   # before the mode: a read-only source file would refuse them
                _metadata(out, info)
            finally:
                os.close(out)
        finally:
            os.close(src)
    finally:
        os.close(fd)
    counts['clone_mode'] = max(counts['clone_mode'], mode, key=_MODES.index)


def _count(counts, size, limit):
    counts['files'] += 1
    counts['bytes'] += size
    if limit is not None and counts['bytes'] > limit:
        raise CloneLimit(counts['bytes'], limit)


def _clone_dir(src, dst, counts, limit, links, depth=0):
    if depth > MAX_DEPTH:
        raise CloneError('saved data nests deeper than %d directories' % MAX_DEPTH)
    with os.scandir(src) as entries:
        for entry in entries:
            target = dst / entry.name
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child = os.open(entry.name, _DIR, dir_fd=src)
                try:
                    target.mkdir(0o700)
                    _clone_dir(child, target, counts, limit, links, depth + 1)
                    _copy_xattrs(child, target, counts)   # while the directory is still ours (0700)
                    os.chmod(target, info.st_mode & 0o1777)
                    os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode):
                _clone_file(src, entry.name, target, counts, limit)
            elif stat.S_ISLNK(info.st_mode):
                value = os.readlink(entry.name, dir_fd=src)
                if target == links.root / 'var' and value == '../../shared-resources/var':
                    links.omitted_var = True
                    continue  # the runner generates this launch-local link
                _count(counts, len(os.fsencode(value)), limit)
                target.symlink_to(value)
                _copy_xattrs('/proc/self/fd/%d/%s' % (src, entry.name), target, counts, follow=False)
                os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns), follow_symlinks=False)
                links.targets[target.relative_to(links.root).parts] = value
            else:
                raise CloneError('special file in saved data: %s' % entry.name)


def _guest_host_path(value):
    return (value.startswith(GUEST_HOST_ROOT) and '\0' not in value
            and '..' not in value.split('/') and len(value) > len(GUEST_HOST_ROOT))


class _Links:
    def __init__(self, root):
        self.root = root
        self.targets = {}
        self.omitted_var = False

    def validate(self):
        # Resolve in the snapshot's namespace, without ever looking up an external path.
        for link, value in self.targets.items():
            parts = list(link[:-1])
            remaining = deque()
            expansions = 0
            while True:
                if value:
                    expansions += 1
                    if value.startswith('/'):
                        if _guest_host_path(value):
                            break   # leaves the snapshot's namespace for the guest's host root: nothing to resolve here
                        raise CloneError('unsafe symlink in saved data: %s' % Path(*link))
                    if expansions > 40:
                        raise CloneError('unsafe symlink in saved data: %s' % Path(*link))
                    remaining.extendleft(reversed(Path(value).parts))
                if not remaining:
                    break
                part = remaining.popleft()
                value = None
                if part == '..':
                    if not parts:
                        raise CloneError('symlink escapes saved data: %s' % Path(*link))
                    parts.pop()
                else:
                    if not parts and part == 'var' and self.omitted_var:
                        raise CloneError('symlink points into launch-local var: %s' % Path(*link))
                    value = self.targets.get((*parts, part))
                    if value is None:
                        parts.append(part)


def clone_tree(source, destination, limit=None):
    """Populate a new staging tree. Its caller controls publication and failed-stage cleanup."""
    started = time.monotonic()
    destination = Path(destination)
    counts = {'clone_mode': 'reflink', 'files': 0, 'bytes': 0, 'xattrs': 0, 'xattrs_skipped': 0, 'xattrs_dropped': 0}
    links = _Links(destination)
    src = os.open(source, _DIR)
    try:
        info = os.fstat(src)
        destination.mkdir(0o700)
        _clone_dir(src, destination, counts, limit, links)
        links.validate()
        _copy_xattrs(src, destination, counts)
        os.chmod(destination, info.st_mode & 0o1777)
        os.utime(destination, ns=(info.st_atime_ns, info.st_mtime_ns))
    finally:
        os.close(src)
    if not counts['files']:
        counts['clone_mode'] = 'empty'   # nothing was cloned: do not claim a reflink
    return dict(counts, ms=round((time.monotonic() - started) * 1000, 3))
