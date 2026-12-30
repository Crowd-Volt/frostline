"""Observations for one session, not cache leases or permission to evict caches."""
from collections.abc import Callable
import contextlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess


def wait_for_launch_stop(
    proc: subprocess.Popen, stop_file: Path, escalate: Callable[[str], None]
) -> bool:
    """Keep a late launcher alive until down or natural exit, then stop its process group."""
    while proc.poll() is None and not stop_file.exists():
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=0.25)
    stopped = stop_file.exists()

    def signal_group(sig: signal.Signals) -> None:
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            escalate(sig.name.removeprefix('SIG'))

    if stopped and proc.poll() is None:
        signal_group(signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=2)
    signal_group(signal.SIGKILL)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        escalate('KILL')
    return stopped


def read_bounded(path, limit):
    """LIMIT bytes of a regular, singly linked file; the run's result.json is device-rewritable, so its last component is
    never followed and a FIFO never blocks, and the checks are on the fd that is read"""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError('inspection path is not a plain file')
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('inspection limit exceeded')
    return data.decode('utf-8')


def plain_path(path):
    """Refuse observed aliases; missing cleaned-up paths are allowed.

    This is an observation of ancestry, not a lease or an atomic path snapshot.
    """
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('invalid inspection path')
    for part in (path, *path.parents):
        try:
            mode = part.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(mode):
            raise ValueError('aliased inspection path')
    return path


def mapping(value):
    if not isinstance(value, dict):
        raise ValueError('invalid receipt mapping')
    return value


def mount_census():
    """Read this process's mount namespace; never return unrelated mounts publicly."""
    rows = []
    for line in read_bounded('/proc/self/mountinfo', 8 * 1024 * 1024).splitlines():
        fields = line.split()
        split = fields.index('-')
        if split < 6 or len(fields) < split + 4:
            raise ValueError('invalid mount census')
        decode = lambda s: re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), s)
        rows.append(dict(mount_id=fields[0], root=decode(fields[3]), target=decode(fields[4])))
    if not rows:
        raise ValueError('empty mount census')
    return rows


def fs_root(rows, path):
    """PATH as mountinfo's root field names it: the root of the mount PATH lives on, plus the rest of PATH.

    canon4.36: a bind mount's root is a path inside its source filesystem, not the path it was mounted from. They are the same
    only for a state on the root filesystem; a state on its own mount (a data disk at /srv, a bind-mounted lab state) differs.
    """
    path, best = str(path), None
    for row in rows:
        target = row['target'].rstrip('/')
        if (path == target or path.startswith(target + '/')) and (best is None or len(target) >= len(best['target'].rstrip('/'))):
            best = row
    if best is None:
        return path
    return (best['root'].rstrip('/') + path[len(best['target'].rstrip('/')):]) or '/'


def shows_view(root: str, source_root: str, generation: str) -> bool:
    """Whether a mount's ROOT is the view SOURCE_ROOT (.../views/GENERATION/runtime-resources). A view that did not pass its check is renamed
    under its mounts (view_cache.py): the same folder stands there as .revoked-GENERATION-TIME from then on."""
    views, inside = os.path.split(os.path.dirname(source_root))[0], os.path.basename(source_root)
    return root == source_root or bool(re.fullmatch(
        re.escape(views) + r'/\.revoked-' + re.escape(generation) + r'-[0-9]+/' + re.escape(inside), root))


def was_view(recorded: object, source_root: str, generation: str) -> bool:
    """Whether a receipt's RECORDED root was the view GENERATION: at SOURCE_ROOT, where the view stands now, or in the same place of another
    state folder. An install or an update moves an account's own views into the machine's store (frostline_store.py publish), so what the
    receipt recorded before names the account's folder and what the host reports now names the store's. The key names the content."""
    return isinstance(recorded, str) and (recorded == source_root or os.path.normpath(recorded) == recorded
        and recorded.endswith(f'/protected/views/{generation}/{os.path.basename(source_root)}'))


def private_root(state: str | Path, session: dict) -> Path:
    """The session's own private root STATE/dn-XXXXXXXX (its prefix is p inside it). Raises for anything else."""
    state = plain_path(state)
    prefix = plain_path(session['prefix'])
    ns = prefix.parent
    if prefix.name != 'p' or ns.parent != state or not re.fullmatch(r'dn-[0-9a-f]{8}', ns.name):
        raise ValueError('invalid private root')
    return ns


