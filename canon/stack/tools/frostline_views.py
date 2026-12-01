#!/usr/bin/env python3
"""Cached resource views: keep the active kit's and the last N kits', remove the rest (canon4.34, alpha gate 2).

Each launch mounts a read-only resource view from STATE_DIR/views/<key> (runtime/ui-runtime-inputs/view_cache.py). The key
covers the derived runtime receipt, so every kit derive starts a new generation of views; nothing removed the old ones
(MEASURED canon4.33 main lab: 38 views, 24 GB, ~0.5 GB per kit).

  generation   a view's derived runtime receipt (record.json key.runtime_tree, "receipt:<sha256>"): one per kit derive.
               The active generation is machine.json derived.runtime.receipt_sha256.
  kept         the active generation; the KEEP most recently used other generations (FROSTLINE_VIEW_KEEP, default 2);
               (every variant of the active kit: additions, -glass, -car, -xct share its generation); the newest other view
               with a donor.json (lab 3 v73: the next view build hard-links its symlinks); any view named in STATE_DIR/views/PINS or FROSTLINE_VIEW_PINS (a view key or "receipt:<sha>",
               8+ hex prefixes); any view mounted anywhere (mountinfo); any view used or built in the last RECENT_S.
  removed      the rest: renamed to views/.gc-<key>-<time> (so no launch can pick it up), then unlinked. Also stale
               .build-* (older than 1 h) and .revoked-* entries.

"Used" is views/<key>/.used, touched by view_cache.install() at every reuse or build (canon4.34); a view from before that
has only its build time. Deletion never changes a file's mode: a view hard-links sealed runtime files, and a chmod on one of
those changes every link (a recursive chmod once broke every kit). Only a directory that refuses an unlink is given u+wx.
"""
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

KEY = re.compile(r'[0-9a-f]{64}')
RECENT_S = 3600
STALE_BUILD_S = 3600


# root ruling 9 / REVIEW-1430 F2: the sudo rules name each resolved kit directory, never the /opt/frostline link; the helper
# is this kit's own (resolved), so a flip of the link mid-call never mixes kits.
INSTALLED_HELPER = os.path.realpath('/opt/frostline/stack/tools/frostline_mount.py')


def _umount_commands():
    """the unmount forms a launch uses (launch.py: FROSTLINE_VIEW_UMOUNT = the installed kit's root helper; the lab route:
    sudo -n umount -l), in the order to try."""
    out = []
    if os.environ.get('FROSTLINE_VIEW_UMOUNT'):
        out.append(json.loads(os.environ['FROSTLINE_VIEW_UMOUNT']))
    if os.path.exists('/etc/frostline/userns.json'):   # tenancy P2: inside the account's launcher namespace: no sudo, the holder unmounts
        if os.path.isfile(INSTALLED_HELPER):
            out.append(['/usr/bin/python3', '-B', INSTALLED_HELPER, 'umount', '-l'])
        return out
    if os.path.isfile(INSTALLED_HELPER):
        out.append(['sudo', '-n', '/usr/bin/python3', '-B', INSTALLED_HELPER, 'umount', '-l'])
    out.append(['sudo', '-n', 'umount', '-l'])
    return out
NS = re.compile(r'/(dn|sr)-[0-9a-f]{8}/')
LIVE_NS_S = 600


def _view_mounts():
    """[(view key, mount target)] for every bind mount of a stored view (mountinfo root .../views/<key>/runtime-resources)."""
    out = []
    try:
        with open('/proc/self/mountinfo') as f:
            for line in f:
                fields = line.split()
                root, target = fields[3].replace('\\040', ' '), fields[4].replace('\\040', ' ')
                m = re.search(r'/views/([0-9a-f]{64})/runtime-resources$', root)
                if m:
                    out.append((m.group(1), target))
    except OSError:
        pass
    return out


def _live_text():
    """the argv and (readable) environment of every process: a launch names its prefix there (run.py, monitor, stallsnap argv;
    every Darwin process's __mldr_vchroot)."""
    chunks = []
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        for name in ('cmdline', 'environ'):
            try:
                with open('/proc/%s/%s' % (pid, name), 'rb') as f:
                    chunks.append(f.read().replace(b'\0', b'\n').decode('utf-8', 'surrogateescape'))
            except OSError:
                pass
    return '\n'.join(chunks)


