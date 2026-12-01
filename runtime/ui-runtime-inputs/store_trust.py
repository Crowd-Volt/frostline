"""store_trust: one answer to "was this file put here by root, or is it the shared store's?" (tenancy P2).

Outside the launcher's namespace nothing changes: root's files are owned by uid 0 and the account's own by its uid.

Inside it (the account's user namespace maps only its own uid) the owner of every file that belongs to root, or to any other
account, shows as the overflow uid (65534). "Owned by root" cannot be read from the file there. The launcher checks, before it
enters, that the kit and each shared-store folder is root-owned, that no parent and no file mode lets anyone else write them, and
then mounts them read-only inside the namespace and lists their mount points in /etc/frostline/userns.json (itself a read-only
tmpfs the account cannot change). So the rule here is only: the path lies on one of those read-only mounts. A file that
anyone else wrote anywhere else keeps showing 65534 and is refused as before.

Files that are the account's own (the per-user writable layer: verdicts, locks, indexes) are still checked as `st_uid == getuid()`.
"""
import os
import stat

RECORD = '/etc/frostline/userns.json'
OVERFLOW_UID = 65534

_cache = {}


def record():
    """The launcher's record when this process runs inside its namespace, else None. Read once per process."""
    if 'record' not in _cache:
        data = None
        try:   # /etc/frostline is a folder only root can write on the host: only a holder's namespace has this record
            import json
            with open(RECORD) as f:
                data = json.load(f)
            if not isinstance(data, dict) or data.get('version') != 1 or data.get('uid') != os.getuid():
                data = None
        except (OSError, ValueError):
            data = None
        _cache['record'] = data
    return _cache['record']


def active():
    return record() is not None


def _mounts():
    """{mount point: options} of this mount namespace, the longest first."""
    rows = []
    with open('/proc/self/mountinfo') as f:
        for line in f:
            fields = line.split()
            if len(fields) > 5:
                rows.append((_unescape(fields[4]), fields[5].split(',')))
    # the longest mount point first; of several mounts on one point the LAST listed is the one on top
    order = sorted(range(len(rows)), key=lambda i: (-len(rows[i][0]), -i))
    return [rows[i] for i in order]


def _unescape(text):
    import re
    return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), text)


def shared(path):
    """True when path (resolved) lies on a mount the launcher recorded as trusted, that mount is read-only now, and no mount
    above it (nearer the path) is anything else."""
    rec = record()
    if rec is None:
        return False
    try:
        real = os.path.realpath(os.fspath(path))
    except (OSError, ValueError):
        return False
    trusted = rec.get('trusted') or []
    for point, options in _mounts():
        if real == point or real.startswith(point.rstrip('/') + '/'):
            return 'ro' in options and any(point == t or point.startswith(t.rstrip('/') + '/') for t in trusted)
    return False


def root_owned(st, path):
    """The file st (found at path) is root's: owned by uid 0 outside the namespace, on a trusted read-only mount inside it."""
    if st.st_uid == 0:
        return True
    return shared(path)


def mine_or_shared(st, path):
    """The file st (found at path) is this account's own, or the shared store's."""
    return st.st_uid == os.getuid() or shared(path)


def protected_dir(st, path):
    """A directory the runtime may trust as written only by its owner: this account's own without group/other write, or the
    shared store's (a read-only mount nobody here can write)."""
    return stat.S_ISDIR(st.st_mode) and not st.st_mode & 0o022 and mine_or_shared(st, path)
