"""frostline_human.py (devx DX-0004): what a person sees from the frostline CLI.

The agent contract does not change: when stdout is not a terminal (MCP, scripts, pipes) or with --json, every command
prints the same single JSON object as before. On a terminal, this module turns those objects into a few plain lines,
and turns failures into: what went wrong, why, and the exact next command (COPY.md is the copy deck).

Also here: the no-argument overview, `frostline app add` / `frostline app list` (install a simulator build once, by name),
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
from typing import TYPE_CHECKING, Any

import frostline_cliux as CU
import frostline_errors as ERR
from frostline_config import Config

if TYPE_CHECKING:
    from frostline_ui import UI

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
    user = os.environ.get('FROSTLINE_CALLER') or os.environ.get('USER') or 'you'
    device = device or user
    if device == 'frostline' or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*', device):
        device = 'you'
    return 'frostline mcp install --device %s' % device


def mcp_line(cfg):
    """The one line that connects an agent (Claude Code) to this box."""
    user = os.environ.get('FROSTLINE_CALLER') or os.environ.get('USER') or 'you'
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
        r = subprocess.run(list(TAILSCALE_SELF), capture_output=True, timeout=1.5)
        name = (json.loads(r.stdout or b'{}').get('Self') or {}).get('DNSName') or ''
        if r.returncode == 0 and name.strip('.'):
            return name.strip('.').split('.')[0]   # the MagicDNS short name every tailnet machine resolves
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return socket.gethostname()


def runtime_layer(cfg, runtime: str | None = None):
    """The sealed files of the default runtime, or of the one this state derived beside it under the setup key RUNTIME; never another's."""
    try:
        m = json.loads((cfg.state / 'machine.json').read_text())
        return Path((m['runtimes'][runtime] if runtime else m)['runtime_base']['path'])
    except (OSError, ValueError, KeyError):
        if runtime:
            return None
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
FILED_BUILD: str = ''   # the build the core filed for this launch (app_build, lifecycle.serve): what stage_app copies, or nothing
OWN_COPY: tuple[str, str] | None = None   # the copy (folder, its receipt's sha256) of the build another launch runs, when this one
#                                         starts that very build (app_copy, app_receipt): a fork, a device that starts again
RECIPE_READ_ONLY: bool = False   # a script's or an agent's up replays the person's recipe and never replaces it (SEC-2758 O4): the
#                                  core's launch request says so (recipe_read_only, lifecycle.serve)


def _app_dirs(d):
    """(owner or None, .app dir): the shared apps at the top of STATE/apps and, lab 4 L4-0224, each caller's apps/<caller>/"""
    for p in sorted(d.iterdir()):
        if p.suffix == '.app' and p.is_dir():
            yield None, p
        elif p.is_dir() and not p.name.startswith('.') and p.suffix != '.app':
            for q in sorted(p.iterdir()):
                if q.suffix == '.app' and q.is_dir():
                    yield p.name, q


def app_records() -> dict:
    """what the core's store knows of each registry app besides its files (who added a shared app, its stored recipe), by entry"""
    import frostline_sessions as SS

    return SS.app_records()


def list_apps(cfg):
    d = apps_dir(cfg)
    out = []
    if d.is_dir():
        records = app_records()
        for owner, p in _app_dirs(d):
            i = app_info(p)
            if i:
                if owner:   # lab 4 L4-0224: a caller's app is launched as owner/name
                    i['name'], i['owner'] = '%s/%s' % (owner, p.stem), owner
                else:
                    by = (records.get(p.stem) or {}).get('by')
                    i['owner'], i['shared'] = by if isinstance(by, str) else None, True
                if settings := launch_settings(p, cfg, records):
                    i['launch'] = settings
                out.append(i)
    return out


def norm(s):
    return re.sub(r'[^0-9a-z]+', '', s.casefold())


