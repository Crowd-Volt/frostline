"""`frostline gc`: what Frostline keeps on disk, what can go, and the host tools each verb needs (tooling lane,
TOOLING-GAP-AUDIT rows 12 and 15).

Why: `df` ran 1,302 times in 7 days and "under the floor" was stated 35 times; cleaning was by hand, once behind a `find`
test that did not hold. `gc --dry-run` lists what can go and how much it frees; `gc --yes` removes exactly that list.

What gc may remove: run records (RUNS/NAME) and their launch records (LAUNCH/r/STAMP) older than --older-than hours,
beyond the newest --keep (age = the last change of the record or of a file directly in it; never under 15 minutes).
What it never removes:
  - anything of a live session, and the last session of every device (its record is what `run show last` and doctor read),
    except a finished proof device's: its name is random and never used again, so its record ages like any other. Its saved
    app data goes only when its record says the session is over and no pin holds its run, its launch record or the store
  - a pinned run: a file named PINNED, KEEP or .pin inside it; a name in STATE/gc-pins.json or FROSTLINE_GC_PIN (comma
    separated); and the names in ALWAYS_PINNED (the lab's baseline run, by rule in every lab brief)
  - anything that is not a direct child of RUNS or LAUNCH/r, a symlink, or a path that resolves elsewhere
Callers' stages (/var/tmp/frostline-stage-UID/out-*) belong to the callers: they are listed with their size, never removed.

The launches' copies of apps (STATE/frostline-apps) that nothing needs any more go too: see app_copies.

App-data snapshots (STATE/appdata-snapshots/@MEMBER/NAME, `frostline state save`): a snapshot older than --snapshot-days
(30) is listed as stale with its owner and size; it is a member's saved login, so `gc --yes` removes it only with --snapshots.
A snapshot's half-built or half-removed hidden folder (.NAME.fork-new, .fork-old, .rm) older than an hour belongs to a save or
removal that died: `gc --yes` removes those."""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import time
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from frostline_errors import Step

ALWAYS_PINNED = ('20261031T113315Z-9c74',)   # launch/r/20261031T113315Z-9c74: no lab may delete it
PIN_FILES = ('PINNED', 'KEEP', '.pin')
OLDER_THAN_H = 72.0
MIN_AGE_H = 0.25   # a record changed in the last 15 minutes may still be written (a background build has no session)
KEEP_NEWEST = 20

SPILL_FILE = 'view-record-lists.json'   # runtime/app-runner/run.py VIEW_SPILL_FILE: temporary, its reader is the runner's end of life
SPILL_STALE_H = 26.0   # a runner is bounded to 24 h (up --minutes 1440): a record this old has no runner left
AUTO_MAX_GB = 4.0
AUTO_OLDER_THAN_H = 24.0
AUTO_KEEP_NEWEST = 20
AUTO_EVERY_S = 600.0
WORK_MIN_ATTEMPTS = 3   # records tried per pass before the budget can stop it, removed or refused
AUTO_MORE_EVERY_S = 60.0   # after a pass that stopped at its time budget with records left
AUTO_STAMP = 'gc-auto.json'
SESSION_DEVICE_PREFIX, SESSION_DATA_IDLE_H = 'a-', 3.0   # frostline_session.DEVICE_PREFIX; hours an ended session's 114 MB of data may sit unwritten (24 h kept the canary lab at its 20 GiB share)
PROOF_DEVICE = re.compile(r'proof-[0-9a-f]{10}')   # canon/proofs/runner.py names each proof's devices once (canary lab, 12-05: 533 of them left 42 GiB)


class PinsUnreadable(Exception):
    """gc-pins.json is there and does not say what it pins: whoever reads it removes nothing"""

    def __init__(self, path: Path, why: str) -> None:
        super().__init__(f'{path} names the runs to keep and cannot be read ({why}), so nothing is removed')
        self.words = f'write {path} as a list of run names, ["RUN", "RUN"], or delete it when no run is to be kept, then retry'   # the way on


def _run_name(said: str) -> str:
    """the name of the run that a pin says, by its name or by its folder"""
    return Path(said.strip()).name


def pins(state_dir: str | os.PathLike, env: Mapping[str, str] | None = None) -> set[str]:
    """the names of the runs to keep. A gc-pins.json that is not there names none; one that cannot be read raises PinsUnreadable, as
    it may name the run that would go."""
    source: Mapping[str, str] = os.environ if env is None else env
    out = {*ALWAYS_PINNED, *(_run_name(x) for x in (source.get('FROSTLINE_GC_PIN') or '').split(',') if x.strip())}
    path = Path(state_dir) / 'gc-pins.json'
    try:
        if path.exists() and not (path.is_file() or path.is_dir()):   # a pipe would hold up whoever reads it
            raise PinsUnreadable(path, 'it is no plain file')
        obj = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError) as e:
        if isinstance(e, FileNotFoundError) and not path.is_symlink():
            return out
        raise PinsUnreadable(path, getattr(e, 'strerror', None) or str(e)) from e
    if isinstance(obj, dict):
        if obj and 'pins' not in obj:
            raise PinsUnreadable(path, 'it has no list under "pins"')
        obj = obj.get('pins') or []   # {} and an empty "pins" name nothing, as they always did
    if not isinstance(obj, list):
        raise PinsUnreadable(path, 'it is no list of run names')
    for x in obj:
        if isinstance(x, bool) or not isinstance(x, (str, int)):
            raise PinsUnreadable(path, f'{json.dumps(x)[:80]} is no run name')
    return out | {_run_name(str(x)) for x in obj}


def is_pinned(path, names):
    p = Path(path)
    return p.name in names or any((p / f).exists() for f in PIN_FILES)


def is_proof(key: str) -> bool:
    """whether a session or saved-data key (the device being its last @-part) names a proof's device"""
    return PROOF_DEVICE.fullmatch(_device_of(key)) is not None


def keeps_data(key: str, session: Mapping, pin_names: set) -> bool:
    """whether a proof device's saved data stays although no supervisor of it answers: its record does not say the session is over
    yet (an `up` before its supervisor, or a supervisor that died), or a pin holds its run or launch record"""
    return is_proof(key) and (session.get('state') not in ('ended', 'failed')
                              or any(p and is_pinned(p, pin_names) for p in (session.get('run'), session.get('app_run'))))


