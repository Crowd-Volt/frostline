"""Contained JavaScript and TypeScript code mode and its device broker."""
import base64
import concurrent.futures
import contextlib
import errno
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
from typing import Any, NamedTuple

import frostline_artifacts as ART
import frostline_code_mode as CODE
import frostline_region_record as REGION
import frostline_run_policy as AUTH
import frostline_run_verbs as VERBS
import frostline_session as SESSION
from frostline_run_verbs import artifact_root

RUN_POLICY_FILE = Path('/etc/frostline/run')

MAX_SCRIPT_BYTES = 64 * 1024
MAX_REQ_BYTES = 64 * 1024
MAX_REPLY_BYTES = 4 * 1024 * 1024
MAX_CALLS = 2000
MAX_CONTAINS_PROBES = 64   # net probe calls with contains in one run: each answers one bit of a page (SEC-2758 O5)
EXPECT_TIMEOUT_S = 10.0   # how long an expectation waits when the script names no timeout (app seconds)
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
SEARCH_FRONT = Path(__file__).resolve().parents[2] / 'libexec/frostline-client/frostline-linux-arm64'
LAUNCH_TOOLS = (PRLIMIT, SETPRIV, ENV)
SCOPE_MEMORY_MAX_BYTES = 1 << 30
SCOPE_TASKS_MAX = 64
SCOPE_CPU_QUOTA_PCT = 100
GROUP_MAX = 16                 # members of one d.all group
GROUP_SLOTS = 4                # member calls in flight across all of the account's groups, so groups never take every core call (REVIEW-2023 M2)
MAX_CALL_S = 300               # wall budget of ONE inner call (the run deadline can cut it shorter)
MAX_CALL_REPLY_BYTES = 4 * MAX_REPLY_BYTES   # size budget of ONE inner call's stdout: a 3x look carries its PNG and the presented frame
MAX_RUN_IMAGES = 3
MAX_RUN_IMAGE_BYTES, NATIVE_IMAGE_BYTES = 512 * 1024, 15 << 18   # a 3x screen keeps up to 5 MiB as base64 before it is shrunk
RUN_LOG_LINES = 100
RUN_LOG_BYTES = 16 * 1024
RUN_LOG_SOURCES = ('js', 'native', 'app-stdout')
AUTOPSY_BYTES = 128 * 1024      # the autopsy command's own JSON budget
CLEANUP_BUDGET_S = 20          # wall budget of the teardown of what a run left running (a take)
MAX_AFTER_FAILURE = 50         # frames a guest may still send after its run failed, each answered `run-stopped`, before the stream is closed

NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
KEY_NAME_RE = re.compile(r'^[A-Za-z0-9_+.-]{1,40}$')
ONLY_CHOICES = ('buttons', 'fields', 'text', 'all')
# inner-call failures that do not say whether the device-side command started (a lost or cut reply)
AMBIGUOUS_ERRORS = ('timeout', 'cli', 'budget', 'protocol-error', 'outcome-unknown')
MAX_KEPT_FAILURES = 64
CLOCK_MIN_INTERVAL_S = 0.0005   # a run's clock readings are paced to 2000 a second: a Date.now() loop cannot busy the broker
NO_IMAGE_CHANNEL = 'no-image-channel'   # image_reason when the caller cannot receive images (a plain `frostline run`)


# Agent check files (verbs.json code_mode.check_files): read where the caller runs, by `frostline run FILE` (the Go MCP
# server has its own reader, canon/go/api/mcp/tools.go agentFile, with the same contract).
CHECK_FILES = CODE.catalog()['code_mode']['check_files']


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
        fd = os.open(os.path.expanduser(path), os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0))
    except FileNotFoundError:
        raise AgentFileError('file-not-found', f"no file {shown} on the agent's machine (where you call execute from)",
                             f'save the check at {shown} first (your Write tool), then call execute({{file: {json.dumps(shown)}}}) again',
                             path=shown, where='agent') from None
    except OSError as error:
        if error.errno == errno.ELOOP:  # a link as the last path part is not read
            raise AgentFileError('file-not-text', f'{shown} is not a regular file', path=shown, where='agent') from None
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
    """A frame the prelude never sends: an unknown operation or device path, a bad envelope, a record or artifacts action that is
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

def _root_owned(st, path) -> bool:
    """root's file: uid 0, or the overflow uid (root seen from the launcher namespace) on a read-only mount it recorded as trusted"""
    if st.st_uid == 0:
        return True
    import frostline_config
    return bool(frostline_config.store_trust().root_owned(st, path))


def policy_status(policy_file=RUN_POLICY_FILE):
    """Read the protected code-mode opt-in for this installation."""
    p = Path(policy_file)
    if p.exists() or p.is_symlink():
        try:
            parent = p.parent.lstat()
            st = p.lstat()
        except OSError as e:
            return False, 'cannot stat %s: %s' % (p, e.strerror or e), 'policy-error'
        if not stat.S_ISDIR(parent.st_mode) or not _root_owned(parent, p.parent) or parent.st_mode & 0o022:
            return False, '%s must be a protected root-owned directory' % p.parent, 'policy-error'
        if not stat.S_ISREG(st.st_mode):
            return False, '%s must be a regular file, not a symlink' % p, 'policy-error'
        if not _root_owned(st, p) or (st.st_mode & 0o022):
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


def _flag(args, name):
    """an option that is a switch: true or absent (a number or a string is not one)"""
    value = args.get(name, False)
    if type(value) is not bool:
        raise ValueError(f'{name} is true or false')
    return value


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
    'record': 'action target layers analyze seconds frames scale expectedEnd',
    'tap': 'ref label text x y contains index wait scroll hold_ms settle',
    'type': 'into text submit clear via settle',
    'swipe': 'x1 y1 x2 y2 ms curve fingers hold_ms settle', 'key': 'name count hold_ms settle',
    'wait': 'label gone contains still ms timeout or_after for hold',
    'rows': 'only diff', 'tree': 'all compact', 'look': 'image scale labels only zoom diff allLabels raw now',
    'device_open_url': 'url wait noUniversal', 'logs': 'source tail grep since_last',
    'net_probe': 'url timeout', 'autopsy': '', 'net_status': '',
    'up': 'app minutes appearance clearState requires queue', 'down': '', 'relaunch': 'clearState',
    'device_list': 'all', 'device_rotate': 'orientation',
    'device_appearance': 'style', 'inspect': '',
}
GUEST_OPS = ('device', 'group', 'record', 'tree', 'rows', 'artifacts', 'search', 'uncaught', 'clock', 'each')
BOOL_KEYS = {'settle', 'contains', 'clear', 'gone', 'still', 'diff', 'all', 'compact', 'image', 'video', 'since_last', 'native', 'raw'}

WAIT_FOR_S, WAIT_FOR_SPARE_S = 300.0, 5.0   # wait --for's default timeout (wall s); room for the verb to answer its own timeout


class WaitForError(ValueError):
    """d.wait({for}) naming no condition: the script's FrostlineError, code unsupported, never a label wait (root 12-14)"""


def wait_for_words(value: object) -> list[str]:
    """d.wait({for}) as wait --for's words: a WaitCondition, or ["run-done", NAME] or ["file", PATH]"""
    plain = [json.loads(name) for name in CODE.surface()['types']['WaitCondition']]
    if (isinstance(value, str) and value in plain) or (isinstance(value, list) and len(value) == 2 and value[0] in ('run-done', 'file')
                                                       and isinstance(value[1], str) and 0 < len(value[1]) <= 4096 and value[1].isprintable() and value[1][0] != '-'):
        return [value] if isinstance(value, str) else list(value)
    raise WaitForError(f'd.wait({{for}}) names no condition ({repr(value)[:80]}). for is one of {", ".join(map(json.dumps, plain))}, '
                       '["run-done", NAME] or ["file", PATH] (not starting with -); a label is d.wait({label})')


APPEARANCES = ('light', 'dark')
ORIENTATIONS = ('portrait', 'upside-down', 'landscape-left', 'landscape-right', 'face-up', 'face-down')
DEVICE_REPLY_FIELDS = {
    'up': ('state', 'session', 'device', 'ready_by', 'ui', 'already'),
    'down': ('state', 'session', 'stopped', 'cleanup_verified'),
    'relaunch': ('generation', 'relaunch_s', 'home_by', 'restarted', 'session'),
    'device_rotate': ('device', 'interface', 'interface_before', 'followed'),
    'device_appearance': ('appearance', 'applied_scenes', 'settled'),
    'inspect': ('session', 'state', 'device', 'ready_by', 'remaining_s', 'app_alive', 'supervisor_alive', 'profile', 'standby'),
}
DEVICE_OPS = frozenset(DEVICE_REPLY_FIELDS) | {'device_list'}
PRIVATE_FAILURE_OPS = DEVICE_OPS | {'device_open_url', 'net_probe'}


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
        if op in ('up', 'relaunch', 'inspect') and isinstance(gl := reply.get('webgl'), dict):   # the core's word on WebGL
            out['webgl'] = project_scalars(gl, ('on', 'next_up', 'by'))
            if isinstance(note := reply.get('webgl_note'), str):
                out['webgl_note'] = note[:800]
        if op == 'down':
            out.update(teardown_reply(reply))
            if isinstance(reply.get('shutdown_resources'), dict):
                out.update(project_scalars(reply['shutdown_resources'], ('cleanup_verified', 'runtime_stopped')))
        return out
    key, fields = 'devices', ('device', 'state', 'app', 'profile', 'role', 'ends', 'standby')   # role, ends: an agent session's own rows; standby: an unclaimed pool standby's mark
    rows = reply.get(key)
    if not isinstance(rows, list):
        return {'ok': False, 'error': 'protocol-error', 'message': 'invalid ' + op + ' reply'}
    return {'ok': True, key: [project_scalars(row, fields) for row in rows[:64] if isinstance(row, dict)],
            'truncated': len(rows) > 64}





# d.record's analysis (DESIGN-8d-record-analysis.md, root's ruling 12-08): the kit's front reads the take's layer export, at most
# RECORD_ELEMENTS elements and RECORD_ANALYSIS_S seconds for all of them; anything past either is refused with the command that
# reads a kept take (keep: true publishes the take as an artifact, a tar of its folder; without it the take is dropped).
RECORD_ELEMENTS = 5
READ_TAKE = 'frostline artifacts save {id} take.tar, tar -xf take.tar -C DIR, then frostline record analyze DIR'
KEEP_TAKE = 'record again with keep: true, then '
RECORD_ANALYSIS_S = 2.0
# the take's own answer, as d.record's reply carries it (a region's strip answers the rest under `region`)
TAKE_KEYS = ('presented', 'missed', 'kept', 'fps', 'seconds', 'clock', 'scale', 'time_scale', 'note', 'quality_note',
             'encode_status')


class Take(NamedTuple):
    """d.record's take between its start and its stop"""
    directory: str
    target: object
    count: int
    native: bool
    expected: tuple[float, ...] | None
    analyze: dict[str, Any] | None
    elements: list[str]
    keep: bool
    reservation: contextlib.ExitStack


