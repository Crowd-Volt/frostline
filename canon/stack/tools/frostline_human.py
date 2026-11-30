"""frostline_human.py (devx DX-0004): what a person sees from the frostline CLI.

The agent contract does not change: when stdout is not a terminal (MCP, scripts, pipes) or with --json, every command
prints the same single JSON object as before. On a terminal, this module turns those objects into a few plain lines,
and turns failures into: what went wrong, why, and the exact next command (COPY.md is the copy deck).

Also here: the no-argument overview, `frostline add` / `frostline apps` (install a simulator build once, by name),
and app name resolution for `frostline up NAME`.
"""
import argparse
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
    return 'frostline mcp install --device %s' % device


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
    if '/' in name:
        # OWNER/NAME names one app exactly. A member means their own (the plain NAME works too); another account's private app is not
        # theirs to launch: members share an app by making it shared. An admin, and a call with no account (the solo box's user, the
        # service, root), keep OWNER/NAME (REVIEW-1799, root ruling 11-29)
        hit = [a for a in apps if a['name'] == name.removesuffix('.app') and (CALLER is None or a.get('owner') == CALLER or USERS.is_admin(CALLER))]
        return hit[0]['path'] if len(hit) == 1 else None
    if CALLER is not None:   # lab 4 L4-0224: a caller's own apps, then the shared ones
        mine = [dict(a, name=a['name'].split('/', 1)[1]) for a in apps if a.get('owner') == CALLER and '/' in a['name']]
        shared = [a for a in apps if a.get('shared')]
        return _resolve_in(mine, name, want) or _resolve_in(shared, name, want)
    # no account (the solo box's user, the service, root): the shared apps, never another account's private one by a name it merely
    # holds (REVIEW-1799 B2: the service user once resolved a member's `exec --up NAME` across every account)
    return _resolve_in([a for a in apps if a.get('shared')], name, want)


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
    argv = getattr(a, '_typed_argv', argv)   # a launch step of the core is handed the words (its own process has none of them)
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


RENDER = {'net': r_net, 'push-file': r_push, 'record': r_record, 'data': r_data, 'status': r_status, 'screenshot': r_screenshot, 'tap': r_point, 
          'look': r_look, 'selftest': r_selftest,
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
    ('Look and touch', [('look', 'the screen in one call: labels, roles, frames, verdict (--image adds the picture)'),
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
    ('Workflows', [('flow FILE.yaml', 'run a Maestro flow')]),
    ('Agents and CI', [('skill [--install]', 'the agent cheat sheet (docs/agent/SKILL.md); --install for Claude Code'),
                       ('mcp', 'MCP server on stdio (your agents: frostline mcp --connect)'),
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
