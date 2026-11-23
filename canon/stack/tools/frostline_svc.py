"""frostline_svc.py (agent-loop lane): the things an app needs around it, started by Frostline and still there for the next call.

    frostline svc up NAME [--ready http://127.0.0.1:PORT/path|port:N|log:REGEX] [--port auto|N] [--ttl S] [--session] [--env-file F] -- CMD ARGS...
    frostline svc up NAME | --all          a service the project file names (.frostline/project.yaml, `services:`)
    frostline svc status [NAME]            state, pid, port, time left, last log lines of one that ended
    frostline svc logs NAME [--tail N] [--grep RE]
    frostline svc down [NAME | --all]
    frostline job run NAME [--ttl S] [--env-file F] -- CMD ARGS...     one command to the end; frostline wait --for job:NAME

Why: agents wrote nohup/setsid launchers, done markers and poll loops for their backends, tunnels and builds (275 calls in 60 sessions in
a week) and lost takes when the backend died with their shell. Here a small supervisor owns the command: its own session and process
group, its output in a capped log, a readiness check, an expiry, and one stop that ends the whole group.

Ownership: everything runs as the account that asked (the single user or the team member), never as the service user. State is that
account's own: ~/.local/state/frostline/jobs/NAME/{job.json,log}, 0700 and 0600. No systemd unit, no sudo. The installed `frostline` is
the client and runs as the caller; this module is loaded there (the service user cannot read a member's home).

Scope: a service or job belongs to the device that started it (`--device NAME`; the default device when none is named), so two agents
of one account on two devices get two services, never each other's. A project may mark a service `shared: true` (one Metro for several
devices): it is started once per account and project, counted by the devices that use it, and stopped when the last of them goes down.
State: jobs/KEY/ with KEY = NAME@DEVICE (device) or NAME@@HASH (shared); a job started before this scoping keeps its plain NAME folder.

Every way a job ends is written to job.json: exited (code), stopped (reason: down, session, ttl), not-ready (log tail), failed (could not
start), dead (the supervisor was killed, or the box restarted). A job never outlives its expiry: the session's, else 4 hours.
"""
import argparse
import contextlib
import ctypes
import fcntl
import json
import os
import pwd
import random
import re
import secrets as _secrets
import select
import shlex
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$')
KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,47}(@@?[A-Za-z0-9][A-Za-z0-9._-]{0,63})?$')   # NAME, NAME@DEVICE or NAME@@HASH
USER_GRACE_S = 120        # a device that joined a shared service this recently is not judged by the device table yet
TERMINAL = ('exited', 'stopped', 'not-ready', 'failed', 'dead')
DEFAULT_TTL_S = 4 * 3600
MAX_TTL_S = 24 * 3600
READY_TIMEOUT_S = 60.0
LOG_CAP = 16 << 20        # the log keeps its most recent 8 to 16 MB
LOG_KEEP = 8 << 20
TAIL_LINES = 20
STOP_GRACE_S = 5.0
SESSION_SLACK_S = 60
MAX_JOB_BYTES = 64 << 10
MIN_SECRET = 4            # values shorter than this are not worth hiding (and would hide ordinary text)
READ_CHUNK = 1 << 16
INSTALL_MARK = '/opt/frostline/bin/frostline'   # present on an installed box
ACCOUNT_FILE = '/etc/frostline/user'   # the install's own record of the service account (install.sh --user NAME)
TOKEN_ENV = 'FROSTLINE_JOB_TOKEN'
PORT_LOW, PORT_HIGH = 20000, 32000


class SvcError(Exception):
    def __init__(self, kind, message, **extra):
        super().__init__(message)
        self.kind, self.message, self.extra = kind, message, extra


# ------------------------------------------------------------------------------------------------ files

def jobs_root(create=False):
    base = os.environ.get('XDG_STATE_HOME') or os.path.join(os.path.expanduser('~'), '.local', 'state')
    root = Path(base) / 'frostline' / 'jobs'
    if create:
        os.makedirs(root, mode=0o700, exist_ok=True)
        st = os.lstat(root)
        if st.st_uid != os.getuid() or (st.st_mode & 0o077):
            if st.st_uid != os.getuid():
                raise SvcError('permission', '%s belongs to another account' % root)
            os.chmod(root, 0o700)
    return root


def job_dir(name):
    """the folder of a job KEY (see scope_key). A plain NAME is the job from before the scoping, else the default device's"""
    if not KEY_RE.match(name or ''):
        raise SvcError('usage', 'a job name is letters, digits, . _ - (at most 48), starting with a letter or digit', next='frostline help svc')
    d = jobs_root() / name
    if '@' not in name and not os.path.lexists(d) and os.path.isdir(jobs_root() / (name + '@default')):
        return jobs_root() / (name + '@default')
    return d


def scope_key(name, device=None, project_root=None):
    """the key a job is kept under: NAME@DEVICE for a device's own, NAME@@HASH for a project's shared one (one per project folder)"""
    if not NAME_RE.match(name or ''):
        raise SvcError('usage', 'a job name is letters, digits, . _ - (at most 48), starting with a letter or digit', next='frostline help svc')
    if project_root:
        import hashlib
        return '%s@@%s' % (name, hashlib.sha256(os.path.realpath(project_root).encode()).hexdigest()[:10])
    return '%s@%s' % (name, device or 'default')


def find_key(name, device=None, project_root=None):
    """the key of the job a person means by NAME: this device's own, else the project's shared one, else one from before the scoping;
    the device's own key when there is none (so the error and a new start name it)"""
    own = scope_key(name, device)
    for key in (own, scope_key(name, None, project_root) if project_root else None, name):
        if key and os.path.isdir(jobs_root() / key):
            return key
    return own


def read_job(name):
    path = job_dir(name) / 'job.json'
    try:
        st = os.lstat(path)
        if not stat_is_file(st) or st.st_uid != os.getuid() or st.st_size > MAX_JOB_BYTES:
            return None
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def stat_is_file(st):
    import stat
    return stat.S_ISREG(st.st_mode)


