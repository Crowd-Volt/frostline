"""The unit cgroup's accounting at stop: memory and task budgets that used to fail silently.

CENSUS-fixed-limits rows 9 (TasksMax, `pids.events`) and 12 (MemoryMax, `memory.events`): the device runs under one
systemd unit with a fixed memory budget (at most 20 GiB) and a fixed task budget (4,096 threads and processes). The
kernel's answer to either bound, a cgroup OOM kill or a refused `clone()`, was written by the kernel and read by
nobody: no runner, CLI or doctor parsed `memory.events` or `pids.events`. This reads those counters and says what
happened in the same `frostline-limit-hit` line every other component writes (see frostline_runs.LIMITS, names
`unit-memory` and `unit-pids`), so `frostline run show` and `doctor` put it where they put every other hit.

Two capture points keep the evidence:
  1. In-unit runner finalization (`runtime/app-runner/run.py`): writes `result.json` `cgroup` =
     {'unit': <unit name without uid>, 'files': {name: text}} when the runner reaches its `finally:` block.
  2. Unit stop hook (`canon/stack/runner/launch.py` `ExecStopPost` -> `--stop-post <ctl>/unit-cgroup.json`): runs
     after the unit's main process ends (including SIGKILL / kernel OOM kill) and before systemd `--collect` removes
     the unit cgroup, so OOM evidence survives the runner or worker being SIGKILLed. If the unit was killed and the
     counters still cannot be read, it records `cgroup_error = 'unit-killed-counters-unavailable'` and
     `note = 'unit killed, counters unavailable'`.

Raw cgroup paths (which carry user-slice UIDs and parent names) and raw exception text are never stored in run
records. Every read is optional: a missing file, an unreadable cgroup, or a run that stayed under both bounds changes
nothing at all.

Run: python3 frostline_cgroup.py --dir /sys/fs/cgroup/<unit>   (the counters and any limit line)
     python3 frostline_cgroup.py --self                       (this process's own launch unit cgroup)
     python3 frostline_cgroup.py --record PATH                (a result.json or unit-cgroup.json record)
     python3 frostline_cgroup.py --stop-post PATH             (ExecStopPost capture into PATH)
"""
import argparse
import contextlib
import json
import os
import re
from pathlib import Path

CGROUP_FILES = ('memory.events', 'memory.peak', 'memory.max', 'pids.events', 'pids.peak', 'pids.max', 'cpu.stat', 'cpu.pressure')   # cpu: usage (device list)
UNIT_PREFIX = 'ios-linux-app-'
UNIT_SUFFIX = '.service'
MEMORY = 'unit-memory'      # frostline_runs.LIMITS: memory of the whole device (#12)
PIDS = 'unit-pids'          # frostline_runs.LIMITS: threads and processes of the whole device (#9)
LANE = 'canon'
REAL = 'unbounded'
NEAR = 0.75                 # the same 75 % high-water mark the other components use for `action=high-water`

READ_ERROR = 'cgroup-read-failed'
UNAVAILABLE_ERROR = 'cgroup-counters-unavailable'
KILLED_UNAVAILABLE_ERROR = 'unit-killed-counters-unavailable'
KILLED_UNAVAILABLE_NOTE = 'unit killed, counters unavailable'
KILLED_RESULTS = frozenset(('oom-kill', 'signal', 'timeout', 'watchdog'))

NUMBER = re.compile(r'^(-?\d+)')
_TOKEN_RE = re.compile(r'^[A-Za-z0-9_.-]{1,48}$')


def _num(value):
    """an int from a cgroup file's field, or None. `max` (no limit) and anything unreadable are None."""
    if value is None:
        return None
    m = NUMBER.match(str(value).strip())
    return int(m.group(1)) if m else None


def _events(text):
    """one `<key> <count>` per line of a cgroup events file as a dict"""
    out = {}
    for line in (text or '').splitlines():
        key, _, value = line.partition(' ')
        n = _num(value)
        if key and n is not None:
            out[key] = n
    return out


def sanitize_unit_name(name):
    """a unit's own name with no parent path and no numeric UID template suffix (`@1000`)."""
    base = str(name or '').rstrip('/').rsplit('/', 1)[-1]
    if base.endswith(UNIT_SUFFIX) and '@' in base:
        stem = base[:-len(UNIT_SUFFIX)]
        head, tail = stem.split('@', 1)
        if tail.isdigit():
            base = head + UNIT_SUFFIX
    return base


