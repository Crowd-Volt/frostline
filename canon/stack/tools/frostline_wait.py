"""`frostline wait --for CONDITION`: block until something is true, print what happened, exit non-zero on timeout
(tooling lane, TOOLING-GAP-AUDIT row 3 and row 11).

Why: agents wrote 2,560 hand poll loops in 7 days (73 % waited for a done marker, 13 % for a process to be gone, 9 % for a
file), and a `pgrep -f` loop that matched its own text cost two hours. One verb, one call, no sleep in the caller.

  frostline wait --for first-ui            the app drew its first frame (fails at once if the launch failed)
  frostline wait --for ready               the session is ready (first screen settled)
  frostline wait --for device-gone         nothing of this device is left: no session, no supervisor, no app process
  frostline wait --for cache-ready         the shared cache is built and the last launch used it
  frostline wait --for background-idle     no background job (cache build, order pass) holds the box
  frostline wait --for run-done NAME       run NAME ended (state and end cause are printed)
  frostline wait --for file PATH           PATH exists and is not empty (checked as you, not as the service user)

--timeout S is wall seconds (default 300). On timeout: exit 5, error "timeout", the last thing seen, and what to run next."""
import os
import time

CONDITIONS = ('first-ui', 'ready', 'device-gone', 'cache-ready', 'background-idle', 'run-done', 'file')
ALIASES = {'home': 'ready', 'up': 'ready', 'down': 'device-gone', 'gone': 'device-gone', 'cache': 'cache-ready',
           'quiet': 'background-idle', 'idle': 'background-idle', 'job': 'run-done', 'run': 'run-done', 'first-frame': 'first-ui'}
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
    'run-done': 'frostline run show %(arg)s   (its state now); frostline down ends a live session',
    'file': 'ls -la %(arg)s   (who writes it?)',
}


def wait(cond, arg, probe, timeout=DEFAULT_TIMEOUT_S, period=PERIOD_S, clock=time.time, sleep=time.sleep):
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
        sleep(min(period * (1 if polls < 40 else 4), max(0.01, timeout - waited)))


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
        typical = _typical(kind, record)
        if typical:
            out['typical_s'] = round(typical, 1)
            out['eta_s'] = round(max(0.0, typical - (out.get('since_s') or 0.0)), 1)
        else:
            out['eta_s'] = None
            out['eta_note'] = 'no earlier job of this kind on this box to estimate from (a first shared-cache build takes 5 to 30 min)'
    elif want:
        out['job'] = 'shared-cache build (queued: it starts when the device goes down)'
    return out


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