def write_job(name, job):
    d = job_dir(name)
    tmp = d / ('job.json.%d' % os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(job, f)
    os.replace(tmp, d / 'job.json')


def boot_id(_cache={}):
    if 'v' in _cache:
        return _cache['v']
    try:
        _cache['v'] = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        return _cache['v']
    except OSError:
        return ''


def proc_start(pid):
    """the start time of PID in clock ticks since boot (field 22 of /proc/PID/stat), None when there is no such process"""
    try:
        text = Path('/proc/%d/stat' % pid).read_text()
        fields = text[text.rindex(')') + 2:].split()
        return None if fields[0] == 'Z' else int(fields[19])   # a zombie is gone: only its parent has not noticed yet
    except (OSError, ValueError, IndexError):
        return None


def alive(ident):
    """ident = {'pid', 'start'}: that very process (not a later one that reused the number) still runs"""
    try:
        return bool(ident) and proc_start(int(ident['pid'])) == ident['start']
    except (TypeError, ValueError, KeyError):
        return False


def ident_of(pid):
    return {'pid': pid, 'start': proc_start(pid)}


# ------------------------------------------------------------------------------------------------ reading the table

def current(name):
    """the job NAME as it is now: the file, with a dead supervisor noticed"""
    job = read_job(name)
    if job is None:
        return None
    starting = job.get('state') == 'starting' and not job.get('supervisor') and time.time() - job.get('created', 0) < 15
    if job.get('state') not in TERMINAL and not starting and not alive(job.get('supervisor')):
        job = dict(job, state='dead', reason='box restarted' if job.get('boot') and job['boot'] != boot_id() else 'its supervisor is gone',
                   ended=job.get('ended') or time.time())
    return job


KEEP_ENDED_S = 24 * 3600


def names():
    try:
        return sorted(p.name for p in jobs_root().iterdir() if p.is_dir() and KEY_RE.match(p.name))
    except OSError:
        return []


def prune():
    """remove the record of a job that ended more than a day ago"""
    import shutil
    for n in names():
        job = current(n)
        if job and job.get('state') in TERMINAL and time.time() - (job.get('ended') or job.get('created') or time.time()) > KEEP_ENDED_S:
            shutil.rmtree(job_dir(n), ignore_errors=True)


def public(job, now=None):
    """what an agent is told about a job (no environment, nothing from the secrets)"""
    now = time.time() if now is None else now
    out = {k: job.get(k) for k in ('name', 'kind', 'state', 'reason', 'argv', 'cwd', 'port', 'ready_spec', 'ready_s', 'exit_code',
                                   'session', 'pid', 'listening', 'exposed', 'reaped') if job.get(k) is not None}
    if job.get('started'):
        out['age_s'] = round(now - job['started'], 1)
    if job.get('state') not in TERMINAL and job.get('expires'):
        out['expires_in_s'] = max(0, round(job['expires'] - now))
    if job.get('tail'):
        out['tail'] = job['tail']
    key = job.get('key') or job['name']
    if job.get('scope') == 'shared':
        out['scope'] = 'shared'
        out['devices'] = [u['device'] for u in read_users(key)]
    else:
        out['scope'] = 'device'
        if job.get('device'):
            out['device'] = job['device']
    out['log'] = str(job_dir(key) / 'log')
    return out


# ------------------------------------------------------------------------------------------------ shared services: who uses them

def read_users(key):
    try:
        path = job_dir(key) / 'users.json'
        st = os.lstat(path)
        if not stat_is_file(st) or st.st_uid != os.getuid() or st.st_size > MAX_JOB_BYTES:
            return []
        rows = json.loads(path.read_text())
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get('device'), str)]
    except (OSError, ValueError, TypeError):
        return []


def write_users(key, rows):
    d = job_dir(key)
    tmp = d / ('users.json.%d' % os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(rows, f)
    os.replace(tmp, d / 'users.json')


def _prune_users(rows, keep, live):
    """drop a device that is not up any more (not one that joined moments ago, nor KEEP, the caller)"""
    if live is None:
        return rows
    try:
        up = set(live() if callable(live) else live)
    except (OSError, ValueError, TypeError):
        return rows
    now = time.time()
    return [r for r in rows if r['device'] == keep or r['device'] in up or now - r.get('since', 0) < USER_GRACE_S]


def join_shared(key, device, live=None):
    """DEVICE starts using the live shared service KEY: counted once. Returns the job, or None when it is not running (start it)"""
    jobs_root(create=True)
    with start_lock(key, wait=READY_TIMEOUT_S + 30):   # behind a start in progress
        job = current(key)
        if not job or job.get('state') in TERMINAL or job.get('scope') != 'shared':
            return None
        rows = _prune_users(read_users(key), device, live)
        if device not in [r['device'] for r in rows]:
            rows.append({'device': device, 'since': time.time()})
        write_users(key, rows)
        return job


def await_up(key, timeout=READY_TIMEOUT_S + 15):
    """the shared service KEY as it is once the start another device began is over: up, or the reason it is not"""
    limit = time.time() + timeout
    while True:
        got = current(key) or {}
        state = got.get('state')
        if state in ('ready', 'running') and got.get('pid'):
            return public(got)
        if state in TERMINAL:
            raise SvcError(state, '%s %s%s' % (got.get('name', key), state, (': ' + got['reason']) if got.get('reason') else ''),
                           job=public(got), next='frostline svc logs %s   (the command\'s own output)' % got.get('name', key))
        if time.time() >= limit:
            raise SvcError('timeout', '%s did not start within %d s' % (got.get('name', key), timeout), job=public(got) if got else None,
                           next='frostline svc status')
        time.sleep(0.1)


def release_shared(key, device, live=None):
    """DEVICE stops using the shared service KEY; the last one out stops it. Returns (job as it is now, stopped: bool), or (None, False)"""
    with start_lock(key, wait=READY_TIMEOUT_S + 30):
        job = current(key)
        if not job or job.get('scope') != 'shared':
            return None, False
        rows = [r for r in _prune_users(read_users(key), device, live) if r['device'] != device]
        if job.get('state') in TERMINAL:
            write_users(key, rows)
            return job, False
        if rows:
            write_users(key, rows)
            return job, False
        write_users(key, [])
    return (stop(key, 'last-device') or job), True


# ------------------------------------------------------------------------------------------------ the supervisor

def _pdeathsig():
    """in the child: die with the supervisor (so a killed supervisor cannot leave an unowned command running)"""
    try:
        ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL)   # PR_SET_PDEATHSIG
    except OSError:
        pass


