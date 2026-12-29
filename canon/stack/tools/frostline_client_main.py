#!/usr/bin/env python3
"""frostline_client.py (devx DX-0006): the Python half of `frostline` on an installed box, for what the Go front does not serve.

The Go front (libexec/frostline-client) answers every public verb. It hands a command here only when the catalog gives it no
public core route: bare `frostline` and its help, `run` (Code Mode scripts), `watch`, `artifacts`, `gc`, `setup`, `help TOPIC`,
`device trust|untrust` and the underscore steps. Those still run as the service user through sudo (install.sh adds one
NOPASSWD rule for exactly /opt/frostline/bin/frostline), and this client, running as you, keeps your files on your side:

  frostline run / watch / artifacts   the script, its outputs and the run's artifacts are read and written as you
  an inner call with --expect-*       (from a `run` script) the evidence of an unmet expectation is fetched readable by you
  --device NAME / FROSTLINE_DEVICE    passed on as --device on every hand-over

Everything else is passed through unchanged (stdin, stdout, stderr, exit code).
sudo is always /usr/bin/sudo (a build system may put a refusing `sudo` first on PATH).
Output: JSON when your stdout is not a terminal or with --json, else plain lines (FROSTLINE_OUTPUT is passed on).
"""
import argparse
import contextlib
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import time
from collections.abc import Generator
from functools import cache
from pathlib import Path
from typing import NoReturn

import frostline_errors as ERR

ENTRY = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'frostline_client.py')   # the command's entry point: it runs from the bytecode cache



def _installed_home() -> str:
    """the kit this file sits in, else the prefix the installer recorded (root's /etc/frostline/home), else the default prefix"""
    kit = Path(__file__).resolve().parents[2]
    if (kit / 'KIT-MANIFEST.sha256').is_file():
        return str(kit)
    try:
        home = Path('/etc/frostline/home').read_text().strip()
    except OSError:
        home = ''
    return home if home.startswith('/') else '/opt/frostline'


HOME = os.path.realpath(os.environ.get('FROSTLINE_HOME') or _installed_home())   # the resolved kit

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


def not_service_user():
    """there is no service user in this release: every account that runs this client is a caller"""
    return True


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


def handover(argv, interactive, env):
    command = dispatch_argv(argv, interactive)
    os.execve(command[0], command, env)


def _out_fail(cmd: str, json_out: bool, msg: str, step: ERR.Step | None, code: int = 2, error: str = 'permission', recovery: object = None) -> int:
    said = step.said(DEVICE_ARG) if step else {}
    import frostline_human as H

    first = f'removed: {msg}' if error == 'removed' else f'x {msg[0].upper()}{msg[1:]}'
    sys.stderr.write('\n'.join([first, *H.next_lines(said, '  ')]) + '\n')
    if json_out:
        print(json.dumps({'ok': False, 'cmd': cmd, 'error': error, 'message': msg, **said, 'exit': code, **({'recovery': recovery} if recovery else {})}))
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


