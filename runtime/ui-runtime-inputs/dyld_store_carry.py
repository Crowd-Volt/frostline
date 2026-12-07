"""dyld_store_carry: the shared-cache carry across the tenancy store's per-key binds, and the per-view kit record (xct-dyld-cache).

Loaded beside dyld_cache.py (as store_trust.py is). Inside the launch namespace each generation the store published
(<store>.a/<uid>/protected/dyld/<key>) is its own read-only bind over the account's state folder, so a hard link from it into
the state is EXDEV although it is one file system (MEASURED lab 3 and lab 5 on sealed 4.38.32: every carry from a published
donor was refused, and the XCUITest view, which gets a new key after any re-derive, update or overlay and which no background
build makes, ran without the shared cache while `wait --for cache-ready` passed on the plain view's key). A carry from such a
donor copies the files instead; the copies are new inodes, so the image table's host-support rows are rebound to them.
"""
import contextlib
import errno
import json
import os
import shutil
import time
from pathlib import Path

COPY_FLOOR_BYTES = 4 << 30   # a carry that copies leaves at least this much of the file system free


def links_across(src_dir, dst_dir):
    """True when dst_dir cannot take hard links of src_dir's files: src_dir is another mount (EXDEV), or the kernel's hard-link
    protection refuses them (EPERM). The probe is the operation itself (src_dir/receipt.json linked into dst_dir, then removed)."""
    probe = Path(dst_dir) / '.link-probe'
    try:
        os.link(Path(src_dir) / 'receipt.json', probe)
    except OSError as error:
        if error.errno in (errno.EXDEV, errno.EPERM):
            return True
        raise
    probe.unlink()
    return False


def copy_room(src_dir, dst_dir, host_names, floor=None):
    """The bytes a copy of src_dir needs; ValueError when it would leave the file system under the floor free (it would fill the
    box; a refused carry only launches uncached)."""
    floor = COPY_FLOOR_BYTES if floor is None else floor
    src_dir = Path(src_dir)
    need = sum(f.stat().st_size for f in src_dir.iterdir() if f.is_file()) + sum((src_dir / 'host' / n).stat().st_size for n in host_names)
    vfs = os.statvfs(dst_dir)
    free = vfs.f_bavail * vfs.f_frsize
    if free - need < floor:
        raise ValueError('no room to copy the cache across the store mount: %d MB needed, %d MB free, %d MB kept free'
                         % (need >> 20, free >> 20, floor >> 20))
    return need


def place(src, dst, copy):
    """dst gets src: a hard link (the generations share the inode), or with copy a read-only copy of its bytes."""
    if copy:
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o444)
    else:
        os.link(src, dst)


def host_rebind(rows, host_dir, host_rel, identity):
    """{image name: identity} for the host-support rows of an image table (rows), named after the copies in host_dir: dyld_sim
    checks these copies against the cache."""
    return {name: identity(Path(host_dir) / Path(name.lstrip('/')).name) for name, _, _ in rows if name.lstrip('/') in host_rel}


def admitted(entry, gen_key, view, keep):
    """A kit's record after an admission of gen_key by a launch of `view`. Its key joins `keys` (prune and the store keep them);
    only a plain launch view ('app', or None from an older caller) sets `key`, which status, `wait --for cache-ready` and the
    boot readahead read: an XCUITest admission must not make them name the XCUITest view's generation. Clears that view's miss."""
    keys = [gen_key] + [k for k in entry.get('keys') or [entry.get('key')] if k and k != gen_key]   # newest first
    entry['keys'] = keys[:keep]
    if view != 'xct':
        entry['key'] = gen_key
    misses = {k: v for k, v in (entry.pop('misses', None) or {}).items() if k != view}
    return dict(entry, misses=misses) if misses else entry


def missed(entry, view, gen_key, reason):
    """A kit's record after a launch of `view` was refused the cache for a reason its next launch meets again. `plain` is the plain
    view's key then: a reader drops the miss once that key changes (or the box was re-derived since `at`)."""
    miss = {'key': gen_key, 'reason': str(reason)[:600], 'at': time.time(), 'plain': entry.get('key')}
    entry['misses'] = dict(entry.get('misses') or {}, **{view: miss})
    return entry


def update_kit(path, kid, home, change):
    """Apply change(entry) to kit kid's entry of the record at path ({} when new); write it only when it changed."""
    path = Path(path)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = {}
    old = data.get(kid) or {}
    entry = change(dict(old))
    if entry != old:
        data[kid] = dict(entry, at=time.time(), home=str(home))
        tmp = path.with_name(path.name + '.%d.tmp' % os.getpid())
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
        os.replace(tmp, path)
    return kid


def unlocked():
    """The no-op lock (note_kit runs inside admit's own lock)."""
    return contextlib.nullcontext()
