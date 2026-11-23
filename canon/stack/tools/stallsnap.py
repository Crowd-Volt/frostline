#!/usr/bin/env python3
"""canon4.7 H09 stall snapshot: stallsnap.py PREFIX RUN DEADLINE_S RUNSH_PID [APP_MATCH]   (run as root via sudo -n; read-only on
every process except one request file for darlingserver).

Triggers (each snapshot goes to RUN/stallsnap/<n>-<trigger>/):
  * RUN/stallsnap.req appears: the frostline CLI writes it on the first injector-plan or text-command timeout, and
    `frostline snapshot` writes it on request (its JSON names the trigger);
  * no first UI frame 90 s after launch start (RUN/run/timeline.jsonl first-ui-frame vs phases.jsonl launch-start);
  * the app of a relaunched generation is not there 35 s after its request was taken (P70 kills such a generation
    at 45 s and retries it once).
Capture: for the app, DisplayHost, every other mldr image of this prefix and darlingserver: per thread comm, state,
wchan, syscall line and kernel stack; app and DisplayHost maps; then darlingserver's own microthread list (D39: the
request file PREFIX/private/var/run/frostline-dserver-snapshot.req, answered on its stderr = the run's server.log).
Caps: 3 automatic + 3 requested snapshots, 400 threads per process, 4 MB per maps copy, 1 s poll; exits at the
deadline or when the run's run.sh (RUNSH_PID) is gone.
Idle cost (lab 5 r34): the poll follows run/timeline.jsonl from where it stopped (it grows ~1-8 KB/s for the whole session,
7 MB after 10 min on 4.37.11), stops the first-UI check once the first UI frame is seen, and looks up the app by its pid
file instead of scanning all of /proc every second. FROSTLINE_STALLSNAP_FULL_READ=1 restores the old full reads.
"""
import contextlib, json, os, re, sys, time
from pathlib import Path

# lab 4 L4-0240 (review #3 R1b): the service user may run this as root with any arguments (sudoers). PREFIX and RUN must be
# STATE/dn-<8 hex>/p and STATE/runs/<run> (STATE from /etc/frostline/state, never from the caller), reached from the state
# root one component at a time without following links, and owned by SUDO_UID. Every file this helper reads or writes in
# them goes through those directory fds with O_NOFOLLOW while the effective uid/gid are the caller's (as_user), so a planted
# link reaches only what the caller could write anyway and new files belong to the caller (no chown by path). Root is kept
# only for /proc reads, and only of the caller's own processes. lab 4 L4-0243 (review #4 F5): "own" now means every uid AND
# every gid (real, effective, saved, fs) equal the caller's, read through a /proc/<pid> directory fd that every later read of
# that process goes through (a reused pid makes those reads fail instead of reading another process); maps and syscall are
# read with the caller's credentials (the kernel's ptrace check applies: a setuid or non-dumpable process is refused); root
# is used only for the kernel stack. F7: outputs are opened O_NONBLOCK (a FIFO planted at an output name is refused, not
# waited on) and the deadline is capped at 25 h (the longest session, an exec host's 24 h, plus its 300 s).
# lab 4 L4-0246 (review #5): N2, after every read done as root the ids and the /proc directory owner are checked again through
# the same fd and everything read from that process is dropped on a mismatch (the same pid exec-ed a setuid program); N5, the
# run's run.sh is pinned with a pidfd (a reused pid cannot keep this helper running to the cap).


def refuse(why):
    print('stallsnap: refused: ' + why, file=sys.stderr)
    sys.exit(2)


def _int_env(k):
    v = os.environ.get(k, '')
    return int(v) if re.fullmatch(r'[0-9]{1,10}', v) else -1


UID, GID = _int_env('SUDO_UID'), _int_env('SUDO_GID')
APP_MATCH = 'DemoAppDev.app/DemoAppDev'
DIRF = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


@contextlib.contextmanager
def as_user():
    """the caller's effective uid/gid for file system access (root's supplementary groups were dropped at start)"""
    if os.geteuid() != 0:
        yield
        return
    os.setegid(GID)
    os.seteuid(UID)
    try:
        yield
    finally:
        os.seteuid(0)
        os.setegid(0)


