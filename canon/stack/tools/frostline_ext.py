"""Installed client extension discovery. The service CLI has no extension dispatcher.

Extension contract notes:
- Extensions must be regular, readable, executable files (execute-only 0111 binaries are
  skipped because the pinned resolver opens the file O_RDONLY before fexecve).
- Extensions execute as the caller via fexecve (`os.execve(fd)`). The dispatcher rejects
  pinned executables with setuid/setgid bits or file capabilities.
- Because execution uses fexecve, interpreter scripts (`#!`) receive a `/dev/fd/N` script path
  as `$0` (requiring usable `/dev/fd` / procfs) and must not locate support files via `$0`.
"""

from collections.abc import Iterator
import errno
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import TypedDict

# Keep in sync with frostline.py's top-level parser. Early verbs, aliases and the
# separate serve entry point are reserved by the client too.
PARSER_VERBS = frozenset("""
    add appearance apps artifacts audio autopsy back bench data devices
    doctor down expect find flow forward frame gc help key
    logs look ls-prep motion multitouch net ocr open-url pinch posture prewarm ps push-file
    record relaunch remove report rotate run screenshot
    selftest snapshot stats status swipe take tap tap-label test
    trust type ui-tree up wait wait-for wait-stable watch
""".split())
# removed verbs stay reserved: each still answers with the command that does its job now
REMOVED_VERBS = frozenset('capture do double-tap explore hold locate session strip use wait-home'.split())
LAPTOP_VERBS = frozenset('compare context control dev exec flb job project push recipe restart-app svc'.split())
SHIPPED_WORKFLOWS: frozenset[str] = frozenset()   # compare moved into the Go front; this seam is kept for the next workflow
NAME = re.compile(r'[a-z][a-z0-9-]{0,31}')
MANIFEST_SUFFIX = '.ext.json'
MAX_MANIFEST_BYTES = 4096


class Extension(TypedDict):
    name: str
    description: str
    example: str
    replaces: dict[str, str]


def extension_dir(prefix: str | Path | None = None) -> Path:
    kit = Path(prefix) if prefix is not None else Path(__file__).resolve().parents[2]
    return kit / 'libexec' / 'frostline'


def is_reserved(name: str) -> bool:
    from frostline_cliux import ALIASES, EXTRA_VERBS

    return name in PARSER_VERBS or name in LAPTOP_VERBS or name in REMOVED_VERBS or name in ALIASES or name in EXTRA_VERBS or name == 'serve'


def _manifest_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = {}
    for key, value in pairs:
        if key == 'public' and key in fields:
            raise ValueError('duplicate public field')
        fields[key] = value
    return fields


def parse_manifest(name: str, data: bytes) -> Extension | None:
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValueError(f'manifest exceeds {MAX_MANIFEST_BYTES} bytes')
    try:
        row = json.loads(data, object_pairs_hook=_manifest_fields)
    except RecursionError as error:
        raise ValueError('manifest exceeds the JSON nesting limit') from error
    if not isinstance(row, dict) or not isinstance(row.get('public'), bool):
        raise ValueError('expected a manifest object with a boolean public field')
    if not row['public']:
        return None
    if is_reserved(name):
        raise ValueError('extension name is reserved by a builtin command or alias')
    description = row.get('description', 'Shipped Frostline extension')
    example = row.get('example', f'frostline {name} --help')
    replaces = row.get('replaces', {})
    if not isinstance(description, str) or not isinstance(example, str) or not isinstance(replaces, dict) or not all(
            isinstance(old, str) and isinstance(new, str) for old, new in replaces.items()):
        raise ValueError('description and example must be strings, and replaces must map strings to strings')
    clean = lambda value: ''.join(char for char in value if char.isprintable())  # noqa: E731
    return {'name': name, 'description': clean(description), 'example': clean(example),
            'replaces': {clean(old): clean(new) for old, new in replaces.items()}}


def _read_manifest(root: Path, name: str, *, shipped: bool = True) -> Extension | None:
    path = root / (name + MANIFEST_SUFFIX)
    fd = _open_pinned_file(path, shipped=shipped, executable=False)
    if fd is None:
        raise ValueError('manifest is not a protected regular file')
    with os.fdopen(fd, 'rb') as stream:
        return parse_manifest(name, stream.read(MAX_MANIFEST_BYTES + 1))


