#!/usr/bin/env python3
"""canon4.25 goal 1: save a launch's application home as the app's data on its device (root's rule: app data persists across
`down`/`up` and reboots, as on the simulator).

    appdata.py save PREFIX STORE     run.sh, when the launch ends (processes stopped, before the prefix tmpfs is unmounted)
    appdata.py save PREFIX STORE --periodic
                                     canon4.26: the supervisor, every FROSTLINE_APP_DATA_PERIOD s (default 300) while the app
                                     runs, so a session killed without its teardown keeps a recent save (a live copy: files that
                                     vanish mid-copy are skipped). Saves are serialized by store_lock(STORE).

canon4.36 (lab 2 t104): every writer of a store (these saves, `frostline data clear`, --clear-state, push-file) holds
store_lock(STORE), a lock file next to the store, so clearing (which renames the store aside) cannot race a save. The teardown
save leaves PREFIX/.frostline-appdata-final; a periodic save that gets the lock after it (or once teardown has begun) does
nothing, so a late periodic copy never replaces the final one. A crash between the two renames below leaves home.old and no
home; the next save (and the runner's restore) takes home.old back instead of losing it.

PREFIX/Users/runner is copied to STORE/home.new, which then replaces STORE/home (the old tree is moved aside first, so a reader
sees the old or the new tree, never half of one); STORE/meta.json records when and how much. tmp/ is not kept (CoreSimulator
clears it at boot), nor sockets, FIFOs or device nodes. Nothing is saved when PREFIX/.frostline-appdata.json is missing (the
runner never got to restore) or says the restore was skipped (the saved tree stays as it was rather than being replaced by a
fresh home). One JSON line on stdout.
"""
import contextlib
import fcntl
import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path


def _copy(src, dst, counts):
    os.mkdir(dst, 0o700)
    try:
        it = os.scandir(src)
    except FileNotFoundError:   # canon4.26: a live (periodic) copy: the folder went meanwhile
        counts['vanished'] = counts.get('vanished', 0) + 1
        return
    with it:
        for e in it:
            s, d = os.path.join(src, e.name), os.path.join(dst, e.name)
            try:
                _entry(e, s, d, counts)
            except FileNotFoundError:
                counts['vanished'] = counts.get('vanished', 0) + 1
    try:
        shutil.copystat(src, dst, follow_symlinks=False)
    except FileNotFoundError:
        pass


def _entry(e, s, d, counts):
    st = e.stat(follow_symlinks=False)
    if stat.S_ISLNK(st.st_mode):
        os.symlink(os.readlink(s), d)
    elif stat.S_ISDIR(st.st_mode):
        _copy(s, d, counts)
    elif stat.S_ISREG(st.st_mode):
        shutil.copy2(s, d, follow_symlinks=False)
        counts['files'] += 1
        counts['bytes'] += st.st_size
    else:
        counts['skipped_special'] += 1


@contextlib.contextmanager
def store_lock(store):
    """Exclusive lock for one app's saved data (a file beside the store, so it outlives the store being renamed or removed)."""
    store = Path(store)
    store.parent.mkdir(parents=True, exist_ok=True)
    with open(store.parent / ('.%s.lock' % store.name), 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        yield


def save(prefix, store, periodic=False):
    final = Path(prefix) / '.frostline-appdata-final'
    with store_lock(store):   # canon4.26: a periodic save and the teardown save never interleave
        if periodic and (final.exists() or (Path(prefix) / '.frostline-teardown').exists()):
            return {'saved': False, 'periodic': True, 'why': 'the launch is ending; the teardown save is the last one'}
        try:
            out = _save(prefix, store, periodic)
        finally:
            if not periodic:
                try:
                    final.touch()
                except OSError:
                    pass
    return dict(out, periodic=True) if periodic else out


def _save(prefix, store, periodic):
    t0 = time.monotonic()
    prefix, store = Path(prefix), Path(store)
    home = prefix / 'Users/runner'
    try:
        status = json.loads((prefix / '.frostline-appdata.json').read_text())
    except (OSError, ValueError):
        return {'saved': False, 'why': 'the runner never restored this launch\'s data (no .frostline-appdata.json)'}
    if status.get('restore') == 'skipped':
        return {'saved': False, 'why': 'the restore was skipped (%s); the saved data is kept as it was' % status.get('why')}
    if not home.is_dir():
        return {'saved': False, 'why': 'no application home in the prefix'}
    store.mkdir(parents=True, exist_ok=True, mode=0o700)
    new, old = store / 'home.new', store / 'home.old'
    if not (store / 'home').exists() and old.is_dir():
        os.rename(old, store / 'home')   # a save that crashed between its two renames: the last good tree comes back
    for p in (new, old):
        if p.exists():
            shutil.rmtree(p)
    counts = {'files': 0, 'bytes': 0, 'skipped_special': 0}
    os.mkdir(new, 0o700)
    with os.scandir(home) as it:
        for e in it:
            if e.name == 'tmp':
                os.mkdir(new / 'tmp', 0o700)
                continue
            try:
                _entry(e, os.path.join(home, e.name), str(new / e.name), counts)
            except FileNotFoundError:
                counts['vanished'] = counts.get('vanished', 0) + 1
    if (store / 'home').exists():
        os.rename(store / 'home', old)
    os.rename(new, store / 'home')
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)
    meta = dict(counts, saved_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), seconds=round(time.monotonic() - t0, 3))
    tmp = store / '.meta.json.tmp'
    tmp.write_text(json.dumps(meta) + '\n')
    os.rename(tmp, store / 'meta.json')
    return dict(meta, saved=True, store=str(store))


def main(argv):
    if len(argv) not in (4, 5) or argv[1] != 'save' or (len(argv) == 5 and argv[4] != '--periodic'):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        out = save(argv[2], argv[3], periodic=len(argv) == 5)
    except Exception as error:   # noqa: BLE001 - reported, never fails the teardown
        out = {'saved': False, 'error': repr(error)[:400]}
    print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
