"""frostline_config.py (canon4.11 H13): one resolver for the paths, the mode and the host resources of a frostline box.

Every tool (frostline, MCP, test, monitor, launch.py) asks this module instead of carrying its own lab defaults
(PATCH-AUDIT ranks 1 and 10: "resolve machine paths/config once"; "use the actual allowed host resources").

Mode
  installed  FROSTLINE_HOME = an unpacked kit (read-only code). Found from, in order: $FROSTLINE_HOME, the kit this file
             sits in (<kit>/stack/tools/frostline_config.py next to <kit>/KIT-MANIFEST.sha256), or /etc/frostline/home when
             this file is not part of the lab tree (a tool always belongs to the install it sits in).
             FROSTLINE_STATE (writable, 0700): $FROSTLINE_STATE, /etc/frostline/state, else ~/.local/state/frostline (the installer's and the core unit's folder, whatever XDG_STATE_HOME says).
  lab        no kit found and the Frostline main-lab tree exists (LAB_HOME). The lab keeps its historical state root.
  neither    a clear error naming what to set.

Host resources (all read from this process's view of the machine: online CPUs, sched affinity, the cgroup cpuset and
memory limit, MemTotal, the state file system):
  allowed_cpus()        online & affinity & cgroup cpuset
  app_cpus(tokens, caps) the CPUs the app, DisplayHost, daemons and helper steps run on (FROSTLINE_CPUS overrides);
                        caps = the launch core's capabilities (default: the recipe core's, digest-checked); at most
                        APP_CPU_CAP unless the core declares workloop-gate-handoff; token cpuall = no reservation;
                        reserved = FROSTLINE_RESERVED_CPUS, else the first RESERVE_ON_8 (2) on 8-15 allowed CPUs (an 8-CPU
                        box: 2-7), the first 4 on >= 16, the first one on 2-7, none on 1. FROSTLINE_RESERVE_ON_8=4 restores
                        the old 8-15 reservation (4-7 on an 8-CPU box).
  unit_memory_max()     the launch unit's resident backstop: FROSTLINE_MEMORY_MAX (bytes, or with a G suffix), else
                        min(20 GiB, available limit - 2 GiB headroom), at least 4 GiB.
  min_free_gb()         the free-space gate for a launch on the state file system: FROSTLINE_MIN_FREE_GB, else 50 on
                        the lab (lab rule), 10 in installed mode (a launch writes about 2-5 GB of prefix and runs).
"""
import functools
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from types import ModuleType

LAB_STATE = Path('/run/ios-linux-lab-1000')
LAB_HOME = LAB_STATE / 'frostline-canon3'
GIB = 1 << 30


def _etc(name):
    p = Path('/etc/frostline') / name
    try:
        v = p.read_text().strip()
        return v or None
    except (OSError, ValueError):   # SEC-3454 F3: text that is not UTF-8 reads as no setting
        return None


class Config:
    def __init__(self, installed, home, state, cache):
        self.installed, self.home, self.state, self.cache = installed, Path(home), Path(state), Path(cache)
        self.mode = 'installed' if installed else 'lab'
        self.stack = self.home / 'stack'
        # runs are state in installed mode (the kit is read-only); the lab keeps them in its stack
        self.runs = self.state / 'runs' if installed else self.stack / 'runs'
        self.agent = self.state / 'frostline-agent'
        self.apps = self.state / 'frostline-apps'   # staged app inputs (frostline up --app), both modes
        self.tmp = self.state / 'tmp'
        # canon4.11 (lab 4 L4-0049): launch caches, verdicts, the generation view and the DNS-SD template live outside every
        # root a launch grants its guest (run dirs, tmp, arm-dnssd, dn-*); FROSTLINE_STATE_DIR overrides
        self.protected = Path(os.environ.get('FROSTLINE_STATE_DIR') or (self.state / ('protected' if installed else 'frostline-state')))

    def as_dict(self):
        return {'mode': self.mode, 'home': str(self.home), 'state': str(self.state), 'cache': str(self.cache)}


def personal_state() -> str:
    """the account's own state folder: the one the installer makes and the core is started with"""
    return os.path.expanduser('~/.local/state/frostline')


