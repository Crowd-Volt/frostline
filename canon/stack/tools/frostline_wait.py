"""`frostline wait --for CONDITION`: block until something is true, print what happened, exit non-zero on timeout
(tooling lane, TOOLING-GAP-AUDIT row 3 and row 11).

Why: agents wrote 2,560 hand poll loops in 7 days (73 % waited for a done marker, 13 % for a process to be gone, 9 % for a
file), and a `pgrep -f` loop that matched its own text cost two hours. One verb, one call, no sleep in the caller.

  frostline wait --for first-ui            the app drew its first frame (fails at once if the launch failed)
  frostline wait --for ready               the session is ready (first screen settled)
  frostline wait --for device-gone         nothing of this device is left: no session, no supervisor, no app process
  frostline wait --for cache-ready         the active kit and runtime have an admitted shared cache
  frostline wait --for background-idle     no background job (cache build, order pass) holds the box
  frostline wait --for quiet [--hold S]    the whole box is quiet: no background job (cache build, order pass, app registration), none
                                           queued and no device up, continuously for S seconds (default 0); any activity restarts the hold
  frostline wait --for run-done NAME       run NAME ended (state and end cause are printed)
  frostline wait --for file PATH           PATH exists and is not empty (checked as you, not as the service user)

--timeout S is wall seconds (default 300). On timeout: exit 5, error "timeout", the last thing seen, and what to run next."""
import os
import time

CONDITIONS = ('first-ui', 'ready', 'device-gone', 'cache-ready', 'background-idle', 'quiet', 'run-done', 'file')   # `job:NAME` is a Frostline run unless NAME is one of the caller's own jobs (the installed client answers that: frostline_svc.py)
ALIASES = {'home': 'ready', 'up': 'ready', 'down': 'device-gone', 'gone': 'device-gone', 'cache': 'cache-ready',
           'idle': 'background-idle', 'job': 'run-done', 'run': 'run-done', 'first-frame': 'first-ui'}
NEEDS_ARG = {'run-done': 'NAME', 'file': 'PATH'}
DEFAULT_TIMEOUT_S = 300.0
PERIOD_S = 0.25


class Usage(Exception):
    pass


class Stop(Exception):
    """the condition can no longer come true (the launch failed while waiting for first-ui)"""
    def __init__(self, message, **extra):
        super().__init__(message)
        self.message, self.extra = message, extra


def parse(words):
    """['run-done', 'NAME'] -> ('run-done', 'NAME'); aliases folded; job:NAME and file:PATH forms accepted"""
    words = list(words or [])
    if not words:
        raise Usage('wait --for needs a condition: %s' % ', '.join(CONDITIONS))
    cond, arg = words[0], (words[1] if len(words) > 1 else None)
    if ':' in cond and arg is None:
        cond, arg = cond.split(':', 1)
    cond = ALIASES.get(cond, cond)
    if cond not in CONDITIONS:
        import difflib
        close = difflib.get_close_matches(cond, CONDITIONS + tuple(ALIASES), n=1)
        raise Usage('no condition %r%s; conditions: %s' % (cond, ' (did you mean %s?)' % close[0] if close else '', ', '.join(CONDITIONS)))
    if cond in NEEDS_ARG and not arg:
        raise Usage('wait --for %s needs %s: frostline wait --for %s %s' % (cond, NEEDS_ARG[cond], cond, NEEDS_ARG[cond]))
    if cond not in NEEDS_ARG and arg:
        raise Usage('wait --for %s takes no argument (got %r)' % (cond, arg))
    if len(words) > 2:
        raise Usage('wait --for takes one condition (got %s)' % ' '.join(words))
    return cond, arg


def check_file(path):
    """(done, seen) for --for file: exists and is not empty"""
    try:
        st = os.stat(os.path.expanduser(path))
    except FileNotFoundError:
        return False, {'exists': False}
    except PermissionError:
        raise Stop('cannot look at %s as %s (permission denied)' % (path, _me()), why='permission',
                   next='pick a path you can read, or fix its folder: chmod a+rX %s' % (os.path.dirname(path) or '.'))
    except OSError as e:
        return False, {'exists': False, 'errno': e.errno}
    return st.st_size > 0, {'exists': True, 'bytes': st.st_size}


