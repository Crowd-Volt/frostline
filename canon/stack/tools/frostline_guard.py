"""Agent-safe defaults for every CLI call (tooling lane, TOOLING-GAP-AUDIT "wrong defaults" 1 and 2, row 7).

1. The CLI never reads stdin unless the verb needs it. 1,829 traced calls carried `< /dev/null`: without it a call inside
   `ssh host 'bash -s' <<EOF` or a `while read` loop ate the rest of the script, because the installed route's sudo (and any
   child the CLI starts) took the caller's stdin. Now stdin is /dev/null for every verb except the few that read it.
2. Every verb takes --timeout and obeys it. 821 traced calls wrapped `timeout N`. Verbs that had no --timeout get one with a
   default; when it passes, the verb stops with error "timeout" (exit 5), says what it was doing and what to run next."""
from __future__ import annotations

import argparse
import io
import os
import pwd
import re
import signal
import stat
import sys
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, NoReturn

import frostline_errors as ERR

if TYPE_CHECKING:  # socket is imported where a channel is made, not before every verb
    import socket

# verbs with their own argv (or an interactive prompt) keep stdin: the MCP server, the installer flows
STDIN_VERBS = {'_blob', '_runtime', 'mcp', 'run', 'setup', 'update', '_scrub', '_forward-agent', 'live', 'scene'}


def needs_stdin(argv):
    """whether this command line reads stdin: `type --secret`, `device release --note-stdin`, `--secrets -`, `--env-file -`, a `-` source (add, push-file,
    photos add), or a verb in STDIN_VERBS. Tokens after `--` are text, never options."""
    words = [x for x in argv if not x.startswith('-')]
    if words[:1] == ['_forward-agent']:   # the box end of a laptop's forward: the laptop's frames are its stdin
        return True
    if not words or words[0] in STDIN_VERBS:
        return bool(words)
    for x in argv:
        if x == '--':
            return False
        if x == '-':
            return True
        if x == '--secret' and words[0] == 'type' or x == '--note-stdin' and words[:2] == ['device', 'release']:
            return True
        if x in ('--secrets=-', '--env-file=-'):
            return True
    return False


def detach_stdin(argv):
    """point fd 0 at /dev/null unless the command reads stdin or stdin is a terminal. Returns True when it did."""
    try:
        if os.isatty(0) or needs_stdin(argv):
            return False
        fd = os.open(os.devnull, os.O_RDONLY)
        os.dup2(fd, 0)
        os.close(fd)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------------------------------- --timeout

# wall seconds a verb may run when the caller gives no --timeout. Only verbs that had no --timeout of their own are listed;
# up, down, relaunch, wait-*, snapshot keep theirs (and their meaning). None = no limit by default: the length of
# these is the caller's (a test run, a flow, an install), and stopping them half-way would leave more behind than waiting.
DEFAULT_S = {
    'watch': 90, 'artifacts': 20, 'status': 30, 'device list': 30, 'device types': 30, 'app list': 30, 'logs': 60, '_ocr': 120,
    'device claim': 30, 'device hold': 30, 'device release': 30, 'device ask': 600, 'doctor': 300, 'autopsy': 30, 'report': 600, 'app remove': 120, 'state clear': 120,
    'state list': 300, 'state save': 300, 'state restore': 300, 'state rm': 300, 'device trust': 120, 'device untrust': 120,
    'tap': 60, 'swipe': 60, 'gesture': 60, 'key': 60,
    'type': 120, 'device rotate': 60, 'device pause': 30, 'device resume': 30, 'state push': 600, '_prewarm': 300,
    'app add': None, 'device spawn': None, 'test': None, 'flow': None, 'record': None, 'live': None, 'scene': None, '_ls-prep': None, '_forward-agent': None, '_forward-ended': None, '_warm-app': None, '_pool-refill': None, '_runtime': None, '_test-step': None, '_record-capture': None,
}
GENERIC_S = 300
_DUR = re.compile(r'\s*(?:app:|wall:)?\s*([0-9]*\.?[0-9]+)\s*(ms|s)?\s*')


def _ms(value, unit='ms'):
    """a duration option's value in ms: 600, '800ms', '20s' (None when it does not parse)"""
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value) * (1000.0 if unit == 's' else 1.0)
    m = _DUR.fullmatch(str(value))
    if not m:
        return None
    return float(m.group(1)) * (1000.0 if (m.group(2) or unit) == 's' else 1.0)


