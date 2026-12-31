#!/usr/bin/env python3
"""frostline setup: get, verify and seal a genuine iOS simulator RuntimeRoot on Linux.

Two routes reach the same sealed base layer:

  import (every kit): `--import-from` the runtime the user got from Apple (the .dmg, Xcode's -exportPath folder, a .simruntime
     or a RuntimeRoot copied from a Mac). A .dmg is unpacked by the kit's 7-Zip as an unprivileged account with no network; root
     copies the tree into files of its own. The import is checked with no manifest: structure (SystemVersion, arm64 Mach-O
     census, key binaries, only folders/files/links), then the runtime's fingerprint, the digest of its canonical base-layer
     inventory, against the one the runtime descriptor pins (inspect_import).
  download (the download kit only): frostline_fetch.py fetches Apple's anonymous MobileAsset, decrypts and unpacks it and checks
     every entry against the pinned full manifest, or with no manifest in the kit the fingerprint (unpack_by_fingerprint). The
     import-only kit (canon/stack/kit/kit_variant.py) carries neither that module nor any manifest.

  -> sealed as a frostline-runtime-base-layer (lab 2 P77 base_layer.py format: RuntimeRoot + inventory + receipt)
  -> atomic rename into the per-user cache; intermediates removed.

  frostline setup [--build 23F77] [--arch arm64] [--cache-dir DIR] [--keep-archive] [--min-free-gb N]
  frostline setup --import-from DIR        an Xcode/Mac-exported runtime (.simruntime, RuntimeRoot, or .dmg)
  frostline setup --export FILE | --import FILE   canon4.24: move a prepared runtime between machines (- = stdio)
  frostline setup --status | --verify [--deep] | --list | --fetch-tools

Cache layout ($FROSTLINE_CACHE, else $XDG_CACHE_HOME/frostline, else ~/.cache/frostline):
  runtimes/<key>/{RuntimeRoot,inventory.jsonl.xz,receipt.json}   the sealed base layer (read-only)
  runtimes/<key>.simruntime/Contents/Resources/{...}             the same, for a runtime whose libraries exist only in Apple's
                                                                    prebuilt cache (layer_dir; iOS 27.2)
  runtimes/<key>.setup.json                                         provenance (no key), receipt sha256, counts
  tools/<tool>/...                                                  fetched tools, sha256-verified before use
  work/<key>/                                                       resumable intermediates (removed on success)
"""
import argparse
import collections
from collections.abc import Callable, Generator, Iterator, Mapping
import concurrent.futures
import contextlib
import errno
import fcntl
import grp
import hashlib
import http.client
import importlib.util
import json
import lzma
import os
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any
import plistlib
import posixpath
import pwd
import re
import resource
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request

if TYPE_CHECKING:
    from frostline_ui import UI

VERSION = '1.1.0'   # devx: stream path, in-flight verification, fused seal, prewarm, human output
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from frostline_errors import Step  # noqa: E402  (loaded by its path too, with no tools folder to import from)

SETUP_DATA = HERE.parent / 'setup'          # stack/setup: tools.json, manifests/ (canon4.19: Apple's root CA is fetched, see apple_root)
UA = 'frostline-setup/' + VERSION

def _runtime_descriptors() -> ModuleType:
    """canon/stack/runtimes (checkout) or stack/runtimes (kit): one descriptor per runtime build (iOS-version-as-data),
    through frostline_runtimes.py beside this file."""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location('frostline_runtimes', HERE / 'frostline_runtimes.py')
    if spec is None or spec.loader is None:
        raise SystemExit("frostline: cannot load the runtime catalog reader")
    m = _ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.loader()


RD = _runtime_descriptors()
# Pinned builds, generated from the runtime descriptors (canon/stack/runtimes/<key>.json): a new runtime is a descriptor
# file, not a row here. Same field names and values as the hand-written rows they replace (tests/test_runtime_rows.py
# holds the B8 23F77 row and fails if the generated one differs). Rows are setup-key -> row, default runtime first.
BUILDS = RD.setup_rows()
DEFAULT_KEY = RD.default_setup_key()
# runtimes a plain `frostline setup --status` reports even when absent; an opt-in or partial descriptor is set up only on
# request (--key/--build) and listed only once installed or in progress
STATUS = RD.statuses()
LAYERS = RD.layer_paths()
OFFERED = frozenset(k for k, v in STATUS.items() if v == 'complete')


class SetupError(Exception):
    pass


class Told(SetupError):
    """An error that brings its own three lines (what, why, next command) and needs no row of ERRORS."""

    def __init__(self, what: str, why: str, step: Step) -> None:
        super().__init__(what, why, step.said())


class InUse(Told):
    """A runtime that is to go and that a phone runs: exit 3, as install.sh --devices-check has it"""


def log(msg):
    print('[setup %s] %s' % (time.strftime('%H:%M:%S'), msg), file=sys.stderr, flush=True)


def select(a: argparse.Namespace) -> tuple[str, dict]:
    """(setup key, row) for --key, else --build/--arch, else the descriptor default: the one rule setup, derive and the
    APFS tools share (#1255 review R5)."""
    if getattr(a, 'key', None):
        return a.key, BUILDS[a.key]
    default = BUILDS[DEFAULT_KEY]
    build, arch = getattr(a, 'build', None), getattr(a, 'arch', None)
    if build or arch:
        return build_for(build or default['build'], arch or default['arch'])
    return DEFAULT_KEY, default


def called(row: Mapping[str, Any]) -> str:
    """The word that --runtime takes for the runtime of ROW, and that a sentence calls it by: 27.2, or 27.2-duo for an iOS made for one phone alone."""
    return str(row.get('name') or row['version'])


def runtime_named(name: str) -> str:
    """The setup key of the runtime that NAME names: its name (27.2, 27.2-duo or ios-27.2), build, descriptor key or setup key, matched exactly, as
    `up --runtime` reads it (canon/go/domain/lifecycle/runtime.go). No other runtime stands in for one that does not match."""
    for key, row in BUILDS.items():
        described = key.removesuffix('-' + row['arch'])
        if name.strip() in (called(row), described.removesuffix('-' + row['build']), row['build'], described, key):
            return key
    known = [f"{called(r)} ({r['build']})" for r in BUILDS.values()]
    raise Told(f'This kit has no iOS runtime {name!r}.', 'It knows ' + ' and '.join([', '.join(known[:-1])] * (len(known) > 1) + known[-1:]) + '.',
               Step('setup', '--list'))


def beside(name: str) -> int:
    """What `install.sh --runtime NAME` asks before it writes anything: 0 when NAME is an iOS to set up beside the default one, else 2 and why, with what to type next"""
    try:
        if runtime_named(name) != DEFAULT_KEY:
            return 0
        why = f"iOS {BUILDS[DEFAULT_KEY]['version']} is the one that every install has, and only another one is set up beside it."
    except Told as e:
        why = ' '.join(e.args[:2])
    print(f"install.sh: {why} Nothing was changed.\n  Next:  {Step('setup', '--list').said()['next']}", file=sys.stderr)
    return 2


# What a runtime takes on the disk beside the one that is here. MEASURED 12-23 on ext4 with iOS 27.2: 20.64 GB for files of 17.86 GB (many
# are small and each fills whole blocks), then up to 2.1 GB for the prepared view that its first start makes.
ON_DISK, FIRST_START_BYTES = 1.16, 2.1e9


def room_beside(row: dict, cache: Path, keep_gb: float, ui: 'UI', own_copy: bool = False) -> None:
    """Said before the first byte is fetched, and refused when it is not there: the room a runtime needs beside the default one. A download is a
    disk image that lies there until it is unpacked (row dmg_bytes); OWN_COPY: the person brings the files, and they are not on this account."""
    where = next(p for p in (cache, *cache.parents) if p.exists())
    files, image, free = row['runtime_bytes'] * ON_DISK / 1e9, 0.0 if own_copy or row.get('apfs_layout') else (row.get('dmg_bytes') or 0) / 1e9, free_bytes(where) / 1e9
    takes = files + FIRST_START_BYTES / 1e9
    most = max(takes, files + image)
    more = f', {most - takes:.0f} GB more while it is set up' if most - takes >= 0.5 else ''
    if free < most + keep_gb:
        raise Told(f"Not enough free disk space for iOS {called(row)} beside iOS {BUILDS[DEFAULT_KEY]['version']}.",
                   f'It takes about {takes:.0f} GB{more}, and {keep_gb:.0f} GB stay free: {most + keep_gb:.0f} GB in all. There are {free:.0f} GB on the disk '
                   f'that holds {where}. Nothing was changed.', make_room(most + keep_gb, Step('setup', '--runtime', called(row))))
    ui.say(f"iOS {called(row)} takes about {takes:.0f} GB on this disk{more}, beside iOS {BUILDS[DEFAULT_KEY]['version']}, which stays the default. {free:.0f} GB are free.")


def make_room(gb: float, then: Step) -> Step:
    """what lists the things of Frostline's that can go until GB are free, and THEN, the command that had no room"""
    return Step('gc', '--dry-run', '--free-to', f'{gb + 1:.0f}', hint='it lists what Frostline can give back and how; the rest of the disk is yours to free', ways=[then])


def beside_command(home: str, row: dict, a: argparse.Namespace) -> Step:
    """The one command that sets a runtime up beside the default on an installed machine (install.sh --runtime)."""
    if (kits := Path(home).parent.name).endswith('-kits'):   # PREFIX-kits/ID is this kit's own folder: PREFIX is the name that outlives an update
        home = str(Path(home).parent.with_name(kits.removesuffix('-kits')))
    return Step('bash', f'{home}/install/install.sh', '--runtime', called(row),
                *(['--import-from', str(Path(a.import_from).expanduser().resolve())] if a.import_from else []), *(['--force'] if a.force else []),
                *(['--remove'] if getattr(a, 'remove', False) else []), program='sudo')


def once_more(row: dict, a: argparse.Namespace) -> Step:
    """The command that goes on where this one stopped with a runtime beside the default, its setup or its removal: root's on an installed
    machine, also when the setup that root runs there says it (frostline_store.build). `frostline setup` alone would be about the default runtime."""
    from frostline_store import STATE_TARGET
    if (home := os.environ.get('FROSTLINE_HOME')) and str(state_dir()) == STATE_TARGET:
        return beside_command(home, row, a)
    return Step('setup', '--runtime', called(row), *(['--import-from', a.import_from] if a.import_from else []), *(['--force'] if a.force else []),
                *(['--remove'] if getattr(a, 'remove', False) else []))


def set_up_command(key: str) -> str:
    """What a person types to set the runtime KEY up on this machine: root's installer where root keeps the iOS files, else `frostline setup`"""
    return once_more(BUILDS.get(key) or {'name': key}, argparse.Namespace(import_from=None, force=False)).said()['next']


def files_of(cache: Path, key: str) -> list[Path]:
    """Everything setup keeps of a runtime beside the default: the sealed one, its records, its launch inputs, and what a cut-off setup left"""
    rt = cache / 'runtimes'
    names = {LAYERS.get(key, key).split('/')[0], key, key + '.tools', key + '.setup.json', key + '.setup-logs', key + '.extract-failed.log', '.staging-' + key, '.removed-' + key}
    return [p for p in (*(rt / n for n in sorted(names)), cache / 'work' / key, state_dir() / 'derived/runtimes' / key) if os.path.lexists(p)]


def phones_on(layer: Path, build: str) -> list[int]:
    """The processes that have iOS of LAYER mapped: every process of a phone has its library cache, or its loader where it brings no cache"""
    own = RD.own_caches().get(build)
    root = layer / 'RuntimeRoot'
    files = [*(root / own['directory']).glob(own['stem'] + '*')] if own else [root / 'usr/lib/dyld_sim']
    want = {(str(p.stat().st_ino), p.name) for p in files if p.is_file()}
    found = []
    for pid in filter(str.isdigit, os.listdir('/proc')):
        with contextlib.suppress(OSError):   # it ended, or it is not ours to read
            lines = Path('/proc', pid, 'maps').read_text(errors='replace').splitlines()
            if any(len(m := line.split(None, 5)) == 6 and (m[4], posixpath.basename(m[5])) in want for line in lines):
                found.append(int(pid))
    return found


def whose(pids: list[int]) -> str:
    """the accounts that the processes PIDS belong to, by name"""
    names = set()
    for pid in pids:
        with contextlib.suppress(OSError):   # it ended meanwhile
            uid = os.stat(f'/proc/{pid}').st_uid
            try:
                names.add(pwd.getpwuid(uid).pw_name)
            except KeyError:
                names.add(f'uid {uid}')
    return ', '.join(sorted(names)) or 'an account'


def remove_command(row: dict) -> Step:
    """beside_command's or setup's own, with --remove"""
    return once_more(row, argparse.Namespace(import_from=None, force=False, remove=True))


def tell_phones_starts() -> None:
    """machine.json was replaced. On an installed machine every account's running namespace still holds the file before it, and until it gets the
    new one no phone of that account starts, on any iOS. So root's setup hands it on at once, not when the whole command is through: a
    removal still has minutes of files before it, and a setup its checks. An account's own state folder has no such namespace."""
    if os.environ.get('FROSTLINE_LIVE_NAMESPACES') == 'refresh':   # frostline_store.build_env
        import frostline_store
        frostline_store.refresh_live_namespaces()


def forget(key: str) -> None:
    """KEY leaves machine.json. A file that is not there or cannot be read names nothing; one that cannot be written is an error, as the runtime
    would be told gone while its name stayed. The caller holds the derive's lock (derive_lock)."""
    machine = state_dir() / 'machine.json'
    try:
        m = json.loads(machine.read_text())
        named = (m.get('runtimes') or {}).pop(key, None) is not None
    except (OSError, ValueError):
        return
    if named:
        atomic_write(machine, json.dumps(m if m['runtimes'] else {k: v for k, v in m.items() if k != 'runtimes'}, indent=1, sort_keys=True) + '\n')
        machine.chmod(0o644)
        tell_phones_starts()


def machine_names(key: str) -> bool:
    """whether machine.json names KEY"""
    try:
        return key in (json.loads((state_dir() / 'machine.json').read_text()).get('runtimes') or {})
    except (OSError, ValueError):
        return False


@contextlib.contextmanager
def derive_lock() -> Generator[None]:
    """frostline_derive's lock, under which it reads machine.json and writes it: a derive that runs is waited for, and one that comes finds what we left"""
    folder = state_dir() / 'derived'
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / '.derive.lock', 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def remove_beside(cache: Path, key: str, row: dict, ui: 'UI') -> dict[str, Any]:
    """`setup --runtime VERSION --remove`: that iOS leaves the machine. Nothing starts on it from the moment its name is out of machine.json; its
    folder is renamed before a file of it goes, so no start finds half of one. Apps and their saved data are not part of it."""
    if not files_of(cache, key) and not machine_names(key):
        return {'key': key, 'removed': False, 'gb': 0.0}
    with cache_lock(cache), derive_lock():
        if pids := phones_on(layer_dir(cache, key), row['build']):
            raise InUse(f"iOS {called(row)} is in use: a device of {whose(pids)} runs it.", 'Nothing was removed.',
                        Step('device', 'list', hint=f"typed by that account, it names the devices on iOS {called(row)}. Once they are down, remove it again"))
        try:
            forget(key)
        except OSError as e:
            raise Told(f"iOS {called(row)} is still here, nothing was removed.", f"{state_dir() / 'machine.json'} names it and could not be written ({e.strerror or e}).",
                       Step(*remove_command(row).commands[0][1:], program=remove_command(row).commands[0][0],
                            hint='once that file can be written: on a full disk, delete something small of yours first')) from None
        free = free_bytes(cache)
        with ui.stage(f"Remove iOS {called(row)}", expect=60) as stg:
            top, aside = cache / 'runtimes' / LAYERS.get(key, key).split('/')[0], cache / 'runtimes' / ('.removed-' + key)
            force_rmtree(aside)   # of one that was cut off
            if top.exists():
                os.rename(top, aside)
            for p in files_of(cache, key):
                if p.is_dir() and not p.is_symlink():
                    force_rmtree(p)
                else:
                    p.unlink()
            sweep_unverified(cache / 'runtimes')
            gb = round(max(0, free_bytes(cache) - free) / 1e9, 1)
            stg.ok(f'{gb:.0f} GB more are free')
    return {'key': key, 'removed': True, 'gb': gb}


def roots_work(row: dict, a: argparse.Namespace) -> Told:
    return Told(f"iOS {called(row)} is not set up on this machine for this kit yet.",
                'Every account here reads one shared store, and only root writes it. Phones that are up stay up meanwhile.',
                beside_command(os.environ['FROSTLINE_HOME'], row, a))


def data_only(key: str) -> bool:
    """A partial runtime is installed as data only: no derive, no prewarm, the launch generation stays as it is (#1255
    review R4). An opt-in runtime is derived on request, beside the default (machine.json runtimes)."""
    return STATUS[key] == 'partial'


# what setup says of such a runtime before it downloads anything, in --list and at the end
DATA_ONLY = 'laid down as data, this kit cannot start it yet'
# and of an opt-in runtime: apps run on it, and it is not as complete as the default one (docs/compatibility.md has the list)
EARLY = 'early, some things do not work on it yet'
# the last lines of a setup that worked: an app every machine has, and how one's own goes
def phone_for(row: Mapping[str, Any]) -> str:
    """The device type that a start on the runtime of ROW has to name, because Apple made that iOS for one phone alone; '' when the default one runs"""
    import frostline_devices
    ids = [p['id'] for p in frostline_devices.load_profiles() if (p.get('identity') or {}).get('model_identifier') in (row.get('phones') or ())]
    return min(ids, key=lambda i: (len(i), i), default='')


def first_app(row: Mapping[str, Any] | None = None) -> list[str]:
    """the last lines of a setup: the first phone, on the runtime of ROW when that is not the default one"""
    phone = phone_for(row) if row else ''
    step = Step('up', 'settings', *(('--device-type', phone) if phone else ()), *(('--runtime', called(row)) if row else ()), hint='for your own simulator build, give the path of its .app in place of settings')
    said = step.said()
    return [*([f'  iOS {called(row)} is {EARLY}. iOS {BUILDS[DEFAULT_KEY]["version"]} stays the default.'] if row else []),
            f"  Next:  {said['next']}", f"  Hint:  {said['hint']}"]


def has_manifest(row: dict) -> bool:
    """This kit carries the pinned full manifest (Apple's file hashes); a public kit's download is checked by the fingerprint."""
    return bool(row.get('manifest')) and (SETUP_DATA / row['manifest']).is_file()


def needs_manifest(row: dict, what: str) -> None:
    """The state and image routes rebuild the sealed layer from the download kit's pinned manifest (its mtimes and modes)."""
    if not row['download']:
        raise SetupError('%s works only with the download kit (it rebuilds the runtime from the pinned manifest); %s' % (what, IMPORT_ONLY))
    if not has_manifest(row):
        raise SetupError(f'{what} rebuilds the runtime from its pinned manifest, which this kit does not carry: run frostline setup')


def available(row: dict) -> bool:
    """This kit can check the runtime: by its pinned fingerprint (an import; a download with no manifest), or its manifest."""
    return bool(row.get('inventory_sha256')) or has_manifest(row)


def route_line(got: str, unpack: str, report: dict) -> str:
    """The one line setup prints on which route ran (provenance 'route')."""
    fp = report.get('check') == 'fingerprint'
    return f"{got}, {unpack}, " + (f"verified by fingerprint {report['inventory_sha256'][:12]}" if fp else 'every file checked against the pinned manifest')


def require_available(row: dict) -> None:
    """Refuse, before any download or extraction, a runtime this kit cannot check (#1255 R4)."""
    if not available(row):
        raise SetupError(f"iOS {called(row)} ({row['build']}) is not available in this kit: it pins nothing to check it against")


def list_rows() -> dict:
    """`setup --list` rows with the descriptor status and whether this kit can set them up."""
    return {k: dict({x: v.get(x) for x in ('platform', 'version', *(['name'] if 'name' in v else []), 'build', 'arch', 'archive_bytes', 'runtime_bytes')},
                    status=STATUS[k], available=available(v),
                    source='download' if v['download'] else 'import only', **({'note': DATA_ONLY} if data_only(k) else {}))
            for k, v in BUILDS.items()}


def build_for(build, arch):
    for key, row in BUILDS.items():
        if row['build'] == build and row['arch'] == arch:
            return key, row
    raise SetupError('build %s/%s is not pinned (frostline setup --list)' % (build, arch))


_T0 = time.monotonic() if 'time' in globals() else None


def _progress(name):   # canon4.10 (fresh-VM K9): one stderr line per stage, so a 15 min setup is never silent
    import time as _t
    global _T0
    _T0 = _T0 or _t.monotonic()
    print('frostline setup: stage %s (+%.0f s)' % (name, _t.monotonic() - _T0), file=sys.stderr, flush=True)


def cache_root(arg):
    if arg:
        return Path(arg).expanduser().resolve()
    if os.environ.get('FROSTLINE_CACHE'):
        return Path(os.environ['FROSTLINE_CACHE']).expanduser().resolve()
    if os.environ.get('FROSTLINE_HOME'):   # canon4.10: an installed box keeps the runtime with its state (one location)
        return (Path(os.environ.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline')) / 'cache').resolve()
    base = os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache')
    return (Path(base) / 'frostline').resolve()   # a link at frostline itself is followed here, so cache_safe sees the real folder


def sha_file(path, bufsize=1 << 22):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while b := f.read(bufsize):
            h.update(b)
    return h.hexdigest()


def sanitize(obj):
    """Drop every key-bearing field (recursively) before anything is stored or printed."""
    if isinstance(obj, dict):
        return {k: sanitize(v) for k, v in obj.items() if 'Key' not in k}
    if isinstance(obj, list):
        return [sanitize(v) for v in obj]
    return obj


def atomic_write(path, data):
    path = Path(path)
    tmp = path.with_name('.%s.%d.tmp' % (path.name, os.getpid()))
    tmp.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.replace(tmp, path)


def free_bytes(path):
    s = os.statvfs(path)
    return s.f_bavail * s.f_frsize


class DiskSampler:
    """Samples used bytes of the cache filesystem every second (peak delta vs start) + our own intermediates."""

    def __init__(self, path):
        self.path = str(path)
        s = os.statvfs(self.path)
        self.start_used = (s.f_blocks - s.f_bfree) * s.f_frsize
        self.peak_used = self.start_used
        self.min_free = free_bytes(self.path)
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self):
        while not self._stop.wait(1.0):
            s = os.statvfs(self.path)
            self.peak_used = max(self.peak_used, (s.f_blocks - s.f_bfree) * s.f_frsize)
            self.min_free = min(self.min_free, s.f_bavail * s.f_frsize)

    def stop(self):
        self._stop.set()
        self._t.join()
        return {'peak_used_delta_bytes': self.peak_used - self.start_used, 'min_free_bytes': self.min_free}


# ---------------------------------------------------------------------------------------------------------- tools

def load_tools_table():
    return json.loads((SETUP_DATA / 'tools.json').read_text())


def machine():
    m = os.uname().machine
    return {'aarch64': 'linux-arm64', 'arm64': 'linux-arm64', 'x86_64': 'linux-amd64'}.get(m, 'linux-' + m)


def fetch(url, dest, sha256, timeout=120):
    dest = Path(dest)
    tmp = dest.with_name(dest.name + '.part')
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, 'wb') as f:
        shutil.copyfileobj(r, f, 1 << 20)
    got = sha_file(tmp)
    if got != sha256:
        tmp.unlink()
        raise SetupError('%s: sha256 %s, pinned %s' % (url, got, sha256))
    os.replace(tmp, dest)


