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
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import ModuleType, SimpleNamespace

import frostline_sessions as SS

EXIT_TIMEOUT, EXIT_EXEC, EXIT_NOT_RUNNABLE, EXIT_NOT_FOUND = 124, 125, 126, 127
SYSTEM_ROOT = '/Volumes/SystemRoot'
GUEST_RE = re.compile(r'^/[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
AUTO_PREFIX = 'fl-'                    # --map HOST: /fl-<16 hex>, keyed by the resolved host path
SUBST_RE = re.compile(r'\{MAP(\d*)\}')
# what the tool inherits from the launch's app environment: the runtime roots, the device identity, the Darling
# launch keys and the home. Nothing about the display, UI observer, daemons or the app.
ENV_KEYS = ('DYLD_ROOT_PATH', 'IPHONE_SIMULATOR_ROOT', 'SIMULATOR_ROOT', 'HOME', 'CFFIXED_USER_HOME', 'TMPDIR', 'PATH',
            '__CFPREFERENCES_AVOID_DAEMON', '__mldr_host_profile', '__mldr_ptracer', '__mldr_sockpath', '__mldr_tpidrro_emulation',
            '__mldr_vchroot', 'XPC_SIMULATOR_LAUNCHD_NAME')
DEFAULT_SLOTS = 8


class ExecError(Exception):
    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code


def say(msg):
    sys.stderr.write('frostline exec: %s\n' % msg)
    sys.stderr.flush()


# lab 4 t86: a tool that never returns held its device for 72 min and blocked `down` (a CI runner, 4.36: the mldr main
# thread sat in recvmsg). Every exec now ends by default; long builds pass --timeout or FROSTLINE_EXEC_TIMEOUT, 0 = none.
DEFAULT_TIMEOUT_S = 1800


def default_timeout():
    v = os.environ.get('FROSTLINE_EXEC_TIMEOUT', '')
    try:
        t = float(v) if v.strip() else float(DEFAULT_TIMEOUT_S)
    except ValueError:
        raise ExecError(EXIT_EXEC, 'FROSTLINE_EXEC_TIMEOUT=%r is not a number of seconds' % v)
    return max(t, 0.0)


_SLOT_RECORD = {}


def slot_record(statedir, i, **fields):
    """lab 4 t86: who holds exec slot I (pid + its /proc start time), so `down` can end a stuck exec by exact PID.
    No fields: the record is removed (the slot is being released)."""
    p = Path(statedir) / 'exec-slots' / ('%d.json' % i)
    if not fields:
        _SLOT_RECORD.pop(i, None)
        with contextlib.suppress(OSError):
            p.unlink()
        return
    rec = _SLOT_RECORD.setdefault(i, {'pid': os.getpid(), 'start': proc_start(os.getpid())})
    rec.update(fields)
    tmp = p.with_name('.%d.json.%d' % (i, os.getpid()))
    tmp.write_text(json.dumps(rec))
    os.replace(tmp, p)


def proc_start(pid):
    try:
        return int(open('/proc/%d/stat' % pid).read().rsplit(')', 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def parse(argv):
    ap = argparse.ArgumentParser(prog='frostline exec', description=__doc__.split('\n\n')[0])
    ap.add_argument('--map', action='append', default=[], metavar='HOST[:/GUEST]',
                    help='show host directory HOST at /GUEST; without :/GUEST exec picks a unique name (/fl-<hash>)')
    ap.add_argument('--same-path', action='append', default=[], metavar='HOST[=GUEST]',
                    help='lab 3 v58: show host directory HOST at its own absolute path inside the device (an identity map, '
                         'read-only); HOST=GUEST shows HOST at the absolute path GUEST (a staged copy at its original path)')
    ap.add_argument('--same-path-rw', action='store_true', help='the --same-path directories are writable too (Landlock)')
    ap.add_argument('--env', action='append', default=[], metavar='K=V', help='extra environment for the tool')
    ap.add_argument('--timeout', type=float, default=None,
                    help='kill the tool after S seconds (exit 124); 0 = none (default %d, or FROSTLINE_EXEC_TIMEOUT)' % DEFAULT_TIMEOUT_S)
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


def tool_device(fl):
    """lab 4 L4-0232 (team decision c): with no --device, a ready tool device (exec-host) another exec started, or None.
    lab 4 L4-0237 (#443 review P1): on a shared box only a device the caller owns (the ownership store names them, as their own
    exec --up records it): an admin's exec --solo landed in another member's exec-host device, with the admin's maps"""
    users = getattr(fl, 'USERS', None)
    shared = getattr(fl, 'MULTI', False) is True and users is not None
    for key, x in fl.live_sessions():
        if x.get('exec_host') and x.get('state') == 'ready' and key != SS.SOLO:
            d = Path(fl.AGENT_ROOT) / 'devices' / key
            if shared and (users.read_owner(d) != fl.CALLER or
                           users.device_check('exec', d.name, d, fl.CALLER, True, False) is not None):
                continue
            return d.name
    return None


def device_session(fl, up_app):
    s = fl.read_session()
    if not fl.DEVICE and not (s and s.get('state') == 'ready' and fl.supervisor_alive(s)):
        td = tool_device(fl)   # L4-0232: the tool device an earlier exec --up started
        if td:
            fl.set_device(td)
            s = fl.read_session()
    if (not s or s.get('state') != 'ready' or not fl.supervisor_alive(s)) and up_app:
        # lab 3 v148: inside the namespace helper sudo is refused (no_new_privs), so a device cannot start here. The first
        # call started it (nsguard, fc7769cd); if it is gone by the re-run, say so instead of failing on sudo's line.
        if os.environ.get('FROSTLINE_NSGUARD') == '1':
            raise ExecError(EXIT_EXEC, 'the device exec --up started is not ready any more (it ended between the start and '
                            'the guarded re-run); run the same command again')
        t0 = time.time()
        # L4-0232 (team decision c): with no --device, exec --up starts its own tool device (a free slot, exec-host: it ends
        # when idle), not the solo session, which held the whole box and made every other up fail busy for its lifetime
        own = [] if fl.DEVICE else ['--device', 'auto']
        env = dict(os.environ)
        if own:
            env.pop('FROSTLINE_DEVICE', None)
        # REVIEW-1799 B2: the launch is a child of this process, as it always was (`_up-step run`: the caller's account and the gate
        # variable stay, so NAME means her own and the shared apps and her saved data is hers); through the front it would reach
        # the core as the service user, which has no account to resolve for
        r = subprocess.run([sys.executable, '-B', str(Path(fl.__file__).resolve())] + own + fl._up_run(up_app, *(['--exec-host'] if own else [])),
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
        if r.returncode != 0:
            raise ExecError(EXIT_EXEC, 'could not start a device (frostline up %s exited %d): %s'
                            % (up_app, r.returncode, (r.stdout or '').strip()[-300:]))
        if own:
            try:
                fl.set_device(json.loads(r.stdout.strip().splitlines()[-1])['device'])
            except (ValueError, KeyError, IndexError, TypeError):
                raise ExecError(EXIT_EXEC, 'frostline up did not say which device it started: %s' % (r.stdout or '').strip()[-200:])
            if getattr(fl, 'MULTI', False) is True:   # L4-0237 (P1): the tool device is this caller's (tool_device finds only theirs)
                fl.USERS.claim(fl.STATE, fl.CALLER)
        s = fl.read_session()
        if s is not None:
            s = dict(s, exec_up_s=round(time.time() - t0, 2))
    if not s or not fl.supervisor_alive(s):
        raise ExecError(EXIT_EXEC, 'no device is up%s: run `frostline up APP` (any app, e.g. settings) first, or pass --up'
                        % (' (device %s)' % fl.DEVICE if fl.DEVICE else ''))
    if s.get('state') != 'ready':
        raise ExecError(EXIT_EXEC, 'the device is %s, not ready' % s.get('state'))
    return s


def launch_record(s, fl):
    """lab 3 v163: the launch's environment and mldr from the runner's copy in the app run's host-owned control folder
    (R/control/<run name>/launch.json). RUN/result.json is device-writable, so it never chooses exec's program or environment."""
    try:
        fd, _ctl = fl.control_dir(s['app_run'])
    except (fl.Fail, KeyError, TypeError):
        raise ExecError(EXIT_EXEC, 'this launch has no host-owned launch record: start the device again with this kit (`frostline up`)')
    try:
        rfd = os.open('launch.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
        with os.fdopen(rfd) as f:
            rec = json.loads(f.read(4 << 20))
        env, argv = rec['env'], rec['argv']
        if not isinstance(env, dict) or not isinstance(argv, list):
            raise ValueError('launch record shape')
    except (OSError, ValueError, KeyError, TypeError):
        raise ExecError(EXIT_EXEC, 'the launch has not written its launch record yet (or it is unreadable)')
    finally:
        os.close(fd)
    mldr = next((a for a in argv if isinstance(a, str) and a.endswith('/mldr')), None)
    if not mldr or not os.access(mldr, os.X_OK):
        raise ExecError(EXIT_EXEC, 'the launch record names no mldr')
    return env, mldr


# core-438 (review of D253 P1): the runner's checked darlingserver identity (__mldr_ptracer) and the other loader keys come
# only from the host-owned launch record; no exec --env or test-plan environment may replace them
RESERVED_LAUNCH_ENV = '__mldr_'


def apply_env(env: dict[str, str], assignments: Iterable[str] | None) -> dict[str, str]:
    """the caller's --env K=V over the launch environment; a reserved loader key is an error, never an override"""
    for kv in assignments or []:
        k, sep, v = kv.partition('=')
        if not sep or not k:
            raise ExecError(EXIT_EXEC, f'--env wants K=V, got {kv!r}')
        if k.startswith(RESERVED_LAUNCH_ENV):
            raise ExecError(EXIT_EXEC, f'--env {k} is reserved: the runner sets it for the device')
        env[k] = v
    return env


def tracer_still_current(env: Mapping[str, str], env_now: Mapping[str, str]) -> None:
    """core-438 (review of D253 P2, stale record): just before the spawn, after the slot wait, the launch record must still
    name the server this exec's environment names, and that server must still run (PID and start time). Otherwise the
    device moved to another generation, or its server died, while the exec waited."""
    want = env.get('__mldr_ptracer')
    if want is None:
        return
    if env_now.get('__mldr_ptracer') != want:
        raise ExecError(EXIT_EXEC, 'the device started a new generation while this exec waited for a slot: run it again')
    pid, _, start = want.partition(':')
    try:
        with open('/proc/%d/stat' % int(pid), 'rb') as f:
            now = f.read().rsplit(b')', 1)[1].split()[19].decode()
    except (OSError, ValueError, IndexError):
        now = None
    if now != start:
        raise ExecError(EXIT_EXEC, "the device's darlingserver is gone: start the device again (`frostline up`)")


def donor_pid(s, mldr):
    """the device's DisplayHost (stage two): its bootstrap port is the registry every app of this device inherits.
    lab 3 v163: the PID receipts are device-written claims; a claim counts only when the kernel places that process below
    this session's runner (frostline_runs.below_session, the runner's PID from the host-owned session record)."""
    import frostline_runs as FRU
    prefix = s['prefix']
    for rel in ('frames/provider-stage-pid.txt', 'device/host-stage-pid.txt'):
        try:
            pid = int((Path(prefix) / rel).read_text(errors='replace')[:32].strip())
            exe = os.path.realpath('/proc/%d/exe' % pid)
            argv0 = open('/proc/%d/cmdline' % pid, 'rb').read().split(b'\0')[0]
        except (OSError, ValueError, IndexError):
            continue
        if not s.get('runsh_pid') or not FRU.below_session(s, pid):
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


def validate_program_path(program):
    if program and '..' in str(program).split('/'):
        raise ExecError(EXIT_EXEC, 'PROGRAM must not contain .. components')


def resolve_program(prog, maps, prefix, env, same=None):
    """PROGRAM as a host path for mldr: a mapped guest path, a runtime path (/usr/..., /System/...) or a host file"""
    validate_program_path(prog)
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


def restrict_fds(paths, fds):
    """lab 4 L4-0233 (#438 second review N4): source_guard.restrict, with some rules bound to already-open fds (a member's
    stage folders, opened beneath their stage root with no link on the way) instead of names resolved now. Same ruleset: the
    write rights of Landlock ABI 3 (truncate included) on PATHS and FDS, /dev/null writable, no new privileges."""
    import ctypes
    import struct
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long

    def call(n, *args):
        r = libc.syscall(ctypes.c_long(n), *args)
        if r < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        return r
    abi = call(444, ctypes.c_void_p(), ctypes.c_size_t(0), ctypes.c_uint(1))
    if abi < 3:
        raise RuntimeError('Landlock ABI 3 required; unprotected fallback refused')
    write = (1 << 1) | sum(1 << bit for bit in range(4, 15))
    # Landlock ABI 6 scope 1 only (lab 3 v142): no connect/send to an abstract unix socket made outside this domain. No
    # signal scope here: a payload is a sibling domain of the device it joins and may signal that device's processes.
    scoped = 1 if abi >= 6 else 0
    attr = ctypes.create_string_buffer(struct.pack('=QQQ', write, 0, scoped) if scoped else struct.pack('=Q', write))
    rules = call(444, ctypes.byref(attr), ctypes.c_size_t(24 if scoped else 8), ctypes.c_uint(0))
    try:
        def add(fd, rights):
            rule = ctypes.create_string_buffer(struct.pack('=Qi', rights, fd))
            call(445, ctypes.c_int(rules), ctypes.c_uint(1), ctypes.byref(rule), ctypes.c_uint(0))
        for p, rights in [(str(Path(x).resolve(strict=True)), write) for x in paths] + [('/dev/null', 1 << 1)]:
            fd = os.open(p, os.O_PATH | os.O_CLOEXEC)
            try:
                add(fd, rights)
            finally:
                os.close(fd)
        for fd in fds:
            add(fd, write)
        if libc.prctl(38, 1, 0, 0, 0):
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        call(446, ctypes.c_int(rules), ctypes.c_uint(0))
    finally:
        os.close(rules)
    return abi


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


def member(fl):
    """lab 4 L4-0233: the member this exec runs for on a shared box (None: admin, service user, single user)"""
    users = getattr(fl, 'USERS', None)
    if not getattr(fl, 'MULTI', False) or users is None or getattr(fl, 'GATED', False) or users.is_admin(fl.CALLER):
        return None
    return fl.CALLER


def member_environment(a, fl):
    """Members cannot replace the loader roots used to authorize runtime programs."""
    if member(fl) is None:
        return
    for assignment in getattr(a, 'env', None) or []:
        name = assignment.partition('=')[0]
        if name.startswith('DYLD_') and getattr(a, '_internal_env', {}).get(name) != assignment.partition('=')[2]:
            raise ExecError(EXIT_EXEC, '--env %s is reserved on shared boxes' % name)


def member_outputs(fl):
    """lab 4 L4-0233 (#438 second review N3): the one helper for a member's output paths (frostline_users.Outputs)"""
    return fl.USERS.Outputs(fl.CALLER, Path(fl.AGENT_ROOT) / 'outputs') if member(fl) else None


def main(argv, fl):
    t_start = time.time()
    rep = {'ok': False, 'cmd': 'exec'}
    try:
        a = parse(argv)
        if getattr(a, 'timeout', 0) is None:
            a.timeout = default_timeout()
        validate_program_path(a.program)
        member_environment(a, fl)
    except ExecError as e:
        say(str(e))
        return e.code
    except SystemExit as e:
        return 0 if not e.code else EXIT_EXEC
    rc = EXIT_EXEC
    outs = member_outputs(fl)
    a.diag_member = None
    a._program_snapshot_outputs = outs
    if outs is not None and not a.cleanup:
        try:   # N1/N3: --report and --diag only inside the caller's stage; the diag file itself stays in the exec's scratch
            a.report = outs.file(a.report)
            if a.diag:
                outs._check(a.diag, False)
                a.diag_member, a.diag = a.diag, None
            runtime_names = ('/usr/', '/System/', '/bin/', '/sbin/', '/Library/', '/private/', '/Applications/', '/Developer/')
            if (a.program and os.path.isabs(a.program) and os.path.lexists(a.program)
                    and not a.program.startswith(runtime_names)):
                fl.USERS.member_may_read(fl.CALLER, a.program)
                nsguard(a, fl)   # F1: after the refusals, before the input snapshot
                work = outs._scratch()
                outs.items.append(('temp', None, work / 'cleanup', False))
                a.program = str(fl.USERS.snapshot_input(fl.CALLER, a.program, work))
                a._snapshot_program = a.program
        except Exception as e:
            say('input snapshot failed: %s' % e)
            outs.discard()
            return EXIT_EXEC
    nsguard(a, fl)
    try:
        if a.cleanup:
            rc = cleanup(a.cleanup, fl)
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
    if outs is not None and a.diag_member and rep.get('diag'):
        try:
            outs.file(a.diag_member, copy_from=rep['diag'])
            rep['diag'] = a.diag_member
        except OSError as e:
            say('--diag: %s' % e)
    if a.report:
        try:
            Path(a.report).write_text((outs.public if outs else str)(json.dumps(rep, indent=1)) + '\n')
        except OSError as e:
            say('--report: %s' % e)
    if outs is not None:
        for x in outs.finish():
            say('could not move an output into your stage: %s' % x)
        scratch = rep.get('_scratch')
        if scratch and a.diag_member:
            import shutil
            shutil.rmtree(scratch, ignore_errors=True)
    if rep.get('_scratch'):
        try:
            os.rmdir(rep['_scratch'])   # an exec that stopped before the tool ran leaves an empty scratch
        except OSError:
            pass
    rep.pop('_scratch', None)
    if a.json:
        sys.stderr.write((outs.public if outs else str)(json.dumps(rep, separators=(',', ':'))) + '\n')
    return rc


NSGUARD_ENV_DIR = 'frostline-nsguard'   # under /run/user/<uid>; frostline_nsguard.py reads env files only from there
NSGUARD_ENV_STALE_S = 120


def nsguard_env_dir():
    """lab 3 v143 (REVIEW-7 N1): /run/user/<uid>/frostline-nsguard, 0700, ours, not a link. Not STATE/tmp: that is a launch
    guest output root and the guard limits writes only, so a concurrent guarded guest (same uid) could read an exec's
    environment there. Every guarded tree (launch `tree`, exec `run`) hides /run/user/<uid> from its first moment (the
    directory exists before any launch: the launch unit runs under that user manager), so no guarded guest sees this one."""
    base = '/run/user/%d' % os.getuid()
    try:
        st = os.lstat(base)
    except OSError as e:
        sys.exit('frostline: %s: %s; exec needs the service user\'s runtime directory (its user manager runs the device). '
                 'Is a device up (frostline up)?' % (base, e.strerror))
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        sys.exit('frostline: %s is not a directory owned by uid %d; refusing to write exec\'s environment there' % (base, os.getuid()))
    d = os.path.join(base, NSGUARD_ENV_DIR)
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass
    except OSError as e:
        sys.exit('frostline: cannot create %s: %s' % (d, e.strerror))
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        sys.exit('frostline: %s must be a 0700 directory owned by uid %d (it is mode %o, uid %d); remove it and run again'
                 % (d, os.getuid(), stat.S_IMODE(st.st_mode), st.st_uid))
    return d


def nsguard_sweep(d, now=None):
    """REVIEW-7 N1: remove env files an earlier exec left (the helper deletes each one the moment it opens it; one is left
    only when sudo or the helper never ran). A file goes when its process is gone or it is older than 120 s."""
    now = time.time() if now is None else now
    gone = []
    for name in os.listdir(d):
        m = re.fullmatch(r'nsguard-env-(\d+)-[0-9a-f]{8}\.json', name)
        if not m:
            continue
        p = os.path.join(d, name)
        try:
            alive = True
            try:
                os.kill(int(m.group(1)), 0)
            except ProcessLookupError:
                alive = False
            except PermissionError:
                pass
            if not alive or now - os.lstat(p).st_mtime > NSGUARD_ENV_STALE_S:
                os.unlink(p)
                gone.append(name)
        except OSError:
            pass
    return gone


def nsguard_reexec():
    """lab 3 v142 (F1): `frostline exec` re-runs the CLI once through stack/tools/frostline_nsguard.py
    (sudo, install.sh's entry), so the payload's tree cannot reach the service user's unguarded listeners. No silent
    fallback (REVIEW-7 N2): a missing helper or a sudoers entry that does not allow it stops exec here, before anything is
    written, like `up` does. The environment goes through a 0600 file in nsguard_env_dir() (the helper deletes it as soon
    as it opens it), not argv."""
    if os.environ.get('FROSTLINE_NSGUARD') == '1':
        return
    # the resolved kit (REVIEW-1430 F2): the sudo rules name kit directories, never the PREFIX link
    helper = Path(os.path.realpath(os.environ.get('FROSTLINE_HOME') or Path(__file__).resolve().parents[2])) / 'stack/tools/frostline_nsguard.py'
    if not helper.is_file():
        sys.exit('frostline: %s is missing, so exec cannot run its payload in the guarded namespace; run the kit\'s '
                 'install.sh again (or `frostline doctor`)' % helper)
    head = ['/usr/bin/sudo', '-n', '/usr/bin/python3', '-B', str(helper), 'run', '--env-file']
    try:
        probe = subprocess.run(['/usr/bin/sudo', '-n', '-l'] + head[2:6] + ['--', '/usr/bin/env', 'true'], capture_output=True,
                               text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        sys.exit('frostline: cannot ask sudo about the namespace helper (%s); run the kit\'s install.sh again' % e)
    if probe.returncode != 0:
        sys.exit('frostline: sudo does not allow the namespace helper (%s); run the kit\'s install.sh again (it adds the '
                 'sudoers entry for stack/tools/frostline_nsguard.py)' % (probe.stderr or probe.stdout).strip()[-200:])
    d = nsguard_env_dir()
    nsguard_sweep(d)
    try:
        envf = os.path.join(d, 'nsguard-env-%d-%s.json' % (os.getpid(), os.urandom(4).hex()))
        fd = os.open(envf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(dict(os.environ), f)
    except OSError as e:
        sys.exit('frostline: cannot write the namespace helper env file in %s: %s' % (d, e.strerror))
    argv = head + [envf, '--', '/usr/bin/python3', '-B', os.path.abspath(sys.argv[0])] + sys.argv[1:]
    try:
        os.execv(argv[0], argv)
    except OSError as e:
        try:
            os.unlink(envf)
        except OSError:
            pass
        sys.exit('frostline: cannot start the namespace helper (%s); run the kit\'s install.sh again' % e.strerror)


def nsguard(a, fl):
    """lab 3 v142 (F1): before the tool runs, this CLI re-runs itself once through stack/tools/frostline_nsguard.py (sudo,
    install.sh's entry), so the tool's tree cannot reach the service user's unguarded listeners (user manager, session bus,
    agents, system bus, dispatcher). --check and --cleanup run nothing and stay here."""
    if getattr(a, 'cleanup', None) or getattr(a, 'check', False):
        return
    # canon4.37.7.1: --up starts its device HERE, before the re-run. Inside the helper sudo is refused (no_new_privs), and a
    # device's launch tree is itself started through sudo (the same helper): MEASURED on the installed main lab, `exec --up
    # settings` failed with sudo's "no new privileges" line. The re-run finds the device this call started (device_session:
    # the ready session, or tool_device for a device of its own) and starts none.
    if os.environ.get('FROSTLINE_NSGUARD') != '1' and getattr(a, 'up', None):
        try:
            device_session(fl, a.up)
        except ExecError as e:
            say(str(e))
            sys.exit(e.code)
    nsguard_reexec()


def check(a, fl, rep):
    """--check: the device is up, ready, and its launch record names an mldr (what exec needs); runs nothing"""
    s = device_session(fl, a.up)
    launch_record(s, fl)
    rep.update(device=fl.DEVICE or 'default', session=s.get('id'), app=(s.get('app') or {}).get('display'), ready=True,
               prefix=s.get('prefix'))
    if not a.json:
        sys.stdout.write('ready: device %s, session %s\n' % (fl.DEVICE or 'default', s.get('id')))
    rep['ok'] = True
    return 0


STAGE_RE = re.compile(r'^/var/tmp/frostline-exec-\d+/[A-Za-z0-9._-]+$')


def cleanup(d, fl=None):
    """the installed client's staging dir: remove what the service user created there (the client removes the rest).
    lab 4 L4-0233 (#438 second review N8): only the caller's own stage (/var/tmp/frostline-exec-<their uid>/NAME, the account
    sudo names), opened without following a link and walked by directory fd (fwalk, unlinkat), so a folder swapped for a
    link during the walk is removed as a link, never followed"""
    import stat as st_
    m = STAGE_RE.match(os.path.normpath(os.path.abspath(d)))
    if not m:
        raise ExecError(EXIT_EXEC, '--cleanup only takes a staging dir of the frostline command (/var/tmp/frostline-exec-UID/NAME)')
    users = getattr(fl, 'USERS', None) if fl is not None else None
    caller = users.caller() if users is not None else None
    want = users.user_uid(caller) if caller else None
    uid_in_path = int(re.match(r'^/var/tmp/frostline-exec-(\d+)/', m.group(0)).group(1))
    if caller is not None and uid_in_path != want:
        raise ExecError(EXIT_EXEC, '--cleanup takes your own staging dir only (/var/tmp/frostline-exec-%s/NAME)' % want)
    parent, leaf = os.path.split(m.group(0))
    try:
        pfd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return 0
    try:
        if os.fstat(pfd).st_uid != uid_in_path:
            raise ExecError(EXIT_EXEC, '--cleanup: %s is not the stage root of uid %d' % (parent, uid_in_path))
        try:
            top = os.open(leaf, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=pfd)
        except OSError:
            return 0
        try:
            me = os.getuid()
            for _root, dirs, files, dfd in os.fwalk('.', topdown=False, dir_fd=top, follow_symlinks=False):
                for n in files + dirs:
                    try:
                        st = os.stat(n, dir_fd=dfd, follow_symlinks=False)
                        if st.st_uid != me:
                            continue
                        if st_.S_ISDIR(st.st_mode):
                            os.rmdir(n, dir_fd=dfd)
                        else:
                            os.unlink(n, dir_fd=dfd)
                    except OSError:
                        pass
        finally:
            os.close(top)
    finally:
        os.close(pfd)
    return 0


def snapshot_map_fd(a, host):
    """L4-0258: only test_main's exact private snapshot roots get a writable fd."""
    roots = getattr(a, '_snapshot_maps', None)
    if not isinstance(roots, (set, frozenset)) or str(host) not in roots:
        return None
    import stat
    fd = os.open(host, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    st = os.fstat(fd)
    if st.st_uid != os.geteuid() or not stat.S_ISDIR(st.st_mode):
        os.close(fd)
        raise ExecError(EXIT_EXEC, 'test snapshot is not owned by the service user')
    return fd


def member_paths(a, fl):
    """lab 4 L4-0228 (#438 review C3): on a shared box a member's tool may write only what the client staged for them. Every
    --map is writable (Landlock), so its host must sit in the member's own stage (/var/tmp/frostline-stage-UID or
    frostline-exec-UID, which the frostline command makes); so must --same-path hosts with --same-path-rw. Read-only
    --same-path is not limited: the device already sees the host root read-only at /Volumes/SystemRoot (ALPHA-KNOWN-ISSUES)."""
    member_environment(a, fl)
    users = getattr(fl, 'USERS', None)
    if not getattr(fl, 'MULTI', False) or users is None or users.is_admin(fl.CALLER):
        return
    hosts = [('--map', split_map(x)[0]) for x in a.map]
    if getattr(a, 'same_path_rw', False):
        hosts += [('--same-path', x.split('=', 1)[0]) for x in (getattr(a, 'same_path', None) or [])]
    for opt, h in hosts:
        fd = snapshot_map_fd(a, h)
        if fd is not None:
            os.close(fd)
            continue
        if not h or not users.path_allowed(Path(h).expanduser(), fl.CALLER):
            raise ExecError(EXIT_EXEC, '%s %s: on a shared box a tool may write only folders the frostline command staged for '
                            'you (run exec through the frostline command, which copies --map folders as you)' % (opt, h))
    # lab 4 L4-0240 (#438 review #3 R3): a host PROGRAM is read (and run) as the service user: only one the member could read
    prog = getattr(a, 'program', None)
    if (isinstance(prog, str) and os.path.isabs(prog) and os.path.lexists(prog)
            and prog not in (getattr(a, '_snapshot_program', None), getattr(a, '_internal_program', None))
            and hasattr(users, 'member_may_read')):
        try:
            users.member_may_read(fl.CALLER, prog)
        except users.StageError as e:
            raise ExecError(EXIT_EXEC, 'PROGRAM %s: %s' % (prog, e.strerror))


def runtime_base_roots(fl):
    """Return the runtime cache directory only when every ancestor has admin custody."""
    try:
        machine = json.loads((Path(fl.R) / 'machine.json').read_text())
        root = Path(machine['runtime_base']['path'])
        if not root.is_absolute() or root == root.parent or '..' in root.parts:
            return []
        for directory in reversed((root, *root.parents)):
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022:
                return []
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [str(root)]


def readonly_runtime_view(path):
    """Device views are read-only mounts. The surrounding device prefix is writable."""
    try:
        return bool(path and os.statvfs(path).f_flag & os.ST_RDONLY)
    except OSError:
        return False


def in_runtime(host_prog, roots):
    """whether PROGRAM, links resolved, is a file of the device prefix or of the runtime (never a member's own file)"""
    resolved = os.path.realpath(host_prog)
    return any(resolved.startswith(os.path.realpath(root).rstrip('/') + '/') for root in roots if root and os.path.realpath(root) != '/')


def run(a, fl, rep, t_start, capture=None, watchdog=None):
    s = device_session(fl, a.up)
    if getattr(a, '_test_tree', None) is not None:
        check_test_tree(fl, s, a._test_tree)
    prefix = s['prefix']
    env0, mldr = launch_record(s, fl)
    st = Path(fl.R)
    import tempfile
    tag = '%d-%d' % (int(t_start * 1000), os.getpid())
    # lab 4 L4-0233 (#438 second review N5): a fresh 0700 scratch per exec is the tool's only tmp (the shared R/tmp, where the
    # CLI keeps its own files, is no longer in the tool's write set)
    (st / 'tmp' / 'frostline-exec').mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=tag + '-', dir=str(st / 'tmp' / 'frostline-exec')))
    rep['_scratch'] = str(scratch)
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
    donor = donor_pid(s, mldr)
    if donor:
        env['DARLING_BOOTSTRAP_DONOR_PID'] = str(donor)   # L3-0272
    diag = Path(a.diag).resolve() if a.diag else scratch / 'darling.log'   # a member's --diag: here, copied out at the end
    env['DARLING_DIAG_FILE'] = str(diag)                  # L3-0271
    member_paths(a, fl)
    maps = Maps(prefix, a.map)
    same = SamePaths(prefix, getattr(a, 'same_path', None) or [])
    if not a.no_subst:
        substitute(a, maps.items)
    for i, g in enumerate(maps.guests()):   # v50: the tool learns where its maps are
        env['FROSTLINE_MAP%d' % i] = g
        if i == 0:
            env['FROSTLINE_MAP'] = g
    apply_env(env, a.env)
    rep.update(device=fl.DEVICE or 'default', session=s.get('id'), app=(s.get('app') or {}).get('display'),
               donor_pid=donor, program=a.program, maps=a.map, guests={str(hp): g for hp, g in maps.items},
               diag=str(diag), exec_up_s=s.get('exec_up_s'))
    if same.items:
        rep['same_paths'] = {g: str(hp) for hp, g in same.items}
    with maps, same:
        if getattr(maps, 'swept', None):
            rep['swept'] = maps.swept
        host_prog = resolve_program(a.program, maps, prefix, env, same)
        outs = getattr(a, '_program_snapshot_outputs', None)
        runtime_root = env.get('DYLD_ROOT_PATH', '')
        if runtime_root.startswith(SYSTEM_ROOT + '/'):
            runtime_root = runtime_root[len(SYSTEM_ROOT):]
        base_roots = runtime_base_roots(fl)
        who = member(fl)
        if who is None:
            runtime_roots = [str(prefix), runtime_root] + base_roots
        else:
            runtime_roots = ([runtime_root] if readonly_runtime_view(runtime_root) else []) + base_roots
        # review 6 F1: a PROGRAM reached through a member's --map / --same-path folder went through a folder the member can
        # write (a link there can be retargeted before mldr opens it): never runtime, wherever it leads now. Checked by the
        # guest spelling and by the host path, so a relative name found in a mapped folder counts too.
        member_dirs = [str(hp) for hp, _ in maps.items] + [str(hp) for hp, _ in same.items]
        through_member = bool(a.program.startswith('/') and (maps.host_of(a.program) or same.host_of(a.program))) \
            or any(os.path.normpath(host_prog).startswith(os.path.normpath(d).rstrip('/') + '/') for d in member_dirs)
        resolved_program = os.path.realpath(host_prog)
        from_runtime = not through_member and in_runtime(resolved_program, runtime_roots)
        if from_runtime and (who is not None or in_runtime(resolved_program, base_roots)):
            host_prog = resolved_program
        if outs is not None and not from_runtime and host_prog != getattr(a, '_snapshot_program', None):
            # A {MAP} or guest PROGRAM is resolved only here. It still consumes
            # the member-produced map archive, never the mutable mapped file.
            work = outs._scratch()
            outs.items.append(('temp', None, work / 'cleanup', False))
            try:
                host_prog = str(fl.USERS.snapshot_input(fl.CALLER, host_prog, work))
            except Exception as e:
                raise ExecError(EXIT_EXEC, 'PROGRAM snapshot failed: %s' % e) from None
        if a.cwd:
            cwd = maps.host_of(a.cwd)
            if not cwd or not os.path.isdir(cwd):
                raise ExecError(EXIT_EXEC, '--cwd %s is not a mapped directory' % a.cwd)
        elif maps.items:
            cwd = str(maps.items[0][0])
        else:
            cwd = str(scratch)
        outputs = sorted({str(scratch), str(Path(prefix).parent)}
                         | ({str(hp) for hp, _ in maps.items} if who is None else set())
                         | ({str(hp) for hp, _ in same.items} if getattr(a, 'same_path_rw', False) and who is None else set())
                         | ({str(diag.parent)} if a.diag and who is None else set()))   # N1: never a member's diag folder
        # lab 4 L4-0233 (#438 second review N4): a member's writable folders are opened once, beneath their verified stage root
        # with no link on the way (openat2), and Landlock is bound to those fds: swapping a folder for a link afterwards only
        # redirects names to places that have no write rule
        member_fds = []
        if who is not None:
            hosts = [split_map(x)[0] for x in a.map] + ([x.split('=', 1)[0] for x in (getattr(a, 'same_path', None) or [])]
                                                        if getattr(a, 'same_path_rw', False) else [])
            try:
                for h in hosts:
                    fd = snapshot_map_fd(a, h)
                    if fd is not None:
                        member_fds.append(fd)
                    else:
                        member_fds.append(fl.USERS.stage_open(who, Path(h).expanduser(), os.O_PATH | os.O_DIRECTORY))
            except OSError as e:
                for fd in member_fds:
                    os.close(fd)
                raise ExecError(EXIT_EXEC, '%s: on a shared box a tool may write only folders the frostline command staged for you '
                                '(%s)' % (getattr(e, 'filename', '') or '', e.strerror or e))
        rep['_member_fds'] = len(member_fds)
        guard = load_guard(fl)
        slot_fd, slot_i, slot_wait = slot(fl.STATE, a.timeout)
        rep.update(slot=slot_i, slot_wait_s=slot_wait, landlock=outputs, timeout_s=a.timeout)
        with contextlib.suppress(OSError):
            slot_record(fl.STATE, slot_i, program=os.path.basename(a.program or ''), t=time.time(),
                        session=(s or {}).get('id'))   # REVIEW-1286 F6: a down for another session leaves this exec alone
        activity(fl)   # canon4.25 goal 6: an exec-host device's idle clock restarts (and while the slot is held it never ends)
        tracer_still_current(env, launch_record(s, fl)[0])   # core-438: the record may have moved on during the slot wait
        try:
            libc = __import__('ctypes').CDLL(None, use_errno=True)
            libc.prctl(36, 1, 0, 0, 0)   # PR_SET_CHILD_SUBREAPER: the tool's orphans come back here to be killed by PID

            def confine():
                if a.umask is not None:
                    os.umask(a.umask)
                member_paths(a, fl)   # L4-0228: again just before Landlock opens the folders (a member owns their stage)
                if member_fds:
                    restrict_fds(outputs, member_fds)
                else:
                    guard.restrict(outputs, scope=1)   # abstract sockets only; see restrict_fds
            t0 = time.monotonic()
            pipe = subprocess.PIPE if capture else None
            proc = subprocess.Popen([mldr, host_prog] + list(a.args), env=env, cwd=cwd, preexec_fn=confine,
                                    close_fds=True, stdout=pipe, stderr=pipe)
            rep['pid'] = proc.pid
            with contextlib.suppress(OSError):
                slot_record(fl.STATE, slot_i, tool=proc.pid)
            for fd in member_fds:
                os.close(fd)
            member_fds = []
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
            for fd in member_fds:
                os.close(fd)
            activity(fl)
            slot_record(fl.STATE, slot_i)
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
    keep_diag = keep_diag or bool(getattr(a, 'diag_member', None))
    if not keep_diag:
        try:
            diag.unlink()
        except OSError:
            pass
        rep['diag'] = None
    if not keep_diag or a.diag:   # the per-exec scratch goes (a failed tool's default diag file stays in it, as before)
        import shutil
        shutil.rmtree(scratch, ignore_errors=True)
    rep.pop('_member_fds', None)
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


def test_args(argv: list[str]) -> argparse.Namespace:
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
    return ap.parse_args(argv)


def check_test_tree(fl: ModuleType | SimpleNamespace, session: Mapping[str, str], tree: tuple[str, str]) -> None:
    expected, controller = tree
    if session.get('id') != expected or fl.launch_controller(session.get('run')) != Path(controller):
        raise ExecError(EXIT_EXEC, 'the requested headless XCTest device generation is no longer ready')


def test_dispatch(argv: list[str], fl: ModuleType | SimpleNamespace) -> int:
    """Select or start the device on the host, then re-enter the fixed headless command in its launch tree."""
    from frostline_tree import headless
    from frostline_users import StageError

    try:
        a = test_args(argv)
        if a.junit and (outs := member_outputs(fl)) is not None:
            outs._check(a.junit, False)
        session = device_session(fl, a.up)
        controller = fl.launch_controller(session.get('run'))
        if controller is None:
            raise ExecError(EXIT_EXEC, 'headless XCTest needs an installed launch controller')
        args = list(argv)
        args.remove('--headless')
        code, message = headless(fl.R, controller, session['id'], args, fl.DEVICE)
        if message:
            say(message)
        return code
    except SystemExit as error:
        return 0 if not error.code else EXIT_EXEC
    except StageError as error:
        say(f'{error.strerror}: {error.filename}')
        return EXIT_EXEC
    except (OSError, ValueError, EOFError) as error:
        say(f'could not reach the headless XCTest worker: {error}')
        return EXIT_EXEC
    except ExecError as error:
        say(str(error))
        return error.code


def test_main(argv: list[str], fl: ModuleType | SimpleNamespace, *, tree: tuple[str, str] | None = None) -> int:
    """Run a logic-test bundle with the device's XCTest agent."""
    import tempfile

    import frostline_test as FT

    try:
        a = test_args(argv)
        if tree is not None:
            check_test_tree(fl, device_session(fl, None), tree)
            a.up = None
    except SystemExit as error:
        return 0 if not error.code else EXIT_EXEC
    except ExecError as error:
        say(str(error))
        return error.code
    work = None
    outs = member_outputs(fl)   # lab 4 L4-0233 (#438 second review N3): a member's --junit only inside their stage
    try:   # checked now; its scratch is made when the result is written (an early exit leaves nothing behind)
        if outs is not None and a.junit:
            outs._check(a.junit, False)
        if member(fl):   # L4-0240 (review #3 R3): the bundle and .xctestrun are read as the service user
            snaps, work = {}, None
            for attr in ('target', 'xctestrun'):
                x = getattr(a, attr)
                if x:
                    fl.USERS.member_may_read(fl.CALLER, x)
                    # lab 4 L4-0251 (review #6, #459 b): headless tests ran from the member's live tree after the check above, so a
                    # link added in between was followed. Like exec's PROGRAM and the other commands' inputs (frostline.py), run
                    # only from the private snapshot of the member-made archive the client wrote with the member's credentials.
                    if work is None:
                        import atexit
                        import shutil
                        work = outs._scratch()
                        atexit.register(shutil.rmtree, str(work), True)   # every return path below, early ones included
                    setattr(a, attr, str(fl.USERS.snapshot_input(fl.CALLER, x, work, snaps)))
            if snaps:   # the client's ORIG=STAGED aliases name the staged folder: point them at its snapshot
                a.path_alias = [left + '=' + str(snaps.get(right, right))
                                for left, right in (x.split('=', 1) for x in a.path_alias if '=' in x)]
    except fl.USERS.StageError as e:
        say('%s: %s' % (e.strerror, e.filename))
        return EXIT_EXEC
    except (OSError, ValueError) as e:   # L4-0251: a snapshot that cannot be made refuses the run
        say('input snapshot failed: %s' % e)
        return EXIT_EXEC
    src = Path(a.target).expanduser().absolute()
    xr = Path(a.xctestrun).absolute() if a.xctestrun else (src if src.suffix == '.xctestrun' else None)
    if xr is None and src.is_dir() and src.suffix != '.xctest':
        found = sorted(p for p in src.glob('*.xctestrun') if not p.name.startswith('._'))
        if len(found) != 1:
            say('pass --xctestrun FILE (found %d .xctestrun files in %s)' % (len(found), src))
            return EXIT_EXEC
        xr = found[0]
    env, args = {}, []
    if xr:
        try:
            ts = list(FT._targets(FT._product_plist(xr.parent, xr)))
        except (OSError, ValueError, TypeError, KeyError) as error:
            say(f'cannot read test products: {error}')
            return EXIT_EXEC
        if a.target_name:
            ts = [t for t in ts if t['BlueprintName'] == a.target_name]
        logic = [t for t in ts if not t.get('IsAppHostedTestBundle') and not t.get('IsXCTRunnerHostedTestBundle') and not t.get('UITargetAppPath')]
        if len(logic) != 1:
            say('choose one logic-test target with --target (logic: %s; hosted ones need `frostline test` without --headless)'
                % ', '.join(t['BlueprintName'] for t in logic) or '-')
            return EXIT_EXEC
        t = logic[0]
        try:
            bundle, _ = FT._resolve(xr.parent, t['TestBundlePath'])
        except (OSError, ValueError, TypeError, KeyError) as error:
            say(f'cannot locate test bundle: {error}')
            return EXIT_EXEC
        root = bundle.parent
        env.update(FT.test_plan_env(t))
        args += list(t.get('CommandLineArguments', []))
        name = t['BlueprintName']
    else:
        if src.suffix != '.xctest' or not src.is_dir():
            say('%s: not a products directory, .xctestrun or .xctest' % src)
            return EXIT_EXEC
        bundle, root, name = src, src.parent, src.stem
        env['DYLD_FRAMEWORK_PATH'] = '__TESTROOT__:__PLATFORMS__/iPhoneSimulator.platform/Developer/Library/Frameworks'
        env['DYLD_LIBRARY_PATH'] = '__TESTROOT__:__PLATFORMS__/iPhoneSimulator.platform/Developer/usr/lib'
    if member(fl):
        if work is None or not bundle.resolve().is_relative_to(work.resolve()):
            say('TestBundlePath must stay inside the private input snapshot')
            return EXIT_EXEC
        for key, value in env.items():
            if not key.startswith('DYLD_'):
                continue
            # Member-controlled loader paths must refer only to test products or pinned XCTest files.
            if key not in ('DYLD_INSERT_LIBRARIES', 'DYLD_FRAMEWORK_PATH', 'DYLD_LIBRARY_PATH') or not isinstance(value, str) or not all(
                    re.fullmatch(r'__(?:TESTROOT|PLATFORMS)__(?:/[^:]*)?', part) and '..' not in Path(part).parts
                    for part in value.split(':')):
                say('%s from the test products is reserved on shared boxes' % key)
                return EXIT_EXEC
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
        xa._test_tree = tree
        xa._internal_program = str(plat / 'Developer/Library/Xcode/Agents/xctest')
        xa._snapshot_maps = {str(root)} if work is not None else set()
        xa._internal_env = {k: v for k, v in env.items() if k.startswith('DYLD_')}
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
    junit_path = Path(outs.file(a.junit) if outs is not None and a.junit else (a.junit or out / 'junit.xml'))
    junit_path.write_text(FT.junit(summary, name))
    if outs is not None:
        for x in outs.finish():
            say('could not move an output into your stage: %s' % x)
        junit_path = Path(a.junit) if a.junit else junit_path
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
    import frostline_core as frostline   # noqa: E402  (the CLI module: session, state and device helpers)
    sys.exit(main(sys.argv[1:], frostline))