# Whether a device has a localhost of its own when neither its launch nor its account says so: no, as in Apple's simulator, where an app's
# localhost is the developer's machine. The only line to change for another default (then harness/dev-launch-support.sh, whose device asks a
# server of this machine, gives its launches the token machinelocalhost).
OWN_LOCALHOST = False
OWN_LOCALHOST_FILE = '~/.config/frostline/own-localhost'   # it is there: every launch of the account has one


def account_own_localhost() -> bool:
    """whether the account asks for it for all its launches; a file that cannot be looked for counts as there"""
    try:
        os.lstat(os.path.expanduser(OWN_LOCALHOST_FILE))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return True


def own_localhost(tokens: Iterable[str]) -> bool:
    """whether the device of a launch with these variant tokens gets a localhost of its own (frostline_forward_lease.LocalWall): `up
    --own-localhost`, `up --machine-localhost`, then the account, then the default"""
    words = set(tokens)
    if words & {'ownlocalhost', 'machinelocalhost'}:
        return 'ownlocalhost' in words
    return OWN_LOCALHOST or account_own_localhost()


def resolve(export=True):
    env = os.environ
    home = env.get('FROSTLINE_HOME')
    here = Path(__file__).resolve()
    if not home:
        kit = here.parents[2]
        if (kit / 'KIT-MANIFEST.sha256').is_file():
            home = str(kit)
    if not home and not here.is_relative_to(LAB_HOME):   # the lab's own tools stay lab tools on a box that also has an install
        home = _etc('home')
    if home:
        # root ruling 9: an installed PREFIX is a link to the active versioned kit. The resolved kit is what this command,
        # and everything it starts (run.sh, launch.py, the device's supervisor), uses: a running device keeps the kit it
        # launched with across an upgrade, until its next launch.
        home = os.path.realpath(home)
        state = env.get('FROSTLINE_STATE') or _etc('state') or personal_state()
        cache = env.get('FROSTLINE_CACHE') or str(Path(state) / 'cache')
        cfg = Config(True, home, state, cache)
        if export:   # children (run.sh, launch.py, the runner) see the same resolution
            env['FROSTLINE_HOME'], env['FROSTLINE_STATE'], env['FROSTLINE_CACHE'] = home, state, cache
            env['FROSTLINE_STATE_DIR'] = str(cfg.protected)
        return cfg
    if (LAB_HOME / 'stack').is_dir():
        state = env.get('FROSTLINE_STATE') or str(LAB_STATE)
        cfg = Config(False, LAB_HOME, state, env.get('FROSTLINE_CACHE') or str(Path(state) / 'cache'))
        if export:
            env.setdefault('FROSTLINE_STATE_DIR', str(cfg.protected))
        return cfg
    raise SystemExit('frostline: no kit found. Install the kit with install.sh (it writes /etc/frostline/home), or set '
                     'FROSTLINE_HOME to the unpacked kit and FROSTLINE_STATE to a writable directory.')


# ------------------------------------------------------------------------------------------------ host resources
def cpu_set(text):
    out = set()
    for part in (text or '').split(','):
        part = part.strip()
        if not part:
            continue
        a, _, b = part.partition('-')
        out |= set(range(int(a), int(b or a) + 1))
    return out


CGROUP_ROOT = Path('/sys/fs/cgroup')


def _cgroup_dir():
    try:
        cg = Path('/proc/self/cgroup').read_text().strip().split('::')[-1]
        return Path(str(CGROUP_ROOT) + cg)
    except (OSError, IndexError):
        return None


def allowed_cpus():
    try:
        online = sorted(cpu_set(Path('/sys/devices/system/cpu/online').read_text()))
    except OSError:
        online = list(range(os.cpu_count() or 1))
    allowed = set(online)
    try:
        allowed &= set(os.sched_getaffinity(0))
    except OSError:
        pass
    d = _cgroup_dir()
    try:
        eff = d / 'cpuset.cpus.effective' if d else None
        if eff and eff.is_file() and eff.read_text().strip():
            allowed &= cpu_set(eff.read_text())
    except (OSError, ValueError):
        pass
    return sorted(allowed) or online