def requested_ms(a):
    """the app-time length this command itself asks for (a 20 s hold, a 4 s swipe, find --wait 10), in ms"""
    total = 0.0
    for name, unit in (('hold_ms', 'ms'), ('ms', 'ms'), ('duration', 'ms'), ('gap', 'ms'), ('after', 'ms'),
                       ('wait', 's'), ('seconds', 's')):
        v = _ms(getattr(a, name, None), unit)
        total += 60000.0 if v is None else v
    if getattr(a, 'cmd', '') == 'tap' and getattr(a, 'hold_ms', None) is None:
        total += 80.0   # the default press
    total *= max(1, int(getattr(a, 'count', 1) or 1)) if getattr(a, 'cmd', '') == 'key' else 1
    if getattr(a, 'cmd', '') == 'type' and isinstance(getattr(a, 'text', None), str):
        total += 250.0 * len(a.text)
    return total


def add_timeouts(verbs):
    """every public verb takes the one hidden global --deadline S: the command's own wall limit, host seconds (SURFACE-V2: census
    verdict `one-hidden-global`; its per-verb copies and the per-verb --timeout aliases of it are gone). A verb's own --timeout
    (wait, expect, run, up, down, relaunch) is the limit of the condition it waits for and is not touched. This is the only place
    --deadline is declared."""
    for name, sp in verbs.items():
        if name == 'test':   # test xctest and test flow are two commands under one word: each takes its own limit
            actions = next((x.choices for x in sp._actions if isinstance(x, argparse._SubParsersAction)), {})
            add_timeouts(dict(actions))
            continue
        if name.startswith('_') or any('--deadline' in x.option_strings for x in sp._actions):
            continue
        sp.add_argument('--deadline', dest='deadline', type=float, default=None, metavar='S', help=argparse.SUPPRESS)


def limit_s(a, time_scale=1):
    """the wall-second limit of this parsed command, or None: its --deadline, else (a verb without a --timeout of its own) the
    verb's default plus twice what the command asks for (app time, so times the device's time scale)"""
    deadline = getattr(a, 'deadline', None)
    if getattr(a, 'cmd', None) == 'flow' and getattr(a, 'dry_run', False):
        return 30.0 if deadline is None else min(30.0, max(0.05, float(deadline)))
    if deadline is not None:
        return max(0.05, float(deadline))
    if hasattr(a, 'timeout'):
        return None   # the verb has its own --timeout and obeys it
    d = DEFAULT_S.get(a.cmd, None if a.cmd.startswith('_') else GENERIC_S)   # a hidden job not listed is bounded by its starter: `_cache-build` waits for a quiet host, and a stopped one leaves its launch
    if d is None:
        return None
    return d + 2.0 * requested_ms(a) / 1000.0 * max(1, int(time_scale or 1))


class Expired(BaseException):   # not Exception: a verb's broad `except Exception` must not swallow its own time limit
    def __init__(self, cmd, limit, given, waits=()):
        super().__init__(cmd)
        self.cmd, self.limit, self.given, self.waits = cmd, limit, given, tuple(waits)

    def message(self):
        return ('%s did not finish within %s (wall time) and was stopped; the device and its session were left as they are'
                % (self.cmd, _secs(self.limit)))

    def next(self) -> ERR.Step:
        longer = int(max(self.limit * 4, self.limit + 60))
        if self.given and self.waits:   # DOGFOOD-2 N7: --deadline 3 next to --expect-visible was meant for the check
            return ERR.Step(hint="--deadline is the whole command's wall limit and it was shorter than what the command waits for (%s): repeat the call "
                            'without it, or with a longer one: --deadline %d' % (', '.join(self.waits), longer))
        return ERR.Step('status', hint=f'is the app still up? Then repeat the call, or allow it longer: --deadline {longer}')


def waits_of(a):
    """the waits a parsed command carries besides its hard limit, as the options that bound them"""
    out = []
    if any(getattr(a, k, None) for k in ('expect_visible', 'expect_gone', 'expect_change', 'expect_navigated')):
        out.append('the --expect-* check: --expect-timeout S')
    if getattr(a, 'wait', None):
        out.append('--wait %s' % a.wait)
    return out


def _secs(s):
    return ('%d s' % s) if float(s).is_integer() else ('%.1f s' % s)


_ARMED_END = []   # the wall time the armed limit fires (one entry while armed)


def armed_end() -> float | None:
    """the wall time this command's armed limit fires, or None: a verb plans its own waits inside it (relaunch)"""
    return _ARMED_END[-1] if _ARMED_END else None


