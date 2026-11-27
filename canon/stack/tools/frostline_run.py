"""Contained JavaScript and TypeScript code mode and its device broker."""
import argparse
import base64
import contextlib
import fcntl
import functools
import hashlib
import json
import math
import os
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

import frostline_artifacts as ART
import frostline_code_mode as CODE
import frostline_region_record as REGION
import frostline_run_policy as AUTH
import frostline_run_verbs as VERBS
from frostline_run_verbs import artifact_root

RUN_POLICY_FILE = Path('/etc/frostline/run')

MAX_SCRIPT_BYTES = 64 * 1024
MAX_REQ_BYTES = 64 * 1024
MAX_REPLY_BYTES = 4 * 1024 * 1024
MAX_CALLS = 2000
DEFAULT_TIMEOUT_S = 300.0
MAX_TIMEOUT_S = 600.0
DEFAULT_OUT_TOKENS = 3000
MAX_OUT_TOKENS = 20000
MIN_OUT_TOKENS = 256
MAX_TRACE_ROWS = 30
RLIMIT_CPU_S = 30
SYSTEMD_RUN = '/usr/bin/systemd-run'
# The worker contains itself (Landlock, seccomp, no_new_privs, not dumpable: goru-worker/sandbox.go). The launcher around it
# needs no user namespace, no setuid helper and no AppArmor profile: util-linux and coreutils, present on every Ubuntu.
PRLIMIT = '/usr/bin/prlimit'
SETPRIV = '/usr/bin/setpriv'
ENV = '/usr/bin/env'
LAUNCH_TOOLS = (PRLIMIT, SETPRIV, ENV)
SCOPE_MEMORY_MAX_BYTES = 1 << 30
SCOPE_TASKS_MAX = 64
SCOPE_CPU_QUOTA_PCT = 100
MAX_MEMBER_RUNS = 4            # concurrent runs per member, whatever the number of devices up
MAX_CALL_S = 300               # wall budget of ONE inner call (the run deadline can cut it shorter)
MAX_CALL_REPLY_BYTES = MAX_REPLY_BYTES   # size budget of ONE inner call's reply, enforced while reading it
MAX_RUN_IMAGES = 3
MAX_RUN_IMAGE_BYTES = 512 * 1024
RUN_LOG_LINES = 100
RUN_LOG_BYTES = 16 * 1024
RUN_LOG_SOURCES = ('js', 'native', 'app-stdout')
AUTOPSY_BYTES = 128 * 1024      # the autopsy command's own JSON budget
CLEANUP_BUDGET_S = 20          # wall budget of the teardown of what a run left running (a take)
DEFAULT_TAKE_S, MAX_TAKE_S = 30, 120   # a run-started recording always ends itself (a killed client cannot stop it)
MAX_OPEN_TAKES = 2             # recordings one run may have going at once (the teardown stops each)
MAX_AFTER_FAILURE = 50         # frames a guest may still send after its run failed, each answered `run-stopped`, before the stream is closed

NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
KEY_NAME_RE = re.compile(r'^[A-Za-z0-9_+.-]{1,40}$')
ONLY_CHOICES = ('buttons', 'fields', 'text', 'all')
TAKE_ACTIONS = ('start', 'stop')
# inner-call failures that do not say whether the device-side command started (a lost or cut reply)
AMBIGUOUS_ERRORS = ('timeout', 'cli', 'budget', 'protocol-error', 'outcome-unknown')
MAX_KEPT_FAILURES = 64
CLOCK_MIN_INTERVAL_S = 0.0005   # a run's clock readings are paced to 2000 a second: a Date.now() loop cannot busy the broker
NO_IMAGE_CHANNEL = 'no-image-channel'   # image_reason when the caller cannot receive images (a plain `frostline run`)


# Agent check files (verbs.json code_mode.check_files): read where the caller runs, by `frostline run FILE` (the Go MCP
# server has its own reader, canon/go/api/mcp/tools.go agentFile, with the same contract).
CHECK_FILES = json.loads(Path(__file__).with_name('verbs.json').read_text())['code_mode']['check_files']


def timeout_advice(timeout: object) -> str:
    """the timeout a run had and how to raise it, for every message about a run that ran out of time"""
    try:
        seconds = float(str(timeout))
    except (TypeError, ValueError):
        seconds = DEFAULT_TIMEOUT_S
    return (f'{seconds:g} s timeout (raise it with --timeout N for frostline run, or timeout for MCP execute; '
            f'default {DEFAULT_TIMEOUT_S:g} s, up to {MAX_TIMEOUT_S:g} s)')


class AgentFileError(Exception):
    """a check file on the agent's side that cannot be sent: a typed failure with the exact fix"""

    def __init__(self, error: str, message: str, next_step: str | None = None, **fields: object) -> None:
        super().__init__(message)
        self.record = dict(ok=False, error=error, message=message, **fields, **({'next': next_step} if next_step else {}))