def pinned_tool(name, spec, cache, tools_dir=None, fetch_missing=True):
    plat = machine()
    row = spec.get(plat)
    if row is None:
        raise SetupError('no pinned %s build for %s' % (name, plat))
    binary = row['binary']
    version = spec['version']
    if name == 'ipsw':
        dest = cache / 'tools' / 'ipsw' / ('%s-%s' % (version, plat))
    else:
        dest = cache / 'tools' / ('%s-%s-%s' % (name, version, plat))
    candidates = []
    if tools_dir:
        candidates.append(Path(tools_dir) / name / binary)
    candidates += [SETUP_DATA / 'vendor' / name / binary, dest / binary]

    try:
        for path in candidates:
            if path.is_file() and os.access(path, os.X_OK) and sha_file(path) == row['binary_sha256']:
                return path
        if not fetch_missing:
            raise SetupError('no local executable matches the pin')
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        log('fetching %s %s (%s)' % (name, version, row['url']))
        # A private directory on the destination filesystem keeps concurrent or failed
        # downloads from sharing temporary names. Only the verified executable is published.
        with tempfile.TemporaryDirectory(prefix='.fetch-', dir=dest) as scratch:
            arc = Path(scratch) / row['archive_name']
            tmp = Path(scratch) / binary
            fetch(row['url'], arc, row['archive_sha256'])
            with tarfile.open(arc) as t:
                member = t.getmember(row['archive_member'])
                if not member.isfile():
                    raise SetupError('%s archive member is not a regular file' % binary)
                with t.extractfile(member) as src, tmp.open('xb') as f:
                    shutil.copyfileobj(src, f)
            if sha_file(tmp) != row['binary_sha256']:
                raise SetupError('%s binary sha256 differs from pin' % name)
            tmp.chmod(0o755)
            os.replace(tmp, dest / binary)
    except (SetupError, OSError, http.client.HTTPException, tarfile.TarError, KeyError, EOFError) as e:
        raise SetupError('could not prepare pinned setup tool %s %s (%s): %s. '
                         'Offline, supply the verified executable at DIR/%s/%s with --tools-dir DIR.'
                         % (name, version, plat, e, name, binary)) from e
    return dest / binary


def tools(cache, tools_dir=None, fetch_missing=True):
    """The pinned tools every route uses (7-Zip). The download route adds its own (frostline_fetch.download_tools)."""
    table = load_tools_table()['tools']
    return {name: pinned_tool(name, spec, cache, tools_dir, fetch_missing) for name, spec in table.items()
            if name not in ('apple_root_ca', 'ipsw')}


def installer_command() -> str | None:
    """root's installer, where the account's state is the read-only shared store (a copy of its own nothing reads); else None"""
    from frostline_store import STATE_TARGET
    home = os.environ.get('FROSTLINE_HOME')
    if not home or os.geteuid() == 0 or str(state_dir()) != STATE_TARGET:
        return None
    return shlex.join(['sudo', 'bash', f'{home}/install/install.sh', '--yes'])


IMPORT_ONLY = ('this kit takes the iOS runtime only from your own copy: frostline setup --import-from PATH '
               '(the runtime .dmg, Xcode\'s exported folder, a .simruntime or a RuntimeRoot; docs/install.md "Bring your own runtime")')


def _fetch(row: dict) -> ModuleType:
    """The download route's module. The import-only kit has neither the module nor a runtime row that names a download."""
    if not row.get('download'):
        raise SetupError(IMPORT_ONLY)
    sys.modules.setdefault('frostline_setup', sys.modules[__name__])   # run as a script: the route shares this module
    import frostline_fetch
    return frostline_fetch


# ------------------------------------------------------------------------------------------------------- decrypt

def written(pid: int) -> int:
    """Bytes the process and its descendants passed to write() so far (/proc/<pid>/io wchar); 0 for what cannot be read."""
    total, todo = 0, [pid]
    while todo:
        q = todo.pop()
        with contextlib.suppress(OSError, ValueError):
            total += next(int(x.split()[1]) for x in Path(f'/proc/{q}/io').read_text().splitlines() if x.startswith('wchar:'))
            for t in os.listdir(f'/proc/{q}/task'):
                todo += [int(c) for c in Path(f'/proc/{q}/task/{t}/children').read_text().split()]
    return total


def watch(p: subprocess.Popen, limit: tuple[float, int] | None) -> str | None:
    """Wait for p; with LIMIT (seconds, bytes written) kill it once it runs longer or writes more. Returns why it was killed."""
    if limit is None:
        p.wait()
        return None
    deadline = time.monotonic() + limit[0]
    while True:
        try:
            p.wait(timeout=1)
            return None
        except subprocess.TimeoutExpired:
            pass
        if time.monotonic() > deadline:
            why = f'ran longer than {limit[0]:.0f} s'
        elif (n := written(p.pid)) > limit[1]:
            why = f'wrote {n:,} bytes, more than the {limit[1]:,} its runtime allows'
        else:
            continue
        p.kill()
        p.wait()
        return why


def run_capped(argv, logpath, env, cap=1 << 20, secret=None, pass_fds: tuple[int, ...] = (), limit: tuple[float, int] | None = None):
    """Run argv with stdout+stderr to a capped log. If the secret appears in the output it is redacted (and
    reported as such); it is never in argv or env. LIMIT (seconds, bytes written) kills the run past either (watch)."""
    t0 = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    with tempfile.TemporaryFile() as out:
        p = subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, env=env, stdin=subprocess.DEVNULL, pass_fds=pass_fds,
                             start_new_session=True)   # no controlling terminal: never the admin's (SEC-3154 G1)
        try:
            stopped = watch(p, limit)
        except BaseException:
            p.kill()
            p.wait()
            raise
        out.seek(0)
        data = out.read(cap + 1)
    redacted = False
    if secret and secret.encode() in data:
        data = data.replace(secret.encode(), b'[REDACTED]')
        redacted = True
    if len(data) > cap:
        data = data[:cap] + b'\n[log capped]\n'
    Path(logpath).write_bytes(data)
    after = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return p.returncode, {'seconds': time.monotonic() - t0, 'exit': p.returncode,
                          'child_maxrss_kb': max(after, before), 'secret_redacted_from_log': redacted,
                          **({'stopped': stopped} if stopped else {})}


# ------------------------------------------------------------------------------------------------------ extract

# the installer's nologin account: nothing but 7-Zip on a .dmg the caller named ever runs as it
EXTRACT_ACCOUNT = 'frostline-extract'
EXTRACT_ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}   # the env of a program over anyone's bytes, never root's own
# how deep the extractor's tree may go: Apple's runtime is under 30
EXTRACT_DEPTH = 128


def extractor_account() -> pwd.struct_passwd:
    try:
        pw = pwd.getpwnam(EXTRACT_ACCOUNT)
    except KeyError:
        raise SetupError(f'no account {EXTRACT_ACCOUNT} to unpack a .dmg as: run the installer of this kit, which creates it') from None
    if pw.pw_uid == 0 or pw.pw_gid == 0 or not pw.pw_shell.endswith(('/nologin', '/false')):
        raise SetupError(f'the account {EXTRACT_ACCOUNT} must be a system account that cannot log in: remove it and run the installer again')
    try:
        group = grp.getgrgid(pw.pw_gid)
    except KeyError:
        group = None
    if (pw.pw_uid >= 1000 or group is None or group.gr_name != EXTRACT_ACCOUNT or set(group.gr_mem) - {EXTRACT_ACCOUNT}
            or set(os.getgrouplist(EXTRACT_ACCOUNT, pw.pw_gid)) != {pw.pw_gid}):
        raise SetupError(f'the account {EXTRACT_ACCOUNT} must be a system account in a group of its own and no other: '
                         'remove it and run the installer again')
    return pw


def as_extractor(pw: pwd.struct_passwd, argv: list[str]) -> list[str]:
    """ARGV over bytes anyone could have written, in root's setup: as EXTRACT_ACCOUNT, no group or capability, own PID and net ns."""
    return ['/usr/bin/unshare', '--pid', '--net', '--fork', '--kill-child', '--', '/usr/bin/setpriv', f'--reuid={pw.pw_uid}',
            f'--regid={pw.pw_gid}', '--clear-groups', '--inh-caps=-all', '--no-new-privs', '--', *argv]


def plain_name(rel: str) -> bool:
    """True for a relative name whose parts are all real names: no leading /, no empty, . or .. part (they would not be
    compared the same way by the path functions and by the file system)."""
    return not rel.startswith('/') and all(part not in ('', '.', '..') for part in rel.split('/'))


def check_dmg_size(dmg: Path, row: dict) -> None:
    """A .dmg the caller names must be the size the kit pins, before any program reads it (a row without a size: no check)."""
    pinned = row.get('dmg_bytes')
    if pinned is not None and dmg.stat().st_size != pinned:
        raise SetupError(f'DMG size {dmg.stat().st_size:d} differs from pinned {pinned:d}')


def inside(base: Path | str, rel: str) -> Path:
    """BASE/REL, refused when a link on the way leads anywhere else: the names below BASE came out of an archive."""
    if rel and not plain_name(rel):
        raise SetupError(f'{rel} is not a plain name below {base}')
    path = Path(base) / rel
    if os.path.realpath(path) != os.path.normpath(os.path.join(os.path.realpath(base), rel)):
        raise SetupError(f'{rel or "."} leads through a link out of its place in {base}')
    return path


def copy_bytes(src: int, dst: int) -> None:
    try:
        while os.copy_file_range(src, dst, 1 << 30):
            pass
    except OSError as error:
        if error.errno not in (errno.EXDEV, errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            raise
        while block := os.read(src, 1 << 22):   # both offsets are where the kernel's copy stopped
            view = memoryview(block)
            while view:
                view = view[os.write(dst, view):]


def take_tree(source: Path, out: Path, uid: int) -> dict[str, float]:
    """What the extractor (UID, which has exited) left at SOURCE, as new files of the caller's at OUT. None of the extractor's own
    inodes is kept: a descriptor or a socket may have carried one to another account, which could write it after any chown. Every
    entry must be the extractor's own folder, link or singly-linked file; each source file goes as soon as it is copied, so the
    disk holds the tree about once. The caller chooses every mode: folders are 0755, and a file is 0755 when any of its execute
    bits is set and 0644 otherwise. Nothing else of the extractor's mode is kept, so no copy is writable by another account or
    set-id; the seal then takes the final modes from the pinned manifest."""
    started = time.monotonic()
    done = {'files': 0, 'bytes': 0}
    folder = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def refuse(rel: str, what: str) -> None:
        raise SetupError(f'the extractor left {what}: {rel or "its output folder"}')

    def owned(rel: str, s: os.stat_result) -> os.stat_result:
        if s.st_uid != uid:
            refuse(rel, f'something of uid {s.st_uid}')
        return s

    def times(s: os.stat_result) -> tuple[int, int]:
        return s.st_atime_ns, s.st_mtime_ns

    def file(src: int, dst: int, name: str, rel: str) -> None:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src)
        try:
            s = owned(rel, os.fstat(fd))
            if not stat.S_ISREG(s.st_mode):
                refuse(rel, 'something that is no file')
            if s.st_nlink > 1:
                refuse(rel, 'a file with another hard link')
            new = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dst)
            try:
                copy_bytes(fd, new)
                os.fchmod(new, 0o755 if s.st_mode & 0o111 else 0o644)
                os.utime(new, ns=times(s))
            finally:
                os.close(new)
            done['files'] += 1
            done['bytes'] += s.st_size
        finally:
            os.close(fd)

    def tree(src: int, dst: int, rel: str, depth: int) -> None:
        s = owned(rel, os.fstat(src))
        for name in os.listdir(src):
            at = posixpath.join(rel, name)
            entry = owned(at, os.stat(name, dir_fd=src, follow_symlinks=False))
            if stat.S_ISDIR(entry.st_mode):
                if depth >= EXTRACT_DEPTH:
                    refuse(at, 'folders nested too deeply')
                os.mkdir(name, 0o700, dir_fd=dst)
                below = os.open(name, folder, dir_fd=src)
                try:
                    new = os.open(name, folder, dir_fd=dst)
                    try:
                        tree(below, new, at, depth + 1)
                    finally:
                        os.close(new)
                finally:
                    os.close(below)
                with contextlib.suppress(OSError):
                    os.rmdir(name, dir_fd=src)
                continue
            if stat.S_ISLNK(entry.st_mode):
                os.symlink(os.readlink(name, dir_fd=src), name, dir_fd=dst)
                os.utime(name, ns=times(entry), dir_fd=dst, follow_symlinks=False)
            elif stat.S_ISREG(entry.st_mode):
                file(src, dst, name, at)
            else:
                refuse(at, 'a special file')
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=src)
        os.fchmod(dst, 0o755)
        os.utime(dst, ns=times(s))

    out.mkdir(exist_ok=True)
    src = os.open(source, folder)
    try:
        dst = os.open(out, folder)
        try:
            tree(src, dst, '', 0)
        finally:
            os.close(dst)
    finally:
        os.close(src)
    return {**done, 'seconds': time.monotonic() - started}


def extract_limit(row: dict) -> tuple[float, int]:
    """7-Zip's bounds on a runtime's extract (seconds, bytes written), from its pinned size with wide headroom: a hostile image
    is otherwise bounded only by the disk (MEASURED by the #2829 read: a 313 KB .7z wrote a 2 GiB file). MEASURED 286 s for the
    16.9 GB runtime; these allow about 80 min and 26 GB for it."""
    return 600 + row['runtime_bytes'] / 4e6, int(row['runtime_bytes'] * 1.5) + (1 << 30)


def seven_zip(sevenz: Path | str, dmg: Path | str, out: Path | str, patterns: list[str], logpath: Path | str,
              apart: Path | None = None, limit: tuple[float, int] | None = None) -> tuple[int, dict[str, object]]:
    """7-Zip's `x` of the patterns from the .dmg into out (absent or empty). APART is for a .dmg the caller names
    (--import-from, --runtime-tools-dmg): those bytes are anyone's, so root never parses them, and trusts nothing the program
    that did leaves behind. 7-Zip runs as the account EXTRACT_ACCOUNT with no group or capability, in PID and network namespaces
    of its own, into a folder below APART that only that account has; the program and the .dmg are descriptors root opened. What
    it wrote is copied into files of root's own after it has exited (take_tree)."""
    def argv(exe: Path | str, src: Path | str, dst: Path | str) -> list[str]:
        return [str(exe), 'x', str(src), '-o' + str(dst), '-y', '-bso0', '-bsp0', '-bse1', *patterns]
    env = EXTRACT_ENV
    if apart is None or os.geteuid() != 0:
        return run_capped(argv(sevenz, dmg, out), logpath, env, limit=limit)
    pw = extractor_account()
    fds, box = [], None
    try:
        fds = [os.open(sevenz, os.O_RDONLY), os.open(dmg, os.O_RDONLY)]
        if not os.fstat(fds[1]).st_mode & stat.S_IROTH:
            raise SetupError(f'{dmg} is unpacked without root and must be readable by every account: chmod a+r it')
        box = Path(tempfile.mkdtemp(prefix='.extract-', dir=str(apart)))
        os.symlink(f'/proc/self/fd/{fds[1]}', box / 'in.dmg')   # 7-Zip knows a .dmg by its name
        os.chown(box, pw.pw_uid, pw.pw_gid)
        code, meta = run_capped(as_extractor(pw, argv(f'/proc/self/fd/{fds[0]}', box / 'in.dmg', box / 'out')), logpath, env,
                                pass_fds=tuple(fds), limit=limit)
        meta['extractor_uid'] = pw.pw_uid
        if code in (0, 2):   # 2: finished, with links it refused; any other end publishes nothing
            try:
                made = os.lstat(box / 'out')
            except FileNotFoundError:
                made = None
            if made is not None:
                if not stat.S_ISDIR(made.st_mode):
                    raise SetupError('the extractor left something other than a folder as its output')
                meta['copy'] = take_tree(box / 'out', Path(out), pw.pw_uid)
                fix_7z_absolute_links(out, box / 'out', str(out) + '/')   # as if 7-Zip had written into out itself
        return code, meta
    finally:
        for fd in fds:
            os.close(fd)
        if box:
            # The box was the extractor's, and a descriptor to it may be another account's by now: take it back, then remove it
            # without a chmod by path (shutil.rmtree walks by descriptor and follows no link).
            os.chown(box, 0, 0)
            os.chmod(box, 0o700)
            shutil.rmtree(box)


def extract_root(sevenz, dmg, volume_dir, prefix, logpath, apart: Path | None = None, limit: tuple[float, int] | None = None):
    """The runtime root from the .dmg, at volume_dir/prefix, 7-Zip bounded by LIMIT (extract_limit). A failure leaves no
    volume_dir."""
    if Path(volume_dir).exists():
        force_rmtree(volume_dir)
    Path(volume_dir).mkdir(parents=True)
    try:
        code, meta = seven_zip(sevenz, dmg, volume_dir, [prefix + '/*'], logpath, apart, limit)
        if meta.get('stopped'):
            raise SetupError(f"7-Zip was stopped: it {meta['stopped']} (log {logpath})")
        refused = []
        other = []
        for line in Path(logpath).read_bytes().decode(errors='replace').split('\n'):   # 7-Zip ends a line with \n only
            if not line.strip():
                continue
            m = 'ERROR: Dangerous symbolic link path was ignored : '
            if line.startswith(m):
                path, _, target = line[len(m):].partition(' : ')
                refused.append((path, target))
            elif line.startswith(('ERROR', 'Error', 'Can not', 'Sub items Errors', 'Archives with Errors', 'Errors:')):
                if not line.startswith(('Sub items Errors', 'Archives with Errors', 'Errors:')):
                    other.append(line)
        if code not in (0, 2) or other or (code == 2 and not refused):
            raise SetupError('7-Zip extraction failed (exit %d; %d unexpected errors; log %s)' % (code, len(other), logpath))
        meta['refused_symlinks'] = len(refused)
        # The links 7-Zip refused as "dangerous" (4 in the default runtime, e.g. System.framework/System; a link chain could lead
        # its own writes out of the box, REVIEW-2198 R2) are made by root in root's own copy, from the text 7-Zip logged, without
        # following any link on the way (inside). The fingerprint then checks every link's text.
        made = 0
        for path, target in refused:
            if not target or not (path == prefix or path.startswith(prefix + '/')) or not plain_name(path):
                continue
            at = inside(volume_dir, posixpath.dirname(path)) / posixpath.basename(path)
            if not os.path.lexists(at):
                os.symlink(target, at)
                made += 1
        meta['refused_symlinks_made'] = made
        root = inside(volume_dir, prefix)
        if not (root / 'System/Library/CoreServices/SystemVersion.plist').is_file():
            raise SetupError('extracted volume has no RuntimeRoot')
    except BaseException:
        force_rmtree(volume_dir)   # a failed or hostile image must not keep the store's disk
        raise
    return root, meta


def force_rmtree(path):
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return
    for parent, dirs, _ in os.walk(path):
        for d in dirs:
            p = os.path.join(parent, d)
            if not os.path.islink(p):
                with contextlib.suppress(OSError):
                    os.chmod(p, 0o700)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)
    shutil.rmtree(path)


# --------------------------------------------------------------------------------------------------- manifest


def fix_7z_absolute_links(root, volume_dir, to: str = '/'):
    """7-Zip (Linux) extracts an absolute symlink '/X' as '<output dir>/X'. Strip that prefix so the link text is
    Apple's again (MEASURED 23F77: 178 of 317 links). Only links whose text starts with the output dir are touched."""
    pre = str(Path(volume_dir).resolve()) + '/'
    pre2 = str(volume_dir) + '/'
    fixed = 0
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            p = os.path.join(parent, name)
            if os.path.islink(p):
                t = os.readlink(p)
                for x in (pre, pre2):
                    if t.startswith(x):
                        os.unlink(p)
                        os.symlink(to + t[len(x):], p)
                        fixed += 1
                        break
    return fixed


# ------------------------------------------------------------------------------------------------------- seal

def base_layer_module(path=None):
    candidates = [Path(path)] if path else []
    candidates += [HERE.parents[1] / 'frostline/runtime/ui-runtime-inputs/base_layer.py',
                   HERE.parent / 'setup/base_layer.py']
    for c in candidates:
        if c.is_file():
            spec = importlib.util.spec_from_file_location('frostline_base_layer', c)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            return m, c
    raise SetupError('base_layer.py (lab 2 P77 format) not found')


MACHO_KINDS = ('thin_arm64', 'thin_other', 'fat_with_arm64', 'fat_without_arm64', 'not_macho')
KEY_BINARIES = ('System/Library/Frameworks/Foundation.framework/Foundation',
                'System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore',
                'usr/lib/libSystem.B.dylib', 'usr/lib/dyld_sim')
LOADER = 'usr/lib/dyld_sim'   # a file in every runtime, also in one whose libraries lie only in its own cache