def held_records(sessions: Mapping[str, Mapping]) -> list:
    """the run and launch records no pass may remove, from the stored sessions by device key: every live session's and every
    device's last one. A finished proof device is never named again, so nothing reads its last record: it is not held (canary lab,
    12-05: each of 1190 proof devices held its record for good and `gc` had no candidate)."""
    held = []
    for key, s in sessions.items():
        if s.get('state') in ('ended', 'failed') and is_proof(key):
            continue
        held += [s.get('run'), s.get('app_run')]
    return held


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
    """paths as the file system names them: a protected run must match whichever spelling (link or real path) a scan finds.
    A frozenset is already resolved (auto() does it once: remove() ran once per record and resolved all ~2,000 held paths each time)"""
    if isinstance(paths, frozenset):
        return paths
    return frozenset(s for p in paths if p for s in (str(Path(p)), os.path.realpath(p)))


SNAPSHOT_STALE_DAYS = 30.0
SNAPSHOT_STAGE_SUFFIXES = ('.fork-new', '.fork-old', '.rm')
SNAPSHOT_STAGE_MIN_AGE_H = 1.0


def _force_remove(path):
    """a clone keeps the source's modes, so a read-only directory inside must be made writable before it can go"""
    for _, _, _, fd in os.fwalk(path, follow_symlinks=False):
        os.fchmod(fd, 0o700)
    shutil.rmtree(path)


# what every advice to clean up says beside the command. No line of ours names `gc --yes` to somebody who has not seen the list: that deletes
# at once, and the listing ends with the `--yes` command for exactly what it listed
LISTS_FIRST = 'it lists what can go; its last line is the command that deletes it'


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
    """the folder of launch records under a state root: STATE/launch/r"""
    return [Path(state) / 'launch' / 'r']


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
            elif str(p) in protected or str(p.resolve()) in protected or (kind == 'launch' and _runner_holds(p)):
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


COPIES_RULE = (
    'a copy that no phone uses, no launch holds and no kept flow run points to, nor the last run of a phone when that is pinned: of an app that '
    'is not filed any more, or the edit copy (`up --dev`, `relaunch --app`) of a phone that has been down for 15 minutes. The next start makes it again')
NO_COPIES = {'count': 0, 'bytes': 0, 'gb': 0.0, 'copies': [], 'left': [], 'rule': COPIES_RULE}


def app_copies(apps: Path, registry: Path, filed: Collection[str], in_use: Callable[[], tuple[set, set]], take: Callable,
               only: Collection[str] | None = None) -> dict[str, Any]:
    """The copies that launches run their apps from (APPS, STATE/frostline-apps) and that nothing needs any more. `up` tidies the copies of the
    app it starts alone, so those of an app that was removed stayed for good, and so did every live slot.
    FILED has the bundle ids of the filed apps (REGISTRY is their folder). A copy of an app from another place (iOS's own Settings) stays while
    that app is there. IN_USE answers what phones, launches and runs need (frostline_core._copies_in_use). ONLY has the
    paths of an earlier list: those go, by TAKE, and no other. TAKE answers None when somebody has one by now, and judges each once more, as a
    launch may begin after the list was made. An error of IN_USE is one here: nobody knows then what is needed.
    -> {'count', 'bytes', 'gb', 'copies': [{app, bundle_id, device, age_h, bytes, path, why}], 'left': [...], 'rule'}, the largest first"""
    ours = [os.path.realpath(p) + '/' for p in (apps, registry)]

    def unneeded(d: Path) -> dict[str, Any] | None:
        copies, devices = in_use()
        return judge(d, copies, devices)

    def judge(d: Path, copies: set, devices: set) -> dict[str, Any] | None:
        try:
            body = (d / 'receipt.json').read_bytes()
            made = d.stat().st_mtime
            receipt = json.loads(body)
            bid, app, source = receipt['bundle_id'], receipt['app_name'], receipt['app']
        except (OSError, ValueError, KeyError, TypeError):
            return None   # no launch's copy: a test run's products, or one that is being made
        here = os.path.realpath(d)
        if copies & {(here, ''), (here, hashlib.sha256(body).hexdigest())} or 0 < made - time.time() <= 3600:   # frostline_core._mark_given
            return None
        name, device = re.sub(r'[^0-9A-Za-z.-]', '_', bid), None
        if d.name.startswith(name + '-live-'):
            device = d.name[len(name + '-live-'):]
            if device in devices:
                return None
        elif not re.fullmatch(r'-[0-9a-f]{12}', d.name.removeprefix(name)) or bid in filed or (
                not os.path.realpath(source).startswith(tuple(ours)) and os.path.isdir(source)):
            return None
        return {'app': app.removesuffix('.app'), 'bundle_id': bid, 'device': device, 'age_h': round(max(0.0, time.time() - made) / 3600, 1),
                'path': str(d), 'why': 'the app is not filed any more' if device is None else f'the edit copy of {device}, which is down'}

    rows, left = [], []
    try:
        found = sorted(d for d in Path(apps).iterdir() if not d.name.startswith('.') and d.is_dir() and not d.is_symlink())
    except OSError:
        found = []
    copies, devices = in_use() if found else (set(), set())
    for d in found:
        row = judge(d, copies, devices)
        if only is not None and str(d) not in only:
            continue
        if row is None:
            if only is not None:
                left.append({'path': str(d), 'why': 'it is needed by now'})
            continue
        row['bytes'] = tree_bytes(d, 50000)[0]
        if only is not None:
            try:
                why = None if take(d, lambda d=d: unneeded(d) is None) is not None else 'it is needed by now'
            except OSError as e:
                why = e.strerror or str(e)
            if why:
                left.append({**row, 'why': why})
                continue
            with contextlib.suppress(OSError):   # a live slot's record of its files' hashes
                (d.parent / f'.{d.name}.ids.json').unlink()
        rows.append(row)
    rows.sort(key=lambda x: -x['bytes'])
    size = sum(x['bytes'] for x in rows)
    return dict(NO_COPIES, count=len(rows), bytes=size, gb=round(size / 1e9, 2), copies=rows, left=left)


def going(records: list, caches: dict, snaps: dict, old_saves: bool, orphans: dict, copies: list, apps: dict) -> str:
    """what `gc --yes` is about to remove, by kind and count, '' for nothing: said before the first is gone, so a wrong command is at least seen"""
    kinds = [x['kind'] for x in records]
    each = ', '.join(f'{kinds.count(k)} {k}' for k in sorted(set(kinds)))
    rows = ((f'records ({each})', len(records)), ('shared caches', caches.get('count')), ('app copies no phone needs', apps['count']),
            ('old snapshots of saved data', old_saves and snaps['stale_count']), ('half-made snapshots of saved data', len(snaps['stages'])),
            ('raw frames whose recorder was killed', orphans['count']), ('private copies of folders whose call is gone', len(copies)))
    return ', '.join(f'{what}: {n}' for what, n in rows if n)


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


# ---------------------------------------------------------------------------------------------------- automatic retention