def resolve_app(cfg, name, *, check_path=None, runtime: str | None = None):
    """Resolve a literal .app or a registry name. Check filesystem results at the point they are selected."""
    p = Path(name).expanduser()
    if p.suffix == '.app' and p.is_dir():
        path = str(p.resolve())
        return check_path(path) if check_path is not None else path
    return resolve_registry_app(cfg, name, runtime)


def resolve_registry_app(cfg, name, runtime: str | None = None):
    """NAME among what the registry itself holds for this caller, never a path on disk: the runtime's Settings app, the caller's own apps,
    the shared ones, an exact OWNER/NAME. A result of this function is the registry's answer for the caller; any other path resolve_app
    returns came from the file system. RUNTIME is the setup key of an iOS runtime other than the default: then its own Settings app."""
    system_app = {
        'settings': SETTINGS_APP, 'preferences': SETTINGS_APP, 'iossettings': SETTINGS_APP,
        'safari': SAFARI_APP,
    }.get(norm(name))
    if system_app is not None:
        layer = runtime_layer(cfg, runtime)
        if layer and (layer / 'RuntimeRoot' / system_app / 'Info.plist').is_file():
            return str(layer / 'RuntimeRoot' / system_app)
        return None
    want = norm(name.removesuffix('.app'))
    named = apps_dir(cfg) / (name.removesuffix('.app') + '.app')
    if '/' not in name and named.suffix == '.app' and named.is_dir() and read_app_plist(named) is not None:
        return str(named)   # the exact shared name wins below too; the other apps' files are not read for it
    apps = list_apps(cfg)
    if '/' in name:
        # OWNER/NAME names one app exactly
        hit = [a for a in apps if a['name'] == name.removesuffix('.app')]
        return hit[0]['path'] if len(hit) == 1 else None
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


def app_entry(apps_dir: Path, path: str | Path) -> str | None:
    """the registry entry of an app ('NAME', or 'OWNER/NAME' for one filed in a namespace folder), None for a path outside the registry"""
    try:
        rel = Path(path).resolve().relative_to(Path(apps_dir).resolve())
    except (OSError, ValueError):
        return None
    return '/'.join(rel.parts).removesuffix('.app') if len(rel.parts) in (1, 2) else None


def _launch_settings(cfg: Config | SimpleNamespace, path: str | Path, records: dict | None = None) -> dict:
    """canon4.16: the launch settings `frostline up` stored for an added app (the store's launch record), or {}."""
    entry = app_entry(apps_dir(cfg), path)
    if entry is None:
        return {}
    if records is None:
        records = app_records()
    d = (records.get(entry) or {}).get('launch')
    return d if isinstance(d, dict) else {}


RECIPE_KEYS = ('variant', 'minutes', 'timezone')