def state_root():
    try:
        # tests (never root: a root helper reads only /etc/frostline/state)
        test = os.environ.get('FROSTLINE_STALLSNAP_TEST_STATE') if os.geteuid() != 0 and os.getuid() != 0 else None
        s = test or open('/etc/frostline/state').readline().strip()
    except OSError:
        refuse('no /etc/frostline/state')
    if not s.startswith('/') or os.path.realpath(s) != s or s == '/':
        refuse('state root is not a canonical absolute path')
    return s


def open_under(state, path, want):
    """fd of the directory PATH = STATE/<parts>, opened one component at a time with O_NOFOLLOW; it must match WANT (a list
    of regexes, one per component) and belong to the caller"""
    if not path.startswith(state + '/'):
        refuse('%s is not under the state root %s' % (path, state))
    parts = path[len(state) + 1:].split('/')
    if len(parts) != len(want) or not all(re.fullmatch(w, x) for w, x in zip(want, parts)):
        refuse('%s is not STATE/%s' % (path, '/'.join(want)))
    fd = os.open(state, DIRF)
    try:
        for x in parts:
            nfd = os.open(x, DIRF, dir_fd=fd)
            os.close(fd)
            fd = nfd
    except OSError as e:
        os.close(fd)
        refuse('%s: %s (a link or not a directory)' % (path, e.strerror))
    if os.fstat(fd).st_uid != UID:
        os.close(fd)
        refuse('%s is not owned by uid %d' % (path, UID))
    return fd


def read_at(dfd, name, limit=1 << 20):
    """a regular file under a directory fd, as the caller, without following links (None if missing or not regular)"""
    try:
        with as_user():
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
        try:
            if not (os.fstat(fd).st_mode & 0o170000) == 0o100000:
                return None
            return os.read(fd, limit).decode(errors='replace')
        finally:
            os.close(fd)
    except OSError:
        return None


def write_at(dfd, name, data):
    with as_user():
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o644, dir_fd=dfd)
    try:
        if (os.fstat(fd).st_mode & 0o170000) != 0o100000:   # L4-0243 F7: a FIFO or device at an output name
            raise OSError(22, 'not a regular file: ' + name)
        os.set_blocking(fd, True)
        b = data.encode() if isinstance(data, str) else data
        while b:
            b = b[os.write(fd, b):]
    finally:
        os.close(fd)


def write_soft(dfd, name, data):
    """write_at for snapshot outputs: an output name that cannot be written (a FIFO or link planted there, ENXIO/ELOOP/EINVAL)
    is skipped with a note; the snapshot and the helper go on (L4-0243 F7)"""
    try:
        write_at(dfd, name, data)
    except OSError as e:
        print(json.dumps({'skipped_output': name, 'error': e.strerror}), flush=True)


def mkdir_at(dfd, name):
    with as_user():
        try:
            os.mkdir(name, 0o755, dir_fd=dfd)
        except FileExistsError:
            pass
        return os.open(name, DIRF, dir_fd=dfd)


def ids_ok(fd):
    """L4-0243/L4-0246: the process (or thread) behind a /proc/<pid> or task/<tid> directory fd is wholly the caller's: Uid and
    Gid real, effective, saved and fs all equal SUDO_UID/SUDO_GID, and the directory is the caller's (dumpable), read now
    through that same fd"""
    try:
        sfd = os.open('status', os.O_RDONLY | os.O_CLOEXEC, dir_fd=fd)
        try:
            text = os.read(sfd, 8192).decode(errors='replace')
        finally:
            os.close(sfd)
        ids = {}
        for line in text.splitlines():
            k, _, v = line.partition(':')
            if k in ('Uid', 'Gid'):
                ids[k] = [int(x) for x in v.split()]
        # the /proc/<pid> directory is owned by the process's uid only while it is dumpable (task_dump_owner): a setuid or
        # prctl(PR_SET_DUMPABLE, 0) process shows root here and is refused too
        return ids.get('Uid') == [UID] * 4 and ids.get('Gid') == [GID] * 4 and os.fstat(fd).st_uid == UID
    except (OSError, ValueError):
        return False


