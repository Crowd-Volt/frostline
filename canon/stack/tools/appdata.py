#!/usr/bin/env python3
"""canon4.25 goal 1: save a launch's application home as the app's data on its device (root's rule: app data persists across
`down`/`up` and reboots, as on the simulator).

    appdata.py save PREFIX STORE [--control DIR]
                                     run.sh, when the launch ends (processes stopped, before the prefix tmpfs is unmounted)
    appdata.py save PREFIX STORE --periodic --control DIR
                                     canon4.26: the supervisor, every FROSTLINE_APP_DATA_PERIOD s (default 300) while the app
                                     runs, so a session killed without its teardown keeps a recent save (a live copy: files that
                                     vanish mid-copy are skipped). Saves are serialized by store_lock(STORE).

canon4.36 (lab 2 t104): every writer of a store (these saves, `frostline data clear`, --clear-state, push-file) holds
store_lock(STORE), a lock file next to the store, so clearing (which renames the store aside) cannot race a save. The teardown
save leaves CONTROL/appdata-final (lab 3 v163: the launch's host-owned R/control/<run name>/, given with --control; the device
can write PREFIX); a periodic save that gets the lock after it (or once run.sh wrote CONTROL/teardown), or that has no
--control, does nothing, so a late periodic copy never replaces the final one. A crash between the two renames below leaves home.old and no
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


class ForkError(Exception):
    def __init__(self, kind, message, **extra):
        super().__init__(message)
        self.kind, self.message, self.extra = kind, message, extra


def tree_size(root):
    """(files, bytes) of a tree, links not followed"""
    files = size = 0
    for folder, dirs, names in os.walk(root):
        for n in names:
            try:
                size += os.lstat(os.path.join(folder, n)).st_size
                files += 1
            except OSError:
                pass
    return files, size


def fork(src, dst, limit=None):
    """copy the saved home of store SRC into the empty store DST (agent sessions: one login serves several devices). Copy-on-write
    where the filesystem has it (cp --reflink=always), a plain copy otherwise; the new home appears whole (home.new, then a rename).
    SRC must not be saved to meanwhile: its lock is held, and the caller has checked that no live session holds it.
    -> {'method', 'files', 'bytes', 'seconds'}"""
    import shutil
    import subprocess
    import time
    src, dst = Path(src), Path(dst)
    # both locks, in one order, so two forks in opposite directions cannot wait for each other
    first, second = sorted((src, dst), key=str)
    with store_lock(first), store_lock(second):
        home = next((src / n for n in ('home', 'home.old') if (src / n).is_dir()), None)
        if home is None:
            raise ForkError('not-found', 'no saved data to copy')
        if (dst / 'home').exists() or (dst / 'home.old').exists():
            raise ForkError('exists', 'the target already has saved data')
        files, size = tree_size(home)
        if limit is not None and size > limit:
            raise ForkError('too-big', 'the saved data is %d bytes, over the limit of %d' % (size, limit), bytes=size, limit=limit)
        dst.mkdir(mode=0o700, parents=True, exist_ok=True)
        new = dst / 'home.new'
        shutil.rmtree(new, ignore_errors=True)
        t0 = time.monotonic()
        method = 'reflink'
        done = subprocess.run(['cp', '-a', '--reflink=always', '--', str(home), str(new)], stdin=subprocess.DEVNULL, capture_output=True)
        if done.returncode:
            shutil.rmtree(new, ignore_errors=True)
            method = 'copy'
            done = subprocess.run(['cp', '-a', '--reflink=never', '--', str(home), str(new)], stdin=subprocess.DEVNULL, capture_output=True)
            if done.returncode:
                shutil.rmtree(new, ignore_errors=True)
                raise ForkError('copy-failed', 'cp failed: %s' % done.stderr.decode(errors='replace')[-200:])
        os.rename(new, dst / 'home')
        try:
            meta = json.loads((src / 'meta.json').read_text())
        except (OSError, ValueError):
            meta = {}
        tmp = dst / '.meta.json.tmp'
        tmp.write_text(json.dumps(dict(meta, forked_from=src.parent.name, forked_at=time.time())))
        os.rename(tmp, dst / 'meta.json')
        return {'method': method, 'files': files, 'bytes': size, 'seconds': round(time.monotonic() - t0, 3)}


def save(prefix, store, periodic=False, control=None):
    """lab 3 v163: the teardown and final-save markers live in the launch's host-owned control folder CONTROL
    (R/control/<run name>/: `teardown` from run.sh, `appdata-final` from the teardown save), given by the caller from the
    session, never found from PREFIX, which the device can write (a device-made marker there stopped every periodic save).
    A periodic save without CONTROL does nothing: it could not tell that the final save has already run."""
    final = Path(control) / 'appdata-final' if control else None
    with store_lock(store):   # canon4.26: a periodic save and the teardown save never interleave
        if periodic and final is None:
            return {'saved': False, 'periodic': True, 'why': 'no control folder for this launch (needed to order periodic saves)'}
        if periodic and (final.exists() or (Path(control) / 'teardown').exists()):
            return {'saved': False, 'periodic': True, 'why': 'the launch is ending; the teardown save is the last one'}
        try:
            out = _save(prefix, store, periodic)
        finally:
            if not periodic and final is not None:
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
    args, periodic, control = list(argv[1:]), False, None
    if '--periodic' in args:
        args.remove('--periodic')
        periodic = True
    if '--control' in args:
        k = args.index('--control')
        control = args[k + 1] if k + 1 < len(args) else None
        del args[k:k + 2]
    if len(args) != 3 or args[0] != 'save' or ('--control' in argv and not control):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        out = save(args[1], args[2], periodic=periodic, control=control)
    except Exception as error:   # noqa: BLE001 - reported, never fails the teardown
        out = {'saved': False, 'error': repr(error)[:400]}
    print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