def agent_file(path: object, contract: dict[str, Any] = CHECK_FILES) -> dict[str, str]:
    """read a check file where the agent is: {script, lang, source}. The Go front keeps the same
    contract for agents behind it; the Frostline machine never opens a path named by a remote agent."""
    if not isinstance(path, str) or not path.strip() or len(path) > 1024 or '\0' in path:
        raise AgentFileError('usage', 'file must be a path on your machine, up to 1024 characters')
    shown = path[:200]
    suffix = os.path.splitext(path)[1].lower()
    kinds = contract['kinds']
    if suffix not in kinds:
        raise AgentFileError('file-kind', f'{shown} is not a check file: name it .ts or .js (a script) or .yaml (a Maestro flow)',
                             'save the check as checks/NAME.ts, then call execute({file: ...}) again', path=shown, kinds=sorted(kinds))
    limit = contract['max_bytes']
    try:
        fd = os.open(os.path.expanduser(path), os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_CLOEXEC', 0))
    except FileNotFoundError:
        raise AgentFileError('file-not-found', f"no file {shown} on the agent's machine (where you call execute from)",
                             f'save the check at {shown} first (your Write tool), then call execute({{file: {json.dumps(shown)}}}) again',
                             path=shown, where='agent') from None
    except OSError as error:
        raise AgentFileError('file-not-text', f"cannot read {shown} on the agent's machine: {error.strerror or error}",
                             path=shown, where='agent') from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise AgentFileError('file-not-text', f'{shown} is not a regular file', path=shown, where='agent')
        data = os.read(fd, limit + 1)
        while len(data) <= limit and (chunk := os.read(fd, limit + 1 - len(data))):
            data += chunk
    finally:
        os.close(fd)
    if len(data) > limit:
        raise AgentFileError('file-too-large', f'{shown} is larger than {limit >> 10} KiB',
                             'split the check into smaller files', path=shown, limit=limit)
    try:
        script = data.decode('utf-8')
    except UnicodeError:
        raise AgentFileError('file-not-text', f'{shown} is not UTF-8 text', path=shown, where='agent') from None
    if not script.strip():
        raise AgentFileError('file-not-text', f'{shown} is empty', 'write the check into it, then call again', path=shown)
    return {'script': script, 'lang': kinds[suffix], 'source': os.path.basename(path)[:120]}


class MalformedCall(ValueError):
    """A frame the prelude never sends: an unknown operation or device path, a bad envelope, a watch or artifacts action that is
    neither of its two. A guest sending it is not using the API, so the run ends."""


class RunTerminated(BaseException):
    """A signal ended the client run and its owned work must unwind."""


def state_dir():
    base = Path(os.environ.get('XDG_STATE_HOME') or (Path.home() / '.local/state')).expanduser()
    d = base / 'frostline'
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def journal_path():
    p = os.environ.get('FROSTLINE_JOURNAL')
    if p:
        return Path(p).expanduser()
    return state_dir() / 'journal.jsonl'


def append_journal(row):
    """append one JSONL row to the caller's usage journal (mode 0600)"""
    try:
        p = journal_path()
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, (json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n').encode())
        finally:
            os.close(fd)
    except OSError:
        pass


# ------------------------------------------------------------------------------------------------ policy & admin verb

def policy_status(multi_user, policy_file=RUN_POLICY_FILE):
    """Read the protected code-mode opt-in for this installation."""
    p = Path(policy_file)
    if p.exists() or p.is_symlink():
        try:
            parent = p.parent.lstat()
            st = p.lstat()
        except OSError as e:
            return False, 'cannot stat %s: %s' % (p, e.strerror or e), 'policy-error'
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
            return False, '%s must be a protected root-owned directory' % p.parent, 'policy-error'
        if not stat.S_ISREG(st.st_mode):
            return False, '%s must be a regular file, not a symlink' % p, 'policy-error'
        if st.st_uid != 0 or (st.st_mode & 0o022):
            return False, '%s must be root-owned and not group/world-writable' % p, 'policy-error'
        try:
            val = p.read_text(encoding='utf-8', errors='replace').strip().lower()
        except OSError as e:
            return False, 'cannot read %s: %s' % (p, e.strerror or e), 'policy-error'
        if val == 'on goru':
            return True, 'enabled by %s' % p, 'policy-on-goru'
        if val in ('off', '0', 'false', 'no', 'disabled'):
            return False, 'disabled by %s' % p, 'policy-off'
        return False, 'unrecognized value %r in %s (expected on goru or off)' % (val[:32], p), 'policy-error'
    # no file: on, on every layout. An admin turns it off with `off` in this file (`--no-code-mode` at install writes it)
    return True, 'enabled by default (requires a contained worker)', 'default-on'


def _python_in_usr():
    for cand in ('/usr/bin/python3', sys.executable):
        if cand and os.path.exists(cand) and os.path.realpath(cand).startswith('/usr/'):
            return cand
    return '/usr/bin/python3'



SYSTEMCTL = '/usr/bin/systemctl'
SCOPE_PROBE_SCRIPT = r"""
import json
cg = ''
for line in open('/proc/self/cgroup'):
    if line.startswith('0::'):
        cg = line[3:].strip()
out = {'cgroup': cg}
for name in ('memory.max', 'memory.swap.max', 'pids.max', 'cpu.max'):
    try:
        out[name] = open('/sys/fs/cgroup' + cg + '/' + name).read().strip()
    except OSError as error:
        out[name] = 'unreadable: %s' % error.strerror
print(json.dumps(out))
"""


def scope_unit(run_id):
    return 'frostline-run-%s' % run_id


def scope_properties():
    return ['MemoryMax=%d' % SCOPE_MEMORY_MAX_BYTES, 'MemorySwapMax=0', 'TasksMax=%d' % SCOPE_TASKS_MAX,
            'CPUQuota=%d%%' % SCOPE_CPU_QUOTA_PCT, 'OOMPolicy=kill']


def scope_argv(run_id):
    """The command prefix that puts a run's guest in its own transient systemd user scope with the aggregate limits."""
    argv = [SYSTEMD_RUN, '--user', '--scope', '--quiet', '--collect', '--unit', scope_unit(run_id)]
    for prop in scope_properties():
        argv += ['-p', prop]
    return argv + ['--']


def kill_scope(run_id):
    """SIGKILL everything left in a run's scope (a no-op once the scope is gone)."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run([SYSTEMCTL, '--user', 'kill', '--signal=SIGKILL', scope_unit(run_id) + '.scope'], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)


def scope_probe(timeout=10.0):
    """Start a real throwaway scope with the run's limits and read them back from its cgroup: {'ok': bool, 'error'?, 'limits'}. A
    missing systemd user manager, a controller the manager does not delegate (memory, pids, cpu) or a limit that did not take
    all fail it, and a failure refuses every run: there is no fallback to an unlimited guest."""
    if not os.access(SYSTEMD_RUN, os.X_OK):
        return {'ok': False, 'error': '%s not found: a systemd user scope is required' % SYSTEMD_RUN}
    argv = [SYSTEMD_RUN, '--user', '--scope', '--quiet', '--collect', '--unit', scope_unit('probe-' + secrets.token_hex(4))]
    for prop in scope_properties():
        argv += ['-p', prop]
    argv += ['--', _python_in_usr(), '-I', '-S', '-c', SCOPE_PROBE_SCRIPT]
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'ok': False, 'error': 'systemd user scope could not start: %s' % (getattr(error, 'strerror', None) or error)}
    if p.returncode != 0:
        why = p.stderr.decode(errors='replace').strip().splitlines()
        return {'ok': False, 'error': 'systemd user scope could not start: %s' % ((why[-1] if why else 'exit %d' % p.returncode)[:200])}
    try:
        got = json.loads(p.stdout.decode(errors='replace').strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {'ok': False, 'error': 'systemd user scope probe returned invalid JSON'}
    want = {'memory.max': str(SCOPE_MEMORY_MAX_BYTES), 'memory.swap.max': '0', 'pids.max': str(SCOPE_TASKS_MAX),
            'cpu.max': '%d 100000' % (SCOPE_CPU_QUOTA_PCT * 1000)}
    bad = [k for k, v in want.items() if got.get(k) != v]
    if bad:
        return {'ok': False, 'limits': got,
                'error': 'systemd user scope did not enforce %s (the user manager has no cgroup v2 delegation for it)' % ', '.join(bad)}
    return {'ok': True, 'limits': got}


def _recv_exact(sock, n):
    """N bytes, or None at a clean end of stream before the first byte; a stream that ends inside a frame is a protocol error
    (security review finding 6)"""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            if buf:
                raise ValueError('broker stream ended inside a frame')
            return None
        buf.extend(chunk)
    return bytes(buf)


def send_frame(sock, obj, max_bytes=None):
    raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if max_bytes is not None and len(raw) > max_bytes:
        raise ValueError('broker reply exceeds byte limit')
    sock.sendall(struct.pack('!I', len(raw)) + raw)


def recv_frame(sock, max_bytes=MAX_REQ_BYTES):
    hdr = _recv_exact(sock, 4)
    if hdr is None:
        return None
    n = struct.unpack('!I', hdr)[0]
    if n > max_bytes:
        raise ValueError('frame too large (%d > %d)' % (n, max_bytes))
    body = _recv_exact(sock, n) if n else b''
    if body is None:
        raise ValueError('broker stream ended inside a frame')
    try:
        return json.loads(body.decode('utf-8'))
    except RecursionError as error:
        raise ValueError('broker request exceeds JSON nesting limit') from error


# ------------------------------------------------------------------------------------------------ typed broker

def _num(v, name, lo=None, hi=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError('%s must be a number' % name)
    try:
        fv = float(v)
    except OverflowError:   # an integer beyond the float range
        raise ValueError('%s is out of range' % name) from None
    if not math.isfinite(fv):
        raise ValueError('%s must be finite' % name)
    if lo is not None and fv < lo:
        raise ValueError('%s must be >= %g' % (name, lo))
    if hi is not None and fv > hi:
        raise ValueError('%s must be <= %g' % (name, hi))
    return fv


def _int(v, name, lo=None, hi=None):
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError('%s must be an integer' % name)
    if lo is not None and v < lo:
        raise ValueError('%s must be >= %d' % (name, lo))
    if hi is not None and v > hi:
        raise ValueError('%s must be <= %d' % (name, hi))
    return v


def _str(v, name, max_len=512, non_empty=True):
    if not isinstance(v, str):
        raise ValueError('%s must be a string' % name)
    if non_empty and not v:
        raise ValueError('%s must not be empty' % name)
    if '\0' in v:
        raise ValueError('%s must contain no NUL' % name)
    try:
        v.encode('utf-8')   # a lone surrogate is not text: it cannot cross a process boundary
    except UnicodeEncodeError:
        raise ValueError('%s must be valid Unicode text' % name) from None
    if len(v) > max_len:
        raise ValueError('%s exceeds %d chars' % (name, max_len))
    return v


def _url(args: dict, byte_limit: int) -> str:
    url = _str(args.get('url'), 'url', byte_limit)
    scheme, sep, rest = url.partition(':')
    if (not sep or not rest or not re.fullmatch(r'[A-Za-z][A-Za-z0-9+.-]*', scheme)
            or len(url.encode('utf-8')) > byte_limit or any(not c.isprintable() or c.isspace() for c in url)):
        raise ValueError(f'expected a URL with a scheme, no whitespace, and at most {byte_limit} bytes')
    return url


# The guest is untrusted, including callers using the socket without Device.
ARG_KEYS = {
    'artifacts': 'action id cursor limit range',
    'watch': 'action target frames scale expectedEnd',
    'record': 'target path seconds scale video',
    'tap': 'ref label text x y contains index wait hold_ms',
    'type': 'target text submit replace via',
    'swipe': 'x1 y1 x2 y2 ms', 'key': 'name count hold', 'back': 'timeout',
    'wait': 'label gone contains still ms timeout or_after',
    'rows': 'only diff', 'tree': 'all compact', 'look': 'image labels only zoom diff allLabels',
    'screenshot': 'path native scale',
    'take': 'action seconds video dir',
    'open_url': 'url wait', 'logs': 'source tail grep since_last',
    'net_probe': 'url timeout', 'autopsy': '', 'forward_status': '',
    'up': 'app minutes appearance', 'down': '', 'relaunch': '',
    'devices': '', 'snapshot': 'timeout', 'rotate': 'orientation',
    'appearance': 'style', 'inspect': '',
}
GUEST_OPS = ('device', 'watch', 'tree', 'rows', 'artifacts', 'search', 'uncaught', 'clock')
BOOL_KEYS = {'contains', 'replace', 'gone', 'still', 'diff', 'all', 'compact', 'image', 'video', 'since_last', 'native'}


APPEARANCES = ('light', 'dark')
ORIENTATIONS = ('portrait', 'upside-down', 'landscape-left', 'landscape-right', 'face-up', 'face-down')
DEVICE_REPLY_FIELDS = {
    'up': ('state', 'session', 'device', 'ready_by', 'ui', 'already'),
    'down': ('state', 'session', 'stopped', 'cleanup_verified'),
    'relaunch': ('generation', 'relaunch_s', 'home_by'),
    'rotate': ('device', 'interface', 'interface_before', 'followed'),
    'appearance': ('appearance', 'applied_scenes', 'settled'),
    'inspect': ('session', 'state', 'device', 'ready_by', 'remaining_s', 'app_alive', 'supervisor_alive', 'profile'),
}
DEVICE_OPS = frozenset(DEVICE_REPLY_FIELDS) | {'devices', 'snapshot'}
PRIVATE_FAILURE_OPS = DEVICE_OPS | {'open_url', 'net_probe'}


def project_scalars(row, keys):
    return {k: value for k in keys if k in row and
            ((value := row[k]) is None or type(value) in (bool, int, float) or
             isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9._/-]{1,128}', value))}


def teardown_reply(reply: dict[str, Any]) -> dict[str, Any]:
    teardown = reply.get('teardown')
    if teardown not in ('complete', 'already-stopped', 'partial', 'unverified'):
        return {}
    remaining = []
    for resource in reply.get('remaining_resources', ()):
        kind = resource.get('kind') if isinstance(resource, dict) else None
        if kind not in ('runtime-processes', 'private-mounts', 'supervisor', 'exec', 'device'):
            continue
        row = {'kind': kind}
        if type(resource.get('pid')) is int:
            row['pid'] = resource['pid']
        if type(resource.get('count')) is int:
            row['count'] = resource['count']
        if 'device' in resource and (resource['device'] is None or isinstance(resource['device'], str)):
            row['device'] = resource['device']
        remaining.append(row)
    return {'teardown': teardown, 'remaining_resources': remaining}


def device_reply(op, reply):
    if op in DEVICE_REPLY_FIELDS:
        out = dict(ok=True, **project_scalars(reply, DEVICE_REPLY_FIELDS[op]))
        if op == 'down':
            out.update(teardown_reply(reply))
            if isinstance(reply.get('shutdown_resources'), dict):
                out.update(project_scalars(reply['shutdown_resources'], ('cleanup_verified', 'runtime_stopped')))
        return out
    key, fields = ('devices', ('device', 'state', 'app', 'profile')) if op == 'devices' else ('processes', ('role', 'threads'))
    rows = reply.get(key)
    if not isinstance(rows, list):
        return {'ok': False, 'error': 'protocol-error', 'message': 'invalid ' + op + ' reply'}
    return {'ok': True, key: [project_scalars(row, fields) for row in rows[:64] if isinstance(row, dict)],
            'truncated': len(rows) > 64}


TAKE_ENDED_ERRORS = ('still', 'recorder-gone')   # `record --stop` verdicts of a take that is over


def broker_logs(a: argparse.Namespace, path: Path, source: str, config: dict, js_log_line: Callable[[dict], dict], fail: Callable[..., Exception]) -> dict:
    """Read a bounded window of complete, scrubbed lines for the run broker."""
    import frostline_report as FR
    import frostline_runs as FRU

    raw_cursor = a.broker_window
    if raw_cursor and not re.fullmatch(r'(?:[0-9]{1,20}:){2}[0-9]{1,20}', raw_cursor):
        raise fail('usage', 'invalid log cursor')
    if (a.tail is None or not 1 <= a.tail <= RUN_LOG_LINES or a.cursor is not None
            or a.since is not None or a.level is not None or a.head is not None
            or (a.grep is not None and (not a.grep or len(a.grep) > 256))):
        raise fail('usage', 'bounded logs need a tail from 1 to 100 and an optional literal filter')

    previous = tuple(map(int, raw_cursor.split(':'))) if raw_cursor else None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return {'ok': True, 'cursor': '0:0:0', 'lines': [], 'truncated': bool(previous and any(previous))}
    except OSError:
        raise fail('permission', 'could not safely open device log') from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise fail('permission', 'device log must be a regular file')
        identity = (info.st_dev, info.st_ino)
        reset = previous and any(previous) and (previous[:2] != identity or previous[2] > info.st_size)
        start = previous[2] if previous and not reset else 0
        # Include a byte before the window so an exact line boundary stays intact.
        cap = 4 * RUN_LOG_BYTES
        window = max(start, info.st_size - cap)
        offset = max(0, window - 1)
        data = os.pread(fd, info.st_size - offset, offset)
    finally:
        os.close(fd)
    end = start
    if window:
        boundary, data = data[:1], data[1:]
        if boundary != b'\n':
            skip = data.find(b'\n') + 1
            data = data[skip:] if skip else b''
            window += skip
            if skip:
                end = window
    complete, sep, _ = data.rpartition(b'\n')
    # Leave a partial line for the next read. If a window clipped a giant line,
    # keep its previous offset until a newline allows us to skip it.
    if sep:
        end = window + len(complete) + 1
    truncated = bool(reset or (previous is not None and info.st_size - start > cap))
    known = FR.gather_secrets(config, None)

    def scrub(text: str) -> str:
        return FR.scrub_bytes(text.encode('utf-8', 'replace'), known).decode('utf-8', 'replace')

    lines = complete.decode('utf-8', 'replace').split('\n') if sep else []
    lines_out: list[str] | list[dict[str, str]]
    if source == 'js':
        clean = []
        for line in lines:
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                truncated = True
                continue
            if isinstance(row, dict) and row.get('kind') == 'http-origin':
                continue
            if not isinstance(row, dict) or not isinstance(row.get('message'), str):
                truncated = True
                continue
            # Legacy levels and fatal flags are normalized by the ordinary JS log reader.
            row['message'] = '\n'.join(FRU.collapse_pem(scrub(row['message']).splitlines(), loose=True))
            entry = js_log_line({k: row[k] for k in ('message', 'level', 'kind', 'fatal')
                                 if isinstance(row.get(k), (str, int, bool))})
            clean.append({k: scrub(v) for k, v in entry.items() if k in ('kind', 'level', 'message') and isinstance(v, str)})
        lines_out = [row for row in clean if a.grep is None or a.grep in row['message']]
    else:
        lines_out = FRU.collapse_pem([scrub(line) for line in lines], loose=True)
        if a.grep is not None:
            lines_out = [line for line in lines_out if a.grep in line]
    if previous is not None and len(lines_out) > a.tail:
        truncated = True
    if previous is None and info.st_size > cap and len(lines_out) < a.tail:
        truncated = True
    return {'ok': True, 'cursor': f"{identity[0]}:{identity[1]}:{end}", 'lines': lines_out[-a.tail:], 'truncated': truncated}


class Broker:
    """Typed allowlist broker running in the calling member's process. Every inner call executes through EXEC_CLI
    (which runs the installed frostline client as the member) and records a trace entry and a journal row."""

    def __init__(self, exec_cli, *, run_id, device=None, max_calls=MAX_CALLS, journal=True, cleanup_cli=None, deadline=None, capture_images=False, token_policy=None, session_cli=None, timeout=None, devices: Callable[[], Any] | None = None):
        AUTH.require_identity(token_policy)   # a delegated authority without its name and id never gets a broker (a Refused)
        self.exec_cli = exec_cli
        self._devices = devices   # () -> the `devices --all` rows read at admission, or None: how d.on(NAME) learns who owns a name
        self.session_cli = session_cli or exec_cli
        self.cleanup_cli = cleanup_cli or exec_cli   # the teardown has its own time budget, past the run's deadline
        self.run_id = run_id
        self._device = device   # the run's device: d.*
        self._call_device = None   # the device of the call in progress, when the script named one (d.on(NAME).*)
        self.max_calls = max_calls
        self.journal = journal
        self.started = time.monotonic()
        self._clock_slot = 0.0   # when the next clock reading may be answered (see _pace_clock)
        self.time_scale = 1    # the device's --time-scale N, learned from the first reply that carries it
        self._app_ms = 0.0     # app time since the run started (see handle)
        self._stamped = self.started
        self.deadline = deadline   # time.monotonic() of the end of the run: no inner call starts after it
        self.timeout = DEFAULT_TIMEOUT_S if timeout is None else timeout   # the run's --timeout, for the message at the deadline
        self.calls = 0   # every envelope the guest sent, valid or not, and every diagnostic lookup a failure triggered
        self.trace = []
        self.limit_hit = False
        self.last_rows = None
        self.last_presented = None
        self.after_action = False
        self.log_cursors = {}
        self.token_policy = token_policy
        self.scoped = token_policy is not None and not AUTH.is_admin(token_policy)
        self.capture_images = capture_images
        self.images = []
        self.image_reasons = []
        self.active_watch = None
        self.started_takes = set()   # registered before the start call (goru review finding 5)
        self.take_seq = 0
        self.stopped_takes = set()
        self.cleaned = []      # what the teardown stopped
        self.leftover = []     # what it could not stop: a failure of the run
        self.first_failure: dict[str, Any] | None = None   # a failure that ends the run: every later call is answered `run-stopped`
        self.uncaught: dict[str, Any] | None = None     # what the prelude reported its script died of (see _uncaught)
        self.failures: dict[int, dict[str, Any]] = {}   # failures a script may catch, by call number; the run adopts the one its script dies of
        self.after_failure = 0
        self.hangup = False    # the loop closes the stream: the guest keeps sending after the run already failed
        self.closed = False
        self._lock = threading.Lock()

    def teardown(self):
        """Stop everything this run started on the device side (a background take) and list what would not stop. Idempotent;
        runs after the guest is gone, on timeout and kill too. A call still in flight when this runs stops its own take when it
        returns (see handle)."""
        with self._lock:
            self.closed = True
            pending = sorted(self.started_takes - self.stopped_takes)
        if self.active_watch is not None:
            self._watch_finish(publish=False)
        for directory in pending:
            self._stop_take(directory)

    def _stop_take(self, directory: str):
        pre = ['--device', self.device] if self.device else []
        try:
            res = self.cleanup_cli(['--json'] + pre + ['record', '--stop', directory], self.run_id)
        except Exception as error:   # noqa: BLE001 - a teardown failure is listed, never raised over the run's result
            res = {'ok': False, 'message': str(error)[:120]}
        with self._lock:
            self.stopped_takes.add(directory)
            # goru re-review finding 5 (live on lab-p4): a stop that ended the take answers with the take's own verdict, and
            # a still screen (`still`) or a recorder that had already gone (`recorder-gone`) is a stopped take, not a leftover
            if isinstance(res, dict) and (res.get('ok') or res.get('error') in TAKE_ENDED_ERRORS):
                self.cleaned.append({'what': 'take', 'dir': directory})
            else:
                self.leftover.append({'what': 'take', 'dir': directory,
                                      'error': str((res or {}).get('error') or 'not-stopped')[:40] if isinstance(res, dict) else 'not-stopped'})

    def _new_take_dir(self):
        base = artifact_root(self.token_policy, state_dir()) / 'out' / ART.WORKSPACE / 'takes'
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.take_seq += 1
        return str(base.resolve() / ('%s-%d' % (self.run_id, self.take_seq)))

    @staticmethod
    def _owner_spec():
        """PID:START_TICKS of this broker process (the recorder's --owner lease)"""
        with open('/proc/self/stat') as f:
            return '%d:%s' % (os.getpid(), f.read().rsplit(')', 1)[1].split()[19])

    def _run_cli(self, argv, max_seconds: float | None = None, input_data=None, *, hot=False):
        if argv[:1] == ['look']:
            argv = [*argv, '--broker-frame']
        pre = ['--device', self.device] if self.device else []
        kwargs = {}
        if max_seconds is not None:
            kwargs['max_seconds'] = max_seconds
        if input_data is not None:
            kwargs['input_data'] = input_data
        dispatch = self.session_cli if hot else self.exec_cli
        result = dispatch(['--json'] + pre + argv, self.run_id, **kwargs)
        self._learn_scale(argv[:1], result)
        return result

    def _learn_scale(self, verb: list[str], raw: object) -> None:
        """The device's --time-scale N, read from the verb's own reply before any projection strips it (every CLI result carries
        `time_scale` when N > 1). A reply of a session verb (up, relaunch, status, down) that says none means real time again:
        a script that restarts a scaled device unscaled must not keep dividing by the old N."""
        if self._call_device is not None or not isinstance(raw, dict) or 'cmd' not in raw:
            return   # d.on(NAME): another device's scale is not the run's
        scale = raw.get('time_scale')
        with self._lock:
            if type(scale) is int and 1 <= scale <= 1000:
                self.time_scale = scale
            elif raw.get('ok') and verb in (['up'], ['relaunch'], ['status'], ['down']):
                self.time_scale = 1

    def _translate(self, op, args):
        """Validate typed op+args -> (cli_argv, target_label, postprocess_kind)."""
        if not isinstance(op, str) or op not in ARG_KEYS:
            raise MalformedCall('operation is not allowed by the run broker')
        if not isinstance(args, dict):
            raise TypedArgsError(op, 'its argument is not an object')
        if unknown := sorted(set(args) - set(ARG_KEYS[op].split()), key=str):
            raise TypedArgsError(op, 'does not take ' + ', '.join(VERBS.shown_key(key) for key in unknown[:4]),
                                 [VERBS.shown_key(key) for key in unknown[:4]])
        if any(type(args[k]) is not bool for k in args.keys() & BOOL_KEYS):
            raise ValueError('boolean option must be true or false')
        if op == 'tap':
            hold = _int(args['hold_ms'], 'hold_ms', 1, 10000) if args.get('hold_ms') is not None else None
            if args.get('ref') is not None:
                import frostline_look as LK
                ref = _str(args['ref'], 'ref', 32)
                if not LK.is_ref(ref):
                    raise ValueError('invalid ref %r' % ref)
                argv = ['tap', LK.norm_ref(ref)] + (['--hold', str(hold)] if hold is not None else [])
                return argv, ref, 'action'
            if args.get('text') is not None:
                text = _str(args['text'], 'text', 256)
                argv = ['tap', '--text=' + text]
                if args.get('contains'):
                    argv.append('--contains')
                if args.get('index') is not None:
                    argv += ['--nth', str(_int(args['index'], 'index', 0, 500))]
                if args.get('wait') is not None:
                    argv += ['--wait', str(_num(args['wait'], 'wait', 0, 120))]
                if hold is not None:
                    argv += ['--hold', str(hold)]
                return argv, '', 'action'
            if args.get('label') is not None:
                label = _str(args['label'], 'label', 256)
                argv = ['tap-label']
                if args.get('contains'):
                    argv.append('--contains')
                if args.get('index') is not None:
                    argv += ['--index', str(_int(args['index'], 'index', 0, 500))]
                if args.get('wait') is not None:
                    argv += ['--wait', str(_num(args['wait'], 'wait', 0, 120))]
                if hold is not None:
                    argv += ['--hold', str(hold)]
                argv += ['--', label]
                return argv, label[:40], 'action'
            if args.get('x') is not None and args.get('y') is not None:
                x, y = _num(args['x'], 'x', 0, 4000), _num(args['y'], 'y', 0, 4000)
                argv = ['tap', str(x), str(y)] + (['--hold', str(hold)] if hold is not None else [])
                return argv, '%g,%g' % (x, y), 'action'
            raise ValueError('tap needs (x, y), ref, or label')

        if op == 'type':
            text = _str(args.get('text'), 'text', 8192, non_empty=False)
            argv = ['type']
            target = None
            if args.get('target') is not None:
                target = _str(args['target'], 'target', 256)
                argv.append('--into=%s' % target)
            if args.get('submit') is not None:
                sub = _str(args['submit'], 'submit', 40)
                if not KEY_NAME_RE.fullmatch(sub):
                    raise ValueError('invalid submit key %r' % sub)
                argv.append('--submit=%s' % sub)
            if args.get('replace'):
                argv.append('--replace')
            if args.get('via') is not None:
                via = _str(args['via'], 'via', 16)
                if via not in ('hid', 'text'):
                    raise ValueError('via must be hid or text')
                argv += ['--via', via]
            argv += ['--', text]
            return argv, (target or '<focused>')[:40], 'action'

        if op == 'swipe':
            x1, y1 = _num(args.get('x1'), 'x1', 0, 4000), _num(args.get('y1'), 'y1', 0, 4000)
            x2, y2 = _num(args.get('x2'), 'x2', 0, 4000), _num(args.get('y2'), 'y2', 0, 4000)
            ms = _int(args['ms'], 'ms', 16, 60000) if args.get('ms') is not None else 300
            return ['swipe', str(x1), str(y1), str(x2), str(y2), str(ms)], '%g,%g->%g,%g' % (x1, y1, x2, y2), 'action'

        if op == 'key':
            name = _str(args.get('name'), 'name', 40)
            if not KEY_NAME_RE.fullmatch(name) or name.startswith('-'):
                raise ValueError('invalid key name %r' % name)
            argv = ['key', name]
            if args.get('count') is not None:
                argv += ['--count', str(_int(args['count'], 'count', 1, 50))]
            if args.get('hold') is not None:
                hold = _str(args['hold'], 'hold', 24)
                if not re.match(r'^[0-9]+(\.[0-9]+)?(ms|s)?$', hold):
                    raise ValueError('invalid hold duration %r' % hold)
                argv += ['--hold', hold]
            return argv, name, 'action'

        if op == 'back':
            argv = ['back']
            if args.get('timeout') is not None:
                argv += ['--timeout', str(_num(args['timeout'], 'timeout', 0.5, 120))]
            return argv, 'back', 'action'

        if op == 'wait':
            if args.get('still'):
                ms = _int(args['ms'], 'ms', 50, 60000) if args.get('ms') is not None else 1000
                tmo = _num(args['timeout'], 'timeout', 0.5, 300) if args.get('timeout') is not None else 15
                if args.get('or_after') is not None:
                    limit = _num(args['or_after'], 'or_after', 0.001, 60)
                    return ['wait-stable', 'app:%dms' % ms, '--whole', '--or-after', 'app:%.3fs' % limit], 'still:%dms' % ms, 'wait'
                return ['wait-stable', str(ms), '--timeout', str(tmo)], 'still:%dms' % ms, 'wait'
            if 'or_after' in args:
                raise ValueError('or_after requires still')
            label = _str(args.get('label'), 'label', 256)
            argv = ['wait-for']
            if args.get('gone'):
                argv.append('--gone')
            if args.get('contains'):
                argv.append('--contains')
            if args.get('timeout') is not None:
                argv += ['--timeout', str(_num(args['timeout'], 'timeout', 0.5, 300))]
            argv += ['--', label]
            return argv, ('gone:' if args.get('gone') else '') + label[:36], 'wait'

        if op == 'rows':
            only = _str(args.get('only', 'all'), 'only', 16)
            if only not in ONLY_CHOICES:
                raise ValueError('only must be one of %s' % ', '.join(ONLY_CHOICES))
            return ['look', '--only', only], only, 'rows'

        if op == 'tree':
            argv = ['ui-tree']
            if args.get('all'):
                argv.append('--all')
            if args.get('compact', True):
                argv.append('--compact')
            return argv, 'tree', 'read'

        if op == 'look':
            argv = ['look']
            zoom = args.get('zoom')
            if sum(bool(v) for v in (args.get('image'), args.get('diff'), zoom is not None)) > 1:
                raise ValueError('choose one of image, zoom and diff')
            if zoom is not None:
                if isinstance(zoom, dict) and set(zoom) == {'x', 'y', 'w', 'h'}:
                    zoom = ','.join(str(_num(zoom[key], key, -4000 if key in 'xy' else 0.001, 4000))
                                    for key in ('x', 'y', 'w', 'h'))
                argv.append('--zoom=' + _str(zoom, 'zoom', 256))
            if args.get('only') is not None:
                only = _str(args['only'], 'only', 16)
                if only not in ONLY_CHOICES:
                    raise ValueError('only must be one of %s' % ', '.join(ONLY_CHOICES))
                argv += ['--only', only]
            elif args.get('allLabels'):
                argv.append('--all-labels')
            elif args.get('labels') is not None:
                argv += ['--labels', str(_int(args['labels'], 'labels', 0, 200))]
            return argv, args.get('only') or 'look', 'look'

        if op == 'up':
            app = _str(args.get('app'), 'app', 129)
            names = app.split('/')
            if len(names) > 2 or any(not NAME_RE.fullmatch(name) for name in names):
                raise ValueError('up needs an added app alias or member/alias')
            argv = ['up']
            if 'minutes' in args:
                argv += ['--minutes', str(_int(args['minutes'], 'minutes', 1, 1440))]
            if 'appearance' in args:
                if args['appearance'] not in APPEARANCES:
                    raise ValueError('appearance must be light or dark')
                argv += ['--appearance', args['appearance']]
            return argv + [app], '', 'device'
        if op == 'down':
            return ['down'], '', 'device'
        if op == 'relaunch':
            return ['relaunch'], '', 'device'
        if op == 'devices':
            return ['devices'], '', 'device'
        if op == 'snapshot':
            seconds = _num(args.get('timeout', 20), 'timeout', 1, 30)
            return ['snapshot', '--timeout', str(seconds)], '', 'device'
        if op == 'rotate':
            orientation = args.get('orientation')
            if orientation not in ORIENTATIONS:
                raise ValueError('invalid device orientation')
            return ['rotate', orientation], '', 'device'
        if op == 'appearance':
            style = args.get('style')
            if style not in APPEARANCES:
                raise ValueError('appearance must be light or dark')
            return ['appearance', style], '', 'device'
        if op == 'inspect':
            return ['status'], '', 'device'

        if op == 'open_url':
            url = _url(args, 4096)
            if 'wait' in args:
                _num(args['wait'], 'wait', 0.1, 20)
            return ['open-url', url], '', 'action'

        if op == 'net_probe':
            from frostline_net_probe import backend_endpoint

            url = _url(args, 300)
            try:
                backend_endpoint(url)
            except ValueError:
                raise ValueError('net_probe needs an HTTP(S) URL without credentials') from None
            if 'timeout' in args:
                _num(args['timeout'], 'timeout', 0.1, 12)
            return ['net', 'probe', url], '', 'read'

        if op == 'forward_status':
            return ['forward', 'ls'], '', 'read'

        if op == 'autopsy':
            return ['autopsy'], '', 'read'

        if op == 'logs':
            source = _str(args.get('source', 'js'), 'source', 16)
            if source not in RUN_LOG_SOURCES:
                raise ValueError('logs source must be js, native, or app-stdout')
            tail = _int(args.get('tail', RUN_LOG_LINES), 'tail', 1, RUN_LOG_LINES)
            argv = ['logs', '--' + source, '--tail', str(tail)]
            if 'grep' in args:
                argv.append('--grep=' + _str(args['grep'], 'grep', 256))
            cursor = self.log_cursors.get(source, '') if args.get('since_last') else ''
            return [*argv, '--broker-window=' + cursor], source, 'logs'

        if op == 'take':
            act = _str(args.get('action', 'start'), 'action', 16)
            if act not in TAKE_ACTIONS:
                raise ValueError('take action must be start or stop')
            if act == 'start':
                if len(self.started_takes - self.stopped_takes) >= MAX_OPEN_TAKES:
                    raise ValueError('at most %d recordings may run at once in one script: stop one first' % MAX_OPEN_TAKES)
                # always bounded: the run's teardown stops the take, and a client killed before it can still finds it ended
                seconds = _num(args['seconds'], 'seconds', 1, MAX_TAKE_S) if args.get('seconds') is not None else DEFAULT_TAKE_S
                # goru review finding 5: the broker names the take's folder and registers it BEFORE the start call, so the
                # teardown stops it by that identity even when the start's reply is lost
                directory = self._new_take_dir()
                # goru re-review finding 5: the recorder holds a lease on this broker process and ends itself when the run is
                # gone by any path, a crash or SIGKILL included, where no teardown runs
                argv = ['record', directory, '--background', '--seconds', str(seconds), '--owner', self._owner_spec()]
                if args.get('video', True):
                    argv.append('--video')
                with self._lock:
                    self.started_takes.add(directory)
                return argv, directory, 'take-start'
            d = _str(args.get('dir'), 'dir', 512)
            if d not in self.started_takes:
                raise ValueError('take stop accepts only a directory returned by take(action="start") in this run')
            return ['record', '--stop', d], 'stop', 'take-stop'

        raise ValueError('operation %r is not allowed by the run broker' % (op,))

    def _image_room(self):
        return len(self.images) + int(self.active_watch is not None) < MAX_RUN_IMAGES

    def _capture_image(self, encoded, reason=None):
        if not isinstance(encoded, str) or not self._image_room():
            return False
        try:
            png = base64.b64decode(encoded, validate=True)
        except ValueError:
            return False
        import frostline_mcpimg as pictures
        png, _ = pictures.fit_png(png, MAX_RUN_IMAGE_BYTES)
        if png is None:
            return False
        self.images.append(pictures.image_block(png))
        if reason:
            self.image_reasons.append({'index': len(self.images), 'reason': reason})
        return True

    def _look_reply(self, result, args):
        from frostline_lookdiff import perceive, take_presented

        current = take_presented(result)
        explicit = bool(args.get('image') or args.get('zoom') is not None or args.get('diff'))
        room = self._image_room()
        inline = result.pop('png_b64', None)
        png = perceive(result, current, self.last_presented, diff=args.get('diff', False),
                       auto=self.capture_images and not explicit, allow_image=room and self.capture_images,
                       after_action=self.after_action)
        self.last_presented, self.after_action = current, False
        if self.capture_images and not room and result.get('image_reason'):
            return 'execute may attach at most three images'
        if self.capture_images and (inline or png or args.get('image') or args.get('zoom') is not None):
            encoded = inline or (base64.b64encode(png).decode() if png else None)
            result['image_attached'] = self._capture_image(encoded, result.get('image_reason'))
            if not result['image_attached']:
                result['image_error'] = 'unavailable'
        result.pop('path', None)
        return None

    def _expect_image(self, result):
        if self.capture_images and result.get('error') == 'expectation':
            result['image_reason'] = 'failed-expectation'
            if not self._image_room():
                result['image_error'] = 'budget'
            else:
                result['image_attached'] = self._capture_image(result.get('png_b64'), result['image_reason'])

    def _logs_reply(self, reply: dict, source: str, tail: int) -> dict:
        cursor, lines = reply.get('cursor'), reply.get('lines')
        if (not isinstance(cursor, str) or not re.fullmatch(r'(?:[0-9]{1,20}:){2}[0-9]{1,20}', cursor)
                or not isinstance(lines, list) or type(reply.get('truncated')) is not bool):
            return {'ok': False, 'error': 'protocol-error', 'message': 'invalid bounded logs reply'}
        truncated = reply['truncated'] or len(lines) > tail
        out: dict[str, object] = {'ok': True, 'source': source, 'truncated': truncated, 'lines': []}
        available = RUN_LOG_BYTES - result_size(out)
        newest = []
        for line in reversed(lines[-tail:]):
            if source == 'js':
                if not isinstance(line, dict) or not isinstance(line.get('message'), str):
                    return {'ok': False, 'error': 'protocol-error', 'message': 'invalid JS log row'}
                line = {k: line[k] for k in ('kind', 'level', 'message') if isinstance(line.get(k), str)}
            elif not isinstance(line, str):
                return {'ok': False, 'error': 'protocol-error', 'message': 'invalid native log row'}
            available -= result_size(line) + 1  # includes the comma between rows
            if available < 0:
                out['truncated'] = True
                break
            newest.append(line)
        out['lines'] = list(reversed(newest))
        self.log_cursors[source] = cursor
        return out

    def _diagnose(self, op: object, res: dict[str, Any]) -> None:
        """Attach the screen's rows to the failure that ended the run. The lookup is backend work: it is charged like a call."""
        failure = self.first_failure
        assert failure is not None
        fail_rows = res.get('rows')
        if not self.scoped and fail_rows is None and op not in PRIVATE_FAILURE_OPS | {'rows', 'logs', 'autopsy'}:
            with self._lock:
                self.calls += 1
                over = self.calls > self.max_calls
            try:
                snap = None if over or (self.deadline is not None and time.monotonic() >= self.deadline) \
                    else self._run_cli(['look', '--only', 'all'])
                if isinstance(snap, dict) and snap.get('ok') and result_size(snap) <= MAX_CALL_REPLY_BYTES:
                    fail_rows = snap.get('rows')
            except Exception:   # noqa: BLE001
                fail_rows = None
        if fail_rows is not None:
            res['rows'] = fail_rows
        failure['rows'] = fail_rows

    def adopt_uncaught(self) -> bool:
        """The script died of a FrostlineError it did not catch: the run fails with that call's typed error and evidence, as if the
        call had ended it. Only the prelude's own report counts (see _uncaught), never anything the script printed, so a failure
        the script caught, an error of its own, a thrown string or null, or a forged stack is the script's (script-error)."""
        report = self.uncaught
        if self.first_failure is not None or report is None or report['kind'] != 'frostline':
            return False
        failure = self.failures.get(report['failure_id'])
        if failure is None:
            return False
        self.first_failure = failure
        self._diagnose(str(failure['call'].get('verb')), {})
        return True

    def _uncaught(self, req: dict[str, Any]) -> dict[str, Any]:
        """the prelude's one report of how the script ended, sent from the handler of the script's rejection: {failure_id,
        kind}, kind frostline (the value is a FrostlineError this prelude raised for that call) or other. Not a call: it is not
        charged, not stopped by a failed run, and the last report wins."""
        args = req.get('args')
        valid = (isinstance(args, dict) and set(args) == {'failure_id', 'kind'} and args['kind'] in ('frostline', 'other')
                 and (args['failure_id'] is None or type(args['failure_id']) is int)
                 and (args['kind'] == 'frostline') == (args['failure_id'] is not None))
        if not valid or len(req) != 2:
            return {'ok': False, 'error': 'usage', 'message': 'uncaught takes failure_id and kind'}
        with self._lock:
            self.uncaught = {'failure_id': args['failure_id'], 'kind': args['kind']}
        return {'ok': True}

    def _record(self, seq: int, failure: dict[str, Any], terminal: bool) -> dict[str, Any]:
        """the one place a failure is kept: it ends the run (first_failure) or waits to be caught (failures)"""
        failure['id'] = seq
        self.clean_next(failure)
        if terminal:
            if self.first_failure is None:
                self.first_failure = failure
        else:
            self.failures[seq] = failure
            for old in sorted(self.failures)[:-MAX_KEPT_FAILURES]:
                del self.failures[old]
        return failure

    def _reject(self, op: object, seq: int, t0: float, message: str, *, error: str = 'usage', terminal: bool | None = None,
                from_verb: bool = False, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """Answer a failed call. TERMINAL None asks the classifier (ends_run); True is a malformed call."""
        dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
        verb = (op if isinstance(op, str) else type(op).__name__)[:40]
        entry = {'verb': verb, 'target': '', 'ms': dt_ms, 'settled': None, 'ok': False}
        self.trace.append(entry)
        if terminal is None:
            terminal = ends_run(verb, {'error': error, **(extra or {})}, from_verb)
        self._record(seq, {'call': entry, 'error': error, 'message': message, **(extra or {})}, terminal)
        if self.journal:
            append_journal({'ts': time.time(), 'kind': 'run_call', 'run_id': self.run_id, 'seq': seq,
                            'device': self.device, 'verb': verb, 'target': '', 'ms': dt_ms,
                            'settled': None, 'ok': False, 'error': error})
        return {'ok': False, 'error': error, 'message': message, 'failure_id': seq, **(extra or {})}

    @staticmethod
    def _watch_ends(raw: object) -> bool:
        """does the recorder's failed reply (or its absence) end the run? The same classifier as every other call"""
        if not isinstance(raw, dict):
            return True   # no reply at all: the transport lost it
        return ends_run('watch', raw, 'cmd' in raw)

    def _watch_done(self, result: dict[str, Any], seq: int, t0: float) -> dict[str, Any]:
        """a watch result that failed is answered through the one failure path (its `_ends` is the classifier's verdict)"""
        if result.get('ok') is not False:
            return result
        return self._reject('watch', seq, t0, str(result.get('message')), error=str(result.get('error')),
                            terminal=bool(result.get('_ends')))

    def _watch_call(self, args, seq: int, t0: float):
        if not isinstance(args, dict):
            raise MalformedCall('watch needs options')
        action = args.get('action')
        if action == 'stop' and set(args) == {'action'}:
            if self.active_watch is None:
                raise REGION.RegionError('capture', 'this script has no active watch')
            return self._watch_done(self._watch_finish(), seq, t0)
        if action != 'start':
            raise MalformedCall('watch takes the action start or stop')
        if self.active_watch is not None:
            raise REGION.RegionError('busy', 'finish the current watch first')
        if self.capture_images and not self._image_room():
            raise REGION.RegionError('image-budget', 'execute may attach at most three images')
        rec = self.token_policy
        if self.scoped and rec is not None:
            if AUTH.device_for(rec, self.device) != self.device:
                raise AUTH.Refused(403, 'scope', 'watch requires access to the selected device')
            AUTH.require_verb_scope(rec, 'record')
        shape = {key: value for key, value in CODE.methods()['watch']['args'].items() if key != 'during'}
        if (bad := CODE.mismatch({key: value for key, value in args.items() if key != 'action'}, shape)) is not None:
            key = VERBS.shown_key(bad) if bad else 'options'
            raise TypedArgsError('watch', f'refused {key}', [key])
        target = args.get('target')
        argv = REGION.target_args(target)
        count = _int(args.get('frames', 8), 'frames', 2, 12)
        scale = args.get('scale', 1)
        if not (type(scale) is int and scale == 1 or scale == 'native'):
            raise ValueError('watch scale is 1 or native')
        native = scale == 'native'
        expected = REGION.point_rect(args['expectedEnd']) if 'expectedEnd' in args else None
        directory = self._new_take_dir()
        reservation = contextlib.ExitStack()
        if self.scoped and rec and rec.get('name') and rec.get('hash'):
            reservation.enter_context(AUTH.room(rec, (576 if native else 160) << 20, floor=True))
        lease = (directory, count, native, expected, reservation)
        with self._lock:
            closed = self.closed
            if not closed:
                self.active_watch = lease
        if closed:
            reservation.close()
            return {'ok': False, 'error': 'run-stopped', 'message': 'the run is over'}
        options = ['--native', '--max-mb=512'] if native else ['--max-mb=96']
        result = self._run_cli(['record', directory, '--background', '--watch-window', '--seconds=wall:8s',
                                '--fps=15', '--min-frames=1', '--owner=' + self._owner_spec(), *options, *argv])
        if self.closed:
            # Teardown could have tried to stop a recorder that had not started yet.
            self._watch_finish(publish=False, lease=lease)
            return {'ok': False, 'error': 'run-stopped', 'message': 'the run is over'}
        if not isinstance(result, dict) or not result.get('ok'):
            self._watch_finish(publish=False)
            return self._watch_done({'ok': False, 'error': 'capture-start', 'message': 'the region capture could not start',
                                     '_ends': self._watch_ends(result)}, seq, t0)
        return {'ok': True}

    def _watch_finish(self, publish=True, lease=None):
        with self._lock:
            if lease is None:
                lease = self.active_watch
            if self.active_watch is lease:
                self.active_watch = None
        if lease is None:
            return {'ok': False, 'error': 'capture', 'message': 'this script has no active watch'}
        directory, count, native, expected, reservation = lease
        prefix = ['--json', *(['--device', self.device] if self.device else [])]
        settled = None
        stopped = None
        try:
            if publish and self.first_failure is None:
                settled = self._run_cli(['wait-stable', '250', '--timeout=wall:2s', '--or-after=wall:2s'],
                                        max_seconds=3)
        finally:
            try:
                stopped = self.cleanup_cli([*prefix, 'record', '--stop', directory], self.run_id)
            except (OSError, ValueError):
                stopped = None
            finally:
                reservation.close()
        try:
            if not isinstance(stopped, dict) or not (stopped.get('ok') or stopped.get('error') == 'still'):
                error = (stopped or {}).get('error') if isinstance(stopped, dict) else None
                ends = self._watch_ends(stopped)
                if error not in ('not-found', 'no-frames', 'tracking', 'ambiguous', 'unsupported', 'busy', 'budget'):
                    error = 'capture'
                return {'ok': False, 'error': error, 'message': 'the region take did not complete', '_ends': ends}
            if not publish:
                return {'ok': True}
            result, png = REGION.contact_strip(Path(directory), count, native, MAX_RUN_IMAGE_BYTES, expected)
            result['settled'] = bool((settled or {}).get('ok') and (settled or {}).get('still', True))
            result['image_attached'] = self.capture_images and self._capture_image(base64.b64encode(png).decode('ascii'), 'watch')
            if not self.capture_images:
                result['image_reason'] = NO_IMAGE_CHANNEL
            return result
        finally:
            # An ambiguous stop may still be writing. Its PID lease ends when this run exits.
            if isinstance(stopped, dict) and (stopped.get('ok') or stopped.get('error') in
                    ('still', 'not-found', 'no-frames', 'tracking', 'ambiguous', 'unsupported')):
                shutil.rmtree(directory, ignore_errors=True)

    def _record_call(self, args, seq, started):
        if not isinstance(args, dict) or args.keys() - {'target', 'path', 'seconds', 'scale', 'video'}:
            raise ValueError('record takes a target and optional path, scale, seconds and video')
        flag, value = REGION.target_args(args.get('target'))[0][2:].split('=', 1)
        flags = {flag: value, 'min-frames': 1}
        if 'seconds' in args:
            flags['seconds'] = args['seconds']
        scale = args.get('scale', 1)
        if scale == 'native':
            flags['native'] = True
        elif type(scale) is not int or scale != 1:
            raise ValueError('record scale is 1 or native')
        if 'video' in args:
            flags['video'] = args['video']
        path = args.get('path', f'out/{self.run_id}-{seq}-recording')
        return self._generic_call({'name': 'record', 'args': {'pos': [path], 'flags': flags}}, seq, started)

    def _artifact_call(self, args):
        if not isinstance(args, dict):
            raise MalformedCall('expected artifact options')
        root = artifact_root(self.token_policy, state_dir())
        action = args.get('action')
        if action == 'list' and not args.keys() - {'action', 'cursor', 'limit'}:
            return ART.list_artifacts(root, cursor=args.get('cursor'), limit=args.get('limit', 25))
        if action == 'read' and not args.keys() - {'action', 'id', 'range'}:
            interval = args.get('range', {})
            if isinstance(interval, dict) and not interval.keys() - {'offset', 'length'}:
                return ART.read_artifact(root, args.get('id'), offset=interval.get('offset', 0),
                                         length=interval.get('length', ART.MAX_RANGE))
        if action not in ('list', 'read'):
            raise MalformedCall('artifacts takes the action list or read')
        raise ValueError('expected artifacts.list options or artifacts.read ID and range')

    def _motion_reference(self, root: Path) -> Path:
        # This index is private to the caller area and the selected device.
        key = hashlib.sha256((self.device or '').encode()).hexdigest()
        workspace = root / ART.WORKSPACE
        if workspace.resolve() != workspace:
            raise ValueError('motion workspace cannot use symlinks')
        return workspace / f'.motion-last-{key}'

    def _generic_call(self, args, seq, started, *, hot=False):
        from frostline_run_verbs import (
            artifact_path,
            generic_outputs,
            project,
            read_plan,
            translate,
        )

        if not isinstance(args, dict) or args.keys() - {'name', 'args'}:
            raise ValueError('expected a verb name and options')
        name = args.get('name')
        rec = self.token_policy
        VERBS.checked_route(name, rec, self.device)
        options = VERBS.normalized(name, args.get('args', {}), admin=rec is None or AUTH.is_admin(rec))
        root = artifact_root(rec, state_dir())
        motion = options['pos'][0] if name == 'motion' and options['pos'] else None
        if motion in ('analyze', 'stutter', 'timeline') and len(options['pos']) == 1:
            reference = self._motion_reference(root)
            try:
                with os.fdopen(os.open(reference, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding='utf-8') as saved:
                    capture = saved.read(241)
            except FileNotFoundError:
                return self._reject(name, seq, started, 'No motion capture on this device yet. Call d.motion.stop() first.',
                                    error='not-found', terminal=False)
            options['pos'].append(capture)
        route, argv = translate(name, options, root, rec, self.device)
        flags = options.get('flags', {})
        screen = route.get('screen')
        want_image = self.capture_images and screen and options.get('image', False)
        zoom = flags.get('zoom') if screen else None
        if zoom and want_image:
            raise ValueError('choose one of image and zoom')
        if self.capture_images and (want_image or zoom) and not self._image_room():
            return self._reject(name, seq, started, 'execute may attach at most three images', error='image-budget')
        sidecar = bool(rec and rec.get('name') and rec.get('hash'))
        writes = route.get('writes') or any(flags.get(flag[2:]) for flag in route.get('writes_flags', []))
        targets = generic_outputs(route, options, root) if writes else []
        amount = 64 << 20 if writes else 0
        if name == 'report':
            amount = math.ceil(flags.get('max-mb', 200) * (1 << 20))
        if name == 'record':
            max_mb = flags.get('max-mb') or 512
            if not flags.get('max-mb'):
                argv = [word for word in argv if not word.startswith('--max-mb=')]
                argv.append('--max-mb=512')
            amount = math.ceil(max_mb * (1 << 20))
        if name == 'take':
            amount = math.ceil(flags.get('max-mb', 512) * (1 << 20))
            if 'max-mb' not in flags:
                argv.append('--max-mb=512')
        if name in ('state-save', 'state-restore'):
            amount = int(flags.get('limit-mib', 2048) or 2048) << 20
        if name == 'motion':
            amount = math.ceil(max(flags.get('mb', 64), flags.get('max-mb', 512) if options['pos'][0] == 'stop' else 0) * (1 << 20))
        if name in ('report', 'doctor', 'snapshot') and writes and 'out' not in flags:
            dest = Path(artifact_path(root, f'out/{self.run_id}-{seq}', output=True))
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            argv.append('--out=' + str(dest))
            targets.append(dest)
        input_data = None
        if route.get('stdin') == 'json':
            input_data = read_plan(argv[-1])
            argv[-1] = '-'
        if sidecar:
            if self.scoped and name == 'add':
                AUTH.add_allowed(rec, argv)
            argv, _ = AUTH.own_runs(rec, self.device, argv, root)
            limit = AUTH.list_limit(rec, argv) if argv else None
        else:
            limit = None
        if screen:
            if want_image:
                argv.append('--inline-png')
            if self.capture_images:
                argv.append('--remember-frame')
        if name == 'record' and flags.get('status'):
            targets = []
        publishing = bool(targets)
        # Reserve both the CLI output and the independently readable payload.
        # When a directory is archived its headers need a little extra space.
        publish_limit = min(ART.MAX_ARTIFACT, amount + (32 << 20))
        reserve = amount + (publish_limit if publishing else 0)
        reservation = (AUTH.room(rec, reserve + (AUTH.source_bytes(rec, argv) if argv else 0), floor=True)
                       if sidecar and writes else contextlib.nullcontext())
        handles = []
        with reservation:
            for target in targets:
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            reply = self._run_cli(argv, input_data=input_data, hot=hot)
            if not isinstance(reply, dict):
                return self._reject(name, seq, started, 'the verb returned no result object', error='protocol-error')
            if result_size(reply) > MAX_CALL_REPLY_BYTES:
                return self._reject(name, seq, started, 'verb reply exceeds its budget', error='budget')
            if screen and reply.get('ok'):
                if issue := self._look_reply(reply, {'image': want_image, 'zoom': zoom}):
                    return self._reject(name, seq, started, issue, error='image-budget') | {
                        'image_reason': reply['image_reason']}
            if self.scoped and name in ('devices', 'ps', 'run-list'):
                bounded = AUTH.filter_output({**(rec or {}), 'devices': [self.device]}, argv, self.device,
                                              json.dumps(reply).encode(), limit)
                reply = json.loads(bounded.splitlines()[-1])
            if self.scoped and sidecar and name == 'add':
                AUTH.note_app(rec, argv, bool(reply.get('ok')))
            if reply.get('ok') or name in ('record', 'take') and reply.get('error') in ('still', 'expectation', 'step-failed'):
                kind = {'record': 'recording', 'doctor': 'report'}.get(name, name)
                if kind not in ART.KINDS:
                    kind = 'output'
                if name == 'snapshot':
                    targets = [target / 'snapshot.tar' for target in targets]
                for source in targets:
                    # Some verbs write only when they have new evidence, e.g. optional plots.
                    if source.exists() or name in ('snapshot', 'screenshot', 'record', 'take', 'report'):
                        handles.append(ART.publish(root, source, kind, self.run_id, limit=publish_limit))
                if motion == 'stop' and handles:
                    reference = self._motion_reference(root)
                    reference.parent.mkdir(mode=0o700, exist_ok=True)
                    fd, staged_name = tempfile.mkstemp(dir=reference.parent)
                    staged_path = Path(staged_name)
                    try:
                        with os.fdopen(fd, 'w', encoding='utf-8') as staged:
                            staged.write(options['pos'][1])
                        staged_path.replace(reference)
                    finally:
                        staged_path.unlink(missing_ok=True)
        kept = {'artifact': handles[0], 'artifacts': handles} if handles else {}
        self._expect_image(reply)
        if not reply.get('ok'):
            error = reply.get('error')
            if not isinstance(error, str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,39}', error):
                error = 'device-error'
            details = {key: reply[key] for key in ('image_reason', 'image_attached', 'image_error') if key in reply}
            if 'next' in reply:
                details['next'] = reply['next']   # the verb's own next call; Broker.clean_next decides what a script may see
            if error == 'expectation':
                details.update(project({key: reply[key] for key in ('first_unmet', 'screen') if key in reply}))
            rejected = self._reject(name, seq, started, failure_message(name, error, reply), error=error,
                                    from_verb='cmd' in reply, extra=details)
            return rejected | kept
        entry = {'verb': name, 'target': '', 'ms': round((time.monotonic() - started) * 1000.0, 1), 'settled': None, 'ok': True}
        if argv[0] in AUTH.EXPECT_ACTIONS:
            self.after_action = 'unchanged' if (reply.get('effect') or {}).get('screen_changed') is False else True
        self.trace.append(entry)
        if self.journal:
            append_journal(dict(entry, ts=time.time(), kind='run_call', run_id=self.run_id, seq=seq, device=self.device))
        projected = device_reply('snapshot', reply) if name == 'snapshot' else project(reply)
        if motion == 'stop':
            projected.pop('out', None)
            projected['capture'] = options['pos'][1]
        return projected | kept

    def _typed_call(self, path: str, spec: dict[str, Any], args: dict[str, Any], seq: int, started: float) -> dict[str, Any]:
        """Dispatch only catalogued methods. The caller cannot choose a CLI route."""
        if spec.get('route'):
            if path == 'motion.stop' and 'output' not in args:
                args = {**args, 'output': f'out/{self.run_id}-{seq}-motion'}
            options = CODE.route_args(spec, args)
            if path == 'state.pushFile' and not AUTH.APPNAME.fullmatch(args['app']):
                raise ValueError('pushFile needs an added app name or bundle ID')
            if path == 'test.flow':
                if Path(args['file']).is_absolute() or not args['file'].endswith(('.yaml', '.yml')):
                    raise ValueError('flow takes a staged Maestro YAML file')
                if os.environ.get(AUTH.PIPE_ENV):
                    source = VERBS.artifact_path(artifact_root(self.token_policy, state_dir()), args['file'])
                    if why := AUTH.piped_flow_refusal(VERBS.read_plan(source).decode('utf-8')):
                        raise ValueError(why)
                options['flags'].setdefault('output', f'out/{self.run_id}-{seq}')
            return self._generic_call({'name': spec['route'], 'args': options}, seq, started)
        custom = spec['custom']
        if custom == 'artifacts':
            return self._artifact_call({**args, 'action': 'read' if 'id' in args else 'list'})
        if custom == 'net_unavailable':
            if self.token_policy is not None:
                AUTH.authorize_code_call(self.token_policy, self.device, ['net'])
            return self._reject(path, seq, started, 'This kit has no device network tape lifecycle',
                                error='unsupported', terminal=False)
        if custom == 'expect':
            route, options = 'expect', {'flags': VERBS.condition_flags(args)}
        elif custom == 'gesture':
            route, options = VERBS.gesture_args(args)
        else:
            raise ValueError('operation has no broker route')
        return self._generic_call({'name': route, 'args': options}, seq, started)

    def _pause(self, path: str, args: dict[str, Any], seq: int, started: float) -> dict[str, Any]:
        """d.wait({ms}) (and the predicate form's polls): a pause of ms app milliseconds, ms times the device's time scale of host
        time. A pause that would end after the run's deadline is refused at once, without waiting: the script can catch it."""
        ms = _num(args['ms'], 'ms', 0, MAX_TIMEOUT_S * 1000)
        scale = max(1, self.time_scale)
        host_s = ms / 1000.0 * scale
        if self.deadline is not None and time.monotonic() + host_s > self.deadline:
            left = max(0.0, (self.deadline - time.monotonic()) * 1000.0 / scale)
            return self._reject(path, seq, started, f'd.wait({{ms: {ms:g}}}) would end after the run\'s {timeout_advice(self.timeout)}; '
                                f'about {left:.0f} app ms remain', error='timeout', terminal=False)
        time.sleep(host_s)
        entry = {'verb': path, 'target': f'{ms:g}ms', 'ms': round((time.monotonic() - started) * 1000.0, 1), 'settled': None, 'ok': True}
        self.trace.append(entry)
        if self.journal:
            append_journal(dict(entry, ts=time.time(), kind='run_call', run_id=self.run_id, seq=seq, device=self.device))
        return {'ok': True, 'waited_ms': ms}

    def _typed_direct(self, spec: dict[str, Any], args: dict[str, Any]) -> tuple[str, dict[str, Any], int, dict[str, Any]] | None:
        """Adapt typed arguments to the existing bounded device handlers."""
        if 'direct' in spec:
            return spec['direct'], args, 1, {}
        custom = spec['custom']
        if custom == 'look':
            return 'look', args, 1, {}
        if custom == 'wait':
            return 'wait', VERBS.rename(args, {'orAfter': 'or_after'}), 1, {}
        if custom == 'logs':
            return 'logs', VERBS.rename(args, {'sinceLast': 'since_last'}), 1, {}
        if custom == 'key':
            flags = VERBS.condition_flags(args.pop('expect', {}), prefix='expect-')
            hold = args.pop('holdMs', None)
            if hold is not None:
                args['hold'] = f'{_int(hold, "holdMs", 1, 60000)}ms'
            return 'key', args, 1, flags
        if custom == 'type':
            flags = VERBS.condition_flags(args.pop('expect', {}), prefix='expect-')
            if type(args.get('submit')) is bool and args.pop('submit'):
                args['submit'] = 'return'
            return 'type', VERBS.rename(args, {'into': 'target', 'clear': 'replace'}), 1, flags
        if custom == 'tap':
            target = args.pop('target')
            count = _int(args.pop('count', 1), 'count', 1, 10)
            flags = VERBS.condition_flags(args.pop('expect', {}), prefix='expect-')
            args = VERBS.rename(args, {'holdMs': 'hold_ms'})
            if isinstance(target, str):
                import frostline_look as LK
                target = {'ref' if LK.is_ref(target) else 'label': target}
            if {'text', 'id'}.intersection(target):
                name = 'text' if 'text' in target else 'id'
                target = {name if name == 'text' else 'label': target[name]}
            if not {'label', 'text'}.intersection(target) and {'contains', 'index', 'wait'}.intersection(args):
                raise ValueError('contains, index and wait require a label, ID or visible text')
            return 'tap', {**target, **args}, count, flags
        return None

    @property
    def device(self) -> str | None:
        """the device the current call acts on: the one the script named with d.on(NAME), else the run's"""
        return self._call_device or self._device

    @device.setter
    def device(self, name: str | None) -> None:
        self._device = name

    def canonical_device(self, name: str) -> str:
        """What the core makes of --device NAME for this member (authz.MemberDevice, frostline_users.member_device): a name the
        owner store knows stays as it is, any other becomes u<uid>-NAME in the member's namespace. The pin is checked against
        this name and the CLI is sent this name, so the two can never differ (REVIEW-goru-jail finding 2). The owner store is
        service-only, so a member's run reads who owns a name from the device list its admission already read."""
        import frostline_users as USERS
        if not USERS.multi_user():
            return name
        import pwd
        account = pwd.getpwuid(os.getuid()).pw_name
        rows = self._devices() if self._devices is not None else None
        if isinstance(rows, list):
            if any(isinstance(row, dict) and row.get('device') == name and row.get('owner') for row in rows):
                return name
            return USERS.member_device(account, name, Path('/nonexistent')) or name
        try:   # no list: the owner store answers (a service run)
            return USERS.member_device(account, name, Path('devices')) or name
        except USERS.OwnerStoreError:
            if self.scoped:
                raise   # a pin is checked against a name nobody could resolve: refuse
            return name   # the member's own run: the core maps the name as written

    def _bound(self, req: object) -> tuple[object, str | None, dict[str, Any] | None]:
        """a typed call made through d.on(NAME) carries its device: take it off the envelope. The name is made the one the core
        would act on (canonical_device) and that name alone is checked against the pin and sent; the core still checks the owner
        call by call"""
        if not (isinstance(req, dict) and req.get('op') == 'device' and isinstance(req.get('args'), dict)
                and 'device' in req['args']):
            return req, None, None
        args = dict(req['args'])
        name = args.pop('device')
        import frostline_users as USERS
        if not isinstance(name, str) or not name or USERS.device_name_error(name, allow_auto=False) is not None:
            return req, None, {'ok': False, 'error': 'usage', 'message': 'd.on takes a device name: ' + (
                (USERS.device_name_error(name, allow_auto=False) or 'not empty') if isinstance(name, str) else 'a string')}
        try:
            canonical = self.canonical_device(name)
        except (ValueError, OSError) as error:   # a name too long once prefixed, or an owner store that did not answer
            return req, None, {'ok': False, 'error': 'usage' if isinstance(error, ValueError) else 'permission',
                               'message': str(error)[:200] if isinstance(error, ValueError) else f'could not tell who owns device {name}'}
        return {**req, 'args': args}, None if canonical == self._device else canonical, None

    def handle(self, req: object) -> dict[str, Any]:
        """One guest envelope -> one reply, stamped with the run's elapsed time (the sandbox has no clock of its own). The one
        clock: time.monotonic, in app time (SKILL.md: durations are app time) so a --time-scale N device reads 1/N of the wall,
        rounded here and nowhere else, and never moving backwards."""
        t0 = time.monotonic()
        before = self.time_scale
        req, bound, refused = self._bound(req)
        self._call_device = bound
        try:
            reply = refused if refused is not None else self._handle(req)
        finally:
            self._call_device = None
        if isinstance(reply, dict):
            if not (reply.get('ok') and self._pages(req)):   # only a successful page's `next` is an offset or cursor
                self.clean_next(reply)   # the one choke point: every reply a script can read, direct calls included, passes here
            now = time.monotonic()
            with self._lock:
                # the time before this call ran at the scale it started with; the call itself at the scale it reported
                self._app_ms += (max(0.0, t0 - self._stamped) * 1000.0 / before + (now - t0) * 1000.0 / self.time_scale)
                self._stamped = now
                elapsed = round(self._app_ms, 1)
                scale = self.time_scale
            reply['run_elapsed_ms'] = elapsed
            reply['call_ms'] = round((now - t0) * 1000.0 / scale, 1)
            if scale > 1:
                reply.setdefault('time_scale', scale)
        return reply

    @staticmethod
    def _pages(req: object) -> bool:
        """does this call's `next` page through results (a search offset, an artifact cursor) instead of hinting at a command?"""
        if not isinstance(req, dict):
            return False
        args = req.get('args')
        return req.get('op') in ('search', 'artifacts') or (
            req.get('op') == 'device' and isinstance(args, dict) and args.get('path') == 'test.artifacts')

    def clean_next(self, record: dict[str, Any]) -> None:
        """a verb's `next` is text from outside the script's sandbox: what a script (and a model reading it) sees is stripped of
        control and BiDi characters, capped, and dropped when it names a host path or, for a member, an admin-only option"""
        if 'next' not in record:
            return
        if type(record['next']) is int:
            return   # a search page's offset, not a hint
        cleaned = safe_next(record['next'], member=self.scoped)
        if cleaned is None:
            del record['next']
        else:
            record['next'] = cleaned

    def _budget(self) -> dict[str, Any]:
        """what is left of the run, for a guest that paces itself (d.wait with a predicate): calls, and app ms to the deadline"""
        with self._lock:
            left: dict[str, Any] = {'calls_left': max(0, self.max_calls - self.calls)}
        if self.deadline is not None:
            left['run_left_ms'] = round(max(0.0, self.deadline - time.monotonic()) * 1000.0 / max(1, self.time_scale), 1)
        return left

    def _pace_clock(self) -> None:
        """each reading takes the next slot, CLOCK_MIN_INTERVAL_S after the last one, and waits for it outside the lock: a guest that
        spins on Date.now() is slowed to the pace instead of keeping the broker (and its host CPU) busy. A run has one guest, so
        its readings and its calls never overlap; the lock is never held while waiting all the same"""
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._clock_slot)
            self._clock_slot = slot + CLOCK_MIN_INTERVAL_S
        if slot > now:
            time.sleep(slot - now)

    def _stopped(self) -> dict[str, Any]:
        """what every call after a run-ending failure is told: which call ended the run, why, and that nothing more runs"""
        first = self.first_failure or {}
        call = first.get('call') or {}
        why = str(first.get('message') or first.get('error') or 'a failure')[:300]
        return {'ok': False, 'error': 'run-stopped', 'cause': first.get('error'),
                'message': 'the run was stopped by %s (%s): %s. A failure that leaves the device unverified, or a budget or '
                           'security stop, ends the run; no later call runs.' % (call.get('verb') or 'a call', first.get('error'), why)}

    def _handle(self, req):
        """One guest envelope -> one reply. Every envelope is charged to the call budget, valid or not. An invalid envelope
        and a failure that leaves the device unverified end the run; any other typed failure is the script's to catch."""
        if isinstance(req, dict) and req.get('op') == 'uncaught':
            return self._uncaught(req)
        if isinstance(req, dict) and req.get('op') == 'clock':
            # a reading of the run's clock: not a call (not charged, not stopped by a failed run), but paced. handle() stamps it
            self._pace_clock()
            if req.keys() != {'op', 'args'} or req['args'] != {}:
                return {'ok': False, 'error': 'usage', 'message': 'clock takes no arguments'}
            return {'ok': True, **self._budget()}
        with self._lock:
            if self.closed:
                return {'ok': False, 'error': 'run-stopped', 'message': 'the run is over'}
            closing_watch = self.active_watch is not None and req == {'op': 'watch', 'args': {'action': 'stop'}}
            if self.first_failure and not closing_watch:
                self.after_failure += 1
                if self.after_failure > MAX_AFTER_FAILURE:
                    self.hangup = True
                return self._stopped()
            if self.calls >= self.max_calls:
                self.limit_hit = True
                limit = {'ok': False, 'error': 'call-limit', 'message': 'exceeded %d inner calls in one run' % self.max_calls}
                verb = (req.get('op') if isinstance(req, dict) else None)
                self._record(self.calls + 1, {'call': {'verb': str(verb)[:40], 'target': '', 'ms': 0, 'settled': None, 'ok': False},
                                              'error': 'call-limit', 'message': limit['message']}, True)
                return limit   # the next call is answered run-stopped, and counts toward the hangup
            self.calls += 1
            seq = self.calls
        t0 = time.monotonic()
        op = req.get('op') if isinstance(req, dict) else None
        typed_path = None
        repeat, expect_flags = 1, {}
        try:
            if not isinstance(req, dict) or req.keys() - {'op', 'args'}:
                raise MalformedCall('expected an operation and typed arguments')
            args = req.get('args') if 'args' in req else {}
            if self.deadline is not None and t0 >= self.deadline:
                late = f'the run reached its {timeout_advice(self.timeout)} before this call'
                with self._lock:
                    self._record(seq, {'call': {'verb': str(op)[:40], 'target': '', 'ms': 0, 'settled': None, 'ok': False},
                                       'error': 'timeout', 'message': late}, True)
                return {'ok': False, 'error': 'timeout', 'message': late}
            if op == 'screenshot':
                if not isinstance(args, dict) or args.keys() - {'path', 'native', 'scale'}:
                    raise ValueError('screenshot needs an output path and optional native or scale options')
                flags = {k: args[k] for k in ('native', 'scale') if k in args}
                if 'scale' in flags and (type(flags['scale']) is not int or flags['scale'] not in (1, 2, 3)):
                    raise ValueError('screenshot scale is 1, 2 or 3')
                if 'scale' in flags:
                    flags['scale'] = str(flags['scale'])
                return self._generic_call({'name': 'screenshot', 'args': {'pos': [args.get('path')], 'flags': flags}}, seq, t0, hot=True)
            if op == 'search':
                return {'ok': True, **CODE.search(args)}
            if op == 'device':
                if not isinstance(args, dict) or set(args) != {'path', 'options'}:
                    raise MalformedCall('expected a typed device method and its options')
                path = args['path'] if isinstance(args['path'], str) else None
                spec = CODE.methods().get(path or '')
                if path is None or spec is None or path in ('watch', 'on'):   # both run in the prelude
                    raise MalformedCall('operation is not allowed by the run broker')
                typed_path = path   # only a validated method makes its refusals the script's to catch
                args = args['options']
                if (bad := CODE.mismatch(args, spec['args'])) is not None:
                    key = VERBS.shown_key(bad) if bad else 'options'
                    raise TypedArgsError(typed_path, f'refused {key}', [key])
                if typed_path == 'wait' and 'ms' in args and 'still' not in args:
                    return self._pause(typed_path, args, seq, t0)   # d.wait({ms}): the broker's own pause, no device call
                direct = self._typed_direct(spec, args) if ('direct' in spec or 'custom' in spec) else None
                if direct is None:
                    return self._typed_call(typed_path, spec, args, seq, t0)
                op, args, repeat, expect_flags = direct
            if op == 'artifacts':
                return self._artifact_call(args)
            if op == 'watch':
                return self._watch_call(args, seq, t0)
            if op == 'record':
                return self._record_call(args, seq, t0)
            if op == 'snapshot':
                if not isinstance(args, dict) or args.keys() - {'timeout'}:
                    raise ValueError('snapshot takes an optional timeout')
                seconds = _num(args.get('timeout', 20), 'timeout', 1, 30)
                return self._generic_call({'name': 'snapshot', 'args': {'flags': {'timeout': seconds}}}, seq, t0)
            if self.scoped and self.token_policy is not None and op == 'take':
                AUTH.authorize_code_call(self.token_policy, self.device, ['record'])
            argv, target, kind = self._translate(op, args)
            if repeat == 2 and op == 'tap' and ('ref' in args or 'x' in args):
                argv, repeat = [*argv, '--count', '2'], 1
            action_argv = _with_expect(argv, expect_flags)
            if self.scoped and self.token_policy is not None:
                AUTH.authorize_code_call(self.token_policy, self.device, action_argv)
        except MalformedCall as error:
            return self._reject(op, seq, t0, str(error)[:200], terminal=True)
        except (ART.ArtifactError, REGION.RegionError) as error:
            return self._reject(op, seq, t0, str(error), error=error.code, terminal=False)
        except AUTH.Refused as error:
            code = 'scope' if error.error == 'device' else error.error
            safe = error.message if error.error == 'scope' else 'operation refused (%s)' % code
            return self._reject(op, seq, t0, safe, error=code, terminal=False)
        except VERBS.VerbArgsError:
            accepted = call_declaration(typed_path)
            message = f'd.{typed_path} refused its options. Accepted: {accepted}' if accepted else 'operation refused its options'
            return self._reject(typed_path or op, seq, t0, message, terminal=False,
                                extra={'accepted': accepted} if accepted else None)
        except TypedArgsError as error:
            if typed_path and error.op != typed_path:
                error = TypedArgsError(typed_path, 'refused its options')
            return self._reject(typed_path or op, seq, t0, str(error), error=error.kind, terminal=typed_path is None and op != 'watch', extra=error.record())
        except (OSError, ValueError, OverflowError, TypeError, RecursionError) as e:
            if typed_path or op in ('artifacts', 'snapshot', 'screenshot', 'record', 'watch', 'search'):
                accepted = call_declaration(typed_path or op)
                why = str(e)[:200] if isinstance(e, ValueError) and str(e) else 'the arguments were refused'
                return self._reject(op, seq, t0, why + (f'. Accepted: {accepted}' if accepted else ''),
                                    terminal=False, extra={'accepted': accepted} if accepted else None)
            accepted = call_declaration(op) if isinstance(op, str) else None
            return self._reject(op, seq, t0, (str(e)[:200] or 'invalid request') + (f'. Accepted: {accepted}' if accepted else ''),
                                terminal=True, extra={'accepted': accepted} if accepted else None)

        max_seconds = args.get('wait') if op == 'open_url' else args.get('timeout') if op == 'net_probe' else None
        if kind == 'look':
            if self.capture_images and (args.get('image') or args.get('zoom') is not None or args.get('diff')) and not self._image_room():
                return self._reject(op, seq, t0, 'execute may attach at most three images', error='image-budget')
            if self.capture_images or args.get('diff'):
                argv.append('--remember-frame')
            if args.get('image') and self.capture_images:
                argv.append('--inline-png')
        res: dict[str, Any] = {}
        for index in range(repeat):
            final = index == repeat - 1
            res = self._run_cli(_with_expect(argv, expect_flags) if final else argv, max_seconds=max_seconds, hot=True)
            if not isinstance(res, dict) or not res.get('ok') or result_size(res) > MAX_CALL_REPLY_BYTES:
                break
        from_verb = isinstance(res, dict) and 'cmd' in res and result_size(res) <= MAX_CALL_REPLY_BYTES
        verb_ok = from_verb and bool(res.get('ok'))
        dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
        if not isinstance(res, dict):
            res = {'ok': False, 'error': 'protocol-error', 'message': 'inner call returned no result object'}
        elif result_size(res) > MAX_CALL_REPLY_BYTES:   # a reply is bounded as it is read; this is the last line for a fake or a bug
            res = {'ok': False, 'error': 'budget', 'message': 'inner call reply exceeds %d bytes' % MAX_CALL_REPLY_BYTES}
        if res.get('ok') and op == 'autopsy':
            if res.get('redacted') is not True:
                res = {'ok': False, 'error': 'protocol-error', 'message': 'autopsy reply is missing its redaction marker'}
            elif result_size(res) > AUTOPSY_BYTES:
                res = {'ok': False, 'error': 'budget', 'message': 'autopsy reply exceeds its byte limit'}
        if res.get('ok') and kind == 'logs':
            res = self._logs_reply(res, target, args.get('tail', RUN_LOG_LINES))
        if res.get('ok') and kind == 'device':
            if self.scoped and op == 'devices' and isinstance(res.get('devices'), list):
                res['devices'] = [row for row in res['devices'] if isinstance(row, dict) and row.get('device') == self.device]
            res = device_reply(op, res)
        if verb_ok and not res.get('ok'):
            from_verb = False   # the verb succeeded and the broker's own check failed it: not a verb's typed failure
        if not res.get('ok') and op in PRIVATE_FAILURE_OPS:
            error = res.get('error')
            if not isinstance(error, str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,39}', error):
                error = 'device-error'
            running = res.get('running_app')
            schemes = res.get('url_schemes') if op == 'open_url' else None
            details = teardown_reply(res) if op == 'down' else {}
            res = {'ok': False, 'error': error, 'message': '%s failed (%s)' % (op, error), **details}
            if op == 'up' and error == 'busy' and isinstance(running, str) and re.fullmatch(r'[\w .()@+&-]{1,128}', running):
                res.update(running_app=running, message=f'{running} is already running on this device.')
            if error == 'usage' and isinstance(schemes, list):
                # the client's refusal names the missing scheme; the script reads it as a refused option otherwise
                known = [x for x in schemes[:20] if isinstance(x, str) and re.fullmatch(r'[a-z][a-z0-9+.-]{0,31}', x)]
                wanted = str(args.get('url', '')).partition(':')[0][:32].lower()
                res = {'ok': False, 'error': 'scheme-not-registered', 'url_schemes': known, 'message':
                       "URL scheme '%s' is not registered by the app on this device. Registered schemes: %s" % (
                           wanted, ', '.join(known) or 'none')}
        self._expect_image(res)
        if kind == 'look' and res.get('ok') and not self.capture_images and (args.get('image') or args.get('zoom') is not None):
            res.update(image_attached=False, image_reason=NO_IMAGE_CHANNEL)   # not silence: the caller cannot receive images
        if kind == 'look' and res.get('ok'):
            if issue := self._look_reply(res, args):
                return self._reject(op, seq, t0, issue, error='image-budget') | {
                    'image_reason': res['image_reason']}
        if kind == 'action':
            self.after_action = ('unchanged' if (res.get('effect') or {}).get('screen_changed') is False else bool(res.get('ok')))
        ok = bool(res.get('ok'))
        settled = res.get('settled')
        trace_target = '' if kind in ('take-start', 'take-stop') else target
        entry = {'verb': op, 'target': trace_target, 'ms': dt_ms, 'settled': settled, 'ok': ok}
        self.trace.append(entry)
        if self.journal:
            jrow = {'ts': time.time(), 'kind': 'run_call', 'run_id': self.run_id, 'seq': seq,
                    'device': self.device, 'verb': op, 'target': trace_target, 'ms': dt_ms, 'settled': settled, 'ok': ok}
            if not ok and res.get('error'):
                jrow['error'] = res['error']
            append_journal(jrow)

        if kind == 'take-start':
            with self._lock:
                if not ok and res.get('error') not in AMBIGUOUS_ERRORS:
                    self.started_takes.discard(target)   # refused outright: nothing started
                late = self.closed and target in self.started_takes   # the run ended while this call was in flight
                if late:
                    self.stopped_takes.discard(target)
            if late:
                self._stop_take(target)   # the teardown's stop may have come before the recorder existed
            if ok:
                res = dict(res, out=target)
        if kind == 'take-stop' and (ok or res.get('error') == 'still'):
            with self._lock:
                self.stopped_takes.add(args['dir'])
            try:
                root = artifact_root(self.token_policy, state_dir())
                res = dict(res, artifact=ART.publish(root, args['dir'], 'take', self.run_id))
            except ART.ArtifactError as error:
                return self._reject(op, seq, t0, str(error), error=error.code, terminal=False)
            except OSError:
                return self._reject(op, seq, t0, 'could not publish take', error='artifact', terminal=False)
        if kind == 'look' and not args.get('image'):
            res = {k: v for k, v in res.items() if k not in ('png_b64', 'path')}
        else:
            res = {k: v for k, v in res.items() if k != 'png_b64'}

        if kind == 'rows' and ok:
            rows = res.get('rows') or []
            if args.get('diff') and self.last_rows is not None:
                prev_keys = {(r.get('role'), r.get('label') or r.get('desc')) for r in self.last_rows}
                cur_keys = {(r.get('role'), r.get('label') or r.get('desc')) for r in rows}
                res['diff'] = {
                    'added': [r for r in rows if (r.get('role'), r.get('label') or r.get('desc')) not in prev_keys],
                    'removed': [r for r in self.last_rows if (r.get('role'), r.get('label') or r.get('desc')) not in cur_keys],
                }
            self.last_rows = rows

        if not ok:
            failure = {'call': entry, 'error': res.get('error'), 'message': res.get('message'),
                       **{key: res[key] for key in ('image_reason', 'image_attached', 'image_error', 'next') if key in res}}
            if res.get('error') == 'expectation':
                failure.update(VERBS.project({key: res[key] for key in ('first_unmet', 'screen') if key in res}))
            if op == 'down' and 'teardown' in res:
                failure.update(teardown=res['teardown'], remaining_resources=res['remaining_resources'])
            res['failure_id'] = seq
            ending = ends_run(op, res, from_verb)
            self._record(seq, failure, ending)
            if ending and self.first_failure is failure:
                self._diagnose(op, res)
        return res


NEXT_MAX = 200
_HOST_PATH = re.compile(
    r"(?:^|[\s=(\"'`:,])(?:~|\.{1,2})?/[\w.@%+~-]|/(?:home|root|etc|var|tmp|opt|usr|Users|mnt|srv|run|proc|dev|Volumes|private)/")
_SUDO = re.compile(r'(?<![\w-])sudo(?![\w-])', re.IGNORECASE)


@functools.lru_cache(maxsize=1)
def admin_only_flags() -> frozenset[str]:
    """the options a member's token is refused (the routes' admin_flags in the manifest)"""
    routes = json.loads(CODE.MANIFEST.read_text(encoding='utf-8'))['code_mode']['routes']
    return frozenset(flag for route in routes.values() for flag in route.get('admin_flags', {}))


def safe_next(value: object, *, member: bool) -> str | None:
    """VALUE as a hint a script may read, or None. Control, format (BiDi) and line-separator characters are removed, runs of
    space folded, the length capped; a hint naming a host path, or (for a member) an admin-only option or sudo, is dropped
    whole: half a command is worse than none."""
    if not isinstance(value, str):
        return None
    text = ''.join(' ' if ch in '\n\r\t\v\f\x85\u2028\u2029' else ch for ch in value)
    text = ''.join(ch for ch in text if unicodedata.category(ch) not in ('Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp'))
    text = ' '.join(unicodedata.normalize('NFKC', text).split())   # NFKC: a full-width or ligature spelling is the same option
    if not text or _HOST_PATH.search(text):
        return None
    if member and (_SUDO.search(text) or _names_admin_flag(text)):
        return None
    return text[:NEXT_MAX]


def _names_admin_flag(text: str) -> bool:
    """does TEXT name an admin-only option, however it is attached: `--flag value`, `--flag=value`, in brackets, quotes or before
    punctuation? A longer option that merely starts with the same letters (`--from-limit-mib` vs `--from`) is its own name."""
    return any(re.search(r'(?<![\w-])' + re.escape(flag) + r'(?![\w-])', text) for flag in admin_only_flags())


# THE classification of a failed call, used by every path that fails one (Broker._reject and the inline failure record):
# - ends the run: the device state is unknown (a reply the transport lost, or one the broker itself had to fail, which carry no
#   `cmd`: timeout, cli, budget, protocol-error), the tool or device broke, a teardown left resources, or the run hit its limit;
# - everything else (not found, expectation unmet, busy, no effect, a refusal, a verb's own timeout, bad arguments, the image
#   budget) is the script's to catch.
DEVICE_BROKEN_ERRORS = ('internal', 'tool-failed', 'device-failed', 'cleanup-failed')
RUN_ENDING_ERRORS = ('call-limit', 'run-stopped')


def ends_run(op: object, res: dict[str, Any], from_verb: bool) -> bool:
    """Does this failed reply end the run? FROM_VERB: the reply is the verb's own (it carries `cmd`) and the broker did not
    replace it."""
    error = res.get('error')
    if error in RUN_ENDING_ERRORS or (error in AMBIGUOUS_ERRORS and not from_verb):
        return True
    return error in DEVICE_BROKEN_ERRORS or (op == 'down' and 'teardown' in res)


def failure_message(name: str, error: str, reply: dict[str, Any]) -> str:
    """the verb's own words for a failure (bounded, printable), else `NAME failed (ERROR)`"""
    said = reply.get('message')
    if isinstance(said, str) and 0 < len(said) <= 400 and said.isprintable():
        return said
    return '%s failed (%s)' % (name, error)


def call_declaration(path: object) -> str | None:
    if not isinstance(path, str):
        return None
    spec = CODE.methods().get(path)
    return CODE.declaration(path, spec) if spec else None


def _with_expect(argv: list[str], flags: dict[str, Any]) -> list[str]:
    if not flags:
        return argv
    opts = []
    for key, value in flags.items():
        kind = AUTH.VERBS[argv[0]][2]['--' + key]
        VERBS.append_flag('--' + key, kind, value, Path('.'), opts)
    return [argv[0], *opts, *argv[1:]]


class TypedArgsError(ValueError):
    """a typed d.* call with arguments it does not take: names them and prints the declaration"""
    kind = 'usage'

    def __init__(self, op: str, problem: str, arguments: tuple[str, ...] | list[str] = ()) -> None:
        self.op, self.arguments = op, list(arguments)
        self.accepted = call_declaration(op)
        super().__init__(f'd.{op} {problem}' + (f'. Accepted: {self.accepted}' if self.accepted else ''))

    def record(self) -> dict[str, str]:
        return {key: value for key, value in (('argument', ', '.join(self.arguments)), ('accepted', self.accepted)) if value}


# ------------------------------------------------------------------------------------------------ guest harness

def typescript_declaration():
    capabilities = CODE.kit_capabilities()
    if capabilities:
        return CODE.render_types(json.loads(CODE.MANIFEST.read_text(encoding='utf-8')), capabilities)
    return Path(__file__).with_name('fl.d.ts').read_text(encoding='utf-8')


def guest_body(script: str) -> str:
    """the script as the body of an async function: top-level return and await work, and a returned value is printed.
    The wrapper adds no line, so line numbers in errors are the script's own."""
    return '(async () => {' + script + '\n})().then(__flValue, __flUncaught);'


SCRIPT_ERROR = re.compile(r'^(?:Possibly unhandled promise rejection: )?((?:[A-Z][A-Za-z]*)?Error: .{1,2048})$', re.M)
SCRIPT_AT = re.compile(r'\(?(<run>:\d+(?::\d+)?)\)?')


def script_error_message(stdout_text: str | None) -> str | None:
    """the JavaScript error the worker printed (name, message and the script line), not the worker's exit text"""
    if not stdout_text:
        return None
    matches = list(SCRIPT_ERROR.finditer(stdout_text))
    found = next((item for item in reversed(matches) if item[0].startswith('Possibly unhandled promise rejection: ')),
                 matches[-1] if matches else None)
    if not found:
        return None
    where = SCRIPT_AT.search(stdout_text[found.end():found.end() + 200])
    return found.group(1).strip() + (' at ' + where.group(1) if where else '')


def goru_prelude(started_ms: float | None = None):
    declarations = {entry['path'][2:]: entry['signature'] for entry in CODE.entries()}
    device_api = r'''
const DECLARATIONS = Object.freeze(%s);
const NAMESPACES = %s;
const plainObject = value => value !== null && typeof value === "object" && !Array.isArray(value);

// The sandbox has no host clock (its Date.now reads one fixed instant), so the script's clock is the broker's: every reply carries
// run_elapsed_ms (app time, host time divided by the device's --time-scale), and a bare Date.now() asks the broker (the `clock` op: not a
// call, not charged) so a loop that never calls the device still sees time pass. The origin is the run's start; zero is the run time of
// the script's first reading, so the worker's own start-up is not the script's time.
const clock = {origin: %d, zero: null, elapsed: 0};
function observe(reply) {
    if (plainObject(reply) && Number.isFinite(reply.run_elapsed_ms)) {
        if (clock.zero === null) clock.zero = reply.run_elapsed_ms - (Number.isFinite(reply.call_ms) ? reply.call_ms : 0);
        clock.elapsed = Math.max(clock.elapsed, reply.run_elapsed_ms - clock.zero);
    }
}
function rpc(op, args) {
    const reply = call(op, args);
    observe(reply);
    return reply;
}
const clockNow = () => {
    try {
        observe(call("clock", {}));
    } catch (_) { /* the bridge is gone (the run is ending): the last reading stands */ }
    return clock.origin + Math.round(clock.elapsed);
};
Object.defineProperty(Date, "now", {value: clockNow, writable: true, configurable: true});
globalThis.Date = new Proxy(Date, {
    construct: (target, args, newTarget) => Reflect.construct(target, args.length ? args : [clockNow()], newTarget),
    apply: target => new target(clockNow()).toString(),
});

function usage(path, problem, accepted = DECLARATIONS[path]) {
    const error = new TypeError("d." + path + " " + problem + (accepted ? ". Accepted: " + accepted : ""));
    error.kind = "usage";
    error.code = "usage";
    error.accepted = accepted;
    return error;
}

function options(path, value) {
    if (value === undefined) return {};
    if (!plainObject(value)) throw usage(path, "takes a named options object");
    return {...value};
}

function withLeading(path, key, value, extra) {
    const args = options(path, extra);
    if (Object.hasOwn(args, key)) throw usage(path, "received " + key + " twice");
    return {...args, [key]: value};
}

function alias(path, args, from, to) {
    if (!Object.hasOwn(args, from)) return;
    if (Object.hasOwn(args, to)) throw usage(path, "received " + to + " twice");
    args[to] = args[from];
    delete args[from];
}

function shaped(path, given) {
    const [first, second, third, fourth, fifth] = given;
    if (path === "tap") {
        if (given.length > 2) throw usage(path, "takes a target and optional options");
        if (typeof first === "number" && typeof second === "number") return {target: {x: first, y: second}};
        if (plainObject(first)) {
            const target = {...first};
            const legacy = {};
            for (const key of ["hold_ms", "contains", "index", "wait"]) {
                if (Object.hasOwn(target, key)) {
                    legacy[key === "hold_ms" ? "holdMs" : key] = target[key];
                    delete target[key];
                }
            }
            const args = withLeading(path, "target", target, second);
            for (const key of Object.keys(legacy)) {
                if (Object.hasOwn(args, key)) throw usage(path, "received " + key + " twice");
                args[key] = legacy[key];
            }
            return args;
        }
        return withLeading(path, "target", first, second);
    }
    if (path === "swipe" && given.length >= 4 && given.length <= 5) {
        return {x1: first, y1: second, x2: third, y2: fourth, ...(fifth === undefined ? {} : {ms: fifth})};
    }
    const leading = {up: "app", wait: "label", type: "text", key: "name"}[path];
    const shortForm = leading && typeof first === "string";
    if (given.length > (shortForm ? 2 : 1)) throw usage(path, "takes one named options object or a documented short form");
    const args = shortForm ? withLeading(path, leading, first, second) : options(path, first);
    if (path === "wait") {
        alias(path, args, "or_after", "orAfter");
        alias(path, args, "for", "label");
        alias(path, args, "text", "label");
    }
    if (path === "type") {
        alias(path, args, "target", "into");
        alias(path, args, "field", "into");
        alias(path, args, "value", "text");
        alias(path, args, "replace", "clear");
    }
    if (path === "logs") alias(path, args, "since_last", "sinceLast");
    return args;
}

// Replies are synchronous, with a thenable shim for saved checks that await them.
function settled(reply) {
    if (plainObject(reply) && !Object.isFrozen(reply) && !("then" in reply)) {
        const copy = () => ({...reply});
        Object.defineProperties(reply, {
            then: {value: (done, failed) => Promise.resolve(copy()).then(done, failed)},
            catch: {value: failed => Promise.resolve(copy()).catch(failed)},
            finally: {value: after => Promise.resolve(copy()).finally(after)},
        });
    }
    return reply;
}

// One rule: a call that does not succeed throws a FrostlineError (code, message, reply and the verb's evidence); a call that
// returns always has ok: true. Bad arguments throw a TypeError that prints the accepted shape.
class FrostlineError extends Error {
    constructor(path, reply) {
        super(failureText(reply));
        this.name = "FrostlineError";
        this.code = typeof reply.error === "string" ? reply.error : "device-error";
        this.call = path;
        this.reply = reply;
        for (const key of ["first_unmet", "screen", "rows", "teardown", "remaining_resources", "artifact", "image_reason", "url_schemes", "next"]) {
            if (Object.hasOwn(reply, key)) this[key] = reply[key];
        }
    }
}

function failureText(reply) {
    let text = typeof reply.message === "string" && reply.message ? reply.message : String(reply.error || "call failed");
    if (typeof reply.first_unmet === "string" && !text.includes(reply.first_unmet)) text += ". Unmet: " + reply.first_unmet;
    const labels = plainObject(reply.screen) && Array.isArray(reply.screen.labels) ? reply.screen.labels : null;
    if (labels && labels.length && !text.includes("Screen shows: ")) text += ". Screen shows: " + labels.slice(0, 8).map(String).join(" | ");
    if (typeof reply.next === "string" && reply.next) text += ". Next: " + reply.next;
    return text.slice(0, 1500);
}

function usageFailure(path, reply) {
    if (reply.argument) return usage(path, "refused " + reply.argument);
    const said = typeof reply.message === "string" ? reply.message.replace(/\s+/g, " ").slice(0, 400) : "";
    if (!said) return usage(path, "refused its options");
    const accepted = DECLARATIONS[path];
    const error = new TypeError(said.includes("Accepted: ") || !accepted ? said : said + ". Accepted: " + accepted);
    error.kind = error.code = "usage";
    error.accepted = accepted;
    return error;
}

function checked(path, reply) {
    if (reply.ok) return reply;
    throw reply.error === "usage" ? usageFailure(path, reply) : failures.register(new FrostlineError(path, reply), reply.failure_id);
}

// Which uncaught value is a FrostlineError this prelude raised for a call? Kept in a WeakMap nothing else can reach, not as a
// property: a script can set any property, subclass FrostlineError or build one by hand, and none of that is registered here.
const failures = (() => {
    const ids = new WeakMap();
    return {
        register: (error, id) => { if (Number.isInteger(id)) ids.set(error, id); return error; },
        idOf: value => (value !== null && typeof value === "object" ? ids.get(value) : undefined),
    };
})();
const bridge = call;

// The end of the script, reported to the broker over the bridge (the one structured channel: stdout is the script's own).
// __flUncaught is the rejection handler guest_body chains on the script; __flValue prints a returned value.
Object.defineProperties(globalThis, {
    __flUncaught: {value: error => {
        const id = failures.idOf(error);
        try {
            bridge("uncaught", {failure_id: id === undefined ? null : id, kind: id === undefined ? "other" : "frostline"});
        } catch (_) { /* the run already ended: its own failure is the result */ }
        throw error;
    }},
    __flValue: {value: value => {
        if (value !== undefined) console.log(typeof value === "string" ? value : JSON.stringify(value));
    }},
});

function invoke(path, args, device = null) {
    return settled(checked(path, rpc("device", device === null ? {path, options: args} : {path, options: args, device})));
}

function watch(...given) {
    if (given.length !== 1) throw usage("watch", "takes one named options object");
    const {during, ...args} = options("watch", given[0]);
    if (typeof during !== "function") throw usage("watch", "needs a synchronous during callback");
    if (Object.hasOwn(args, "action")) throw usage("watch", "does not take action");
    // the contact strip holds 2-12 frames: a larger count is clamped and reported, not refused
    const requested = args.frames;
    if (Number.isInteger(requested) && requested > 12) args.frames = 12;
    checked("watch", rpc("watch", {...args, action: "start"}));
    let action, result;
    try {
        action = during();
        if (action instanceof Promise) throw usage("watch", "runs its callback synchronously");
    } finally {
        result = rpc("watch", {action: "stop"});
    }
    checked("watch", result);
    return settled(Number.isInteger(requested) && requested > 12 ? {...result, frames_requested: requested} : result);
}

// d.wait(() => cond, {timeout, every}) waits for a condition the script computes: it calls the synchronous predicate and, while the
// value is falsy, pauses `every` app seconds (d.wait({ms}), a broker pause) and asks again, for at most `timeout` app seconds. The reply's
// value is the first truthy result; the error at the timeout carries the value it gave up on as `last`.
function waitFor(predicate, second) {
    if (predicate.constructor && predicate.constructor.name === "AsyncFunction") {
        throw usage("wait", "runs its predicate synchronously: pass a plain function, not an async one");
    }
    const {timeout = 15, every = 0.5, ...rest} = options("wait", second);
    const extra = Object.keys(rest);
    if (extra.length) throw usage("wait", "refused " + extra[0] + " with a predicate");
    if (typeof timeout !== "number" || !Number.isFinite(timeout) || timeout < 0 || timeout > 600) {
        throw usage("wait", "takes timeout from 0 to 600 app seconds with a predicate");
    }
    if (typeof every !== "number" || !Number.isFinite(every) || every < 0.25 || every > 60) {
        throw usage("wait", "takes every from 0.25 to 60 app seconds with a predicate");
    }
    // Every poll costs at least one call (the pause), so a wait that could spend half of what the run has left is refused here,
    // where the script can still fix it, instead of ending the run at the call limit.
    const polls_max = Math.floor(timeout / every) + 1;
    const budget = rpc("clock", {});
    if (plainObject(budget) && Number.isFinite(budget.calls_left) && polls_max > budget.calls_left / 2) {
        throw usage("wait", "could poll " + polls_max + " times (timeout " + timeout + " s / every " + every + " s), more than half of the " +
            budget.calls_left + " calls left in this run; raise every or lower timeout");
    }
    const started = Date.now();
    let polls = 0;
    let last;
    let cut = false;
    const ask = () => {
        polls++;
        last = predicate();
        if (last instanceof Promise) {
            last.catch(() => {});
            throw usage("wait", "runs its predicate synchronously: it returned a Promise");
        }
        return last;
    };
    const met = () => settled({ok: true, value: last, polls, waited_ms: Date.now() - started, run_elapsed_ms: Math.round(clock.elapsed)});
    while (true) {
        if (ask()) return met();
        const remaining = timeout * 1000 - (Date.now() - started);
        if (remaining <= 0) break;
        // Near the run deadline the pause is cut to the time left; when there is none, the predicate gets one last look.
        const left = rpc("clock", {});
        let pause = Math.min(every * 1000, remaining);
        if (plainObject(left) && Number.isFinite(left.run_left_ms)) pause = Math.min(pause, left.run_left_ms - 100);
        if (pause < 1) {
            cut = true;
            break;
        }
        try {
            invoke("wait", {ms: pause});
        } catch (error) {
            if (!(error instanceof FrostlineError) || error.code !== "timeout") throw error;
            cut = true;
            break;
        }
    }
    if (cut && ask()) return met();
    let shown;
    try { shown = JSON.stringify(last); } catch (_) { shown = undefined; }
    const text = String(shown === undefined ? last : shown).slice(0, 200);
    const error = new FrostlineError("wait", {ok: false, error: "timeout",
        message: "d.wait gave up after " + (cut ? Math.round(Date.now() - started) / 1000 : timeout) + " app s and " + polls + " poll(s)" +
            (cut ? ", cut short by the run deadline" : "") + "; the predicate last returned " + text});
    error.last = last;
    throw error;
}

function wait(device, given) {
    if (typeof given[0] === "function") {
        if (given.length > 2) throw usage("wait", "takes a predicate and optional options");
        return waitFor(given[0], given[1]);
    }
    return invoke("wait", shaped("wait", given), device);
}

const INSTEAD = Object.freeze({
    tapLabel: "tap", tap_label: "tap", "tap-label": "tap", tapText: "tap", doubleTap: "tap",
    double_tap: "tap", "double-tap": "tap", hold: "tap", tapOn: "tap", click: "tap",
    typeText: "type", fill: "type", input: "type", enterText: "type", press: "key", pressKey: "key",
    waitFor: "wait", wait_for: "wait", waitStable: "wait", wait_stable: "wait", sleep: "wait", pause: "wait",
    delay: "wait", until: "wait", waitUntil: "wait", wait_until: "wait", poll: "wait",
    screenshot: "look", screen: "look", labels: "look", tree: "look", rows: "look", find: "look",
    inspect: "status", devices: "device.list", rotate: "device.rotate", appearance: "device.appearance",
    openUrl: "device.openUrl", open_url: "device.openUrl", net_probe: "net.probe", artifacts: "test.artifacts",
    scroll: "swipe", drag: "gesture", launch: "up", start: "up", assert: "expect", log: "logs",
});

function distance(a, b) {
    const row = Array.from({length: b.length + 1}, (_, i) => i);
    for (let i = 1; i <= a.length; i++) {
        let previous = row[0]++;
        for (let j = 1; j <= b.length; j++) {
            const current = row[j];
            row[j] = Math.min(row[j] + 1, row[j - 1] + 1, previous + (a[i - 1] === b[j - 1] ? 0 : 1));
            previous = current;
        }
    }
    return row[b.length];
}

const PROBES = new Set(["then", "toJSON", "constructor", "toString", "valueOf", "length", "name", "prototype",
    "nodeType", "asymmetricMatch", "$$typeof", "@@__IMMUTABLE_ITERABLE__@@"]);
function deviceObject(fields, namespace = "") {
    return new Proxy(Object.freeze(Object.assign(Object.create(null), fields)), {
        get(target, prop) {
            if (typeof prop !== "string" || Object.hasOwn(target, prop) || PROBES.has(prop)) return target[prop];
            const name = /^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(prop) ? prop : "<unknown>";
            const prefix = namespace ? namespace + "." : "";
            if (!namespace && name === "verb") {
                throw usage(name, 'is retired. Use search("query") to find a typed method');
            }
            const nearest = Object.keys(DECLARATIONS).filter(path => path.startsWith(prefix) &&
                (namespace || !path.includes("."))).reduce((best, path) => {
                const score = distance(name.toLowerCase(), path.slice(prefix.length).toLowerCase());
                return score < best.score ? {path, score} : best;
            }, {path: "", score: Infinity}).path;
            const replacement = !namespace && Object.hasOwn(INSTEAD, name) ? INSTEAD[name] : nearest;
            throw usage(prefix + name, "is not a device method", DECLARATIONS[replacement]);
        },
    });
}

// d is the run's device; d.on(NAME) is the same API on another device of the caller's (on a shared box, NAME is in the
// caller's own namespace, and the service checks every call against its owner).
function makeDevice(device) {
    const core = {};
    const groups = Object.fromEntries(NAMESPACES.map(namespace => [namespace, {}]));
    for (const path of Object.keys(DECLARATIONS)) {
        const [first, second] = path.split(".");
        let method;
        if (path === "watch") {
            method = device === null ? watch : () => {
                throw usage("watch", "runs on the run's own device: use d.watch, or run execute with device " + JSON.stringify(device));
            };
        } else if (path === "wait") {
            method = (...given) => wait(device, given);
        } else if (path === "on") {
            method = on;
        } else {
            method = (...given) => invoke(path, shaped(path, given), device);
        }
        if (second) groups[first][second] = method;
        else core[first] = method;
    }
    for (const [name, group] of Object.entries(groups)) core[name] = deviceObject(group, name);
    return deviceObject(core);
}

function on(...given) {
    const named = given.length === 1 && plainObject(given[0]) && Object.keys(given[0]).join() === "name";
    const name = named ? given[0].name : given[0];
    if (given.length !== 1 || typeof name !== "string" || !/^[0-9A-Za-z][0-9A-Za-z-]{0,15}$/.test(name)) {
        throw usage("on", "takes one device name: letters, digits and hyphens, at most 16 characters");
    }
    return makeDevice(name);
}

const d = makeDevice(null);

const search = (query = {}) => {
    const reply = rpc("search", typeof query === "string" ? {query} : query);
    if (!reply.ok) throw new TypeError(reply.message || "invalid search options");
    const {items, remaining, next} = reply;
    return {items, remaining, next};
};

const artifactAccess = Object.freeze({
    list: (options = {}) => settled(checked("artifacts.list", rpc("artifacts", {...options, action: "list"}))),
    read: (id, options = {}) => settled(checked("artifacts.read", rpc("artifacts", {...options, id, action: "read"}))),
});
// There are no timers: each d.* call blocks until the device answers, so a script runs top to bottom. setTimeout and setInterval
// throw with the d.wait call to write instead (an awaited `new Promise(r => setTimeout(r, ms))` rejects with the same message).
const pauseCode = ms => "d.wait({ms: " + (typeof ms === "number" && Number.isFinite(ms) && ms >= 0 ? ms : "N") + "})";
Object.defineProperty(globalThis, "setTimeout", {writable: true, configurable: true, value: (_, ms) => {
    throw new TypeError("setTimeout is unavailable in Frostline scripts. Use " + pauseCode(ms) +
        " to pause, or d.wait(() => cond) to wait for a condition.");
}});
Object.defineProperty(globalThis, "setInterval", {writable: true, configurable: true, value: (_, ms) => {
    throw new TypeError("setInterval is unavailable in Frostline scripts. Loop instead: for (let i = 0; i < n; i++) { " + pauseCode(ms) +
        "; ... }, or use d.wait(() => cond) to wait for a condition.");
}});
''' % (json.dumps(declarations), json.dumps(list(CODE.surface()['namespaces'])),
         int(started_ms if started_ms is not None else time.time() * 1000))
    reducers = Path(__file__).with_name('fl.js').read_text(encoding='utf-8')
    return device_api + """
Object.defineProperty(globalThis, "fl", {
    configurable: true,
    get() {
        // inline, not eval: the worker removes eval and the code-from-string constructors (goru review finding 7)
        // Reducers use the same checked device API: a failed call throws the same FrostlineError.
        const internal = {...d, tree: args => checked("tree", rpc("tree", args)), rows: args => checked("rows", rpc("rows", args))};
        const device = Object.freeze(Object.fromEntries(Object.entries(internal).filter(([, method]) => typeof method === "function")));
        const helpers = (device => { return %s })(device);
        const reducers = Object.freeze({...helpers, artifacts: artifactAccess});
        Object.defineProperty(globalThis, "fl", {value: reducers, configurable: false});
        return reducers;
    }
});
""" % reducers.strip()


def run_capped(argv, *, env=None, timeout, cap_bytes=MAX_CALL_REPLY_BYTES, input_data=None):
    """Run ARGV (stderr dropped, its own process group) with a wall budget and a byte budget on its stdout, read
    as it arrives: past either the whole group is killed. -> (stdout bytes, returncode, 'ok' | 'timeout' | 'too-large')."""
    with contextlib.ExitStack() as stack:
        source = subprocess.DEVNULL
        if input_data is not None:
            source = stack.enter_context(tempfile.TemporaryFile())
            source.write(input_data)
            source.seek(0)
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=source, env=env,
                                start_new_session=True)
    box = {}

    def drain():
        buf, total = bytearray(), 0
        while True:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > cap_bytes:
                box['big'] = True
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
                break
            buf.extend(chunk)
        box['out'] = bytes(buf)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    reader.join(timeout)
    status = 'ok'
    if reader.is_alive():
        status = 'timeout'
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGTERM)
        reader.join(0.7)
        if reader.is_alive():
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            reader.join(1)
    elif box.get('big'):
        status = 'too-large'
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=2)
    with contextlib.suppress(OSError):
        proc.stdout.close()
    return box.get('out', b''), proc.returncode, status


def _read_capped(stream, cap_bytes):
    """Read STREAM into memory up to CAP_BYTES, draining any excess without storing it."""
    buf = bytearray()
    truncated = False
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            if len(buf) < cap_bytes:
                take = min(len(chunk), cap_bytes - len(buf))
                buf.extend(chunk[:take])
                if take < len(chunk):
                    truncated = True
            else:
                truncated = True
    finally:
        try:
            stream.close()
        except OSError:
            pass
    return bytes(buf), truncated



def result_size(result):
    return len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode())


