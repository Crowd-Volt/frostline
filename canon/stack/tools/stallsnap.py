#!/usr/bin/env python3
"""canon4.7 H09 stall snapshot: stallsnap.py PREFIX RUN DEADLINE_S RUNSH_PID   (run as root via sudo -n; read-only on
every process except one request file for darlingserver).

Triggers (each snapshot goes to RUN/stallsnap/<n>-<trigger>/):
  * RUN/stallsnap.req appears: the frostline CLI writes it on the first injector-plan or text-command timeout, and
    `frostline snapshot` writes it on request (its JSON names the trigger);
  * no first UI frame 90 s after launch start (RUN/run/timeline.jsonl first-ui-frame vs phases.jsonl launch-start);
  * the app of a relaunched generation is not there 35 s after its request was taken (P70 kills such a generation
    at 45 s and retries it once).
Capture: for the app, DisplayHost, every other mldr image of this prefix and darlingserver: per thread comm, state,
wchan, syscall line and kernel stack; app and DisplayHost maps; then darlingserver's own microthread list (D39: the
request file PREFIX/private/var/run/frostline-dserver-snapshot.req, answered on its stderr = the run's server.log).
Caps: 3 automatic + 3 requested snapshots, 400 threads per process, 4 MB per maps copy, 1 s poll; exits at the
deadline or when the run's run.sh (RUNSH_PID) is gone.
"""
import json, os, re, sys, time
from pathlib import Path

PREFIX, RUN = sys.argv[1], Path(sys.argv[2])
DEADLINE = time.time() + float(sys.argv[3])
RUNSH = int(sys.argv[4])
OUT = RUN / 'stallsnap'
REQ = RUN / 'stallsnap.req'
AUTO_CAP, REQ_CAP = 3, 3


def rd(p, limit=None):
    try:
        with open(p, 'rb') as f:
            return f.read(limit).decode(errors='replace') if limit else f.read().decode(errors='replace')
    except OSError:
        return None


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def run_processes():
    """(pid, role): darlingserver (its argv names PREFIX), the app and DisplayHost stage two (PREFIX/frames/client-pid.txt,
    provider-stage-pid.txt; mldr images carry their Darwin argv, not the prefix) and DisplayHost's mldr children (daemons)."""
    out = []
    def pidfile(name):
        try:
            return int((Path(PREFIX) / 'frames' / name).read_text().strip())
        except (OSError, ValueError):
            return None
    app, stage = pidfile('client-pid.txt'), pidfile('provider-stage-pid.txt')
    for p in os.listdir('/proc'):
        if not p.isdigit():
            continue
        pid = int(p)
        raw = rd('/proc/%s/cmdline' % p) or ''
        argv = raw.split('\0')
        comm = (rd('/proc/%s/comm' % p) or '').strip()
        if comm == 'darlingserver' and PREFIX in raw:
            out.append((pid, 'darlingserver'))
        elif pid == app:
            out.append((pid, 'app'))
        elif pid == stage:
            out.append((pid, 'displayhost'))
        elif stage and comm == 'mldr':
            ppid = None
            for line in (rd('/proc/%s/status' % p) or '').splitlines():
                if line.startswith('PPid:'):
                    ppid = int(line.split()[1])
            if ppid == stage:
                out.append((pid, 'daemon:' + os.path.basename(argv[0]) if argv and argv[0] else 'daemon'))
    return sorted(out)


def snap_threads(pid):
    rows = []
    try:
        tids = sorted(os.listdir('/proc/%d/task' % pid), key=int)
    except OSError:
        return {'gone': True}
    for t in tids[:400]:
        b = '/proc/%d/task/%s/' % (pid, t)
        st = rd(b + 'stat') or ''
        f = st[st.rfind(')') + 2:].split() if ')' in st else []
        rows.append({'tid': int(t), 'comm': (rd(b + 'comm') or '').strip(), 'state': f[0] if f else '?',
                     'utime': int(f[11]) if len(f) > 12 else None, 'stime': int(f[12]) if len(f) > 12 else None,
                     'wchan': (rd(b + 'wchan') or '').strip(), 'syscall': (rd(b + 'syscall') or '').strip()[:120],
                     'kstack': [l.split(' ', 1)[-1] for l in (rd(b + 'stack') or '').splitlines()[:12]]})
    states = {}
    for r in rows:
        states[r['state']] = states.get(r['state'], 0) + 1
    return {'threads': len(tids), 'states': states, 'rows': rows}