def mount_state(now=None):
    """{view key: {'live': [targets], 'stale': [targets]}}. A mount is live while a process names its prefix namespace
    (<state>/dn-XXXXXXXX or sr-XXXXXXXX) or that namespace changed in the last LIVE_NS_S; else it is a leftover of a launch that
    ended without its unmount (MEASURED canon4.34 main lab: 40 view mounts on prefixes no process used, back to 11-10)."""
    now = time.time() if now is None else now
    text = None
    out = {}
    for key, target in _view_mounts():
        m = NS.search(target + '/')
        ns = target[:m.end() - 1] if m else None
        live = True
        if ns is not None:
            if text is None:
                text = _live_text()
            try:
                recent = now - os.lstat(ns).st_mtime < LIVE_NS_S
            except OSError:
                recent = False
            live = recent or (ns + '/') in text or text.count(ns) > 0
        out.setdefault(key, {'live': [], 'stale': []})['live' if live else 'stale'].append(target)
    return out


STABLE_TARGET = re.compile(r'/sr-[0-9a-f]{8}/p/runtime-resources$')


def _stable_locks(target: str) -> tuple[Path, Path]:
    """(mount lock, live lock) of a stable root, the files run.py's launches use: .sr-lock-<key8> serializes a check-and-mount,
    and every launch that is on the root holds a shared lock on .sr-live-<key8> for as long as it lives."""
    root = Path(target).parent.parent
    return root.parent / ('.sr-lock-' + root.name[3:]), root.parent / ('.sr-live-' + root.name[3:])


