#!/usr/bin/env python3
"""frostline_openat.py: open a path beneath a directory file descriptor, with every link refused, so a path that changes between a
check and its use cannot lead anywhere else (openat2(2) RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS, or one
O_NOFOLLOW openat per component on a kernel without openat2). The fd is what gets used: read, written, or handed on."""

import contextlib
import errno
import os
import stat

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
