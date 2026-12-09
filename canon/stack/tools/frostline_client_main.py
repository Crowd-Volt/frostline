#!/usr/bin/env python3
"""frostline_client.py (devx DX-0006): the Python half of `frostline` on an installed box, for what the Go front does not serve.

The Go front (libexec/frostline-client) answers every public verb. It hands a command here only when the catalog gives it no
public core route: bare `frostline` and its help, `run` (Code Mode scripts), `watch`, `artifacts`, `gc`, `setup`, `help TOPIC`,
`device trust|untrust` and the underscore steps. Those still run as the service user through sudo (install.sh adds one
NOPASSWD rule for exactly /opt/frostline/bin/frostline), and this client, running as you, keeps your files on your side:

  frostline run / watch / artifacts   the script, its outputs and the run's artifacts are read and written as you
  frostline device trust PATH         a file the service user cannot read (or any file on a shared box) is copied, as you,
                                      to /var/tmp/frostline-stage-UID/ first
  an inner call with --expect-*       (from a `run` script) the evidence of an unmet expectation is fetched readable by you
  --device NAME / FROSTLINE_DEVICE    passed on as --device on every hand-over

Everything else is passed through unchanged (stdin, stdout, stderr, exit code).
sudo is always /usr/bin/sudo (a build system may put a refusing `sudo` first on PATH).
Output: JSON when your stdout is not a terminal or with --json, else plain lines (FROSTLINE_OUTPUT is passed on).
"""
import argparse
import contextlib
import json
import base64
import os
import tempfile
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable, Generator
from functools import cache
from pathlib import Path
from typing import Any, NoReturn

ENTRY = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'frostline_client.py')   # the command's entry point: it runs from the bytecode cache

HOME = os.path.realpath(os.environ.get('FROSTLINE_HOME') or '/opt/frostline')   # the resolved kit: the sudo rule names its bin/frostline


def _recorded_service_user():
    try:
        return Path('/etc/frostline/user').read_text().strip() or 'frostline'
    except OSError:   # missing, or a record this account cannot read: the name every kit defaults to; `svc` and `job` refuse in that case (they say why)
        return 'frostline'


SVC = os.environ.get('FROSTLINE_SERVICE_USER') or _recorded_service_user()
BIN = os.path.join(HOME, 'bin/frostline')
FRONT = os.path.join(HOME, 'libexec/frostline-client/frostline-linux-arm64')
# lab 3 v50: never whatever `sudo` is first on PATH (swift-build's bin/ has a refusing stub; MEASURED by the build stream)
sys.path.insert(0, os.path.join(HOME, 'stack/tools'))


DEVICE_ARG = None   # lab 4 L4-0225: --device NAME (or FROSTLINE_DEVICE, or saved default device), handed over explicitly on every sudo call


# Verbs the Go front (canon/go/cmd/frostline) answers itself; this client is never their entry (ruling 34).
GO_FRONT_VERBS = ('mcp',)


def read_default_device():
    """the device of this caller's agent session (FROSTLINE_SESSION, or the `frostline mcp` connection's own), or None without one.
    B2 (root's ruling 1, 11-20): the default device belongs to a session, never to the account"""
    import frostline_names as NAMES
    import frostline_session as SES
    try:
        name = SES.device()
    except SES.SessionError:
        return None
    return None if not name or NAMES.device_name_error(name, allow_auto=False) else name


def take_device(argv):
    """(argv without the first --device NAME / --device=NAME, NAME or None); never inside `exec`'s tool arguments or after --"""
    out, dev, k = [], None, 0
    while k < len(argv):
        x = argv[k]
        if x in ('--', 'exec'):
            return out + argv[k:], dev
        if dev is None and x == '--device' and k + 1 < len(argv):
            dev = argv[k + 1]
            k += 2
            continue
        if dev is None and x.startswith('--device='):
            dev = x.split('=', 1)[1]
            k += 1
            continue
        out.append(x)
        k += 1
    return out, dev


@cache
def core_dispatch_catalog() -> frozenset[str]:
    catalog = json.loads(Path(__file__).with_name('core-dispatch.json').read_text())
    return frozenset(name for name, status in catalog['verbs'].items() if status == 'public')


def go_served_verbs() -> frozenset[str]:
    """the verbs the Go core answers itself; the Python CLI only declares their arguments and refuses them"""
    return frozenset(json.loads(Path(__file__).with_name('core-dispatch.json').read_text())['go'])


PATH_PARENTS = frozenset({'app', 'device', 'state'})


def verb_path(words):
    """the verb a call names: its first word, or the two words of a path verb (`state push`); each is dispatched on its own"""
    return ' '.join(words[:2]) if len(words) > 1 and words[0] in PATH_PARENTS else (words[0] if words else '')


def dispatch_argv(args, interactive, device=None):
    from frostline_human import strip_global_flags

    catalog = core_dispatch_catalog()
    stripped, _ = strip_global_flags(take_device(args)[0])
    verb = verb_path(stripped)
    dev = device or (None if take_device(args)[1] else (DEVICE_ARG or os.environ.get('FROSTLINE_DEVICE')))
    tail = (['--device', dev] if dev else []) + list(args)
    if verb in catalog:
        return [FRONT, '_dispatch', '--', *tail]
    mark = ['--run-owner-only'] if os.environ.get('FROSTLINE_RUN_ID') else []
    return [BIN] + mark + tail   # the account is the one that runs the CLI: no hand-over to another user


def code_mode_command(args):
    """Use the socket directly for calls without caller-side preparation."""
    import frostline_human as H

    argv, called = take_device(args)
    argv, _ = H.strip_global_flags(argv)
    if argv[:1] == ['look'] and any(x == '--out' or x.startswith('--out=') for x in argv):   # the front's public route writes the PNG as you
        device = None if called else DEVICE_ARG
        return [FRONT, *(['--device', device] if device else []), *args]
    # a Go-served verb has no Python path; only a checked tap keeps its Python verb, which gathers the caller's evidence
    if argv and verb_path(argv) in go_served_verbs() and not (argv[0] == 'tap' and wants_expectation(argv)):
        return dispatch_argv(args, False)
    return [sys.executable, '-B', os.path.abspath(ENTRY), *args]


def env_for(json_out):
    env = dict(os.environ, FROSTLINE_OUTPUT='json' if json_out else 'human',
               FROSTLINE_CALLER=os.environ.get('USER') or os.environ.get('LOGNAME') or '')
    return env


