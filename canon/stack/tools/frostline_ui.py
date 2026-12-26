"""frostline_ui.py (devx DX-0003): how frostline talks to people and to agents.

Rules (COPY.md has the words):
  * stdout carries the result. When stdout is not a terminal, or with --json / FROSTLINE_OUTPUT=json, it is exactly
    one JSON object (the agent contract, unchanged). On a terminal it is a few plain lines.
  * stderr carries progress. On a terminal: one line per stage, redrawn in place (spinner, bar, rate, time left),
    then a check mark. Not on a terminal: plain lines, no colour, no carriage returns, one every 15 s while a stage runs
    (founder rule: never silent). A stage with nothing to count takes `expect` seconds: "about N left", "longer than usual".
  * -q prints only the result and errors; -v adds the detail lines; the full log is always written to a file whose
    path is printed when something goes wrong.
  * NO_COLOR, TERM=dumb and a non-UTF-8 locale are respected (ASCII marks, no colour).
"""
import contextlib
import io
import json
import os
import re
import stat
import sys
import threading
import time
from typing import Any

SPIN = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'

# Setup's log can sit in the shared store, readable by every member of a team box: no token-shaped values, no /home/NAME.
_SCRUB = [(re.compile(r'(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)'), '<redacted key>'),
          (re.compile(r'\b(?:gh[pousr]_|github_pat_|glpat-|xox[abprs]-|sk-)[A-Za-z0-9_-]{16,}|\bAKIA[0-9A-Z]{16}\b|\beyJ[\w-]{1,512}\.[\w-]{1,8192}\.[\w-]{1,8192}'), '<redacted>'),
          (re.compile(r'(?i)(\b(?:bearer|basic)\s+(?=[A-Za-z0-9._~+/=-]{12,}|[A-Za-z0-9._~+/=-]*[0-9+/=_-])|(?:\b|(?<=_))(?:sig|token|password|passwd|secret|api[_-]?key|accountkey|x-amz-signature)"?\s*[=:]\s*"?)[^\s&"\';,]+'), r'\1<redacted>'),
          (re.compile(r'://[^/\s:@]+:[^/\s@]+@'), '://<redacted>@'), (re.compile(r'/home/[^/\s"\']+'), '/home/<user>')]