def dserver_request():
    d = Path(PREFIX) / 'private/var/run'
    try:
        st = os.stat(PREFIX)
        if not d.is_dir():
            return 'server request directory not ready'
        if d.stat().st_uid != st.st_uid:
            return 'server request directory owner differs'
        req = d / 'frostline-dserver-snapshot.req'
        req.write_text('%f\n' % time.time())
        os.chown(req, st.st_uid, st.st_gid)
    except OSError as e:
        return 'request failed: %s' % e
    for _ in range(30):
        if not req.exists():
            return 'answered'
        time.sleep(0.1)
    return 'not answered in 3 s'


def capture(n, trigger, detail):
    d = OUT / ('%d-%s' % (n, trigger))
    d.mkdir(parents=True, exist_ok=True)
    rec = {'n': n, 'trigger': trigger, 'detail': detail, 'wall': time.time(), 'mono': time.monotonic(), 'processes': []}
    for pid, role in run_processes():
        t = snap_threads(pid)
        rec['processes'].append({'pid': pid, 'role': role, 'threads': t.get('threads'), 'states': t.get('states')})
        (d / ('threads-%s-%d.json' % (role.replace(':', '_'), pid))).write_text(json.dumps(t, indent=0) + '\n')
        if role in ('app', 'displayhost'):
            m = rd('/proc/%d/maps' % pid, 4 << 20)
            if m:
                (d / ('maps-%s-%d.txt' % (role, pid))).write_text(m)
    rec['darlingserver_microthreads'] = dserver_request()
    rec['done_wall'] = time.time()
    (d / 'summary.json').write_text(json.dumps(rec, indent=1) + '\n')
    (d / 'done').write_text('')
    print(json.dumps({'snapshot': str(d), 'trigger': trigger}), flush=True)


def first_ui_missing():
    try:
        ls = None
        for line in open(RUN / 'run/phases.jsonl'):
            r = json.loads(line)
            if r.get('phase') == 'launch-start':
                ls = r.get('t')
        if ls is None or time.time() - ls < 90:
            return False
        return 'first-ui-frame' not in (RUN / 'run/timeline.jsonl').read_text(errors='replace')
    except (OSError, ValueError):
        return False


def app_run_dir():
    """The app's launch directory (demoapp-launch/r/<id>/, where P70 keeps the relaunch .req/.taken files): the parent
    of the monitor's stderr-open path."""
    try:
        for line in open(RUN / 'run/timeline.jsonl'):
            if '"stderr-open"' in line:
                return Path(json.loads(line)['path']).parent
    except (OSError, ValueError, KeyError):
        pass
    return None


def relaunch_without_app():
    newest = None
    d = app_run_dir()
    if d is None:
        return None
    for p in d.glob('frostline-relaunch-*.taken'):
        if newest is None or p.stat().st_mtime > newest.stat().st_mtime:
            newest = p
    if newest is None or time.time() - newest.stat().st_mtime < 35:
        return None
    if any(role == 'app' for _, role in run_processes()):
        return None
    return newest.name


def main():
    auto = req = n = 0
    seen_first_ui_check = False
    seen_relaunch = set()
    while time.time() < DEADLINE and alive(RUNSH):
        if REQ.exists() and req < REQ_CAP:
            try:
                body = json.loads(REQ.read_text() or '{}')
            except ValueError:
                body = {}
            try:
                REQ.unlink()
            except OSError:
                pass
            req += 1; n += 1
            capture(n, re.sub(r'[^a-z0-9-]', '', str(body.get('trigger', 'request'))) or 'request', body)
        if auto < AUTO_CAP:
            if not seen_first_ui_check and first_ui_missing():
                seen_first_ui_check = True; auto += 1; n += 1
                capture(n, 'no-first-ui-90s', {})
            name = relaunch_without_app()
            if name and name not in seen_relaunch:
                seen_relaunch.add(name); auto += 1; n += 1
                capture(n, 'relaunch-no-app-35s', {'request': name})
        time.sleep(1.0)


if __name__ == '__main__':
    main()
