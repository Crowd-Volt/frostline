"""Agent sessions: one agent = one session = its own device (agent-loop lane, round 13).

A session is an MCP connection (the member's `frostline mcp` process) or a CLI caller with FROSTLINE_SESSION=ID in its
environment. Its device is fixed by its name, `a-<id>`, so every call of the session that names no device goes to it, and no
call ever lands on another session's device. The records are the caller's own files (0600, a folder of 0700) under
`$XDG_STATE_HOME/frostline/sessions`; the service user never reads them."""
import contextlib
import fcntl
import json
import os
import re
import secrets
import select
import subprocess
import sys
import time
from pathlib import Path

ENV = 'FROSTLINE_SESSION'
ID_RE = r'[0-9A-Za-z][0-9A-Za-z-]{0,13}'     # 'a-' + id must be a device name (16 characters at most)
DEVICE_PREFIX = 'a-'
GRACE_DEFAULT_S = 120
GRACE_MIN_S, GRACE_MAX_S = 5, 3600


class SessionError(ValueError):
    pass


def root():
    base = Path(os.environ.get('XDG_STATE_HOME') or (Path.home() / '.local/state')).expanduser()
    return base / 'frostline' / 'sessions'


def device_of(session_id):
    return DEVICE_PREFIX + session_id


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(ID_RE, value) is not None


def new_id():
    return secrets.token_hex(4)


def path_of(session_id):
    return root() / (session_id + '.json')


def _ensure_root():
    d = root()
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(d)
    if os.path.islink(d) or st.st_uid != os.getuid():
        raise SessionError('%s is not a folder of yours' % d)
    os.chmod(d, 0o700)
    return d