def _open_log(path: str) -> 'io.TextIOWrapper':
    """0644 in a 0755 directory whatever the umask (root's 002 gave 0664), never through a link. In a directory of ours that
    is neither sticky nor world-writable, older setup-*.log files of ours lose group and other write (through a no-follow fd)."""
    d = os.path.dirname(path) or '.'
    os.makedirs(d, mode=0o755, exist_ok=True)
    dfd = os.open(d, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        names = []
        with contextlib.suppress(OSError):   # an unreadable directory: no sweep, the log is still written
            st = os.stat(dfd)
            if st.st_uid == os.geteuid() and st.st_mode & 0o020 and not st.st_mode & 0o1002:
                os.chmod(f'/proc/self/fd/{dfd}', st.st_mode & 0o7757)
            if not os.stat(dfd).st_mode & 0o1022:
                names = [n for n in os.listdir(f'/proc/self/fd/{dfd}') if n.startswith('setup-') and n.endswith('.log')]
        for name in names:
            with contextlib.suppress(OSError):
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
                try:
                    st = os.fstat(fd)
                    if st.st_uid == os.geteuid() and stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_mode & 0o022:
                        os.fchmod(fd, st.st_mode & 0o7755)
                finally:
                    os.close(fd)
        fd = os.open(os.path.basename(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=dfd)
    finally:
        os.close(dfd)
    return os.fdopen(fd, 'a', buffering=1)


def _scrub(text: str) -> str:
    for pattern, repl in _SCRUB:
        text = pattern.sub(repl, text)
    return text


SPIN_ASCII = '-\\|/'


def _utf8(stream):
    enc = (getattr(stream, 'encoding', None) or '').lower().replace('-', '')
    return enc in ('utf8', 'utf8mb4')


def human_bytes(n):
    n = float(n)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if abs(n) < 1000 or unit == 'TB':
            return ('%d %s' % (n, unit)) if unit in ('B', 'KB') else ('%.1f %s' % (n, unit) if n < 100 else '%.0f %s' % (n, unit))
        n /= 1000.0


def byte_pair(done, total):
    """'3.1 / 8.5 GB': both in the total's unit."""
    units = (('TB', 1e12), ('GB', 1e9), ('MB', 1e6), ('KB', 1e3))
    for u, f in units:
        if total >= f:
            return '%.1f / %.1f %s' % (done / f, total / f, u)
    return '%d / %d B' % (done, total)


def human_time(s):
    s = max(0, int(round(s)))
    if s < 60:
        return '%d s' % s
    m, s = divmod(s, 60)
    if m < 60:
        return '%dm %02ds' % (m, s)
    h, m = divmod(m, 60)
    return '%dh %02dm' % (h, m)


class Rate:
    """Throughput over a sliding window (default 8 s) and the time left.

    lab 4 t87: the time left blends the window rate with the stage's average rate (30/70 once the stage has run 15 s). The
    window alone swung with every stall of a small-file disk or a slow download (MEASURED lab 4 fresh install: "Unpack and check
    2.0 / 16.9 GB 6.3 MB/s 39m 31s left" and 30 s later "1m 28s left"; "Download 5.2 / 8.5 GB 29 KB/s 31h 21m left" in a stage
    that finished 38 s later). The rate shown stays the window's."""

    def __init__(self, window=8.0, settle_s=15.0):
        self.window, self.samples, self.first, self.settle_s = window, [], None, settle_s

    def add(self, done):
        now = time.monotonic()
        if self.first is None:
            self.first = (now, done)
        self.samples.append((now, done))
        while len(self.samples) > 2 and now - self.samples[0][0] > self.window:
            self.samples.pop(0)

    def per_s(self):
        if len(self.samples) < 2:
            return None
        (t0, d0), (t1, d1) = self.samples[0], self.samples[-1]
        return (d1 - d0) / (t1 - t0) if t1 - t0 >= 0.5 else None

    def average(self):
        if self.first is None or not self.samples:
            return None
        (t0, d0), (t1, d1) = self.first, self.samples[-1]
        return (d1 - d0) / (t1 - t0) if t1 - t0 >= self.settle_s else None

    def left(self, done, total):
        if total is None:
            return None
        r, avg = self.per_s(), self.average()
        if avg and avg > 0:
            r = 0.3 * (r or 0) + 0.7 * avg
        if not r or r <= 0:
            return None
        return (total - done) / r


class UI:
    def __init__(self, json_out=None, verbose=False, quiet=False, log_path=None, out=None, err=None):
        self.out, self.err = out or sys.stdout, err or sys.stderr
        mode = os.environ.get('FROSTLINE_OUTPUT', '').lower()
        if json_out is None:
            json_out = mode == 'json' or (mode not in ('human', 'plain') and not self.out.isatty())
        self.json = bool(json_out)
        self.live = self.err.isatty() and mode != 'plain' and os.environ.get('TERM') != 'dumb'
        self.color = self.live and not os.environ.get('NO_COLOR')
        self.uni = _utf8(self.err)
        self.verbose, self.quiet = verbose, quiet
        self.log_path = log_path
        self._log = None
        if log_path:
            self._log = _open_log(log_path)
        self.t0 = time.monotonic()
        self.stage_open = None
        self.lock = threading.RLock()

    # ------------------------------------------------------------------ primitives
    def c(self, code, text):
        return '\033[%sm%s\033[0m' % (code, text) if self.color else text

    def mark(self, kind):
        u = {'ok': '✓', 'fail': '✗', 'warn': '!', 'dot': '·', 'arrow': '→'}
        a = {'ok': '+', 'fail': 'x', 'warn': '!', 'dot': '-', 'arrow': '->'}
        m = (u if self.uni else a)[kind]
        return self.c({'ok': '32', 'fail': '31', 'warn': '33', 'dot': '2', 'arrow': '36'}[kind], m)

    def log(self, msg):
        if self._log:
            self._log.write('%s %7.1f %s\n' % (time.strftime('%H:%M:%S'), time.monotonic() - self.t0, _scrub(str(msg))))

    def _line(self, text, stream=None):
        stream = stream or self.err
        with self.lock:
            if self.stage_open is not None and self.live:
                stream.write('\r\033[K')
            stream.write(text + '\n')
            stream.flush()
            if self.stage_open is not None and self.live:
                self.stage_open._draw(force=True)

    def say(self, text):
        """A plain human line on stderr (never in JSON mode's stdout)."""
        self.log(text)
        if not self.quiet:
            self._line(text)

    def detail(self, text):
        self.log('  ' + text)
        if self.verbose and not self.quiet:
            self._line('    ' + self.c('2', text))

    def intro(self, text):
        self.log(text)
        if not self.quiet and not self.json:
            self._line(text)

    def stage(self, name, total=None, unit=None, expect: float | None = None):
        return Stage(self, name, total, unit, expect)

    # ------------------------------------------------------------------ endings
    def result(self, obj, human=None):
        """The command's outcome: one JSON object (agents) or the human lines."""
        self.log('result ' + json.dumps(obj, sort_keys=True, default=str)[:4000])
        if self.json:
            self.out.write(json.dumps(obj, ensure_ascii=False, separators=(',', ':'), default=str) + '\n')
            self.out.flush()
        elif human:
            for line in ([human] if isinstance(human, str) else human):
                self.out.write(line + '\n')
            self.out.flush()

    def fail(self, what: str, why: str | None = None, said: dict[str, Any] | None = None, log: bool = True, obj: dict[str, Any] | None = None) -> None:
        """what went wrong, why, and what to do: SAID is a next step as an answer holds it (frostline_errors.Step.said). Human: on stderr. JSON: in the result object."""
        said = said or {}
        self.log('FAIL %s | %s | %s' % (what, why, said))
        if self.json:
            o = dict(obj or {}, ok=False, message=what)
            if why:
                o['why'] = why
            o.update(said)
            if self.log_path and log:
                o['log'] = self.log_path
            self.out.write(json.dumps(o, ensure_ascii=False, separators=(',', ':'), default=str) + '\n')
            self.out.flush()
            return
        lines = ['%s %s' % (self.mark('fail'), self.c('1', what))]
        if why:
            lines.append('  ' + why)
        for word, text in (('Next:', said.get('next')), *(('Or:  ', way) for way in said.get('or') or ()), ('Hint:', said.get('hint'))):
            if text:
                lines.append('  %s  %s' % (self.c('2', word), self.c('1', text) if word == 'Next:' else text))
        if self.log_path and log:
            lines.append('  %s  %s' % (self.c('2', 'Log: '), self.log_path))
        for l in lines:
            self._line(l)

    def elapsed(self):
        return time.monotonic() - self.t0


class Stage:
    """One line per stage. Live: redrawn ~8 times a second. Plain: a start line, then a line every 15 s (the progress, or
    the time spent and the estimate), a done line."""

    HEARTBEAT_S = 15

    def __init__(self, ui, name, total=None, unit=None, expect: float | None = None):
        self.ui, self.name, self.total, self.unit, self.expect = ui, name, total, unit, expect
        self.done_n, self.rate, self.t0 = 0, Rate(), time.monotonic()
        self.extra = ''
        self.closed = False
        self._last_plain = 0.0
        self._last_draw = 0.0
        self._spin = 0
        self._stop = threading.Event()
        self._t = None

    def __enter__(self):
        self.ui.log('stage %s start' % self.name)
        with self.ui.lock:
            self.ui.stage_open = self
        if self.ui.quiet:
            return self
        if self.ui.live:
            self._draw(force=True)
            self._t = threading.Thread(target=self._tick, daemon=True)
        else:
            self.ui.err.write('frostline: %s ...\n' % self.name)
            self.ui.err.flush()
            self._last_plain = time.monotonic()
            self._t = threading.Thread(target=self._plain_tick, daemon=True)
        self._t.start()
        return self

    def __exit__(self, et, ev, tb):
        if not self.closed:
            if et is None:
                self.ok()
            else:
                self.failed()
        return False

    def _tick(self):
        while not self._stop.wait(0.12):
            self._spin += 1
            self._draw()

    def _plain_tick(self) -> None:
        # a stage that reports nothing for HEARTBEAT_S still prints one line (what it has, or the time spent)
        while not self._stop.wait(min(1.0, self.HEARTBEAT_S / 4)):
            if time.monotonic() - self._last_plain >= self.HEARTBEAT_S:
                self._plain_line()

    def _plain_line(self) -> None:
        with self.ui.lock:
            if self.closed:
                return
            self._last_plain = time.monotonic()
            st = self._status() or f'still working, {human_time(time.monotonic() - self.t0)}'
            self.ui.err.write(f'frostline: {self.name}  {st}\n')
            self.ui.err.flush()
        self.ui.log(f'stage {self.name} {st}')

    def _status(self):
        parts = []
        if self.total:
            if self.unit == 'bytes':
                parts.append(byte_pair(self.done_n, self.total))
            else:
                parts.append('%s / %s %s' % ('{:,}'.format(int(self.done_n)), '{:,}'.format(int(self.total)), self.unit or ''))
            r = self.rate.per_s()
            if r and self.unit == 'bytes':
                parts.append('%s/s' % human_bytes(r))
            left = self.rate.left(self.done_n, self.total)
            if left is not None and time.monotonic() - self.t0 > 3:
                parts.append('%s left' % human_time(left))
        elif self.expect:
            spent = time.monotonic() - self.t0
            parts.append(human_time(spent))
            parts.append(f'about {human_time(self.expect - spent)} left' if spent < self.expect else 'longer than usual')
        elif self.ui.live and time.monotonic() - self.t0 >= 3:   # plain lines say "still working, N s" instead
            parts.append(human_time(time.monotonic() - self.t0))
        if self.extra:
            parts.append(self.extra)
        return '  '.join(parts)

    def _bar(self, width=18):
        if not self.total:
            return ''
        f = max(0.0, min(1.0, self.done_n / float(self.total)))
        n = int(round(f * width))
        if self.ui.uni:
            return self.ui.c('36', '█' * n) + self.ui.c('2', '░' * (width - n))
        return '[' + '#' * n + '.' * (width - n) + ']'

    def _draw(self, force=False):
        if self.closed or self.ui.quiet or not self.ui.live:
            return
        now = time.monotonic()
        if not force and now - self._last_draw < 0.1:
            return
        self._last_draw = now
        spin = (SPIN if self.ui.uni else SPIN_ASCII)[self._spin % len(SPIN if self.ui.uni else SPIN_ASCII)]
        import shutil
        cols = shutil.get_terminal_size((100, 30)).columns or 100   # honours COLUMNS; a 0-column pty counts as 100
        status = self._status()
        bar = self._bar()
        line = '  %s %-22s %s %s' % (self.ui.c('36', spin), self.name, bar, self.ui.c('2', status) if status else '')
        with self.ui.lock:
            self.ui.err.write('\r\033[K' + (line if cols > 60 else ('  %s %s' % (spin, self.name))))
            self.ui.err.flush()

    def progress(self, done, total=None, extra=None):
        if total is not None:
            self.total = total
        self.done_n = done
        self.rate.add(done)
        if extra is not None:
            self.extra = extra
        if self.ui.quiet:
            return
        if not self.ui.live and time.monotonic() - self._last_plain >= self.HEARTBEAT_S:
            self._plain_line()

    def note(self, text):
        self.ui.detail(text)

    def _close(self, mark, summary):
        self.closed = True
        self._stop.set()
        if self._t:
            self._t.join(timeout=1)
        secs = time.monotonic() - self.t0
        text = summary if summary is not None else human_time(secs)
        self.ui.log('stage %s %s (%.1f s) %s' % (self.name, mark, secs, text))
        with self.ui.lock:
            self.ui.stage_open = None
            if self.ui.quiet and mark != 'fail':
                return
            if self.ui.live:
                self.ui.err.write('\r\033[K  %s %-22s %s\n' % (self.ui.mark(mark), self.name, self.ui.c('2', text)))
            else:
                self.ui.err.write('frostline: %s  %s%s\n' % (self.name, {'ok': 'done', 'fail': 'FAILED', 'warn': 'warning'}[mark],
                                                              (', ' + text) if text else ''))
            self.ui.err.flush()

    def ok(self, summary=None):
        self._close('ok', summary)

    def warn(self, summary=None):
        self._close('warn', summary)

    def failed(self, summary=None):
        self._close('fail', summary or '')
