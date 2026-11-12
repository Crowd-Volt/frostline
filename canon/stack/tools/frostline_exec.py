#!/usr/bin/env python3
"""frostline exec: run a simulator-runtime Mach-O to completion on an up device, headless (lab 3 v48, L3-0273).

    frostline exec [--device D] [--map HOST[:/GUEST]]... [--env K=V]... [--timeout S] [--cwd GUEST] [--up [APP]]
                   [--json] [--report FILE] [--diag FILE] [--tls-guard] [--no-subst] [--umask OCTAL] -- PROGRAM [ARGS...]
    frostline exec --check [--device D] [--json]      0 = a device is up and ready for exec, 125 = not (one line why)

The tool is one more Darwin process on the device's darlingserver: no DisplayHost, no install, no LaunchServices. It
gets the device's bootstrap port (darlingserver port donor, L3-0272: the device's DisplayHost), so it can look up the
same services an app can. Darling's own diagnostics go to a file (L3-0271), never to the tool's stdout or stderr.

stdin, stdout and stderr are the tool's, unchanged. Exit status: the tool's; 128+N if it died of signal N (one line on
stderr says so); 124 after --timeout (the tool and its descendants are killed by exact PID); 125 = exec could not run it
(no device, bad --map, ...; one line on stderr); 126 = PROGRAM is not an arm64 Mach-O; 127 = PROGRAM not found.

--map HOST:/GUEST shows the host directory HOST at /GUEST inside the device (a link in the device prefix, removed when
the last exec using it ends). GUEST is one top-level name (/work). Two concurrent execs may share a GUEST only for the
same HOST. --map HOST (no guest, lab 3 v50) lets exec name it: /fl-<16 hex of sha256(the resolved host path)>, so the
same host directory always gets the same guest name and different ones never collide; parallel jobs need no /work1..N.
The tool learns its maps from FROSTLINE_MAP (the first) and FROSTLINE_MAP0..N (in --map order), and {MAP} / {MAP0}..
{MAPn} in PROGRAM, ARGS, --cwd and --env values are replaced by the same guest paths (--no-subst turns that off).
The tool may write only the mapped directories, the device prefix and the state's tmp/ (Landlock, the launch's own
write boundary). Files it writes are owned by the invoking user.
"""
import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