def _json_usage_parser(verb: str, description: str | None = None) -> argparse.ArgumentParser:
    """An argparse parser for a caller verb that answers a bad option as the CLI does: one JSON usage error, exit 2."""

    class Parser(argparse.ArgumentParser):
        def error(self, message: str) -> NoReturn:
            print(json.dumps({'ok': False, 'cmd': verb, 'error': 'usage', 'message': message,
                              **ERR.Step(*verb.split(), '--help').said()}, ensure_ascii=False))
            sys.exit(2)

    return Parser(prog='frostline ' + verb, description=description)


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
    import frostline_run_policy as auth

    try:
        raw = os.environ.get(auth.MCP_AUTH_ENV)
        policy = auth.mcp_run_auth(raw, os.getuid()) if raw is not None else None
        auth.require_identity(policy)
        if policy is None or (not auth.delegated(policy) and 'name' not in policy):   # the member's own run files (cli/coderun)
            state = Path(os.environ.get('XDG_STATE_HOME') or (Path.home() / '.local/state')).expanduser() / 'frostline'
            state.mkdir(parents=True, exist_ok=True, mode=0o700)
            root = (state / 'code-mode-files').resolve()
        else:
            root = auth.area(policy).resolve()
        reply = ART.cli(root, argv, parser=_json_usage_parser('artifacts'), open_dir=_pinned_folder)
    except (OSError, ValueError, auth.Refused):
        reply = {'ok': False, 'error': 'permission', 'message': 'could not resolve the caller artifact area'}
    print(json.dumps(reply))
    return 0 if reply.get('ok') else 2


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
    kit = Path(__file__).resolve().parents[2]
    resolved = EXT.resolve_open(verb, kit, os.environ.get('PATH', ''),
                                restricted=False, shipped_only=shipped)
    if resolved is None:
        return
    path, fd = resolved
    try:
        device = device or env_dev or read_default_device()
        if problem := NAMES.device_name_error(device):
            sys.exit(_out_fail(verb, json_out, problem, ERR.Step('help'), error='usage'))
        try:
            EXT.exec_extension(path, tail, device=device, session=session, json_out=json_out,
                               fd=fd, wrapper=os.environ.get('FROSTLINE_WRAPPER'), restricted=False)
        except OSError as e:
            sys.exit(_out_fail(verb, json_out, 'cannot run the extension (%s)' % e.strerror,
                               ERR.Step(hint='check that frostline-%s is executable' % verb), code=126))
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
        sys.exit(_out_fail(cmd, json_out, *removed, error='removed'))
    dispatch_extension(raw, env_dev, session)
    saved_dev = read_default_device()
    import frostline_names as NAMES
    if cmd == 'up' and CU.argv_exposes_app_url(argv[1:]):
        sys.exit(_out_fail(cmd, json_out, CU.APP_ARG_URL_ERROR, ERR.Step('help', 'up'), code=2, error='usage'))
    if cmd.split('=', 1)[0] == '--dev-overlay':
        sys.exit(_out_fail('up', json_out, '--dev-overlay is not offered by the installed command', None))
    if cmd in GO_FRONT_VERBS and not CU.help_requested(argv[1:]):   # ruling 34: these verbs run in the Go front
        sys.exit(_out_fail(cmd, json_out, 'frostline %s runs in the frostline front, not this client' % cmd,
                           ERR.Step(hint='use the installed command'), code=2, error='usage'))
    DEVICE_ARG = explicit_dev or env_dev or (saved_dev if cmd != 'mcp' else None)
    if DEVICE_ARG:
        os.environ['FROSTLINE_DEVICE'] = DEVICE_ARG
    if problem := NAMES.device_name_error(DEVICE_ARG, allow_auto=argv[:2] != ['app', 'add']):
        sys.exit(_out_fail(cmd, json_out, problem, ERR.Step('help', *([cmd] if cmd else [])), error='usage'))
    interactive = sys.stdin.isatty()
    passthrough = list(sys.argv[1:])
    import frostline_guard as G
    G.detach_stdin(argv)   # tooling lane: sudo (use_pty) and the CLI's children no longer eat the caller's stdin
    if cmd == 'artifacts':
        sys.exit(artifacts_as_caller(argv[1:]))

    if argv and argv[0] not in ('exec', 'mcp') and CU.help_requested(argv[1:]):
        # --help wins over positionals: `frostline app add --help` was staged as a path ("no file or folder at --help")
        handover(passthrough, interactive, env_for(json_out))
    if argv[:1] and argv[0] in RESTRICTED_FORWARD_STEPS and origin:
        sys.exit(_out_fail(cmd, json_out, 'forward changes require a direct shell as your Unix account',
                           ERR.Step('net', 'status'), error='permission'))
    if argv[:1] == ['_forward-agent']:   # the box end of a laptop's forward: this account's own agent, which asks the namespace service for its lease
        device = ['--device', DEVICE_ARG] if DEVICE_ARG else []
        # imported with the caller's own bytecode cache, as bin/frostline does: as a script all of it was compiled at each start (MEASURED: 0.47 s of a start behind a dev server)
        load = ('import sys; sys.argv[0] = sys.argv.pop(1); sys.path.insert(0, sys.argv[0].rpartition("/")[0]); import frostline_pyc; '
                'frostline_pyc.use(sys.argv[0]); import frostline; frostline.main()')
        os.execv('/usr/bin/python3', ['/usr/bin/python3', '-B', '-P', '-c', load, str(Path(__file__).resolve().with_name('frostline.py')), *device, '_forward-agent', *argv[1:]])
    if argv and argv[0] == 'run' and argv[1:2] not in (['show'], ['list']) and not CU.help_requested(argv[1:]):
        sys.exit(_out_fail('run', json_out, 'frostline run runs in the frostline front, not this client', ERR.Step('run', '--help'),
                           code=2, error='usage'))
    if wants_expectation(argv) and not_service_user():   # lab 5 r9: the evidence of an unmet expectation, readable by you
        sys.exit(expect_as_caller(passthrough, argv[0], json_out, interactive, flags['quiet']))
    handover(passthrough, interactive, env_for(json_out))


def journal_cli(argv, code, t0m: float, t0u: float):
    """direction rule 8 for a CLI call outside MCP on the installed route: the service CLI runs behind sudo, which drops the journal variables, so the
    CLIENT (the member's own process) writes the line, from what it has: the verb, the times and the exit code (1 is `other`). An MCP server's own CLI
    children are not counted twice: FROSTLINE_JOURNAL_VIA is set for them, and `mcp` itself is journaled per call by the proxy."""
    try:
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