def find_unit_rel(proc_cgroup_text):
    """(unit_rel_path, sanitized_unit_name) from /proc/self/cgroup text, or (None, None).

    Unified v2 (`0::`) lines only: v1/hybrid lines are ignored. Anchors to the outermost enclosing
    `ios-linux-app-*.service` launch unit so a runner inside a child cgroup (including a lookalike
    nested `ios-linux-app-*.service` child) still reads the enclosing launch unit's budget counters."""
    lines = [x for x in (proc_cgroup_text or '').splitlines() if x.startswith('0::')]
    if not lines:
        return None, None
    rel = lines[-1][3:].strip()
    parts = [p for p in rel.split('/') if p]
    if not parts or any(p in ('.', '..') for p in parts):
        return None, None
    for i, part in enumerate(parts):
        if part.startswith(UNIT_PREFIX) and part.endswith(UNIT_SUFFIX):
            return '/' + '/'.join(parts[:i + 1]), sanitize_unit_name(part)
    return None, None


def _unescape_mount(text):
    """Unescape Linux mountinfo octal sequences (e.g. \\040 -> space, \\134 -> \\) in one pass."""
    out, i, n = [], 0, len(text)
    while i < n:
        if text[i] == '\\' and i + 3 < n and all(c in '01234567' for c in text[i + 1:i + 4]):
            out.append(chr(int(text[i + 1:i + 4], 8)))
            i += 4
        else:
            out.append(text[i])
            i += 1
    return ''.join(out)


def _safe_abs_path(path):
    segs = [s for s in path.split('/') if s]
    return path.startswith('/') and not any(s in ('.', '..') for s in segs)


def cgroup2_mounts(mountinfo_path='/proc/self/mountinfo'):
    """(mount_root, mount_point) pairs for cgroup2 mounts from /proc/self/mountinfo, defaulting to /sys/fs/cgroup."""
    mounts = []
    try:
        with open(mountinfo_path) as stream:
            text = stream.read()
    except (OSError, ValueError):
        return [('/', '/sys/fs/cgroup')]
    for line in text.splitlines():
        before, sep, after = line.partition(' - ')
        if not sep:
            continue
        aft = after.split()
        if not aft or aft[0] != 'cgroup2':
            continue
        bef = before.split()
        if len(bef) < 5:
            continue
        mroot = _unescape_mount(bef[3])
        mpoint = _unescape_mount(bef[4])
        if _safe_abs_path(mroot) and _safe_abs_path(mpoint):
            pair = (mroot.rstrip('/') or '/', mpoint.rstrip('/') or '/')
            if pair not in mounts:
                mounts.append(pair)
    return mounts or [('/', '/sys/fs/cgroup')]


def _candidate_unit_dirs(unit_rel, mounts):
    """Resolve UNIT_REL against each covering (mount_root, mount_point) candidate, in mountinfo order."""
    out = []
    for mroot, mpoint in mounts:
        if mroot == '/':
            rel = unit_rel
        elif unit_rel == mroot:
            rel = ''
        elif unit_rel.startswith(mroot + '/'):
            rel = unit_rel[len(mroot):]
        else:
            continue
        cand = (mpoint.rstrip('/') + rel) or '/'
        if cand not in out:
            out.append(cand)
    return out


def read_dir(base):
    """the raw text of each cgroup file under BASE: {name: text}. A missing or unreadable file is left out."""
    out = {}
    for name in CGROUP_FILES:
        try:
            with open(Path(base) / name) as stream:
                out[name] = stream.read(4096)
        except (OSError, ValueError):
            pass
    return out


def read_self(proc_cgroup='/proc/self/cgroup', cgroup_root=None, mountinfo_path='/proc/self/mountinfo'):
    """this process's own launch unit cgroup -> {'unit': ..., 'files': {...}}, or None.

    Uses the unified v2 (`0::`) line, anchors to the outermost enclosing `ios-linux-app-*.service` unit, tries each
    covering cgroup2 mount from /proc/self/mountinfo until one resolves the unit, and omits the raw cgroup path."""
    try:
        with open(proc_cgroup) as stream:
            text = stream.read()
    except (OSError, ValueError):
        return None
    unit_rel, unit_name = find_unit_rel(text)
    if not unit_rel:
        return None
    mounts = [('/', str(cgroup_root).rstrip('/') or '/')] if cgroup_root is not None else cgroup2_mounts(mountinfo_path)
    for base in _candidate_unit_dirs(unit_rel, mounts):
        files = read_dir(base)
        if files:
            return {'unit': unit_name, 'files': files}
    return None


def _cpus_in(text: str) -> int:
    """how many CPUs a list like 0-3,5 names"""
    ends = [part.split('-') for part in text.strip().split(',') if part]
    return sum(int(e[-1]) - int(e[0]) + 1 for e in ends)