class Log:
    """the output of the command, secrets hidden, kept to its most recent LOG_KEEP..LOG_CAP bytes.
    Masking is on the whole stream, longest value first (a value that is part of another cannot leave the rest of it), over a buffer that
    carries over: the tail of what was written is held back, unmasked, only while it could be the start of a secret (a longer one than a
    value it already equals) that the next bytes finish."""

    def __init__(self, path, secrets):
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        self.secrets = sorted({s.encode() for s in secrets if len(s) >= MIN_SECRET}, key=lambda b: (-len(b), b))
        self.size = 0
        self.tail = []
        self.line = ''        # the line being written, for the tail
        self.held = b''       # what could still become a secret
        self.recent = ''      # the last 64 KiB as text, for log: readiness

    def mask(self, data):
        for s in self.secrets:
            data = data.replace(s, b'***')
        return data

    def hold(self, data):
        """how many bytes at the end of DATA are the start of some secret (so the next bytes may complete it)"""
        keep = 0
        for s in self.secrets:
            for k in range(min(len(s) - 1, len(data)), keep, -1):
                if data.endswith(s[:k]):
                    keep = k
                    break
        return keep

    def feed(self, data, final=False):
        buf = self.held + data
        cut = 0 if final else self.hold(buf)   # decided on the raw bytes: a shorter secret that is the start of a longer one must not be masked early
        self.held = buf[len(buf) - cut:] if cut else b''
        out = self.mask(buf[:len(buf) - cut] if cut else buf)
        if not out:
            return
        os.write(self.fd, out)
        self.size += len(out)
        text = out.decode('utf-8', 'replace')
        self.recent = (self.recent + text)[-READ_CHUNK:]
        lines = (self.line + text).split('\n')
        self.line = lines.pop()[-300:]
        self.tail = (self.tail + [x[:300] for x in lines])[-TAIL_LINES:]
        if self.size > LOG_CAP:
            self.trim()

    def finish(self):
        self.feed(b'', final=True)
        if self.line:
            self.tail = (self.tail + [self.line])[-TAIL_LINES:]
            self.line = ''

    def trim(self):
        os.lseek(self.fd, -LOG_KEEP, os.SEEK_END)
        keep = os.read(self.fd, LOG_KEEP)
        keep = keep[keep.find(b'\n') + 1:]
        os.ftruncate(self.fd, 0)
        os.lseek(self.fd, 0, os.SEEK_SET)
        os.write(self.fd, keep)
        self.size = len(keep)


def split_ready(spec):
    """(kind, argument) of a readiness spec: http://127.0.0.1:PORT/path (or http:http://...), port:N, log:REGEX"""
    spec = spec or ''
    if spec.startswith(('http://', 'https://')):
        return 'http', spec
    kind, sep, arg = spec.partition(':')
    return (kind, arg) if sep else ('', '')


# ------------------------------------------------------------------------------------------------ the account, the tree, the ports

def service_account():
    """the kit's service account, from the install's own record (install.sh --user NAME), not from a literal name"""
    try:
        return Path(ACCOUNT_FILE).read_text().strip() or None
    except OSError:
        return None


def refuse_service_account():
    """svc and job start commands as the account that asked. Never as root, and never as the kit's service account: it can read every
    member's staged files and device data, and a job run there would be run with those rights. Every entry path calls this (the CLI,
    the installed client, MCP through either), and the answer does not depend on an environment variable sudo resets."""
    uid = os.geteuid()
    if uid == 0:
        raise SvcError('usage', 'svc and job run as you, not as root: leave out sudo', next='frostline help svc')
    problem = account_record_problem()
    if problem:
        raise SvcError('usage', 'svc and job will not start: %s' % problem, next='frostline doctor')
    names = {service_account() or 'frostline', 'frostline'} | ({os.environ['FROSTLINE_SERVICE_USER']} if os.environ.get('FROSTLINE_SERVICE_USER') else set())
    for n in sorted(names):
        try:
            if pwd.getpwnam(n).pw_uid == uid:
                raise SvcError('usage', 'svc and job run as you, not as the Frostline service account (%s): run frostline from your own account' % n,
                               next='frostline help svc')
        except KeyError:
            pass


def account_record_problem():
    """why the install's own record of the service account cannot be trusted, or '' when it can. Fails CLOSED: on an installed box the
    record must exist, be readable, be a name, and name an account that exists; otherwise the guard cannot tell the service account
    from a member, and nothing is started. A box with no install (a laptop, a dev checkout) has no record and is not asked for one."""
    if not os.path.exists(INSTALL_MARK) and not os.path.lexists(ACCOUNT_FILE):
        return ''
    try:
        text = Path(ACCOUNT_FILE).read_text().strip()
    except FileNotFoundError:
        return '%s is missing on an installed box, so the service account cannot be told from yours (reinstall, or run the installer with --user NAME)' % ACCOUNT_FILE
    except OSError as e:
        return '%s cannot be read (%s)' % (ACCOUNT_FILE, e.strerror or e)
    if not text:
        return '%s is empty' % ACCOUNT_FILE
    try:
        pwd.getpwnam(text)
    except KeyError:
        return '%s names %r, which is not an account on this box' % (ACCOUNT_FILE, text[:40])
    return ''


def proc_fields(pid):
    """(state, ppid, pgrp, session, start) of PID from /proc/PID/stat, None when there is no such process"""
    try:
        text = Path('/proc/%d/stat' % pid).read_text()
        f = text[text.rindex(')') + 2:].split()
        return f[0], int(f[1]), int(f[2]), int(f[3]), int(f[19])
    except (OSError, ValueError, IndexError):
        return None


def my_pids():
    uid = os.getuid()
    out = []
    try:
        entries = os.listdir('/proc')
    except OSError:
        return out
    for e in entries:
        if e.isdigit():
            try:
                if os.stat('/proc/' + e).st_uid == uid:
                    out.append(int(e))
            except OSError:
                pass
    return out


def has_token(pid, token):
    try:
        with open('/proc/%d/environ' % pid, 'rb') as f:
            data = f.read(1 << 17)
    except OSError:
        return False
    return ('%s=%s\0' % (TOKEN_ENV, token)).encode() in data + b'\0'