# Diagnostic, probe and A/B measurement tokens (probes, diagnostic modes, logs, captures, experiment arms, the prebuilt
# recording): a launch that asks for one gets it, but a recipe never keeps one, so a diagnostic run once is not replayed on
# every later `up` (12-07: lab 10's recipe kept commitprobe, a 1 ms poll thread in DisplayHost, -10% box CPU per op). A stored
# recipe is read without them, and the next `up` writes it back without them. Go's lifecycle.DiagnosticWords and
# DiagnosticPrefixes are the same; test_dj_launch_recipe classifies every runner token as one of these or a setting.
DIAGNOSTIC_TOKENS = frozenset({
    'pacediag', 'diagverbs',   # diagnostic modes (pacing, verbs)
    'fullrecord',   # the full run record (L4-0129)
    'cpu45', 'cpuall',   # CPU pinning A/B arms that beat the per-device budget (users pass --cpus)
    'pbrec',   # P99: records every toolchain step into the prebuilt store (kit build only)
    'nopark',   # #2877: parking off for one launch (park: false); the recipe replays beside it, never keeps it
    'applogs',   # up --app-logs: the app's own log lines, for one launch
    'ownlocalhost', 'machinelocalhost',   # up --own-localhost, --machine-localhost: whose localhost the app has, for one launch
    'instantnav',   # up --instant-navigation: one launch without real pushes, never replayed on a later `up`
})
# logs./debuglogs.: a daemon's os_log mirrored to its stderr (L2-LS-0001, t50); core- (a lab bisect core, gone since #2352)
# and job. (a launchd job by label, gone since item 6's launch path) are retired prefixes: a stored one would stop the launcher;
# runtime.<setup key> (ios27 R1c) is up --runtime's, chosen and checked per launch: a recipe never replays one
# date.<seconds> is up --date's: another date for one launch
DIAGNOSTIC_PREFIXES = ('logs.', 'debuglogs.', 'core-', 'job.', 'runtime.', 'date.')
# Tokens the runner no longer has (#2352 and item 6's launch path: diagnostics, kill switches and A/B arms whose code paths
# are gone): a launch that names one is refused as any unknown token is, but a recipe stored before they went may still keep
# one (lab 10's commitprobe, a lab's noviewsvc), so a stored recipe is read without them too and the next `up` never replays
# one; the runner can only run the default anyway. Go's lifecycle.RetiredWords is the same; a token taken out of the runner
# joins it.
RETIRED_TOKENS = frozenset({'admitfull', 'alertdeny', 'audio', 'audiowav', 'axswitch', 'car', 'cfprefsd', 'commitprobe',
    'cpu47', 'daemoncache', 'daemondiag', 'dmgoff', 'dmgon', 'dmgprobe', 'dmgverify', 'ffretry', 'frameprobe',
    'glassoff', 'idonly', 'iosurfemu', 'iosurfremote', 'jobroot', 'kbhost', 'l3v25', 'l3v27', 'maphost', 'monframes',
    'monpng', 'noassistant', 'noaudio', 'noaxneg', 'nocar', 'nocc', 'nocfprefsd', 'nodaemoncache', 'nodaemontls',
    'nodemand', 'nodevenv', 'nodeviceids', 'nodszc', 'noearly', 'noedge', 'noextkit', 'nofbact', 'nofilecoord',
    'nofileprovider', 'nofill', 'nogeod', 'nogotls', 'noguards', 'nogz', 'noicons', 'noiosurfremote', 'nojobs',
    'nol3v25', 'nolocation', 'nolsappstore', 'nolsd', 'nolsretry', 'nomcdef', 'nonotifications', 'nonotifyd',
    'noophold0', 'noprefixdev', 'noprewarm', 'nopwcm', 'nopwpasted', 'nortbase', 'nosdfmemo', 'nosearchd',
    'nosecurecontrol', 'noskiaraster', 'nospeechxpc', 'nostatusbar', 'noswpool', 'notls', 'notrustd', 'nouikitmark',
    'noverdict', 'noviewsvc', 'ntdiag', 'pasteallow', 'pastedlogs', 'period100', 'period2000', 'photos', 'pwlsd',
    'pwsearchd', 'scenelaunchactive', 'skiaraster', 'softmetal', 'swserial', 'ukmarkonly'})
# and a retired token form: scr<NN>, the scene corner radius in points (no caller since #2769; the radius is the device
# profile's). Go's lifecycle.RetiredPattern is the same.
RETIRED_PATTERN = re.compile(r'scr[0-9]+')


def _diagnostic(token: str) -> bool:
    return (token in DIAGNOSTIC_TOKENS or token in RETIRED_TOKENS or RETIRED_PATTERN.fullmatch(token) is not None
            or token.startswith(DIAGNOSTIC_PREFIXES))


def _recipe_without_diagnostics(recipe: dict) -> dict:
    """the recipe as an `up` may replay it: its variant without diagnostic tokens (no variant when nothing else is left)"""
    variant = recipe.get('variant')
    if not isinstance(variant, str) or not any(_diagnostic(t) for t in variant.split('+')):
        return recipe
    kept = '+'.join(t for t in variant.split('+') if t and not _diagnostic(t))
    return {k: v for k, v in recipe.items() if k != 'variant'} | ({'variant': kept} if kept else {})