def cap_result(result, cap):
    """Keep the complete compact JSON result within the conservative UTF-8 byte budget."""
    trace = result.get('trace', [])
    omitted = max(0, len(trace) - MAX_TRACE_ROWS)
    if omitted:
        result['trace'] = trace[-MAX_TRACE_ROWS:]
        result.update(trace_omitted=omitted, truncated=True)
    if result_size(result) <= cap:
        return result

    result['truncated'] = True
    rows = result.get('rows', [])
    if not isinstance(rows, list):
        result.pop('rows', None)
    elif rows:
        result['rows'] = rows[:12]
        while result['rows'] and result_size(result) > cap:
            result['rows'].pop()
        if not result['rows']:
            del result['rows']
    source = result.get('stdout', '')
    if 'stdout' in result:
        result['stdout'] = ''
    while result.get('trace') and result_size(result) > cap:
        result['trace'].pop(0)
        omitted += 1
        result['trace_omitted'] = omitted
    if result_size(result) > cap:
        result.pop('screen', None)
    if result_size(result) > cap:
        result.pop('first_unmet', None)
    if result_size(result) > cap:
        result.pop('failed_call', None)
    if result_size(result) > cap and 'remaining_resources' in result:
        result.pop('remaining_resources')
    if result_size(result) > cap:
        result.pop('line', None)
        result['message'] = 'Details truncated.'
    if result_size(result) > cap:
        result.pop('next', None)
    if result_size(result) > cap:
        result.pop('message', None)
    low, high = 0, len(source)
    while low < high:
        middle = (low + high + 1) // 2
        result['stdout'] = source[:middle]
        if result_size(result) <= cap:
            low = middle
        else:
            high = middle - 1
    if 'stdout' in result:
        result['stdout'] = source[:low]
    return result


