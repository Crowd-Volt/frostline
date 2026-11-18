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
    out = {'ok': True, 'run': run_dir.name, 'path': str(run_dir), 'found_by': how, 'device': device,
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
        ts = result.get('time_scale')
        out['runtime'] = {
            'shared_cache': {'state': dc.get('state'), **({'reason': _text(dc['reason'], scrub)[:200]} if dc.get('reason') else {})} if dc else None,
            'resource_view': vc.get('state'),
            'screen_scale': {'app': sc.get('app'), 'display_px': sc.get('display_px')} if sc else None,
            'time_scale': ts if not isinstance(ts, dict) else {k: ts.get(k) for k in ('n', 'token') if k in ts},
            'cpus': (result.get('cpu_list') or {}).get('cpus'),
            'child_env': result.get('child_env_passthrough'),
            'renderer': _renderer(app_run, scrub) or 'no Metal renderer line in this run (CPU compositor only)',
            'app_run': app_run}
    if not session:
        out['note'] = ('this run has no session record of its own (it predates RUN/session.json, and a later `up` replaced the '
                       'session file): state, times and end cause are not known; boot and calls come from the run\'s own files')
    out['next'] = ('frostline logs --run %s --native --tail 40   (the app\'s last lines); frostline doctor %s   (what went wrong)'
                   % (run_dir.name, run_dir.name))
    return out


# ---------------------------------------------------------------------------------------------------- logs

def services(run_dir, frames=None):
    """the device's service logs a run has: {name: path}. Live device: PREFIX/frames/NAME.stderr; after down:
    RUN/frames-logs/NAME.stderr (kept by the supervisor; kits before that keep none)"""
    out = {}
    for d in ([Path(run_dir) / 'frames-logs'] if run_dir else []) + ([Path(frames)] if frames else []):
        try:
            for p in d.iterdir():
                if p.name.endswith('.stderr') and p.is_file() and not p.is_symlink():
                    out[p.name[:-len('.stderr')]] = p   # a live device's file wins (it is listed last)
        except OSError:
            continue
    return out


def _tail(path, want, keep, cap=TAIL_BYTES, block=1 << 20):
    """the last `want` lines of PATH that keep() accepts, reading back at most `cap` bytes -> (lines, size, cut)"""
    got = []
    with open(path, 'rb') as f:
        f.seek(0, os.SEEK_END)
        size = pos = f.tell()
        buf = b''
        while pos > 0 and len(got) < want and size - pos < cap:
            n = min(block, pos)
            pos -= n
            f.seek(pos)
            buf = f.read(n) + buf
            parts = buf.split(b'\n')
            buf, lines = (parts[0], parts[1:]) if pos > 0 else (b'', parts)
            for raw in reversed(lines):
                if raw and keep(raw):
                    got.append(raw)
                    if len(got) >= want:
                        break
    got.reverse()
    return got, size, pos > 0 and len(got) < want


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


def read_log(path, tail=None, grep=None, secrets=(), scrub=None, drop=None):
    """lines of one log, scrubbed, newest last. grep is applied to the scrubbed text, so a pattern can never be used to
    test for a secret's value. A line is scrubbed whole and cut after; a private key block is one <redacted> line, and its
    lines neither count for --tail nor answer --grep."""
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
    want = tail or TAIL_DEFAULT
    lines, size, cut = _tail(path, want, keep)
    lines = collapse_pem([clean(l) for l in lines], loose=bool(rx and pem['open']))
    out = {'path': str(path), 'size': size, 'count': len(lines), 'truncated': bool(cut), 'lines': lines}
    if hidden[0]:
        out['runtime_lines_hidden'] = hidden[0]
        out['note'] = ('%d runtime lines (frostline-*, linux-display, darling: and their dumps) were skipped: --all shows them, '
                       '--grep RE searches them' % hidden[0])
    return out


def logs(run_dir, session, source, service=None, tail=None, grep=None, secrets=(), scrub_bytes=None, drop=None):
    """`frostline logs --run`: -> a result dict, or raises LookupError(message, next, extra)"""
    run_dir = Path(run_dir)
    s = session or {}
    frames = s.get('frames') if s.get('state') not in ('ended', 'failed') else None
    sv = services(run_dir, frames)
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
        out = read_log(path, tail, grep, secrets, scrub)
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
    return dict(read_log(path, tail, grep, secrets, scrub, drop if source == 'native' else None), ok=True, run=run_dir.name, source=source)