def recipe_allowed(cfg: Config | SimpleNamespace, path: str | Path) -> bool:
    """A registry app's launch recipe is read or replaced by the account's own commands, never by a step of one."""
    try:
        rel = Path(path).resolve().relative_to(apps_dir(cfg).resolve())
    except (OSError, ValueError):
        return False
    return not RECIPE_GATED and len(rel.parts) in (1, 2)


def launch_settings(path: str | Path, cfg: Config | SimpleNamespace | None = None, records: dict | None = None) -> dict:
    if cfg is None:
        return {}
    recipe = _launch_settings(cfg, path, records).get('recipe')
    if isinstance(recipe, dict) and recipe_allowed(cfg, path):
        # a recipe a team box filed carries its adder: not shown
        return {'recipe': _recipe_without_diagnostics({k: v for k, v in recipe.items() if k != '_owner'})}
    return {}


# The variant tokens each launch option writes. A recipe keeps a setting other than minutes and the time zone only as such a
# token of its variant: an option the caller gives replaces it for this launch.
OPTION_TOKENS = (
    ('appearance', r'uis(light|dark)'),
    ('autocorrect', r'set\.autocorrect\..*'),
    ('device_type', r'devicetype\..*'),
    ('language', r'lang\..*'),
    ('locale', r'locale\..*'),
    ('location', r'location\..*'),
    ('non_blinking_cursor', r'set\.nonblinkingcursor\..*'),
    ('posture', r'posture\..*'),
    ('prediction', r'set\.prediction\..*'),
    ('profile', r'lean'),
    ('reduce_motion', r'set\.reducemotion\..*'),
    ('scale', r'screenscale\..*'),
    ('status_bar_941', r'sbtime\..*'),  # a sbtime token would win over --status-bar-941 (launch.py)
    ('time_scale', r'timescale\..*'),
    ('timezone', r'tz\..*'),
)


def _without_tokens(variant: str, patterns: list[str]) -> tuple[str, list[str]]:
    """(the variant without the tokens any pattern names, those tokens)"""
    kept, dropped = [], []
    for token in variant.split('+'):
        (dropped if any(re.fullmatch(p, token) for p in patterns) else kept).append(token)
    return '+'.join(t for t in kept if t), dropped


def up_recipe(a: argparse.Namespace, stored: dict | None) -> tuple[dict, dict]:
    """Caller > recipe: replay what the caller left unsaid (None: the grammar has no default for it), before the options are
    turned into variant tokens and before up_plan.apply_defaults."""
    given = {'variant': a.variant or None, 'minutes': a.minutes, 'timezone': getattr(a, 'timezone', None)}
    replayed = {}
    if not stored or getattr(a, 'no_recipe', False):
        return given, replayed
    if stored.get('variant') and (a.variant is None or a.variant == 'nopark'):
        said, added = [p for dest, p in OPTION_TOKENS if getattr(a, dest, None) not in (None, False)], a.variant
        a.variant, dropped = _without_tokens(stored['variant'], said)
        a.variant = '+'.join(filter(None, (a.variant, added)))
        replayed['variant'] = a.variant
        if dropped:
            replayed['overridden'] = dropped
        if 'lean' in a.variant.split('+') and getattr(a, 'profile', None) is None:
            a.profile = 'lean'  # the recipe's profile beats FROSTLINE_DEVICE_PROFILE, which is a default
    if stored.get('timezone') and given['timezone'] is None and not re.search(r'(^|\+)tz\.', a.variant or ''):
        a.timezone = replayed['timezone'] = stored['timezone']
    if stored.get('minutes') and a.minutes is None:
        try:
            a.minutes = replayed['minutes'] = CU.minutes(str(stored['minutes']))
        except argparse.ArgumentTypeError:
            pass
    return given, replayed


