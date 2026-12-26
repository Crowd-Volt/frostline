#!/usr/bin/env python3
"""Cached resource views: keep the ones an installed kit can use, remove the rest (canon4.34, alpha gate 2).

Each launch mounts a read-only resource view from STATE_DIR/views/<key> (runtime/ui-runtime-inputs/view_cache.py). The key
holds the digest of the kit's resource_view.py (view_source) and the receipt of its additions, so a view whose two no installed
kit has is never reused (MEASURED canon4.33 main lab: 38 views, 24 GB, ~0.5 GB per kit). Every view of a runtime shares one
runtime_tree, so that cannot tell kits apart (lab 9: 13 views, one runtime_tree).

  source       a view's key, read from its donor.json (2 KB; record.json, tens of MB, only for a view without one). What the
               installed kits can use is frostline_store.kit_view_sources: the active kit, its rollback targets, KITS.
  kept         a view an installed kit uses (all of them when no installed kit was found); any view mounted by a live
               launch (mountinfo); any view used or built in the last RECENT_S; the newest other view with a donor.json
               (lab 3 v73: the next view build hard-links its symlinks).
  removed      the rest: renamed to views/.gc-<key>-<time> (so no launch can pick it up), then unlinked. Also stale
               .build-* (older than 1 h) and .revoked-* entries.
  left aside   a view in the shared store that did not pass its check (view_cache.passing): root's, so its account cannot remove it.
               Launches take another one of the same inputs, which goes once the first one is right again. The store's prune removes the
               wrong one when it finds it wrong itself (frostline_store.prune_views).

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
from collections.abc import Callable, Mapping
from pathlib import Path

KEY = re.compile(r'[0-9a-f]{64}')
RECENT_S = 3600
STALE_BUILD_S = 3600
VIEW_BYTES = 2_100_000_000   # MEASURED 12-23: 2006 MB on the disk; install.sh reads it, as text, for the room an update needs


# the helper is this kit's own, beside this file (resolved): a prefix link flip never mixes kits, and no fixed path is assumed
INSTALLED_HELPER = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'frostline_mount.py'))


def _umount_commands():
    """the unmount forms a launch uses (launch.py: FROSTLINE_VIEW_UMOUNT), then the installed kit's helper, which asks the
    namespace service."""
    out = []
    if os.environ.get('FROSTLINE_VIEW_UMOUNT'):
        out.append(json.loads(os.environ['FROSTLINE_VIEW_UMOUNT']))
    if os.path.isfile(INSTALLED_HELPER):
        out.append(['/usr/bin/python3', '-B', INSTALLED_HELPER, 'umount', '-l'])
    return out
NS = re.compile(r'/(dn|sr)-[0-9a-f]{8}/')
LIVE_NS_S = 600


def _view_mounts():
    """[(view key, mount target)] for every bind mount of a stored view (mountinfo root .../views/<key>/runtime-resources). A view that
    did not pass its check is renamed under its mounts (view_cache.py): it stands here by that name, .revoked-<key>-<time>."""
    out = []
    try:
        with open('/proc/self/mountinfo') as f:
            for line in f:
                fields = line.split()
                root, target = fields[3].replace('\\040', ' '), fields[4].replace('\\040', ' ')
                m = re.search(r'/views/([0-9a-f]{64}|\.revoked-[0-9a-f]{64}-\d+)/runtime-resources$', root)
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


def _key_doc(view: Path) -> tuple[dict, bool]:
    """(donor.json, True), else (record.json, False): both hold the view's key and build time."""
    for name in ('donor.json', 'record.json'):
        try:
            doc = json.loads((view / name).read_text())
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict):
            return doc, name == 'donor.json'
    return {}, False


def _last_used(view: Path, doc: dict) -> float:
    t = [doc.get('built') or 0]
    for p in (view / '.used', view):
        try:
            t.append(os.lstat(p).st_mtime)
        except OSError:
            pass
    return max(t)