def wants_expectation(argv):
    """whether this command can end in an unmet expectation: `expect`, or an action with --expect-* (options before a bare --)"""
    if not argv:
        return False
    opts = argv[1:argv.index('--')] if '--' in argv[1:] else argv[1:]
    return argv[0] == 'expect' or any(x.startswith('--expect-') for x in opts)


def evidence_dir():
    for d in (Path.cwd(), Path.home(), Path('/tmp')):
        if os.access(d, os.W_OK):
            return d
    return Path('/tmp')


def fetch_evidence(o, interactive, dest=None):
    """lab 5 r9: an unmet expectation names a screenshot and a tree in the run directory, which is the service user's: the
    caller could not open either (canon on 4.37.5 r1, DOGFOOD-2 #11). Copy both next to the caller and name the copies in
    the result; a file that cannot be fetched keeps no path (never a path the caller cannot read) and says why."""
    dest = Path(dest) if dest else evidence_dir()
    for key in ('screenshot', 'tree'):
        src = o.get(key)
        if not isinstance(src, str):
            continue
        name = os.path.basename(src)
        q = subprocess.run(dispatch_argv(['_evidence', name], interactive), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           env=env_for(True))
        good = q.returncode == 0 and (q.stdout.startswith(b'\x89PNG') if key == 'screenshot' else q.stdout[:1] in (b'[', b'{'))
        try:
            if not good:
                raise OSError('the service did not return it')
            out = dest / ('expect-' + name)
            out.write_bytes(q.stdout)
            o[key] = str(out)
        except OSError as e:
            del o[key]
            o.setdefault('evidence_error', '%s not copied to you: %s' % (key, e.strerror or e))
    return o


def expect_as_caller(passthrough, cmd, json_out, interactive, quiet=False):
    """run a command that states an expectation; when it is not met, the evidence is copied to the caller (fetch_evidence)"""
    import frostline_human as H
    p = subprocess.run(dispatch_argv(passthrough, interactive), stdout=subprocess.PIPE, env=env_for(True))
    out = p.stdout.decode(errors='replace').strip().splitlines()
    try:
        o = json.loads(out[-1])
        if not isinstance(o, dict):
            raise ValueError
    except (ValueError, IndexError):
        sys.stdout.write(''.join(x + '\n' for x in out))
        return p.returncode
    if o.get('error') == 'expectation':
        o = fetch_evidence(o, interactive)
    if json_out:
        print(json.dumps(o, ensure_ascii=False, separators=(',', ':')))
        return p.returncode
    import frostline_ui as U
    ui = U.UI(json_out=False)
    if o.get('ok', True) is False and o.get('error'):
        sys.stderr.write('\n'.join(H.failure(ui, o.get('cmd') or cmd, o.get('error'), o.get('message'), o)) + '\n')
    elif not quiet:
        lines = H.render(ui, o.get('cmd') or cmd, o)
        if lines:
            print('\n'.join(lines))
    return p.returncode


CALLER_UMASK = os.umask(0o022)
os.umask(CALLER_UMASK)


# lab 4 L4-0228 (#438 review H3/M1/M2): a stage is private to you and the service user. Stages used to be world-readable
# (inputs 0755/0644) or world-writable (outputs 0777) under a 0711 root, and their paths are in the sudo argv (ps): any account
# on the box could read a staged flow folder (mode-600 files and all) or plant files and links in an output stage. Now every
# stage folder is 0700 with a POSIX ACL that gives the service user (and, by default ACL, you) access; files the service user
# writes there inherit it. A filesystem without ACLs falls back to the old modes, with one warning, and private files are
# still never staged for a flow.
ACL_ACCESS, ACL_DEFAULT = 'system.posix_acl_access', 'system.posix_acl_default'
_ACL = {}


def _svc_uid():
    if 'svc' not in _ACL:
        try:
            import pwd
            _ACL['svc'] = pwd.getpwnam(SVC).pw_uid
        except (KeyError, ImportError):
            _ACL['svc'] = None
    return _ACL['svc']


def _acl_bytes(entries):
    import struct
    return struct.pack('<I', 2) + b''.join(struct.pack('<HHI', t, perm, i) for t, perm, i in sorted(entries))


def share(path, write=True):
    """PATH (yours; a folder or file in a stage) for you and the service user only. True when an ACL did it."""
    st = os.lstat(path)
    if os.path.islink(path):
        return True
    import stat as st_
    is_dir = st_.S_ISDIR(st.st_mode)
    x = 1 if (is_dir or st.st_mode & 0o111) else 0
    me, svc, undef = os.getuid(), _svc_uid(), 0xFFFFFFFF
    own = 6 | x
    if svc is None or svc == me:
        os.chmod(path, 0o700 if is_dir else (0o600 | (0o100 if x else 0)))
        return True
    sp = (6 if write or is_dir else 4) | x
    try:
        os.setxattr(path, ACL_ACCESS, _acl_bytes([(1, own, undef), (2, sp, svc), (4, 0, undef), (0x10, sp, undef),
                                                  (0x20, 0, undef)]), follow_symlinks=False)
        if is_dir:
            os.setxattr(path, ACL_DEFAULT, _acl_bytes([(1, 7, undef), (2, 7, me), (2, 7, svc), (4, 0, undef), (0x10, 7, undef),
                                                       (0x20, 0, undef)]), follow_symlinks=False)
        return True
    except OSError as e:
        if team_member():   # lab 4 L4-0233 (#438 second review N11): on a shared box, no ACL means no stage (never 0777)
            raise OSError(e.errno or 95, '%s has no POSIX ACLs, so it cannot be staged for the service user alone on a shared box '
                          '(ask an admin to mount /var/tmp with ACL support)' % path)
        if not _ACL.get('warned'):
            _ACL['warned'] = True
            sys.stderr.write('frostline: %s has no POSIX ACLs: staged files fall back to modes other accounts can read\n' % path)
        os.chmod(path, (0o777 if write else 0o755) if is_dir else ((0o666 if write else 0o644) | (0o111 if x else 0)))
        return False


def share_tree(top, write=True):
    """share() TOP and everything under it (symlinks are left alone)"""
    share(top, write)
    if os.path.isdir(top) and not os.path.islink(top):
        for r, ds, fs in os.walk(top):
            for n in ds + fs:
                share(os.path.join(r, n), write)


def not_service_user():
    """there is no service user in this release: every account that runs this client is a caller"""
    return True


def team_member():
    """no team in this release: the account that runs the CLI owns everything it touches"""
    return False