def save_recipe(cfg: Config | SimpleNamespace, app_path: str | Path, given: dict, now: float | None = None) -> dict | None:
    import frostline_sessions as SS

    if RECIPE_READ_ONLY or not recipe_allowed(cfg, app_path):
        return None
    p = Path(app_path)
    recipe = _recipe_without_diagnostics({k: given[k] for k in RECIPE_KEYS if given.get(k) not in (None, '')})
    prior = launch_settings(p, cfg).get('recipe')
    if given.get('variant') and 'variant' not in recipe and prior and prior.get('variant'):
        recipe['variant'] = prior['variant']   # a launch that asked only for diagnostics keeps the stored variant
    cur = _launch_settings(cfg, p)
    stale = isinstance(cur.get('recipe'), dict) and _recipe_without_diagnostics(cur['recipe']) != cur['recipe']
    if not recipe or (prior and {k: v for k, v in prior.items() if k != 'at'} == recipe):
        if not stale:
            return prior
        recipe = prior or {}   # an old record that kept diagnostic tokens is written back without them
    else:
        recipe['at'] = int(now if now is not None else time.time())
    if {k for k in recipe if k != 'at'}:
        cur['recipe'] = dict(recipe)
    else:
        cur.pop('recipe', None)
        recipe = {}
    entry = app_entry(apps_dir(cfg), p)
    if entry is None:
        return None
    try:
        SS.app_launch_write(entry, cur)
    except OSError:
        return None
    return recipe


def launch_recipe_result(cfg: Config | SimpleNamespace, app_path: str | Path, given: dict, replayed: dict) -> dict:
    keep = {**replayed, **{k: v for k, v in given.items() if v not in (None, '')}}
    if 'overridden' in replayed:
        # the options that replaced recipe tokens are not recipe keys, so the recipe keeps its variant as it was; a time
        # zone is one (the caller's is kept under its own key), so its old token goes
        stored = (launch_settings(app_path, cfg).get('recipe') or {}).get('variant') or ''
        keep['variant'], _ = _without_tokens(stored, [r'tz\..*'] if given.get('timezone') else [])
    kept = save_recipe(cfg, app_path, keep)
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


TAILSCALE_SELF = ('tailscale', 'status', '--json', '--peers=false')   # tailscale's own `status`, not frostline's


def render(ui, cmd, o, cfg=None):
    """Human lines for a successful result object (None: print nothing)."""
    if cmd == 'run' and o.get('app_exit'):
        return [_ok(ui, 'Run %s · %s' % (o['run'], o['state'])), *_app_exit_lines(o['app_exit'])]
    f = RENDER.get(cmd)
    if f:
        lines = f(ui, o, cfg)
    else:
        keys = [k for k in o if k not in ('ok', 'cmd', 'ms') and o[k] is not None]   # dogfood 12-14: no 'name None'
        lines = [_ok(ui, cmd + (' · ' + ', '.join('%s %s' % (k, o[k]) for k in keys[:4] if not isinstance(o[k], (dict, list))) if keys else ''))]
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


def r_screenshot(ui, o, cfg):
    return [_ok(ui, 'Saved %s  %s' % (o.get('path'), _dim(ui, '(%dx%d)' % (o.get('w', 0), o.get('h', 0)))))]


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
    note += " tap LABEL and wait LABEL search this same cut list, so a control that is not listed is not found by them either."
    step = ERR.see_screen("or narrow it: look lists only what is on screen (with --raw it lists off-screen views too and is cut sooner); a very long "
                          "list is the usual cause, so scroll it or close it first")   # as Go's TreeCut.Words
    return {'truncated': True, 'note': note, 'next': step}