EXIT_TIMEOUT, EXIT_EXEC, EXIT_NOT_RUNNABLE, EXIT_NOT_FOUND = 124, 125, 126, 127
SYSTEM_ROOT = '/Volumes/SystemRoot'
GUEST_RE = re.compile(r'^/[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
AUTO_PREFIX = 'fl-'                    # --map HOST: /fl-<16 hex>, keyed by the resolved host path
SUBST_RE = re.compile(r'\{MAP(\d*)\}')
# what the tool inherits from the launch's app environment: the runtime roots, the device identity, the Darling
# launch keys and the home. Nothing about the display, UI observer, daemons or the app.
ENV_KEYS = ('DYLD_ROOT_PATH', 'IPHONE_SIMULATOR_ROOT', 'SIMULATOR_ROOT', 'HOME', 'CFFIXED_USER_HOME', 'TMPDIR', 'PATH',
            '__CFPREFERENCES_AVOID_DAEMON', '__mldr_host_profile', '__mldr_sockpath', '__mldr_tpidrro_emulation',
            '__mldr_vchroot', 'XPC_SIMULATOR_LAUNCHD_NAME')
DEFAULT_SLOTS = 8


class ExecError(Exception):
    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code


def say(msg):
    sys.stderr.write('frostline exec: %s\n' % msg)
    sys.stderr.flush()


def parse(argv):
    ap = argparse.ArgumentParser(prog='frostline exec', description=__doc__.split('\n\n')[0])
    ap.add_argument('--map', action='append', default=[], metavar='HOST[:/GUEST]',
                    help='show host directory HOST at /GUEST; without :/GUEST exec picks a unique name (/fl-<hash>)')
    ap.add_argument('--same-path', action='append', default=[], metavar='HOST[=GUEST]',
                    help='lab 3 v58: show host directory HOST at its own absolute path inside the device (an identity map, '
                         'read-only); HOST=GUEST shows HOST at the absolute path GUEST (a staged copy at its original path)')
    ap.add_argument('--same-path-rw', action='store_true', help='the --same-path directories are writable too (Landlock)')
    ap.add_argument('--env', action='append', default=[], metavar='K=V', help='extra environment for the tool')
    ap.add_argument('--timeout', type=float, default=0, help='kill the tool after S seconds (exit 124); 0 = none')
    ap.add_argument('--cwd', help='working directory: a mapped guest path (default: the first map, else a scratch dir)')
    ap.add_argument('--up', nargs='?', const='settings', metavar='APP',
                    help='no device up: start one with this app first (default Settings) and leave it up')
    ap.add_argument('--json', action='store_true', help='one JSON summary line on stderr after the tool ends')
    ap.add_argument('--report', help='write the JSON summary to this file')
    ap.add_argument('--diag', help="keep Darling's own diagnostics in this file (default: kept only when the tool fails)")
    ap.add_argument('--tls-guard', action='store_true', help='insert the launch TLS guard (as apps get; prints one stderr line)')
    ap.add_argument('--no-subst', action='store_true', help='leave {MAP} / {MAPn} in PROGRAM, ARGS, --cwd and --env as they are')
    ap.add_argument('--umask', type=lambda v: int(v, 8), help='the tool\'s umask (octal; the installed client passes 000 so the '
                    'caller can remove what the tool writes)')
    ap.add_argument('--check', action='store_true', help='exit 0 if a device is up and ready for exec, else 125; runs nothing')
    ap.add_argument('--cleanup', metavar='DIR', help=argparse.SUPPRESS)   # the installed client's staging dir (frostline_client.py)
    ap.add_argument('program', nargs='?')
    ap.add_argument('args', nargs=argparse.REMAINDER)
    if argv[:1] == ['--']:
        argv = argv[1:]
    a = ap.parse_args(argv)
    if a.args[:1] == ['--']:
        a.args = a.args[1:]
    if not a.program and not a.check and not a.cleanup:
        ap.error('PROGRAM is required (or --check)')
    return a


def device_session(fl, up_app):
    s = fl.read_session()
    if (not s or s.get('state') != 'ready' or not fl.supervisor_alive(s)) and up_app:
        t0 = time.time()
        r = subprocess.run([sys.executable, '-B', str(Path(fl.__file__).resolve()), 'up', up_app, '--json'],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if r.returncode != 0:
            raise ExecError(EXIT_EXEC, 'could not start a device (frostline up %s exited %d): %s'
                            % (up_app, r.returncode, (r.stdout or '').strip()[-300:]))
        s = fl.read_session()
        if s is not None:
            s = dict(s, exec_up_s=round(time.time() - t0, 2))
    if not s or not fl.supervisor_alive(s):
        raise ExecError(EXIT_EXEC, 'no device is up%s: run `frostline up APP` (any app, e.g. settings) first, or pass --up'
                        % (' (device %s)' % fl.DEVICE if fl.DEVICE else ''))
    if s.get('state') != 'ready':
        raise ExecError(EXIT_EXEC, 'the device is %s, not ready' % s.get('state'))
    return s


def launch_record(s):
    rec = json.loads((Path(s['app_run']) / 'result.json').read_text())['launch']
    mldr = next((a for a in rec['argv'] if a.endswith('/mldr')), None)
    if not mldr or not os.access(mldr, os.X_OK):
        raise ExecError(EXIT_EXEC, 'the launch record names no mldr')
    return rec['env'], mldr


def donor_pid(prefix, mldr):
    """the device's DisplayHost (stage two): its bootstrap port is the registry every app of this device inherits"""
    for rel in ('frames/provider-stage-pid.txt', 'device/host-stage-pid.txt'):
        try:
            pid = int((Path(prefix) / rel).read_text().strip())
            exe = os.path.realpath('/proc/%d/exe' % pid)
            argv0 = open('/proc/%d/cmdline' % pid, 'rb').read().split(b'\0')[0]
        except (OSError, ValueError, IndexError):
            continue
        # an mldr image (its argv shows the Darwin argv: PREFIX/bin/DisplayHost)
        if exe == os.path.realpath(mldr) and argv0.endswith(b'/bin/DisplayHost'):
            return pid
    return None


def auto_guest(host_path):
    """the guest name exec gives --map HOST: one per resolved host path, the same on every call"""
    return '/' + AUTO_PREFIX + hashlib.sha256(str(host_path).encode()).hexdigest()[:16]


def split_map(spec):
    """HOST:/GUEST -> (HOST, /GUEST); HOST or HOST: -> (HOST, None) (exec names it). A HOST whose own name holds ':/'
    must use the explicit form."""
    host, sep, guest = spec.rpartition(':')
    if sep and host and guest.startswith('/'):
        return host, guest
    if sep and host and not guest:
        return host, None
    return spec, None


class Maps:
    """--map HOST:/GUEST as links PREFIX/GUEST -> /Volumes/SystemRoot/HOST. A per-GUEST lock file held shared by every
    exec using it; the link is replaced or removed only when nobody holds it (all under one prefix mutex). The last
    user removes the link and its lock file; links a killed exec left are swept the next time maps are taken."""

    def __init__(self, prefix, specs):
        self.prefix, self.items, self.held = Path(prefix), [], []
        for spec in specs:
            host, guest = split_map(spec)
            if not host:
                raise ExecError(EXIT_EXEC, '--map wants HOST or HOST:/GUEST, got %r' % spec)
            if guest is None:
                guest = auto_guest(Path(host).expanduser().resolve())
            elif guest[1:].startswith(AUTO_PREFIX) and guest != auto_guest(Path(host).expanduser().resolve()):
                raise ExecError(EXIT_EXEC, '--map guest names starting /%s are exec\'s own (--map HOST picks one), got %r'
                                % (AUTO_PREFIX, guest))
            if not GUEST_RE.match(guest):
                raise ExecError(EXIT_EXEC, '--map guest path must be one top-level name like /work, got %r' % guest)
            hp = Path(host).expanduser().resolve()
            try:
                os.listdir(hp)
            except FileNotFoundError:
                raise ExecError(EXIT_EXEC, '--map host directory %s does not exist' % hp)
            except NotADirectoryError:
                raise ExecError(EXIT_EXEC, '--map %s is not a directory' % hp)
            except PermissionError:
                raise ExecError(EXIT_EXEC, '--map %s: %s' % (hp, unreadable_why(hp)))
            if any(g == guest for _, g in self.items):
                raise ExecError(EXIT_EXEC, '--map %s given twice' % guest)
            self.items.append((hp, guest))
        self.lockdir = self.prefix / '.frostline-exec'

    def guests(self):
        return [g for _, g in self.items]

    def _sweep(self):
        """under the mutex: links whose lock nobody holds (an exec killed before its cleanup) and their lock files"""
        swept = []
        for lf in self.lockdir.glob('*.lock'):
            if lf.name == 'maps.lock':
                continue
            name = lf.name[:-len('.lock')]
            if any(g[1:] == name for _, g in self.items):
                continue   # taken below in the normal way
            try:
                lk = os.open(lf, os.O_RDWR | os.O_CLOEXEC)
            except OSError:
                continue
            try:
                fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(lk)
                continue   # in use
            link = self.prefix / name
            try:
                if link.is_symlink() and os.readlink(link).startswith(SYSTEM_ROOT + '/'):
                    link.unlink()
                    swept.append('/' + name)
                lf.unlink()
            except OSError:
                pass
            os.close(lk)
        return swept

    def _mutex(self):
        self.lockdir.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.lockdir / 'maps.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def __enter__(self):
        if not self.items:
            return self
        m = self._mutex()
        try:
            self.swept = self._sweep()
            for hp, guest in self.items:
                link, target = self.prefix / guest[1:], SYSTEM_ROOT + str(hp)
                lk = os.open(self.lockdir / (guest[1:] + '.lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
                if os.path.lexists(link):
                    cur = os.readlink(link) if link.is_symlink() else None
                    if cur is None or not cur.startswith(SYSTEM_ROOT + '/'):
                        os.close(lk)
                        raise ExecError(EXIT_EXEC, '--map %s: the device already has %s (not an exec map)' % (guest, guest))
                    if cur != target:
                        try:
                            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except OSError:
                            os.close(lk)
                            raise ExecError(EXIT_EXEC, '--map %s: a running exec maps %s to %s; use another guest name'
                                            % (guest, guest, cur[len(SYSTEM_ROOT):]))
                        os.unlink(link)
                if not os.path.lexists(link):
                    os.symlink(target, link)
                fcntl.flock(lk, fcntl.LOCK_SH)
                self.held.append((lk, link))
        finally:
            os.close(m)
        return self

    def __exit__(self, *exc):
        if not self.held:
            return False
        m = self._mutex()
        try:
            for lk, link in self.held:
                fcntl.flock(lk, fcntl.LOCK_UN)
                try:
                    fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if link.is_symlink():
                        link.unlink()
                    # every open of a lock file is under this mutex, so nobody can be about to lock this one
                    (self.lockdir / (link.name + '.lock')).unlink()
                except OSError:
                    pass   # another exec still uses it
                os.close(lk)
        finally:
            os.close(m)
        return False

    def host_of(self, guest_path):
        for hp, guest in self.items:
            if guest_path == guest or guest_path.startswith(guest + '/'):
                return str(hp) + guest_path[len(guest):]
        return None


SAME_REFUSE = ('/Volumes', '/System', '/usr', '/bin', '/sbin', '/Library', '/Applications', '/dev', '/private/var/db')


class SamePaths:
    """lab 3 v58 (L3-0317): --same-path HOST[=GUEST]: HOST at the absolute path GUEST (default HOST itself) inside the device: a
    link PREFIX/GUEST -> /Volumes/SystemRoot/HOST, its missing parent directories made in the device prefix. Test bundles read
    what was compiled into them at its build path (SwiftPM's Bundle.module, a project's source directory); the Mac simulator
    shares the Mac's file system, this device does not. Links are reference-counted like --map (a lock file each, the last user
    removes the link and the directories it made); a guest that is already something else in the device is refused."""

    def __init__(self, prefix, specs):
        self.prefix, self.items, self.held, self.made = Path(prefix).resolve(), [], [], []
        for spec in specs:
            host, sep, guest = spec.partition('=')
            hp = Path(host).expanduser().resolve()
            guest = os.path.normpath(guest) if sep else str(hp)
            if not guest.startswith('/') or guest == '/' or '..' in guest.split('/'):
                raise ExecError(EXIT_EXEC, '--same-path guest must be an absolute path, got %r' % guest)
            if any(guest == r or guest.startswith(r + '/') for r in SAME_REFUSE):
                raise ExecError(EXIT_EXEC, '--same-path %s: that path belongs to the runtime' % guest)
            if not hp.is_dir():
                raise ExecError(EXIT_EXEC, '--same-path host directory %s does not exist' % hp)
            if guest not in [g for _, g in self.items]:
                self.items.append((hp, guest))
        self.lockdir = self.prefix / '.frostline-exec'

    def _mutex(self):
        self.lockdir.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.lockdir / 'maps.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    @staticmethod
    def _key(guest):
        return 'same-' + hashlib.sha256(guest.encode()).hexdigest()[:16]

    def _inside(self, p):
        r = os.path.realpath(p)
        return r == str(self.prefix) or r.startswith(str(self.prefix) + '/')

    def __enter__(self):
        if not self.items:
            return self
        m = self._mutex()
        try:
            for hp, guest in self.items:
                link, target = self.prefix / guest.lstrip('/'), SYSTEM_ROOT + str(hp)
                # every existing ancestor must resolve inside the prefix (a prefix link to the host would escape)
                anc = link.parent
                while not os.path.lexists(anc):
                    anc = anc.parent
                if not self._inside(anc):
                    raise ExecError(EXIT_EXEC, '--same-path %s: %s leads out of the device' % (guest, '/' + str(anc.relative_to(self.prefix))))
                key = self._key(guest)
                lk = os.open(self.lockdir / (key + '.lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
                if os.path.lexists(link):
                    cur = os.readlink(link) if link.is_symlink() else None
                    if cur != target:
                        os.close(lk)
                        raise ExecError(EXIT_EXEC, '--same-path %s: the device already has %s%s' % (
                            guest, guest, (' (a link to %s)' % cur) if cur else ''))
                else:
                    made, d = [], link.parent
                    while not os.path.lexists(d):
                        made.append(d)
                        d = d.parent
                    for d in reversed(made):
                        os.mkdir(d, 0o755)
                    os.symlink(target, link)
                    (self.lockdir / (key + '.made')).write_text(json.dumps([str(x) for x in made]))
                fcntl.flock(lk, fcntl.LOCK_SH)
                self.held.append((lk, link, key))
        finally:
            os.close(m)
        return self

    def __exit__(self, *exc):
        if not self.held:
            return False
        m = self._mutex()
        try:
            for lk, link, key in self.held:
                fcntl.flock(lk, fcntl.LOCK_UN)
                try:
                    fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if link.is_symlink():
                        link.unlink()
                    made = self.lockdir / (key + '.made')
                    if made.exists():
                        for d in json.loads(made.read_text()):   # deepest first; only directories that are empty again
                            try:
                                os.rmdir(d)
                            except OSError:
                                break
                        made.unlink()
                    (self.lockdir / (key + '.lock')).unlink()
                except OSError:
                    pass   # another exec still uses it
                os.close(lk)
        finally:
            os.close(m)
        return False

    def host_of(self, guest_path):
        for hp, guest in self.items:
            if guest_path == guest or guest_path.startswith(guest + '/'):
                return str(hp) + guest_path[len(guest):]
        return None


def substitute(a, specs):
    """{MAP} / {MAP0}..{MAPn} -> the guest paths of the --map list (before the maps are taken, so PROGRAM resolves)"""
    guests = [g for _, g in specs]

    def one(v):
        def put(m):
            i = int(m.group(1) or 0)
            if i >= len(guests):
                raise ExecError(EXIT_EXEC, '%s: there are only %d --map entries' % (m.group(0), len(guests)))
            return guests[i]
        return SUBST_RE.sub(put, v)
    a.program = one(a.program)
    a.args = [one(x) for x in a.args]
    if a.cwd:
        a.cwd = one(a.cwd)
    a.env = [one(x) for x in a.env]


def unreadable_why(path):
    """why `path` cannot be used by the user exec runs as (the installed kit's service user, not the caller)"""
    import getpass
    who = getpass.getuser()
    p = Path(path)
    for d in list(reversed(p.parents)) + [p]:
        try:
            os.stat(d)
        except PermissionError:
            break
        if d != p and not os.access(d, os.X_OK):
            return ('the %s user that runs Frostline cannot enter %s (a mode-750 home?); run it through the `frostline` '
                    'command, which stages it, or put it under /var/tmp' % (who, d))
    return 'not readable by the %s user that runs Frostline; put it under /var/tmp or make it readable' % who


def resolve_program(prog, maps, prefix, env, same=None):
    """PROGRAM as a host path for mldr: a mapped guest path, a runtime path (/usr/..., /System/...) or a host file"""
    cands = []
    if prog.startswith('/'):
        mapped = maps.host_of(prog) or (same.host_of(prog) if same is not None else None)
        if mapped:
            cands.append(mapped)
        else:
            root = env.get('DYLD_ROOT_PATH', '')
            if root.startswith(SYSTEM_ROOT + '/'):
                cands.append(root[len(SYSTEM_ROOT):] + prog)
            cands += [str(Path(prefix)) + prog, prog]
    else:
        cands.append(str(Path(prog).resolve()))
    path = next((c for c in cands if os.path.isfile(c)), None)
    if path is None:
        for c in cands:   # there but out of reach is not "not found"
            try:
                os.stat(c)
            except PermissionError:
                raise ExecError(EXIT_EXEC, '%s: %s' % (prog, unreadable_why(c)))
            except OSError:
                pass
        raise ExecError(EXIT_NOT_FOUND, '%s: not found (looked at %s)' % (prog, ', '.join(cands)))
    try:
        with open(path, 'rb') as f:
            head = f.read(8)
    except PermissionError:
        raise ExecError(EXIT_EXEC, '%s: %s' % (prog, unreadable_why(path)))
    if head[:4] == b'\xcf\xfa\xed\xfe':
        if head[4:8] != b'\x0c\x00\x00\x01':
            raise ExecError(EXIT_NOT_RUNNABLE, '%s: a Mach-O, but not arm64' % prog)
    elif head[:4] not in (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf'):
        raise ExecError(EXIT_NOT_RUNNABLE, '%s: not a Mach-O executable' % prog)
    return path


def slot(statedir, timeout):
    """at most FROSTLINE_EXEC_SLOTS (default 8) tools per device run at once; more wait for a free slot"""
    n = max(1, int(os.environ.get('FROSTLINE_EXEC_SLOTS', DEFAULT_SLOTS)))
    d = Path(statedir) / 'exec-slots'
    d.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    while True:
        for i in range(n):
            fd = os.open(d / ('%d.lock' % i), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd, i, round(time.monotonic() - t0, 3)
            except OSError:
                os.close(fd)
        if timeout and time.monotonic() - t0 > timeout:
            raise ExecError(EXIT_TIMEOUT, 'no free exec slot within %.0f s (%d slots busy)' % (timeout, n))
        time.sleep(0.05)


def activity(fl):
    try:
        p = Path(fl.STATE) / getattr(fl, 'EXEC_ACTIVITY', 'exec-activity')
        p.touch()
        os.utime(p)
    except OSError:
        pass


def load_guard(fl):
    home = Path(fl.CANON).resolve().parent
    for p in (home / 'infra/runtime-verdict10/arm-cpu-query/source_guard.py', home.parent / 'runtime/arm-cpu-query/source_guard.py'):
        if p.is_file():
            spec = importlib.util.spec_from_file_location('frostline_exec_source_guard', p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    raise ExecError(EXIT_EXEC, 'the kit has no Landlock guard (arm-cpu-query/source_guard.py)')


def children_of(root):
    pp = {}
    for p in os.listdir('/proc'):
        if p.isdigit():
            try:
                pp[int(p)] = int(open('/proc/%s/stat' % p).read().rsplit(')', 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                pass
    out, todo = [], [root]
    while todo:
        cur = todo.pop()
        for c, par in pp.items():
            if par == cur and c not in out:
                out.append(c)
                todo.append(c)
    return out


def tee(src, dst, path):
    """copy the tool's output to our own stream and to a file, byte for byte (frostline test --headless parses the file)"""
    import threading

    def pump():
        with open(path, 'wb') as f:
            while True:
                b = os.read(src.fileno(), 65536)
                if not b:
                    break
                f.write(b)
                f.flush()   # lab 3 v58: the headless hang stop reads this file while the tool runs
                try:
                    dst.write(b)
                    dst.flush()
                except (OSError, ValueError):
                    pass
    t = threading.Thread(target=pump, daemon=True)
    t.start()
    return t


def kill_exact(pids):
    for p in pids:
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass


def main(argv, fl):
    t_start = time.time()
    rep = {'ok': False, 'cmd': 'exec'}
    try:
        a = parse(argv)
    except SystemExit as e:
        return 0 if not e.code else EXIT_EXEC
    rc = EXIT_EXEC
    try:
        if a.cleanup:
            rc = cleanup(a.cleanup)
        elif a.check:
            rc = check(a, fl, rep)
        else:
            rc = run(a, fl, rep, t_start)
    except ExecError as e:
        say(str(e))
        rep.update(error=str(e))
        rc = e.code
    except Exception as e:   # never a traceback: one line and 125 (v50)
        msg = 'internal error: %s: %s' % (type(e).__name__, e)
        say(msg)
        rep.update(error=msg)
        rc = EXIT_EXEC
    rep.update(exit=rc, wall_s=round(time.time() - t_start, 3))
    if a.report:
        try:
            Path(a.report).write_text(json.dumps(rep, indent=1) + '\n')
        except OSError as e:
            say('--report: %s' % e)
    if a.json:
        sys.stderr.write(json.dumps(rep, separators=(',', ':')) + '\n')
    return rc


def check(a, fl, rep):
    """--check: the device is up, ready, and its launch record names an mldr (what exec needs); runs nothing"""
    s = device_session(fl, a.up)
    launch_record(s)
    rep.update(device=fl.DEVICE or 'default', session=s.get('id'), app=(s.get('app') or {}).get('display'), ready=True,
               prefix=s.get('prefix'))
    if not a.json:
        sys.stdout.write('ready: device %s, session %s\n' % (fl.DEVICE or 'default', s.get('id')))
    rep['ok'] = True
    return 0


STAGE_RE = re.compile(r'^/var/tmp/frostline-exec-\d+/[A-Za-z0-9._-]+$')


def cleanup(d):
    """the installed client's staging dir: remove what the service user created there (the client removes the rest)"""
    import shutil
    real = os.path.realpath(d)
    if not STAGE_RE.match(real):
        raise ExecError(EXIT_EXEC, '--cleanup only takes a staging dir of the frostline command (/var/tmp/frostline-exec-UID/NAME)')
    for root, dirs, files in os.walk(real, topdown=False):
        for n in files + dirs:
            p = os.path.join(root, n)
            try:
                if os.lstat(p).st_uid == os.getuid():
                    shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
            except OSError:
                pass
    return 0


def run(a, fl, rep, t_start, capture=None, watchdog=None):
    s = device_session(fl, a.up)
    prefix = s['prefix']
    env0, mldr = launch_record(s)
    st = Path(fl.R)
    scratch = st / 'tmp' / 'frostline-exec'
    scratch.mkdir(parents=True, exist_ok=True)
    tag = '%d-%d' % (int(t_start * 1000), os.getpid())
    env = {k: env0[k] for k in ENV_KEYS if k in env0}
    env.update({k: v for k, v in env0.items() if k.startswith('SIMULATOR_')})
    env['OS_ACTIVITY_MODE'] = 'disable'
    if env0.get('LINUX_CHILD_CFPREFS_DAEMON') == '1':   # lab 3 v55 L3-0308: the device's cfprefsd, as launcher.c gives the app child
        env.pop('__CFPREFERENCES_AVOID_DAEMON', None)
    cache = env0.get('LINUX_CHILD_DYLD_CACHE_DIR')
    if cache and cache.startswith(SYSTEM_ROOT + '/'):   # as launcher.c gives the app child
        env.update(DYLD_SHARED_CACHE_DIR=cache, DYLD_SHARED_REGION='private')
    if a.tls_guard and env0.get('LINUX_CHILD_TLS_GUARD'):
        env['DYLD_INSERT_LIBRARIES'] = env0['LINUX_CHILD_TLS_GUARD']
    donor = donor_pid(prefix, mldr)
    if donor:
        env['DARLING_BOOTSTRAP_DONOR_PID'] = str(donor)   # L3-0272
    diag = Path(a.diag).resolve() if a.diag else scratch / (tag + '.darling.log')
    env['DARLING_DIAG_FILE'] = str(diag)                  # L3-0271
    maps = Maps(prefix, a.map)
    same = SamePaths(prefix, getattr(a, 'same_path', None) or [])
    if not a.no_subst:
        substitute(a, maps.items)
    for i, g in enumerate(maps.guests()):   # v50: the tool learns where its maps are
        env['FROSTLINE_MAP%d' % i] = g
        if i == 0:
            env['FROSTLINE_MAP'] = g
    for kv in a.env:
        k, sep, v = kv.partition('=')
        if not sep or not k:
            raise ExecError(EXIT_EXEC, '--env wants K=V, got %r' % kv)
        env[k] = v
    rep.update(device=fl.DEVICE or 'default', session=s.get('id'), app=(s.get('app') or {}).get('display'),
               donor_pid=donor, program=a.program, maps=a.map, guests={str(hp): g for hp, g in maps.items},
               diag=str(diag), exec_up_s=s.get('exec_up_s'))
    if same.items:
        rep['same_paths'] = {g: str(hp) for hp, g in same.items}
    with maps, same:
        if getattr(maps, 'swept', None):
            rep['swept'] = maps.swept
        host_prog = resolve_program(a.program, maps, prefix, env, same)
        if a.cwd:
            cwd = maps.host_of(a.cwd)
            if not cwd or not os.path.isdir(cwd):
                raise ExecError(EXIT_EXEC, '--cwd %s is not a mapped directory' % a.cwd)
        elif maps.items:
            cwd = str(maps.items[0][0])
        else:
            cwd = str(scratch)
        outputs = sorted({str(hp) for hp, _ in maps.items} | {str(st / 'tmp'), str(Path(prefix).parent)}
                         | ({str(hp) for hp, _ in same.items} if getattr(a, 'same_path_rw', False) else set())
                         | ({str(diag.parent)} if a.diag else set()))
        guard = load_guard(fl)
        slot_fd, slot_i, slot_wait = slot(fl.STATE, a.timeout)
        rep.update(slot=slot_i, slot_wait_s=slot_wait, landlock=outputs)
        activity(fl)   # canon4.25 goal 6: an exec-host device's idle clock restarts (and while the slot is held it never ends)
        try:
            libc = __import__('ctypes').CDLL(None, use_errno=True)
            libc.prctl(36, 1, 0, 0, 0)   # PR_SET_CHILD_SUBREAPER: the tool's orphans come back here to be killed by PID

            def confine():
                if a.umask is not None:
                    os.umask(a.umask)
                guard.restrict(outputs)
            t0 = time.monotonic()
            pipe = subprocess.PIPE if capture else None
            proc = subprocess.Popen([mldr, host_prog] + list(a.args), env=env, cwd=cwd, preexec_fn=confine,
                                    close_fds=True, stdout=pipe, stderr=pipe)
            rep['pid'] = proc.pid
            if watchdog:
                watchdog(proc)
            tees = [tee(proc.stdout, sys.stdout.buffer, Path(capture) / 'stdout.log'),
                    tee(proc.stderr, sys.stderr.buffer, Path(capture) / 'stderr.log')] if capture else []
            forwarded = {}

            def forward(signum, _frame):
                forwarded[signum] = forwarded.get(signum, 0) + 1
                try:
                    proc.send_signal(signum)
                except OSError:
                    pass
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
                signal.signal(sig, forward)
            timed_out = False
            try:
                status = proc.wait(timeout=a.timeout or None)
            except subprocess.TimeoutExpired:
                timed_out = True
                victims = [proc.pid] + children_of(proc.pid)
                kill_exact(victims)
                status = proc.wait()
                rep['killed'] = victims
            for t in tees:
                t.join(10)
            rep['tool_s'] = round(time.monotonic() - t0, 3)
            left = children_of(os.getpid())
            if left:   # descendants the tool left behind (reparented to this subreaper): exact PIDs only
                kill_exact(left)
                for _ in range(40):
                    try:
                        while os.waitpid(-1, os.WNOHANG)[0] > 0:
                            pass
                    except ChildProcessError:
                        break
                    if not children_of(os.getpid()):
                        break
                    time.sleep(0.05)
                rep['leftover_killed'] = left
        finally:
            activity(fl)
            os.close(slot_fd)
    keep_diag = bool(a.diag)
    if timed_out:
        rc = EXIT_TIMEOUT
        say('%s timed out after %.0f s; killed pid %s; Darling log %s' % (a.program, a.timeout, ' '.join(map(str, rep['killed'])), diag))
        keep_diag = True
    elif status < 0:
        rc = 128 - status
        try:
            name = signal.Signals(-status).name
        except ValueError:
            name = 'signal %d' % -status
        say('%s died of %s (exit %d); Darling log %s' % (a.program, name, rc, diag))
        keep_diag = True
    else:
        rc = status
        if rc != 0:
            keep_diag = True
    if not keep_diag:
        try:
            diag.unlink()
        except OSError:
            pass
        rep['diag'] = None
    rep['ok'] = rc == 0
    return rc


# lab 3 v62 (L3-0341): the test frameworks (Apple files of the build's platform directory, e.g. its XCTest.framework) are never
# shown at their build path: the device's XCTest is the one `frostline setup --derive` made, and an rpath that reached the build's
# copy first would load a second XCTest (the build stream found Open Habit's and Wikipedia's records listing the build's
# XCTest.framework and the platform directory itself). Nothing under a *.platform/Developer directory or an Xcode.app is mapped.
TEST_FRAMEWORKS = ('XCTest', 'XCTestCore', 'XCTestSupport', 'XCTAutomationSupport', 'XCUIAutomation', 'XCUnit', 'Testing',
                   'XCTestSwiftSupport', '_Testing_Foundation', '_Testing_CoreGraphics', '_Testing_UIKit', '_Testing_CoreImage')


def apple_test_path(v):
    leaf = v.rstrip('/').rsplit('/', 1)[-1]
    if leaf.endswith('.framework') and leaf[:-len('.framework')] in TEST_FRAMEWORKS:
        return True
    return any(x in v for x in ('.platform/Developer/', '/Xcode.app/', '.app/Contents/Developer/', '/Developer/Library/Frameworks/',
                                '/Developer/Library/PrivateFrameworks/', '/Developer/usr/lib/'))


BUILT_PATH = re.compile(rb'(/[\x21-\x7e]{1,500}?\.(?:bundle|xctest|framework|app|resources))(?=[\x00/])')


def compiled_paths(root, limit=64):
    """lab 3 v58 (L3-0317): absolute host paths compiled into the Mach-O files of a test products directory: what a test reads
    at its build path (SwiftPM's resource accessor names <build dir>/<Package>_<Target>.bundle). Directories only, deduplicated."""
    out = []
    files = []
    for p in sorted(Path(root).rglob('*')):
        try:
            if p.is_file() and not p.is_symlink() and p.stat().st_size < (256 << 20):
                with open(p, 'rb') as f:
                    if f.read(4) in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe'):
                        files.append(p)
        except OSError:
            continue
        if len(files) > 400:
            break
    for p in files:
        try:
            data = p.read_bytes()
        except OSError:
            continue
        for m in BUILT_PATH.finditer(data):
            v = m.group(1).decode('ascii', 'replace')
            if v.startswith(('/System/', '/usr/', '/Library/', '/Applications/', '/Volumes/', '/private/', '/dev/')) or '%' in v:
                continue
            if apple_test_path(v):   # lab 3 v62 (L3-0341)
                continue
            if v not in out:
                out.append(v)
            if len(out) >= limit:
                return out
    return out


def same_path_specs(root, testroot, aliases, extra, scan=None):
    """--same-path specs for a test run: the products and test root at their own paths, every directory compiled into the
    bundle's binaries that exists on this host (through the client's staging aliases ORIG=STAGED), and --same-path ones."""
    def host_for(guest):
        for orig, staged in aliases:
            if guest == orig or guest.startswith(orig.rstrip('/') + '/'):
                return staged.rstrip('/') + guest[len(orig.rstrip('/')):]
        return guest
    specs, seen = [], set()

    def add(host, guest):
        g = os.path.normpath(guest)
        if g in seen or any(g == r or g.startswith(r + '/') for r in SAME_REFUSE):
            return
        try:
            if not os.path.isdir(host):
                return
        except OSError:
            return
        # a guest inside one already shown is covered by it; a guest above one replaces it
        if any(g.startswith(x + '/') for x in seen):
            return
        for x in [x for x in seen if x.startswith(g + '/')]:
            seen.discard(x)
            specs[:] = [sp for sp in specs if sp.split('=', 1)[1] != x]
        seen.add(g)
        specs.append('%s=%s' % (host, g))
    for orig, staged in aliases:
        add(staged, orig)
    for d in (testroot, root):
        add(str(d), str(d))
    found = []
    for r in (scan or [root]):
        found += [v for v in compiled_paths(r) if v not in found]
    for v in found:
        add(host_for(v), v)
    for e in extra:
        h, sep, g = e.partition('=')
        # lab 3 v62 (L3-0338): a --same-path the user named is refused when it is missing or the service user cannot read it
        # (it was dropped without a word: Wikipedia's source folder under a mode-750 home, 2 tests failed, MEASURED by the build
        # stream), as the products check refuses unreadable products
        hp = os.path.expanduser(h)
        try:
            ok = os.path.isdir(hp) and os.access(hp, os.R_OK | os.X_OK)
            exists = ok or os.path.exists(hp)
        except OSError:
            ok, exists = False, False
        if not ok:
            if not exists:
                try:
                    os.stat(hp)
                    exists = True
                except PermissionError:
                    exists = True
                except OSError:
                    pass
            if not exists:
                why = 'no such directory'
            else:
                import getpass
                closed = next((str(d) for d in list(reversed(Path(hp).parents)) + [Path(hp)]
                               if not os.access(d, os.X_OK)), hp)
                why = ('the %s user that runs Frostline cannot read %s; make every parent o+x and the folder a+rX, or copy it '
                       'under /var/tmp and pass --same-path COPY=%s' % (getpass.getuser(), closed, os.path.abspath(hp)))
            raise ExecError(EXIT_EXEC, '--same-path %s: %s' % (h, why))
        add(hp, g if sep else str(Path(hp).resolve()))
    return specs


def test_main(argv, fl):
    """frostline test --headless TARGET: a logic-test bundle (no host app) run by Xcode's xctest agent through exec on the
    up device. TARGET = the products directory, its .xctestrun or the .xctest. Hosted and UI test bundles need the app:
    plain `frostline test`. Exit 0 = every test passed; 1 = a failure or crash; 124/125/126/127 as exec."""
    import plistlib
    import tempfile
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import frostline_test as FT
    ap = argparse.ArgumentParser(prog='frostline test --headless')
    ap.add_argument('--headless', action='store_true', required=True)
    ap.add_argument('target')
    ap.add_argument('--xctestrun')
    ap.add_argument('--target', dest='target_name', help='TestTarget (BlueprintName) when the .xctestrun has several')
    ap.add_argument('--only', action='append', default=[], help='Class or Class/method (repeatable): xctest -XCTest')
    ap.add_argument('--junit', help='JUnit XML output path')
    ap.add_argument('--timeout', type=float, default=900)
    ap.add_argument('--up', nargs='?', const='settings', metavar='APP')
    ap.add_argument('--json', action='store_true', help='the summary JSON (exec + results) as the last stderr line')
    ap.add_argument('--same-path', action='append', default=[], metavar='HOST[=GUEST]',
                    help='lab 3 v58: also show this host directory at its own path (e.g. the project source directory a test reads)')
    ap.add_argument('--no-same-path', action='store_true', help='lab 3 v58: no identity maps (the products are seen only at their map)')
    ap.add_argument('--path-alias', action='append', default=[], help=argparse.SUPPRESS)   # ORIG=STAGED (the installed client)
    ap.add_argument('--test-hang', type=int, default=150, help='lab 3 v58: a test with no result line after this many seconds is '
                    'stopped and counts as crashed; the run relaunches with the tests not yet run (0 = off)')
    ap.add_argument('--max-iterations', type=int, default=6, help='lab 3 v58: relaunches after a crash or hang')
    ap.add_argument('--no-progress-retries', type=int, default=2, metavar='N',
                    help='lab 3 v62: relaunch up to N times in a row when an iteration started no new test')
    ap.add_argument('--keep-products', action='store_true', help=argparse.SUPPRESS)   # hosted runs only (no copy here)
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if not e.code else EXIT_EXEC
    src = Path(a.target).expanduser().resolve()
    xr = Path(a.xctestrun).resolve() if a.xctestrun else (src if src.suffix == '.xctestrun' else None)
    if xr is None and src.is_dir() and src.suffix != '.xctest':
        found = sorted(p for p in src.glob('*.xctestrun') if not p.name.startswith('._'))
        if len(found) != 1:
            say('pass --xctestrun FILE (found %d .xctestrun files in %s)' % (len(found), src))
            return EXIT_EXEC
        xr = found[0]
    env, args = {}, []
    if xr:
        ts = list(FT._targets(plistlib.load(open(xr, 'rb'))))
        if a.target_name:
            ts = [t for t in ts if t['BlueprintName'] == a.target_name]
        logic = [t for t in ts if not t.get('IsAppHostedTestBundle') and not t.get('UITargetAppPath')]
        if len(logic) != 1:
            say('choose one logic-test target with --target (logic: %s; hosted ones need `frostline test` without --headless)'
                % ', '.join(t['BlueprintName'] for t in logic) or '-')
            return EXIT_EXEC
        t = logic[0]
        bundle, _ = FT._resolve(xr.parent, t['TestBundlePath'])
        root = bundle.parent
        env.update({k: v for k, v in t.get('EnvironmentVariables', {}).items() if k not in FT.DROP_ENV})
        env.update(t.get('TestingEnvironmentVariables', {}))
        args += list(t.get('CommandLineArguments', []))
        name = t['BlueprintName']
    else:
        if src.suffix != '.xctest' or not src.is_dir():
            say('%s: not a products directory, .xctestrun or .xctest' % src)
            return EXIT_EXEC
        bundle, root, name = src, src.parent, src.stem
        env['DYLD_FRAMEWORK_PATH'] = '__TESTROOT__:__PLATFORMS__/iPhoneSimulator.platform/Developer/Library/Frameworks'
        env['DYLD_LIBRARY_PATH'] = '__TESTROOT__:__PLATFORMS__/iPhoneSimulator.platform/Developer/usr/lib'
    recipe = json.loads((Path(fl.CANON) / 'core.json').read_text())
    pick = (recipe.get('additions_xct') or {}).get('path')
    plat = Path(pick.replace('${STATE}', str(fl.R))) / 'resources' if pick else None
    if not plat or not (plat / 'Developer/Library/Xcode/Agents/xctest').is_file():
        say('XCTest needs the Xcode XCTest files: frostline setup --derive --xctest-platform DIR')
        return EXIT_EXEC
    dar = lambda p: SYSTEM_ROOT + str(p)

    testroot = xr.parent if xr else root

    def troot(m):   # __TESTROOT__/<rel>: as laid out, or flattened next to the bundle (frostline_test._resolve)
        rel = (m.group(1) or '').lstrip('/')
        for cand in ((testroot / rel) if rel else testroot, root / Path(rel).name if rel else root):
            if cand.exists():
                return dar(cand)
        return dar(root)

    def sub(v):
        v = v.replace('__PLATFORMS__/iPhoneSimulator.platform', dar(plat))
        return re.sub(r'__TESTROOT__(/[^:]*)?', troot, v)
    env = {k: sub(v) for k, v in env.items()}
    ins = [x for x in env.get('DYLD_INSERT_LIBRARIES', '').split(':') if x and not x.endswith('/libRPAC.dylib')]
    env.pop('DYLD_INSERT_LIBRARIES', None)
    # lab 3 v58 (L3-0319): the XCTest configuration helper (sha-pinned, as hosted and `frostline test` logic runs get it): its
    # FROSTLINE_XCT_SKIP_FILE is how a relaunch skips the tests that already started
    helper = json.loads(FT.HELPER_JSON.read_text())
    hpath = FT.STACK / 'xct' / helper['dylib']
    if FT.sha(hpath) != helper['sha256']:
        say('the XCTest configuration helper differs from its pin')
        return EXIT_EXEC
    ins.append(dar(hpath))
    env['DYLD_INSERT_LIBRARIES'] = ':'.join(ins)
    env.setdefault('NSUnbufferedIO', 'YES')
    if a.only:
        args += ['-XCTest', ','.join(a.only)]
    args.append(dar(bundle))
    aliases = [tuple(x.split('=', 1)) for x in a.path_alias if '=' in x]
    try:
        same = [] if a.no_same_path else same_path_specs(root, testroot, aliases, a.same_path)
    except ExecError as e:   # lab 3 v62 (L3-0338)
        say(str(e))
        if a.json:
            sys.stderr.write(json.dumps({'ok': False, 'cmd': 'test', 'mode': 'headless', 'error': str(e), 'exit': e.code},
                                        separators=(',', ':')) + '\n')
        return e.code
    rep = {'ok': False, 'cmd': 'test', 'mode': 'headless', 'target': name, 'bundle': str(bundle)}
    t_start = time.time()
    out = Path(tempfile.mkdtemp(prefix='headless-', dir=str(Path(fl.R) / 'tmp')))
    os.chmod(out, 0o755)
    skip = out / 'skip.txt'
    skip.write_text('')
    env['FROSTLINE_XCT_SKIP_FILE'] = dar(skip)
    iterations, rc, deadline = [], EXIT_EXEC, time.time() + a.timeout
    st_seen_all, retries = set(), max(0, a.no_progress_retries)   # lab 3 v62 (L3-0337)
    for it in range(max(1, a.max_iterations)):
        cap = out / ('it%d' % it)
        cap.mkdir()
        left = deadline - time.time()
        if left < 5:
            break
        # v50: exec names the guest (one per bundle directory), so parallel headless runs of different bundles never collide
        xargv = ['--map', str(root), '--timeout', str(int(left))] + (['--up', a.up] if a.up else [])
        for sp in same:
            xargv += ['--same-path', sp]
        for k, v in env.items():
            xargv += ['--env', '%s=%s' % (k, v)]
        xa = parse(xargv + ['--', str(plat / 'Developer/Library/Xcode/Agents/xctest')] + args)
        irep = {}
        hang = {}
        try:
            rc = run(xa, fl, irep, time.time(), capture=cap, watchdog=(lambda proc, c=cap, h=hang: hang_watch(FT, proc, c, a.test_hang, h)) if a.test_hang else None)
        except ExecError as e:
            say(str(e))
            rep.update(error=str(e), exit=e.code)
            if a.json:
                sys.stderr.write(json.dumps(rep, separators=(',', ':')) + '\n')
            return e.code
        txt = FT.logs(cap)
        done = bool(FT.SUITE_DONE.search(txt)) and not FT.st_incomplete(txt)
        stop = 'suite' if done else ('test-hang' if hang.get('stopped') else ('timeout' if rc == EXIT_TIMEOUT else 'exit %d' % rc))
        st = FT.started(cap)
        old = set(l for l in skip.read_text().splitlines() if l)
        new = [x for x in dict.fromkeys(st) if x not in old]
        skip.write_text(''.join(x + '\n' for x in sorted(old | set(new))))
        new_st = FT.st_seen(txt) - st_seen_all
        st_seen_all |= new_st
        iterations.append({'name': 'headless' if it == 0 else 'headless-r%d' % it, 'app_run': str(cap), 'stop': stop,
                           'exit': rc, 'new_started': len(new), 'new_swift_testing': len(new_st), 'hang': hang.get('what'),
                           'seconds': irep.get('tool_s')})
        if it == 0:
            rep.update({k: irep.get(k) for k in ('device', 'session', 'donor_pid', 'guests', 'same_paths', 'slot') if irep.get(k) is not None})
        if done or rc == EXIT_TIMEOUT:
            break
        if FT.SUITE_DONE.search(txt):
            break   # the XCTest suite ended; a cut-off Swift Testing run is reported, not rerun (no skip list for it)
        if new or new_st:
            retries = max(0, a.no_progress_retries)
        else:
            cls = FT.open_class(txt)   # lab 3 v58: died in a class's setUp/tearDown, outside a test case: skip the class
            if cls and cls not in old:
                skip.write_text(''.join(x + '\n' for x in sorted(old | {cls})))
                iterations[-1]['skipped_class'] = cls
                continue
            if retries > 0:   # lab 3 v62 (L3-0337): a crash that landed between tests; retry, as hosted runs do
                retries -= 1
                iterations[-1]['retry'] = True
                continue
            break
    summary = FT.aggregate(iterations)
    finished = bool(iterations) and iterations[-1]['stop'] == 'suite'
    junit_path = Path(a.junit) if a.junit else out / 'junit.xml'
    junit_path.write_text(FT.junit(summary, name))
    counts = {k: summary.get(k) for k in ('run', 'passed', 'failed', 'skipped', 'crashed')}
    rep.update(exit=rc, wall_s=round(time.time() - t_start, 3), junit=str(junit_path), logs=str(out), finished=finished,
               iterations=len(iterations), stops=[x['stop'] for x in iterations],
               skipped_classes=[x['skipped_class'] for x in iterations if x.get('skipped_class')], **counts)
    (out / 'summary.json').write_text(json.dumps(dict(summary, iterations_detail=iterations, finished=finished), indent=1) + '\n')
    ok = finished and summary.get('run', 0) > 0 and not summary.get('failed') and not summary.get('crashed')
    rep['ok'] = ok
    if a.json:
        sys.stderr.write(json.dumps(rep, separators=(',', ':')) + '\n')
    if ok:
        return 0
    if summary.get('run'):
        return 1
    return rc if rc in (EXIT_TIMEOUT, EXIT_EXEC, EXIT_NOT_RUNNABLE, EXIT_NOT_FOUND) else 1


def hang_watch(FT, proc, cap, test_hang, state):
    """lab 3 v58 (L3-0318): the per-test hang stop of a headless run (hosted runs have FT.watch): a test that started and printed
    nothing for test_hang seconds stops the tool (its process group by exact PID); the run relaunches without it."""
    import threading

    def loop():
        last, last_t = None, time.time()
        while proc.poll() is None:
            time.sleep(1)
            txt = FT.logs(cap)
            lines = [l for l in txt.splitlines() if l.startswith(("Test Case '", "Test Suite '"))]
            cur = (len(FT.ACTIVITY.findall(txt)), lines[-1] if lines else None)
            if cur != last:
                last, last_t = cur, time.time()
                continue
            if time.time() - last_t < test_hang:
                continue
            hung = cur[1] if cur[1] and "' started." in cur[1] and not FT.SUITE_DONE.search(txt) else None
            open_st = FT.st_open(txt) if FT.st_incomplete(txt) else None
            if hung or open_st:
                state.update(stopped=True, what=hung or ('Swift Testing: ' + ', '.join(open_st[:4])))
                kill_exact([proc.pid] + children_of(proc.pid))
                return
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import frostline   # noqa: E402  (the CLI module: session, state and device helpers)
    sys.exit(main(sys.argv[1:], frostline))