def arm(cmd, limit, given=False, waits=()):
    """raise Expired in the main thread after `limit` wall seconds (SIGALRM). Returns a disarm function."""
    if limit is None or not hasattr(signal, 'setitimer'):
        return lambda: None

    def fire(signum, frame):
        raise Expired(cmd, limit, given, waits)
    try:
        old = signal.signal(signal.SIGALRM, fire)
        signal.setitimer(signal.ITIMER_REAL, limit)
    except (ValueError, OSError):   # not the main thread
        return lambda: None
    _ARMED_END.append(time.time() + limit)

    def disarm():
        try:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old)
        except (ValueError, OSError):
            pass
        _ARMED_END.clear()
    return disarm


# Step workers (root ruling 12-07 on #2134 B'). A core step runs non-dumpable (FROSTLINE_CORE_NONDUMPABLE): it may hold the
# caller's I/O. Under hidepid=invisible a non-dumpable process is hidden even from its own uid, so a detached worker a step starts
# (the recorder, a cache build, an order check) must be dumpable to be seen by its own core and tools. A worker is dumpable only
# when, at its exec, it holds nothing a plain process of its account could not get itself: no fd but its standard streams (each
# /dev/null, a pipe or a regular file that is not one of the step's own), no capability, one uid and one gid (not root), no group
# its account lacks, no secret in its environment. The step starts it with worker_env(); enter_process(), the first thing the
# CLI does, checks it there and refuses to run a worker that holds more. Scope: these three workers only. Other helpers a step
# starts (readahead trace and replay-order, sample.sh, run.sh, the warm launch) get the step's environment as before; a secret
# the denylist below misses (an app's own FROSTLINE_CHILD_ENV_* value) also reaches a worker. Both stay within the account.
CORE_NONDUMPABLE = 'FROSTLINE_CORE_NONDUMPABLE'
WORKER_ENV = 'FROSTLINE_STEP_WORKER'
STEP_AHEAD_ENV = 'FROSTLINE_STEP_AHEAD'   # the core started this step before it has the request (stand_ahead)
STEP_IO_ENV = 'FROSTLINE_STEP_IO'   # the step's own open files (dev:ino): a worker must hold none of them
WORKERS = {'record': {'FROSTLINE_CORE_IO_DIR'}, 'cache-build': set(), 'order-check': set()}   # each: the private names it keeps
SECRET_ENV = {'FROSTLINE_MCP_RUN_AUTH', 'FROSTLINE_LAUNCH_SECRETS', 'FROSTLINE_JOB_TOKEN', 'FROSTLINE_CORE_IO_DIR',
              'FROSTLINE_CORE_STEP', 'FROSTLINE_CALLER', 'FROSTLINE_LOCK_FD', 'SSH_AUTH_SOCK', CORE_NONDUMPABLE,
              'FROSTLINE_STEP_RETURN_FD', 'FROSTLINE_CTRL_FD'}
SECRET_WORD = re.compile(r'TOKEN|SECRET|PASSW|CREDENTIAL|COOKIE|AUTH|(?:^|_)KEY$')
_STEP_IO: set[str] = set()   # a core step's own open files (dev:ino), named by enter_process
_ENTERED: list[bool] = []


def _secret(name: str, kind: str) -> bool:
    return name not in WORKERS.get(kind, ()) and (name in SECRET_ENV or bool(SECRET_WORD.search(name)))


def worker_env(kind: str, env: Mapping[str, str]) -> dict[str, str]:
    """the environment of a detached worker a step starts: the step's, without its core marker and anything secret"""
    if kind not in WORKERS:
        raise ValueError(f'unknown step worker {kind!r}')
    out = {**{k: v for k, v in env.items() if not _secret(k, kind)}, WORKER_ENV: kind}
    if _STEP_IO:   # only a worker is told the step's files, so they stay out of everything else the step starts (warm pool)
        out[STEP_IO_ENV] = ','.join(sorted(_STEP_IO))
    return out


def _set_dumpable(value: int) -> None:
    import ctypes
    if ctypes.CDLL(None, use_errno=True).prctl(4, value, 0, 0, 0) != 0:   # PR_SET_DUMPABLE
        raise SystemExit('frostline: could not set process dumpability')