def shipped_extensions(prefix: str | Path | None = None, *, issues: list[str] | None = None) -> Iterator[Extension]:
    """Describe public extensions and optionally collect invalid manifest diagnostics."""
    root = extension_dir(prefix)
    for path in sorted(root.glob('*' + MANIFEST_SUFFIX)):
        name = path.name.removesuffix(MANIFEST_SUFFIX)
        if not NAME.fullmatch(name):
            continue
        try:
            row = _read_manifest(root, name)
            if row is not None:
                if not _shipped(root / ('frostline-' + name)):
                    raise ValueError('public executable is not a protected regular executable')
                yield row
        except (OSError, ValueError) as error:
            if issues is not None:
                issues.append(f'{path.name}: {error}')


def extension_help() -> list[str]:
    rows = list(shipped_extensions())
    return ['', 'Installed extensions', *[
        f'  {row["name"]:<25} {row["description"]}' for row in rows
    ]] if rows else []


def replacement(argv: list[str]) -> tuple[str, str] | None:
    if not argv:
        return None
    command = argv[0]
    words = argv[1:]
    if '--' in words:
        words = words[:words.index('--')]
    for row in shipped_extensions():
        for old, new in row['replaces'].items():
            verb, _, flag = old.partition(' ')
            if verb == command and (not flag or any(word.partition('=')[0] == flag for word in words)):
                return old, new
    return None


def command(argv):
    """Return (verb, tail, device, json) for a command with only supported prefix flags."""
    device, json_out, i = None, False, 0
    while i < len(argv):
        arg = argv[i]
        if NAME.fullmatch(arg):
            return arg, argv[i + 1:], device, json_out
        if arg == '--device' and i + 1 < len(argv):
            i += 1
            device = argv[i]
        elif arg.startswith('--device='):
            device = arg.partition('=')[2]
        elif arg == '--json':
            json_out = True
        elif arg not in ('-v', '--verbose', '-q', '--quiet'):
            return None
        i += 1
    return None


def _fstat(fd, path=None):
    return os.fstat(fd)


def _fd_executable_access(fd, metadata):
    proc_fd = f'/proc/self/fd/{fd}'
    if os.path.exists('/proc/self/fd'):
        return os.access(proc_fd, os.X_OK)
    uid = os.geteuid()
    if uid == metadata.st_uid:
        return bool(metadata.st_mode & stat.S_IXUSR)
    groups = set(os.getgroups()) if hasattr(os, 'getgroups') else set()
    groups.add(os.getegid())
    if metadata.st_gid in groups:
        return bool(metadata.st_mode & stat.S_IXGRP)
    return bool(metadata.st_mode & stat.S_IXOTH)


def _executable_fd(fd, *, shipped=False, path=None):
    try:
        metadata = _fstat(fd, path)
    except OSError:
        return False
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & (stat.S_ISUID | stat.S_ISGID):
        return False
    if shipped and (metadata.st_uid != 0 or metadata.st_mode & 0o022):
        return False
    if hasattr(os, 'getxattr'):
        try:
            os.getxattr(fd, 'security.capability')
        except OSError as e:
            if e.errno not in (errno.ENODATA, errno.ENOTSUP, errno.EOPNOTSUPP):
                return False
        else:
            return False
    return _fd_executable_access(fd, metadata)


def _open_pinned_file(path, *, shipped=False, executable: bool = True):
    """Walk from `/` without following symlinks and pin a validated executable or manifest."""
    if not path.is_absolute() or '..' in path.parts:
        return None
    dir_flags = os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        dfd = os.open('/', dir_flags)
    except OSError:
        return None
    cur = Path('/')
    try:
        if shipped:
            st = _fstat(dfd, cur)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
                return None
        for part in path.parts[1:-1]:
            cur = cur / part
            try:
                child = os.open(part, dir_flags, dir_fd=dfd)
            except OSError:
                return None
            os.close(dfd)
            dfd = child
            st = _fstat(dfd, cur)
            if not stat.S_ISDIR(st.st_mode):
                return None
            if shipped and (st.st_uid != 0 or st.st_mode & 0o022):
                return None
        try:
            fd = os.open(path.name, file_flags, dir_fd=dfd)
        except OSError:
            return None
    finally:
        os.close(dfd)
    if executable:
        valid = _executable_fd(fd, shipped=shipped, path=path)
    else:
        try:
            st = _fstat(fd, path)
            owners = (0,) if shipped else (0, os.geteuid())
            valid = stat.S_ISREG(st.st_mode) and st.st_uid in owners and not st.st_mode & 0o022
        except OSError:
            valid = False
    if not valid:
        os.close(fd)
        return None
    return fd