def proc_fd(pid):
    """L4-0243 (review #4 F5): a /proc/<pid> directory fd when PID is wholly the caller's (ids_ok: a setuid-root program the
    caller started has euid 0: refused). Reads through the fd fail once that process is gone, so a reused pid is never read.
    None otherwise."""
    try:
        fd = os.open('/proc/%d' % int(pid), DIRF)
    except (OSError, ValueError):
        return None
    if not ids_ok(fd):
        os.close(fd)
        return None
    return fd


def own_pid(pid):
    """True when PID is wholly a process of the caller (proc_fd)"""
    fd = proc_fd(pid)
    if fd is None:
        return False
    os.close(fd)
    return True


class CredsChanged(Exception):
    """L4-0246 (review #5 N2): a process changed credentials (an exec of a setuid program by the same pid) while it was read"""


def rd_at(dfd, rel, limit=None, user=False):
    """Read with caller credentials throughout; only kernel stack is a root exception."""
    def read():
        fd = os.open(rel, os.O_RDONLY | os.O_CLOEXEC, dir_fd=dfd)
        try:
            with os.fdopen(fd, 'rb', closefd=False) as f:
                return (f.read(limit) if limit else f.read()).decode(errors='replace')
        finally:
            os.close(fd)
    try:
        if rel != 'stack':
            with as_user():
                return read()
        data = read()
    except OSError:
        return None
    if os.geteuid() == 0 and not ids_ok(dfd):
        raise CredsChanged(rel)
    return data


def _args(argv):
    if os.geteuid() == 0 and UID <= 0:
        refuse('no unprivileged SUDO_UID')
    if len(argv) not in (4, 5) or not re.fullmatch(r'[0-9]{1,7}(\.[0-9]{1,6})?', argv[2]) or not re.fullmatch(r'[1-9][0-9]{0,9}', argv[3]):
        refuse('usage: stallsnap.py PREFIX RUN DEADLINE_S RUNSH_PID [APP_MATCH]')
    if os.geteuid() == 0:
        os.setgroups([])
    state = state_root()
    pfd = open_under(state, argv[0], [r'dn-[0-9a-f]{8}', r'p'])
    rfd = open_under(state, str(Path(argv[1])), [r'runs', r'[A-Za-z0-9][A-Za-z0-9._-]{0,200}'])
    runsh = int(argv[3])
    try:   # L4-0246 (review #5 N5): pinned with a pidfd, so a reused pid cannot keep this helper running to the cap
        runsh_fd = os.pidfd_open(runsh)
    except OSError:
        refuse('pid %d is not a live process' % runsh)
    if not own_pid(runsh):   # after the pidfd is open: this is the pinned process's owner
        refuse('pid %d is not a process of uid %d' % (runsh, UID))
    return argv[0], Path(argv[1]), pfd, rfd, time.time() + min(float(argv[2]), 90000), runsh_fd


def _resume_record():
    """go-device-worker r4 (DESIGN 9.3): the record the Go worker hands back when it execs this helper again (same PID,
    still root). It can only come from the worker: sudo closes every descriptor above stdio, so a caller cannot pass one
    above 2."""
    if '--resume-fd' not in sys.argv:
        return None
    import frostline_resident as FR
    i = sys.argv.index('--resume-fd')
    try:
        rfd = int(sys.argv[i + 1])
        if rfd <= 2:
            refuse('resume fd %d must be > 2' % rfd)
        if i + 3 >= len(sys.argv) or sys.argv[i + 2] != '--resume-sha256':
            refuse('resume record: missing --resume-sha256')
        rec = FR.read_sealed(rfd, sys.argv[i + 3], 'stallsnap-resume')
        hfd_raw = rec.get('handoff_fd')
        if hfd_raw is not None:   # the worker refused our record: it comes back whole
            if isinstance(hfd_raw, bool):
                refuse('resume handoff_fd must be > 2')
            hfd = int(hfd_raw)
            if hfd <= 2:
                refuse('resume handoff_fd %d must be > 2' % hfd)
            rec = dict(FR.read_sealed(hfd, rec['handoff_sha256'], 'stallsnap'), event='stay',
                       why=rec.get('why'))
    except (OSError, ValueError, IndexError, TypeError, KeyError) as e:
        refuse('resume record: %s' % e)
    del sys.argv[i:i + 4]
    st = rec.get('state') or {}
    if st.get('uid') != UID or st.get('gid') != GID:
        refuse('resume record is for another caller')
    if rec.get('event') != 'tick':
        print('frostline-resident: stallsnap resumed (%s%s)' % (rec.get('event'), ': ' + rec['why'] if rec.get('why') else ''),
              file=sys.stderr, flush=True)
    return rec