def _fd_ids() -> dict[int, tuple[os.stat_result, str]]:
    """each open fd of this process: its stat and its dev:ino"""
    dfd = os.open('/proc/self/fd', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        fds = [int(x) for x in os.listdir(dfd) if int(x) != dfd]
    finally:
        os.close(dfd)
    ids = {}
    for fd in fds:
        try:
            st = os.fstat(fd)
        except OSError:
            continue
        ids[fd] = (st, f'{st.st_dev}:{st.st_ino}')
    return ids


def lost_groups() -> list[int]:
    """the groups this process holds that its account lacks now: the account was taken out of them after the process (or the service
    it comes from) began. No process can give one back by itself: its service has to start again"""
    account = pwd.getpwuid(os.getuid())
    return sorted(set(os.getgroups()) - set(os.getgrouplist(account.pw_name, account.pw_gid)))


def worker_problem(kind: str, env: Mapping[str, str] = os.environ) -> str | None:
    """what a worker holds that it must not (None when it holds nothing): checked at its exec, before anything runs"""
    if kind not in WORKERS:
        return f'unknown step worker {kind!r}'
    if secret := sorted(k for k in env if _secret(k, kind)):
        return f'secret environment {", ".join(secret)}'
    step_io = set(filter(None, env.get(STEP_IO_ENV, '').split(',')))
    null = os.stat('/dev/null').st_rdev
    for fd, (st, ident) in sorted(_fd_ids().items()):
        if fd > 2:
            return f'fd {fd} is open'
        if stat.S_ISCHR(st.st_mode) and st.st_rdev == null:
            continue
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISFIFO(st.st_mode)):
            return f'fd {fd} is not /dev/null, a pipe or a file'
        if ident in step_io:
            return f"fd {fd} is one of the step's own files"
    with open('/proc/self/status') as fh:
        status = dict(line.rstrip('\n').split(':\t', 1) for line in fh if ':\t' in line)
    if len(set(status['Uid'].split())) != 1 or len(set(status['Gid'].split())) != 1:
        return f'mixed ids uid {status["Uid"]} gid {status["Gid"]}'
    if any(int(status[c], 16) for c in ('CapInh', 'CapPrm', 'CapEff', 'CapAmb')):
        return 'holds capabilities'
    uid, gid = os.getuid(), os.getgid()
    try:
        account = pwd.getpwuid(uid)
    except KeyError:
        return f'uid {uid} has no account'
    if uid == 0 or gid != account.pw_gid:
        return f'runs as uid {uid} gid {gid}, not as its account'
    if extra := lost_groups():
        return f'holds groups {extra} its account lacks'
    return None


# The control channel (resident-worker ctrlserver.go): the core reaches a supervisor only through one AF_UNIX SOCK_SEQPACKET
# socketpair. The core gives each step it runs a return socket (RETURN_ENV names its descriptor); a step that starts a
# supervisor makes the pair, hands the supervisor its end (CTRL_ENV) and sends the core's end back on the return socket with
# the supervisor's pid and pidfs inode. Every end is close-on-exec everywhere but across the one spawn or exec it is passed by.
RETURN_ENV = 'FROSTLINE_STEP_RETURN_FD'
CTRL_ENV = 'FROSTLINE_CTRL_FD'
_RETURN: list[socket.socket] = []   # this core step's return socket (at most one)
_CTRL: list[int] = []               # this supervisor's channel descriptor (at most one)


def _seqpacket(value: object) -> int | None:
    """the descriptor VALUE names when it is an AF_UNIX SOCK_SEQPACKET socket (>= 3), made close-on-exec; else None"""
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).isdigit():
        return None   # a whole number written plainly: no sign, no space, no fraction
    fd = int(value)
    if fd < 3:
        return None
    import socket
    try:
        probe = socket.socket(fileno=fd)
    except OSError:
        return None
    try:
        ok = probe.family == socket.AF_UNIX and probe.type == socket.SOCK_SEQPACKET
    finally:
        probe.detach()
    if not ok:
        return None
    os.set_inheritable(fd, False)
    return fd


def adopt_channel(value: object) -> int | None:
    """a supervisor takes the core's control channel (its spawn's CTRL_ENV, or a resume record's ctrl_fd): close-on-exec
    from here on; None when VALUE names no channel"""
    fd = _seqpacket(value)
    _CTRL[:] = [fd] if fd is not None else []
    return fd


def channel_fd() -> int | None:
    """this supervisor's control channel descriptor (close-on-exec), or None"""
    return _CTRL[0] if _CTRL else None


CHANNEL_LOST = "unreached: Frostline's service was stopped while this phone started, and nothing could have asked it anything"


def channel_lost() -> bool:
    """whether the core's end of this supervisor's control channel is closed for good: the core stopped before it had taken it from
    the step that started this supervisor. No look, no tap and no live view would ever be answered, and nothing can give a running
    supervisor another channel. A core that only starts again keeps the end in its unit's descriptor store: not lost. False without
    a channel (no core step started this one)."""
    fd = channel_fd()
    if fd is None:
        return False
    import select
    poll = select.poll()
    poll.register(fd, 0)   # a closed peer is always reported (POLLHUP); a message that waits is not asked for
    return bool(poll.poll(0))


