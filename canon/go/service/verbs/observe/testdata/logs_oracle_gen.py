"""Records Python's `frostline logs` (frostline_commands/logs.py with frostline_core's run resolution and frostline_runs.logs) over
one fixed world of logs, sessions and runs, for logs_oracle.json. Python's own code ran on main before the change that deleted it
(932c96cca), with the two changes REVIEW-1770 ruled patched in below, so every other word of every answer is stock Python's:
  - only a stored session record says which folders a run's logs are in (no session.json fallback);
  - a read from a cursor in the middle of a line starts at the next line.
Run from canon/stack/tools of that commit: OUT=.../logs_oracle.json python3 -B .../logs_oracle_gen.py"""
import argparse, base64, json, os, random, shutil, sys, time
from pathlib import Path
from unittest import mock

sys.path.insert(0, '.')
STATE = '/tmp/frostline-logs-oracle'
shutil.rmtree(STATE, ignore_errors=True)
os.makedirs(STATE)
os.environ.setdefault('FROSTLINE_HOME', os.path.abspath('..'))
os.environ['FROSTLINE_STATE'] = STATE
sys.argv = ['frostline']
import frostline_core as F, frostline_report as FR, frostline_runs as FRU  # noqa: E402


def _stored_only(run_dir, candidates=()):
    want = str(run_dir).rstrip('/')
    for s in candidates:
        if isinstance(s, dict) and str(s.get('run') or '').rstrip('/') == want:
            return s, 'session record'
    return None, None


FRU.session_of = _stored_only
_window = F.read_log_window


def _window_from_a_line_start(path, size, cursor):
    if cursor:
        data = Path(path).read_bytes()
        if cursor < len(data) and data[cursor - 1] != 10:
            cut = data.find(b'\n', cursor)
            if cut < 0:
                return [], cursor, cursor
            cursor = cut + 1
    return _window(path, size, cursor)


F.read_log_window = _window_from_a_line_start

random.seed(61)
NOW = 1_700_000_000.0
SECRETS = {'hunter2-secret-value', 'sk-fixture-ABCDEF0123456789'}
FR.gather_secrets = lambda cfg, run_dir, redact_file=None: set(SECRETS)
PEM = ['-----BEGIN RSA PRIVATE KEY-----', 'MIIEowIBAAKCAQEAfixturefixturefixturefixture', 'Proc-Type: 4,ENCRYPTED', 'fixturefixturefixturefixturefixture=', '-----END RSA PRIVATE KEY-----']
TEXTS = ['app started', 'frostline-tick 12', 'linux-display: frame 3', 'darling: syscall', '\t"KEY" => value', '{', '}', 'Unimplemented syscall (12)',
         'GET /api failed', 'token=abcdef0123456789abcdef01 in url', 'Authorization: Bearer abcdefghijklmnop', 'password: hunter2-secret-value',
         'secret sk-fixture-ABCDEF0123456789 end', 'user@example.com logged in from 8.8.8.8', 'é日本 unicode', 'a|b literal bar', 'ERROR something broke',
         'warning: x', 'x' * (2500 if random.random() < .05 else 20), 'tab\there', 'frostline-host-request throttled', 'objc[12]: Class Foo is implemented in both /a/RuntimeRoot/x (0x1) and /b/runtime-resources/y (0x2)']


def text_lines(n, pem=False):
    out = []
    for i in range(n):
        out.append(random.choice(TEXTS) + (' %d' % i if random.random() < .5 else ''))
        if pem and i == n // 2:
            out.extend(PEM)
    return out


def js_rows(n):
    rows = []
    for i in range(n):
        kind = random.choice(['rctlog', 'rctlog', 'js-error', 'js-exception', 'soft-exception', 'http-failure', 'http-origin', 'console'])
        r = {'t': NOW - 600 + i * 17, 'kind': kind, 'message': random.choice(TEXTS)}
        if random.random() < .7 and kind in ('rctlog', 'console'):
            r['level'] = random.choice([0, 1, 2, 3, 4, 7, True])
        if kind == 'http-failure':
            r.update(url=random.choice(['https://user:pw@api.example.com/v1/x?token=abc#f', 'http://localhost:8081/a', 'ftp://x/y']), method=random.choice(['GET', 'post', 'DELETE']))
        if kind in ('js-error', 'js-exception'):
            r.update(name='TypeError', fatal=random.random() < .4, stack=[{'methodName': 'f%d' % j, 'file': 'http://x/index.bundle?a=b', 'lineNumber': j, 'column': 3} for j in range(random.randint(0, 14))],
                     component_stack='in View\n  in App')
        rows.append(json.dumps(r, ensure_ascii=random.random() < .5))
        if i % 11 == 5:
            rows.append('not json at all')
        if i % 13 == 7:
            rows.append(json.dumps([1, 2]))
    return rows