def _me():
    try:
        import pwd
        return pwd.getpwuid(os.geteuid()).pw_name
    except (ImportError, KeyError):
        return str(os.geteuid())


NEXT = {
    'first-ui': 'frostline status   (the boot stage reached); frostline doctor --last if it never draws',
    'ready': 'frostline status   (the boot stage reached); frostline screenshot shows what is drawn',
    'device-gone': 'frostline down   (if nobody stopped it); frostline devices shows what is still up',
    'cache-ready': 'frostline status   (shared_cache and background); the build can take 30 minutes after an install or update',
    'background-idle': 'frostline status   (which background job runs and its eta)',
    'quiet': 'frostline status   (which background job runs and its eta); frostline ps   (which devices are up)',
    'run-done': 'frostline run show %(arg)s   (its state now); frostline down ends a live session',
    'file': 'ls -la %(arg)s   (who writes it?)',
}


def wait(cond, arg, probe, timeout=DEFAULT_TIMEOUT_S, period=PERIOD_S, clock=time.monotonic, sleep=time.sleep):
    """poll probe(cond, arg) -> (done, seen dict) until done or timeout. Returns the result dict (ok True/False).
    probe may raise Stop when the condition cannot come true any more."""
    t0 = clock()
    seen = {}
    polls = 0
    while True:
        polls += 1
        try:
            done, seen = probe(cond, arg)
        except Stop as e:
            return dict(e.extra, ok=False, error='stopped', **{'for': cond}, message=e.message, waited_s=round(clock() - t0, 2),
                        **({'arg': arg} if arg else {}))
        waited = clock() - t0
        if done:
            return dict(ok=True, **{'for': cond}, waited_s=round(waited, 2), seen=seen, **({'arg': arg} if arg else {}))
        if waited >= timeout:
            what = '%s%s' % (cond, ' ' + arg if arg else '')
            return dict(ok=False, error='timeout', **{'for': cond}, waited_s=round(waited, 2), timeout_s=timeout, seen=seen,
                        message='%s did not happen within %s s (wall time); last seen: %s' % (what, ('%g' % timeout), _brief(seen)),
                        next=NEXT[cond] % {'arg': arg or ''}, **({'arg': arg} if arg else {}))
        sleep(min(period * (1 if polls < 40 else 4), timeout - waited))


class Hold:
    """a condition that must stay true for HOLD seconds in a row: any false poll restarts it. update(clear, now) -> (done, held_s)"""
    def __init__(self, hold_s):
        self.hold_s, self.since = float(hold_s), None

    def update(self, clear, now):
        if not clear:
            self.since = None
            return False, 0.0
        if self.since is None:
            self.since = now
        held = now - self.since
        return held >= self.hold_s, round(held, 1)


def _brief(seen):
    if not seen:
        return 'nothing'
    return ', '.join('%s=%s' % (k, v) for k, v in list(seen.items())[:6])


def background(holder, busy, record, want, now=None):
    """the background job for `status`: {job, running, since_s, eta_s, queued}. holder = bgcache.holder ({pid, kind, at}),
    record = bgcache.json (the last finished job), busy = the lock is held, want = a build is queued."""
    now = now or time.time()
    out = {'job': None, 'running': bool(busy), 'queued': bool(want)}
    if busy:
        kind = (holder or {}).get('kind') or 'build'
        out['job'] = {'build': 'shared-cache build', 'reorder': 'load-order pass', 'ls': 'app registration'}.get(kind, kind)
        at = (holder or {}).get('at')
        if at:
            out['since_s'] = round(now - float(at), 1)
        out.update(holder_info(holder))
        typical = _typical(kind, record)
        if typical:
            out['typical_s'] = round(typical, 1)
            out['eta_s'] = round(max(0.0, typical - (out.get('since_s') or 0.0)), 1)
            over = (out.get('since_s') or 0.0) - typical
            if over > 0:   # lab 2 t142: "eta_s 0.0" for 20 minutes said nothing: the pass ran longer than the last one
                out['overdue_s'] = round(over, 1)
                out['eta_note'] = 'running %d s longer than the last %s on this box (%d s): the eta is not known any more' % (
                    over, out['job'], typical)
        else:
            out['eta_s'] = None
            out['eta_note'] = 'no earlier job of this kind on this box to estimate from (a first shared-cache build takes 5 to 30 min)'
    elif want:
        out['job'] = 'shared-cache build (queued: it starts when the device goes down)'
    return out


