#!/usr/bin/env python3
"""frostline-canon3 launcher (main lab).

The lab launcher (fastloop-fix1-stage/launch-observed-app5-3.py, same substitutions as every lab recipe), driven only
by the canon3 recipe (stack/core.json, verified by its sha256): the frostline-canon3 core, the canon3 lab runner
(entry point for the canon3 provider tree), the canon3 additions tree. Session limits are lab 2's 1380 s soak limits
(app unit RuntimeMaxSec 1620, MemoryMax 20 GiB and TasksMax 4096, worker 1500 s, DNS-SD serve.py from the canon3 tree, which accepts up to 1420 s).
The canon3 runner flags are fixed here: --iohid-transport --trustd-daemon --securityd-daemon --rnskia-include.
"""
import ast
import argparse
import functools
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

# canon4.10 H13: installed mode. FROSTLINE_HOME = the unpacked kit (read-only code), FROSTLINE_STATE = writable state
# (runs, prefixes, caches, derived inputs), FROSTLINE_CACHE = the frostline setup runtime cache. Unset = the main lab.
INSTALLED = bool(os.environ.get('FROSTLINE_HOME'))
FL_HOME = Path(os.environ.get('FROSTLINE_HOME') or '/run/ios-linux-lab-1000/frostline-canon3')
FL_STATE = Path(os.environ.get('FROSTLINE_STATE') or (os.path.expanduser('~/.local/state/frostline') if INSTALLED else '/run/ios-linux-lab-1000'))
FL_CACHE = Path(os.environ.get('FROSTLINE_CACHE') or (FL_STATE / 'cache'))
FL_TMP = FL_STATE / 'tmp' if INSTALLED else Path('/run/ios-linux-lab-1000/tmp')


# canon4.15: canon's accepted variant tokens (the launcher asserts every token is one of these after the prefixed and service
# tokens below are consumed); `launch.py --check-variant V` reports which tokens of V canon accepts (stack/scoreboard uses it).
ACCEPTED_TOKENS = frozenset({'notestmanagerd', 'noaxserver', 'assistant', 'speechxpc', 'location', 'dszc', 'pasted', 'tccdjob', 'lsd', 'alertallow',   # lab 2 C08, C47
                      'notccprompt',   # lab 2 C183: suppress automatic genuine TCC for declared interactive permissions
                      'demand',   # lab 2 C16
                      'viewsvc',   # lab 2 C59; canon4.20: default with LaunchServices
                      'noprewarmui',   # lab 2 C73: no @ui prewarm of sharingd/lsd
                      'nopwnet',   # configd_sim's @ui prewarm off (network state ready before the first keyboard)
                      'lean', 'pwkbd', 'pwpicker', 'pwsharingd',   # lab 2 t175: the lean device profile (frostline up --profile lean) and the per-service prewarm opt-ins
                      'noliveact',   # lab 2 C183: no hosted liveactivitiesd/chronod
                      'noappsvc',   # none of iOS's services that an app's question starts (services_on_demand)
                      'nonetstate',   # lab 2 t143: no hosted configd_sim network state
                      'nopwkbd',   # lab 2 C182: no @ui prewarm of the keyboard daemon kbd
                      'pwloc', 'nopwloc',   # lab 2 t150: locationd prewarm at arming on test runs too / on app launches neither
                      'testparity', 'notestparity',   # lab 2 t148: test runs host the default route's demand jobs (default since t149) / not
                      'device', 'nodevice',   # lab 2 C55
                      'standby',   # lab 3 v193 (Wave 2C): a warm-pool standby device (runner --standby-claim)
                      'webkit', 'nowebkit', 'extkit',   # lab 3 v32 WebKit (lab 4 L4-0004/0006/0026)
                      'axrt', 'nosysd', 'timescalelive', 'framestep', 'noframestep', 'nouisysd', 'nodyldcache', 'sharesheet', 'sharingd', 'nosecd', 'cpu45', 'cpuall',
                      'indiummetal', 'noindiummetal', 'webgl', 'nowebgl', 'noshadercache', 'hostedtree', 'nohostedtree', 'sbdemo', 'norelaunch', 'instantnav', 'nopark', 'guestroot',
                      'keepserver', 'rtbase', 'appgroup', 'notifyd', 'nolc', 'swkbd', 'pbrec', 'norbstub', 'nokbhost', 'noappgroup', 'diagverbs',
                      'nol3v27', 'notccd',
                      'pace30', 'pace60', 'pace120', 'pacediag', 'nopace', 'swpool', 'sdfmemo',
                      'dhcache', 'nodhcache',   # lab 2 t176: DisplayHost on the shared cache (self-checked) / not
                      'ksm', 'noksm',   # lab 5 r33: device processes join KSM (kernel same-page merging); see ksm_plan()
                      'fullrecord',   # lab 4 L4-0129 (diagnostic: the full run record)
                      'applogs',   # frostline up --app-logs (app_logs_child_env)
                      'ownlocalhost', 'machinelocalhost',   # frostline up --own-localhost, --machine-localhost (frostline_config.own_localhost)
                      'noaxlazy', 'axlazy'})   # lab 4 L4-0130: no lazy AX runtime; lazy with the AccessibilityBundles (L4-0132: the default)
SERVICE_TOKENS = frozenset({'services', 'noservices', 'noautoservices', 'nopaste', 'noshare', 'nokbd'})
STATUS_BAR_TIME = re.compile(r'sbtime\.([0-9]|[01][0-9]|2[0-3])\.([0-5][0-9])')


# lab 2 C188: device settings (frostline up --reduce-motion etc.)
DEVICE_SETTING_TOKEN = r'set\.(reducemotion|nonblinkingcursor|autocorrect|prediction)\.(on|off)'
# ios27 R1c: runtime.<setup key> = the opt-in runtime `frostline up --runtime` admitted (prepare_installed binds it)
RUNTIME_TOKEN = r'runtime\.(ios-[0-9]{1,3}\.[0-9]{1,3}(?:\.[0-9]{1,3})?(?:-[a-z]{1,12})?-[0-9][0-9A-Za-z]{2,11}-arm64)'
# devicetype.<id>, lang.<language>, locale.<locale>, tz.<zone with . for />: what `up --device-type`, --language, --locale and --timezone write
DEVICE_TYPE_TOKEN = r'devicetype\.[a-z0-9][a-z0-9-]{1,40}'
LANGUAGE_TOKEN = r'lang\.[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,3}'
LOCALE_TOKEN = r'locale\.[A-Za-z]{2,3}(_[A-Za-z0-9]{2,8}){0,3}'
DATE_TOKEN = r'date\.[0-9]{9,10}'   # frostline up --date: the second since 1970 at which the device's calendar starts
TIMEZONE_TOKEN = r'tz\.[A-Za-z0-9_-]{1,32}(\.[A-Za-z0-9_-]{1,32}){0,2}'
ADDITION_TREES = (('additions', 'additions'), ('additions_glass', 'additions-glass'), ('additions_car', 'additions-car'),
                  ('additions_xct', 'additions-xct'))
# the other trees setup derives from a runtime -> the runner's flag for each. The default runtime has them all; an opt-in one has those
# that setup made for it, so that no tree of one iOS is laid over another
VIEW_TREES = {'font': 'font', 'coreglyphs': 'glyph', 'extra-fonts': 'extra-font', 'icu': 'icu', 'textinputui': 'textinputui'}


def lab_runner_folder(worker):
    """The lab launcher chain only (the lab-route deletion PR deletes it): the folder the frozen lab worker's recording named
    the runner in, never today's name. It is the HELPERS folder that pins both run.py and ui_observer.m (ui-frame-probe has a
    run.py but no observer); the worker's argv starts TOOL/<folder>/run.py and it reads the run from ROOT/<folder>/r."""
    helpers = next(ast.literal_eval(n.value) for n in ast.parse(worker).body
                   if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'HELPERS')
    (folder,) = {k.rsplit('/', 1)[0] for k in helpers if k.endswith('/run.py') and k.rsplit('/', 1)[0] + '/ui_observer.m' in helpers}
    return folder


def check_variant(variant):
    """{'accepted': 'a+b', 'dropped': [...]}: the tokens of VARIANT this canon accepts, in order; prefixed tokens (arg., logs.,
    location., ...) by their own syntax."""
    keep, drop = [], []
    for tok in [x for x in (variant or '').split('+') if x]:
        ok = (tok in ACCEPTED_TOKENS or tok in SERVICE_TOKENS or tok in ('uislight', 'uisdark', 'sb941')
              or STATUS_BAR_TIME.fullmatch(tok) is not None
              or (tok.startswith('arg.') and re.fullmatch(r'(?:[0-9a-f]{2})*', tok[4:]) is not None)   # arg. alone: an empty argument
              or re.fullmatch(DEVICE_SETTING_TOKEN, tok) is not None   # lab 2 C188
              or any(re.fullmatch(form, tok) for form in (DEVICE_TYPE_TOKEN, LANGUAGE_TOKEN, LOCALE_TOKEN, TIMEZONE_TOKEN, DATE_TOKEN))
              or re.fullmatch(r'(debug)?logs\.[a-z0-9_]+', tok) is not None
              or re.fullmatch(r'location\.-?[0-9]{1,2}(\.[0-9]{1,8})?_-?[0-9]{1,3}(\.[0-9]{1,8})?', tok) is not None
              or re.fullmatch(r'timescale\.[0-9]{1,4}', tok) is not None   # lab 3 v61 L3-0331
              or re.fullmatch(r'screenscale\.[123]', tok) is not None   # lab 3 v126
              or re.fullmatch(r'posture\.(closed|half|open)', tok) is not None   # lab 3 v189 posture P3
              or re.fullmatch(RUNTIME_TOKEN, tok) is not None)   # ios27 R1c: frostline up --runtime
        (keep if ok else drop).append(tok)
    return {'accepted': '+'.join(keep), 'dropped': drop}


def expand(o):
    """Kit recipes name paths as ${HOME}/..., ${STATE}/..., ${CACHE}/... (a lab recipe has none)."""
    if isinstance(o, str):
        return o.replace('${HOME}', str(FL_HOME)).replace('${STATE}', str(FL_STATE)).replace('${CACHE}', str(FL_CACHE))
    if isinstance(o, list):
        return [expand(x) for x in o]
    if isinstance(o, dict):
        return {k: expand(v) for k, v in o.items()}
    return o


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import trust_roots
import frostline_config as FC   # noqa: E402  canon4.11 H13: CPUs, memory and paths from one resolver
from frostline_tree import launch_prefix, launch_stable_view_key
cpu_set, app_cpus = FC.cpu_set, FC.app_cpus
UNIT_MEMORY_MAX = FC.unit_memory_max()   # canon4.11 H13 (audit rank 10): the host's actual limit, at most 20 GiB


SWITCH_VALUE = r'[A-Za-z0-9_.,:/+=-]{0,200}'   # lab 2 t140: switch values (words, numbers, absolute paths), no quotes or spaces


def verified_runner(entry, installed_home):
    assert 'implementation_sha256' in entry, 'runner recipe lacks an implementation digest: reseal with seal.py'
    runner, digest = entry['path'], entry['sha256']
    assert sha(runner) == digest, 'canon3 runner differs from the recipe'
    home = installed_home if installed_home is not None else Path(runner).resolve().parents[2]
    implementation = str(home / 'frostline/runtime/app-runner/run.py')
    assert sha(implementation) == entry['implementation_sha256'], 'canon3 runner implementation differs from the recipe'
    return runner, digest, implementation


def runner_switches():
    """The run-time switches the runner reads, which this file forwards. gen_switches.py writes the list from the runner's source when a
    switch comes or goes (test_switch_forward.py compares the two): parsing that source here took 0.33 s of CPU at every start (MEASURED)."""
    return json.loads(Path(__file__).with_name('switches.json').read_text())


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sub1(text, a, b, what):
    assert text.count(a) == 1, 'anchor differs: ' + what
    return text.replace(a, b, 1)


# Each device keeps its own run folders and scratch, all made here on the host before the device's tree starts: the runner
# (run.py --run-name, run_folders_check) only checks them and never names or creates an entry in the state's shared folders.
RUN_NAME = re.compile(r'\d{8}T\d{6}Z-[0-9a-f]{4}')


def private_dir(path, what, mode=True):
    """PATH as a real directory of this user with mode 0700, made when missing; anything else is refused. mode=False: a folder
    the core made keeps the account's mode (0775 under umask 002), only its kind and owner are checked"""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or (mode and stat.S_IMODE(st.st_mode) != 0o700):
        raise SystemExit('frostline: the %s %s must be a directory of this user%s' % (what, path, ' with mode 0700' if mode else ''))
    return Path(path)


def shut_own_dir(path):
    """PATH to mode 0700 when it is a real directory of this user that no other could write to. 0.2.0 made STATE/protected/views 0755
    in a new state folder beside a store with the account's shared caches (frostline_nsd.own_folders), and private_dir refuses it."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return   # missing or no directory: private_dir says what it is
    try:
        st = os.fstat(fd)
        if st.st_uid == os.getuid() and not st.st_mode & 0o022:
            os.fchmod(fd, 0o700)
    finally:
        os.close(fd)


RUNNER_LOCK = 'runner.lock'   # run.py RUNNER_LOCK: flocked for the runner's whole life


def run_lock_free(run):
    """True once RUN's runner ended (its lock can be taken); False while it lives or before it took its lock"""
    import fcntl
    try:
        fd = os.open(Path(run) / RUNNER_LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def make_time_page(directory_fd, leaf):
    """LEAF and LEAF.step in the time-page directory: empty files of this user (mode 0600) the runner fills (run.py TimePage)"""
    for name in (leaf, leaf + '.step'):
        os.close(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory_fd))


def sweep_time_pages(directory_fd, runs):
    """review of #916 (follow-up D), on the host: the time pages (and their .step control pages) of runs that ended. The run
    folder RUNS/<name> is gone or its runner lock is free (the kernel drops it however the runner ends, SIGKILL and the OOM
    killer included), and nobody holds the page's own lock (a guest can at most hold a shared lock on a page it can read, which
    keeps that page, 4 KiB, until it lets go). A page whose runner has not started yet is kept. -> the page names removed"""
    import fcntl
    removed = []
    for name in sorted(os.listdir(directory_fd)):
        if not name.endswith('.page') or not RUN_NAME.fullmatch(name[:-len('.page')]):
            continue
        run = Path(runs) / name[:-len('.page')]
        if os.path.lexists(run) and not run_lock_free(run):
            continue
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory_fd)
        except OSError:
            continue
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                continue
            for leaf in (name, name + '.step'):
                try:
                    os.unlink(leaf, dir_fd=directory_fd)
                except FileNotFoundError:
                    pass
            removed.append(name)
        finally:
            os.close(fd)
    return removed


def device_data_dir(env):
    """this device's own folder STATE/appdata/<device> (`up` names it: FROSTLINE_DEVICE_DATA), made when missing, or None when no
    device is named (a background build, a dev overlay). Its .frostline-indium is the device's Indium shader cache."""
    raw = env.get('FROSTLINE_DEVICE_DATA')
    if not raw:
        return None
    d = Path(raw)
    if d.parent != FL_STATE / 'appdata' or d.name.startswith('.'):
        raise SystemExit('frostline: FROSTLINE_DEVICE_DATA must be a device folder STATE/appdata/<device>: %s' % d)
    for folder in (d.parent, d):
        folder.mkdir(mode=0o700, exist_ok=True)
        st = os.lstat(folder)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():   # its mode is the account's (a 0775 one from umask 002 is kept)
            raise SystemExit('frostline: %s must be a directory of this user' % folder)
    return d


def flag_value(argv, name):
    """the value after NAME in the runner's argv, or None"""
    return argv[argv.index(name) + 1] if name in argv[:-1] else None


def show_entry(kind, name, ns):
    """the host shows STATE/<frostline-apps|appdata>/NAME to the device's tree under its own STATE/<ns>/v/<kind>/NAME (the mount
    helper's `show`, asked of the namespace service): the tree shows that folder as the container"""
    import frostline_launch
    rc, err = frostline_launch.mount_request(['show', kind, name, ns])
    if rc:
        raise SystemExit('frostline: cannot show %s %s to the device: %s' % (kind, name, err.strip()[-400:]))


def staged_call(state, xct):
    """STATE/device-io/<call>, the real folder of this user that frostline test's run config (a regular file in a real folder
    STATE/runs/<name>.test) names 'staged': the core staged the run's products and --same-path copies there before the run's
    launches existed; else None"""
    try:
        if Path(xct).parent.parent != state / 'runs' or not stat.S_ISDIR(os.lstat(Path(xct).parent).st_mode):
            return None
        with os.fdopen(os.open(xct, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC), 'rb') as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode) or os.fstat(f.fileno()).st_size > 16 << 20:
                raise SystemExit('frostline: the test run config %s is not a regular file of at most 16 MiB' % xct)
            call = Path(json.loads(f.read())['staged'])
        st = os.lstat(call) if call.parent == state / 'device-io' and call.name not in ('', '.', '..') else None
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return call if st and stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() else None


