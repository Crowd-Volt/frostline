"""What a run was and what it wrote (tooling lane, TOOLING-GAP-AUDIT row 1).

  frostline run show [last|NAME] --json     one object: kit, route, app, how it started, boot stages, cache state, screen
                                            scale, time scale, renderer line, how it ended, the logs it kept
  frostline run list [--limit N]            the runs on this box, newest first
  frostline logs --run last|NAME [--native|--app-stdout|--service S] [--grep RE] [--tail N]

Why: in 7 days agents found the newest run directory by hand 651 times, parsed result.json 460 times, scraped stderr.log
1,997 times and read run records with sudo 1,039 times. The CLI already runs as the service user, so it reads the record
and prints it: the caller needs no sudo and no path.

Everything printed from a log goes through the report's scrubber (frostline_report.scrub_bytes): known secret values,
token shapes, key=value secrets and the text of secure fields (frostline-text-cmd after=...) are replaced before a line
leaves this process. Nothing here writes into a run record."""
import json
import os
import re
import signal
import time
from pathlib import Path

INTERNAL = ('prewarm-', 'bgcache-', 'prewarm-order-', 'lsprep-', 'cache-')   # the kit's own launches, not the caller's
TAIL_DEFAULT = 200
TAIL_BYTES = 8 << 20
LINE_MAX = 2000
SCRUB_MAX = 65536   # a line is scrubbed whole (up to this) and cut to LINE_MAX after: a secret across the cut never shows its start
REDACTED = '<redacted>'
PEM_BEGIN = re.compile(r'-----BEGIN(?:[A-Z0-9 _-]+)?PRIVATE KEY-----')
PEM_END = re.compile(r'-----END(?:[A-Z0-9 _-]+)?PRIVATE KEY-----')
PEM_BODY = re.compile(r'^\s*(?:[A-Za-z0-9+/=]{16,}|Proc-Type:.*|DEK-Info:.*)?\s*$')   # what stands between the two lines
SERVICE_NAME = re.compile(r'[A-Za-z0-9_.+-]{1,120}')
RENDERER_RX = re.compile(rb'(?i)^[^\n]*(?:lavapipe|llvmpipe|vulkan (?:device|driver)|physical device|indium[^\n]{0,40}device)[^\n]*$', re.M)


def _json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def _iso(t):
    try:
        return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(float(t)))
    except (TypeError, ValueError):
        return None


def is_internal(name):
    return name.startswith(INTERNAL)


def list_runs(runs_dir, limit=20, internal=False, owner=None, read_owner=None):
    """the run records under RUNS, newest first: [{run, path, started, internal}]"""
    out = []
    try:
        dirs = [d for d in Path(runs_dir).iterdir() if d.is_dir() and not d.name.startswith('.')]
    except OSError:
        dirs = []
    for d in dirs:
        if is_internal(d.name) and not internal:
            continue
        if owner is not None and read_owner is not None and read_owner(d) != owner:
            continue
        try:
            out.append((d.stat().st_mtime, d))
        except OSError:
            continue
    out.sort(key=lambda x: x[0], reverse=True)
    return [{'run': d.name, 'path': str(d), 'changed': _iso(t), **({'internal': True} if is_internal(d.name) else {})}
            for t, d in out[:limit]]


def resolve(name, runs_dir, session=None, owner=None, read_owner=None):
    """the run directory NAME means: 'last' (or nothing) = this device's last session, else the newest record that is not
    one of the kit's own launches; a run name; or a path under RUNS. -> (Path or None, how)"""
    runs_dir = Path(runs_dir)
    if name in (None, '', 'last'):
        if session and session.get('run') and Path(session['run']).is_dir() and not is_internal(Path(session['run']).name) and \
                (owner is None or read_owner is None or read_owner(Path(session['run'])) == owner):   # never the kit's own launch
            return Path(session['run']), 'this device\'s last session'
        rows = list_runs(runs_dir, 1, owner=owner, read_owner=read_owner)
        return (Path(rows[0]['path']), 'the newest run record') if rows else (None, 'no run records yet')
    p = Path(name)
    if not p.is_absolute():
        p = runs_dir / name
    try:
        ok = p.is_dir() and p.resolve().parent == runs_dir.resolve()
    except OSError:
        ok = False
    return (p, 'named') if ok else (None, 'no run named %s' % name)


def session_of(run_dir, candidates=()):
    """the session record of RUN: a session file that still names it, else its own copy (RUN/session.json)"""
    want = str(run_dir).rstrip('/')
    for c in candidates:   # a session file that still names this run is the freshest record
        s = _json(c)
        if isinstance(s, dict) and str(s.get('run') or '').rstrip('/') == want:
            return s, 'session file'
    s = _json(Path(run_dir) / 'session.json')
    if isinstance(s, dict) and s.get('run'):
        return s, 'run record'
    return None, None


def mirror_session(s):
    """keep the session record in its run (RUN/session.json), so `run show NAME` answers after the next `up` replaced
    the single session file. Advisory: never raises."""
    try:
        run = Path(s['run'])
        if not run.is_dir():
            return
        tmp = run / ('.session.%d' % os.getpid())
        keep = {k: v for k, v in s.items() if k != 'secrets'}
        if isinstance(s.get('secrets'), dict):   # names only: never the secrets file path or anything from it
            keep['secrets'] = {k: v for k, v in s['secrets'].items() if k != 'file'}
        tmp.write_text(json.dumps(keep, indent=1) + '\n')
        os.replace(tmp, run / 'session.json')
    except (OSError, KeyError, TypeError, ValueError):
        pass


def _first_call(run_dir):
    try:
        with open(Path(run_dir) / 'agent-calls.jsonl', 'rb') as f:
            return json.loads(f.readline().decode('utf-8', 'replace'))
    except (OSError, ValueError):
        return None


def _calls(run_dir, last=5):
    """how many CLI calls the run saw, how many failed, and the last few (verb, ok, error): never their arguments' text"""
    n = bad = 0
    tail = []
    try:
        with open(Path(run_dir) / 'agent-calls.jsonl', 'rb') as f:
            for raw in f:
                try:
                    row = json.loads(raw.decode('utf-8', 'replace'))
                except ValueError:
                    continue
                n += 1
                res = row.get('result') if isinstance(row.get('result'), dict) else {}
                ok = res.get('ok', True)
                bad += 0 if ok else 1
                argv = row.get('argv') or []
                tail.append({'t': _iso(row.get('t')), 'verb': argv[0] if argv else None, 'ok': bool(ok),
                             **({'error': res.get('error')} if not ok else {})})
                tail = tail[-last:]
    except OSError:
        return None
    return {'count': n, 'failed': bad, 'last': tail}