RUNNER_LOCK = 'runner.lock'   # run.py holds an flock on it for its whole life (RUNNER_LOCK): free = its runner is gone
SPILL_KEPT = 'view-record-lists.kept'   # run.py writes it beside a spill it keeps because resource_view.after() failed (VIEW_SPILL_KEPT)
RESULT_TAIL = 64 << 10
STDERR_KEEP = 8 << 20   # a finished launch record's stderr.log keeps this many bytes at each end
STDERR_FREE_MARGIN = 64 << 20   # free space beyond the copy that a cut needs


def _result_tail(record_dir: str | os.PathLike, size: int = RESULT_TAIL) -> bytes:
    """the last SIZE bytes of the record's result.json, or nothing (run.py writes finished_utc last, so the end says whether the runner
    finished, however large a --full-record file is); never follows a link"""
    try:
        fd = os.open(Path(record_dir) / 'result.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return b''
    try:
        with os.fdopen(fd, 'rb') as f:
            end = os.fstat(f.fileno()).st_size
            f.seek(max(0, end - size))
            return f.read(size)
    except OSError:
        return b''


def _kept_for_diagnosis(record_dir: str | os.PathLike) -> bool:
    """run.py keeps the spill when resource_view.after() failed: it is the evidence of what the view held (a marker file beside it)"""
    return os.path.lexists(Path(record_dir) / SPILL_KEPT)


def drop_spill(record_dir: str | os.PathLike, roots: list | None = None, force: bool = False) -> int:
    """remove the runner's temporary view-record-lists.json from one launch record. A link is unlinked, never followed. With ROOTS
    (the launch folders) the record must be a direct, non-link child of one of them. A spill the runner kept because its verification
    failed stays unless FORCE (the stale bound; its marker goes with it). -> bytes freed (0: nothing there, kept or refused)"""
    rec = Path(record_dir)
    try:
        if roots is not None and (rec.is_symlink() or rec.parent.resolve() not in {Path(r).resolve() for r in roots}):
            return 0
        if not force and _kept_for_diagnosis(rec):
            return 0
        path = rec / SPILL_FILE
        size = os.lstat(path).st_size
        before = os.lstat(rec)
        os.unlink(path)
        if force:
            try:
                os.unlink(rec / SPILL_KEPT)
            except OSError:
                pass
        try:   # taking files out must not make the record look changed: its age is the runner's last write (REV-2271 #2)
            os.utime(rec, ns=(before.st_atime_ns, before.st_mtime_ns))
        except OSError:
            pass
        return size
    except OSError:
        return 0


def _runner_holds(record_dir: str | os.PathLike) -> bool | None:
    """whether the record's runner is alive, from its lock: True while run.py holds it (or it cannot be read), False once the runner
    ended, however (`down` kills the runner before it writes finished_utc: 1 of 1583 records on lab 6 had it, 12-07), None for a
    record from before the lock"""
    try:
        fd = os.open(Path(record_dir) / RUNNER_LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def _finished(record_dir: str | os.PathLike) -> bool:
    """True when the record's runner ended: its lock is free, or (a record from before the lock) its result.json ends with
    finished_utc (the last key run.py adds)"""
    held = _runner_holds(record_dir)
    return not held if held is not None else b'"finished_utc"' in _result_tail(record_dir)


def _entry_change(p: Path) -> float:
    """newest mtime of the files directly in a record (the folder's own time moves when gc itself removes one, so it is left out),
    the folder's when it is empty"""
    newest = None
    try:
        with os.scandir(p) as it:
            for e in it:
                try:
                    t = e.stat(follow_symlinks=False).st_mtime
                except OSError:
                    continue
                newest = t if newest is None else max(newest, t)
    except OSError:
        pass
    return newest if newest is not None else p.stat().st_mtime


def _running(p: Path, now: float) -> bool:
    """a launch record whose runner may still be alive: not _finished (its lock is held, or a record from before the lock has no
    finished_utc) and a change within SPILL_STALE_H (a runner is bounded to 24 h). A session that lost track of its app run (a quiet
    device with no stderr) is protected by this, not by age."""
    try:
        if (now - _entry_change(p)) / 3600.0 >= SPILL_STALE_H:
            return False
    except OSError:
        return False
    return not _finished(p)


def trim_stderr(launch_r: str | os.PathLike | list, pin_names: set, protected: list, now: float | None = None,
                t_end: float | None = None, clock: Callable[[], float] = time.time, keep: int | None = None,
                status: dict | None = None) -> list[dict]:
    """the stderr.log of a finished launch record, when it is longer than twice KEEP (8 MiB), becomes its first KEEP bytes (to the
    last whole line), a marker line, and its last KEEP bytes (from the first whole line): one noisy app must not push every other
    record past the size bound. Only a record whose runner ended (`_finished`: the runner that read the log by offset is
    gone), and whose result.json and log have not changed, for MIN_AGE_H. Never a pinned record, one in PROTECTED (live sessions, the last session of
    every device, records whose runner may be alive) or a link; never when the disk has less than the copy and a margin to spare. The
    file's mode and times and the record's folder time stay. The budget is checked before every cut, after the first one of the pass;
    what is left sets STATUS['deferred']. -> [{path, bytes (freed), kept}]"""
    keep = STDERR_KEEP if keep is None else keep
    now = now or time.time()
    protected = _real(protected)
    out, attempts = [], 0
    launch_list = [launch_r] if isinstance(launch_r, (str, os.PathLike)) else list(launch_r)
    for root in launch_list:
        for p in _children(root):
            log = p / 'stderr.log'
            try:
                info = os.lstat(log)   # the cheap checks first: most records have no log worth cutting
                if not stat.S_ISREG(info.st_mode) or info.st_size <= 2 * keep + 4096 or (now - info.st_mtime) / 3600.0 < MIN_AGE_H:
                    continue
                if is_pinned(p, pin_names) or str(p) in protected or str(p.resolve()) in protected or not _finished(p):
                    continue
                if (now - os.lstat(p / 'result.json').st_mtime) / 3600.0 < MIN_AGE_H:   # the runner finished a moment ago
                    continue
                vfs = os.statvfs(p)
                if vfs.f_bavail * vfs.f_frsize < 2 * keep + STDERR_FREE_MARGIN:
                    continue
                if attempts and t_end is not None and clock() >= t_end:
                    if status is not None:
                        status['deferred'] = True
                    return out
                attempts += 1
                freed, kept = _trim_one(log, keep)
            except OSError:
                continue
            if freed:
                out.append({'path': str(log), 'bytes': freed, 'kept': kept})
    return out


def _cut(data_head: bytes, data_tail: bytes, size: int) -> tuple[bytes, bytes, bytes]:
    """(head, marker, tail) for a log of SIZE bytes whose first and last KEEP bytes are given: whole lines at the cut when there are any"""
    cut = data_head.rfind(b'\n')
    head = data_head[: cut + 1] if cut >= len(data_head) // 4 else data_head   # whole lines, unless that keeps almost nothing
    first = data_tail.find(b'\n')
    tail = data_tail[first + 1 :] if 0 <= first < len(data_tail) - 1 - len(data_tail) // 4 else data_tail
    removed = size - len(head) - len(tail)
    marker = f'frostline gc: {removed} bytes of this log were removed here, the next line is at byte {size - len(tail)} (it was {size} bytes)\n'
    return head, (marker if head.endswith(b'\n') or not head else '\n' + marker).encode(), tail


def _trim_one(path: Path, keep: int) -> tuple[int, int]:
    """head + marker + tail of one regular file, written beside it and moved over it; -> (bytes freed, bytes kept), (0, 0) for nothing"""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    tmp = path.with_name('.stderr.log.trim')
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size <= 2 * keep + 4096:
            return 0, 0
        folder = os.lstat(path.parent)
        with os.fdopen(os.dup(fd), 'rb') as src:
            data_head = src.read(keep)
            src.seek(info.st_size - keep)
            data_tail = src.read(keep)
        head, marker, tail = _cut(data_head, data_tail, info.st_size)
        with contextlib.suppress(FileNotFoundError):   # a temporary an earlier pass died on (or a link someone left): replaced, never followed
            os.unlink(tmp)
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(out, stat.S_IMODE(info.st_mode))
            with os.fdopen(out, 'wb') as dst:
                dst.write(head)
                dst.write(marker)
                dst.write(tail)
                dst.flush()
                os.fsync(dst.fileno())   # the cut is on disk before it replaces the log
            os.utime(tmp, ns=(info.st_atime_ns, info.st_mtime_ns))
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        with contextlib.suppress(OSError):   # taking bytes out must not make the record look changed
            os.utime(path.parent, ns=(folder.st_atime_ns, folder.st_mtime_ns))
        kept = len(head) + len(marker) + len(tail)
        return info.st_size - kept, kept
    finally:
        os.close(fd)


def trim_spills(launch_r: str | os.PathLike | list, pin_names: set, live: list, now: float | None = None,
                t_end: float | None = None, clock: Callable[[], float] = time.time) -> list[dict]:
    """the spill file of every launch record whose runner has ended: `_finished` (its lock is free), or nothing changed in
    the record for SPILL_STALE_H (a runner killed before its end of life). A spill the runner kept because its verification failed
    waits for the stale bound. Never a live session's record, never a pinned one. Stops at T_END (the next pass goes on).
    -> [{path, bytes, why}] (what was removed)"""
    now = now or time.time()
    live = _real(live)
    out = []
    launch_list = [launch_r] if isinstance(launch_r, (str, os.PathLike)) else list(launch_r)
    for root in launch_list:
        for p in _children(root):
            if t_end is not None and out and clock() >= t_end:
                return out
            try:
                if not (p / SPILL_FILE).exists() and not (p / SPILL_FILE).is_symlink():
                    continue
                if is_pinned(p, pin_names) or str(p) in live or str(p.resolve()) in live:
                    continue
                stale = (now - _entry_change(p)) / 3600.0 >= SPILL_STALE_H
                why = 'finished' if _finished(p) and not _kept_for_diagnosis(p) else ('stale' if stale else None)
            except OSError:
                continue
            if why is None:
                continue
            size = drop_spill(p, launch_list, force=True)
            if size:
                out.append({'path': str(p / SPILL_FILE), 'bytes': size, 'why': why})
    return out


INDEX_FILE = 'gc-index.json'   # STATE/gc-index.json: each record's facts as measured (auto() writes it under its lock)
INDEX_REMEASURE_S, INDEX_REFRESH = 3600.0, 64   # a record that may still be written is measured again after an hour, 64 a pass


def _record_rows(state_dir: Path, roots: list, now: float) -> tuple[list[dict], int]:
    """the facts of every record in ROOTS [(kind, root)] (last_change, _entry_change, _finished; bytes once _cap_items needed them),
    measured again only for a new record, a folder whose inode or ctime moved (an entry added, removed or renamed, a pin, gc's own
    changes) and the INDEX_REFRESH oldest measurements of records that may still be written. Round 9 (MEASURED, lab 6: 2315 records,
    ~233 files each): every pass stat'ed every file three times, 757k stats, 4.3 s warm; now a stat per record. The facts only lag
    behind a writer, and only nominate: work() checks a record again (_still_due). -> (rows, how many it measured)"""
    try:
        old = json.loads((state_dir / INDEX_FILE).read_text())['records']
    except (OSError, ValueError, KeyError, TypeError):
        old = {}
    rows: list[dict[str, Any]] = []
    for kind, root in roots:
        with contextlib.suppress(OSError):
            real = os.path.realpath(root)
            for e in os.scandir(root):
                if not e.name.startswith('.') and e.is_dir(follow_symlinks=False):
                    st, f = e.stat(follow_symlinks=False), old.get(e.path) if isinstance(old, dict) else None
                    row = {'kind': kind, 'root': str(root), 'path': e.path, 'real': os.path.join(real, e.name), 'ident': [st.st_ino, st.st_ctime_ns]}
                    if isinstance(f, dict) and f.get('ident') == row['ident']:
                        row.update((k, v) for k, v in f.items() if k != 'ident' and v is not None)
                    rows.append(row)
    stale = sorted((r for r in rows if 'at' in r and not r['fin'] and r['at'] - r['entry'] < SPILL_STALE_H * 3600
                    and now - r['at'] >= INDEX_REMEASURE_S), key=lambda r: r['at'])[:INDEX_REFRESH]
    todo = [r for r in rows if 'at' not in r] + stale
    for r in todo:
        r.pop('bytes', None)
        with contextlib.suppress(OSError):
            entry, st = _entry_change(Path(r['path'])), os.stat(r['path'], follow_symlinks=False)
            r.update(ident=[st.st_ino, st.st_ctime_ns], last=max(st.st_mtime, entry), entry=entry, fin=_finished(r['path']), at=now)
    measured = {r['path'] for r in todo}
    for r in rows:   # a runner's lock frees with no change to its record (`down` kills it, #2277): one unfinished is read every pass
        if 'at' in r and r['path'] not in measured and not r['fin'] and now - r['entry'] < SPILL_STALE_H * 3600:
            r['fin'] = _finished(r['path'])
    return [r for r in rows if 'at' in r], len(todo)


def _locked(row: dict, protected: frozenset, pin_names: set) -> bool:
    """pinned or in use (a record is a direct, non-link child of its root: its real path is the root's and its name)"""
    return is_pinned(row['path'], pin_names) or row['path'] in protected or row['real'] in protected


def _item(r: dict, now: float, min_age_h: float, after: float | None, **more: object) -> dict:
    """a removal the facts nominate, with what _still_due checks on the spot: its minimum age, and the newest time it may have and
    still be past the newest KEEP (AFTER)"""
    return {'kind': r['kind'], 'name': os.path.basename(r['path']), 'path': r['path'], 'age_h': round((now - r['last']) / 3600.0, 1),
            'bytes': r.get('bytes'), 'min_age_h': min_age_h, 'after': after, **more}


def _age_items(rows: list[dict], protected: frozenset, pin_names: set, older_than_h: float, keep: int, now: float) -> list[dict]:
    """plan()'s age rule over the facts: per folder, past the newest KEEP neither pinned nor in use, the records not changed for
    OLDER_THAN_H hours (never under MIN_AGE_H)"""
    older_than_h, items, spared = max(float(older_than_h), MIN_AGE_H), [], {}
    for r in sorted(rows, key=lambda r: -r['last']):
        if _locked(r, protected, pin_names):
            continue
        n, after = spared.get(r['root'], (0, None))
        if n < keep:
            spared[r['root']] = (n + 1, r['last'])
        elif (now - r['last']) / 3600.0 >= older_than_h:
            items.append(_item(r, now, older_than_h, after))
    return items


def _cap_items(rows: list[dict], protected: frozenset, pin_names: set, max_bytes: int, keep: int, now: float, t_end: float,
               clock: Callable[[], float], status: dict | None = None) -> list[dict]:
    """records beyond a size bound, oldest first: walk every record newest first adding up its bytes on disk; once the sum would pass
    MAX_BYTES, every older record that is not pinned, in use, among the newest KEEP or under 15 minutes old is an item. Pinned and
    in-use records count toward the sum and are never items. A size the facts lack is measured (and kept); measuring stops at T_END
    (the next pass goes on) and then sets STATUS['incomplete'] (the bound was not checked)."""
    total, spared, over, items, after = 0, 0, False, [], None
    for r in sorted(rows, key=lambda r: -r['last']):
        if not over and r.get('bytes') is None:
            if clock() >= t_end:
                if status is not None:
                    status['incomplete'] = True
                break
            r['bytes'] = tree_bytes(r['path'])[0]
        locked = _locked(r, protected, pin_names)
        if over or (total + r['bytes'] > max_bytes and not locked and spared >= keep):
            over = True
            if not locked and (now - r['last']) / 3600.0 >= MIN_AGE_H:
                items.append(_item(r, now, MIN_AGE_H, after, by='size'))
            continue
        total += r['bytes']
        if not locked:
            spared, after = spared + 1, r['last']
    return items


def _write_json(path: Path, obj: object) -> None:
    """OBJ as PATH's whole content, atomically (a temporary beside it, then a rename); a failure leaves the old one"""
    with contextlib.suppress(OSError):
        tmp = path.with_name(path.name + '.tmp')
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), 'w') as f:
            json.dump(obj, f, separators=(',', ':'))
        os.replace(tmp, path)