def tree_grant(state, argv, prefix, ctl, stable_key, msl_cache):
    """-> (grant, env): what the device's tree shows of the state besides the shared content (frostline_nsd SHARED_STATE), made
    and shown here on the host before the tree starts: its own namespace folder, controller, run folders and time page, DNS-SD
    build, identifiers, launch secrets (their own folder), a solo launch's trust roots, stable simulator root, MSL request folder, a spare build namespace for a view-cache miss,
    and the staged app, its own saved-data store (its own caches inside) and the device's Indium cache through its own view of
    frostline-apps and appdata (dn-*/v; a claim shows more later), a test's run config folder (STATE/runs/<name>.test) and the
    folder the core staged that run's products and --same-path copies in (STATE/device-io/<call>, staged_call).
    The namespace service checks each entry and takes the grant from this launch's supervise only."""
    import secrets
    state, ns = Path(state), Path(prefix).parent
    rel = lambda p: str(Path(p).relative_to(state))   # noqa: E731
    grant = [{'kind': 'dir', 'path': ns.name}, {'kind': 'dir', 'path': rel(ctl)}]
    run = flag_value(argv, '--run-name')
    grant += [{'kind': 'dir', 'path': '%s/%s' % (c, run)} for c in ('launch/r', 'control', 'arm-dnssd/runs')]
    grant += [{'kind': 'file', 'path': 'protected/time-pages/%s%s' % (run, ext)} for ext in ('.page', '.page.step')]
    if (state / 'arm-dnssd' / ('task7-' + ns.name)).is_dir():
        grant.append({'kind': 'dir', 'path': 'arm-dnssd/task7-' + ns.name})
    ids = flag_value(argv, '--device-identifiers')
    if ids and Path(ids).parent == state / 'protected/device-identifiers/devices':
        grant.append({'kind': 'dir', 'path': rel(ids)})
    agent = state / 'frostline-agent/devices' / os.environ.get('FROSTLINE_DEVICE', '')
    if os.environ.get('FROSTLINE_DEVICE') and agent.is_dir():
        grant.append({'kind': 'dir', 'path': rel(agent)})
    secrets_file = flag_value(argv, '--launch-secrets')
    if secrets_file and Path(secrets_file).parent.parent == state / 'secrets':   # its own folder: the runner deletes the file
        grant.append({'kind': 'dir', 'path': rel(Path(secrets_file).parent)})
    elif secrets_file:
        grant.append({'kind': 'file', 'path': rel(secrets_file)})
    waiting = flag_value(argv, '--standby-secrets')
    if waiting and Path(waiting).parent == state / 'secrets' and Path(waiting) != Path(secrets_file or '/').parent:
        grant.append({'kind': 'dir', 'path': rel(waiting)})
    grant += [{'kind': 'dir', 'path': rel(Path(x).parent)} for x in [flag_value(argv, '--xct')] if x and Path(x).parent.parent == state / 'runs']   # frostline test's run config and skip file
    grant += [{'kind': 'dir', 'path': rel(x)} for x in [staged_call(state, flag_value(argv, '--xct'))] if x]
    record = flag_value(argv, '--prebuilt-record')   # pbrec's record folder (kit/build.sh reads it); unshown = EROFS (lab 3 r12)
    if record:
        Path(record).mkdir(mode=0o700, parents=True, exist_ok=True)
        grant.append({'kind': 'dir', 'path': rel(record)})
    roots = flag_value(argv, '--trust-roots')   # trust_roots.device_roots: a named device's are in its agent folder (above)
    if roots and Path(roots) == state / 'trust' / 'roots':
        grant.append({'kind': 'dir', 'path': rel(roots)})
    for kind, container in (('apps', 'frostline-apps'), ('appdata', 'appdata')):
        private_dir(ns / 'v', 'device view folder')
        private_dir(ns / 'v' / kind, 'device view folder')
        grant.append({'kind': 'dir', 'path': container, 'from': '%s/v/%s' % (ns.name, kind)})
    app = flag_value(argv, '--app-directory')
    if app and Path(app).parent == state / 'frostline-apps':
        show_entry('apps', Path(app).name, ns.name)
    # of the device's saved data only this launch's own store (with the app's own caches in it, appdata.geo_cache) and its lock
    # file, and the device's Indium cache: never the device folder, which holds every other app's store and caches
    # (dn-*/v/appdata/<device> is a plain folder of these binds)
    import appdata
    shown = []
    for flag in ('--device-data', '--app-data-store', '--standby-store'):
        path = flag_value(argv, flag)
        parts = Path(path).relative_to(state).parts if path and Path(path).is_relative_to(state / 'appdata') else ()
        names = ['%s/%s' % (parts[1], c) for c in appdata.DEVICE_CACHES   # SEC-3490 F1: the daemons' cache only to their launch
                 if c != '.frostline-indium-daemon' or '--daemon-indium-cache' in argv] if len(parts) >= 2 else []
        if flag != '--device-data' and len(parts) == 3:
            names = appdata.store_shown(state.joinpath(*parts)) + names
        shown += [n for n in names if n not in shown]
    for name in shown:
        try:
            appdata.prepare_shown(state / 'appdata', name)
        except (OSError, ValueError) as e:
            raise SystemExit('frostline: the device data %s: %s' % (name, e)) from None
        show_entry('appdata', name, ns.name)
    if msl_cache:
        private_dir(ns / 'msl-req', 'MSL request folder')
        grant.append({'kind': 'dir', 'path': rel(Path(msl_cache) / 'req'), 'from': ns.name + '/msl-req'})
    if stable_key and stable_key != '-':   # run.py --stable-simulator-root: the shared root, its mount lock and its live lock
        root = state / ('sr-' + stable_key[:8])
        for d in (root, root / 'p', root / 'p' / 'runtime-resources'):
            d.mkdir(mode=0o700, exist_ok=True)
        for lock in ('.sr-lock-', '.sr-live-'):
            os.close(os.open(state / (lock + stable_key[:8]), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
            grant.append({'kind': 'file', 'path': lock + stable_key[:8]})
        grant.append({'kind': 'dir', 'path': root.name})
    spare = 'dn-' + secrets.token_hex(4)   # view_cache.install builds a missing generation here, on the views' own mount
    (state / 'protected').mkdir(mode=0o700, exist_ok=True)
    for made in ('views', 'dyld'):
        shut_own_dir(state / 'protected' / made)
    private_dir(state / 'protected/views', 'views folder')
    private_dir(state / 'protected/views' / ('.ns-' + ns.name[3:]), 'view build folder')
    # the spare is its own view build folder bound at a namespace name (a view record's paths keep their length); view_cache moves
    # the build into views through the protected path, one mount with them
    home = 'protected/views/.ns-' + ns.name[3:]
    grant.append({'kind': 'dir', 'path': spare, 'from': home})
    return grant, {'FROSTLINE_VIEW_BUILD_NS': str(state / spare), 'FROSTLINE_VIEW_BUILD_HOME': str(state / home)}


def standby_store_flags(env, tokens, app_route):
    """the runner's --standby-store: the saved data (FROSTLINE_STANDBY_STORE, frostline up --standby) that a warm phone starts with. Not for
    the start without an app that fetches the maps of this machine, and off with FROSTLINE_STANDBY_HOME=0."""
    store = env.get('FROSTLINE_STANDBY_STORE')
    if not store or not app_route or 'standby' not in tokens or env.get('FROSTLINE_MAP_FILL') == '1' or env.get('FROSTLINE_STANDBY_HOME') == '0':
        return []
    return ['--standby-store', store]


def geo_cache_flags(state, run_name, stored, env):
    """lab 2 t147: the runner's --geo-cache-dir, where geod's and trustd's caches are kept: a launch with saved data (STORED) uses
    the app's own folder in its store (FROSTLINE_GEO_CACHE_DIR, frostline up); a device launch without it (a test, --ephemeral, a
    standby before its claim) gets a throwaway folder of its own in its host-owned control folder, never seeded from or saved to
    any store, which run.sh removes when the launch ends. A build device or an overlay (no FROSTLINE_DEVICE_DATA) keeps none, but for
    the start that fetches the maps of this machine (map_flags): its throwaway is what it is for."""
    geo = env.get('FROSTLINE_GEO_CACHE_DIR') if stored else None
    if not geo and (env.get('FROSTLINE_DEVICE_DATA') or env.get('FROSTLINE_MAP_FILL') == '1'):
        geo = str(Path(state) / 'control' / run_name / 'geo-cache')
    return ['--geo-cache-dir', geo] if geo else []


MAP_FILL_JOB = 'com.apple.Maps.mapspushd'   # Apple's own daemon that asks geod for them; an app's start never runs it


def map_flags(protected, runtime, geo, env, scale):
    """the runner's flags for the maps of this machine (tools/frostline_map_store.py): the read-only copy for RUNTIME (its receipt's sha256)
    that a phone with a cache folder of its own (GEO, geo_cache_flags) starts with, --map-fill for the start that fetches it, or none:
    nobody fetched it yet, it is for screens of another SCALE, or FROSTLINE_MAP_STORE=0"""
    if env.get('FROSTLINE_MAP_FILL') == '1':   # frostline_core _map_fill
        return ['--map-fill']
    if not geo or not runtime or env.get('FROSTLINE_MAP_STORE', '1') == '0':
        return []
    import frostline_map_store as maps
    kept = maps.current(protected, runtime)
    return ['--map-store', str(kept)] if kept and maps.drawn_at(kept, scale) else []


def held_store(state, flags):
    """DEVICE/APP, the saved data whose map and trust caches this launch's phone uses where they lie on disk (frostline_mount `hold`,
    which the tree's supervisor asks for by this name), or None: only a launch that keeps its caches in the app's own store"""
    geo, store = flag_value(flags, '--geo-cache-dir'), flag_value(flags, '--app-data-store')
    root = Path(state) / 'appdata'
    if not geo or not store or Path(geo) != Path(store) / 'geo-cache' or Path(store).parent.parent != root:
        return None
    return str(Path(store).relative_to(root))


def prepare_run(state):
    """-> the run name: this launch's run folder STATE/launch/r/<name>, its control folder STATE/control/<name> (0700,
    outside every guest write root) and its DNS-SD daemon's output STATE/arm-dnssd/runs/<name> (0700, empty: serve.py's
    preallocated mode), and its time page STATE/protected/time-pages/<name>.page with the .step control page beside it (empty:
    the runner fills them). Before it, control folders of runs whose run folder is gone go, and so do the time pages of runs that
    ended, with the frames their frame-step takes saved in the control folder (`down` can end a runner before it deletes them)."""
    import secrets
    import shutil
    import time
    state = Path(state)
    runs = state / 'launch/r'
    for folder in (runs.parent, runs):   # as the runner made them (umask 077)
        folder.mkdir(mode=0o700, exist_ok=True)
    control = private_dir(state / 'control', 'control folder')
    # two lists of names, no question per folder: ended runs keep theirs by the hundred, and each question is a read on a cold
    # disk. The control names first: a run being made beside this one has its run folder before its control folder.
    kept = [old for old in os.listdir(control) if RUN_NAME.fullmatch(old)]
    for old in set(kept).difference(os.listdir(runs)):
        shutil.rmtree(control / old, ignore_errors=True)
    name = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + secrets.token_hex(2)
    os.mkdir(runs / name, 0o700)
    os.mkdir(control / name, 0o700)
    dns = state / 'arm-dnssd/runs'
    for folder in (dns.parent, dns):   # as serve.py made them under the runner's umask 077
        folder.mkdir(mode=0o700, exist_ok=True)
    os.mkdir(dns / name, 0o700)
    (state / 'protected').mkdir(mode=0o700, exist_ok=True)
    pages = private_dir(state / 'protected/time-pages', 'time-page directory')
    fd = os.open(pages, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        for page in sweep_time_pages(fd, runs):
            for folder in (control / page[:-len('.page')]).glob('frame-step-*'):
                shutil.rmtree(folder, ignore_errors=True)
        make_time_page(fd, name + '.page')
    finally:
        os.close(fd)
    return name


# lab 2 C82: runtime LaunchDaemons hosted as demand jobs on every runtime-base-layer launch (token nosysd = off); nanoregistryd is
# wcd's paired-device registry (wcd's boot waits on it)
# lab 2 t148: launch.py gates that keep a default `up` job off in test runs (`not args.xct`), and route parity turns on in a test run
# with an app. The route-parity test (tests/test_route_parity.py) fails when a new `not args.xct` gate appears without an entry here
# or in TEST_ROUTE_EXCEPTIONS.
# the system demand jobs ('sysd') follow lab 3's rule instead (UI tests with an app under test, `ui_sysd`; test_uitest_system_jobs)
TEST_ROUTE_PARITY_GATES = ('viewsvc', 'location', 'securecontrol')
# Gates that stay route-specific on purpose, each marked `# route-exception: NAME` on its line: the opt-in services and the need read
# from the bundle (services_auto, services), the share group and Indium/WebKit/dyld-tools rules that already name hosted tests, app group
# containers (H12's own test rule), app data (a test run is ephemeral), the car additions (XCTest has its own), xct_label and the
# learned WebGL variant (a UI test refuses it).
TEST_ROUTE_EXCEPTIONS = ('services_auto', 'services', 'sharegroup', 'indiummetal', 'dyld_tools', 'appgroup', 'webkit', 'app_data',
                         'car', 'xct_label', 'locprewarm', 'webgl')


def launch_names():
    """(unit, name) of this launch, on both routes: the supervisor (or a bare run.sh) recorded the unit before launch.py ran,
    and `down`, run.sh's stop and "is this pid the app's" all go by it, so no route names a unit of its own"""
    import frostline_unit as FUN
    unit = os.environ.get('FROSTLINE_LAUNCH_UNIT') or FUN.new_name()
    if not FUN.NAME.fullmatch(unit):
        raise SystemExit('frostline: not a launch unit name: %r' % unit)
    return unit, 'app-h85-I-' + unit[len(FUN.PREFIX):]


def lab_launcher_named(source):
    """the lab launcher (the frozen one names an `F-DNS` unit of its own) naming its unit and run folder as launch_names does, and
    making that folder in LAB_STATE/launch/.local/controller-runs, where frostline_launch.LAB_CONTROLLERS derives it. The frozen
    one makes it under the folder its recording named the runner in (#3092: else the monitor refuses the controller launch.stdout
    names, never reads the app's stderr, and a drawn app ends as no-ui). The lab-route deletion PR deletes the lab chain."""
    source = sub1(source, "label='app-h85-F-DNS-'+time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'-'+secrets.token_hex(3)\n",
                  'label=%r\n' % launch_names()[1], 'launch unit name')
    source, n = re.subn(r"run=root/'[^'/]+/\.local/controller-runs'/label;", "run=root/'launch/.local/controller-runs'/label;", source)
    assert n == 1, ('the lab launcher makes no single controller folder', n)
    return source


def test_route_parity(xct_mode, tokens):
    """lab 2 t148: True when this launch hosts the default route's demand jobs: an app launch (xct_mode None), or a test run with an
    app (hosted, ui) unless notestparity. lab 2 t149 (root, 11-18): on by default for hosted and UI test runs (MEASURED lab 2, kit
    home-t149A: 9-app gate 57/57 tree_hittable, 0 false passes, agree 46 -> 47 of 59; board +3 of 14 apps, 0 lost; +1.5 s per test).
    The testparity token is still accepted (a no-op now)."""
    if xct_mode is None:
        return True
    return xct_mode in ('hosted', 'ui') and 'notestparity' not in set(tokens)


def sharingd_prewarm_requested(tokens):
    """The post-UI start of sharingd (C73) is asked for with the variant token pwsharingd, in either profile; otherwise sharingd
    starts on the first lookup of one of its names, so a launch that shows no share sheet pays nothing for it (launch CPU:
    MEASURED lab 6, 2026-11-26, sharingd, pkd and configd_sim with their darlingserver time were about 3 CPU-s of each launch).
    noprewarmui keeps it off either way."""
    return 'sharingd' in tokens and 'noprewarmui' not in tokens and 'pwsharingd' in tokens


def pasteboard_on_route(xct_mode, tokens, base_layer):
    return base_layer and test_route_parity(xct_mode, tokens) and not {'noservices', 'nopaste'} & tokens


def kbd_on_route(xct_mode, tokens, base_layer):
    """lab 2 t148: whether a launch hosts the keyboard daemon kbd (com.apple.TextInput.kbd) as a demand job: every launch with the
    runtime base layer, an app launch (xct_mode None) or a test run that has an app (hosted, ui); not a logic test run;
    nokbd or noservices = off."""
    return bool(base_layer) and xct_mode in (None, 'hosted', 'ui') and not {'nokbd', 'noservices'} & set(tokens)


def device_profile(tokens):
    """lab 2 t175: the device profile. `warm` (the default) starts the keyboard daemon in the background after the first
    screen, so the first keyboard answers at once. `lean` (frostline up --profile lean = the variant token `lean`) leaves it to
    its first request too. The document picker's extension and sharingd start on their first request in both profiles;
    `pwpicker` and `pwsharingd` start them early, and `pwkbd` keeps the keyboard daemon warm in lean."""
    return 'lean' if 'lean' in tokens else 'warm'


def netstate_prewarm_requested(tokens):
    """The network state (configd_sim) after the first UI: warm profile only; nopwnet and noprewarmui turn it off."""
    return device_profile(tokens) == 'warm' and not ({'nopwnet', 'noprewarmui'} & tokens)


def kbd_prewarm_requested(tokens):
    """The keyboard daemon after the first UI (lab 2 C182). Warm: on; lean: off unless pwkbd. FROSTLINE_PREWARM_KBD=0|1 sets
    either profile's default; nopwkbd and noprewarmui always turn it off."""
    if {'nopwkbd', 'noprewarmui'} & tokens:
        return False
    default = '1' if device_profile(tokens) == 'warm' or 'pwkbd' in tokens else '0'
    return os.environ.get('FROSTLINE_PREWARM_KBD', default) != '0'


def app_logs_child_env(tokens, environ):
    """frostline up --app-logs (token applogs): what an app needs to write its own lines out, for the app child only (no daemon, no
    extension). Its system log is off otherwise (OS_ACTIVITY_MODE=disable), and print waits in a buffer because its output is no
    terminal. A value the caller set stays. A relaunch starts the app with the same environment: it keeps the lines, and cannot turn
    them on."""
    if 'applogs' in tokens:
        for k, v in (('OS_ACTIVITY_DT_MODE', 'YES'), ('OS_ACTIVITY_MODE', 'debug'), ('NSUnbufferedIO', 'YES')):
            environ.setdefault('FROSTLINE_CHILD_ENV_' + k, v)


def picker_prewarm_child_env(tokens, environ):
    """lab 2 t175: run.py starts the document picker's extension (C97) one second after the app's handshake unless
    FROSTLINE_EXTENSION_PREWARM is 0. It is set to 0 for the app child, so the extension starts when a picker is first shown,
    unless the caller named a bundle list (either spelling) or asked for pwpicker (launch CPU: MEASURED lab 6, 2026-11-26,
    about 2 CPU-s of each launch). Returns the child-env entry to add, or None."""
    name = 'FROSTLINE_EXTENSION_PREWARM'
    if 'pwpicker' in tokens or name in environ or 'FROSTLINE_CHILD_ENV_' + name in environ:
        return None
    return 'FROSTLINE_CHILD_ENV_%s=0' % name


# The demand jobs the share group (sharingd + the LaunchServices half) brings on a route without the services: file coordination
# (C101) and the icon agent behind ISIcon, so the sheet's app row draws its icons. Demand-started: a launch that looks neither up
# starts neither.
SHARE_GROUP_JOBS = ('com.apple.FileCoordination', 'com.apple.iconservices.iconservicesagent')
SYSTEM_DEMAND_JOBS = ('com.apple.CoreAuthentication.daemon', 'com.apple.wcd', 'com.apple.nanoregistryd',
                      # lab 2 C117: fileproviderd: the document picker's Browse, "On My iPhone" (LocalStorage), bookmark extension
                      # and import (C111-C116). Started by the first lookup of its names, so a launch that opens no picker pays nothing
                      'com.apple.FileProvider',
                      # C145: MapKit's configuration/cache/tile broker, started only on demand.
                      'com.apple.geod',
                      # Background URLSession looks this up before handing off a transfer. Without its daemon the lookup
                      # returns BOOTSTRAP_UNKNOWN_SERVICE and the task completes with NSURLErrorUnknown (Lab 4 t130).
                      'com.apple.nsurlsessiond',
                      # lab 2 C172 (with C171): Spotlight's searchd. The document browser's and picker's Recents and Favorites are
                      # Spotlight queries (DocumentManager's FPSpotlightCollector); unserved, they ended CSSearchQueryErrorDomain -2001
                      # and the tab showed "Content Unavailable" where a Mac shows "No Recents" (G2 ShapeScript, U13 Readium).
                      'com.apple.searchd', 'com.apple.assetsd', 'com.apple.contactsd',  # Photos, Contacts: PHPhotos 3301 / CNError 1 unhosted
                      # lab 2 C183 (t155): ActivityKit's daemons, the runtime's own LaunchAgents. Unhosted, Activity.request failed with
                      # "Could not connect to daemon" where the Mac simulator returns the activity (MEASURED lab 2 t155: SwiftPizza's
                      # "Error requesting pizza ad Live Activity / Could not connect to daemon" became "Requested a pizza ad Live Activity
                      # <id>" with both hosted; 4.37.8 board steps S7-SwiftPizza 04/05). Demand jobs: started by the first lookup of
                      # their names. noliveact = off
                      'com.apple.liveactivitiesd', 'com.apple.chronod', 'com.apple.medialibraryd',  # medialibraryd: About (ML3)
                      'com.apple.quicklook.ThumbnailsAgent',   # QLThumbnailGenerator: small pictures of files, else error 4099
                      'com.apple.accessibility.axassetsd')   # the database of voices behind AVSpeechSynthesisVoice
# From iOS 27 on an app's UNUserNotificationCenter asks usernotificationsd (com.apple.usernotifications.listener), which asks SpringBoard; up to
# iOS 26 it asks SpringBoard itself, whose part DisplayHost plays (notification_settings.m). MEASURED 24B8117 without it: the lookup answered
# 124, and requestAuthorization said no with NSCocoaErrorDomain 4099 and no question to the person
NOTIFICATION_JOBS_FROM_27 = ('com.apple.usernotificationsd',)
# iOS's own sheets that stand above the app in a place of their own (runtime/arm-display/system_sheet.h). Started by the first question for one
SYSTEM_SHEETS = ('com.apple.LocalAuthenticationUIService',)   # Face ID: LAContext, a keychain item that asks for a face
# From iOS 27 on the question for the contacts has a second page, all of them or some, which is a small app of iOS's that tccd asks SpringBoard for.
# MEASURED 24B8117 without it: "Continue" on the first page, and tccd told the app no. Up to iOS 26 (a simulator's) the one page has the answer
SYSTEM_SHEETS_FROM_27 = ('/Applications/LimitedAccessPromptView.app',)
SERVICES_DEFAULT = False   # canon4.12 r12: lab 2 C22 hosted services opt-in (token services). r18 (canon4.13): still opt-in:
                           # registration 30 -> 4 s and CompatProbe 70 PASS, but a cloudkit.account-status app death ~1 in 6 runs,
                           # +4-5 s to ready, seed launches 46-89 s (see the verdict)


def system_demand_jobs(tokens, runtime):
    """The daemons every phone has by name, for RUNTIME (the setup key of the iOS that `up --runtime` named; None is the kit's own)."""
    left_out = ('com.apple.liveactivitiesd', 'com.apple.chronod') if 'noliveact' in tokens else ()   # lab 2 C183
    major = int(runtime.split('-')[1].split('.')[0]) if runtime else 0
    return tuple(j for j in SYSTEM_DEMAND_JOBS + (NOTIFICATION_JOBS_FROM_27 if major >= 27 else ()) if j not in left_out)


def system_sheets(runtime):
    """The sheets of iOS's own every phone can show, for RUNTIME (as system_demand_jobs)."""
    major = int(runtime.split('-')[1].split('.')[0]) if runtime else 0
    return SYSTEM_SHEETS + (SYSTEM_SHEETS_FROM_27 if major >= 27 else ())


def is_settings(app_directory):
    """iOS's own Settings. At every start it asks five services of iOS for rows of its first list (the Apple Account, Siri's shortcuts,
    screen time), and nobody opens Settings here for those: MEASURED on iOS 26.5, 90 MB more of its own memory and a process that never rests."""
    try:
        return json.loads((Path(app_directory) / 'receipt.json').read_bytes()).get('bundle_id') == 'com.apple.Preferences'
    except (OSError, TypeError, ValueError):
        return False


def services_on_demand(tokens, app_directory):
    """Whether this phone starts iOS's own services when the app asks for one (run.py --service-table): the calendar's, the App Store's, the
    Enclave's, any that the runtime has. Not with noappsvc and not in Settings' own phone. A warm phone (up --standby) starts with Settings unless
    an app is named, and whatever app claims it later asks for them: it has them whatever it starts with."""
    return 'noappsvc' not in tokens and ('standby' in tokens or not is_settings(app_directory))


def launch_secrets_flags(env):
    """canon4.26 goal 2: up --secrets (the runner reads and deletes the file). REVIEW-1579-r1: a launch that was given
    secrets never starts without them; a payload that is gone ends the launch."""
    secrets = env.get('FROSTLINE_LAUNCH_SECRETS')
    if not secrets:
        return []
    if not os.path.isfile(secrets):
        raise SystemExit('frostline: the launch secrets file is gone (%s); the app was not started without its secrets'
                         % os.path.basename(secrets))
    return ['--launch-secrets', secrets]


def standby_secrets_flags(env, tokens):
    """a warm phone's own empty folder, where the `up` that takes the phone puts its --secrets (the runner reads and deletes them)"""
    folder = env.get('FROSTLINE_STANDBY_SECRETS')
    return ['--standby-secrets', folder] if folder and 'standby' in tokens and os.path.isdir(folder) else []


def ended_build(ended, record, limit=600.0):
    """The digest of the DNS-SD build's RECORD once the build, which runs beside this launcher, has written its exit status to ENDED."""
    end = time.monotonic() + limit
    while True:
        try:
            said = Path(ended).read_text()
        except FileNotFoundError:
            said = ''
        if said.endswith('\n'):
            break
        if time.monotonic() > end:
            raise SystemExit('frostline: the DNS-SD build of this launch did not end')
        time.sleep(0.002)
    if said != '0\n':
        raise SystemExit('frostline: the DNS-SD build of this launch failed')
    return sha(record)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--build-record', required=True)
    build = parser.add_mutually_exclusive_group(required=True)
    build.add_argument('--build-sha256')
    build.add_argument('--build-ended', metavar='FILE', help='the build still runs: FILE gets its exit status when its record is there')
    parser.add_argument('--recipe', required=True)
    parser.add_argument('--recipe-sha256', required=True)
    # tooling lane (audit row 14): any bound from 1 min to 24 h (frostline up --minutes N). It was the enum 600/1380/3600/86400,
    # which is why --minutes was one: MEASURED on the device, `up --minutes 5` failed here with "invalid choice: 300".
    parser.add_argument('--app-seconds', type=int, choices=range(60, 86401), metavar='60..86400', default=600)   # canon4.25: 86400 = up --exec-host
    parser.add_argument('--variant', default='', help='canon4.5: tokens joined by "+" (ACCEPTED_TOKENS and the prefixed forms); canon runs on '
                        'CPUs 4-7 ("cpu45" = the canon4.3 4-5); "sbdemo" (status bar with UIKit demo data, no P64 host data); '
                        'diagnostic: "nosecd" omits --securityd-daemon')
    parser.add_argument('--census', action='store_true', help='lab validation: link the read-only task_threads census')
    parser.add_argument('--app-directory', help='lab 2 wave 1 (H11): a generic app input (DIR/receipt.json + DIR/expanded/<Name>.app, '
                        'written by `frostline up --app`) instead of the lab product of the baseline argv')
    parser.add_argument('--app-receipt-sha256', help='with --app-directory: sha256 of DIR/receipt.json')
    parser.add_argument('--app-argument', action='append', default=[], help='initial argument passed to the app; repeat in order')
    parser.add_argument('--xct', help='canon4.9 H11 frostline test: XCTest run config (JSON); the XCTest runner and additions-xct')
    parser.add_argument('--log')
    parser.add_argument('--dev-overlay-source', help=argparse.SUPPRESS)
    parser.add_argument('--cache', action='store_true')
    args = parser.parse_args()
    overlay_requested = os.environ.get('FROSTLINE_DEV_OVERLAY_EXPECTED')
    if (overlay_requested is not None) != (args.dev_overlay_source is not None):
        parser.error('overlay request missing from launch handoff')
    if args.dev_overlay_source is not None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
        import frostline_overlay as overlay

        try:
            overlay.require_local(INSTALLED, background=bool(args.xct or args.census or args.cache)
                                  or 'pbrec' in args.variant.split('+'))
            args.dev_overlay_source = overlay.source_path(args.dev_overlay_source)
        except overlay.Refused as error:
            parser.error(str(error))
    assert sha(args.recipe) == args.recipe_sha256, 'canon3 recipe digest differs'
    recipe = expand(json.loads(Path(args.recipe).read_text()))
    for d in ('frostline-canon3-cc', 'frostline-canon3-layercache'):   # canon4.10 (lab 4 gap 6): a new box has neither
        (FL_TMP / d).mkdir(parents=True, exist_ok=True)
    rts = [t for t in (args.variant.split('+') if args.variant else []) if t.startswith('runtime.')]
    runtime = re.fullmatch(RUNTIME_TOKEN, rts[0]).group(1) if len(rts) == 1 and re.fullmatch(RUNTIME_TOKEN, rts[0]) else None
    if len(rts) > int(INSTALLED) or (rts and runtime is None) or os.environ.get('FROSTLINE_RUNTIME_ASKED', '') != (runtime or ''):
        raise SystemExit('frostline: this launch cannot bind the runtime asked for (%s; up asked for %r): frostline up --runtime picks one'
                         % ('+'.join(rts) or 'the default', os.environ.get('FROSTLINE_RUNTIME_ASKED')))   # only a supervisor-started up binds one, and only the one it asked for
    if INSTALLED:   # canon4.10 H13: bind the kit recipe to this machine (core record, runtime base, derived inputs)
        if overlay_requested and not args.log:
            parser.error('overlay launches require private wrapper output')
        recipe = prepare_installed(recipe, private_core=Path(args.log).parent / 'overlay-core' if overlay_requested else None, runtime=runtime)
    assert recipe.get('kind') == 'frostline-canon3-recipe', 'not a canon3 recipe'
    tokens = set(args.variant.split('+')) if args.variant else set()
    tokens -= set(rts)
    tokens, webgl_by = webgl_tokens(tokens, INSTALLED and not args.xct and os.environ.get('FROSTLINE_WEBGL_SAVED'))   # route-exception: webgl
    if webgl_by:
        print('webgl launch: on, ' + webgl_by, flush=True)   # read by frostline (up's reply)
    # canon4.10 H12 (lab 2 H14): arg.<hex utf-8> = one more app argument each, in the order given (frostline up --app-arg)
    app_args = [bytes.fromhex(t[4:]).decode() for t in (args.variant.split('+') if args.variant else []) if t.startswith('arg.')]
    tokens -= {t for t in tokens if t.startswith('arg.')}
    # canon4.10 H12 (lab 2 0024 P80 = canon P87): uislight/uisdark = the scene appearance (--user-interface-style); sb941 = the
    # Mac simulator's status-bar override (UIKit demo data + time 9:41, implies sbdemo)
    # lab 2 C50: location.<lat>_<lon> = the simulated location handed to the hosted locationd (default: none, as a fresh Mac
    # Simulator reports no location; frostline up --location)
    locs = [t for t in tokens if t.startswith('location.')]
    assert len(locs) <= 1 and all(re.fullmatch(r'location\.-?[0-9]{1,2}(\.[0-9]{1,8})?_-?[0-9]{1,3}(\.[0-9]{1,8})?', t) for t in locs), args.variant
    # lab 2 t158: no simulated fix unless a location.<lat>_<lon> token names one, on `up` and on test runs. A fresh Mac Simulator
    # reports no location, and the Apple preset (37.334922,-122.009033) moved EveryDoor's map to Apple Park (MEASURED: 03-row-1 and
    # 06-back-to-map diverged in both runs with the preset and agreed in both without it; all nine steps agreed). Root 11-20.
    sim_location = locs[0][len('location.'):].replace('_', ',') if locs else None
    tokens -= set(locs)
    # lab 3 v61 L3-0331: timescale.<N> = frostline up --time-scale N (run.py --time-scale: every device clock at 1/N)
    tss = [t for t in tokens if t.startswith('timescale.')]
    assert len(tss) <= 1 and all(re.fullmatch(r'timescale\.[0-9]{1,4}', t) for t in tss), args.variant
    time_scale = int(tss[0][len('timescale.'):]) if tss else 1
    tokens -= set(tss)
    # lab 3 v152 D251: timescalelive = the scale can change while the device runs (run.py --time-scale-live; the starting
    # scale is timescale.<N>, 1 when absent)
    # lab 3 v180 Wave 2A: framestep = DisplayHost can render deterministic frame-step takes (run.py --frame-step-ready);
    # a watch holds the clocks on the live time page, so it implies timescalelive
    # live frame step, ON by default (founder 11-30: freeze any device without restarting it): every other launch passes
    # --frame-step-auto, and run.py starts the device with the same pieces whenever it can (frame_step_auto_refusal), so
    # `frame freeze` and `watch` need no relaunch. A box whose admin wrote off in /etc/frostline/frame-step
    # (frame_step_box_setting) passes --frame-step-box-off, and the device is a plain one that says why. Per launch, framestep
    # stays the strict form (the launch fails instead of starting without them; it also takes a starting scale 2..64) and
    # noframestep = neither, whatever the box says.
    frame_step = 'framestep' in tokens
    frame_step_wanted = not frame_step and 'noframestep' not in tokens
    frame_step_auto = frame_step_wanted and frame_step_box_setting() == 'auto'
    time_scale_live = 'timescalelive' in tokens or frame_step
    # lab 3 v126: screenscale.<N> = frostline up --scale N (the scale apps see; unset = screen_scale_auto below)
    sss = [t for t in tokens if t.startswith('screenscale.')]
    assert len(sss) <= 1 and all(re.fullmatch(r'screenscale\.[123]', t) for t in sss), args.variant
    screen_scale = int(sss[0][len('screenscale.'):]) if sss else 0
    tokens -= set(sss)
    # device-sizes step 1: devicetype.<id> = the device profile (frostline up --device-type ID); unset = DEVICE_TYPE_DEFAULT
    dts = [t for t in tokens if t.startswith('devicetype.')]
    assert len(dts) <= 1 and all(re.fullmatch(DEVICE_TYPE_TOKEN, t) for t in dts), args.variant
    device_profile = device_profile_path(dts[0][len('devicetype.'):] if dts else DEVICE_TYPE_DEFAULT)
    tokens -= set(dts)
    # lab 4 t92: lang.<language> / locale.<locale> = the device language and region format (frostline up/test --language/--locale);
    # without them a device that has no language yet gets a new Mac simulator device's en-US / en_US (run.py --device-*)
    langs = [t for t in tokens if t.startswith('lang.')]
    locs_fmt = [t for t in tokens if t.startswith('locale.')]
    assert len(langs) <= 1 and len(locs_fmt) <= 1, args.variant
    assert all(re.fullmatch(LANGUAGE_TOKEN, t) for t in langs), args.variant
    assert all(re.fullmatch(LOCALE_TOKEN, t) for t in locs_fmt), args.variant
    device_language = langs[0][len('lang.'):] if langs else None
    device_locale = locs_fmt[0][len('locale.'):] if locs_fmt else None
    device_locale_force = bool(langs or locs_fmt)
    if device_language is None and device_locale is not None:   # de_DE -> de-DE
        device_language = device_locale.replace('_', '-')
    if device_locale is None and device_language is not None:   # fr-FR -> fr_FR; fr -> fr
        device_locale = device_language.replace('-', '_')
    device_language, device_locale = device_language or 'en-US', device_locale or 'en_US'
    tokens -= set(langs) | set(locs_fmt)
    # lab 5 r11: tz.<zone with . for /> = the device time zone (frostline up --timezone; run.py --device-timezone). No token:
    # the device has no zone files and is on UTC, as before.
    tzs = [t for t in tokens if t.startswith('tz.')]
    assert len(tzs) <= 1 and all(re.fullmatch(TIMEZONE_TOKEN, t) for t in tzs), args.variant
    device_timezone = tzs[0][len('tz.'):].replace('.', '/') if tzs else None
    tokens -= set(tzs)
    dates = [t for t in tokens if t.startswith('date.')]
    assert len(dates) <= 1 and all(re.fullmatch(DATE_TOKEN, t) for t in dates), args.variant
    tokens -= set(dates)
    uis = [t for t in tokens if t in ('uislight', 'uisdark')]
    assert len(uis) <= 1, args.variant
    tokens -= set(uis)
    posture = [t for t in tokens if t.startswith('posture.')]   # lab 3 v189: frostline up --posture (iOS 27.1+ scene regions)
    assert len(posture) <= 1, args.variant
    tokens -= set(posture)
    sb941 = 'sb941' in tokens
    tokens -= {'sb941'}
    status_tokens = [t for t in tokens if t.startswith('sbtime.')]
    fixed_time = '9:41' if sb941 else None
    if status_tokens:
        parsed_time = STATUS_BAR_TIME.fullmatch(status_tokens[0])
        if len(status_tokens) != 1 or parsed_time is None:
            parser.error('a fixed status-bar time requires one valid H:MM or HH:MM')
        fixed_time = ':'.join(parsed_time.groups())
        tokens -= set(status_tokens)
    # lab 2 C188: set.<name>.<on|off> = a device setting (run.py --device-setting name=on|off; the names are run.py's table)
    dset = sorted(t for t in tokens if re.fullmatch(DEVICE_SETTING_TOKEN, t))
    assert len({t.split('.')[1] for t in dset}) == len(dset), args.variant   # one value per setting
    tokens -= set(dset)
    # lab 2 LS (L2-LS-0001, canon port C08): logs.<tag> = that daemon tag's os_log mirrored to its stderr (diagnostic). Order of
    # appearance is kept.
    order = args.variant.split('+') if args.variant else []
    jobs = []
    log_tags = [t[5:] for t in order if t.startswith('logs.')]
    # lab 2 t50: debuglogs.<tag> = logs.<tag> with that daemon's info and debug messages too (OS_ACTIVITY_MODE=debug, that daemon only)
    debug_log_tags = [t[10:] for t in order if t.startswith('debuglogs.')]
    log_tags += [g for g in debug_log_tags if g not in log_tags]
    assert all(re.fullmatch(r'[a-z0-9_]+', g) for g in log_tags), args.variant
    tokens -= {t for t in tokens if t.startswith('logs.') or t.startswith('debuglogs.')}
    # lab 2 C22: the hosted system services, each a launchd demand job (C16: started on the first lookup of one of its names):
    # LaunchServices (lsd stack) with ExtensionKit discovery (extkit), the pasteboard (pasted, the genuine tccd, filecoordinationd),
    # the share sheet (sharingd + the in-process sheet, P138 STOPGAP). canon4.12 r12: SERVICES_DEFAULT (below) decides whether an
    # --app launch gets them without a token; `services` = on, `noservices` = off; nopaste / noshare drop one group.
    # lab 2 C40: the same condition gates the default notifyd (below)
    # canon4.12 r18: the default only where the runtime base layer will be present (same condition as the base-layer flags below)
    base_layer_default = 'runtime_base' in recipe and ('rtbase' in tokens or bool(args.app_directory))
    # canon4.18: services per app, derived from the bundle (app_services_need): on for an app with a File Provider extension
    services_auto = None
    if (not args.xct and args.app_directory and base_layer_default and not SERVICES_DEFAULT   # route-exception: services_auto
            and not {'services', 'noservices', 'noautoservices'} & tokens):
        services_auto = app_services_need(args.app_directory)
    # lab 3 v58 (L3-0323): an app-hosted test run may ask for the services with the token (they stay off by default there)
    xct = json.loads(Path(args.xct).read_text()) if args.xct else None
    xct_mode = xct.get('mode') if xct is not None else None
    xct_hosted_run = xct_mode == 'hosted'
    # lab 2 t148: route parity. A test run with an app (hosted or UI) hosts the same default demand jobs as an `up` launch of that
    # app: view services, location services, the system demand jobs (geod, fileproviderd, searchd, coreauthd, wcd, ...) and
    # UIKit's secure-control service, each gated `not args.xct` before. MEASURED lab 2 t148 (FSNotes, home-t147B): `frostline test`
    # 16 launchd jobs, `up` ~90; the parity board measures through `frostline test`. On by default since lab 2 t149 (root, 11-18);
    # notestparity = off.
    app_route = test_route_parity(xct_mode, tokens)
    services_on = bool((not args.xct or (xct_hosted_run and 'services' in tokens)) and 'noservices' not in tokens and   # route-exception: services
                       ((SERVICES_DEFAULT and base_layer_default) or 'services' in tokens or services_auto))
    if services_auto:
        print('canon4.18 launch: services on for this app (%s; noservices = off)' % services_auto, flush=True)
    print('canon4.19 launch: services=%s auto=%s' % (services_on, bool(services_auto)), flush=True)
    draw_questions = os.environ.get('FROSTLINE_DRAW_QUESTION_ICONS') == '1' and base_layer_default   # frostline_core _own_apps_make
    if draw_questions:
        tokens.add('tccdjob')
    tcc_prompts = None if services_on else app_tcc_prompt_need(args.app_directory, tokens, base_layer_default, xct)
    if tcc_prompts:
        tokens.add('tccdjob')
        print('canon C183 launch: genuine tccd for %s (notccprompt = off)' % ', '.join(tcc_prompts), flush=True)
    # The pasteboard is available to any app, even without the optional services
    # group. Use the runtime's demand job so its MachServices come from its plist.
    if not services_on and pasteboard_on_route(xct_mode, tokens, base_layer_default):
        tokens |= {'pasted', 'demand'}
    if services_on:   # lab 2 C29: every app launch route
        tokens |= {'lsd', 'extkit'}
        if 'nopaste' not in tokens:
            tokens |= {'pasted', 'tccdjob'}
            jobs = jobs + [j for j in ('com.apple.FileCoordination',) if j not in jobs]
        if 'noshare' not in tokens:
            tokens |= {'sharingd', 'sharesheet'}
        # lab 2 C37: the runtime's iconservicesagent (com.apple.iconservices), demand-started on the first lookup
        # lab 2 C50: the runtime's keyboard daemon kbd (com.apple.TextInput.kbd, demand-started from its own plist). Without it the
        # keyboard's TextInput preferences and input manager never answer (lookup error 124): no auto-capitalisation, the return
        # key never auto-disables on an empty field (MEASURED lab 2 t13 k13a vs k13b, against the Mac ground truth). nokbd = off.
        if 'nokbd' not in tokens:
            jobs = jobs + [j for j in ('com.apple.TextInput.kbd',) if j not in jobs]
        # lab 2 C50: location services: locationd and the two daemons its client path waits on (nanoregistryd, systemstatusd;
        # MEASURED lab 2 t13 lo13d: without them locationd deadlocks and the app's first CLLocationManager call blocks its main
        # thread), each demand-started; plus the simulated location.
        tokens |= {'location'}
        jobs = jobs + [j for j in ('com.apple.iconservices.iconservicesagent',) if j not in jobs]
        # lab 2 C51: the runtime's usernotificationsd (demand-started by an app's first UNUserNotificationCenter call, lookup of
        # com.apple.usernotifications.listener). It forwards every app request to SpringBoard's notification services, which
        # DisplayHost serves (C51 provider): authorization prompts, local notifications, banners, responses.
        jobs = jobs + [j for j in ('com.apple.usernotificationsd',) if j not in jobs]
        # lab 2 C53: the runtime's assistantd (AssistantServices: com.apple.assistant.dictation, .client, .settings, ...) as a demand job.
        # Without it dictation and intent donations have no peer (lookup 124). Needs C53's launchd routine 720 answer (it trapped in
        # xpc_get_instance) and C53's Darling mincore (it trapped in SQLite's fts3_tokenizer through Contacts).
        # Speech's own XPC service is on with the services too (lab 2 C54).
        tokens |= {'assistant'}
        # lab 2 C54: Speech's own framework XPC service (localspeechrecognition.xpc) with the services. Turn 16 kept it
        # opt-in after DuckDuckGo stalled before its first window in 2 of 8 launches; with C54 it ran 26 of 26 clean (MEASURED lab 2 t17
        # dd17s1-20 defaults, dd17n1-6 nopwcm: 3 service connections each, 0 faults). The turn 16 stall's cause was not found (REPORT t17).
        tokens |= {'speechxpc'}
        tokens |= {'demand'}
        # lab 2 C55: the device host with the services (the device jobs and LaunchServices stay up across relaunches and the next
        # app); nodevice = off (each generation boots every job again, as before)
        if 'nodevice' not in tokens and 'norelaunch' not in tokens:
            tokens |= {'device'}
    # lab 2 C52: the share group (the genuine sharingd as a demand job + the in-process sheet and extension registry, P138 STOPGAP) on
    # every app launch with the runtime base layer, also while the other services are opt-in. Without it the system share sheet
    # kills the app: MEASURED lab 2 t15 cv15B (no services): a NULL CFBundle in CoreFoundation's localization lookup, SIGSEGV; lab 4
    # scoreboard: `as! _EXDiscoveryServiceProtocol`, SIGABRT. With it (cv15D): the sheet with More and Copy, 0 faults. sharingd
    # starts only on the first share-sheet lookup. An explicit `noservices` or `noshare` keeps it off.
    # lab 3 v58 (L3-0323): app-hosted test runs too. Their host app is an app: without the group, a test that reaches ExtensionKit
    # discovery (UIActivity, share sheets) traps in the host as above (MEASURED: NetNewsWire-iOSTests' first Swift Testing test,
    # ActivityItemSourceTests, `as! _EXDiscoveryServiceProtocol` in _EXServiceClient.result(with:); 0 of 6 ran). noshare = off.
    if not services_on and (not args.xct or xct_hosted_run) and base_layer_default and not {'noservices', 'noshare'} & tokens:   # route-exception: sharegroup
        tokens |= {'sharingd', 'sharesheet'}
        # lab 2 C72: with sharingd comes the LaunchServices stack it needs (lsd, containermanagerd, installd, pkd + extkit, as
        # demand jobs, the same LS half the services carry). sharingd's startup reaches PeopleSuggester +[_PSConfig
        # defaultConfig] -> _LSContextInitReturningError, which aborts the daemon when com.apple.lsd.mapdb is not there (MEASURED
        # lab 2 t26 ss3, daemondiag crash-info; status 0x86). It died before checking in com.apple.sharing.sharesheet, so the app's
        # synchronous ShareSheet call to that name never got an answer and its main thread stayed blocked (lab 4 TRIAGE #24,
        # canon4.16 test app core step 7). With the LS half: the sheet with Copy, 0 faults (ss-lsd2).
        tokens |= {'lsd', 'extkit', 'demand'}
        # lab 2 C101: the file coordination service (filecoordinationd, com.apple.FileCoordination) on the default route too, as
        # a demand job (no prewarm: an app that never coordinates starts nothing). NSFileCoordinator / UIDocument / file
        # providers dial it; without it the connection fails at once ("filecoordinationd crashed") and document apps that
        # coordinate their own files abort: KeePassium (FileKeeper.swift:151) right after `state push` + import (canon4.26 M).
        # It was hosted only with the services (C22).
        # The share sheet's icons: iconservicesagent (com.apple.iconservices) joins the group, demand-started on the first
        # lookup. Without it every app icon in a share sheet's app row is a blank grey tile on this route (ISIcon lookup 124:
        # "Failed to get the icon cache path", MEASURED lab 5 .39 ParityLab), where the Mac sim and the services route draw it.
        jobs = jobs + [j for j in SHARE_GROUP_JOBS if j not in jobs]
    # lab 2 t148: the keyboard daemon kbd (C50) on every route with the runtime base layer, app-hosted and UI test runs included.
    # It was hosted only with the opt-in services, so on the default route and in `frostline test` UIKit's input manager and
    # TextInput preferences lookups answered 124 ("closed connection to keyboard daemon"): no auto-shift at the first focus and an
    # empty QuickType bar, where the Mac always has kbd. MEASURED lab 2 t148 (FSNotes new note, home-t147B, frostline mcp): default
    # route `q w e` + empty predictions; with kbd `Q W E` + I / The / I'm, the Mac board's tree. A demand job: a launch whose app
    # never needs the input manager leaves the daemon unstarted. nokbd (or noservices) = off.
    if kbd_on_route(xct_mode, tokens, base_layer_default):
        jobs = jobs + [j for j in ('com.apple.TextInput.kbd',) if j not in jobs]
        tokens |= {'demand'}
    # canon4.20 (lab 2 C59-C71): the view services (SafariViewService for SFSafariViewController, ASWebAuthenticationSession and
    # OAuth sign-in) by default wherever the launch runs the LaunchServices half they need (SafariViewService's main crashes on a
    # nil container path without it: lab 2 t24): the default route since C72, and the services. MEASURED lab 2 t26: Ice Cubes and
    # Mastodon sign in through the sheet. Inert for an app that never opens a view service.
    viewsvc_asked = 'viewsvc' in tokens
    if 'lsd' in tokens and app_route and base_layer_default:
        tokens |= {'viewsvc'}
    # canon4.25 goal 3: location services on the default route too (were on only with the services, C50). locationd and the two
    # daemons its client path waits on stay demand jobs, so an app that never makes a CLLocationManager call starts none of them;
    # one that asks gets the location permission alert, as on the Mac (Organic Maps, Panda Nap: no alert at all in canon4.24 wave 4),
    # and the simulated location (location.<lat>_<lon>, frostline up --location; default none, as on a fresh Mac Simulator).
    if 'lsd' in tokens and app_route and base_layer_default:
        tokens |= {'location', 'demand'}
    # lab 2 C118: an app-hosted test run (frostline test, hosted) gets assistantd and Speech's own XPC service as demand jobs even
    # without the services (lab 3 v58 keeps those off there), as every app launch has had since C53/C54. The test host is the app:
    # without the Speech service its SFSpeechRecognizer runs the NSXPCConnection error path (turn 16's DuckDuckGo crash frame,
    # fixed for app launches by C54), and the build stream's DuckDuckGo UnitTests host died a few seconds into each launch in
    # Speech -> AssistantServices -> CoreFoundation (RESULTS-3, 990 tests never run). Both start only on a lookup of their names.
    if xct_hosted_run and not services_on:
        tokens |= {'assistant', 'demand', 'speechxpc'}
    tokens -= {'services', 'noservices', 'noautoservices', 'nopaste', 'noshare', 'nokbd'}
    # canon4.12 r12 made `demand` imply the late child order: early children (P135) hold the jobs' lookups, and DisplayHost's own start had
    # demand-started containermanagerd_system and waited on it (a deadlock). lab 2 C73: DisplayHost's own lookups of hosted job
    # names answer 124 while the gate is closed, so demand jobs keep the early child order (Simplenote first UI -0.5..-1.1 s,
    # MEASURED lab 2 t27).
    if sb941:
        tokens |= {'sbdemo'}
    assert tokens <= ACCEPTED_TOKENS, args.variant
    assert len(tokens & {'cpu45', 'cpuall'}) <= 1, args.variant

    if not INSTALLED:   # canon4.10 H13: the lab launcher chain (main lab only)
        source_path = Path('/run/ios-linux-lab-1000/fastloop-fix1-stage/launch-observed-app5-3.py')
        assert sha(source_path) == recipe['shared_infrastructure']['files'][str(source_path)], 'lab launcher differs'
        source = source_path.read_text().replace('build-dnssd-url-h65-20261101T235745Z-93b7d6', 'build-dnssd-url-h65-20261102T031320Z-9b39e7')
        source = re.sub(r"pre=subprocess\.run\(.*?print\('PREFLIGHT',pre\.stdout\.strip\(\),flush=True\)\n",
                        "print('PREFLIGHT diagnostic-bypass: base h85 already sealed; fixed artifact receipt checked by runner',flush=True)\n",
                        source, count=1, flags=re.S)
        # canon4.14: the read-only /proc sampler and the owned frame observer are not started (wrong under concurrent devices:
        # the sampler follows any launch's worker, the observer watches a fixed 2026-11-01 namespace; no reader; 39 GB of output)
        source, n1 = re.subn(r"obs=ROOT/'arm-url-session/observe'/\('app85f-'.*?print\('OBSERVER',obs,flush=True\);time\.sleep\(1\)\n",
                             "print('LAB-SAMPLER not started (canon4.14)',flush=True)\n", source, count=1, flags=re.S)
        source, n2 = re.subn(r"PREFIX=json\.loads\(\(BUILD_CTRL/'launch\.json'\)\.read_text\(\)\)\['prefix'\]\n.*?print\('OWNED_PORTRAIT_FRAME_OBSERVER',fobs,flush=True\)\n",
                             "print('LAB-FRAME-OBSERVER not started (canon4.14)',flush=True)\n", source, count=1, flags=re.S)
        assert n1 == 1 and n2 == 1, ('lab launcher diagnostics not found', n1, n2)
        prefix = source[:source.index('assert hashlib.sha256(LAUNCHER.encode())')]
        definitions = {'__name__': 'fastloop_definition'}
        exec(compile(prefix, str(source_path), 'exec'), definitions)
        definitions['LAUNCHER'] = sub1(definitions['LAUNCHER'], "'--property=RuntimeMaxSec=840'", "'--property=RuntimeMaxSec=%d'" % max(1620, args.app_seconds + 240), 'RuntimeMaxSec')
        # Resident-memory backstop for the whole launch unit (app, darlingserver, DisplayHost, daemons): 20 GiB. The app's
        # address-space cap is P35's 32 GiB (APP_LIMITS); virtual reservations are not memory. (integrator decision)
        definitions['LAUNCHER'] = sub1(definitions['LAUNCHER'], "'--property=MemoryMax=8589934592'", "'--property=MemoryMax=%d'" % UNIT_MEMORY_MAX, 'MemoryMax')
        # TasksMax counts threads across the app, darlingserver, DisplayHost and the daemons; 256 refused clone() (EAGAIN)
        # in workloop dispatcher bursts. MemoryMax above stays the backstop. (integrator decision)
        definitions['LAUNCHER'] = sub1(definitions['LAUNCHER'], "'--property=TasksMax=256'", "'--property=TasksMax=4096'", 'TasksMax')
        definitions['LAUNCHER'] = lab_launcher_named(definitions['LAUNCHER'])
        launcher = {'__name__': 'fastloop_launcher_definition'}
        exec(compile(definitions['LAUNCHER'], 'launcher.py', 'exec'), launcher)
        worker = launcher['WORKER_SOURCE']

        # P35 companion: the worker starts run.py from the pinned baseline argv, whose prlimit --as=12 GiB sets the hard limit
        # every child inherits, so run.py's APP_LIMITS (32 GiB) could not be applied (prlimit: Operation not permitted, c3-34).
        # run.py starts with a 32 GiB hard limit; its LIMITS still lower helper steps to 12 GiB. (integrator decision)
        worker = sub1(worker, "  app.append(word)\n", "  app.append(word)\n app[app.index('--as=12884901888')]='--as=34359738368'\n",
                      'run.py address-space hard limit')
        serve = recipe['dns_sd_serve']
        assert sha(serve['path']) == serve['sha256'], 'canon3 DNS-SD serve.py differs'
        for a, b in [("app[i+1]='600'", "app[i+1]='%d'" % args.app_seconds), ("'timeout':720", "'timeout':%d" % max(1500, args.app_seconds + 120)),
                     ('child.wait(timeout=720)', 'child.wait(timeout=%d)' % max(1500, args.app_seconds + 120)),
                     ("str(TOOL/'arm-dnssd/serve.py'),'--dns-sd-serve-sha256',HELPERS['arm-dnssd/serve.py']",
                      "'%s','--dns-sd-serve-sha256','%s'" % (serve['path'], serve['sha256']))]:
            worker = sub1(worker, a, b, a)

    old_path = '/run/ios-linux-lab-1000/arm-workqueue/incremental/wq-h85-ipc-106-r2/core.json'
    old_sha = '40d756241436d3e5ee21b2e79703d0088e80951d2437e5692c1a64a1398ac678'
    new_path, new_sha = Path(recipe['core']['path']), recipe['core']['sha256']
    assert sha(new_path) == new_sha, 'core record digest differs'
    xct = json.loads(Path(args.xct).read_text()) if args.xct else None
    if xct:   # canon4.9 H11: frostline test
        assert args.app_directory and xct['app_receipt_sha256'] == args.app_receipt_sha256, 'xct config and app receipt differ'
    runner_entry = recipe['xct_runner'] if xct else recipe['runner']
    runner, runner_sha, runner_source = verified_runner(runner_entry, FL_HOME if INSTALLED else None)
    if not INSTALLED:   # canon4.10 H13: the lab launcher chain (main lab only)
        worker = sub1(worker, "if core_path!=Path('" + old_path + "') or core_sha!='" + old_sha + "':raise RuntimeError('only the qualified h85 incremental core admitted')",
                      "if core_path!=Path('" + str(new_path) + "') or core_sha!='" + new_sha + "':raise RuntimeError('only frostline-canon3 admitted')", 'core admit')
        worker = sub1(worker, "core.get('kind')!='arm-workqueue-incremental-core-build'", "core.get('kind')!='fastloop-diagnostic-incremental-core'", 'core kind')
        worker = sub1(worker, "adm.get('core')!={'path':str(core_path),'sha256':core_sha}", "adm.get('core')!={'path':'" + old_path + "','sha256':'" + old_sha + "'}", 'adm')
        worker = sub1(worker, "gate.get('core_record')!=str(core_path)or gate.get('core_sha256')!=core_sha",
                      "gate.get('core_record')!='" + old_path + "'or gate.get('core_sha256')!='" + old_sha + "'", 'gate')
        worker = sub1(worker, "native.get('core_record_sha256')!=core_sha", "native.get('core_record_sha256')!='" + old_sha + "'", 'native')
        marker = ' # FrontBoard host-scene experiment'
        assert worker.count(marker) == 1, 'worker insertion marker differs'
    flags = ['--trustd-daemon'] + ([] if 'nosecd' in tokens else ['--securityd-daemon']) + \
            ['--rnskia-include', recipe['rnskia_include']['path']] + (['--lab-census'] if args.census else [])
    # canon4.2: P41 diagnosticd stub (with securityd), P42 frame timing; run.py always grants the P39 scene safe area and corner
    # radius and runs the P43/P44 hosted frame period (50 ms since canon4.4). On the D28 core the 100 ms clock failed in 2 of 3
    # runs (c4.2-d2b render-watchdog SIGKILL, c4.2-x2 presentation frozen); the canon4.2 core adds D29/D30 (lab 3 verdict17
    # 0133/0134: native workloop pump under thread pressure, stable kern.boottime). The app CPU allowance stays taskset 4,5 (P35 APP_LIMITS) in every variant.
    flags += (['--diagnosticd-stub'] if '--securityd-daemon' in flags else []) + ['--frame-timing']
    # canon4.3 H05: P51 securityd init guard (with securityd), P57 CPU list. run.py always runs the P45-P50 NEON fills, the P49
    # nil-Metal map gate, P55 Liquid Glass with the FeatureFlags additions (additions-glass) and P56 the genuine UIKit status bar.
    # lab 4 L4-0099: a concurrent device's CPU budget (frostline up --cpus; FROSTLINE_CPU_LIST from the supervisor) is the
    # runner's explicit CPU list: every step, darlingserver, DisplayHost and the app run on it, and DisplayHost's raster
    # pool is sized to it. A list overrides the cpu45/cpuall tokens and APP_CPU_CAP; they apply only when it is unset (solo share).
    cpu_budget = os.environ.get('FROSTLINE_CPU_LIST') or None
    # The pool size (FROSTLINE_CPU_BUDGET: the device's fair share while its CPU list stays shared) is separate.
    pool_budget = int(os.environ.get('FROSTLINE_CPU_BUDGET') or 0)
    assert 0 <= pool_budget <= 1024, pool_budget
    assert cpu_budget is None or re.fullmatch(r'[0-9]{1,4}(-[0-9]{1,4})?(,[0-9]{1,4}(-[0-9]{1,4})?){0,255}', cpu_budget), cpu_budget
    flags += (['--securityd-init-guard'] if '--securityd-daemon' in flags else []) + \
             ['--cpu-list', cpu_budget or app_cpus(tokens, FC.core_capabilities(new_path, new_sha))] + \
             (['--cpu-budget', str(pool_budget)] if pool_budget else [])   # r5: cap only without workloop-gate-handoff; L4-0100 device budget
    # canon4.4 H06: CPUs 4-7 and the 50 ms clock are canon (variant cpu45); P61 TLS native-TSD guard (app child),
    # P63 the genuine display edge info + island + subtype in the UIS display context, P64 status bar host data.
    # lab 3 0249 (EXPERIMENTAL, opt-in): indiummetal = the app child also loads the Indium Metal layer over lavapipe
    # (runtime additions /usr/lib/libFrostlineIndiumMetal.dylib + /usr/lib/frostline-vulkan): a working MTLDevice for the
    # app's own images (Flutter/Impeller). run.py refuses it, with the reason, when the kit does not provision it.
    # canon4.22 goal 1: the layer by default for Flutter apps only (an --app bundle that embeds Frameworks/Flutter.framework):
    # canon4.21's A/B (11 Metal/Flutter candidates) gained LocalSend and Open Food Facts and cost Horizon Camera (Metal, not
    # Flutter) 7.7 -> 119 s to first UI, so the rule is Flutter only. Never fails a launch: without the layer in this kit's
    # additions or without the host's Vulkan/LLVM libraries it launches plain and prints one line. noindiummetal = off.
    # lab 3 v58 (L3-0322): an app-hosted test run takes the rule too (its host app is the app); logic runs (the xctest agent) do not
    if 'indiummetal' not in tokens and 'noindiummetal' not in tokens and args.app_directory and (not xct or xct.get('mode') == 'hosted'):   # route-exception: indiummetal
        auto = flutter_metal_auto(args.app_directory, recipe)
        if refused := metal_refusal(auto):   # frostline up refuses it before the launch; this launch had no up in front of it
            raise SystemExit('launch.py: %s; fix: %s' % (refused['message'], refused['next']))
        if auto.get('on'):
            tokens |= {'indiummetal'}
            metal_readahead(auto.get('warm') or [])
            kind = 'Flutter app' if auto['why'] == 'Flutter.framework' else 'Metal app'
            print('canon4.22 launch: indiummetal on for this %s (%s; noindiummetal = off)' % (kind, auto['why']), flush=True)
    flags += ['--indium-metal'] if 'indiummetal' in tokens else []
    # lab 3 v126 (screen scale phase 2): apps are told 3x (iPhone 17: 402 x 874 pt, 1206 x 2622 px) while DisplayHost presents,
    # records and screenshots at 1x; an app that draws its own frames on the GPU is told 1x (screen_scale_auto). --scale N wins.
    # canon4.37.2 shipped 1x unless asked: MEASURED r1 on the main lab's lab route, a dev client aborted at 3x in UIKit's sheet
    # layout ("Failed to load bounding path bitmap data ... BoundingPathBitmap-1206x2622-402x874-3.00x"). lab 3 v128: that bitmap is in
    # every full 23F77 runtime (UIKitCore.framework/BoundingPathData.bundle/Assets.car, idiom universal) and loads at 3x; the lab
    # route's runtime-memory-20261031 root is trimmed and has no BoundingPathData.bundle. run.py now gives a runtime without it 1x
    # (screen_scale_refused), so screen_scale_auto is the default again.
    # lab 3 v128 (lab 4's question): under frostline test the app in the input is the XCTRunner; a UI test's app under test
    # (xct ui_target) is the app whose bundle decides (screen_scale_subject), since both draw on the one screen.
    if not screen_scale:
        subject, whose = screen_scale_subject(args.app_directory, xct)
        if SCREEN_SCALE_DEFAULT_AUTO:
            screen_scale, why = screen_scale_auto(subject) if subject else (3, 'no app bundle (runtime app or settings)')
            why = '%s, %s' % (whose, why) if subject else why
        else:
            screen_scale, why = 1, 'default; frostline up --scale 3 gives the app the 3x screen'
        native = json.loads(device_profile.read_text())['screen']['scale']
        if native < screen_scale:   # an iPad's screen is 2x
            screen_scale, why = native, "the device's own"
        print('lab 3 v126 launch: screen scale %d (%s; frostline up --scale 1|2|3 overrides)' % (screen_scale, why), flush=True)
        if subject and screen_scale > 1 and (name := sdl2_canvas_env(subject)):
            os.environ.setdefault(name, '1')   # goes with the caller's FROSTLINE_CHILD_ENV_ names, below
    flags += ['--screen-scale', str(screen_scale)]
    flags += ['--device-profile', str(device_profile)]   # device-sizes step 1
    # lab 2 C180: a UI test's app under test (xct ui_target, run.py's uitarget UIKitApplication job) is its own process, not the
    # XCTRunner host the rule above reads: it takes the same rule by its own images, and run.py puts the layer into that job
    # (launcher.c, LINUX_DISPLAY_UITARGET_INDIUM_METAL). Without it the target had no MTLDevice under XCUITest while the same app
    # launched normally had one (MEASURED lab 2 t69: Wikipedia 0 vs 7 Indium lines). indiummetal forces it, noindiummetal or
    # FROSTLINE_UITEST_INDIUM=0 = off.
    ut_indium, ut_auto = uitarget_indium_decision(xct, tokens, os.environ, recipe)
    if ut_indium:
        metal_readahead(ut_auto.get('warm') or [])
        print('frostline test: indiummetal on for the app under test (%s; FROSTLINE_UITEST_INDIUM=0 = off)' % ut_auto['why'], flush=True)
    elif refused := metal_refusal(ut_auto, 'the app under test'):
        raise SystemExit('launch.py: %s; fix: %s' % (refused['message'], refused['next']))
    flags += ['--uitarget-indium-metal'] if ut_indium else []
    # lab 3 v51 L3-0290: the layer's shader caches persist in the state, shared by every device: Iridium's translations
    # (SPIR-V + reflection, content-addressed by the metallib and the layer build) and Mesa's own shader cache (llvmpipe's
    # compiled pipeline code). Each device keeps its own: STATE/appdata/<device>/.frostline-indium, made here, is the one folder of
    # the device's own data an app may write; it persists across launches as the device's data
    # does (the launch namespace dn-*/p is a tmpfs gone at teardown) and a launch without a named device has none. Habo,
    # lab 3 (M): newLibrary 1.39 s -> 3 ms, first frame readback 0.78 -> 0.05 s. noshadercache = off (translate every launch).
    # canon4.25 r5 (root's rule, lab 3 v55 L3-0307): the Skia CPU canvas (skia_raster_bg.mm, pinned to one app build) is
    # retired as the default: with the layer on it stands aside for the layer's device, which now draws those Skia canvases (MEASURED
    # installed route, the test app home: the header glow and chevron on the layer as with the CPU canvas, top-band mean 38.9-44.1
    # vs 41.6-46.5 over 4 frames each).
    flags += ['--child-env=FROSTLINE_CHILD_ENV_FROSTLINE_SKIA_RASTER=off']
    # canon4.12 B15 (generic since #1334): the deferred-content stacks the kit's shipped extensions name (frostline_markers.py);
    # the observer holds ui-ready for their content notification
    import frostline_markers
    deferred = frostline_markers.deferred_content_env(frostline_markers.load(FL_HOME if INSTALLED else Path(__file__).resolve().parents[2]))
    if deferred:
        flags += ['--child-env=FROSTLINE_CHILD_ENV_FROSTLINE_DEFERRED_CONTENT=' + deferred]
    # canon4.25 r4: lab 2 C96 (view-service sheets in look) was opt-in: on by default `type`'s check reported dropped
    # characters in SafariViewService's sign-in field (Ice Cubes, Mastodon; c425r3b-sb7/sb8). lab 2 C99: the keys were not
    # dropped; the check judged the web field while WebKit was still applying them, and one hosted job that could not answer
    # made every tree read wait 4 s. With C99 it is on again by default (4 devices, MEASURED lab 2 t43); nohostedtree = off,
    # hostedtree is still accepted.
    # canon4.26 r5 (canon's call): opt-in again for this release. With C99 on by default, the r4 kit's 4-device scoreboards had
    # Ice Cubes fail first try 2 of 2 at step 19 ("'Send' is in the look but not drawn", also its retry in c426r4-sb5) and one
    # iSH tree timeout; Ice Cubes passed in all three r2/r3 runs with C96 off (MEASURED). INFERRED: the occlusion verdict sees a
    # hosted view (the prewarmed, parked document-picker extension, C97) above the app. hostedtree = on; nohostedtree accepted.
    # lab 2 t61 C169: on by default again. The canon4.26 r5 failure that made it opt-in (Ice Cubes 'Send' "in the look but not
    # drawn") matched the app's own nodes, not hosted ones (MEASURED: c426r4-sb5 last.tree.json, no hosted tag); and hosted nodes the
    # app covers are now not visible (C169). Without it the hosted pickers and browsers had no labels at all (lab 4 t67/t68: U13
    # Readium, G2 ShapeScript ax:missing). nohostedtree = off (FROSTLINE_HOSTED_TREE_DEFAULT=0 = the canon4.26 opt-in).
    # canon4.34 r9: the default stays OFF for 4.34 (root: take C169's default only if the 27-app scoreboard passes with it).
    # MEASURED canon4.34 r8 (C169 on), 5 scoreboards: Mac-valid usable 26, 26, 27, 27, 26 (r3 without it: 27 x5); two first tries
    # failed with "look failed: timeout" on Flutter apps (Habo sb1, OpenFoodFacts sb5), never in r1/r3's ten. The occlusion
    # (hitremote) ships; `--variant hostedtree` or FROSTLINE_HOSTED_TREE_DEFAULT=1 turn the hosted tree on. UI tests turn it on.
    # canon4.35: ON by default (root). Lab 4 t71 measured U13 Readium 11/11 and G2 ShapeScript 6/6 with it; canon4.34 r9's one-device
    # A/B showed no tree-read cost. nohostedtree (or FROSTLINE_HOSTED_TREE_DEFAULT=0) = off.
    if 'nohostedtree' not in tokens and ('hostedtree' in tokens or os.environ.get('FROSTLINE_HOSTED_TREE_DEFAULT', '1') != '0'):
        flags += ['--child-env=FROSTLINE_CHILD_ENV_FROSTLINE_HOSTED_TREE=1']
    device_data = None if overlay_requested else device_data_dir(os.environ)
    flags += ['--device-data', str(device_data)] if device_data else []
    if device_data and ('indiummetal' in tokens or ut_indium) and 'noshadercache' not in tokens:   # C180: the target's caches too
        cache = private_dir(device_data / '.frostline-indium', 'Indium shader cache')
        flags += ['--child-env=FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_CACHE=%s' % cache]
    # lab 3 v46 L3-0268 (opt-in, with indiummetal or webgl; installed kits): MSL source compilation for -[MTLDevice
    # newLibraryWithSource:] (ANGLE builds every WebGL program from MSL source). The launch worker runs `flmslc.py serve` on
    # $FROSTLINE_STATE/flmsl/<receipt> for the session: host space outside every guest write root, made here (ensure_cache),
    # with the kit's verified plugin (#1514). run.py --msl-cache grants the device its req/ folder only and hands the directory
    # to the app child (indiummetal) or to WebKit's GPU helper through the WebGL receipt (webgl), with or without a dev overlay.
    # Without the host tools (clang-19, llvm-19) or the kit plugin the layer refuses the call and the launch says why.
    global FLMSL
    flmsl = None
    if ('indiummetal' in tokens or ut_indium or 'webgl' in tokens) and INSTALLED:
        msl = FL_HOME / 'frostline/runtime/indium-metal/msl'
        try:
            sys.path.insert(0, str(msl))
            import flmsl_service as FS
            chk = FS.check(msl, FL_HOME)
            if chk.get('usable'):
                cache = FS.ensure_cache(FL_STATE, FS.cache_dir(FL_STATE, msl))
                flmsl = {'msl_dir': str(msl), 'state': str(FL_STATE), 'home': str(FL_HOME), 'cache': str(cache), 'receipt': chk['receipt']}
                flags += ['--msl-cache', str(cache)]
            else:
                print('frostline: MSL source compilation off (%s)' % (chk.get('hint') or chk.get('detail')), file=sys.stderr)
        except Exception as e:   # never fails the launch: the layer then refuses newLibraryWithSource: as in v43
            print('frostline: MSL source compilation off (%r)' % e, file=sys.stderr)
    FLMSL = flmsl   # canon4.21: installed_launch() reads it (L3-0268 referenced main()'s local there: NameError on every installed launch)
    # lab 3 v78 L3-0394: the TLS guard also rewrites Go's pinned TPIDRRO_EL0 reads (runtime.rt0_go/load_g/save_g) in images
    # that carry Go's build info (Outline, gomobile and WireGuard-go apps); FROSTLINE_GO_TLS=0 in the app child turns that off
    # (run.py also puts it in DisplayHost's environment, which every daemon and extension job inherits: review 4.35 F10).
    flags += [] if 'sbdemo' in tokens else ['--status-bar-host']
    # canon4.5 H07: P67 compile cache. The cache lives under the launch unit's writable /run/ios-linux-lab-1000/tmp; a hit
    # re-hashes every recorded input and the object.
    # canon4.11 (lab 4 L4-0049): launch caches and verdicts live in the protected state root, outside every guest
    # --allow-output root (the old tmp locations let a guest rewrite cache entries)
    pcfg = FC.resolve(export=False)
    flags += ['--compile-cache', str(pcfg.protected / 'cc' if overlay_requested else FC.protected_dir(pcfg, 'cc'))]
    flags += ['--verdict-cache', str(pcfg.protected / 'verdicts' if overlay_requested else FC.protected_dir(pcfg, 'verdicts'))]
    # canon4.33 (build stream, a build lab: UI tests did not run from an installed client, whose sudo kept none of the switches): a UI
    # test (an XCTRunner host with an app under test, IsUITestBundle) turns on what it needs itself: the UI-test target job (C108),
    # the app's second scene (C123) and the hosted tree (C96). The caller's FROSTLINE_UITEST_TARGET_JOB / _APP_SCENE (either form)
    # and the nohostedtree token still override; these are defaults, not requirements.
    if xct and xct.get('ui_target'):
        for k in ('FROSTLINE_UITEST_TARGET_JOB', 'FROSTLINE_UITEST_APP_SCENE'):
            if k not in os.environ and 'FROSTLINE_CHILD_ENV_' + k not in os.environ:
                os.environ[k] = '1'
        if not tokens & {'hostedtree', 'nohostedtree'} and 'FROSTLINE_CHILD_ENV_FROSTLINE_HOSTED_TREE' not in os.environ:
            os.environ['FROSTLINE_CHILD_ENV_FROSTLINE_HOSTED_TREE'] = '1'
    # canon4.37.7 (root's seal decision; lab 2 t148, MEASURED): the screen server's own gaussian blur (#750) draws an opaque dark
    # selected-tab pill in some apps (Yattee 3 of 4 runs; 0 of 5 with CA's blur), so CA's blur stays the default in this release.
    # Opt in to the new blur: FROSTLINE_GLASS_GAUSS_ORIGINAL=0 (either form). The switch is read by the screen server, which
    # the runner's own switch list does not name, so the plain form is forwarded here.
    if 'FROSTLINE_CHILD_ENV_FROSTLINE_GLASS_GAUSS_ORIGINAL' not in os.environ:
        _g = os.environ.get('FROSTLINE_GLASS_GAUSS_ORIGINAL', '1')
        os.environ['FROSTLINE_CHILD_ENV_FROSTLINE_GLASS_GAUSS_ORIGINAL'] = _g if _g in ('0', '1') else '1'
    if (_pp := picker_prewarm_child_env(tokens, os.environ)):   # lab 2 t175: the picker's extension on demand unless pwpicker
        os.environ[_pp.split('=', 1)[0]] = _pp.split('=', 1)[1]
    app_logs_child_env(tokens, os.environ)
    # what this launch asks to find free on the disk: a shared cache it copies or builds leaves as much (dyld_store_carry.floor_bytes)
    os.environ['FROSTLINE_MIN_FREE_GB'] = '%g' % FC.min_free_gb(pcfg)
    # canon4.12 (lab 4 L4-0066, diagnostic): the caller's FROSTLINE_CHILD_ENV_<NAME> variables, app child only
    flags += ['--child-env=%s=%s' % (k, v) for k, v in sorted(os.environ.items())
              if k.startswith('FROSTLINE_CHILD_ENV_') and len(k) > 20 and '\0' not in v and "'" not in v and '\n' not in v]
    # lab 2 t50: run.py's run-time switches it reads as FROSTLINE_<NAME> or FROSTLINE_CHILD_ENV_FROSTLINE_<NAME>. This route hands run.py
    # only --child-env, so a plain FROSTLINE_<NAME> in the caller's environment never arrived (MEASURED t50: FROSTLINE_HOST_HOME=0 on a
    # UI test, host Home still 4x; t49: FROSTLINE_TOUCH_SECURITY_ANALYSIS=0 ignored). Forward these in child-env form.
    # lab 2 t140: the names come from the runner's own source (gen_switches.py), not a hand list: the list missed every switch added
    # after it (MEASURED t139: FROSTLINE_GLASS_NATIVE=0 exported, DisplayHost kept native glass, record glass_switches {}).
    for k in runner_switches():
        if k in os.environ and 'FROSTLINE_CHILD_ENV_' + k not in os.environ and re.fullmatch(SWITCH_VALUE, os.environ[k]):
            flags += ['--child-env=FROSTLINE_CHILD_ENV_%s=%s' % (k, os.environ[k])]
    flags += ['--time-scale', str(time_scale)] if time_scale > 1 else []   # lab 3 v61 L3-0331
    flags += ['--time-scale-live'] if time_scale_live else []   # lab 3 v152 D251
    flags += ['--frame-step-ready'] if frame_step else []   # lab 3 v180
    flags += ['--frame-step-auto'] if frame_step_auto else []   # live frame step
    flags += ['--frame-step-box-off'] if frame_step_wanted and not frame_step_auto else []
    flags += ['--accessibility-runtime'] if 'axrt' in tokens else []   # canon4.12: lab 3 0200 AX runtime, opt-in
    flags += ['--no-lazy-accessibility-runtime'] if 'noaxlazy' in tokens and 'axrt' not in tokens else []   # lab 4 L4-0130
    flags += ['--lazy-accessibility-bundles'] if 'axlazy' in tokens and not tokens & {'axrt', 'noaxlazy'} else []   # lab 4 L4-0130
    # canon4.10 H13 (P99): pbrec = record every toolchain step (build.sh reads this folder) with the lane run.py resolves
    flags += ['--prebuilt-record', str(FL_TMP / 'frostline-prebuilt-record'),
              '--prebuilt-label', xct_label(xct, '+'.join(sorted(t for t in args.variant.split('+') if t and t != 'pbrec' and not t.startswith('arg.'))) or 'default')] if 'pbrec' in tokens else []
    # canon4.6 H08: P70 native relaunch generations (variant norelaunch = canon4.5: the launch ends with the app) and 4 compile
    # jobs.
    flags += [] if 'norelaunch' in tokens else ['--relaunch-requests']
    flags += ['--no-park'] if 'nopark' in tokens else []   # the runner stays Python; relaunch requests stay on
    flags += ['--child-env=FROSTLINE_CHILD_ENV_FROSTLINE_INSTANT_NAVIGATION=1'] if 'instantnav' in tokens else []   # up --instant-navigation: the app's backlight level stays 0 (backlight_level.h)
    # D355: guest uid 501/20 as on the Mac; guestroot (or root in /etc/frostline/guest-ids) keeps uid 0: no privilege separation between guests
    flags += ['--guest-root'] if 'guestroot' in tokens or guest_ids_box_setting() == 'root' else []
    # canon4.7 H09/P73: variant keepserver = one darlingserver across relaunch generations
    flags += ['--relaunch-keep-server'] if ('keepserver' in tokens or 'device' in tokens) and 'norelaunch' not in tokens else []
    # lab 2 C55: variant device = the device host keeps the device jobs (lsd, container managers, pkd, ...) across generations
    flags += ['--device-host'] if 'device' in tokens and 'norelaunch' not in tokens else []
    # lab 3 v193 (Wave 2C, DESIGN-wave2c-warm-pool.md): variant standby = boot the device (kept darlingserver + device host) and
    # start generation 1 only when `frostline up APP --warm` claims it; needs the device host
    if 'standby' in tokens:
        assert 'device' in tokens and 'norelaunch' not in tokens, 'variant standby needs the device host (device) and relaunch'
        flags += ['--standby-claim']
    # canon4.8 H10 (lab 2 wave 1b P77 interface, token rtbase): the sealed genuine RuntimeRoot base layer below the
    # composed runtime (frostline setup's RuntimeRoot, the kit build inputs' `runtime`). Default ON for generic apps, opt-in
    # (rtbase) for the baseline product, which needs nothing from it and would pay ~20 s of launch time.
    if 'runtime_base' in recipe and ('rtbase' in tokens or args.app_directory):
        rb = recipe['runtime_base']
        assert sha(Path(rb['path']) / 'receipt.json') == rb['receipt_sha256'], 'runtime base layer receipt differs from the recipe'
        flags += ['--runtime-base-layer', rb['path'], '--runtime-base-layer-receipt', rb['receipt_sha256']]
        # canon4.8 P80: verified layer + view plan cache (fingerprint-keyed); variant nolc = full checks every launch
        flags += [] if 'nolc' in tokens else ['--runtime-base-layer-cache', str(pcfg.protected / 'layercache' if overlay_requested else FC.protected_dir(pcfg, 'layercache'))]
        # canon4.12 (lab 4 L4-0066/0067): the locally generated simulator shared cache (protected state root 'dyld', built by
        # `frostline prewarm` from the setup-verified runtime tools next to the layer). The runner admits it only when every
        # check passes (core capability tpidrro-shared-cache, view, identities), else launches without it. nodyldcache = off.
        # lab 2 t133: UI tests too. Uncached, an app under XCUITest maps ~560 separate dylibs and Swift conformance lookups
        # scan every image (Glide: 60 s+ at 100 % CPU in didFinishLaunching, so its AX server never answered and XCTest failed
        # "has not loaded accessibility"); cached, the same launch takes under a second, as under `frostline up`.
        # FROSTLINE_XCT_DYLD_CACHE=off = UI tests uncached, as before.
        # A runtime with its own cache (runtime_bound) has nothing to build one from: the runner maps the one in the layer.
        dyld_tools = Path(rb['path'] + '.tools')
        xct_cache = os.environ.get('FROSTLINE_XCT_DYLD_CACHE', os.environ.get('FROSTLINE_CHILD_ENV_FROSTLINE_XCT_DYLD_CACHE', 'on')) != 'off'
        if 'nodyldcache' not in tokens and 'own_cache' not in rb and os.environ.get('FROSTLINE_DYLD_CACHE', 'on') != 'off' and \
                os.environ.get('FROSTLINE_CHILD_ENV_FROSTLINE_DYLD_CACHE', 'on') != 'off' and \
                args.app_directory and (not args.xct or xct_cache) and dyld_tools.is_dir():   # route-exception: dyld_tools
            flags += ['--dyld-cache-root', str(pcfg.protected / 'dyld' if overlay_requested else FC.protected_dir(pcfg, 'dyld')), '--dyld-cache-tools', str(dyld_tools)]
            flags += ['--dyld-cache-generate'] if os.environ.get('FROSTLINE_DYLD_CACHE_GENERATE') == '1' else []
    else:
        assert 'rtbase' not in tokens, 'VARIANT rtbase but the recipe names no runtime base (frostline setup)'
        if 'own_cache' in recipe.get('runtime_base', {}):
            raise SystemExit('frostline: this iOS runtime has its libraries in the layer only: a start without an app needs --variant rtbase.')
    # canon4.11 H13: app group container lookups are answered for every --app launch (the interpose only serves lookups the
    # app makes; entitled apps need them, others never call it); noappgroup = off; the baseline product keeps opt-in appgroup
    flags += ['--app-group-containers'] if 'appgroup' in tokens or (args.app_directory and not args.xct and 'noappgroup' not in tokens) else []   # route-exception: appgroup
    # canon4.12 (lab 2 0036, opt-in STOPGAPs): sharesheet = in-process UIActivityViewController + extension registry (needs the
    # runtime base layer, on for every --app launch); sharingd = the genuine sharingd for the share-sheet services (experimental)
    if {'sharesheet', 'sharingd'} & tokens:
        assert '--runtime-base-layer' in flags, 'VARIANT sharesheet/sharingd needs the runtime base layer (an --app launch, or rtbase)'
    flags += ['--share-sheet-in-process', '--extension-registry'] if 'sharesheet' in tokens else []
    # lab 2 C08: the genuine sharingd needs the host CoreFoundation link (canon P92 --host-system-cf)
    flags += ['--sharingd-daemon'] + ([] if '--host-system-cf' in flags else ['--host-system-cf']) if 'sharingd' in tokens else []
    jobs = (['com.apple.pasteboard.pasted'] if 'pasted' in tokens else []) + (['com.apple.tccd'] if 'tccdjob' in tokens else []) + jobs
    # lab 2 C101: a UI test run (frostline test of an XCTRunner host with an app under test) gets the runtime's testmanagerd
    # (com.apple.testmanagerd from /Developer/Library/LaunchDaemons) as a demand job: XCUIApplication's daemon session looks up
    # com.apple.testmanagerd, as on the simulator, where launchd_sim starts it on that first lookup.
    if xct and xct.get('ui_target') and 'notestmanagerd' not in tokens:
        # lab 2 C104: and the automation-mode writer (XCUIDevice enables Automation Mode through testmanagerd, which looks up
        # com.apple.dt.automationmode.writer; with no peer the runner fails "Failed to initialize for UI testing")
        jobs = jobs + [j for j in ('com.apple.testmanagerd', 'com.apple.dt.automationmode-writer') if j not in jobs]
        # lab 2 C104: and notifyd (testmanagerd registers for the AX-loaded notification; XCTDaemonErrorDomain 48 "Error
        # registering for AX loaded notification: 9" = NOTIFY_STATUS_SERVER_NOT_FOUND without it)
        tokens |= {'demand', 'notifyd'}
        # lab 2 C105: the system-wide AX server (backboardd's com.apple.iphone.axserver-systemwide) and per-pid app AX servers;
        # without them testmanagerd's AXDisableAccessibilityOnTermination gets kAXErrorServerNotFound. noaxserver = off.
        if 'noaxserver' not in tokens:
            flags += ['--ax-systemwide-server']
    # lab 2 L2-LS-0010: token lsd = the hosted LaunchServices stack, each a genuine runtime launchd job from its own plist:
    # containermanagerd (+ .system: lsd's system container), installd (MobileInstallation enumeration for the seed), lsd, pkd
    if 'lsd' in tokens:
        jobs = [j for j in ('com.apple.containermanagerd', 'com.apple.containermanagerd.system', 'com.apple.mobile.installd',
                            'com.apple.lsd', 'com.apple.pluginkit.pkd') if j not in jobs] + jobs
    map_fill = os.environ.get('FROSTLINE_MAP_FILL') == '1'
    if map_fill:
        assert 'standby' in tokens, 'the maps of this machine are fetched on a phone without an app (up --standby)'
        jobs = jobs + [MAP_FILL_JOB]
    if jobs:
        assert '--runtime-base-layer' in flags, 'launchd jobs need the runtime base layer (an --app launch, or rtbase)'
    for j in jobs:
        flags += ['--launchd-job', j]   # lab 2 L2-LS-0001
    snapshots = app_route and '--runtime-base-layer' in flags
    drawing = jobs + (['com.apple.MapKit.SnapshotService'] if snapshots else [])
    metal_daemons, why = daemon_metal_jobs(drawing, recipe, tokens)
    if any(j in METAL_DAEMONS for j in drawing):
        flags += ['--daemon-indium-metal', ','.join(metal_daemons)] if metal_daemons else []
        if metal_daemons and device_data and 'noshadercache' not in tokens:   # SEC-3490 F1/F2: the daemons' own cache, device host only
            flags += ['--daemon-indium-cache', str(private_dir(device_data / '.frostline-indium-daemon', 'Indium daemon shader cache'))]
        print('frostline launch: indiummetal in daemons %s (%s)' % (','.join(metal_daemons) or '-', why), flush=True)
    if 'location' in tokens:   # lab 2 C50 (demand jobs whatever their plists say: locationd is RunAtLoad/KeepAlive on a device)
        for j in ('com.apple.locationd', 'com.apple.nanoregistryd', 'com.apple.systemstatusd'):
            flags += ['--launchd-demand-job', j]
        if sim_location:
            flags += ['--simulated-location', sim_location]
        # lab 2 t150: the C50 prewarm (locationd at arming, for an app with a location usage key) only where something starts
        # locationd anyway. On an app launch sharingd (prewarmed after the first UI) looks up com.apple.locationd.registration
        # at its boot, so locationd, geod, nanoregistryd and systemstatusd run in every such launch whatever we do, and the
        # prewarm keeps the app's first CLLocationManager call at 94 ms instead of 3300 ms (MEASURED lab 2 t150, FSNotes +
        # locprobe2, frostline mcp). A test run hosts no sharingd: there locationd now starts at the first lookup of its names,
        # and a test whose app never asks runs none of the four (FSNotes board, testparity: peak device PSS 2299 -> 2177 MB).
        # pwloc = the prewarm on test runs too; nopwloc = no prewarm on app launches either.
        # lab 2 t175: the lean profile keeps this prewarm on app launches. Without sharingd's boot nothing else starts locationd,
        # and a cold one fails a call made during launch (t174: CLLocationManager first call 2.51 s at launch, FAIL against the
        # probe's 2.5 s budget, 3 of 3; 93-181 ms warm). nopwloc drops the 427 MiB of the four daemons where an app never asks.
        flags += ['--location-prewarm'] if ('pwloc' in tokens or (not args.xct and 'nopwloc' not in tokens)) else []   # route-exception: locprewarm (lab 2 t150: opt-in on test runs, pwloc)
    if 'assistant' in tokens:   # lab 2 C53 (a demand job whatever its plist says: assistantd is RunAtLoad on a device)
        flags += ['--launchd-demand-job', 'com.apple.assistantd']
    # lab 2 C82: system daemons the Mac simulator always has, hosted from their own runtime plists as demand jobs (whatever the
    # plist says: wcd is RunAtLoad), so a launch whose app never looks one of their names up starts nothing. Without them the
    # lookup answers 124: LAContext reports neither biometrics nor passcode (Mac: passcode available, biometrics not enrolled) and
    # WCSession activation never completes (Mac: activated, not paired) (MEASURED lab 2 t33, CompatProbe localauth.policies and
    # watchconnectivity.session flip to the Mac's PASS). Every launch with the runtime base layer; nosysd = off.
    # lab 3 v152: and a UI test's app under test (the board's mode), which is a real app and looks these names up as one: with
    # no geod a MapKit app under XCUITest asked for com.apple.geod 1000+ times, got 124 each time, and never drew a tile (Toga,
    # every board step the loading grid, MEASURED lab 3 v152). Demand jobs, so a test whose app never asks starts none of
    # them. Unit-test runs (no app under test) keep the old behaviour; nouisysd = off for UI tests only.
    ui_sysd = bool(xct and xct.get('ui_target')) and 'nouisysd' not in tokens
    if '--runtime-base-layer' in flags and (args.xct is None or ui_sysd) and 'nosysd' not in tokens:
        for j in system_demand_jobs(tokens, runtime):
            flags += ['--launchd-demand-job', j]
        if services_on_demand(tokens, args.app_directory):
            flags += ['--service-table', str(pcfg.protected / 'layercache' if overlay_requested else FC.protected_dir(pcfg, 'layercache'))]
        flags += ['--bluetooth-service']   # steal-shims: Bluetooth LE for apps (runtime/linux-bluetooth), a demand job; off with nosysd
    # lab 2 t143: the simulator's network state. configd_sim (NetworkInformation_sim, DNSConfiguration_sim) was never hosted, so
    # every app saw lo0 only (no en0, no IPv4, no DNS): NWPathMonitor and AFNetworkAvailability said no Wi-Fi/wired, the keyboard's
    # Dictate key stayed disabled (MEASURED lab 2 t142). A demand job on every launch with the runtime base layer, UI tests
    # included, with the host's state written in (run.py --network-state). nonetstate = off.
    netstate_hosted = '--runtime-base-layer' in flags and 'nonetstate' not in tokens
    if netstate_hosted:
        flags += ['--launchd-demand-job', 'com.apple.configd_sim', '--network-state']
    # lab 2 C53 (C54: on with the services; was opt-in) (speechxpc): Speech's own framework XPC service (com.apple.speech.localspeechrecognition), which SFSpeechRecognizer
    # dials; without it the lookup answers 124 and the client runs its NSXPCConnection error path (the DuckDuckGo triage crash's frame).
    # Turn 16: not a default then: hosted, DuckDuckGo's launch stalled before its first window in 2 of 8 launches (MEASURED lab 2 t16 dd16v3, ddd4).
    if 'speechxpc' in tokens:
        flags += ['--framework-xpc-service', '/System/Library/Frameworks/Speech.framework/XPCServices/localspeechrecognition.xpc']
    # lab 2 C98: UIKit's secure-control service (UIPasteControl / SwiftUI PasteButton draw and authorize through
    # com.apple.UIKit.SecureControlService, UIKitCore.framework/XPCServices, a System-type XPC service launchd_sim starts on
    # lookup; without it the lookup answers 124 and no paste control appears). A demand job: started only by an app that looks
    # it up (MEASURED lab 2 t42: VLC, Panda Nap never do).
    if app_route and '--runtime-base-layer' in flags:
        flags += ['--framework-xpc-service', '/System/Library/PrivateFrameworks/UIKitCore.framework/XPCServices/SecureControlService.xpc']
        # MKMapSnapshotter's own service: every picture of a map (a list of places, a run, a parcel) is drawn there. Without it the
        # lookup answers 124 and the app gets MKErrorDomain 1. A demand job as the one above: an app without such pictures starts nothing.
        flags += ['--framework-xpc-service', '/System/Library/Frameworks/MapKit.framework/XPCServices/com.apple.MapKit.SnapshotService.xpc']
        # the system's location button draws its words there and tells locationd of a real touch
        flags += ['--framework-xpc-service', '/System/Library/Frameworks/CoreLocationUI.framework/XPCServices/com.apple.corelocation.locationUI.xpc']
        # the pages of a PDF, for QuickLook's small pictures (ThumbnailsAgent opens a document there, never in itself)
        flags += ['--framework-xpc-service', '/System/Library/Frameworks/CoreGraphics.framework/XPCServices/CGPDFService.xpc']
    # lab 2 C16: launchd on-demand start for hosted jobs whose plist has neither RunAtLoad nor KeepAlive (demand)
    flags += ['--launchd-demand-start'] if jobs and 'demand' in tokens else []
    # lab 2 C44 (prewarm): hosted demand jobs started without waiting for their first lookup (launchd semantics
    # unchanged). filecoordinationd at arming: warm before the first coordinated read (MEASURED lab 2 t11: CompatProbe
    # fs.handle-replace-coordinate cold 590 ms -> 133 ms; a test app read-back waited ~470 ms for its check-in). lsd at arming
    # was an opt-in: the launch waits on lsd's boot via the registration, but starting it early gave no first-UI gain with notifyd.
    if jobs and 'demand' in tokens:
        # lab 2 C101: filecoordinationd at arming with the services only (on the default route it is a plain demand job)
        pw = ['filecoordinationd@0'] if 'com.apple.FileCoordination' in jobs and services_on else []
        # lab 2 C54: lsd's boot asks containermanagerd_system for lsd's system container (_LSDefaultsBaseSystemContainerURL ->
        # container_system_path_for_identifier), which in turn starts containermanagerd; as demand jobs the three booted one after
        # another on every launch while the app waited for its registration (MEASURED lab 2 t17 sn17s1 stack samples: lsd's main thread
        # ~3 s in that synchronous query). Both managers at arming: helper wait -0.7..-1.8 s, first UI -1.2..-2.1 s on all 4 apps
        # (t17 timing queue, medians of 5). lsd itself stays on demand (lsd@0 too gave no further gain).
        pw += [t + '@0' for t in ('containermanagerd', 'containermanagerd_system')] if 'com.apple.lsd' in jobs else []
        # lab 2 C58: pasted at arming: its demand start (~0.7 s, lab 2 t19) was inside the first paste, which ran at
        # 1.5-2.0 s of CompatProbe's 2 s uikit.pasteboard budget under load
        pw += ['pasted@0'] if 'com.apple.pasteboard.pasted' in jobs else []
        pw += ['mapspushd@0'] if map_fill else []
        # lab 2 C73: sharingd and lsd are demand jobs on the default route. lsd starts after the app's first UI (@ui) in both
        # profiles: warm for the first LaunchServices call. sharingd starts on its first lookup unless pwsharingd asks for the same
        # early start (sharingd_prewarm_requested).
        pw += ['sharingd@ui'] if sharingd_prewarm_requested(tokens) else []
        # configd_sim after the first UI (warm profile): the keyboard reads the network state once, at its first appearance, to
        # decide its Dictate key; on first lookup it answers too late (MEASURED: Logseq search keyboard, #1667; S5-GRDBDemo under
        # XCUITest 12-13, whose target runs no UI observer, so a UI test's "@ui" entries start at arming). nopwnet = off; lean leaves it.
        pw += ['configd_sim@ui'] if netstate_hosted and netstate_prewarm_requested(tokens) else []
        pw += ['lsd@ui'] if 'com.apple.lsd' in jobs and 'noprewarmui' not in tokens else []
        # lab 2 C182: the keyboard daemon kbd (a demand job) after the first UI too: its first lookup came from the first text
        # field to take focus, so its cold start and first input manager were inside the keyboard bring-up. MEASURED lab 2 t70,
        # Wikipedia: first keyboard 1.7-1.8 s prewarmed, 2.2-2.3 s on demand; t174 (4.37.11): 1,753 ms against 2,648 ms. The warm
        # profile keeps it; the lean profile (--profile lean) leaves it to the first lookup (kbd_prewarm_requested).
        pw += ['kbd@ui'] if 'com.apple.TextInput.kbd' in jobs and kbd_prewarm_requested(tokens) else []
        # lab 2 C172: searchd starts on demand, never after the first UI. Prewarmed, it cost the CompatProbe AVPlayer timing probe
        # (avfoundation.avplayer-m4a FAIL 6 of 6; on demand only PASS 3 of 3, MEASURED lab 2 t63), and it did not make the
        # picker's first Recents query succeed: searchd builds its index on the first query (~3.7 s), not at start.
        pw = [e[:-len('@ui')] + '@0' if e.endswith('@ui') and (xct or {}).get('ui_target') else e for e in pw]   # UI test: no UI observer, @ui never fires
        flags += ['--launchd-job-prewarm', ','.join(pw)] if pw else []
    # lab 2 L2-LS-0019/0020: lsd scans the generation view (real bundle directories) and every process shares one stable simulator
    # root per generation.
    flags += ['--view-ls-bundles', '--stable-simulator-root'] if 'lsd' in tokens else []
    flags += ['--lsd-system-store', str(FC.protected_dir(pcfg, 'lsd-store'))] if not overlay_requested and 'lsd' in tokens else []   # lab 2 L2-LS-0014
    # the runtime's drawn icons, handed to every phone that runs one of its own apps (run.py icon_set)
    flags += ['--icon-sets', str(FC.protected_dir(pcfg, 'icon-sets'))] if metal_daemons and not overlay_requested else []
    # a quiet phone has the icons of the system's questions drawn, for every phone after it (run.py questions_set)
    flags += ['--draw-question-icons', '--child-env=FROSTLINE_CHILD_ENV_FROSTLINE_DRAW_QUESTION_ICONS=1'] if (
        draw_questions and metal_daemons and not overlay_requested) else []
    # lab 2 C29: the installer half of LaunchServices registration runs on every launch route that hosts lsd (run.py registers the
    # bundle the launch receipt names, which every route has)
    flags += ['--lsd-register-app'] if 'lsd' in tokens else []   # lab 2 L2-LS-0015
    flags += ['--device-identifiers', str(device_identifiers_dir(pcfg))] if not overlay_requested else []   # lab 2 C61, C63: per device
    # lab 2 C79: com.apple.audio.audiohald in DisplayHost by default (audio output: AudioQueue, AVAudioPlayer, AVPlayer, AVAudioEngine;
    # microphone input = silence).
    flags += ['--audio-server']
    if 'viewsvc' in tokens and '--runtime-base-layer' in flags:   # lab 2 C59
        flags += ['--view-services'] + [x for label in system_sheets(runtime) for x in ('--system-sheet', label)]
    # lab 2 C36 + C40: darlingserver's zero-copy out-of-line transport, DEFAULT-ON (lab 2 turn 10: lab 3's XCTest bundles 0 flips,
    # chains/apps/30-min soak clean); dszc = accepted (no-op)
    flags += ['--darlingserver-zerocopy']
    flags += ['--daemon-logs', ','.join(log_tags)] if log_tags else []   # lab 2 L2-SS-0012 (diagnostic)
    flags += ['--daemon-debug-logs', ','.join(debug_log_tags)] if debug_log_tags else []   # lab 2 t50 (diagnostic)
    # lab 2 wave 1b P79 (canon P76; needs the base layer). lab 2 C40: the runtime's notifyd is default-on for service-enabled launches
    # with the base layer: without it LaunchServices reads its invalid notify token as "database changed" and every client refetches
    # the whole store per query (lab 2 turn 10: pkd ~140 fetches/s). Needs D100 (C39): without it the first notify client hangs.
    # lab 2 C84: and wherever lsd is hosted (the default route has had lsd since C72). Without notifyd, notify_register_check
    # answers NOTIFY_STATUS_SERVER_NOT_FOUND (9) in every process, LaunchServices' _LSDatabaseNeedsUpdate is always true, and every
    # LS call in the app, sharingd and pkd copies lsd's whole store again: applicationProxyForIdentifier: 6-10 ms -> 1.0 ms,
    # UTTypeConformsTo 8 ms -> 0.3 ms; the share sheet's activity and extension matching makes hundreds of them (uikit.share-sheet
    # 5.1 s / 6 s timeout -> 2.3 s; MEASURED lab 2 t35 a4/a5).
    flags += ['--notifyd-daemon'] if 'notifyd' in tokens or ((services_on or 'lsd' in tokens) and '--runtime-base-layer' in flags) else []
    # lab 3 v32 WebKit on canon (lab 4 L4-0004/0006/0026): the WKWebView extension-launch bridge is on for an --app that links
    # WebKit.framework (app_links_webkit, from the app's own load commands); webkit = on for any app, nowebkit = off. With it,
    # the genuine cfprefsd daemon that the app and the WebKit helpers share; extkit =
    # the hosted extensionkitservice (opt-in: ExtensionKit discovery answers an empty registry).
    # lab 3 0234: a hosted XCTest launch (frostline test, mode hosted) gets the bridge by the same rule when its test host links
    # WebKit.framework. Without it a test that loads a WKWebView waits forever: Wikipedia's Swift Testing
    # ArticleViewControllerTests.articleVCAccessesSchemeHandler awaits the article load with no timeout, so every hosted
    # Swift Testing run waited out the iteration bound (verdict37 1c). Logic launches (the xctest agent) stay off.
    xct_hosted = bool(xct) and xct.get('mode') == 'hosted'
    webkit_image = app_links_webkit(args.app_directory) if args.app_directory and (not args.xct or xct_hosted) and 'nowebkit' not in tokens else None   # route-exception: webkit
    # lab 2 C68: view services host WebKit. canon4.20: with the default view services, the bridge (and its cfprefsd) only for an app
    # that can present one (links SafariServices or AuthenticationServices), or with an explicit viewsvc
    auth_image = app_links_webkit(args.app_directory, (b'/SafariServices.framework/', b'/AuthenticationServices.framework/')) \
        if 'viewsvc' in tokens and not viewsvc_asked and webkit_image is None and args.app_directory and 'nowebkit' not in tokens else None
    # lab 3 v74 L3-0383: a UI test's app under test (xct ui_target, run.py's UIKitApplication demand job) is the WKWebView's UI
    # process, not the XCTRunner host the rule above reads: it gets the bridge by its own load commands, and run.py puts the bridge
    # into that job (launcher.c, LINUX_DISPLAY_UITARGET_WEBKIT_BRIDGE). Without it the target's WebKit helpers launched through the
    # stock ExtensionKit path, with a GPU process, and the web content never loaded (MEASURED lab 2 t59: Wikipedia's article blank,
    # 24 of 34 UI-test failures; no webkit_bridge record, WebKit.GPU requested by every target). FROSTLINE_UITEST_WEBKIT=0 = off.
    ui_target_webkit = None
    if xct_hosted and (xct.get('ui_target') or {}).get('path') and 'nowebkit' not in tokens and \
            os.environ.get('FROSTLINE_UITEST_WEBKIT', os.environ.get('FROSTLINE_CHILD_ENV_FROSTLINE_UITEST_WEBKIT', '1')) != '0':
        ui_target_webkit = app_bundle_links(Path(xct['ui_target']['path']))
    webkit = ('webkit' in tokens or webkit_image is not None or viewsvc_asked or auth_image is not None or ui_target_webkit is not None) \
        and 'nowebkit' not in tokens
    if webkit:
        print('canon3 webkit bridge on:', ('the app links SafariServices/AuthenticationServices (%s), view services' % auth_image) if auth_image else
              ('the UI test\'s app under test links WebKit.framework (%s)' % ui_target_webkit) if ui_target_webkit and not webkit_image else
              'variant' if not webkit_image else 'the app links WebKit.framework (%s)' % webkit_image, flush=True)
    # canon4.12 r12: one hosted extensionkitservice (lab 2 C17: XPC-service role library, no bridge needed), not tied to WebKit
    flags += ['--extensionkit-service'] if 'extkit' in tokens and '--runtime-base-layer' in flags else []
    flags += ['--webkit-bridge'] if webkit else []
    webgl_on, webgl_note = webgl_decision(tokens, webkit)
    flags += ['--webgl'] if webgl_on else []
    if webgl_note:
        print(webgl_note, file=sys.stderr if not webgl_on else sys.stdout, flush=True)
    # lab 3 v55 L3-0308: the genuine cfprefsd for every app (as launchd_sim runs it for every simulator app; was WebKit apps
    # only). CF's in-process direct mode writes an update of an existing plist only on its 10 s periodic sync
    # (_CFPrefsSynchronizer, DISPATCH_SOURCE_TYPE_INTERVAL 10000 ms) and keeps a per-process cache: an update by a short-lived
    # or second process was lost, and other processes read stale values.
    flags += ['--cfprefsd-daemon'] if '--runtime-base-layer' in flags else []
    flags += ['--no-keyboard-hosting'] if 'nokbhost' in tokens else []   # canon4.10 P106
    flags += ['--diag-verbs'] if 'diagverbs' in tokens else []   # canon4.10 P108 (diagnostics only)
    # lab 2 C47: system alerts (permission prompts) wait for a tap; alertallow answers them Allow at once (CI)
    flags += ['--system-alert-policy', 'allow'] if 'alertallow' in tokens else []
    flags += ['--software-keyboard'] if 'swkbd' in tokens else []   # canon4.9 P85: UIKit software keyboard (no forced HW mode)
    flags += ['--user-interface-style', uis[0][3:]] if uis else []   # canon4.10 P87 (lab 2 P80)
    flags += ['--posture', posture[0][len('posture.'):]] if posture else []   # lab 3 v189 posture P3
    flags += ['--status-bar-time', fixed_time] if fixed_time else []
    for t in dset:   # lab 2 C188
        flags += ['--device-setting', '%s=%s' % tuple(t.split('.')[1:])]
    for x in args.app_argument + app_args:
        flags += ['--app-argument=' + x]   # canon4.10 P87 (lab 2 P80)
    flags += ['--device-language', device_language, '--device-locale', device_locale] + \
        (['--device-locale-force'] if device_locale_force else [])   # lab 4 t92
    flags += ['--device-timezone', device_timezone] if device_timezone else []   # lab 5 r11
    flags += ['--start-date', dates[0][len('date.'):]] if dates else []   # frostline up --date
    # canon4.10 H12: lab 3 verdict25 (P89-P94) is on by default for generic apps and XCTest runs, as lab 3 runs them
    # (xct_drive5.sh: XCT_HID_TOLERANT/HOST_SYSTEM_CF/BOOTSTRAP_REPLY/FF_RETRY default 1); the baseline product keeps its validated
    # path.
    if args.app_directory or args.xct:
        flags += ['--hid-tolerant-connections', '--host-system-cf', '--first-frame-retry']
    # canon4.12: launchd answers a routine it does not implement with error 45; DisplayHost does the same for every --app/--xct
    # launch (MEASURED: with the AX runtime on, P141, an app sends routine 204 at launch; without the reply
    # DisplayHost ended: 'fatal unsupported-bootstrap-framing', no first UI, 2 of 2)
    if args.app_directory or args.xct:
        flags += ['--bootstrap-unknown-routine-reply']
        # canon4.10 H12 (lab 3 verdict26 0184 = P104): the DisplayHost RunningBoard service, as lab 3 runs it (rbstub); norbstub = off
        flags += [] if 'norbstub' in tokens else ['--runningboard-stub']
    # canon4.11 H13 (lab 3 verdict27, xct_drive7.sh XCT_TCCD/XCT_MCDEF/XCT_FBACT default 1): fresh-device answers for generic
    # apps and XCTest runs: the tccd stub (P112), ManagedConfiguration's effective settings from the genuine defaults (P117,
    # needs the base layer: P116 serves the MC bundle) and tolerant client scene actions (P113). The baseline product keeps its validated
    # path; nol3v27 = all off; notccd = the stub off.
    if 'nol3v27' not in tokens and (args.app_directory or args.xct):
        flags += [] if 'notccd' in tokens or 'tccdjob' in tokens else ['--tccd-stub']   # lab 2 C22: the genuine tccd job replaces the stub
        flags += ['--frontboard-tolerant-actions']
        flags += ['--mc-effective-settings'] if '--runtime-base-layer' in flags else []
    # canon4.11 (lab 4 L4-0027/0028, P120): damage-driven hosted frame pacing at the display refresh, default 60 Hz for every
    # launch: a tick renders only when a hosted/host CA context has a new changed seed, an unbound scene change is pending, the
    # last frame changed, or 1 s passed. pace120 = 120 Hz; pace30 = 30 Hz, a density setting: half the renders, animations at half rate; pacediag = the canon clock + stats; nopace = the canon4.10 clock.
    assert len(tokens & {'pace30', 'pace60', 'pace120', 'pacediag', 'nopace'}) <= 1, args.variant
    flags += [] if 'nopace' in tokens else ['--frame-pacing', 'diag'] if 'pacediag' in tokens else \
             ['--frame-pacing', 'damage', '--frame-pacing-hz', '30' if 'pace30' in tokens else '120' if 'pace120' in tokens or (time_scale > 1 and 'pace60' not in tokens) else '60']
    # lab 3 v61 L3-0331: under --time-scale the display clock samples at 120 Hz of app time (30 Hz wall at N = 4): a 60 Hz app's
    # every commit is shown (MEASURED TimeProbe N = 4: pace120 600/600 and 600/600 shown; pace60 600, 600, 591 -- the 60 Hz grid
    # beats against the app's commits); the scale pays for the extra renders. pace60 keeps 60 Hz.
    # canon4.12 r3 (lab 4 L4-0071/0074/0076): with damage pacing (the default) DisplayHost also runs QuartzCore's software raster
    # bands on a persistent pool and memoizes its SDF span samplers (lab 4: both whenever pace60 is on; both refuse themselves on a
    # QuartzCore whose pinned words differ). swpool / sdfmemo force them.
    paced = 'nopace' not in tokens and 'pacediag' not in tokens
    flags += ['--sw-raster', 'pool'] if 'swpool' in tokens or paced else []
    flags += ['--sw-sdf-memo'] if 'sdfmemo' in tokens or paced else []
    # Named launch roots use the same device identity as the trust CLI.
    trust_dir = trust_roots.device_roots(FL_STATE, os.environ.get('FROSTLINE_DEVICE'))
    flags += ['--trust-roots', str(trust_dir)] if trust_dir.is_dir() else []   # emptied (untrust --all): the runner drops a kept store
    # canon4.25 goal 1: the app's saved data on this device (frostline up; run.sh saves it back when the launch ends)
    app_data = os.environ.get('FROSTLINE_APP_DATA_STORE')
    stored = bool(app_data and not overlay_requested and args.app_directory and not args.xct)   # route-exception: app_data
    if stored:
        flags += ['--app-data-store', app_data]
    # a warm phone starts with the saved data of the app it was started for; that is saved to only once a claim has named it
    flags += standby_store_flags(os.environ, tokens, bool(args.app_directory and not args.xct and not overlay_requested))   # route-exception: app_data
    flags += launch_secrets_flags(os.environ)
    flags += standby_secrets_flags(os.environ, tokens)
    flags += ['--full-record'] if 'fullrecord' in tokens else []   # lab 4 L4-0129 (diagnostic)
    # lab 4 L4-0114/L4-0119: the provider's daemons map the admitted shared cache by default (L4-0074 was opt-in). MEASURED lab 4
    # turn 28: cold, the C52 share group's sharingd read 669 MB of framework images from disk beside the cache; on the cache
    # 297 MB (trustd and securityd map it too). Turn 11: -208 MB private dirty per app.
    flags += ['--daemon-dyld-cache']
    # lab 2 t176: DisplayHost maps the admitted cache too when run.py's pin self-check passes (default; nodhcache or
    # FROSTLINE_CHILD_ENV_FROSTLINE_DISPLAYHOST_CACHE=0 forces it off). MEASURED lab 6: DisplayHost 2.58 -> 1.41 CPU-s in `up`.
    assert len(tokens & {'dhcache', 'nodhcache'}) <= 1, args.variant
    flags += ['--no-displayhost-dyld-cache'] if 'nodhcache' in tokens else ['--displayhost-dyld-cache']
    # canon4.10 H12: XCTest runs get app group containers by default, as lab 3 runs them (xct_drive5.sh XCT_APPGROUP=1)
    if args.xct and 'appgroup' not in tokens and 'noappgroup' not in tokens:
        flags += ['--app-group-containers']
    if args.app_directory:
        assert args.app_receipt_sha256 and sha(Path(args.app_directory) / 'receipt.json') == args.app_receipt_sha256, 'app receipt differs'
        flags += ['--app-receipt-sha256', args.app_receipt_sha256]
    run_name = prepare_run(FL_STATE)
    flags += ['--run-name', run_name]   # both routes: the runner only checks what the host made
    if not overlay_requested:
        geo = geo_cache_flags(FL_STATE, run_name, stored, os.environ)
        flags += geo + map_flags(pcfg.protected, flag_value(flags, '--runtime-base-layer-receipt'), geo, os.environ, flag_value(flags, '--screen-scale'))
    if not INSTALLED:   # canon4.10 H13: the lab launcher chain (main lab only)
        frozen = lab_runner_folder(worker)   # the runner writes its run to STATE/launch/r (prepare_run), the worker reads it there
        assert worker.count("ROOT/'%s/r'" % frozen) >= 1, 'the lab worker reads no run folder'
        worker = worker.replace("ROOT/'%s/r'" % frozen, "ROOT/'launch/r'")
        insertion = (" pin('" + runner + "','" + runner_sha + "')\n"
                     " app[app.index(str(TOOL/'" + frozen + "/run.py'))]='" + runner + "'\n"
                     " app[app.index('" + runner + "')+1:app.index('" + runner + "')+1]=" + repr(flags) + "\n")
        insertion = " pin(%r,%r)\n" % (runner_source, runner_entry['implementation_sha256']) + insertion
        if args.app_directory:
            insertion += " app[app.index('--app-directory')+1]=" + repr(str(args.app_directory)) + "\n"
        if xct:
            insertion += " app[app.index('" + runner + "')+1:app.index('" + runner + "')+1]=['--xct'," + repr(str(Path(args.xct).resolve())) + "]\n"
            if xct['mode'] == 'logic':   # the xctest agent takes the bundle path last: no -AppleLanguages/-AppleLocale after it
                insertion += " for f in ('--language','--locale'):\n  i=app.index(f);del app[i:i+2]\n"
        worker = worker.replace(marker, insertion + marker, 1)
        iohid_marker = " app.insert(app.index('--genuine-ca-server')+1,'--hid-delivery-transport-refusal')"
        worker = sub1(worker, iohid_marker, " app.insert(app.index('--genuine-ca-server')+1,'--iohid-transport')\n" + iohid_marker, 'iohid')
    pick = recipe.get('additions_glass')
    if xct:
        pick = recipe.get('additions_xct')   # canon4.16: absent until setup --derive --xctest-platform DIR
        if pick is None:
            raise SystemExit('frostline: XCTest needs the Xcode XCTest files: frostline setup --derive --xctest-platform DIR')
    # canon4.9 H11: generic apps (frostline up --app) get the car additions by default: without the genuine 23F77 CoreUI
    # DesignLibrary .car repositories UIKit's system colours (labelColor, secondaryLabel, systemBlue ...) resolve to clear, so
    # SwiftUI text, placeholders, SF Symbols and typed text draw invisibly (MEASURED: Ice Cubes c4.8-w-ic vs c4.9-ic-car2).
    # The baseline product keeps its validated additions-glass.
    if args.app_directory and not xct and 'additions_car' in recipe:   # route-exception: car; lab 2 wave 1: + the genuine 23F77 CoreUI DesignLibrary .car repositories
        pick = recipe['additions_car']
    if pick is None:
        raise SystemExit('frostline: this kit has no additions for this iOS runtime: it cannot start an app on it.')
    additions_dir, additions_sha = pick['path'], pick['receipt_sha256']
    assert sha(Path(additions_dir) / 'receipt.json') == additions_sha, 'canon3 additions receipt differs'
    if not INSTALLED:   # canon4.10 H13: the lab launcher chain (main lab only)
        old_dir = '/home/user/work/ios-linux-lab/runtime-memory-20261031T033747Z-cda818/input/addons/trampolines'
        old_receipt = 'b91e067fa43cf491c3b13a2524e0675d7a3fb52d4820a910bc7db065e4cbee4d'
        swap = (" i=app.index('--runtime-additions');assert app[i+1]=='" + old_dir + "' and "
                "app[i+2]=='--runtime-additions-receipt' and app[i+3]=='" + old_receipt + "'\n"
                " app[i+1]='" + additions_dir + "';app[i+3]='" + additions_sha + "'\n")
        worker = worker.replace(marker, swap + marker, 1)
        launcher['WORKER_SOURCE'] = worker
        print('canon4.6 launch: app_seconds=%d variant=%s census=%s additions=%s app=%s flags=%s' % (
            args.app_seconds, args.variant or '-', args.census, additions_sha[:8], args.app_directory or 'baseline', flags), flush=True)

        sys.argv = [
            'launcher.py',
            '--core-record', str(new_path),
            '--core-sha256', new_sha,
            '--gate-record', '/run/ios-linux-lab-1000/arm-workqueue/incremental-gates/h85-r2-gates-20261101T150305Z-bbd80e/seal-20261101T161003Z/receipt.json',
            '--gate-sha256', 'e638a30d330d71478eb9821c5809f68f49e1b5e5d96136910f8e78abfdd65b48',
            '--admission-record', '/run/ios-linux-lab-1000/arm-workqueue/incremental-gates/h85-r2-gates-20261101T150305Z-bbd80e/seal-20261101T161003Z/admission-B.json',
            '--admission-sha256', 'a7ecbad33398742f32f59f506445fe79bc97ee35d2360026a70737f03c2c8577',
            '--build-record', args.build_record,
            '--build-sha256', args.build_sha256,
        ]
        launcher['main']()
    else:
        installed_launch(args, recipe, flags, runner, runner_sha, new_path, new_sha, xct, additions_dir, additions_sha)


# ---------------------------------------------------------------------------------------------------------------------
# canon4.10 H13: installed mode (an unpacked kit, FROSTLINE_HOME). No lab launcher, gate records or toolchain: the kit's
# runner runs in a systemd --user unit with the same limits, from the kit's core artifacts, the inputs `frostline setup`
# derived from the user's own genuine runtime (STATE/machine.json) and the kit's prebuilt tool steps.
# ---------------------------------------------------------------------------------------------------------------------
def machine_state():
    m = FL_STATE / 'machine.json'
    if not m.is_file():
        raise SystemExit('no %s: run `frostline setup` first (it fetches the runtime and derives the inputs)' % m)
    return json.loads(m.read_text())


APP_SERVICES_EXTENSION_POINTS = {   # canon4.18: extension points the app itself resolves through LaunchServices at run time
    'com.apple.fileprovider-nonui': 'File Provider extension',
}


def device_identifiers_dir(pcfg):
    """lab 2 C63: the identifierForVendor seed directory of this launch's device (C61). A solo session keeps
    <protected>/device-identifiers (its seed is unchanged); a device session (FROSTLINE_DEVICE, lab 4 L4-0097) has its own,
    <protected>/device-identifiers/devices/<name>, so concurrent devices on one host are different devices to an app, and one
    device keeps its identifiers across sessions. A name outside the CLI's DEVICE_RE (or 'auto', not yet resolved) is refused."""
    d = FC.protected_dir(pcfg, 'device-identifiers')
    dev = os.environ.get('FROSTLINE_DEVICE') or ''
    if not dev:
        return d
    if not re.fullmatch(r'[0-9A-Za-z][0-9A-Za-z-]{0,15}', dev):
        raise SystemExit('launch.py: FROSTLINE_DEVICE %r is not a device name' % dev)
    d = d / 'devices' / dev
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


FLUTTER_METAL_NEED = ('libFrostlineIndiumMetal.dylib', 'frostline-vulkan/libvulkan.so.1', 'frostline-vulkan/libvulkan_lvp.so',
                      'frostline-vulkan/lvp_icd.json')   # run.py's indium_metal provisioning check


METAL_DEVICE_SYMBOLS = (b'\x00_MTLCreateSystemDefaultDevice\x00', b'\x00_MTLCopyAllDevices\x00')
# lab 3 v71 (L3-0374): an image that links MapKit (or SwiftUI's Map) draws maps through VectorKit, whose Metal device request
# the layer answers (FLIndiumMetal's system renderer list). FROSTLINE_METAL_RULE=nomap leaves them out (the A/B).
MAPKIT_IMAGES = (b'/System/Library/Frameworks/MapKit.framework/MapKit\x00',
                 b'/System/Library/Frameworks/_MapKit_SwiftUI.framework/_MapKit_SwiftUI\x00')


def _bundle_execs(app):
    """The app's own images: the main executable, Xcode's <App>.debug.dylib (debug builds keep the code there), other
    top-level dylibs, and each embedded framework's executable or dylib. Not PlugIns (other processes)."""
    import plistlib
    out = []
    try:
        ex = plistlib.loads((app / 'Info.plist').read_bytes()).get('CFBundleExecutable')
    except Exception:   # noqa: BLE001
        ex = None
    if ex and (app / ex).is_file():
        out.append(app / ex)
    out += sorted(p for p in app.glob('*.dylib') if p.is_file())
    fw = app / 'Frameworks'
    if fw.is_dir():
        for d in sorted(fw.iterdir()):
            if d.suffix == '.framework':
                try:
                    e = plistlib.loads((d / 'Info.plist').read_bytes()).get('CFBundleExecutable') or d.stem
                except Exception:   # noqa: BLE001
                    e = d.stem
                if (d / e).is_file():
                    out.append(d / e)
            elif d.suffix == '.dylib' and d.is_file():
                out.append(d)
    return out


def metal_device_users(app):
    """canon4.24 goal 2: the app's own images that import MTLCreateSystemDefaultDevice or MTLCopyAllDevices (the two calls the
    Indium layer answers in app images): their symbol names are NUL-delimited in the string table / chained-fixups import
    table. A read-only scan of the mapped files (MEASURED main lab: 1-180 ms for 27 apps, 5 MB-370 MB of images). The images
    are the ones dyld maps at launch anyway, so the page cache is warm for the launch afterwards."""
    import mmap
    users = []
    for im in _bundle_execs(app):
        try:
            with open(im, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                if any(mm.find(s) >= 0 for s in METAL_DEVICE_SYMBOLS):
                    users.append(im.name)
                elif os.environ.get('FROSTLINE_METAL_RULE') != 'nomap' and any(mm.find(s) >= 0 for s in MAPKIT_IMAGES):
                    users.append(im.name + ' (MapKit)')
                elif os.environ.get('FROSTLINE_METAL_RULE') != 'imports' and _image_links(im, (b'/RealityKit.framework/',)):
                    # lab 3 v76 L3-0388: RealityKit renders through CoreRE, which asks for the default device itself (the layer's
                    # renderer list answers it). FROSTLINE_METAL_RULE=imports = off.
                    users.append(im.name + ' (RealityKit)')
                elif os.environ.get('FROSTLINE_METAL_RULE') != 'imports' and _image_links(im, (b'/Metal.framework/', b'/SceneKit.framework/')):
                    # lab 3 v74 L3-0384: an image that links Metal.framework (strong or weak) reaches a device some other way
                    # (MTKView/CAMetalLayer preferredDevice, a device from a framework it embeds). metal-batch 12-06: SceneKit too; without
                    # a device it draws on the software GL renderer (golden board 4.38.28: herebedragons without floor or shadows, glTF
                    # magenta); the layer gives SceneKit, SpriteKit and QuartzCore the device by name. FROSTLINE_METAL_RULE=imports = off.
                    users.append(im.name + ' (Metal.framework or SceneKit)')
        except (OSError, ValueError):
            continue
    if not users and os.environ.get('FROSTLINE_METAL_RULE') != 'nomap':
        users += _python_mapkit_users(app)
    return users


# lab 3 v146: a Python app (BeeWare/Toga, rubicon-objc) loads MapKit at run time with load_library("MapKit"), so no image of
# the bundle links it and the layer stayed off: MKMapView then drew only its beige plane (MEASURED lab 3 v146, Toga
# MapView Demo: 0 Indium lines; with the layer on, VectorKit draws its grid). The scan reads only .py files under the
# bundle's app_packages/ and app/ trees, at most 4000 files and 256 KB each.
_PY_DYNAMIC_MAPKIT = (b'load_library("MapKit")', b"load_library('MapKit')", b'/MapKit.framework/MapKit')


def _python_mapkit_users(app):
    seen = 0
    for top in ('app_packages', 'app'):
        root = app / top
        if not root.is_dir():
            continue
        for p in root.rglob('*.py'):
            seen += 1
            if seen > 4000:
                return []
            try:
                if p.stat().st_size <= 262144 and any(s in p.read_bytes() for s in _PY_DYNAMIC_MAPKIT):
                    return ['%s/%s (MapKit, loaded by Python)' % (top, p.relative_to(root))]
            except OSError:
                continue
    return []


GAME_CANVAS_LINKS = (b'/SpriteKit.framework/', b'/GLKit.framework/', b'/OpenGLES.framework/')
GAME_CANVAS_CLASSES = tuple(b'\x00_OBJC_CLASS_$_%s\x00' % c for c in (b'SKView', b'SKScene', b'GLKView', b'GLKViewController', b'EAGLContext'))
MONOGAME = 'MonoGame.Framework.dll'   # its view's CAEAGLLayer is as many pixels as the screen says (iOSGameView.cs: ContentsScale = Window.Screen.Scale)
# SDL 2's word for "no canvas at the screen's own scale" (SDL_hints.h SDL_HINT_VIDEO_HIGHDPI_DISABLED, read from the environment). SDL 3 has none.
SDL2_CANVAS_AT_ONE = b'SDL_VIDEO_HIGHDPI_DISABLED'


DEVICE_TYPE_DEFAULT = 'iphone-17'   # device-sizes step 1: 402 x 874 pt, today's device
DEVICES = Path(__file__).resolve().parents[1] / 'devices'


def device_profile_path(device_type, devices=None):
    """device-sizes step 1: the profile file for DEVICE_TYPE (an id in stack/devices); SystemExit names the known ids"""
    devices = Path(devices) if devices else DEVICES
    path = devices / (device_type + '.json')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,40}', device_type) or not path.is_file():
        known = sorted(p.stem for p in devices.glob('*.json')) if devices.is_dir() else []
        raise SystemExit('frostline: unknown device type %r (known: %s)' % (device_type, ', '.join(known) or 'none: no %s' % devices))
    return path


SCREEN_SCALE_DEFAULT_AUTO = True   # lab 3 v128 (canon4.37.2 had False): see main()


def screen_scale_subject(app_directory, xct):
    """lab 3 v128: (app bundle or None, whose) the default screen scale is decided by. frostline test puts the XCTRunner (or the
    Xcode-built *UITests-Runner.app) in the input's expanded/ and a UI test's app under test in target/ (xct ui_target path), which
    runs as its own process on the same screen: that app decides, so a Flutter UI-test target gets 1x as it does under up. A hosted
    unit test's host app and every other launch: the input's app."""
    target = (xct or {}).get('ui_target') or {}
    if target.get('path'):
        return Path(target['path']), "the UI test's app under test"
    apps = sorted((Path(app_directory) / 'expanded').glob('*.app')) if app_directory else []
    return (apps[0], 'the app') if apps else (None, None)


def screen_scale_auto(app):
    """lab 3 v126: (scale, why). The default scale apps are told is 3 (the iPhone 17's), as on the Mac simulator: UIKit, SwiftUI and
    WebKit draw backing stores at 3x and DisplayHost's composite samples them into its 1x framebuffer (MEASURED lab 3 v126 c438s:
    first UI +0.19 s median over 16 apps, composite +1.1-1.4 ms per frame, 3-4 % fewer frames while scrolling). An app whose
    whole screen is one GPU canvas sizes that drawable by the scale too (9x the pixels at 3x: SceneKit on Metal 60 -> 17 fps,
    lab 3 v125), so it is told 1x when that is certain from the bundle: it embeds Flutter, or its own code (the main executable
    and its top-level dylibs) links SpriteKit, GLKit or OpenGLES in an image that does not link SwiftUI, does not link all three
    unused (.NET) and does not leave OpenGL ES to SDL 2 (sdl2_canvas). An App Store games
    category is NOT enough (parity-ui 12-06, MEASURED lab 4): an app told 1x sees a 402 x 874 px screen, and one that sizes its UI
    from physical pixels draws it differently from the Mac (RetroArch picks 163 dpi below 2208 px, 81 above: its whole UI 2x,
    6 board steps); Gearboy and Moonlight are UIKit screens that cost the same at 3x (0.6 % CPU at either scale). Compose (Skiko) is 3x (MEASURED lab 3 r10, 7 apps). Linking SceneKit or Metal, or importing MTLCreateSystemDefaultDevice, is NOT enough: UIKit apps do it for one view
    (MEASURED v126: SwiftHub links SceneKit, BikeShare and Organic Maps import a Metal device, Home Assistant/Wikipedia/Go Map
    embed WebRTC/Rive/MapLibre). A Metal or SceneKit game runs at 3x unless launched with --scale 1."""
    app = Path(app)
    if (app / 'Frameworks/Flutter.framework/Flutter').is_file():
        return 1, 'whole-screen GPU canvas: Flutter.framework'
    own = [x for x in _bundle_execs(app) if x.parent == app]
    # lab 3 v128: an app on a deferred-content script stack (frostline_markers.py) draws with UIKit; its OpenGLES link is a
    # module's view (a GL view module in two test apps, Streamyfin one of them, MEASURED). The other at 3x: the core flow (share sheet)
    # 2/2, first UI 9.2-11.2 s vs 9.2 s at 1x, 0 faults.
    import frostline_markers
    stack_classes = tuple(c.encode() for e in frostline_markers.load(FL_HOME if INSTALLED else Path(__file__).resolve().parents[2])
                          ['deferred_content'] for c in e['classes'])
    script_stack = _images_containing(own, stack_classes) if stack_classes else None
    # lab 3 r10: a SwiftUI image's OpenGLES/GLKit/SpriteKit link is one view's (Yattee's player): 1x only without the SwiftUI link
    for im in own:
        # .NET links every framework of the SDK into an app that its linker did not trim, these three among them (two .NET MAUI
        # apps of the board, plain UIKit pages). All three linked and no canvas class of theirs used: the list says nothing. A game
        # written in .NET names its canvas in its assemblies, where this does not look: MonoGame's is known by its own file
        if (all(_image_links(im, (lib,)) for lib in GAME_CANVAS_LINKS) and not _images_containing([im], GAME_CANVAS_CLASSES)
                and not any(any(app.glob(where + MONOGAME)) for where in ('', '.*/', '.*/*/'))):
            continue
        for lib in GAME_CANVAS_LINKS:
            if _image_links(im, (lib,)):
                if _image_links(im, (b'/SwiftUI.framework/',)) or lib == b'/OpenGLES.framework/' and (script_stack or sdl2_canvas(im)):
                    continue
                return 1, 'whole-screen GPU canvas: %s links %s' % (im.name, lib.decode().strip('/'))
    return 3, 'draws with UIKit/SwiftUI/WebKit' + (' (a script stack)' if script_stack else '')


def sdl2_canvas(im):
    """whether IM holds SDL 2. Its OpenGL ES canvas has the scale the game asks SDL for and not the screen's: one pixel a point, or the
    screen's with SDL_WINDOW_ALLOW_HIGHDPI, which sdl2_canvas_env switches off. So such an app is told the device's scale, its canvas
    costs what it did, and what UIKit draws is sharp (Moonlight: UIKit pages, SDL for sound and game controllers only)."""
    return _image_string(im, SDL2_CANVAS_AT_ONE)


def sdl2_canvas_env(app):
    """the name of the app's environment that keeps an SDL 2 canvas over OpenGL ES at one pixel a point, or None: no such app. Only for
    the scale this file chose: `up --scale 3` gives the game what it asks for, and so does the name set to 0 by the caller. A UI test's
    app under test has an environment of its own and does not get it.
    MEASURED 2026-12-26, 8 CPUs, an SDL 2.30.10 game that asks for the screen's scale, pictures a second: 85 on a 1x screen, 10.5 at 3x,
    84 at 3x with this name set; a game that does not ask: 84 at 3x."""
    app = Path(app)
    if any(x.parent == app and _image_links(x, (b'/OpenGLES.framework/',)) and sdl2_canvas(x) for x in _bundle_execs(app)):
        return 'FROSTLINE_CHILD_ENV_' + SDL2_CANVAS_AT_ONE.decode()
    return None


def _image_string(im, word):
    """whether IM (the arm64 slice of a fat file) has WORD among its string literals, __TEXT,__cstring: where the compiler puts what a
    C program names, so the rest is not read. An app that holds a whole browser or a script stack is large (MEASURED: one of 377 MB,
    80 ms for the whole file at every start, 1 ms for its strings). An image without that section is read whole."""
    import mmap
    import struct
    try:
        if not im.is_file() or im.is_symlink():
            return False
        with im.open('rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            base = 0
            if mm[:4] == b'\xca\xfe\xba\xbe':
                for i in range(min(struct.unpack('>I', mm[4:8])[0], 16)):
                    cpu, _, off, _, _ = struct.unpack('>5I', mm[8 + 20 * i:28 + 20 * i])
                    if cpu == 0x0100000c:
                        base = off
            if mm[base:base + 4] != b'\xcf\xfa\xed\xfe':
                return False
            at = base + 32
            for _ in range(struct.unpack('<I', mm[base + 16:base + 20])[0]):
                cmd, size = struct.unpack('<II', mm[at:at + 8])
                if size < 8:
                    break
                if cmd == 0x19 and mm[at + 8:at + 24].rstrip(b'\0') == b'__TEXT':   # LC_SEGMENT_64, its sections behind it
                    for q in range(at + 72, at + 72 + 80 * struct.unpack('<I', mm[at + 64:at + 68])[0], 80):
                        if mm[q:q + 16].rstrip(b'\0') == b'__cstring':
                            n, off = struct.unpack('<QI', mm[q + 40:q + 52])
                            return mm.find(word, base + off, base + off + n) >= 0
                at += size
            return mm.find(word) >= 0
    except (OSError, ValueError, struct.error):
        return False


def _images_containing(images, needles):
    """lab 3 v128: the name of the first image (a regular Mach-O file) whose bytes hold one of needles, else None. A read-only
    mmap scan as metal_device_users does (MEASURED lab 3: 0-175 ms per app over 30 apps; the images are mapped at launch anyway)."""
    import mmap
    for im in images:
        try:
            if not im.is_file() or im.is_symlink():
                continue
            with open(im, 'rb') as f:
                if f.read(4) not in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe'):
                    continue
                with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                    if any(mm.find(n) >= 0 for n in needles):
                        return im.name
        except (OSError, ValueError):
            continue
    return None


def webgl_tokens(tokens, saved):
    """(tokens, by): the app's SAVED WebGL setting (frostline up's FROSTLINE_WEBGL_SAVED on an installed kit: 'learned', 'set' or 'off';
    none when the caller's variant names webgl or nowebgl, or on a UI test, which cannot take the variant) decides over what a
    recipe replays, and by is who turned WebGL on by it. Without one, nowebgl takes webgl away."""
    if saved in ('learned', 'set'):
        return (tokens - {'nowebgl'}) | {'webgl'}, saved
    if saved == 'off' or 'nowebgl' in tokens:
        return tokens - {'webgl'}, ''
    return tokens, ''


def webgl_decision(tokens, webkit):
    """webgl lane (tests/test_webgl.py): (on, note). The variant webgl puts the Indium Metal layer into WebKit's GPU helper, for
    WebGL in WKWebView (run.py --webgl, FrostlineWebKitBridge); it needs the WebKit bridge, which is on for an app that links
    WebKit (or variant webkit). Off by default."""
    if 'webgl' not in tokens:
        return False, None
    if not webkit:
        return False, 'frostline: variant webgl ignored: the WebKit bridge is off (the app does not link WebKit; add variant webkit)'
    return True, 'webgl: WKWebView WebGL on (Indium Metal layer in WebKit\'s GPU helper, device for WebCore and ANGLE only)'


def uitarget_indium_decision(xct, tokens, env, recipe, auto=None):
    """lab 2 C180 (t70: a pure function, tests/test_uitarget_indium.py): (on, rule) for the Indium layer in a UI test's app under
    test. Off without a ui_target, with noindiummetal, or with FROSTLINE_UITEST_INDIUM=0 (or its FROSTLINE_CHILD_ENV_ form); then
    rule is None. Otherwise rule = flutter_metal_auto on the target's own images (auto: an injectable stand-in), and on = the rule
    says on, or indiummetal forces it (run.py then refuses a kit that does not provision the layer). The XCTRunner host's rule
    is separate (launch's indiummetal check) and never decides this one."""
    target = (xct or {}).get('ui_target') or {}
    if not target.get('path') or 'noindiummetal' in tokens or \
            env.get('FROSTLINE_UITEST_INDIUM', env.get('FROSTLINE_CHILD_ENV_FROSTLINE_UITEST_INDIUM', '1')) == '0':
        return False, None
    rule = (auto or flutter_metal_auto)(None, recipe, app=Path(target['path']))
    return bool(rule.get('on') or 'indiummetal' in tokens), rule


# install.sh's Metal step installs these (the kit's lavapipe links libLLVM.so.19.1, libdrm); the refusal names those a host lacks
METAL_LIBRARY_PACKAGES, SHADER_COMPILER_PACKAGES = ('libllvm19', 'libdrm2'), ('clang-19', 'llvm-19', 'llvm-19-dev')


@functools.cache
def host_libraries(path):
    """what ldd says of the library at PATH and what ldconfig has. Asked once: a launch wants it for its app and for the runtime's daemons"""
    return tuple(subprocess.run(argv, capture_output=True, text=True, timeout=30) for argv in (['ldd', path], ['/sbin/ldconfig', '-p']))


def metal_host(lib, msl_dir=None, home=None):
    """What the host gives the layer at lib (an additions usr/lib): {'missing': apt packages, 'detail': what failed, 'msl': the
    installed kit's run-time shader compiler check (msl_dir) or None, 'warm': host libraries the layer maps}"""
    p, q = host_libraries(str(Path(lib) / 'frostline-vulkan/libvulkan_lvp.so'))
    detail = sorted({l.split()[0] if '=>' in l else l.strip()[:160] for l in (p.stdout + p.stderr).splitlines() if 'not found' in l}) + ([] if p.returncode == 0 else ['ldd rc %d' % p.returncode])
    detail += [] if 'libLLVM.so.19.1 ' in q.stdout and os.environ.get('FROSTLINE_TEST_NO_HOST_VULKAN') != '1' else ['libLLVM.so.19.1']
    warm = [l.split('=>')[1].split()[0] for l in p.stdout.splitlines() if '=>' in l and l.split('=>')[1].strip().startswith('/')]
    warm += [l.split('=>')[1].strip() for l in q.stdout.splitlines() if 'libLLVM.so.19.1 ' in l and '=>' in l][:1]
    out = {'missing': list(METAL_LIBRARY_PACKAGES) if detail else [], 'detail': detail, 'msl': None, 'warm': warm}
    if msl_dir is not None and Path(msl_dir).is_dir():   # Skia canvases, ANGLE, some games: -[MTLDevice newLibraryWithSource:]
        sys.path.insert(0, str(msl_dir))
        import flmsl_service as FS
        out['msl'] = m = FS.check(msl_dir, home)
        out['missing'] += list(SHADER_COMPILER_PACKAGES) if m.get('missing') else []
        detail += [] if m.get('usable') else ['shader compiler: %s' % (m.get('hint') or m.get('detail'))]
    return out


def metal_layer(recipe, msl=True):
    """(the layer's usr/lib, metal_host's answer), or None when an additions tree of the recipe does not provision the layer (run.py
    refuses such a launch). msl: also check the installed kit's run-time shader compiler."""
    trees = [recipe[k]['path'] for k in ('additions', 'additions_glass', 'additions_car') if isinstance(recipe.get(k), dict)]
    libs = [Path(t) / 'resources/usr/lib' for t in trees]   # the dir that holds receipt.json (launch asserts it)
    if not libs or any(not (l / n).is_file() for l in libs for n in FLUTTER_METAL_NEED):
        return None
    return libs[0], metal_host(libs[0], *((FL_HOME / 'frostline/runtime/indium-metal/msl', FL_HOME) if INSTALLED and msl else ()))


def flutter_metal_auto(app_directory, recipe, app=None):
    """canon4.22: {'need': bool, 'on': bool, 'why': str}. need = the app draws through Metal: it embeds Flutter.framework, or one
    of its own images imports MTLCreateSystemDefaultDevice/MTLCopyAllDevices or links MapKit/Metal/SceneKit/RealityKit (canon4.24
    goal 2: the layer creates its device only on that first call). on = need, every additions tree of the recipe provisions the
    layer and the host gives it all it needs (metal_host). need and not on: metal_refusal (never a blank launch, 12-14).
    FROSTLINE_METAL_RULE=flutter: canon4.22's Flutter-only rule (the A/B). Any error counts as need=False."""
    try:
        # lab 2 C180: app = one .app bundle (a UI test's app under test) instead of the receipt's expanded app
        apps = [Path(app)] if app is not None else sorted((Path(app_directory) / 'expanded').glob('*.app'))
        flutter = bool(apps) and (apps[0] / 'Frameworks/Flutter.framework/Flutter').is_file()
        users = [] if not apps or flutter or os.environ.get('FROSTLINE_METAL_RULE') == 'flutter' else metal_device_users(apps[0])
        if not flutter and not users:
            return {'need': False, 'on': False, 'why': 'no Metal device use'}
        why = 'Flutter.framework' if flutter else 'imports MTLCreateSystemDefaultDevice or links MapKit/Metal: %s' % ', '.join(users[:3])
        if (layer := metal_layer(recipe)) is None:
            return {'need': True, 'on': False, 'why': why, 'detail': ['this kit does not provision the Indium Metal layer']}
        lib, host = layer
        # the host libraries the layer maps (~200 MB: libLLVM 19 for lavapipe and Iridium, ICU data): read ahead
        return dict(host, need=True, on=not host['detail'], why=why, warm=[str(lib / n) for n in FLUTTER_METAL_NEED] + host['warm'])
    except Exception as e:
        return {'need': False, 'on': False, 'why': 'check failed: %r' % e}


def metal_refusal(rule, who='this app'):
    """{'message', 'next', 'or', 'missing'} for an app that needs Metal on a host or kit that cannot give it (the rule's need and
    not on), else None. `or` is the explicit choice: a variant that launches it anyway."""
    if not rule or not rule.get('need') or rule.get('on'):
        return None
    miss = rule.get('missing') or []
    return {'message': '%s draws with Metal (%s) and this machine cannot run it yet: %s; launched now it would come up ready but '
            'draw blank' % (who, rule['why'], '; '.join(rule.get('detail') or [])), 'missing': miss,
            'next': 'sudo apt install ' + ' '.join(miss) if miss else 'frostline doctor',
            'or': '--variant ' + ('indiummetal (Metal, but what it compiles while running stays blank)' if miss and set(miss) <= set(SHADER_COMPILER_PACKAGES)
                                  else 'noindiummetal (no Metal: its Metal views stay blank)')}


# Runtime daemons that draw with Metal inside the runtime's own frameworks (no image of theirs imports it), by launchd job: the
# launcher's daemon tag. MEASURED lab 13 .47: without a device iconservicesagent looked up com.apple.metal.simulator.iconservicesagent
# (124), trapped in CoreUI and was relaunched as a crash, so every Settings row icon was a grey tile.
# Pictures of maps (MKMapSnapshotter) are drawn in MapKit's service: without a device VectorKit gives up and the app gets MKErrorDomain 2.
METAL_DAEMONS = {'com.apple.iconservices.iconservicesagent': 'iconservicesagent',
                 'com.apple.MapKit.SnapshotService': 'com_apple_mapkit_snapshotservice'}


def daemon_metal_jobs(jobs, recipe, tokens):
    """(tags for run.py --daemon-indium-metal, why): the METAL_DAEMONS among the jobs when the layer is ready (metal_layer, no
    run-time shader compiler needed); noindiummetal = none. A failed probe counts as off."""
    tags = [METAL_DAEMONS[j] for j in jobs if j in METAL_DAEMONS]
    if not tags or 'noindiummetal' in tokens:
        return [], 'noindiummetal' if tags else 'no Metal daemon among the jobs'
    try:
        layer = metal_layer(recipe, msl=False)
    except Exception as e:
        return [], 'check failed: %r' % e
    if layer is None or layer[1]['detail']:
        return [], 'host lacks %s' % ', '.join(layer[1]['detail'][:3]) if layer else 'this kit does not provision the Indium Metal layer'
    return tags, 'the layer is provisioned and the host loads it'


def metal_readahead(paths):
    """canon4.22: page the layer's host libraries in while the device boots (a detached reader; the app child maps them ~8 s
    later). From a cold disk they are ~5 s at ~57 MB/s (INFERRED from the sizes; Habo first launch 15.2 s vs 12.7 s warm, MEASURED)."""
    paths = [x for x in dict.fromkeys(paths) if os.path.isfile(x)][:64]
    if not paths or os.environ.get('FROSTLINE_METAL_READAHEAD') == '0':   # 0 = off (the A/B)
        return
    code = ('import os,sys\nfor f in sys.argv[1:]:\n try:\n  fd=os.open(f,os.O_RDONLY)\n'
            '  while os.read(fd,1<<22): pass\n  os.close(fd)\n except OSError: pass\n')
    try:
        subprocess.Popen([sys.executable, '-I', '-c', code] + paths, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        pass


def app_tcc_prompt_need(app_directory, tokens, base_layer_default, xct):
    """Select genuine TCC for eligible apps with a usage description for an interactive prompt.

    The app under a UI test is asked about as the same app of an `up`; an app that only hosts a test bundle about the stores of Contacts,
    calendars and reminders. Explicit jobs and opt-outs retain precedence.
    """
    if (not app_directory or not base_layer_default or
            tokens & {'tccdjob', 'services', 'noservices', 'noautoservices', 'notccd', 'nol3v27', 'notccprompt'}):
        return None
    import plistlib
    root = Path(app_directory)
    # a daemon asks for the app (its audit token): only the genuine tccd asks the user then, and knows whose question it is
    stores = ('NSContactsUsageDescription', 'NSCalendarsUsageDescription', 'NSCalendarsFullAccessUsageDescription',
              'NSCalendarsWriteOnlyAccessUsageDescription', 'NSRemindersUsageDescription', 'NSRemindersFullAccessUsageDescription')
    # the camera and speech: without the genuine tccd the app's question is refused at once and nobody sees it
    keys = ('NSMicrophoneUsageDescription', 'NSCameraUsageDescription', 'NSSpeechRecognitionUsageDescription', 'NSMotionUsageDescription') + stores
    keys += ('NSPhotoLibraryUsageDescription', 'NSPhotoLibraryAddUsageDescription', 'NSFocusStatusUsageDescription')   # and these
    ui_target = None
    if xct is not None:
        if xct.get('mode') not in ('hosted', 'ui') or not test_route_parity(xct['mode'], tokens):
            return None
        ui_target = xct.get('ui_target')
        # nobody answers a question inside a hosted test; a UI test sees it, as on a Mac, and answers it or leaves it
        keys = stores if ui_target is None else keys
    if ui_target is not None:
        name = ui_target.get('app_name') if isinstance(ui_target, dict) else None
        if not isinstance(name, str) or Path(name).name != name or not name.endswith('.app'):
            return None
        app = root / 'target' / name
    else:
        apps = sorted(p for p in (root / 'expanded').glob('*.app')
                      if p.is_dir() and not p.name.startswith('._'))
        if not apps:
            return None
        app = apps[0]
    try:
        info = plistlib.loads((app / 'Info.plist').read_bytes())
        needed = tuple(key for key in keys if isinstance(info.get(key), str) and info[key].strip())
    except Exception:
        return None
    return needed or None


def app_services_need(app_directory):
    """canon4.18: why this app needs the hosted services, from its bundle (None = it does not): an embedded app extension whose
    point the app resolves through LaunchServices itself (APP_SERVICES_EXTENSION_POINTS). Unreadable plists count as no need."""
    import plistlib
    apps = sorted((Path(app_directory) / 'expanded').glob('*.app'))
    if not apps:
        return None
    for ex in sorted(apps[0].glob('PlugIns/*.appex')):
        try:
            point = (plistlib.loads((ex / 'Info.plist').read_bytes()).get('NSExtension') or {}).get('NSExtensionPointIdentifier')
        except Exception:
            continue
        if point in APP_SERVICES_EXTENSION_POINTS:
            return '%s %s' % (APP_SERVICES_EXTENSION_POINTS[point], ex.name)
    return None


# what an app links that loads web pages. Safari's own program names MobileSafariUI alone, and only that one names WebKit: without it
# `up safari` started a browser in which no page ever loaded.
WEB_PAGES = (b'/WebKit.framework/', b'/MobileSafariUI.framework/')


def app_links_webkit(app_directory, needles=WEB_PAGES):
    """lab 3 v32 WebKit on canon: the app's main executable, or a framework/dylib it embeds, links WebKit.framework (its
    LC_LOAD_DYLIB-family load commands; the arm64 slice of a fat file). Returns the first such image, or None.
    canon4.20: needles = other framework paths to look for (SafariServices / AuthenticationServices for the view services)."""
    apps = sorted((Path(app_directory) / 'expanded').glob('*.app'))
    return app_bundle_links(apps[0], needles) if apps else None


def app_bundle_links(app, needles=WEB_PAGES):
    """lab 3 v74 L3-0383: app_links_webkit for one .app bundle path (a UI test's app under test is not an input directory)."""
    import plistlib, struct
    app = Path(app)
    if not app.is_dir():
        return None
    try:
        exe = plistlib.loads((app / 'Info.plist').read_bytes()).get('CFBundleExecutable')
    except Exception:
        exe = None
    # the main executable, an Xcode debug build's <App>.debug.dylib beside it, embedded frameworks and dylibs
    images = ([app / exe] if exe else []) + sorted(app.glob('*.dylib')) + sorted(app.glob('Frameworks/*.framework/*')) + sorted(app.glob('Frameworks/*.dylib'))
    for img in images:
        if _image_links(img, needles):
            return str(img.relative_to(app))
    return None


def _image_links(img, needles):
    """lab 3 v74: whether one Mach-O image (the arm64 slice of a fat file) names any of needles in a LC_LOAD_DYLIB-family
    command (LOAD, WEAK, REEXPORT, LAZY, UPWARD). Unreadable or non-Mach-O files count as no."""
    import struct
    try:
        if not img.is_file() or img.is_symlink() or img.stat().st_size < 4096:
            return False
        with img.open('rb') as f:
            head = f.read(4096 * 16)
            base = 0
            if head[:4] == b'\xca\xfe\xba\xbe':   # fat: the arm64 slice
                n = struct.unpack('>I', head[4:8])[0]
                for i in range(min(n, 16)):
                    cpu, _, off, _, _ = struct.unpack('>5I', head[8 + 20 * i:28 + 20 * i])
                    if cpu == 0x0100000c:
                        base = off
                f.seek(base)
                head = f.read(4096 * 16)
            if head[:4] != b'\xcf\xfa\xed\xfe':
                return False
            ncmds, sizeofcmds = struct.unpack('<II', head[16:24])
            if 32 + sizeofcmds > len(head):
                f.seek(base); head = f.read(32 + sizeofcmds)
            off = 32
            for _ in range(ncmds):
                cmd, size = struct.unpack('<II', head[off:off + 8])
                if cmd in (0xc, 0x80000018, 0x8000001f, 0x20, 0x80000023):
                    name = head[off + struct.unpack('<I', head[off + 8:off + 12])[0]:off + size].split(b'\0')[0]
                    if any(x in name for x in needles):
                        return True
                if size < 8:
                    break
                off += size
    except (OSError, struct.error):
        return False
    return False

def xct_label(xct, label):
    """lab 3 0232: the prebuilt label of a record launch. `frostline test` launches (frostline test --variant pbrec) are
    recorded as xct.logic, xct.hosted or xct.ui (a hosted app with a UI target), so make_kit can require them like the
    documented `up` variants: an XCTest launch links the observer without the share-sheet objects (no services for
    XCTest), a link no `up` variant records."""
    if not xct:   # route-exception: xct_label
        return label
    mode = 'ui' if xct.get('ui_target') else xct['mode']   # C150: UI adds the system AX helper
    return 'xct.%s' % mode + ('' if label == 'default' else '+' + label)


def runtime_bound(recipe, m, key):
    """ios27 R1c: (recipe, record) of opt-in runtime KEY: machine.json runtimes[KEY] (setup --key derives it; never a partial
    runtime), its descriptor's base layer and the kit's derive/runtimes/KEY pins, or the pins of the lists made from the
    descriptor (frostline_runtimes.own_lists). A tree with no list is left out; one that has a list and is not on this box is refused.
    A runtime that brings its own library cache says so in runtime_base.own_cache: it runs on that one, and nothing is composed."""
    if key not in (m.get('runtimes') or {}):
        import frostline_setup
        raise SystemExit('frostline: the %s runtime is not set up on this box for this kit: run `%s`.' % (key, frostline_setup.set_up_command(key)))
    import frostline_runtimes   # stack/tools, on the path for trust_roots
    d = frostline_runtimes.loader().load_descriptor(key)
    if d['status'] == 'partial':   # a clean refusal
        raise SystemExit('frostline: the %s runtime is data only in this kit: it has no launch inputs for it.' % key)
    rt = d['runtime']
    recipe = dict(recipe, runtime_base=dict(recipe['runtime_base'], runtime_version=rt['version'], runtime_build=rt['build'],
                                            inventory_sha256=d['pins']['base_layer']['inventory_sha256']))
    own_cache = frostline_runtimes.loader().own_cache(d)
    if own_cache:
        recipe['runtime_base']['own_cache'] = own_cache
    made, derived = frostline_runtimes.own_lists(d, FL_HOME), m['runtimes'][key]['derived']

    def layout(name):   # the list that says what tree NAME holds, or None
        path = FL_HOME / 'derive/runtimes' / key / name / 'layout.json'
        return made.get(name) or (json.loads(path.read_text()) if path.is_file() else None)
    recipe['view_trees'] = [name for name in VIEW_TREES if name in derived]
    lacks = [name for name in VIEW_TREES if name not in derived and layout(name)]
    if lacks:   # a phone without its fonts or its ICU data would start and be wrong
        import frostline_setup
        raise SystemExit('frostline: the %s runtime lacks its %s files on this box: run `%s`.' % (key, lacks[0], frostline_setup.set_up_command(key)))
    for k, name in ADDITION_TREES:
        listed = layout(name)
        if k in recipe and listed:
            recipe[k] = dict(recipe[k], receipt_sha256=listed['receipt_sha256'])
        elif k in recipe and (derived.get(name) or {}).get('xctest'):
            pass   # XCTest's files, given on this box: setup made the list and its receipt (prepare_installed takes both from there)
        else:
            recipe.pop(k, None)
    return recipe, m['runtimes'][key]


def prepare_installed(recipe, *, private_core=None, runtime=None):
    """Binds the kit recipe to this machine: the core record with this kit's artifact paths, the runtime base layer and
    the derived inputs `frostline setup` wrote (each checked against the kit's content pins). RUNTIME: see runtime_bound."""
    m = machine_state()
    if runtime is not None:
        recipe, m = runtime_bound(recipe, m, runtime)
    kit = recipe['kit']
    # canon4.11 H13 (verified runtime generations): a kit runs only on the runtime generation it was built for; a mismatch
    # is a clear refusal naming both sides, not an assertion
    want = recipe['runtime_base']
    gen = 'iOS %s (%s) generation %s' % (want.get('runtime_version'), want.get('runtime_build'), want['inventory_sha256'][:12])
    if m.get('kit_recipe_sha256') != kit['recipe_content_sha256']:
        raise SystemExit('frostline: %s was derived for kit %s (recipe %s); this kit is %s (recipe %s). Run `frostline setup --derive`.'
                         % (FL_STATE / 'machine.json', m.get('kit_version'), (m.get('kit_recipe_sha256') or '?')[:12],
                            recipe.get('version'), kit['recipe_content_sha256'][:12]))
    rb = m['runtime_base']
    if rb['inventory_sha256'] != want['inventory_sha256']:
        raise SystemExit('frostline: this kit needs the %s runtime; %s holds generation %s. Run `frostline setup` (it fetches and '
                         'seals the right one).' % (gen, rb['path'], rb['inventory_sha256'][:12]))
    if sha(Path(rb['path']) / 'receipt.json') != rb['receipt_sha256']:
        raise SystemExit('frostline: the runtime layer %s changed since setup sealed it (receipt differs): run `frostline setup` '
                         'to re-seal the %s runtime.' % (rb['path'], gen))
    recipe['runtime_base'] = dict(recipe['runtime_base'], path=rb['path'], receipt_sha256=rb['receipt_sha256'])
    for key, name in ADDITION_TREES:
        if key in recipe:
            d = m['derived'].get(name)
            if d is None:
                recipe.pop(key)   # e.g. additions-xct without the user's Xcode XCTest files
                continue
            if key == 'additions_xct' and (d.get('xctest') or {}).get('form') == 'derived':
                # lab 3 v58 (L3-0316): another Xcode than the kit pins (e.g. 27.2): derived on this machine, its receipt recorded
                # by derive; the bytes under it are checked against that receipt (here and by the runtime's additions verifier)
                assert sha(Path(d['path']) / 'receipt.json') == d['receipt_sha256'], name + ' receipt differs from the one derived'
                recipe[key] = dict(recipe[key], path=d['path'], receipt_sha256=d['receipt_sha256'], xctest=d['xctest'])
                continue
            assert d['receipt_sha256'] == recipe[key]['receipt_sha256'], name + ' receipt differs from the kit pin'
            recipe[key] = dict(recipe[key], path=d['path'])
    # core record: the kit template with this kit's artifact paths; its receipt names the record's directory as owner
    core_dir = private_core if private_core is not None else FL_STATE / 'core'
    core_dir.mkdir(parents=True, exist_ok=True)
    template = json.loads((FL_HOME / 'core/core.template.json').read_text())
    for rel, art in template['build']['artifacts'].items():
        art['path'] = str(FL_HOME / 'core/artifacts' / Path(rel).name)
        assert sha(art['path']) == art['sha256'], 'kit core artifact differs: ' + rel
    receipt = json.loads((FL_HOME / 'core/fastloop-build-receipt.template.json').read_text())
    receipt['owner'] = str(core_dir)
    rtext = json.dumps(receipt, indent=2, sort_keys=True) + '\n'
    template['diagnostic_receipt'] = hashlib.sha256(rtext.encode()).hexdigest()
    ctext = json.dumps(template, indent=2, sort_keys=True) + '\n'
    for name, text in (('fastloop-build-receipt.json', rtext), ('core.json', ctext)):
        path = core_dir / name
        if not path.exists() or path.read_text() != text:
            tmp = path.with_name('.%s.%d' % (name, os.getpid()))
            tmp.write_text(text)
            os.replace(tmp, path)
    recipe['core'] = dict(recipe['core'], path=str(core_dir / 'core.json'), sha256=hashlib.sha256(ctext.encode()).hexdigest())
    recipe['_machine'] = m
    return recipe


FLMSL = None   # canon4.21: main()'s MSL compile service plan for installed_launch (lab 3 v46 L3-0268)


def _systemd_exec_arg(value):
    """quote one argument for systemd transient Exec*= property syntax.

    With the `-:` ExecStopPost prefix, systemd skips `$`/`${VAR}` expansion, and transient `systemd-run --property=`
    values do not expand `%` specifiers, so `%` and `$` stay literal while backslashes, quotes, spaces, `;` and
    control characters (`\\r`, `\\n`, `\\t`, `< 0x20`, `0x7f`) are C-escaped inside double quotes. NUL is rejected."""
    text = str(value)
    if '\x00' in text:
        raise ValueError('NUL byte in systemd exec argument')
    if not text or any(ord(ch) < 0x20 or ord(ch) == 0x7f or ch in ' \t\n\r"\'\\;#' for ch in text):
        out = []
        for ch in text:
            if ch == '\\':
                out.append('\\\\')
            elif ch == '"':
                out.append('\\"')
            elif ch == '\r':
                out.append('\\r')
            elif ch == '\n':
                out.append('\\n')
            elif ch == '\t':
                out.append('\\t')
            elif ord(ch) < 0x20 or ord(ch) == 0x7f:
                out.append('\\x%02x' % ord(ch))
            else:
                out.append(ch)
        return '"%s"' % ''.join(out)
    return text


def _ns_stop_post(launcher, value):
    """An ExecStopPost= property whose command first joins the account's namespace (systemd runs it outside the namespace, where
    the state folder is not at the path the runtime uses): `-:CMD ARGS` becomes `-:LAUNCHER enter -- CMD ARGS`."""
    head = '--property=ExecStopPost=-:'
    assert value.startswith(head), value
    return head + _systemd_exec_arg(launcher) + ' enter -- ' + value[len(head):]


def cgroup_stop_post_property(tool_path, out_path):
    """ExecStopPost= property that captures unit cgroup memory/pids counters after the unit's main process ends
    (including SIGKILL / kernel OOM kill) and before systemd --collect removes the unit cgroup. Runs the read-only
    kit helper outside NSGUARD and the runner; `-:` ignores capture failure and disables `$`/`${VAR}` expansion."""
    argv = ['/usr/bin/python3', '-B', '-I', str(tool_path), '--stop-post', str(out_path)]
    return '--property=ExecStopPost=-:' + ' '.join(_systemd_exec_arg(a) for a in argv)


def resident_worker_path(plan, home=None):
    """go-device-worker: the kit's Go launch worker that worker.py execs into (no resident Python), or None for an overlay or a missing binary. #1184 review 2: the pin check and the exec of the checked descriptor
    happen together inside the unit (worker.py's bootstrap), which stays the Python worker on any failure."""
    if 'dev_overlay_source' in plan or 'dev_overlay_expected' in plan:
        return None
    binary = Path(home or FL_HOME) / 'stack/tools/frostline-resident'
    return str(binary) if binary.is_file() else None


def service_client(path):
    """PATH, the kit's Go helper, when its bytes are the kit's: it asks the namespace service for this launch's processes and mounts without
    a Python for each (resident-worker/serviceclient.go). None for a kit without it, or with one that is not what the kit was made with."""
    import frostline_resident
    try:
        os.close(frostline_resident.verified_fd(path))
    except OSError:
        return None
    return str(path)


def child_env_to_file(argv, folder):
    """lane net-replay r2 (REVIEW-1285 pre-existing 2): argv with every --child-env=FROSTLINE_CHILD_ENV_<NAME>=V moved into
    FOLDER/child-env.json (mode 0600 whatever the umask, never over an existing file or link) and one --child-env-file PATH in
    their place. run.py expands it back (expand_child_env_file); /proc/PID/cmdline, which every user on the box can read, then
    names only the file. Unchanged when there is none."""
    env, rest = {}, []
    for a in argv:
        if a.startswith('--child-env=') and '=' in a[len('--child-env='):]:
            k, v = a[len('--child-env='):].split('=', 1)
            env[k] = v
        else:
            rest.append(a)
    if not env:
        return list(argv)
    path = Path(folder) / 'child-env.json'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, 'w') as f:
        os.fchmod(f.fileno(), 0o600)
        json.dump(env, f, sort_keys=True)
    return rest + ['--child-env-file', str(path)]


def view_tree_flags(recipe, derived, names):
    """The runner's flags for those of NAMES (VIEW_TREES) that this launch's runtime has."""
    argv = []
    for name in names:
        if name in recipe.get('view_trees', VIEW_TREES):
            flag, tree = VIEW_TREES[name], derived[name]
            argv += ['--%s-input' % flag, tree['path'], '--%s-receipt' % flag, tree['receipt_sha256']]
    return argv


def installed_launch(args, recipe, flags, runner, runner_sha, core_path, core_sha, xct, additions_dir, additions_sha):
    m = recipe['_machine']
    assert args.app_directory, 'installed mode launches a generic app (frostline up --app); the lab fixture is lab-only'
    d = m['derived']
    own_cache = recipe.get('runtime_base', {}).get('own_cache')   # then the sealed layer is the whole runtime: nothing is composed
    cpus = flags[flags.index('--cpu-list') + 1]
    argv = ['taskset', '-c', cpus, 'prlimit', '--as=34359738368', '--', '/usr/bin/python3', '-B', '-I', runner]
    if xct:
        argv += ['--xct', str(Path(args.xct).resolve())]
    argv += flags
    argv += ['--core-record', str(core_path), '--core-sha256', core_sha, '--app-directory', str(args.app_directory),
             *([] if own_cache else ['--runtime-composition', d['runtime']['path'], '--runtime-receipt', d['runtime']['receipt_sha256']]),
             '--runtime-additions', additions_dir, '--runtime-additions-receipt', additions_sha,
             *view_tree_flags(recipe, d, ('font', 'coreglyphs', 'extra-fonts')),
             '--software-display', '--ui-observer', '--late-ui-observer', '--uis-initialization', '--frontboard-host-scene',
             '--genuine-ca-server', '--first-hosted-frame', '--late-hosted-frames', '--follow-hosted-scene', '--compose-hosted-scene',
             '--early-hosted-frame-clocks', '--hid-delivery-transport-refusal', '--bks-keyboard-service', '--iohid-transport',
             '--trace-native-events', '--seconds', str(args.app_seconds)]
    # lab 4 t92: the language is a device setting (its global domain), as on the Mac simulator, not launch arguments: the old
    # trailing -AppleLanguages (en) -AppleLocale en_US came after the app's own arguments, so an app's (or --app-arg's)
    # -AppleLanguages could not win, and processes launched by others (XCUIApplication) read en_001
    # (the device seed is in flags, for the lab route too)
    if ended := getattr(args, 'build_ended', None):
        args.build_sha256 = ended_build(ended, args.build_record)
    serve = recipe['dns_sd_serve']
    assert sha(serve['path']) == serve['sha256'], 'kit DNS-SD serve.py differs'
    argv += ['--bootstrap-evidence-files', '512',
             '--dns-sd-build', args.build_record, '--dns-sd-sha256', args.build_sha256,
             '--dns-sd-serve', serve['path'], '--dns-sd-serve-sha256', serve['sha256'],
             *view_tree_flags(recipe, d, ('icu', 'textinputui')),
             ] + ([] if '--prebuilt-record' in flags else ['--prebuilt-store', str(FL_HOME / 'prebuilt')])   # a record launch compiles
    unit, name = launch_names()
    # Controller files are host records. The native run below launch is guest-writable.
    controllers = FL_STATE / 'controller-runs'
    controllers.mkdir(mode=0o700, exist_ok=True)
    st = controllers.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise SystemExit('frostline: unsafe installed controller directory')
    ctl = controllers / name
    ctl.mkdir(mode=0o700)
    (ctl / 'tmp').mkdir(mode=0o700)
    argv = child_env_to_file(argv, ctl / 'tmp')   # lane net-replay r2: the caller's child env off run.py's command line
    tools = FL_HOME / 'stack/tools'
    prefix = launch_prefix(args.build_record, args.build_sha256, FL_STATE)
    stable_view_key = '-'
    if '--stable-simulator-root' in flags:
        source = FL_HOME / 'frostline/runtime/ui-runtime-inputs/resource_view.py'
        spec = importlib.util.spec_from_file_location('frostline_view_rules', source)
        view = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(view)
        base_receipt = flags[flags.index('--runtime-base-layer-receipt') + 1] if '--runtime-base-layer-receipt' in flags else None
        tree = m['runtime_base'] if own_cache else d['runtime']
        stable_view_key = launch_stable_view_key(FL_STATE, Path(tree['path']), tree['receipt_sha256'],
                                                 base_receipt, additions_sha, view.LS_VIEW_RULES)
    tree_helper = ['/usr/bin/python3', '-B', str(tools / 'frostline_tree.py')]
    LAUNCHER = str(FL_HOME / 'stack/tools/frostline_launch.py')
    # the service's clients of this launch: the kit's Go helper, or the Python that it stands for
    helper = service_client(tools / 'frostline-resident') if getattr(args, 'dev_overlay_source', None) is None else None
    client, launcher = ([helper], [helper, 'launch']) if helper else (tree_helper, [LAUNCHER])
    # systemd expands dollar expressions in ExecStart arguments unless escaped.
    host_args = [str(path).replace('$', '$$') for path in (FL_STATE, prefix)] + [stable_view_key]
    host_args.append(held_store(FL_STATE, argv) or '-')   # DEVICE/APP: plain names (frostline_mount.SHOWN_NAME checks them)
    overlay_source = getattr(args, 'dev_overlay_source', None)
    env = {'PATH': '/usr/bin:/bin', 'LANG': 'C', 'LC_ALL': 'C', 'PYTHONDONTWRITEBYTECODE': '1', 'GIT_OPTIONAL_LOCKS': '0',
           'ARM_RUNTIME_OUTPUT_ROOT': str(FL_STATE), 'TMPDIR': str(ctl / 'tmp'), 'FROSTLINE_HOME': str(FL_HOME),
           'FROSTLINE_STATE': str(FL_STATE), 'FROSTLINE_CACHE': str(FL_CACHE), 'OS_ACTIVITY_MODE': 'disable',
           **({} if own_cache else   # derive's copy: receipt + uncompressed manifest of what is composed
              {'FROSTLINE_RUNTIME_TRANSFER': str(d['runtime-transfer']['path'])}),
           'FROSTLINE_PROVIDER_HEAD': (FL_HOME / 'frostline/PROVIDER-HEAD').read_text().strip(),
           'FROSTLINE_OVERLAY_VERSION': recipe['kit'].get('frostline_overlay_version', recipe['kit']['recipe_content_sha256']),
           'FROSTLINE_VIEW_CHANNEL': '1', 'FROSTLINE_VIEW_MOUNT': json.dumps(client + ['view', 'mount']),
           'FROSTLINE_VIEW_UMOUNT': json.dumps(client + ['view', 'umount'])}
    plan = {'kind': 'frostline-installed-launch', 'argv': argv, 'env': env, 'timeout': max(1500, args.app_seconds + 120),
            'output_root': str(FL_STATE), 'core': {'path': str(core_path), 'sha256': core_sha},
            'ksm': ksm_plan(set(getattr(args, 'variant', None).split('+')) if getattr(args, 'variant', None) else set())}   # lab 5 r33
    worker_args = []
    if overlay_source is not None:
        plan['dev_overlay_source'] = str(overlay_source)
        plan['dev_overlay_expected'] = json.loads(os.environ['FROSTLINE_DEV_OVERLAY_EXPECTED'])
        env['FROSTLINE_DEV_OVERLAY_EXPECTED'] = json.dumps(plan['dev_overlay_expected'], sort_keys=True)
        worker_args = [str(FL_HOME)]
    if FLMSL:
        plan['flmsl'] = FLMSL   # lab 3 v46 L3-0268: the worker starts and stops the MSL compile service
    grant, grant_env = tree_grant(FL_STATE, argv, prefix, ctl, stable_view_key, FLMSL and FLMSL['cache'])
    env.update(grant_env)
    if resident_worker_path(plan):
        plan['resident_worker'] = resident_worker_path(plan)
    (ctl / 'launch.json').write_text(json.dumps(plan, indent=2) + '\n')
    (ctl / 'worker.py').write_text(INSTALLED_WORKER)
    worker_script = str(ctl / 'worker.py')
    uenv = dict(os.environ)
    if not uenv.get('XDG_RUNTIME_DIR') and Path('/run/user/%d' % os.getuid()).is_dir():
        uenv['XDG_RUNTIME_DIR'] = '/run/user/%d' % os.getuid()   # no login session
    # The whole launch tree (worker, runner, app, DNS front, MSL service) runs in the namespace service's tree mount namespace:
    # the unit's first process asks the service to `supervise`, and its child asks for the `tree`.
    bg = []
    if os.environ.get('FROSTLINE_BACKGROUND_BUILD') == '1':   # canon4.16: the background shared-cache build yields to the user's apps
        bg = ['--property=CPUWeight=idle']   # MemoryHigh measured worse (build +8%, the shared runtime pages it charged were reclaimed)
    # CENSUS-fixed-limits rows 9 and 12: capture the unit's cgroup counters in ExecStopPost before --collect unloads
    # the unit, so OOM evidence survives the runner or worker being SIGKILLed.
    cgroup_post = [cgroup_stop_post_property(FL_HOME / 'stack/tools/frostline_cgroup.py', ctl / 'unit-cgroup.json')]
    test_cleanup = tree_helper + ['cleanup', str(FL_STATE), str(ctl), str(prefix)]   # metal-16: and frames/.fl-child-*
    cgroup_post.append('--property=ExecStopPost=-:' + ' '.join(map(_systemd_exec_arg, test_cleanup)))
    if overlay_source is not None:
        cleanup = ['/usr/bin/python3', '-B', '-I', str(FL_HOME / 'stack/tools/frostline_overlay.py'),
                   'cleanup', str(ctl)]
        cgroup_post.append('--property=ExecStopPost=-:' + ' '.join(map(_systemd_exec_arg, cleanup)))
    # The user's systemd manager runs these outside the namespace, where the state folder is not at its usual path: each one
    # joins the namespace first (and has no capability there).
    cgroup_post = [_ns_stop_post(LAUNCHER, value) for value in cgroup_post]
    # no_new_privs for the whole unit: the core's admission tells a device process from the account's own by it
    unit_paths = ['--property=NoNewPrivileges=yes']
    # a team box counts a device against its member's and the box's slots at the supervise below (`up` asked slot.status first);
    # `up --queue`: the supervise waits in line for one, up to FROSTLINE_ADMIT_QUEUE seconds, and the unit's bound grows by as much
    queue = os.environ.get('FROSTLINE_ADMIT_QUEUE', '')
    queue = int(queue) if queue.isdigit() and 0 < int(queue) <= 1800 else 0
    label = os.environ.get('FROSTLINE_DEVICE', '')   # a plain name, as the service wants it, or none
    label = ['--device', label] if label[:1].isalnum() and len(label) <= 64 and all(c.isalnum() or c in '._-' for c in label) else []
    unit_start = [*launcher, 'supervise', '--cwd', str(ctl), '--stdout', str(ctl / 'worker.stdout'),
                  '--stderr', str(ctl / 'worker.stderr'), *label,   # a team box: the core's memory figure (frostline_launch supervise)
                  *(['--reserve', os.environ['FROSTLINE_ADMIT_RESERVE']] if os.environ.get('FROSTLINE_ADMIT_RESERVE') else []),
                  *(['--queue', str(queue)] if queue else []),
                  '--grant', json.dumps(grant, separators=(',', ':')).replace('$', '$$'), '--']
    # the tree is the service's own program (frostline_tree.py tree): the launcher passes it only the worker script, its
    # arguments and its environment
    unit_cmd = (unit_start + host_args + [*launcher, 'tree']
                + (['--own-localhost'] if FC.own_localhost((getattr(args, 'variant', None) or '').split('+')) else [])
                + [a for kv in env.items() for a in ('--env', '%s=%s' % kv)]
                + ['--', worker_script, *worker_args])
    # KillMode=mixed: what is left of the device once its runner has ended is killed at once. Processes whose server died ignore a
    # SIGTERM: the unit waited its 90 s for them, and only its stop tells the supervisor that the device is over (MEASURED 2027-01-01)
    run_unit = lambda extra: subprocess.run(
        ['systemd-run', '--user', '--unit=' + unit, '--slice=' + DEVICE_SLICE, '--collect', '--service-type=notify',   # frostline_launch.taken
         '--property=RuntimeMaxSec=%d' % (max(1620, args.app_seconds + 240) + queue), '--property=MemoryMax=%d' % UNIT_MEMORY_MAX,
         '--property=TasksMax=4096', '--property=OOMPolicy=kill', '--property=KillMode=mixed'] + unit_paths + cgroup_post + extra + unit_cmd,
        capture_output=True, text=True, timeout=30, env=uenv)
    q = run_unit(bg)
    if q.returncode and bg:   # a systemd without CPUWeight=idle (< 252): the build runs as before
        q = run_unit([])
    if q.returncode:
        raise SystemExit('systemd-run --user failed (is lingering enabled for this user?): ' + (q.stderr or q.stdout)[-600:])
    print(json.dumps({'controller': str(ctl), 'unit': unit, 'installed': True, 'cpus': cpus, 'core_sha256': core_sha}), flush=True)


# Every device unit runs in the account's slice app-frostline.slice (cgroup app.slice/app-frostline.slice; devicecg.Slice): one
# place a box bounds all of its devices at once (canon/docs/DEV-BOX.md). The slice has no bound of its own.
DEVICE_SLICE = 'app-frostline.slice'


def box_setting_word(path, owner_uid=0):
    """the word in the box setting PATH, or '' when PATH is not a regular file of root's that nobody else can write (OSError,
    FileNotFoundError when there is none): a file that cannot be read or trusted never overrides what its admin may have meant"""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        trusted = stat.S_ISREG(info.st_mode) and not info.st_mode & 0o022 and (info.st_uid == owner_uid or (owner_uid == 0 and FC.store_trust().shared(path)))
        return os.read(fd, 64).strip().decode(errors='replace') if trusted else ''
    finally:
        os.close(fd)


FRAME_STEP_SETTING = Path('/etc/frostline/frame-step')   # the box's setting: auto | off (absent = auto)


def frame_step_box_setting(path=None, owner_uid=0):
    """'auto' when there is no FRAME_STEP_SETTING (the default), or it is trusted and says auto; anything else is 'off'"""
    try:
        return 'auto' if box_setting_word(path or FRAME_STEP_SETTING, owner_uid) == 'auto' else 'off'
    except FileNotFoundError:
        return 'auto'
    except OSError:
        return 'off'


GUEST_IDS_SETTING = Path('/etc/frostline/guest-ids')   # the box's setting: user | root (absent = user)


def guest_ids_box_setting(path=None, owner_uid=0):
    """'root' only when GUEST_IDS_SETTING is trusted and says root (the admin's way back to guest uid 0); else 'user'"""
    try:
        return 'root' if box_setting_word(path or GUEST_IDS_SETTING, owner_uid) == 'root' else 'user'
    except OSError:
        return 'user'


KSM_ROOT = Path('/sys/kernel/mm/ksm')


KSM_OWNER = Path('/etc/frostline/ksm')   # lab 5 r34 (root's ruling): install.sh --single-owner writes 'single-owner' here


def ksm_plan(tokens, environ=None, ksm_root=None, owner_path=None, team=None, optin=None):
    """lab 5 r33: whether this device's process tree is marked for kernel same-page merging (prctl PR_SET_MEMORY_MERGE in the
    launch worker, inherited by every process the runner starts across fork and exec). MEASURED lab 5 r33 (4.37.11, Settings,
    t172 slice): the shared cache already maps shared for the app and the daemons; DisplayHost loads cache-free and 99.5 %
    of its private dirty pages are byte-identical across devices, and ideal dedupe of all private pages of 15 devices leaves
    34 %. KSM only merges in processes so marked, and only while the host's ksmd runs (/sys/kernel/mm/ksm/run = 1, set by
    the box's admin: frostline_ksm.py enable).
    Root's ruling (lab 5 r34 + the #1183 review): marking is on by default ONLY on a single-owner box, and on a team box only
    with an admin's protected opt-in.
      Single-owner box (no frostline-users group): default 'auto' marks when the installer recorded 'single-owner' in
      /etc/frostline/ksm (install.sh --single-owner) and the host's ksmd runs. Token 'ksm' or FROSTLINE_KSM=on marks whatever
      the box says (a no-op without ksmd).
      TEAM box (group frostline-users): merged pages are copy-on-write and a write fault's timing tells one member's device that
      another member's device holds the same page. So no launch marks itself unless the admin ran
      `frostline_ksm.py team-allow --accept-side-channel` (root writes /etc/frostline/ksm-team; members cannot, and a file
      anyone else could have written does not count). Without it every launch is explicitly UNMARKED (merge False clears a mark
      the unit or an earlier launch left): a member's `ksm`, FROSTLINE_KSM=on or a running host ksmd change nothing, and a
      box that grew a team after single-owner use stops marking at the next launch. With the opt-in the box behaves as a
      single-owner one (auto follows ksmd; `ksm` marks). Fails closed when the team check cannot run.
    Kill switch, which wins over everything (also over `ksm` given with it): token 'noksm' or FROSTLINE_KSM=off explicitly
    unmarks (clears an inherited mark too); a member may always opt a device out.
    Needs Linux 6.10+ for the mark to survive exec (6.4 has the prctl but drops the mark at exec); the installer requires 6.11+.
    -> {'merge': bool or None, 'why': str, 'host_run': str or None, 'owner': str or None, 'team': bool}"""
    environ = os.environ if environ is None else environ
    root = Path(ksm_root) if ksm_root else KSM_ROOT
    try:
        host = (root / 'run').read_text().strip()
    except OSError:
        host = None
    # FROSTLINE_CHILD_ENV_FROSTLINE_KSM too: sudo keeps FROSTLINE_CHILD_ENV_* (installer env_keep), as FROSTLINE_DYLD_CACHE
    env = (environ.get('FROSTLINE_KSM') or environ.get('FROSTLINE_CHILD_ENV_FROSTLINE_KSM') or 'auto').strip().lower()
    try:
        owner = Path(owner_path or KSM_OWNER).read_text().strip() or None
    except OSError:
        owner = None
    base = {'host_run': host, 'owner': owner}
    if 'noksm' in tokens or env == 'off':   # off wins
        return dict(base, merge=False, team=bool(team), why='off (%s)' % ('noksm' if 'noksm' in tokens else 'FROSTLINE_KSM=off'))
    optin_ok, optin_why = False, ''
    try:
        if team is None:
            team = FC.team_box()   # the arbiter's registry (the namespace service's record inside the account's namespace)
        if team:
            import frostline_ksm
            optin_ok, optin_why = frostline_ksm.team_optin(optin)
    except Exception as e:   # fail closed: a team box that cannot be checked is treated as team without opt-in
        team, optin_ok, optin_why = True, False, 'team policy unavailable: %r' % (e,)
    base['team'] = bool(team)
    if team and not optin_ok:
        return dict(base, merge=False, why='team box, not marked: %s (a member\'s ksm / FROSTLINE_KSM=on does not count)' % optin_why)
    if 'ksm' in tokens or env == 'on':
        return dict(base, merge=True, why='on (%s)%s' % ('ksm' if 'ksm' in tokens else 'FROSTLINE_KSM=on',
                                                         '' if host == '1' else ': ksmd is not running, no pages merge'))
    if not team and owner != 'single-owner':
        return dict(base, merge=None, why='auto: box not installed --single-owner (no change)')
    if host == '1':
        return dict(base, merge=True, why='auto: %s, host ksmd runs' % ('team opt-in' if team else 'single-owner box'))
    return dict(base, merge=None, why='auto: host ksmd not running (no change)')


INSTALLED_WORKER = r'''"""frostline installed launch worker (canon4.10 H13): runs the kit runner with the recorded argv, then records completion."""
import codecs, json, os, re, select, shutil, signal, subprocess, sys, time
from contextlib import ExitStack
from pathlib import Path
RUN = Path.cwd()
plan = json.loads((RUN / 'launch.json').read_text())


svc = FS = None


def _start_shaders():
    """lab 3 v46 L3-0268: the MSL compile service lives exactly as long as the runner. Started once, whichever worker runs on."""
    global svc, FS
    if not plan.get('flmsl') or FS is not None:
        return
    try:
        sys.path.insert(0, plan['flmsl']['msl_dir'])
        import flmsl_service as FS
        svc, _ = FS.start(plan['flmsl']['msl_dir'], plan['flmsl']['state'], plan['flmsl']['home'], log=str(RUN / 'flmsl.log'))
    except Exception as e:
        (RUN / 'flmsl.log').write_text('flmsl service not started: %r\n' % (e,))


def _go_worker():
    """go-device-worker (#1184 review 2): exec the kit's Go launch worker in place when its bytes match the kit pin, checked
    through the very descriptor that is executed (a file swapped after the check is never run). Returns why not; this
    Python worker then runs as before. The exec keeps this process's children: the Go worker is told the shader service's PID
    and command, starts it again when it ends too early, and stops it when the runner has ended."""
    path = plan.get('resident_worker')
    if not path or 'dev_overlay_source' in plan or 'dev_overlay_expected' in plan:
        return None
    try:
        json.dumps(plan, ensure_ascii=False).encode()   # a name with bytes that are no UTF-8: Go's JSON would change it, so Python goes on
        import hashlib
        import stat
        pin = Path(path + '.sha256').read_bytes().decode('ascii').split()[0].strip()
        if len(pin) != 64:
            return 'malformed pin'
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or not st.st_mode & 0o111:
                return 'not an executable file'
            h, off = hashlib.sha256(), 0
            while True:
                chunk = os.pread(fd, 1 << 20, off)
                if not chunk:
                    break
                h.update(chunk)
                off += len(chunk)
            if h.hexdigest() != pin:
                return 'digest does not match its pin'
            _start_shaders()
            sys.stdout.flush()
            sys.stderr.flush()
            os.execv('/proc/self/fd/%d' % fd, [path, 'launch-worker', '--sha256', pin, *(['--shader-service', str(svc.pid), '--shader-argv', json.dumps(svc.args)] if svc else [])])
        finally:
            os.close(fd)
    except (OSError, ValueError, IndexError) as error:
        return repr(error)[:200]


def _apply_ksm(ks, run=RUN):
    """Apply the host's KSM decision before either the Go exec or the Python worker starts children.
    (PR_SET_MEMORY_MERGE = 67, Linux 6.4+, no privilege). Never fails the launch: the outcome goes to ksm.json."""
    if not ks or ks.get('merge') is None:
        return None
    out = dict(ks)
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        rc = libc.prctl(67, 1 if ks['merge'] else 0, 0, 0, 0)
        out['prctl'] = 0 if rc == 0 else -ctypes.get_errno()
        out['merge_any'] = libc.prctl(68, 0, 0, 0, 0)
        out['applied'] = out['merge_any'] == (1 if ks['merge'] else 0)   # the mark now on this worker; a prctl that returned 0 is not proof
        rel = os.uname().release
        out['kernel'] = rel
        out['exec_inherit'] = tuple(int(x) for x in re.findall(r'\d+', rel)[:2]) >= (6, 10)   # before 6.10 the mark is lost at exec
    except Exception as e:
        out['prctl'] = repr(e)
    try:
        (run / 'ksm.json').write_text(json.dumps(out) + '\n')
    except OSError:
        pass
    return out


_apply_ksm(plan.get('ksm'))


_why = _go_worker()
if _why:
    print('frostline-resident: fallback: launch worker stays Python: %s' % _why, file=sys.stderr, flush=True)


def _wait_child(child, timeout):
    """Block in the kernel (pidfd + poll, no 1024 fd limit) instead of CPython Popen.wait(timeout)'s 50 ms poll loop."""
    if child.poll() is not None:
        return child.returncode
    if hasattr(os, 'pidfd_open'):
        try:
            pfd = os.pidfd_open(child.pid)
        except OSError:
            pfd = None
        if pfd is not None:
            try:
                poller = select.poll()
                poller.register(pfd, select.POLLIN | select.POLLHUP | select.POLLERR)
                end = time.monotonic() + max(0.0, float(timeout))
                while True:
                    rem = end - time.monotonic()
                    if rem <= 0:
                        break
                    if poller.poll(max(1, int(rem * 1000.0))):
                        return child.wait()
            finally:
                os.close(pfd)
            if child.poll() is not None:
                return child.returncode
            raise subprocess.TimeoutExpired(child.args, timeout)
    return child.wait(timeout=timeout)


view_stdin = None
if plan['env'].get('FROSTLINE_VIEW_CHANNEL') == '1':
    view_stdin = os.dup(0)
    with open(os.devnull, 'rb') as null:
        os.dup2(null.fileno(), 0)

def stop_overlay(signum, _frame):
    raise InterruptedError(signum)

def overlay_argv(stack, argv, source):
    kit = Path(sys.argv[1])
    sys.path.insert(0, str(kit / 'stack/tools'))
    import frostline_overlay as overlay
    flags = {arg.split('=', 1)[0] for arg in argv if arg.startswith('--')}
    overlay.require_local((kit / 'stack/KIT-FILES.json').is_file(),
                          background=bool(flags & {'--xct', '--dyld-cache-generate', '--prebuilt-record', '--dev-overlay-snapshot'}))
    signal.signal(signal.SIGTERM, stop_overlay)
    overlay.reap_stale_snapshots(RUN.parent)
    lease = overlay.snapshot_lease(RUN)
    stack.callback(os.close, lease)
    private_run = RUN / overlay.SNAPSHOT_DIR
    private_run.mkdir(mode=0o700)
    stack.callback(shutil.rmtree, private_run, True)
    kit_content = json.loads((kit / 'stack/KIT-FILES.json').read_text())['content_sha256']
    snapshot = overlay.stage(Path(source), private_run, kit_content)
    if overlay.read_snapshot(snapshot, kit_content)['artifacts'] != plan.get('dev_overlay_expected'):
        raise overlay.Refused('overlay manifest changed after the request')
    return argv + ['--dev-overlay-snapshot', str(snapshot)]
try:
    with (RUN / 'app.stdout').open('xb') as out, (RUN / 'app.stderr').open('xb') as err, ExitStack() as stack:
        argv = plan['argv']
        try:
            if 'dev_overlay_expected' in plan and 'dev_overlay_source' not in plan:
                raise ValueError('overlay source missing before worker spawn')
            if 'dev_overlay_source' in plan:
                argv = overlay_argv(stack, argv, plan['dev_overlay_source'])
        except (OSError, ValueError) as error:
            err.write(('frostline: %s\n' % error).encode())
            code = 128 + signal.SIGTERM if isinstance(error, InterruptedError) else 2
        else:
            _start_shaders()
            try:
                try:
                    child = subprocess.Popen(argv, stdin=view_stdin, stdout=out, stderr=err, env=plan['env'], start_new_session=True)
                finally:
                    if view_stdin is not None:
                        os.close(view_stdin)
            except OSError as error:
                err.write(('frostline: %s\n' % error).encode())
                code = 128 + signal.SIGTERM if isinstance(error, InterruptedError) else 2
            else:
                try:
                    code = _wait_child(child, plan['timeout'])
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    code = _wait_child(child, 10)
                except InterruptedError:
                    signal.signal(signal.SIGTERM, signal.SIG_IGN)
                    os.killpg(child.pid, signal.SIGTERM)
                    try:
                        _wait_child(child, 3)
                    except subprocess.TimeoutExpired:
                        os.killpg(child.pid, signal.SIGKILL)
                        _wait_child(child, 10)
                    code = 128 + signal.SIGTERM
finally:
    if FS is not None:
        FS.stop(svc)
root = plan['output_root'] + '/launch/r/'
paths = [x for x in codecs.getincrementaldecoder('utf-8')().decode((RUN / 'app.stdout').open('rb').read(65536)).splitlines() if x.startswith(root)]  # #2631 cap
done = {'kind': plan['kind'], 'actual_native_exit': code, 'app_run': paths[0] if len(paths) == 1 else None}
(RUN / 'completion.json').write_text(json.dumps(done, indent=2) + '\n')
print(json.dumps(done), flush=True)
'''


def command():
    if sys.argv[1:2] == ['--check-variant']:   # canon4.15
        print(json.dumps(check_variant(sys.argv[2] if len(sys.argv) > 2 else '')))
        sys.exit(0)
    main()


if __name__ == '__main__':
    command()