def record_elements(analyze: object) -> list[str]:
    """the elements d.record's analyze names, refused past RECORD_ELEMENTS (before the take starts)"""
    if not isinstance(analyze, dict):
        return []   # the type check refused any other shape
    elements = analyze.get('elements') or []
    if len(elements) > RECORD_ELEMENTS:
        raise ValueError(f'record analyzes at most {RECORD_ELEMENTS} elements; for more, record with keep: true, then {READ_TAKE.format(id="ID")} --element LABEL')
    for name in [*elements, *(analyze.get('channels') or [])]:
        if not 0 < len(name) <= 240 or not name.isprintable() or name.startswith('-'):
            raise ValueError('an analyze element or channel is a label, #ID or channel name of 1 to 240 characters')
    return list(elements)


def take_reply(stopped: dict[str, Any], handle: dict[str, Any] | None, say: Callable[[str], str]) -> dict[str, Any]:
    """d.record's reply from `record --stop`: the frame timing (presented, missed), what was kept, and a kept take's artifact"""
    result = {'ok': True, **{key: stopped[key] for key in TAKE_KEYS if key in stopped}, **({'artifact': handle} if handle else {})}
    for key in ('presented', 'missed'):
        result.setdefault(key, None)
    motion = stopped.get('motion')
    if isinstance(motion, dict):
        if 'error' in motion:
            result['layers_error'] = say(str(motion['error']))[:200]
        else:
            result['moved'] = motion.get('moved') or []
    return result


def record_analysis(export: Path, analyze: dict[str, Any], elements: list[str], moved: list[dict[str, Any]],
                    handle: dict[str, Any] | None, say: Callable[[str], str], layers_error: str | None = None) -> dict[str, Any]:
    """`frostline record analyze` of the take's layer export: each element's moves (curve fits) and, with stutter, the missed
    frames, the same objects the command prints. No element named: the layer that moved most, by its id (a label can be shared)."""
    if layers_error or not export.is_dir():
        return {'moves': {}, 'note': 'the take has no layer export' + (f': {layers_error}' if layers_error else '')}
    if not elements:
        elements = [f'#{row["id"]}' for row in moved[:1]]
    channels = analyze.get('channels')
    jobs: list[tuple[str | None, list[str]]] = [
        (name, ['--element', name, *(['--channel', ','.join(channels)] if channels else [])]) for name in elements]
    if analyze.get('stutter'):
        jobs.append((None, ['--stutter']))
    result: dict[str, Any] = {'moves': {}}
    if not jobs:
        result['note'] = 'nothing moved in the layer export'
        return result
    refused: dict[str, str] = {}
    later = READ_TAKE.format(id=handle.get('id')) if handle is not None else KEEP_TAKE + READ_TAKE.format(id='ID')
    deadline = time.monotonic() + RECORD_ANALYSIS_S
    for name, words in jobs:
        key = name if name is not None else '--stutter'
        left = deadline - time.monotonic()
        if left <= 0:
            refused[key] = f'past the {RECORD_ANALYSIS_S:g} s analysis budget'
            continue
        try:
            reply = REGION.analyzed(export, *words, timeout=left)
        except REGION.RegionError as error:
            refused[key] = (f'past the {RECORD_ANALYSIS_S:g} s analysis budget' if error.code == 'timeout' else say(str(error)))[:300]
            continue
        if name is None:
            result['stutter'] = {k: v for k, v in reply.items() if k not in ('ok', 'dir')}
        else:
            result['moves'][name] = reply.get('moves') or []
    if refused:
        result['refused'] = refused
        if any('analysis budget' in why for why in refused.values()):
            result['error'] = 'budget'
            result['message'] = (f'the analysis stopped at its {RECORD_ANALYSIS_S:g} s budget; frostline record analyze reads '
                                 + ('the kept take' if handle is not None else 'a take kept with keep: true') + ' in full')
        first = next(iter(refused))
        result['next'] = later + (' --stutter' if first == '--stutter' else ' --element ' + json.dumps(first))
    return result