def left_aside(views_dir: Path | str) -> list[dict]:
    """[{view, at}]: the views that did not pass their check, are still there as they were then, and that this account may not remove"""
    from frostline_store import ASIDE, aside_now
    out = []
    try:
        fd = os.open(views_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return []
    try:
        for name in sorted(os.listdir(fd)):
            if (m := ASIDE.fullmatch(name)) and (note := aside_now(fd, fd, m.group(1))):
                out.append({'view': m.group(1), 'at': note.get('at')})
    finally:
        os.close(fd)
    return out


def _void_notes(views_dir: Path) -> list[Path]:
    """the notes about views that are gone or were repaired (built again), and what a killed launch left of writing one"""
    held = {f".aside-{row['view']}.json" for row in left_aside(views_dir)}
    return [p for p in views_dir.glob('.aside-*') if p.name not in held] if views_dir.is_dir() else []


def plan(views_dir: Path | str, sources: Mapping[str, set[str] | None], now: float | None = None,
         mounted: list[str] | None = None, recent_s: int = RECENT_S) -> list[tuple[str, str | None, float, str, str]]:
    """[(key, source, last_used, verdict, why)], newest first; verdict 'keep' or 'remove'. `sources`: what the installed kits' views
    are made of (frostline_store.kit_view_sources). Reads only."""
    from frostline_store import usable_view
    views_dir = Path(views_dir)
    now = time.time() if now is None else now
    if mounted is None:   # the views a live launch holds; stale leftovers do not count (gc() unmounts them first)
        mounted = ['/views/%s/runtime-resources' % k for k, st in mount_state(now).items() if st['live']]
    rows, donors, usable, spare = [], [], set(), set()
    aside = {row['view'] for row in left_aside(views_dir)}
    for v in sorted(views_dir.iterdir()) if views_dir.is_dir() else []:
        if not KEY.fullmatch(v.name) or not v.is_dir():
            continue
        doc, donor = _key_doc(v)
        source = (doc.get('key') or {}).get('view_source')
        rows.append((v.name, source, _last_used(v, doc)))
        first = str((doc.get('key') or {}).get('instead_of'))
        if KEY.fullmatch(first) and first not in aside and (views_dir / first / 'record.json').is_file():
            spare.add(v.name)   # it stood in for one that is right again: no launch comes to it, and the first one has the same links
        elif usable_view(doc.get('key'), sources):
            usable.add(v.name)
        # lab 3 v73 (L3-0380): a new view hard-links the symlinks of the newest view with a donor.json, a view tree and a record
        # (view_cache._donor). Keep the newest such view no installed kit uses, so the next update can reuse it.
        if donor and v.name not in usable | spare and (v / 'runtime-resources').is_dir() and (v / 'record.json').is_file():
            donors.append((doc.get('built') or 0, v.name))
    donor = max(donors)[1] if donors else None
    out = []
    for name, source, used in sorted(rows, key=lambda r: -r[2]):
        why = None
        if not sources:
            why = 'no installed kit was found'
        elif name in usable:
            why = 'an installed kit uses it'
        elif any(name in r for r in mounted):
            why = 'mounted'
        elif now - used < recent_s:
            why = 'used in the last %d min' % (recent_s // 60)
        elif name == donor:
            why = 'reuse donor (the previous view)'
        out.append((name, source, used, 'keep' if why else 'remove', why or 'no installed kit uses it'))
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


def gc(views_dir, sources, dry_run=False, measure=False, log=None):
    views_dir = Path(views_dir)
    t0 = time.monotonic()
    mounts = mount_state()
    rows = plan(views_dir, sources,
                mounted=['/views/%s/runtime-resources' % k for k, st in mounts.items() if st['live']])
    removed, kept, errors, freed, unmounted = [], [], [], 0, 0
    for name, source, used, verdict, why in rows:
        if verdict == 'keep':
            kept.append({'key': name[:16], 'source': str(source)[:16], 'why': why})
            continue
        src = views_dir / name
        if measure:
            freed += _bytes(src)
        if dry_run:
            removed.append({'key': name[:16], 'source': str(source)[:16], 'why': why})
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
            removed.append({'key': name[:16], 'source': str(source)[:16], 'why': why})
            if log:
                log('removed view %s (%s)' % (name[:16], why))
        except OSError as e:
            errors.append({'key': name[:16], 'error': repr(e)})
    for p in [] if dry_run else _void_notes(views_dir):
        try:
            if time.time() - p.lstat().st_mtime > STALE_BUILD_S:   # a launch may be writing it
                p.unlink()
        except OSError as e:
            errors.append({'key': p.name[:24], 'error': repr(e)})
    if not dry_run and any(name.startswith('.revoked-') for name in mounts):   # no start can use the shared root while such a view is on it
        unmounted += len(release_stale_stable(log)['released'])
    held = {name for name, st in mount_state().items() if st['live']}
    now = time.time()
    for p in views_dir.iterdir() if views_dir.is_dir() else []:   # leftovers of crashed builds, revocations and earlier runs
        if p.name in held:   # a device that started before the view went wrong still runs on it
            continue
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


def _worked_in(path: Path) -> bool:
    """dyld_store_carry.worked_in: <key>.staging-<pid>-<random> is in use while its lock is held, whatever that number is here (a walled device numbers its
    own processes)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def sweep_dead_cache_builds(dyld_dir, dry_run=False, log=None):
    """canon4.35 (lab 3 v81, MEASURED: 10 interrupted builds = 52 GB): a shared-cache build stages in
    protected/dyld/<key>.staging-<builder pid> and renames it into place when done; a builder that was stopped or died leaves
    3-6 GB behind that nothing removed. Remove a staging directory only when its builder PID no longer exists; one with a second number in its name only when nobody holds its lock.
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
        m = re.fullmatch(r'(.+)\.(?:(?P<work>staging|carry|relocate)|refused|retired)-(?P<pid>\d+)(?P<more>-\d+)?', p.name)
        if not m or p.name.startswith('.gc-') or not p.is_dir() or p.is_symlink():
            continue
        if _worked_in(p) if m['work'] and m['more'] else _pid_alive(int(m['pid'])):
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
                log('removed interrupted shared-cache build %s (builder pid %s gone, %.1f GB)' % (p.name[:40], m['pid'], n / 1e9))
        except OSError as e:
            out['errors'].append({'dir': p.name[:40], 'error': repr(e)})
    return out


def gc_for(cfg, **kw):
    """gc() for a resolved frostline config (frostline_config.resolve): its protected views against what the installed kits can use,
    and (canon4.35) the shared-cache builds whose builder exited."""
    import frostline_store as FS
    try:
        swept = sweep_dead_cache_builds(Path(cfg.protected) / 'dyld', dry_run=kw.get('dry_run', False), log=kw.get('log'))
    except OSError as e:
        swept = {'error': repr(e)}
    sources = FS.kit_view_sources(*FS.kit_layout(None, None), Path(cfg.state) / 'machine.json')
    return dict(gc(Path(cfg.protected) / 'views', sources, **kw), cache_builds=swept)


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog='frostline _views-gc', description=__doc__.split('\n')[0])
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
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import frostline_config as FC
    out = gc_for(FC.resolve(export=False), dry_run=a.dry_run, measure=a.measure)
    print(json.dumps(out, indent=1))
    return 1 if out.get('errors') else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
