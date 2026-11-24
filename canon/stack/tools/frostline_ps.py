"""`frostline ps` and `frostline down --all --wait` (tooling lane, TOOLING-GAP-AUDIT row 7).

Why: agents ran `pgrep` for mldr/darlingserver 446 times and killed them by hand 134 times; `down` was the most-invoked
verb, and it has reported success with survivors left. `ps` says what is up, whose it is and how old, and what is left
over from sessions that are gone. `down --all --wait` stops the caller's own devices, checks that no process of theirs
is left, and prints what it found. Nothing here kills a process: stopping is `down`'s job (PID-scoped), leftovers are
reported with the command that cleans them."""
import os
import re
import time

DEVICE_COMMS = ('mldr', 'darlingserver')
PREFIX_RX = re.compile(r'(/[^\s\0]*?/dn-[0-9a-f]{6,}/p)(?:/|\s|\0|$)')


def _boot_time():
    try:
        with open('/proc/stat') as f:
            for line in f:
                if line.startswith('btime '):
                    return float(line.split()[1])
    except OSError:
        pass
    return None


def scan(uid=None, proc='/proc', now=None, *, deadline: float | None = None):
    """the device processes of this user: every process whose command line names a device prefix (.../dn-XXXX/p) or whose
    name is mldr / darlingserver. -> [{pid, comm, prefix, age_s}]. Only processes of `uid` (default: this user): on a box
    with other accounts, uid numbers of system daemons are never matched by name."""
    uid = os.geteuid() if uid is None else uid
    now = now or time.time()
    boot, hz = _boot_time(), os.sysconf('SC_CLK_TCK') if hasattr(os, 'sysconf') else 100
    seen = {}   # pid -> (comm, prefix from its own command line or cwd, ppid, age)
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        if deadline is not None:
            raise
        return []
    for p in pids:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError('process inspection deadline exceeded')
        d = os.path.join(proc, p)
        try:
            if os.stat(d).st_uid != uid:
                continue
            with open(os.path.join(d, 'cmdline'), 'rb') as f:
                cmd = f.read(8192).decode('utf-8', 'replace')
            with open(os.path.join(d, 'stat'), 'rb') as f:
                stat = f.read().decode('utf-8', 'replace')
        except OSError:
            continue
        comm = stat[stat.find('(') + 1:stat.rfind(')')]
        m = PREFIX_RX.search(cmd)
        if not m:
            try:
                m = PREFIX_RX.search(os.readlink(os.path.join(d, 'cwd')))
            except OSError:
                m = None
        age, ppid = None, 0
        try:
            rest = stat[stat.rfind(')') + 2:].split()
            ppid = int(rest[1])
            age = round(now - (boot + float(rest[19]) / hz), 1) if boot else None
        except (IndexError, ValueError):
            pass
        seen[int(p)] = (comm, m.group(1) if m else None, ppid, age)

    def inherited(pid):
        """a helper started inside a device has no device path of its own (MEASURED on lab-clean1: 6 of 10 mldr processes of a
        live session): it belongs to the device of its nearest ancestor that names one"""
        for _ in range(32):
            row = seen.get(pid)
            if row is None:
                return None
            if row[1]:
                return row[1]
            pid = row[2]
        return None
    out = []
    for pid, (comm, prefix, ppid, age) in seen.items():
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError('process inspection deadline exceeded')
        prefix = prefix or inherited(ppid)
        if prefix or comm in DEVICE_COMMS:
            out.append({'pid': pid, 'comm': comm, 'prefix': prefix, 'age_s': age})
    return out


def table(sessions, procs, me=None, now=None):
    """sessions: [{device, owner, session, app, state, prefix, t_up, bound_end, supervisor_pid, internal}] (live ones).
    -> {'devices': [...], 'leftover': [...]}: each live device with its age, time left and process count; processes whose
    prefix belongs to no live session, grouped by prefix."""
    now = now or time.time()
    by_prefix = {}
    for p in procs:
        by_prefix.setdefault(p.get('prefix'), []).append(p)
    live_prefixes = {s.get('prefix') for s in sessions if s.get('prefix')}
    devices = []
    for s in sessions:
        ps = by_prefix.get(s.get('prefix'), []) if s.get('prefix') else []
        row = {'device': s.get('device'), 'owner': s.get('owner'), 'session': s.get('session'), 'app': s.get('app'),
               'state': s.get('state'),
               'age_s': round(now - s['t_up'], 1) if s.get('t_up') else None,
               'remaining_s': round(s['bound_end'] - now, 1) if s.get('bound_end') else None,
               'processes': len(ps), 'supervisor_pid': s.get('supervisor_pid')}
        if s.get('internal'):
            row['internal'] = True
        if me is not None:
            row['mine'] = s.get('owner') == me
        devices.append(row)
    leftover = []
    for prefix, ps in sorted(by_prefix.items(), key=lambda kv: str(kv[0])):
        if prefix in live_prefixes:
            continue
        ages = [p['age_s'] for p in ps if p.get('age_s') is not None]
        names = {}
        for p in ps:
            names[p['comm']] = names.get(p['comm'], 0) + 1
        leftover.append({'prefix': prefix, 'pids': sorted(p['pid'] for p in ps)[:40], 'count': len(ps), 'names': names,
                         'oldest_s': max(ages) if ages else None})
    return {'devices': devices, 'leftover': leftover}


def leftover_next(leftover):
    if not leftover:
        return None
    return ('these processes belong to no live session. Usually they end within a minute of `down`; if they stay: '
            'frostline doctor   (it names them), and kill by exact PID as the service user: kill %s'
            % ' '.join(str(p) for l in leftover for p in l['pids'][:6]))


def wait_gone(prefixes, scan_fn, live_fn, timeout=60.0, period=0.25, clock=time.time, sleep=time.sleep):
    """until no process names one of `prefixes` and live_fn() (device names still live) is empty, or timeout.
    -> (ok, waited_s, left processes, still-live devices)"""
    t0 = clock()
    while True:
        left = [p for p in scan_fn() if p.get('prefix') in prefixes]
        live = live_fn()
        waited = clock() - t0
        if not left and not live:
            return True, round(waited, 2), [], []
        if waited >= timeout:
            return False, round(waited, 2), left, live
        sleep(period)