def tree_members(job):
    """[(pid, start)] of every process of yours that belongs to JOB: it carries the job's token in its environment, or it is in the
    session the command started, or it descends from the supervisor or from such a process. The last test is what catches a daemon that
    clears its environment AND starts a new session (`setsid env -i ...`): nothing it carries says whose it is, but the supervisor is
    the child subreaper, so when its parent exits it is adopted by the supervisor, and a walk down from the supervisor finds it. After
    a SIGKILLed supervisor that walk has nothing to start from (the orphan goes to init), and only the first two tests remain; `status`
    says so. A session is the command's pid: when that pid now belongs to some other process, the session is not trusted (a reused
    pid); the token still is. The supervisor and this process are not members."""
    token = job.get('token')
    child = job.get('child') or {}
    leader = child.get('pid')
    session_ok = False
    if leader:
        lf = proc_fields(int(leader))
        session_ok = lf is None or lf[4] == child.get('start')
    sup = job.get('supervisor') or {}
    sup_pid = sup.get('pid')
    skip = {os.getpid(), sup_pid}
    rows = {}
    for pid in my_pids():
        f = proc_fields(pid)
        if f and f[0] != 'Z':
            rows[pid] = f
    seeds = set()
    for pid, f in rows.items():
        if pid in skip:
            continue
        if (session_ok and f[3] == leader and f[4] >= (child.get('start') or 0)) or (token and has_token(pid, token)):
            seeds.add(pid)
    roots = set(seeds)
    sup_row = rows.get(int(sup_pid)) if sup_pid else None
    if sup_row and sup_row[4] == sup.get('start'):   # the supervisor itself, not a process that got its pid
        roots.add(int(sup_pid))
    found = set(seeds)
    frontier = roots
    while frontier:
        nxt = set()
        for pid, f in rows.items():
            if f[1] in frontier and pid not in found and pid not in skip:
                found.add(pid)
                nxt.add(pid)
        frontier = nxt
    return [(pid, rows[pid][4]) for pid in sorted(found)]


def kill_members(members, grace=STOP_GRACE_S):
    """end every (pid, start): TERM, a wait, KILL. A pid whose start time is not the recorded one is another process and is left alone"""
    def send(sig):
        for pid, start in members:
            if proc_start(pid) == start:
                try:
                    os.kill(pid, sig)
                except (ProcessLookupError, PermissionError):
                    pass
    if not members:
        return 0
    send(signal.SIGTERM)
    end = time.time() + grace
    while time.time() < end and any(proc_start(pid) == start for pid, start in members):
        time.sleep(0.05)
    send(signal.SIGKILL)
    time.sleep(0.05)
    return len(members)


def listening(members):
    """[(address, port)] of the TCP sockets in LISTEN state that belong to MEMBERS (from /proc/net/tcp and tcp6 and the members' fds)"""
    inodes = set()
    for pid, _ in members:
        try:
            for fd in os.listdir('/proc/%d/fd' % pid):
                try:
                    link = os.readlink('/proc/%d/fd/%s' % (pid, fd))
                except OSError:
                    continue
                if link.startswith('socket:['):
                    inodes.add(link[8:-1])
        except OSError:
            continue
    out = []
    if not inodes:
        return out
    for table, v6 in (('/proc/net/tcp', False), ('/proc/net/tcp6', True)):
        try:
            rows = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            f = row.split()
            if len(f) > 9 and f[3] == '0A' and f[9] in inodes:
                addr, _, port = f[1].partition(':')
                if v6:
                    ip = '::' if set(addr) == {'0'} else ('::1' if addr == '00000000000000000000000001000000' else 'v6:' + addr)
                else:
                    ip = '.'.join(str(int(addr[i:i + 2], 16)) for i in (6, 4, 2, 0))
                out.append((ip, int(port, 16)))
    return sorted(set(out))


def exposed(ports):
    return [(a, p) for a, p in ports if a in ('0.0.0.0', '::')]


def ready_port(kind, arg):
    try:
        if kind == 'port':
            return int(arg)
        if kind == 'http':
            u = urllib.parse.urlsplit(arg)
            return u.port or (443 if u.scheme == 'https' else 80)
    except ValueError:
        return None
    return None


def check_ready(spec, log, owned=None):
    """True when the readiness SPEC holds now. For port: and http: the port must be one the job's own processes listen on (OWNED: a list
    of (address, port)): another account's or another service's listener answering is not this service ready"""
    kind, arg = split_ready(spec)
    if kind in ('port', 'http') and owned is not None and ready_port(kind, arg) not in {p for _, p in owned}:
        return False
    try:
        if kind == 'http':
            with urllib.request.urlopen(arg, timeout=2) as r:   # noqa: S310 - the caller's own URL, on this machine
                return 200 <= r.status < 400
        if kind == 'port':
            with socket.create_connection(('127.0.0.1', int(arg)), timeout=1):
                return True
        if kind == 'log':
            return re.search(arg, log.recent) is not None
    except urllib.error.HTTPError as e:
        return 200 <= e.code < 400
    except (OSError, ValueError, re.error):
        return False
    return False


def parse_ready(spec):
    kind, arg = split_ready(spec)
    if kind not in ('http', 'port', 'log') or not arg:
        raise SvcError('usage', 'readiness is http://127.0.0.1:PORT/path, port:N or log:REGEX (got %r)' % spec, next='frostline help svc')
    if kind == 'http':
        if not re.match(r'^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)', arg):
            raise SvcError('usage', 'an http readiness check looks at this machine only: http://127.0.0.1:PORT/path', next='frostline help svc')
    elif kind == 'port':
        if not arg.isdigit() or not 0 < int(arg) < 65536:
            raise SvcError('usage', 'port:N takes a port number', next='frostline help svc')
    else:
        try:
            re.compile(arg)
        except re.error as e:
            raise SvcError('usage', 'log:REGEX is not a regular expression: %s' % e, next='frostline help svc') from None
    return spec


# ------------------------------------------------------------------------------------------------ the supervisor