def session_mounts(ns: Path, mounted: set[str]) -> list[Path]:
    """The mounts a session's launch made in its namespace folder, outermost first: the prefix (its view below it is detached with
    it), else the view alone, and what the host showed the device's tree under v/ (frostline_mount show: v/apps/NAME and
    v/appdata/DEVICE/ENTRY)."""
    prefix = ns / 'p'
    out = [prefix] if str(prefix) in mounted else [prefix / 'runtime-resources'] if str(prefix / 'runtime-resources') in mounted else []
    shown = lambda m: Path(m).parent.parent == ns / 'v' or Path(m).parent.parent == ns / 'v' / 'appdata'   # noqa: E731
    return out + sorted(Path(m) for m in mounted if shown(m))


def has_mounts(state: str | Path, session: dict) -> bool:
    """Whether one of the two mounts of this session is still there. False also when that cannot be told: the callers only
    use it to decide whether there is anything to release."""
    try:
        return bool(session_mounts(private_root(state, session), {row['target'] for row in mount_census()}))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def release_dead_mounts(
    state: str | Path,
    session: dict,
    unmount: list[str],
    run: Callable[..., object] = subprocess.run,
) -> None:
    """Unmount what a session whose runner died before it could (run.sh unmounts in its EXIT trap, which a SIGKILL skips: an OOM
    kill at a limit, a restart of the user's manager) left mounted; without this it stays until a reboot. The caller has verified
    that the launch unit is empty, so one unmount does it: the mount helper detaches the prefix's tmpfs with everything mounted
    below it (the view at runtime-resources too); a launch with no tmpfs has only the view. unmount is the argv of the kit mount
    helper's umount verb, which takes one path and checks it again. What is only in that tmpfs goes with it, app data newer
    than the last periodic save too (as a reboot would lose it). A failure is not raised: inspect() then still says that mounts
    remain."""
    try:
        targets = session_mounts(private_root(state, session), {row['target'] for row in mount_census()})
    except (OSError, ValueError, KeyError, TypeError):
        return
    for target in targets:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            run([*unmount, str(target)], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)


def reached_ready(session: dict) -> bool:
    return bool(session.get('ready_at') or session.get('first_ui'))


def launch_record(session: dict) -> dict:
    """SESSION with the prefix its run.sh named, for a launch stopped so early that the record has none yet: run.sh names its
    prefix in its log before it mounts on it, and the record is told a moment later."""
    if session.get('prefix') or reached_ready(session) or not session.get('run'):
        return session
    try:
        fd = os.open(Path(session['run']) / 'run-sh.log', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, 'rb') as log:
            named = re.search(rb'^prefix=(\S+)', log.read(65536) if stat.S_ISREG(os.fstat(fd).st_mode) else b'', re.M)
    except OSError:
        return session
    return dict(session, prefix=os.fsdecode(named[1])) if named else session


def nothing_to_release(session: dict, runtime_stopped: bool | None) -> dict | None:
    """The verdict for a launch that was stopped before it had anything: no prefix was ever named (so nothing is mounted), and
    either nothing was ever spawned (no unit, which is recorded before the first process) or all of it is verified gone."""
    spawned = session.get('unit') or session.get('runsh_pid')
    if session.get('prefix') or reached_ready(session) or (spawned and runtime_stopped is not True):
        return None
    return dict(runtime_stopped=True, private_mounts='clean', retained_shared_caches=[], errors=[], cleanup_verified=True,
                shared_cache_identity='none: the launch was stopped before it named a prefix')


RUN_RECEIPT = 'linux-app-launch-diagnostic'   # the kind of the receipt that a launch's runner saves (runtime/app-runner/run.py)


def _no_view(state: Path, session: dict, app_run: str | Path | None) -> bool:
    """A launch that never reached its first screen and whose runner recorded no view: no receipt, or the one it saves before it builds
    the view (lab 10: a down 1.5 s into up found only its first step). The record of a phone that is kept ready names its run from the
    start: then the receipt that this run saves before it builds a view says so, and nothing else does, a missing one neither."""
    named = session.get('app_run')
    if reached_ready(session) or (named and (app_run is None or Path(named) != Path(app_run))):
        return False
    if app_run is None:
        return True
    run = Path(app_run)
    if run.parent != state / 'launch/r':
        return False
    written = [run / name for name in ('result.compact.json', 'result.json') if os.path.lexists(run / name)]
    if not written:
        return not named
    try:
        receipt = mapping(json.loads(read_bounded(plain_path(written[0]), 4 * 1024 * 1024)))
    except (OSError, ValueError, TypeError):
        return False
    if named:
        return (receipt.get('kind') == RUN_RECEIPT and isinstance(receipt.get('steps'), list)
                and not {'resource_view', 'view_cache', 'stable_simulator_root'} & receipt.keys())
    return not {'resource_view', 'view_cache'} <= receipt.keys()


