"""`frostline gc`: what Frostline keeps on disk, what can go, and the host tools each verb needs (tooling lane,
TOOLING-GAP-AUDIT rows 12 and 15).

Why: `df` ran 1,302 times in 7 days and "under the floor" was stated 35 times; cleaning was by hand, once behind a `find`
test that did not hold. `gc --dry-run` lists what can go and how much it frees; `gc --yes` removes exactly that list.

What gc may remove: run records (RUNS/NAME) and their launch records (LAUNCH/r/STAMP) older than --older-than hours,
beyond the newest --keep (age = the last change of the record or of a file directly in it; never under 15 minutes).
What it never removes:
  - anything of a live session, and the last session of every device (its record is what `run show last` and doctor read)
  - a pinned run: a file named PINNED, KEEP or .pin inside it; a name in STATE/gc-pins.json or FROSTLINE_GC_PIN (comma
    separated); and the names in ALWAYS_PINNED (the lab's baseline run, by rule in every lab brief)
  - anything that is not a direct child of RUNS or LAUNCH/r, a symlink, or a path that resolves elsewhere
Callers' stages (/var/tmp/frostline-stage-UID/out-*) belong to the callers: they are listed with their size, never removed.

App-data snapshots (STATE/appdata-snapshots/@MEMBER/NAME, `frostline snapshot save`): a snapshot older than --snapshot-days
(30) is listed as stale with its owner and size; it is a member's saved login, so `gc --yes` removes it only with --snapshots.
A snapshot's half-built or half-removed hidden folder (.NAME.fork-new, .fork-old, .rm) older than an hour belongs to a save or
removal that died: `gc --yes` removes those."""
import json
import os
import shutil
import time
from pathlib import Path

ALWAYS_PINNED = ('20261031T113315Z-9c74',)   # demoapp-launch/r/20261031T113315Z-9c74: no lab may delete it
PIN_FILES = ('PINNED', 'KEEP', '.pin')
OLDER_THAN_H = 72.0
MIN_AGE_H = 0.25   # a record changed in the last 15 minutes may still be written (a background build has no session)
KEEP_NEWEST = 20


def pins(state_dir, env=None):
    env = os.environ if env is None else env
    out = set(ALWAYS_PINNED)
    out.update(x.strip() for x in (env.get('FROSTLINE_GC_PIN') or '').split(',') if x.strip())
    try:
        obj = json.loads((Path(state_dir) / 'gc-pins.json').read_text())
        out.update(str(x) for x in (obj if isinstance(obj, list) else obj.get('pins') or []))
    except (OSError, ValueError, AttributeError):
        pass
    return out


def is_pinned(path, names):
    p = Path(path)
    return p.name in names or any((p / f).exists() for f in PIN_FILES)


def tree_bytes(path, cap_files=400000):
    """bytes on disk under PATH (lstat, hard links counted once), stopping at cap_files entries -> (bytes, complete)"""
    total, n, seen = 0, 0, set()
    stack = [str(path)]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    n += 1
                    if n > cap_files:
                        return total, False
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif st.st_nlink > 1:
                        if (st.st_dev, st.st_ino) in seen:
                            continue
                        seen.add((st.st_dev, st.st_ino))
                    # a file written a moment ago can still report 0 blocks (delayed allocation): count its length then
                    total += st.st_blocks * 512 or st.st_size
        except OSError:
            continue
    return total, True


def _real(paths):
    """paths as the file system names them: a session can spell its launch record through an alias of the folder
    (STATE/launch is a link to STATE/demoapp-launch), and a protected run must match whichever spelling a scan finds"""
    out = set()
    for p in paths:
        if not p:
            continue
        out.add(str(Path(p)))
        try:
            out.add(str(Path(p).resolve()))
        except OSError:
            pass
    return out


SNAPSHOT_STALE_DAYS = 30.0
SNAPSHOT_STAGE_SUFFIXES = ('.fork-new', '.fork-old', '.rm')
SNAPSHOT_STAGE_MIN_AGE_H = 1.0


def _force_remove(path):
    """a clone keeps the source's modes, so a read-only directory inside must be made writable before it can go"""
    for _, _, _, fd in os.fwalk(path, follow_symlinks=False):
        os.fchmod(fd, 0o700)
    shutil.rmtree(path)