def output_budget(value):
    try:
        budget = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return budget if MIN_OUT_TOKENS <= budget <= MAX_OUT_TOKENS else None


def device_key(device):
    """File-name key of one device: a readable prefix plus a hash, so two names never share a lock."""
    name = device or 'default'
    return '%s-%s' % (re.sub(r'[^A-Za-z0-9._-]', '_', name)[:40], hashlib.sha256(name.encode()).hexdigest()[:8])


def _try_flock(path):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_holder(info_path):
    """The record the holder of a device lock wrote, or None when it is missing, unreadable or its process is gone."""
    try:
        with open(info_path, 'rb') as f:
            info = json.loads(f.read(1024))
        os.kill(int(info['pid']), 0)
        return {'run_id': str(info['run_id'])[:20], 'started': float(info['started'])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


class RunLocks:
    """The locks of one run: the device lock (one run per member and device) and one of the member's run slots (a ceiling
    equal to the devices the member has up). Release is idempotent and safe from another thread."""

    def __init__(self, device_fd, slot_fd, info_path, run_id):
        self.fds, self.info_path, self.run_id = [slot_fd, device_fd], info_path, run_id
        self._lock = threading.Lock()

    def release(self):
        with self._lock:
            fds, self.fds = self.fds, []
            if not fds:
                return
            try:
                if json.loads(Path(self.info_path).read_text()).get('run_id') == self.run_id:
                    os.unlink(self.info_path)
            except (OSError, ValueError, AttributeError):
                pass
            for fd in fds:
                with contextlib.suppress(OSError):
                    os.close(fd)


def acquire_run_locks(device, devices_up, run_id, wait_s=0.0):
    """(RunLocks, None) once this device is free and the member is under its ceiling; (None, (why, holder)) when it is not,
    after waiting up to WAIT_S seconds for it. why is 'device' (holder: who runs there) or 'ceiling' (slots: the limit)."""
    base = state_dir()
    key = device_key(device)
    lock_path, info_path = base / ('run-dev-%s.lock' % key), base / ('run-dev-%s.json' % key)
    deadline = time.monotonic() + max(0.0, wait_s)
    count = None
    while True:
        device_fd = _try_flock(lock_path)
        if device_fd is not None:
            slots, k = 1 if count is None else count, 0
            while k < slots:
                slot_fd = _try_flock(base / ('run-slot-%d.lock' % k))
                if slot_fd is None and k == 0 and count is None:   # the first slot is taken: only now is the device count needed
                    try:
                        count = max(1, int(devices_up() if callable(devices_up) else devices_up or 1))
                    except (TypeError, ValueError, OSError):
                        count = 1
                    count = min(count, MAX_MEMBER_RUNS)   # never more concurrent runs than the member cap, whatever the devices up
                    slots = count
                k += 1
                if slot_fd is not None:
                    locks = RunLocks(device_fd, slot_fd, info_path, run_id)
                    tmp = base / ('run-dev-%s.%d.tmp' % (key, os.getpid()))
                    try:
                        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                        with os.fdopen(fd, 'w') as f:
                            json.dump({'run_id': run_id, 'pid': os.getpid(), 'started': time.time()}, f)
                        os.replace(tmp, info_path)
                    except OSError:
                        pass
                    return locks, None
            os.close(device_fd)
            busy = ('ceiling', slots)
        else:
            busy = ('device', read_holder(info_path))
        if time.monotonic() >= deadline:
            return None, busy
        time.sleep(0.05)


def busy_result(device, busy, failure):
    why, detail = busy
    if why == 'ceiling':
        if detail >= MAX_MEMBER_RUNS:
            return failure('busy', 'run limit: at most %d concurrent runs per member; wait for one' % detail, limit=detail)
        return failure('busy', 'run limit: %d device(s) up, %d run(s) active; wait for one' % (detail, detail), limit=detail)
    if detail is None:
        return failure('busy', 'device busy: another script is starting here', device=device)
    since = time.strftime('%H:%M:%SZ', time.gmtime(detail['started']))
    return failure('busy', 'device busy: script %s running since %s' % (detail['run_id'], since), device=device,
                   running={'run_id': detail['run_id'], 'since': since, 'elapsed_s': max(0, int(time.time() - detail['started']))})


def _wait_guest(proc, deadline):
    """Wait for child exit without adding polling latency to a warm run."""
    try:
        pidfd = os.pidfd_open(proc.pid)
    except (AttributeError, OSError):
        return proc.wait(timeout=max(0, deadline - time.monotonic()))
    try:
        watcher = select.poll()
        watcher.register(pidfd, select.POLLIN)
        if not watcher.poll(max(0, math.ceil((deadline - time.monotonic()) * 1000))):
            raise subprocess.TimeoutExpired(proc.args, 0)
        return proc.wait()
    finally:
        os.close(pidfd)


@contextlib.contextmanager
def _verified_goru(worker):
    worker = Path(worker)
    try:
        pin_fd = os.open(worker.with_name(worker.name + '.sha256'), os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            pin = os.read(pin_fd, 256).decode('ascii').strip()
        finally:
            os.close(pin_fd)
    except (OSError, UnicodeError) as error:
        raise OSError('frostline-goru digest pin is unavailable') from error
    if not re.fullmatch(r'[0-9a-f]{64}', pin):
        raise OSError('frostline-goru digest pin is invalid')
    fd = os.open(worker, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or not before.st_mode & 0o111:
            raise OSError('frostline-goru must be a regular executable')
        with os.fdopen(os.dup(fd), 'rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        after = os.fstat(fd)
        if digest != pin or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise OSError('frostline-goru digest does not match the kit pin')
        yield fd
    finally:
        os.close(fd)


# The worker gets exactly this environment (env -i), its private broker socket on stdin, and nothing from the host filesystem:
# it is executed from the verified descriptor and handles every Landlock filesystem right with no rule.
GORU_ENV = {'GOMAXPROCS': '2', 'GOMEMLIMIT': '384MiB', 'GODEBUG': 'containermaxprocs=0,updatemaxprocs=0'}


def worker_exe(fd: int) -> str:
    """The path that executes the verified worker descriptor itself (the inode whose digest matched the kit pin)."""
    return f'/proc/self/fd/{fd}'


def worker_argv(run_id: str, fd: int, wall_ms: int, cpu_s: int, out_cap: int) -> list[str]:
    """systemd user scope (wall, memory, swap, tasks, CPU quota) -> hard CPU rlimit -> no_new_privs from exec and SIGKILL when
    the caller dies -> an empty environment plus GORU_ENV -> the verified worker, which contains itself before it reads input."""
    argv = scope_argv(run_id)
    argv[-1:] = ['-p', 'RuntimeMaxSec=%dms' % wall_ms, '-p', 'KillSignal=SIGKILL', '--']
    argv += [PRLIMIT, '--cpu=%d:%d' % (cpu_s, cpu_s), '--', SETPRIV, '--no-new-privs', '--pdeathsig', 'KILL', '--',
             ENV, '-i', *(f'{k}={v}' for k, v in GORU_ENV.items())]
    return argv + [worker_exe(fd), 'run', str(wall_ms), str(cpu_s), str(out_cap), *GUEST_OPS]


_SCRIPT_TOKEN = re.compile(
    r"""(?P<skip>\s+|//[^\n]*|/\*[\s\S]*?\*/)|"""
    r"""(?P<literal>"(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*')|"""
    r"""(?P<word>[\w$]+)|(?P<punct>[^\s])"""
)
_STATIC_DEVICE_CALL = re.compile(r'(?<![.#] )\bd \. ([\w$]+)(?:\s+\.\s+([\w$]+))?\s+\(')
_STATIC_CLI_VERBS = {
    'gesture': 'swipe', 'wait': 'wait-for', 'net.probe': 'net',
}


def static_scope_refusal(script: str, rec: dict[str, Any] | None, device: str | None) -> tuple[str, str] | None:
    """Preflight ordinary dotted calls. The broker still authorizes every dispatch."""
    if rec is None or AUTH.is_admin(rec):
        return None
    tokens = []
    for token in _SCRIPT_TOKEN.finditer(script):
        if token.lastgroup == 'skip':
            continue
        value = token[0]
        if value in ('/', '`', '\\', '"', "'"):
            # Regexp, template and escaped identifier parsing belongs to the guest.
            return None
        tokens.append('@' if token.lastgroup == 'literal' else value)
    if any(word == 'd' and tokens[i + 1:i + 2] != ['.']
           for i, word in enumerate(tokens)):
        # A local binding or a value reference can change what d means.
        return None
    for call in _STATIC_DEVICE_CALL.finditer(' '.join(tokens)):
        path = '.'.join(part for part in call.groups() if part is not None)
        spec = CODE.methods().get(path)
        if spec is None:
            continue
        try:
            if route := spec.get('route'):
                VERBS.checked_route(route, rec, device)
            elif spec.get('custom') not in ('artifacts', 'net_unavailable'):
                cli = spec.get('cli_verbs') or ()
                verb = _STATIC_CLI_VERBS.get(path) or (cli[0].split()[0] if cli else None)
                if verb:
                    AUTH.authorize_code_call(rec, device, [verb])
        except AUTH.Refused as refusal:
            return 'd.' + path, refusal.message
    return None


def run_script(script, exec_cli, *, multi_user=False, device=None, timeout=DEFAULT_TIMEOUT_S,
               out_tokens=DEFAULT_OUT_TOKENS, max_calls=MAX_CALLS, cpu_s=RLIMIT_CPU_S,
               policy_file=RUN_POLICY_FILE, journal=True, wait=0.0, devices_up=1, on_start=None,
               lang='js', goru_bin=None, cleanup_cli=None, policy=None, capture_images=False, token_policy=None,
               service_session=None, session_cli=None, devices=None):
    """Execute JavaScript or TypeScript against the typed, device-pinned broker."""
    lang = 'js' if lang is None else lang
    if lang not in ('js', 'ts'):
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'language must be js or ts'}
    if not isinstance(script, str) or not script.strip():
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'script must be non-empty JavaScript or TypeScript text'}
    if len(script.encode('utf-8')) > MAX_SCRIPT_BYTES:
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'script exceeds %d bytes' % MAX_SCRIPT_BYTES}
    try:
        timeout = float(timeout)
    except (TypeError, ValueError, OverflowError):
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'timeout must be a number'}
    if not (0.5 <= timeout <= MAX_TIMEOUT_S):
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'timeout must be between 0.5 and %g s' % MAX_TIMEOUT_S}
    try:
        wait = float(wait or 0)
    except (TypeError, ValueError, OverflowError):
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'wait must be a number of seconds'}
    if not (0 <= wait <= MAX_TIMEOUT_S):
        return {'ok': False, 'cmd': 'run', 'error': 'usage', 'message': 'wait must be between 0 and %g s' % MAX_TIMEOUT_S}
    # Each ordinary tokenizer token accounts for at least one UTF-8 byte.
    out_cap = output_budget(out_tokens)
    if out_cap is None:
        return {'ok': False, 'cmd': 'run', 'error': 'usage',
                'message': 'out_tokens must be between %d and %d' % (MIN_OUT_TOKENS, MAX_OUT_TOKENS)}

    preflight = {}

    def failure(error, message, **details):
        return cap_result(dict(ok=False, cmd='run', error=error, message=message, **preflight, **details), out_cap)

    # POLICY is the caller's one decision when it verified the device under it (goru review finding 4); never re-read then
    allowed, reason, _ = policy if policy is not None else policy_status(multi_user, policy_file)
    if not allowed:
        return failure('disabled', reason)
    try:
        AUTH.require_identity(token_policy)   # before any lock, scope or worker (REVIEW-goru-jail finding 1)
    except AUTH.Refused as refusal:
        return failure('permission', refusal.message)
    if refused := static_scope_refusal(script, token_policy, device):
        call, message = refused
        preflight['preflight'] = {'kind': 'scope', 'call': call, 'message': message}
    # Verify both the launcher and the pinned worker before starting a guest.
    goru_bin = goru_bin or os.path.join(os.path.dirname(os.path.realpath(__file__)), 'frostline-goru')
    if type(cpu_s) is not int or not 1 <= cpu_s <= 600:
        return failure('usage', 'CPU seconds must be an integer from 1 to 600')
    if missing := [tool for tool in LAUNCH_TOOLS if not os.access(tool, os.X_OK)]:
        return failure('sandbox-unavailable', f'{", ".join(missing)} not found: the worker launcher needs util-linux and coreutils',
                       next='sudo apt-get install -y util-linux coreutils')
    if not os.access(goru_bin, os.X_OK):
        return failure('sandbox-unavailable', 'frostline-goru is missing or not executable')

    # One run per member and device at a time (flock per device); at most `devices_up` runs of the member at once, never more
    # than MAX_MEMBER_RUNS
    run_id = 'r-' + secrets.token_hex(6)
    locks, busy = acquire_run_locks(device, devices_up, run_id, wait)
    if locks is None:
        return busy_result(device, busy, failure)
    if on_start is not None:
        on_start()
    broker = proc = None
    scoped_worker = False
    bridge_failure = []
    saved_handlers = {}
    torn_down = []

    def teardown():
        """stop what the run started, once, whatever ended it; a failure is listed, never raised over the run's result"""
        if broker is not None and not torn_down:
            torn_down.append(True)
            with contextlib.suppress(Exception):
                broker.teardown()

    def terminated(signum, _frame):
        raise RunTerminated(signum)

    try:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGHUP):
                saved_handlers[sig] = signal.signal(sig, terminated)
        t0 = time.monotonic()
        deadline = t0 + timeout
        check = scope_probe(timeout=max(0.01, min(10, deadline - time.monotonic())))
        if not check['ok']:
            return failure('sandbox-unavailable', check['error'], phase='systemd-user-scope',
                           next='run from a login with an active systemd user manager and delegated cgroup controllers')
        broker = Broker(exec_cli, run_id=run_id, device=device, max_calls=max_calls, journal=journal,
                        cleanup_cli=cleanup_cli, deadline=deadline, capture_images=capture_images, token_policy=token_policy,
                        session_cli=session_cli, timeout=timeout, devices=devices)
        parent_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms < 1:
                parent_sock.close()
                return failure('timeout', f'the run used up its {timeout_advice(timeout)} during startup')
            with _verified_goru(goru_bin) as fd:
                command = worker_argv(run_id, fd, remaining_ms, cpu_s, out_cap)
                pass_fds = (fd,)
                if service_session is not None:
                    try:
                        command = service_session.launch(run_id, command, command.index('--') + 1)
                        pass_fds += service_session.child_fds
                    except OSError:
                        service_session.reason = 'session pipes could not open'
                try:
                    proc = subprocess.Popen(command, stdin=child_sock, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            pass_fds=pass_fds, start_new_session=True, umask=0o077, cwd='/')
                finally:
                    if service_session is not None:
                        service_session.close_children()
                scoped_worker = True
        except OSError as error:
            parent_sock.close()
            return failure('sandbox-unavailable', str(error))
        finally:
            child_sock.close()

        out_box = []
        err_box = []
        t_out = threading.Thread(target=lambda: out_box.append(_read_capped(proc.stdout, out_cap)), daemon=True)
        t_err = threading.Thread(target=lambda: err_box.append(_read_capped(proc.stderr, out_cap)),
                                 daemon=True)
        t_out.start()
        t_err.start()

        final_msg = None
        timed_out = False

        def _broker_loop():
            nonlocal final_msg
            try:
                send_frame(parent_sock, {'script': guest_body(script), 'prelude': goru_prelude(), 'lang': lang})
                while True:
                    req = recv_frame(parent_sock, MAX_REQ_BYTES)
                    if req is None:
                        break
                    reply = broker.handle(req)
                    send_frame(parent_sock, reply, MAX_REPLY_BYTES)
                    if broker.hangup:
                        break
            except (ValueError, OverflowError, RecursionError, TypeError):   # UnicodeError is a ValueError
                final_msg = {'ok': False, 'error': 'protocol-error', 'message': 'invalid broker frame'}
            except OSError as error:   # a failed exchange ends the run as a failure (security review finding 6)
                bridge_failure.append('broker bridge failed: %s' % (error.strerror or error.__class__.__name__))
            finally:
                try:
                    parent_sock.close()
                except OSError:
                    pass

        t_brk = threading.Thread(target=_broker_loop, daemon=True)
        t_brk.start()

        try:
            _wait_guest(proc, deadline)
        except subprocess.TimeoutExpired:
            timed_out = True
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)

        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait(timeout=5)
        # an inner call still in flight at the deadline is cut by its own budget within seconds: wait for it, so that a take it
        # started is known to the teardown
        t_brk.join(timeout=5 if timed_out else 2)
        if t_brk.is_alive():
            with contextlib.suppress(OSError):
                parent_sock.shutdown(socket.SHUT_RDWR)

            def release_after_broker(held):
                t_brk.join()
                held.release()

            threading.Thread(target=release_after_broker, args=(locks,), daemon=True).start()
            locks = None
        teardown()   # the guest is gone and the broker answers no more: stop what the run started
        t_out.join(timeout=2)
        t_err.join(timeout=2)

        wall_ms = round((time.monotonic() - t0) * 1000.0, 1)
        raw_out, truncated = out_box[0] if out_box else (b'', False)
        stdout_text = raw_out.decode('utf-8', errors='ignore').replace('Possibly unhandled promise rejection: ', '')

        rc = proc.returncode
        timed_out = timed_out or rc == 124 or (rc in (-signal.SIGKILL, 128 + signal.SIGKILL) and time.monotonic() >= deadline)
        if rc != 0 and not timed_out and not broker.limit_hit:
            broker.adopt_uncaught()   # a script that died of a FrostlineError it did not catch
        ok = (not timed_out and rc == 0 and final_msg is None and not bridge_failure
              and not broker.limit_hit and broker.first_failure is None)
        err_kind, err_msg = None, None
        if timed_out:
            err_kind, err_msg = 'timeout', f'script ran past its {timeout_advice(timeout)}'
        elif broker.limit_hit:
            err_kind, err_msg = 'call-limit', 'exceeded %d inner calls in one run' % max_calls
        elif not ok:
            if rc in (-signal.SIGXCPU, 128 + signal.SIGXCPU, -signal.SIGKILL, 128 + signal.SIGKILL):
                err_kind = 'cpu-limit'
                err_msg = 'script killed by resource limit (CPU %ds or memory, exit %d)' % (cpu_s, rc)
            elif broker.first_failure:
                err_kind = broker.first_failure.get('error') or 'device-error'
                err_msg = broker.first_failure.get('message') or err_kind
            elif rc in (2, 125, 126, 127):   # the worker refused to start uncontained (2); env could not run it (125-127)
                err_kind = 'sandbox-unavailable'
                err_msg = (err_box[0][0].decode('utf-8', errors='replace').strip() if err_box else '') or 'worker startup failed'
            elif bridge_failure:
                err_kind, err_msg = 'bridge-error', bridge_failure[0]
            elif isinstance(final_msg, dict) and final_msg.get('error'):
                err_kind, err_msg = final_msg['error'], final_msg['message']
            else:
                err_kind = {3: 'bridge-error'}.get(rc, 'script-error')
                raw_err = err_box[0][0] if err_box else b''
                err_msg = ((err_kind == 'script-error' and script_error_message(stdout_text))
                           or raw_err.decode('utf-8', errors='replace').strip() or 'goru worker exited %d' % rc)
        leftover = list(broker.leftover)
        if leftover and ok:   # the script was fine, but it left something running on the device: that is the run's failure
            ok = False
            err_kind = 'cleanup-failed'
            err_msg = '%d thing(s) the run started could not be stopped: %s' % (
                len(leftover), ', '.join('%s %s' % (x['what'], x['dir'][-60:]) for x in leftover[:3]))

        result = {
            'ok': ok,
            'cmd': 'run',
            'run_id': run_id,
            'stdout': stdout_text,
            'truncated': truncated,
            'calls': broker.calls,
            'trace': list(broker.trace),
            'wall_ms': wall_ms,
            **preflight,
        }
        if service_session is not None and service_session.reason:
            result['session'] = f'fallback ({service_session.reason})'
        if leftover:
            result['leftover'] = len(leftover)
        if not ok:
            result['error'] = re.sub(r'[^A-Za-z0-9_-]', '-', str(err_kind)[:40])
            result['message'] = err_msg
            if err_kind == 'script-error' and isinstance(err_msg, str) and err_msg.startswith('TypeError: d.') and '. Accepted: ' in err_msg:
                accepted = err_msg.partition('. Accepted: ')[2].split(' at <run>', 1)[0]
                if any(entry['signature'] == accepted for entry in CODE.entries()):
                    result.update(error='usage', accepted=accepted)
            if broker.first_failure:
                result['failed_call'] = broker.first_failure['call']
                result.update({key: broker.first_failure[key] for key in ('image_reason', 'image_attached', 'image_error',
                                                                          'argument', 'accepted', 'did_you_mean', 'first_unmet', 'screen', 'next')
                               if key in broker.first_failure})
                if broker.first_failure.get('rows') is not None:
                    result['rows'] = broker.first_failure['rows']
                if 'teardown' in broker.first_failure:
                    result.update(teardown=broker.first_failure['teardown'],
                                  remaining_resources=broker.first_failure['remaining_resources'])

        if broker.image_reasons:
            result['image_reasons'] = list(broker.image_reasons)
        result = cap_result(result, out_cap)
        if journal:
            jrow = {'ts': time.time(), 'kind': 'run', 'run_id': run_id, 'device': device,
                    'calls': broker.calls, 'wall_ms': wall_ms, 'ok': ok, 'truncated': result['truncated']}
            if err_kind:
                jrow['error'] = err_kind
            if broker.cleaned:
                jrow['cleaned'] = [x['dir'][-120:] for x in broker.cleaned]
            if leftover:   # anything left behind is a failure of the run, listed here
                jrow['leftover'] = [dict(x, dir=x['dir'][-120:]) for x in leftover]
                for x in leftover:
                    append_journal({'ts': time.time(), 'kind': 'run_leftover', 'run_id': run_id, 'device': device,
                                    'what': x['what'], 'dir': x['dir'][-120:], 'error': x['error'], 'ok': False})
            append_journal(jrow)
        if broker.images:
            result['_images'] = list(broker.images)
        return result
    except RunTerminated as stop:
        return failure('cancelled', 'the run was cancelled by signal %d' % stop.args[0])
    finally:
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                proc.wait(timeout=5)
        if service_session is not None:
            service_session.close()
        if scoped_worker and (service_session is not None or proc.returncode not in (0, 1) or bridge_failure):
            kill_scope(run_id)
        teardown()
        for sig, previous in saved_handlers.items():
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, previous)
        if locks is not None:
            locks.release()