def inspect(state, session, app_run, runtime_stopped, custody=True):
    """runtime_stopped is True/False only after successful owned-process inspection, else None.

    private_mounts is clean, remaining, or unknown. retained_shared_caches contains
    only receipt-backed current identities. errors gives bounded uncertainty codes.
    cleanup_verified requires stopped runtime, clean private mounts and no errors.
    Receipt validation inherits the service's run-log trust, not exclusive ownership.
    custody=False (canon4.36): a state the kit does not hold in custody (the lab route keeps its views outside
    protected/, so its run receipts name no receipt-backed shared cache). The receipt check is then skipped and said so;
    the runtime and private-mount checks still decide cleanup_verified.
    """
    out = dict(runtime_stopped=runtime_stopped, private_mounts='unknown',
               retained_shared_caches=[], errors=[], cleanup_verified=False)
    try:
        ns = private_root(state, session)
        state, prefix = ns.parent, ns / 'p'
        rows = mount_census()
        private = [ns, state / 'arm-dnssd' / ('task7-' + ns.name)]
        for path in private:
            plain_path(path)
        out['private_mounts'] = 'remaining' if any(
            r['target'] == str(p) or r['target'].startswith(str(p) + '/') for r in rows for p in private) else 'clean'
    except (OSError, ValueError, KeyError, TypeError):
        out['errors'].append('private-mount-inspection-unavailable')
        return out
    if not custody:
        out['shared_cache_identity'] = 'not-checked: no kit custody on this state'
        out['cleanup_verified'] = runtime_stopped is True and out['private_mounts'] == 'clean'
        return out
    if _no_view(state, session, app_run):   # processes and private mounts decide: the shared roots are never this launch's
        out['shared_cache_identity'] = 'none: the launch was stopped before its run receipt named a view'
        out['cleanup_verified'] = runtime_stopped is True and out['private_mounts'] == 'clean'
        return out
    try:
        if not app_run or Path(app_run).parent != state / 'launch/r':
            raise ValueError('no authenticated run')
        if session.get('app_run') and Path(session['app_run']) != Path(app_run):
            raise ValueError('run mismatch')
        compact = Path(app_run) / 'result.compact.json'   # a --full-record run's compact form; its result.json is over the cap
        receipt_path = plain_path(compact if os.path.lexists(compact) else Path(app_run) / 'result.json')
        receipt = mapping(json.loads(read_bounded(receipt_path, 4 * 1024 * 1024)))
        if overlay := session.get('dev_overlay'):
            from frostline_overlay import verify_applied

            requested = mapping(overlay)['requested']
            verify_applied(requested, overlay)
            verify_applied(requested, receipt.get('dev_overlay'))
            if 'stable_simulator_root' in receipt:
                raise ValueError('overlay retained a stable simulator root')
            view = mapping(receipt['resource_view'])
            generation = mapping(view['view_generation'])
            key = generation['key']
            cache = mapping(receipt['view_cache'])
            if (not re.fullmatch('[0-9a-f]{64}', key) or cache['key'] != key or cache['state'] != 'reused'
                    or view['view_root'] != str(prefix / 'runtime-resources')
                    or generation['home'] != str(state / 'protected/views' / key)):
                raise ValueError('overlay view receipt mismatch')
            out['shared_cache_identity'] = 'read-only view; no retained stable mount'
            out['cleanup_verified'] = runtime_stopped is True and out['private_mounts'] == 'clean'
            return out
        if receipt.get('stable_simulator_root') is None:
            # A launch without the lsd services token (the XCTest runner path, runner/launch.py) keeps its private view alone and
            # records no stable root: the view generation and its view cache are then the whole identity (as for an overlay).
            view = mapping(receipt['resource_view'])
            generation = mapping(view['view_generation'])
            key = generation['key']
            cache = mapping(receipt['view_cache'])
            if (not re.fullmatch('[0-9a-f]{64}', key) or cache['key'] != key or cache['state'] not in ('reused', 'mounted', 'built', 'built-concurrently')
                    or view['view_root'] != str(prefix / 'runtime-resources')
                    or generation['home'] != str(state / 'protected/views' / key)):
                raise ValueError('private view receipt mismatch')
            out['shared_cache_identity'] = 'private view; this launch has no stable simulator root'
            out['cleanup_verified'] = runtime_stopped is True and out['private_mounts'] == 'clean'
            return out
        stable = mapping(receipt['stable_simulator_root'])
        if stable.get('state') == 'fallback':   # the shared stable view was held by another generation: this launch kept its private view
            if not isinstance(stable.get('reason'), str):
                raise ValueError('fallback receipt without a reason')
            out['shared_cache_identity'] = 'private view; the shared stable view was held by another generation'
            out['cleanup_verified'] = runtime_stopped is True and out['private_mounts'] == 'clean'
            return out
        generation = stable['generation']
        if not re.fullmatch('[0-9a-f]{64}', generation):
            raise ValueError('generation')
        target = plain_path(stable['path'])
        if (target.parent.name != 'p' or target.name != 'runtime-resources'
                or target.parent.parent.parent != state
                or not re.fullmatch('sr-[0-9a-f]{8}', target.parent.parent.name)):
            raise ValueError('stable target')
        source = str(state / 'protected/views' / generation / 'runtime-resources')
        plain_path(source)
        source_root = fs_root(rows, source)   # what a mount of source reports as its root
        view = mapping(receipt['resource_view'])
        vg = mapping(view['view_generation'])
        cache = mapping(receipt['view_cache'])
        key = receipt.get('ls_content_key') or generation
        if (not re.fullmatch('[0-9a-f]{64}', key)
                or target.parent.parent.name != 'sr-' + key[:8]
                or view['view_root'] != str(prefix / 'runtime-resources')
                or vg['key'] != generation or vg['home'] != str(state / 'protected/views' / generation)):
            raise ValueError('run view mismatch')
        recorded = mapping(stable['mount'])
        named_by = 'ls_content_key' if receipt.get('ls_content_key') else 'generation'
        if (stable['state'] not in ('mounted', 'reused')
                or stable['named_by'] != named_by
                or cache['key'] != generation
                or (stable['state'] == 'mounted' and not {'target', 'root'} <= recorded.keys())
                or recorded.get('target', str(target)) != str(target) or not was_view(recorded.get('root', source_root), source_root, generation)
                or not str(recorded['mount_id']).isdigit()):
            raise ValueError('receipt mismatch')
        if 'mount' in cache:
            private_recorded = mapping(cache['mount'])
            if (not was_view(private_recorded.get('root', source_root), source_root, generation)
                    or private_recorded.get('target', str(prefix / 'runtime-resources')) != str(prefix / 'runtime-resources')
                    or not str(private_recorded['mount_id']).isdigit()):
                raise ValueError('private view receipt mismatch')
            # This is a historical private view, normally already unmounted.
            # Its old mount ID is not evidence of a current surviving mount.
        matches = [r for r in rows if r['target'] == str(target) or r['target'].startswith(str(target) + '/')]
        if matches:
            # canon4.37.7.1: the runner records the mount as its own mount namespace numbers it, and since #792 every launch
            # tree runs in the namespace helper's namespace: the same mount has another ID here (MEASURED main lab: receipt
            # 830, host 846, and every `down` answered ok:false). The mount is identified by what it shows (root = the
            # view generation's folder, named by its content key) and where (target); its ID is reported, not compared.
            if len(matches) != 1 or not shows_view(matches[0]['root'], source_root, generation) or matches[0]['target'] != str(target):
                raise ValueError('current mount differs from receipt')
            out['retained_shared_caches'] = [dict(path=str(target), generation=generation,
                mount_id=matches[0]['mount_id'], source=source,
                retention_policy='runner retains stable simulator root across launches',
                ownership='shared; receipt proves use, not an exclusive lease')]
    except (OSError, ValueError, KeyError, TypeError):
        out['errors'].append('run-receipt-or-cache-identity-unverified')
    out['cleanup_verified'] = runtime_stopped is True and out['private_mounts'] == 'clean' and not out['errors']
    return out