def _resumed(rec):
    """the helper's handles from the resume record: the state root's prefix and run directory fds and run.sh's pidfd,
    kept open across both execs (the checks of _args held when they were opened)"""
    if os.geteuid() == 0:
        if UID <= 0:
            refuse('no unprivileged SUDO_UID')
        os.setgroups([])
    st = rec['state']
    fds = []
    for name in ('pfd', 'rfd', 'runsh_fd'):
        fd = st.get(name)
        if not isinstance(fd, int) or isinstance(fd, bool) or fd <= 2:
            refuse('resume %s %r must be > 2' % (name, fd))
        fds.append(fd)
    try:
        for fd in fds:
            os.set_inheritable(fd, False)
    except OSError as e:
        refuse('resume fd: %s' % e)
    return st['prefix'], Path(st['run']), st['pfd'], st['rfd'], st['deadline'], st['runsh_fd']


RESUME = None
if __name__ == '__main__':
    if '--no-go-worker' in sys.argv:   # r4: FROSTLINE_GO_WORKER=0 of the caller (sudo does not pass the environment to root)
        sys.argv.remove('--no-go-worker')
        os.environ['FROSTLINE_GO_WORKER'] = '0'
    RESUME = _resume_record()
    if RESUME is None:
        PREFIX, RUN, PFD, RFD, DEADLINE, RUNSH = _args(sys.argv[1:])
    else:
        PREFIX, RUN, PFD, RFD, DEADLINE, RUNSH = _resumed(RESUME)
    if len(sys.argv) == 6:
        APP_MATCH = sys.argv[5]
OUT = None if __name__ != '__main__' else RUN / 'stallsnap'
AUTO_CAP, REQ_CAP = 3, 3


def rd(p, limit=None):
    try:
        with open(p, 'rb') as f:
            return f.read(limit).decode(errors='replace') if limit else f.read().decode(errors='replace')
    except OSError:
        return None


def alive(pidfd):
    """L4-0246 (review #5 N5): the pinned run.sh has not exited (a pidfd polls readable once its process has exited, zombie
    included; a reused pid is another process and never this fd's)"""
    import select
    p = select.poll()
    p.register(pidfd, select.POLLIN)
    return not p.poll(0)


def launch_unit():
    # The installer launches each device in its own unit and names it in the controller record.
    text = run_file('run/launch.stdout', 64 << 10) or ''
    units = re.findall(r'"unit"\s*:\s*"(ios-linux-app-h85-[A-Za-z0-9_.@:-]+)"', text)
    return units[-1] + '.service' if units else None


def provider_app(status):
    """The stage-two DisplayHost owns the app executable argument, including after relaunch --app."""
    parent = re.search(r'^PPid:[ \t]*([1-9][0-9]*)$', status, re.M)
    fd = proc_fd(parent[1]) if parent else None
    if fd is None:
        return None
    try:
        comm = (rd_at(fd, 'comm', 64) or '').strip()
        argv = (rd_at(fd, 'cmdline', 8192) or '').split('\0', 6)
        if (comm in ('mldr', 'mldr32') and len(argv) >= 6
                and os.path.basename(argv[1]) == 'DisplayHost' and argv[5] == PREFIX):
            return argv[3]
    finally:
        os.close(fd)
    return None