def new_channel() -> tuple[socket.socket, socket.socket] | None:
    """(core end, supervisor end) of a new control channel, both close-on-exec, when this step can return one to the core
    (a core step); None otherwise: the supervisor then runs without a control server"""
    if not _RETURN:
        return None
    import socket
    return socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)


def supervisor_spawn(pair: tuple[socket.socket, socket.socket] | None, env: dict[str, str]) -> tuple[int, ...]:
    """the pass_fds of a supervisor's spawn with PAIR, and ENV names its end; nothing without a pair"""
    env.pop(CTRL_ENV, None)
    if pair is None:
        return ()
    env[CTRL_ENV] = str(pair[1].fileno())
    return (pair[1].fileno(),)


def return_channel(pair: tuple[socket.socket, socket.socket] | None, pid: int, ino: int | None) -> None:
    """after the spawn: close this step's copy of the supervisor's end and send the core's end back, named by the
    supervisor's pid and pidfs inode; this step keeps no end. A supervisor that did not start (pid 0) returns nothing."""
    if pair is None:
        return
    core, supervisor = pair
    supervisor.close()
    try:
        if pid > 0 and ino:
            import socket
            body = ('{"pid":%d,"ino":%d}' % (pid, ino)).encode()
            socket.send_fds(_RETURN[0], [body], [core.fileno()])
    finally:
        core.close()


def _adopt_return() -> None:
    value = os.environ.pop(RETURN_ENV, None)
    if value is None:
        return
    fd = _seqpacket(value)
    if fd is not None:
        import socket
        _RETURN[:] = [socket.socket(fileno=fd)]


def cli_main() -> None:
    """the CLI's entry (frostline.py): enter_process() before frostline_core loads"""
    enter_process()
    step = os.environ.get(CORE_NONDUMPABLE) == '1'
    ahead = os.environ.pop(STEP_AHEAD_ENV, None) == '1' and step
    import frostline_core
    if ahead:
        stand_ahead(frostline_core)
    if not (step and frostline_core.ARGV[:1] == ['_runtime']):
        return frostline_core.main()
    try:
        frostline_core.main()
        code = 0
    except SystemExit as end:
        if end.code is not None and not isinstance(end.code, int):
            raise
        code = end.code or 0
    leave(code)


def leave(code: int) -> NoReturn:
    """end this process as Python does (its threads, its exit handlers, its output), without taking its 60 modules down one by one: the
    core reads a step's answer at its end, and that was 15 ms of every start of an app"""
    import atexit
    import threading
    threads: Any = threading
    threads._shutdown()
    atexit._run_exitfuncs()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except OSError:
        code = code or 120   # as Python answers an output that nobody reads
    os._exit(code & 0xff)


def stand_ahead(core: Any) -> None:  # noqa: ANN401
    """a launch step that the core started before it has the request (adapters/pyruntime ahead.go): load what a launch uses, which reads
    the kit's own files and nothing else, and wait for the request. What the step then does, and each clock it reads, starts after it.
    A standard input that ends without a request ends the step: the core needs it no longer, or has ended."""
    from frostline_commands import lifecycle  # noqa: F401
    core._parse_dispatch(['up'])
    request = sys.stdin.read()
    if not request:
        raise SystemExit(0)
    sys.stdin = io.StringIO(request)
    time.tzset()
    core.T_START = time.time()


def enter_process() -> None:
    """the first thing the CLI does (frostline.py, before it loads the CLI; once): a core step becomes non-dumpable and names its
    own files for its workers; a step worker runs only when it holds nothing it must not (and then stays dumpable, as exec left
    it)"""
    if _ENTERED:
        return
    _ENTERED.append(True)
    kind = os.environ.pop(WORKER_ENV, None)
    adopt_channel(os.environ.pop(CTRL_ENV, None))   # a supervisor's channel: close-on-exec before anything can spawn
    if os.environ.get(CORE_NONDUMPABLE) == '1':   # exec reset dumpability: restore it before any work
        _set_dumpable(0)
        _adopt_return()
        _STEP_IO.update(filter(None, os.environ.pop(STEP_IO_ENV, '').split(',')))
        _STEP_IO.update(ident for _, ident in _fd_ids().values())
    else:
        os.environ.pop(RETURN_ENV, None)   # only a core step returns channels; a caller's value names nothing of ours
        if kind is not None:
            if problem := worker_problem(kind):
                raise SystemExit(f'frostline: step worker {kind} refused: {problem}')
            os.environ.pop(STEP_IO_ENV, None)