class Broker:
    """Typed allowlist broker running in the calling member's process. Every inner call executes through EXEC_CLI
    (which runs the installed frostline client as the member) and records a trace entry and a journal row."""

    def __init__(self, exec_cli, *, run_id, device=None, max_calls=MAX_CALLS, journal=True, cleanup_cli=None, deadline=None, capture_images=False, token_policy=None, timeout=None, devices: Callable[[], Any] | None = None):
        AUTH.require_identity(token_policy)   # a delegated authority without its name and id never gets a broker (a Refused)
        self.exec_cli = exec_cli
        self._devices = devices   # () -> the `devices --all` rows read at admission, or None: how d.on(NAME) learns who owns a name
        self.cleanup_cli = cleanup_cli or exec_cli   # the teardown has its own time budget, past the run's deadline
        self.run_id = run_id
        self._device = device   # the run's device: d.*
        self._local = threading.local()   # .device: the call in progress names one (d.on(NAME).*, a group member's thread)
        self._member_stops: dict[str, dict[str, Any]] = {}   # group member -> the failure that left it unverified: only it stops
        self._member_locks: dict[str, RunLocks] = {}   # group member -> its device run lock, held to the end of the run
        self._each_proc: subprocess.Popen[bytes] | None = None   # a running fl.each's `_each`
        self._member_calls: dict[str, int] = {}        # group member -> its calls in flight; its lock outlives the run until 0 (M3)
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
        self.contains_probes = 0
        self.token_policy = token_policy
        self.scoped = token_policy is not None and not AUTH.is_admin(token_policy)
        self.capture_images = capture_images
        self.images = []
        self.image_reasons = []
        self.active_take: Take | None = None
        self.take_seq = 0
        self.first_failure: dict[str, Any] | None = None   # a failure that ends the run: every later call is answered `run-stopped`
        self.uncaught: dict[str, Any] | None = None     # what the prelude reported its script died of (see _uncaught)
        self.failures: dict[int, dict[str, Any]] = {}   # failures a script may catch, by call number; the run adopts the one its script dies of
        self.after_failure = 0
        self.hangup = False    # the loop closes the stream: the guest keeps sending after the run already failed
        self.closed = False
        self._lock = threading.Lock()

    def teardown(self):
        """Stop what this run started on the device (a take still open) and close the broker; idempotent, also on timeout and kill."""
        with self._lock:
            self.closed = True
            idle = [name for name in self._member_locks if not self._member_calls.get(name)]
            held = [self._member_locks.pop(name) for name in idle]   # a member whose call is in flight keeps its lock until it ends
        for locks in held:
            locks.release()
        if self.active_take is not None:
            self._take_finish(publish=False)
        self._stop_each()

    def _stop_each(self) -> None:
        """kill a running fl.each's process group: `_each` and its child runs' launchers, whose runs end with them"""
        with self._lock:
            proc, self._each_proc = self._each_proc, None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                proc.wait(timeout=5)

    def _new_take_dir(self):
        base = VERBS.workspace(artifact_root(self.token_policy, state_dir())) / 'takes'
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.take_seq += 1
        return str(base.resolve() / ('%s-%d' % (self.run_id, self.take_seq)))

    @staticmethod
    def _owner_spec():
        """PID:START_TICKS of this broker process (the recorder's --owner lease)"""
        with open('/proc/self/stat') as f:
            return '%d:%s' % (os.getpid(), f.read().rsplit(')', 1)[1].split()[19])

    def _run_cli(self, argv, max_seconds: float | None = None, input_data=None):
        if argv[:1] == ['look']:
            argv = [*argv, '--broker-frame']
        pre = ['--device', self.device] if self.device else []
        kwargs = {}
        if max_seconds is not None:
            kwargs['max_seconds'] = max_seconds
        if input_data is not None:
            kwargs['input_data'] = input_data
        result = self.exec_cli(['--json'] + pre + argv, self.run_id, **kwargs)
        self._learn_scale(argv[:1], result)
        return result

    def _learn_scale(self, verb: list[str], raw: object) -> None:
        """The device's --time-scale N, read from the verb's own reply before any projection strips it (every CLI result carries
        `time_scale` when N > 1). A reply of a session verb (up, relaunch, status, down) that says none means real time again:
        a script that restarts a scaled device unscaled must not keep dividing by the old N."""
        if getattr(self._local, 'device', None) is not None or not isinstance(raw, dict) or 'cmd' not in raw:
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
                argv = ['tap', LK.norm_ref(ref)] + (['--hold-ms', str(hold)] if hold is not None else [])
                return argv, ref, 'action'
            if args.get('text') is not None:
                text = _str(args['text'], 'text', 256)
                argv = ['tap', '--text=' + text]
                if args.get('contains'):
                    argv.append('--contains')
                if args.get('index') is not None:
                    argv += ['--index', str(_int(args['index'], 'index', 0, 500))]
                if args.get('wait') is not None:
                    argv += ['--wait', str(_num(args['wait'], 'wait', 0, 120))]
                if hold is not None:
                    argv += ['--hold-ms', str(hold)]
                return argv, '', 'action'
            if args.get('label') is not None:
                label = _str(args['label'], 'label', 256)
                argv = ['tap']
                if args.get('contains'):
                    argv.append('--contains')
                if args.get('index') is not None:
                    argv += ['--index', str(_int(args['index'], 'index', 0, 500))]
                if args.get('wait') is not None:
                    argv += ['--wait', str(_num(args['wait'], 'wait', 0, 120))]
                if args.get('scroll') is not None:
                    argv += ['--scroll', str(_int(args['scroll'], 'scroll', 0, 50))]
                if hold is not None:
                    argv += ['--hold-ms', str(hold)]
                argv += ['--', label]
                return argv, label[:40], 'action'
            if args.get('x') is not None and args.get('y') is not None:
                x, y = _num(args['x'], 'x', 0, 4000), _num(args['y'], 'y', 0, 4000)
                argv = ['tap', str(x), str(y)] + (['--hold-ms', str(hold)] if hold is not None else [])
                return argv, '%g,%g' % (x, y), 'action'
            raise ValueError('tap needs (x, y), ref, or label')

        if op == 'type':
            text = _str(args.get('text'), 'text', 8192, non_empty=False)
            argv = ['type']
            target = None
            if args.get('into') is not None:
                target = _str(args['into'], 'into', 256)
                argv.append('--into=%s' % target)
            if args.get('submit') is not None:
                sub = _str(args['submit'], 'submit', 40)
                if not KEY_NAME_RE.fullmatch(sub):
                    raise ValueError('invalid submit key %r' % sub)
                argv.append('--submit=%s' % sub)
            if args.get('clear'):
                argv.append('--clear')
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
            argv = ['swipe', str(x1), str(y1), str(x2), str(y2), str(ms)]
            if args.get('curve') is not None:
                curve = _str(args['curve'], 'curve', 16)
                if curve not in ('linear', 'ease', 'pan'):
                    raise ValueError('curve must be linear, ease or pan')
                argv += ['--curve', curve]
            if args.get('fingers') is not None:
                argv += ['--fingers', str(_int(args['fingers'], 'fingers', 2, 3))]
            if args.get('hold_ms') is not None:
                argv += ['--hold-ms', str(_int(args['hold_ms'], 'hold_ms', 1, 60000))]
            return argv, '%g,%g->%g,%g' % (x1, y1, x2, y2), 'action'

        if op == 'key':
            name = _str(args.get('name'), 'name', 40)
            if not KEY_NAME_RE.fullmatch(name) or name.startswith('-'):
                raise ValueError('invalid key name %r' % name)
            argv = ['key', name]
            if args.get('count') is not None:
                argv += ['--count', str(_int(args['count'], 'count', 1, 50))]
            if args.get('hold_ms') is not None:
                argv += ['--hold-ms', str(_int(args['hold_ms'], 'hold_ms', 1, 60000))]
            return argv, name, 'action'

        if op == 'wait':
            if 'for' in args:   # wait --for: a host condition; _wait_for set a timeout (wall s) that fits the run
                hold = ['--hold', f"{_num(args['hold'], 'hold', 0, MAX_TIMEOUT_S):g}"] if args.get('hold') is not None else []
                if hold and args['for'] != 'quiet':
                    raise ValueError('hold goes with for: "quiet"')
                return ['wait', '--for', *wait_for_words(args['for']), *hold, '--timeout', f"{_num(args['timeout'], 'timeout', 0, MAX_TIMEOUT_S):g}"], 'for', 'wait'
            if args.get('still'):
                ms = _int(args['ms'], 'ms', 50, 60000) if args.get('ms') is not None else 1000
                tmo = _num(args['timeout'], 'timeout', 0.5, 300) if args.get('timeout') is not None else 15
                if args.get('or_after') is not None:
                    limit = _num(args['or_after'], 'or_after', 0.001, 60)
                    return ['wait', '--still', '--ms', 'app:%dms' % ms, '--or-after', 'app:%.3fs' % limit], 'still:%dms' % ms, 'wait'
                return ['wait', '--still', '--ms', str(ms), '--timeout', str(tmo)], 'still:%dms' % ms, 'wait'
            if 'or_after' in args:
                raise ValueError('or_after requires still')
            label = _str(args.get('label'), 'label', 256)
            argv = ['wait']
            if args.get('gone'):
                argv.append('--gone')
            if args.get('contains'):
                argv.append('--contains')
            if args.get('new'):
                argv.append('--new')
            if args.get('timeout') is not None:
                argv += ['--timeout', str(_num(args['timeout'], 'timeout', 0, 300))]
            argv += ['--', label]
            return argv, ('gone:' if args.get('gone') else '') + label[:36], 'wait'

        if op == 'rows':
            only = _str(args.get('only', 'all'), 'only', 16)
            if only not in ONLY_CHOICES:
                raise ValueError('only must be one of %s' % ', '.join(ONLY_CHOICES))
            return ['look', '--only', only], only, 'rows'

        if op == 'tree':
            return ['look', '--raw'], 'tree', 'read'

        if op == 'look':
            argv = ['look']
            zoom = args.get('zoom')
            if sum(bool(v) for v in (args.get('image'), args.get('diff'), zoom is not None)) > 1:
                raise ValueError('choose one of image, zoom and diff')
            if zoom is not None:
                if isinstance(zoom, dict) and set(zoom) == {'x', 'y', 'w', 'h'}:
                    zoom = ','.join('%g' % _num(zoom[key], key, -4000 if key in 'xy' else 0.001, 4000)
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
            argv += ['--raw'] if args.get('raw') else []
            argv += ['--now'] if args.get('now') else []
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
            argv += ['--clear-state'] if _flag(args, 'clearState') else []
            argv += ['--queue', str(_int(args['queue'], "queue (seconds; a call has %d s and keeps 60 for the launch: wait longer with the CLI's up --queue)" % MAX_CALL_S, 1, MAX_CALL_S - 60))] if 'queue' in args else []
            if 'requires' in args:  # the core checks the names; a refusal is the script's to catch
                argv += ['--requires', _str(args['requires'], 'requires', 1024)]
            return argv + [app], '', 'device'
        if op == 'down':
            return ['down'], '', 'device'
        if op == 'relaunch':
            return ['relaunch', *(['--clear-state'] if _flag(args, 'clearState') else [])], '', 'device'
        if op == 'device_list':
            return ['device', 'list', *(['--all'] if _flag(args, 'all') else [])], '', 'device'
        if op == 'device_rotate':
            orientation = args.get('orientation')
            if orientation not in ORIENTATIONS:
                raise ValueError('invalid device orientation')
            return ['device', 'rotate', orientation], '', 'device'
        if op == 'device_appearance':
            style = args.get('style')
            if style not in APPEARANCES:
                raise ValueError('appearance must be light or dark')
            return ['device', 'appearance', style], '', 'device'
        if op == 'inspect':
            return ['status'], '', 'device'

        if op == 'device_open_url':
            url = _url(args, 4096)
            wait = ['--wait', '%g' % _num(args['wait'], 'wait', 0.1, 20)] if 'wait' in args else []
            return ['device', 'open-url', *wait, *(['--no-universal'] if _flag(args, 'noUniversal') else []), url], '', 'action'

        if op == 'net_probe':
            url = _url(args, 300)   # what the URL may be (HTTP(S), no credentials, which hosts) is the core's to judge: frostline net probe
            if 'timeout' in args:
                _num(args['timeout'], 'timeout', 0.1, 12)
            return ['net', 'probe', url], '', 'read'

        if op == 'net_status':
            return ['net', 'status'], '', 'read'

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
            cursor = self.log_cursors.get(f"{getattr(self._local, 'cursor', None)}:{source}", '') if args.get('since_last') else ''
            return [*argv, '--broker-window=' + cursor], source, 'logs'

        raise ValueError('operation %r is not allowed by the run broker' % (op,))

    def _image_room(self):
        return len(self.images) + int(self.active_take is not None) < MAX_RUN_IMAGES

    def _capture_image(self, encoded, reason=None, cap=MAX_RUN_IMAGE_BYTES):
        if not isinstance(encoded, str) or not self._image_room():
            return False
        try:
            png = base64.b64decode(encoded, validate=True)
        except ValueError:
            return False
        import frostline_mcpimg as pictures
        png, note = pictures.fit_png(png, cap)
        if png is None:
            return False
        with self._lock:   # a group's members answer at once: the room is checked and taken in one step
            if not self._image_room():
                return False
            self.images.append(pictures.image_block(png))
            if reason or 'scaled_to' in note:   # a picture shrunk to fit says so: it is not at the scale that was asked for
                self.image_reasons.append({'index': len(self.images), 'reason': reason or 'shrunk to {}x{}'.format(*note['scaled_to'])})
        return True

    def _look_reply(self, result, args):
        from frostline_lookdiff import perceive, take_presented

        current = take_presented(result)
        explicit = bool(args.get('image') or args.get('zoom') is not None or args.get('diff'))
        room = self._image_room()
        inline = result.pop('png_b64', None)
        after_action = self.after_action
        previous = result.get('previous_input')
        # An input the server left to settle in the background has no effect in its own reply: the look that follows says whether
        # the screen moved (previous_input), which is what an action's "unchanged" verdict needs.
        if after_action and isinstance(previous, dict) and (previous.get('effect') or {}).get('screen_changed') is False:
            after_action = 'unchanged'
        png = perceive(result, current, self.last_presented, diff=args.get('diff', False),
                       auto=self.capture_images and not explicit, allow_image=room and self.capture_images,
                       after_action=after_action)
        self.last_presented, self.after_action = current, False
        if self.capture_images and not room and result.get('image_reason'):
            return 'execute may attach at most three images'
        if self.capture_images and (inline or png or args.get('image') or args.get('zoom') is not None):
            encoded = inline or (base64.b64encode(png).decode() if png else None)
            result['image_attached'] = self._capture_image(encoded, result.get('image_reason'), NATIVE_IMAGE_BYTES if args.get('scale') == 'native' else MAX_RUN_IMAGE_BYTES)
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
        self.log_cursors[f"{getattr(self._local, 'cursor', None)}:{source}"] = cursor   # a d.when("log") handler's own, or the script's (None)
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
        valid = (isinstance(args, dict) and set(args) == {'failure_id', 'kind'} and args['kind'] in ('frostline', 'usage', 'other')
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
        member = getattr(self._local, 'member', None)
        if terminal and member and failure.get('error') not in (*RUN_ENDING_ERRORS, 'budget') and not (
                self.deadline is not None and time.monotonic() >= self.deadline):
            self._member_stops.setdefault(member, failure)   # a group member left unverified stops alone
        elif terminal:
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
    def _take_ends(raw: object) -> bool:
        """does the recorder's failed reply (or its absence) end the run? The same classifier as every other call"""
        if not isinstance(raw, dict):
            return True   # no reply at all: the transport lost it
        return ends_run('record', raw, 'cmd' in raw)

    def _take_done(self, result: dict[str, Any], seq: int, t0: float) -> dict[str, Any]:
        """a take that failed is answered through the one failure path (its `_ends` is the classifier's verdict)"""
        if result.get('ok') is not False:
            return result
        extra = {key: result[key] for key in ('artifact', 'next') if key in result}
        return self._reject('record', seq, t0, str(result.get('message')), error=str(result.get('error')),
                            terminal=bool(result.get('_ends')), extra=extra or None)

    def _record_call(self, args, seq: int, t0: float):
        """d.record: `record DIR --background` before the script's callback, `record --stop DIR` after it (the prelude)"""
        if not isinstance(args, dict):
            raise MalformedCall('record needs options')
        action = args.get('action')
        if action == 'stop' and set(args) == {'action'}:
            if self.active_take is None:
                raise REGION.RegionError('capture', 'this script has no active take')
            return self._take_done(self._take_finish(), seq, t0)
        if action != 'start':
            raise MalformedCall('record takes the action start or stop')
        if self.active_take is not None:
            raise REGION.RegionError('busy', 'finish the current take first')
        options = {key: value for key, value in args.items() if key != 'action'}
        shape = {key: value for key, value in CODE.methods()['record']['args'].items() if key != 'during'}
        if (bad := CODE.mismatch(options, shape)) is not None:
            key = VERBS.shown_key(bad) if bad else 'options'
            raise TypedArgsError('record', f'refused {key}', [key])
        target = options.get('target')
        if target is None and options.keys() & {'frames', 'expectedEnd'}:
            raise ValueError('record takes frames and expectedEnd with a target (the region the contact strip shows)')
        analyze = options.get('analyze')
        elements = record_elements(analyze)
        if self.capture_images and target is not None and not self._image_room():
            raise REGION.RegionError('image-budget', 'execute may attach at most three images')
        rec = self.token_policy
        if self.scoped and rec is not None:
            if AUTH.device_for(rec, self.device) != self.device:
                raise AUTH.Refused(403, 'scope', 'record requires access to the selected device')
            AUTH.require_verb_scope(rec, 'record')
        count = _int(options.get('frames', 8), 'frames', 2, 12)
        scale = options.get('scale', 1)
        if not (type(scale) is int and scale == 1 or scale == 'native'):
            raise ValueError('record scale is 1 or native')
        native = scale == 'native'
        keep = options.get('keep') is True
        words = ['--background', '--min-frames=1', '--owner=' + self._owner_spec()]
        if 'seconds' in options:
            seconds = options['seconds']
            if not 0.1 <= seconds <= 600:
                raise ValueError('record seconds is between 0.1 and 600 (app seconds)')
            words.append(f'--seconds={seconds:g}')
        elif target is not None and not native:
            words.append('--seconds=wall:8s')
        # one budget: a 1x region take of 8 s at 15 frames/s is 169 MB on a 402-point screen and 305 MB on the largest (review of
        # #2385: 192 MB refused three device sizes at start); a longer take ends with the frames it kept
        max_mb = 512
        words.append(f'--max-mb={max_mb}')
        if target is not None:
            words += ['--fps=15', *REGION.target_args(target)]
        if native:
            words.append('--native')
        if options.get('layers') or analyze is not None:
            words.append('--layers')
        expected = REGION.point_rect(options['expectedEnd']) if 'expectedEnd' in options else None
        directory = self._new_take_dir()
        reservation = contextlib.ExitStack()
        if self.scoped and rec and rec.get('name') and rec.get('hash'):
            # the take, and with keep its published copy
            reservation.enter_context(AUTH.room(rec, (2 if keep else 1) * (max_mb << 20) + (32 << 20), floor=True))
        lease = Take(directory, target, count, native, expected, analyze, elements, keep, reservation)
        with self._lock:
            closed = self.closed
            if not closed:
                self.active_take = lease
        if closed:
            reservation.close()
            return {'ok': False, 'error': 'run-stopped', 'message': 'the run is over'}
        result = self._run_cli(['record', directory, *words])
        if self.closed:
            # Teardown could have tried to stop a recorder that had not started yet.
            self._take_finish(publish=False, lease=lease)
            return {'ok': False, 'error': 'run-stopped', 'message': 'the run is over'}
        if not isinstance(result, dict) or not result.get('ok'):
            self._take_finish(publish=False, lease=lease)
            said = self._caller_words(result.get('message') if isinstance(result, dict) else None)
            code = result.get('error') if isinstance(result, dict) and result.get('error') in ('busy', 'unsupported') else 'capture-start'
            reply = {'ok': False, 'error': code, 'message': 'the take could not start' + (f': {said}' if said else ''),
                     '_ends': self._take_ends(result)}
            if isinstance(result, dict) and isinstance(result.get('next'), str):
                reply['next'] = result['next']
            return self._take_done(reply, seq, t0)
        return {'ok': True}

    def _say(self, text: str) -> str:
        return self._caller_words(text) or ''

    def _caller_words(self, text: object) -> str | None:
        """a recorder's message in the caller's own spelling of its files, never a host or kit path (J6)"""
        if not isinstance(text, str) or not text:
            return None
        root = artifact_root(self.token_policy, state_dir())
        text = text.replace(f' {REGION.FRONT}', '').replace(str(REGION.FRONT), "the kit's front")   # the box's path, not the caller's
        return text.replace(str(VERBS.workspace(root)), 'out').replace(str(root), 'files')[:200]

    def _take_finish(self, publish=True, lease=None):
        with self._lock:
            if lease is None:
                lease = self.active_take
            if self.active_take is lease:
                self.active_take = None
        if lease is None:
            return {'ok': False, 'error': 'capture', 'message': 'this script has no active take'}
        directory = Path(lease.directory)
        prefix = ['--json', *(['--device', self.device] if self.device else [])]
        settled = None
        stopped = None
        try:
            if publish and self.first_failure is None:
                settled = self._run_cli(['wait', '--still', '--ms', '250', '--timeout=wall:2s', '--or-after=wall:2s'],
                                        max_seconds=3)
        finally:
            try:
                stopped = self.cleanup_cli([*prefix, 'record', '--stop', str(directory)], self.run_id)
            except (OSError, ValueError):
                stopped = None
        with lease.reservation:
            try:
                return self._take_answer(lease, directory, stopped, settled, publish)
            finally:
                # a kept take's artifact holds its published copy; an ambiguous stop may still be writing (its PID lease ends with the run)
                if isinstance(stopped, dict) and (stopped.get('ok') or stopped.get('error') in
                        ('still', 'not-found', 'no-frames', 'tracking', 'ambiguous', 'unsupported')):
                    shutil.rmtree(directory, ignore_errors=True)

    def _take_answer(self, lease: Take, directory: Path, stopped: object, settled: object, publish: bool) -> dict[str, Any]:
        """the stopped take as d.record answers it: its region strip, its analysis and, with keep, its recording artifact"""
        if not isinstance(stopped, dict) or not (stopped.get('ok') or stopped.get('error') == 'still'):
            error = (stopped or {}).get('error') if isinstance(stopped, dict) else None
            ends = self._take_ends(stopped)
            if error not in ('not-found', 'no-frames', 'tracking', 'ambiguous', 'unsupported', 'busy', 'budget'):
                error = 'capture'
            said = self._caller_words((stopped or {}).get('message') if isinstance(stopped, dict) else None)
            return {'ok': False, 'error': error, 'message': 'the take did not complete' + (f': {said}' if said else ''),
                    '_ends': ends}
        if not publish:
            return {'ok': True}   # a take the run never answered with is not kept
        handle = None
        if lease.keep:
            root = artifact_root(self.token_policy, state_dir())
            try:
                handle = ART.publish(root, directory, 'recording', self.run_id, session=SESSION.run_session(), limit=ART.MAX_ARTIFACT)
            except ART.ArtifactError as error:   # the take is not kept: say why, not only the catalog's words
                return {'ok': False, 'error': error.code, 'message': f'the take was recorded but keep: true could not keep it: '
                        f'{error}. Without keep the reply still has the analysis, presented and missed', '_ends': False}
        if stopped.get('error') == 'still':
            return {'ok': False, 'error': 'still', 'message': str(stopped.get('message') or 'nothing moved during the take'), '_ends': False,
                    'next': stopped.get('next') or 'start the take before the interaction', **({'artifact': handle} if handle else {})}
        result = take_reply(stopped, handle, self._say)
        result['settled'] = isinstance(settled, dict) and bool(settled.get('ok') and settled.get('still', True))
        if lease.target is not None:
            region, png = REGION.contact_strip(directory, lease.count, lease.native, MAX_RUN_IMAGE_BYTES, lease.expected)
            result['region'] = {key: value for key, value in region.items() if key != 'ok' and key not in TAKE_KEYS}
            result['image_attached'] = self.capture_images and self._capture_image(base64.b64encode(png).decode('ascii'),
                                                                                   'record')
            if not self.capture_images:
                result['image_reason'] = NO_IMAGE_CHANNEL
        if lease.analyze is not None:
            result['analysis'] = record_analysis(directory / 'motion', lease.analyze, lease.elements, result.get('moved') or [], handle,
                                                 self._say, result.get('layers_error'))
        return result

    def _artifact_call(self, args):
        if not isinstance(args, dict):
            raise MalformedCall('expected artifact options')
        root = artifact_root(self.token_policy, state_dir())
        action = args.get('action')
        if action == 'list' and not args.keys() - {'action', 'cursor', 'limit'}:
            return ART.list_artifacts(root, cursor=args.get('cursor'), limit=args.get('limit', 25), session=SESSION.run_session())
        if action == 'read' and not args.keys() - {'action', 'id', 'range'}:
            interval = args.get('range', {})
            if isinstance(interval, dict) and not interval.keys() - {'offset', 'length'}:
                return ART.read_artifact(root, args.get('id'), offset=interval.get('offset', 0),
                                         length=interval.get('length', ART.MAX_RANGE), session=SESSION.run_session())
        if action not in ('list', 'read'):
            raise MalformedCall('artifacts takes the action list or read')
        raise ValueError('expected artifacts.list options or artifacts.read ID and range')

    @staticmethod
    def _expect_timeout(met: object, given: object) -> None:
        """a met expectation says which timeout it had (the default is not in the script) and, past half of it, that it was slow"""
        if isinstance(met, dict) and 'met' in met:
            used = float(str(given).removesuffix('s')) if given else EXPECT_TIMEOUT_S
            met.update(timeout_s=used, **({} if given else {'timeout_default': True}))
            if (waited := met.get('waited_app_ms')) and waited / 1000 > used / 2:
                met['slow'] = {'waited_s': round(waited / 1000, 1), 'timeout_s': used}

    def _contains_room(self) -> bool:
        with self._lock:
            self.contains_probes += 1
            return self.contains_probes <= MAX_CONTAINS_PROBES

    def _generic_call(self, args, seq, started):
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
        route, argv = translate(name, options, root, rec, self.device)
        if rec is not None and (why := VERBS.pinned_refusal(rec, argv)):
            raise AUTH.Refused(403, 'scope', why)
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
        if name in ('state-save', 'state-restore'):
            amount = int(flags.get('limit-mib', 2048) or 2048) << 20
        if name in ('report', 'doctor') and writes and 'out' not in flags:
            dest = Path(artifact_path(root, f'out/{self.run_id}-{seq}', output=True))
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            argv.append('--out=' + str(dest))
            targets.append(dest)
        input_data = None
        if route.get('stdin') == 'json':
            input_data = read_plan(argv[-1])
            argv[-1] = '-'
        if sidecar:
            if self.scoped and name == 'app-add':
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
            before = {target: written_stamp(target) for target in targets}
            reply = (AUTH.agent_runs(argv, self.device, self._run_cli) if not self.scoped and name in ('run-show', 'run-list')
                     else self._run_cli(argv, input_data=input_data))   # with no scoped token, as the core rules an agent's (SEC-2780 R1)
            if name == 'expect':
                self._expect_timeout(reply, flags.get('timeout'))
            if not isinstance(reply, dict):
                return self._reject(name, seq, started, 'the verb returned no result object', error='protocol-error')
            if result_size(reply) > MAX_CALL_REPLY_BYTES:
                return self._reject(name, seq, started, 'verb reply exceeds its budget', error='budget')
            if screen and reply.get('ok'):
                if issue := self._look_reply(reply, {'image': want_image, 'zoom': zoom}):
                    return self._reject(name, seq, started, issue, error='image-budget') | {
                        'image_reason': reply['image_reason']}
            if name == 'doctor' and not reply.get('ok') and isinstance(reply.get('checks'), list) and 'capabilities' not in reply:
                # the machine check ran and found something: its checks are the answer (each with its fix), not a broken device
                reply = {key: value for key, value in reply.items() if key not in ('error', 'message')}
                reply['ok'] = True
            if self.scoped and name in ('device-list', 'run-list'):
                bounded = AUTH.filter_output({**(rec or {}), 'devices': [self.device]}, argv, self.device,
                                              json.dumps(reply).encode(), limit)
                reply = json.loads(bounded.splitlines()[-1])
            if self.scoped and sidecar and name == 'app-add':
                AUTH.note_app(rec, argv, bool(reply.get('ok')))
            if reply.get('ok') or name == 'record' and reply.get('error') in ('still', 'expectation', 'step-failed'):
                kind = {'record': 'recording', 'doctor': 'report'}.get(name, name)
                if kind not in ART.KINDS:
                    kind = 'output'
                for source in targets:
                    # Some verbs write only when they have new evidence, e.g. optional plots: publish only what this call wrote
                    if name in ('screenshot', 'record', 'report') or source.exists() and written_stamp(source) != before[source]:
                        handles.append(ART.publish(root, source, kind, self.run_id, session=SESSION.run_session(), limit=publish_limit))
        kept = {'artifact': handles[0], 'artifacts': handles} if handles else {}
        self._expect_image(reply)
        if not reply.get('ok'):
            error = reply.get('error')
            if not isinstance(error, str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,39}', error):
                error = 'device-error'
            if isinstance(reply.get('message'), str):   # the caller's own spelling of its files, never the host path (J6)
                reply['message'] = reply['message'].replace(str(VERBS.workspace(root)), 'out').replace(str(root), 'files')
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
        if name == 'report':
            reply.pop('summary', None)   # its bundle line is the host path of the caller's area (J6; SEC-2780 F2)
        return project(reply) | kept

    def _typed_call(self, path: str, spec: dict[str, Any], args: dict[str, Any], seq: int, started: float) -> dict[str, Any]:
        """Dispatch only catalogued methods. The caller cannot choose a CLI route."""
        if spec.get('route'):
            VERBS.checked_route(spec['route'], self.token_policy, self.device)   # the scope first: a refusal is not a bad argument
            options = CODE.route_args(spec, args)
            if path == 'state.push' and not AUTH.APPNAME.fullmatch(args['app']):
                raise ValueError('push needs an added app name or bundle ID')
            if path == 'test.flow':
                if Path(args['file']).is_absolute() or not args['file'].endswith(('.yaml', '.yml')):
                    raise ValueError('flow takes a staged Maestro YAML file')
                if os.environ.get(AUTH.PIPE_ENV):
                    source = VERBS.artifact_path(artifact_root(self.token_policy, state_dir()), args['file'])
                    if why := AUTH.piped_flow_refusal(VERBS.read_plan(source).decode('utf-8')):
                        raise ValueError(why)
                options['flags'].setdefault('output', f'out/{self.run_id}-{seq}')
            if path == 'fork' and options['flags'].setdefault('ends', 'run') == 'run':   # the core downs it when this run ends
                options['flags']['for-run'] = self.run_id
            return self._generic_call({'name': spec['route'], 'args': options}, seq, started)
        custom = spec['custom']
        if custom == 'artifacts':
            return self._artifact_call({**args, 'action': 'read' if 'id' in args else 'list'})
        if custom == 'machine':   # what it carries is on the agent's machine: its front runs the MCP tool, never this script
            return self._reject(path, seq, started, f'd.{path} runs on your machine, not in a script: call the MCP tool {spec["tool"]} '
                                f'(search("{spec["tool"]}") shows its options)', error='unsupported', terminal=False)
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

    def _wait_for(self, args: dict[str, Any], seq: int, started: float) -> dict[str, Any] | None:
        """d.wait({for}): a for naming no condition is refused (code unsupported); timeout is wall seconds as in the CLI, by default its
        300 s cut to what the run and one call have left, and a longer one is refused at once (code timeout): the script catches both."""
        try:
            wait_for_words(args['for'])
        except WaitForError as error:
            return self._reject('wait', seq, started, str(error), error='unsupported', terminal=False)
        left = max(0.0, min(MAX_CALL_S, (self.deadline or math.inf) - time.monotonic()) - WAIT_FOR_SPARE_S)   # one inner call's wall budget
        args.setdefault('timeout', math.floor(min(WAIT_FOR_S, left) * 10) / 10)
        if isinstance(args['timeout'], (int, float)) and args['timeout'] > left:
            return self._reject('wait', seq, started, f'd.wait({{for}}) with timeout {args["timeout"]:g} s would outlast the run\'s '
                                f'{timeout_advice(self.timeout)} or a call\'s {MAX_CALL_S} s; at most {left:.0f} s', error='timeout', terminal=False)
        return None

    def _typed_direct(self, spec: dict[str, Any], args: dict[str, Any]) -> tuple[str, dict[str, Any], int, dict[str, Any]] | None:
        """Adapt typed arguments to the existing bounded device handlers."""
        if spec.get('direct') == 'swipe':
            flags = VERBS.condition_flags(args.pop('expect', {}), prefix='expect-')
            return 'swipe', VERBS.rename(args, {'holdMs': 'hold_ms'}), 1, flags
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
            return 'key', VERBS.rename(args, {'holdMs': 'hold_ms'}), 1, flags
        if custom == 'type':
            flags = VERBS.condition_flags(args.pop('expect', {}), prefix='expect-')
            if type(args.get('submit')) is bool and args.pop('submit'):
                args['submit'] = 'return'
            return 'type', args, 1, flags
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
            if not {'label', 'text'}.intersection(target) and {'contains', 'index', 'wait', 'scroll'}.intersection(args):
                raise ValueError('contains, index, wait and scroll require a label, ID or visible text')
            return 'tap', {**target, **args}, count, flags
        return None

    @property
    def device(self) -> str | None:
        """the device the current call acts on: the one the script named with d.on(NAME), else the run's"""
        return getattr(self._local, 'device', None) or self._device

    @device.setter
    def device(self, name: str | None) -> None:
        self._device = name

    def _bound(self, req: object) -> tuple[object, str | None, dict[str, Any] | None]:
        """a typed call made through d.on(NAME) carries its device: take it off the envelope; that name alone is checked"""
        if not (isinstance(req, dict) and req.get('op') == 'device' and isinstance(req.get('args'), dict)
                and 'device' in req['args']):
            return req, None, None
        args = dict(req['args'])
        name = args.pop('device')
        import frostline_names as NAMES
        if not isinstance(name, str) or not name or NAMES.device_name_error(name, allow_auto=False) is not None:
            return req, None, {'ok': False, 'error': 'usage', 'message': 'd.on takes a device name: ' + (
                (NAMES.device_name_error(name, allow_auto=False) or 'not empty') if isinstance(name, str) else 'a string')}
        return {**req, 'args': args}, None if name == self._device else name, None

    @staticmethod
    def _log_cursor(req: object) -> tuple[object, str | None]:   # a d.when("log") handler's logs read names its cursor (events-N)
        if isinstance(req, dict) and req.get('op') == 'device' and isinstance(a := req.get('args'), dict) and a.get('path') == 'logs' and re.fullmatch(r'events-[1-9][0-9]{0,5}', str(a.get('cursor'))):
            return {**req, 'args': {k: v for k, v in a.items() if k != 'cursor'}}, a['cursor']
        return req, None

    def handle(self, req: object) -> dict[str, Any]:
        """One guest envelope -> one reply, stamped with the run's elapsed time (the sandbox has no clock of its own). The one
        clock: time.monotonic, in app time (SKILL.md: durations are app time) so a --time-scale N device reads 1/N of the wall,
        rounded here and nowhere else, and never moving backwards."""
        t0 = time.monotonic()
        before = self.time_scale
        req, bound, refused = self._bound(req)
        req, self._local.cursor = self._log_cursor(req)
        self._local.device = bound
        try:
            reply = refused if refused is not None else self._handle(req)
        finally:
            self._local.device = self._local.cursor = None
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

    def _group_names(self, given: object) -> list[str]:
        """a group's device names in its order; null is the run's device (the prelude resolves d.all() to the session's devices up)"""
        if not isinstance(given, list) or not 1 <= len(given) <= GROUP_MAX:
            raise ValueError(f'd.all takes 1 to {GROUP_MAX} devices')
        import frostline_names as NAMES
        names: list[str] = []
        for name in given:
            name = self._device if name is None else name
            if not isinstance(name, str) or name != self._device and NAMES.device_name_error(name, allow_auto=False) is not None:
                raise ValueError('d.all takes devices or device names: letters, digits and hyphens, at most 16 characters')
            if name in names:
                raise ValueError(f'd.all names {name} twice')
            names.append(name)
        return names

    def _lock_member(self, name: str) -> dict[str, Any] | None:
        """take NAME's device run lock for the rest of the run, so no other run drives a member while this one does (the run's own
        device holds its lock already) -> None, or the member's answer. Custody answers first (REVIEW-2023 M1): a device of another
        agent session is refused before its lock is touched, so no session holds up another's runs or learns when they run; a member
        another run holds is `busy`, in words that say nothing about that run."""
        with self._lock:
            if name == self._device or name in self._member_locks:
                return None
        refused = self.exec_cli(['--json', '--device', name, 'status'], self.run_id, max_seconds=CUSTODY_PROBE_S)
        if isinstance(refused, dict) and refused.get('error') == 'permission':
            return {'ok': False, **{k: refused[k] for k in ('error', 'message', 'refused_by', 'next') if k in refused}}
        with self._lock:
            if name in self._member_locks:
                return None
            if self.closed:
                return {'ok': False, 'error': 'run-stopped', 'message': 'the run is over'}
            lock_path = state_dir() / f'run-dev-{device_key(name)}.lock'
            fd = _try_flock(lock_path)
            if fd is None:
                holder = read_holder(lock_path.with_suffix('.json'))
                if holder and holder.get('session', '') == SESSION.run_session():
                    return busy_result(name, ('device', holder),
                                       lambda error, message, **details: {'ok': False, 'error': error, 'message': message, **details})
                return {'ok': False, 'error': 'busy', 'device': name, 'message': f'device {name} is busy: another run holds it'}
            self._member_locks[name] = hold_device(fd, lock_path.with_suffix('.json'), self.run_id)
        return None

    def _unlock_member(self, name: str) -> None:
        """let NAME's lock go: its call was refused (it drove nothing), or the run is over and its last call ended (M1, M3)"""
        with self._lock:
            locks = None if self._member_calls.get(name) else self._member_locks.pop(name, None)
        if locks is not None:
            locks.release()

    def _group_slot(self) -> int | None:
        """one of the account's GROUP_SLOTS member-call slots (a lock file each, for every run), until the deadline -> its fd, or None"""
        while True:
            for k in range(GROUP_SLOTS):
                if (fd := _try_flock(state_dir() / f'group-slot-{k}.lock')) is not None:
                    return fd
            if self.closed or self.deadline is not None and time.monotonic() >= self.deadline:
                return None
            time.sleep(0.05)

    def _group_call(self, path: str, options: dict[str, Any], names: list[str]) -> dict[str, Any]:
        """d.all(DEVICES).PATH(OPTIONS): the typed call on every member, at most GROUP_SLOTS of the account's at once, each a call
        of its own through _handle (charged, recorded, checked against custody). A member's failure is its own slot's and never
        fails the group; one that leaves a member unverified stops that member alone (_record), and the run's own device keeps the
        run's rule."""
        def member(name: str) -> dict[str, Any]:
            outside, slot = None, None
            try:   # the pin first, as for d.on(NAME): a member outside it gets no custody probe, lock or slot (SEC-2018c S2)
                if self.scoped and self.token_policy is not None:
                    AUTH.device_for(self.token_policy, name)
            except AUTH.Refused as refused:
                outside = refused
            if outside is None:
                if (busy := self._lock_member(name)) is not None:
                    return busy
                if (slot := self._group_slot()) is None:
                    return {'ok': False, 'error': 'busy', 'device': name, 'message': "the account's group calls stayed busy until the run's deadline"}
            with self._lock:
                self._member_calls[name] = self._member_calls.get(name, 0) + 1
            self._local.device = self._local.member = None if name == self._device else name
            self._local.outside = outside
            try:
                reply = self._handle({'op': 'device', 'args': {'path': path, 'options': json.loads(json.dumps(options))}})
            finally:
                self._local.device = self._local.member = self._local.outside = None
                if slot is not None:
                    os.close(slot)
                with self._lock:
                    self._member_calls[name] -= 1
                    over = self.closed
            if name != self._device and (over or reply.get('error') in (*CUSTODY_ERRORS, 'usage')):
                self._unlock_member(name)
            self.clean_next(reply)
            return reply
        with concurrent.futures.ThreadPoolExecutor(min(GROUP_SLOTS, len(names)), thread_name_prefix='group') as pool:
            rows = [{'device': name, **{k: v for k, v in reply.items() if k != 'device'}}
                    for name, reply in zip(names, pool.map(member, names), strict=True)]
        failed = [row['device'] for row in rows if not row.get('ok')]
        return {'ok': not failed, 'failed': failed, 'devices': rows}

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
            closing_take = self.active_take is not None and req == {'op': 'record', 'args': {'action': 'stop'}}
            if self.first_failure and not closing_take:
                self.after_failure += 1
                if self.after_failure > MAX_AFTER_FAILURE:
                    self.hangup = True
                return self._stopped()
            if (stop := self._member_stops.get(self.device)) and not closing_take:
                return {'ok': False, 'error': 'run-stopped', 'stopped': True, 'cause': stop.get('error'),
                        'message': f'this device stopped at call {stop.get("id")} ({stop.get("error")}): a failure that leaves a member '
                                   'unverified stops it; the other devices go on'}
            if self.calls >= self.max_calls:
                self.limit_hit = True
                limit = {'ok': False, 'error': 'call-limit', 'message': 'exceeded %d inner calls in one run; split the script into runs' % self.max_calls, 'limit': {'name': 'run-calls', 'scope': 'run', 'value': self.max_calls, 'used': self.calls}}
                verb = (req.get('op') if isinstance(req, dict) else None)
                self._record(self.calls + 1, {'call': {'verb': str(verb)[:40], 'target': '', 'ms': 0, 'settled': None, 'ok': False},
                                              'error': 'call-limit', 'message': limit['message']}, True)
                return limit   # the next call is answered run-stopped, and counts toward the hangup
            self.calls += 1
            seq = self.calls
        t0 = time.monotonic()
        op = req.get('op') if isinstance(req, dict) else None
        typed_path = None
        repeat, expect_flags, option_flags = 1, {}, {}
        try:
            if not isinstance(req, dict) or req.keys() - {'op', 'args'}:
                raise MalformedCall('expected an operation and typed arguments')
            args = req.get('args') if 'args' in req else {}
            if outside := getattr(self._local, 'outside', None):
                raise outside   # a d.all member outside the pin, charged and recorded as any refused call
            if self.deadline is not None and t0 >= self.deadline:
                late = f'the run reached its {timeout_advice(self.timeout)} before this call'
                with self._lock:
                    self._record(seq, {'call': {'verb': str(op)[:40], 'target': '', 'ms': 0, 'settled': None, 'ok': False},
                                       'error': 'timeout', 'message': late}, True)
                return {'ok': False, 'error': 'timeout', 'message': late}
            if op == 'search':
                return {'ok': True, **catalog_search(args, lambda: device_names(self.token_policy, self.exec_cli, self.run_id))}
            if op == 'group':
                if not isinstance(args, dict) or set(args) != {'path', 'options', 'devices'}:
                    raise MalformedCall('expected a typed method, its options and the devices of a group')
                spec = CODE.methods().get(args['path']) if isinstance(args['path'], str) else None
                if spec is None or not spec.get('fanout'):
                    raise MalformedCall('operation is not allowed on a group')
                typed_path = args['path']
                if (bad := CODE.mismatch(args['options'], spec['args'])) is not None:
                    key = VERBS.shown_key(bad) if bad else 'options'
                    raise TypedArgsError(typed_path, f'refused {key}', [key])
                return self._group_call(typed_path, args['options'], self._group_names(args['devices']))   # 1 call + 1 per member
            if op == 'each':   # fl.each: the Go front fans out (`frostline _each`: one `frostline run` per device, as this caller)
                if self.token_policy is not None or os.environ.get('FROSTLINE_EACH_CHILD') or not isinstance(args, dict):
                    raise ValueError('fl.each runs from a script of your own session: not inside fl.each or a run on several devices, and not under a token')
                if not set(args) <= {'devices', 'source', 'args', 'timeout'}:   # the budgets below are the broker's alone (REVIEW-2110 F1)
                    raise ValueError('fl.each takes devices, fn and {args, timeout}')
                names = self._group_names(args.get('devices'))
                lent, nonce = [n for n in names if n == self._device or n in self._member_locks], secrets.token_hex(10)
                request = {'devices': names, 'source': args.get('source'), 'args': args.get('args'), 'timeout': args.get('timeout'), 'lent': lent,
                           'nonce': nonce, 'timeout_s': (self.deadline or 0.0) - time.monotonic(), 'calls_each': (self.max_calls - self.calls) // len(names)}
                try:
                    for name in lent:   # the device locks this run holds go to that device's child (acquire_run_locks)
                        write_record(state_dir() / ('run-dev-%s.lend' % device_key(name)), {'run_id': nonce, 'pid': os.getpid(), 'started': time.time()})
                    with self._lock:   # its own process group: teardown kills `_each` and the child runs' launchers (REVIEW-2110 F2)
                        if self.closed:
                            raise ValueError('the run is over')
                        proc = self._each_proc = subprocess.Popen([str(SEARCH_FRONT), '_each'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                                  stderr=subprocess.DEVNULL, start_new_session=True)
                    try:
                        out = proc.communicate(json.dumps(request).encode(), timeout=request['timeout_s'] + 60)[0]
                    finally:
                        self._stop_each()
                    reply = json.loads(out.decode(errors='replace').strip().splitlines()[-1])
                except (subprocess.SubprocessError, IndexError) as error:
                    raise ValueError('fl.each ended without its rows (%s)' % type(error).__name__) from error
                finally:
                    for name in lent:
                        (state_dir() / ('run-dev-%s.lend' % device_key(name))).unlink(missing_ok=True)
                with self._lock:
                    self.calls += int(reply.pop('calls', 0) or 0)
                for image in reply.pop('images', None) or []:
                    self._capture_image(image.get('data'), 'fl.each on %s' % image.get('device'), NATIVE_IMAGE_BYTES)   # its run already fitted it
                return reply
            if op == 'device':
                if not isinstance(args, dict) or set(args) != {'path', 'options'}:
                    raise MalformedCall('expected a typed device method and its options')
                path = args['path'] if isinstance(args['path'], str) else None
                spec = CODE.methods().get(path or '')
                if path is None or spec is None or path in ('record', 'on', 'when'):   # all three run in the prelude
                    raise MalformedCall('operation is not allowed by the run broker')
                typed_path = path   # only a validated method makes its refusals the script's to catch
                args = args['options']
                if typed_path == 'gesture' and isinstance(args, dict) and isinstance(args.get('plan'), str):
                    raise TypedArgsError(typed_path, 'refused plan: pass the object itself, not JSON.stringify(...); a staged file is planFile')
                if typed_path == 'wait' and isinstance(args, dict) and 'for' in args and (refused := self._wait_for(args, seq, t0)):
                    return refused
                if (bad := CODE.mismatch(args, spec['args'])) is not None:
                    key, why = VERBS.shown_key(bad) if bad else 'options', spec.get('cli_only_flags', {}).get('--' + VERBS.flag_name(bad or '-'))
                    raise TypedArgsError(typed_path, f'refused {key}' + (f' (CLI only: {why})' if why else ''), [key])
                if typed_path == 'wait' and 'ms' in args and 'still' not in args:
                    return self._pause(typed_path, args, seq, t0)   # d.wait({ms}): the broker's own pause, no device call
                direct = self._typed_direct(spec, args) if ('direct' in spec or 'custom' in spec) else None
                if direct is None:
                    return self._typed_call(typed_path, spec, args, seq, t0)
                op, args, repeat, expect_flags = direct
                args, option_flags = direct_options(spec, op, args)
                if op == 'net_probe' and 'contains' in option_flags and not self._contains_room():
                    return self._reject(op, seq, t0, f'a run may make at most {MAX_CONTAINS_PROBES} net probe calls with contains; start another run', error='budget', terminal=False)
            if op == 'artifacts':
                return self._artifact_call(args)
            if op == 'record':
                return self._record_call(args, seq, t0)
            argv, target, kind = self._translate(op, args)
            if option_flags:   # the catalog's options past the hand translation, checked as the op's route checks them
                route = VERBS.routes()[str(op).replace('_', '-')]
                opts, tail = VERBS._flag_argv(str(op), route, option_flags, artifact_root(self.token_policy, state_dir()), self.token_policy)
                argv = [*argv[:len(route['cli'])], *opts, *argv[len(route['cli']):], *tail]
            if op in ('tap', 'type', 'swipe', 'key') and args.get('settle'):
                argv = [argv[0], '--settle', *argv[1:]]   # a call answers at its first effect and the device's next call waits; settle: true waits in the call
            if repeat == 2 and op == 'tap' and ('ref' in args or 'x' in args):
                argv, repeat = [*argv, '--count', '2'], 1
            action_argv = _with_expect(argv, expect_flags)
            if self.token_policy is not None and (why := VERBS.pinned_refusal(self.token_policy, action_argv)):
                raise AUTH.Refused(403, 'scope', why)   # serve's pinned rule, on every door's words (SEC-2787)
            if self.scoped and self.token_policy is not None:
                AUTH.authorize_code_call(self.token_policy, self.device, action_argv)
        except MalformedCall as error:
            return self._reject(op, seq, t0, str(error)[:200], terminal=True)
        except (ART.ArtifactError, REGION.RegionError) as error:
            return self._reject(op, seq, t0, str(error), error=error.code, terminal=False)
        except AUTH.Refused as error:
            code = 'scope' if error.error == 'device' else error.error
            safe = error.message if error.error == 'scope' else 'operation refused (%s)' % code
            return self._reject(op, seq, t0, safe, error=code, terminal=False,
                                extra={'next': error.next} if error.next and code == 'scope' else None)
        except VERBS.VerbArgsError:
            accepted = call_declaration(typed_path)
            message = f'd.{typed_path} refused its options. Accepted: {accepted}' if accepted else 'operation refused its options'
            return self._reject(typed_path or op, seq, t0, message, terminal=False,
                                extra={'accepted': accepted} if accepted else None)
        except TypedArgsError as error:
            if typed_path and error.op != typed_path:
                error = TypedArgsError(typed_path, 'refused its options')
            return self._reject(typed_path or op, seq, t0, str(error), error=error.kind, terminal=typed_path is None and op != 'record', extra=error.record())
        except (OSError, ValueError, OverflowError, TypeError, RecursionError) as e:
            if typed_path or op in ('artifacts', 'screenshot', 'record', 'search', 'each'):
                accepted = call_declaration(typed_path or op)
                why = str(e)[:200] if isinstance(e, ValueError) and str(e) else 'the arguments were refused'
                return self._reject(op, seq, t0, why + (f'. Accepted: {accepted}' if accepted else ''),
                                    terminal=False, extra={'accepted': accepted} if accepted else None)
            accepted = call_declaration(op) if isinstance(op, str) else None
            return self._reject(op, seq, t0, (str(e)[:200] or 'invalid request') + (f'. Accepted: {accepted}' if accepted else ''),
                                terminal=True, extra={'accepted': accepted} if accepted else None)

        max_seconds = args.get('timeout') if op == 'net_probe' else None
        if op == 'wait' and 'for' in args:
            max_seconds = float(args['timeout']) + WAIT_FOR_SPARE_S   # the verb answers its own timeout first
        if kind == 'look':
            if self.capture_images and (args.get('image') or args.get('zoom') is not None or args.get('diff')) and not self._image_room():
                return self._reject(op, seq, t0, 'execute may attach at most three images', error='image-budget')
            if self.capture_images or args.get('diff'):
                argv.append('--remember-frame')
            if args.get('image') and self.capture_images:
                argv.append('--inline-png')
            if args.get('scale') is not None and (self.capture_images or not args.get('image')):   # the core refuses native with no picture
                argv.append(f"--scale={args['scale']}")
        res: dict[str, Any] = {}
        for index in range(repeat):
            final = index == repeat - 1
            res = self._run_cli(_with_expect(argv, expect_flags) if final else argv, max_seconds=max_seconds)
            if not isinstance(res, dict) or not res.get('ok') or result_size(res) > MAX_CALL_REPLY_BYTES:
                break
        if expect_flags and isinstance(res, dict):
            self._expect_timeout(res.get('expect'), expect_flags.get('expect-timeout'))
        from_verb = isinstance(res, dict) and 'cmd' in res and result_size(res) <= MAX_CALL_REPLY_BYTES
        verb_ok = from_verb and bool(res.get('ok'))
        dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
        if not isinstance(res, dict):
            res = {'ok': False, 'error': 'protocol-error', 'message': 'inner call returned no result object'}
        elif result_size(res) > (limit := MAX_CALL_REPLY_BYTES if kind == 'look' else min(MAX_CALL_REPLY_BYTES, MAX_REPLY_BYTES)):   # only a look's pictures are stripped below
            res = {'ok': False, 'error': 'budget', 'message': 'inner call reply exceeds %d bytes' % limit}
        if res.get('ok') and op == 'autopsy':
            if res.get('redacted') is not True:
                res = {'ok': False, 'error': 'protocol-error', 'message': 'autopsy reply is missing its redaction marker'}
            elif result_size(res) > AUTOPSY_BYTES:
                res = {'ok': False, 'error': 'budget', 'message': 'autopsy reply exceeds its byte limit'}
        if res.get('ok') and kind == 'logs':
            res = self._logs_reply(res, target, args.get('tail', RUN_LOG_LINES))
        if res.get('ok') and kind == 'device':
            if self.scoped and op == 'device_list' and isinstance(res.get('devices'), list):
                res['devices'] = [row for row in res['devices'] if isinstance(row, dict) and row.get('device') == self.device]
            res = device_reply(op, res)
        if verb_ok and not res.get('ok'):
            from_verb = False   # the verb succeeded and the broker's own check failed it: not a verb's typed failure
        if not res.get('ok') and op in PRIVATE_FAILURE_OPS:
            raw = res
            error = res.get('error')
            if not isinstance(error, str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,39}', error):
                error = 'device-error'
            running, apps = res.get('running_app'), res.get('apps')
            schemes = res.get('url_schemes') if op == 'device_open_url' else None
            details = teardown_reply(res) if op == 'down' else {}
            custody: dict[str, Any] = {'refused_by': 'custody'} | {k: v for k, v in res.items() if k in ('message', 'next') and isinstance(v, str) and 0 < len(v) <= 400 and v.isprintable()}   # the core's own words (service/custody.go), which name no host path: shown as said
            res = {'ok': False, 'error': error, 'message': '%s failed (%s)' % (op, error), **details, **(custody if error == 'permission' and res.get('refused_by') == 'custody' else {})}
            if op == 'up' and error == 'busy' and isinstance(running, str) and re.fullmatch(r'[\w .()@+&-]{1,128}', running):
                res.update(running_app=running, message=f'{running} is already running on this device.')
            elif op == 'up' and error == 'busy':   # dogfood 12-14: who holds the box and what frees it (every holder is the caller's own)
                res.update({k: v for k, v in raw.items() if k in ('message', 'next') and isinstance(v, str) and 0 < len(v) <= 400 and v.isprintable() and '/' not in v})
            if op == 'up' and error == 'not-found' and isinstance(apps, list):   # name the app asked for and the added ones
                name, known = str(args.get('app'))[:64], ', '.join(x for x in apps[:20] if isinstance(x, str) and re.fullmatch(r'[\w .()@+&-]{1,64}(/[\w .()@+&-]{1,64})?', x))   # a member's app is OWNER/NAME
                res.update(message=f'no app called {name!r} is added. Added: {known or "none"}', next=f'frostline app add APP.app --name {name}   (a build adds the app you develop)')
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
        if kind == 'action' and settled is False and 'effect' not in res:
            settled = None   # the settle goes on in the background: its effect is the next call's previous_input, not an unsettled screen
        trace_target = target
        entry = {'verb': op, 'target': trace_target, 'ms': dt_ms, 'settled': settled, 'ok': ok}
        self.trace.append(entry)
        if self.journal:
            jrow = {'ts': time.time(), 'kind': 'run_call', 'run_id': self.run_id, 'seq': seq,
                    'device': self.device, 'verb': op, 'target': trace_target, 'ms': dt_ms, 'settled': settled, 'ok': ok}
            if not ok and res.get('error'):
                jrow['error'] = res['error']
            append_journal(jrow)

        dropped = ('png_b64', 'path') if kind == 'look' and not args.get('image') else ('png_b64',)
        res = {k: v for k, v in res.items() if k not in dropped}

        if kind == 'rows' and ok:
            res.pop('labels', None)   # d.rows is the refs; the same entries without refs are not paid for twice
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
    return frozenset(flag for route in CODE.routes().values() for flag in route.get('admin_flags', {}))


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
    punctuation? A longer option that merely starts with the same letters (`--from-limit` vs `--from`) is its own name."""
    return any(re.search(r'(?<![\w-])' + re.escape(flag) + r'(?![\w-])', text) for flag in admin_only_flags())


# THE classification of a failed call, used by every path that fails one (Broker._reject and the inline failure record):
# - ends the run: the device state is unknown (a reply the transport lost, or one the broker itself had to fail, which carry no
#   `cmd`: timeout, cli, budget, protocol-error), the tool or device broke, a teardown left resources, or the run hit its limit;
# - everything else (not found, expectation unmet, busy, no effect, a refusal, a verb's own timeout, bad arguments, the image
#   budget) is the script's to catch.
DEVICE_BROKEN_ERRORS = ('internal', 'tool-failed', 'device-failed', 'cleanup-failed')
RUN_ENDING_ERRORS = ('call-limit', 'run-stopped')
CUSTODY_ERRORS = ('permission', 'scope')   # the core refused the caller this device (custody) or the token its verb
CUSTODY_PROBE_S = 15.0                     # a group member's custody check (a status read) before its run lock is taken


def ends_run(op: object, res: dict[str, Any], from_verb: bool) -> bool:
    """Does this failed reply end the run? FROM_VERB: the reply is the verb's own (it carries `cmd`), not the broker's."""
    error = res.get('error')
    if error in RUN_ENDING_ERRORS or (error in AMBIGUOUS_ERRORS and not from_verb):
        return True
    return error in DEVICE_BROKEN_ERRORS or (op == 'down' and 'teardown' in res)


def written_stamp(path: Path) -> object:
    """what a call's write changes at PATH: its own stat and, for a folder, each entry's (a capture rewrites files in place)"""
    try:
        found = path.lstat()
        entries = sorted((e.name, e.stat(follow_symlinks=False).st_mtime_ns, e.stat(follow_symlinks=False).st_size)
                         for e in os.scandir(path)) if stat.S_ISDIR(found.st_mode) else []
    except OSError:
        return None
    return found.st_ino, found.st_mtime_ns, found.st_size, entries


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


def direct_options(spec: dict[str, Any], op: str, args: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """split a direct method's arguments: those its hand translation takes, and {flag: value} of its other catalog options"""
    named = {key: flag for key, flag in spec.get('options', {}).items() if isinstance(flag, str) and key in args and key not in ARG_KEYS.get(op, '').split()}
    return {key: value for key, value in args.items() if key not in named}, CODE.route_args({'options': named}, args)['flags']


def _with_expect(argv: list[str], flags: dict[str, Any]) -> list[str]:
    if not flags:
        return argv
    opts, kinds = [], AUTH.EXPECT_OPTS.get(argv[0], {})
    for key, value in flags.items():
        if '--' + key not in kinds:
            taken = ', '.join(flag[9:] for flag in kinds if flag.startswith('--expect-'))
            raise ValueError(f'{argv[0]} takes expect {{{taken}}}; for {key[7:]} call d.expect({{{key[7:]}}}) after it')
        VERBS.append_flag('--' + key, kinds['--' + key], value, Path('.'), opts)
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


def device_names(token_policy: dict[str, Any] | None, exec_cli: Callable[..., Any], run_id: str) -> list[str] | None:
    """the one list of the names d.on is checked against and search() shows: a scoped token's pin, which is all its
    d.device.list() answers, else the live devices the core lists the caller (T6). None holds a name to nothing."""
    if token_policy is not None and not AUTH.is_admin(token_policy):
        return list(token_policy.get('devices') or []) or None
    try:
        listed = exec_cli(['device', 'list'], run_id)
        if not listed.get('ok'):
            return None
        return [row['device'] for row in listed['devices'] if isinstance(row.get('device'), str) and not row.get('internal')]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
        return None


def catalog_search(args: object, names: Callable[[], list[str] | None] = lambda: None) -> dict[str, Any]:
    """search() in a script: the Go front answers it with the ranking the MCP search tool uses (go/codemode). An answer
    whose signatures take a DeviceName is asked again with the run's NAMES."""
    def ask(*words: str) -> dict[str, Any]:
        try:
            reply = json.loads(subprocess.run([str(SEARCH_FRONT), '_search', *words], capture_output=True, timeout=20).stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise ValueError('search is unavailable: the frostline front did not answer') from None
        if 'error' in reply:
            raise ValueError(str(reply['error']))
        return reply

    reply = ask(json.dumps(args))
    if any(isinstance(item, dict) and 'DeviceName' in str(item.get('signature')) for item in reply.get('items') or ()):
        if (listed := names()) is not None:
            return ask(json.dumps(args), json.dumps(listed))
    return reply


# ------------------------------------------------------------------------------------------------ guest harness

def type_check(script: str, lang: str, device: str | None, exec_cli: Callable[..., Any], run_id: str,
               token_policy: dict[str, Any] | None = None) -> dict[str, Any]:
    """the front's check of the whole script before its first call (go/codemode/typecheck): {'refused': the failed run's
    fields} or {'reply': what the run's reply gains}. A check that cannot be made never blocks the run."""
    request = {'script': script, 'lang': lang, 'device': device or ''}
    try:
        if re.search(r'\bon\s*\(|\bd\s*\??\.\s*all\s*\(', script) and (names := device_names(token_policy, exec_cli, run_id)) is not None:
            request['devices'] = names
        done = subprocess.run([str(SEARCH_FRONT), '_typecheck'], input=json.dumps(request).encode(), capture_output=True, timeout=15)
        return dict(json.loads(done.stdout))
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError) as error:
        return {'reply': {'typecheck': 'unavailable', 'typecheck_reason': 'the broker could not ask: ' + type(error).__name__}}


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


def _removed_table(section: str) -> dict:
    """one table of removed_verbs.json (code_mode or fl): an old name and what does its job now, or null"""
    try:
        return dict(json.loads(Path(__file__).with_name('removed_verbs.json').read_text(encoding='utf-8')).get(section) or {})
    except (OSError, ValueError):
        return {}


def goru_prelude(started_ms: float | None = None):
    """the JavaScript the worker runs before the script: prelude.js, which the Go surface renders too"""
    values = {'DECLARATIONS': json.dumps({entry['path'][2:]: entry['signature'] for entry in CODE.entries()}),
              'NAMESPACES': json.dumps(list(CODE.surface()['namespaces'])),
              'MACHINE': json.dumps({path: method['tool'] for path, method in CODE.methods().items() if method.get('tool')}),
              'FANOUT': json.dumps([path for path, method in CODE.methods().items() if method.get('fanout')]),
              'MEANT': json.dumps(CODE.surface()['guesses']),
              'RENAMED': json.dumps(_removed_table('code_mode'), sort_keys=True, separators=(',', ':')),
              'FLRENAMED': json.dumps(_removed_table('fl'), sort_keys=True, separators=(',', ':')),
              'ORIGIN_MS': '%d' % int(started_ms if started_ms is not None else time.time() * 1000),
              'REDUCERS': Path(__file__).with_name('fl.js').read_text(encoding='utf-8').strip()}
    template = Path(__file__).with_name('prelude.js').read_text(encoding='utf-8')
    return re.sub(r'\{\{([A-Z_]+)\}\}', lambda slot: values[slot[1]], template)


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
    for key, keep in (('warnings', 0), ('diagnostics', 1)):   # the type check's findings give way to the script's output
        while len(result.get(key) or ()) > keep and result_size(result) > cap:
            result[key] = result[key][:-1]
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
        info = json.loads(Path(info_path).read_bytes()[:1024])   # the run's own small record, in its own folder
        os.kill(int(info['pid']), 0)
        return {'run_id': str(info['run_id'])[:20], 'started': float(info['started']), 'session': str(info.get('session', ''))[:14], 'pid': int(info['pid'])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


class RunLocks:
    """The locks of one run: the device lock (one run per member and device) and one of the member's run slots (a ceiling
    equal to the devices the member has up). Release is idempotent and safe from another thread."""

    def __init__(self, fds, info_path, run_id):
        self.fds, self.info_path, self.run_id = fds, info_path, run_id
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


def write_record(path: Path, record: dict[str, Any]) -> None:
    """a small JSON record in the run's own folder, written whole: never through a link, mode 0600, replaced in one step"""
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    with os.fdopen(os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), 'w') as f:
        json.dump(record, f)
    os.replace(tmp, path)


def hold_device(device_fd, info_path, run_id, slot_fd=None):
    """RunLocks over a device lock just taken (and the run's member slot), with the holder record other runs' busy answers read"""
    try:
        if device_fd is not None:   # a lent lock (fl.each) stays its holder's record
            write_record(info_path, {'run_id': run_id, 'pid': os.getpid(), 'started': time.time(), 'session': SESSION.run_session()})
    except OSError:
        pass
    return RunLocks([fd for fd in (slot_fd, device_fd) if fd is not None], info_path, run_id)


def acquire_run_locks(device, devices_up, run_id, wait_s=0.0, lent: str | None = None):
    """(RunLocks, None) once this device is free and the member is under its ceiling; (None, (why, holder)) when it is not,
    after waiting up to WAIT_S seconds for it. why is 'device' (holder: who runs there) or 'ceiling' (slots: the limit).
    LENT: the nonce under which the run holding this device's lock lends it to this one (fl.each): then only a slot is taken; the
    lend record must name the process the holder record names (REVIEW-2110 F3)."""
    base = state_dir()
    key = device_key(device)
    lock_path, info_path = base / ('run-dev-%s.lock' % key), base / ('run-dev-%s.json' % key)
    deadline = time.monotonic() + max(0.0, wait_s)
    count = None
    while True:
        device_fd = _try_flock(lock_path)
        lend, holder = (read_holder(lock_path.with_suffix('.lend')), read_holder(info_path)) if lent and device_fd is None else (None, None)
        if device_fd is not None or lend and holder and lend['run_id'] == lent and lend['pid'] == holder['pid']:   # lent by the lock's holder
            slots, k = 1 if count is None else count, 0
            while k < slots:
                slot_fd = _try_flock(base / ('run-slot-%d.lock' % k))
                if slot_fd is None and k == 0 and count is None:   # the first slot is taken: only now is the device count needed
                    try:
                        count = max(1, int(devices_up() if callable(devices_up) else devices_up or 1))
                    except (TypeError, ValueError, OSError):
                        count = 1
                    count = slots = count + 1   # one more than DEVICES_UP: a team member's device slots + 1
                k += 1
                if slot_fd is not None:
                    return hold_device(device_fd, info_path, run_id, slot_fd), None
            if device_fd is not None:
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
        return failure('busy', 'run limit: %d concurrent runs (your device slots on a team box, else your devices up, plus one); wait for one' % detail, limit={'name': 'runs', 'scope': 'account', 'value': detail, 'used': detail}, next='retry when one of your runs ends', **{'raise': 'start another device: each adds one run'})
    if detail is None:
        return failure('busy', 'device busy: another script is starting here', device=device)
    since, mine = time.strftime('%H:%M:%SZ', time.gmtime(detail['started'])), detail.get('session', '') == SESSION.run_session()
    return failure('busy', 'device busy: %s since %s' % ('script %s running' % detail['run_id'] if mine else 'another agent session runs a script here', since),
                   device=device, running={**({'run_id': detail['run_id']} if mine else {}), 'since': since, 'elapsed_s': max(0, int(time.time() - detail['started']))})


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


def run_script(script, exec_cli, *, device=None, timeout=DEFAULT_TIMEOUT_S,
               out_tokens=DEFAULT_OUT_TOKENS, max_calls=MAX_CALLS, cpu_s=RLIMIT_CPU_S,
               policy_file=RUN_POLICY_FILE, journal=True, wait=0.0, devices_up=1, on_start=None,
               lang='js', goru_bin=None, cleanup_cli=None, policy=None, capture_images=False, token_policy=None,
               devices=None):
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

    def failure(error, message, **details):
        return cap_result(dict(ok=False, cmd='run', error=error, message=message, **details), out_cap)

    # POLICY is the caller's one decision when it verified the device under it (goru review finding 4); never re-read then
    allowed, reason, _ = policy if policy is not None else policy_status(policy_file)
    if not allowed:
        return failure('disabled', reason)
    try:
        AUTH.require_identity(token_policy)   # before any lock, scope or worker (REVIEW-goru-jail finding 1)
    except AUTH.Refused as refusal:
        return failure('permission', refusal.message)
    # Verify both the launcher and the pinned worker before starting a guest.
    goru_bin = goru_bin or os.path.join(os.path.dirname(os.path.realpath(__file__)), 'frostline-goru')
    if type(cpu_s) is not int or not 1 <= cpu_s <= 600:
        return failure('usage', 'CPU seconds must be an integer from 1 to 600')
    if missing := [tool for tool in LAUNCH_TOOLS if not os.access(tool, os.X_OK)]:
        return failure('sandbox-unavailable', f'{", ".join(missing)} not found: the worker launcher needs util-linux and coreutils',
                       next='sudo apt-get install -y util-linux coreutils')
    if not os.access(goru_bin, os.X_OK):
        return failure('sandbox-unavailable', 'frostline-goru is missing or not executable')

    run_id = 'r-' + secrets.token_hex(6)
    # One run per member and device at a time (flock per device); at most `devices_up` + 1 runs of the member at once
    if (share := os.environ.pop('FROSTLINE_RUN_MAX_CALLS', '')).isdigit():   # fl.each: a child run's share of its parent's calls
        max_calls = min(max_calls, int(share))
    locks, busy = acquire_run_locks(device, devices_up, run_id, wait, os.environ.pop('FROSTLINE_RUN_LENT_LOCK', None))
    if locks is None:
        return busy_result(device, busy, failure)
    types = None
    try:   # the check, under the run slot: a script the run cap refuses starts no checker (SEC-2018 T2)
        types = type_check(script, lang, device, exec_cli, run_id, token_policy)
    finally:
        if types is None or 'refused' in types:
            locks.release()
    if refused := types.get('refused'):   # a refused script runs nothing
        if journal:
            append_journal({'ts': time.time(), 'kind': 'run', 'run_id': run_id, 'device': device, 'calls': 0, 'ok': False,
                            'error': 'type', 'typecheck': 'refused'})
        return failure(run_id=run_id, calls=0, **refused)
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
                        timeout=timeout, devices=devices)
        parent_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms < 1:
                parent_sock.close()
                return failure('timeout', f'the run used up its {timeout_advice(timeout)} during startup')
            with _verified_goru(goru_bin) as fd:
                command = worker_argv(run_id, fd, remaining_ms, cpu_s, out_cap)
                pass_fds = (fd,)
                proc = subprocess.Popen(command, stdin=child_sock, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        pass_fds=pass_fds, start_new_session=True, umask=0o077, cwd='/')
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
            err_kind, err_msg = 'call-limit', 'exceeded %d inner calls in one run; split the script into runs' % max_calls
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
        result = {
            'ok': ok,
            'cmd': 'run',
            'run_id': run_id,
            'stdout': stdout_text,
            'truncated': truncated,
            'calls': broker.calls,
            'trace': list(broker.trace),
            'wall_ms': wall_ms,
        }
        if not ok:
            result['error'] = re.sub(r'[^A-Za-z0-9_-]', '-', str(err_kind)[:40])
            result['message'] = err_msg
            if err_kind == 'script-error' and broker.uncaught and broker.uncaught['kind'] == 'usage':   # a refused call the script did not catch
                accepted = str(err_msg).partition('. Accepted: ')[2].split(' at <run>', 1)[0]
                result.update(error='usage', **({'accepted': accepted} if any(entry['signature'] == accepted for entry in CODE.entries()) else {}))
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
        result.update(types.get('reply') or {})
        result = cap_result(result, out_cap)
        if journal:
            jrow = {'ts': time.time(), 'kind': 'run', 'run_id': run_id, 'device': device,
                    'calls': broker.calls, 'wall_ms': wall_ms, 'ok': ok, 'truncated': result['truncated']}
            if err_kind:
                jrow['error'] = err_kind
            jrow.update({key: result[key] for key in ('typecheck', 'typecheck_reason') if key in result})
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
        if scoped_worker and (proc.returncode not in (0, 1) or bridge_failure):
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
                    fix='frostline doctor   (again once your runs have ended)')
    if out.get('phase') == 'systemd-user-scope':
        fix = 'sudo loginctl enable-linger %s   (gives %s a systemd user manager with delegated cgroups)' % (who, who)
    elif 'Landlock' in message:
        fix = ('boot Linux 6.7 or newer with landlock in the lsm= boot list (check: cat /sys/kernel/security/lsm)')
    elif out.get('next'):
        fix = out['next']
    elif 'frostline-goru' in message:
        fix = 'sudo ./install.sh --yes --kit KIT.tar   (reinstalls the pinned worker)'
    else:
        fix = 'frostline report --out /tmp   (attach the bundle to an issue)'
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
    if out.get('truncated'):
        lines.append('Output truncated within the run budget.')
    if not out.get('ok'):
        lines.append(display_safe('x %s: %s' % (out.get('error', 'error'), out.get('message', ''))))
        for r in (out.get('rows') or [])[:20]:
            import frostline_look as LK
            lines.append(display_safe(LK.format_row(r)))
    return '\n'.join(lines)