def is_live_app(pfd, unit, raw, comm, status):
    if not status or not re.search(r'^State:\s+[^ZX\s]', status, re.M):
        return False
    argv = raw.split('\0', 2)[:2]
    executable = APP_MATCH.rsplit('/', 1)[-1]
    configured = (comm in ('mldr', 'mldr32', executable[:15])
                  and any(arg == APP_MATCH or arg.endswith('/' + APP_MATCH) for arg in argv))
    if not configured and (comm not in ('mldr', 'mldr32') or provider_app(status) not in argv):
        return False
    if unit:
        cgroup = rd_at(pfd, 'cgroup', 8192) or ''
        return any(unit in line.split(':', 2)[-1].split('/') for line in cgroup.splitlines())

    # Standalone runs may not have a launch unit. Require an exact prefix binding.
    env = rd_at(pfd, 'environ', 64 << 10) or ''
    if '__mldr_vchroot=' + PREFIX in env.split('\0'):
        return True
    try:
        with as_user():
            cwd = os.readlink('cwd', dir_fd=pfd)
    except OSError:
        return False
    return cwd == PREFIX or cwd.startswith(PREFIX + '/')


def run_processes():
    """(pid, role): darlingserver (its argv names PREFIX), the app and DisplayHost stage two (PREFIX/frames/client-pid.txt,
    provider-stage-pid.txt; mldr images carry their Darwin argv, not the prefix) and DisplayHost's mldr children (daemons)."""
    out = []
    try:
        with as_user():
            ffd = os.open('frames', DIRF, dir_fd=PFD)
    except OSError:
        ffd = None
    def pidfile(name):
        try:
            return int((read_at(ffd, name, 64) or '').strip()) if ffd is not None else None
        except ValueError:
            return None
    app, stage = pidfile('client-pid.txt'), pidfile('provider-stage-pid.txt')
    if ffd is not None:
        os.close(ffd)
    unit = launch_unit() if app is not None else None
    for p in os.listdir('/proc'):
        if not p.isdigit():
            continue
        pid = int(p)
        pfd = proc_fd(pid)   # L4-0240/L4-0243: never another account's (or root's, or a setuid) process
        if pfd is None:
            continue
        try:
            raw = rd_at(pfd, 'cmdline') or ''
            comm = (rd_at(pfd, 'comm') or '').strip()
            status = rd_at(pfd, 'status') or ''
            live_app = pid == app and is_live_app(pfd, unit, raw, comm, status)
        except CredsChanged:   # L4-0246: no longer wholly the caller's
            continue
        finally:
            os.close(pfd)
        argv = raw.split('\0')
        if comm == 'darlingserver' and PREFIX in raw:
            out.append((pid, 'darlingserver'))
        elif live_app:
            out.append((pid, 'app'))
        elif pid == stage:
            out.append((pid, 'displayhost'))
        elif stage and comm == 'mldr':
            ppid = None
            for line in status.splitlines():
                if line.startswith('PPid:'):
                    ppid = int(line.split()[1])
            if ppid == stage:
                out.append((pid, 'daemon:' + os.path.basename(argv[0]) if argv and argv[0] else 'daemon'))
    return sorted(out)


def snap_threads(pid):
    pfd = proc_fd(pid)   # L4-0243: checked again at capture time; every read below goes through this fd
    if pfd is None:
        return {'gone': True}
    try:
        try:
            return _snap_threads(pfd)
        except CredsChanged as e:   # L4-0246 (review #5 N2): everything read from this process is dropped
            return {'dropped': 'credentials changed while %s was read (an exec of a setuid program?); nothing kept' % e}
    finally:
        os.close(pfd)


def _snap_threads(pfd):
    rows = []
    try:
        tfd = os.open('task', DIRF, dir_fd=pfd)
    except OSError:
        return {'gone': True}
    try:
        tids = sorted(os.listdir(tfd), key=int)
        for t in tids[:400]:
            try:
                b = os.open(t, DIRF, dir_fd=tfd)
            except OSError:
                continue
            try:
                st = rd_at(b, 'stat') or ''
                f = st[st.rfind(')') + 2:].split() if ')' in st else []
                rows.append({'tid': int(t), 'comm': (rd_at(b, 'comm') or '').strip(), 'state': f[0] if f else '?',
                             'utime': int(f[11]) if len(f) > 12 else None, 'stime': int(f[12]) if len(f) > 12 else None,
                             'wchan': (rd_at(b, 'wchan') or '').strip(),
                             'syscall': (rd_at(b, 'syscall', user=True) or '').strip()[:120],   # registers: as the caller
                             'kstack': [l.split(' ', 1)[-1] for l in (rd_at(b, 'stack') or '').splitlines()[:12]]})   # root only
            finally:
                os.close(b)
    finally:
        os.close(tfd)
    maps = rd_at(pfd, 'maps', 4 << 20, user=True)   # as the caller: the kernel's ptrace check applies
    if not ids_ok(pfd):   # L4-0246: and once more for the whole process after the last read
        raise CredsChanged('the process')
    states = {}
    for r in rows:
        states[r['state']] = states.get(r['state'], 0) + 1
    return {'threads': len(tids), 'states': states, 'rows': rows, 'maps': maps}