def unread_parts(reply: Mapping[str, Any]) -> list[str] | None:
    """The slow parts that a tree read left out, or None when it lacks something that has no name (Go's observe.TreeCut.SameParts)."""
    skipped, names = reply.get('ax_skipped'), sorted(n for n in reply.get('ax_slow') or [] if isinstance(n, str))
    slow = type(skipped) is int and skipped > 0
    if reply.get('truncated') or reply.get('hosted_unread') or reply.get('ax_rest') or slow != bool(names):
        return None
    return names


def unread(reply: Mapping[str, Any]) -> str:
    """What a tree read did not read, in the Go core's words (observe.TreeCut.Unread), or '' for a whole screen."""
    if reply.get('truncated'):
        return 'part of the app was not read: the screen has more than one read keeps'
    skipped, unread = reply.get('ax_skipped'), 'part of the app was not read: '
    slow, unfinished = type(skipped) is int and skipped > 0, reply.get('ax_budget_hit') in (1, True)
    if not slow:
        rest = unread + 'this look has only what the last one had no time for' if reply.get('ax_rest') in (1, True) else ''
        return unread + 'there was no time for all of it in one look' if unfinished else str(reply.get('hosted_unread') or rest)
    names = [''.join(c for c in n if c.isprintable())[:80] for n in reply.get('ax_slow') or [] if isinstance(n, str)][:16]
    who = ', '.join(names[:3]) + (f' and {len(names) - 3} more' if len(names) > 3 else '')
    return f"{unread}{who or 'it'} answered too slowly" + (', and there was no time for all of the rest' if unfinished else '')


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
        raw, copies, saved = (o.get(k) or {} for k in ('native_raw', 'read_copies', 'snapshots'))
        stages = saved.get('stages') or []
        for n, size, what in ((raw.get('count'), raw.get('bytes'), 'raw frames whose recorder was killed'),
                              (copies.get('count'), (copies.get('gb') or 0) * 1e9, 'private copies of folders whose call is gone'),
                              (len(stages), sum(x.get('bytes') or 0 for x in stages), 'half-made snapshots of saved data')):
            if n:   # `--yes` takes them too, so the list names them
                lines.append(f'{what}: {n} can go, {gb(size)}')
        apps = o.get('app_copies') or {}
        if apps.get('count'):
            lines.append(f"copies of apps that no phone needs: {apps['count']} can go, {gb(apps['bytes'])}")
        for x in (apps.get('copies') or [])[:30]:
            who = f"{x['app']} ({x['bundle_id']})"
            lines.append(f"  {who[:60]:<60} {x['age_h']:7.1f} h  {gb(x['bytes']):>9}  {x['why']}")
        if (apps.get('count') or 0) > 30:
            lines.append(f"  ... {apps['count'] - 30} more (--json for all)")
        if saved.get('stale_count'):
            lines.append(f"old snapshots of saved data: {saved['stale_count']} " + (f"stay: {saved['hint']}" if saved.get('hint') else 'can go'))
    else:
        lines.append(_ok(ui, 'Removed %d records, freed %.2f GB' % (o.get('removed') or 0, o.get('freed_gb') or 0)))
        apps = o.get('app_copies') or {}
        if apps.get('count'):
            lines.append(f"  with {apps['count']} copies of apps that no phone needed, {gb(apps['bytes'])}")
        for x in [*(o.get('refused') or []), *(apps.get('left') or [])][:10]:
            lines.append('  left alone: %s  (%s)' % (x.get('path'), x.get('why')))
    if why := (o.get('app_copies') or {}).get('error'):
        lines.append(f"copies of apps: {why}")
    c = o.get('shared_caches') or {}
    if c:
        import frostline_gc
        views, view_gb = frostline_gc.unused_views(c)
        verb = 'can go' if o.get('dry_run') else 'removed'
        lines.append('shared caches no installed kit or device uses: %s' % (c.get('error') or '%d %s, %.2f GB' % (
            (c.get('count') or 0) - len(views), verb, max(0.0, (c.get('gb') or 0) - view_gb))))
        if views:   # a kit's prepared copy of iOS's files
            lines.append(f"views no installed kit or device uses: {len(views)} {verb}, {view_gb:.2f} GB  {_dim(ui, ', '.join(v[:12] for v in views))}")
        if c.get('note'):
            lines.append(f"  {c['note']}")
    if icons := (o.get('icon_sets') or {}).get('sets'):
        lines.append(f"kept icons of Settings: {len(icons)} {'can go' if o.get('dry_run') else 'removed'}  {_dim(ui, '(' + o['icon_sets']['rule'] + ')')}")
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
    return lines + next_lines(o)