# lab 3 L3-0431: on 8-15 allowed CPUs reserve 2, not 4. MEASURED lab 3 (8 x Neoverse-N2, canon 4.37 core, single device, app
# CPUs 4-7 / 2-7 / 0-7): ui-tree p50 146/137/136 ms (max 496/417/418), type p50 801/746/777 ms (max 3460/951/851), Fox 2
# (SceneKit on Metal) 3.5/4.5/5.0 fps, Bevy 29.0/34.5/36.2 fps, bar 27/27 on each with launch p50 13.3/10.7/11.0 s,
# CompatProbe 90/90/90, 90/89/90, 90/90/89 with 0 faults. 2 stay reserved for the host (ssh, the agent, encoders).
# FROSTLINE_RESERVE_ON_8=4 is the kill switch; FROSTLINE_RESERVED_CPUS / FROSTLINE_CPUS / cpuall still win.
RESERVE_ON_8 = 2


def _reserve_on_8():
    try:
        n = int(os.environ.get('FROSTLINE_RESERVE_ON_8') or RESERVE_ON_8)
    except ValueError:
        n = RESERVE_ON_8
    return min(max(n, 0), 4)


APP_CPU_CAP = 4   # canon4.12 (lab 4 L4-0055) STOPGAP, see app_cpus: only for cores without workloop-gate-handoff (r5)


def core_capabilities(record=None, sha256=None):
    """canon4.12 r5: the capabilities of a core record whose digest matches (the recipe core when none is given); () otherwise."""
    import hashlib, json
    try:
        if record is None:
            core = json.loads((Path(__file__).resolve().parents[1] / 'core.json').read_text())['core']
            record, sha256 = core['path'], core['sha256']
        data = Path(record).read_bytes()
        if hashlib.sha256(data).hexdigest() != sha256:
            return ()
        return tuple(json.loads(data).get('capabilities') or ())
    except (OSError, KeyError, TypeError, ValueError):
        return ()


def app_cpus(tokens=(), caps=None):
    if os.environ.get('FROSTLINE_CPUS'):
        cpus = sorted(cpu_set(os.environ['FROSTLINE_CPUS']))
    else:
        online = allowed_cpus()
        if 'FROSTLINE_RESERVED_CPUS' in os.environ:
            reserved = cpu_set(os.environ['FROSTLINE_RESERVED_CPUS'])
        else:
            n = len(online)
            reserved = set(online[:4 if n >= 16 else _reserve_on_8()]) if n >= 8 else set(online[:1]) if n >= 2 else set()
        if 'cpuall' in tokens:   # lab 4 L4-0078: every allowed CPU (A/B, own box)
            reserved = set()
        cpus = [c for c in online if c not in reserved] or online
        # canon4.12 (lab 4 L4-0055) STOPGAP: at most APP_CPU_CAP CPUs for the app. canon4.11 capped only boxes with 8+
        # allowed CPUs, so a 5-7 CPU box gave the app 4-6. MEASURED on lab 4 (8 x Neoverse-N2): with 8 CPUs the app's main
        # thread stalled 1-16 s in 15 of 16 cold launches of one period (main dispatch queue port left undrained), none
        # with 4; 4 and 8 were equally fast otherwise. FROSTLINE_CPUS overrides.
        # canon4.12 r5: lab 4 L4-0079 found the race (the workloop native gate; D72). A core whose digest-checked record
        # declares workloop-gate-handoff gets every unreserved CPU; other cores (bisect variants, older kits) keep the cap.
        if 'workloop-gate-handoff' not in (core_capabilities() if caps is None else caps):
            cpus = cpus[:APP_CPU_CAP]
    if 'cpu45' in tokens:
        cpus = cpus[:2]
    return ','.join(map(str, cpus))


def _bytes(text):
    t = text.strip().upper()
    if t.endswith('G'):
        return int(float(t[:-1]) * GIB)
    return int(t)


DEVICE_SLICE = 'app-frostline.slice'   # runner/launch.py's: the slice every launch unit runs in