def dserver_request():
    try:
        with as_user():
            d = os.open('private', DIRF, dir_fd=PFD)
            try:
                for x in ('var', 'run'):
                    n = os.open(x, DIRF, dir_fd=d)
                    os.close(d)
                    d = n
            except OSError:
                os.close(d)
                raise
    except OSError:
        return 'server request directory not ready'
    try:
        write_at(d, 'frostline-dserver-snapshot.req', '%f\n' % time.time())
        for _ in range(30):
            try:
                os.stat('frostline-dserver-snapshot.req', dir_fd=d, follow_symlinks=False)
            except FileNotFoundError:
                return 'answered'
            time.sleep(0.1)
        return 'not answered in 3 s'
    except OSError as e:
        return 'request failed: %s' % e.strerror
    finally:
        os.close(d)


def capture(n, trigger, detail):
    name = '%d-%s' % (n, trigger)
    ofd = mkdir_at(RFD, 'stallsnap')
    try:
        dfd = mkdir_at(ofd, name)
    finally:
        os.close(ofd)
    d = OUT / name
    try:
        rec = {'n': n, 'trigger': trigger, 'detail': detail, 'wall': time.time(), 'mono': time.monotonic(), 'processes': []}
        for pid, role in run_processes():
            t = snap_threads(pid)
            maps = t.pop('maps', None)
            rec['processes'].append({'pid': pid, 'role': role, 'threads': t.get('threads'), 'states': t.get('states')})
            write_soft(dfd, 'threads-%s-%d.json' % (re.sub(r'[^A-Za-z0-9._-]', '_', role), pid), json.dumps(t, indent=0) + '\n')
            if role in ('app', 'displayhost') and maps:
                write_soft(dfd, 'maps-%s-%d.txt' % (role, pid), maps)
        rec['darlingserver_microthreads'] = dserver_request()
        rec['done_wall'] = time.time()
        write_soft(dfd, 'summary.json', json.dumps(rec, indent=1) + '\n')
        write_soft(dfd, 'done', '')
    finally:
        os.close(dfd)
    print(json.dumps({'snapshot': str(d), 'trigger': trigger}), flush=True)


def run_file(rel, limit=64 << 20):
    """RUN/rel (rel = name or run/name) as the caller, without following links"""
    if '/' not in rel:
        return read_at(RFD, rel, limit)
    sub, name = rel.split('/', 1)
    try:
        with as_user():
            fd = os.open(sub, DIRF, dir_fd=RFD)
    except OSError:
        return None
    try:
        return read_at(fd, name, limit)
    finally:
        os.close(fd)