def _still_due(it: dict, now: float) -> bool:
    """a nominated record, checked again before it goes (a fact only lags: a stale time is older, a size smaller, a finish false):
    still past its age rule, still past the newest KEEP, and for a launch record no runner that may be alive"""
    with contextlib.suppress(OSError):
        last = last_change(Path(it['path']))
        return ((now - last) / 3600.0 >= it['min_age_h'] and (it['after'] is None or last <= it['after'])
                and not (it['kind'] == 'launch' and _running(Path(it['path']), now)))
    return False


def open_session_devices(state_dir: str | os.PathLike) -> set:
    """the devices of the agent sessions that have not ended: a session's record stays until its end removes it (go/session
    Store.End), and until then it may `up` its device again over the data saved on it. A record that cannot be read still names
    a-ID by its file; a folder that cannot be listed raises, so nothing is taken for ended."""
    base = Path(state_dir) / 'sessions'
    folders, out = [base], set()
    with contextlib.suppress(FileNotFoundError):
        folders += [Path(e.path) for e in os.scandir(base / 'scopes') if e.is_dir(follow_symlinks=False)]
    for folder in folders:
        try:
            records = [e for e in os.scandir(folder) if e.name.endswith('.json') and not e.name.startswith('.')]
        except FileNotFoundError:
            continue
        for e in records:
            out.add(SESSION_DEVICE_PREFIX + e.name[:-len('.json')])
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                out.add(str(json.loads(Path(e.path).read_text())['device']))
    return out


