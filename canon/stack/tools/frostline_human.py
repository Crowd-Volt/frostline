"""frostline_human.py (devx DX-0004): what a person sees from the frostline CLI.

The agent contract does not change: when stdout is not a terminal (MCP, scripts, pipes) or with --json, every command
prints the same single JSON object as before. On a terminal, this module turns those objects into a few plain lines,
and turns failures into: what went wrong, why, and the exact next command (COPY.md is the copy deck).

Also here: the no-argument overview, `frostline add` / `frostline apps` (install a simulator build once, by name),
and app name resolution for `frostline up NAME`.
"""
import argparse
import contextlib
import json
import os
import re
import stat
import sys
import time
from collections import deque
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import frostline_cliux as CU
import frostline_ui as U
import frostline_users as USERS
from frostline_config import Config

SETTINGS_APP = 'Applications/Preferences.app'   # Apple's Settings, from the user's own runtime (frostline up settings)
SAFARI_APP = 'Applications/MobileSafari.app'
SAFARI_BUNDLE = 'com.apple.mobilesafari'


# ---------------------------------------------------------------------------------------------------- output mode

_RUNTIMES = []


def _runtimes() -> ModuleType:
    """frostline_runtimes.py beside this file (the default runtime, from the runtime descriptors); loaded once."""
    if not _RUNTIMES:
        import importlib.util as _ilu
        spec = _ilu.spec_from_file_location('frostline_runtimes', Path(__file__).resolve().with_name('frostline_runtimes.py'))
        if spec is None or spec.loader is None:
            raise SystemExit("frostline: cannot load the runtime catalog reader")
        m = _ilu.module_from_spec(spec)
        spec.loader.exec_module(m)
        _RUNTIMES.append(m)
    return _RUNTIMES[0]


def wants_json(argv_json=False):
    mode = os.environ.get('FROSTLINE_OUTPUT', '').lower()
    if argv_json or mode == 'json':
        return True
    if mode in ('human', 'plain'):
        return False
    try:
        return not os.isatty(1)
    except OSError:
        return True


def strip_global_flags(argv):
    """--json, -v/--verbose, -q/--quiet are accepted anywhere on the line. Returns (argv, flags)."""
    flags = {'json': False, 'verbose': False, 'quiet': False}
    out = []
    passthrough = False
    for x in argv:
        if x == '--':
            passthrough = True
        if not passthrough and x == '--json':
            flags['json'] = True
        elif not passthrough and x in ('-v', '--verbose'):
            flags['verbose'] = True
        elif not passthrough and x in ('-q', '--quiet'):
            flags['quiet'] = True
        else:
            out.append(x)
    return out, flags


# ---------------------------------------------------------------------------------------------------- the box

def mcp_install_line(device=None):
    import re
    user = os.environ.get('FROSTLINE_CALLER') or os.environ.get('SUDO_USER') or os.environ.get('USER') or 'you'
    device = device or user
    if device == 'frostline' or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*', device):
        device = 'you'
    return 'frostline mcp install --client claude --device %s' % device


def mcp_line(cfg):
    """The one line that connects an agent (Claude Code) to this box."""
    user = os.environ.get('FROSTLINE_CALLER') or os.environ.get('SUDO_USER') or os.environ.get('USER') or 'you'
    if user == 'frostline':
        user = 'you'
    return 'claude mcp add frostline -- ssh %s@%s frostline mcp' % (user, connect_host())


def connect_host():
    """lab 4 DOGFOOD-1 #19: a name the laptop knows, not this box's private address (it printed ssh dogfood@ followed by a private 10.x address):
    FROSTLINE_CONNECT_HOST or /etc/frostline/connect-host (the admin's choice), else the box's Tailscale name, else its
    host name"""
    import socket
    import subprocess

    v = os.environ.get('FROSTLINE_CONNECT_HOST', '').strip()
    if not v:
        try:
            v = Path('/etc/frostline/connect-host').read_text().strip()
        except OSError:
            v = ''
    if v and all(c.isalnum() or c in '.-_:[]' for c in v):
        return v
    try:
        import subprocess
        r = subprocess.run(['tailscale', 'status', '--json', '--peers=false'], capture_output=True, timeout=1.5)
        name = (json.loads(r.stdout or b'{}').get('Self') or {}).get('DNSName') or ''
        if r.returncode == 0 and name.strip('.'):
            return name.strip('.').split('.')[0]   # the MagicDNS short name every tailnet machine resolves
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return socket.gethostname()


def runtime_layer(cfg):
    try:
        m = json.loads((cfg.state / 'machine.json').read_text())
        return Path(m['runtime_base']['path'])
    except (OSError, ValueError, KeyError):
        try:
            key = _runtimes().default_setup_key()
        except SystemExit:
            return None
        p = Path(cfg.cache) / 'runtimes' / key
        return p if p.is_dir() else None


def apps_dir(cfg):
    return cfg.state / 'apps'


APP_PLIST_BYTES = 1 << 20


def read_app_plist(root: Path) -> dict | None:
    import plistlib

    try:
        plist = bundle_path(root.resolve(), 'Info.plist')
        fd = os.open(plist, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, 'rb') as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > APP_PLIST_BYTES:
                return None
            raw = stream.read(APP_PLIST_BYTES + 1)
        if len(raw) > APP_PLIST_BYTES:
            return None
        info = plistlib.loads(raw)
    except (OSError, ValueError, OverflowError, RecursionError, plistlib.InvalidFileException):
        return None
    if not isinstance(info, dict):
        return None
    for field in ('CFBundleIdentifier', 'CFBundleShortVersionString', 'CFBundleDisplayName', 'CFBundleName', 'CFBundleExecutable'):
        if field in info and not isinstance(info[field], str):
            return None
    platforms = info.get('CFBundleSupportedPlatforms')
    if platforms is not None and (not isinstance(platforms, list) or not all(isinstance(value, str) for value in platforms)):
        return None
    return info


def app_info(path):
    root = Path(path)
    info = read_app_plist(root)
    if info is None:
        return None
    platforms = info.get('CFBundleSupportedPlatforms')
    return {'name': root.stem, 'path': str(path), 'bundle_id': info.get('CFBundleIdentifier'),
            'version': info.get('CFBundleShortVersionString'), 'display': info.get('CFBundleDisplayName') or info.get('CFBundleName') or root.stem,
            'platforms': platforms, 'executable': info.get('CFBundleExecutable')}


RECIPE_GATED: bool = False
CALLER = None   # lab 4 L4-0224: set by frostline.py in multi-user mode (the account sudo names)


def _app_dirs(d):
    """(owner or None, .app dir): the shared apps at the top of STATE/apps and, lab 4 L4-0224, each caller's apps/<caller>/"""
    for p in sorted(d.iterdir()):
        if p.suffix == '.app' and p.is_dir():
            yield None, p
        elif p.is_dir() and not p.name.startswith('.') and p.suffix != '.app':
            for q in sorted(p.iterdir()):
                if q.suffix == '.app' and q.is_dir():
                    yield p.name, q


def list_apps(cfg):
    d = apps_dir(cfg)
    out = []
    if d.is_dir():
        for owner, p in _app_dirs(d):
            i = app_info(p)
            if i:
                if owner:   # lab 4 L4-0224: a caller's app is launched as owner/name
                    i['name'], i['owner'] = '%s/%s' % (owner, p.stem), owner
                else:
                    try:
                        by = json.loads(p.with_name(p.stem + '.added.json').read_text()).get('by')
                    except (OSError, ValueError, AttributeError):
                        by = None
                    i['owner'], i['shared'] = by, True
                if settings := launch_settings(p, cfg):
                    i['launch'] = settings
                out.append(i)
    return out


def norm(s):
    return re.sub(r'[^0-9a-z]+', '', s.casefold())


def resolve_app(cfg, name, *, check_path=None):
    """Resolve a literal .app or a registry name. Check filesystem results at the point they are selected."""
    p = Path(name).expanduser()
    if p.suffix == '.app' and p.is_dir():
        path = str(p.resolve())
        return check_path(path) if check_path is not None else path
    return resolve_registry_app(cfg, name)


def resolve_registry_app(cfg, name):
    """NAME among what the registry itself holds for this caller, never a path on disk: the runtime's Settings app, the caller's own apps,
    the shared ones, an exact OWNER/NAME. A result of this function is the registry's answer for the caller; any other path resolve_app
    returns came from the file system."""
    system_app = {
        'settings': SETTINGS_APP, 'preferences': SETTINGS_APP, 'iossettings': SETTINGS_APP,
        'safari': SAFARI_APP,
    }.get(norm(name))
    if system_app is not None:
        layer = runtime_layer(cfg)
        if layer and (layer / 'RuntimeRoot' / system_app / 'Info.plist').is_file():
            return str(layer / 'RuntimeRoot' / system_app)
        return None
    want = norm(name.removesuffix('.app'))
    apps = list_apps(cfg)
    if CALLER is not None:   # lab 4 L4-0224: a caller's own apps, then the shared ones; another caller's only as owner/name
        if '/' in name:
            hit = [a for a in apps if a['name'] == name.removesuffix('.app')]
            return hit[0]['path'] if len(hit) == 1 else None
        mine = [dict(a, name=a['name'].split('/', 1)[1]) for a in apps if a.get('owner') == CALLER and '/' in a['name']]
        shared = [a for a in apps if a.get('shared')]
        return _resolve_in(mine, name, want) or _resolve_in(shared, name, want)
    return _resolve_in(apps, name, want)