# launch options whose value is text the caller typed for the app: never shown. (--secret-arg / --secret-env / --secrets
# carry a name or a path, the values come from a file or stdin.)
ARGV_HIDDEN = ('--app-arg',)
HIDDEN = '<hidden>'


def safe_argv(argv, scrub=None):
    """the `up` line of a run for `run show`: the value of every --app-arg replaced by <hidden> (both `--app-arg V` and
    `--app-arg=V`), and every other word passed through the log scrubber (token shapes, key=value secrets, known values)"""
    if not isinstance(argv, list):
        return None
    out, hide = [], False
    for x in argv:
        x = str(x)
        if hide:
            out.append(HIDDEN)
            hide = False
            continue
        opt = x.split('=', 1)[0]
        if opt in ARGV_HIDDEN:
            hide = '=' not in x
            out.append(opt if hide else opt + '=' + HIDDEN)
            continue
        if scrub:
            try:
                x = scrub(x.encode('utf-8', 'replace')).decode('utf-8', 'replace')
            except Exception:   # noqa: BLE001 - a scrubber that cannot read a word must not print it
                x = HIDDEN
        out.append(x)
    return out


def safe_variant(variant):
    """the variant of a run for `run show`: an --app-arg travels to the runner as an `arg.<hex of the value>` token of the
    variant, so those tokens are shown as arg.<hidden> (canon's audit of #695: the hex of a typed value is the value)"""
    if not variant:
        return None
    return '+'.join('arg.' + HIDDEN if t.startswith('arg.') else t for t in str(variant).split('+'))


def _text(value, scrub=None):
    """free text from a run file (an exception text of the launcher), through the scrubber"""
    b = str(value).encode('utf-8', 'replace')[:SCRUB_MAX]
    return (scrub(b) if scrub else b)[:LINE_MAX].decode('utf-8', 'replace')


def _renderer(app_run, scrub=None):
    """the renderer device line of a run with a Metal layer (GPU or lavapipe), from the head of the app's stderr, scrubbed
    like every other log line"""
    try:
        with open(Path(app_run) / 'stderr.log', 'rb') as f:
            head = f.read(2 << 20)
    except (OSError, TypeError):
        return None
    m = RENDERER_RX.search(head)
    if not m:
        return None
    line = m.group(0)[:SCRUB_MAX]
    if scrub:
        line = scrub(line)   # scrubbed whole, cut after
    return line.decode('utf-8', 'replace').strip()[:300]


def _log_files(run_dir, app_run, frames):
    out = {}
    for key, p in (('native', app_run and Path(app_run) / 'stderr.log'), ('app-stdout', app_run and Path(app_run) / 'stdout.log'),
                   ('js', frames and Path(frames) / 'frostline-js-console.log'), ('launcher', Path(run_dir) / 'run-sh.log')):
        try:
            if p and p.is_file():
                out[key] = {'bytes': p.stat().st_size}
        except OSError:
            pass
    sv = services(run_dir, frames)
    if sv:
        out['services'] = sorted(sv)
    return out


def server_death(app_run):
    """tooling lane r6 (lab 3 v141): the runner's record of a darlingserver that died under the app (RUN/result.json key
    `server_death`), or None: no record, the server lived, or it went down in a `frostline down` (teardown)."""
    d = (_json(Path(app_run) / 'result.json') or {}).get('server_death') if app_run else None
    return d if isinstance(d, dict) and not d.get('teardown') else None


def server_death_line(d):
    """one line for a person: darlingserver died (SIGKILL) 6.3 s into generation 1"""
    how = d.get('exit_signal') or ('exit status %s' % d.get('exit_status') if d.get('exit_status') is not None else 'no status')
    t = d.get('t_run_s')
    return 'darlingserver died (%s)%s%s' % (how, ' %.1f s' % t if isinstance(t, (int, float)) else '',
                                           ' into generation %s' % d['generation'] if d.get('generation') is not None else '')


REAL_CHILD_EXIT = re.compile(rb'^linux-display real-child pid=(\d+) waited=(\d+) status=([0-9a-f]+)$', re.M)
# dj-field B14: DisplayHost's provider image ended by a SIGKILL nobody outside sent (killed=0) = its own render watchdog
# (display.c FIRST_FRAME_KERNEL_WATCHDOG); display.c logs the budget it armed when host pressure moved it.
# lab 3 device A/B (2026-11-23): the line carries more fields after killed= (mono_us=...), so the anchor allows them
STAGE_IMAGE_EXIT = re.compile(rb'^linux-display bootstrap-stage image pid=(\d+) waited=(-?\d+) status=([0-9a-f]+) killed=(\d+)(?: [^\n]*)?$', re.M)
WATCHDOG_BUDGET = re.compile(rb'^linux-display render-watchdog budget=(\d+)s base=(\d+)s stall=(\d+)%$', re.M)
WATCHDOG_BASE_S = 25


def watchdog_kill(raw: bytes) -> dict | None:
    """the render watchdog's kill in this stderr tail, or None: {budget_s, stall_pct} from the last budget line before the kill
    (no line = the calm 25 s budget). Only a provider image that died by SIGKILL its launcher did not send counts."""
    for m in reversed(list(STAGE_IMAGE_EXIT.finditer(raw or b''))):
        status = int(m[3], 16)
        if m[1] != m[2] or m[4] != b'0' or not os.WIFSIGNALED(status) or os.WTERMSIG(status) != signal.SIGKILL:
            continue
        budgets = list(WATCHDOG_BUDGET.finditer(raw, 0, m.start()))
        last = budgets[-1] if budgets else None
        return {'budget_s': int(last[1]) if last else WATCHDOG_BASE_S, 'stall_pct': int(last[3]) if last else None,
                'pid': int(m[1])}
    return None


def watchdog_text(k: dict) -> str:
    """one line for a person: who killed it and why"""
    stall = f" (host stall {k['stall_pct']}% when it was armed)" if k.get('stall_pct') is not None else ''
    return (f"Frostline's render watchdog killed the device's DisplayHost, not your app: no frame finished within its "
            f"{k['budget_s']} s budget{stall}. The host was too busy (or a render hung)")


def take_end_for_dead_app(cur: dict) -> dict | None:
    """dj-field B14: a recorder's end check for a session that is up while its app is gone (a crash, our render watchdog)"""
    gone = app_gone(cur)
    if not gone:
        return None
    return {'state': 'app-exited', 'reason': gone['what'], 'ended_unix': time.time(),
            **({'killed_by': gone['killed_by']} if gone.get('killed_by') else {})}