def write(rel, data, mtime=None):
    p = Path(STATE) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else data.encode('utf-8', 'surrogatepass'))
    if mtime:
        os.utime(p, (mtime, mtime))


def lines(items, end=True):
    return ('\n'.join(items) + ('\n' if end else '')).encode()


# the world
write('frames-live/frostline-js-console.log', lines(js_rows(40) + ['{"kind":"rctlog","t":%f,"message":"half a lin' % NOW], end=False))
write('frames-live/notifyd.stderr', lines(text_lines(30)))
write('frames-live/tccd.stderr', lines(text_lines(12, pem=True)))
write('launch-1/stderr.log', lines(text_lines(160, pem=True)) + b'bad\xff\xfe line\n' + b'partial at end')
write('launch-1/stdout.log', lines(text_lines(50) + ['x' * 1980 + ' ' + 'hunter2-secret-value' + ' tail', 'cache refused ' + 'y' * 1970 + ' ghp_' + 'A1b2C3d4E5' * 4 + ' end', 'Cookie: session=abcdef0123456789; theme=dark', 'fetch https://user:pa55w0rd-value@host.example/x ok']))
write('launch-1/dns-sd.stderr', lines(text_lines(5)))
write('launch-1/empty.stderr', b'')
write('launch-1/app.stderr', lines(text_lines(3)))
write('runs/r-live/run-sh.log', lines(text_lines(20)))
write('runs/r-live/frames-logs/notifyd.stderr', lines(text_lines(40)))
write('runs/r-live/frames-logs/notifyd.stderr.tail', lines(text_lines(8)))
write('runs/r-live/frames-logs/lsd.stderr', lines(text_lines(9)))
write('runs/r-old/run-sh.log', lines(text_lines(6)))
write('runs/r-sj/run-sh.log', lines(text_lines(4)))
write('runs/r-sj/session.json', json.dumps({'id': 'r-sj', 'run': STATE + '/runs/r-sj', 'state': 'ended', 'device': 'solo', 'app_run': STATE + '/launch-sj', 'frames': STATE + '/frames-sj'}))
write('launch-sj/stderr.log', lines(text_lines(15)))
write('runs/r-none/placeholder', b'x')
write('runs/prewarm-9/run-sh.log', lines(text_lines(3)))
write('runs/.hidden/x', b'x')
for i, (name, t) in enumerate((('r-old', NOW - 5000), ('r-sj', NOW - 4000), ('r-none', NOW - 3000), ('r-live', NOW - 100), ('prewarm-9', NOW - 10))):
    os.utime(Path(STATE) / 'runs' / name, (t, t))

BOOT = F._boot_id() or ''


def sess(**kw):
    s = {'id': 'sess1', 'device': 'solo', 'state': 'ready', 'run': STATE + '/runs/r-live', 'frames': STATE + '/frames-live', 'app_run': STATE + '/launch-1',
         'boot_id': BOOT, 'supervisor_pid': 4242, 't_up': NOW - 100, 'app': {'source': '/apps/My App.app', 'app_name': 'Other.app'}}
    s.update(kw)
    return s


SESSIONS = {
    'solo-ready': sess(),
    'ended-down': sess(state='ended', reason='down', ended=NOW - 90),
    'ended-minutes': sess(state='ended', reason='app bound reached', ended=NOW - 90, app_seconds=1500),
    'ended-other': sess(state='ended', reason='crashed', ended=NOW - 90),
    'failed': sess(state='failed', reason='launch failed: x'),
    'no-frames': sess(frames=''),
    'no-apprun': sess(app_run=''),
    'orphan': sess(),  # supervisor dead
    'launching': sess(state='launching'),
}
STORED = {'@solo': SESSIONS['solo-ready'], 'dev2': dict(sess(), id='sess2', device='dev2', run=STATE + '/runs/r-old', app_run=STATE + '/launch-sj')}
OWNERS = {'r-live': 'alice', 'r-old': 'bob', 'r-sj': 'alice', 'r-none': '', 'prewarm-9': '', 'alice': 'alice', 'bob': 'bob', 'dev2': 'bob'}