def read(session_id):
    """the record of a session, or None (unreadable, someone else's, or not a record)"""
    if not valid_id(session_id):
        return None
    try:
        fd = os.open(path_of(session_id), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as f:
            if os.fstat(f.fileno()).st_uid != os.getuid():
                return None
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and rec.get('id') == session_id else None


@contextlib.contextmanager
def locked(session_id):
    """the record is read, changed and written by the connection and by the keeper: one at a time"""
    _ensure_root()
    fd = os.open(root() / ('.%s.lock' % session_id), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def update(session_id, **changes):
    """change fields of a session's record (a None value removes the field); None when there is no such session"""
    with locked(session_id):
        rec = read(session_id)
        if not rec:
            return None
        for key, value in changes.items():
            if value is None:
                rec.pop(key, None)
            else:
                rec[key] = value
        return write(rec)


def write(rec):
    _ensure_root()
    p = path_of(rec['id'])
    tmp = p.with_name('.%s.%d.tmp' % (rec['id'], os.getpid()))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, json.dumps(rec, separators=(',', ':')).encode())
    finally:
        os.close(fd)
    os.replace(tmp, p)
    return rec


def start(session_id=None, *, keep=False, grace=None, kind='cli', pid=None):
    """create the session (or return the existing one, as a reconnect does) and say where it is connected from"""
    if session_id is not None and not valid_id(session_id):
        raise SessionError('a session name is letters, digits and hyphens, at most 14 characters, starting with a letter or digit')
    if grace is not None and not GRACE_MIN_S <= grace <= GRACE_MAX_S:
        raise SessionError('--grace takes %d to %d seconds' % (GRACE_MIN_S, GRACE_MAX_S))
    sid = session_id or new_id()
    with locked(sid):
        rec = read(sid) or {'id': sid, 'created': round(time.time(), 3), 'device': device_of(sid), 'kind': kind}
        if session_id is None:
            rec['anon'] = True   # a session nobody named: when it leaves, its device's saved data goes too (a named one keeps it for the next connection)
        rec['kind'] = kind
        if keep:
            rec['keep'] = True
        if grace is not None:
            rec['grace_s'] = grace
        if pid:
            rec['pid'] = pid
            rec['pid_start'] = pid_start(pid)
            for key in ('gone_at', 'left_at', 'left_pid'):
                rec.pop(key, None)
        return write(rec)


def mark_left(session_id, pid, clock=time.time):
    """the connection PID says it is leaving (its input ended, its calls are all forwarded): the moment it left, from the
    connection itself. The keeper's down is limited to sessions begun before it (REVIEW-1286 F1: the keeper's own 1 s poll stamped
    the leaving up to a second late, after a script's next `up` had already begun)"""
    with locked(session_id):
        rec = read(session_id)
        if not rec or rec.get('pid') != pid or rec.get('left_pid') == pid:
            return None
        rec.update(left_at=round(clock(), 3), left_pid=pid)
        return write(rec)


def pid_stat(pid):
    """(state letter, start time) of a process from /proc, or None when there is none"""
    try:
        fields = Path('/proc/%d/stat' % pid).read_bytes().rsplit(b')', 1)[1].split()
        return fields[0].decode(), int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def pid_start(pid):
    """a pid's start time (clock ticks since boot, from /proc), to tell it from a later process with the same number"""
    st = pid_stat(pid)
    return st[1] if st else None


def connected(rec):
    """whether the process the session is connected through is still the one that started it. None: the session has no connection to watch.
    A process that was killed and not yet collected by its parent (a zombie) is gone"""
    pid = rec.get('pid')
    if not pid:
        return None
    st = pid_stat(pid)
    return st is not None and st[0] not in ('Z', 'X') and st[1] == rec.get('pid_start')


def current():
    """the session of this process (FROSTLINE_SESSION), creating its record when it names none yet; None without one"""
    sid = os.environ.get(ENV)
    if not sid:
        return None
    if not valid_id(sid):
        raise SessionError('FROSTLINE_SESSION is a session id: letters, digits and hyphens, at most 14 characters')
    return read(sid) or start(sid)


def device():
    rec = current()
    return (rec.get('device') or device_of(rec['id'])) if rec else None


def set_device(session_id, name):
    return update(session_id, device=name or device_of(session_id)) is not None


def listing():
    out = []
    try:
        names = sorted(p.name[:-5] for p in root().iterdir() if p.name.endswith('.json') and not p.name.startswith('.'))
    except OSError:
        return out
    for n in names:
        rec = read(n)
        if rec:
            out.append(rec)
    return out


def end(session_id):
    try:
        path_of(session_id).unlink()
        return True
    except OSError:
        return False


# ------------------------------------------------------------------------------------------------ leaving
def keeper_name(session_id):
    return 'keep-' + session_id


KEEPER_DEVICE = 'keeper'   # the scope the keeper job lives in: never a device of anyone's, so stopping a device never stops its own keeper


def ensure_keeper(session_id, client_path):
    """start the session's keeper (a job of the member, under the member's own supervisor) unless one runs. -> True when one was started"""
    import frostline_svc as S
    held = S.current(S.scope_key(keeper_name(session_id), KEEPER_DEVICE))
    if held and held.get('state') not in S.TERMINAL:
        return False
    S.start(keeper_name(session_id), [sys.executable, '-B', os.path.abspath(__file__), '_keep', session_id, client_path], kind='job',
            device=KEEPER_DEVICE, ttl_s=S.MAX_TTL_S)
    return True


def _answer(stdout):
    with contextlib.suppress(ValueError, IndexError, AttributeError):
        o = json.loads(stdout.decode(errors='replace').strip().splitlines()[-1])
        return o if isinstance(o, dict) else {}
    return {}


def left_alone(answer):
    """the device's down stopped nothing of the session meant: another session runs there (not_current), or the one it read ended
    during the wait and a newer one runs there now (superseded_by). That device's services, jobs and saved data are the newer one's"""
    return bool(answer.get('not_current') or answer.get('superseded_by'))


def teardown(rec, client_path, say=lambda line: None, *, started_before=None, why=None, public_wrapper: bool = False):
    """the session's device goes down (the member's own `down`: its session-tied jobs, shared services, the source checkout) and
    every service and job of the device stops. -> (exit code, stopped services, the down's answer)

    down-by-session (release B8's "stop requested" kill): the keeper passes STARTED_BEFORE (when its connection left), so the down
    is limited to a device session that began before that. A session started on the device after that (a CLI caller of the same
    FROSTLINE_SESSION, the next check of a script) is not this connection's to end: the service answers not_current (or
    superseded_by) and the device, its services and its saved data are left alone. `session end` passes none: the person means
    whatever runs on the session's device (REVIEW-1286 F3)."""
    import frostline_svc as S
    device = rec.get('device') or device_of(rec['id'])
    prefix = [client_path] if public_wrapper else [sys.executable, '-B', client_path]
    argv = [*prefix, '--device', device, 'down', '--json',
            '--why', why or 'session end: agent session %s' % rec['id']]
    if started_before is not None:
        argv += ['--started-before', repr(float(started_before))]
    done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=300,
                          env=dict(os.environ, FROSTLINE_SESSION=''))
    answer = _answer(done.stdout or b'')
    if left_alone(answer):
        say('session %s left: device %s runs session %s, which began after the connection left: left alone' % (
            rec['id'], device, answer.get('current') or answer.get('superseded_by')))
        return done.returncode, [], answer
    # REVIEW-1286 F5b: no session (or only the ended one) on the device: a service or job started after the connection left is a
    # newer caller's, and stays; so does the saved data, which a newer `up` may be staging for right now
    newer_caller = started_before is not None and (answer.get('already') or answer.get('error') == 'no-session')
    stopped = [x['name'] for x in S.stop_device(device, **({'before': started_before} if newer_caller else {}))]
    cleared = bool(rec.get('anon')) and not newer_caller
    if cleared:
        subprocess.run([*prefix, '--device', device, 'data', 'clear', '--all', '--json'], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, env=dict(os.environ, FROSTLINE_SESSION=''))
    say('session %s left: device %s down (exit %d), stopped %s%s' % (rec['id'], device, done.returncode, ', '.join(stopped) or 'no services',
                                                                  ', saved data cleared' if cleared else ''))
    return done.returncode, stopped, answer