OTHER_IOS = '.ios-'   # frostline_names.OTHER_IOS: the daily cleanup unit runs this file alone (python3 -I), so it imports none of ours


def _device_of(key: str) -> str:
    """the device whose saved data STATE/appdata/KEY is: the last @-part, without the iOS behind the name (frostline_core.app_data_key)"""
    return key.rsplit('@', 1)[-1].split(OTHER_IOS, 1)[0]


def reclaim_session_data(appdata_root: str | os.PathLike, live_devices: Collection[str], older_than_h: float, now: float, t_end: float, clock: Callable[[], float] = time.time,
                         pin_names: Collection[str] = ()) -> dict:
    """Saved app data of ended agent sessions and proofs (STATE/appdata/KEY, the device being the last @-part of KEY, named a-ID
    or proof-HEX): such a device is never named again once its session ends, and its data counts against the account's 20 GiB archive share (canary 11-30: 632 stores, 31 GiB,
    `test` refused with "no room"). One bounded pass, oldest first, at least WORK_MIN_ATTEMPTS whatever the budget: a store no live
    session holds, no pin names (the key or the device in PIN_NAMES, or a pin file in the folder) and nothing has written for
    OLDER_THAN_H hours (never under 15 minutes) goes, each bundle under its own save lock.
    Never raises. -> {removed, refused, deferred}"""
    import appdata
    items = []
    with contextlib.suppress(OSError):
        for e in os.scandir(appdata_root):
            if e.name.startswith('.') or not e.is_dir(follow_symlinks=False):
                continue
            device = _device_of(e.name)
            if ((device.startswith(SESSION_DEVICE_PREFIX) or is_proof(device)) and device not in live_devices
                    and device not in pin_names and not is_pinned(e.path, pin_names)):
                with contextlib.suppress(OSError):   # the newest write in the folder, in each bundle's store and what sits in it
                    t = max(last_change(Path(x)) for x in [e.path, *(b.path for b in os.scandir(e.path) if b.is_dir(follow_symlinks=False))])
                    if now - t >= 3600 * max(older_than_h, MIN_AGE_H):
                        items.append((t, e.path))
    removed, refused = [], []
    for n, (_, path) in enumerate(sorted(items)):
        if n >= WORK_MIN_ATTEMPTS and clock() >= t_end:
            break
        try:
            for x in Path(path).iterdir():
                if not x.name.startswith('.') and x.is_dir() and not x.is_symlink():
                    appdata.remove_store(x)
            appdata._remove_fork_stage(path)   # what is left: the stores' lock files
            removed.append(os.path.basename(path))
        except Exception as e:   # noqa: BLE001 - one store that will not go does not stop the rest
            refused.append({'name': os.path.basename(path), 'error': repr(e)[:120]})
    return {'removed': removed[:50], 'removed_count': len(removed), 'refused': refused[:10], 'refused_count': len(refused),
            'deferred': len(items) - len(removed) - len(refused)}