def macho_kind(head: bytes, row: dict) -> str:
    """The Mach-O census class of a file from its first bytes."""
    if len(head) < 8:
        return 'not_macho'
    magic = struct.unpack('<I', head[:4])[0]
    if magic == 0xfeedfacf:
        return 'thin_arm64' if struct.unpack('<I', head[4:8])[0] == row['mach_o_cpu'] else 'thin_other'
    if head[:4] in (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf'):
        n = struct.unpack('>I', head[4:8])[0]
        if 0 < n < 16:
            step = 20 if head[3] == 0xbe else 32
            cpus = [struct.unpack('>I', head[8 + i * step:12 + i * step])[0] for i in range(n)]
            if cpus and all(c == 0x01000017 for c in cpus):
                return 'not_macho'   # lab 3 v190: a fat Metal library (GPU AIR slices only), as frostline_extract
            return 'fat_with_arm64' if row['mach_o_cpu'] in cpus else 'fat_without_arm64'
    return 'not_macho'


def system_version(root) -> tuple[dict, dict]:
    """(SystemVersion name/version/build, magic and cputype of the key binaries) of a RuntimeRoot."""
    p = Path(root) / 'System/Library/CoreServices/SystemVersion.plist'
    sv = plistlib.loads(p.read_bytes()) if p.is_file() and not p.is_symlink() else {}
    key_bins = {}
    for rel in KEY_BINARIES:
        q = Path(root) / rel
        if q.is_file() and not q.is_symlink():
            with open(q, 'rb') as f:
                head = f.read(8)
            key_bins[rel] = {'magic': '%08x' % struct.unpack('<I', head[:4])[0], 'cputype': '%08x' % struct.unpack('<I', head[4:8])[0]} \
                if len(head) == 8 else None
        else:
            key_bins[rel] = None
    return {k: sv.get(k) for k in ('ProductName', 'ProductVersion', 'ProductBuildVersion')}, key_bins


def own_cache_uuid(root: Path, row: dict) -> str | None:
    """The UUID in the header of the library cache that this runtime brings itself (row 'own_cache'), or None: no such row, or no
    arm64 dyld cache at its place."""
    if not row.get('own_cache'):
        return None
    p = Path(root) / row['own_cache']['directory'] / row['own_cache']['stem']
    if not p.is_file() or p.is_symlink():
        return None
    with open(p, 'rb') as f:
        head = f.read(0x68)
    return head[0x58:0x68].hex() if head[:16] == b'dyld_v1   arm64\0' and len(head) == 0x68 else None


def structure_ok(report: dict, row: dict) -> bool:
    """What every route checks without a manifest: only folders, files and links; the descriptor's version and build; arm64
    Mach-O only; the key binaries are arm64 Mach-O. A runtime that brings its own library cache has libraries only there: the
    cache must be the one the descriptor names, and what is a file all the same (the loader always is) must be arm64 too."""
    sv, census, own = report['system_version'], report['mach_o_census'], row.get('own_cache')
    files = {rel: v for rel, v in report['key_binaries'].items() if v or not own or rel == LOADER}
    return (report['other_types'] == 0 and sv.get('ProductBuildVersion') == row['build'] and sv.get('ProductVersion') == row['version']
            and census['thin_other'] == 0 and census['fat_without_arm64'] == 0
            and all(v and v['magic'] == 'feedfacf' and int(v['cputype'], 16) == row['mach_o_cpu'] for v in files.values())
            and (not own or report['own_cache_uuid'] == own['uuid']))


def structure_text(report: dict, row: dict) -> str:
    """What structure_ok looked at, for a refusal."""
    sv = report['system_version']
    text = (f"{sv.get('ProductName')} {sv.get('ProductVersion')} ({sv.get('ProductBuildVersion')}), {report['other_types']} special files, "
            f"Mach-O {json.dumps(report['mach_o_census'])}")
    missing = [rel for rel, v in report['key_binaries'].items() if not v and (not row.get('own_cache') or rel == LOADER)]
    text += f", without {', '.join(missing)}" if missing else ''
    if own := row.get('own_cache'):
        text += f", library cache {report['own_cache_uuid'] or 'none'}, expected {own['uuid']}"
    return text


# what Linux itself may put on a new file (a default ACL of the folder, an SELinux label); 7-Zip and the import copy write none
SYSTEM_XATTRS = ('system.posix_acl_access', 'system.posix_acl_default', 'security.selinux')


def foreign_xattrs(path: str) -> list[str]:
    """The extended attributes of PATH (its own, no link followed) other than SYSTEM_XATTRS."""
    try:
        return sorted(set(os.listxattr(path, follow_symlinks=False)) - set(SYSTEM_XATTRS))
    except OSError as e:
        if e.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
            return []
        raise


def inspect_import(root, row, jobs, module_path=None):
    """An imported runtime, checked with no manifest (the import route of every kit). The structure checks (structure_ok), then
    the runtime's fingerprint: the tree's canonical base-layer inventory (path, kind, exec bit, size, sha256, link text of every
    entry) must have the digest the runtime descriptor pins (pins.base_layer.inventory_sha256). A match means every byte, link and
    path equals the runtime that digest was taken from; a mismatch cannot name the entry that differs, since the kit holds no hash of Apple's files to compare with.
    Every file is read once; the hashes are reused by the seal. Returns (report, {relative path: sha256})."""
    t0 = time.monotonic()
    m, _ = base_layer_module(module_path)
    pin = row.get('inventory_sha256')
    walked, other = {}, 0
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = os.path.join(parent, name)
            s = os.lstat(path)
            if s.st_uid != os.geteuid():   # every entry is the importer's own copy (REVIEW-2198 R1)
                raise SetupError('the import copy holds %s, owned by uid %d, not by this account' % (os.path.relpath(path, root), s.st_uid))
            if odd := foreign_xattrs(path):
                raise SetupError('the runtime copy holds %s with the extended attributes %s, which a runtime does not have: nothing '
                                 'was installed (copy it again without them)' % (os.path.relpath(path, root), ', '.join(odd)))
            if stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode):
                walked[os.path.relpath(path, root)] = s
            else:
                other += 1
    census = dict.fromkeys(MACHO_KINDS, 0)
    shas, lock = {}, threading.Lock()

    def hasher(path):
        h = hashlib.sha256()
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f:
            head = f.read(1 << 20)
            h.update(head)
            while b := f.read(1 << 22):
                h.update(b)
        with lock:
            census[macho_kind(head, row)] += 1
            shas[os.path.relpath(path, root)] = h.hexdigest()
        return h.hexdigest()

    inventory, digest = m.tree_inventory(root, jobs, walked=walked, hasher=hasher)
    sv, key_bins = system_version(root)
    counts = {t: sum(1 for i in inventory if i['t'] == t) for t in ('f', 'd', 'l')}
    report = {
        'seconds': time.monotonic() - t0, 'check': 'fingerprint',
        'entries': len(inventory), 'files': counts['f'], 'directories': counts['d'], 'symlinks': counts['l'],
        'other_types': other, 'bytes': sum(i.get('s', 0) for i in inventory), 'runtime_bytes': row['runtime_bytes'],
        'inventory_sha256': digest, 'inventory_pin': pin, 'files_sha256_checked': len(shas),
        'system_version': sv, 'mach_o_census': census, 'key_binaries': key_bins, 'own_cache_uuid': own_cache_uuid(root, row),
    }
    structure = structure_ok(report, row)
    report['ok'] = bool(pin) and digest == pin and structure
    if not pin:
        report['failure'] = 'this kit pins no fingerprint for the %s runtime: it cannot check an import of it' % row['build']
    elif not structure:
        report['failure'] = f"the imported runtime is not iOS {called(row)} ({row['build']}) arm64: it is {structure_text(report, row)}"
    elif not report['ok']:
        report['failure'] = ('the imported runtime differs from the iOS %s (%s) runtime this kit was tested with (fingerprint %s, '
                             'expected %s; %s entries, %s bytes, expected %s bytes). Copy it again from Apple\'s .dmg or with tar '
                             '(docs/install.md "Bring your own runtime")' % (called(row), row['build'], digest[:12], pin[:12],
                                                                        '{:,}'.format(len(inventory)), '{:,}'.format(report['bytes']),
                                                                        '{:,}'.format(row['runtime_bytes'])))
    return report, shas


def make_readable(root: Path) -> int:
    """Owner read on what 7-Zip wrote with Apple's modes: by path after lstat (no link followed), in a folder only we reach."""
    changed = 0
    for parent, dirs, files in os.walk(root):
        for p, s in ((p, os.lstat(p)) for p in (os.path.join(parent, n) for n in dirs + files)):
            bits = 0o700 if stat.S_ISDIR(s.st_mode) else 0o600 if stat.S_ISREG(s.st_mode) and not s.st_mode & 0o400 else 0
            if s.st_mode & bits != bits:
                os.chmod(p, s.st_mode | bits)
                changed += 1
    return changed


def unpack_by_fingerprint(sevenz: Path, dmg: Path, row: dict, work: 'Work', staging: Path, jobs: int,
                          module_path: str | None = None) -> tuple[dict, dict, dict]:
    """A download with no manifest in the kit: 7-Zip extracts the DMG into a fresh 0700 folder, checked there as an import is
    (inspect_import); only a match moves to staging/RuntimeRoot. The folder is beside staging in runtimes/, which no other account
    can write (layer_root_private): the tree renamed is the tree checked, and the seal reuses its hashes. A killed run's folder is
    removed by the next run (sweep_unverified). Returns (report, {path: sha256} for the seal, meta)."""
    box = Path(tempfile.mkdtemp(prefix='.unverified-', dir=str(staging.parent)))
    try:
        vol, meta = extract_root(sevenz, dmg, box / 'volume', row['volume_runtime_root'], work.dir / 'extract.log',
                                 limit=extract_limit(row))
        meta['absolute_symlinks_unprefixed'] = fix_7z_absolute_links(vol, box / 'volume')
        meta['made_readable'] = make_readable(vol)
        report, shas = inspect_import(vol, row, jobs, module_path)
        if not report['ok']:
            atomic_write(work.dir / 'verification-failed.json', json.dumps(report, indent=1))
            why = (f"fingerprint {report['inventory_sha256'][:12]}, pinned {(report['inventory_pin'] or 'none')[:12]}; "
                   f"it is {json.dumps(report['system_version'])}, {report['entries']:,} entries")
            if report['inventory_sha256'] == report['inventory_pin']:   # then the runtime is right and this kit's idea of it is not
                why = f"its fingerprint is the pinned one, but it is {structure_text(report, row)}"
            raise SetupError(f"the downloaded runtime's fingerprint check failed, nothing was installed: {why}")
        os.rename(vol, staging / 'RuntimeRoot')
    except BaseException:
        force_rmtree(staging)
        raise
    finally:
        force_rmtree(box)
    return report, shas, meta


def sweep_unverified(rt: Path) -> int:
    """Remove the .unverified-* folders of a killed run and the .removed-* of a removal that was cut off (remove_beside) from runtimes/ (the cache
    lock is held, so no run owns one now)."""
    swept = 0
    for p in (*rt.glob('.unverified-*'), *rt.glob('.removed-*')):
        s = os.lstat(p)
        if stat.S_ISDIR(s.st_mode) and s.st_uid in (os.geteuid(), builder_uid()):
            force_rmtree(p)
            swept += 1
    return swept


def layer_manifest_pin(m, build):
    """The full-manifest pin a base_layer.py module holds for a runtime build (older modules: 23F77 only)."""
    pins = getattr(m, 'MANIFESTS', None)
    if pins is not None:
        return pins.get(build, (None, None))[1]
    # a legacy module pins one manifest: it belongs to the build whose row has that manifest (#1255 review R5)
    return m.FULL_MANIFEST if any(r['build'] == build and r['manifest_sha256'] == m.FULL_MANIFEST for r in BUILDS.values()) else None


def seal(staging, row, shas, jobs, module_path=None, manifest=True):
    """Seal staging/{RuntimeRoot} as a base layer: against the pinned manifest (the download route), or with manifest=None
    against the runtime's fingerprint (an import). The file hashes from the check before are reused (same process, same
    untouched tree) so the runtime is read once; anything not in the cache is hashed normally."""
    m, src = base_layer_module(module_path)
    if layer_manifest_pin(m, row['build']) != row['manifest_sha256']:
        raise SetupError('base_layer.py pins a different manifest')
    real_sha = m.sha
    root = Path(staging).resolve() / m.ROOT
    cache = {str(root / rel): d for rel, d in shas.items()}

    def sha(path):
        d = cache.pop(str(path), None)
        return d if d is not None else real_sha(path)

    m.sha = sha
    try:
        digest, record = m.make(staging, SETUP_DATA / row['manifest'] if manifest else None, inventory_pin=row.get('inventory_sha256'),
                                label='frostline setup %s (%s %s %s)' % (VERSION, row['platform'], row['version'], row['build']), jobs=jobs)
    finally:
        m.sha = real_sha
    m.verify(staging, digest)
    return digest, record, str(src), sha_file(src)


# ---------------------------------------------------------------------------------------------------- driver

def sealed(digest: str, record: dict, src: str, src_sha: str) -> dict:
    """The provenance fields of a sealed layer (every route)."""
    keys = ('complete', 'entries', 'files', 'symlinks', 'directories', 'bytes', 'inventory_sha256', 'stat_digest')
    return {'receipt_sha256': digest, 'base_layer_module': src, 'base_layer_module_sha256': src_sha, **{k: record[k] for k in keys}}


class Work:
    def __init__(self, cache, key):
        self.dir = cache / 'work' / key
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.state_path = self.dir / 'state.json'
        self.state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}

    def save(self):
        atomic_write(self.state_path, json.dumps(self.state, indent=1, sort_keys=True))


CACHE_FOLDERS = ('runtimes', 'work', 'tools')   # the folders above the layers, the unpacked download and the fetched tools


def builder_uid() -> int:
    """Whose the runtimes are that this setup built before: this account's. On a one-owner machine root hands what it built in the store to
    the one account (frostline_store.hand_over_store), out of that account's reach, and frostline_store.build_env names it here."""
    named = os.environ.get('FROSTLINE_STORE_OWNER', '')
    return int(named) if os.geteuid() == 0 and named.isdecimal() else os.geteuid()


def cache_safe(cache: Path) -> None:
    """Refuse a cache another account could change (SEC-2829: before this, no route checked it, and a writer of the cache could
    swap runtimes/ on every route). The cache root is this account's real folder (not a link, its own real path), and neither it,
    a folder above it, its runtimes/, work/ and tools/, nor anything directly in those three (each layer's and work folder's top,
    .staging-*, each tool's folder: one lstat each, no tree walk) can be written by an account other than root and this one
    (frostline_update.others_can_write, install.sh's rule: a sticky parent and a user's own group count as no one); the three
    are real folders. A team member's runtimes/ is the store's read-only idmapped mount, which shows as the member's own
    (frostline_nsd.store_view), so the rule is the same; in root's build of a one-owner store they are that account's (builder_uid). A refused cache is not repaired: what another account could write may
    have been changed already, and the receipts it would be checked against are in the same folders."""
    from frostline_update import others_can_write
    uid, s = os.geteuid(), os.lstat(cache)
    why = ''
    if stat.S_ISLNK(s.st_mode) or os.path.realpath(cache) != str(cache):
        why = f'{cache} is a link or below one (its real path is {os.path.realpath(cache)})'
    elif s.st_uid != uid:
        why = f'{cache} belongs to uid {s.st_uid}, not to this account'
    for p in (cache / n for n in CACHE_FOLDERS):
        if why:
            break
        if os.path.islink(p) or (os.path.lexists(p) and not p.is_dir()):
            why = f'{p} is not a folder'
        elif os.path.lexists(p):
            mine = builder_uid()
            why = others_can_write(str(p), mine) or next(filter(None, (others_can_write(str(q), mine) for q in p.iterdir())), '')
    why = why or others_can_write(str(cache), uid)
    if why:
        raise SetupError(f'setup does not trust the cache {cache}: {why}. Another account could have changed what is in it, so it '
                         f'cannot be repaired in place: remove it (rm -rf {shlex.quote(str(cache))}) and run setup again, or pass --cache-dir with '
                         'a new folder that only you can write')


@contextlib.contextmanager
def cache_lock(cache):
    cache.mkdir(parents=True, exist_ok=True)
    cache_safe(cache)
    path = os.environ.get('FROSTLINE_SETUP_LOCK') or str(cache / '.lock')  # root's store build: not in the store (lock_dir)
    f = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600), 'w')
    with f:  # closed when setup ends, and when another holds the lock
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SetupError('another frostline setup holds %s' % path) from None
        yield


def need(path, nbytes, min_free, what):
    free = free_bytes(path)
    if free - nbytes < min_free:
        raise SetupError('%s needs %.1f GB with %.1f GB kept free; %.1f GB free' % (what, nbytes / 1e9, min_free / 1e9, free / 1e9))


def layer_root_private(d):
    """lab 4 L4-0118: the layer directory without group/other write. It is created under the caller's umask, and with
    Ubuntu's default for user-private groups (0002) it was 0775: base-layer custody (verdicts.protected) is then refused on
    every launch, which runs the rotating slice check instead (MEASURED lab 4: 3.9-4.0 s cold, Ice Cubes cold first UI
    13.8-13.9 s vs 11.2-11.4 s with custody). Only this one directory's mode changes; its entries are untouched."""
    try:
        m = os.lstat(d).st_mode
        if stat.S_ISDIR(m) and m & 0o022 and os.lstat(d).st_uid in (os.getuid(), builder_uid()):
            os.chmod(d, stat.S_IMODE(m) & ~0o022)
            return True
    except OSError:
        pass
    return False


def layer_dir(cache: Path, key: str) -> Path:
    """The sealed runtime of a setup key: cache/runtimes/KEY, or deeper when the runtime needs Apple's folder names (layer_path)."""
    return cache / 'runtimes' / LAYERS.get(key, key)


def publish(cache, key, staging, provenance):
    rt = cache / 'runtimes'
    final = layer_dir(cache, key)
    for d in reversed(final.relative_to(rt).parents[:-1]):   # the folders above a layer that lies deeper
        (rt / d).mkdir(mode=0o755, exist_ok=True)
        layer_root_private(rt / d)
    trash = None
    if final.exists():
        trash = rt / ('.old-%s-%d' % (key, os.getpid()))
        os.rename(final, trash)
    os.chmod(staging, 0o755)   # private while it was written and checked
    os.rename(staging, final)
    layer_root_private(final)
    provenance['path'] = str(final)
    atomic_write(rt / (key + '.setup.json'), json.dumps(provenance, indent=1, sort_keys=True) + '\n')
    if trash:
        force_rmtree(trash)
    return final


RUNTIME_TOOLS = ('update_dyld_sim_shared_cache', 'dylib-order.txt', 'dirty-data-segments-order.txt')


def tools_digest(sources: dict) -> str:
    """The runtime tools' one pinned digest (runtime descriptor pins.runtime_tools.sha256): name, size and sha256 of each."""
    return hashlib.sha256(''.join('%s\t%d\t%s\n' % (n, sources[n]['bytes'], sources[n]['sha256']) for n in RUNTIME_TOOLS).encode()).hexdigest()


def retarget_builder(data):
    """lab 4 L4-0066: the runtime ships its shared-cache builder as a macOS (platform 1) arm64 tool linked against the
    versioned macOS Foundation/CoreFoundation paths. Under Darling it runs as a simulator process: a derived copy with
    LC_BUILD_VERSION platform 7 and the simulator framework paths. Load commands only; no instruction byte changes."""
    b = bytearray(data)
    if struct.unpack_from('<I', b)[0] != 0xfeedfacf:
        raise SetupError('cache builder is not a thin 64-bit Mach-O')
    n, off, changes = struct.unpack_from('<I', b, 16)[0], 32, []
    for _ in range(n):
        cmd, size = struct.unpack_from('<II', b, off)
        if cmd == 0x32:   # LC_BUILD_VERSION
            plat, minos, sdk = struct.unpack_from('<III', b, off + 8)
            # canon4.24: minos and sdk too, so `setup --export` can rebuild the pinned original from the derived copy
            changes.append({'offset': off + 8, 'old_platform': plat, 'new_platform': 7, 'old_minos': minos, 'old_sdk': sdk})
            struct.pack_into('<III', b, off + 8, 7, 0x1a0500, 0x1a0500)
        if cmd in (0xc, 0x18, 0x80000018, 0x8000001f, 0x80000023):   # dylib load commands
            so = off + struct.unpack_from('<I', b, off + 8)[0]
            end = b.index(0, so)
            old = bytes(b[so:end])
            new = old.replace(b'/Versions/C/', b'/').replace(b'/Versions/A/', b'/')
            if old != new:
                b[so:end] = new + b'\0' * (len(old) - len(new))
                changes.append({'old': old.decode(), 'new': new.decode()})
        off += size
    if not any('new_platform' in c for c in changes):
        raise SetupError('cache builder has no LC_BUILD_VERSION')
    return bytes(b), changes


def extract_runtime_tools(row, sevenz, dmg, work, apart: Path | None = None):
    out = Path(work) / 'tools-extract'
    if out.exists():
        force_rmtree(out)
    out.mkdir(parents=True)
    prefix = row['volume_runtime_root'].rsplit('/', 1)[0]
    try:
        code, meta = seven_zip(sevenz, dmg, out, [prefix + '/' + n for n in RUNTIME_TOOLS], Path(work) / 'tools-extract.log', apart)
        if code != 0:
            raise SetupError('runtime tools extraction failed (exit %d)' % code)
        return inside(out, prefix), meta
    except BaseException:
        force_rmtree(out)
        raise


OWN_CACHE = 'none needed: this iOS brings its own library cache'   # what the stage "Runtime tools" says of a runtime with an own_cache


def runtime_tools(row, extracted, meta, layer, receipt_sha):
    """lab 4 L4-0066: keep the runtime's shared-cache builder and order files (outside RuntimeRoot, which setup used
    to discard), verified against the runtime tools digest the kit pins, plus the derived simulator builder, next to the layer at
    <layer>.tools with a receipt bound to the runtime receipt. frostline prewarm builds the cache from them; nothing
    is shipped."""
    if not row.get('runtime_tools_sha256'):
        raise SetupError('this kit pins no runtime tools for the %s runtime' % row['build'])
    final = Path(str(layer) + '.tools')
    staging = Path(str(layer) + '.tools.staging-%d' % os.getpid())
    staging.mkdir(mode=0o700)
    files, sources = {}, {}
    try:
        for n in RUNTIME_TOOLS:   # copied first, then checked: what is kept is what was hashed
            src = Path(extracted) / n
            if not stat.S_ISREG(os.lstat(src).st_mode):
                raise SetupError(f'runtime tool {n} is no plain file')
            shutil.copyfile(src, staging / n, follow_symlinks=False)
            if not stat.S_ISREG(os.lstat(staging / n).st_mode):
                raise SetupError(f'runtime tool {n} is no plain file')
            sources[n] = {'sha256': sha_file(staging / n), 'bytes': os.lstat(staging / n).st_size}
        if tools_digest(sources) != row['runtime_tools_sha256']:
            raise SetupError('the runtime tools differ from the ones this kit pins (pins.runtime_tools)')
        builder, changes = retarget_builder((staging / RUNTIME_TOOLS[0]).read_bytes())
        (staging / RUNTIME_TOOLS[0]).unlink()
        (staging / 'update_dyld_sim_shared_cache.sim').write_bytes(builder)
        for n in ('update_dyld_sim_shared_cache.sim',) + RUNTIME_TOOLS[1:]:
            (staging / n).chmod(0o555 if n.endswith('.sim') else 0o444)
            files[n] = {'sha256': sha_file(staging / n), 'bytes': (staging / n).stat().st_size}
        receipt = {'kind': 'frostline-runtime-tools', 'key': row.get('build'), 'runtime_receipt_sha256': receipt_sha,
                   'manifest_sha256': row['manifest_sha256'], 'tools_sha256': row['runtime_tools_sha256'], 'sources': sources,
                   'files': files, 'builder_retarget': changes, 'extract': meta}
        (staging / 'receipt.json').write_text(json.dumps(receipt, indent=1, sort_keys=True) + '\n')
        (staging / 'receipt.json').chmod(0o444)
        if final.exists():
            trash = Path(str(final) + '.old-%d' % os.getpid())
            os.rename(final, trash)
            force_rmtree(trash)
        os.rename(staging, final)
    finally:
        if staging.exists():
            force_rmtree(staging)
    return {'path': str(final), 'files': files}


def discard_unpack(log_to: Path, staging: Path, work: 'Work', error: Exception) -> SetupError:
    """After an unpack that failed: the partial tree goes and the log is kept beside the runtimes. The work folder goes too
    unless it holds a download to resume, which is Apple's pinned bytes. Returns the error to raise."""
    force_rmtree(staging)
    force_rmtree(work.dir / 'volume')
    log_from = work.dir / 'extract.log'
    said = str(error)
    if log_from.is_file():
        os.replace(log_from, log_to)
        said = said.replace(str(log_from), str(log_to))
    if work.state.get('stage') is None:
        force_rmtree(work.dir)
        with contextlib.suppress(OSError):
            work.dir.parent.rmdir()
    return SetupError(said)


def already_set_up(cache, key, row, ui) -> dict:
    """The runtime is set up (every route, every kit): check its pins (receipt, inventory, root) in under a second and keep it.
    The full metadata walk (727k entries, ~60 s cold) is `frostline setup --verify`, and every launch re-checks the layer anyway."""
    rt = cache / 'runtimes'
    with cache_lock(cache):
        prov = json.loads((rt / (key + '.setup.json')).read_text())
        with ui.stage('Check the installed runtime') as st:
            d = layer_dir(cache, key)
            if sha_file(d / 'receipt.json') != prov['receipt_sha256']:
                raise SetupError('the installed runtime\'s receipt changed since setup')
            rec = json.loads((d / 'receipt.json').read_text())
            if sha_file(d / 'inventory.jsonl.xz') != rec.get('inventory_xz_sha256') or not (d / 'RuntimeRoot').is_dir():
                raise SetupError('the installed runtime is incomplete')
            if layer_root_private(d):   # lab 4 L4-0118: a layer set up before this fix
                prov['layer_root_mode_fixed'] = True
            st.ok('iOS %s (%s), receipt %s' % (called(row), row['build'], prov['receipt_sha256'][:12]))
    prov['already'] = True
    return prov