def supervise(dirpath):
    """the supervisor: read the start request from stdin, run the command, keep job.json true until it ends and its whole tree is gone"""
    request = json.loads(sys.stdin.read())
    name = request['name']
    job = read_job(name) or {}
    job.update(supervisor=ident_of(os.getpid()), boot=boot_id())
    stop = {'reason': None}

    def on_term(signum, frame):
        stop['reason'] = stop['reason'] or 'down'
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:   # what a command leaves behind (a child whose parent exited) comes to this supervisor, which ends it with the rest
        ctypes.CDLL(None, use_errno=True).prctl(36, 1)   # PR_SET_CHILD_SUBREAPER
    except OSError:
        pass
    log = Log(os.path.join(dirpath, 'log'), request.get('secrets') or [])

    def save(**kw):
        job.update(kw)
        job['tail'] = log.tail[-TAIL_LINES:] if job.get('state') in TERMINAL else job.get('tail')
        write_job(name, job)
    env = dict(request['env'], **{TOKEN_ENV: request['token']})
    try:
        child = subprocess.Popen(request['argv'], cwd=request.get('cwd') or None, env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True, preexec_fn=_pdeathsig)
    except (OSError, ValueError) as e:
        save(state='failed', reason='could not start: %s' % (getattr(e, 'strerror', None) or e), ended=time.time())
        return 0
    os.set_blocking(child.stdout.fileno(), False)
    t0 = time.time()
    save(state='running', pid=child.pid, child=ident_of(child.pid), started=t0)
    spec, deadline = request.get('ready'), t0 + float(request.get('ready_timeout') or READY_TIMEOUT_S)
    ready = spec is None
    next_check = 0.0
    end = None
    while True:
        r, _, _ = select.select([child.stdout], [], [], 0.25)
        if r:
            try:
                data = os.read(child.stdout.fileno(), READ_CHUNK)
            except BlockingIOError:
                data = None
            if data:
                log.feed(data)
        code = child.poll()
        now = time.time()
        if code is not None:
            end = ('exited', code)
            break
        if stop['reason']:
            try:   # `stop` writes why before it signals (down, session)
                why = (Path(dirpath) / 'stop').read_text().strip()[:40]
            except OSError:
                why = ''
            end = ('stopped', why or stop['reason'])
            break
        if now >= job.get('expires', now + 1):
            end = ('stopped', 'ttl')
            break
        if not ready and now >= next_check:
            next_check = now + 0.5
            owned = listening(tree_members(job)) if split_ready(spec)[0] in ('port', 'http') else None
            if check_ready(spec, log, owned):
                ready = True
                ports = listening(tree_members(job))
                save(state='ready', ready_s=round(now - t0, 2), listening=[{'addr': a, 'port': p} for a, p in ports],
                     exposed=bool(exposed(ports)))
            elif now >= deadline:
                end = ('not-ready', 'not ready after %g s' % (now - t0))
                break
    if end[0] != 'exited':
        _kill_group(child)
    try:   # what the command wrote last
        while True:
            data = os.read(child.stdout.fileno(), READ_CHUNK)
            if not data:
                break
            log.feed(data)
    except (BlockingIOError, OSError):
        pass
    log.finish()
    reaped = end_tree(job)   # on every way out, exit included: nothing the command started outlives it
    extra = {'reaped': reaped} if reaped else {}
    if end[0] == 'exited':
        code = end[1]
        save(state='exited', exit_code=code, reason=('signal %d' % -code) if code < 0 else None, ended=time.time(), **extra)
    else:
        save(state=end[0], reason=end[1], exit_code=child.poll(), ended=time.time(), **extra)
    return 0


def end_tree(job):
    """end whatever of the job is left (its group and session, everything carrying its token, anything that came to this supervisor
    as a subreaper) and collect the dead; returns how many were ended"""
    members = tree_members(job)
    n = kill_members(members)
    try:
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass
    except ChildProcessError:
        pass
    return n


def _kill_group(child):
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    t = time.time() + STOP_GRACE_S
    while time.time() < t and child.poll() is None:
        time.sleep(0.05)
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        child.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


# ------------------------------------------------------------------------------------------------ the caller's side

def free_port():
    """a free port below the kernel's own range for outgoing connections (the ephemeral range is where other programs' sockets live)"""
    low, high = PORT_LOW, PORT_HIGH
    try:
        first = int(Path('/proc/sys/net/ipv4/ip_local_port_range').read_text().split()[0])
        high = min(high, first - 1)
    except (OSError, ValueError, IndexError):
        pass
    for _ in range(100):
        port = random.randint(low, high)
        try:
            with socket.socket() as s:
                s.bind(('127.0.0.1', port))
            return port
        except OSError:
            continue
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def read_env_file(path):
    """(KEY=VALUE pairs of a mode-600 file of yours, the numbers of the lines that were not understood). `export KEY=value` is understood.
    The values are secrets (hidden from the log)"""
    p = Path(path).expanduser()
    try:
        st = os.stat(p)
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise SvcError('usage', 'env file %s must be yours and mode 600 (chmod 600 %s): it holds secrets' % (p, p), next='chmod 600 %s' % p)
        text = p.read_text()
    except OSError as e:
        raise SvcError('usage', 'cannot read the env file %s: %s' % (p, e.strerror or e), next='frostline help svc') from None
    env, skipped = {}, []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[7:].lstrip()
        k, sep, v = line.partition('=')
        k = k.strip()
        if sep and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k):
            env[k] = v.strip().strip('\'"')
        else:
            skipped.append(n)
    return env, skipped