def ns(**kw):
    base = dict(js=False, native=False, app_stdout=False, run=None, service=None, launcher=False, grep=None, tail=None, head=None, cursor=None,
                since=None, level=None, all=False, broker_window=None, hard_timeout=None)
    base.update(kw)
    return argparse.Namespace(**base)


def record(case):
    """run one case and keep what Python answered"""
    name, session, alive, args = case['session'], None, True, case['args']
    session = SESSIONS.get(name)
    if name == 'orphan':
        alive = False
    if name == 'none':
        session = None
    team = case.get('team')
    state = dict(STORED)
    if session is not None:
        state['@solo'] = session
    else:
        state.pop('@solo')
    patches = [mock.patch.object(F.SS, 'read', lambda key: dict(session) if session else None), mock.patch.object(F.SS, 'list_all', lambda: {k: dict(v) for k, v in state.items()}),
               mock.patch.object(F, 'supervisor_alive', lambda s: alive), mock.patch.object(F, 'RUNS', Path(STATE) / 'runs'), mock.patch('time.time', lambda: NOW),
               mock.patch.object(F, 'RUN_OWNER_ONLY', bool(case.get('owner_only'))), mock.patch.object(F, 'READ_GATE', bool(team)),
               mock.patch.object(F, 'DEVICE', case.get('device'))]
    if team:
        acct, service = team
        patches += [mock.patch.object(F.USERS, 'multi_user', lambda: True), mock.patch.object(F.USERS, 'read_actor', lambda: (acct, service)),
                    mock.patch.object(F.USERS, 'read_owner', lambda p: OWNERS.get(Path(str(p)).name) or None),
                    mock.patch.object(F.USERS, 'default_device', lambda a: a), mock.patch.object(F.USERS, 'may_start', lambda *a, **k: False)]
    else:
        patches += [mock.patch.object(F.USERS, 'multi_user', lambda: False)]
    for p in patches:
        p.start()
    try:
        try:
            out = F.cmd_logs(args)
            return {'ok': True, 'out': out}
        except F.Fail as e:
            return {'ok': False, 'kind': e.kind, 'message': str(e.args[0]) if e.args else '', 'extra': e.extra}
    finally:
        for p in reversed(patches):
            p.stop()


def case(session='solo-ready', team=None, device=None, owner_only=False, **kw):
    return {'session': session, 'team': team, 'device': device, 'owner_only': owner_only, 'args': ns(**kw)}


CASES = []
js = dict(js=False)
for session in ('solo-ready', 'ended-down', 'ended-minutes', 'ended-other', 'failed', 'no-frames', 'no-apprun', 'orphan', 'launching', 'none'):
    CASES += [case(session), case(session, native=True), case(session, app_stdout=True)]
live = [dict(), dict(tail=5), dict(tail=500), dict(tail=3, grep='error|ERROR'), dict(grep='ERROR'), dict(grep='a\\|b'), dict(grep='zzzzqq'), dict(cursor=0), dict(cursor=1000),
        dict(cursor=10_000_000), dict(since=300), dict(since=300, tail=4), dict(level='error'), dict(level='warn', tail=7), dict(level='fatal', grep='x'), dict(tail=1, since=1e9)]
for kw in live:
    CASES += [case(**kw), case(native=True, **kw), case(app_stdout=True, **kw), case(native=True, all=True, **kw)]
