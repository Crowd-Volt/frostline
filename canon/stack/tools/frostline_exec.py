#!/usr/bin/env python3
"""The headless tool runner behind `frostline device spawn` and `frostline test xctest --headless`: one simulator-runtime Mach-O run
to completion on an up device (lab 3 v48, L3-0273). Both are answered by the Go core, which hands this module private copies of
the caller's folders; the run itself happens inside the device's launch tree.

The tool is one more Darwin process on the device's darlingserver: no DisplayHost, no install, no LaunchServices. It
gets the device's bootstrap port (darlingserver port donor, L3-0272: the device's DisplayHost), so it can look up the
same services an app can. Darling's own diagnostics go to a file (L3-0271), never to the tool's stdout or stderr. Its
standard input is empty.

Exit status of a run: the tool's; 128+N if it died of signal N; 124 after the timeout (the tool and its descendants are
killed by exact PID); 125 = it could not run (no device, bad folder, ...); 126 = PROGRAM is not an arm64 Mach-O; 127 =
PROGRAM not found.

--same-path HOST[=GUEST] shows the folder HOST inside the device at its own path (or at GUEST). PROGRAM is a path inside the
device: a runtime path (/usr/..., /System/...) or a file below one of these folders. The tool may write the device prefix and
its scratch folder, and the folders too with --same-path-rw (Landlock, the launch's own write boundary; SEC-H2: not the
state's tmp/).
"""
import argparse
import contextlib
import errno
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Generator, Iterable, Mapping
from pathlib import Path
from types import ModuleType, SimpleNamespace

import frostline_openat as OA
import frostline_sessions as SS

EXIT_TIMEOUT, EXIT_EXEC, EXIT_NOT_RUNNABLE, EXIT_NOT_FOUND = 124, 125, 126, 127
SYSTEM_ROOT = '/Volumes/SystemRoot'
AUTO_PREFIX = 'fl-'                    # a mapped folder: /fl-<16 hex>, keyed by the resolved host path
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


def say(msg, verb='test'):
    sys.stderr.write('frostline %s: %s\n' % (verb, msg))
    sys.stderr.flush()


# lab 4 t86: a tool that never returns held its device for 72 min and blocked `down` (a CI runner, 4.36: the mldr main
# thread sat in recvmsg). Every exec now ends by default; long builds pass --timeout or FROSTLINE_EXEC_TIMEOUT, 0 = none.
DEFAULT_TIMEOUT_S = 1800


_SLOT_RECORD = {}


def slot_record(statedir, i, **fields):
    """lab 4 t86: who holds exec slot I (pid + its pidfs inode), so `down` can end a stuck exec by a pidfd of that very process:
    the holder is a core step, not dumpable, and a team box's hidepid=invisible hides it from every /proc read of its account
    (#2134 B'). No fields: the record is removed (the slot is being released)."""
    import frostline_sessions as SS  # here: the CLI's start does not pay for it

    p = Path(statedir) / 'exec-slots' / ('%d.json' % i)
    if not fields:
        _SLOT_RECORD.pop(i, None)
        with contextlib.suppress(OSError):
            p.unlink()
        return
    rec = _SLOT_RECORD.setdefault(i, {'pid': os.getpid(), 'ino': SS.pidfs_inode(os.getpid())})
    rec.update(fields)
    tmp = p.with_name('.%d.json.%d' % (i, os.getpid()))
    tmp.write_text(json.dumps(rec))
    os.replace(tmp, p)


SPAWN_SUMMARY = 'run one simulator command-line tool on an up device'


def spawn_grammar(ap: argparse.ArgumentParser) -> None:
    """`device spawn`'s words: the one definition, of the CLI's parser (help, the catalog) and of the runtime's"""
    ap.add_argument('--same-path', action='append', default=[], metavar='HOST[=GUEST]',
                    help='show the folder HOST inside the device, at its own path or at GUEST (repeatable)')
    ap.add_argument('--same-path-rw', action='store_true',
                    help='the tool may write the --same-path folders: what it adds or changes comes back below --evidence-dir')
    ap.add_argument('--evidence-dir', metavar='DIR', help='where the written files go: DIR/same-path/N/, N counting --same-path from 0')
    ap.add_argument('--env', action='append', default=[], metavar='K=V', help='extra environment for the tool')
    ap.add_argument('--timeout', type=float, default=None,
                    help='kill the tool after SECONDS seconds (exit 124), 1 to 7200 (default %d)' % DEFAULT_TIMEOUT_S)
    ap.add_argument('--check', action='store_true', help='exit 0 when a device is up and ready to run a tool, 125 when not')
    ap.add_argument('program', nargs='?', help='a runtime path, or a file below a --same-path folder')
    ap.add_argument('args', nargs=argparse.REMAINDER, help="the program's arguments (after --)")


def spawn_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog='frostline device spawn', description=SPAWN_SUMMARY)
    spawn_grammar(ap)
    return ap.parse_args(argv)


def tool_spec(program: str, args: list[str], *, session: dict | None, tree: tuple[str, str] | None, timeout: float,
              maps: Iterable[str] = (), same_path: Iterable[str] = (), same_path_rw: bool = False, env: Iterable[str] = (),
              up: str | None = None, verb: str = 'test') -> argparse.Namespace:
    """What `run` runs, for both of its callers: mapped folders (named by this module), --same-path folders
    (HOST[=GUEST]), the extra environment, and the session record and launch tree a headless worker was handed."""
    return argparse.Namespace(program=program, args=list(args), map=list(maps), same_path=list(same_path),
                              same_path_rw=same_path_rw, env=list(env), timeout=timeout, up=up, verb=verb,
                              _session=session, _test_tree=tree)