@contextlib.contextmanager
def start_lock(name, wait=0.0):
    """one start of NAME at a time: a second one is refused plainly instead of racing the first on its files. WAIT seconds: a device
    that joins a shared service queues behind the start in progress (and then finds it running)"""
    path = jobs_root() / (name + '.lock')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        limit = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= limit:
                    raise SvcError('running', '%s is already starting' % name, next='frostline svc status %s' % name) from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def start(name, argv, *, kind='svc', cwd=None, ready=None, ready_timeout=READY_TIMEOUT_S, ttl_s=None, port=None, session=None,
          env_file=None, multi_user=False, wait_ready=True, device=None, scope='device', project_root=None, users=None, metro=False, extra_env=None):
    """start NAME and return its public record once it is running (a job) or ready (a service with a check). A start that fails leaves
    nothing running."""
    refuse_service_account()
    key = scope_key(name, device, project_root if scope == 'shared' else None)
    d = job_dir(key)
    if not argv:
        raise SvcError('usage', 'say what to run after --: frostline %s up NAME -- COMMAND ARGS' % ('svc' if kind == 'svc' else 'job'), next='frostline help svc')
    ttl_s = DEFAULT_TTL_S if ttl_s is None else float(ttl_s)
    if not 1 <= ttl_s <= MAX_TTL_S:
        raise SvcError('usage', '--ttl takes 1 to %d seconds' % MAX_TTL_S, next='frostline help svc')
    env = dict(os.environ)
    if metro:
        env.setdefault('EXPO_UNSTABLE_BONJOUR', '0')
    env.update(extra_env or {})   # dev's --backend: the variable the project file names (the project's own commands read it)
    secrets_, warnings = [], []
    if env_file:   # read first: a missing or open file is refused before the previous run's record is touched
        extra, skipped = read_env_file(env_file)
        env.update(extra)
        secrets_ = list(extra.values())
        if skipped:
            warnings.append('env file lines not understood (KEY=value or export KEY=value): %s' % ', '.join(str(n) for n in skipped[:10]))
    if port == 'auto':
        port = free_port()
    if port:
        env['PORT'] = str(port)
        argv = [a.replace('${PORT}', str(port)) for a in argv]
        if ready:
            ready = ready.replace('${PORT}', str(port))
    env.setdefault('HOST', '127.0.0.1')   # most dev servers read it; the answer says when one listens on every interface anyway
    if ready is not None:
        parse_ready(ready)
    jobs_root(create=True)
    os.makedirs(d, mode=0o700, exist_ok=True)
    token = _secrets.token_hex(8)
    with start_lock(key):
        old = current(key)
        if old and old.get('state') not in TERMINAL:
            raise SvcError('running', '%s is already %s (pid %s)' % (name, old['state'], old.get('pid')),
                           next='frostline svc down %s   (then up again), or frostline svc status %s' % (name, name))
        for stale in ('log', 'job.json', 'stop', 'users.json'):
            try:
                os.unlink(d / stale)
            except OSError:
                pass
        now = time.time()
        job = {'name': name, 'kind': kind, 'state': 'starting', 'argv': argv, 'cwd': str(cwd or os.getcwd()), 'port': port, 'ready_spec': ready,
               'session': session, 'created': now, 'expires': now + ttl_s, 'owner_uid': os.getuid(), 'token': token,
               'key': key, 'scope': scope, 'device': None if scope == 'shared' else (device or 'default')}
        if scope == 'shared':
            job['project'] = os.path.realpath(project_root)
            write_users(key, [{'device': u, 'since': now} for u in (users or [])])
        write_job(key, job)
        request = {'name': key, 'argv': argv, 'cwd': job['cwd'], 'env': env, 'secrets': secrets_, 'ready': ready, 'ready_timeout': ready_timeout,
                   'token': token}
        p = subprocess.Popen([sys.executable, '-B', os.path.abspath(__file__), '_supervise', str(d)], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
        p.stdin.write(json.dumps(request).encode())
        p.stdin.close()
    try:
        limit = time.time() + 15 + (ready_timeout if ready and wait_ready else 0)
        while time.time() < limit:
            got = current(key) or {}
            state = got.get('state')
            if state in TERMINAL or state == 'ready' or (state == 'running' and (not ready or not wait_ready)):
                break
            time.sleep(0.1)
        got = current(key) or job
        out = public(got)
        if got.get('state') in ('not-ready', 'failed', 'dead') or (got.get('state') == 'exited' and kind == 'svc'):
            raise SvcError(got['state'], '%s %s%s' % (name, got['state'], (': ' + got['reason']) if got.get('reason') else ''),
                           job=out, next='frostline svc logs %s   (the command\'s own output)' % name)
        if got.get('state') == 'starting':
            raise SvcError('timeout', '%s did not start within 15 s' % name, job=out, next='frostline svc status %s' % name)
    except BaseException:
        stop(key, 'start-failed')   # nothing is left running by a start that reported a failure
        raise
    if warnings:
        out['warnings'] = warnings
    if multi_user and kind == 'svc':
        out['shared_port'] = ('other accounts on this box can reach what this service listens on (127.0.0.1 is shared by every account; '
                              'an address of 0.0.0.0 is also open to the network): give the service its own token if it holds data')
    if got.get('exposed'):
        out['exposed'] = 'listening on all interfaces (%s): other machines on the network can connect; bind it to 127.0.0.1 (HOST is set to it for you)' % \
            ', '.join('%s:%s' % (x['addr'], x['port']) for x in got['listening'] if x['addr'] in ('0.0.0.0', '::'))
    return out


def stop(name, reason='down'):
    """stop NAME (a process of yours) and everything it started, wait for its end to be written. Returns the job as it ended, or None
    when it was not running and nothing of it was left (a job that ended but left processes behind is returned, with `reaped`)"""
    job = current(name)
    if not job:
        return None
    was_live = job.get('state') not in TERMINAL
    if was_live:
        sup = job.get('supervisor')
        if alive(sup):
            try:
                fd = os.open(job_dir(name) / 'stop', os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, 'w') as f:
                    f.write(reason)
            except OSError:
                pass
            try:
                os.kill(int(sup['pid']), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        limit = time.time() + STOP_GRACE_S + 4
        got = None
        while time.time() < limit:
            got = current(name)
            if got and got.get('state') in TERMINAL:
                break
            time.sleep(0.1)
        else:
            got = None
        if got is None:   # the supervisor did not answer: its processes are ended from here
            if alive(sup):
                try:
                    os.kill(int(sup['pid']), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            time.sleep(0.2)
            got = current(name) or job
            if got.get('state') not in TERMINAL:
                got = dict(got, state='stopped', reason=reason)
        job = got
    left = tree_members(job)   # whatever is still there: a killed supervisor leaves its command's tree, an exit can leave a child
    n = kill_members(left)
    if not was_live and not n:
        return None
    return dict(job, reaped=(job.get('reaped') or 0) + n) if n else job


def _since(job, before):
    """REVIEW-1286 F5b: with BEFORE (the session keeper's: when its connection left), only what began before it is that
    connection's; a job, a service or a shared-service use started later is a newer caller's of the same device"""
    return before is None or (job.get('created') or 0) <= before


def stop_session(device, live=None, before=None):
    """`frostline down`: stop every job tied to this device, and let go of the shared services it used (the last one out stops them)"""
    out = []
    for n in names():
        job = current(n)
        if not job or job.get('state') in TERMINAL:
            continue
        if job.get('scope') == 'shared':
            if any(u['device'] == device and (before is None or u.get('since', before + 1) <= before) for u in read_users(n)):
                got, stopped = release_shared(n, device, live)
                if stopped:
                    out.append(public(got))
        elif job.get('session') == device and _since(job, before):
            out.append(public(stop(n, 'session') or job))
    return out


def stop_device(device, live=None, before=None):
    """an agent session left: stop every service and job of this device (they belong to it, #1027), and let go of the shared services it used
    (the last one out stops them). -> the public records of what was stopped"""
    out = stop_session(device, live, before)
    for n in names():
        job = current(n)
        if job and job.get('state') not in TERMINAL and job.get('scope') != 'shared' and job.get('device') == device and _since(job, before):
            out.append(public(stop(n, 'session-left') or job))
    return out


def tail_log(name, lines=40, grep=None):
    path = job_dir(name) / 'log'
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - (1 << 20)))
            text = f.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return []
    if grep:
        rx = re.compile(grep)
        text = [x for x in text if rx.search(x)]
    return text[-lines:]


def wait(name, timeout):
    """wait for job NAME: an ended job (its exit code and tail), a service until it is ready or ended"""
    limit = time.time() + timeout
    seen = None
    while True:
        job = current(name)
        if job is None:
            raise SvcError('not-found', 'no job called %s' % name, next='frostline svc status')
        seen = job
        done = job.get('state') in TERMINAL or (job.get('kind') == 'svc' and job.get('state') == 'ready')
        if done:
            ok = job.get('state') == 'ready' or (job.get('state') == 'exited' and job.get('exit_code') == 0)
            return dict(public(job), ok=ok, waited_s=round(time.time() - (limit - timeout), 2))
        if time.time() >= limit:
            raise SvcError('timeout', 'job %s is still %s after %g s' % (name, job.get('state'), timeout), job=public(seen),
                           next='frostline svc logs %s   or wait again' % name)
        time.sleep(0.25)


# ------------------------------------------------------------------------------------------------ the verbs

def _parser(prog):
    p = argparse.ArgumentParser(prog=prog, add_help=False, exit_on_error=False)
    p.add_argument('action')
    p.add_argument('name', nargs='?')
    p.add_argument('--ready')
    p.add_argument('--ready-timeout', type=float, default=READY_TIMEOUT_S)
    p.add_argument('--port')
    p.add_argument('--ttl', type=float)
    p.add_argument('--session', action='store_true')
    p.add_argument('--env-file')
    p.add_argument('--cwd')
    p.add_argument('--all', action='store_true')
    p.add_argument('--every-device', action='store_true')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--tail', type=int, default=40)
    p.add_argument('--grep')
    return p


def _port(value):
    if value in (None, ''):
        return None
    if value == 'auto':
        return 'auto'
    if not str(value).isdigit() or not 0 < int(value) < 65536:
        raise SvcError('usage', '--port takes auto or a port number', next='frostline help svc')
    return int(value)


def run(verb, argv, *, session=None, multi_user=False, project=None, device=None, live=None):
    """one `svc` or `job` command (the words after the verb). `session` = (device, seconds left) for --session. `device` is the caller's
    device (its scope; the default device when None), `live` the names of the devices that are up (a set or a function), to forget
    devices that went away without a `down`; project = {'services': defs, 'root': the project folder}. Returns the answer."""
    device = 'default' if device in (None, '', 'auto') else device
    root = (project or {}).get('root')
    refuse_service_account()
    rest = list(argv)
    cmd = []
    if '--' in rest:
        k = rest.index('--')
        rest, cmd = rest[:k], rest[k + 1:]
    try:
        a = _parser('frostline ' + verb).parse_args(rest)
    except (argparse.ArgumentError, SystemExit) as e:
        raise SvcError('usage', 'bad arguments: %s' % (getattr(e, 'message', None) or e), next='frostline help %s' % verb) from None
    act = {'list': 'status', 'ls': 'status', 'stop': 'down', 'log': 'logs', 'start': 'up' if verb == 'svc' else 'run'}.get(a.action, a.action)
    kind = 'svc' if verb == 'svc' else 'job'
    if act not in ('up', 'run', 'down', 'status', 'logs') or (verb == 'svc' and act == 'run') or (verb == 'job' and act == 'up'):
        raise SvcError('usage', '%s takes %s' % (verb, 'up, down, logs, status' if verb == 'svc' else 'run, down, logs, status'),
                       next='frostline help %s' % verb)
    if act in ('up', 'run'):
        names_ = [a.name] if a.name else []
        defs = (project or {}).get('services') or {}
        if verb == 'svc' and a.all:
            names_ = sorted(defs)
            if not names_:
                raise SvcError('usage', 'the project file names no services (.frostline/project.yaml, services:)', next='frostline help svc')
        if not names_:
            raise SvcError('usage', 'say which: frostline %s %s NAME -- COMMAND' % (verb, act), next='frostline help %s' % verb)
        results = []
        if a.dry_run:   # what would be started, from the project file or the command line, and nothing is
            would = []
            for n in names_:
                d = defs.get(n) if not cmd else None
                if not cmd and d is None:
                    raise SvcError('usage', 'no command for %s' % n, next='frostline help %s' % verb)
                would.append({'name': n, 'argv': cmd or shlex.split(d['run']), 'cwd': a.cwd or (d or {}).get('cwd_abs') or os.getcwd(),
                              'ready': a.ready or (d or {}).get('ready'), 'port': a.port or (d or {}).get('port'),
                              'env_file': os.path.basename(a.env_file or (d or {}).get('env_file_abs') or '') or None,
                              'scope': 'shared' if d and d.get('shared') else 'device', 'device': device,
                              'from': 'the command line' if cmd else '.frostline/project.yaml'})
            return {'ok': True, 'action': 'dry-run', 'would_start': would, 'next': 'the same command without --dry-run'}
        for n in names_:
            d = defs.get(n) if not cmd else None
            if not cmd and d is None:
                raise SvcError('usage', 'no command for %s: add `-- COMMAND ARGS`%s' % (n, ' or name it under services: in .frostline/project.yaml' if verb == 'svc' else ''),
                               next='frostline help %s' % verb)
            shared = bool(d and d.get('shared'))
            if shared and not root:
                raise SvcError('usage', '%s is a shared service: it needs the project folder (.frostline/project.yaml)' % n, next='frostline help svc')
            key = scope_key(n, device, root if shared else None)
            if shared:   # one per account and project: a running one gains this device as a user instead of a second start
                got = join_shared(key, device, live)
                if got is not None:
                    results.append(dict(await_up(key), already_running=True))
                    continue
            elif a.all:   # `--all` brings up what is not up and leaves what is
                cur = current(key)
                if cur and cur.get('state') not in TERMINAL:
                    results.append(dict(public(cur), already_running=True))
                    continue
            argv_ = cmd or shlex.split(d['run'])
            ttl = a.ttl if a.ttl is not None else (d or {}).get('ttl')
            if a.session:
                if not session:
                    raise SvcError('no-session', 'no device is up to tie it to (--session)', next='frostline up APP, then this again')
                ttl = session[1] + SESSION_SLACK_S if not ttl else min(ttl, session[1] + SESSION_SLACK_S)
            begin = dict(kind=kind, cwd=a.cwd or (d or {}).get('cwd_abs'), ready=a.ready or (d or {}).get('ready'),
                         ready_timeout=a.ready_timeout, ttl_s=ttl, port=_port(a.port or (d or {}).get('port')),
                         session=session[0] if a.session else None, env_file=a.env_file or (d or {}).get('env_file_abs'),
                         multi_user=multi_user, wait_ready=True, device=device,
                         scope='shared' if shared else 'device', project_root=root if shared else None, users=[device],
                         metro=(d or {}).get('kind') == 'metro', extra_env=(project or {}).get('env'))
            try:
                results.append(start(n, argv_, **begin))
            except SvcError as e:
                if not (shared and e.kind == 'running'):
                    raise
                got = join_shared(key, device, live)   # another device started it a moment ago
                if got is None:
                    raise
                results.append(dict(await_up(key), already_running=True))
        return {'ok': True, 'action': 'up', 'jobs': results, 'next': 'frostline svc status' if verb == 'svc' else 'frostline wait --for job:%s' % names_[0]}
    if act == 'status':
        prune()
        keys = [find_key(a.name, device, root)] if a.name else names()
        rows = []
        for n in keys:
            job = current(n)
            if not job:
                continue
            row = public(job)
            if row['state'] in TERMINAL:   # a job that ended can leave processes behind (a killed supervisor): say so, `down` ends them
                left = tree_members(job)
                if left:
                    row['leftover'] = len(left)
                    row['next_for_leftover'] = 'frostline %s down %s' % (verb, row['name'])
            rows.append(row)
        if a.name and not rows:
            raise SvcError('not-found', 'no job called %s' % a.name, next='frostline %s status' % verb)
        return {'ok': True, 'action': 'status', 'jobs': rows, 'next': ('frostline svc logs %s' % rows[0]['name']) if rows else 'frostline svc up NAME -- COMMAND'}
    if act == 'logs':
        if not a.name:
            raise SvcError('usage', 'say which: frostline %s logs NAME' % verb, next='frostline %s status' % verb)
        key = find_key(a.name, device, root)
        if current(key) is None:
            raise SvcError('not-found', 'no job called %s' % a.name, next='frostline %s status' % verb)
        return {'ok': True, 'action': 'logs', 'name': a.name, 'lines': tail_log(key, a.tail, a.grep)}
    if act == 'down':
        if a.name:
            key = find_key(a.name, device, root)
            if current(key) is None:
                raise SvcError('not-found', 'no job called %s' % a.name, next='frostline %s status' % verb)
            targets = [key]
        elif a.every_device:   # the whole account's: other devices' services too
            targets = names()
        else:   # this device's own services, and a let-go of the shared ones it uses
            targets = [n for n in names() if _is_mine(n, device)]
        stopped, released = [], []
        for n in targets:
            job = current(n)
            if not job:
                continue
            if job.get('scope') == 'shared' and not a.every_device:
                got, did = release_shared(n, device, live)
                if did:
                    stopped.append(public(got))
                elif got:
                    released.append(public(got))   # other devices still use it: it keeps running
                continue
            x = stop(n)
            if x:
                stopped.append(public(x))
        out = {'ok': True, 'action': 'down', 'stopped': stopped, 'was_running': len(stopped)}
        if released:
            out['still_used'] = released
        return out
    raise SvcError('usage', 'unknown action', next='frostline help %s' % verb)


def _is_mine(key, device):
    """a service this device owns, or a shared one it uses (a service from before the scoping belongs to the default device)"""
    job = current(key)
    if not job:
        return False
    if job.get('scope') == 'shared':
        return device in [u['device'] for u in read_users(key)]
    return (job.get('device') or 'default') == device


def lines_of(out):
    """an answer as text"""
    rows = out.get('jobs')
    if out.get('action') == 'logs':
        return out['lines'] or ['(no output yet)']
    if out.get('action') == 'dry-run':
        return ['would start (nothing was started):'] + ['  %s: %s   in %s, from %s%s%s' % (w['name'], ' '.join(shlex.quote(x) for x in w['argv']), w['cwd'], w['from'],
                                                   ('   ready ' + w['ready']) if w.get('ready') else '',
                                                   '   (shared by the devices that use it)' if w.get('scope') == 'shared' else '') for w in out['would_start']]
    if out.get('action') == 'down':
        lines = ['stopped %d: %s' % (out['was_running'], ', '.join(x['name'] for x in out['stopped']) or 'nothing was running')]
        for x in out.get('still_used') or []:
            lines.append('%s keeps running: still used by %s' % (x['name'], ', '.join(x.get('devices') or [])))
        return lines
    if rows is None:
        return [json.dumps(out)]
    if not rows:
        return ['no services or jobs. Start one: frostline svc up NAME --ready http://127.0.0.1:PORT/ -- COMMAND']
    lines = []
    for j in rows:
        bits = [j['name'], j['kind'], j['state'] + (' (%s)' % j['reason'] if j.get('reason') else '')]
        bits.append('shared by %s' % ', '.join(j.get('devices') or ['no device']) if j.get('scope') == 'shared' else
                    'device %s' % j['device'] if j.get('device') else 'device')
        if j.get('port'):
            bits.append('port %s' % j['port'])
        if j.get('expires_in_s') is not None:
            bits.append('%ds left' % j['expires_in_s'])
        if j.get('exit_code') is not None and j['state'] in TERMINAL:
            bits.append('exit %s' % j['exit_code'])
        lines.append('  '.join(bits))
        if j.get('shared_port'):
            lines.append('  ! ' + j['shared_port'])
        if j.get('exposed'):
            lines.append('  ! ' + (j['exposed'] if isinstance(j['exposed'], str) else 'listening on all interfaces: other machines on the network can connect'))
        for w in j.get('warnings') or []:
            lines.append('  ! ' + w)
        if j.get('leftover'):
            lines.append('  ! %d process%s of it still running: %s' % (j['leftover'], '' if j['leftover'] == 1 else 'es', j['next_for_leftover']))
        if j.get('reaped'):
            lines.append('  (%d process%s it left behind %s ended with it)' % (j['reaped'], '' if j['reaped'] == 1 else 'es', 'was' if j['reaped'] == 1 else 'were'))
        for t in (j.get('tail') or [])[-5:] if j['state'] in ('exited', 'not-ready', 'failed', 'dead') else []:
            lines.append('    | ' + t)
    return lines


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '_supervise':
        sys.exit(supervise(sys.argv[2]))
    sys.stderr.write('frostline_svc.py is run by the frostline command: frostline svc --help\n')
    sys.exit(2)
