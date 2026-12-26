#!/usr/bin/env python3
"""frostline_openat.py: open a path beneath a directory file descriptor, with every link refused, so a path that changes between a
check and its use cannot lead anywhere else (openat2(2) RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS, or one
O_NOFOLLOW openat per component on a kernel without openat2). The fd is what gets used: read, written, or handed on."""

import contextlib
import errno
import os
import stat
import time

RESOLVE_NO_XDEV, RESOLVE_NO_MAGICLINKS, RESOLVE_NO_SYMLINKS, RESOLVE_BENEATH = (
    0x01,
    0x02,
    0x04,
    0x08,
)
_OPENAT2: list = []


def openat2(
    dirfd: int,
    rel: str | os.PathLike[str],
    flags: int,
    mode: int = 0,
    *,
    follow_links: bool = False,
    no_xdev: bool = False,
) -> int | None:
    """openat2(2) with every link refused and no escape from DIRFD; None when the kernel has no openat2"""
    if _OPENAT2 == [False]:
        return None
    import ctypes
    import struct

    if not _OPENAT2:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            libc.syscall.restype = ctypes.c_long
            _OPENAT2[:] = [libc]
        except OSError:
            _OPENAT2[:] = [False]
            return None
    libc = _OPENAT2[0]
    how = ctypes.create_string_buffer(
        struct.pack(
            "=QQQ",
            flags | os.O_CLOEXEC,
            mode if flags & os.O_CREAT else 0,
            RESOLVE_BENEATH
            | RESOLVE_NO_MAGICLINKS
            | (RESOLVE_NO_XDEV if no_xdev else 0)
            | (0 if follow_links else RESOLVE_NO_SYMLINKS),
        )
    )
    fd = libc.syscall(
        ctypes.c_long(437),
        ctypes.c_int(dirfd),
        ctypes.c_char_p(os.fsencode(rel)),
        how,
        ctypes.c_size_t(24),
    )
    if fd < 0:
        err = ctypes.get_errno()
        if err == 38:  # ENOSYS
            _OPENAT2[:] = [False]
            return None
        raise OSError(err, os.strerror(err), rel)
    return fd