def _unit_cgroup_dir() -> Path | None:
    """The cgroup a launch unit is created under: `systemd-run --user` puts it in the caller's user manager (app.slice,
    in DEVICE_SLICE), not inside the cgroup of the process that asked. The core's unit has its own MemoryMax (3 GiB,
    its legacy process groups): a caller measured by its own cgroup read that as the host's limit and every launch unit got the
    4 GiB floor, which a shared-cache build for a new key outgrew (lab 2, 12-01: mldr killed at 4 GiB, install red)."""
    uid = os.geteuid()
    manager = CGROUP_ROOT / f'user.slice/user-{uid}.slice/user@{uid}.service/app.slice'
    devices = manager / DEVICE_SLICE   # launch.py DEVICE_SLICE: a bound the box set on the account's devices counts
    return devices if devices.is_dir() else manager if manager.is_dir() else _cgroup_dir()


def memory():
    total = None
    try:
        for line in Path('/proc/meminfo').read_text().splitlines():
            if line.startswith('MemTotal:'):
                total = int(line.split()[1]) * 1024
    except OSError:
        pass
    limit = None
    d = _unit_cgroup_dir()
    while d and d != CGROUP_ROOT.parent:
        try:
            v = (d / 'memory.max').read_text().strip()
            if v != 'max':
                limit = min(limit or int(v), int(v))
        except (OSError, ValueError):
            pass
        if d == CGROUP_ROOT:
            break
        d = d.parent
    return {'total': total, 'cgroup_max': limit}


def unit_memory_max():
    if os.environ.get('FROSTLINE_MEMORY_MAX'):
        return _bytes(os.environ['FROSTLINE_MEMORY_MAX'])
    m = memory()
    avail = min(x for x in (m['total'], m['cgroup_max'], 1 << 62) if x)
    return max(4 * GIB, min(20 * GIB, avail - 2 * GIB))


def image_profile(cfg):
    """canon4.26: the runtime is a mounted read-only image (setup --import-image; SETUP.md, runtime image): nothing is unpacked
    and the shared cache is not built, so launches need far less free disk than the 10 GB floor of an unpacked install"""
    try:
        return any(Path(cfg.state, 'images').glob('*.sqsh'))
    except OSError:
        return False


LAUNCH_FLOOR_GB = 10.0   # what an installed machine's launch asks to find free. The one place this number is written: install.sh reads it, as
# text, out of the kit it installs, and launch.py hands it to the runner, whose shared-cache copies and builds leave it free (dyld_store_carry.floor_bytes)


