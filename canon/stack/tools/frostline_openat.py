#!/usr/bin/env python3
"""frostline_openat.py: open a path beneath a directory file descriptor, with every link refused, so a path that changes between a
check and its use cannot lead anywhere else (openat2(2) RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS, or one
O_NOFOLLOW openat per component on a kernel without openat2). The fd is what gets used: read, written, or handed on."""

import errno
import os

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
    try:
        for x in parts[:-1]:
            nxt = os.open(
                x, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=cur
            )
            if cur != dirfd:
                os.close(cur)
            cur = nxt
        return os.open(
            parts[-1], flags | os.O_NOFOLLOW | os.O_CLOEXEC, mode, dir_fd=cur
        )
    finally:
        if cur != dirfd:
            os.close(cur)