def cpus_allowed(proc_cgroup: str = '/proc/self/cgroup', mountinfo_path: str = '/proc/self/mountinfo', phones: Path | None = None) -> tuple[float, int]:
    """(how many CPUs the phones may use, how many the machine shows). They differ in a container that was given two of 32 CPUs, by a
    limit (`cpu.max`) or by a list of them, and where somebody bound the phones. The least limit counts: of this process's group, of
    PHONES (the group they run in, frostline_config._unit_cgroup_dir), and of every group above them. Go: adapters/hostfacts/load_linux.go
    mayUse, which `frostline doctor` shows in its row "load"."""
    shown = os.cpu_count() or 1
    may = float(shown)
    with contextlib.suppress(OSError):
        may = min(may, len(os.sched_getaffinity(0)))
    if phones is not None:
        with contextlib.suppress(OSError, ValueError):
            may = min(may, _cpus_in((phones / 'cpuset.cpus.effective').read_text()) or may)
    try:
        with open(proc_cgroup) as stream:
            rel = next((x[3:].strip() for x in stream if x.startswith('0::')), '/')
    except (OSError, ValueError):
        rel = '/'
    if '..' in rel.split('/'):   # a group outside what this namespace shows
        rel = '/'
    mounts = cgroup2_mounts(mountinfo_path)
    for top in [*(_candidate_unit_dirs(rel.rstrip('/') or '/', mounts) or [mounts[0][1]]), *([phones] if phones is not None else [])]:
        here, last = Path(top), {Path(point) for _, point in mounts}
        while True:
            try:
                quota, period = (here / 'cpu.max').read_text().split()
                may = min(may, float(quota) / float(period)) if quota != 'max' and float(quota) > 0 else may
            except (OSError, ValueError, ZeroDivisionError):   # the top group has none
                pass
            if here in last or here == here.parent:
                break
            here = here.parent
    return may, shown


def _clean_token(value):
    text = str(value or '').strip()
    return text if _TOKEN_RE.fullmatch(text) else None