WATCHDOG_NEXT = ('frostline ps   (fewer devices, takes or builds at once on this host), then frostline relaunch; '
                 'frostline doctor --last shows the evidence')


def launch_unit(s):
    """the systemd unit this session's launch runs in (installed kits: run/launch.stdout's controller row, host-owned), or None"""
    try:
        text = (Path(s['run']) / 'run' / 'launch.stdout').read_text(errors='replace')
    except (OSError, KeyError, TypeError):
        return None
    units = re.findall(r'"unit": "([A-Za-z0-9_.@:-]+)"', text)
    return units[-1] if units else None


def below_session(s, pid):
    """lab 3 v163: whether the kernel places PID inside this session's launch. frames/client-pid.txt is device-written, so the
    metrics read for "the app" must not be another process's. An installed kit's launch runs in its own systemd unit: PID's
    cgroup must be that unit's (the device cannot move a process into it; its writes are confined). Otherwise PID must be below
    the session's runner (s['runsh_pid'], a process the CLI started). Without a unit or runner PID, membership is unknown."""
    unit = launch_unit(s) if s.get('run') else None
    if unit:
        try:
            cgroups = Path('/proc/%d/cgroup' % pid).read_text()
        except OSError:
            return False
        return any(line.rsplit('/', 1)[-1] == unit + '.service' for line in cgroups.splitlines())
    root = s.get('runsh_pid')
    if not root:
        return False
    cur = pid
    for _ in range(32):
        try:
            cur = int(Path('/proc/%d/stat' % cur).read_text().rsplit(')', 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return False
        if cur == root:
            return True
        if cur <= 1:
            return False
    return False


def dead_app_pid(s):
    if not s.get('frames'):
        return None
    try:
        pid = int((Path(s['frames']) / 'client-pid.txt').read_text())
    except (OSError, ValueError):
        return None
    if pid <= 1:
        return None
    try:
        state = Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[-1].split()[:1]
    except FileNotFoundError:
        exit_ = s.get('app_exit') or {}
        return pid if exit_.get('pid') == pid and exit_.get('verified') is True else None
    except OSError:
        return None
    return pid if state in (['Z'], ['X']) and below_session(s, pid) else None


def app_exit(s, pid, scrub=None):
    """Read bounded evidence for this PID. Only the waitpid receipt gives an exit status."""
    exit_ = dict(s.get('app_exit') or {})
    if exit_.get('pid') != pid:
        exit_ = {'pid': pid, 'observed_at': _iso(time.time())}
    known = 'exit_status' in exit_ or 'exit_signal' in exit_
    if not s.get('app_run') or (known and 'killed_by' in exit_):
        return exit_
    try:
        with (Path(s['app_run']) / 'stderr.log').open('rb') as log:
            log.seek(max(0, os.fstat(log.fileno()).st_size - (128 << 10)))
            raw = log.read(128 << 10)
    except OSError:
        return exit_
    k = watchdog_kill(raw)
    if k:
        exit_.update(killed_by='render-watchdog', watchdog=k)
    elif STAGE_IMAGE_EXIT.search(raw):   # the provider image's end is logged: not the watchdog. No line yet = ask again later
        exit_['killed_by'] = None
    for receipt in [] if known else reversed(list(REAL_CHILD_EXIT.finditer(raw))):
        if receipt[1] != str(pid).encode() or receipt[1] != receipt[2]:
            continue
        status = int(receipt[3], 16)
        if os.WIFSIGNALED(status):
            number = os.WTERMSIG(status)
            try:
                exit_['exit_signal'] = signal.Signals(number).name
            except ValueError:
                exit_['exit_signal'] = 'signal %d' % number
        elif os.WIFEXITED(status):
            exit_['exit_status'] = os.WEXITSTATUS(status)
        break
    if scrub:
        lines = scrub(raw).decode('utf-8', 'replace').splitlines()
        exit_['log_tail'] = [line[:300] for line in lines if line.strip()][-4:]
    return exit_


def app_gone(s, alive=None, scrub=None):
    """DOGFOOD-3 F4: the one answer to "is this session's app gone, and why", for status, run show and doctor. None while
    the app runs, was never up, is being relaunched or went down with its session. Else {why, what, next}:
    why server-died (the runner's server_death record) or app-exited (the session is ready, its app process is not there)."""
    s = s or {}
    death = server_death(s.get('app_run'))
    if death:
        return {'why': 'server-died', 'what': server_death_line(death),
                'next': 'frostline run show   (what died and its last lines); frostline down   (then up again)'}
    if s.get('state') == 'ended' and s.get('reason') == 'app exited' and s.get('app_exit'):
        exit_ = s['app_exit']
        pid = exit_['pid']
    elif s.get('state') == 'ready' and alive is not False and (pid := dead_app_pid(s)) is not None:
        exit_ = app_exit(s, pid, scrub)
    else:
        return None
    how = exit_.get('exit_signal')
    if 'exit_status' in exit_:
        how = 'exit status %d' % exit_['exit_status']
    detail = ' (%s)' % how if how else ''
    if exit_.get('killed_by') == 'render-watchdog':
        return {'why': 'app-exited', 'killed_by': 'render-watchdog', 'pid': pid, 'app_exit': exit_,
                'what': f"the app (pid {pid}) exited while the session stayed up{detail}: {watchdog_text(exit_['watchdog'])}",
                'next': WATCHDOG_NEXT}
    return {'why': 'app-exited', 'pid': pid, 'what': 'the app (pid %d) exited while the session stayed up%s' % (pid, detail),
            'app_exit': exit_,
            'next': 'frostline doctor --last   (why it exited; frostline logs --native --tail 40 shows its last lines), '
                    'then frostline relaunch'}


def show(run_dir, session, how, kit, route, cli, device=None, alive=None, now=None, scrub=None):
    """one object for `frostline run show`. scrub = the log scrubber (bytes -> bytes) for the free-text fields: the launch
    line, the renderer line, the cache reason and the end cause"""
    run_dir = Path(run_dir)
    now = now or time.time()
    s = session or {}
    first = _first_call(run_dir) or {}
    res0 = first.get('result') if isinstance(first.get('result'), dict) else {}
    app_run = s.get('app_run')
    result = _json(Path(app_run) / 'result.json') if app_run else None
    result = result if isinstance(result, dict) else {}
    app = s.get('app') or res0.get('app') or {}
    src = os.path.basename(str(app.get('source') or '').rstrip('/'))
    state = s.get('state')
    if state not in (None, 'ended', 'failed') and alive is False:
        state = 'orphaned'
    limits = run_limits(run_dir, app_run, s.get('frames'))
    out = {'ok': True,
           # tooling lane (CENSUS-fixed-limits, "make them loud"): a bound of ours that this run hit comes before everything else
           **({'limits_hit': limits, 'limits_note': '; '.join(limit_text(e) for e in limits if e['hit'])[:1200] or None} if limits else {}),
           'run': run_dir.name, 'path': str(run_dir), 'found_by': how, 'device': device,
           'state': state or 'unknown',
           'kit': kit, 'route': route, 'cli': cli,
           'app': {'name': src[:-4] if src.endswith('.app') else None, 'display': app.get('display'),
                   'bundle_id': app.get('bundle_id'), 'version': app.get('version')} if app else None,
           'launch': {'argv': safe_argv(first.get('argv'), scrub), 'variant': safe_variant(s.get('variant')),
                      'minutes': round(s['app_seconds'] / 60.0, 1) if s.get('app_seconds') else None,
                      'time_scale': int(((s.get('time_scale') or {}).get('n')) or 1) if s else None,
                      'ready_by': s.get('ready_by')},
           'times': {'started': _iso(s.get('t_up') or first.get('t')), 'ready': _iso(s.get('ready_at')), 'ended': _iso(s.get('ended')),
                     'up_s': round(s['ready_at'] - s['t_up'], 1) if s.get('ready_at') and s.get('t_up') else res0.get('up_s'),
                     'lived_s': round((s.get('ended') or now) - s['t_up'], 1) if s.get('t_up') else None,
                     'remaining_s': round(s['bound_end'] - now, 1) if s.get('bound_end') and state == 'ready' else None},
           'boot': s.get('boot') or _json(run_dir / 'boot.json') or res0.get('boot'),
           'end': None, 'runtime': None, 'calls': _calls(run_dir), 'logs': _log_files(run_dir, app_run, s.get('frames'))}
    if state in ('ended', 'failed', 'orphaned'):
        # the reason of a failed launch quotes the launcher's last lines (failure_detail): free text, so through the scrubber
        out['end'] = {'cause': (_text(s['reason'], scrub)[:600] if s.get('reason') else None)
                      or ('the supervisor is gone (crashed or killed)' if state == 'orphaned' else None),
                      'launcher_exit': s.get('runsh_exit'), 'leftover': s.get('leftover'), 'reaped': s.get('reaped')}
    if result:
        dc = result.get('dyld_cache') or {}
        vc = result.get('view_cache') or {}
        sc = result.get('screen_scale') or {}
        dp = result.get('device_profile') or {}
        ts = result.get('time_scale')
        out['runtime'] = {
            'shared_cache': {'state': dc.get('state'), **({'reason': _text(dc['reason'], scrub)[:200]} if dc.get('reason') else {})} if dc else None,
            'resource_view': vc.get('state'),
            'screen_scale': {'app': sc.get('app'), 'display_px': sc.get('display_px')} if sc else None,
            **({'device_profile': {k: dp.get(k) for k in ('id', 'name', 'points', 'sha256') if k in dp}} if dp else {}),
            'time_scale': ts if not isinstance(ts, dict) else {k: ts.get(k) for k in ('n', 'token') if k in ts},
            'cpus': (result.get('cpu_list') or {}).get('cpus'),
            'child_env': result.get('child_env_passthrough'),
            'renderer': _renderer(app_run, scrub) or 'no Metal renderer line in this run (CPU compositor only)',
            'app_run': app_run}
    death = server_death(app_run)
    if death:   # lab 3 v141: the first thing to know about this run, before the app's own last lines
        tails = {k: [_text(x, scrub)[:300] for x in (death.get(k) or [])[-3:]] for k in ('log_tail', 'dserver_log_tail')}
        out = dict({'ok': out.pop('ok'), 'server_died': dict({'what': server_death_line(death)},
                    **{k: death.get(k) for k in ('pid', 'exit_status', 'exit_signal', 't_run_s', 'generation', 'kept', 'app_pid', 'log')},
                    **tails)}, **out)
    if not session:
        out['note'] = ('this run has no session record of its own (it predates RUN/session.json, and a later `up` replaced the '
                       'session file): state, times and end cause are not known; boot and calls come from the run\'s own files')
    out['next'] = ('frostline logs --run %s --native --tail 40   (the app\'s last lines); frostline doctor %s   (what went wrong)'
                   % (run_dir.name, run_dir.name))
    if s.get('app_exit'):
        out['app_exit'] = s['app_exit']
    gone = app_gone(s, alive, scrub) if state == 'ready' else None
    if gone:   # DOGFOOD-3 F4: the same answer status and doctor give; a dead server keeps its own first place (above)
        out['state'] = 'ended' if gone['why'] == 'server-died' else 'app-exited'
        out['end'] = {'cause': gone['what'], 'why': gone['why'], 'session_up': gone['why'] == 'app-exited'}
        if gone['why'] == 'app-exited':
            out['app_exit'] = gone['app_exit']
            out['times']['remaining_s'] = None
            out['next'] = gone['next']
    if any(e['hit'] for e in limits):
        out['next'] = 'frostline logs --run %s --native --grep frostline-limit-hit   (the lines); %s; then %s' % (run_dir.name, LIMIT_NEXT, out['next'])
    if death:
        out['next'] = ('frostline logs --run %s --native --grep frostline-server-died   (when the server died); %s'
                       % (run_dir.name, out['next']))
    return out


# ---------------------------------------------------------------------------------------------------- limits hit

# One line, written by whichever component refused, blocked or dropped something because of a fixed bound of ours
# :
#   frostline-limit-hit name=<id> lane=<lane> pid=<n> proc=<name> value=<n> limit=<n> real=<n|unbounded> action=<...> n=<count> t_us=<mono>
# printed at the first hit and at every power of two (n = the total so far); action=high-water = 75 % of the bound, not a hit.
LIMIT_MARK = b'frostline-limit-hit '
LIMIT_FIELD = re.compile(r'([a-z_]+)=(\S+)')
LIMIT_LINE_MAX = 600
LIMIT_SCAN_FILES = 96
LIMIT_SCAN_BYTES = 1 << 30   # per call, over all files; the offsets are kept, so the next call goes on from there
LIMIT_ROWS_MAX = 4000
NEAR = 'high-water'
# the registry: what the bound is, in words an app developer can act on. A name that is not here is still shown, with the
# lane the line names as its owner. Rows are the census table's (# = its row).
LIMITS = {
    'workqueue-threads': ('lab 3', 'worker threads of one process (#1)', 'the app queued more concurrent work than the core runs at once: work stalls, it is not lost'),
    'workqueue-request-queue': ('lab 3', 'pending worker-thread requests of one process (#1)', 'thread requests were held back: dispatch work starts late'),
    'workloop-table': ('lab 3', 'workloop records of one process (#2)', 'a serial queue with a source could not register: its events never arrive (a hang on that queue)'),
    'uis-daemon-clients': ('lab 3', 'UIKit app-support clients served at once (#3)', 'a system daemon or extension was refused UIKit start-up: its UI does not appear'),
    'ulock-waiter-table': ('lab 3', 'addresses with a waiting thread (#4)', 'a lock wait was refused: a thread spins or returns early'),
    'objc-thread-scan-snapshot': ('lab 3', 'threads in one Objective-C scan (#5)', 'a process has more threads than one scan holds: cache collection is skipped'),
    'scene-layers': ('lab 2', 'layers composed for one scene (#13)', 'a scene with more layers than the compositor takes was refused: that window stays blank'),
    'view-service-hid-slots': ('lab 2', 'view services that receive touches at once (#18)', 'one more view service got no input: taps in its sheet go nowhere'),
    'live-scenes': ('lab 2', 'secondary scenes alive at once (#19)', 'a new scene was refused: the sheet or second window does not open'),
    'metal-drawable-pool': ('lab 3', 'drawable textures kept for reuse (Metal layer)', 'a drawable was freed instead of reused: slower frames, nothing lost'),
    'metal-msl-compile-wait': ('lab 3', 'wait for one shader compile (#14)', 'a shader did not compile in time: what it draws is missing'),
    'metal-shader-untranslatable': ('lab 3', 'shader functions Frostline cannot translate yet (Iridium; the line names function, stage, reason)', 'that function was replaced by a stub that draws or computes nothing: what it draws is missing, the app keeps running (FROSTLINE_INDIUM_STUB=0: nil, as before)'),
    'metal-drawables-in-flight': ('lab 3', 'drawables the app may hold at once (Metal layer)', 'nextDrawable waited a second and gave up: a dropped frame'),
    'unit-pids': ('canon', 'threads and processes of the whole device (#9)', 'the device hit its task budget: thread creation fails'),
    'unit-memory': ('canon', 'memory of the whole device (#12)', 'the device hit its memory budget: something was killed'),
    'app-address-space': ('canon', 'address space of the app (#10)', 'a large mapping was refused'),
    'app-descriptors': ('canon', 'open descriptors of the app (#20)', 'open, socket or thread creation fails with "too many open files"'),
    'guest-confinement-setup': ('lab 3', 'confinement setup of a process DisplayHost starts (the nested Landlock domain; proc names the '
                                'program, value the Linux error)', 'that process was not started: the app stops the launch; a hosted '
                                'job\'s services answer "no such service" for the rest of the launch, so its callers get an error at once'),
}
LIMIT_NEXT = ('this is a bound of Frostline, not a bug in the app: say which limit and which app to the owner '
              '(frostline report makes the bundle), and read the app\'s behaviour after t_us with that in mind')


def parse_limit_line(raw):
    """one frostline-limit-hit line (bytes, from the mark on) as a dict, or None when it is not one (no name, no count)"""
    text = raw[:LIMIT_LINE_MAX].decode('utf-8', 'replace')
    f = dict(LIMIT_FIELD.findall(text))
    name = f.get('name')
    if not name or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}', name):
        return None

    def num(k):
        try:
            return int(f[k])
        except (KeyError, ValueError):
            return None
    return {'name': name, 'lane': (f.get('lane') or '')[:16], 'pid': num('pid'), 'proc': (f.get('proc') or '')[:64],
            'value': num('value'), 'limit': num('limit'), 'real': (f.get('real') or '')[:24], 'action': (f.get('action') or 'hit')[:24],
            'n': num('n') or 1, 't_us': num('t_us')}


def limit_log_files(run_dir, app_run=None, frames=None):
    """the text logs of a run a limit line can be in: the app's record (stderr.log holds the app and the display chain,
    server.log is darlingserver's; relaunch generations in sub-folders), the launcher's log and the device's service logs"""
    out, seen = [], set()

    def take(p):
        try:
            if p.is_symlink() or not p.is_file():
                return
            key = (p.stat().st_dev, p.stat().st_ino)
        except OSError:
            return
        if key not in seen and len(out) < LIMIT_SCAN_FILES:
            seen.add(key)
            out.append(p)
    tops = ([Path(app_run)] if app_run else []) + ([Path(run_dir)] if run_dir else [])
    for top in tops:   # the logs that matter first: a record also holds a hundred build logs (MEASURED on the test VM)
        for name in ('stderr.log', 'server.log', 'stdout.log', 'run-sh.log'):
            take(top / name)
    for top in tops:
        try:
            entries = sorted(top.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.name.endswith(('-compile.stderr', '-link.stderr', '-compile.stdout', '-link.stdout')):
                continue   # the runtime's build steps: no component that writes limit lines
            if p.name.endswith(('.log', '.stderr', '.out')):
                take(p)
            elif p.name.startswith(('server-g', 'frames-logs', 'gen-')) and not p.is_symlink() and p.is_dir():
                try:
                    for q in sorted(p.iterdir()):
                        if q.name.endswith(('.log', '.stderr', '.out')):
                            take(q)
                except OSError:
                    pass
    for p in services(run_dir, frames).values():
        take(Path(p))
    return out


def _scan_limit_file(path, start, budget):
    """the limit lines of one file from byte `start`: (rows, the offset to go on from, bytes read)"""
    rows, pos, used = [], start, 0
    try:
        with open(path, 'rb') as f:
            f.seek(start)
            carry = b''
            while used < budget:
                block = f.read(1 << 20)
                if not block:
                    break
                used += len(block)
                buf = carry + block
                at = buf.find(LIMIT_MARK)
                while at >= 0:
                    end = buf.find(b'\n', at)
                    if end < 0:
                        break   # the line is not whole yet
                    row = parse_limit_line(buf[at:end])
                    if row:
                        rows.append(row)
                    at = buf.find(LIMIT_MARK, end)
                if at >= 0:
                    keep = len(buf) - at   # a started line: read it again with the next block (or the next call)
                    carry = buf[at:] if keep <= LIMIT_LINE_MAX else b''
                else:
                    carry = buf[-len(LIMIT_MARK):]   # the mark may be cut in two
                pos = f.tell() - len(carry)
    except OSError:
        pass
    return rows, pos, used


def limit_rows(files, cache=None, tag=None):
    """every limit line in these logs. cache = a JSON file that keeps the rows and each file's offset (so `status` reads only
    what was written since the last call); it is rewritten when it can be, and ignored when it does not fit the files."""
    state = _json(cache) if cache else None
    state = state if isinstance(state, dict) and isinstance(state.get('files'), dict) and isinstance(state.get('rows'), list) \
        and state.get('tag') == tag else {'files': {}, 'rows': []}   # tag = the run the cache is of: another run starts empty
    rows, offsets, budget, changed = list(state['rows'])[:LIMIT_ROWS_MAX], {}, LIMIT_SCAN_BYTES, False
    for p in files:
        try:
            st = os.stat(p)
        except OSError:
            continue
        was = state['files'].get(str(p))
        start = was[1] if isinstance(was, list) and len(was) == 2 and was[0] == st.st_ino and isinstance(was[1], int) and 0 <= was[1] <= st.st_size else 0
        if was and start == 0 and was[1]:   # the file was replaced or cut: its old rows cannot be told apart, start over
            return _rescan(files, cache, tag)
        new, pos, used = _scan_limit_file(p, start, budget) if st.st_size > start else ([], start, 0)
        budget -= used
        for r in new:
            if len(rows) < LIMIT_ROWS_MAX:
                rows.append(dict(r, file=os.path.basename(str(p))))
        changed = changed or pos != start or str(p) not in state['files']
        offsets[str(p)] = [st.st_ino, pos]
    if cache and changed:
        try:
            tmp = '%s.%d.tmp' % (cache, os.getpid())
            with open(tmp, 'w') as f:
                json.dump({'tag': tag, 'files': offsets, 'rows': rows}, f)
            os.replace(tmp, cache)
        except OSError:
            pass
    return rows


def _rescan(files, cache, tag=None):
    try:
        os.unlink(cache)
    except (OSError, TypeError):
        pass
    return limit_rows(files, cache, tag)


def limits_hit(rows):
    """the rows as one entry per limit, hits first (most hits first), then the limits a run only came near (high-water).
    n in a line is that process's total so far, so a limit's count = the sum over processes of the largest n seen."""
    by = {}
    for r in rows:
        e = by.setdefault(r['name'], {'per_pid': {}, 'near': {}, 'first': None, 'last': r})
        side = e['near'] if r['action'] == NEAR else e['per_pid']
        key = (r.get('pid'), r.get('proc'))
        if key not in side or (r['n'] or 0) >= (side[key]['n'] or 0):
            side[key] = r
        if r['action'] != NEAR and (e['first'] is None or (r['t_us'] is not None and (e['first']['t_us'] is None or r['t_us'] < e['first']['t_us']))):
            e['first'] = r
    out = []
    for name, e in by.items():
        hit = bool(e['per_pid'])
        side = e['per_pid'] if hit else e['near']
        rs = list(side.values())
        top = max(rs, key=lambda r: (r['n'] or 0, r['value'] or 0))
        owner, what, means = LIMITS.get(name, (top['lane'] or 'unknown', 'a fixed bound of the Frostline layer (not in this kit\'s registry)', None))
        first = e['first'] or top
        out.append({'name': name, 'hit': hit, 'action': top['action'], 'count': sum(r['n'] or 1 for r in rs) if hit else 0,
                    'value': max((r['value'] for r in rs if r['value'] is not None), default=None), 'limit': top['limit'], 'real': top['real'] or None,
                    'proc': top['proc'] or None, 'pid': top['pid'], 'processes': len(rs), 'first_t_us': first['t_us'],
                    'owner': owner, 'what': what, 'means': means, 'log': top.get('file')})
    out.sort(key=lambda x: (not x['hit'], -x['count'], x['name']))
    return out


def limit_text(e):
    """one plain line for a limit entry"""
    if e['name'] == 'guest-confinement-setup':
        return 'NOT STARTED %s: guest-confinement-setup failed (Linux error %s); %s' % (
            e['proc'] or 'pid %s' % e['pid'], e['value'], e['means'])
    if e['hit']:
        return 'LIMIT HIT %s: %s %s at %s of %s (real system: %s), %d time%s in %s%s' % (
            e['name'], e['what'], e['action'], e['value'], e['limit'], e['real'] or 'not stated', e['count'], '' if e['count'] == 1 else 's',
            e['proc'] or 'pid %s' % e['pid'], '; ' + e['means'] if e['means'] else '')
    return 'near a limit %s: %s reached %s of %s in %s (75 %% mark, nothing refused)' % (e['name'], e['what'], e['value'], e['limit'], e['proc'] or 'pid %s' % e['pid'])


def _cgroup_module():
    try:
        import frostline_cgroup
        return frostline_cgroup
    except Exception:
        return None


def recorded_cgroup(path):
    """the `cgroup` record of a result.json or unit-cgroup.json: None when the file is missing, not JSON, or JSON
    that is not an object (a list or a string must not break `run show`, `status` or `doctor`)"""
    rec = _json(path)
    return rec.get('cgroup') if isinstance(rec, dict) else None


def recorded_cgroup_note(path):
    """the unavailability note from a unit-cgroup.json record (e.g. 'unit killed, counters unavailable'), or None."""
    rec = _json(path)
    if isinstance(rec, dict) and not rec.get('cgroup') and isinstance(rec.get('note'), str) and rec['note']:
        return rec['note']
    return None


def controller_cgroup_path(run_dir):
    """the installed controller's unit-cgroup.json for RUN_DIR (written by ExecStopPost before --collect), or None."""
    if not run_dir:
        return None
    run_dir = Path(run_dir)
    for rel in (Path('run/launch.stdout'), Path('launch.stdout')):
        lo = run_dir / rel
        if lo.is_symlink() or not lo.is_file():
            continue
        try:
            rows = [json.loads(l) for l in lo.read_text(errors='replace').splitlines() if l.startswith('{"controller"')]
        except (OSError, ValueError):
            rows = []
        ctl = rows[-1].get('controller') if rows and isinstance(rows[-1], dict) else None
        if isinstance(ctl, str) and ctl:
            cand = Path(ctl) / 'unit-cgroup.json'
            if cand.is_file() and not cand.is_symlink():
                return cand
    direct = run_dir / 'unit-cgroup.json'
    return direct if direct.is_file() and not direct.is_symlink() else None


def cgroup_rows(cgroup, source='result.json'):
    """the limit rows a recorded unit cgroup accounting implies ([] when none was recorded, or the module is not here):
    rows 9 and 12, kept with the record so `run show` and `doctor` read them like any other limit line"""
    module = _cgroup_module()
    if module is None or not isinstance(cgroup, dict):
        return []
    try:
        return list(module.rows(cgroup, source=source))
    except TypeError:
        try:
            return list(module.rows(cgroup))
        except Exception:
            return []
    except Exception:
        return []


def cgroup_rows_of_files(paths):
    """rows from every result.json and unit-cgroup.json among PATHS (doctor's discovered files)."""
    out = []
    for p in paths:
        base = os.path.basename(str(p))
        if base not in ('result.json', 'unit-cgroup.json'):
            continue
        out.extend(cgroup_rows(recorded_cgroup(p), source=base))
    return out


def run_limits(run_dir, app_run=None, frames=None, cache=None):
    """the limits a run hit or came near, for run show, status and doctor: [] when none. cache = a file outside the run
    record (status keeps one per session, so a live device's logs are read once, not on every call)"""
    rows = limit_rows(limit_log_files(run_dir, app_run, frames), cache, tag=str(run_dir))
    if app_run:
        rows = rows + cgroup_rows(recorded_cgroup(Path(app_run) / 'result.json'), source='result.json')
    ctl_cg = controller_cgroup_path(run_dir)
    if ctl_cg:
        rows = rows + cgroup_rows(recorded_cgroup(ctl_cg), source=ctl_cg.name)
    return limits_hit(rows)


# ---------------------------------------------------------------------------------------------------- logs

HELPER_LOG_SKIP = ('stderr.log', 'app.stderr')   # the app's own log is `logs --native`
HELPER_LOG_CAP = 256 << 10


def helper_logs(app_run):
    """the launch helpers' own stderr files in an app run (dns-sd.stderr, ...): {name: path}, empty ones left out"""
    out = {}
    try:
        for p in Path(app_run).iterdir():
            if p.name.endswith('.stderr') and p.name not in HELPER_LOG_SKIP and p.is_file() and not p.is_symlink() \
                    and SERVICE_NAME.fullmatch(p.name[:-len('.stderr')]) and p.stat().st_size:
                out[p.name[:-len('.stderr')]] = p
    except (OSError, TypeError):
        pass
    return out


def keep_helper_logs(app_run, dest):
    """copy the last HELPER_LOG_CAP bytes of each helper log into DEST (RUN/frames-logs), 0600 -> the names kept"""
    kept = []
    for name, p in sorted(helper_logs(app_run).items()):
        try:
            with open(p, 'rb') as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - HELPER_LOG_CAP))
                data = f.read()
            Path(dest).mkdir(parents=True, exist_ok=True)
            fd = os.open(str(Path(dest) / (name + '.stderr')), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(data)
            kept.append(name)
        except OSError:
            continue
    return kept


def services(run_dir, frames=None, app_run=None):
    """the device's service logs a run has: {name: path}. Live device: PREFIX/frames/NAME.stderr; after down:
    RUN/frames-logs/NAME.stderr (kept by the supervisor; kits before that keep none)"""
    out = dict(helper_logs(app_run)) if app_run else {}   # a launch helper that failed: its log in the app run
    for d in ([Path(run_dir) / 'frames-logs'] if run_dir else []) + ([Path(frames)] if frames else []):
        try:
            for p in d.iterdir():
                if p.name.endswith('.stderr') and p.is_file() and not p.is_symlink():
                    out[p.name[:-len('.stderr')]] = p   # a live device's file wins (it is listed last)
        except OSError:
            continue
    return out


GREP_BYTES = 512 << 20   # --grep reads the whole file up to this (lab 5: 51 matches of a 9.5 MB log, with 8 MiB read back)
GREP_SECONDS = 25.0     # ... and for at most this long (every line is scrubbed before the pattern sees it)


def _tail(path, want, keep, cap=TAIL_BYTES, block=1 << 20, count=None, seconds=None):
    """the last `want` lines of PATH that keep() accepts, reading back at most `cap` bytes -> (lines, size, cut).
    count = a one-item list: every accepted line is counted into it, and the read goes on to the start of the file (or the
    cap, or `seconds`) after `want` lines are found, so the caller can say how many matches it does not show."""
    got, t0 = [], time.time()
    with open(path, 'rb') as f:
        f.seek(0, os.SEEK_END)
        size = pos = f.tell()
        buf = b''
        while pos > 0 and (len(got) < want or count is not None) and size - pos < cap:
            if seconds is not None and time.time() - t0 > seconds:
                break
            n = min(block, pos)
            pos -= n
            f.seek(pos)
            buf = f.read(n) + buf
            parts = buf.split(b'\n')
            buf, lines = (parts[0], parts[1:]) if pos > 0 else (b'', parts)
            for raw in reversed(lines):
                if raw and keep(raw):
                    if count is not None:
                        count[0] += 1
                    if len(got) < want:
                        got.append(raw)
                    elif count is None:
                        break
    got.reverse()
    return got, size, pos > 0 and (len(got) < want or count is not None)


def _head(path, want, keep, cap=GREP_BYTES, block=1 << 20, count=None, seconds=None):
    """the first `want` lines of PATH that keep() accepts, read from the start -> (lines, size, cut); count as in _tail"""
    got, t0, read = [], time.time(), 0
    with open(path, 'rb') as f:
        size = os.fstat(f.fileno()).st_size
        buf, done = b'', False
        while not done and read < cap and not (seconds is not None and time.time() - t0 > seconds):
            chunk = f.read(block)
            if not chunk:
                lines, buf, done = ([buf] if buf else []), b'', True
            else:
                read += len(chunk)
                parts = (buf + chunk).split(b'\n')
                lines, buf = parts[:-1], parts[-1]
            for raw in lines:
                if raw and keep(raw):
                    if count is not None:
                        count[0] += 1
                    if len(got) < want:
                        got.append(raw)
                    elif count is None:
                        done = True
                        break
    return got, size, not done


def collapse_pem(lines, loose=False):
    """a PEM private key spans lines, and the scrubber sees one line at a time: everything from a BEGIN ... PRIVATE KEY line
    to its END line becomes one <redacted> line. A BEGIN with no END (still being written) hides the body lines after it; an
    END with no BEGIN (cut off by the window) hides the body lines before it. loose: a BEGIN was seen that is not in
    `lines` (a --grep left it out), so every body-looking line goes."""
    out, hiding = [], False
    for l in lines:
        b, e = PEM_BEGIN.search(l), PEM_END.search(l)
        if b and not e:
            hiding = True
            out.append(REDACTED)
            continue
        if e and not b:
            if not hiding:
                while out and out[-1] != REDACTED and PEM_BODY.match(out[-1]):
                    out.pop()
                out.append(REDACTED)
            hiding = False
            continue
        if hiding:
            if PEM_BODY.match(l):
                continue
            hiding = False
        if loose and l.strip() and PEM_BODY.match(l):
            continue
        out.append(l)
    return out


def read_log(path, tail=None, grep=None, secrets=(), scrub=None, drop=None, head=None):
    """lines of one log, scrubbed, newest last. grep is applied to the scrubbed text, so a pattern can never be used to
    test for a secret's value. A line is scrubbed whole and cut after; a private key block is one <redacted> line, and its
    lines neither count for --tail nor answer --grep.
    With grep the whole file is searched (up to GREP_BYTES and GREP_SECONDS) and the answer says how many lines matched and
    how many of them it does not show; head = the first N matches instead of the last (--tail)."""
    rx = re.compile(grep) if grep else None
    scrub = scrub or (lambda b: b)

    def clean(raw):
        return scrub(raw[:SCRUB_MAX])[:LINE_MAX].decode('utf-8', 'replace')

    hidden = [0]
    pem = {'in': False, 'open': False}   # the file is read from its end: an END line opens a block, its BEGIN closes it

    def keep(raw):
        text = clean(raw)
        b, e = PEM_BEGIN.search(text), PEM_END.search(text)
        if e and not b:
            pem['in'] = True
            return not rx   # the block's one line; it answers no pattern
        if b and not e:
            if pem['in']:
                pem['in'] = False
                return False
            pem['open'] = True   # no END after it: collapse_pem hides what follows
            return not rx
        if pem['in']:
            if PEM_BODY.match(text):
                return False
            pem['in'] = False
        if drop is not None and drop(text):   # counted, and left out before --tail counts its lines
            hidden[0] += 1
            return False
        return not rx or bool(rx.search(text))
    def keep_forward(raw):   # the same rules read from the start: a BEGIN line opens a key block, its END closes it
        text = clean(raw)
        b, e = PEM_BEGIN.search(text), PEM_END.search(text)
        if b and not e:
            pem['in'] = True
            return not rx
        if pem['in']:
            if e:
                pem['in'] = False
                return False
            if PEM_BODY.match(text):
                return False
            pem['in'] = False
        elif e and not b:
            return not rx
        if drop is not None and drop(text):
            hidden[0] += 1
            return False
        return not rx or bool(rx.search(text))
    want = head or tail or TAIL_DEFAULT
    total = [0] if rx else None
    if head:
        lines, size, cut = _head(path, want, keep_forward, count=total, seconds=GREP_SECONDS if rx else None)
    else:
        lines, size, cut = _tail(path, want, keep, cap=GREP_BYTES if rx else TAIL_BYTES, count=total, seconds=GREP_SECONDS if rx else None)
    lines = collapse_pem([clean(l) for l in lines], loose=bool(rx and pem['open']))
    out = {'path': str(path), 'size': size, 'count': len(lines), 'truncated': bool(cut), 'lines': lines}
    if rx:
        # lab 5: "truncated: true" with 51 lines did not say whether 51 was all. matches = every matching line in the part
        # that was read; not_shown = the ones beyond --tail / --head; truncated now only means the file was not read whole.
        out.update(matches=total[0], not_shown=max(0, total[0] - len(lines)), order='first' if head else 'last',
                   pattern='Python regular expression (alternation is a|b; \\| is a literal bar)')
        if out['not_shown']:
            out['next'] = '--%s %d shows them all; --%s N shows the %s ones' % ('head' if head else 'tail', total[0], 'tail' if head else 'head',
                                                                              'last' if head else 'first')
        if not lines and '\\|' in grep:
            out['note'] = 'no line matched. This pattern has \\| in it, which here means a literal "|": for "a or b" write a|b'
        if cut:
            out['note'] = ((out.get('note') + '; ') if out.get('note') else '') + \
                'the file was not searched whole (%d MiB or %d s limit): the %s part was read' % (GREP_BYTES >> 20, GREP_SECONDS, 'first' if head else 'last')
    if hidden[0]:
        out['runtime_lines_hidden'] = hidden[0]
        out['note'] = ('%d runtime lines (frostline-*, linux-display, darling: and their dumps) were skipped: --all shows them, '
                       '--grep RE searches them' % hidden[0])
    return out


def logs(run_dir, session, source, service=None, tail=None, grep=None, secrets=(), scrub_bytes=None, drop=None, head=None):
    """`frostline logs --run`: -> a result dict, or raises LookupError(message, next, extra)"""
    run_dir = Path(run_dir)
    s = session or {}
    frames = s.get('frames') if s.get('state') not in ('ended', 'failed') else None
    sv = services(run_dir, frames, s.get('app_run'))
    scrub = (lambda b: scrub_bytes(b, secrets, redact_ip_email=False)) if scrub_bytes else None
    if service is not None:
        if service == 'list':
            return {'ok': True, 'run': run_dir.name, 'source': 'services', 'services': sorted(sv),
                    **({} if sv else {'note': 'this run kept no service logs (the device is down and its kit does not copy '
                                              'frames/*.stderr into the run record)'})}
        if not SERVICE_NAME.fullmatch(service):
            raise LookupError('service names are plain names like notifyd or tccd', 'frostline logs --run %s --service list' % run_dir.name, {})
        path = sv.get(service)
        if path is None:
            raise LookupError('run %s has no log of service %s' % (run_dir.name, service),
                              'frostline logs --run %s --service list   (the services it has)' % run_dir.name,
                              {'services': sorted(sv)})
        out = read_log(path, tail, grep, secrets, scrub, head=head)
        tailf = Path(str(path) + '.tail')   # the supervisor's copy keeps head and tail of a file that outgrew its cap
        if tailf.is_file():
            more = read_log(tailf, tail, grep, secrets, scrub)
            out['lines'] = (out['lines'] + more['lines'])[-(tail or TAIL_DEFAULT):]
            out['count'] = len(out['lines'])
            out['truncated'] = True
        return dict(out, ok=True, run=run_dir.name, source='service', service=service)
    app_run = s.get('app_run')
    table = {'native': app_run and Path(app_run) / 'stderr.log', 'app-stdout': app_run and Path(app_run) / 'stdout.log',
             'launcher': run_dir / 'run-sh.log'}
    path = table.get(source)
    if not path or not Path(path).is_file():
        have = sorted(k for k, p in table.items() if p and Path(p).is_file())
        why = ('run %s has no session record, so its app log cannot be located' % run_dir.name) if not s and source != 'launcher' \
            else 'run %s has no %s log' % (run_dir.name, source)
        raise LookupError(why, 'frostline logs --run %s --launcher   (what the launcher wrote)' % run_dir.name if 'launcher' in have
                          else 'frostline run show %s   (what this run kept)' % run_dir.name, {'have': have, 'services': sorted(sv)})
    return dict(read_log(path, tail, grep, secrets, scrub, drop if source == 'native' else None, head=head), ok=True, run=run_dir.name, source=source)