def release_stale_stable(log: Callable[[str], None] | None = None, dry_run: bool = False) -> dict[str, list[dict[str, str]]]:
    """Unmount the shared stable roots (<state>/sr-XXXXXXXX/p/runtime-resources) that no launch uses. A stable root outlives its
    devices by design, and the mount helper never lets a launch replace a view that others may use, so a kit update that changes
    the view under the same key (same stable path) is refused its first launch while an older view still holds it.
    Used at an update and at `down --all`. A root is released only under both of its locks, taken without waiting: the mount lock
    (a launch is checking or mounting it) and the live lock (a launch holds it shared for its whole life, so a device that just
    reused the root cannot lose it between its mount and its first process). Under the locks the mount table and the processes
    are read again, and a root any process still names is left. Returns {'released': [...], 'errors': [...], 'skipped': [...]}."""
    released: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    for key, target in _view_mounts():
        if not STABLE_TARGET.search(target):
            continue
        view = key[:16]
        mount_lock, live_lock = _stable_locks(target)
        opened = []
        try:
            for path in (mount_lock, live_lock):
                opened.append(open(path, 'a'))
            try:
                for handle in opened:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                skipped.append({'target': target, 'view': view, 'why': 'in use by a launch'})
                continue
            if target not in {t for _, t in _view_mounts()}:
                continue   # gone while we were taking the locks
            root = target[:-len('/p/runtime-resources')]
            if root in _live_text():
                skipped.append({'target': target, 'view': view, 'why': 'a process names this root'})
                continue
            if dry_run:
                released.append({'target': target, 'view': view})
                continue
            for cmd in _umount_commands():
                try:
                    subprocess.run(cmd + [target], timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except (subprocess.TimeoutExpired, OSError):
                    continue
                if target not in {t for _, t in _view_mounts()}:
                    break
            if target in {t for _, t in _view_mounts()}:
                errors.append({'target': target, 'view': view, 'error': 'still mounted after umount'})
                continue
            released.append({'target': target, 'view': view})
            if log:
                log(f'released the unused stable view {target} (view {view})')
        except OSError as e:
            errors.append({'target': target, 'view': view, 'error': repr(e)})
        finally:
            for handle in opened:
                handle.close()
    return {'released': released, 'errors': errors, 'skipped': skipped}


def _record(view):
    try:
        return json.loads((view / 'record.json').read_text())
    except (OSError, ValueError):
        return None


def _last_used(view, rec):
    t = [(rec or {}).get('built') or 0]
    for p in (view / '.used', view):
        try:
            t.append(os.lstat(p).st_mtime)
        except OSError:
            pass
    return max(t)


def _pins(views_dir):
    out = set()
    try:
        out |= {x.strip() for x in (views_dir / 'PINS').read_text().split() if x.strip() and not x.startswith('#')}
    except OSError:
        pass
    out |= {x.strip() for x in os.environ.get('FROSTLINE_VIEW_PINS', '').split(',') if x.strip()}
    return out


def _pinned(key, generation, pins):
    for p in pins:
        if p.startswith('receipt:'):
            if len(p) >= 16 and str(generation).startswith(p):
                return True
        elif len(p) >= 8 and key.startswith(p):
            return True
    return False


def plan(views_dir, machine, keep=None, now=None, mounted=None, recent_s=RECENT_S):
    """[(key, generation, last_used, verdict, why)], newest first; verdict 'keep' or 'remove'. Reads only."""
    views_dir = Path(views_dir)
    keep = int(os.environ.get('FROSTLINE_VIEW_KEEP', 2)) if keep is None else keep
    now = time.time() if now is None else now
    if mounted is None:   # the views a live launch holds; stale leftovers do not count (gc() unmounts them first)
        mounted = ['/views/%s/runtime-resources' % k for k, st in mount_state(now).items() if st['live']]
    derived = (machine or {}).get('derived') or {}
    active = 'receipt:' + ((derived.get('runtime') or {}).get('receipt_sha256') or '?')
    pins = _pins(views_dir)
    rows = []
    for v in sorted(views_dir.iterdir()) if views_dir.is_dir() else []:
        if not KEY.fullmatch(v.name) or not v.is_dir():
            continue
        rec = _record(v)
        k = (rec or {}).get('key') or {}
        rows.append([v.name, k.get('runtime_tree'), _last_used(v, rec)])
    # generations by their most recent use, active first
    gen_used = {}
    for name, gen, used in rows:
        gen_used[gen] = max(gen_used.get(gen, 0), used)
    others = [g for g, _ in sorted(gen_used.items(), key=lambda x: -x[1]) if g != active]
    kept_gens = set(others[:keep])
    # lab 3 v73 (L3-0380): a new view hard-links the newest other generation's identical symlinks (view_cache._donor: a view with
    # donor.json). Keep the newest donor-capable view outside the active generation, so the next update can reuse it.
    donor, donor_built = None, -1
    for name, gen, used in rows:
        if gen == active:
            continue
        try:
            b = json.loads((views_dir / name / 'donor.json').read_text()).get('built') or 0
        except (OSError, ValueError):
            continue
        if b > donor_built:
            donor, donor_built = name, b
    out = []
    for name, gen, used in sorted(rows, key=lambda r: -r[2]):
        why = None
        if gen == active:
            why = 'active kit'
        elif any(name in r for r in mounted):
            why = 'mounted'
        elif _pinned(name, gen, pins):
            why = 'pinned'
        elif now - used < recent_s:
            why = 'used in the last %d min' % (recent_s // 60)
        elif name == donor:
            why = 'reuse donor (the previous view)'
        elif gen in kept_gens:
            why = 'one of the last %d kits' % keep
        out.append((name, gen, used, 'keep' if why else 'remove', why or 'older kit'))
    return out


def _rmtree(path):
    """unlink a tree without changing any file's mode; a directory that refuses gets u+wx (directories are never hard links)."""
    def onerror(func, p, exc):
        parent = os.path.dirname(p)
        st = os.lstat(parent)
        if stat.S_ISDIR(st.st_mode) and not st.st_mode & stat.S_IWUSR:
            os.chmod(parent, stat.S_IMODE(st.st_mode) | stat.S_IWUSR | stat.S_IXUSR)
            func(p)
            return
        if func in (os.rmdir, os.unlink) and os.path.isdir(p) and not os.path.islink(p):
            st = os.lstat(p)
            os.chmod(p, stat.S_IMODE(st.st_mode) | stat.S_IWUSR | stat.S_IXUSR | stat.S_IRUSR)
            shutil.rmtree(p, onerror=onerror)
            return
        raise exc[1]
    shutil.rmtree(path, onerror=onerror)


def _bytes(path):
    n = 0
    seen = set()
    for root, dirs, files in os.walk(path):
        for f in files:
            try:
                st = os.lstat(os.path.join(root, f))
            except OSError:
                continue
            if st.st_nlink == 1 and (st.st_dev, st.st_ino) not in seen:   # a shared (hard-linked) inode frees nothing here
                seen.add((st.st_dev, st.st_ino))
                n += st.st_blocks * 512
    return n


def gc(views_dir, machine, keep=None, dry_run=False, measure=False, log=None):
    views_dir = Path(views_dir)
    t0 = time.monotonic()
    mounts = mount_state()
    rows = plan(views_dir, machine, keep=keep,
                mounted=['/views/%s/runtime-resources' % k for k, st in mounts.items() if st['live']])
    removed, kept, errors, freed, unmounted = [], [], [], 0, 0
    for name, gen, used, verdict, why in rows:
        if verdict == 'keep':
            kept.append({'key': name[:16], 'generation': str(gen)[:16], 'why': why})
            continue
        src = views_dir / name
        if measure:
            freed += _bytes(src)
        if dry_run:
            removed.append({'key': name[:16], 'generation': str(gen)[:16], 'why': why})
            continue
        stale = (mounts.get(name) or {}).get('stale') or []
        for target in stale:   # a leftover mount of an ended launch: lazy unmount (the launch's own cleanup path)
            for cmd in _umount_commands():
                subprocess.run(cmd + [target], timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if target not in {t for _, t in _view_mounts()}:
                    break
        if stale and name in {k for k, _ in _view_mounts()}:
            errors.append({'key': name[:16], 'error': 'still mounted after umount'})
            continue
        unmounted += len(stale)
        dst = views_dir / ('.gc-%s-%d' % (name, int(time.time())))
        try:
            os.rename(src, dst)   # out of every launch's reach first
            _rmtree(dst)
            removed.append({'key': name[:16], 'generation': str(gen)[:16], 'why': why})
            if log:
                log('removed view %s (%s)' % (name[:16], why))
        except OSError as e:
            errors.append({'key': name[:16], 'error': repr(e)})
    now = time.time()
    for p in views_dir.iterdir() if views_dir.is_dir() else []:   # leftovers of crashed builds, revocations and earlier runs
        try:
            old = now - os.lstat(p).st_mtime > STALE_BUILD_S
        except OSError:
            continue
        if p.name.startswith('.gc-') or ((p.name.startswith('.build-') or p.name.startswith('.revoked-')) and old):
            if not dry_run:
                try:
                    _rmtree(p)
                    removed.append({'key': p.name[:24], 'why': 'leftover'})
                except OSError as e:
                    errors.append({'key': p.name[:24], 'error': repr(e)})
    out = {'views_dir': str(views_dir), 'kept': kept, 'removed': removed, 'errors': errors, 'dry_run': dry_run,
           'stale_mounts_unmounted': unmounted,
           'seconds': round(time.monotonic() - t0, 1)}
    if measure:
        out['freed_bytes'] = freed
    return out


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def sweep_dead_cache_builds(dyld_dir, dry_run=False, log=None):
    """canon4.35 (lab 3 v81, MEASURED: 10 interrupted builds = 52 GB): a shared-cache build stages in
    protected/dyld/<key>.staging-<builder pid> and renames it into place when done; a builder that was stopped or died leaves
    3-6 GB behind that nothing removed. Remove a staging directory only when its builder PID no longer exists.
    Also sweep interrupted carry and relocation stages and retired directories."""
    dyld_dir = Path(dyld_dir)
    try:
        fd = os.open(dyld_dir, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:
        return {'removed': [], 'kept_live': [], 'errors': [], 'freed_bytes': 0}
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return _sweep_dead_cache_builds(dyld_dir, dry_run, log)
    finally:
        os.close(fd)


def _sweep_dead_cache_builds(dyld_dir: Path, dry_run: bool, log: Callable[[str], None] | None) -> dict:
    out = {'removed': [], 'kept_live': [], 'errors': [], 'freed_bytes': 0}
    dyld_dir = Path(dyld_dir)
    for p in dyld_dir.glob('.gc-*'):
        if not re.fullmatch(r'\.gc-.+\.(?:staging|carry|relocate|refused|retired)-\d+(?:-\d+)?', p.name) or p.is_symlink():
            continue
        n = _bytes(p)
        try:
            if not dry_run:
                _rmtree(p)
            out['removed'].append(p.name[:40])
            out['freed_bytes'] += n
        except OSError as error:
            out['errors'].append({'dir': p.name[:40], 'error': repr(error)})
    for p in sorted(dyld_dir.iterdir()) if dyld_dir.is_dir() else []:
        m = re.fullmatch(r'(.+)\.(?:staging|carry|relocate|refused|retired)-(\d+)(?:-\d+)?', p.name)
        if not m or p.name.startswith('.gc-') or not p.is_dir() or p.is_symlink():
            continue
        if _pid_alive(int(m.group(2))):
            out['kept_live'].append(p.name[:40])
            continue
        n = _bytes(p)
        if dry_run:
            out['removed'].append(p.name[:40])
            out['freed_bytes'] += n
            continue
        try:
            dst = dyld_dir / ('.gc-%s' % p.name)
            os.rename(p, dst)
            _rmtree(dst)
            out['removed'].append(p.name[:40])
            out['freed_bytes'] += n
            if log:
                log('removed interrupted shared-cache build %s (builder pid %s gone, %.1f GB)' % (p.name[:40], m.group(2), n / 1e9))
        except OSError as e:
            out['errors'].append({'dir': p.name[:40], 'error': repr(e)})
    return out


def gc_for(cfg, **kw):
    """gc() for a resolved frostline config (frostline_config.resolve): its protected views and machine.json, and (canon4.35)
    the shared-cache builds whose builder exited."""
    try:
        swept = sweep_dead_cache_builds(Path(cfg.protected) / 'dyld', dry_run=kw.get('dry_run', False), log=kw.get('log'))
    except OSError as e:
        swept = {'error': repr(e)}
    try:
        machine = json.loads((Path(cfg.state) / 'machine.json').read_text())
    except (OSError, ValueError):
        return {'skipped': 'no machine.json (not derived yet)', 'cache_builds': swept}
    if not ((machine.get('derived') or {}).get('runtime') or {}).get('receipt_sha256'):
        return {'skipped': 'machine.json has no derived runtime receipt', 'cache_builds': swept}
    return dict(gc(Path(cfg.protected) / 'views', machine, **kw), cache_builds=swept)


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog='frostline _views-gc', description=__doc__.split('\n')[0])
    ap.add_argument('--views', help='views dir (default: the protected state views)')
    ap.add_argument('--machine', help='machine.json (default: the state machine.json)')
    ap.add_argument('--keep', type=int, default=None)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--measure', action='store_true', help='also sum the bytes a removal frees (walks each removed view)')
    ap.add_argument('--release-stable', action='store_true', help='only unmount the shared stable roots no launch uses (an update does this)')
    a = ap.parse_args(argv)
    if a.release_stable:
        try:
            out = release_stale_stable(log=lambda line: print(line, file=sys.stderr), dry_run=a.dry_run)
        except Exception as e:  # noqa: BLE001 - an update must never fail on this (a timeout, a vanished mount, a locked file)
            out = {'released': [], 'skipped': [], 'errors': [{'error': repr(e)}]}
        print(json.dumps(out, indent=1))
        return 0   # best effort: a root that stays mounted costs the next launch a fallback, never an update
    if a.views:
        machine = json.loads(Path(a.machine).read_text()) if a.machine else {}
        out = gc(a.views, machine, keep=a.keep, dry_run=a.dry_run, measure=a.measure)
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import frostline_config as FC
        out = gc_for(FC.resolve(export=False), keep=a.keep, dry_run=a.dry_run, measure=a.measure)
    print(json.dumps(out, indent=1))
    return 1 if out.get('errors') else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