def tool_device(fl):
    """lab 4 L4-0232 (team decision c): with no --device, a ready tool device (exec-host) another exec started, or None. Never a private one:
    a command without --device was let through to none"""
    for key, x in fl.live_sessions():
        if x.get('exec_host') and x.get('state') == 'ready' and key != SS.SOLO and not fl._has_word(key):
            return key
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
        # REVIEW-1799 B2: the launch is a child of this process, as it always was (`_runtime up`, `boot.run`: the caller's account and the gate
        # variable stay, so NAME means her own and the shared apps and her saved data is hers); through the front it would reach
        # the core as the service user, which has no account to resolve for
        r = fl._run_up([sys.executable, '-B', str(Path(fl.__file__).resolve())] + own, up_app, *(['--exec-host'] if own else []),
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        if r.returncode != 0:
            raise ExecError(EXIT_EXEC, 'could not start a device (frostline up %s exited %d): %s'
                            % (shlex.quote(str(up_app)), r.returncode, (r.stdout or '').strip()[-300:]))
        if own:
            try:
                fl.set_device(json.loads(r.stdout.strip().splitlines()[-1])['device'])
            except (ValueError, KeyError, IndexError, TypeError):
                raise ExecError(EXIT_EXEC, 'frostline up did not say which device it started: %s' % (r.stdout or '').strip()[-200:])
        s = fl.read_session()
        if s is not None:
            s = dict(s, exec_up_s=round(time.time() - t0, 2))
    return ready_session(s, fl)


def _in_a_walled_tree(s: dict) -> bool:
    """whether this is a tool in the tree of session S's walled device (frostline_runs.walled). It has no name for the supervisor, which runs outside.
    The host side handed the record over for one call and ends the call when it goes, and with the device's tree every process in it ends."""
    import frostline_nsguard as NG
    import frostline_runs as FRU
    return FRU.walled(s) and NG.inside(os.getuid())


def ready_session(s, fl):
    """S, a session record, when its device is up and ready; else the refusal. The liveness check reads only /proc, so the
    guarded headless worker, which cannot reach the session store, runs it on the record it was handed."""
    if not s or not (fl.supervisor_alive(s) or _in_a_walled_tree(s)):
        raise ExecError(EXIT_EXEC, 'no device is up%s: run `frostline up APP` (any app, e.g. settings) first, or pass --up'
                        % (' (device %s)' % fl.DEVICE if fl.DEVICE else ''))
    if s.get('state') != 'ready':
        raise ExecError(EXIT_EXEC, 'the device is %s, not ready' % s.get('state'))
    return s


def launch_record(s, fl):
    """lab 3 v163: the launch's environment and mldr from the runner's copy in the app run's host-owned control folder
    (R/control/<run name>/launch.json). RUN/result.json is device-writable, so it never chooses exec's program or environment.
    #2169: and whether the runner started the device host (the record says so; absent = no)."""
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
    return env, mldr, rec.get('device_host') is True


# core-438 (review of D253 P1): the runner's checked darlingserver identity (__mldr_ptracer) and the other loader keys come
# only from the host-owned launch record; no exec --env or test-plan environment may replace them
RESERVED_LAUNCH_ENV = '__mldr_'
# REVIEW-2137 F2: `device spawn --env` also leaves the loaders' and the device's own words alone (a test plan sets DYLD_ paths)
RESERVED_SPAWN_ENV = (RESERVED_LAUNCH_ENV, 'DYLD_', 'DARLING_', 'LD_', 'IPHONE_SIMULATOR_ROOT', 'SIMULATOR_', 'XPC_SIMULATOR_')


def apply_env(env: dict[str, str], assignments: Iterable[str] | None,
              reserved: str | tuple[str, ...] = RESERVED_LAUNCH_ENV) -> dict[str, str]:
    """the caller's --env K=V over the launch environment; a reserved key is an error, never an override"""
    for kv in assignments or []:
        k, sep, v = kv.partition('=')
        if not sep or not k:
            raise ExecError(EXIT_EXEC, f'--env wants K=V, got {kv!r}')
        if k.startswith(reserved):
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
    if checked_server(want) is None:
        raise ExecError(EXIT_EXEC, "the device's darlingserver is gone: start the device again (`frostline up`)")


def checked_server(value):
    """D314: the pid of the darlingserver an __mldr_ptracer value names ("PID:INODE", the runner's checked server and its
    pidfs inode) while that very task runs, else None (gone, or the number now names another task)"""
    pid, _, inode = str(value or '').partition(':')
    if not (pid.isdigit() and inode.isdigit()):
        return None
    return int(pid) if SS.runs(int(pid), int(inode)) else None   # pidfs (not an anonymous inode), that inode, not exited


def _proc_facts(pid):
    try:   # (Linux parent, start ticks, exe, argv[0]) or None
        st = Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()
        return int(st[1]), int(st[19]), os.path.realpath('/proc/%d/exe' % pid), open('/proc/%d/cmdline' % pid, 'rb').read(8192).split(b'\0')[0]
    except (OSError, ValueError, IndexError):
        return None


def donor_pid(s, mldr, env, device_host):
    """#2169: the registry this device's apps inherit (D303): DisplayHost's second stage, or with the device host (the runner's
    host-owned record says so) the newest generation's second stage; with none yet, the device host. Kernel facts only, never
    the device's PID receipts: the root is the oldest mldr image the runner started beside the session's darlingserver (same
    Linux parent, inside the session, started no earlier: a reparented orphan never is); each step down is the oldest child."""
    import frostline_runs as FRU
    pid = checked_server((env or {}).get('__mldr_ptracer')) if s.get('runsh_pid') else None
    server = _proc_facts(pid) if pid else None
    # the server itself is asked about, not the runner above it: a runner at rest (frostline-resident runner, from about 25 s after the
    # start) lets nobody inspect it, so the device's /proc (hidepid=invisible) has no entry for it
    if not server or not (server[0] == s['runsh_pid'] or FRU.below_session(s, pid)):
        return None   # no runner, or the session's darlingserver is gone or not the session's
    image = os.path.realpath(mldr)
    procs = {p: f for p, f in ((int(n), _proc_facts(int(n))) for n in os.listdir('/proc') if n.isdigit())
             if f and f[2] == image and FRU.below_session(s, p)}
    kids = lambda p: sorted((f[1], c) for c, f in procs.items() if f[0] == p)   # noqa: E731
    roots = [r for r in sorted((f[1], p) for p, f in procs.items() if f[0] == server[0] and f[1] >= server[1])]
    if not roots:
        return None
    stage = procs[roots[0][1]][3]
    def oldest_stage(p):   # the oldest child, when it runs the stage image
        k = kids(p)
        return k[0][1] if k and procs[k[0][1]][3] == stage else None
    second = oldest_stage(roots[0][1])
    generations = [c for _, c in kids(second) if procs[c][3] == stage] if second and device_host else []
    return (oldest_stage(generations[-1]) if generations else None) or second


def auto_guest(host_path):
    """the guest name of a mapped folder: one per resolved host path, the same on every call"""
    return '/' + AUTO_PREFIX + hashlib.sha256(str(host_path).encode()).hexdigest()[:16]


# SEC-H2: the prefix is below the guest's write root, so the app can swap any folder in it for a link. Every name an exec makes,
# opens or removes there (lock files, the .made record, the links and the folders it makes) is reached by descriptor from that
# root (frostline_openat), never through a link the app put there. The one exception is the kit's own top-level links
# (tmp -> private/tmp, var -> private/var, etc -> private/etc): a path through one of them is walked from private/<x> instead,
# and only while that link still reads exactly private/<x>.
STOCK_LINKS = ('tmp', 'var', 'etc')


def _through_link(prefix: Path | str, path: Path | str, why: str) -> ExecError:
    shown = Path(path)
    with contextlib.suppress(ValueError):
        shown = Path('/', Path(path).relative_to(prefix))
    return ExecError(EXIT_EXEC, '%s: the path goes through a link (%s)' % (shown, why))


def _stock_walk(prefix: Path | str, folder: Path) -> Path:
    """FOLDER, with a leading tmp, var or etc of the prefix replaced by private/<x> when that entry is the kit's stock link"""
    try:
        parts = folder.relative_to(prefix).parts
    except ValueError:
        return folder
    if not parts or parts[0] not in STOCK_LINKS:
        return folder
    top, stock = parts[0], 'private/' + parts[0]
    pd = OA.dir_beneath(Path(prefix).parent, prefix)
    try:
        st = os.stat(top, dir_fd=pd, follow_symlinks=False)
        if not stat.S_ISLNK(st.st_mode):
            return folder   # a real folder: walked like any other
        target = os.readlink(top, dir_fd=pd)
    except FileNotFoundError:
        return folder
    finally:
        os.close(pd)
    if target != stock:
        raise _through_link(prefix, folder, '/%s -> %s, not the stock %s' % (top, target, stock))
    return Path(prefix, stock, *parts[1:])


@contextlib.contextmanager
def _in(prefix: Path | str, path: Path | str) -> Generator[tuple[int, str]]:
    """(fd of PATH's folder, reached from the guest root that holds PREFIX, PATH's name); the fd is closed on exit"""
    folder = Path(path).parent
    try:
        d = OA.dir_beneath(Path(prefix).parent, _stock_walk(prefix, folder))
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise _through_link(prefix, folder, 'a link below the device root') from None
        raise
    try:
        yield d, Path(path).name
    finally:
        os.close(d)


def _lstat(prefix: Path | str, path: Path | str) -> os.stat_result | None:
    """os.lstat of PATH by descriptor; None when it or a folder above it is missing, or a folder above it is a file. Any other
    failure (a link in a folder above it, no access) is refused with its errno, never read as there or not there."""
    try:
        with _in(prefix, path) as (d, name):
            return os.stat(name, dir_fd=d, follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as error:
        raise _refused('cannot check %s' % path, error) from None


def _lexists(prefix: Path | str, path: Path | str) -> bool:
    return _lstat(prefix, path) is not None


def _islink(prefix: Path | str, path: Path | str) -> bool:
    return stat.S_ISLNK(getattr(_lstat(prefix, path), 'st_mode', 0))


def _readlink(prefix: Path | str, path: Path | str) -> str:
    with _in(prefix, path) as (d, name):
        return os.readlink(name, dir_fd=d)


def _unlink(prefix: Path | str, path: Path | str) -> None:
    with _in(prefix, path) as (d, name):
        os.unlink(name, dir_fd=d)


def _rmdir(prefix: Path | str, path: Path | str) -> None:
    with _in(prefix, path) as (d, name):
        os.rmdir(name, dir_fd=d)


def _mkdir(prefix: Path | str, path: Path | str, mode: int = 0o755) -> None:
    with _in(prefix, path) as (d, name):
        os.mkdir(name, mode, dir_fd=d)


def _symlink(prefix: Path | str, target: str, path: Path | str) -> None:
    with _in(prefix, path) as (d, name):
        os.symlink(target, name, dir_fd=d)


def _lock_open(prefix: Path | str, path: Path | str, op: int = 0) -> int:
    """a lock file under the prefix's .frostline-exec, made when missing (the folder too), held with OP when given; a link,
    FIFO, folder, hard link or file of another owner the device left at the name is refused. A name the device swaps while
    the lock is taken is opened again (a lock on a file no longer at the name excludes nobody)."""
    with _in(prefix, Path(path).parent) as (d, name), contextlib.suppress(FileExistsError):
        os.mkdir(name, 0o700, dir_fd=d)
    for _ in range(3):
        with _in(prefix, path) as (d, name):
            fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600, dir_fd=d)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.fstat(d).st_uid:
                    raise OSError(errno.EINVAL, 'not a regular file of the folder\'s owner with one link', str(path))
                if not op:
                    return fd
                _flock(fd, op, path)
                with contextlib.suppress(FileNotFoundError):
                    now = os.stat(name, dir_fd=d, follow_symlinks=False)
                    if (now.st_dev, now.st_ino) == (st.st_dev, st.st_ino):
                        return fd
            except BaseException:
                os.close(fd)
                raise
        os.close(fd)
    raise ExecError(EXIT_EXEC, f'{path}: replaced while it was locked; try again')


LOCK_WAIT_S = 10.0   # every hold is a few file operations under the maps mutex


def _flock(fd: int, op: int, path: Path | str) -> None:
    """flock FD with OP, waiting at most LOCK_WAIT_S: the device can name a lock file below its prefix and hold it for good"""
    until = time.monotonic() + LOCK_WAIT_S
    while True:
        with contextlib.suppress(BlockingIOError):
            return fcntl.flock(fd, op | fcntl.LOCK_NB)
        if time.monotonic() >= until:
            raise ExecError(EXIT_EXEC, '%s: held for %g s by another exec or the device; try again' % (path, LOCK_WAIT_S))
        time.sleep(0.02)


def _read_made(prefix: Path | str, record: Path) -> list[str] | None:
    """the folders a --same-path run made (its .made record), or None when there is none; a record that is not a list of
    names (the guest can rewrite it) is refused"""
    try:
        made = json.loads(OA.read_beneath(Path(prefix).parent, record, 1 << 20))
    except FileNotFoundError:
        return None
    except ValueError:
        made = None
    if not isinstance(made, list) or not all(isinstance(d, str) and '\0' not in d for d in made):
        raise ExecError(EXIT_EXEC, '%s: not a list of folder names (the device changed it)' % record)
    return made


def _refused(what: str, error: OSError) -> ExecError:
    """an OSError as a clean refusal that names its errno (no traceback)"""
    return ExecError(EXIT_EXEC, '%s: %s%s (%s)' % (what, (str(error.filename) + ': ') if error.filename else '',
                                                  errno.errorcode.get(error.errno, error.errno), error.strerror))


def _enter_all(owner: 'Maps | SamePaths', what: str, enter: Callable[[], None]) -> 'Maps | SamePaths':
    """OWNER's links taken by ENTER (under the maps mutex); on a refusal the links it took are given back and an OSError is
    refused cleanly"""
    try:
        enter()
    except BaseException as error:
        with contextlib.suppress(OSError, ExecError):
            owner.__exit__(None, None, None)
        if isinstance(error, OSError):
            raise _refused(what, error) from None
        raise
    return owner


def _exit_mutex(owner: 'Maps | SamePaths') -> int | None:
    """the maps mutex for OWNER's exit, or None when it cannot be had: then OWNER's locks are let go with a warning, the tool's
    result stands, and a later exec takes the links away (the sweep, or a run with the same folder)"""
    try:
        return owner._mutex()
    except (OSError, ExecError) as error:
        for held in owner.held:
            os.close(held[0])
        say(f'left {len(owner.held)} link(s) in the device for a later exec to remove: {error}', 'exec')
        owner.held = []
        return None


class Maps:
    """A host folder (the headless test's bundle) as a link PREFIX/GUEST -> /Volumes/SystemRoot/HOST. A per-GUEST lock file
    held shared by every run using it; the link is removed only when nobody holds it (all under one prefix mutex). The last
    user removes the link and its lock file; links a killed run left are swept the next time maps are taken."""

    def __init__(self, prefix, hosts):
        self.prefix, self.items, self.held = Path(prefix), [], []
        for host in hosts:
            hp = Path(host).expanduser().resolve()
            try:
                os.listdir(hp)
            except FileNotFoundError:
                raise ExecError(EXIT_EXEC, 'the folder %s does not exist' % hp)
            except NotADirectoryError:
                raise ExecError(EXIT_EXEC, '%s is not a folder' % hp)
            except PermissionError:
                raise ExecError(EXIT_EXEC, '%s: %s' % (hp, unreadable_why(hp)))
            self.items.append((hp, auto_guest(hp)))
        self.lockdir = self.prefix / '.frostline-exec'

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
                lk = _lock_open(self.prefix, lf)
            except OSError:
                continue
            try:
                fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(lk)
                continue   # in use
            link = self.prefix / name
            try:
                if _islink(self.prefix, link) and _readlink(self.prefix, link).startswith(SYSTEM_ROOT + '/'):
                    _unlink(self.prefix, link)
                    swept.append('/' + name)
                _unlink(self.prefix, lf)
            except (OSError, ExecError):
                pass
            os.close(lk)
        return swept

    def _mutex(self):
        return _lock_open(self.prefix, self.lockdir / 'maps.lock', fcntl.LOCK_EX)

    def __enter__(self):
        return _enter_all(self, '--map', self._enter) if self.items else self

    def _enter(self) -> None:
        m = self._mutex()
        try:
            self.swept = self._sweep()
            for hp, guest in self.items:
                link, target = self.prefix / guest[1:], SYSTEM_ROOT + str(hp)
                lk = _lock_open(self.prefix, self.lockdir / (guest[1:] + '.lock'))
                try:
                    if not _lexists(self.prefix, link):
                        _symlink(self.prefix, target, link)
                    elif not _islink(self.prefix, link) or _readlink(self.prefix, link) != target:
                        raise ExecError(EXIT_EXEC, 'the device already has %s' % guest)
                    _flock(lk, fcntl.LOCK_SH, self.lockdir / (guest[1:] + '.lock'))
                except BaseException:
                    os.close(lk)
                    raise
                self.held.append((lk, link))
        finally:
            os.close(m)

    def __exit__(self, *exc):
        if not self.held or (m := _exit_mutex(self)) is None:
            return False
        try:
            for lk, link in self.held:
                try:
                    fcntl.flock(lk, fcntl.LOCK_UN)
                    fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if _islink(self.prefix, link):
                        _unlink(self.prefix, link)
                    # every open of a lock file is under this mutex, so nobody can be about to lock this one
                    _unlink(self.prefix, self.lockdir / (link.name + '.lock'))
                except (OSError, ExecError):
                    pass   # another exec still uses it
                finally:
                    os.close(lk)
        finally:
            os.close(m)
        return False

    def host_of(self, guest_path):
        for hp, guest in self.items:
            if guest_path == guest or guest_path.startswith(guest + '/'):
                return str(hp) + guest_path[len(guest):]
        return None


def unheld(lock: int) -> bool:
    """whether no run holds LOCK, a link's lock file (then held alone by this one, under the maps mutex)"""
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


SAME_REFUSE = ('/Volumes', '/System', '/usr', '/bin', '/sbin', '/Library', '/Applications', '/dev', '/private/var/db', '/var/db')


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
        return _lock_open(self.prefix, self.lockdir / 'maps.lock', fcntl.LOCK_EX)

    @staticmethod
    def _key(guest):
        return 'same-' + hashlib.sha256(guest.encode()).hexdigest()[:16]

    def _inside(self, p):
        r = os.path.realpath(p)
        return r == str(self.prefix) or r.startswith(str(self.prefix) + '/')

    def __enter__(self):
        return _enter_all(self, '--same-path', self._enter) if self.items else self

    def _enter(self) -> None:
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
                lk = _lock_open(self.prefix, self.lockdir / (key + '.lock'))
                try:
                    self._take(lk, guest, link, target, key)
                except OSError as error:
                    os.close(lk)
                    raise _refused('--same-path %s' % guest, error) from None
                except BaseException:
                    os.close(lk)
                    raise
                self.held.append((lk, link, key))
        finally:
            os.close(m)

    def _take(self, lk: int, guest: str, link: Path, target: str, key: str) -> None:
        """GUEST's link, under the maps mutex: made (and the folders above it) or found already pointing at TARGET"""
        record = self.lockdir / (key + '.made')
        before = _read_made(self.prefix, record)
        if before is not None and _islink(self.prefix, link) and _readlink(self.prefix, link) != target and unheld(lk):
            _unlink(self.prefix, link)   # a run killed before it could take its link away left it (VERIFY-2137 C1)
        if _lexists(self.prefix, link):
            cur = _readlink(self.prefix, link) if _islink(self.prefix, link) else None
            if cur != target:
                raise ExecError(EXIT_EXEC, '--same-path %s: the device already has %s%s' % (
                    guest, guest, (' (a link to %s)' % cur) if cur else ''))
        else:
            made, d = [], link.parent
            while not _lexists(self.prefix, d):
                made.append(d)
                d = d.parent
            for d in reversed(made):
                _mkdir(self.prefix, d)
            _symlink(self.prefix, target, link)
            OA.write_beneath(self.prefix.parent, record,
                             json.dumps(list(dict.fromkeys([str(x) for x in made] + (before or [])))).encode())
        _flock(lk, fcntl.LOCK_SH, self.lockdir / (key + '.lock'))

    def __exit__(self, *exc):
        if not self.held or (m := _exit_mutex(self)) is None:
            return False
        try:
            for lk, link, key in self.held:
                try:
                    fcntl.flock(lk, fcntl.LOCK_UN)
                    fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if _islink(self.prefix, link):
                        _unlink(self.prefix, link)
                    made = self.lockdir / (key + '.made')
                    try:
                        dirs = _read_made(self.prefix, made)
                    except ExecError:
                        dirs = []   # a record the guest rewrote removes no folder; the record itself goes
                    if dirs is not None:
                        for d in dirs:   # deepest first; only directories that are empty again, and only in the prefix
                            try:
                                if not Path(d).is_relative_to(self.prefix) or '..' in Path(d).parts:
                                    break   # a .made the guest rewrote: nothing outside the prefix, by name or by ..
                                _rmdir(self.prefix, d)
                            except (OSError, ExecError):
                                break
                        _unlink(self.prefix, made)
                    _unlink(self.prefix, self.lockdir / (key + '.lock'))
                except (OSError, ExecError):
                    pass   # another exec still uses it
                finally:
                    os.close(lk)
        finally:
            os.close(m)
        return False

    def host_of(self, guest_path):
        for hp, guest in self.items:
            if guest_path == guest or guest_path.startswith(guest + '/'):
                return str(hp) + guest_path[len(guest):]
        return None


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


def _guest_program(prog: str, prefix: str | os.PathLike[str], path: str) -> bytes | None:
    """the first 8 bytes of the device prefix's copy of PROG at PATH, read from the one fd the guest file door opened
    (frostline_runs: no link below the write root, no FIFO, one link, the folder's owner), or None when there is none; a
    copy outside the prefix or anything else there is refused"""
    import frostline_runs as FRU
    inside = os.path.realpath(path).startswith(os.path.realpath(prefix).rstrip('/') + '/')
    fd = FRU.open_guest_file(path)
    why = FRU.guest_file_refusal(path) if fd is None else None if inside else 'outside the device prefix'
    if why:
        if fd is not None:
            os.close(fd)
        raise ExecError(EXIT_EXEC, f'{prog}: the device prefix copy is refused: it is {why}')
    if fd is None:
        return None
    try:
        return os.pread(fd, 8, 0)
    finally:
        os.close(fd)


def resolve_program(prog, maps, prefix, env, same=None, *, host: Iterable[str | os.PathLike[str]]):
    """PROGRAM as a host path for mldr: a mapped guest path, a runtime path (/usr/..., /System/...), a file of the device
    prefix or a host file. HOST: the state root and the kit, whose paths are host locations never looked up in the prefix"""
    validate_program_path(prog)
    cands, guest = [], None
    if prog.startswith('/'):
        mapped = maps.host_of(prog) or (same.host_of(prog) if same is not None else None)
        if mapped:
            cands.append(mapped)
        else:
            root = env.get('DYLD_ROOT_PATH', '')
            if root.startswith(SYSTEM_ROOT + '/'):
                cands.append(root[len(SYSTEM_ROOT):] + prog)
            # the guest writes the prefix: its copy never stands in for a host file PROGRAM names, nor for a path of the state
            # root or the kit (a host location, also when its file is missing)
            at_host = any(p.startswith(r.rstrip('/') + '/') for p in (prog, os.path.realpath(prog))
                          for h in host for r in (os.path.normpath(h), os.path.realpath(h)))
            if not at_host and not os.path.lexists(prog):
                cands.append(guest := str(Path(prefix)) + prog)
            cands.append(prog)
    else:
        cands.append(str(Path(prog).resolve()))
    head = b''

    def found(c: str) -> bool:
        nonlocal head
        if c != guest:
            return os.path.isfile(c)
        got = _guest_program(prog, prefix, c)
        head = got or b''
        return got is not None

    path = next((c for c in cands if found(c)), None)
    if path is None:
        for c in cands:   # there but out of reach is not "not found"
            try:
                os.stat(c)
            except PermissionError:
                raise ExecError(EXIT_EXEC, '%s: %s' % (prog, unreadable_why(c)))
            except OSError:
                pass
        raise ExecError(EXIT_NOT_FOUND, '%s: not found (looked at %s)' % (prog, ', '.join(cands)))
    if path != guest:   # a host file (the prefix copy's head came from the door's fd): a FIFO swapped in after isfile never blocks
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            try:
                head = os.pread(fd, 8, 0) if stat.S_ISREG(os.fstat(fd).st_mode) else b''
            finally:
                os.close(fd)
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
    """copy the tool's output to our own stream and to a file, byte for byte (frostline test xctest --headless parses the file)"""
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


def in_runtime(host_prog, roots):
    """whether PROGRAM, links resolved, is a file of the device prefix or of the runtime (never a member's own file)"""
    resolved = os.path.realpath(host_prog)
    return any(resolved.startswith(os.path.realpath(root).rstrip('/') + '/') for root in roots if root and os.path.realpath(root) != '/')


def only_staged(writable: list[Path], prefix: str | Path) -> None:
    """REVIEW-2137 F1: whoever asked the launch tree, a caller's folder is writable only as the core's own copy of it, in one
    call's folder: the core stages each in io/ beside this device's PREFIX (workspace.Space.Staging)"""
    stage = (Path(prefix).parent / 'io').resolve()
    calls = {f.relative_to(stage).parts[0] if f.is_relative_to(stage) and f != stage else None for f in writable}
    if None in calls or len(calls) > 1:
        raise ExecError(EXIT_EXEC, f'{" ".join(map(str, writable))}: only the folders the core staged for this call are writable')


def exec_scratch(state: str | Path, prefix: str | Path, tag: str) -> Path:
    """lab 4 L4-0233 (#438 second review N5): a fresh 0700 scratch per exec is the tool's only tmp (the shared R/tmp, where the CLI
    keeps its own files, is not in the tool's write set). Each device keeps its own scratch: it is made in the device's own launch
    namespace folder, the one holding its prefix (STATE/dn-*/exec/), which goes with the launch (nsprune)."""
    import tempfile
    namespace = Path(prefix).parent
    if namespace.parent != Path(state) or not re.fullmatch(r'dn-[0-9a-f]{8}', namespace.name) or Path(prefix).name != 'p':
        raise ExecError(EXIT_EXEC, f'the device prefix {prefix} is not STATE/dn-*/p')
    base = namespace / 'exec'
    with contextlib.suppress(FileExistsError):
        os.mkdir(base, 0o700)
    st = os.lstat(base)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise ExecError(EXIT_EXEC, f'{base} must be a directory of this user with mode 0700')
    return Path(tempfile.mkdtemp(prefix=tag + '-', dir=str(base)))


def run(a, fl, rep, t_start, capture=None, watchdog=None):
    handed = getattr(a, '_session', None)
    s = device_session(fl, a.up) if handed is None else ready_session(handed, fl)
    if getattr(a, '_test_tree', None) is not None:
        check_test_tree(fl, s, a._test_tree)
    prefix = s['prefix']
    env0, mldr, _ = launch_record(s, fl)
    tag = '%d-%d' % (int(t_start * 1000), os.getpid())
    scratch = exec_scratch(fl.R, prefix, tag)
    rep['_scratch'] = str(scratch)
    env = {k: env0[k] for k in ENV_KEYS if k in env0}
    env.update({k: v for k, v in env0.items() if k.startswith('SIMULATOR_')})
    env['OS_ACTIVITY_MODE'] = 'disable'
    if env0.get('LINUX_CHILD_CFPREFS_DAEMON') == '1':   # lab 3 v55 L3-0308: the device's cfprefsd, as launcher.c gives the app child
        env.pop('__CFPREFERENCES_AVOID_DAEMON', None)
    cache = env0.get('LINUX_CHILD_DYLD_CACHE_DIR')
    if cache and cache.startswith(SYSTEM_ROOT + '/'):   # as launcher.c gives the app child
        env.update(DYLD_SHARED_CACHE_DIR=cache, DYLD_SHARED_REGION='private')
    diag = scratch / 'darling.log'
    env['DARLING_DIAG_FILE'] = str(diag)                  # L3-0271
    maps = Maps(prefix, a.map)
    same = SamePaths(prefix, getattr(a, 'same_path', None) or [])
    spawn = a.verb == 'device spawn'
    apply_env(env, a.env, RESERVED_SPAWN_ENV if spawn else RESERVED_LAUNCH_ENV)
    rep.update(device=fl.DEVICE or 'default', session=s.get('id'), app=(s.get('app') or {}).get('display'),
               program=a.program, maps=a.map, guests={str(hp): g for hp, g in maps.items},
               diag=str(diag), exec_up_s=s.get('exec_up_s'))
    if same.items:
        rep['same_paths'] = {g: str(hp) for hp, g in same.items}
    with maps, same:
        if getattr(maps, 'swept', None):
            rep['swept'] = maps.swept
        host_prog = resolve_program(a.program, maps, prefix, env, same, host=(fl.R, Path(__file__).resolve().parents[2]))
        runtime_root = env.get('DYLD_ROOT_PATH', '')
        if runtime_root.startswith(SYSTEM_ROOT + '/'):
            runtime_root = runtime_root[len(SYSTEM_ROOT):]
        base_roots = runtime_base_roots(fl)
        runtime_roots = [str(prefix), runtime_root] + base_roots
        # review 6 F1: a PROGRAM reached through a member's --map / --same-path folder went through a folder the member can
        # write (a link there can be retargeted before mldr opens it): never runtime, wherever it leads now. Checked by the
        # guest spelling and by the host path, so a relative name found in a mapped folder counts too.
        member_dirs = [str(hp) for hp, _ in maps.items] + [str(hp) for hp, _ in same.items]
        through_member = bool(a.program.startswith('/') and (maps.host_of(a.program) or same.host_of(a.program))) \
            or any(os.path.normpath(host_prog).startswith(os.path.normpath(d).rstrip('/') + '/') for d in member_dirs)
        resolved_program = os.path.realpath(host_prog)
        if spawn and not (same.host_of(a.program) or in_runtime(resolved_program, [runtime_root] + base_roots)):
            raise ExecError(EXIT_EXEC, '%s: PROGRAM is a runtime path, or a file below a --same-path folder' % a.program)
        from_runtime = not through_member and in_runtime(resolved_program, runtime_roots)
        if from_runtime and in_runtime(resolved_program, base_roots):
            host_prog = resolved_program
        shown = maps.items or same.items
        cwd = str(shown[0][0] if shown else scratch)   # mldr's own: a program resolves no relative path against it
        outputs = sorted({str(scratch), str(prefix)}   # the device prefix only, as the app child's own grant (never the folder holding it)
                         | {str(hp) for hp, _ in maps.items}
                         | ({str(hp) for hp, _ in same.items} if a.same_path_rw else set()))
        if a._test_tree is not None:
            only_staged([hp for hp, _ in maps.items + (same.items if a.same_path_rw else [])], prefix)
        guard = load_guard(fl)
        slot_fd, slot_i, slot_wait = slot(fl.STATE, a.timeout)
        rep.update(slot=slot_i, slot_wait_s=slot_wait, landlock=outputs, timeout_s=a.timeout)
        with contextlib.suppress(OSError):
            slot_record(fl.STATE, slot_i, program=os.path.basename(a.program or ''), t=time.time(),
                        session=(s or {}).get('id'))   # REVIEW-1286 F6: a down for another session leaves this exec alone
        activity(fl)   # canon4.25 goal 6: an exec-host device's idle clock restarts (and while the slot is held it never ends)
        env_now, _, device_host = launch_record(s, fl)
        tracer_still_current(env, env_now)   # core-438: the record may have moved on during the slot wait
        # #2169: the donor is chosen after the slot wait (a relaunch during it starts a new generation)
        donor = donor_pid(s, mldr, env_now, device_host)
        if donor:
            env['DARLING_BOOTSTRAP_DONOR_PID'] = str(donor)   # L3-0272
        rep['donor_pid'] = donor
        try:
            libc = __import__('ctypes').CDLL(None, use_errno=True)
            libc.prctl(36, 1, 0, 0, 0)   # PR_SET_CHILD_SUBREAPER: the tool's orphans come back here to be killed by PID

            def confine():
                # Landlock ABI 6 scopes: 1 = abstract sockets, 2 = signals to processes outside the tool's domain
                guard.restrict(outputs, scope=3 if spawn else 1)
            t0 = time.monotonic()
            pipe = subprocess.PIPE if capture else None
            proc = subprocess.Popen([mldr, host_prog] + list(a.args), env=env, cwd=cwd, preexec_fn=confine,
                                    close_fds=True, stdin=subprocess.DEVNULL, stdout=pipe, stderr=pipe)
            rep['pid'] = proc.pid
            with contextlib.suppress(OSError):
                slot_record(fl.STATE, slot_i, tool=proc.pid)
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
            slot_record(fl.STATE, slot_i)
            os.close(slot_fd)
    keep_diag = False
    if timed_out:
        rc = EXIT_TIMEOUT
        say('%s timed out after %.0f s; killed pid %s; Darling log %s' % (a.program, a.timeout, ' '.join(map(str, rep['killed'])), diag), a.verb)
        keep_diag = True
    elif status < 0:
        rc = 128 - status
        try:
            name = signal.Signals(-status).name
        except ValueError:
            name = 'signal %d' % -status
        say('%s died of %s (exit %d); Darling log %s' % (a.program, name, rc, diag), a.verb)
        keep_diag = True
    else:
        rc = status
        if rc != 0:
            keep_diag = True
    if not keep_diag:   # the per-run scratch goes (a failed tool's diagnostics stay in it)
        rep['diag'] = None
        import shutil
        shutil.rmtree(scratch, ignore_errors=True)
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
    ap = argparse.ArgumentParser(prog='frostline test xctest --headless')
    ap.add_argument('--headless', action='store_true', required=True, help="a logic-test bundle with the device's XCTest agent")
    ap.add_argument('target', help='the .xctest bundle, or its .xctestrun')
    ap.add_argument('--xctestrun', help='the .xctestrun file (default: TARGET when it is one)')
    ap.add_argument('--target', dest='target_name', help='TestTarget (BlueprintName) when the .xctestrun has several')
    ap.add_argument('--only', action='append', default=[], help='Class or Class/method (repeatable): xctest -XCTest')
    ap.add_argument('--junit', help='JUnit XML output path')
    ap.add_argument('--timeout', type=float, default=900, help='seconds before the run is stopped (default 900)')
    ap.add_argument('--up', nargs='?', const='settings', metavar='APP', help='start a device with APP first (default settings)')
    ap.add_argument('--json', action='store_true', help='the summary JSON (exec + results) as the last stderr line')
    ap.add_argument('--same-path', action='append', default=[], metavar='HOST[=GUEST]',
                    help='also show this host directory at its own path (e.g. the project source directory a test reads)')
    ap.add_argument('--no-same-path', action='store_true', help='products at their map only')
    ap.add_argument('--path-alias', action='append', default=[], help=argparse.SUPPRESS)   # ORIG=STAGED (the installed client)
    ap.add_argument('--test-hang', type=int, default=150, help='a test with no result line after this many seconds is '
                    'stopped and counts as crashed; the run relaunches with the tests not yet run (0 = off)')
    ap.add_argument('--max-iterations', type=int, default=6, help='relaunches after a crash or hang')
    ap.add_argument('--no-progress-retries', type=int, default=2, metavar='N',
                    help='relaunch up to N times in a row when an iteration started no new test')
    ap.add_argument('--keep-products', action='store_true', help=argparse.SUPPRESS)   # hosted runs only (no copy here)
    ap.add_argument('--staged', metavar='DIR', help=argparse.SUPPRESS)   # the core's private copy of the products: the inputs are in it already
    return ap.parse_args(argv)


def check_test_tree(fl: ModuleType | SimpleNamespace, session: Mapping[str, str], tree: tuple[str, str]) -> None:
    expected, controller = tree
    if session.get('id') != expected or fl.launch_controller(session) != Path(controller):
        raise ExecError(EXIT_EXEC, 'the requested headless XCTest device generation is no longer ready')


def in_launch_tree(command: list[str], session: dict, fl: ModuleType | SimpleNamespace) -> int:
    """Run COMMAND, a fixed headless command of this kit, in the launch tree of SESSION's device. -> its exit status."""
    from frostline_tree import headless

    controller = fl.launch_controller(session)
    if controller is None:
        raise ExecError(EXIT_EXEC, 'a headless run needs an installed launch controller')
    code, message = headless(fl.R, controller, session, command, fl.DEVICE)
    if message:
        say(message, command[0])
    return code


def dispatched(verb: str, run_it: Callable[[], int]) -> int:
    try:
        return run_it()
    except SystemExit as error:
        return 0 if not error.code else EXIT_EXEC
    except (OSError, ValueError, EOFError) as error:
        say(f'could not reach the headless worker: {error}', verb)
        return EXIT_EXEC
    except ExecError as error:
        say(str(error), verb)
        return error.code


def test_dispatch(argv: list[str], fl: ModuleType | SimpleNamespace) -> int:
    """Select or start the device on the host, then re-enter the fixed headless command in its launch tree."""

    def start() -> int:
        session = device_session(fl, test_args(argv).up)
        args = list(argv)
        args.remove('--headless')
        return in_launch_tree(['test', '--headless', *args], session, fl)

    return dispatched('test', start)


def spawn_dispatch(argv: list[str], fl: ModuleType | SimpleNamespace) -> int:
    """`device spawn` on the host: the device that is up (the named one, else the default session or a tool device), then the
    run in its launch tree. --check stops once the device is known to be ready."""

    def start() -> int:
        a = spawn_args(argv)
        session = device_session(fl, None)
        if a.check:
            say('a device is ready', 'device spawn')
            return 0
        if not a.program:
            raise ExecError(EXIT_EXEC, 'name the PROGRAM to run')
        return in_launch_tree(['device', 'spawn', *argv], session, fl)

    return dispatched('device spawn', start)


def spawn_main(argv: list[str], fl: ModuleType | SimpleNamespace, *, tree: tuple[str, str], session: dict) -> int:
    """`device spawn` inside the launch tree: SESSION is the record the host side handed over."""

    def start() -> int:
        a = spawn_args(argv)
        check_test_tree(fl, ready_session(session, fl), tree)
        validate_program_path(a.program)
        if not a.program or not a.program.startswith('/'):
            raise ExecError(EXIT_EXEC, 'PROGRAM must be an absolute path inside the device: a runtime path, or a file below a '
                            '--same-path folder')
        spec = tool_spec(a.program, a.args, session=session, tree=tree, same_path=a.same_path, same_path_rw=a.same_path_rw,
                         env=a.env, timeout=DEFAULT_TIMEOUT_S if a.timeout is None else a.timeout, verb='device spawn')
        return run(spec, fl, {}, time.time())

    return dispatched('device spawn', start)


def test_main(argv: list[str], fl: ModuleType | SimpleNamespace, *, tree: tuple[str, str] | None = None,
              session: dict | None = None) -> int:
    """Run a logic-test bundle with the device's XCTest agent. In a launch TREE, SESSION is the device's record the host side
    handed over (frostline_tree.take_handoff): the tree cannot reach the session store."""
    import tempfile

    import frostline_test as FT

    try:
        a = test_args(argv)
        if tree is not None:
            if session is None:
                raise ExecError(EXIT_EXEC, 'the headless XCTest worker was handed no session record')
            check_test_tree(fl, ready_session(session, fl), tree)
            a.up = None
    except SystemExit as error:
        return 0 if not error.code else EXIT_EXEC
    except ExecError as error:
        say(str(error))
        return error.code
    if not a.staged:   # only the core starts this route, with its own copy of the products and its own folder for --junit
        say('headless XCTest runs only on the copy of the products the core staged')
        return EXIT_EXEC
    work = Path(a.staged)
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
    # the folder the run maps (writable for the test) is the bundle's own: never outside the copy made for this run
    if not all(p.resolve().is_relative_to(work.resolve()) for p in (bundle, root)):
        say('TestBundlePath must stay inside the private input snapshot')
        return EXIT_EXEC
    recipe = json.loads((Path(fl.CANON) / 'core.json').read_text())
    pick = (recipe.get('additions_xct') or {}).get('path')
    plat = Path(pick.replace('${STATE}', str(fl.R))) / 'resources' if pick else None
    if not plat or not (plat / 'Developer/Library/Xcode/Agents/xctest').is_file():
        say('XCTest needs the Xcode XCTest files: sudo bash /opt/frostline/install/install.sh --yes --xctest-platform DIR')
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
    # in a launch tree the device's own scratch (its tree shows no shared R/tmp); a run that starts its own device, R/tmp
    if tree is not None and session is not None:
        out = exec_scratch(fl.R, session['prefix'], 'headless')
    else:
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
        xa = tool_spec(str(plat / 'Developer/Library/Xcode/Agents/xctest'), args, session=session, tree=tree,
                       timeout=float(int(left)), maps=[str(root)], same_path=same, env=['%s=%s' % x for x in env.items()], up=a.up)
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
        if not done and FT.one_at_a_time(cap):   # any of the Swift tests that were open may be why: one after the other now
            env.update(FT.SWIFT_SERIAL)
        new_st = FT.st_seen(txt) - st_seen_all
        st_seen_all |= new_st
        iterations.append({'name': 'headless' if it == 0 else 'headless-r%d' % it, 'app_run': str(cap), 'stop': stop,
                           'exit': rc, 'new_started': len(new), 'new_swift_testing': len(new_st), 'hang': hang.get('what'),
                           'seconds': irep.get('tool_s')})
        if it == 0:
            rep.update({k: irep.get(k) for k in ('device', 'session', 'donor_pid', 'guests', 'same_paths', 'slot') if irep.get(k) is not None})
        if done or rc == EXIT_TIMEOUT:
            break
        if FT.SUITE_DONE.search(txt) and not FT.swift_run(txt):
            break   # the XCTest suite ended; a cut-off Swift Testing run whose tests have no names is reported, not rerun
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
    junit_path = Path(a.junit or out / 'junit.xml')
    junit_path.write_text(FT.junit(summary, name))
    counts = {k: summary.get(k) for k in ('run', 'passed', 'failed', 'skipped', 'crashed', 'expected_failure')}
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