def must_stage(path):
    """lab 4 L4-0233 (#438 second review N3/N6): on a shared box the CLI reads a member's input paths only from their stage
    (through a stage fd), so every input is staged; on a single-user box only what the service user cannot read"""
    return False


def _private_file(dirpath, name):
    """copytree ignore: files only their owner can read (secrets: an env file, keys) are never staged"""
    out = []
    for n in name:
        try:
            st = os.lstat(os.path.join(dirpath, n))
        except OSError:
            continue
        if not (st.st_mode & 0o044) and not os.path.isdir(os.path.join(dirpath, n)):
            out.append(n)
            if not SKIPPED:
                sys.stderr.write('frostline: owner-only files (mode 600, e.g. %s) are left out of the staged copy '
                                 '(chmod g+r a file the tool needs)\n' % os.path.join(dirpath, n))
            SKIPPED.append(n)
    return out


SKIPPED = []


def no_home(src):
    """lab 4 L4-0228/L4-0233: your home itself (or / or above) is never copied whole into a stage"""
    src = Path(src).resolve()
    home = Path.home().resolve()
    if src.is_dir() and (src == Path('/') or src == home or src in home.parents):
        raise PermissionError(13, 'will not copy %s (your home or above) into a stage: use a folder of its own' % src)


def caller_stage_path():
    return Path('/var/tmp/frostline-stage-%d' % os.getuid())


def stage_root():
    root = caller_stage_path()
    root.mkdir(mode=0o711, exist_ok=True)
    if os.lstat(root).st_uid != os.getuid() or os.path.islink(root):
        raise OSError('%s is not yours; remove it and retry' % root)
    os.chmod(root, 0o711)
    return root


def snapshot_archive(path, *, wire_limit=None):
    """Write a bounded member snapshot before exposing it to the service."""
    import frostline_human as H

    archive = path.with_name(path.name + '.fl-input.tar')
    root_fd = open_source(path.absolute())
    try:
        with archive.open('xb') as stream:
            write_input_tar(root_fd, path.name, stream, preserve_links=False, wire_limit=wire_limit)
    except H.AddError as e:
        raise OSError(str(e)) from e
    finally:
        os.close(root_fd)