_CONTROL_RE = re.compile('[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]')


SANDBOX_CHECK = 'code mode sandbox'
SYS_LANDLOCK_CREATE_RULESET = 444   # the same number on arm64 and x86_64


def landlock_abi() -> int:
    """The running kernel's Landlock ABI version, 0 when Landlock is missing or disabled."""
    import ctypes
    try:
        abi = ctypes.CDLL(None, use_errno=True).syscall(SYS_LANDLOCK_CREATE_RULESET, None, ctypes.c_size_t(0),
                                                        ctypes.c_uint32(1))   # LANDLOCK_CREATE_RULESET_VERSION
    except (OSError, AttributeError):
        return 0
    return max(0, int(abi))


def _no_device_cli(argv: list[str], _run_id: str) -> dict[str, Any]:
    return {'ok': False, 'error': 'usage', 'message': 'the sandbox self-check makes no device calls'}


def sandbox_check(goru_bin: str | None = None, timeout: float = 20.0) -> dict[str, Any]:
    """`frostline doctor`: start the real contained worker once as the calling account, through the same launcher every run
    uses (systemd scope, rlimits, no_new_privs, empty environment, Landlock and seccomp inside the worker), and return a
    host-check row {name, status, saw, fix}. Run it as a member: the service account never runs code mode."""
    import pwd
    try:
        who = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        who = str(os.getuid())
    out = run_script('console.log("contained")', _no_device_cli, device=None, journal=False, timeout=timeout, goru_bin=goru_bin,
                     policy=(True, 'doctor self-check', 'doctor'), max_calls=1)
    row = {'name': SANDBOX_CHECK}
    if out.get('ok') and out.get('stdout', '').strip() == 'contained':
        abi = landlock_abi()
        saw = ('the contained worker ran as %s with no user namespace: Landlock ABI %d, seccomp, no_new_privs, '
               'a systemd scope' % (who, abi))
        if abi < 4:   # the worker refuses such a kernel itself; a reading this low means the probe here is wrong
            return dict(row, status='fail', saw=saw + '; the Landlock ABI reads below 4',
                        fix='boot Linux 6.7 or newer with landlock in the lsm= boot list (check: cat /sys/kernel/security/lsm)')
        if abi >= 6:
            return dict(row, status='ok', saw=saw, fix=None)
        return dict(row, status='warn',
                    saw=saw + '; signals and abstract sockets are refused by seccomp alone (Landlock scopes need ABI 6)',
                    fix='boot Linux 6.12 or newer for the second layer (Ubuntu 24.04: sudo apt-get install -y linux-generic-hwe-24.04)')
    error, message = out.get('error') or 'script-error', display_safe(str(out.get('message') or out.get('stdout') or ''))[:300]
    saw = 'the contained worker did not start as %s (%s): %s' % (who, error, message)
    if error == 'busy':
        return dict(row, status='warn', saw='not checked: a code-mode run of %s holds every run slot' % who,
                    fix='frostline doctor --host   (again once your runs have ended)')
    if out.get('phase') == 'systemd-user-scope':
        fix = 'sudo loginctl enable-linger %s   (gives %s a systemd user manager with delegated cgroups)' % (who, who)
    elif 'Landlock' in message:
        fix = ('boot Linux 6.7 or newer with landlock in the lsm= boot list (check: cat /sys/kernel/security/lsm)')
    elif out.get('next'):
        fix = out['next']
    elif 'frostline-goru' in message:
        fix = 'sudo ./install.sh --yes --kit KIT.tar   (reinstalls the pinned worker)'
    else:
        fix = 'frostline doctor --bundle   (attach the bundle to an issue)'
    return dict(row, status='fail', saw=saw, fix=fix)