@functools.cache
def core_floor() -> str:
    """The floor this machine's administrator set on the account's core ('' = none). The core hands it to its own steps; a command
    that runs beside the core (gc, setup, the installer's reckoning) reads it off the core's unit, so all of them keep the same one."""
    if os.environ.get('FROSTLINE_CORE_NONDUMPABLE'):   # a step of the core: what was set is in the environment already
        return ''
    try:
        unit = subprocess.run(['systemctl', '--user', 'show', 'frostline-core.service', '-p', 'Environment', '--value'],
                              capture_output=True, text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ''
    found = re.search(r'(?:^|\s)FROSTLINE_MIN_FREE_GB=(\S+)', unit)
    return found[1] if found else ''


@functools.cache
def floor_number(said: str) -> float | None:
    """the floor that was set, 0 included; None, said once, when it is no number (the floor is then the usual one)"""
    if re.fullmatch(r'\d{1,6}(?:\.\d+)?', said):
        return float(said)
    print(f'frostline: FROSTLINE_MIN_FREE_GB={said[:24]!r} is no number of GB: a launch asks for the usual room', file=sys.stderr)
    return None


def min_free_gb(cfg):
    said = os.environ.get('FROSTLINE_MIN_FREE_GB') or (core_floor() if cfg.installed else '')
    if said and (floor := floor_number(said)) is not None:
        return floor
    if cfg.installed and image_profile(cfg):
        return 1.0
    return LAUNCH_FLOOR_GB if cfg.installed else 50.0


def resources(cfg):
    m = memory()
    try:
        free = shutil.disk_usage(cfg.state).free / 1e9
    except OSError:
        free = None
    return {'allowed_cpus': ','.join(map(str, allowed_cpus())), 'app_cpus': app_cpus(), 'memory_total_gib': round((m['total'] or 0) / GIB, 1),
            'cgroup_memory_max_gib': round(m['cgroup_max'] / GIB, 1) if m['cgroup_max'] else None,
            'unit_memory_max_gib': round(unit_memory_max() / GIB, 1), 'state_free_gb': round(free, 1) if free is not None else None,
            'min_free_gb': min_free_gb(cfg)}


# ------------------------------------------------------------------------------------------------ shared-store trust
_STORE_TRUST = []


def store_trust() -> ModuleType:
    """The runtime's one rule for root's files and the shared store's (runtime/ui-runtime-inputs/store_trust.py), loaded once."""
    if not _STORE_TRUST:
        import importlib.util
        here = Path(__file__).resolve()
        for rel in (here.parents[2] / 'frostline/runtime/ui-runtime-inputs', here.parents[3] / 'runtime/ui-runtime-inputs'):
            path = rel / 'store_trust.py'
            spec = importlib.util.spec_from_file_location('store_trust', path) if path.is_file() else None
            if spec is not None and spec.loader is not None:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                _STORE_TRUST.append(module)
                break
        else:
            raise ImportError('store_trust.py is not in this kit')
    return _STORE_TRUST[0]


def team_box(unreadable: bool = True) -> bool:
    """Whether this box has a team (several accounts share its devices): the namespace service's record inside an account's namespace
    (`team`, written by root: /etc/frostline/team.json itself is not visible there), else the registry on the host. A record that is
    there and cannot be read says UNREADABLE: "team" for a check that is stricter on a team box, not for one it skips there."""
    try:
        record = Path('/etc/frostline/userns.json')
        if record.exists():
            return bool(json.loads(record.read_text()).get('team', False))
        return Path('/etc/frostline/team.json').exists()
    except (OSError, ValueError, AttributeError):
        return unreadable


# ------------------------------------------------------------------------------------------------ app fixtures
def protected_dir(cfg, name):
    """canon4.11: a 0700 directory under the protected state root, created on first use"""
    d = cfg.protected / name
    cfg.protected.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = cfg.protected.stat()
    if st.st_uid != os.getuid():   # canon4.12 (lab 4 L4-0060): the protected root is this user's own, never another's
        raise PermissionError('protected state root %s is owned by uid %d, not %d' % (cfg.protected, st.st_uid, os.getuid()))
    os.chmod(cfg.protected, 0o700)
    d.mkdir(exist_ok=True, mode=0o700)
    return d


def fixture(cfg, session):
    """The named test fixture for a session's app, from the lab harness (stack/harness/<name>.py), or None. Product code
    never carries app-specific logic: a generic app (--app) has no fixture; the lab's fixture app session (no
    --app, lab mode only) uses the lab harness. Kits do not ship the harness."""
    if cfg.installed or (session or {}).get('app'):
        return None
    path = cfg.stack / 'harness' / 'demoapp.py'
    if not path.is_file():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location('frostline_fixture_demoapp', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod



# lab 4 L4-0189 (dogfood 4.34 #9): the release a kit is, for --version, update --list and the overview. The kit's own
# "version" (KIT-FILES.json/core.json) is the recipe format (4.12.0) and never moved, so users could not see they were on
# the alpha RC. The release label comes from KIT-FILES.json or the lab core record.
RELEASE_RE = r'canon(\d+\.\d+(?:\.\d+){0,2})'   # 4.37.6.1: a fast-lane point release has four parts (it read as 4.37.6)


def kit_release(home):
    """'canon 4.34' for the kit at HOME, or None. Read the release from KIT-FILES.json or core.json."""
    import json
    import re
    home = Path(home)
    for rel, key in (('stack/KIT-FILES.json', 'release'), ('stack/core.json', 'release')):
        try:
            v = json.loads((home / rel).read_text()).get(key)
        except (OSError, ValueError, AttributeError):
            v = None
        m = re.search(RELEASE_RE, str(v or ''))
        if m:
            return 'canon ' + m.group(1)
    return None


if __name__ == '__main__':   # run.sh: `frostline_config.py --app-cpus VARIANT` (the same app set launch.py computes)
    import sys
    if len(sys.argv) >= 2 and sys.argv[1] == '--app-cpus':
        print(app_cpus(set((sys.argv[2] if len(sys.argv) > 2 else '').split('+'))))