def open_source(src):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    parent_flags = os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC
    fd = os.open('/', parent_flags)
    try:
        if '..' in src.parts:
            raise OSError('source path must not contain ..')
        for part in src.parts[1:-1]:
            child = os.open(part, parent_flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(src.name or '.', flags, dir_fd=fd)
    finally:
        os.close(fd)


def write_input_tar(root_fd, name, stream, *, preserve_links, wire_limit=None):
    """Serialize a bounded tree of pinned inputs with the caller's credentials."""

    import frostline_human as H
    import frostline_openat

    max_wire_bytes = H.APP_ARCHIVE_BYTES + (128 << 20) if preserve_links else H.APP_ARCHIVE_BYTES
    if wire_limit is not None:
        max_wire_bytes = min(max_wire_bytes, wire_limit)
    total, count = 0, 0

    class LimitedWriter:
        remaining = max_wire_bytes

        def write(self, block):
            self.remaining -= len(block)
            if self.remaining < 0:
                raise H.AddError('The serialized app input exceeds the archive byte limit')
            return stream.write(block)

    with tarfile.open(fileobj=LimitedWriter(), mode='w|') as tar:
        def add(fd, rel):
            nonlocal total, count
            st = os.fstat(fd)
            count += 1
            H.check_archive_entry(str(rel), count, total)
            item = tarfile.TarInfo(str(rel))
            if stat.S_ISDIR(st.st_mode):
                item.type, item.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(item)
                with os.scandir(fd) as children:
                    for entry in children:
                        path = rel / entry.name
                        if preserve_links and (entry.name.startswith('._') or entry.name == '.DS_Store'):
                            continue
                        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
                        if entry.is_symlink():
                            if preserve_links:
                                target = os.readlink(entry.name, dir_fd=fd)
                                resolved = Path(os.path.normpath(path.parent / target))
                                if Path(target).is_absolute() or not resolved.is_relative_to(name):
                                    raise H.AddError('The bundle link %s must stay inside the app.' % path)
                                count += 1
                                H.check_archive_entry(str(path), count, total)
                                link = tarfile.TarInfo(str(path))
                                link.type, link.linkname = tarfile.SYMTYPE, target
                                tar.addfile(link)
                                continue
                            child = frostline_openat.open_beneath(root_fd, path.relative_to(name), flags, follow_links=True)
                        else:
                            child = os.open(entry.name, flags | os.O_NOFOLLOW, dir_fd=fd)
                        try:
                            add(child, path)
                        finally:
                            os.close(child)
                return
            if not stat.S_ISREG(st.st_mode) or not st.st_mode & 0o044:
                raise H.AddError('The input contains a special or owner-only file: %s' % rel)
            total += st.st_size
            H.check_archive_entry(str(rel), count, total)
            item.size, item.mode = st.st_size, 0o644 | (st.st_mode & 0o111)
            with os.fdopen(os.dup(fd), 'rb') as body:
                tar.addfile(item, body)
            after = os.fstat(fd)
            if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (st.st_size, st.st_mtime_ns, st.st_ctime_ns):
                raise H.AddError('The input changed during staging: %s' % rel)

        add(root_fd, Path(name))


def stage_copy(src):
    """copy SRC (a dir or a file) as you into a fresh dir under /var/tmp/frostline-stage-UID/, for you and the service user
    (L4-0228: share_tree); returns (the staged path, the stage dir to remove afterwards). On a team box files only you can
    read are left out, and your home itself (or /) is never copied whole."""
    import shutil
    import tempfile
    src = Path(src).resolve()
    shared_box = team_member()   # L4-0233 (#438 second review N9)
    if shared_box:
        no_home(src)
    d = Path(tempfile.mkdtemp(prefix='x', dir=str(stage_root())))
    dst = d / src.name
    try:
        if src.is_dir():
            shutil.copytree(src, dst, symlinks=not shared_box, ignore=_private_file if shared_box else None)
        else:
            shutil.copy2(src, dst)
        if shared_box:
            snapshot_archive(dst)
        elif not_service_user():
            # the service reads only a member-produced snapshot from any sudo caller (#899), so a single owner makes one as
            # well; an input the snapshot refuses (an owner-only or special file) still stages as before, without one
            try:
                snapshot_archive(dst)
            except OSError:
                dst.with_name(dst.name + '.fl-input.tar').unlink(missing_ok=True)
        snapshot = dst.with_name(dst.name + '.fl-input.tar')
        if not_service_user() and snapshot.exists():
            share(snapshot, False)
        share_tree(dst, False)
        share(d, False)
        return dst, d
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise


def stage_member_input_args(raw, argv):
    """Stage `device trust PATH`'s file (the one path-valued input still served here): always on a shared box; on a
    single-user box when the service user cannot read it (lab 4 t100: `device trust ~/.cache/.../ca.pem` failed with EACCES)."""
    if not argv:
        return raw
    index = 2
    if argv[:2] != ['device', 'trust'] or len(argv) <= index:
        return raw  # every other path-valued input is the Go front's (callerio)
    value = argv[index]
    if not team_member() and not must_stage(Path(value).expanduser()):
        return raw  # single-user box: the service user reads it in place
    staged, directory = stage_copy(Path(value).expanduser())
    import atexit
    import shutil
    atexit.register(shutil.rmtree, directory, True)
    STAGED.append(True)
    result = list(raw)
    position = result.index(value, result.index(argv[0]) + 1)
    result[position] = str(staged)
    argv[index] = str(staged)
    return result


STAGED = []   # lab 3 v50: set when an argument was staged: the hand-over then runs (not execs) so cleanup runs at exit


def handover(argv, interactive, env):
    if STAGED:
        sys.exit(subprocess.call(dispatch_argv(argv, interactive), env=env))
    command = dispatch_argv(argv, interactive)
    os.execve(command[0], command, env)


def _out_fail(cmd, json_out, msg, nxt, code=2, error='permission', recovery=None):
    if error == 'removed':
        sys.stderr.write(f'removed: {msg}\n')
    else:
        sys.stderr.write('x %s\n  Next:  %s\n' % (msg[0].upper() + msg[1:], nxt))
    if json_out:
        print(json.dumps({'ok': False, 'cmd': cmd, 'error': error, 'message': msg, 'next': nxt, 'exit': code, **({'recovery': recovery} if recovery else {})}))
    return code


# Inside the account's mount namespace /var/lib/frostline is its state folder; outside, that path is not this folder, so a
# file written there is not where the caller named it (REVIEW-1952 F4). The record says that we are inside.
STATE_VIEW = '/var/lib/frostline'
NAMESPACE_RECORD = '/etc/frostline/userns.json'


def unseen_output(target) -> str | None:
    """why a folder the caller named would not hold what is written there, or None"""
    path = Path(os.path.normpath(Path(target).absolute()))
    if path.is_relative_to(STATE_VIEW) and os.path.exists(NAMESPACE_RECORD):
        return ('%s is where frostline sees its own state: a file written there would not be at that path for you. '
                'Name a folder outside it' % STATE_VIEW)
    return None


class OutputDirectory:
    """Pin every destination component before dispatch and keep it through publication.

    Relative paths and missing directories are supported. Symlink components and
    '..' are refused: callers must supply the physical directory path instead.
    Descriptors prevent redirected writes; validation detects renamed/replaced
    components without reopening or adopting their replacements.
    """
    def __init__(self, target):
        self.fds, self.edges = [], []
        flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            path = Path(target).absolute()
            if '..' in path.parts:
                raise OSError(22, 'output path must not contain ..')
            if why := unseen_output(path):
                raise OSError(22, why)
            self.fds.append(os.open('/', flags))
            for name in path.parts[1:]:
                parent = self.fds[-1]
                try:
                    os.mkdir(name, dir_fd=parent)
                except FileExistsError:
                    pass
                expected = os.stat(name, dir_fd=parent, follow_symlinks=False)
                fd = os.open(name, flags, dir_fd=parent)
                self.fds.append(fd)
                actual = os.fstat(fd)
                if (expected.st_dev, expected.st_ino) != (actual.st_dev, actual.st_ino):
                    raise OSError(116, "output directory changed while opening")
                self.edges.append((parent, name, fd))
            self.fd = self.fds[-1]
            self.validate()
        except BaseException:
            self.close()
            raise

    def validate(self):
        for parent, name, fd in self.edges:
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            pinned = os.fstat(fd)
            if (current.st_dev, current.st_ino) != (pinned.st_dev, pinned.st_ino):
                raise OSError(116, 'output directory identity changed; stage retained')

    def close(self):
        for fd in reversed(self.fds):
            os.close(fd)
        self.fds = []


def member_devices_up(inventory, account):
    """How many devices this account has up (the ceiling on its concurrent runs); at least one."""
    count = 0
    for row in inventory.get('devices', []) if isinstance(inventory, dict) else []:
        if (isinstance(row, dict) and not row.get('internal') and row.get('owner') in (None, account)
                and row.get('state') not in ('ended', 'failed', 'orphaned')):
            count += 1
    return max(1, count)


def _json_usage_parser(verb: str, description: str | None = None) -> argparse.ArgumentParser:
    """An argparse parser for a caller verb that answers a bad option as the CLI does: one JSON usage error, exit 2."""

    class Parser(argparse.ArgumentParser):
        def error(self, message: str) -> NoReturn:
            print(json.dumps({'ok': False, 'cmd': verb, 'error': 'usage', 'message': message,
                              'next': 'frostline %s --help' % verb}, ensure_ascii=False))
            sys.exit(2)

    return Parser(prog='frostline ' + verb, description=description)


def watch_as_caller(argv, interactive):
    from contextlib import redirect_stdout
    from io import StringIO

    import frostline_region_record as region
    from frostline_run_verbs import watch_action

    parser = _json_usage_parser('watch', description='Observe a region while steps act.')
    region.add_watch_arguments(parser)
    args = parser.parse_args(argv)

    def reply(value):
        print(json.dumps(value, ensure_ascii=False, separators=(',', ':')))
        return 0 if value.get('ok') else 2

    if args.video and not args.out:
        return reply({'ok': False, 'error': 'usage', 'message': '--video keeps the video in --out DIR: name a folder'})
    if args.out and (why := unseen_output(args.out)):   # before the steps act
        return reply({'ok': False, 'error': 'usage', 'message': why, 'next': 'frostline watch ... --out /tmp/watch'})

    try:
        from frostline_run_verbs import watch_steps
        actions = ','.join('()=>' + watch_action(step) for step in watch_steps(args.during))
        locator = (dict(zip(('x', 'y', 'w', 'h'), region.point_rect(args.target), strict=True))
                   if re.fullmatch(r'-?[0-9.]+(,-?[0-9.]+){3}', args.target) else args.target)
        region.target_args(locator)
        options = json.dumps({'target': locator, 'frames': args.frames,
                              'scale': 'native' if args.scale == 'native' else 1})
    except (ValueError, OSError, UnicodeError, region.RegionError) as error:
        return reply({'ok': False, 'error': 'usage', 'message': str(error)[:200]})
    script = (
        'const actions=[];const result=d.watch({...' + options + ',during:()=>{for (const step of '
        + '[' + actions + ']) {'
        'let action;try {action=step();} catch (error) {'
        'action={ok:false,error:error.code,message:error.message};}'
        'actions.push({ok:action.ok,error:action.error,message:action.message});'
        'if(!action.ok) return action;}}});'
        'console.log(JSON.stringify({...result,actions}));'
    )
    out = StringIO()
    video_dir = None
    with contextlib.ExitStack() as held:
        if args.video:   # the broker leaves the encoded video here; it is copied into --out below, as you
            video_dir = held.enter_context(tempfile.TemporaryDirectory(prefix='fl-watch-video-'))
            held.enter_context(_environment({'FROSTLINE_WATCH_VIDEO': video_dir}))
        with redirect_stdout(out):
            run_as_caller(['run', '--mcp-images'], True, interactive, inline_script=script)
        kept_video = sorted(os.listdir(video_dir)) if video_dir else []
        kept_bytes = {name: (Path(video_dir) / name).read_bytes() for name in kept_video} if video_dir else {}
    run_receipt: dict[str, Any] = {}
    observation: dict[str, Any] = {'ok': False, 'error': 'capture', 'message': 'watch returned no observation'}
    try:
        receipt = json.loads(out.getvalue())
        if isinstance(receipt, dict):
            run_receipt = receipt
            parsed = json.loads(run_receipt.get('stdout') or '')
            if isinstance(parsed, dict):
                observation = parsed
    except (ValueError, TypeError):
        pass
    observation['run'] = run_receipt.get('run_id')
    observation['_images'] = run_receipt.get('_images', [])
    actions = observation.get('actions')
    failed = next((action for action in actions if isinstance(action, dict) and not action.get('ok')), None) \
        if isinstance(actions, list) else None
    if failed is not None or run_receipt.get('ok') is False:
        failed = failed or {}
        observation.update(ok=False, error=failed.get('error') or run_receipt.get('error') or observation.get('error'),
                           message=failed.get('message') or run_receipt.get('message') or observation.get('message'))
    if args.out and observation.get('ok'):
        try:
            with _pinned_folder(Path(args.out)) as fd:
                kept = {k: v for k, v in observation.items() if k != '_images'}
                _write_in(fd, 'watch.json', json.dumps(kept, ensure_ascii=False, indent=2).encode() + b'\n')
                for image in observation.get('_images') or []:
                    data = image.get('data') if isinstance(image, dict) else image
                    if isinstance(data, str):
                        _write_in(fd, 'strip.png', base64.b64decode(data))
                        break
                for name, data in kept_bytes.items():
                    _write_in(fd, name, data)
            observation['out'] = args.out
        except (OSError, ValueError) as error:
            observation.update(ok=False, error='artifact', message='could not write %s: %s' % (args.out, str(error)[:120]))
    return reply(observation)


@contextlib.contextmanager
def _environment(values: dict[str, str]) -> Generator[None]:
    """VALUES in this process's environment for the block (the broker runs in this process, as the caller)"""
    before = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for key, old in before.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


def _write_in(fd, name, data):
    """one new file in a pinned folder (never through a link, never over a file already there)"""
    file = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
    with os.fdopen(file, 'wb') as stream:
        stream.write(data)


@contextlib.contextmanager
def _pinned_folder(path: Path) -> Generator[int]:
    """dj-field B7: the folder made and pinned as the caller (OutputDirectory), validated again before it is released"""
    folder = OutputDirectory(path)
    try:
        yield folder.fd
        folder.validate()
    finally:
        folder.close()


def artifacts_as_caller(argv):
    import frostline_artifacts as ART
    import frostline_run as RUN
    import frostline_run_policy as auth
    from frostline_run_verbs import artifact_root

    try:
        raw = os.environ.get(auth.MCP_AUTH_ENV)
        policy = auth.mcp_run_auth(raw, os.getuid()) if raw is not None else None
        reply = ART.cli(artifact_root(policy, RUN.state_dir()), argv,
                        parser=_json_usage_parser('artifacts'), open_dir=_pinned_folder)
    except (OSError, ValueError, auth.Refused):
        reply = {'ok': False, 'error': 'permission', 'message': 'could not resolve the caller artifact area'}
    print(json.dumps(reply))
    return 0 if reply.get('ok') else 2


def run_as_caller(argv, json_out, interactive, *, inline_script=None):
    """Run a code-mode script as the calling member: a check file, stdin (-), or inline_script (a caller inside this client)."""
    import frostline_run as RUN

    rest = argv[1:]
    code_inline, stdin_script, timeout, out_tokens, wait = None, False, RUN.DEFAULT_TIMEOUT_S, RUN.DEFAULT_OUT_TOKENS, 0
    lang, source_path, capture_images, source_name = None, None, False, None

    def fail(error, message, next_step='frostline help run'):
        result = RUN.cap_result(dict(ok=False, cmd='run', error=error, message=message, next=next_step, exit=2),
                                RUN.output_budget(out_tokens) or RUN.DEFAULT_OUT_TOKENS)
        print(RUN.format_run_human(result), file=sys.stderr)
        if result.get('next'):
            print('  Next:  ' + result['next'], file=sys.stderr)
        if json_out:
            print(json.dumps(result, ensure_ascii=False, separators=(',', ':')))
        return result['exit']

    code_inline = inline_script
    k = 0
    while k < len(rest):
        tok = rest[k]
        if tok == '-' and code_inline is None and not stdin_script:
            stdin_script = True
            k += 1
        elif tok == '--timeout' and k + 1 < len(rest):
            timeout = rest[k + 1]
            k += 2
        elif tok.startswith('--timeout='):
            timeout = tok.split('=', 1)[1]
            k += 1
        elif tok == '--out-tokens' and k + 1 < len(rest):
            out_tokens = rest[k + 1]
            k += 2
        elif tok.startswith('--out-tokens='):
            out_tokens = tok.split('=', 1)[1]
            k += 1
        elif tok == '--wait' and k + 1 < len(rest):
            wait = rest[k + 1]
            k += 2
        elif tok.startswith('--wait='):
            wait = tok.split('=', 1)[1]
            k += 1
        elif tok == '--mcp-images' and json_out:
            capture_images = True
            k += 1
        elif tok == '--lang' and k + 1 < len(rest):
            lang = rest[k + 1]
            k += 2
        elif tok.startswith('--lang='):
            lang = tok.split('=', 1)[1]
            k += 1
        elif tok.startswith('--source='):
            source_name = tok.split('=', 1)[1]
            k += 1
        elif not tok.startswith('-') and source_path is None:
            source_path = tok
            k += 1
        else:
            return fail('usage', 'run takes a check file (.ts, .js or a .yaml flow) or stdin (-)')
    if lang is not None and lang not in ('js', 'ts', 'flow'):
        return fail('usage', '--lang is js, ts or flow')
    if source_name is not None and (not source_name or len(source_name) > 120 or '/' in source_name or '\0' in source_name):
        return fail('usage', '--source is the check file\'s name')
    if not os.geteuid():   # Code Mode and the other caller-side workflows run as the account itself; root is refused
        return fail('usage', 'run this workflow as your own account without sudo')
    if source_path is not None:
        if code_inline is not None or stdin_script or lang is not None or source_name is not None:
            return fail('usage', 'a check file sets its own kind and name: give only the file')
        try:   # this process runs where the caller is: the same reader as MCP execute({file})
            resolved = RUN.agent_file(source_path)
        except RUN.AgentFileError as error:
            return check_file_fail(error.record, json_out)
        script, lang, source_name = resolved['script'], resolved['lang'], resolved['source']
    elif code_inline is not None:
        script = code_inline
    elif stdin_script:
        script = sys.stdin.read(RUN.MAX_SCRIPT_BYTES + 1)
    else:
        return fail('usage', 'provide - for stdin or a .js or .ts file')

    try:
        run_seconds = float(timeout)
    except (ValueError, TypeError):
        run_seconds = 0.0
    deadline = [time.monotonic() + run_seconds]   # restarted when the run gets its device (after a --wait queue)

    def run_started():
        deadline[0] = time.monotonic() + run_seconds

    def _exec_cli(cli_args, run_id, cleanup=False, *, max_seconds: float | None = None, input_data=None):
        """one inner call as the member, within a wall budget (the run's deadline, at most RUN.MAX_CALL_S) and a byte budget on
        its reply, both enforced while it runs; the teardown of a run has its own budget past the run's deadline"""
        env = dict(env_for(True), FROSTLINE_RUN_ID=run_id)
        remaining = RUN.CLEANUP_BUDGET_S if cleanup else min(RUN.MAX_CALL_S, deadline[0] - time.monotonic())
        call_limited = max_seconds is not None and max_seconds < remaining
        if call_limited:
            remaining = max_seconds
        if remaining <= 0:
            return {'ok': False, 'error': 'timeout', 'message': 'the run reached its ' + RUN.timeout_advice(run_seconds) + ' before the inner call'}
        try:
            # a timeout gives sudo a chance to forward SIGTERM to the service-side command before the kill
            source = {'input_data': input_data} if input_data is not None else {}
            stdout, code, status = RUN.run_capped(code_mode_command(cli_args), env=env, timeout=remaining, **source)
        except OSError as error:
            return {'ok': False, 'error': 'cli', 'message': 'inner call could not start: %s' % (error.strerror or error)}
        if status == 'timeout':
            return {'ok': False, 'error': 'timeout', 'message': ('inner call reached its wait limit' if call_limited else 'inner call reached the end of the run\'s ' + RUN.timeout_advice(run_seconds))}
        if status == 'cut':
            return {'ok': False, 'error': 'outcome-unknown', 'message': 'the call was sent, then its channel ended: it may or may not have run, so it was not repeated'}
        if status == 'too-large':
            return {'ok': False, 'error': 'budget', 'message': 'inner call reply exceeds %d bytes' % RUN.MAX_CALL_REPLY_BYTES}
        try:
            return json.loads(stdout.decode(errors='replace').strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {'ok': False, 'error': 'cli', 'message': 'inner call returned no JSON (exit %d)' % code}

    device = DEVICE_ARG
    import pwd
    account = pwd.getpwuid(os.getuid()).pw_name

    # One policy decision for the whole admission (goru review finding 4): it is read once here and handed to run_script.
    token_policy = None
    import frostline_run_policy as SERVE
    raw_authority = os.environ.pop(SERVE.MCP_AUTH_ENV, None)
    if raw_authority is not None:
        try:
            token_policy = SERVE.mcp_run_auth(raw_authority, os.getuid())
            device = SERVE.device_for(token_policy, device)
        except (ValueError, SERVE.Refused) as error:
            return fail('permission', getattr(error, 'message', str(error)))
    policy = RUN.policy_status()

    def devices_up():   # the base of the run ceiling: a team member's device slots, else the devices up; asked only past one run
        import frostline_nsproto as ns
        with contextlib.suppress(OSError, EOFError, ValueError, ns.ProtocolError):
            if (slots := ns.call('slot.status', timeout=3).get('slots')) is not None:   # a personal box names none
                return slots
        with contextlib.suppress(OSError, ValueError, IndexError, subprocess.TimeoutExpired):
            query = subprocess.run(dispatch_argv(['device', 'list', '--json'], False),
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                   env=env_for(True), timeout=10)
            if not query.returncode:
                return member_devices_up(json.loads(query.stdout.decode(errors='replace').strip().splitlines()[-1]), account)
        return member_devices_up({}, account)

    if lang == 'flow':
        return flow_text_as_caller(script, source_name, device, token_policy, run_seconds, out_tokens, json_out, fail)
    out = RUN.run_script(script, _exec_cli, device=device, timeout=timeout, out_tokens=out_tokens,
                         wait=wait, policy=policy, devices_up=devices_up, on_start=run_started, lang=lang, capture_images=capture_images,
                         cleanup_cli=lambda cli_args, run_id: _exec_cli(cli_args, run_id, cleanup=True), token_policy=token_policy)
    out = dict(out, kind='script', **({'source': source_name} if source_name else {}))
    if json_out:
        print(json.dumps(out, ensure_ascii=False, separators=(',', ':')))
    else:
        print(RUN.format_run_human(out))
    return 0 if out.get('ok') else {'timeout': 5, 'type': 2}.get(out.get('error'), 1)


def check_file_fail(record: dict, json_out: bool) -> int:
    """a check file that could not be read where the caller is: the typed record (error, path, where, next), exit 2"""
    import frostline_run as RUN
    record = dict(record, cmd='run')
    print(RUN.format_run_human(dict(record, ok=False)), file=sys.stderr)
    if record.get('next'):
        print('  Next:  ' + record['next'], file=sys.stderr)
    if json_out:
        print(json.dumps(record, ensure_ascii=False, separators=(',', ':')))
    return 2


def flow_text_as_caller(text: str, source_name: str | None, device: str | None, token_policy: dict | None, run_seconds: float,
                        out_tokens: int | None, json_out: bool, fail: Callable[..., int]) -> int:
    """`run` of a Maestro flow check (a .yaml file, or `--lang flow` text from MCP execute or the laptop client): the text is
    written as you into a fresh folder of yours and run by `frostline test flow` as one call, with the run's deadline. The result
    keeps the run envelope (cmd run, kind flow, source) and names your file, never the copy."""
    import tempfile

    import frostline_run as RUN
    import frostline_run_policy as SERVE
    name = source_name if source_name and source_name.endswith(('.yaml', '.yml')) else 'check.yaml'
    if len(text.encode('utf-8')) > RUN.MAX_SCRIPT_BYTES:
        return fail('file-too-large', 'the flow is larger than %d KiB' % (RUN.MAX_SCRIPT_BYTES >> 10))
    if os.environ.get(SERVE.PIPE_ENV) and (why := SERVE.piped_flow_refusal(text)):
        return fail('usage', why)
    if token_policy is not None:
        try:
            SERVE.authorize_code_call(token_policy, device, ['test', 'flow', name])
        except SERVE.Refused as error:
            return fail('scope', error.message, error.next or 'frostline help run')
    if not 0 < run_seconds <= RUN.MAX_TIMEOUT_S:
        return fail('usage', 'timeout must be between 0.5 and %g s' % RUN.MAX_TIMEOUT_S)
    folder = Path(tempfile.mkdtemp(prefix='frostline-check-'))
    path = folder / name
    t0 = time.monotonic()
    try:
        path.write_text(text)
        os.chmod(path, 0o644)   # a flow holds no secrets; the service account reads the staged copy
        argv = [sys.executable, '-B', os.path.abspath(ENTRY), *(['--device', device] if device else []), 'test', 'flow', str(path), '--json']
        try:
            stdout, code, status = RUN.run_capped(argv, env=env_for(True), timeout=run_seconds)
        except OSError as error:
            return fail('cli', 'the flow could not start: %s' % (error.strerror or error))
        if status == 'timeout':
            return fail('timeout', 'the flow ran past the run deadline (%g s); pass --timeout for a longer check' % run_seconds)
        try:
            flow = json.loads(stdout.decode(errors='replace').strip().splitlines()[-1])
        except (ValueError, IndexError):
            flow = None
        if not isinstance(flow, dict):
            return fail('cli', 'frostline test flow returned no JSON (exit %d)' % code)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    shown = source_name or 'the flow'
    # the flow names its file by the path it ran from: this folder, or the stage the member front copied it to
    copy = re.compile(r'[^"\s]*' + re.escape(folder.name) + r'/' + re.escape(name))
    flow = json.loads(copy.sub(lambda _m: shown, json.dumps(flow)))
    flow.pop('cmd', None)
    out = RUN.cap_result(dict(flow, ok=bool(flow.get('ok')) and code == 0, cmd='run', kind='flow',
                              **({'source': source_name} if source_name else {}),
                              wall_ms=round((time.monotonic() - t0) * 1000.0, 1)),
                         RUN.output_budget(out_tokens) or RUN.output_budget(RUN.DEFAULT_OUT_TOKENS))
    if json_out:
        print(json.dumps(out, ensure_ascii=False, separators=(',', ':')))
    else:
        print(RUN.format_run_human(out))
    return 0 if out['ok'] else (code or 1)


RESTRICTED_FORWARD_STEPS = frozenset(('_forward-agent', '_forward-ended'))   # the supervisor's own steps


# The markers of a call that did not come from a person's own shell, in precedence order: (variable, what to call it)
RESTRICTED_ORIGINS = (
    ('SSH_ORIGINAL_COMMAND', 'SSH forced command'),
    ('FROSTLINE_SERVE_CHILD', 'serve'),
    ('FROSTLINE_RUN_ID', 'code mode'),
    ('FROSTLINE_MCP_RUN_AUTH', 'MCP'),
    ('FROSTLINE_MCP_CHILD', 'MCP'),
    ('FROSTLINE_JOURNAL_VIA', 'journal'),
    ('FROSTLINE_GATED', 'member gate'),   # frostline_names.GATE_ENV: a step of another command
)


def restricted_origin() -> str | None:
    return next((route for marker, route in RESTRICTED_ORIGINS if marker in os.environ), None)


def dispatch_extension(raw, env_dev, session):
    import frostline_cliux as CU
    import frostline_ext as EXT
    import frostline_names as NAMES

    command = EXT.command(raw)
    if command is None:
        return
    verb, tail, device, json_out = command
    shipped = verb in EXT.SHIPPED_WORKFLOWS and not CU.help_requested(tail)
    if not shipped and EXT.is_reserved(verb):
        return
    if shipped:
        import frostline_human as H

        tail, explicit_device = take_device(tail)
        tail, flags = H.strip_global_flags(tail)
        device = device or explicit_device or env_dev or read_default_device()
        json_out = H.wants_json(json_out or flags['json'])
    uid = os.getuid()
    if not uid or uid != os.geteuid() or not not_service_user():
        return
    if restricted_origin():
        return
    restricted = team_member()
    kit = Path(__file__).resolve().parents[2]
    resolved = EXT.resolve_open(verb, kit, os.environ.get('PATH', ''),
                                restricted=restricted, shipped_only=shipped)
    if resolved is None:
        return
    path, fd = resolved
    try:
        device = device or env_dev or read_default_device()
        if problem := NAMES.device_name_error(device):
            sys.exit(_out_fail(verb, json_out, problem, 'frostline help', error='usage'))
        try:
            EXT.exec_extension(path, tail, device=device, session=session, json_out=json_out,
                               fd=fd, wrapper=os.environ.get('FROSTLINE_WRAPPER'), restricted=restricted)
        except OSError as e:
            sys.exit(_out_fail(verb, json_out, 'cannot run the extension (%s)' % e.strerror,
                               'check that frostline-%s is executable' % verb, code=126))
    finally:
        os.close(fd)


def main():
    global DEVICE_ARG
    import frostline_cliux as CU
    import frostline_human as H
    raw = sys.argv[1:]
    sys.argv[1:], explicit_dev = take_device(raw)
    env_dev = os.environ.get('FROSTLINE_DEVICE') or None
    import frostline_session as SES
    session = os.environ.get(SES.ENV)
    if session and not SES.valid_id(session):
        sys.stderr.write('frostline: FROSTLINE_SESSION is a session id: letters, digits and hyphens, at most 14 characters (`frostline mcp` makes one)\n')
        sys.exit(2)
    origin = restricted_origin()
    argv, flags = H.strip_global_flags(sys.argv[1:])
    json_out = H.wants_json(flags['json'])
    cmd = argv[0] if argv else ''
    if removed := CU.removed_box_command(argv):
        sys.exit(_out_fail(cmd, json_out, removed, 'frostline help', error='removed'))
    dispatch_extension(raw, env_dev, session)
    saved_dev = read_default_device()
    import frostline_names as NAMES
    if cmd == 'up' and CU.argv_exposes_app_url(argv[1:]):
        sys.exit(_out_fail(cmd, json_out, CU.APP_ARG_URL_ERROR, 'frostline help up', code=2, error='usage'))
    if cmd.split('=', 1)[0] == '--dev-overlay':
        sys.exit(_out_fail('up', json_out, '--dev-overlay requires the developer UID without sudo', None))
    if cmd in GO_FRONT_VERBS and not CU.help_requested(argv[1:]):   # ruling 34: these verbs run in the Go front
        sys.exit(_out_fail(cmd, json_out, 'frostline %s runs in the frostline front, not this client' % cmd,
                           'frostline %s' % cmd, code=2, error='usage'))
    DEVICE_ARG = explicit_dev or env_dev or (saved_dev if cmd != 'mcp' else None)
    if DEVICE_ARG:
        os.environ['FROSTLINE_DEVICE'] = DEVICE_ARG
    if problem := NAMES.device_name_error(DEVICE_ARG, allow_auto=argv[:2] != ['app', 'add']):
        sys.exit(_out_fail(cmd, json_out, problem, 'frostline help ' + cmd, error='usage'))
    interactive = sys.stdin.isatty()
    passthrough = list(sys.argv[1:])
    import frostline_guard as G
    G.detach_stdin(argv)   # tooling lane: sudo (use_pty) and the CLI's children no longer eat the caller's stdin
    if cmd == 'watch':
        sys.exit(watch_as_caller(argv[1:], interactive))
    if cmd == 'artifacts':
        sys.exit(artifacts_as_caller(argv[1:]))

    if argv and argv[0] not in ('exec', 'mcp') and CU.help_requested(argv[1:]):
        # --help wins over positionals: `frostline app add --help` was staged as a path ("no file or folder at --help")
        handover(passthrough, interactive, env_for(json_out))
    if argv[:1] and argv[0] in RESTRICTED_FORWARD_STEPS and origin:
        sys.exit(_out_fail(cmd, json_out, 'forward changes require a direct shell as your Unix account',
                           'frostline net status', error='permission'))
    if argv[:1] == ['_forward-agent']:   # the box end of a laptop's forward: this account's own agent, which asks the namespace service for its lease
        device = ['--device', DEVICE_ARG] if DEVICE_ARG else []
        os.execv('/usr/bin/python3', ['/usr/bin/python3', '-B', str(Path(__file__).resolve().with_name('frostline.py')), *device, '_forward-agent', *argv[1:]])
    if argv and argv[0] == 'run' and argv[1:2] not in (['show'], ['list']) and not CU.help_requested(argv[1:]):
        sys.exit(run_as_caller(argv, json_out, interactive))
    try:
        passthrough = stage_member_input_args(passthrough, argv)
    except OSError as e:
        sys.exit(_out_fail(argv[0], json_out, str(e), 'frostline help %s' % argv[0], code=125, error='stage'))
    if wants_expectation(argv) and not_service_user():   # lab 5 r9: the evidence of an unmet expectation, readable by you
        sys.exit(expect_as_caller(passthrough, argv[0], json_out, interactive, flags['quiet']))
    handover(passthrough, interactive, env_for(json_out))


def journal_cli(argv, code, t0m: float, t0u: float):
    """direction rule 8 for a CLI call outside MCP on the installed route: the service CLI runs behind sudo, which drops the journal variables, so the
    CLIENT (the member's own process) writes the line, from what it has: the verb, the times and the exit code (1 is `other`). An MCP server's own CLI
    children are not counted twice: FROSTLINE_JOURNAL_VIA is set for them, and `mcp` itself is journaled per call by the proxy."""
    try:
        import frostline_errors as ERR
        if not ERR.journal_path() or os.environ.get(ERR.JOURNAL_VIA_ENV):
            return
        import frostline_human as H
        args, _ = H.strip_global_flags(argv)
        verb = args[0] if args else ''
        if verb == 'mcp':
            return
        verb = verb if re.fullmatch(r'[a-z][a-z-]{0,31}', verb) else 'unknown'
        record = {'ok': True} if code == 0 else {'ok': False, 'error': ERR.CLASS_BY_EXIT.get(code, 'other')}
        ERR.journal_write(ERR.journal_entry(verb, 'cli', t0m, t0u, (time.monotonic() - t0m) * 1000.0, record, device=DEVICE_ARG, exit_code=code))
    except Exception:   # noqa: BLE001 - a journal never fails a call
        pass


def _guarded_main() -> None:
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except PermissionError as e:   # lab 3 v51: a path you cannot read is a clean 125, never a traceback
        cmd = next((x for x in sys.argv[1:] if not x.startswith('-')), 'frostline')
        msg = 'cannot read %s as you (%s)' % (e.filename or '?', e.strerror or 'permission denied')
        sys.stderr.write('frostline %s: %s\n' % (cmd, msg))
        if '--json' in sys.argv:
            (sys.stderr if cmd == 'exec' else sys.stdout).write(json.dumps({'ok': False, 'cmd': cmd, 'error': 'permission', 'message': msg, 'exit': 125}) + '\n')
        sys.exit(125)


def entry():
    """what running the command does: frostline_client.py (the entry point) calls it; the call is journaled once the command ends"""
    _t0m, _t0u, _code = time.monotonic(), time.time(), 0
    try:
        _guarded_main()
    except SystemExit as e:
        _code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        raise
    finally:
        journal_cli(sys.argv[1:], _code, _t0m, _t0u)


if __name__ == '__main__':
    entry()