class TimelineTail:
    """Follow run/timeline.jsonl through the run fd. Restart on replacement, shrink, or a change to bytes already read."""
    STEP = 8 << 20
    MAX_LINE = 64 << 10
    CONTINUITY_BYTES = 128

    def __init__(self):
        self.dropped_lines = 0
        self._reset(None)

    def _reset(self, identity):
        self.identity = identity
        self.off = 0
        self.head = b''
        self.tail = b''
        self.pending = b''
        self.discarding = False
        self.first_ui = False
        self.stderr_open = None

    def _scan(self, data):
        if not self.first_ui and b'first-ui-frame' in data:   # the old full read's test, byte for byte
            self.first_ui = True
        if self.stderr_open is None and b'"stderr-open"' in data:
            for line in data.split(b'\n'):
                if b'"stderr-open"' in line:
                    try:
                        self.stderr_open = Path(json.loads(line)['path']).parent
                    except (ValueError, KeyError, TypeError):
                        continue
                    break

    def _consume(self, chunk):
        data = self.pending + chunk
        self.pending = b''
        start = 0
        while start < len(data):
            newline = data.find(b'\n', start)
            end = len(data) if newline < 0 else newline
            if not self.discarding:
                if end - start > self.MAX_LINE:
                    self.dropped_lines += 1
                    self.discarding = True
                elif newline < 0:
                    self.pending = data[start:end]
                else:
                    self._scan(data[start:end])
            if newline < 0:
                break
            self.discarding = False
            start = newline + 1

    def poll(self):
        if FULL_READ:
            text = run_file('run/timeline.jsonl') or ''
            self.__init__()
            self._scan(text.encode(errors='replace'))
            return
        try:
            with as_user():
                dfd = os.open('run', DIRF, dir_fd=RFD)
                try:
                    fd = os.open('timeline.jsonl', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
                finally:
                    os.close(dfd)
        except OSError:
            return
        try:
            st = os.fstat(fd)
            if (st.st_mode & 0o170000) != 0o100000:
                return
            identity = (st.st_dev, st.st_ino)
            if (identity != self.identity or st.st_size < self.off
                    or (self.head and os.pread(fd, len(self.head), 0) != self.head)
                    or (self.tail and os.pread(fd, len(self.tail), self.off - len(self.tail)) != self.tail)):
                self._reset(identity)
            if st.st_size == self.off:
                return
            chunk = os.pread(fd, min(st.st_size - self.off, self.STEP), self.off)
        except OSError:
            return
        finally:
            os.close(fd)
        self.off += len(chunk)
        if len(self.head) < self.CONTINUITY_BYTES:
            self.head = (self.head + chunk[:self.CONTINUITY_BYTES])[:self.CONTINUITY_BYTES]
        self.tail = (self.tail + chunk[-self.CONTINUITY_BYTES:])[-self.CONTINUITY_BYTES:]
        self._consume(chunk)


FULL_READ = os.environ.get('FROSTLINE_STALLSNAP_FULL_READ') == '1'
TL = TimelineTail()
_LAUNCH_START = []


def first_ui_missing():
    try:
        if not _LAUNCH_START:
            for line in (run_file('run/phases.jsonl') or '').splitlines():
                r = json.loads(line)
                if r.get('phase') == 'launch-start':
                    _LAUNCH_START.append(r.get('t'))
                    break
        ls = _LAUNCH_START[0] if _LAUNCH_START else None
        if ls is None or time.time() - ls < 90:
            return False
        TL.poll()
        return not TL.first_ui
    except (ValueError, AttributeError, TypeError):
        return False


def app_run_dir():
    """The app's launch directory (demoapp-launch/r/<id>/, where P70 keeps the relaunch .req/.taken files): the parent
    of the monitor's stderr-open path."""
    TL.poll()
    return TL.stderr_open


def app_alive():
    """lab 5 r34: what any(role == 'app' for run_processes()) answers, from the app's pid file alone (no /proc scan)"""
    if FULL_READ:
        return any(role == 'app' for _, role in run_processes())
    try:
        with as_user():
            ffd = os.open('frames', DIRF, dir_fd=PFD)
    except OSError:
        return False
    try:
        pid = int((read_at(ffd, 'client-pid.txt', 64) or '').strip())
    except ValueError:
        return False
    finally:
        os.close(ffd)
    unit = launch_unit()
    pfd = proc_fd(pid)
    if pfd is None:
        return False
    try:
        raw = rd_at(pfd, 'cmdline', 8192) or ''
        comm = (rd_at(pfd, 'comm', 64) or '').strip()
        status = rd_at(pfd, 'status', 8192)
        return is_live_app(pfd, unit, raw, comm, status)
    except CredsChanged:
        return False
    finally:
        os.close(pfd)


def relaunch_without_app():
    newest = None
    d = app_run_dir()
    if d is None:
        return None
    try:
        with as_user():   # L4-0240: the folder comes from a file the caller writes: look at it as the caller
            # lab 3 v163: requests are only in the run's host-owned control folder R/control/<run name>/ (the run folder is device-writable)
            ctl = d.parents[2] / 'control' / d.name if len(d.parents) > 2 else None
            for p in (ctl.glob('frostline-relaunch-*.taken') if ctl is not None else ()):
                if newest is None or p.lstat().st_mtime > newest.lstat().st_mtime:
                    newest = p
            if newest is None or time.time() - newest.lstat().st_mtime < 35:
                return None
    except OSError:
        return None
    if app_alive():
        return None
    return newest.name


_PARK = {'refused': None}


def park(auto, req, n, seen_first_ui_check, seen_relaunch):
    """go-device-worker r4 (DESIGN 9.3): the 1 s wait goes on in the kit's Go worker (frostline-resident stallsnap, exec
    in place: same PID, same argv after its own), with the effective uid/gid the caller's; any trigger, a failure or the
    worker's refusal comes back here. Returns only when parking was not possible (once; this loop then stays in Python)."""
    if FULL_READ or _PARK['refused'] is not None:
        return
    import frostline_resident as FR
    fds = (PFD, RFD, RUNSH)
    st = {'auto': auto, 'req': req, 'n': n, 'seen_first_ui_check': seen_first_ui_check, 'seen_relaunch': sorted(seen_relaunch),
          'deadline': DEADLINE, 'next_tick_mono': time.monotonic() + 1.0, 'prefix': PREFIX, 'run': str(RUN), 'pfd': PFD,
          'rfd': RFD, 'runsh_fd': RUNSH, 'uid': UID, 'gid': GID, 'drop': os.geteuid() == 0, 'app_match': APP_MATCH}
    root = os.geteuid() == 0
    tools = None if root else os.environ.get('FROSTLINE_RESIDENT_DIR')
    try:
        for fd in fds:
            os.set_inheritable(fd, True)
        resume = [sys.executable, '-B', str(Path(__file__).resolve()), *sys.argv[1:]]
        why = FR.park('stallsnap', {'state': st, 'keep_fds': list(fds)}, resume, tools_dir=tools, root_owned=root)
    except (OSError, ValueError) as error:
        why = str(error)
    for fd in fds:
        try:
            os.set_inheritable(fd, False)
        except OSError:
            pass
    _PARK['refused'] = why
    print('frostline-resident: stallsnap stays in Python: %s' % why, file=sys.stderr, flush=True)


def main():
    auto = req = n = 0
    seen_first_ui_check = False
    seen_relaunch = set()
    if RESUME is not None:
        st = RESUME['state']
        auto, req, n, seen_first_ui_check = st['auto'], st['req'], st['n'], st['seen_first_ui_check']
        seen_relaunch = set(st['seen_relaunch'] or ())
        if RESUME.get('event') != 'tick':
            _PARK['refused'] = 'came back from the Go worker (%s)' % RESUME.get('event')
            time.sleep(max(0.0, min(1.0, st['next_tick_mono'] - time.monotonic())))   # the second it parked in
    while time.time() < DEADLINE and alive(RUNSH):
        body = read_at(RFD, 'stallsnap.req', 1 << 16)
        if body is not None and req < REQ_CAP:
            try:
                body = json.loads(body or '{}')
            except ValueError:
                body = {}
            if not isinstance(body, dict):
                body = {}
            try:
                with as_user():
                    os.unlink('stallsnap.req', dir_fd=RFD)
            except OSError:
                pass
            req += 1; n += 1
            capture(n, re.sub(r'[^a-z0-9-]', '', str(body.get('trigger', 'request')))[:40] or 'request', body)
        if auto < AUTO_CAP:
            if not seen_first_ui_check and first_ui_missing():
                seen_first_ui_check = True; auto += 1; n += 1
                capture(n, 'no-first-ui-90s', {})
            elif TL.first_ui:   # lab 5 r34: the first UI frame came; this check can never fire again
                seen_first_ui_check = True
            name = relaunch_without_app()
            if name and name not in seen_relaunch:
                seen_relaunch.add(name); auto += 1; n += 1
                capture(n, 'relaunch-no-app-35s', {'request': name})
        park(auto, req, n, seen_first_ui_check, seen_relaunch)
        time.sleep(1.0)


if __name__ == '__main__':
    main()