def wait_exit(rec, timeout):
    """sleep up to TIMEOUT, returning the moment the connection's process ends (its pidfd), so the keeper stamps the leaving when
    it happens rather than on its next poll (REVIEW-1286 F1)"""
    fd = None
    with contextlib.suppress(AttributeError, OSError, TypeError, ValueError):
        fd = os.pidfd_open(int(rec.get('pid')))
    if fd is None:
        time.sleep(timeout)
        return
    try:
        select.select([fd], [], [], timeout)
    finally:
        os.close(fd)


def gone_since(rec, now):
    """when the connection left: the moment it said so itself (mark_left), else the moment the keeper saw its process gone"""
    left = rec.get('left_at') if rec.get('left_pid') == rec.get('pid') else None
    return round(min(left, now), 3) if isinstance(left, (int, float)) else round(now, 3)


def keep_loop(session_id, client_path, *, poll=1.0, clock=time.time, sleep=time.sleep, say=lambda line: None, wait=None):
    """the keeper: while the connection lives, nothing; when it has been gone for the grace, tear down and end the session.
    -> why it stopped: 'left', 'ended', 'kept' or 'cli'. WAIT(rec, seconds) waits while the connection lives (default: its pidfd,
    when SLEEP is the real one)"""
    if wait is None:
        wait = wait_exit if sleep is time.sleep else (lambda rec, seconds: sleep(seconds))
    while True:
        rec = read(session_id)
        if not rec:
            return 'ended'
        if rec.get('keep'):
            return 'kept'
        state = connected(rec)
        if state is None:
            return 'cli'   # no connection to watch: only `session end` ends it
        if state:
            if rec.get('gone_at'):
                update(session_id, gone_at=None)
        elif not rec.get('gone_at'):
            update(session_id, gone_at=gone_since(rec, clock()))
        elif clock() - rec['gone_at'] >= (rec.get('grace_s') or GRACE_DEFAULT_S):
            with locked(session_id):   # a reconnect in this instant wins
                again = read(session_id)
                if again and again.get('gone_at') and not connected(again) and not again.get('keep'):
                    teardown(again, client_path, say, started_before=again['gone_at'],
                             why='session keeper: agent session %s left (connection gone since %s)' % (session_id, again['gone_at']))
                    end(session_id)
                    return 'left'
        if state:
            wait(rec, poll)
        else:
            sleep(poll)


if __name__ == '__main__' and len(sys.argv) == 4 and sys.argv[1] == '_keep':
    sys.exit(0 if keep_loop(sys.argv[2], sys.argv[3], say=lambda line: print(line, flush=True)) in ('left', 'ended', 'kept', 'cli') else 1)