def display_safe(text):
    """TEXT with every terminal control character (escape sequences, C1, DEL, line separators) shown as \\xNN, so guest output
    and generated trace text cannot drive the caller's terminal. Newline and tab stay."""
    return _CONTROL_RE.sub(lambda m: '\\x%02x' % ord(m.group()) if ord(m.group()) < 256 else '\\u%04x' % ord(m.group()), str(text))


def format_run_human(out):
    lines = []
    if out.get('stdout'):
        lines.append(display_safe(out['stdout'].rstrip('\n')))
    trace = out.get('trace') or []
    if trace:
        lines.append('--- trace (%d calls, %g ms) ---' % (out.get('calls', len(trace)), out.get('wall_ms', 0)))
        for t in trace:
            st = 'settled' if t.get('settled') else ('ok' if t.get('ok') else 'FAIL')
            lines.append(display_safe('  %-8s %-30s %6.1fms  %s' % (t['verb'], (t.get('target') or '')[:30], t.get('ms', 0), st)))
    if out.get('session'):
        lines.append('session: ' + display_safe(out['session']))
    if out.get('truncated'):
        lines.append('Output truncated within the run budget.')
    if not out.get('ok'):
        lines.append(display_safe('x %s: %s' % (out.get('error', 'error'), out.get('message', ''))))
        for r in (out.get('rows') or [])[:20]:
            import frostline_look as LK
            lines.append(display_safe(LK.format_row(r)))
    return '\n'.join(lines)