def retire_old_device_caches(appdata_root: str | os.PathLike, live_devices: Collection[str]) -> list[str]:
    """the old device-wide map and trust cache (appdata.OLD_DEVICE_CACHE) of each device folder under APPDATA_ROOT that no live
    session uses: read by nothing since each app keeps its own. Only that exact path in each folder (appdata.retire_device_cache);
    never raises. -> the device folders it was removed from"""
    import appdata
    out = []
    with contextlib.suppress(OSError):
        for e in os.scandir(appdata_root):
            if e.name.startswith('.') or not e.is_dir(follow_symlinks=False) or _device_of(e.name) in live_devices:
                continue
            with contextlib.suppress(OSError):
                if appdata.retire_device_cache(e.path):
                    out.append(e.name)
    return out


ICON_SET_UNUSED_S = 30 * 86400


def retire_icon_sets(root: str | os.PathLike, now: float | None = None, remove: bool = True, unused_s: float = ICON_SET_UNUSED_S) -> list[str]:
    """the sets of the runtime's drawn icons under ROOT (run.py icon_set) that no phone started from for UNUSED_S (their complete.json
    is touched at each use; one without it goes too): a runtime or a look nobody runs any more. A set is a few MB and is drawn again. Under the runner's lock, passed
    over while a phone holds it; never raises. -> their names, removed with REMOVE"""
    out: list[str] = []
    with contextlib.suppress(OSError), open(os.path.join(root, '.lock'), 'rb+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for e in sorted(os.scandir(root), key=lambda e: e.name):
            with contextlib.suppress(OSError):
                if not e.is_dir(follow_symlinks=False):
                    continue
                used = 0.0
                with contextlib.suppress(FileNotFoundError):
                    used = os.stat(os.path.join(e.path, 'complete.json')).st_mtime
                if (time.time() if now is None else now) - used > unused_s or unused_s <= 0:
                    out.append(e.name)
                    if remove:
                        shutil.rmtree(e.path)
    return out


def auto_settings(env: Mapping[str, str] | None = None) -> dict:
    """the automatic bounds: FROSTLINE_RUNS_MAX_GB (4), FROSTLINE_RUNS_MAX_AGE_H (24); 0 turns one off; FROSTLINE_GC_AUTO=0 all of it"""
    source: Mapping[str, str] = os.environ if env is None else env

    def num(name: str, default: float) -> float:
        try:
            return max(0.0, float(source.get(name) or ''))
        except ValueError:
            return default

    return {'off': source.get('FROSTLINE_GC_AUTO') == '0', 'max_bytes': int(num('FROSTLINE_RUNS_MAX_GB', AUTO_MAX_GB) * 1e9),
            'older_than_h': num('FROSTLINE_RUNS_MAX_AGE_H', AUTO_OLDER_THAN_H), 'keep': AUTO_KEEP_NEWEST, 'every_s': AUTO_EVERY_S}


def _stamp(state_dir: Path) -> tuple[float, bool]:
    """(when the last pass ran, whether it left work)"""
    try:
        stamp = json.loads((state_dir / AUTO_STAMP).read_text())
        return 0.0 if stamp.get('put_off') else float(stamp.get('t') or 0), bool(stamp.get('more'))
    except (OSError, ValueError, AttributeError, TypeError):
        return 0.0, False


def put_off(state_dir: str | os.PathLike, why: str) -> None:
    """a pass that cannot be made: the core starts none at each launch (retentionDue), but after the usual wait. It holds up no pass that can"""
    _write_json(Path(state_dir) / AUTO_STAMP, {'t': time.time(), 'more': False, 'put_off': True, 'last': {'ran': False, 'error': why[:300]}})


def auto(state_dir: str | os.PathLike, runs_dir: str | os.PathLike, launch_r: str | os.PathLike | list, protected: list, live: list,
         pin_names: set, env: Mapping[str, str] | None = None, now: float | None = None, force: bool = False, budget_s: float = 20.0,
         clock: Callable[[], float] = time.monotonic, appdata_root: str | os.PathLike | None = None, live_devices: Collection[str] = (),
         icon_sets: str | os.PathLike | None = None, join: bool = False) -> dict:
    """one bounded retention pass over run and launch records: leftover view spills of ended runners, records past the age bound,
    then the oldest records past the size bound. At most once in every_s (the stamp STATE/gc-auto.json), one pass at a time (a lock),
    and never raises: a record it cannot remove is reported and left. BUDGET_S bounds measuring and deleting together: what it did not
    get to waits for the next pass (a minute later). JOIN: a pass that runs already is waited for, within BUDGET_S: the caller has no room
    and measures again afterwards. -> {ran, spills, removed, refused, freed_bytes, deferred_count, ...}"""
    cfg = auto_settings(env)
    if cfg['off']:
        return {'ran': False, 'skipped': 'FROSTLINE_GC_AUTO=0'}
    now = now or time.time()
    state_dir = Path(state_dir)
    try:
        lock = os.open(state_dir / 'gc-auto.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as e:
        return {'ran': False, 'skipped': 'no lock: %s' % (e.strerror or e)}
    try:
        t_end, waited = clock() + budget_s, False
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if not join or clock() >= t_end:
                    return {'ran': False, 'skipped': 'another pass is running'}
                waited = True
                time.sleep(0.05)
        if waited:   # the caller read them before the wait
            try:
                pin_names = {*pin_names, *pins(state_dir, env)}
            except PinsUnreadable as e:
                return {'ran': False, 'error': str(e)}
        last, more = _stamp(state_dir)
        wait = AUTO_MORE_EVERY_S if more else cfg['every_s']   # a pass that left work behind is followed by one soon
        if not force and 0 <= now - last < wait:
            return {'ran': False, 'skipped': f'ran {int(now - last)} s ago'}
        more = False   # set again below only when this pass stops with work left
        launch_list = [launch_r] if isinstance(launch_r, (str, os.PathLike)) else list(launch_r)
        out: dict = {'ran': True,
                     'rule': {'older_than_h': cfg['older_than_h'], 'keep': cfg['keep'], 'max_gb': round(cfg['max_bytes'] / 1e9, 2)}}
        rows = []
        try:
            rows, measured = _record_rows(state_dir, [('run', runs_dir)] + [('launch', r) for r in launch_list], now)
            out['records'] = {'count': len(rows), 'measured': measured}
            by_path = {r['path']: r for r in rows}

            def forget(path: str) -> None:   # a record gc changed or removed: measured again next pass, out of this one's sums
                by_path.get(path, {}).pop('at', None)

            out['spills'] = trim_spills(launch_list, pin_names, live, now, t_end, clock)
            for x in out['spills']:
                forget(os.path.dirname(x['path']))
            held = [r['path'] for r in rows if r['kind'] == 'launch' and not r['fin'] and now - r['entry'] < SPILL_STALE_H * 3600]   # _running
            protected = _real([*protected, *held])
            out['running_records'] = len(held)
            done, refused, deferred = [], [], 0

            def work(items: list[dict]) -> int:
                """remove ITEMS oldest first until T_END (a few attempts per pass whatever the budget, so a slow disk still makes progress, and no
                more than a few when every one is refused), each checked again on its record first (_still_due); -> how many wait"""
                items.sort(key=lambda it: -it['age_h'])
                for n, it in enumerate(items):
                    if (done or out['spills'] or n >= WORK_MIN_ATTEMPTS) and clock() >= t_end:
                        return len(items) - n
                    if not _still_due(it, now):
                        forget(it['path'])
                        continue
                    if it.get('bytes') is None:
                        it['bytes'] = tree_bytes(it['path'])[0]
                    d, r = remove([it], runs_dir, launch_list, pin_names, protected)
                    done.extend(d)
                    refused.extend(r)
                    forget(it['path'])
                return 0

            if cfg['older_than_h'] > 0:   # the age bound needs no measuring: it goes first
                deferred += work(_age_items([r for r in rows if 'at' in r], protected, pin_names, cfg['older_than_h'], cfg['keep'], now))
            held_devices = {*live_devices, *open_session_devices(state_dir)} if appdata_root else set()
            sdata = reclaim_session_data(appdata_root, held_devices, SESSION_DATA_IDLE_H, now, t_end, clock, pin_names) if appdata_root else {}
            deferred += sdata.get('deferred', 0)
            if appdata_root and (retired := retire_old_device_caches(appdata_root, held_devices)):   # each app keeps its own now
                out['old_device_caches'] = retired[:50]
            if icon_sets and (unused := retire_icon_sets(icon_sets, now)):
                out['icon_sets'] = unused
            cap_status: dict = {}
            if cfg['max_bytes'] > 0 and not deferred and clock() < t_end:
                deferred += work(_cap_items([r for r in rows if 'at' in r], protected, pin_names, cfg['max_bytes'], cfg['keep'], now, t_end,
                                            clock, cap_status))
            elif cfg['max_bytes'] > 0:
                cap_status['incomplete'] = True   # no time left to look at the size bound
            if cap_status.get('incomplete'):
                out['cap_incomplete'] = True   # the size bound was not checked this pass (the age bound still holds)
            trim_status: dict = {}   # after the deletions: only what survives them is cut, and the deletions get the budget first
            out['stderr_trimmed'] = trim_stderr(launch_list, pin_names, protected | _real(live), now, t_end, clock, status=trim_status)
            for x in out['stderr_trimmed']:
                forget(os.path.dirname(x['path']))
            if trim_status.get('deferred'):
                out['stderr_deferred'] = True
                if out['stderr_trimmed']:
                    more = True
            if sdata.get('removed_count') or sdata.get('refused_count'):
                out['session_data'] = sdata
            if deferred:
                out['deferred_count'] = deferred
                more = more or bool(done or out['spills'] or sdata.get('removed_count'))   # a pass that removed nothing (every removal refused) does not ask for another in a minute
            out.update(removed=[{k: x[k] for k in ('kind', 'name', 'bytes', 'by') if k in x} for x in done][:50], removed_count=len(done),
                       refused=refused[:10], refused_count=len(refused),
                       freed_bytes=sum(x['bytes'] or 0 for x in done) + sum(x['bytes'] for x in out['spills'])
                       + sum(x['bytes'] for x in out.get('stderr_trimmed', [])))
        except Exception as e:   # noqa: BLE001 - retention never fails a launch or a session end
            out['error'] = repr(e)[:300]
        if rows:   # what was measured, less what this pass removed or changed
            _write_json(state_dir / INDEX_FILE, {'records': {r['path']: {k: r.get(k) for k in ('ident', 'last', 'entry', 'fin', 'bytes', 'at')}
                                                             for r in rows if 'at' in r}})
        _write_json(state_dir / AUTO_STAMP, {'t': now, 'more': more, 'cap_incomplete': bool(out.get('cap_incomplete')),
                                             'last': {k: v for k, v in out.items() if k != 'removed'}})
        return out
    finally:
        os.close(lock)


def expire(state_dir: str | os.PathLike, older_than_h: float, now: float | None = None) -> dict:
    """the account's daily cleanup: the run and launch records not written for OLDER_THAN_H hours that no pin holds go
    -> {removed_count, refused}. PinsUnreadable when it cannot be told what is pinned"""
    runs, launch, names = Path(state_dir) / 'runs', launch_roots(state_dir), pins(state_dir)
    items = plan(runs, launch, [], names, older_than_h, keep=0, now=now, sizes=False)['remove']
    done, refused = remove(items, runs, launch, names, [])
    return {'removed_count': len(done), 'refused': refused[:10]}


# ---------------------------------------------------------------------------------------------------- host tools (row 15)

# (name, how to find it, the verbs that need it, the install line). A missing one is a warning: the verb says so at use.
HOST_TOOLS = (
    ('ffmpeg', ('bin', 'ffmpeg'), 'record --video, view (video stream)', 'sudo apt-get install -y ffmpeg'),
    ('ffprobe', ('bin', 'ffprobe'), 'checking a recorded video (frame count, duration)', 'sudo apt-get install -y ffmpeg'),
    ('zstd', ('bin', 'zstd'), 'setup --export / --import (runtime packs)', 'sudo apt-get install -y zstd'),
    ('Pillow (python3-pil)', ('py', 'PIL'), 'flow pixel checks, strip, motion plots', 'sudo apt-get install -y python3-pil'),
    ('numpy (python3-numpy)', ('py', 'numpy'), 'flow pixel checks', 'sudo apt-get install -y python3-numpy'),
    ('tesseract', ('bin', 'tesseract'), 'tap --text (when no label matches)', 'sudo apt-get install -y tesseract-ocr'),
    ('mksquashfs', ('bin', 'mksquashfs'), 'setup (runtime image route)', 'sudo apt-get install -y squashfs-tools'),
    ('C compiler (gcc)', ('bin', 'gcc', 'cc'), 'launches only when the kit has no prebuilt DNS-SD daemon; exec builds', 'sudo apt-get install -y build-essential'),
    ('clang-19', ('bin', 'clang-19'), 'test (XCTest support files), exec builds', 'sudo apt-get install -y clang-19 llvm-19 llvm-19-dev'),
    ('LLVM 19 and libdrm (the kit lavapipe links them)', ('lib', 'libLLVM.so.19.1', 'libdrm.so.2'), 'apps that draw with Metal (games, Flutter, maps)',
     'sudo apt-get install -y libllvm19 libdrm2'),
    ('jq', ('bin', 'jq'), 'the documented examples that filter JSON output', 'sudo apt-get install -y jq'),
)


def _have(how):
    kind, names = how[0], how[1:]
    if kind == 'bin':
        return next((shutil.which(n) for n in names if shutil.which(n)), None)
    if kind == 'py':
        import importlib.util
        return names[0] if importlib.util.find_spec(names[0]) is not None else None
    found = [next((os.path.join(d, n) for d in ('/usr/lib/aarch64-linux-gnu', '/usr/lib/x86_64-linux-gnu', '/usr/lib', '/usr/local/lib')
                   if os.path.exists(os.path.join(d, n))), None) for n in names]
    return found[0] if all(found) else None   # a 'lib' row needs every library it names (SEC-3478 F7: LLVM 19 and libdrm)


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


BEFORE_NOTE = 'also the shared cache of the kit before this one: after a rollback, the first phone starts without it'


def _gb(report: dict | None) -> float:
    return float(str((report or {}).get('gb') or 0))


def unused_views(report: dict | None) -> tuple[list[str], float]:
    """(names, GB) of the views in the store's answer. A view is a kit's prepared copy of iOS's files; the answer counts them with the
    shared caches."""
    views = [a['views'] for a in (report or {}).get('accounts') or [] if a.get('views')]
    return [name for v in views for name in v.get('removed') or []], sum(v.get('bytes') or 0 for v in views) / 1e9


def unused_words(report: dict) -> str:
    """what the store's answer takes, for the command that does it"""
    views = len(unused_views(report)[0])
    parts = ((int(report.get('count') or 0) - views, 'shared cache'), (views, 'view'))
    return ' and '.join(f"{n} {what}{'' if n == 1 else 's'}" for n, what in parts if n) + ' no kit uses'


def unused_caches(installed: bool, free_gb: float, free_to: float | None, remove: bool) -> tuple[dict, bool]:
    """(the namespace service's answer about the account's published shared caches and views, whether the kit before's cache is among
    them): those no installed kit uses, and with free_to (GB) the kit before's too when the first alone do not reach it."""
    if not installed:
        return {}, False
    import frostline_store

    if free_to and free_gb < free_to:
        first = _gb(frostline_store.ask_to_prune(True))
        more = frostline_store.ask_to_prune(True, active_only=True) or {}
        if free_gb + first < free_to and _gb(more) > first:
            return (frostline_store.ask_to_prune(False, active_only=True) or {} if remove else more), True
    return frostline_store.ask_to_prune(not remove) or {}, False


def way_out(installed: bool, free_gb: float, floor_gb: float, runs: str | os.PathLike, launch_r: str | os.PathLike | list,
            protected: list, pin_names: set) -> 'tuple[str, Step]':
    """(what of Frostline's can go, by name and size, largest first; the command that lists it) for a machine under its launch floor.
    Only what is made again or belongs to ended sessions: shared caches, run and launch records. The command must work there, so it
    asks for no launch and no room."""
    # read here: the daily cleanup unit runs this file alone
    from frostline_errors import Step

    to = int(floor_gb) + 2   # one launch's records and app data do not bring it back under the floor
    try:
        caches, before = unused_caches(installed, free_gb, to, remove=False)
    except Exception:  # noqa: BLE001 - a refusal is still said when the list cannot be made
        caches, before = {}, False
    cache_gb = _gb(caches)
    pl = plan(runs, launch_r, protected, pin_names, need_bytes=max(0.0, to - free_gb - cache_gb) * 1e9, budget_s=3.0)
    records = sum(x['bytes'] or 0 for x in pl['remove']) / 1e9
    unused = 'shared caches and views no kit uses' if unused_views(caches)[0] else 'shared caches no kit uses'
    what = [(cache_gb, 'the shared cache of the kit before this one' if before else unused),
            (records, f"{len(pl['remove'])} run and launch records of ended sessions")]
    can = [f'{size:.1f} GB {name}' for size, name in sorted(what, reverse=True) if size >= 0.05]
    if not can:
        return 'Nothing of Frostline\'s can go without a loss: the rest of the disk is yours.', Step(hint=f'free {to - free_gb:.1f} GB, then type the same line again')
    short = to - free_gb - cache_gb - records
    said = f"Can go: {', '.join(can)}."
    if short > 0:
        said += f' That is {short:.1f} GB less than a launch wants: the rest of the disk is yours to free.'
    return said, Step('gc', '--free-to', to, hint=LISTS_FIRST + '. Then type the same line again')


def floor_check(free_gb, floor_gb, margin_gb=5.0):
    """(status, saw, fix) for doctor: free space against the launch floor"""
    near = abs(free_gb - floor_gb) < 1   # 9.6 GB free is not "10 GB free; launches refuse below 10 GB"
    free = f'{int(free_gb * 10) / 10}' if near else f'{free_gb:.0f}'
    saw = f'{free} GB free; launches refuse below {floor_gb:.0f} GB'
    if free_gb < floor_gb:
        from frostline_errors import Step, in_a_line  # read here, as in way_out

        return 'fail', saw, in_a_line(Step('gc', '--free-to', int(floor_gb) + 2, hint=LISTS_FIRST).said())
    if free_gb < floor_gb + margin_gb:
        return 'warn', saw + ' (%.1f GB of room: one recording or install can cross it)' % (free_gb - floor_gb), \
            f'frostline gc   ({LISTS_FIRST})'
    return 'ok', saw, None


if __name__ == '__main__':   # the daily cleanup unit (make_kit412.py): frostline_gc.py STATE HOURS
    try:
        result = expire(sys.argv[1], float(sys.argv[2]))
    except PinsUnreadable as unread:
        sys.exit(f'{unread}: {unread.words}')
    print(json.dumps(result))
    sys.exit(bool(result['refused']))