def _tree_cpu_s(pid, proc='/proc'):
    """CPU seconds used so far by a process and everything under it (None when it is gone)"""
    try:
        tick = os.sysconf('SC_CLK_TCK')
        kids, cpu = {}, {}
        for name in os.listdir(proc):
            if not name.isdigit():
                continue
            try:
                with open('%s/%s/stat' % (proc, name)) as f:
                    rest = f.read().rsplit(')', 1)[1].split()
                kids.setdefault(int(rest[1]), []).append(int(name))
                cpu[int(name)] = (int(rest[11]) + int(rest[12])) / tick
            except (OSError, IndexError, ValueError):
                continue
        if pid not in cpu:
            return None
        total, todo, seen = 0.0, [pid], set()
        while todo:
            p = todo.pop()
            if p in seen:
                continue
            seen.add(p)
            total += cpu.get(p, 0.0)
            todo += kids.get(p, [])
        return round(total, 1)
    except (OSError, ValueError):
        return None


def holder_info(holder, proc='/proc'):
    """who runs the background job: {holder_pid, holder_alive, holder_cpu_s}. A lock that is held while its recorded holder
    is gone means the record is stale (another process holds the lock)."""
    try:
        pid = int((holder or {}).get('pid'))
    except (TypeError, ValueError):
        return {}
    cpu = _tree_cpu_s(pid, proc)
    return {'holder_pid': pid, 'holder_alive': cpu is not None, **({'holder_cpu_s': cpu} if cpu is not None else {})}


STALL_QUIET_S = 120.0     # a job that is overdue and used no CPU for this long is reported as stalled
STALL_MIN_OVERDUE_S = 300.0


class Progress:
    """watches a background job across polls: stalled() = why a wait should stop now instead of at its timeout, or None.
    Stalled = the holder is gone while the lock stays held for STALL_QUIET_S, or the job is overdue by more than its own
    typical length (at least STALL_MIN_OVERDUE_S) and its process tree used no CPU for STALL_QUIET_S."""

    def __init__(self, clock=time.time):
        self.clock, self.cpu, self.t_cpu, self.t_gone = clock, None, None, None

    def stalled(self, bg):
        now = self.clock()
        if not bg.get('running') or 'holder_pid' not in bg:
            self.cpu = self.t_cpu = self.t_gone = None
            return None
        if not bg.get('holder_alive'):
            self.t_gone = self.t_gone or now
            if now - self.t_gone >= STALL_QUIET_S:
                return 'the %s lock is held, but the process that took it (pid %s) is gone' % (bg.get('job'), bg['holder_pid'])
            return None
        self.t_gone = None
        cpu = bg.get('holder_cpu_s')
        if cpu != self.cpu or self.t_cpu is None:
            self.cpu, self.t_cpu = cpu, now
            return None
        over, typical = bg.get('overdue_s') or 0.0, bg.get('typical_s') or 0.0
        if over >= max(typical, STALL_MIN_OVERDUE_S) and now - self.t_cpu >= STALL_QUIET_S:
            return 'the %s (pid %s) is %d s past the length of the last one (%d s) and has used no CPU for %d s' % (
                bg.get('job'), bg['holder_pid'], over, typical, now - self.t_cpu)
        return None


def _typical(kind, record):
    """how long the last job of this kind took here, from the record"""
    rec = record or {}
    try:
        if kind == 'reorder':
            s = sum(float(x.get('seconds') or 0) for x in (rec.get('reorder') or []) if isinstance(x, dict))
            return s or None
        for k in ('build_s', 'seconds', 'generate_s'):
            if rec.get(k):
                return float(rec[k])
        if rec.get('finished') and rec.get('started'):
            return float(rec['finished']) - float(rec['started'])
    except (TypeError, ValueError):
        pass
    return None
