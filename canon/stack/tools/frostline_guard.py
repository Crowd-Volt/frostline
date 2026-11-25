"""Agent-safe defaults for every CLI call (tooling lane, TOOLING-GAP-AUDIT "wrong defaults" 1 and 2, row 7).

1. The CLI never reads stdin unless the verb needs it. 1,829 traced calls carried `< /dev/null`: without it a call inside
   `ssh host 'bash -s' <<EOF` or a `while read` loop ate the rest of the script, because the installed route's sudo (and any
   child the CLI starts) took the caller's stdin. Now stdin is /dev/null for every verb except the few that read it.
2. Every verb takes --timeout and obeys it. 821 traced calls wrapped `timeout N`. Verbs that had no --timeout get one with a
   default; when it passes, the verb stops with error "timeout" (exit 5), says what it was doing and what to run next."""
import argparse
import os
import re
import signal
import time

# verbs with their own argv (or an interactive prompt) keep stdin: the MCP server, exec's tool, the installer flows
STDIN_VERBS = {'_blob', 'run-session', 'watch', 'mcp', 'run', 'exec', 'setup', 'update', '_scrub', 'forward'}
STDIN_FLAGS = ('--secret', '--secrets', '--env-file')
MULTITOUCH_INPUT_BYTES = 16 << 20


def needs_stdin(argv):
    """whether this command line reads stdin: `type --secret`, `--secrets -`, `--env-file -`, a `-` source (add, push-file,
    photos add), or a verb in STDIN_VERBS. Tokens after `--` are text, never options."""
    words = [x for x in argv if not x.startswith('-')]
    if not words or words[0] in STDIN_VERBS:
        return bool(words)
    for i, x in enumerate(argv):
        if x == '--':
            return words[0] == 'multitouch' and argv[i + 1:] == ['-']
        if x == '-':
            return True
        if x == '--secret' and words[0] == 'type':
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
# up, down, relaunch, wait-*, back, snapshot keep theirs (and their meaning). None = no limit by default: the length of
# these is the caller's (a test run, a flow, an install), and stopping them half-way would leave more behind than waiting.
DEFAULT_S = {
    'watch': 90, 'artifacts': 20, 'status': 30, 'devices': 30, 'apps': 30, 'logs': 60, 'ui-tree': 60, 'ocr': 120, 'find': 60, 'screenshot': 60,
    'audio': 120, 'strip': 300, 'doctor': 300, 'autopsy': 30, 'selftest': 300, 'report': 600, 'remove': 120, 'data': 120, 'trust': 120,
    'tap': 60, 'tap-label': 60, 'double-tap': 60, 'swipe': 60, 'pinch': 60, 'multitouch': 60, 'hold': 60, 'key': 60,
    'type': 120, 'rotate': 60, 'motion': 300, 'push-file': 600,
    'add': None, 'test': None, 'flow': None, 'record': None, 'ls-prep': None, 'forward': None,
    'explore': None,   # lab 5 r14: bounded by its own --minutes (plus up, the returns and the sheet)
    'capture': None,   # lab 5 r8: it runs the caller's flows up to three times (rehearsal, take, a take at the next scale): the generic
                       # 300 s stopped a Factory Town capture during its second take, after 9 minutes of good work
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
    for name, unit in (('hold', 'ms'), ('ms', 'ms'), ('duration', 'ms'), ('gap', 'ms'), ('move_ms', 'ms'), ('after_ms', 'ms'),
                       ('wait', 's'), ('seconds', 's')):
        v = _ms(getattr(a, name, None), unit)
        total += 60000.0 if v is None else v
    total *= max(1, int(getattr(a, 'count', 1) or 1)) if getattr(a, 'cmd', '') == 'key' else 1
    if getattr(a, 'cmd', '') == 'type' and isinstance(getattr(a, 'text', None), str):
        total += 250.0 * len(a.text)
    return total


def add_timeouts(verbs):
    """every public verb takes --deadline S: the command's own wall limit. A verb without a --timeout of its own also takes
    --timeout as the same thing (dest hard_timeout; None = this verb's default). A verb whose --timeout is the limit of the
    condition it waits for (wait-for, expect, wait ...) keeps that meaning and gets --deadline beside it (dest deadline).
    DOGFOOD-2 N7: one name for the hard limit, so `--timeout` next to `--expect-*` is not taken for the expectation's."""
    for name, sp in verbs.items():
        if name.startswith('_') or any('--deadline' in x.option_strings for x in sp._actions):
            continue
        if any('--timeout' in x.option_strings for x in sp._actions):
            sp.add_argument('--deadline', dest='deadline', type=float, default=None, metavar='S',
                            help='stop the command after S wall seconds with error "timeout" (exit 5), whatever it waits '
                                 'for (--timeout here is the limit of the condition). Default: no limit of its own')
            continue
        d = DEFAULT_S.get(name, GENERIC_S)
        sp.add_argument('--deadline', '--timeout', dest='hard_timeout', type=float, default=None, metavar='S',
                        help='stop the command after S wall seconds with error "timeout" (exit 5); --timeout is the same '
                             'option (to bound an --expect-* check use --expect-timeout, a label wait --wait). Default: %s'
                        % ('no limit' if d is None else '%d s plus the time the command itself asks for' % d))


def limit_s(a, time_scale=1):
    """the wall-second limit of this parsed command, or None: its --timeout, else the verb's default plus twice what the
    command asks for (app time, so times the device's time scale)"""
    if getattr(a, 'cmd', None) == 'flow' and getattr(a, 'dry_run', False):
        limit = getattr(a, 'deadline', None)
        if limit is None:
            limit = getattr(a, 'hard_timeout', None)
        return 30.0 if limit is None else min(30.0, max(0.05, float(limit)))
    if getattr(a, 'deadline', None) is not None:
        return max(0.05, float(a.deadline))
    if not hasattr(a, 'hard_timeout'):
        return None   # the verb has its own --timeout and obeys it
    if a.hard_timeout is not None:
        return max(0.05, float(a.hard_timeout))
    d = DEFAULT_S.get(a.cmd, GENERIC_S)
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

    def next(self):
        longer = int(max(self.limit * 4, self.limit + 60))
        if self.given and self.waits:   # DOGFOOD-2 N7: --timeout 3 next to --expect-visible was meant for the check
            return ('--deadline / --timeout is the whole command\'s wall limit and it was shorter than what the command waits for '
                    '(%s): drop it, or give a longer one: frostline %s ... --deadline %d'
                    % (', '.join(self.waits), self.cmd, longer))
        return ('frostline status   (is the app still up?); then retry, or allow longer: frostline %s ... --deadline %d'
                % (self.cmd, longer))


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