def _resolve_in(apps, name, want):
    exact = [a for a in apps if a['name'] == name.removesuffix('.app')]   # lab 4 L4-0136: `icecubes` next to `Ice Cubes` folds the same
    if len(exact) == 1:
        return exact[0]['path']
    for key in ('name', 'display', 'bundle_id'):
        hits = [a for a in apps if a.get(key) and norm(a[key]) == want]
        if len(hits) == 1:
            return hits[0]['path']
    hits = [a for a in apps if want and want in norm(a['name'])]
    return hits[0]['path'] if len(hits) == 1 else None


# ---------------------------------------------------------------------------------------------------- add

class AddError(Exception):
    def __init__(self, what, why=None, nxt=None):
        super().__init__(what)
        self.what, self.why, self.nxt = what, why, nxt


APP_ARCHIVE_BYTES = 4 << 30
APP_ARCHIVE_ENTRIES = 50000
APP_ARCHIVE_DEPTH = 48
APP_ARCHIVE_METADATA_BYTES = 64 << 20


def check_archive_entry(name, entries, size):
    p = Path(name)
    if p.is_absolute() or '..' in p.parts or len(p.parts) > APP_ARCHIVE_DEPTH:
        raise AddError('The archive has an unsafe path: %s' % name, 'Use a path inside the unpacked app.')
    if entries > APP_ARCHIVE_ENTRIES:
        raise AddError('The app exceeds the archive entry limit (%d)' % APP_ARCHIVE_ENTRIES)
    if size > APP_ARCHIVE_BYTES:
        raise AddError('The app exceeds the expanded byte limit (%d bytes)' % APP_ARCHIVE_BYTES)


def bundle_path(root, relative):
    """Resolve each link under the bundle, even when an intermediate component is a link."""
    relative = Path(relative)
    path, pending, links = root, deque(relative.parts), 0
    if relative.is_absolute():
        raise ValueError('expected a bundle-relative path')
    while pending:
        part = pending.popleft()
        if part == '..':
            if path == root:
                raise ValueError('the path leaves the bundle')
            path = path.parent
            continue
        child = path / part
        if child.is_symlink():
            target = Path(os.readlink(child))
            links += 1
            if target.is_absolute() or links > 40:
                raise ValueError('invalid bundle link')
            pending.extendleft(reversed(target.parts))
        else:
            path = child
    return path


def check_bundle_links(app):
    app = Path(app)
    if app.is_symlink() or not app.is_dir():
        raise AddError('The app bundle root must be a physical directory.')
    root = app.resolve()
    for directory, folders, files in os.walk(root, followlinks=False):
        for name in folders + files:
            path = Path(directory) / name
            if path.is_symlink():
                try:
                    bundle_path(root, path.relative_to(root))
                except (ValueError, OSError) as e:
                    raise AddError('The bundle link %s must stay inside the app.' % path.relative_to(root)) from e


def unpack_source(src, work, shown=None, *, reserve=None):
    """A .app directory, or a .tar/.tar.gz/.tgz/.zip holding one .app (macOS AppleDouble ._* files are dropped).
    Returns the .app directory inside work."""
    import shutil
    import tarfile
    import zipfile

    src = Path(src)
    if src.is_dir():
        if src.suffix != '.app':
            inner = [p for p in src.iterdir() if p.suffix == '.app' and p.is_dir()]
            if len(inner) != 1:
                raise AddError('%s is not an .app folder.' % src, 'Point at the simulator build itself, for example MyApp.app.',
                               'frostline add path/to/MyApp.app')
            src = inner[0]
        if src.is_symlink():
            raise AddError('The app bundle root must be a physical directory.')
        dst = work / src.name
        shutil.copytree(src, dst, symlinks=True, ignore=shutil.ignore_patterns('._*', '.DS_Store'))
        check_bundle_links(dst)
        return dst
    shown = shown or src.name
    name = src.name.lower()
    if name.endswith('.zip') or zipfile.is_zipfile(src):
        with src.open('rb') as stream:
            # Check central-directory bounds before ZipFile allocates its index.
            end = zipfile._EndRecData(stream)
            if not end:
                raise AddError('Cannot read the ZIP directory')
            check_archive_entry('.', end[zipfile._ECD_ENTRIES_TOTAL], 0)
            if end[zipfile._ECD_SIZE] > APP_ARCHIVE_METADATA_BYTES:
                raise AddError('The app exceeds the archive metadata limit')
            with zipfile.ZipFile(stream) as z:
                size = 0
                for index, entry in enumerate(z.infolist(), 1):
                    size += entry.file_size
                    check_archive_entry(entry.filename, index, size)
                    if not Path(entry.filename).name.startswith('._') and '__MACOSX' not in Path(entry.filename).parts:
                        if reserve is not None:
                            reserve(entry.file_size)
                        z.extract(entry, work)
    elif name == 'assembled.tar':
        # App-delta emits this uncompressed framing. Its payload goes through
        # the same confined staging extractor as a resident directory upload.
        try:
            USERS.extract_app_archive(src, work, reserve=reserve)
        except (OSError, ValueError, RuntimeError) as e:
            raise AddError('Cannot unpack the app archive: %s' % e) from e
    else:
        class AppTarInfo(tarfile.TarInfo):
            def _proc_member(self, archive):
                metadata = (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.SOLARIS_XHDTYPE,
                            tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK)
                archive.fl_entries = getattr(archive, 'fl_entries', 0) + 1
                check_archive_entry(self.name, archive.fl_entries, self.size)
                if self.type in metadata:
                    archive.fl_metadata = getattr(archive, 'fl_metadata', 0) + self.size
                    archive.fl_headers = getattr(archive, 'fl_headers', 0) + 1
                    if self.size > 1 << 20 or archive.fl_metadata > APP_ARCHIVE_METADATA_BYTES or archive.fl_headers > 8:
                        raise AddError('The app exceeds the archive metadata limit')
                else:
                    archive.fl_headers = 0
                if self.size < 0:
                    raise AddError('The app archive has an invalid tar entry size')
                if self.type == tarfile.GNUTYPE_SPARSE:
                    raise AddError('Sparse entries are not supported in app archives')
                return super()._proc_member(archive)

            def _reject_sparse(self, *args):
                raise AddError('Sparse entries are not supported in app archives')

            _proc_gnusparse_00 = _proc_gnusparse_01 = _proc_gnusparse_10 = _reject_sparse

        try:
            archive = tarfile.open(src, 'r|*', tarinfo=AppTarInfo)
        except tarfile.ReadError as e:
            raise AddError("%s isn't an app Frostline can read." % shown,
                           'Give it MyApp.app, or a .zip / .tar.gz with one .app inside (an iOS simulator build).',
                           'frostline add path/to/MyApp.app') from e
        with archive as t:
            size = 0
            for index, entry in enumerate(t, 1):
                size += entry.size
                check_archive_entry(entry.name, index, size)
                if entry.sparse:
                    raise AddError('Sparse entries are not supported in app archives')
                if not entry.isdev() and not entry.isfifo() and not Path(entry.name).name.startswith('._') and Path(entry.name).name != '.DS_Store':
                    if reserve is not None and entry.isfile():
                        reserve(entry.size)
                    t.extract(entry, work, filter='data')
    found = [p for p in work.rglob('*.app') if p.is_dir() and (p / 'Info.plist').is_file() and '.app' not in str(p.parent)]
    if not found:
        raise AddError('No .app inside %s.' % shown, 'It needs an iOS simulator build (a folder ending in .app).',
                       'frostline add path/to/MyApp.app')
    depth = min(len(p.relative_to(work).parts) for p in found)
    top = [p for p in found if len(p.relative_to(work).parts) == depth]
    if len(top) != 1:   # e.g. an app and a test host side by side: ask which
        raise AddError('%s holds %d apps: %s.' % (shown, len(top), ', '.join(str(p.relative_to(work)) for p in top[:4])),
                       'Frostline adds one app at a time.', 'unpack it and run: frostline add path/to/the/one.app')
    check_bundle_links(top[0])
    return top[0]   # deeper copies (test hosts under tests/, embedded apps) are left out


def check_build(app):
    i = app_info(app)
    name = i.get('executable') if i else None
    try:
        executable = bundle_path(Path(app).resolve(), name) if isinstance(name, str) and name else None
    except (ValueError, OSError):
        executable = None
    if not i or not i.get('bundle_id') or not executable or not executable.is_file():
        raise AddError("%s doesn't look like a complete app." % Path(app).name,
                       'Its Info.plist needs CFBundleIdentifier and CFBundleExecutable, and the executable must be inside.')
    plats = i.get('platforms') or []
    if plats and 'iPhoneSimulator' not in plats:
        raise AddError('%s is a device build (%s), not a simulator build.' % (Path(app).name, ', '.join(plats)),
                       'Frostline runs iOS simulator builds for arm64.',
                       'xcodebuild -sdk iphonesimulator -arch arm64 ... then frostline add the .app from Build/Products')
    return i


