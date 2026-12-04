"""The Python side of an agent session: one MCP connection = one session = its own device.

`frostline mcp` (the Go front) creates and ends sessions and hands its calls FROSTLINE_SESSION=ID. The session's device is
`a-<id>` until `up --device auto` records another one, so every call of the session that names no device goes to it. The
records are the caller's own files (0600, a folder of 0700) under the account's Frostline state, `STATE/sessions` (root()),
where the core reads them for its custody check."""
import contextlib
import fcntl
import json
import os
import re
from pathlib import Path

ENV = 'FROSTLINE_SESSION'
ID_RE = r'[0-9A-Za-z][0-9A-Za-z-]{0,13}'     # 'a-' + id must be a device name (16 characters at most)
DEVICE_PREFIX = 'a-'


class SessionError(ValueError):
    pass


def root():
    """session.Open: the sessions folder of the account's Frostline state (FROSTLINE_STATE, else ~/.local/state/frostline),
    or FROSTLINE_SESSION_SCOPE's folder under it. XDG_STATE_HOME is not asked: the core reads the same records."""
    state = os.environ.get('FROSTLINE_STATE') or str(Path.home() / '.local/state/frostline')
    base = Path(state).expanduser() / 'sessions'
    scope = os.environ.get('FROSTLINE_SESSION_SCOPE', '')
    if not scope:
        return base
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', scope):
        raise SessionError("FROSTLINE_SESSION_SCOPE is a scope name: letters, digits, '.', '_' and '-'")
    return base / 'scopes' / scope


def device_of(session_id):
    return DEVICE_PREFIX + session_id


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(ID_RE, value) is not None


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


def device():
    """the device of the session named by FROSTLINE_SESSION: its record's, else a-<id>; None without a session"""
    sid = os.environ.get(ENV)
    if not sid:
        return None
    if not valid_id(sid):
        raise SessionError('FROSTLINE_SESSION is a session id: letters, digits and hyphens, at most 14 characters')
    return (read(sid) or {}).get('device') or device_of(sid)


def set_device(session_id, name):
    return update(session_id, device=name or device_of(session_id)) is not None


def run_session() -> str:
    """the agent session a run acts for (FROSTLINE_SESSION, which the front checked), "" for a run of no session: a busy reply
    names only its own session's run (frostline_run.busy_result), and its artifacts are that session's
    (frostline_artifacts.list_artifacts)"""
    value = os.environ.get(ENV, '')
    return value if valid_id(value) else ''