def _shipped(path):
    fd = _open_pinned_file(path, shipped=True)
    if fd is None:
        return False
    os.close(fd)
    return True


def _caller_open(path, cwd):
    if not path.is_absolute() or '.frostline' in path.parts:
        return None
    try:
        target = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if target.is_relative_to(cwd) or '.frostline' in target.parts:
        return None
    fd = _open_pinned_file(target, shipped=False)
    if fd is None:
        return None
    if os.path.exists('/proc/self/fd'):
        try:
            actual = Path(os.readlink(f'/proc/self/fd/{fd}'))
        except OSError:
            os.close(fd)
            return None
        if actual.is_relative_to(cwd) or '.frostline' in actual.parts:
            os.close(fd)
            return None
    return target, fd


def _caller_target(path, cwd):
    found = _caller_open(path, cwd)
    if found is None:
        return None
    target, fd = found
    os.close(fd)
    return target


def _path_candidates(filename, search_path, cwd):
    # Path.cwd() returns the physical directory. Resolve directory links too so
    # an absolute alias of cwd or a project's .frostline cannot opt into discovery.
    for entry in search_path.split(os.pathsep):
        directory = Path(entry)
        if not directory.is_absolute() or '.frostline' in directory.parts:
            continue
        try:
            directory = directory.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if directory == cwd or '.frostline' in directory.parts:
            continue
        yield directory / filename


def resolve_shipped_adapter(kind: str, prefix: Path) -> tuple[Path, int] | None:
    if not NAME.fullmatch(kind):
        return None
    path = prefix / 'libexec' / 'frostline' / ('frostline-reload-' + kind)
    fd = _open_pinned_file(path, shipped=True)
    return (path, fd) if fd is not None else None


def resolve_open(name, prefix, search_path, *, restricted, shipped_only: bool = False):
    """Resolve an extension and return (path, pinned_fd) bound to the exact validated file object."""
    if not NAME.fullmatch(name):
        return None
    workflow = shipped_only and name in SHIPPED_WORKFLOWS
    if not workflow and is_reserved(name):
        return None
    filename = 'frostline-' + name
    shipped = extension_dir(prefix) / filename
    if (fd := _open_pinned_file(shipped, shipped=True)) is not None:
        if workflow or _declared_public(shipped.parent, name, shipped=True):
            return shipped, fd
        os.close(fd)
        return None
    if restricted or shipped_only:
        return None
    try:
        shipped.lstat()
    except FileNotFoundError:
        pass
    except OSError:
        return None
    else:
        return None
    cwd = Path.cwd()
    for candidate in _path_candidates(filename, search_path, cwd):
        if found := _caller_open(candidate, cwd):
            if _declared_public(candidate.parent, name, shipped=False):
                return found
            os.close(found[1])
    return None


def _declared_public(root: Path, name: str, *, shipped: bool) -> bool:
    try:
        return _read_manifest(root, name, shipped=shipped) is not None
    except (OSError, ValueError):
        return False


def resolve(name, prefix, search_path, *, restricted):
    found = resolve_open(name, prefix, search_path, restricted=restricted)
    if found is None:
        return None
    path, fd = found
    os.close(fd)
    return path