def signature_overrun(path):
    """tooling r8: how many bytes a Mach-O file runs past the end its own code signature states, per arm64 or thin slice:
    [(slice offset, signed end, real end)] for each slice that is longer; [] for a file that is fine, unsigned, or no Mach-O.
    The signature is the last thing in a signed Mach-O, so bytes after it (or inserted before it) mean the file was changed
    after signing; dyld then refuses it ("code signature invalid", errno 85: MEASURED lab 4 t102, Bitwarden's framework was
    234 bytes longer). Reads the headers only."""
    import struct
    out = []
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            head = f.read(4096)
            if len(head) < 32:
                return []
            magic = struct.unpack('>I', head[:4])[0]
            slices = []
            if magic in (0xcafebabe, 0xcafebabf):
                n, wide = struct.unpack('>I', head[4:8])[0], magic == 0xcafebabf
                if n > 16:   # a Java class file shares the magic
                    return []
                for i in range(n):
                    if wide:
                        _cpu, _sub, off, ln = struct.unpack('>iiQQ', head[8 + 32 * i:8 + 32 * i + 24])
                    else:
                        _cpu, _sub, off, ln = struct.unpack('>iiII', head[8 + 20 * i:8 + 20 * i + 16])
                    slices.append((off, ln))
            elif struct.unpack('<I', head[:4])[0] == 0xfeedfacf:
                slices.append((0, size))
            for off, ln in slices:
                f.seek(off)
                h = f.read(32)
                if len(h) < 32 or struct.unpack('<I', h[:4])[0] != 0xfeedfacf:
                    continue
                ncmds, sizeofcmds = struct.unpack('<II', h[16:24])
                if ncmds > 4096 or sizeofcmds > 1 << 22:
                    continue
                cmds = f.read(sizeofcmds)
                o = 0
                for _ in range(ncmds):
                    if o + 8 > len(cmds):
                        break
                    cmd, csize = struct.unpack('<II', cmds[o:o + 8])
                    if csize < 8:
                        break
                    if cmd == 0x1d and o + 16 <= len(cmds):   # LC_CODE_SIGNATURE: dataoff, datasize (of the slice)
                        doff, dsize = struct.unpack('<II', cmds[o + 8:o + 16])
                        if doff and dsize and ln > doff + dsize:
                            out.append((off, doff + dsize, ln))
                    o += csize
    except (OSError, struct.error):
        return []
    return out


def check_signatures(app, limit=20000):
    """tooling r8: refuse a build with a Mach-O file longer than its code signature says, naming the file. `add` took such a
    copy and every `up` of it then died in the loader with a message only the native log held."""
    bad, n = [], 0
    for dp, dn, fn in os.walk(app):
        for name in fn:
            q = os.path.join(dp, name)
            n += 1
            if n > limit or os.path.islink(q):
                continue
            for _off, signed, real in signature_overrun(q):
                bad.append((os.path.relpath(q, app), real - signed, signed, real))
                break
    if bad:
        rel, extra, signed, real = bad[0]
        raise AddError('%s: %s is %d bytes longer than its code signature says (%d bytes on disk, the signature ends at %d)%s.'
                       % (Path(app).name, rel, extra, real, signed, '; %d more files like it' % (len(bad) - 1) if len(bad) > 1 else ''),
                       'The file was changed or damaged after it was signed (a copy or archive step that pads or rewrites files); '
                       'the loader refuses it ("code signature invalid") and the app exits before its first screen.',
                       'export the build again from Xcode or flb and add that copy (compare sizes: stat -c %%s %s)' % rel)


def _launch_settings(path: str | Path) -> dict:
    """canon4.16: the launch settings `frostline add` stored beside an added app (APP.launch.json), or {}."""
    p = Path(path)
    try:
        d = json.loads(p.with_name(p.stem + '.launch.json').read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


RECIPE_KEYS = ('variant', 'minutes', 'timezone')


def recipe_allowed(cfg: Config | SimpleNamespace, path: str | Path) -> bool:
    """Only the registry app's owner can read or replace its launch recipe."""
    try:
        rel = Path(path).resolve().relative_to(apps_dir(cfg).resolve())
    except (OSError, ValueError):
        return False
    return not RECIPE_GATED and len(rel.parts) in (1, 2) and (
        CALLER is None or USERS.app_owner(apps_dir(cfg), path) == CALLER
    )


def launch_settings(path: str | Path, cfg: Config | SimpleNamespace | None = None) -> dict:
    recipe = _launch_settings(path).get('recipe')
    if isinstance(recipe, dict) and cfg is not None and recipe_allowed(cfg, path) and recipe.get('_owner') == CALLER:
        return {'recipe': {k: v for k, v in recipe.items() if k != '_owner'}}
    return {}


def explicit_flag(argv: list[str], flag: str) -> bool:
    for token in argv:
        if token == '--':
            break
        if token == flag or token.startswith(flag + '='):
            return True
    return False


def up_recipe(a: argparse.Namespace, stored: dict | None, argv: list[str]) -> tuple[dict, dict]:
    """Replay only options the caller omitted, before variant tokens are added."""
    given = {'variant': a.variant or None, 'minutes': a.minutes if explicit_flag(argv, '--minutes') else None,
             'timezone': getattr(a, 'timezone', None)}
    replayed = {}
    if not stored or getattr(a, 'no_recipe', False):
        return given, replayed
    if stored.get('variant') and not given['variant'] and not explicit_flag(argv, '--variant'):
        a.variant = replayed['variant'] = stored['variant']
    if stored.get('timezone') and not given['timezone'] and not re.search(r'(^|\+)tz\.', a.variant or ''):
        a.timezone = replayed['timezone'] = stored['timezone']
    if stored.get('minutes') and given['minutes'] is None:
        try:
            a.minutes = replayed['minutes'] = CU.minutes(str(stored['minutes']))
        except argparse.ArgumentTypeError:
            pass
    return given, replayed


def save_recipe(cfg: Config | SimpleNamespace, app_path: str | Path, given: dict, now: float | None = None) -> dict | None:
    import tempfile

    if not recipe_allowed(cfg, app_path):
        return None
    p = Path(app_path)
    recipe = {k: given[k] for k in RECIPE_KEYS if given.get(k) not in (None, '')}
    prior = launch_settings(p, cfg).get('recipe')
    if not recipe or (prior and {k: v for k, v in prior.items() if k != 'at'} == recipe):
        return prior
    recipe['at'] = int(now if now is not None else time.time())
    cur = _launch_settings(p)
    cur['recipe'] = dict(recipe, _owner=CALLER)
    side = p.with_name(p.stem + '.launch.json')
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=side.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(json.dumps(cur, sort_keys=True) + '\n')
        os.replace(tmp, side)
    except OSError:
        return None
    finally:
        if tmp:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    return recipe


def launch_recipe_result(cfg: Config | SimpleNamespace, app_path: str | Path, given: dict, replayed: dict) -> dict:
    kept = save_recipe(cfg, app_path, {**replayed, **{k: v for k, v in given.items() if v not in (None, '')}})
    out: dict[str, object] = {'replayed': replayed} if replayed else {}
    if kept:
        out['kept'] = {k: v for k, v in kept.items() if k != 'at'}
        out['note'] = 'the next up of this app replays these options unless you override them or pass --no-recipe'
    return out


def recipe_line(recipe: dict) -> str:
    return ' '.join(f'--{k} {recipe[k]}' for k in RECIPE_KEYS if recipe.get(k) not in (None, ''))


def _tree_rows(app):
    """lab 4 L4-0136: (relpath, size, mtime_ns, mode, link) of every entry of an .app tree, as `add` copies it (no ._*, .DS_Store)"""
    rows = []
    total = 0
    for dp, dn, fn in os.walk(app):
        dn[:] = sorted(d for d in dn if not d.startswith('._') and d != '.DS_Store')
        for f in sorted(dn + fn):
            if f.startswith('._') or f == '.DS_Store':
                continue
            q = os.path.join(dp, f)
            st = os.lstat(q)
            rel = os.path.relpath(q, app)
            total += st.st_size if stat.S_ISREG(st.st_mode) else 0
            check_archive_entry(rel, len(rows) + 1, total)
            rows.append([rel, st.st_size if not stat.S_ISDIR(st.st_mode) else 0,
                         st.st_mtime_ns if not stat.S_ISDIR(st.st_mode) else 0, st.st_mode & 0o7777 if stat.S_ISREG(st.st_mode) else 0,
                         os.readlink(q) if stat.S_ISLNK(st.st_mode) else None])
    return rows


def _digest(obj):
    import hashlib

    return hashlib.sha256(json.dumps(obj, separators=(',', ':')).encode()).hexdigest()[:32]


def source_sig(src):
    """lab 4 L4-0136: a cheap identity of a build to add (stat only, no hashing of app bytes): a .app folder (or a folder holding
    exactly one) by its tree; an archive by its size, mtime and first and last MiB. None when it cannot be told."""
    import hashlib

    src = Path(src)
    try:
        if src.is_dir():
            if src.suffix != '.app':
                inner = [p for p in src.iterdir() if p.suffix == '.app' and p.is_dir()]
                if len(inner) != 1:
                    return None
                src = inner[0]
            return 'tree:' + _digest([src.name, _tree_rows(src)])
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, 'rb') as f:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return None
            h = hashlib.sha256(b'%d %d ' % (st.st_size, st.st_mtime_ns))
            h.update(f.read(1 << 20))
            if st.st_size > 2 << 20:
                f.seek(-(1 << 20), 2)
                h.update(f.read(1 << 20))
        return 'file:' + h.hexdigest()[:32]
    except (OSError, AddError):
        return None