def open_beneath(
    dirfd: int,
    rel: str | os.PathLike[str],
    flags: int,
    mode: int = 0o600,
    *,
    follow_links: bool = False,
    no_xdev: bool = False,
) -> int:
    """Open inside DIRFD. Only follow links when the kernel can enforce containment."""
    # openat2's char* would end the name at a NUL and openat raises: refused before either
    if "\0" in str(rel):
        raise OSError(errno.EINVAL, "a path with a NUL is refused", rel)
    parts = [x for x in str(rel).split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        raise OSError(18, "a path with .. is refused", rel)
    if not parts:
        return os.open(".", (flags & ~os.O_CREAT) | os.O_CLOEXEC, dir_fd=dirfd)
    fd = openat2(
        dirfd, "/".join(parts), flags, mode, follow_links=follow_links, no_xdev=no_xdev
    )
    if fd is not None:
        return fd
    if no_xdev:
        raise OSError(errno.ENOSYS, "mount-confined open requires openat2", rel)
    cur = dirfd  # no openat2: one O_NOFOLLOW openat per component
    x = parts[0]
    try:
        for x in parts[:-1]:
            nxt = os.open(
                x, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=cur
            )
            if cur != dirfd:
                os.close(cur)
            cur = nxt
        x = parts[-1]
        return os.open(x, flags | os.O_NOFOLLOW | os.O_CLOEXEC, mode, dir_fd=cur)
    except NotADirectoryError:
        # O_DIRECTORY|O_NOFOLLOW on a link is ENOTDIR here; openat2 says ELOOP for the same link, and so does this
        if stat.S_ISLNK(os.stat(x, dir_fd=cur, follow_symlinks=False).st_mode):
            raise OSError(errno.ELOOP, "a link on the way is refused", rel) from None
        raise
    finally:
        if cur != dirfd:
            os.close(cur)


def dir_beneath(anchor: str | os.PathLike[str], path: str | os.PathLike[str]) -> int:
    """An O_DIRECTORY fd of PATH, at or below ANCHOR: ANCHOR (a guest write root, which the guest cannot replace) is opened by path,
    nothing below it through a link. SEC-H2: a guest can rename and symlink anything below its write roots, frames/ and p/ included."""
    top, want = os.path.abspath(anchor), os.path.abspath(path)
    if os.path.commonpath([top, want]) != top:
        raise OSError(errno.EXDEV, f"not below the guest write root {top}", want)
    afd = os.open(top, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        return open_beneath(
            afd, os.path.relpath(want, top), os.O_RDONLY | os.O_DIRECTORY
        )
    finally:
        os.close(afd)


def write_beneath(
    anchor: str | os.PathLike[str],
    path: str | os.PathLike[str],
    data: bytes,
    mode: int = 0o666,
    chmod: int | None = None,
) -> None:
    """Replace PATH (below ANCHOR) with DATA: a new O_EXCL temp beside it, renamed over the name by the directory fd, so a link,
    FIFO or file the guest put at either name is replaced, never written through. CHMOD: the exact mode the new file gets (a
    rewrite keeps the old file's mode; MODE alone is cut by the umask)."""
    d = dir_beneath(anchor, os.path.dirname(os.path.abspath(path)))
    name = os.path.basename(path)
    tmp = f".{name}.{os.urandom(8).hex()}.tmp"
    try:
        fd = os.open(
            tmp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            mode,
            dir_fd=d,
        )
        try:
            if chmod is not None:
                os.fchmod(fd, chmod)
            with open(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, name, src_dir_fd=d, dst_dir_fd=d)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp, dir_fd=d)
            raise
    finally:
        os.close(d)


def unlink_beneath(
    anchor: str | os.PathLike[str], path: str | os.PathLike[str]
) -> None:
    """Remove the name PATH (below ANCHOR) by its directory fd; a missing name is fine, a link is removed, not followed."""
    try:
        d = dir_beneath(anchor, os.path.dirname(os.path.abspath(path)))
    except FileNotFoundError:
        return
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(os.path.basename(path), dir_fd=d)
    finally:
        os.close(d)


def read_beneath(
    anchor: str | os.PathLike[str], path: str | os.PathLike[str], limit: int
) -> bytes:
    """At most LIMIT bytes of PATH (below ANCHOR), only a regular file: no link followed, no FIFO waited on."""
    d = dir_beneath(anchor, os.path.dirname(os.path.abspath(path)))
    try:
        fd = os.open(
            os.path.basename(path),
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=d,
        )
    finally:
        os.close(d)
    with open(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        return f.read(limit)


def open_own(dirfd: int, name: str | os.PathLike[str]) -> int:
    """The folder NAME of DIRFD, open for listing, also one that is closed to this account, which owns it: such a one is opened
    to it (0700) first. No link is followed."""
    fd = os.open(
        name, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dirfd
    )
    try:
        if os.fstat(fd).st_mode & 0o700 != 0o700:
            os.chmod(f"/proc/self/fd/{fd}", 0o700)
        return os.open(
            f"/proc/self/fd/{fd}/.", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
        )
    finally:
        os.close(fd)


def empty_folder(top: int, seconds: float = float("inf"), rest: float = 0) -> int:
    """Remove what the folder open on TOP holds -> the bytes of its files. A guest may have made it: folders closed to this account
    are opened, folders in a folder are moved up into TOP before it goes, so none is nested too deep, no link is followed, and what
    lies on another file system stays. It ends after SECONDS, or when nothing more can go; what is left then stays. After each 20 ms
    of work it waits REST times as long as that took: a disk that serves few requests a second is then left to others."""
    device, end, freed = os.fstat(top).st_dev, time.monotonic() + seconds, 0
    since = time.monotonic()

    def clear(at: int) -> bool:
        """the files of AT go, and its folders: from TOP for good, from one of those up into TOP. Whether anything did"""
        nonlocal freed, since
        went = False
        with os.scandir(at) as entries:  # as they lie on the disk, 16 to a block
            names = [e.name for e in sorted(entries, key=lambda e: e.inode())]
        for name in names:
            now = time.monotonic()
            if now > end:
                return False
            if rest and now - since > 0.02:
                time.sleep((now - since) * rest)
                since = time.monotonic()
            with contextlib.suppress(OSError):
                st = os.stat(name, dir_fd=at, follow_symlinks=False)
                if not stat.S_ISDIR(st.st_mode):
                    os.unlink(name, dir_fd=at)
                    freed += st.st_size
                elif st.st_dev != device:
                    continue
                else:
                    fd = open_own(at, name)  # a closed one can neither move nor go
                    try:
                        if at == top:
                            went = clear(fd) or went
                            os.rmdir(name, dir_fd=top)
                        else:
                            up = f".up-{os.urandom(8).hex()}"
                            os.rename(name, up, src_dir_fd=at, dst_dir_fd=top)
                    finally:
                        os.close(fd)
                went = True
        return went

    while clear(top):
        pass
    return freed


def remove_folder(path: str | os.PathLike[str], rest: float = 0) -> None:
    """Remove the folder PATH (not a link) with all it holds, as empty_folder does (REST too); an OSError says what stayed."""
    parent = os.open(
        os.path.dirname(os.path.abspath(path)),
        os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC,
    )
    try:
        name = os.path.basename(os.path.abspath(path))
        fd = open_own(parent, name)
        try:
            empty_folder(fd, rest=rest)
        finally:
            os.close(fd)
        os.rmdir(name, dir_fd=parent)
    finally:
        os.close(parent)