def run_setup(a):
    """The file-based path (canon4.8..4.11): archive, decrypted AA and DMG on disk, ipsw + 7-Zip, separate verify."""
    key, row = select(a)
    cache = cache_root(a.cache_dir)
    min_free = int(a.min_free_gb * 1e9)
    jobs = a.jobs or max(1, min(6, os.cpu_count() or 1))
    rt = cache / 'runtimes'
    with cache_lock(cache):
        rt.mkdir(exist_ok=True)   # after cache_safe: nothing is made in a cache it refuses
        layer_root_private(rt)
        sweep_unverified(rt)   # a killed download's unchecked tree (unpack_by_fingerprint)
        t_start = time.monotonic()
        sampler = DiskSampler(cache)
        work = Work(cache, key)
        st = work.state
        st.setdefault('key', key)
        timings = {}
        prov = {'kind': 'frostline-setup', 'setup_version': VERSION, 'key': key, 'build': row['build'],
                'version': row['version'], 'arch': row['arch'], 'platform': row['platform'],
                'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'host': os.uname().machine}
        staging = rt / ('.staging-' + key)
        try:
            if a.import_from:
                prov['source'] = 'import'
                src = locate_import(Path(a.import_from).expanduser().resolve(), row)
                prov['import_from'] = str(src)
                if staging.exists():
                    force_rmtree(staging)
                staging.mkdir(mode=0o700)   # only root reaches the tree until publish: nothing writes it between verify and seal
                need(cache, row['runtime_bytes'] * 1.1, min_free, 'import copy')
                t = time.monotonic()
                try:
                    if src.suffix == '.dmg':   # the kit's own 7-Zip: an import asks the network for nothing
                        check_dmg_size(src, row)
                        sevenz = pinned_tool('7zip', load_tools_table()['tools']['7zip'], cache, a.tools_dir)
                        vol, meta = extract_root(sevenz, src, work.dir / 'volume', row['volume_runtime_root'], work.dir / 'extract.log', cache,
                                                 extract_limit(row))
                        os.rename(vol, staging / 'RuntimeRoot')
                        force_rmtree(work.dir / 'volume')
                        timings['extract'] = meta
                        try:   # the shared-cache builder, as a download keeps it: without it every launch runs uncached
                            extracted, st['tools_meta'] = extract_runtime_tools(row, sevenz, src, work.dir, cache)
                            st['tools_extracted'] = str(extracted)
                        except (SetupError, OSError) as error:
                            st['tools_error'] = str(error)
                    else:
                        # root's own files: no owner, xattr or file capability of the source survives (REVIEW-2198 R1)
                        p = subprocess.run(['cp', *ROOT_COPY, str(src), str(staging / 'RuntimeRoot')],
                                           stderr=subprocess.PIPE, text=True)
                        if p.returncode:
                            raise SetupError('copy failed: ' + p.stderr[-400:])
                        beside = [src.parent / n for n in RUNTIME_TOOLS if (src.parent / n).is_file()]
                        if len(beside) == len(RUNTIME_TOOLS):   # a .simruntime keeps its shared-cache builder beside RuntimeRoot
                            got = work.dir / 'tools-copy'
                            if got.exists():
                                force_rmtree(got)
                            got.mkdir()
                            p = subprocess.run(['cp', *ROOT_COPY, *map(str, beside), str(got)], stderr=subprocess.PIPE, text=True)
                            if p.returncode:
                                st['tools_error'] = 'runtime tools copy failed: ' + p.stderr[-400:]
                            else:
                                st['tools_extracted'] = str(got)
                except (SetupError, OSError) as error:
                    raise discard_unpack(rt / (key + '.extract-failed.log'), staging, work, error) from error
                timings['import_copy'] = {'seconds': time.monotonic() - t}
            else:
                checked = _fetch(row).download_tree(a, row, key, cache, rt, work, st, prov, timings, staging, jobs, min_free)
            root = staging / 'RuntimeRoot'
            if prov['source'] == 'import':
                if src.suffix == '.dmg':
                    prov['absolute_symlinks_unprefixed'] = fix_7z_absolute_links(root, work.dir / 'volume')
                report, shas = inspect_import(root, row, jobs, a.base_layer_module)
                prov['route'] = route_line(f'imported from {src.name}', 'extracted with 7-Zip' if src.suffix == '.dmg' else 'copied', report)
            else:
                report, shas = checked or _fetch(row).verify_download(root, row, work, prov, jobs, a.base_layer_module)
                prov['route'] = route_line('downloaded', 'extracted with 7-Zip', report)
            timings['verify'] = {'seconds': report['seconds']}
            prov['verification'] = report
            if not report['ok']:
                atomic_write(work.dir / 'verification-failed.json', json.dumps(report, indent=1))
                if prov['source'] == 'import':   # every import copies afresh: nothing in this tree is used again
                    force_rmtree(staging)
                raise SetupError(report['failure'])
            t = time.monotonic()
            digest, record, bl_src, bl_sha = seal(staging, row, shas, jobs, a.base_layer_module, manifest=report.get('check') != 'fingerprint')
            timings['seal'] = {'seconds': time.monotonic() - t}
            prov.update(sealed(digest, record, bl_src, bl_sha))
            prov['disk'] = sampler.stop()
            sampler = None
            prov['timings'] = timings
            prov['total_seconds'] = time.monotonic() - t_start
            prov['finished_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            final = publish(cache, key, staging, prov)
            if st.get('tools_extracted') or st.get('tools_error'):   # lab 4 L4-0066
                try:
                    if st.get('tools_error'):
                        raise SetupError(st['tools_error'])
                    prov['runtime_tools'] = runtime_tools(row, st['tools_extracted'], st.get('tools_meta'), final, digest)
                except (SetupError, OSError) as error:
                    prov['runtime_tools'] = {'error': str(error)}   # setup still succeeds; launches run without a cache
                atomic_write(rt / (key + '.setup.json'), json.dumps(prov, indent=1, sort_keys=True) + '\n')
            logs = rt / (key + '.setup-logs')
            if logs.exists():
                shutil.rmtree(logs)
            logs.mkdir()
            for n in ('decrypt.log', 'extract.log'):
                if (work.dir / n).exists():
                    shutil.copy2(work.dir / n, logs / n)
            if not a.keep_work:
                force_rmtree(work.dir)
                with contextlib.suppress(OSError):
                    (cache / 'work').rmdir()
            log('published %s (receipt %s, %d entries, %.1f s)' % (final, digest[:12], record['entries'], prov['total_seconds']))
            return prov
        finally:
            if sampler is not None:
                sampler.stop()


# ------------------------------------------------------------------------------------------ manifest-based seal helpers
# The download route's stream path (frostline_fetch.run_setup_stream) and the state/image routes seal from the pinned manifest.

def load_manifest_mtimes(row):
    """rel -> (kind, size, sha256, target, exec, mtime_ns) plus the raw rows the inventory needs (one decompression)."""
    path = SETUP_DATA / row['manifest']
    digest = hashlib.sha256()
    rows = {}
    pre = row['manifest_prefix']
    with lzma.open(path, 'rb') as f:
        for line in f:
            digest.update(line)
            try:
                r = json.loads(line)
            except ValueError:
                continue
            p = r.get('path', '')
            if p.startswith(pre):
                kind = {'file': 'f', 'hardlink': 'f', 'dir': 'd', 'symlink': 'l'}.get(r.get('type'), '?')
                rows[p[len(pre):]] = (kind, r.get('size'), r.get('sha256'), r.get('target'), bool(r.get('mode', 0) & 0o111),
                                      r.get('mtime_ns') or 0)
    if digest.hexdigest() != row['manifest_sha256']:
        raise SetupError('vendored manifest differs from its pin')
    return rows


def manifest_later(row: dict) -> Callable[..., dict]:
    """load_manifest_mtimes on a thread (5 s of xz + JSON, overlapped); the call returned waits for it (keep=True: call again)."""
    box: dict = {}
    t = threading.Thread(target=lambda: box.update(m=load_manifest_mtimes(row)), daemon=True)
    t.start()

    def wait(keep: bool = False) -> dict:
        t.join()
        if 'm' not in box:
            raise SetupError('vendored manifest differs from its pin')
        return box['m'] if keep else box.pop('m')
    return wait


def stat_digest_from(stats, manifest):
    """base_layer._stat_digest over the entries' final stats recorded while they were created (same bytes)."""
    h = hashlib.sha256()
    for rel in sorted(stats):
        mode, size, mtime, ino = stats[rel]
        target = manifest[rel][3] if stat.S_ISLNK(mode) else ''
        h.update(('%s\0%o\0%d\0%d\0%d\0%s\n' % (rel, mode, size if not stat.S_ISDIR(mode) else 0, mtime, ino, target)).encode())
    return h.hexdigest()


def seal_fast(staging, row, manifest, module_path=None, stats=None):
    """Seal staging/RuntimeRoot exactly as base_layer.make() would (same inventory bytes, same receipt fields), from
    what the in-flight verification already proved: no re-hash, no chmod pass (entries were created with their final
    modes), one stat walk for the digest. base_layer.verify() (lab 2's own check, unchanged) then accepts or refuses it."""
    m, src = base_layer_module(module_path)
    if layer_manifest_pin(m, row['build']) != row['manifest_sha256']:
        raise SetupError('base_layer.py pins a different manifest')
    staging = Path(staging).resolve()
    root = staging / m.ROOT
    try:
        os.chmod(root, 0o555)
    except OSError as error:   # canon4.26: a read-only image (squashfs, root-owned) is already 0555 and cannot be chmod'ed
        if error.errno not in (errno.EROFS, errno.EPERM) or stat.S_IMODE(root.lstat().st_mode) != 0o555:
            raise
    inventory = []
    counts = {'f': 0, 'd': 0, 'l': 0}
    total = 0
    for rel in sorted(manifest):
        k, size, digest, target, ex, _ = manifest[rel]
        counts[k] += 1
        if k == 'd':
            inventory.append({'p': rel, 't': 'd', 'm': 0o40555})
        elif k == 'l':
            inventory.append({'p': rel, 't': 'l', 'm': 0o120755, 'l': target})
        else:
            inventory.append({'p': rel, 't': 'f', 'm': 0o100555 if ex else 0o100444, 's': size, 'h': digest})
            total += size
    payload = ''.join(json.dumps(item, sort_keys=True, separators=(',', ':')) + '\n' for item in inventory).encode()
    del inventory
    box = {}
    t = threading.Thread(target=lambda: box.update(xz=lzma.compress(payload, preset=1)))   # overlaps the stat walk
    t.start()
    if stats is not None and len(stats) == len(manifest):
        stat_digest = stat_digest_from(stats, manifest)   # no 727k-entry walk; lab 2's verify re-walks independently
    else:
        walked = m._walk(root)
        if len(walked) != len(manifest):
            raise SetupError('sealed tree has %d entries, the manifest %d' % (len(walked), len(manifest)))
        stat_digest = m._stat_digest(root, walked)
    t.join()
    (staging / m.INVENTORY).write_bytes(box['xz'])
    record = {
        'kind': m.KIND, 'version': 1, 'runtime_version': row['version'], 'runtime_build': row['build'],
        'label': 'frostline setup %s (%s %s %s)' % (VERSION, row['platform'], row['version'], row['build']), 'root': m.ROOT,
        'source_full_manifest_sha256': row['manifest_sha256'],
        'manifest_runtime_entries': len(manifest),
        'entries': len(manifest), 'files': counts['f'], 'directories': counts['d'], 'symlinks': counts['l'],
        'bytes': total, 'complete': True,
        'inventory_sha256': hashlib.sha256(payload).hexdigest(),
        'inventory_xz_sha256': hashlib.sha256(box['xz']).hexdigest(),
        'root_mode': root.lstat().st_mode,
        'stat_digest': stat_digest,
        'checks': m.checks_text(row['build']) if hasattr(m, 'checks_text') else
                  'every entry is in the pinned 23F77 manifest with the same type; files match its size and sha256; '
                  'symlinks match its target text; parents present; tree made read-only before the stat digest',
    }
    (staging / 'receipt.json').write_text(json.dumps(record, indent=1, sort_keys=True) + '\n')
    os.chmod(staging / 'receipt.json', 0o444)
    os.chmod(staging / m.INVENTORY, 0o444)
    return sha_file(staging / 'receipt.json'), record, m, str(src), sha_file(src)


class Quiet:
    """Stand-in for the UI when setup runs as a library (lab callers)."""
    json = True
    verbose = quiet = live = False
    log_path = None

    def stage(self, name, total=None, unit=None, expect=None):
        return _NullStage()

    def say(self, *a):
        pass

    detail = intro = say

    def log(self, msg):
        log(msg)


class _NullStage:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def progress(self, *a, **k):
        pass

    note = ok = warn = failed = progress


LAB2_VERIFY = {}


def launch_layer_cache(module_path):
    """canon4.23: (base_layer_cache module, layer cache dir, verdict dir, guest roots) exactly as an installed launch has them
    (stack/runner/launch.py: FC.protected_dir 'layercache' and 'verdicts'; app-runner/run.py: the guest roots under
    ARM_RUNTIME_OUTPUT_ROOT = FROSTLINE_STATE), or a string saying why not. Only for an installed kit whose base_layer.py is
    the one launches load: any other module digest would make a record no launch accepts."""
    if not os.environ.get('FROSTLINE_HOME'):
        return 'not an installed kit'
    launch_module = HERE.parents[1] / 'frostline/runtime/ui-runtime-inputs/base_layer.py'
    if not launch_module.is_file() or Path(module_path).resolve() != launch_module.resolve():
        return 'base_layer.py is not the launch module'
    import re
    sys.path.insert(0, str(HERE))
    import frostline_config as FC
    cfg = FC.resolve(export=False)
    spec = importlib.util.spec_from_file_location('runtime_base_layer_cache', launch_module.with_name('base_layer_cache.py'))
    blc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(blc)
    out = Path(cfg.state)
    guest_roots = [out / 'tmp', out / 'launch', out / 'arm-dnssd'] + \
        [p for p in (out.iterdir() if out.is_dir() else []) if re.fullmatch(r'dn-[0-9a-f]{8}', p.name)]
    return blc, FC.protected_dir(cfg, 'layercache'), FC.protected_dir(cfg, 'verdicts'), guest_roots


def start_lab2_check():
    """canon4.15/4.23: the metadata walk + lab 2's verify in a thread, once; main() joins it at 'Check the sealed runtime'."""
    if not LAB2_VERIFY.get('run') or LAB2_VERIFY.get('thread'):
        return
    chk = LAB2_VERIFY.setdefault('chk', {})

    def _warm():
        t0 = time.monotonic()
        try:
            # canon4.34 (install <= 600 s): one parallel walk in processes first (warm_processes), so the verify's own walks
            # (the custody find and base_layer.verify's stat digest) run on warm inodes; threads only if that is unavailable
            n = warm_processes(LAB2_VERIFY['root'])
            chk['warm_mode'] = 'processes' if n is not None else 'threads'
            chk['n'] = n if n is not None else warm_metadata(LAB2_VERIFY['root'])
        except Exception as e:   # noqa: BLE001 - only a cache warmer
            chk['warm_error'] = repr(e)
        chk['warm_s'] = round(time.monotonic() - t0, 1)

    def _check():
        # canon4.24 goal 4: the metadata walk only warms the kernel's inode cache for the verify and the first launch; the
        # verify no longer waits for it. Both run at once (the verify's own walk shares the warmed inodes), and setup's
        # first launch starts when the verify has recorded custody, while the walk may still be running (MEASURED canon4.23
        # VM d: walk 58.5 s then verify ~18 s, serial). FROSTLINE_SETUP_CHECK=serial: as before (the A/B).
        # canon4.34: serial is the default again. The 4.33 VMs ran the 16-thread walk (59.9 s) beside the verify's cold single-threaded
        # find (51 s): the stage took 74 s from the publish, 23.7 s past the tools + derive it hides behind. The process walk
        # (lab 4 PERF.md: 48 processes 16.8 s cold) then a warm verify is shorter than either. FROSTLINE_SETUP_CHECK=concurrent: 4.33.
        serial = os.environ.get('FROSTLINE_SETUP_CHECK', 'serial') != 'concurrent'
        if serial:
            _warm()
        else:
            LAB2_VERIFY['warm_thread'] = threading.Thread(target=_warm, daemon=True)
            LAB2_VERIFY['warm_thread'].start()
        try:
            LAB2_VERIFY['run']()   # lab 2's base_layer.verify, unchanged: receipt pin, inventory, stat digest
        except Exception as e:   # noqa: BLE001 - reported below
            chk['error'] = repr(e)
        chk['verify_done_s'] = round(time.monotonic() - LAB2_VERIFY['t0'], 1)
    LAB2_VERIFY['t0'] = time.monotonic()
    LAB2_VERIFY['thread'] = threading.Thread(target=_check, daemon=True)
    LAB2_VERIFY['thread'].start()


def lab2_verifier(m, bl_src, final, digest, box2):
    """canon4.24: lab 2's check of a just-published layer (the stream path's closure, shared with --import)."""
    def lab2_verify():
        t = time.monotonic()
        # canon4.23: through the launch's own base-layer cache when it can be (installed kit, the launch's
        # base_layer.py): base_layer_cache.custody_verify runs the unchanged base_layer.verify on its miss and writes
        # the records the first launch would write after its own verify (verify cache, fast-key seal, custody bound
        # to receipt, both module digests, full fingerprint and directory identities). The first launch then takes
        # the custody path instead of walking and verifying the layer again (MEASURED: 18.4 s verify + 2.1 s custody
        # fingerprint in setup's first launch, main lab fresh setup 11-10). Anything but a fresh miss, and any cache
        # error, falls back to the plain base_layer.verify below: setup's own check always runs in full.
        why = None
        try:
            lc = launch_layer_cache(bl_src)
        except Exception as e:   # noqa: BLE001 - recorded; the plain verify below decides
            lc, why = None, 'unavailable: %r' % (e,)
        if isinstance(lc, str):
            lc, why = None, lc
        if lc is not None:
            blc, cache_dir, verdict_dir, guest_roots = lc
            try:
                rec, info = blc.custody_verify(m, bl_src, final, digest, cache_dir, verdict_dir, guest_roots)
                del rec
                box2['cache'] = {k: info.get(k) for k in ('cache', 'custody', 'key', 'fingerprint_s', 'custody_fingerprint_s',
                                                          'sealed', 'seconds')}
                if info.get('cache') == 'miss':   # base_layer.verify ran in full inside custody_verify
                    box2['seconds'] = time.monotonic() - t
                    return
                why = 'cache %s: setup verifies in full' % info.get('cache')
            except Exception as e:   # noqa: BLE001 - a refused layer is refused again below
                why = 'launch cache: %r' % (e,)
        box2.setdefault('cache', {})['skipped'] = why
        try:
            m.verify(final, digest)
            box2['seconds'] = time.monotonic() - t
        except Exception as e:   # noqa: BLE001 - reported below
            box2['error'] = repr(e)
    return lab2_verify


def warm_processes(root, processes=48):
    """canon4.34: lstat (and readlink) every entry under root with the launch's own parallel walker (base_layer_cache.py
    walk_digest: a fork pool of `processes`, in a fresh single-threaded interpreter, so this threaded caller never forks).
    Returns the entry count, or None when the launch module is not beside this kit (then warm_metadata's threads)."""
    module = HERE.parents[1] / 'frostline/runtime/ui-runtime-inputs/base_layer_cache.py'
    if not module.is_file():
        return None
    code = ('import importlib.util,sys;s=importlib.util.spec_from_file_location("blc",sys.argv[1]);m=importlib.util.module_from_spec(s);sys.modules["blc"]=m;'
            's.loader.exec_module(m);print(m.walk_digest(sys.argv[2],int(sys.argv[3]))[1])')
    out = subprocess.run([sys.executable, '-B', '-I', '-c', code, str(module), str(root), str(processes)], capture_output=True,
                         text=True, timeout=1800, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}, cwd='/')
    if out.returncode != 0:
        raise RuntimeError('parallel walk failed: ' + out.stderr[-300:])
    return int(out.stdout.split()[-1])


def warm_metadata(root, threads=16):
    """lstat every entry under root from `threads` threads (the kernel overlaps the inode reads; one walker waits on
    each). After the 17 GB unpack the layer's dentries and inodes are mostly evicted; the first launch's fingerprint
    and lab 2's verify both walk all 727,770 entries one stat at a time. MEASURED fresh VM: without this the probe
    launch reached darlingserver after 103.7 s (baseline 42.6 s). lab 4 PERF.md: a parallel walk is 16.8 s cold vs
    72.8 s single-threaded."""
    import queue as _q
    work = _q.Queue()
    work.put(str(root))
    count = [0]
    lock = threading.Lock()

    def run():
        while True:
            try:
                d = work.get(timeout=0.5)
            except _q.Empty:
                return
            n = 0
            try:
                with os.scandir(d) as it:
                    for e in it:
                        e.stat(follow_symlinks=False)
                        n += 1
                        if e.is_dir(follow_symlinks=False):
                            work.put(e.path)
            except OSError:
                pass
            with lock:
                count[0] += n
            work.task_done()

    ts = [threading.Thread(target=run, daemon=True) for _ in range(threads)]
    for t in ts:
        t.start()
    work.join()
    for t in ts:
        t.join()
    return count[0]


def _hb(n):
    return '%.1f GB' % (n / 1e9) if n >= 1e9 else '%.0f MB' % (n / 1e6)


def _ht(s):
    s = int(round(s))
    return '%d s' % s if s < 60 else '%dm %02ds' % divmod(s, 60)


def gc_views_after_derive(res):
    """canon4.34 (alpha gate 2): after a derive (a new kit's launch inputs), drop the cached resource views no installed kit uses.
    Mounted and recently used views and the reuse donor stay (frostline_views.py).
    FROSTLINE_VIEW_GC=off keeps every view. Never fails setup."""
    if os.environ.get('FROSTLINE_VIEW_GC', 'on') == 'off' or not (res or {}).get('done'):
        return None
    try:
        sys.path.insert(0, str(HERE))
        import frostline_config as FC
        import frostline_views as FV
        out = FV.gc_for(FC.resolve(export=False))
        return {k: (len(v) if isinstance(v, list) and k in ('kept', 'removed') else v) for k, v in out.items() if k != 'views_dir'}
    except Exception as e:   # noqa: BLE001 - housekeeping only
        return {'error': repr(e)[:200]}


def derive_with_progress(a, ui, key: str = DEFAULT_KEY):
    home = os.environ.get('FROSTLINE_HOME')
    if not home:
        return {'derive': 'skipped (lab tree: not an installed kit)'}
    env = dict(os.environ, FROSTLINE_CACHE=str(cache_root(a.cache_dir)))
    argv = [sys.executable, '-B', '-I', str(Path(home) / 'stack/tools/frostline_derive.py')] + (['--key', key] if key != DEFAULT_KEY else [])
    if a.xctest_platform:
        argv += ['--xctest-platform', a.xctest_platform]
    trees = 10
    last = {}
    with ui.stage('Prepare launch inputs', trees, 'trees') as stg:
        p = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        n = 0
        for line in p.stdout:
            try:
                last = json.loads(line)
            except ValueError:
                continue
            if last.get('damaged'):
                ui.say(f"{ui.mark('warn')} {last['damaged']}")
            elif last.get('tree'):
                n += 1
                stg.progress(n, trees, last['tree'])
                stg.note('derived %s (%s files)' % (last['tree'], last.get('files', '-')))
        err = p.stderr.read()
        failed = p.wait()
        tell_phones_starts()
        if failed:
            raise SetupError('derive failed: ' + (err or '')[-600:])
        stg.ok('%d trees in %s' % (len(last.get('trees', [])), _ht(last.get('seconds', 0))))
    return last


def derive_beside(a: argparse.Namespace, ui: 'UI') -> dict[str, str]:
    """The launch inputs of every runtime that is set up beside the default, made again for this kit: the default's derive keeps only those of
    its own kit, so without this each update would leave `up --runtime` refused. One that fails never stops the update: it is said, and that
    runtime alone does not start. {setup key: 'derived' or why not}."""
    cache, done = cache_root(a.cache_dir), {}
    plain = argparse.Namespace(**dict(vars(a), xctest_platform=None, import_from=None, force=False))   # what this call named is the default's
    for key, row in set_up_beside(cache):
        if not derive_stale(key):
            continue
        try:
            derive_with_progress(plain, ui, key)
            done[key] = 'derived'
        except SetupError as e:
            done[key] = str(e)
            ui.say(f"{ui.mark('warn')} iOS {called(row)} does not start with this kit yet, iOS {BUILDS[DEFAULT_KEY]['version']} does. "
                   f"Once this is done: {beside_command(os.environ.get('FROSTLINE_HOME', ''), row, plain).said()['next']}")
    return done


# frostline_core.device_budget(uncached=True): a phone without a shared cache takes 2.5 GB and 1.0 stays free. A person's own start asks for as
# much; the kit's quiet device is asked nothing there, and beside phones that fill the machine its start would cost one of them its memory.
FIRST_START_RAM_GB = 3.5


def free_ram_gb() -> float | None:
    with contextlib.suppress(OSError, ValueError, StopIteration):
        return int(next(line for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:')).split()[1]) / 2**20
    return None


def set_up_beside(cache: Path) -> Iterator[tuple[str, dict]]:
    """The runtimes that are set up here beside the default one and can start a phone (one that is data only cannot)."""
    for key, row in BUILDS.items():
        if key != DEFAULT_KEY and not data_only(key) and layer_dir(cache, key).exists() and (cache / 'runtimes' / (key + '.setup.json')).exists():
            yield key, row


PROBES = ('Preferences.app',)   # Apple's own Settings app from the user's runtime: a probe that ships no file of ours


def _prewarm_core():
    """canon4.12 r5: (marker path, the recipe core's sha256, the core of the last successful prewarm)."""
    marker = Path(os.environ.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline')) / 'prewarm-core.json'
    try:
        rc = json.loads((Path(os.environ.get('FROSTLINE_HOME', '')) / 'stack/core.json').read_text())['core']
        # the lab recipe pins the core record; an installed recipe has sha256 None and the core's artifact digests
        core = rc.get('sha256') or (hashlib.sha256(json.dumps(rc['artifacts'], sort_keys=True).encode()).hexdigest()
                                    if rc.get('artifacts') else None)
    except (OSError, KeyError, TypeError, ValueError):
        core = None
    try:
        last = json.loads(marker.read_text()).get('core_sha256')
    except (OSError, ValueError, AttributeError):
        last = None
    return marker, core, last


PREWARM_KITS_KEPT = 8


def _prewarm_kits():
    """canon4.34 r8: (this kit's content id, the kit content ids already prewarmed on this box). A kit that changes the runtime
    receipt without changing the core (MEASURED: canon4.34 r5 -> r7 on a fresh VM) gets a new LaunchServices store key; its first
    launches each start lsd's 3-minute scan and quit before run.py can save the store (16 s stable), so every launch re-seeded:
    first app 100.6 s, the next four 65-72 s until the shared cache settled ~13 min later. The prewarm launch holds Settings open
    until the store is saved (frostline prewarm), so setup prewarms once per kit, not only once per core. A kit already prewarmed
    here (a rollback, an update back to it) is not prewarmed again. FROSTLINE_SETUP_PREWARM_PER_KIT=0 = the canon4.12 r5 rule."""
    if os.environ.get('FROSTLINE_SETUP_PREWARM_PER_KIT', '1') == '0':
        return None, []
    try:
        kit = json.loads((Path(os.environ.get('FROSTLINE_HOME', '')) / 'stack/KIT-FILES.json').read_text()).get('content_sha256')
    except (OSError, ValueError, AttributeError):
        kit = None
    marker = _prewarm_core()[0]
    try:
        done = json.loads(marker.read_text()).get('kits') or []
    except (OSError, ValueError, AttributeError):
        done = []
    return kit, [k for k in done if isinstance(k, str)]


def first_start_failed(why: str, *, slow: bool = False) -> None:
    """Noted beside the kits whose first start worked: an update's self-test reads it (install.sh FIRST_START_PY). '' = a new first start
    begins: what an earlier one left is no answer to it. SLOW: it ran out of time, which may be the machine's or the kit's."""
    marker = _prewarm_core()[0]
    try:
        noted = json.loads(marker.read_text())
    except (OSError, ValueError):
        noted = {}
    noted = noted if isinstance(noted, dict) else {}
    if not noted.pop('failed', None) and not why:
        return
    if why:
        noted['failed'] = {'kit': _prewarm_kits()[0], 'why': why[:300], **({'slow': True} if slow else {})}
    with contextlib.suppress(OSError):
        marker.write_text(json.dumps(noted) + '\n')


# what `up` answers when the machine had no place, no memory or no disk for a phone, the core restarted, or somebody ended the phone: that says
# nothing about the kit. MEASURED 12-23: "all 4 devices in use" ended an update with "go back"
NOT_THE_KITS = ('busy', 'full', 'disk', 'service_restarting', 'stopped')


def _machine_was() -> str:
    """how busy the last 5 minutes were: a start that ran out of time took about that long"""
    load, cpus = os.getloadavg()[1], max(1, os.cpu_count() or 1)
    return f"the machine was {'busy' if load > 0.75 * cpus else 'calm'} (load {load:.1f} on {cpus} CPUs)"   # 0.75: ORDER_LOAD_MAX


def cache_asked(out: dict[str, Any], layer: str | Path) -> str:
    """asks for the shared cache without a first start (there was no place for one), and says whether it is being built"""
    out['shared_cache'] = asked = kick_shared_cache(layer)
    return {'building': 'the shared cache is being built', 'queued': 'the shared cache is being built', 'admitted': 'the shared cache is there',
            'unknown': 'it is not known whether the shared cache is being built'}.get(str(asked.get('state')), 'the shared cache is NOT being built')


def cache_lines(asked: dict[str, Any] | None) -> list[str]:
    """setup's last lines when no shared cache is being built: what that means for the person, why, and each command alone on a line. [] when one is, or
    the first start itself had it built, or the person switched it off. No line begins with `Next:`: the installer keeps those for its log."""
    if asked is None or asked.get('state') in ('building', 'queued', 'admitted') or 'skipped' in asked:
        return []
    why = asked.get('note') or asked.get('error') or 'no answer'
    steps = [asked['next'], *(asked.get('or') or ())] if asked.get('next') else [] if asked.get('hint') else ['frostline wait --for cache-ready']
    remark = asked.get('hint')
    means = ('  Phones work here, but each one starts slower and takes about four times the memory until the shared cache is there.' if asked.get('state') == 'unknown' else
             "  Phones work here, but each one starts slower and takes about four times the memory: the shared cache, one prepared copy of iOS's code for "
             'all phones, is missing.')
    change = f'  To change it: {remark}' if remark else '  To change it:'
    return [means, f'  Why: {why}', change, *(f'    {step}' for step in steps)]


@contextlib.contextmanager
def overheard(tell: Callable[[str], None]) -> Generator[tuple[list[str], int]]:
    """A command's error output while it runs: `tell` hears each line as it comes, the list has them all after the block."""
    heard: list[str] = []
    out, into = os.pipe()

    def listen() -> None:
        with open(out, encoding='utf-8', errors='replace') as lines:
            for line in lines:
                heard.append(line)
                tell(line.rstrip())

    ear = threading.Thread(target=listen, daemon=True)
    ear.start()
    try:
        yield heard, into
    finally:
        os.close(into)
        ear.join(timeout=5)   # a job the command left behind may hold the other end


def prewarm(a, ui, layer):
    """First-on-state work (base-layer fingerprint and verify, resource view, DNS-SD build, compile cache) through the
    real launcher, by launching the runtime's Settings app once. The user's first `frostline up` then costs what a
    normal cold launch costs. Also proves the box end to end (a real first frame, saved as a screenshot)."""
    home = os.environ.get('FROSTLINE_HOME')
    if not home or a.no_prewarm:
        return {'skipped': True}
    cli = [sys.executable, '-B', str(Path(home) / 'stack/tools/frostline.py')]
    app = next((Path(layer) / 'RuntimeRoot/Applications' / p for p in PROBES
                if (Path(layer) / 'RuntimeRoot/Applications' / p / 'Info.plist').is_file()), None)
    if app is None:
        return {'skipped': 'no probe app in this runtime'}
    first_start_failed('')
    env = dict(os.environ, FROSTLINE_OUTPUT='json')
    apps = [str(app)] + [str(Path(x).resolve()) for x in (getattr(a, 'prewarm_app', None) or [])]
    out = {'app': str(app), 'apps': apps}
    shots = Path(os.environ.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline')) / 'shots'
    shots.mkdir(parents=True, exist_ok=True)
    shot = shots / 'setup-first-launch.png'
    # expect= (no silent stage, founder rule): MEASURED 12-14 fresh D4ps_v6 E10/P10: first launch 113/96 s, check 72/34 s
    with ui.stage('First launch (Settings)', expect=110) as stg:
        held = ((LAB2_VERIFY.get('box') or {}).get('cache') or {}).get('custody') == 'recorded'   # canon4.23
        stg.note('one-time work for this machine: %sresource view (about a minute), then Settings starts before the shared cache '
                 'exists (about a minute more)' % ('' if held else 'runtime fingerprint and custody, '))
        t = time.monotonic()
        # canon4.12 (B16, lab 4 L4-0060): `frostline prewarm` launches each app to its first screen and reads canon's run
        # record, so setup knows the base-layer custody and the generation view are in place for the user's first `up`
        # canon4.15: the simulator shared cache (a one-time 2.5-4 min build) is built in the background after this launch
        # canon4.21 goal 3: install.sh installs binutils (readelf/nm for this launch) in the background meanwhile; wait for it
        pend = Path('/run/frostline-install-packages.pending')
        t_pk = time.monotonic()
        stg.extra = 'waiting for the background packages' if pend.exists() else ''
        while pend.exists() and time.monotonic() - t_pk < 600:
            time.sleep(1)
        stg.extra = ''
        out['packages_wait_s'] = round(time.monotonic() - t_pk, 1)
        # canon4.21 goal 3: the first-touch order record of this app is taken by the background job after the shared cache
        # is built (a record taken now predates the cache: the post-build pass would record it again), not here: MEASURED
        # canon4.21 r1 VMs, prewarm 174-179 s of which ~40 s was that second launch. FROSTLINE_SETUP_ORDER=now: as before.
        order = os.environ.get('FROSTLINE_SETUP_ORDER', 'later')
        # lab 4 t95: FROSTLINE_SETUP_CACHE=now builds the shared cache in this launch, so setup returns with it in place
        cache = 'now' if os.environ.get('FROSTLINE_SETUP_CACHE', 'later') == 'now' else 'later'
        argv = cli + ['_prewarm', '--shot', str(shot), '--cache', cache, '--order', order] + sum((['--app', x] for x in apps), [])
        argv += ['--variant', a.prewarm_variant] if getattr(a, 'prewarm_variant', '') else []
        out['launches'], slow = [], ''
        for last in (False, True):   # a start that ran out of time may be the machine's or the kit's: one more says it more surely
            with overheard(lambda line: ui.say('  ' + line) if line.startswith('your own phone (') else None) as (heard, into):
                p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=into, text=True, env=env)
            try:
                r: dict[str, Any] = json.loads(p.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                r = {'ok': False, 'message': (''.join(heard) or p.stdout)[-300:]}
            rows = r.get('apps') or []
            first = rows[0] if rows else {}
            out['launches'] += rows
            if first.get('error') != 'timeout':
                break
            limit = f"{first.get('limit_s') or 0:.0f} s"
            slow = f'iOS began and showed no home screen in {limit}' if first.get('began') else f'iOS had not begun after {limit}'
            slow += f"{', twice' if last else ''}; {_machine_was()}"
            if not last:   # MEASURED 12-23: such an update took 8 min 49 s, and into a pipe nobody was told why
                ui.say(f'  {slow}. Starting it once more')
        out['up'] = {'ok': bool(first.get('ok') or first.get('proved_by')), 'error': r.get('error'), 'message': first.get('message') or r.get('message')}
        out['first_frame_s'] = first.get('first_frame_s')
        out['waited_s'] = first.get('waited_s')
        out['custody'] = first.get('custody')
        out['view'] = first.get('view')
        out['screenshot'] = first.get('screenshot')
        out['seconds'] = round(time.monotonic() - t, 1)
        out['shared_cache'] = r.get('shared_cache')
        if first.get('ok') or first.get('proved_by'):
            if first.get('ok'):
                stg.ok('Settings reached its first screen in %s%s' % (_ht(out['waited_s'] or out['seconds']), ', on the second try' if slow else ''))
            else:
                stg.ok(f"your own phone ({first['proved_by']}) started first, and it shows its first screen")
            if (out.get('shared_cache') or {}).get('state') == 'building':
                ui.detail('the shared cache builds in the background (about 3 min); apps launch meanwhile, a little slower')
            marker, core, _ = _prewarm_core()
            kit, kits = _prewarm_kits()   # canon4.34 r8: and this kit's view and LaunchServices store
            kits = ([kit] if kit else []) + [k for k in kits if k != kit]
            if core or kit:   # canon4.12 r5: the shared-cache generation and the view now match this core
                try:
                    marker.write_text(json.dumps({'core_sha256': core, 'kits': kits[:PREWARM_KITS_KEPT],
                                                  'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}) + '\n')
                except OSError:
                    pass
        elif r.get('error') == 'busy':
            asked = cache_asked(out, layer)
            stg.warn((f'{slow}; the second try found another session running' if slow else 'skipped: another session is running') + '; ' + asked)
        elif isinstance(first, dict) and first.get('error') in NOT_THE_KITS:
            # MEASURED 12-23: `status` advised `frostline setup` for a missing shared cache; beside three phones it ended after 31 s, exit 0,
            # and had asked for none. The build is a device of its own and needs no empty machine
            asked = cache_asked(out, layer)
            stg.warn(f"{asked}; no first screen, and not for the kit: {str(out['up']['message']).rstrip('.')}; the first `frostline up` does this work"[:600])
        elif isinstance(first, dict) and first.get('refused'):   # fresh VM 12-15: refused before iOS starts, so every launch is refused the same way
            first_start_failed(f"iOS did not reach the home screen: {first['refused']}")
            stg.failed('Settings did not start: %s. Every launch is refused until it is put right: %s' % (
                first['refused'], '; '.join(str(first[k]) for k in ('next', 'hint') if first.get(k)) or 'frostline doctor'))
        elif first.get('error') == 'timeout':
            first_start_failed(slow, slow=True)
            stg.warn(f"{slow}. The last start: {out['up']['message']}"[:450])
        else:
            first_start_failed(f"iOS did not reach the home screen: {out['up']['message'] or 'the launch failed'}")
            stg.warn('no first screen (%s); run frostline doctor: when every row is ok, your apps may still start' % (out['up']['message'] or 'launch failed')[:450])   # 450: a unit's own last words fit (last_diagnostic_line's cap); 120 cut one to "refused: R"
    return out


MAPS_LATER = 'Until then the first map of each app comes about 10 s late. Try again: frostline setup --maps'


def first_maps(a: argparse.Namespace, ui: 'UI', key: str) -> dict[str, Any]:
    """The maps that every phone starts with (frostline_map_store.py), once per iOS: about 50 MB from Apple, said before they are asked for.
    `--maps` fetches them anew. They stop nothing: an app whose phone starts without them fetches its own, as it always did."""
    import frostline_config as FC
    import frostline_map_store as MS
    home, layer = os.environ.get('FROSTLINE_HOME'), layer_dir(cache_root(a.cache_dir), key)
    app = layer / 'RuntimeRoot/Applications' / PROBES[0]
    ready = (app / 'Info.plist').is_file() and (layer / 'receipt.json').is_file()
    if not home or not ready or ((a.no_prewarm or a.import_image) and not a.maps):   # an image is for a machine of a CI, new for each run
        return {'skipped': 'not needed'}
    if not a.maps and os.environ.get('FROSTLINE_MAP_STORE', '1') == '0':   # no phone would start with them (launch.py map_flags)
        return {'skipped': 'FROSTLINE_MAP_STORE=0'}
    if not a.maps and MS.fresh(FC.resolve(export=False).protected, sha_file(layer / 'receipt.json')):
        return {'skipped': 'there already'}
    with ui.stage("Get what Apple's maps need (about 50 MB, once)", expect=30) as stg:
        stg.note('styles and icons for the maps in your apps, from Apple; no app runs and no place is asked for')
        argv = [sys.executable, '-B', f'{home}/stack/tools/frostline.py', '_prewarm', '--app', str(app), '--maps',
                *(['--runtime', key] if key != DEFAULT_KEY else [])]
        p = subprocess.run(argv, capture_output=True, text=True, env=dict(os.environ, FROSTLINE_OUTPUT='json'), check=False)
        try:
            out: dict[str, Any] = json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            out = {'ok': False, 'message': (p.stderr or p.stdout)[-300:]}
        if out.get('ok'):
            stg.ok(f"{_hb(out['bytes'])} in {_ht(out['seconds'])}")
        else:
            stg.warn(f"{str(out.get('message') or 'they did not come').rstrip('.')}. {MAPS_LATER}"[:450])
    return out


def _receipt_of(cache: Path, key: str) -> str:
    with contextlib.suppress(OSError, ValueError):
        return str(json.loads((cache / 'runtimes' / (key + '.setup.json')).read_text()).get('receipt_sha256') or '')[:16]
    return ''


def first_starts_beside(a: argparse.Namespace, ui: 'UI', only: str | None = None) -> dict[str, dict[str, Any]]:
    """The one-time work of a new kit for each runtime beside the default (or for ONLY), as prewarm() does it for the default: one start of its own
    Settings. MEASURED 12-23 with iOS 27.2: the next `up --runtime` is ready in 13 s, not in 74, and each one after it in 13 s, not in 20: only a
    start without saved data keeps the list of iOS's own apps. One that does not come up stops nothing: the first `up --runtime` does the work."""
    home, kit, cache, done = os.environ.get('FROSTLINE_HOME'), _prewarm_kits()[0], cache_root(a.cache_dir), {}
    if not home or not kit or a.no_prewarm:
        return {}
    marker = _prewarm_core()[0].with_name('prewarm-beside.json')
    try:
        noted = dict(json.loads(marker.read_text()))
    except (OSError, ValueError, TypeError):
        noted = {}
    for key, row in set_up_beside(cache):
        app = layer_dir(cache, key) / 'RuntimeRoot/Applications' / PROBES[0]
        made = f'{kit} {_receipt_of(cache, key)}'.strip()
        if (only and key != only) or (noted.get(key) == made and not a.force) or derive_stale(key) or not (app / 'Info.plist').is_file():
            continue
        with ui.stage(f"First launch of iOS {called(row)} (Settings)", expect=80) as stg:
            stg.note('one-time work of this kit: its view of iOS, and the list of the apps iOS has')
            phone = phone_for(row)
            later = f"The first `frostline up{f' --device-type {phone}' if phone else ''} --runtime {called(row)}` does this work"
            free = free_ram_gb()
            if free is not None and free < FIRST_START_RAM_GB:
                done[key] = {'skipped': f'only {free:.1f} GB of memory is free and this start needs about {FIRST_START_RAM_GB} GB'}
                stg.warn(f"{done[key]['skipped']}. {later}")
                continue
            argv = [sys.executable, '-B', f'{home}/stack/tools/frostline.py', '_prewarm', '--app', str(app), '--runtime', key, '--cache', 'off',
                    *(['--variant', f'devicetype.{phone}'] if phone else [])]
            t = time.monotonic()
            # on the device that the kit keeps for its own quiet starts (frostline_core.LS_DEVICE): a start without a device wants the whole
            # machine, and phones may be up here (MEASURED 12-23: with one up this start was refused after 30 s)
            # and the walk over this iOS's files that is due after six hours comes before this start, not behind it: the start is over long
            # before such a walk is, so nobody renewed the record, and every phone on this iOS walked again for its first seven minutes
            env = dict(os.environ, FROSTLINE_OUTPUT='json', FROSTLINE_DEVICE='bgls', FROSTLINE_CUSTODY_STALE='sync')
            p = subprocess.run(argv, capture_output=True, text=True, env=env, check=False)
            try:
                r: dict[str, Any] = json.loads(p.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                r = {'ok': False, 'message': (p.stderr or p.stdout)[-300:]}
            first = (r.get('apps') or [{}])[0]
            why = first.get('message') or r.get('message') or 'it did not come up'
            done[key] = {'up': {'ok': bool(first.get('ok')), 'message': None if first.get('ok') else why}, 'first_frame_s': first.get('first_frame_s'),
                         'seconds': round(time.monotonic() - t, 1)}
            if first.get('ok'):
                stg.ok(f"Settings reached its first screen in {_ht(first.get('first_frame_s') or done[key]['seconds'])}")
                noted[key] = made
                with contextlib.suppress(OSError):
                    marker.write_text(json.dumps(noted) + '\n')
            else:
                stg.warn(f"{why.rstrip('.')}. {later}"[:450])
    return done


# ------------------------------------------------------------------------------------------- export / import (canon4.24)
#
# `frostline setup --export FILE` writes this machine's prepared runtime state to one zstd-compressed file; `frostline
# setup --import FILE` (or `-` for stdin) restores it on another machine without the 8.5 GB download. The file carries
# BYTES ONLY: which entries exist, their types, sizes, modes, mtimes, link texts and sha256 all come from the importer's
# own pinned manifest (the same one a download is checked against). The import streams every RuntimeRoot file through
# the setup unpacker (frostline_extract.extract, in-flight sha256 against the pin), seals the tree on this machine (its
# inodes, so a new receipt), and rebuilds the runtime tools from the pinned original builder; everything keyed by this
# host's identities (base-layer custody and verify cache, verdicts, the resource view, the shared cache, order records,
# machine.json and the derived trees) is made again here by the steps a fresh setup runs after its unpack (derive, lab 2's
# verify, the first launch). A tampered, truncated or foreign file is refused before anything is published.
#
# Layout (inside one zstd stream): MAGIC, u64 big-endian length + header JSON, then for every RuntimeRoot entry of the
# pinned manifest in sorted path order its bytes (file contents; symlink text; nothing for a directory), then the three
# runtime tools (the ORIGINAL pinned builder, rebuilt from the derived copy, and the two order files) in RUNTIME_TOOLS
# order at their pinned sizes, then END_MAGIC. Nothing in the header is trusted beyond picking the pin it must match.

EXPORT_MAGIC = b'FROSTLINE-STATE\x001\n'
EXPORT_END = b'FROSTLINE-STATE-END\n'
EXPORT_FORMAT = 1


def _zstd():
    z = shutil.which('zstd', path='/usr/bin:/bin:/usr/local/bin')
    if not z:
        raise SetupError('zstd is missing: export and import use it (sudo apt-get install zstd)')
    return z


def _unzstd(zstd: str) -> list[str]:
    """zstd over an export on its stdin; in root's store build (the installer's --import FILE), as the extractor account."""
    argv = [zstd, '-q', '-d', '-c']
    return as_extractor(extractor_account(), argv) if os.geteuid() == 0 else argv


def unretarget_builder(sim, changes):
    """The original builder bytes from the simulator copy retarget_builder() made and its recorded changes. Older setups
    did not record minos/sdk: those are searched over plausible macOS versions; the caller checks the result against the
    pinned sha256 either way, so a wrong guess is a refusal, never a different file."""
    b = bytearray(sim)
    n, off = struct.unpack_from('<I', b, 16)[0], 32
    bv = None
    swaps = {c['new']: c['old'] for c in changes if 'new' in c and 'old' in c}
    plat = next((c for c in changes if 'new_platform' in c), None)
    if plat is None:
        raise SetupError('runtime tools receipt has no LC_BUILD_VERSION change')
    for _ in range(n):
        cmd, size = struct.unpack_from('<II', b, off)
        if cmd == 0x32:
            bv = off + 8
        if cmd in (0xc, 0x18, 0x80000018, 0x8000001f, 0x80000023):
            so = off + struct.unpack_from('<I', b, off + 8)[0]
            end = b.index(0, so)
            cur = bytes(b[so:end]).decode()
            if cur in swaps:
                old = swaps[cur].encode()
                if so + len(old) > off + size or any(b[end:so + len(old)]):
                    raise SetupError('runtime tools: the builder load command does not leave room for its original path')
                b[so:so + len(old)] = old
        off += size
    if bv is None:
        raise SetupError('runtime tools builder has no LC_BUILD_VERSION')
    struct.pack_into('<I', b, bv, plat['old_platform'])
    if 'old_minos' in plat and 'old_sdk' in plat:
        struct.pack_into('<II', b, bv + 4, plat['old_minos'], plat['old_sdk'])
        return bytes(b), [(plat['old_minos'], plat['old_sdk'])]
    return bytes(b), None   # caller searches minos/sdk


def original_builder(tools_dir, pin):
    """(bytes, (minos, sdk)) of the pinned original builder rebuilt from <layer>.tools, checked against pin."""
    rec = json.loads((Path(tools_dir) / 'receipt.json').read_text())
    sim = (Path(tools_dir) / 'update_dyld_sim_shared_cache.sim').read_bytes()
    b, known = unretarget_builder(sim, rec.get('builder_retarget') or [])
    if known:
        if len(b) != pin['size'] or hashlib.sha256(b).hexdigest() != pin['sha256']:
            raise SetupError('runtime tools: the rebuilt builder differs from the pinned manifest')
        return b, known[0]
    bv = next(c['offset'] for c in rec['builder_retarget'] if 'new_platform' in c)
    head = hashlib.sha256(b[:bv + 4])
    tail = b[bv + 12:]
    vers = [(major << 16) | (minor << 8) for major in range(10, 30) for minor in range(0, 8)]
    for minos in vers:
        for sdk in vers:
            if sdk < minos:
                continue
            h = head.copy()
            h.update(struct.pack('<II', minos, sdk))
            h.update(tail)
            if h.hexdigest() == pin['sha256']:
                bb = bytearray(b)
                struct.pack_into('<II', bb, bv + 4, minos, sdk)
                return bytes(bb), (minos, sdk)
    raise SetupError('runtime tools: no rebuild of the builder matches the pinned manifest')


def _tool_pins(row):
    pins = {}
    with lzma.open(SETUP_DATA / row['manifest'], 'rt') as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get('path') in ['Contents/Resources/' + n for n in RUNTIME_TOOLS]:
                pins[r['path'].rsplit('/', 1)[1]] = r
    if sorted(pins) != sorted(RUNTIME_TOOLS):
        raise SetupError('the pinned manifest lacks the runtime tools')
    return pins


def _kit_version():
    try:
        return json.loads((Path(os.environ.get('FROSTLINE_HOME', '')) / 'stack/core.json').read_text()).get('version')
    except (OSError, ValueError):
        return None


def export_state(a, ui):
    key, row = select(a)
    needs_manifest(row, '--export')
    cache = cache_root(a.cache_dir)
    rt = cache / 'runtimes'
    layer = layer_dir(cache, key)
    out = a.export_state
    zstd = _zstd()
    level = 3
    t0 = time.monotonic()
    with cache_lock(cache):
        prov_path = rt / (key + '.setup.json')
        if not (layer / 'receipt.json').is_file() or not prov_path.is_file():
            raise SetupError('nothing to export: iOS %s is not set up here (frostline setup)' % called(row))
        prov = json.loads(prov_path.read_text())
        receipt_sha = sha_file(layer / 'receipt.json')
        if receipt_sha != prov.get('receipt_sha256'):
            raise SetupError('the installed runtime\'s receipt changed since setup')
        rec = json.loads((layer / 'receipt.json').read_text())
        with ui.stage('Check what to export') as stg:
            manifest = load_manifest_mtimes(row)   # the pin: entry order and sizes (the importer uses its own copy)
            if rec.get('entries') != len(manifest) or rec.get('complete') is not True:
                raise SetupError('the installed runtime is incomplete')
            pins = _tool_pins(row)
            tools_dir = Path(str(layer) + '.tools')
            if not (tools_dir / 'receipt.json').is_file():
                raise SetupError('the runtime tools are missing (%s): frostline setup --force' % tools_dir)
            builder, (minos, sdk) = original_builder(tools_dir, pins[RUNTIME_TOOLS[0]])
            tool_bytes = [builder]
            for n in RUNTIME_TOOLS[1:]:
                data = (tools_dir / n).read_bytes()
                if len(data) != pins[n]['size'] or hashlib.sha256(data).hexdigest() != pins[n]['sha256']:
                    raise SetupError('runtime tool %s differs from the pinned manifest' % n)
                tool_bytes.append(data)
            stg.ok('{:,} entries, {} of files, runtime tools'.format(len(manifest), _hb(rec['bytes'])))
        header = {'kind': 'frostline-state-export', 'format': EXPORT_FORMAT, 'key': key, 'build': row['build'],
                  'version': row['version'], 'arch': row['arch'], 'manifest_sha256': row['manifest_sha256'],
                  'inventory_sha256': rec.get('inventory_sha256'), 'entries': len(manifest), 'bytes': rec.get('bytes'),
                  'source_receipt_sha256': receipt_sha, 'setup_version': VERSION, 'kit_version': _kit_version(),
                  'created_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'sections': ['runtime-root', 'runtime-tools'],
                  'builder_build_version': {'minos': minos, 'sdk': sdk}, 'compression': 'zstd -%d' % level,
                  'not_included': 'host-bound state (custody, verify cache, verdicts, resource views, shared cache, order '
                                  'records, derived trees, machine.json): the import makes them again'}
        hb = json.dumps(header, sort_keys=True).encode()
        dest = None
        if out == '-':
            zout = sys.stdout.buffer
        else:
            dest = Path(out).expanduser().resolve()
            tmpd = dest.with_name('.%s.%d.part' % (dest.name, os.getpid()))
            zout = open(tmpd, 'wb')
        z = subprocess.Popen([zstd, '-q', '-T0', '-%d' % level, '-c'], stdin=subprocess.PIPE, stdout=zout, bufsize=0)
        root = layer / 'RuntimeRoot'
        rels = sorted(manifest)
        sent = [0]
        total = rec['bytes']

        def read(rel):
            fd = os.open(root / rel, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_size != manifest[rel][1]:
                    raise SetupError('the installed runtime changed: %s (frostline setup --verify)' % rel)
                with contextlib.suppress(OSError):
                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_SEQUENTIAL)
                chunks, left = [], st.st_size
                while left:
                    c = os.read(fd, min(left, 8 << 20))
                    if not c:
                        raise SetupError('the installed runtime changed while exporting: %s' % rel)
                    chunks.append(c)
                    left -= len(c)
                return chunks
            finally:
                os.close(fd)

        try:
            with ui.stage('Export', total, 'bytes') as stg:
                w = z.stdin.write
                w(EXPORT_MAGIC + struct.pack('>Q', len(hb)) + hb)
                # readers run ahead of the writer (ordered), bounded to ~256 MiB in flight; big files are read inline
                with concurrent.futures.ThreadPoolExecutor(max(2, min(8, (a.jobs or 4) * 2))) as pool:
                    window, it = 0, iter(rels)
                    pending = collections.deque()
                    last = 0.0

                    def fill():
                        nonlocal window
                        while window < (256 << 20) and len(pending) < 4096:
                            rel = next(it, None)
                            if rel is None:
                                return
                            k = manifest[rel]
                            if k[0] == 'f' and k[1] <= (32 << 20):
                                pending.append((rel, pool.submit(read, rel)))
                                window += k[1]
                            else:
                                pending.append((rel, None))
                    fill()
                    while pending:
                        rel, fut = pending.popleft()
                        k = manifest[rel]
                        if k[0] == 'd':
                            pass
                        elif k[0] == 'l':
                            text = os.readlink(root / rel)
                            if text != k[3]:
                                raise SetupError('the installed runtime changed: %s (frostline setup --verify)' % rel)
                            w(text.encode('utf-8', 'surrogateescape'))
                        else:
                            chunks = fut.result() if fut is not None else read(rel)
                            for c in chunks:
                                w(c)
                            sent[0] += k[1]
                            if fut is not None:
                                window -= k[1]
                        fill()
                        if time.monotonic() - last > 0.25:
                            last = time.monotonic()
                            stg.progress(sent[0], total)
                for data in tool_bytes:
                    w(data)
                w(EXPORT_END)
                z.stdin.close()
                if z.wait():
                    raise SetupError('zstd failed (exit %d)' % z.returncode)
                stg.progress(total, total)
                stg.ok('%s in %s' % (_hb(total), _ht(time.monotonic() - t0)))
        except BaseException:
            with contextlib.suppress(Exception):
                z.kill()
            if dest is not None:
                with contextlib.suppress(OSError):
                    tmpd.unlink()
            raise
        finally:
            if dest is not None:
                zout.close()
        res = {'export': str(dest) if dest else '-', 'header': header, 'seconds': round(time.monotonic() - t0, 1)}
        if dest is not None:
            os.replace(tmpd, dest)
            res['bytes'] = dest.stat().st_size
            res['sha256'] = sha_file(dest) if a.verbose else None
        return res


def _records(manifest, prefix):
    """7-Zip-shaped listing records for frostline_extract, from the pinned manifest (sorted path order)."""
    for rel in sorted(manifest):
        k = manifest[rel]
        if k[0] == 'd':
            yield {'Path': prefix + '/' + rel, 'Mode': 'drwxr-xr-x', 'Size': '0'}
        elif k[0] == 'l':
            yield {'Path': prefix + '/' + rel, 'Mode': 'lrwxrwxrwx', 'Size': str(len(k[3].encode('utf-8', 'surrogateescape')))}
        else:
            yield {'Path': prefix + '/' + rel, 'Mode': '-r--r--r--', 'Size': str(k[1])}


def run_import(a, ui):
    """frostline setup --import FILE: a prepared state from another machine -> this machine's sealed layer + runtime tools
    (then derive, lab 2's verify and the first launch, as after a download)."""
    key, row = select(a)
    needs_manifest(row, '--import')
    cache = cache_root(a.cache_dir)
    min_free = int(a.min_free_gb * 1e9)
    jobs = a.jobs or max(2, min(8, len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 2)))
    rt = cache / 'runtimes'
    zstd = _zstd()
    sys.path.insert(0, str(HERE))
    import frostline_extract as FX
    src = a.import_state
    with cache_lock(cache):
        rt.mkdir(exist_ok=True)   # after cache_safe: nothing is made in a cache it refuses
        layer_root_private(rt)
        if layer_dir(cache, key).exists() and not a.force:
            raise SetupError('iOS %s is already set up here; to replace it from the file: frostline setup --import %s --force'
                             % (called(row), shlex.quote(str(src))))
        t_start = time.monotonic()
        sampler = DiskSampler(cache)
        timings = {}
        prov = {'kind': 'frostline-setup', 'setup_version': VERSION, 'pipeline': 'import', 'key': key, 'build': row['build'],
                'version': row['version'], 'arch': row['arch'], 'platform': row['platform'], 'source': 'frostline-export',
                'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'host': os.uname().machine, 'jobs': jobs}
        staging = rt / ('.staging-' + key)
        work = cache / 'work' / ('import-' + key)
        z = zlog = None
        try:
            manifest_wait = manifest_later(row)
            unzstd = _unzstd(zstd)
            zlog = tempfile.TemporaryFile()   # zstd's words, not on the terminal of whoever ran the installer
            if src == '-':
                z = subprocess.Popen(unzstd, stdin=sys.stdin.buffer, stdout=subprocess.PIPE, stderr=zlog, env=EXTRACT_ENV, bufsize=0,
                                     start_new_session=True)
            else:
                p = Path(src).expanduser()
                try:   # the file itself: no link at its end, and a FIFO or device neither waits nor passes (fstat)
                    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
                except OSError as e:
                    raise SetupError(('%s is a link: pass the export file itself' if e.errno == errno.ELOOP else 'no export file at %s') % p) from None
                with open(fd, 'rb') as packed:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise SetupError('%s is not a file: pass the file frostline setup --export wrote' % p)
                    z = subprocess.Popen(unzstd, stdin=packed, stdout=subprocess.PIPE, stderr=zlog, env=EXTRACT_ENV, bufsize=0,
                                         start_new_session=True)   # its own session: no controlling terminal (G1)
            s = FX.Stream(z.stdout)
            try:
                magic = b''.join(bytes(x) for x in s.take(len(EXPORT_MAGIC)))
            except FX.ExtractError:
                magic = b''
            if magic != EXPORT_MAGIC:
                raise SetupError('%s is not a frostline setup --export file' % src)
            hlen = struct.unpack('>Q', b''.join(bytes(x) for x in s.take(8)))[0]
            if hlen > 1 << 20:
                raise SetupError('the export header is too large: refused')
            header = json.loads(b''.join(bytes(x) for x in s.take(hlen)))
            if header.get('kind') != 'frostline-state-export' or header.get('format') != EXPORT_FORMAT:
                raise SetupError('the export file format %r is not supported by this kit' % header.get('format'))
            if header.get('key') != key or header.get('manifest_sha256') != row['manifest_sha256']:
                raise SetupError('the export is for %s (manifest %s), not this kit\'s pin %s'
                                 % (header.get('key'), str(header.get('manifest_sha256'))[:12], row['manifest_sha256'][:12]))
            prov['imported'] = {k: header.get(k) for k in ('source_receipt_sha256', 'created_utc', 'kit_version', 'setup_version',
                                                           'compression')}
            manifest = manifest_wait()
            if staging.exists():
                with ui.stage('Clean up an interrupted unpack'):
                    force_rmtree(staging)
            staging.mkdir()
            need(cache, row['runtime_bytes'] * 1.02, min_free, 'import')
            with ui.stage('Unpack and check', row['runtime_bytes'], 'bytes') as stg:
                rep = FX.extract(None, None, 'R', staging / 'RuntimeRoot', manifest, jobs=min(4, jobs),
                                 progress=lambda d, t, n: stg.progress(d, t, '{:,} files'.format(n)), log=stg.note,
                                 source=(_records(manifest, 'R'), s), strict=True)
                entry_stats = rep.pop('stats', None)
                prov['verification'] = rep
                timings['extract'] = {'seconds': rep['seconds']}
                if not rep['ok']:
                    raise SetupError('the export does not match the pinned manifest, refused (nothing was installed): %s' % json.dumps(
                        {k: rep[k] for k in ('missing', 'extra', 'type_mismatch', 'size_mismatch', 'sha256_mismatch',
                                             'symlink_target_mismatch', 'mismatch_sample')}))
                stg.ok('{:,} files in {} · all match Apple\'s manifest'.format(rep['files_sha256_checked'], _ht(rep['seconds'])))
            # the runtime tools at their pinned sizes; runtime_tools() checks their sha256 and derives the builder again
            pins = _tool_pins(row)
            if work.exists():
                force_rmtree(work)
            tdir = work / 'tools'
            tdir.mkdir(parents=True, mode=0o700)
            for n in RUNTIME_TOOLS:
                with open(tdir / n, 'xb') as f:
                    for piece in s.take(pins[n]['size']):
                        f.write(piece)
            if b''.join(bytes(x) for x in s.take(len(EXPORT_END))) != EXPORT_END or not s.at_end():
                raise SetupError('the export file has unexpected bytes after its last entry: refused')
            if z.wait():
                said = ''.join(c if c.isprintable() else '?' for c in os.pread(zlog.fileno(), 400, 0).decode('utf-8', 'replace').strip())
                raise SetupError('zstd could not decompress the export (exit %d): damaged or truncated%s' % (z.returncode, said and ' (zstd: %s)' % said))
            prov['created_empty_dirs'] = rep.get('created_empty_dirs', 0)
            with ui.stage('Seal') as stg:
                t = time.monotonic()
                digest, record, m, bl_src, bl_sha = seal_fast(staging, row, manifest, a.base_layer_module, stats=entry_stats)
                del manifest
                timings['seal'] = {'seconds': time.monotonic() - t}
                prov.update(sealed(digest, record, bl_src, bl_sha))
                stg.ok('receipt %s (this machine\'s)' % digest[:12])
            prov['disk'] = sampler.stop()
            sampler = None
            prov['timings'] = timings
            prov['total_seconds'] = time.monotonic() - t_start
            prov['finished_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            final = publish(cache, key, staging, prov)
            box2 = {}
            LAB2_VERIFY.update(run=lab2_verifier(m, bl_src, final, digest, box2), box=box2, root=str(final / 'RuntimeRoot'))
            start_lab2_check()
            with ui.stage('Runtime tools') as stg:
                try:
                    prov['runtime_tools'] = {'skipped': OWN_CACHE} if row.get('own_cache') else runtime_tools(row, tdir, {'source': 'frostline-export'}, final, digest)
                    stg.ok(OWN_CACHE if row.get('own_cache') else 'shared-cache builder and order files checked')
                except (SetupError, OSError, KeyError) as error:
                    prov['runtime_tools'] = {'error': str(error)}
                    stg.warn('not available (%s); apps launch without the shared cache' % str(error)[:100])
                atomic_write(rt / (key + '.setup.json'), json.dumps(prov, indent=1, sort_keys=True) + '\n')
            force_rmtree(work)
            with contextlib.suppress(OSError):
                (cache / 'work').rmdir()
            return prov
        except BaseException as error:
            if staging.exists():
                force_rmtree(staging)
            if work.exists():
                force_rmtree(work)
            if isinstance(error, FX.ExtractError) and 'does not match the pinned manifest' in str(error):
                raise SetupError('the export does not match the pinned manifest, refused (nothing was installed): %s' % error) from None
            if isinstance(error, FX.ExtractError):   # the stream ended early, or a write failed
                raise SetupError('the export file is truncated or damaged, refused (nothing was installed): %s' % error) from None
            raise
        finally:
            if z is not None:
                if z.poll() is None:
                    z.kill()
                    z.wait()
                z.stdout.close()
            if zlog is not None:
                zlog.close()
            if sampler is not None:
                sampler.stop()


# canon4.26 (canon/docs/SETUP.md, runtime image): the sealed RuntimeRoot as one reproducible, read-only squashfs image. `--export-image FILE`
# builds it from this machine's sealed layer with pinned mksquashfs flags (the same bytes on every host: MEASURED canon4.24,
# two VMs, one sha256); `--import-image FILE|-` hands its bytes to the kit's root mount helper, which hashes them while it
# writes STATE/images/KEY.sqsh (root-owned) and keeps the file only when it is the kit pin (stack/setup/images.json); the
# helper then mounts it (loop, ro) at cache/runtimes/KEY/RuntimeRoot. Setup seals the mounted tree here (one stat walk; the
# image's inode numbers come from the image, so the stat digest is the same on every host), and lab 2's verify, derive and
# the first launch follow as after a download. Nothing is unpacked: 8.65 GB on disk instead of 19.4 GB, and no 17 GB hash
# (the pinned image digest stands for it). Host-bound records (custody, views, verdicts, the shared cache) are made here.
# The image carries no runtime tools: launches run without the dyld shared cache.
IMAGE_PINS = SETUP_DATA / 'images.json'


def image_pin(key):
    try:
        pin = json.loads(IMAGE_PINS.read_text()).get('images', {}).get(key)
    except (OSError, ValueError):
        pin = None
    if not pin:
        raise SetupError('this kit pins no runtime image for %s (not pinned)' % key)
    return pin


def mount_helper(*args, stdin=None):
    home = os.environ.get('FROSTLINE_HOME')
    if not home:
        raise SetupError('runtime images need an installed kit (its root mount helper)')
    # the resolved kit (REVIEW-1430 F2): the sudo rules name kit directories, never the PREFIX link
    return subprocess.Popen(['sudo', '-n', '/usr/bin/python3', '-B', str(Path(os.path.realpath(home)) / 'stack/tools/frostline_mount.py')] + list(args),
                            stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def run_helper(*args):
    p = mount_helper(*args, stdin=subprocess.DEVNULL)
    out, err = p.communicate()
    if p.returncode:
        raise SetupError('the mount helper refused %s: %s' % (args[0], (err or out).decode(errors='replace').strip()[-300:]))
    return out.decode(errors='replace')


def is_mountpoint(path):
    with open('/proc/self/mountinfo') as f:
        return any(line.split()[4] == str(path) for line in f)


def image_layer(cache, key):
    """the layer directory whose RuntimeRoot is a mounted runtime image, mounting it again if needed (after a reboot
    without frostline-image.service), or None for an unpacked layer"""
    p = cache / 'runtimes' / (key + '.setup.json')
    try:
        prov = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if prov.get('pipeline') != 'image':
        return None
    root = cache / 'runtimes' / key / 'RuntimeRoot'
    if not is_mountpoint(root):
        run_helper('image-mount', key)
    return root


def export_image(a, ui):
    key, row = select(a)
    needs_manifest(row, '--export-image')
    cache = cache_root(a.cache_dir)
    layer = cache / 'runtimes' / key
    pin = image_pin(key)
    mk = shutil.which('mksquashfs')
    if not mk:
        raise SetupError('mksquashfs is missing (sudo apt-get install squashfs-tools)')
    t0 = time.monotonic()
    with cache_lock(cache):
        prov = json.loads((cache / 'runtimes' / (key + '.setup.json')).read_text()) if (cache / 'runtimes' / (key + '.setup.json')).is_file() else None
        if prov is None or not (layer / 'receipt.json').is_file() or sha_file(layer / 'receipt.json') != prov.get('receipt_sha256'):
            raise SetupError('nothing to export: iOS %s is not set up here (frostline setup)' % called(row))
        dest = Path(a.export_image).expanduser().resolve()
        tmp = dest.with_name('.%s.%d.part' % (dest.name, os.getpid()))
        jobs = a.jobs or max(1, len(os.sched_getaffinity(0)))
        ver = subprocess.run([mk, '-version'], capture_output=True, text=True).stdout.split('\n')[0].strip()
        with ui.stage('Build the runtime image') as stg:
            argv = [mk, str(layer / 'RuntimeRoot'), str(tmp), '-noappend', '-quiet', '-no-progress', '-processors', str(jobs)] + pin['mksquashfs_flags']
            p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            if p.returncode:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                raise SetupError('mksquashfs failed: ' + (p.stderr or p.stdout)[-400:])
            build_s = time.monotonic() - t0
            digest, n = sha_file(tmp), tmp.stat().st_size
            os.replace(tmp, dest)
            pinned = digest == pin['sha256'] and n == pin['bytes']
            (stg.ok if pinned else stg.warn)('%s, sha256 %s%s' % (_hb(n), digest[:12], ' = the kit pin' if pinned else
                                             ' differs from the kit pin (mksquashfs %s; pinned %s)' % (ver, pin.get('mksquashfs'))))
    return {'image': str(dest), 'bytes': n, 'sha256': digest, 'pinned': pinned, 'mksquashfs': ver,
            'build_seconds': round(build_s, 1), 'seconds': round(time.monotonic() - t0, 1)}


def run_import_image(a, ui):
    """frostline setup --import-image FILE|-: a kit-pinned runtime image -> this machine's sealed, mounted layer."""
    key, row = select(a)
    needs_manifest(row, '--import-image')
    cache = cache_root(a.cache_dir)
    min_free = int(a.min_free_gb * 1e9)
    pin = image_pin(key)
    rt = cache / 'runtimes'
    final = rt / key
    if cache.resolve() != (state_dir() / 'cache').resolve():
        raise SetupError('a runtime image is mounted only under $FROSTLINE_STATE/cache, not %s' % cache)
    src = a.import_image
    with cache_lock(cache):
        rt.mkdir(exist_ok=True)   # after cache_safe: nothing is made in a cache it refuses
        layer_root_private(rt)
        if final.exists() and not a.force:
            raise SetupError('iOS %s is already set up here; to replace it from the image: frostline setup --import-image %s --force'
                             % (called(row), shlex.quote(str(src))))
        t_start = time.monotonic()
        sampler = DiskSampler(cache)
        timings = {}
        prov = {'kind': 'frostline-setup', 'setup_version': VERSION, 'pipeline': 'image', 'key': key, 'build': row['build'],
                'version': row['version'], 'arch': row['arch'], 'platform': row['platform'], 'source': 'frostline-image',
                'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'host': os.uname().machine}
        manifest_wait = manifest_later(row)
        if final.exists() or (rt / (key + '.setup.json')).exists():
            with ui.stage('Remove the runtime that is set up here'):
                if (final / 'RuntimeRoot').is_dir() and is_mountpoint(final / 'RuntimeRoot'):
                    run_helper('image-umount', key)
                with contextlib.suppress(OSError):
                    (rt / (key + '.setup.json')).unlink()
                if final.exists():
                    force_rmtree(final)
        run_helper('image-remove', key)
        # the image, its derived trees (composed runtime 2.77 GB + 0.36 GB, MEASURED) and a first resource view (~0.5 GB)
        need(cache, pin['bytes'] + 3.7e9, min_free, 'the runtime image')
        published = False
        try:
            with ui.stage('Copy and check the image', pin['bytes'], 'bytes') as stg:
                t = time.monotonic()
                inp = sys.stdin.buffer if src == '-' else open(Path(src).expanduser(), 'rb')
                h = mount_helper('image-install', key, stdin=subprocess.PIPE)
                n = 0
                try:
                    while True:
                        b = inp.read(1 << 22)
                        if not b:
                            break
                        n += len(b)
                        h.stdin.write(b)
                        stg.progress(n, pin['bytes'], '')
                        if n > pin['bytes']:
                            break
                except BrokenPipeError:
                    pass
                finally:
                    with contextlib.suppress(OSError):
                        h.stdin.close()
                    if inp is not sys.stdin.buffer:
                        inp.close()
                out, err = h.stdout.read(), h.stderr.read()
                h.wait()
                if h.returncode:
                    raise SetupError('the image is not the one this kit pins, refused (nothing was installed): %s'
                                     % (err or out).decode(errors='replace').strip()[-300:])
                res = json.loads(out.decode().strip().splitlines()[-1])
                timings['copy'] = {'seconds': time.monotonic() - t, 'bytes': n}
                prov['image'] = {'path': res['path'], 'sha256': res['sha256'], 'bytes': res['bytes'], 'pinned': True}
                stg.ok('%s · sha256 = the kit pin (%s)' % (_hb(n), _ht(time.monotonic() - t)))
            with ui.stage('Mount the image') as stg:
                t = time.monotonic()
                final.mkdir(mode=0o755)
                (final / 'RuntimeRoot').mkdir(mode=0o755)
                run_helper('image-mount', key)
                if not is_mountpoint(final / 'RuntimeRoot'):
                    raise SetupError('the runtime image did not mount at %s' % (final / 'RuntimeRoot'))
                timings['mount'] = {'seconds': time.monotonic() - t}
                stg.ok('read-only at %s' % (final / 'RuntimeRoot'))
            manifest = manifest_wait()
            with ui.stage('Seal') as stg:
                t = time.monotonic()
                digest, record, m, bl_src, bl_sha = seal_fast(final, row, manifest, a.base_layer_module)
                del manifest
                timings['seal'] = {'seconds': time.monotonic() - t}
                prov.update(sealed(digest, record, bl_src, bl_sha))
                stg.ok('receipt %s (this machine\'s)' % digest[:12])
            layer_root_private(final)
            prov['runtime_tools'] = {'skipped': 'a runtime image carries no runtime tools: apps launch without the shared cache'}
            prov['disk'] = sampler.stop()
            sampler = None
            prov['timings'] = timings
            prov['total_seconds'] = time.monotonic() - t_start
            prov['finished_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            prov['path'] = str(final)
            atomic_write(rt / (key + '.setup.json'), json.dumps(prov, indent=1, sort_keys=True) + '\n')
            published = True
            box2 = {}
            LAB2_VERIFY.update(run=lab2_verifier(m, bl_src, final, digest, box2), box=box2, root=str(final / 'RuntimeRoot'))
            start_lab2_check()
            return prov
        finally:
            if not published:
                with contextlib.suppress(Exception):
                    if (final / 'RuntimeRoot').is_dir() and is_mountpoint(final / 'RuntimeRoot'):
                        run_helper('image-umount', key)
                    if final.exists():
                        force_rmtree(final)
                    run_helper('image-remove', key)
            if sampler is not None:
                sampler.stop()


def kick_shared_cache(layer):
    """canon4.24 (lab 3 v52 item 5): setup on an already set-up state (a kit upgrade that kept the core) starts the background
    shared-cache build for the kit's generation key (a build that finds its generation admits at once); without this the new key
    could stay unbuilt and every launch ran uncached."""
    home = os.environ.get('FROSTLINE_HOME')
    app = next((Path(layer) / 'RuntimeRoot/Applications' / p for p in PROBES
                if (Path(layer) / 'RuntimeRoot/Applications' / p / 'Info.plist').is_file()), None)
    if not home or app is None:
        return {'skipped': 'no kit home or probe app'}
    try:
        p = subprocess.run([sys.executable, '-B', str(Path(home) / 'stack/tools/frostline.py'), '_cache-kick', '--app', str(app)],
                           capture_output=True, text=True, env=dict(os.environ, FROSTLINE_OUTPUT='json'), timeout=60)
        said = json.loads(p.stdout.strip().splitlines()[-1])
        return said.get('shared_cache') or {k: said[k] for k in ('skipped',) if k in said} or {'error': said.get('message') or 'no answer'}
    except subprocess.TimeoutExpired:
        return {'state': 'unknown', 'note': 'the machine did not answer within 60 s; it is not known whether the build started'}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as e:
        return {'state': 'unknown', 'note': 'the request got no answer; it is not known whether the build started', 'detail': repr(e)[:200]}


# How root copies a runtime folder it is given: links as links, times and hard links kept; owner, group, xattrs, ACLs and file
# capabilities not (the files are the copier's, modes from its umask plus the source's execute bits; the seal sets the modes).
ROOT_COPY = ('-R', '-P', '--preserve=timestamps,links', '--reflink=auto')


def locate_import(src, row):
    """The runtime in what the user gave: a .dmg; a .simruntime, RuntimeRoot or a folder holding one; or a folder holding the
    runtime .dmg, such as the one `xcodebuild -downloadPlatform iOS -exportPath DIR` writes (Xcode 26.4 on: Restore/<n>.dmg)."""
    if src.is_file() and src.suffix == '.dmg':
        return src
    cands = [src, src / 'Contents/Resources/RuntimeRoot', src / 'RuntimeRoot']
    for parent, dirs, _ in os.walk(src):
        if parent.count(os.sep) - str(src).count(os.sep) > 5:
            dirs[:] = []
            continue
        for d in dirs:
            if d.endswith('.simruntime'):
                cands.append(Path(parent) / d / 'Contents/Resources/RuntimeRoot')
    for c in cands:
        sv = c / 'System/Library/CoreServices/SystemVersion.plist'
        if sv.is_file():
            v = plistlib.loads(sv.read_bytes())
            if v.get('ProductBuildVersion') != row['build']:
                raise SetupError('%s is build %s, not %s' % (c, v.get('ProductBuildVersion'), row['build']))
            return c
    dmgs = []
    for parent, dirs, files in os.walk(src) if src.is_dir() else ():
        if parent.count(os.sep) - str(src).count(os.sep) >= 3:
            dirs[:] = []
        dmgs += [Path(parent) / f for f in files if f.endswith('.dmg') and not os.path.islink(os.path.join(parent, f))]
    if dmgs:   # the export folder's other .dmg files are small; the runtime image is the large one
        return max(dmgs, key=lambda p: p.stat().st_size)
    raise SetupError('no %s RuntimeRoot, .simruntime or .dmg under %s' % (row['build'], src))


def ui_test_capability():
    """C148: implementation capability plus local prerequisites, without starting a session."""
    out = {'supported': True, 'version': 1, 'experimental': True, 'runner_assembly': True}
    missing = []
    try:
        machine = json.loads((state_dir() / 'machine.json').read_text())
        entry = machine.get('derived', {}).get('additions-xct', {})
        resources = Path(entry['path']) / 'resources/Developer'
        for rel in ('Library/Xcode/Agents/XCTRunner.app/XCTRunner',
                    'Library/Frameworks/XCTest.framework/XCTest',
                    'Library/Frameworks/XCUIAutomation.framework/XCUIAutomation',
                    'Library/PrivateFrameworks/XCTAutomationSupport.framework/XCTAutomationSupport'):
            if not (resources / rel).is_file():
                missing.append(rel)
    except (OSError, ValueError, KeyError):
        missing.append('derived XCTest platform')
    try:
        index = json.loads((Path(os.environ.get('FROSTLINE_HOME', '')) / 'prebuilt/index.json').read_text())
        for step in ('ax-systemwide-compile', 'ax-systemwide-link'):
            if not any(key.startswith(step + ' ') and value for key, value in index.items()):
                missing.append('prebuilt:' + step)
    except (OSError, ValueError):
        missing.append('native prebuilt index')
    out.update(ready=not missing, missing=missing)
    return out


ROOTS = 'root'   # the stage of a setup that root began and that an account cannot read
STOPPED_IN = {'stream': 'in the download', 'stream-apfs': 'in the download', 'extract': 'while it unpacked', 'seal': 'at its last step'}   # Work's stage, for a person


def left_by_root(key: str) -> bool:
    """On an installed machine: whether root's setup of KEY has a folder of its own yet, that is, it runs or was stopped. An account sees the folder in
    the store and cannot look into it."""
    from frostline_store import STATE_TARGET, store_dir, view_dir
    if str(state_dir()) != STATE_TARGET or os.geteuid() == 0:
        return False
    for place in (store_dir(), view_dir(store_dir(), os.geteuid())):   # a one-owner store itself is shut to the account
        with contextlib.suppress(OSError):
            if (place / 'cache/work' / key).is_dir():
                return True
    return False


def status(a):
    cache = cache_root(a.cache_dir)
    out = {'cache': str(cache), 'runtimes': {}, 'ui_tests': ui_test_capability()}
    for key in BUILDS:
        p = cache / 'runtimes' / (key + '.setup.json')
        w = cache / 'work' / key / 'state.json'
        e = {'installed': p.exists() and layer_dir(cache, key).exists(),
             'descriptor_status': STATUS[key]}
        if p.exists():
            prov = json.loads(p.read_text())
            e.update({k: prov.get(k) for k in ('receipt_sha256', 'entries', 'files', 'symlinks', 'complete', 'source',
                                               'finished_utc', 'path')})
            old = cache / 'runtimes' / key
            if not e['installed'] and old != layer_dir(cache, key) and old.is_dir():   # an earlier kit's folder for it
                e['old_folder'] = str(old)
            if e['installed'] and (a.verify or a.deep):
                m, _ = base_layer_module(a.base_layer_module)
                r = m.verify(layer_dir(cache, key), prov['receipt_sha256'], deep=a.deep)
                e['verified'] = {'ok': True, 'deep': r['deep_checked'], 'entries': r['entries_count']}
        if w.exists():
            e['in_progress_stage'] = json.loads(w.read_text()).get('stage')
        elif not e['installed'] and left_by_root(key):
            e['in_progress_stage'] = ROOTS
        if key not in OFFERED and not p.exists() and not e.get('in_progress_stage'):
            continue    # an opt-in or partial runtime nobody set up: not part of this machine's status
        out['runtimes'][key] = e
    # lab 3 v62 (L3-0342): the Xcode whose XCTest files `setup --derive` put in this state (machine.json is readable only by the
    # service user; tools such as the build stream's flb compare it with the Xcode their products were built with)
    try:
        m = json.loads((state_dir() / 'machine.json').read_text())
        x = ((m.get('derived') or {}).get('additions-xct') or {})
        out['xctest'] = dict({k: (x.get('xctest') or {}).get(k) for k in ('version', 'build', 'form', 'files')}, derived=True) \
            if x else {'derived': False}
    except FileNotFoundError:
        out['xctest'] = {'derived': False}
    except (OSError, ValueError) as e:
        out['xctest'] = {'derived': None, 'error': repr(e)[:200]}
    return out


INSTALLER = '/opt/frostline/install/install.sh'
XCODE_HINT = ("give the installer's option --xctest-platform the path of an Xcode.app that was copied from a Mac (26.6 or later), as root")
ERRORS = (   # SetupError text -> (what, why, next step; {cache} in its hint is the cache folder). COPY.md has the voice; every error names a way on.
    ("installed runtime's receipt changed", 'The iOS that is set up here was changed since.', None, Step('setup', '--force')),
    ('installed runtime is incomplete', 'The iOS that is set up here is not whole.', None, Step('setup', '--force')),
    ('set up by root, in the shared store', "On this installed box, the installer sets up the iOS runtime.", None,
     Step('bash', INSTALLER, '--yes', program='sudo', hint='it downloads the runtime; with --import and a file, or --import-from and a path, it takes yours')),
    ('does not trust the cache', 'Setup does not trust this cache: another account can change it.', None,
     Step(hint='remove {cache} and run setup again, or give setup --cache-dir a new folder that only you can write')),
    # canon4.24: --import refusals (before 'sha256' and 'needs ': the export's own words)
    ('the export', "That export file can't be used here.", None, Step('setup', hint='it downloads from Apple instead')),
    ('export file', "That export file can't be used here.", None, Step('setup', hint='it downloads from Apple instead')),
    ('zstd is missing', 'zstd is not installed.', None, Step('apt-get', 'install', 'zstd', program='sudo')),
    # canon4.26: runtime images
    ('mksquashfs is missing', 'squashfs-tools is not installed.', None, Step('apt-get', 'install', 'squashfs-tools', program='sudo')),
    ('not the one this kit pins', "That runtime image can't be used here.", None,
     Step('setup', hint='or make the image with setup --export-image on a set-up machine with this kit')),
    ('pins no runtime image', 'This kit has no runtime image pin.', None, Step('setup', hint='it downloads from Apple instead')),
    ('mount helper refused', 'The runtime image could not be mounted.', None, Step('doctor')),
    ('nothing to export', 'There is no runtime to export on this machine.', None, Step('setup')),
    # lab 4 L4-0189: a path with no simulator platform inside (before 'needs ')
    ('holds no iPhoneSimulator platform', "That folder isn't an Xcode with the iOS simulator platform.", None,
     Step('setup', '--help', hint=XCODE_HINT)),
    # lab 3 0231: before 'needs ' (disk); a wrong Xcode is not a disk problem
    ('XCTest files this kit pins', "Those aren't the XCTest files of Xcode 26.6 (17F113).",
     None, Step('setup', '--help', hint=XCODE_HINT)),
    ('this kit takes the iOS runtime only', 'This kit sets up the iOS runtime only from your own copy.', None,
     Step('setup', '--help', hint='setup --import-from takes your own copy; docs/install.md "Bring your own runtime" has the Mac steps')),
    ('differs from the iOS', "Your runtime copy isn't the one this kit was tested with.", None,
     Step('setup', '--help', hint="copy it again from Apple's .dmg, or with tar; then setup --force --import-from takes the new copy")),
    ('could not prepare pinned setup tool', "A pinned setup tool couldn't be prepared.", None,
     Step('setup', '--help', hint='for a setup without the network, --tools-dir takes the folder with the tool; the message has its path')),
    ('needs ', 'Not enough free disk space.', None, Step('-h', program='df', hint='free some space on the disk of {cache}, or give setup --cache-dir a folder on a bigger one')),
    ('sha256', "The download didn't match Apple's published checksum.",
     'Nothing was installed. This is usually a damaged transfer.', Step('setup', '--force')),
    ('another frostline setup holds', 'Another frostline setup is already running.', None,
     Step('setup', '--status', hint='wait for it to finish')),
    ('verification failed', "Some unpacked files didn't match Apple's manifest.",
     'Nothing was installed. The details are in the log.', Step('setup', '--force')),
    ('derive failed', "Preparing this machine's launch inputs failed.", None,
     Step('bash', INSTALLER, '--yes', program='sudo', hint='with --xctest-platform and its folder for XCTest')),
    ('not pinned', 'That iOS build is not one this kit knows.', None, Step('setup', '--list')),
)


NEEDS = re.compile(r'needs ([\d.]+) GB with ([\d.]+) GB kept free')   # need()
COPY_IS_WRONG = re.compile(r'differs from the iOS|DMG size \d+ differs| is build \S+, not |^no \S+ RuntimeRoot, ')   # what is wrong is what the person gave


def step_beside(step: Step, msg: str, row: dict, a: argparse.Namespace) -> Step:
    """STEP, the way on after a failure, for a runtime beside the default: every row of ERRORS that says `frostline setup` or the installer is
    about the default one, and would set that up or answer that it is there"""
    if room := NEEDS.search(msg):
        return make_room(float(room[1]) + float(room[2]), once_more(row, a))
    if 'installed runtime' in msg:   # it is there and broken: without the word it would be left as it is
        a = argparse.Namespace(**dict(vars(a), force=True))
    if COPY_IS_WRONG.search(msg):   # the same copy would be refused again
        return Step(*(again := once_more(row, argparse.Namespace(**dict(vars(a), import_from=None)))).commands[0][1:], program=again.commands[0][0],
                    hint=f"it downloads iOS {called(row)} ({row['build']}) from Apple; with --import-from it takes a new copy of yours")
    words = step.commands[0] if step.commands else []
    if (words[:2] != ['frostline', 'setup'] and INSTALLER not in words) or words[2:3] in (['--list'], ['--status']) or IMPORT_ONLY in msg:
        return step
    again = once_more(row, a)
    return Step(*again.commands[0][1:], program=again.commands[0][0], hint='' if words[2:3] == ['--help'] or INSTALLER in words else step.hint,
                ways=[Step(*w[1:], program=w[0]) for w in step.commands[1:]])


def explain(msg: str, cache: object, beside: Callable[[Step, str], Step] | None = None) -> tuple[str, str | None, dict[str, Any]]:
    """(what, why, the next step's next, hint and or) for a SetupError. BESIDE puts in the step for a runtime beside the default (step_beside)"""
    rows = ERRORS
    if (HERE / 'frostline_fetch.py').is_file():   # the download kit: the download route's own messages first
        import frostline_fetch
        rows = frostline_fetch.ERRORS + ERRORS
    for needle, what, why, step in rows:
        if needle in msg:
            said = (beside(step, msg) if beside else step).said()
            return what, why or msg, {**said, **({'hint': said['hint'].replace('{cache}', str(cache))} if 'hint' in said else {})}
    step = Step('setup', '-v', ways=[Step('doctor')])
    return 'Setup stopped: ' + msg, None, {**(beside(step, msg) if beside else step).said()}


def state_dir():
    return Path(os.environ.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline'))


def derive_stale(key: str = DEFAULT_KEY):
    """machine.json (or its runtimes[key], an opt-in runtime) missing, or derived for another kit (a kit update): derive again. An opt-in
    runtime also when the default one was given an Xcode since: its XCTest files are those (frostline_derive.py)."""
    home = os.environ.get('FROSTLINE_HOME')
    if not home:
        return False
    try:
        m = json.loads((state_dir() / 'machine.json').read_text())
        tree = (m.get('derived') or {}).get('additions-xct') or {}
        given = tree.get('receipt_sha256')
        m = m if key == DEFAULT_KEY else (m.get('runtimes') or {}).get(key) or {}
        had = m.get('xctest_from', given)
        if had != given:
            import frostline_derive
            # None: that derive found the files damaged and said so. Until somebody gives an Xcode again the next one would find the same
            if had is not None or frostline_derive.xctest_given(tree):
                return True
        kf = json.loads((Path(home) / 'stack/KIT-FILES.json').read_text())
        return m.get('kit_recipe_sha256') != kf.get('content_sha256')
    except (OSError, ValueError):
        return True


def refresh_base_layer_custody():
    """tooling r32: refresh the installed kit's base-layer custody record at install/derive time so the first launch after a
    kit upgrade gets a fresh custody hit instead of running base_layer_cache.py fingerprint during the launch. Safe no-op
    when not an installed kit, no runtime is recorded in machine.json, or custody is already valid and fresh."""
    home = os.environ.get('FROSTLINE_HOME')
    if not home:
        return {'skipped': 'not an installed kit'}
    if builder_uid() != os.geteuid():   # a one-owner store: root's record would be of files that are the account's
        return {'skipped': 'the account it belongs to does this itself, next'}
    launch_module = HERE.parents[1] / 'frostline/runtime/ui-runtime-inputs/base_layer.py'
    if not launch_module.is_file():
        return {'skipped': 'launch base_layer.py not found'}
    try:
        m = json.loads((state_dir() / 'machine.json').read_text())
        rb = m.get('runtime_base') or {}
        rb_path, rb_receipt = rb.get('path'), rb.get('receipt_sha256')
    except (OSError, ValueError):
        return {'skipped': 'no machine.json'}
    if not rb_path or not rb_receipt or not Path(rb_path).is_dir():
        return {'skipped': 'no sealed runtime base layer'}
    lc = launch_layer_cache(launch_module)
    if isinstance(lc, str):
        return {'skipped': lc}
    blc, cache_dir, verdict_dir, guest_roots = lc
    # If custody is already valid (matching receipt, current kit's module digests, directory identities) and fresh, do nothing.
    force_full = False
    verdicts = blc._verdicts_module()
    refused = [r for r in (verdicts.protected(p, guest_roots) for p in (rb_path, cache_dir, verdict_dir)) if r]
    if refused:
        return {'skipped': 'refused: ' + '; '.join(refused)}
    cpath = blc._custody_path(verdict_dir, rb_receipt)
    spec = importlib.util.spec_from_file_location('runtime_base_layer_refresh', launch_module)
    bl_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bl_mod)
    mods = blc.custody_modules(bl_mod, launch_module, rb_path)   # #1255 review R6: the identity the custody writer stores
    try:
        rec = blc._load(cpath) if cpath.is_file() else None
    except (OSError, EOFError, ValueError, TypeError):
        rec = None
    if (isinstance(rec, dict) and rec.get('receipt') == rb_receipt and tuple(rec.get('modules', ())) == mods
            and rec.get('identities') == blc._custody_identities(rb_path)):
        age_s = time.time() - rec.get('established', 0)
        recheck_s = float(os.environ.get('FROSTLINE_CUSTODY_RECHECK_S', blc.CUSTODY_RECHECK_S))
        vpath = Path(cache_dir) / (str(rec.get('key', '')) + '.verify')
        if vpath.is_file() and vpath.with_suffix('.entries').is_file():
            if recheck_s > 0 and 0 <= age_s < recheck_s and not rec.get('inconclusive'):
                return {'state': 'fresh', 'age_s': round(age_s, 1)}
            # Stale or inconclusive: confirm synchronously at low priority here at install time (no detached thread).
            t0 = time.monotonic()
            fp, n = blc.fingerprint(rb_path, processes=1, nice=19, ionice_idle=True)
            if fp == rec['fingerprint']:
                blc._store(cpath, dict({k: v for k, v in rec.items() if k != 'inconclusive'}, established=time.time()))
                return {'state': 'confirmed', 'seconds': round(time.monotonic() - t0, 2), 'entries': n}
            # Full fingerprint disagreed: drop custody, record revocation, and force a full base_layer.verify below
            # (never reusing any fast seal or rotating slice, and propagating any verification failure).
            try:
                os.unlink(cpath)
            except OSError:
                pass
            try:
                blc._store(cpath.with_suffix('.revoked'), {'at': time.time(), 'expected': rec['fingerprint'], 'found': fp})
            except OSError:
                pass
            force_full = True
    _, info = blc.custody_verify(bl_mod, launch_module, rb_path, rb_receipt, cache_dir, verdict_dir, guest_roots,
                                 force_full=force_full)
    return {k: info.get(k) for k in ('cache', 'custody', 'seconds', 'custody_fingerprint_s')}


def main(argv=None):
    os.umask(os.umask(0o022) | 0o022)   # nothing setup makes is writable by group or others (cache_safe refuses that)
    ap = argparse.ArgumentParser(
        prog='frostline setup', formatter_class=argparse.RawDescriptionHelpFormatter,
        description='Get the iOS 26.5 simulator runtime from Apple, check every file, and prepare this machine to run apps.',
        epilog='examples:\n'
               '  frostline setup                 download, check and prepare (about 12 min on a 4-CPU VM)\n'
               '  frostline setup --status        what is installed\n'
               '  frostline setup --verify --deep  re-check every file of the installed runtime\n'
               '  frostline setup --json          one JSON object on stdout, plain progress on stderr (CI, agents)\n'
               '  frostline setup --import-from ~/Downloads/iOS_26.5.dmg   use a runtime you already have\n'
               '  frostline setup --runtime 27.2   iOS 27.2 (early) too, beside iOS 26.5 (23 GB more)\n'
               '  frostline setup --runtime 27.2 --remove   take it off again\n'
               '  frostline setup --export /data/fl-state.zst   one file with this machine\'s prepared runtime\n'
               '  ssh a cat /data/fl-state.zst | frostline setup --import -   set up from it (no download)\n')
    ap.add_argument('--build', help=argparse.SUPPRESS)   # omitted: the descriptor default (#1255 review R5)
    ap.add_argument('--arch', help=argparse.SUPPRESS)
    ap.add_argument('--key', metavar='VERSION', help=argparse.SUPPRESS)   # a runtime beside the default: its version, build or setup key (runtime_named)
    ap.add_argument('--runtime', metavar='VERSION', help='another iOS beside iOS 26.5, for example 27.2, which is early (--list names them); then: frostline up APP --runtime VERSION')
    ap.add_argument('--remove', action='store_true', help='with --runtime VERSION: take that iOS off this machine again, and what a download of it that was cut off left. Your apps, their data and iOS 26.5 stay')
    ap.add_argument('--cache-dir', help='where the runtime lives (default $FROSTLINE_STATE/cache on an installed box)')
    ap.add_argument('--tools-dir', help=argparse.SUPPRESS)
    ap.add_argument('--import-from', help='an existing runtime: .simruntime, RuntimeRoot or an Xcode .dmg (no download)')
    ap.add_argument('--export', dest='export_state', metavar='FILE', help='write this machine\'s prepared runtime '
                    'to FILE (zstd; - for stdout) for --import on another machine')
    ap.add_argument('--import', dest='import_state', metavar='FILE', help='set up from a --export FILE (- for '
                    'stdin) instead of downloading; every file is checked against the pinned manifest again')
    ap.add_argument('--keep-archive', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--keep-work', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--force', action='store_true', help='set the runtime up again even if one is installed')
    ap.add_argument('--export-image', metavar='FILE', help='write this machine\'s sealed runtime as the kit-pinned '
                    'read-only squashfs image (needs squashfs-tools), for setting up CI hosts')
    # Hidden lab flags (they keep working): --import-image (a runtime image), --runtime-tools*, --runtime-layer, --prewarm-*.
    ap.add_argument('--import-image', metavar='FILE', help=argparse.SUPPRESS)
    ap.add_argument('--min-free-gb', type=float, default=None, help='never leave less than this free (default 10; 1 to import an image)')
    ap.add_argument('--jobs', type=int, help=argparse.SUPPRESS)
    ap.add_argument('--connections', type=int, default=4, help=argparse.SUPPRESS)
    ap.add_argument('--base-layer-module', help=argparse.SUPPRESS)
    ap.add_argument('--list', action='store_true', help='iOS builds this kit can set up')
    ap.add_argument('--status', action='store_true', help='what is installed or in progress')
    ap.add_argument('--verify', action='store_true', help='re-check the installed runtime (file metadata)')
    ap.add_argument('--deep', action='store_true', help='with --verify: re-hash every file (slow)')
    ap.add_argument('--fetch-tools', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--json', action='store_true', help='print one JSON object on stdout (default when stdout is not a terminal)')
    ap.add_argument('-v', '--verbose', action='store_true', help='show every step')
    ap.add_argument('-q', '--quiet', action='store_true', help='print only the result and errors')
    ap.add_argument('-y', '--yes', action='store_true', help='never ask (setup asks nothing today; accepted for scripts)')
    ap.add_argument('--runtime-tools', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--runtime-tools-dmg', help=argparse.SUPPRESS)
    ap.add_argument('--runtime-layer', help=argparse.SUPPRESS)
    ap.add_argument('--no-prewarm', action='store_true', help="skip the first launch that does this machine's one-time work. The first start of an app then does it: it reads all of iOS once, about 30 s, and again at each start until an app without saved data was started")
    ap.add_argument('--prewarm-app', action='append', default=[], help=argparse.SUPPRESS)
    ap.add_argument('--prewarm-variant', default='', help=argparse.SUPPRESS)
    ap.add_argument('--log', help='write the full log here (default $FROSTLINE_STATE/logs/setup-TIME.log)')
    ap.add_argument('--derive', action='store_true', help='only (re)build the launch inputs from the installed runtime')
    ap.add_argument('--maps', action='store_true', help="get what Apple's maps need for every app on this machine anew (about 50 MB); setup does it once by itself")
    ap.add_argument('--refresh-custody', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--xctest-platform', help='your Xcode (26.6 or later), copied from a Mac: Xcode.app, or its iPhoneSimulator.platform '
                    '(or that platform\'s Developer folder); only frostline test needs it')
    a = ap.parse_args(argv)
    if a.min_free_gb is None:   # canon4.26: an image import fits a 14 GB CI disk (SETUP.md)
        a.min_free_gb = 1.0 if a.import_image else 10.0
    sys.path.insert(0, str(HERE))
    import frostline_ui as U
    cache = cache_root(a.cache_dir)
    logs = state_dir() / 'logs' if os.environ.get('FROSTLINE_HOME') else cache / 'logs'
    log_path = a.log or str(logs / ('setup-%s.log' % time.strftime('%Y%m%d-%H%M%S')))
    plain_cmd = a.list or a.status or a.verify or a.deep or a.fetch_tools or a.export_state or a.export_image
    out = sys.stderr if a.export_state == '-' else None   # canon4.24: stdout carries the export itself
    try:
        ui = U.UI(json_out=True if a.json else None, verbose=a.verbose, quiet=a.quiet, log_path=None if plain_cmd else log_path, out=out)
    except OSError:
        ui = U.UI(json_out=True if a.json else None, verbose=a.verbose, quiet=a.quiet, out=out)
    named: dict | None = None   # the runtime beside the default that this call is about
    try:
        if a.runtime is not None:
            if a.key is not None and runtime_named(a.key) != runtime_named(a.runtime):
                raise SetupError(f'--runtime {a.runtime} and --key {a.key} name two runtimes, and setup takes one: leave one of them out')
            a.key = a.runtime
        if a.key is not None:
            a.key = runtime_named(a.key)
            named = BUILDS[a.key] if a.key != DEFAULT_KEY else None
        if a.list:
            res = list_rows()
            ui.result(res, ['%s  iOS %s (%s) %s · %s%s%s' % (k, called(v), v['build'], v['arch'],
                                                         '%s download' % _hb(v['archive_bytes']) if v['archive_bytes'] else 'import only',
                                                                     '' if v['status'] == 'complete' else ' · %s: --runtime %s' % (v.get('note') or EARLY, called(v)),
                                                                     '' if v['available'] else ' · not in this kit')
                            for k, v in res.items()])
            return 0
        if a.status or a.verify or a.deep:
            res = status(a)
            lines = []
            for k, e in res['runtimes'].items():
                if e.get('installed'):
                    lines.append('%s iOS %s is installed  (%s files, receipt %s)' % (
                        ui.mark('ok'), called(BUILDS[k]), '{:,}'.format(e.get('files') or 0), (e.get('receipt_sha256') or '')[:12]))
                    if e.get('verified'):
                        lines.append('  checked %s entries%s' % ('{:,}'.format(e['verified']['entries']), ', every file re-hashed' if e['verified']['deep'] else ''))
                elif e.get('in_progress_stage') == ROOTS:
                    lines.append(f"{ui.mark('warn')} iOS {called(BUILDS[k])}: its setup is not through yet. If nobody runs it any more, "
                                 f"frostline setup{'' if k == DEFAULT_KEY else ' --runtime ' + called(BUILDS[k])} says how it goes on.")
                elif e.get('in_progress_stage'):
                    lines.append('%s iOS %s: setup stopped %s. Run frostline setup%s to continue.' % (
                        ui.mark('warn'), called(BUILDS[k]), STOPPED_IN.get(e['in_progress_stage'], 'before it was through'), '' if k == DEFAULT_KEY else ' --runtime ' + called(BUILDS[k])))
                elif e.get('old_folder'):
                    lines.append(f"{ui.mark('warn')} iOS {called(BUILDS[k])} lies where an earlier Frostline put it, and this one cannot use it there. "
                                 f"Run: frostline setup --runtime {k}, then remove {e['old_folder']}")
                else:
                    lines.append('%s iOS %s is not installed. Run: frostline setup' % (ui.mark('dot'), called(BUILDS[k])))
            x = res.get('xctest') or {}
            if x.get('derived'):   # lab 3 v62 (L3-0342)
                lines.append('%s XCTest files of Xcode %s (%s), %s' % (ui.mark('ok'), x.get('version'), x.get('build'), x.get('form')))
            elif x.get('derived') is False:
                lines.append('%s no XCTest files (frostline test needs: sudo bash /opt/frostline/install/install.sh --yes --xctest-platform DIR)' % ui.mark('dot'))
            ui.result(res, lines)
            return 0
        if a.remove:
            if named is None:
                raise Told('--remove needs the iOS that is to go, with --runtime.', f"iOS {BUILDS[DEFAULT_KEY]['version']} is the one that every install has, and it goes with Frostline itself.",
                           Step('setup', '--status', hint='it names what is set up here'))
            if installer_command() and (files_of(cache, a.key) or machine_names(a.key)):
                raise Told(f"Only root takes iOS {called(named)} off this machine.", 'Every account here reads one shared store, and only root writes it.', remove_command(named))
            res = remove_beside(cache, a.key, named, ui)
            ui.result(res, f"{ui.mark('ok')} iOS {called(named)} is off this machine. Your apps and their data are as they were." if res['removed'] else
                      f"{ui.mark('ok')} iOS {called(named)} is not set up here. Nothing to remove.")
            return 0
        if a.runtime_tools:   # lab 4 L4-0066 (canon4.12 port)
            key, row = select(a)
            layer = Path(a.runtime_layer) if a.runtime_layer else layer_dir(cache, key)
            if not a.runtime_tools_dmg:
                raise SetupError('--runtime-tools needs --runtime-tools-dmg (a fresh setup keeps the tools itself)')
            with cache_lock(cache):   # 7-Zip from cache/tools, the tools into runtimes/ (SEC-2838 R2)
                receipt_sha = sha_file(layer / 'receipt.json')
                work = Path(tempfile.mkdtemp(prefix='.frostline-tools-', dir=str(layer.parent)))
                try:
                    extracted, meta = extract_runtime_tools(row, tools(cache, a.tools_dir)['7zip'], a.runtime_tools_dmg, work, layer.parent)
                    res = runtime_tools(row, extracted, meta, layer, receipt_sha)
                finally:
                    force_rmtree(work)
            ui.result(res, '%s Runtime tools ready: %s' % (ui.mark('ok'), res.get('path')))
            return 0
        if a.fetch_tools:
            row = BUILDS[DEFAULT_KEY]
            with cache_lock(cache):   # downloads into cache/tools (SEC-2838 R2)
                res = {n: str(p) for n, p in (_fetch(row).download_tools if row['download'] else tools)(cache, a.tools_dir).items()}
            ui.result(res, ['%s  %s' % (n, p) for n, p in res.items()])
            return 0
        if a.export_state:   # canon4.24
            res = export_state(a, ui)
            ui.result(res, '%s Exported to %s (%s) in %s. On the other machine: frostline setup --import FILE' % (
                ui.mark('ok'), res['export'], _hb(res.get('bytes') or 0), _ht(res['seconds'])))
            return 0
        if a.export_image:   # canon4.26
            res = export_image(a, ui)
            ui.result(res, '%s Runtime image %s (%s, sha256 %s%s) in %s. On a CI host: frostline setup --import-image FILE' % (
                ui.mark('ok' if res['pinned'] else 'warn'), res['image'], _hb(res['bytes']), res['sha256'][:12],
                '' if res['pinned'] else ', NOT the kit pin: --import-image refuses it', _ht(res['seconds'])))
            return 0
        if a.maps:
            key, _ = select(a)
            if not (layer_dir(cache, key) / 'receipt.json').is_file():
                raise SetupError('set iOS up first: frostline setup')
            res = first_maps(a, ui, key)
            ui.result(res, f"{ui.mark('ok')} The maps in your apps start with them from now on." if res.get('ok') else f"{ui.mark('warn')} {MAPS_LATER}")
            return 0 if res.get('ok') else 1
        if a.refresh_custody:
            res = refresh_base_layer_custody()
            ui.result(res, '%s Base-layer custody: %s.' % (ui.mark('ok'), res.get('state') or res.get('custody') or res.get('skipped')))
            return 0
        if a.derive:
            if data_only(key := select(a)[0]):
                raise SetupError(f'{key} is a partial runtime: data only, the kit derives no launch inputs for it')
            if key != DEFAULT_KEY and installer_command():
                raise roots_work(BUILDS[key], a)
            res = derive_with_progress(a, ui, key)
            if key == DEFAULT_KEY and (others := derive_beside(a, ui)):
                res['beside'] = others
            res['views_gc'] = gc_views_after_derive(res)   # canon4.34
            res['base_layer_custody'] = refresh_base_layer_custody()
            ui.result(res, '%s Launch inputs ready.' % ui.mark('ok'))
            return 0
        key, row = select(a)
        installed = layer_dir(cache, key).exists() and (cache / 'runtimes' / (key + '.setup.json')).exists()
        beside = key != DEFAULT_KEY   # a runtime somebody asked for by name, set up beside the default one
        if beside and not installed and not a.import_state:
            require_available(row)
            if not (cache / 'work' / key / 'state.json').exists():   # one that goes on where it stopped has part of its room already
                room_beside(row, cache, a.min_free_gb, ui, bool(a.import_from))
        if beside and installer_command() and (not installed or a.force or (not data_only(key) and derive_stale(key))) and not (a.import_state or a.import_image):
            raise roots_work(row, a)
        if (not installed or a.force or a.import_state or a.import_from) and not a.import_image and (installer := installer_command()):
            raise SetupError(f'on this installed box the iOS runtime is set up by root, in the shared store every account reads: run {installer} '
                             '--import FILE (a frostline setup --export file), --import-from PATH (the runtime you got from Apple), or neither to download it')
        if not installed or a.force or a.import_state:
            require_available(row)
        if installed:
            image_layer(cache, key)   # canon4.26: an image-backed layer is mounted again (no frostline-image.service)
        partial = data_only(key)
        if partial and (not installed or a.force):   # before the first byte is fetched, also where the intro is not shown (--json)
            ui.say(f"{ui.mark('warn')} iOS {called(row)} is only {DATA_ONLY}. For a runtime that starts apps: frostline setup")
        if not installed and not a.import_from and not a.import_state and not a.import_image and row['download']:
            ui.intro(f"{'This gets' if beside else 'Frostline needs'} Apple's iOS {called(row)} simulator runtime ({_hb(row['archive_bytes'])}). It comes straight from Apple, anonymously:\n"
                     f"no Apple ID, nothing uploaded. Every file is checked {'against a pinned manifest' if has_manifest(row) else 'by its pinned fingerprint'}.")
        if a.import_image:   # canon4.26: a kit-pinned runtime image (SETUP.md)
            prov = run_import_image(a, ui)
        elif installed and not a.force:   # set up already, by whichever route: nothing to fetch or import (an update's --import)
            prov = already_set_up(cache, key, row, ui)
        elif a.import_state:   # canon4.24: a --export file from another machine
            prov = run_import(a, ui)
        elif a.import_from:
            with ui.stage('Unpack, check and seal your copy'):
                prov = run_setup(a)
        else:
            F = _fetch(row)
            try:
                prov = F.run_setup_stream(a, ui)
            except F.Fallback as e:
                ui.detail('file path: %s' % e)
                with ui.stage('Download, unpack and check, one after the other'):
                    prov = run_setup(a)
        res = {k: prov.get(k) for k in ('key', 'path', 'receipt_sha256', 'entries', 'files', 'symlinks', 'complete', 'total_seconds',
                                        'disk', 'source', 'pipeline', 'route', 'timings', 'already')}
        # canon4.15: lab 2's sealed-layer check (metadata walk + base_layer.verify, read-only) runs beside the derive (also
        # read-only on the layer); its stage reports when both are done
        start_lab2_check()   # canon4.23: normally already running since the publish (run_setup_stream)
        chk = LAB2_VERIFY.get('chk', {})
        res['descriptor_status'] = STATUS[key]
        if partial:   # #1255 review R4: the layer is data; derive, views and prewarm stay on the launch runtime
            res['note'] = DATA_ONLY
            res['derive'] = res['views_gc'] = {'skipped': 'partial runtime: data only, the launch generation is unchanged'}
        else:
            res['derive'] = derive_with_progress(a, ui, key) if (not prov.get('already') or a.force or derive_stale(key)) \
                else {'skipped': 'already derived'}
            if not beside and 'skipped' not in res['derive'] and (others := derive_beside(a, ui)):
                res['beside'] = others
            res['views_gc'] = gc_views_after_derive(res['derive'])   # canon4.34
        if LAB2_VERIFY.get('run'):
            with ui.stage('Check the sealed runtime', expect=60) as stg:
                t = LAB2_VERIFY['t0']
                LAB2_VERIFY['thread'].join()
                if chk.get('error'):
                    raise SetupError('the sealed-layer check failed: %s' % chk['error'])
                n = chk.get('n') or 0
                res['metadata_warm'] = {'entries': n, 'seconds': chk.get('warm_s'), 'verify_done_s': chk.get('verify_done_s'),
                                        'running': 'n' not in chk and not chk.get('warm_error')}
                b = LAB2_VERIFY['box']
                if b.get('error'):
                    raise SetupError('base_layer.verify refused the sealed layer: %s' % b['error'])
                res['lab2_verify'] = {'seconds': round(b['seconds'], 1), 'launch_cache': b.get('cache')}   # canon4.23
                stg.ok(('{:,} entries in {}'.format(n, _ht(time.monotonic() - t))) if n else
                       ('base layer verified in {}'.format(_ht(time.monotonic() - t))))
        else:
            with ui.stage('Fingerprint the runtime for launches', expect=25) as stg:
                res['base_layer_custody'] = refresh_base_layer_custody()
                bc = res['base_layer_custody'] or {}
                stg.ok(('skipped: ' + str(bc['skipped'])[:80]) if bc.get('skipped') else None)
        # canon4.12 r5: an already set-up runtime is prewarmed again when the kit's core changed since the last prewarm (the
        # shared cache holds the core's own libraries: lab 4 turn 12 measured a cache refusal on the first launch of a new core)
        # canon4.34 r8: and when this kit has not been prewarmed on this box (_prewarm_kits: a new runtime receipt, a new store key)
        _, core_now, core_last = _prewarm_core()
        kit_now, kits_done = _prewarm_kits()
        res['prewarm'] = {'skipped': STATUS[key] + ' runtime: not prewarmed'} if partial else \
            first_starts_beside(a, ui, key).get(key) or {'skipped': 'not needed'} if beside else \
            prewarm(a, ui, prov.get('path') or str(layer_dir(cache, key))) if not prov.get('already') or a.force or \
            (core_now and core_now != core_last) or (kit_now and kit_now not in kits_done) else {'skipped': 'already set up'}
        if (res['prewarm'] or {}).get('skipped') == 'already set up':
            res['shared_cache'] = kick_shared_cache(prov.get('path') or str(layer_dir(cache, key)))   # canon4.24 (lab 3 v52)
        if not beside and (res['prewarm'].get('up') or {}).get('ok', True) and (others := first_starts_beside(a, ui)):
            res['prewarm_beside'] = others   # an update: each runtime that somebody set up beside the default is made ready with it
        if not partial and (res['prewarm'].get('up') or {}).get('ok', True):
            res['maps'] = first_maps(a, ui, key)
        res['seconds'] = round(ui.elapsed(), 1)
        res['log'] = ui.log_path
        prewarmed: dict[str, Any] = res['prewarm'] or {}
        shot = prewarmed.get('screenshot')
        uncached = cache_lines(res.get('shared_cache') or prewarmed.get('shared_cache'))
        if prov.get('already'):
            first = res['prewarm'] or {'skipped': 1}
            up = first.get('up')
            human = ['%s iOS %s is %s%s' % (ui.mark('ok'), called(row), DATA_ONLY if partial else 'set up',
                                            ('.' if uncached else '. Nothing to do.') if first.get('skipped') else
                                            ': first launch checked' if isinstance(up, dict) and up.get('ok') else ', but its first launch did not come up')]
            human += uncached
            human += [] if partial else first_app(row if beside else None)
        else:
            human = ['', '%s iOS %s is %s  %s' % (ui.mark('ok'), called(row), DATA_ONLY if partial else 'ready',
                                                  ui.c('2', '(%s)' % U.human_time(res['seconds']))),
                     '  {:,} files from Apple, every one checked.'.format(prov.get('files') or 0)]
            human += [f"  runtime: {prov['route']}"] if prov.get('route') else []
            if shot:
                human.append('  First screen: %s' % shot)
            human += uncached
            human += [] if partial else ['', *first_app(row if beside else None)]
        ui.result(res, human)
        return 0
    except SetupError as e:
        code = 3 if isinstance(e, InUse) else 2
        ui.fail(*(e.args if isinstance(e, Told) else explain(str(e), cache, named and (lambda step, msg: step_beside(step, msg, named, a)))))
        return code
    except KeyboardInterrupt:
        if named and a.remove:
            ui.fail('Removal stopped (Ctrl-C).', f"What is left of iOS {called(named)} goes with the same command.", {**remove_command(named).said()}, log=False)
            return 130
        ui.fail('Setup stopped (Ctrl-C).', 'Progress is kept.', {**(once_more(named, a) if named else Step('setup')).said()}, log=False)
        return 130


if __name__ == '__main__':
    sys.exit(main())