def _valid_wrapper_path(raw_path):
    if not raw_path:
        return None
    path = Path(raw_path)
    if path.name != 'frostline' or not path.is_absolute() or '..' in path.parts or '.frostline' in path.parts:
        return None
    try:
        target = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if target.name != 'frostline' or not target.is_absolute() or '.frostline' in target.parts:
        return None
    fd = _open_pinned_file(target, shipped=False)
    if fd is None:
        return None
    try:
        st = _fstat(fd, target)
        uid = os.geteuid()
        if st.st_uid not in (0, uid):
            return None
        if st.st_mode & stat.S_IWOTH:
            return None
        if st.st_uid == 0 and (st.st_mode & 0o022):
            return None
        if os.path.exists('/proc/self/fd'):
            try:
                actual = Path(os.readlink(f'/proc/self/fd/{fd}'))
            except OSError:
                return None
            if actual != target:
                return None
        parent_fd = os.open(target.parent, os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            pst = _fstat(parent_fd, target.parent)
        finally:
            os.close(parent_fd)
        if pst.st_uid not in (0, uid):
            return None
        if (pst.st_mode & stat.S_IWOTH) and not (pst.st_mode & stat.S_ISVTX):
            return None
        if pst.st_uid == 0 and (pst.st_mode & 0o022) and not (pst.st_mode & stat.S_ISVTX):
            return None
    except OSError:
        return None
    finally:
        os.close(fd)
    return str(target)


def _public_wrapper(search_path, wrapper=None):
    if pinned := _valid_wrapper_path(wrapper):
        return pinned
    cwd = Path.cwd()
    invoked = Path(sys.argv[0])
    if invoked.name == 'frostline' and _caller_target(invoked, cwd):
        return str(invoked)
    for candidate in _path_candidates('frostline', search_path, cwd):
        if _caller_target(candidate, cwd):
            return str(candidate)
    return '/usr/local/bin/frostline'


def exec_extension(path, args, *, device, session, json_out, fd=None, wrapper=None, restricted: bool = False):
    # Only unprivileged callers reach here. Keep their runtime environment (including caller PATH)
    # and rebuild the Frostline namespace from the public extension contract.
    if wrapper is None:
        wrapper = os.environ.get('FROSTLINE_WRAPPER')
    env = {key: value for key, value in os.environ.items() if not key.startswith('FROSTLINE_')}
    if restricted:
        wrapper = Path('/usr/local/bin/frostline')
        wrapper_fd = _open_pinned_file(wrapper, shipped=True)
        if wrapper_fd is None:
            raise PermissionError(errno.EACCES, 'the installed Frostline wrapper is required', str(wrapper))
        os.close(wrapper_fd)
        env = {key: value for key, value in env.items()
               if not key.startswith(('LD_', 'PYTHON')) and key not in ('ENV', 'BASH_ENV')}
        env['PATH'] = '/usr/bin:/bin'
        env['FROSTLINE_BIN'] = str(wrapper)
    else:
        env['FROSTLINE_BIN'] = _public_wrapper(env.get('PATH', ''), wrapper=wrapper)
    if device:
        env['FROSTLINE_DEVICE'] = device
    if session:
        env['FROSTLINE_SESSION'] = session
    if json_out:
        env['FROSTLINE_JSON'] = '1'
    owned_fd = False
    target_fd = fd
    if target_fd is None:
        target_fd = _open_pinned_file(Path(path), shipped=restricted)
        if target_fd is None:
            raise PermissionError(errno.EACCES, 'extension is not an unprivileged regular executable', str(path))
        owned_fd = True
    try:
        # Re-check regular-file, set-ID, capability, and execute invariants on the exact fd being executed.
        if not _executable_fd(target_fd, shipped=restricted, path=Path(path)):
            raise PermissionError(errno.EACCES, 'extension is not an unprivileged regular executable', str(path))
        # The pinned fd check rejects set-ID executables and file capabilities. Leave
        # PR_SET_NO_NEW_PRIVS alone so FROSTLINE_BIN can use the same sudo -u frostline
        # handoff available in the caller's unprivileged shell. Restore the flag when
        # client-to-service IPC moves from setuid sudo to a Unix socket.
        # fexecve / execve(fd) of a #! script requires the descriptor to remain open across exec so the kernel
        # can pass /dev/fd/N to the interpreter; mark inheritable only at the final execve boundary.
        os.set_inheritable(target_fd, True)
        try:
            os.execve(target_fd, [str(path), *args], env)
        finally:
            os.set_inheritable(target_fd, False)
    finally:
        if owned_fd:
            os.close(target_fd)
