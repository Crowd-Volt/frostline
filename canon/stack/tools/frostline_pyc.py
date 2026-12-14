"""frostline_pyc.py: the bytecode cache of the kit's two entry points, the installed `frostline` command (frostline_client.py,
any account) and the service-side CLI (bin/frostline, which imports frostline.py: cv-ci r4).

A script is compiled from source on every run, as is every module it imports when the kit is read-only (`python3 -B`). For
frostline.py (21.5k lines) that is 0.23-0.38 s of CPU per call (MEASURED on a controller host, CI r4). Here the modules are imported from
a cache the caller owns:

    /var/tmp/frostline-pyc-UID/KEY/      exactly 0700 and UID's own at both levels (a folder anyone else made, one with any other
                                         mode, or a link, is not used); KEY names the kit's tools folder (inode and ctime: a
                                         new install or update is a new KEY, and the old KEYs are removed)

The cached files are checked-hash pycs: a file is used only if the hash of its source still matches, so a stale or swapped file
is recompiled and never run (the default timestamp pycs trust a size and a time).

No cache, and the old behaviour, when FROSTLINE_NO_PYCACHE is set or the folder cannot be used safely (nothing is ever refused
because of it); when a folder that is there is not safe, one line on stderr says which and how to fix it, once (a marker in the
caller's own cache folder). This file is imported before the cache is set, so it is kept small.
"""

import os
import sys
from collections.abc import Buffer

_DIR = 0o040000
_PRIVATE = 0o700


def _own_private_dir(path: str, uid: int) -> bool:
    """True when path is a real folder (not a link) that uid owns and nobody else can open: mode exactly 0700."""
    st = os.lstat(path)
    return (
        (st.st_mode & 0o170000) == _DIR
        and st.st_uid == uid
        and (st.st_mode & 0o7777) == _PRIVATE
    )


def _warn_once(path: str, uid: int) -> None:
    """One line, once: the marker is made with O_EXCL in the caller's own cache folder and removed when a cache is used again."""
    try:
        root = os.environ.get("XDG_CACHE_HOME") or os.path.join(
            os.path.expanduser("~"), ".cache"
        )
        folder = os.path.join(root, "frostline")
        os.makedirs(folder, 0o700, exist_ok=True)
        os.close(
            os.open(
                os.path.join(folder, "pyc-warned"),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
            )
        )
    except OSError:
        return  # no marker, no nagging
    sys.stderr.write(
        f"frostline: not using the bytecode cache: {path} is not a private folder of user {uid} (it must be a "
        "folder, mode 0700, owned by you); remove it and the next command makes it again. This is said once.\n"
    )


def _checked_hash_loader() -> None:
    """Make the import system write checked-hash pycs for every source file it compiles (it writes timestamp pycs by default)."""
    from importlib import machinery, util

    class _Loader(machinery.SourceFileLoader):
        def set_data(self, path: str, data: Buffer, *, _mode: int = 0o666) -> None:
            data = bytes(data)
            if (
                path.endswith(".pyc") and len(data) > 16 and data[4:8] == b"\0\0\0\0"
            ):  # a timestamp pyc: flags are 0
                try:
                    with open(self.path, "rb") as f:
                        digest = util.source_hash(f.read())
                    data = (
                        data[:4] + b"\3\0\0\0" + digest + data[16:]
                    )  # flags 0b11: hash based, checked against the source
                except OSError:
                    return  # no source to hash: write nothing
            return super().set_data(path, data, _mode=_mode)

    hook = machinery.FileFinder.path_hook(
        (machinery.ExtensionFileLoader, machinery.EXTENSION_SUFFIXES),
        (_Loader, machinery.SOURCE_SUFFIXES),
        (machinery.SourcelessFileLoader, machinery.BYTECODE_SUFFIXES),
    )
    sys.path_hooks.insert(0, hook)
    sys.path_importer_cache.clear()


def use(entry: str) -> None:
    """Import from (and write to) the caller's own cache for the tools folder holding ENTRY, when it can be used safely."""
    if os.environ.get("FROSTLINE_NO_PYCACHE"):
        return
    try:
        uid = os.getuid()
        tools = os.stat(os.path.dirname(os.path.abspath(entry)))
        base = f"/var/tmp/frostline-pyc-{uid}"
        try:
            os.mkdir(base, _PRIVATE)
        except FileExistsError:
            pass
        if not _own_private_dir(
            base, uid
        ):  # never a link, always ours, never open to others
            return _warn_once(base, uid)
        key = f"{tools.st_ino:x}-{tools.st_ctime_ns:x}"
        prefix = os.path.join(base, key)
        try:
            os.mkdir(prefix, _PRIVATE)
            fresh = True
        except FileExistsError:
            fresh = False
        if not _own_private_dir(prefix, uid):
            return _warn_once(prefix, uid)
        if fresh:
            import shutil

            for old in os.listdir(base):  # a kit that is no longer installed
                if old != key:
                    shutil.rmtree(os.path.join(base, old), ignore_errors=True)
        _checked_hash_loader()  # before the prefix is set: these imports use the system's own bytecode
        sys.pycache_prefix = prefix
        sys.dont_write_bytecode = False
        try:
            os.unlink(
                os.path.join(
                    os.environ.get("XDG_CACHE_HOME")
                    or os.path.join(os.path.expanduser("~"), ".cache"),
                    "frostline",
                    "pyc-warned",
                )
            )
        except OSError:
            pass
    except OSError:
        pass