def snapshots(root, older_than_days=SNAPSHOT_STALE_DAYS, now=None, remove_stages=False, remove_stale=False, cap=20):
    """every member's saved app-data snapshots under ROOT (STATE/appdata-snapshots): totals, the stale ones (older than
    OLDER_THAN_DAYS, by their receipt's time, else the folder's), and leftover hidden stages older than an hour.
    -> {'count', 'bytes', 'members', 'stale': [{member, name, bundle_id, age_days, bytes}], 'stages': [{path, age_h, bytes}]}.
    Stale snapshots are removed only with REMOVE_STALE; stages with REMOVE_STAGES. A link is never followed or removed."""
    now = now or time.time()
    out = {'count': 0, 'bytes': 0, 'members': 0, 'stale': [], 'stages': [], 'rule': (
        'a snapshot older than %g days is stale (listed; removed only by gc --yes --snapshots); a hidden .fork-new, .fork-old or .rm '
        'folder older than %g h belongs to a save or removal that died' % (older_than_days, SNAPSHOT_STAGE_MIN_AGE_H))}
    root = Path(root)
    try:
        if root.is_symlink() or not root.is_dir():
            return out
        members = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink())
    except OSError:
        return out
    for member in members:
        out['members'] += 1
        try:
            entries = sorted(member.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.is_symlink() or not p.is_dir():
                continue
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            if p.name.startswith('.'):
                age_h = (now - mtime) / 3600.0
                if p.name.endswith(SNAPSHOT_STAGE_SUFFIXES) and age_h >= SNAPSHOT_STAGE_MIN_AGE_H:
                    row = {'path': str(p), 'age_h': round(age_h, 1), 'bytes': tree_bytes(p, 50000)[0]}
                    if remove_stages:
                        try:
                            _force_remove(p)
                            row['removed'] = True
                        except OSError as e:
                            row['removed'] = False
                            row['why'] = e.strerror or str(e)
                    out['stages'].append(row)
                continue
            size = 0
            bundle, saved = None, mtime
            try:
                meta = json.loads((p / 'meta.json').read_text())
                if isinstance(meta, dict):
                    size = int(meta.get('bytes') or 0)
                    bundle = meta.get('snapshot_bundle')
                    saved = float(meta.get('forked_at') or mtime)
            except (OSError, ValueError, TypeError):
                pass
            out['count'] += 1
            out['bytes'] += size
            age_days = (now - saved) / 86400.0
            if age_days >= older_than_days:
                row = {'member': member.name, 'name': p.name, 'bundle_id': bundle, 'age_days': round(age_days, 1), 'bytes': size}
                if remove_stale:
                    try:
                        import appdata
                        appdata.remove_store(p)
                        row['removed'] = True
                    except Exception as e:   # noqa: BLE001 - reported per snapshot
                        row['removed'] = False
                        row['why'] = str(e)[:200]
                out['stale'].append(row)
    out['stale_count'] = len(out['stale'])
    out['stale_bytes'] = sum(r['bytes'] for r in out['stale'])
    out['stale'] = out['stale'][:cap]
    return out


def last_change(p):
    """newest mtime of a record: the folder itself and its direct entries (stderr.log keeps growing; the folder's own time
    only moves when an entry is added)"""
    t = p.stat().st_mtime
    try:
        with os.scandir(p) as it:
            for e in it:
                try:
                    t = max(t, e.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    pass
    except OSError:
        pass
    return t


def _children(root):
    try:
        return [p for p in Path(root).iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith('.')]
    except OSError:
        return []


def launch_roots(state):
    """every folder of launch records under a state root, each once: STATE/demoapp-launch/r and STATE/launch/r (on most
    boxes one is a link to the other; where both are real folders both are scanned: tooling r8, lab 3's 52 GB)"""
    out, seen = [], set()
    for name in ('demoapp-launch', 'launch'):
        p = Path(state) / name / 'r'
        try:
            if not p.is_dir():
                continue
            real = str(p.resolve())
        except OSError:
            continue
        if real not in seen:
            seen.add(real)
            out.append(p)
    return out or [Path(state) / 'demoapp-launch' / 'r']


def plan(runs_dir, launch_r, protected, pin_names, older_than_h=OLDER_THAN_H, keep=KEEP_NEWEST, now=None, sizes=True,
         need_bytes=0, budget_s=20.0, clock=time.time):
    """-> {'remove': [{kind, path, name, age_h, bytes}], 'kept': {...}, 'roots': [...]}. protected = paths (run and launch
    records) of live sessions and of every device's last session. launch_r = one folder or a list of them.
    tooling r8: `roots` says what each folder holds (records, and bytes as far as BUDGET_S of measuring got), so "nothing old
    enough" can no longer hide 52 GB of records younger than the age rule. need_bytes > 0 (--free-to): beyond the age rule,
    the oldest of the remaining records (never the newest KEEP of a folder, never under 15 minutes old, pinned or in use) are
    added, oldest first, until the list frees that much."""
    now = now or time.time()
    older_than_h = max(float(older_than_h), MIN_AGE_H)
    protected = _real(protected)
    remove, kept = [], {'pinned': [], 'in_use': [], 'recent': 0, 'newest': 0}
    launch_list = [launch_r] if isinstance(launch_r, (str, os.PathLike)) else list(launch_r)
    young, roots, t_end = [], [], clock() + budget_s
    for kind, root in [('run', runs_dir)] + [('launch', r) for r in launch_list]:
        info = {'kind': kind, 'path': str(root), 'records': 0, 'candidates': 0, 'bytes': 0, 'bytes_complete': True}
        roots.append(info)
        rows = []
        for p in _children(root):
            try:
                rows.append((last_change(p), p))
            except OSError:
                continue
        rows.sort(key=lambda x: x[0], reverse=True)
        spared = 0   # pinned and in-use records do not use up --keep: the newest N of the rest stay
        for mt, p in rows:
            age_h = (now - mt) / 3600.0
            if is_pinned(p, pin_names):
                kept['pinned'].append(str(p))
            elif str(p) in protected or str(p.resolve()) in protected:
                kept['in_use'].append(str(p))
            elif spared < keep:
                spared += 1
                kept['newest'] += 1
            elif age_h < older_than_h:
                kept['recent'] += 1
                if age_h >= MIN_AGE_H:
                    young.append((mt, kind, p, info))
            else:
                size, complete = tree_bytes(p) if sizes else (None, True)
                info['candidates'] += 1
                info['bytes'] += size or 0
                remove.append({'kind': kind, 'name': p.name, 'path': str(p), 'age_h': round(age_h, 1), 'bytes': size,
                               **({} if complete else {'bytes_partial': True})})
        info['records'] = len(rows)
    young.sort(key=lambda x: x[0])   # oldest first
    got = sum(x['bytes'] or 0 for x in remove)
    sized = set()
    if need_bytes and sizes:
        for mt, kind, p, info in young:
            if got >= need_bytes:
                break
            size, complete = tree_bytes(p)
            sized.add(str(p))
            info['candidates'] += 1
            info['bytes'] += size
            kept['recent'] -= 1
            got += size
            remove.append({'kind': kind, 'name': p.name, 'path': str(p), 'age_h': round((now - mt) / 3600.0, 1), 'bytes': size,
                           'by': 'free-to', **({} if complete else {'bytes_partial': True})})
    if sizes:   # what the kept young records hold, as far as the time budget goes (oldest first: the next ones to go)
        for mt, kind, p, info in young:
            if str(p) in sized:
                continue
            if clock() >= t_end:
                info['bytes_complete'] = False
                continue
            size, complete = tree_bytes(p, 50000)
            info['bytes'] += size
            if not complete:
                info['bytes_complete'] = False
    for info in roots:
        info['gb'] = round(info['bytes'] / 1e9, 2)
    return {'remove': remove, 'kept': kept, 'roots': roots, 'short_bytes': max(0, need_bytes - got) if need_bytes else 0}


def stages(tmp='/var/tmp', older_than_h=OLDER_THAN_H, now=None):
    """callers' output stages left behind (a failed hand-over keeps them): listed, never removed here"""
    now = now or time.time()
    out = []
    try:
        roots = [p for p in Path(tmp).iterdir() if p.name.startswith('frostline-stage-') and p.is_dir()]
    except OSError:
        roots = []
    for r in roots:
        for p in _children(r):
            try:
                age_h = (now - p.stat().st_mtime) / 3600.0
            except OSError:
                continue
            if age_h >= older_than_h:
                size, _ = tree_bytes(p, 50000)
                out.append({'path': str(p), 'age_h': round(age_h, 1), 'bytes': size})
    return out


def read_copies(tmp, older_than_s=3600, remove=False, now=None):
    """the private copies `strip`, `motion` and `audio --mux` make of a member's folder (STATE/tmp/fl-read-*): one a SIGTERM or SIGKILL left behind is never
    cleaned by its own call. [{path, age_s, bytes}] of those older than OLDER_THAN_S; with REMOVE they are removed (never a link, never a live one: age)"""
    now = now or time.time()
    out = []
    try:
        names = sorted(os.listdir(tmp))
    except OSError:
        return out
    for name in names:
        p = Path(tmp) / name
        if not name.startswith('fl-read-') or p.is_symlink() or not p.is_dir():
            continue
        try:
            age = now - p.stat().st_mtime
        except OSError:
            continue
        if age < older_than_s:
            continue
        size, _ = tree_bytes(p, 50000)
        rec = {'path': str(p), 'age_s': round(age), 'bytes': size}
        if remove:
            shutil.rmtree(p, ignore_errors=True)
            rec['removed'] = not p.exists()
        out.append(rec)
    return out


def remove(items, runs_dir, launch_r, pin_names, protected):
    """delete exactly the planned items, each checked again: a direct child of RUNS or LAUNCH/r, not a link, not pinned,
    not in use. -> (removed, refused)"""
    launch_list = [launch_r] if isinstance(launch_r, (str, os.PathLike)) else list(launch_r)
    roots = {'run': {Path(runs_dir).resolve()}, 'launch': {Path(r).resolve() for r in launch_list}}
    protected = _real(protected)
    done, refused = [], []
    for it in items:
        p = Path(it['path'])
        try:
            ok = (not p.is_symlink() and p.is_dir() and p.resolve().parent in roots.get(it['kind'], ()) and p.parent.resolve() in roots.get(it['kind'], ())
                  and not is_pinned(p, pin_names) and str(p) not in protected and str(p.resolve()) not in protected)
        except OSError:
            ok = False
        if not ok:
            refused.append({'path': str(p), 'why': 'pinned, in use, a link, or not a direct child of its folder: left alone'})
            continue
        try:
            shutil.rmtree(p)
            done.append(it)
        except OSError as e:
            refused.append({'path': str(p), 'why': 'could not remove: %s' % (e.strerror or e)})
    return done, refused


# ---------------------------------------------------------------------------------------------------- host tools (row 15)

# (name, how to find it, the verbs that need it, the install line). A missing one is a warning: the verb says so at use.
HOST_TOOLS = (
    ('ffmpeg', ('bin', 'ffmpeg'), 'record --video, audio --mux, view (video stream)', 'sudo apt-get install -y ffmpeg'),
    ('ffprobe', ('bin', 'ffprobe'), 'checking a recorded video (frame count, duration)', 'sudo apt-get install -y ffmpeg'),
    ('zstd', ('bin', 'zstd'), 'setup --export / --import (runtime packs)', 'sudo apt-get install -y zstd'),
    ('Pillow (python3-pil)', ('py', 'PIL'), 'flow pixel checks, strip, motion plots', 'sudo apt-get install -y python3-pil'),
    ('numpy (python3-numpy)', ('py', 'numpy'), 'flow pixel checks', 'sudo apt-get install -y python3-numpy'),
    ('tesseract', ('bin', 'tesseract'), 'ocr, tap --text (when no label matches)', 'sudo apt-get install -y tesseract-ocr'),
    ('mksquashfs', ('bin', 'mksquashfs'), 'setup (runtime image route)', 'sudo apt-get install -y squashfs-tools'),
    ('C compiler (gcc)', ('bin', 'gcc', 'cc'), 'launches only when the kit has no prebuilt DNS-SD daemon; exec builds', 'sudo apt-get install -y build-essential'),
    ('clang-19', ('bin', 'clang-19'), 'test (XCTest support files), exec builds', 'sudo apt-get install -y clang-19 llvm-19 llvm-19-dev'),
    ('Vulkan software driver (lavapipe)', ('lib', 'libvulkan_lvp.so', 'libvulkan.so.1'), 'apps that draw with Metal (games, Flutter, maps)',
     'sudo apt-get install -y mesa-vulkan-drivers libllvm19'),
    ('jq', ('bin', 'jq'), 'the documented examples that filter JSON output', 'sudo apt-get install -y jq'),
)


def _have(how):
    kind, names = how[0], how[1:]
    if kind == 'bin':
        return next((shutil.which(n) for n in names if shutil.which(n)), None)
    if kind == 'py':
        import importlib.util
        return names[0] if importlib.util.find_spec(names[0]) is not None else None
    for d in ('/usr/lib/aarch64-linux-gnu', '/usr/lib/x86_64-linux-gnu', '/usr/lib', '/usr/local/lib'):
        for n in names:
            if os.path.exists(os.path.join(d, n)):
                return os.path.join(d, n)
    return None


def host_tools(have=_have):
    """every host tool a verb needs: [{tool, present, found, needed_by, install}]"""
    rows = []
    for name, how, verbs, install in HOST_TOOLS:
        found = have(how)
        rows.append({'tool': name, 'present': bool(found), 'found': found, 'needed_by': verbs, 'install': install})
    return rows


def install_line(rows):
    """one apt line for everything missing"""
    pk = []
    for r in rows:
        if not r['present']:
            for w in r['install'].split('install -y ', 1)[1].split():
                if w not in pk:
                    pk.append(w)
    return ('sudo apt-get update && sudo apt-get install -y ' + ' '.join(pk)) if pk else None


def floor_check(free_gb, floor_gb, margin_gb=5.0):
    """(status, saw, fix) for doctor: free space against the launch floor"""
    saw = '%.0f GB free; launches refuse below %.0f GB' % (free_gb, floor_gb)
    if free_gb < floor_gb:
        return 'fail', saw, 'frostline gc --dry-run   (what can go and how much it frees), then frostline gc --yes'
    if free_gb < floor_gb + margin_gb:
        return 'warn', saw + ' (%.1f GB of room: one recording or install can cross it)' % (free_gb - floor_gb), \
            'frostline gc --dry-run   (what can go and how much it frees)'
    return 'ok', saw, None