CASES += [case(js=True, tail=3), case(native=True, grep='hunter2'), case(native=True, grep='BEGIN'), case(native=True, grep='Bearer'), case(app_stdout=True, grep='.*', tail=2)]
RUNS = [dict(), dict(run='last'), dict(run='r-live'), dict(run='r-old'), dict(run='r-sj'), dict(run='r-none'), dict(run='nope'), dict(run='../runs/r-live'), dict(run=STATE + '/runs/r-live'),
        dict(run='prewarm-9'), dict(run='.hidden'), dict(run='r-live', launcher=True), dict(run='r-live', app_stdout=True), dict(run='r-sj', launcher=True), dict(run='r-none', launcher=True),
        dict(run='r-live', service='list'), dict(run='r-old', service='list'), dict(run='r-live', service='notifyd'), dict(run='r-live', service='notifyd', tail=4), dict(run='r-live', service='notifyd', tail=500),
        dict(run='r-live', service='notifyd', grep='ERROR', tail=3), dict(run='r-live', service='tccd'), dict(run='r-live', service='dns-sd'), dict(run='r-live', service='lsd', head=2),
        dict(run='r-live', service='nope'), dict(run='r-live', service='bad name'), dict(run='r-live', service=''), dict(run='r-live', js=True),
        dict(run='r-live', tail=5), dict(run='r-live', tail=5, all=True), dict(run='r-live', grep='ERROR'), dict(run='r-live', grep='ERROR', tail=2), dict(run='r-live', grep='ERROR', head=2),
        dict(run='r-live', grep='zzzqq'), dict(run='r-live', grep='a\\|b'), dict(run='r-live', head=3), dict(run='r-live', head=3, all=True), dict(run='r-live', grep='hunter2'),
        dict(run='r-live', grep='BEGIN|END'), dict(run='r-live', grep='Bearer|password', head=1), dict(run='r-live', tail=1), dict(run='r-sj', native=True), dict(run='r-sj', tail=3),
        dict(service='list'), dict(launcher=True), dict(run='r-live', launcher=True, grep='frostline'), dict(run='r-live', launcher=True, tail=3)]
for kw in RUNS:
    for session in ('solo-ready', 'ended-down', 'none'):
        CASES.append(case(session, **kw))
TEAM = [dict(), dict(run='last'), dict(run='r-live'), dict(run='r-old'), dict(run='r-sj'), dict(run='nope'), dict(run='r-live', service='list'), dict(run='r-live', launcher=True), dict(native=True), dict()]
for acct in ('alice', 'bob', 'carol'):
    for kw in TEAM:
        for session in ('solo-ready', 'none'):
            CASES.append(case(session, team=(acct, False), device=acct, **kw))
            CASES.append(case(session, team=(acct, False), device=acct, owner_only=True, **kw))
    for kw in TEAM[:4]:
        CASES.append(case('solo-ready', team=(acct, False), device='dev2', **kw))
for kw in TEAM[:5]:
    CASES += [case('solo-ready', team=('frostline', True), device='alice', **kw), case('none', team=('frostline', True), device='alice', owner_only=True, **kw)]

# bounded reads for the run broker: cursors from earlier answers
BROKER = []
for source in ('js', 'native', 'app-stdout'):
    kw = {source.replace('-', '_'): True} if source != 'js' else {}
    cursor = ''
    for step in range(4):
        c = case(tail=random.choice([3, 50, 100]), broker_window=cursor, grep=random.choice([None, 'ERROR', 'x']), **kw)
        r = record(c)
        BROKER.append({'case': c, 'rec': r})
        if r['ok'] and isinstance(r['out'].get('cursor'), str):
            cursor = r['out']['cursor']
CASES += [case(tail=0, broker_window='0:0:0'), case(tail=101, broker_window='0:0:0'), case(tail=5, broker_window='bad'), case(tail=5, broker_window='1:2:3', cursor=4),
          case(tail=5, broker_window='0:0:0', grep=''), case(tail=5, broker_window='0:0:0', grep='y' * 300), case(run='r-live', tail=5, broker_window='0:0:0'),
          case(tail=5, broker_window='9:9:99999999', native=True), case(tail=5, broker_window='0:0:0', js=True)]

result = []
for c in CASES + [b['case'] for b in BROKER]:
    r = record(c)
    result.append({'session': c['session'], 'team': c['team'], 'device': c['device'], 'owner_only': c['owner_only'], 'args': {k: v for k, v in vars(c['args']).items() if v not in (None, False)}, 'want': r})
world = {}
for p in sorted(Path(STATE).rglob('*')):
    rel = str(p.relative_to(STATE))
    world[rel] = {'dir': True, 'mtime': p.stat().st_mtime} if p.is_dir() else {'data': base64.b64encode(p.read_bytes()).decode(), 'dev': p.stat().st_dev, 'ino': p.stat().st_ino}
json.dump({'state': STATE, 'now': NOW, 'secrets': sorted(SECRETS), 'boot': BOOT, 'world': world, 'sessions': SESSIONS, 'stored': STORED, 'owners': OWNERS, 'cases': result},
          open(os.environ['OUT'], 'w'))
shutil.rmtree(STATE, ignore_errors=True)
print(len(result), 'cases')