def next_lines(o: Mapping[str, Any], lead: str = '', mark: str = ':') -> list[str]:
    """an answer's next step for a person: each command alone on a line, then the words"""
    rows = [('Next', o.get('next')), *(('Or', line) for line in o.get('or') or ()), ('Hint', o.get('hint'))]
    return [f'{lead}{word + mark:{4 + len(mark)}}  {text}' for word, text in rows if text]


def flow_step(ui: "UI", sid: str, st: dict[str, Any], row: dict[str, Any]) -> str:   # onboarding-3 (FROM-onboarding item 5): a `test flow` step as a person reads it
    arg = st.get('arg')
    what = arg if isinstance(arg, (str, int, float)) else next(
        (arg[k] for k in ('text', 'id', 'label', 'point', 'file') if arg.get(k)), None) if isinstance(arg, dict) else None
    mark = ui.mark({'passed': 'ok', 'warned': 'warn', 'retried': 'warn', 'skipped': 'dot'}.get(row.get('status'), 'fail'))
    said = f' {json.dumps(what, ensure_ascii=False)}' if what is not None else ''
    return f"  {mark} {sid} {st['cmd']}{said}  {_dim(ui, f'{row.get("ms") or 0} ms')}"


def r_flow(ui: "UI", o: dict[str, Any], cfg: object) -> list[str]:   # onboarding-3: the flow's result in one line, its output folder and its next step
    name = o.get('name') or Path(o.get('file') or 'flow').name
    if o.get('dry_run'):   # nothing ran: no word of "passed", no time and no folder
        files, steps = o.get('files') or 1, o.get('steps') or 0
        lines = [f"{name} can be read: {steps} step{'s' * (steps != 1)}{f' in {files} files' if files > 1 else ''}. Nothing was run."]
        if o.get('variables'):
            lines.append(_dim(ui, f"  Reads   {', '.join(o['variables'])}"))
        if o.get('warning'):
            lines.append(f"  Warning {o['warning']}")
        return lines + next_lines(o, '  ', '')
    warned = f", {o['warned']} warned" if o.get('warned') else ''
    lines = [_ok(ui, f"{name} passed: {(o.get('passed') or 0) + (o.get('warned') or 0)} steps in {o.get('flow_s') or 0:.1f} s{warned}"),
             _dim(ui, f"  Output  {o.get('output')}")]
    return lines + next_lines(o, '  ', '')


RENDER = {'screenshot': r_screenshot, 'tap': r_point, 'gc': r_gc, 'flow': r_flow}


# ---------------------------------------------------------------------------------------------------- failures

HINTS = {   # (cmd or '*', kind) -> (why, next)
    ('*', 'no-session'): (None, ERR.Step('app', 'list', hint='up starts one of these names')),
    ('*', 'busy'): ('Another launch is using this box or device.', ERR.Step('device', 'list', hint='what is running')),   # L4-0247
    ('*', 'disk'): ('Launches need free space for their working copy.', ERR.Step('-h', '/var/lib/frostline', program='df', hint='then free some space')),
    ('*', 'verify'): ("The installed kit or runtime isn't what this kit expects.", ERR.Step('doctor')),
    ('*', 'gone'): ('The app process exited.', ERR.Step('logs', '--native', '--tail', 40, hint='then start the app again')),
    ('*', 'timeout'): (None, ERR.Step('status', ways=[ERR.Step('doctor')])),
    ('*', 'not-found'): ('Nothing on screen has that label.', ERR.Step('look', hint='it shows what is on screen')),
    ('up', 'launch-failed'): (None, ERR.Step('autopsy', hint='it explains the launch from its logs')),
}