def added_via(cfg: object, name: str) -> str | None:
    """how the app registered as NAME arrived ('upload' for an archive a launch installed), or None (a `frostline add`, an older
    record, or none)"""
    try:
        rec = json.loads((apps_dir(cfg) / (name + '.source.json')).read_text())
    except (OSError, ValueError):
        return None
    return rec.get('via') if isinstance(rec, dict) else None


def mark_added(cfg: object, name: str) -> None:
    """drop the upload mark of the app registered as NAME: a `frostline add` claimed it, so a launch upload no longer
    replaces it"""
    rec_path = apps_dir(cfg) / (name + '.source.json')
    try:
        rec = json.loads(rec_path.read_text())
    except (OSError, ValueError):
        return
    if not isinstance(rec, dict) or 'via' not in rec:
        return
    rec.pop('via')
    tmp = rec_path.with_name(rec_path.name + '.%d' % os.getpid())
    try:
        tmp.write_text(json.dumps(rec, sort_keys=True) + '\n')
        os.replace(tmp, rec_path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()


def added_unchanged(cfg, name, sig):
    """lab 4 L4-0136: the info of the app added as NAME when it was added from a build with this SIG and its copy is untouched
    since (the tree recorded at the add); else None. `add` then keeps it: no copy, no new inodes, so the app's first-touch order
    records stay current (readahead's identity is dev/inode/size/mtime). Before, every scoreboard run re-copied the app."""
    if not sig or not name:
        return None
    dest = apps_dir(cfg) / (name + '.app')
    try:
        rec = json.loads(dest.with_name(dest.stem + '.source.json').read_text())
    except (OSError, ValueError):
        return None
    if rec.get('sig') != sig or not dest.is_dir():
        return None
    try:
        if _digest(_tree_rows(dest)) != rec.get('copy'):
            return None
    except (OSError, AddError):
        return None
    info = app_info(dest)
    if info and (settings := launch_settings(dest, cfg)):
        info['launch'] = settings
    return info


def is_registry_path(cfg: Config | SimpleNamespace, path: str | Path) -> bool:
    return Path(path).resolve().is_relative_to(apps_dir(cfg).resolve())


@contextmanager
def app_install_lock(cfg: Config | SimpleNamespace, *, shared: bool = False) -> Generator[None]:
    import fcntl

    directory = apps_dir(cfg)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory / '.app-install.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise OSError('invalid app install lock')
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def exchange_app_staging(staged: Path, installed: Path) -> None:
    """Atomically replace the installed app and leave the old one in call scratch."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    rename = libc.renameat2
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(staged), -100, os.fsencode(installed), 2) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(installed))


def add_app(cfg, src, name=None, replace=True, shown=None, sig=None, name_fn=None, check=None, added_by=None, *, resources_only: bool = False, private_work: Path | None = None, via: str | None = None):
    """Copy a simulator build into STATE/apps (readable by the service user), checked. Returns the app info.
    lab 4 L4-0224: name_fn maps the name to the one it is filed under (owner/name), check(dest) raises AddError when the caller
    may not replace an existing app there, added_by is recorded beside a shared app (its owner)."""
    import shutil
    import tarfile
    import tempfile
    import zipfile

    # lab 4 L4-0233 (#438 second review N5): a fresh mkdtemp, never a pid name in the shared tmp
    if private_work is None:
        (cfg.state / 'tmp').mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix='add-', dir=str(cfg.state / 'tmp')))
    else:
        work = private_work
    try:
        try:
            if private_work is None:
                app = unpack_source(src, work, shown)
            else:
                app = Path(src)
                if app.parent != work or app.suffix != '.app':
                    raise AddError('The private app bundle does not match its staging directory.')
                check_bundle_links(app)
        except (tarfile.TarError, zipfile.BadZipFile) as e:
            raise AddError('Cannot unpack the app archive: %s' % e) from e
        alias = name if name is not None else app.stem
        if problem := USERS.app_name_error(alias):
            raise AddError(problem, nxt='frostline add PATH --name ALIAS')
        info = check_build(app)
        check_signatures(app)
        dest = apps_dir(cfg) / ((name_fn or (lambda n: n))(alias) + '.app')
        dest.parent.mkdir(parents=True, exist_ok=True)
        with app_install_lock(cfg):
            if dest.exists() and check:
                check(dest)
            if resources_only:
                from frostline_app_blobs import native_changed

                if native_changed(dest, app):
                    raise AddError('native files changed → build and add', nxt='frostline add PATH')
            if dest.exists():
                if not replace:
                    raise AddError('%s is already added.' % dest.stem, None, 'frostline add --replace %s' % src)
                if private_work is not None:
                    exchange_app_staging(app, dest)
                else:
                    old = dest.with_name('.old-%s-%d' % (dest.name, os.getpid()))
                    os.rename(dest, old)
                    try:
                        os.rename(app, dest)
                    except OSError:
                        os.rename(old, dest)
                        raise
                    shutil.rmtree(old, ignore_errors=True)
            else:
                os.rename(app, dest)
            src_rec = dest.with_name(dest.stem + '.source.json')   # lab 4 L4-0136: what `add` copied, so an unchanged build is kept
            if sig:
                tmp = src_rec.with_name(src_rec.name + '.%d' % os.getpid())
                rec = {'sig': sig, 'copy': _digest(_tree_rows(dest)), 'at': round(time.time())}
                if via:   # how the copy arrived: 'upload' = an app archive a launch (up/relaunch) installed
                    rec['via'] = via
                tmp.write_text(json.dumps(rec, sort_keys=True) + '\n')
                os.replace(tmp, src_rec)
            else:
                src_rec.unlink(missing_ok=True)
            by_rec = dest.with_name(dest.stem + '.added.json')   # lab 4 L4-0224: who added a shared app
            if added_by and dest.parent == apps_dir(cfg):
                by_rec.write_text(json.dumps({'by': added_by}) + '\n')
            elif dest.parent == apps_dir(cfg):
                by_rec.unlink(missing_ok=True)
            info = app_info(dest)
            if dest.parent != apps_dir(cfg):
                info['name'], info['owner'] = '%s/%s' % (dest.parent.name, dest.stem), dest.parent.name
            info['bytes'] = sum(p.stat().st_size for p in dest.rglob('*') if p.is_file() and not p.is_symlink())
            if settings := launch_settings(dest, cfg):
                info['launch'] = settings
            return info
    finally:
        if private_work is None:
            shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------------------------------------------- renderers

def _ok(ui, text):
    return '%s %s' % (ui.mark('ok'), text)


def _dim(ui, text):
    return ui.c('2', text)


def render(ui, cmd, o, cfg=None):
    """Human lines for a successful result object (None: print nothing)."""
    if cmd == 'wait' and o.get('for') == 'cache-ready':
        lines = [_ok(ui, 'Shared cache is admitted after %g s' % o['waited_s'])]
        seen = o.get('seen') or {}
        if seen.get('background_running') or seen.get('background_queued'):
            lines.append('  Background  %s' % seen['background'])
        return lines
    if cmd == 'run' and o.get('app_exit'):
        return [_ok(ui, 'Run %s · %s' % (o['run'], o['state'])), *_app_exit_lines(o['app_exit'])]
    f = RENDER.get(cmd)
    if f:
        lines = f(ui, o, cfg)
    else:
        keys = [k for k in o if k not in ('ok', 'cmd', 'ms')]
        lines = [_ok(ui, cmd + (' · ' + ', '.join('%s %s' % (k, o[k]) for k in keys[:4] if not isinstance(o[k], (dict, list))) if keys else ''))]
    if cmd in ('status', 'look') and o.get('url_schemes'):
        lines = [*(lines or []), '  URL schemes  ' + ', '.join(o['url_schemes'])]
        lines.extend('  Fixture  ' + url for url in o.get('fixture_routes', []))
    effect = o.get('effect') or {}
    if effect.get('screen_may_be_stale'):
        lines = [*(lines or []), '  ' + effect['note'], '  Check  ' + effect['check']]
    return lines


def r_up(ui, o, cfg):
    app = (o.get('app') or {})
    name = app.get('display') or Path(app.get('app_name') or 'the app').stem
    first = (o.get('boot') or {}).get('first_frame')
    lines = [_ok(ui, '%s is on screen  %s' % (name, _dim(ui, '(%s)' % U.human_time(first or o.get('up_s') or 0))))]
    if o.get('state') == 'booting':
        lines[0] = _ok(ui, 'Device is booting · frostline wait --for ready')
    phases = o.get('phases')
    if phases:
        labels = (('prepare_s', 'prepare'), ('device_boot_s', 'boot'), ('install_s', 'install'),
                  ('launch_s', 'launch'), ('first_frame_s', 'first frame'), ('settle_s', 'settle'))
        times = ['%s %gs' % (label, phases[key]) for key, label in labels if phases[key] is not None]
        cache = {True: 'admitted', False: 'uncached', None: 'unknown'}[phases['cache_admitted']]
        lines.append('  Phases      ' + ' · '.join(times + ['cache ' + cache]))
    if o.get('screenshot'):
        lines.append('  Screenshot  %s' % o['screenshot'])
    if probe := o.get('backend_probe'):
        fallback = f"{probe.get('origin')} HTTP {probe.get('http_status')}"
        lines.append('  Backend     ' + (probe.get('message') or fallback))
    if (o.get('metal') or {}).get('hint'):   # canon4.22: a Flutter app without the Metal layer (one line, never a failure)
        lines.append('  Metal       off: %s' % o['metal']['hint'])
    life = o.get('lifetime') or {}
    if life.get('time_scale', 1) > 1:   # a slowed clock: say both lengths (--minutes is host time)
        lines.append('  Lives       %g host min = %g app min at --time-scale %d  (--minutes is host time)' % (
            life['host_minutes'], life['app_minutes'], life['time_scale']))
    lines += ['  Drive it    frostline tap 200 400 · frostline tap-label "Settings" · frostline ui-tree',
              '  Agents      %s' % (o.get('mcp') or 'frostline mcp'),
              '  Stop        frostline down']
    return lines


def r_down(ui, o, cfg):
    if o.get('not_current'):   # down --session SID: the device runs another session (or none) now
        return [_ok(ui, o.get('message') or 'That session is not running here: nothing was stopped.')]
    if o.get('already'):
        return [_ok(ui, 'Nothing was running.')]
    # REVIEW-1286 F5: what this down left to a newer session (the member client keeps that device's jobs and checkout on these words)
    newer = (['  The device runs a newer session %s now, which this down left alone.' % o['superseded_by']] if o.get('superseded_by') else []) + \
            ['  Left alone: a newer session started meanwhile on %s' % d for d in (o.get('started_meanwhile') or [])]
    left = o.get('leftover') or []
    if left:
        return ['%s Stopped, but %d process%s outlived the session:' % (ui.mark('warn'), len(left), '' if len(left) == 1 else 'es')] + \
               ['  ' + l[:120] for l in left[:5]] + newer + ['  Next:  frostline down   (again; it only ever touches this session)']
    return [_ok(ui, 'Stopped  %s' % _dim(ui, '(%s)' % U.human_time(o.get('down_s') or 0)))] + newer


def _app_exit_lines(event):
    if not event:
        return []
    reason = event.get('exit_signal')
    if 'exit_status' in event:
        reason = 'exit status %d' % event['exit_status']
    detail = ' (%s)' % reason if reason else ''
    lines = ['  App exit observed %s%s' % (event['observed_at'], detail)]
    lines.extend('  ' + line for line in event.get('log_tail') or [])
    return lines


def r_status(ui, o, cfg):
    lines = _status_lines(ui, o)
    if o.get('label'):
        lines.append("  Device  " + _device_with_label(o))
    budget = o.get('frame_budget') or {}
    if budget.get('active') or budget.get('throttled_ms'):
        duration = budget['throttled_ms'] / 1000
        if budget['active']:
            lines.append('%s Frame sampling throttled (%.2f s total)' % (ui.mark('warn'), duration))
        else:
            lines.append('  Frame sampling was throttled for %.2f s' % duration)
    cache = o.get('shared_cache') or {}
    if cache.get('background') == 'failed' and not cache.get('ready'):
        lines.extend(['  ' + cache['note'], '  Next  ' + cache['next']])
    return lines


def _status_lines(ui, o):
    st = o.get('state')
    if st in ('none', None) or not o.get('session'):
        return ['No app is running.  Start one: frostline up NAME   (frostline apps lists them)']
    if st == 'ready':
        rem = o.get('remaining_s')
        dt = o.get('device_type') or {}
        dt_part = ''
        if dt.get('name') and dt.get('points'):
            dt_part = ', %s %dx%d' % (dt['name'], dt['points'][0], dt['points'][1])
        return [_ok(ui, 'Running  %s' % _dim(ui, '(session %s%s, up %s%s%s)' % (
            o['session'], dt_part, U.human_time(o.get('uptime_s') or 0), (', %s left' % U.human_time(rem)) if rem else '',
            ', lean profile' if o.get('profile') == 'lean' else '')))]
    if o.get('app_gone') or o.get('server_died'):   # DOGFOOD-3 F4
        return ['%s The app is gone: %s  %s' % (ui.mark('warn'), o.get('app_gone') or o.get('server_died'), _dim(ui, '(session %s)' % o['session'])),
                *_app_exit_lines(o.get('app_exit')), '  Next  %s' % o.get('next')]
    if st in ('ended', 'failed'):
        return ['No app is running.  Last session %s %s%s.' % (o['session'], st, (': ' + o['reason']) if o.get('reason') else '')]
    return ['%s %s  %s' % (ui.mark('dot'), st.capitalize(), _dim(ui, '(session %s)' % o['session']))]


def r_screenshot(ui, o, cfg):
    return [_ok(ui, 'Saved %s  %s' % (o.get('path'), _dim(ui, '(%dx%d)' % (o.get('w', 0), o.get('h', 0)))))]


def r_report(ui, o, cfg):
    lines = [_ok(ui, 'Report  %s' % o.get('session'))]
    lines.append('  Bundle  %s' % o.get('path'))
    lines.append('  Size    %.1f MB · %d screenshot%s' % (o.get('size_mb', 0), o.get('screenshots', 0),
                                                       '' if o.get('screenshots', 0) == 1 else 's'))
    tree = (o.get('ui_tree') or {}).get('source', 'unavailable')
    lines.append('  Audit   0 secret values · %d crash report(s) · ui-tree %s' % (o.get('ips', 0), tree))
    lines.append('  Send    the .tar.gz yourself (report never uploads)')
    return lines


def r_point(ui, o, cfg):
    return [_ok(ui, '%s %s' % (o.get('cmd'), ' '.join(str(int(o[k])) for k in ('x', 'y') if k in o)))]


def r_type(ui, o, cfg):
    return [_ok(ui, 'Typed %s' % json.dumps(o.get('text') or o.get('typed') or ''))]


TREE_CAP_NODES, TREE_CAP_VISITED = 5000, 30000   # the observer's own limits for one tree read (text_input.m TREE_MAX_*); its reply says them when it can


def tree_cut(reply: Mapping[str, Any]) -> dict[str, Any] | None:
    """The plain words for a tree read the observer cut (soak 11-25, B18), or None when it was not cut. A cut keeps the part it
    read first, and the observer reads the app from the bottom of the z-order up, so what it loses is the frontmost layer (a sheet,
    an alert, the top window) unless it kept that layer on purpose (`frontmost_nodes`). An agent that is told the list is complete
    would conclude that the sheet it sees on the screenshot has no controls. Returns note and next."""
    if not reply.get('truncated'):
        return None

    def count(key: str, default: int) -> int:
        v = reply.get(key)
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else default

    nodes, visited = count('cap_nodes', TREE_CAP_NODES), count('cap_visited', TREE_CAP_VISITED)
    kept = reply.get('frontmost_nodes')
    limit = f'at most {nodes} nodes listed or {visited} views read'
    if isinstance(kept, int) and not isinstance(kept, bool) and kept >= 0:
        note = (f"This screen is bigger than one tree read keeps ({limit}), so part of it is not listed. The frontmost layer "
                f"(the top window, a sheet, an alert) was read last on purpose and its {kept} nodes are here, but it may still be "
                "incomplete.")
    else:
        note = (f"This screen is bigger than one tree read keeps ({limit}), so the list is cut. This observer reads the app first and "
                "the frontmost layer (the top window, a sheet, an alert) last, so those controls may be missing.")
    note += " tap-label, wait-for and find search this same cut list, so a control that is not listed is not found by them either."
    nxt = ("take a screenshot to see the screen, or narrow it: ui-tree without --all lists only what is on screen (--all lists "
           "off-screen views too and is cut sooner); a very long list is the usual cause, so scroll it or close it first")
    return {'truncated': True, 'note': note, 'next': nxt}


def r_look(ui, o, cfg):
    lines = [_ok(ui, 'Screen %s' % o.get('verdict', 'ready'))]
    if o.get('image_b64'):
        lines.append('  Inline image available with --json' +
                     (' (%s)' % o['image_reason'] if o.get('image_reason') else ''))
    for label in o.get('labels', []):
        lines.append('  %s  (%g,%g)' % (label['label'], label['x'], label['y']))
    if o.get('rows') is not None:
        import frostline_look as LK
        for r in o.get('rows') or []:
            lines.append(LK.format_row(r))
    for key in ('labels_note', 'labels_error', 'rows_error', 'tree_note'):
        if o.get(key):
            lines.append('  ' + o[key])
    if o.get('tree_next'):
        lines.append('  next: ' + o['tree_next'])
    return lines


def tree_label_order(row):
    """Reading order in interface points, matching look's 8-point rows."""
    center = row.get('c')
    if not center:
        return (float('inf'), 0)
    x, y = center[:2]
    return (round(round(y, 1) / 8), round(x, 1))


def r_tree(ui, o, cfg):
    nodes = sorted(o.get('nodes') or [], key=tree_label_order)
    rows, seen = [], set()
    for n in nodes:
        name = n.get('label') or n.get('text') or n.get('id')
        if not name or (n.get('vis') is False):
            continue
        c = n.get('c') or [0, 0]
        if (name, int(c[0]), int(c[1])) in seen:   # the observer reports a control and its label at one point
            continue
        seen.add((name, int(c[0]), int(c[1])))
        rows.append('  %-34s %-6s %s' % (name[:34], 'button' if n.get('button') else '', '%d,%d' % (c[0], c[1])))
    head = '%d labelled elements on screen  %s' % (len(rows), _dim(ui, '(tap one: frostline tap-label "NAME"; all: --json)'))
    cut = ['  ' + o['truncated_note']] if o.get('truncated_note') else []
    if cut and o.get('truncated_next'):
        cut.append('  next: ' + o['truncated_next'])
    return [head] + cut + rows[:60] + (['  ... %d more (--json for all)' % (len(rows) - 60)] if len(rows) > 60 else [])


def r_find(ui, o, cfg):
    m = o.get('matches') or []
    return [_ok(ui, 'Found %d: %s' % (len(m), ', '.join('%s at %d,%d' % (x.get('label'), x['c'][0], x['c'][1]) for x in m[:5])))]


def r_locate(ui, o, cfg):
    cands = o.get('candidates') or []
    tag = 'resolved' if o.get('resolved') else 'ambiguous'
    lines = [_ok(ui, 'Locate %r (%s, %d candidate(s))' % (o.get('query', ''), tag, len(cands)))]
    for c in cands:
        txt = ('"%s"' % c['label'][:36]) if c.get('label') else c.get('desc', '')
        lines.append('  %.2f  %-8s %-9s %-38s %g,%g  (%s)' % (
            c['score'], c['ref'], '[%s]' % c['role'], txt, c['c'][0], c['c'][1], c.get('why', '')))
    return lines


def r_taplabel(ui, o, cfg):
    return [_ok(ui, 'Tapped %s' % json.dumps(o.get('label') or o.get('tapped') or ''))]


def _selftest_summary(k, c):
    if not c.get('ok') and c.get('error'):
        return c['error'][:120]
    if k == 'kit':
        return (c.get('tail') or [''])[-1].replace('kit verify: ', '')
    if k == 'machine':
        return '%d launch inputs derived%s' % (len(c.get('derived') or []), ', XCTest ready' if c.get('xctest') else '')
    if k == 'systemd_user':
        return c.get('detail') or ''
    if k == 'cpus':
        return 'app CPUs %s of %s' % (c.get('app_cpus'), c.get('online'))
    if k == 'disk':
        return '%s GB free' % c.get('free_gb')
    if k == 'resources':
        return 'launch memory limit %s GiB' % c.get('unit_memory_max_gib')
    return ''


def r_selftest(ui, o, cfg):
    lines = []
    for k, c in (o.get('checks') or {}).items():
        lines.append('%s %-14s %s' % (ui.mark('ok' if c.get('ok') else 'fail'), k.replace('_', ' '), _dim(ui, _selftest_summary(k, c))))
    lines.append(_ok(ui, 'Everything checks out.') if o.get('ok') else '%s Something needs fixing (above).' % ui.mark('fail'))
    return lines


def r_add(ui, o, cfg):
    if o.get('unchanged'):   # lab 4 L4-0136
        return [_ok(ui, '%s is already added from this build; kept as it is  %s' % (o.get('display') or o.get('name'), _dim(ui, '(frostline add --force copies it again)'))),
                '  Launch it:  frostline up %s' % (json.dumps(o.get('name')) if ' ' in (o.get('name') or '') else o.get('name'))]
    lines = [_ok(ui, 'Added %s %s  %s' % (o.get('display') or o.get('name'), o.get('version') or '',
                                         _dim(ui, '(%s, %s)' % (o.get('bundle_id'), U.human_bytes(o.get('bytes') or 0)))))]
    w = o.get('warm') or {}
    if w.get('ok'):
        lines.append(_ok(ui, 'First launch done in %s; the next one is a normal cold start.' % U.human_time(w.get('first_frame_s') or w.get('seconds') or 0)))
        if w.get('screenshot'):
            lines.append('  First screen  %s' % w['screenshot'])
    elif w.get('message'):
        lines.append('%s The warm-up launch did not reach a first screen: %s' % (ui.mark('warn'), w['message'][:160]))
        lines.append('  Next:  frostline up %s --doctor   (then frostline doctor)' % json.dumps(o.get('name')))
    lines.append('  Launch it:  frostline up %s' % (json.dumps(o.get('name')) if ' ' in (o.get('name') or '') else o.get('name')))
    return lines


def r_apps(ui, o, cfg):
    apps = o.get('apps') or []
    if not apps:
        return ['No apps added yet.  Add one: frostline add MyApp.app   (or try: frostline up settings)']
    w = max(len(a['name']) for a in apps)
    return ['%-*s  %-10s %s' % (w, a['name'], a.get('version') or '', _dim(ui, a.get('bundle_id') or '')) +
            (_dim(ui, '  up replays: ' + recipe_line(a['launch']['recipe'])) if (a.get('launch') or {}).get('recipe') else '') for a in apps] + \
           [_dim(ui, 'Launch one: frostline up NAME')]


def r_data(ui, o, cfg):   # canon4.25 goal 1
    if 'cleared' in o:
        c = o.get('cleared') or []
        return [_ok(ui, 'Erased %s on device %s' % (r['bundle_id'], r['device'])) for r in c if r.get('cleared')] or [o.get('note') or 'Nothing to erase']
    rows = o.get('data') or []
    if not rows:
        return ['No saved app data yet. An app keeps its data from one `frostline up` to the next.']
    w = max(len(r['bundle_id']) for r in rows)
    return ['%-10s %-*s  %7.1f MB  %s' % (r['device'], w, r['bundle_id'], (r.get('bytes') or 0) / 1e6, _dim(ui, r.get('saved_at') or '')) for r in rows] + \
           [_dim(ui, 'Erase one: frostline data clear NAME   (or: frostline up NAME --clear-state)')]


def r_push(ui, o, cfg):   # canon4.26: frostline push-file
    rows = o.get('pushed') or []
    lines = [_ok(ui, 'Pushed %d item%s into %s on device %s%s' % (len(rows), '' if len(rows) == 1 else 's', o.get('app'), o.get('device'),
                                                              ' (running: it sees them now)' if o.get('running') else ''))]
    lines += ['  %s' % r.get('path') for r in rows]
    if o.get('next'):
        lines.append('  Next        %s' % o['next'])
    return lines


def r_record(ui, o, cfg):
    """lab 4 L4-0189 (dogfood 4.34 #5): say where the frames went and, with --video, whether a video was made and why not"""
    if o.get('stop') and o.get('pid'):   # --background
        return [_ok(ui, 'Recording in the background  %s' % _dim(ui, '(pid %s)' % o['pid'])), '  Stop  %s' % o['stop']]
    if 'frames_written' in o and 'kept' not in o:
        lines = [_ok(ui, 'Recording %s · %d frames' % (o.get('state', 'unknown'), o['frames_written']))]
        if o.get('frame_progress'):
            lines.append('  No new frame for %.1f app s while the tree changed' % o['frame_progress']['app_s'])
        return lines
    lines = [_ok(ui, 'Recorded %s frames%s  %s' % (o.get('kept', '?'), (' at %s fps' % o['fps']) if o.get('fps') else '',
                                                   _dim(ui, '(%s)' % o.get('out', ''))))]
    if o.get('frame_gap'):
        lines.append('  No new frame for %.1f app s while the tree changed' % o['frame_gap']['app_s'])
    if o.get('pace_line') and (o.get('pace') or {}).get('full') is False:   # lab 5 r9 (DOGFOOD-2 N5): why so few frames
        lines.append('  Pace   %s' % o['pace_line'])
    budget = o.get('frame_budget') or {}
    if budget.get('throttled_ms'):
        rate = budget.get('recorded_fps_wall')
        detail = '' if rate is None else ' (%.2f recorded fps)' % rate
        lines.append('%s Frame sampling throttled for %.2f s%s' % (ui.mark('warn'), budget['throttled_ms'] / 1000, detail))
    delivery = o.get('frame_delivery') or {}
    if delivery.get('longest_gap_ms', 0) >= 1000:
        lines.append('  Longest interval without a recorded frame %.2f %s s' % (
            delivery['longest_gap_ms'] / 1000, delivery['time_base']))
    if o.get('video'):
        lines.append('  Video  %s' % o['video'])
    elif o.get('video_wanted'):
        lines.append('%s No video: %s' % (ui.mark('warn'), o.get('why') or 'the encoder failed'))
        if o.get('next'):
            lines.append('  %s  %s' % (_dim(ui, 'Next:'), o['next']))
    return lines


def r_gc(ui, o, cfg):   # tooling lane (audit row 12)
    gb = lambda b: '%.2f GB' % ((b or 0) / 1e9) if (b or 0) >= 1e7 else '%.1f MB' % ((b or 0) / 1e6)
    cands = o.get('candidates') or []
    lines = ['%.1f GB free; launches refuse below %g GB' % (o.get('free_gb') or 0, o.get('floor_gb') or 0)]
    if o.get('dry_run'):
        lines.append('%d records can go, %s  %s' % (len(cands), gb(sum(x.get('bytes') or 0 for x in cands)), _dim(ui, '(%s)' % o.get('rule', ''))))
        for x in cands[:30]:
            lines.append('  %-7s %-52s %7.1f h  %9s' % (x['kind'], x['name'][:52], x.get('age_h') or 0, gb(x.get('bytes'))))
        if len(cands) > 30:
            lines.append('  ... %d more (--json for all)' % (len(cands) - 30))
    else:
        lines.append(_ok(ui, 'Removed %d records, freed %.2f GB' % (o.get('removed') or 0, o.get('freed_gb') or 0)))
        for x in (o.get('refused') or [])[:10]:
            lines.append('  left alone: %s  (%s)' % (x.get('path'), x.get('why')))
    k = o.get('kept') or {}
    lines.append('kept: %d pinned, %d in use (live or a device\'s last run), %d newest, %d too recent' % (
        len(k.get('pinned') or []), len(k.get('in_use') or []), k.get('newest') or 0, k.get('recent') or 0))
    for r in o.get('records') or []:   # tooling r8: what each folder holds, listed above or not
        lines.append('  %-7s %5d records, %s%.2f GB  %s' % (r.get('kind'), r.get('records') or 0, '' if r.get('bytes_complete', True) else 'at least ',
                                                           r.get('gb') or 0, _dim(ui, r.get('path') or '')))
    if o.get('warning'):
        lines.append('%s %s' % (ui.mark('warn'), o['warning']))
    for x in (o.get('caller_stages') or [])[:10]:
        lines.append('  left-over caller folder: %s  %s' % (x['path'], gb(x.get('bytes'))))
    if o.get('next'):
        lines.append('Next:  %s' % o['next'])
    return lines


def _device_with_label(row: dict) -> str:
    device = row.get('device') or 'solo'
    return f"{device} ({row['label']})" if row.get('label') else device


def r_devices(ui, o, cfg):
    if isinstance(o.get('types'), list):
        types = o['types']
        if not types:
            return ['No device types found.']
        w = max(len(t['id']) for t in types)
        lines = []
        for t in types:
            pts, pxs = t['points'], t['pixels']
            tag = ' (default)' if t.get('default') else ''
            cov = ', '.join(t.get('covers') or ())
            lines.append('  %-*s  %dx%d pt (%dx%d @%dx)%s%s' % (
                w, t['id'], pts[0], pts[1], pxs[0], pxs[1], t.get('scale', 3), tag,
                ('  ' + _dim(ui, cov)) if cov else ''))
        return ['Device types (frostline up APP --device-type ID):'] + lines
    devs = o.get('devices') or []
    if not devs:
        return ['No live devices.  Start one: frostline up NAME   (types: frostline devices types)']
    lines = []
    for d in devs:
        dt = d.get('device_type') or {}
        sz = (' %dx%d' % (dt['points'][0], dt['points'][1])) if dt.get('points') else ''
        lines.append('  %-12s %-10s %s%s' % (_device_with_label(d), d.get('state') or '', d.get('app') or '', _dim(ui, sz)))
    if o.get('not_listed'):
        lines.append('  ' + _dim(ui, o['not_listed']))
    return lines


def r_net(ui: object, o: dict, cfg: object) -> list[str]:
    lines = [f"  {o.get('method')} {o.get('origin')} · HTTP {o.get('http_status') or 'unavailable'}"]
    lines.extend(f"  {stage.upper()}  {(o.get(stage) or {}).get('state', 'unknown')}"
                 for stage in ('dns', 'tcp', 'tls'))
    lines.append('  Response check  ' + ('passed' if o['ok'] else 'failed'))
    if o.get('error_code') is not None:
        lines.append(f"  Network error  {o['error_domain']} {o['error_code']}")
    return lines


def r_autopsy(ui: object, o: dict, cfg: object) -> list[str]:
    import frostline_autopsy as AU
    return AU.render_human(o)


RENDER = {'net': r_net, 'push-file': r_push, 'record': r_record, 'up': r_up, 'data': r_data, 'down': r_down, 'status': r_status, 'devices': r_devices, 'screenshot': r_screenshot, 'tap': r_point, 'double-tap': r_point,
          'swipe': lambda ui, o, c: [_ok(ui, 'Swiped')], 'type': r_type, 'key': lambda ui, o, c: [_ok(ui, 'Pressed %s' % o.get('key', ''))],
          'look': r_look, 'locate': r_locate, 'ui-tree': r_tree, 'find': r_find, 'tap-label': r_taplabel, 'selftest': r_selftest, 'add': r_add, 'apps': r_apps,
          'back': lambda ui, o, c: [_ok(ui, 'Went back')], 'wait-stable': lambda ui, o, c: [_ok(ui, 'Screen is still' if o.get('still', True) else _sentence(o.get('note') or 'still animating'))],
          'relaunch': lambda ui, o, c: [_ok(ui, 'Relaunched  %s' % _dim(ui, '(%s)' % U.human_time(o.get('relaunch_s') or 0)))],
          'report': r_report, 'autopsy': r_autopsy, 'gc': r_gc}


# ---------------------------------------------------------------------------------------------------- failures

HINTS = {   # (cmd or '*', kind) -> (why, next)
    ('*', 'no-session'): (None, 'frostline up NAME   (frostline apps lists them)'),
    ('*', 'busy'): ('Another launch is using this box or device.', 'frostline devices   (what is running)'),   # L4-0247
    ('*', 'disk'): ('Launches need free space for their working copy.', 'df -h /var/lib/frostline   (then free some space)'),
    ('*', 'verify'): ("The installed kit or runtime isn't what this kit expects.", 'frostline doctor'),
    ('*', 'gone'): ('The app process exited.', 'frostline logs --native --tail 40   (then: frostline up again)'),
    ('*', 'timeout'): (None, 'frostline status   (or: frostline doctor)'),
    ('*', 'not-found'): ('Nothing on screen has that label.', 'frostline ui-tree   (shows what is on screen)'),
    ('up', 'launch-failed'): (None, 'frostline doctor   (explains the launch from its logs)'),
    ('*', 'usage'): (None, None),
}


def failure(ui, cmd, kind, message, extra=None):
    why, nxt = HINTS.get((cmd, kind)) or HINTS.get(('*', kind)) or (None, 'frostline doctor')
    if kind == 'usage':
        nxt = 'frostline %s --help' % cmd if cmd else 'frostline --help'
    if extra and extra.get('next'):
        nxt = extra['next']
    if extra and extra.get('why'):
        why = extra['why']
    lines = ['%s %s' % (ui.mark('fail'), ui.c('1', _sentence(message)))]
    if cmd == 'net' and extra and extra.get('response_check'):
        lines.extend(r_net(ui, dict(extra, ok=False), None))
    if why and why.rstrip('.') not in message:
        lines.append('  ' + why)
    if nxt:
        lines.append('  %s  %s' % (_dim(ui, 'Next:'), ui.c('1', nxt)))
    for alt in (extra or {}).get('next_options') or []:   # lab 4 L4-0254: the other ways out, one per line
        if alt != nxt:
            lines.append('  %s  %s' % (_dim(ui, 'Or:  '), alt))
    if extra and extra.get('log'):
        lines.append('  %s  %s' % (_dim(ui, 'Log: '), extra['log']))
    if cmd == 'test' and extra and extra.get('evidence'):
        lines.append('  %s  %s' % (_dim(ui, 'Evidence:'), extra['evidence']))
    if kind == 'expectation' and extra:   # lab 5 r9: the failure told you to open a screenshot it never named
        if extra.get('visible'):
            lines.append('  %s  %s' % (_dim(ui, 'On screen:'), ', '.join('"%s"' % x for x in extra['visible'][:12]) +
                                       (' (+%d more)' % (len(extra['visible']) - 12) if len(extra['visible']) > 12 else '')))
        for key, word in (('screenshot', 'Screenshot:'), ('tree', 'Tree:      ')):
            if isinstance(extra.get(key), str) and extra[key] not in (message or ''):
                lines.append('  %s  %s' % (_dim(ui, word), extra[key]))
        if extra.get('evidence_error'):
            lines.append('  %s  %s' % (_dim(ui, 'Evidence:'), extra['evidence_error']))
    return lines


def _sentence(m):
    m = (m or 'Something went wrong').strip()
    m = m[0].upper() + m[1:]
    return m if m.endswith(('.', '?', '!', ')')) else m + '.'


# ---------------------------------------------------------------------------------------------------- overview

def overview(ui, cfg, read_session):
    version = '?'
    try:
        version = json.loads((cfg.stack / 'KIT-FILES.json').read_text()).get('version') or '?'
    except (OSError, ValueError):
        pass
    try:   # lab 4 L4-0189: the release (canon 4.34), not the recipe format
        import frostline_config as FC
        version = FC.kit_release(cfg.stack.parent) or version
    except (ImportError, AttributeError):
        pass
    layer = runtime_layer(cfg)
    ready = bool(layer) and (cfg.state / 'machine.json').is_file()
    apps = list_apps(cfg)
    s = read_session()
    lines = ['%s  %s' % (ui.c('1', 'Frostline %s' % version), _dim(ui, 'iOS simulator apps on this Linux box')), '']
    lines.append('  Runtime   %s' % (f"{_runtimes().default_label()}, ready" if ready else ui.c('33', 'not set up yet')))
    lines.append('  Apps      %s' % (', '.join(a['name'] for a in apps[:6]) + (' …' if len(apps) > 6 else '') if apps else 'none added'))
    lines.append('  Running   %s' % ((s.get('app') or {}).get('app_name', 'an app').removesuffix('.app') if s and s.get('state') == 'ready' else 'nothing'))
    lines.append('')
    if not ready:
        steps = [('frostline setup', f"get iOS {_runtimes().default_version()} from Apple (about 12 min)"), ('frostline add MyApp.app', 'install your simulator build'),
                 ('frostline up MyApp', 'launch it')]
    elif not apps:
        steps = [('frostline add MyApp.app', 'install your simulator build'), ('frostline up settings', 'or open iOS Settings right now')]
    else:
        steps = [('frostline up %s' % (apps[0]['name'] if ' ' not in apps[0]['name'] else json.dumps(apps[0]['name'])), 'launch an app'),
                 ('frostline screenshot', 'save what is on screen'), ('frostline tap-label "Settings"', 'tap by label')]
    w = max(len(c) for c, _ in steps)
    lines += ['  %s  %s' % (ui.c('1', c.ljust(w)), _dim(ui, d)) for c, d in steps]
    lines += ['', _dim(ui, '  All commands: frostline help   ·   Agents: frostline mcp   ·   Something off? frostline doctor')]
    return lines


HELP = [
    ('Get going', [('setup', 'get iOS {ios} from Apple and prepare this machine (once)'),
                   ('add APP', 'install a simulator build (.app, .zip or .tar.gz)'),
                   ('apps', 'list installed apps'),
                   ('data list · data clear NAME', "apps' saved data (kept across sessions), erase one"),
                   ('up NAME', 'launch an app and wait for its first screen'),
                   ('down · down --all --wait', 'stop it; stop every device of yours and check nothing is left'),
                   ('ps', 'what is up: devices, apps, time left, leftovers')]),
    ('Look and touch', [('look', 'the screen in one call: picture, labels, did it change'),
                        ('screenshot [PATH]', 'save the screen as PNG'),
                        ('ui-tree', 'what is on screen: labels, buttons, positions'),
                        ('tap X Y · tap-label TEXT', 'tap a point or a labelled element'),
                        ('type TEXT · key return', 'type into the focused field, press a key'),
                        ('swipe X1 Y1 X2 Y2 · back', 'swipe, go back'),
                        ('wait-stable', 'wait until the screen stops changing')]),
    ('Wait and check', [('wait --for CONDITION', 'ready, device-gone, cache-ready, background-idle, quiet [--hold S], run-done NAME, file PATH'),
                        ('wait-for LABEL [--gone]', 'wait until a label is on screen, or has left (no sleeps)'),
                        ('expect --visible LABEL', 'check a step did what you assumed; also --expect-* on tap, type, swipe'),
                        ('record DIR --seconds N', 'every frame, with --video a clip'),
                        ('stats', "one measured window: the app's frame rate, memory, CPU"),
                        ('help time', 'durations and units (app time, wall time)')]),
    ('When things go wrong', [('doctor [--host]', 'explain the last launch, or check this machine'),
                              ('report', 'one scrubbed, audited bug bundle (.tar.gz) to send us'),
                              ('run show · run list', 'what a run was and how it ended'),
                              ('logs [--native] [--run last]', "the app's logs, live or of a finished run"),
                              ('status', 'is something running? the background job and when it is due'),
                              ('gc --dry-run', 'disk: what can be removed (gc --yes removes it)')]),
    ('Workflows', [('compare', 'compare two app builds with the same flow'),
                   ('explore', 'explore an app and collect a screen map'),
                   ('flow FILE.yaml', 'run a Maestro flow'),
                   ('session', 'start, list or end agent sessions'),
                   ('use', 'set the default device for this session')]),
    ('Agents and CI', [('skill [--install]', 'the agent cheat sheet (docs/agent/SKILL.md); --install for Claude Code'),
                       ('mcp', 'MCP server on stdio (Claude Code: frostline mcp --connect)'),
                       ('test DIR', 'run XCTest bundles, write JUnit XML')]),
]


def help_lines(ui):
    import frostline_ext as EXT

    lines = ['%s  %s' % (ui.c('1', 'frostline'), _dim(ui, 'run iOS simulator apps on Linux; drive them from a shell or an agent')), '']
    for title, rows in HELP:
        lines.append(ui.c('1', title))
        w = 26
        lines += ['  %s %s' % (c.ljust(w), _dim(ui, d.replace('{ios}', _runtimes().default_version()) if '{ios}' in d else d))
                  for c, d in rows]
        lines.append('')
    lines += [_dim(ui, 'Every command takes --help with examples. All commands: frostline help --all (agents: frostline help --json).'),
              _dim(ui, 'Output is JSON when piped, or with --json.')]
    return lines + EXT.extension_help()


# ---------------------------------------------------------------------------------------------------- one flow format
# lab 4 L4-0151: `frostline flow FILE.json` runs a scoreboard flow (canon/stack/scoreboard/flows/<app>.json: steps, waits,
# tap_hosted, fixture_cmd server checks, the flow's fixtures, {"secret": ...} values) through the scoreboard's own runner, so
# agents and the scoreboard run one format. A .yaml/.yml file stays the Maestro subset that frostline.py runs itself.
STATUS_BAR_TIME_HELP = ('show the time as typed, for example 9:41 or 09:41. App clocks, signal and battery are independent. '
                        'This time takes precedence over --status-bar-941.')


def status_bar_time(value: str) -> str:
    if not re.fullmatch(r'(?:[0-9]|[01][0-9]|2[0-3]):[0-5][0-9]', value):
        raise argparse.ArgumentTypeError('use a 24-hour time, for example 9:41 or 09:41')
    return value


def status_bar_token(value: str) -> str:
    return 'sbtime.' + value.replace(':', '.')


def status_bar_variant(variant: str | None, value: str | None) -> str | None:
    if value is None:
        return variant
    tokens = [t for t in (variant or '').split('+') if t and not t.startswith('sbtime.')]
    return '+'.join([*tokens, status_bar_token(value)])


FLOW_VALUE_OPTS = {'--app', '--secrets', '--output', '--variant', '--status-bar-time'}


def scoreboard_file(argv):
    """the .json file a `flow` argv names, or None (L4-0228)"""
    if argv[:1] != ['flow']:
        return None
    skip = False
    for x in argv[1:]:
        if skip:
            skip = False
        elif x in FLOW_VALUE_OPTS:
            skip = True
        elif not x.startswith('-'):
            return x if x.lower().endswith('.json') else None
    return None


def scoreboard_flow(argv, cli, device=None):
    """argv = the CLI words from `flow` on. None for a Maestro YAML flow (or no file); else {'argv': [...]} to exec, or
    {'error': ..., 'message': ...}. The runner is found next to the flow (FILE's flows/ dir sits in the scoreboard), or at
    $FROSTLINE_SCOREBOARD, or in the kit (stack/scoreboard)."""
    if argv[:1] != ['flow']:
        return None
    rest, f, skip = argv[1:], None, False
    for i, x in enumerate(rest):
        if skip:
            skip = False
            continue
        if x in FLOW_VALUE_OPTS:
            skip = True
        elif not x.startswith('-') and f is None:
            f = x
    if not f or not f.lower().endswith('.json'):
        return None
    if any(x == '--status-bar-time' or x.startswith('--status-bar-time=') for x in rest):
        options = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
        options.add_argument('--status-bar-time', type=status_bar_time)
        options.add_argument('--variant')
        try:
            clock, rest = options.parse_known_args(rest)
        except argparse.ArgumentError as error:
            return {'error': 'usage', 'message': str(error)}
        if '--live' in rest:
            return {'error': 'usage', 'message': '--status-bar-time needs a new device launch. Use it without --live.'}
        variant = status_bar_variant(clock.variant, clock.status_bar_time)
        if variant is not None:
            rest += ['--variant', variant]
    fp = Path(os.path.expanduser(f)).resolve()
    cands = [Path(os.environ['FROSTLINE_SCOREBOARD']).expanduser()] if os.environ.get('FROSTLINE_SCOREBOARD') else []
    cands += [d for d in list(fp.parents)[:3]]
    if os.environ.get('FROSTLINE_HOME'):
        cands.append(Path(os.environ['FROSTLINE_HOME']) / 'stack/scoreboard')
    runner = next((d / 'run.py' for d in cands if (d / 'run.py').is_file() and (d / 'flows').is_dir()), None)
    if runner is None:
        return {'error': 'unsupported', 'message': 'a scoreboard flow (.json) runs with the scoreboard next to it (canon/stack/scoreboard/'
                'run.py); none found above %s. Set FROSTLINE_SCOREBOARD=path/to/canon/stack/scoreboard' % fp}
    out = [sys.executable, '-B', str(runner), '--cli', cli, '--flow', str(fp)]
    if device:
        out += ['--device', device]
    skip = False
    for i, x in enumerate(rest):
        if skip:
            skip = False
            continue
        if x == f:
            continue
        if x == '--output':
            out += ['--out', rest[i + 1]]
            skip = True
        elif x == '--dry-run':
            out.append('--check')
        elif x in FLOW_VALUE_OPTS:
            out += [x, rest[i + 1]] if i + 1 < len(rest) else [x]
            skip = True
        elif x.startswith('--output='):
            out += ['--out', x.split('=', 1)[1]]
        else:
            out.append(x)
    return {'argv': out, 'runner': str(runner)}
