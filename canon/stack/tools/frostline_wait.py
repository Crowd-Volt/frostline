"""The device runtime's side of `frostline wait`: what a file and the background job look like to the verb the Go core serves
(service/verbs/lifecycle/wait.go decides what is waited for, polls, and answers; `_host-step` asks this module).

  check_file(PATH)   (done, seen) for --for file: exists and is not empty
  background(...)    the background job as `status` and `wait` show it: {job, running, since_s, eta_s, queued}
  holder_info(...)   who runs the background job: {holder_pid, holder_alive, holder_cpu_s}"""
import os
import time


class Stop(Exception):
    """the condition can no longer come true"""
    def __init__(self, message, **extra):
        super().__init__(message)
        self.message, self.extra = message, extra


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