def failure(ui: 'UI', cmd: str | None, kind: str | None, message: str | None, extra: Mapping[str, Any] | None = None) -> list[str]:
    why, step = HINTS.get((cmd or '', kind or '')) or HINTS.get(('*', kind or '')) or (None, ERR.Step('doctor'))
    if kind == 'usage':
        step = ERR.Step(*(cmd or '').split(), '--help')
    if not (extra and (extra.get('next') or extra.get('hint'))):
        extra = {**(extra or {}), **step.said(os.environ.get('FROSTLINE_DEVICE'))}
    nxt = extra.get('next')
    if extra and extra.get('why'):
        why = extra['why']
    lines = ['%s %s' % (ui.mark('fail'), ui.c('1', _sentence(message)))]
    if why and why.rstrip('.') not in (message or ''):
        lines.append('  ' + why)
    if nxt:
        lines.append('  %s  %s' % (_dim(ui, 'Next:'), ui.c('1', nxt)))
    for alt in dict.fromkeys((extra or {}).get('or') or []):   # lab 4 L4-0254: the other ways out, one per line
        if alt != nxt:
            lines.append('  %s  %s' % (_dim(ui, 'Or:  '), alt))
    if extra and extra.get('hint'):
        lines.append(f"  {_dim(ui, 'Hint:')}  {extra['hint']}")
    if extra and extra.get('log'):
        lines.append('  %s  %s' % (_dim(ui, 'Log: '), extra['log']))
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
    if not m[1:2].isupper():   # iOS, iPhone and iPad begin a sentence as they are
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
        steps = [('frostline setup', f"get iOS {_runtimes().default_version()} from Apple (about 12 min)"), ('frostline app add MyApp.app', 'install your simulator build'),
                 ('frostline up MyApp', 'launch it')]
    elif not apps:
        steps = [('frostline app add MyApp.app', 'install your simulator build'), ('frostline up settings', 'or open iOS Settings right now')]
    else:
        steps = [(f"frostline up {ERR.shell_word(apps[0]['name'])}", 'launch an app'),
                 ('frostline look --out PATH', 'save what is on screen'), ('frostline tap "Settings"', 'tap by label')]
    w = max(len(c) for c, _ in steps)
    lines += ['  %s  %s' % (ui.c('1', c.ljust(w)), _dim(ui, d)) for c, d in steps]
    lines += ['', _dim(ui, '  All commands: frostline help   ·   Agents: frostline mcp   ·   Something off? frostline doctor')]
    return lines


# ---------------------------------------------------------------------------------------------------- one flow format
# lab 4 L4-0151: `frostline test flow FILE.json` runs a scoreboard flow (canon/stack/scoreboard/flows/<app>.json: steps, waits,
# tap_hosted, fixture_cmd server checks, the flow's fixtures, {"secret": ...} values) through the scoreboard's own runner, so
# agents and the scoreboard run one format. A .yaml/.yml file stays the Maestro subset that frostline.py runs itself.
STATUS_BAR_TIME_HELP = 'show the time as typed, for example 9:41 or 09:41. App clocks, signal, battery and the date in an iPad\'s bar are independent.'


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


def scoreboard_flow(argv, cli, device=None):
    """argv = the CLI words from `test flow` on. None for a Maestro YAML flow (or no file); else {'argv': [...]} to exec, or
    {'error': ..., 'message': ...}. The runner is found next to the flow (FILE's flows/ dir sits in the scoreboard), or at
    $FROSTLINE_SCOREBOARD, or in the kit (stack/scoreboard)."""
    if argv[:2] != ['test', 'flow']:
        return None
    rest, f, skip = argv[2:], None, False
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