def _runner_killed(parent_dir):
    """True when sibling completion.json recorded a signal-killed runner (`actual_native_exit < 0`)."""
    dfd = None
    try:
        dfd = os.open(str(parent_dir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fd = os.open('completion.json', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dfd)
        with os.fdopen(fd, 'r', encoding='utf-8') as stream:
            done = json.loads(stream.read(65536))
    except (OSError, ValueError):
        return False
    finally:
        if dfd is not None:
            try:
                os.close(dfd)
            except OSError:
                pass
    code = done.get('actual_native_exit') if isinstance(done, dict) else None
    return isinstance(code, int) and not isinstance(code, bool) and code < 0


def _write_json_nofollow(out_path, payload):
    out_path = Path(out_path)
    if not out_path.name or out_path.name in ('.', '..'):
        raise OSError('invalid output filename')
    dfd = os.open(str(out_path.parent), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(out_path.name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644, dir_fd=dfd)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(json.dumps(payload, indent=2, sort_keys=True) + '\n')
    finally:
        os.close(dfd)


def write_stop_post(out_path, env=None, proc_cgroup='/proc/self/cgroup', cgroup_root=None, mountinfo_path='/proc/self/mountinfo'):
    """Capture unit cgroup counters during systemd ExecStopPost (before --collect removes the unit cgroup).

    Never stores raw cgroup paths or exception text. If the unit or runner was killed and counters cannot be read,
    records `cgroup_error = 'unit-killed-counters-unavailable'` and `note = 'unit killed, counters unavailable'`."""
    out_path = Path(out_path)
    env = os.environ if env is None else env
    service_result = _clean_token(env.get('SERVICE_RESULT'))
    exit_code = _clean_token(env.get('EXIT_CODE'))
    exit_status = _clean_token(env.get('EXIT_STATUS'))
    killed = (service_result in KILLED_RESULTS or exit_code == 'killed' or _runner_killed(out_path.parent))

    payload = {}
    if service_result:
        payload['service_result'] = service_result
    if exit_code:
        payload['exit_code'] = exit_code
    if exit_status:
        payload['exit_status'] = exit_status

    try:
        cgroup = read_self(proc_cgroup=proc_cgroup, cgroup_root=cgroup_root, mountinfo_path=mountinfo_path)
        if cgroup:
            payload['cgroup'] = cgroup
        elif killed:
            payload['cgroup_error'] = KILLED_UNAVAILABLE_ERROR
            payload['note'] = KILLED_UNAVAILABLE_NOTE
        else:
            payload['cgroup_error'] = UNAVAILABLE_ERROR
    except Exception:
        payload['cgroup_error'] = READ_ERROR
        if killed:
            payload['note'] = KILLED_UNAVAILABLE_NOTE

    _write_json_nofollow(out_path, payload)
    return payload


def counters(cgroup):
    """the numbers a reader acts on from a `cgroup` record ({'unit', 'files'}) ->
    {'memory': {'peak', 'max', 'oom_kill', 'max_hits'}, 'pids': {'peak', 'max', 'refused'}}"""
    files = (cgroup or {}).get('files') or {}
    mem_ev, pids_ev = _events(files.get('memory.events')), _events(files.get('pids.events'))
    return {'memory': {'peak': _num(files.get('memory.peak')), 'max': _num(files.get('memory.max')),
                       'oom_kill': mem_ev.get('oom_kill', 0), 'max_hits': mem_ev.get('max', 0)},
            'pids': {'peak': _num(files.get('pids.peak')), 'max': _num(files.get('pids.max')),
                     'refused': pids_ev.get('max', 0)}}


def _row(name, action, value, limit, n, source='result.json'):
    return {'name': name, 'lane': LANE, 'pid': None, 'proc': 'unit', 'value': value, 'limit': limit,
            'real': REAL, 'action': action, 'n': n, 't_us': None, 'file': source}


def rows(cgroup, source='result.json'):
    """one `frostline-limit-hit` row per bound the unit hit (a cgroup OOM kill, a refused task) or came near (75 %).
    Rows are what frostline_runs.limits_hit consumes, so run show, status and doctor need no cgroup code of their own."""
    c = counters(cgroup)
    mem, pids = c['memory'], c['pids']
    out = []
    if mem['oom_kill']:
        out.append(_row(MEMORY, 'killed', mem['peak'], mem['max'], mem['oom_kill'], source=source))
    elif mem['peak'] is not None and mem['max'] and mem['peak'] >= NEAR * mem['max']:
        out.append(_row(MEMORY, 'high-water', mem['peak'], mem['max'], 1, source=source))
    if pids['refused']:
        out.append(_row(PIDS, 'refused', pids['peak'], pids['max'], pids['refused'], source=source))
    elif pids['peak'] is not None and pids['max'] and pids['peak'] >= NEAR * pids['max']:
        out.append(_row(PIDS, 'high-water', pids['peak'], pids['max'], 1, source=source))
    return out


def line(row):
    """one row in the one line format every component writes (frostline_runs.LIMIT_MARK), greppable and parseable."""
    def part(key, value):
        return '' if value is None else ' %s=%s' % (key, value)
    return ('frostline-limit-hit name=%s lane=%s proc=%s%s%s%s action=%s n=%s%s'
            % (row['name'], row['lane'], row['proc'], part('pid', row.get('pid')), part('value', row.get('value')),
               part('limit', row.get('limit')), row['action'], row['n'], part('real', row.get('real'))))


def lines(cgroup):
    return [line(row) for row in rows(cgroup)]


def main(argv=None):
    ap = argparse.ArgumentParser(prog='frostline-cgroup', description=__doc__.splitlines()[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument('--dir', type=Path, help='a cgroup directory (e.g. /sys/fs/cgroup/<unit>)')
    src.add_argument('--self', action='store_true', help="this process's own launch unit cgroup")
    src.add_argument('--record', type=Path, help='a run record (result.json or unit-cgroup.json) to read the cgroup block from')
    src.add_argument('--stop-post', type=Path, help='ExecStopPost: capture this unit cgroup into PATH')
    ap.add_argument('--lines', action='store_true', help='print the frostline-limit-hit lines, not the JSON')
    args = ap.parse_args(argv)
    if args.stop_post is not None:
        try:
            write_stop_post(args.stop_post)
        except OSError:
            return 1
        return 0
    if args.record:
        try:
            rec = json.loads(args.record.read_text())
            cgroup = rec.get('cgroup') if isinstance(rec, dict) else None
        except (OSError, ValueError):
            cgroup = None
    elif args.self:
        cgroup = read_self()
    else:
        files = read_dir(args.dir)
        unit = sanitize_unit_name(args.dir.name)
        cgroup = ({'unit': unit, 'files': files} if unit.startswith(UNIT_PREFIX) and unit.endswith(UNIT_SUFFIX)
                  else {'files': files}) if files else None
    if args.lines:
        for text in lines(cgroup):
            print(text)
        return 0
    print(json.dumps({'cgroup': cgroup, 'counters': counters(cgroup)}, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
